"""The login over real HTTP: redirects, cookies and the ondus:// answer, against the stand-in of the cloud."""

from __future__ import annotations

from pathlib import Path

import aiohttp
import fake_cloud
import grohe_cloud
import grohe_cloud.http
import pytest
from fake_cloud import EMAIL, PASSWORD, serve
from grohe_cloud import (
    CloudAuthError,
    CloudConnectionError,
    CloudRejectedError,
    CloudResponseError,
    CloudThrottledError,
    async_login,
)


def test_the_stand_in_has_the_real_addresses() -> None:
    assert grohe_cloud.LOGIN_URL == fake_cloud.LOGIN_URL == "https://idp2-apigw.cloud.grohe.com/v3/iot/oidc/login"
    assert grohe_cloud.REFRESH_URL == "https://idp2-apigw.cloud.grohe.com/v3/iot/oidc/refresh"
    assert grohe_cloud.DASHBOARD_URL == "https://idp2-apigw.cloud.grohe.com/v3/iot/dashboard"
    assert grohe_cloud.API_URL == "https://idp2-apigw.cloud.grohe.com/v3/iot"


async def test_the_login_gives_the_tokens(tmp_path: Path) -> None:
    async with serve(tmp_path) as cloud, cloud.session(cookies=True) as session:
        tokens = await async_login(session, EMAIL, PASSWORD)
    assert tokens.access_token == "access-1" and tokens.refresh_token == "refresh-1"
    assert tokens.expires_in == 3600
    assert [seen.endpoint for seen in cloud.requests] == ["login", "authenticate", "token"]
    assert cloud.refresh_tokens == {"refresh-1": EMAIL}


async def test_a_wrong_password_is_an_auth_error(tmp_path: Path) -> None:
    async with serve(tmp_path) as cloud, cloud.session(cookies=True) as session:
        with pytest.raises(CloudAuthError):
            await async_login(session, EMAIL, "wrong")
        assert cloud.count("token") == 0


async def test_without_the_cookies_the_login_is_refused_where_they_are_checked(tmp_path: Path) -> None:
    # Keycloak refuses the form without the cookies ("Cookie not found"): that is not a wrong password.
    async with serve(tmp_path) as cloud, cloud.session(cookies=False) as session:
        with pytest.raises(CloudRejectedError) as raised:
            await async_login(session, EMAIL, PASSWORD)
    assert raised.value.status == 400 and not isinstance(raised.value, CloudAuthError)


async def test_new_terms_to_accept_are_not_a_wrong_password(tmp_path: Path) -> None:
    async with serve(tmp_path) as cloud, cloud.session(cookies=True) as session:
        cloud.fail("authenticate", status=302, headers={"Location": "https://idp2-apigw.cloud.grohe.com/terms"})
        with pytest.raises(CloudResponseError, match="more than email and password"):
            await async_login(session, EMAIL, PASSWORD)


async def test_a_page_without_a_form(tmp_path: Path) -> None:
    async with serve(tmp_path) as cloud, cloud.session(cookies=True) as session:
        cloud.fail("login", status=200, text="<html>maintenance</html>")
        with pytest.raises(CloudResponseError, match="no form"):
            await async_login(session, EMAIL, PASSWORD)


@pytest.mark.parametrize(
    ("endpoint", "failure", "error"),
    [
        ("login", {"status": 503}, CloudConnectionError),
        ("login", {"status": 429, "headers": {"Retry-After": "30"}}, CloudThrottledError),
        ("authenticate", {"status": 500}, CloudConnectionError),
        ("authenticate", {"status": 429}, CloudThrottledError),
        ("token", {"status": 500}, CloudConnectionError),
        ("token", {"status": 404}, CloudRejectedError),
        ("token", {"status": 200, "json": {"refresh_token": "r"}}, CloudResponseError),  # no access token
        ("token", {"status": 200, "json": {"access_token": "a"}}, CloudResponseError),  # no refresh token
        ("token", {"status": 200, "text": "not json"}, CloudResponseError),
        # aiohttp sends a GET once more when the server closes the connection without an answer.
        ("login", {"drop": True, "times": 2}, CloudConnectionError),
        ("authenticate", {"drop": True}, CloudConnectionError),
        ("token", {"drop": True, "times": 2}, CloudConnectionError),
    ],
)
async def test_what_goes_wrong_on_the_way(
    tmp_path: Path, endpoint: str, failure: dict[str, object], error: type[Exception]
) -> None:
    async with serve(tmp_path) as cloud, cloud.session(cookies=True) as session:
        cloud.fail(endpoint, **failure)
        with pytest.raises(error):
            await async_login(session, EMAIL, PASSWORD)


