"""The client: the tokens (a refresh token that works once and is replaced), the dashboard and the commands."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import aiohttp
import grohe_cloud.http
import pytest
from fake_cloud import APPLIANCE_ID, EMAIL, Failure, FakeCloud, blue_home, serve
from grohe_cloud import (
    Appliance,
    ApplianceNotFoundError,
    CloudAuthError,
    CloudConnectionError,
    CloudRejectedError,
    CloudResponseError,
    CloudThrottledError,
    GroheClient,
    Tokens,
    WaterType,
)

SEED = "refresh-seed"


class Clock:
    """A clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@asynccontextmanager
async def connected(
    tmp_path: Path, *, refresh_token: str | None = SEED, clock: Clock | None = None
) -> AsyncIterator[tuple[FakeCloud, GroheClient, list[Tokens]]]:
    """Run the stand-in with a client that starts from a refresh token of an earlier login."""
    stored: list[Tokens] = []
    async with serve(tmp_path) as cloud, cloud.session() as session:
        cloud.refresh_tokens[SEED] = EMAIL
        yield (
            cloud,
            GroheClient.from_refresh_token(
                session, refresh_token or "", on_tokens=stored.append, clock=clock or Clock()
            ),
            stored,
        )


async def appliance(client: GroheClient) -> Appliance:
    return await client.async_appliance(APPLIANCE_ID)


# -- the tokens ------------------------------------------------------------------------------------------


async def test_the_first_request_logs_in_with_the_refresh_token_and_hands_out_the_new_one(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, stored):
        assert (await client.async_dashboard())[1].appliance_id == APPLIANCE_ID
        assert cloud.count("refresh") == 1 and cloud.count("dashboard") == 1
        assert cloud.requests[0].body == {"refresh_token": SEED, "grant_type": "refresh_token"}
        assert cloud.requests[1].authorization == "Bearer access-1"
        # The cloud replaced the refresh token: the owner must keep the new one, as the old one is dead.
        assert [tokens.refresh_token for tokens in stored] == ["refresh-1"]
        assert SEED not in cloud.refresh_tokens and "refresh-1" in cloud.refresh_tokens


async def test_the_access_token_is_used_until_it_is_about_to_run_out(tmp_path: Path) -> None:
    clock = Clock()
    async with connected(tmp_path, clock=clock) as (cloud, client, stored):
        await client.async_dashboard()
        clock.now += 3600 - 61  # one minute before it runs out is still fine
        await client.async_dashboard()
        assert cloud.count("refresh") == 1
        clock.now += 2  # within a minute of the end: renewed in advance
        await client.async_dashboard()
        assert cloud.count("refresh") == 2
        assert cloud.requests[-1].authorization == "Bearer access-2"
        assert [tokens.refresh_token for tokens in stored] == ["refresh-1", "refresh-2"]


async def test_a_client_that_starts_with_a_login_does_not_refresh_at_once(tmp_path: Path) -> None:
    async with serve(tmp_path) as cloud, cloud.session() as session:
        cloud.access_tokens.add("from-the-login")
        client = GroheClient(session, Tokens("from-the-login", "r", 3600.0))
        await client.async_dashboard()
        assert cloud.count("refresh") == 0 and cloud.requests[0].authorization == "Bearer from-the-login"


async def test_many_requests_at_once_refresh_once(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, stored):
        await asyncio.gather(*(client.async_dashboard() for _ in range(8)))
        assert cloud.count("refresh") == 1 and cloud.count("dashboard") == 8
        assert len(stored) == 1


async def test_a_token_the_cloud_ended_is_renewed_once_and_the_request_repeated(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, stored):
        await client.async_dashboard()
        cloud.revoke_access_tokens()  # the client still thinks its token is good
        assert len(await client.async_dashboard()) == 2
        assert cloud.count("refresh") == 2 and cloud.count("dashboard") == 3
        assert [tokens.refresh_token for tokens in stored] == ["refresh-1", "refresh-2"]


