"""The one-time login over real HTTP: redirects, cookies and the ondus:// answer, against a local stand-in of the cloud.

The other tests answer each request with a mock, so they cannot see how aiohttp follows the
redirects and carries the cookies. Here the real URLs are used: a resolver sends the host of the
Grohe cloud to a TLS server on 127.0.0.1, whose certificate the client trusts and checks.
"""

from __future__ import annotations

import base64
import datetime
import json
import socket
import ssl
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.abc import AbstractResolver, ResolveResult

from custom_components.grohe_blue.cloud import (
    DASHBOARD_URL,
    LOGIN_URL,
    CloudAuthError,
    CloudConnectionError,
    async_fetch_credentials,
)

HOST = "idp2-apigw.cloud.grohe.com"
REALM = "/v1/sso/auth/realms/idm-apigw"
ACTION = f"https://{HOST}{REALM}/login-actions/authenticate?session_code=a&amp;tab_id=b"


def jwt(sub: str) -> str:
    def part(data: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    return f"{part({'alg': 'RS256'})}.{part({'sub': sub})}.signature"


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


def stand_in() -> web.Application:
    """Answer the four requests like the Grohe cloud and its Keycloak do."""

    async def login(request: web.Request) -> web.Response:
        response = web.Response(status=302, headers={"Location": f"https://{HOST}{REALM}/protocol/openid-connect/auth"})
        response.set_cookie("hop", "1", path="/", secure=True)
        return response

    async def auth(request: web.Request) -> web.Response:
        # The cookie of the redirect is checked where Keycloak checks its cookies: when the form comes back.
        response = web.Response(
            content_type="text/html",
            text=f'<html><form id="kc-form-login" action="{ACTION}" method="post"></form></html>',
        )
        response.set_cookie("AUTH_SESSION_ID", "s.keycloak-0", path=f"{REALM}/", secure=True, httponly=True)
        return response

    async def authenticate(request: web.Request) -> web.Response:
        form = await request.post()
        query = {"session_code": "a", "tab_id": "b"}  # from the form's action, with &amp; read as &
        if {"hop", "AUTH_SESSION_ID"} - set(request.cookies) or dict(request.query) != query:
            return web.Response(status=400, text="Cookie not found")
        if request.headers.get("Referer") != LOGIN_URL or form.get("username") != "someone@example.com":
            return web.Response(status=400, text="Unexpected request")
        if form.get("password") != "secret":
            return web.Response(content_type="text/html", text="<form action='x'>Invalid username or password.</form>")
        return web.Response(status=302, headers={"Location": f"ondus://{HOST}/v3/iot/oidc/token?code=c"})

    async def token(request: web.Request) -> web.Response:
        assert request.query["code"] == "c"
        return web.Response(text=json.dumps({"access_token": jwt("user-1")}), content_type="text/plain")

    async def dashboard(request: web.Request) -> web.Response:
        if request.headers.get("Authorization") != f"Bearer {jwt('user-1')}":
            return web.Response(status=401)
        appliance = {"appliance_id": "a", "name": "Kitchen tap", "presharedkey": "k"}
        return web.json_response({"locations": [{"rooms": [{"appliances": [appliance]}]}]})

    app = web.Application()
    app.router.add_get("/v3/iot/oidc/login", login)
    app.router.add_get(f"{REALM}/protocol/openid-connect/auth", auth)
    app.router.add_post(f"{REALM}/login-actions/authenticate", authenticate)
    app.router.add_get("/v3/iot/oidc/token", token)
    app.router.add_get("/v3/iot/dashboard", dashboard)
    return app


@pytest.fixture
async def cloud(socket_enabled: None, tmp_path: Path) -> AsyncIterator[aiohttp.ClientSession]:
    """Return a client session that reaches the stand-in under the cloud's own host name."""
    server_tls, client_tls = certificate(tmp_path)
    runner = web.AppRunner(stand_in())
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=server_tls)
    await site.start()
    port = runner.addresses[0][1]
    connector = aiohttp.TCPConnector(ssl=client_tls, resolver=ToLocalhost(port))
    # As the config flow does: a cookie jar of its own.
    session = aiohttp.ClientSession(connector=connector, cookie_jar=aiohttp.CookieJar())
    yield session
    await session.close()
    await runner.cleanup()


def test_the_stand_in_has_the_real_addresses() -> None:
    assert LOGIN_URL == f"https://{HOST}/v3/iot/oidc/login"
    assert DASHBOARD_URL == f"https://{HOST}/v3/iot/dashboard"


async def test_the_login_over_real_http(cloud: aiohttp.ClientSession) -> None:
    fetched = await async_fetch_credentials(cloud, "someone@example.com", "secret")
    assert fetched.user_id == "user-1"
    assert [(a.appliance_id, a.name, a.preshared_key) for a in fetched.appliances] == [("a", "Kitchen tap", "k")]


async def test_a_wrong_password_over_real_http(cloud: aiohttp.ClientSession) -> None:
    with pytest.raises(CloudAuthError):
        await async_fetch_credentials(cloud, "someone@example.com", "wrong")


async def test_without_the_cookies_the_login_fails(tmp_path: Path, socket_enabled: None) -> None:
    # The stand-in refuses the form without the cookies, as Keycloak does ("Cookie not found").
    server_tls, client_tls = certificate(tmp_path)
    runner = web.AppRunner(stand_in())
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=server_tls)
    await site.start()
    connector = aiohttp.TCPConnector(ssl=client_tls, resolver=ToLocalhost(runner.addresses[0][1]))
    try:
        async with aiohttp.ClientSession(connector=connector, cookie_jar=aiohttp.DummyCookieJar()) as session:
            # Refused where the cookies are checked, not on the way there; and not taken for a wrong password.
            with pytest.raises(CloudConnectionError, match="the login answered HTTP 400"):
                await async_fetch_credentials(session, "someone@example.com", "secret")
    finally:
        await runner.cleanup()
