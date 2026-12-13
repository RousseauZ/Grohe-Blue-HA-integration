"""A stand-in for the Grohe cloud: its login (Keycloak), token refresh, dashboard and command endpoints.

It runs as a real HTTPS server on 127.0.0.1. A resolver sends the real host name of the cloud to it and the
client trusts its certificate, so the code under test uses the real addresses, and the redirects, cookies and
TLS of the login are really exercised. Its state behaves like the cloud as far as it is known: a refresh token
works once and is replaced by a new one, an access token can run out, a command changes what the dashboard
shows, and any endpoint can be made to fail.
"""

from __future__ import annotations

import asyncio
import copy
import datetime
import json
import socket
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp import web
from aiohttp.abc import AbstractResolver, ResolveResult

HOST = "idp2-apigw.cloud.grohe.com"
REALM = "/v1/sso/auth/realms/idm-apigw"
LOGIN_URL = f"https://{HOST}/v3/iot/oidc/login"
ACTION = f"https://{HOST}{REALM}/login-actions/authenticate?session_code=a&amp;tab_id=b"

EMAIL = "someone@example.com"
PASSWORD = "secret"
APPLIANCE_ID = "appliance-1"
LOCATION_ID = "location-1"
ROOM_ID = "room-1"
MEASURED_AT = datetime.datetime(2026, 12, 5, 8, 0, 0, tzinfo=datetime.UTC)


def blue_home(appliance_id: str = APPLIANCE_ID, name: str = "Kitchen tap", **measurement: Any) -> dict[str, Any]:
    """Return a Grohe Blue Home as the dashboard lists it."""
    return {
        "appliance_id": appliance_id,
        "name": name,
        "type": 104,
        "serial_number": f"SN-{appliance_id}",
        "version": "01.02.03",
        "status": [{"type": "connection", "value": 1}, {"type": "update_available", "value": 0}],
        "params": {"filter_type": 2},
        "data_latest": {
            "measurement": {
                "timestamp": MEASURED_AT.isoformat(),
                "remaining_filter": 80,
                "remaining_co2": 60,
                "remaining_filter_liters": 800,
                "remaining_co2_liters": 120,
                **measurement,
            }
        },
    }


def sense() -> dict[str, Any]:
    """Return a Grohe Sense: another kind of appliance on the same account."""
    return {"appliance_id": "sense-1", "name": "Basement", "type": 101, "status": []}


def certificate(directory: Path) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    """Return the server's and the client's TLS context for a certificate of the cloud's host name."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, HOST)])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    (directory / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (directory / "key.pem").write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    server = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    server.load_cert_chain(directory / "cert.pem", directory / "key.pem")
    return server, ssl.create_default_context(cafile=directory / "cert.pem")


class ToLocalhost(AbstractResolver):
    """Resolve the cloud's host name to the local stand-in, and nothing else."""

    def __init__(self, port: int) -> None:
        self.port = port

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET
    ) -> list[ResolveResult]:
        assert host == HOST, f"an unexpected host: {host}"
        return [ResolveResult(hostname=host, host="127.0.0.1", port=self.port, family=socket.AF_INET, proto=0, flags=0)]

    async def close(self) -> None:
        """Nothing to close."""


@dataclass
class Failure:
    """An answer that replaces the normal one of an endpoint, a number of times."""

    status: int = 500
    json: Any = None
    text: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    times: int = 1
    drop: bool = False  # close the connection without an answer
    hang: bool = False  # never answer


@dataclass(frozen=True)
class Seen:
    """A request the stand-in received."""

    endpoint: str
    method: str
    path: str
    body: Any
    authorization: str | None
    raw_path: str = ""


