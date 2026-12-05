"""Log in to the Grohe cloud with an email and a password, the way the Grohe app does.

The four requests are the ones that grohe_blue_dial makes (scripts/grohe_cloud_refresh.py, through
github.com/koproductions-code/grohe, MIT):

1. ``GET  /v3/iot/oidc/login``, following redirects, gives the Keycloak login form.
2. ``POST`` email and password to the form's action, without following the redirect. On success the
   answer is a redirect to ``ondus://...``.
3. ``GET`` that address with ``https://`` in place of ``ondus://`` gives the tokens.

Deviation from the reference, on purpose: the requests are made with aiohttp, which Home Assistant
ships, instead of the ``grohe`` package with its httpx, BeautifulSoup, PyJWT and python-benedict
dependencies. The form is parsed with the standard library. The password is used for this one login:
it is not kept anywhere and not logged.
"""

from __future__ import annotations

from html.parser import HTMLParser
from urllib.parse import urljoin

import aiohttp
from yarl import URL

from .const import BASE_URL, LOGIN_URL
from .errors import CloudAuthError, CloudResponseError
from .http import failure, request
from .models import Tokens, tokens_from_response

_GROHE = URL(BASE_URL)


def on_grohe_server(url: str) -> bool:
    """Return whether an address is on the Grohe server, over https.

    The password goes to the address of the login form, and the code of the login to the address of the
    ``ondus://`` redirect. Neither may go anywhere else, whatever a page or a redirect says.
    """
    try:
        target = URL(url)
    except ValueError:
        return False
    return (
        target.scheme == _GROHE.scheme
        and target.host == _GROHE.host
        and target.port == _GROHE.port
        and target.user is None
        and target.password is None
    )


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
        raise CloudResponseError("the login page has no form")
    return urljoin(base_url, parser.action)


async def async_login(session: aiohttp.ClientSession, email: str, password: str) -> Tokens:
    """Log in once and return the tokens.

    ``session`` must have a cookie jar of its own: the login form needs the cookies of the login page.
    """
    page = await request(session, "GET", LOGIN_URL)
    if page.status != 200:
        raise failure(page, "the login page")
    target = form_action(page.text, page.url)
    if not on_grohe_server(target):
        raise CloudResponseError("the login form points to another server than the Grohe cloud: nothing was sent")
    answer = await request(
        session,
        "POST",
        target,
        data={"username": email, "password": password},
        headers={"Referer": LOGIN_URL},
        allow_redirects=False,
    )
    location = answer.headers.get("Location", "")
    if answer.status in (301, 302, 303) and location.startswith("ondus://"):
        tokens_url = "https://" + location.removeprefix("ondus://")
        if not on_grohe_server(tokens_url):
            raise CloudResponseError("the login redirect points to another server than the Grohe cloud")
    elif answer.status in (200, 401, 403):
        # Keycloak shows the form again, with an error, when the password is wrong.
        raise CloudAuthError("the Grohe cloud did not accept the email and password")
    elif answer.status in (301, 302, 303):
        # For instance new terms to accept: log in once in the Grohe app, then try again.
        raise CloudResponseError("the login asks for something more than email and password")
    else:
        raise failure(answer, "the login")
    tokens = await request(session, "GET", tokens_url)
    if tokens.status != 200:
        raise failure(tokens, "the token request")
    return tokens_from_response(tokens.json())
