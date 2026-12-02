"""The session: connect on demand, one command at a time, release the tap afterwards."""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any

import pytest
from bluelink import (
    ConnectError,
    ConnectionLostError,
    Credentials,
    CredentialsError,
    DeviceNotFoundError,
    NoResponseError,
    Session,
    SessionOptions,
    WaterType,
)
from fake_tap import KEY, NOW, USER_ID, FakeTap

FAST = SessionOptions(response_timeout=0.2, idle_disconnect=0.05, dispense_margin=0.0)
DEVICE = object()


def session_for(tap: FakeTap, *, key: str = KEY, device: Any = DEVICE, **options: Any) -> Session:
    opts = dataclasses.replace(FAST, **options)
    return Session(
        "Kitchen", lambda: device, Credentials(USER_ID, key), connect=tap.connect, options=opts, clock=lambda: NOW
    )


async def test_dispense_connects_sends_one_signed_command_and_returns_the_answer() -> None:
    tap = FakeTap()
    session = session_for(tap)
    response = await session.dispense(300, WaterType.STILL)
    assert response.success and response.timestamp == NOW
    assert tap.connects == 1 and len(tap.received) == 1
    assert tap.received[0].startswith(f"{USER_ID}:{NOW}:300:1:")
    await session.close()


async def test_stop_sends_amount_zero_taste_zero() -> None:
    tap = FakeTap()
    session = session_for(tap)
    assert (await session.stop()).success
    assert tap.received[0].startswith(f"{USER_ID}:{NOW}:0:0:")
    await session.close()


async def test_a_wrong_key_comes_back_as_invalid_hmac() -> None:
    tap = FakeTap(key=b"another key")
    session = session_for(tap)
    response = await session.stop()
    assert response.name == "invalid_hmac" and not response.success
    await session.close()


async def test_the_link_is_released_after_a_stop() -> None:
    tap = FakeTap()
    session = session_for(tap)
    await session.stop()
    assert session.connected
    await asyncio.sleep(0.1)
    assert not session.connected and tap.disconnects == 1


async def test_the_link_is_held_for_the_pour_so_that_stop_needs_no_new_connection() -> None:
    tap = FakeTap()
    session = session_for(tap, dispense_margin=0.3)
    await session.dispense(100, WaterType.STILL)
    await asyncio.sleep(0.1)
    assert session.connected
    await session.stop()  # the stop uses the same connection
    assert tap.connects == 1
    # A stop does not cut the pour's deadline short, but the link goes once that has passed.
    await asyncio.sleep(0.05)
    assert session.connected
    await session.close()
    assert not session.connected


async def test_commands_wait_for_each_other() -> None:
    tap = FakeTap(answer_delay=0.05)
    session = session_for(tap)
    first, second = await asyncio.gather(session.stop(), session.dispense(200, WaterType.MEDIUM))
    assert first.success and second.success
    assert tap.connects == 1 and len(tap.received) == 2
    await session.close()


async def test_a_tap_out_of_reach_is_not_found() -> None:
    tap = FakeTap()
    session = session_for(tap, device=None)
    with pytest.raises(DeviceNotFoundError):
        await session.stop()
    assert tap.connects == 0


async def test_a_refused_connection_says_so() -> None:
    tap = FakeTap(refuse_connect=True)
    session = session_for(tap)
    with pytest.raises(ConnectError):
        await session.stop()
    assert session.counters.connect_failures == 1


async def test_no_answer_releases_the_link() -> None:
    tap = FakeTap(answers=False)
    session = session_for(tap)
    with pytest.raises(NoResponseError):
        await session.stop()
    assert not session.connected and session.counters.no_response == 1


async def test_a_link_that_breaks_during_the_write() -> None:
    tap = FakeTap(break_on_write=True)
    session = session_for(tap)
    with pytest.raises(ConnectionLostError):
        await session.stop()
    assert not session.connected


async def test_a_link_that_breaks_while_waiting_for_the_answer() -> None:
    tap = FakeTap(answer_delay=0.1)
    session = session_for(tap)
    task = asyncio.create_task(session.stop())
    await asyncio.sleep(0.02)
    tap.drop()
    with pytest.raises(ConnectionLostError):
        await task


async def test_the_next_command_reconnects_after_the_tap_dropped_the_link() -> None:
    tap = FakeTap()
    session = session_for(tap, idle_disconnect=10.0)
    await session.stop()
    tap.drop()
    assert not session.connected
    assert (await session.stop()).success
    assert tap.connects == 2
    await session.close()


async def test_a_key_that_is_not_base64_never_reaches_the_tap() -> None:
    tap = FakeTap()
    session = session_for(tap, key="%%%")
    with pytest.raises(CredentialsError):
        await session.stop()
    assert tap.connects == 0


async def test_a_wrong_amount_never_reaches_the_tap() -> None:
    tap = FakeTap()
    session = session_for(tap)
    with pytest.raises(ValueError, match="amount"):
        await session.dispense(5000, WaterType.STILL)
    assert tap.connects == 0


async def test_notifications_in_another_format_are_ignored() -> None:
    tap = FakeTap(answers=False)
    session = session_for(tap)
    task = asyncio.create_task(session.stop())
    await asyncio.sleep(0.02)
    assert tap.client is not None and tap.client.notify is not None
    tap.client.notify(None, bytearray(b"\x01\x02"))
    tap.client.notify(None, bytearray(f"{NOW}:0".encode()))
    assert (await task).success
    assert session.counters.unparsed_notifications == 1
    await session.close()


async def test_connection_changes_are_reported() -> None:
    tap = FakeTap()
    session = session_for(tap)
    changes: list[bool] = []
    session.on_change = lambda: changes.append(session.connected)
    await session.stop()
    await session.release()
    assert changes == [True, False]


async def test_a_closed_session_sends_nothing() -> None:
    tap = FakeTap()
    session = session_for(tap)
    await session.close()
    with pytest.raises(ConnectionLostError):
        await session.stop()
    assert tap.connects == 0


async def test_diagnostics_hold_no_secrets() -> None:
    tap = FakeTap()
    session = session_for(tap)
    await session.dispense(100, WaterType.SPARKLING)
    text = repr(session.diagnostics())
    assert USER_ID not in text and KEY not in text
    assert session.diagnostics()["responses_by_code"] == {"success": 1}
    await session.close()