class FakeCloud:
    """The state and the endpoints of the stand-in."""

    def __init__(self) -> None:
        self.email = EMAIL
        self.password = PASSWORD
        self.appliances: list[dict[str, Any]] = [sense(), blue_home()]
        self.requests: list[Seen] = []
        self.failures: dict[str, list[Failure]] = {}
        self.refresh_tokens: dict[str, str] = {}  # the refresh tokens that work now
        self.access_tokens: set[str] = set()  # the access tokens that work now
        self.expires_in = 3600
        self.form_action = ACTION  # where the login form says that it is to be posted
        self.token_location = f"ondus://{HOST}/v3/iot/oidc/token?code=c"  # where the login sends the person after it
        self.invalid_token: Failure = Failure(status=401)  # what a request with a token that does not work gets
        self.command_delay = 0.0
        self.command_gate: asyncio.Event | None = None  # a command waits in the cloud until the gate is set
        self.command_arrived = asyncio.Event()  # set when a command reaches the gate
        self.running_commands = 0
        self.max_running_commands = 0
        self.measure_on_request = True  # a get_current_measurement command makes the tap report a measurement
        self.port = 0
        self.release = asyncio.Event()  # set when the stand-in stops, to let requests that hang go
        self._counter = 0
        self._client_tls: ssl.SSLContext | None = None
        self._connectors: list[aiohttp.TCPConnector] = []

    # -- test helpers --------------------------------------------------------------------------------------

    def fail(self, endpoint: str, **kwargs: Any) -> Failure:
        """Make the next requests of an endpoint ("login", "authenticate", "token", "refresh", "dashboard", "command") fail."""
        failure = Failure(**kwargs)
        self.failures.setdefault(endpoint, []).append(failure)
        return failure

    def count(self, endpoint: str) -> int:
        """Return how many requests an endpoint received."""
        return sum(1 for seen in self.requests if seen.endpoint == endpoint)

    def commands(self) -> list[dict[str, Any]]:
        """Return the bodies of the commands that were received, without the measurement requests."""
        return [
            seen.body
            for seen in self.requests
            if seen.endpoint == "command" and "get_current_measurement" not in seen.body["command"]
        ]

    def appliance(self, appliance_id: str = APPLIANCE_ID) -> dict[str, Any]:
        """Return the dashboard entry of an appliance, to change its state."""
        return next(item for item in self.appliances if item["appliance_id"] == appliance_id)

    def set_status(self, name: str, value: Any, appliance_id: str = APPLIANCE_ID) -> None:
        """Set a status of an appliance, such as "connection"."""
        statuses = self.appliance(appliance_id)["status"]
        for item in statuses:
            if item["type"] == name:
                item["value"] = value
                return
        statuses.append({"type": name, "value": value})

    def revoke_access_tokens(self) -> None:
        """Make every access token invalid at once, as when the cloud ends a session."""
        self.access_tokens.clear()

    def revoke_refresh_tokens(self) -> None:
        """Make every refresh token invalid, as when the cloud ends the login."""
        self.refresh_tokens.clear()

    def session(self, *, cookies: bool = False) -> aiohttp.ClientSession:
        """Return a client session that reaches the stand-in under the cloud's own host name."""
        assert self._client_tls is not None, "the stand-in is not running"
        connector = aiohttp.TCPConnector(ssl=self._client_tls, resolver=ToLocalhost(self.port))
        self._connectors.append(connector)  # closed when the stand-in stops, also after a session was detached
        return aiohttp.ClientSession(
            connector=connector, cookie_jar=aiohttp.CookieJar() if cookies else aiohttp.DummyCookieJar()
        )

    # -- the server ----------------------------------------------------------------------------------------

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/v3/iot/oidc/login", self._login)
        app.router.add_get(f"{REALM}/protocol/openid-connect/auth", self._auth)
        app.router.add_post(f"{REALM}/login-actions/authenticate", self._authenticate)
        app.router.add_get("/v3/iot/oidc/token", self._token)
        app.router.add_post("/v3/iot/oidc/refresh", self._refresh)
        app.router.add_get("/v3/iot/dashboard", self._dashboard)
        app.router.add_post("/v3/iot/locations/{location}/rooms/{room}/appliances/{appliance}/command", self._command)
        app.router.add_route("*", "/{tail:.*}", self._unrouted)  # last: only what no endpoint above serves
        return app

    async def _unrouted(self, request: web.Request) -> web.StreamResponse:
        """Record a request to a path that no endpoint serves, so that a test can see that it was made."""
        self.requests.append(Seen("unrouted", request.method, request.path, None, request.headers.get("Authorization")))
        return web.Response(status=404)

    async def _enter(self, endpoint: str, request: web.Request) -> web.StreamResponse | None:
        """Log the request, and answer it with the failure that was asked for, if any."""
        body: Any = None
        if request.can_read_body:
            raw = await request.read()
            try:
                body = json.loads(raw)
            except ValueError:
                body = None
        self.requests.append(
            Seen(endpoint, request.method, request.path, body, request.headers.get("Authorization"), request.raw_path)
        )
        queue = self.failures.get(endpoint)
        if not queue:
            return None
        failure = queue[0]
        failure.times -= 1
        if failure.times <= 0:
            queue.pop(0)
        return await self._answer(failure, request)

    async def _answer(self, failure: Failure, request: web.Request) -> web.StreamResponse:
        if failure.hang:
            await self.release.wait()  # until the stand-in is stopped
        if failure.drop:
            assert request.transport is not None
            request.transport.close()
            return web.Response(status=500)
        if failure.json is not None:
            return web.json_response(failure.json, status=failure.status, headers=failure.headers)
        return web.Response(status=failure.status, text=failure.text or "", headers=failure.headers)

    def _new_tokens(self, user: str) -> dict[str, Any]:
        self._counter += 1
        access, refresh = f"access-{self._counter}", f"refresh-{self._counter}"
        self.access_tokens.add(access)
        self.refresh_tokens[refresh] = user
        return {
            "access_token": access,
            "expires_in": self.expires_in,
            "refresh_expires_in": 86400,
            "refresh_token": refresh,
            "token_type": "Bearer",
            "scope": "openid",
        }

    async def _login(self, request: web.Request) -> web.StreamResponse:
        if (answer := await self._enter("login", request)) is not None:
            return answer
        response = web.Response(status=302, headers={"Location": f"https://{HOST}{REALM}/protocol/openid-connect/auth"})
        response.set_cookie("hop", "1", path="/", secure=True)
        return response

    async def _auth(self, request: web.Request) -> web.StreamResponse:
        # The cookie of the redirect is checked where Keycloak checks its cookies: when the form comes back.
        response = web.Response(
            content_type="text/html",
            text=f'<html><form id="kc-form-login" action="{self.form_action}" method="post"></form></html>',
        )
        response.set_cookie("AUTH_SESSION_ID", "s.keycloak-0", path=f"{REALM}/", secure=True, httponly=True)
        return response

    async def _authenticate(self, request: web.Request) -> web.StreamResponse:
        if (answer := await self._enter("authenticate", request)) is not None:
            return answer
        form = await request.post()
        query = {"session_code": "a", "tab_id": "b"}  # from the form's action, with &amp; read as &
        if {"hop", "AUTH_SESSION_ID"} - set(request.cookies) or dict(request.query) != query:
            return web.Response(status=400, text="Cookie not found")
        if request.headers.get("Referer") != LOGIN_URL or form.get("username") != self.email:
            return web.Response(status=400, text="Unexpected request")
        if form.get("password") != self.password:
            return web.Response(content_type="text/html", text="<form action='x'>Invalid username or password.</form>")
        return web.Response(status=302, headers={"Location": self.token_location})

    async def _token(self, request: web.Request) -> web.StreamResponse:
        if (answer := await self._enter("token", request)) is not None:
            return answer
        assert request.query["code"] == "c"
        return web.json_response(self._new_tokens(self.email))

    async def _refresh(self, request: web.Request) -> web.StreamResponse:
        if (answer := await self._enter("refresh", request)) is not None:
            return answer
        body = (self.requests[-1].body) or {}
        token = body.get("refresh_token")
        if body.get("grant_type") != "refresh_token" or token not in self.refresh_tokens:
            return web.json_response({"error": "invalid_grant", "error_description": "Token is not active"}, status=400)
        user = self.refresh_tokens.pop(token)  # a refresh token works once
        return web.json_response(self._new_tokens(user))

    def _authorised(self, request: web.Request) -> bool:
        return request.headers.get("Authorization", "").removeprefix("Bearer ") in self.access_tokens

    async def _dashboard(self, request: web.Request) -> web.StreamResponse:
        if (answer := await self._enter("dashboard", request)) is not None:
            return answer
        if not self._authorised(request):
            return await self._answer(copy.copy(self.invalid_token), request)
        return web.json_response(
            {
                "locations": [
                    {
                        "id": LOCATION_ID,
                        "name": "Home",
                        "rooms": [{"id": ROOM_ID, "name": "Kitchen", "appliances": self.appliances}],
                    }
                ]
            }
        )

    async def _command(self, request: web.Request) -> web.StreamResponse:
        if (answer := await self._enter("command", request)) is not None:
            return answer
        if not self._authorised(request):
            return await self._answer(copy.copy(self.invalid_token), request)
        match = request.match_info
        if (match["location"], match["room"]) != (LOCATION_ID, ROOM_ID):
            return web.json_response({"code": 404, "message": "not found"}, status=404)
        target = next((item for item in self.appliances if item["appliance_id"] == match["appliance"]), None)
        body = self.requests[-1].body
        if target is None or not isinstance(body, dict) or body.get("type") != target["type"]:
            return web.json_response({"code": 400, "message": "bad request"}, status=400)
        self.running_commands += 1
        self.max_running_commands = max(self.max_running_commands, self.running_commands)
        try:
            if self.command_gate is not None:
                self.command_arrived.set()
                await self.command_gate.wait()
            if self.command_delay:
                try:
                    await asyncio.wait_for(self.release.wait(), self.command_delay)
                except TimeoutError:
                    pass  # the command took its time
        finally:
            self.running_commands -= 1
        command = body["command"]
        if command.get("get_current_measurement") and self.measure_on_request:
            measurement = target["data_latest"]["measurement"]
            measured = datetime.datetime.fromisoformat(measurement["timestamp"]) + datetime.timedelta(minutes=5)
            measurement["timestamp"] = measured.isoformat()
            measurement["remaining_filter"] -= 1
        return web.json_response({"appliance_id": target["appliance_id"], "command": command}, status=201)


@asynccontextmanager
async def serve(directory: Path, cloud: FakeCloud | None = None) -> AsyncIterator[FakeCloud]:
    """Run the stand-in on a free port of 127.0.0.1 for the length of the block."""
    cloud = cloud or FakeCloud()
    server_tls, client_tls = certificate(directory)
    runner = web.AppRunner(
        cloud.app(), shutdown_timeout=1.0, access_log=None
    )  # its time format breaks when time is frozen
    await runner.setup()
    try:
        site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=server_tls)
        await site.start()
        cloud.port = runner.addresses[0][1]
        cloud._client_tls = client_tls
        yield cloud
    finally:
        cloud.release.set()
        if cloud.command_gate is not None:
            cloud.command_gate.set()  # let a command that waits for it go, so that the stand-in can stop
        for connector in cloud._connectors:
            await connector.close()
        await runner.cleanup()