async def test_a_cloud_that_does_not_answer_is_a_connection_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(grohe_cloud.http, "TIMEOUT", aiohttp.ClientTimeout(total=0.3))
    async with serve(tmp_path) as cloud, cloud.session(cookies=True) as session:
        cloud.fail("login", hang=True)
        with pytest.raises(CloudConnectionError, match="TimeoutError"):
            await async_login(session, EMAIL, PASSWORD)


async def test_the_password_is_not_in_any_error(tmp_path: Path) -> None:
    async with serve(tmp_path) as cloud, cloud.session(cookies=True) as session:
        cloud.fail("token", status=500, text=PASSWORD)
        with pytest.raises(CloudConnectionError) as raised:
            await async_login(session, EMAIL, PASSWORD)
    assert PASSWORD not in repr(raised.value) and EMAIL not in repr(raised.value)


@pytest.mark.parametrize(
    "action",
    [
        "https://evil.example/login-actions/authenticate",
        "http://idp2-apigw.cloud.grohe.com/v1/sso/auth/realms/idm-apigw/login-actions/authenticate",
        "https://idp2-apigw.cloud.grohe.com.evil.example/authenticate",
        "https://idp2-apigw.cloud.grohe.com@evil.example/authenticate",
        "https://idp2-apigw.cloud.grohe.com:8443/authenticate",
        "https://someone:secret@idp2-apigw.cloud.grohe.com/authenticate",
        "//evil.example/authenticate",
        "javascript:alert(1)",
    ],
    ids=["other host", "plain http", "suffix", "userinfo", "other port", "credentials", "no scheme", "no address"],
)
async def test_the_password_goes_only_to_the_grohe_server(tmp_path: Path, action: str) -> None:
    async with serve(tmp_path) as cloud, cloud.session(cookies=True) as session:
        cloud.form_action = action
        with pytest.raises(CloudResponseError, match="another server"):
            await async_login(session, EMAIL, PASSWORD)
        assert [seen.endpoint for seen in cloud.requests] == ["login"]  # nothing was posted


async def test_a_form_with_a_relative_action_is_posted_to_the_grohe_server(tmp_path: Path) -> None:
    async with serve(tmp_path) as cloud, cloud.session(cookies=True) as session:
        cloud.form_action = "/v1/sso/auth/realms/idm-apigw/login-actions/authenticate?session_code=a&amp;tab_id=b"
        tokens = await async_login(session, EMAIL, PASSWORD)
    assert tokens.refresh_token == "refresh-1" and cloud.count("authenticate") == 1


@pytest.mark.parametrize(
    "location",
    [
        "ondus://evil.example/v3/iot/oidc/token?code=c",
        "ondus://idp2-apigw.cloud.grohe.com@evil.example/v3/iot/oidc/token?code=c",
        "ondus://idp2-apigw.cloud.grohe.com:8443/v3/iot/oidc/token?code=c",
    ],
    ids=["other host", "userinfo", "other port"],
)
async def test_the_login_code_goes_only_to_the_grohe_server(tmp_path: Path, location: str) -> None:
    async with serve(tmp_path) as cloud, cloud.session(cookies=True) as session:
        cloud.token_location = location
        with pytest.raises(CloudResponseError, match="another server"):
            await async_login(session, EMAIL, PASSWORD)
        assert cloud.count("authenticate") == 1 and cloud.count("token") == 0
