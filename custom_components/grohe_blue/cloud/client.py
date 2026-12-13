"""The client of the Grohe cloud: the tokens, the dashboard and the commands of one account.

It keeps the access token fresh. The cloud rotates the refresh token on every refresh, so each new
one is handed to ``on_tokens`` the moment it arrives: the owner must store it, or the next start of
Home Assistant has only a refresh token that the cloud no longer accepts.

Three rules decide what goes wrong how (see ``http.error_for_status``):

* A 401, or a 403 that says the token is invalid, is first taken as an access token that ran out early:
  the tokens are refreshed and the request is sent once more. Only a refresh that the cloud refuses
  (or a second refusal) is a ``CloudAuthError``, because only then the person has to log in again.
* A 429, or a 403 that holds a request back, is a ``CloudThrottledError``. The login is fine: the caller
  keeps what it has and waits.
* Everything else that goes wrong on the way is a ``CloudConnectionError``, or a ``CloudRejectedError``
  for a 4xx the cloud means.

Commands go out one at a time. The cloud takes a command with any 2xx status; that is all it says. Whether
the tap did what was asked is not part of the answer.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import quote

import aiohttp

from .const import API_URL, DASHBOARD_URL, REFRESH_URL, TOKEN_MARGIN
from .errors import ApplianceNotFoundError, CloudAuthError
from .http import Response, error_for_status, request
from .models import Appliance, Tokens, WaterType, parse_dashboard, tokens_from_response

_LOGGER = logging.getLogger(__name__)


class GroheClient:
    """Talks to the Grohe cloud for one account."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        tokens: Tokens,
        *,
        on_tokens: Callable[[Tokens], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Start with the tokens of a login, or with only a refresh token (an empty access token)."""
        self._session = session
        self._tokens = tokens
        self._on_tokens = on_tokens
        self._clock = clock
        self._expires_at = self._deadline(tokens)
        self._generation = 0  # counts the token renewals, so that a rejected token is renewed only once
        self._refresh_lock = asyncio.Lock()
        self._command_lock = asyncio.Lock()

    @classmethod
    def from_refresh_token(
        cls,
        session: aiohttp.ClientSession,
        refresh_token: str,
        *,
        on_tokens: Callable[[Tokens], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> GroheClient:
        """Return a client that logs in with the refresh token of an earlier login, at its first request."""
        return cls(session, Tokens("", refresh_token, 0.0), on_tokens=on_tokens, clock=clock)

    async def async_dashboard(self) -> list[Appliance]:
        """Return the appliances of the account."""
        response = await self._async_call("GET", DASHBOARD_URL, "the dashboard")
        return parse_dashboard(response.json())

    async def async_appliance(self, appliance_id: str) -> Appliance:
        """Return one appliance of the account, or raise ApplianceNotFoundError."""
        for appliance in await self.async_dashboard():
            if appliance.appliance_id == appliance_id:
                return appliance
        raise ApplianceNotFoundError("the dashboard of the account does not list the appliance")

    async def async_dispense(
        self,
        appliance: Appliance,
        amount_ml: int,
        water_type: WaterType,
        *,
        precondition: Callable[[], None] | None = None,
    ) -> int:
        """Ask the appliance to pour ``amount_ml`` millilitres of water; return the HTTP status that took the command.

        ``precondition`` is explained at ``async_command``.
        """
        return await self.async_command(
            appliance, {"tap_type": int(water_type), "tap_amount": int(amount_ml)}, precondition=precondition
        )

    async def async_request_measurement(self, appliance: Appliance) -> int:
        """Ask the appliance for a fresh measurement; it shows in the dashboard a few seconds later."""
        return await self.async_command(appliance, {"get_current_measurement": True})

    async def async_command(
        self, appliance: Appliance, command: Mapping[str, Any], *, precondition: Callable[[], None] | None = None
    ) -> int:
        """Send one command and return the HTTP status that took it; a command waits for the one before it.

        ``precondition`` is called when it is the command's turn, right before the request is sent, and may raise to
        stop the command: nothing is sent then, and the next command gets its turn. A check made before the wait
        is not enough, because what it checked may have changed while the command waited.
        """
        path = "/".join(
            (
                "locations",
                quote(appliance.location_id, safe=""),
                "rooms",
                quote(appliance.room_id, safe=""),
                "appliances",
                quote(appliance.appliance_id, safe=""),
                "command",
            )
        )
        async with self._command_lock:
            if precondition is not None:
                precondition()
            response = await self._async_call(
                "POST", f"{API_URL}/{path}", "the command", json={"type": appliance.type, "command": dict(command)}
            )
        return response.status

    async def _async_call(self, method: str, url: str, what: str, *, json: Any = None) -> Response:
        """Send an authorised request; a refusal of the access token is answered with one refresh and one retry."""
        rejected: int | None = None
        while True:
            token, generation = await self._async_access_token(rejected)
            response = await request(session=self._session, method=method, url=url, json=json, headers=_bearer(token))
            error = error_for_status(response, what)
            if error is None:
                _LOGGER.debug("%s: HTTP %s", what, response.status)
                return response
            if isinstance(error, CloudAuthError) and rejected is None:
                _LOGGER.debug("%s: the access token was refused, renewing it", what)
                rejected = generation
                continue
            raise error

    async def _async_access_token(self, rejected: int | None) -> tuple[str, int]:
        """Return a usable access token and its generation, renewing it when it is out or was refused.

        ``rejected`` is the generation of a token that the cloud refused. If another request renewed the
        tokens in the meantime there is nothing left to do, and renewing again would waste the refresh token.
        """
        async with self._refresh_lock:
            if rejected is None and self._tokens.access_token and self._clock() < self._expires_at:
                return self._tokens.access_token, self._generation
            if rejected is not None and rejected != self._generation:
                return self._tokens.access_token, self._generation
            await self._async_refresh()
            return self._tokens.access_token, self._generation

    async def _async_refresh(self) -> None:
        """Renew the tokens with the refresh token. The caller holds the refresh lock."""
        if not self._tokens.refresh_token:
            raise CloudAuthError("there is no refresh token: log in again")
        response = await request(
            self._session,
            "POST",
            REFRESH_URL,
            json={"refresh_token": self._tokens.refresh_token, "grant_type": "refresh_token"},
        )
        if response.status == 400:
            # Keycloak's answer to a refresh token that is expired or was used already (invalid_grant).
            raise CloudAuthError("the refresh token is no longer valid (HTTP 400)")
        if (error := error_for_status(response, "the token refresh")) is not None:
            raise error
        tokens = tokens_from_response(response.json(), self._tokens.refresh_token)
        self._tokens = tokens
        self._expires_at = self._deadline(tokens)
        self._generation += 1
        if self._on_tokens is not None:
            try:
                self._on_tokens(tokens)
            except Exception:  # storing the token must never break the request that needs it
                _LOGGER.exception("The new refresh token could not be stored")

    def _deadline(self, tokens: Tokens) -> float:
        if not tokens.access_token:
            return float("-inf")
        return self._clock() + max(tokens.expires_in - TOKEN_MARGIN, 0.0)


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
