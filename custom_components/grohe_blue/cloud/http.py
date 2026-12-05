"""One HTTP request, and what its status means. Shared by the login and the client."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import aiohttp

from .const import MAX_RETRY_AFTER, REQUEST_TIMEOUT
from .errors import (
    CloudAuthError,
    CloudConnectionError,
    CloudError,
    CloudRejectedError,
    CloudResponseError,
    CloudThrottledError,
)

TIMEOUT = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)


@dataclass(frozen=True, slots=True)
class Response:
    """What the cloud answered: the status, the headers, and the body as text."""

    status: int
    url: str
    headers: Mapping[str, str]
    text: str

    def json(self) -> Any:
        """Return the body as JSON, or None when it is empty or not JSON."""
        try:
            return json.loads(self.text)
        except ValueError:
            return None


async def request(
    session: aiohttp.ClientSession,
    method: str,
    url: str,
    *,
    json: Any = None,
    data: Mapping[str, str] | None = None,
    headers: Mapping[str, str] | None = None,
    allow_redirects: bool = True,
) -> Response:
    """Send one request and read the whole answer; a network failure is a CloudConnectionError."""
    try:
        async with session.request(
            method, url, json=json, data=data, headers=headers, allow_redirects=allow_redirects, timeout=TIMEOUT
        ) as response:
            text = await response.text(errors="replace")
            return Response(response.status, str(response.url), response.headers, text)
    except (aiohttp.ClientError, TimeoutError) as err:
        raise CloudConnectionError(f"the Grohe cloud could not be reached: {type(err).__name__}") from err


def error_for_status(response: Response, what: str) -> CloudError | None:
    """Return the error that an HTTP status means, or None for a success (2xx).

    Grohe's 403 has two meanings, told apart only by the body: ``{"errorCode": 403, ...}`` says that the
    token is not valid, and anything else (an API gateway's ``{"Message": "... explicit deny ..."}``) says
    that this request is held back, usually because there were too many of them.
    """
    status = response.status
    if 200 <= status < 300:
        return None
    if status == 401:
        return CloudAuthError(f"{what}: the cloud does not accept the login (HTTP 401)")
    if status == 403:
        body = response.json()
        if isinstance(body, dict) and body.get("errorCode") == 403:
            return CloudAuthError(f"{what}: the cloud does not accept the token (HTTP 403)")
        return CloudThrottledError(f"{what}: the cloud held the request back (HTTP 403)", _retry_after(response))
    if status == 429:
        return CloudThrottledError(f"{what}: too many requests (HTTP 429)", _retry_after(response))
    if status == 408 or status >= 500:
        return CloudConnectionError(f"{what}: the cloud answered HTTP {status}")
    return CloudRejectedError(f"{what}: the cloud answered HTTP {status}", status)


def failure(response: Response, what: str) -> CloudError:
    """Return the error for an answer that was not the expected success, whatever its status."""
    return error_for_status(response, what) or CloudResponseError(f"{what}: unexpected answer, HTTP {response.status}")


def _retry_after(response: Response) -> float | None:
    """Return the seconds of a ``Retry-After`` header, at most an hour; a date is not used."""
    try:
        seconds = float(response.headers.get("Retry-After", ""))
    except ValueError:
        return None
    return min(seconds, MAX_RETRY_AFTER) if seconds >= 0 else None
