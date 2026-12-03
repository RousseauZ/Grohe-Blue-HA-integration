"""One-time fetch of the BLE credentials from the Grohe cloud.

Only the config flow uses this module, when a tap is added or its key is
fetched again. The running integration never calls the cloud. The password
lives in this module's call frames only and is never stored or logged; nothing
from the cloud but the user id and the preshared key is kept.

The calls are the ones grohe_blue_dial makes (scripts/grohe_cloud_bootstrap.py
and grohe_cloud_refresh.py, through github.com/koproductions-code/grohe, MIT):

1. ``GET  /v3/iot/oidc/login``, following redirects, gives the Keycloak login form.
2. ``POST`` email and password to the form's action, without following the
   redirect. On success the answer is a redirect to ``ondus://...``.
3. ``GET`` that address with ``https://`` in place of ``ondus://`` gives the tokens.
4. ``GET  /v3/iot/dashboard`` with the access token lists the appliances; a
   Grohe Blue carries ``presharedkey`` (``locations[].rooms[].appliances[]``).

The user id is the ``sub`` claim of the access token.

Deviation from the reference, on purpose: the same four requests are made with
aiohttp, which Home Assistant ships, instead of the ``grohe`` package with its
httpx, BeautifulSoup, PyJWT and python-benedict dependencies. The form is
parsed with the standard library and the token is decoded without checking its
signature, exactly as the reference does with PyJWT.
"""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin

import aiohttp

API_URL = "https://idp2-apigw.cloud.grohe.com/v3/iot"
LOGIN_URL = f"{API_URL}/oidc/login"
DASHBOARD_URL = f"{API_URL}/dashboard"
TIMEOUT = aiohttp.ClientTimeout(total=20)


class CloudError(Exception):
    """The cloud answered something this module does not understand."""


class CloudAuthError(CloudError):
    """The email or the password was not accepted."""


class CloudConnectionError(CloudError):
    """The cloud could not be reached."""


@dataclass(frozen=True, slots=True)
class Appliance:
    """An appliance of the account that has a BLE preshared key."""

    appliance_id: str
    name: str
    preshared_key: str


@dataclass(frozen=True, slots=True)
class CloudCredentials:
    """What the cloud gives for one account."""

    user_id: str
    appliances: list[Appliance]


class _FormParser(HTMLParser):
    """Find the action of the first form in a page."""

    def __init__(self) -> None:
        super().__init__()
        self.action: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "form" and self.action is None:
            self.action = dict(attrs).get("action")


def form_action(html: str, base_url: str) -> str:
    """Return the absolute target of the login form."""
    parser = _FormParser()
    parser.feed(html)
    if not parser.action:
        raise CloudError("the login page has no form")
    return urljoin(base_url, parser.action)


def user_id_from_token(access_token: str) -> str:
    """Return the ``sub`` claim of a JWT, without checking its signature (as the reference does)."""
    try:
        payload = access_token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError, binascii.Error) as err:
        raise CloudError("the access token is not a JWT") from err
    user_id = claims.get("sub") if isinstance(claims, dict) else None
    if not isinstance(user_id, str) or not user_id:
        raise CloudError("the access token has no 'sub' claim")
    return user_id


def _objects(value: Any) -> list[dict[str, Any]]:
    """Return the JSON objects in a list; anything else in the dashboard is left alone."""
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def appliances_from_dashboard(dashboard: Any) -> list[Appliance]:
    """Return every appliance in the dashboard that carries a preshared key."""
    found: list[Appliance] = []
    if not isinstance(dashboard, dict):
        raise CloudError("the dashboard is not a JSON object")
    for location in _objects(dashboard.get("locations")):
        for room in _objects(location.get("rooms")):
            for appliance in _objects(room.get("appliances")):
                key = appliance.get("presharedkey")
                if not key or not isinstance(key, str):
                    continue
                appliance_id = str(appliance.get("appliance_id") or "")
                found.append(
                    Appliance(
                        appliance_id=appliance_id,
                        name=str(appliance.get("name") or appliance_id or "Grohe Blue"),
                        preshared_key=str(key),
                    )
                )
    return found


async def async_fetch_credentials(session: aiohttp.ClientSession, email: str, password: str) -> CloudCredentials:
    """Log in once and return the user id and the appliances with a preshared key.

    ``session`` must have a cookie jar of its own: the login form needs the
    cookies of the login page.
    """
    try:
        access_token = await _async_login(session, email, password)
        async with session.get(
            DASHBOARD_URL, headers={"Authorization": f"Bearer {access_token}"}, timeout=TIMEOUT
        ) as response:
            if response.status in (401, 403, 429):
                # The login itself worked: this is not the password, but a refusal of the
                # request, such as a rate limit (the grohe package's GroheForbiddenError).
                raise CloudError(f"the dashboard refused the request: HTTP {response.status}")
            if response.status != 200:
                raise CloudConnectionError(f"the dashboard answered HTTP {response.status}")
            dashboard = await response.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError) as err:
        raise CloudConnectionError(f"the Grohe cloud could not be reached: {type(err).__name__}") from err
    except ValueError as err:  # a body that is not JSON
        raise CloudError("the cloud answered something that is not JSON") from err
    return CloudCredentials(user_id=user_id_from_token(access_token), appliances=appliances_from_dashboard(dashboard))


async def _async_login(session: aiohttp.ClientSession, email: str, password: str) -> str:
    async with session.get(LOGIN_URL, timeout=TIMEOUT) as response:
        if response.status != 200:
            raise CloudConnectionError(f"the login page answered HTTP {response.status}")
        action = form_action(await response.text(), str(response.url))
    async with session.post(
        action,
        data={"username": email, "password": password},
        headers={"Referer": LOGIN_URL},
        allow_redirects=False,
        timeout=TIMEOUT,
    ) as response:
        location = response.headers.get("Location", "")
        if response.status in (301, 302, 303) and location.startswith("ondus://"):
            tokens_url = "https://" + location.removeprefix("ondus://")
        elif response.status in (200, 401, 403):
            # Keycloak shows the form again, with an error, when the password is wrong.
            raise CloudAuthError("the Grohe cloud did not accept the email and password")
        elif response.status in (301, 302, 303):
            # For instance new terms to accept: log in once in the Grohe app, then try again.
            raise CloudError("the login asks for something more than email and password")
        else:
            raise CloudConnectionError(f"the login answered HTTP {response.status}")
    async with session.get(tokens_url, timeout=TIMEOUT) as response:
        if response.status != 200:
            raise CloudConnectionError(f"the token request answered HTTP {response.status}")
        tokens = await response.json(content_type=None)
    access_token = tokens.get("access_token") if isinstance(tokens, dict) else None
    if not isinstance(access_token, str) or not access_token:
        raise CloudError("the token answer has no access token")
    return access_token