async def test_a_403_that_says_the_token_is_invalid_is_handled_like_a_401(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        await client.async_dashboard()
        cloud.invalid_token = Failure(status=403, json={"errorCode": 403, "errorMessage": "Forbidden"})
        cloud.revoke_access_tokens()
        await client.async_dashboard()
        assert cloud.count("refresh") == 2


async def test_many_requests_with_an_ended_token_renew_it_once(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        await client.async_dashboard()
        cloud.revoke_access_tokens()
        await asyncio.gather(*(client.async_dashboard() for _ in range(6)))
        # Every request was refused once, but the refresh token works once: one renewal, not six.
        assert cloud.count("refresh") == 2


async def test_a_token_that_is_refused_again_after_a_renewal_is_an_auth_error(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        cloud.fail("dashboard", status=401, times=2)
        with pytest.raises(CloudAuthError):
            await client.async_dashboard()
        assert cloud.count("refresh") == 2 and cloud.count("dashboard") == 2  # one retry, no more


async def test_a_403_deny_is_throttling_and_is_not_a_login_problem(tmp_path: Path) -> None:
    deny = {"Message": "User is not authorized to perform: execute-api:Invoke with an explicit deny"}
    async with connected(tmp_path) as (cloud, client, _):
        cloud.fail("dashboard", status=403, json=deny, headers={"Retry-After": "120"})
        with pytest.raises(CloudThrottledError) as raised:
            await client.async_dashboard()
        assert raised.value.retry_after == 120.0
        assert cloud.count("refresh") == 1  # the token was not touched
        assert len(await client.async_dashboard()) == 2  # and works again afterwards


@pytest.mark.parametrize(
    ("header", "expected"),
    [("30", 30.0), ("0", 0.0), ("1.5", 1.5), ("99999", 3600.0), ("-5", None), ("Fri, 01 Jan 2027 00:00:00 GMT", None)],
)
async def test_a_429_is_throttling_with_the_wait_the_cloud_names(
    tmp_path: Path, header: str, expected: float | None
) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        cloud.fail("dashboard", status=429, headers={"Retry-After": header})
        with pytest.raises(CloudThrottledError) as raised:
            await client.async_dashboard()
        assert raised.value.retry_after == expected


async def test_a_429_without_a_wait(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        cloud.fail("dashboard", status=429)
        with pytest.raises(CloudThrottledError) as raised:
            await client.async_dashboard()
        assert raised.value.retry_after is None


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        ({"status": 500}, CloudConnectionError),
        ({"status": 502, "text": "<html>bad gateway</html>"}, CloudConnectionError),
        ({"status": 503}, CloudConnectionError),
        ({"status": 408}, CloudConnectionError),
        ({"status": 404}, CloudRejectedError),
        ({"status": 400, "json": {"message": "bad"}}, CloudRejectedError),
        ({"status": 200, "text": "not json"}, CloudResponseError),
        ({"status": 200, "json": [1, 2]}, CloudResponseError),
        ({"drop": True, "times": 2}, CloudConnectionError),
    ],
)
async def test_what_goes_wrong_with_the_dashboard(
    tmp_path: Path, failure: dict[str, Any], error: type[Exception]
) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        cloud.fail("dashboard", **failure)
        with pytest.raises(error):
            await client.async_dashboard()
        assert len(await client.async_dashboard()) == 2  # the client is fine afterwards


async def test_a_rejection_carries_the_status(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        cloud.fail("dashboard", status=418)
        with pytest.raises(CloudRejectedError) as raised:
            await client.async_dashboard()
        assert raised.value.status == 418


async def test_a_cloud_that_does_not_answer_is_a_connection_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(grohe_cloud.http, "TIMEOUT", aiohttp.ClientTimeout(total=0.3))
    async with connected(tmp_path) as (cloud, client, _):
        cloud.fail("dashboard", hang=True)
        with pytest.raises(CloudConnectionError, match="TimeoutError"):
            await client.async_dashboard()


# -- a refresh token that is no good -------------------------------------------------------------------------


async def test_a_refresh_token_the_cloud_no_longer_knows_is_an_auth_error(tmp_path: Path) -> None:
    async with connected(tmp_path, refresh_token="not-a-token") as (cloud, client, stored):
        with pytest.raises(CloudAuthError, match="no longer valid"):
            await client.async_dashboard()
        assert cloud.count("dashboard") == 0 and not stored


async def test_a_refresh_token_that_was_used_already_is_an_auth_error(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, _), cloud.session() as second:
        await client.async_dashboard()
        # Another client with the same old token, such as a restore of an old backup.
        with pytest.raises(CloudAuthError):
            await GroheClient.from_refresh_token(second, SEED).async_dashboard()


async def test_without_a_refresh_token_nothing_is_sent(tmp_path: Path) -> None:
    async with connected(tmp_path, refresh_token="") as (cloud, client, _):
        with pytest.raises(CloudAuthError, match="log in again"):
            await client.async_dashboard()
        assert cloud.requests == []


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        ({"status": 401}, CloudAuthError),
        ({"status": 400, "json": {"error": "invalid_grant"}}, CloudAuthError),
        ({"status": 403, "json": {"errorCode": 403, "errorMessage": "invalid token"}}, CloudAuthError),
        ({"status": 403, "json": {"Message": "explicit deny"}}, CloudThrottledError),
        ({"status": 429, "headers": {"Retry-After": "60"}}, CloudThrottledError),
        ({"status": 500}, CloudConnectionError),
        ({"status": 404}, CloudRejectedError),
        ({"status": 200, "text": "garbage"}, CloudResponseError),
        ({"status": 200, "json": {"nothing": "useful"}}, CloudResponseError),
        ({"drop": True}, CloudConnectionError),
    ],
)
async def test_what_goes_wrong_with_the_refresh(
    tmp_path: Path, failure: dict[str, Any], error: type[Exception]
) -> None:
    async with connected(tmp_path) as (cloud, client, stored):
        cloud.fail("refresh", **failure)
        with pytest.raises(error):
            await client.async_dashboard()
        assert cloud.count("dashboard") == 0 and not stored
        # A refresh that did not come through leaves the refresh token as it was: the next request can use it.
        if error is not CloudAuthError:
            assert len(await client.async_dashboard()) == 2


async def test_a_refresh_that_rotates_no_token_keeps_the_old_one(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, stored):
        cloud.fail("refresh", status=200, json={"access_token": "kept", "expires_in": 60})
        cloud.access_tokens.add("kept")
        await client.async_dashboard()
        assert [tokens.refresh_token for tokens in stored] == [SEED]


async def test_a_failing_store_does_not_break_the_request(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    def broken(_: Tokens) -> None:
        raise RuntimeError("disk full")

    async with serve(tmp_path) as cloud, cloud.session() as session:
        cloud.refresh_tokens[SEED] = EMAIL
        client = GroheClient.from_refresh_token(session, SEED, on_tokens=broken)
        with caplog.at_level(logging.ERROR):
            assert len(await client.async_dashboard()) == 2
        assert "could not be stored" in caplog.text and "refresh-1" not in caplog.text


# -- the dashboard ------------------------------------------------------------------------------------------------


async def test_the_dashboard_lists_the_appliances(tmp_path: Path) -> None:
    async with connected(tmp_path) as (_, client, _):
        found = await appliance(client)
        assert (found.name, found.type, found.online, found.remaining_filter, found.remaining_co2) == (
            "Kitchen tap",
            104,
            True,
            80.0,
            60.0,
        )
        assert [item.type for item in await client.async_dashboard()] == [101, 104]


async def test_an_appliance_that_is_not_on_the_account(tmp_path: Path) -> None:
    async with connected(tmp_path) as (_, client, _):
        with pytest.raises(ApplianceNotFoundError):
            await client.async_appliance("someone-else")


# -- the commands -----------------------------------------------------------------------------------------------------


async def test_a_dispense_command(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        await client.async_dispense(await appliance(client), 250, WaterType.SPARKLING)
        sent = cloud.requests[-1]
        assert sent.raw_path == "/v3/iot/locations/location-1/rooms/room-1/appliances/appliance-1/command"
        assert sent.body == {"type": 104, "command": {"tap_type": 3, "tap_amount": 250}}
        assert sent.authorization == "Bearer access-1"
        assert cloud.commands() == [sent.body]


@pytest.mark.parametrize(
    ("water_type", "tap_type"), [(WaterType.STILL, 1), (WaterType.MEDIUM, 2), (WaterType.SPARKLING, 3)]
)
async def test_the_tap_types(tmp_path: Path, water_type: WaterType, tap_type: int) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        await client.async_dispense(await appliance(client), 100, water_type)
        assert cloud.requests[-1].body["command"] == {"tap_type": tap_type, "tap_amount": 100}


async def test_the_type_of_the_command_is_the_type_of_the_appliance(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        found = await appliance(client)
        other = dataclasses.replace(found, type=105)
        with pytest.raises(CloudRejectedError):  # the stand-in checks it, as the cloud does
            await client.async_dispense(other, 100, WaterType.STILL)
        assert cloud.requests[-1].body["type"] == 105


@pytest.mark.parametrize("status", [200, 201, 202, 204])
async def test_any_success_status_means_the_command_was_taken(tmp_path: Path, status: int) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        cloud.fail("command", status=status)
        await client.async_dispense(await appliance(client), 100, WaterType.STILL)


async def test_a_command_asks_for_a_measurement(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        before = await appliance(client)
        await client.async_request_measurement(before)
        assert cloud.requests[-1].body == {"type": 104, "command": {"get_current_measurement": True}}
        after = await appliance(client)
        assert after.measured_at > before.measured_at and after.remaining_filter == 79.0
        assert cloud.commands() == []  # a measurement request is not a dispense


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        ({"status": 404}, CloudRejectedError),
        ({"status": 400}, CloudRejectedError),
        ({"status": 429, "headers": {"Retry-After": "10"}}, CloudThrottledError),
        ({"status": 403, "json": {"Message": "explicit deny"}}, CloudThrottledError),
        ({"status": 500}, CloudConnectionError),
        ({"drop": True}, CloudConnectionError),
    ],
)
async def test_what_goes_wrong_with_a_command(tmp_path: Path, failure: dict[str, Any], error: type[Exception]) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        found = await appliance(client)
        cloud.fail("command", **failure)
        with pytest.raises(error):
            await client.async_dispense(found, 100, WaterType.STILL)
        # A command is never sent twice by the client: whether the tap got the first one is not known.
        assert cloud.count("command") == 1


async def test_a_command_with_an_ended_token_is_sent_again_after_the_renewal(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        found = await appliance(client)
        cloud.revoke_access_tokens()
        await client.async_dispense(found, 100, WaterType.STILL)
        # The first was refused for its token, so the tap cannot have got it; the second reached it.
        assert cloud.count("command") == 2 and len(cloud.commands()) == 2
        assert cloud.requests[-1].authorization == "Bearer access-2"


async def test_commands_go_out_one_at_a_time(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        found = await appliance(client)
        cloud.command_delay = 0.05
        await asyncio.gather(*(client.async_dispense(found, 100 + i, WaterType.STILL) for i in range(4)))
        assert cloud.max_running_commands == 1
        assert [body["command"]["tap_amount"] for body in cloud.commands()] == [100, 101, 102, 103]


async def test_a_failed_command_does_not_hold_up_the_next(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        found = await appliance(client)
        cloud.fail("command", status=500)
        with pytest.raises(CloudConnectionError):
            await client.async_dispense(found, 100, WaterType.STILL)
        await client.async_dispense(found, 100, WaterType.STILL)
        assert cloud.count("command") == 2


async def test_a_cancelled_command_releases_the_next(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        found = await appliance(client)
        cloud.command_delay = 10
        first = asyncio.create_task(client.async_dispense(found, 100, WaterType.STILL))
        while not cloud.running_commands:
            await asyncio.sleep(0.01)
        first.cancel()
        cloud.command_delay = 0
        await client.async_dispense(found, 200, WaterType.STILL)
        with pytest.raises(asyncio.CancelledError):
            await first


async def test_a_precondition_that_raises_stops_the_command_and_gives_the_next_its_turn(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        found = await appliance(client)

        def refuse() -> None:
            raise RuntimeError("not now")

        with pytest.raises(RuntimeError, match="not now"):
            await client.async_dispense(found, 100, WaterType.STILL, precondition=refuse)
        assert cloud.count("command") == 0  # nothing was sent for it
        await client.async_dispense(found, 200, WaterType.STILL)  # and the turn was given up
        assert [body["command"]["tap_amount"] for body in cloud.commands()] == [200]


async def test_the_precondition_is_checked_when_the_turn_comes(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        found = await appliance(client)
        cloud.command_gate = asyncio.Event()
        checked: list[int] = []
        allowed = True

        def check() -> None:
            checked.append(1)
            if not allowed:
                raise RuntimeError("no longer allowed")

        first = asyncio.create_task(client.async_dispense(found, 100, WaterType.STILL, precondition=check))
        await asyncio.wait_for(cloud.command_arrived.wait(), 10)  # the first is in the cloud and holds the turn
        second = asyncio.create_task(client.async_dispense(found, 200, WaterType.STILL, precondition=check))
        measurement = asyncio.create_task(client.async_request_measurement(found))  # has no precondition
        await asyncio.sleep(0.05)  # both are waiting for their turn now
        assert len(checked) == 1  # so nothing was checked for them yet
        allowed = False  # the situation changes while they wait
        cloud.command_gate.set()
        assert await first == 201
        with pytest.raises(RuntimeError, match="no longer allowed"):
            await second
        assert await measurement == 201  # the one behind a stopped command still gets its turn
        assert [body["command"]["tap_amount"] for body in cloud.commands()] == [100]
        assert cloud.count("command") == 2  # the pour and the measurement request


async def test_ids_in_the_path_are_quoted(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        odd = Appliance("a/b?c", "l/../x", "r#1", 104, "Odd")
        with pytest.raises(CloudRejectedError):
            await client.async_dispense(odd, 100, WaterType.STILL)
        assert cloud.requests[-1].raw_path == ("/v3/iot/locations/l%2F..%2Fx/rooms/r%231/appliances/a%2Fb%3Fc/command")


async def test_the_other_appliance_of_the_account_is_not_touched(tmp_path: Path) -> None:
    async with connected(tmp_path) as (cloud, client, _):
        cloud.appliances.append(blue_home("appliance-2", "Office tap"))
        office = await client.async_appliance("appliance-2")
        await client.async_dispense(office, 300, WaterType.MEDIUM)
        assert cloud.requests[-1].raw_path.endswith("/appliances/appliance-2/command")
