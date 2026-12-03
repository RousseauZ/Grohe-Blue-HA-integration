"""The session: connect on demand, one command at a time, release the tap afterwards."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import gc
from collections.abc import Awaitable, Iterator
from typing import Any

import pytest
from bluelink import (
    BusyError,
    ConnectError,
    ConnectionLostError,
    Credentials,
    CredentialsError,
    DeviceNotFoundError,
    NoResponseError,
    Session,
    SessionOptions,
    StillPouringError,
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


@contextlib.contextmanager
def loop_reports() -> Iterator[list[str]]:
    """Collect what reaches the event loop's exception handler, such as an error that nobody took."""
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()
    reported: list[str] = []
    loop.set_exception_handler(lambda _loop, context: reported.append(context["message"]))
    try:
        yield reported
    finally:
        loop.set_exception_handler(previous)


async def cancel_after(delay: float, command: Awaitable[Any]) -> None:
    """Start a command and cancel it after a while, as a stopped automation does; it must not be done by then."""
    task = asyncio.ensure_future(command)
    await asyncio.sleep(delay)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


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
    assert session.connected and session.pouring
    await session.stop()  # the stop uses the same connection
    assert tap.connects == 1 and not session.pouring
    # Nothing pours any more: the link goes after the short wait of a stop, not at the end of the pour.
    await asyncio.sleep(0.1)
    assert not session.connected and tap.disconnects == 1


async def test_a_refused_stop_keeps_the_link_for_the_pour() -> None:
    tap = FakeTap()
    session = session_for(tap, dispense_margin=0.3)
    await session.dispense(100, WaterType.STILL)
    tap.forced_code = 4
    assert not (await session.stop()).success
    await asyncio.sleep(0.1)
    assert session.connected and session.pouring
    await session.close()


async def test_a_stop_waits_for_the_command_before_it() -> None:
    tap = FakeTap(answer_delay=0.05)
    session = session_for(tap)
    first, second = await asyncio.gather(session.dispense(200, WaterType.MEDIUM), session.stop())
    assert first.success and second.success
    assert tap.connects == 1 and [text.split(":")[2] for text in tap.received] == ["200", "0"]
    await session.close()


async def test_a_dispense_while_another_command_is_on_its_way_is_refused_not_queued() -> None:
    tap = FakeTap(connect_delay=0.05)
    session = session_for(tap)
    first = asyncio.create_task(session.stop())
    await asyncio.sleep(0)
    with pytest.raises(BusyError):
        await session.dispense(300, WaterType.SPARKLING)
    assert (await first).success
    assert [text.split(":")[2] for text in tap.received] == ["0"]
    assert session.counters.refused_busy == 1
    await session.close()


async def test_no_dispense_while_the_last_one_pours_but_a_stop_ends_the_pour() -> None:
    tap = FakeTap()
    session = session_for(tap)
    await session.dispense(100, WaterType.STILL)
    with pytest.raises(StillPouringError):
        await session.dispense(100, WaterType.SPARKLING)
    assert (await session.stop()).success
    assert (await session.dispense(100, WaterType.SPARKLING)).success
    assert [text.split(":")[2:4] for text in tap.received] == [["100", "1"], ["0", "0"], ["100", "3"]]
    await session.close()


async def test_a_lost_link_forgets_the_pour_as_the_reference_does() -> None:
    tap = FakeTap()
    session = session_for(tap, dispense_margin=0.3)
    await session.dispense(100, WaterType.STILL)
    assert session.pouring
    tap.drop()
    assert not session.pouring and not session.connected
    assert (await session.dispense(100, WaterType.SPARKLING)).success
    assert tap.connects == 2
    await session.close()


async def test_a_link_lost_right_after_the_answer_forgets_the_pour() -> None:
    # The answer and the lost link can come in one batch, before the command takes the answer in.
    tap = FakeTap(drop_after_answer=True)
    session = session_for(tap, dispense_margin=0.3)
    assert (await session.dispense(1000, WaterType.STILL)).success
    assert not session.connected and not session.pouring
    tap.drop_after_answer = False
    assert (await session.dispense(100, WaterType.SPARKLING)).success
    assert tap.connects == 2
    await session.close()


async def test_giving_up_the_link_forgets_the_pour_too() -> None:
    tap = FakeTap()
    session = session_for(tap, dispense_margin=0.3)
    await session.dispense(100, WaterType.STILL)
    tap.answers = False
    with pytest.raises(NoResponseError):
        await session.stop()
    assert not session.connected and not session.pouring
    tap.answers = True
    assert (await session.dispense(100, WaterType.SPARKLING)).success
    await session.close()


async def test_a_refused_dispense_does_not_pour() -> None:
    tap = FakeTap(forced_code=3)
    session = session_for(tap)
    assert not (await session.dispense(100, WaterType.STILL)).success
    assert not session.pouring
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
    assert session.counters.connection_lost == 1


async def test_a_link_lost_during_the_write_leaves_no_unseen_error_and_counts_once() -> None:
    tap = FakeTap(break_on_write=True)
    session = session_for(tap)
    with loop_reports() as unseen:
        with pytest.raises(ConnectionLostError):
            await session.stop()
        gc.collect()
        await asyncio.sleep(0)
    assert unseen == []
    assert session.counters.connection_lost == 1


@pytest.mark.parametrize(
    ("command", "ending"),
    [
        ("stop", "short_wait"),
        ("stop", "lost_link"),
        ("stop", "release"),
        ("stop", "close"),
        ("dispense", "lost_link"),
        ("dispense", "close"),
    ],
)
async def test_a_cancelled_command_that_gets_no_answer_leaves_no_unseen_error(command: str, ending: str) -> None:
    # Its caller went away while it waited, and the link then goes without an answer. The error that ends
    # the wait must not reach the loop as unhandled, as it did through asyncio.shield on Python 3.14
    # (on Python 3.13 this passes either way).
    tap = FakeTap(answers=False)
    session = session_for(tap, response_timeout=1.0)
    with loop_reports() as unseen:
        await cancel_after(0.02, session.stop() if command == "stop" else session.dispense(100, WaterType.STILL))
        if ending == "short_wait":
            await asyncio.sleep(0.1)  # a stop's short wait (0.05 s) passes, and the link with it
        elif ending == "lost_link":
            tap.drop()
        elif ending == "release":
            await session.release()
        await session.close()
        gc.collect()
        await asyncio.sleep(0)
    assert unseen == []
    assert session.counters.cancelled == 1 and not session.connected


async def test_a_command_cancelled_while_waiting_for_its_answer_still_lets_go_of_the_tap() -> None:
    tap = FakeTap(answer_delay=0.1)
    session = session_for(tap)
    task = asyncio.create_task(session.stop())
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert session.counters.cancelled == 1
    await asyncio.sleep(0.25)  # the answer after 0.1 s, then the wait after a stop
    assert not session.connected and tap.disconnects == 1


async def test_the_late_answer_of_a_cancelled_command_is_not_taken_for_the_next_one() -> None:
    tap = FakeTap(answer_delay=0.1)
    session = session_for(tap, idle_disconnect=1.0)
    task = asyncio.create_task(session.stop())
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    tap.forced_code = 4  # the tap refuses what comes next; the cancelled stop was answered "success"
    response = await session.stop()
    assert response.code == 4 and tap.connects == 1
    assert session.counters.responses_by_code == {"success": 1, "appliance_internal_error": 1}
    await session.close()


async def test_a_dispense_cancelled_after_it_was_sent_keeps_the_link_for_its_pour() -> None:
    tap = FakeTap(answer_delay=0.05)
    session = session_for(tap, dispense_margin=0.3)
    task = asyncio.create_task(session.dispense(100, WaterType.STILL))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.1)  # its answer came: the tap pours
    assert session.connected and session.pouring
    with pytest.raises(StillPouringError):
        await session.dispense(100, WaterType.STILL)
    assert (await session.stop()).success
    await session.close()


async def test_a_cancelled_dispense_whose_answer_is_slow_keeps_the_link_and_refuses_another() -> None:
    tap = FakeTap(answer_delay=0.15)
    session = session_for(tap, dispense_margin=0.3)
    task = asyncio.create_task(session.dispense(100, WaterType.STILL))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.1)  # past the short wait, before the answer
    assert session.connected and session.pouring
    with pytest.raises(BusyError) as raised:  # its answer may still come
        await session.dispense(100, WaterType.SPARKLING)
    assert raised.type is BusyError
    await asyncio.sleep(0.1)  # the answer came: the tap pours
    assert session.connected and session.pouring
    with pytest.raises(StillPouringError):
        await session.dispense(100, WaterType.SPARKLING)
    assert len(tap.received) == 1
    await session.close()


async def test_a_cancelled_dispense_that_the_tap_refuses_lets_go_after_the_short_wait() -> None:
    tap = FakeTap(answer_delay=0.05, forced_code=3)
    session = session_for(tap, dispense_margin=0.3)
    task = asyncio.create_task(session.dispense(100, WaterType.STILL))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.2)  # the refusal at 0.05 s, then the short wait of 0.05 s
    assert not session.pouring and not session.connected and tap.disconnects == 1


async def test_a_dispense_is_refused_while_the_answer_to_a_cancelled_stop_may_still_come() -> None:
    tap = FakeTap(answers=False)
    session = session_for(tap, response_timeout=0.3, idle_disconnect=1.0)
    task = asyncio.create_task(session.stop())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(BusyError) as raised:
        await session.dispense(100, WaterType.STILL)
    assert raised.type is BusyError and session.counters.refused_busy == 1
    assert [text.split(":")[2] for text in tap.received] == ["0"]
    await session.close()


async def test_a_command_waiting_for_a_late_answer_is_not_sent_once_the_session_closes() -> None:
    tap = FakeTap(answers=False)
    session = session_for(tap, response_timeout=0.3, idle_disconnect=1.0)
    first = asyncio.create_task(session.stop())
    await asyncio.sleep(0.05)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    waiting = asyncio.create_task(session.stop())  # a stop is not refused: it waits for that answer
    await asyncio.sleep(0.05)
    await session.close()
    with pytest.raises(ConnectionLostError):
        await waiting
    assert [text.split(":")[2] for text in tap.received] == ["0"]
    assert not session.connected


async def test_the_link_gets_a_deadline_when_a_waiting_command_goes_away() -> None:
    tap = FakeTap()
    session = session_for(tap)
    await session.stop()
    # Something holds the lock while the short wait passes, so the release waits in line for it.
    await session._lock.acquire()
    await asyncio.sleep(0.1)
    waiting = asyncio.create_task(session.stop())  # counted, and in line behind the release
    await asyncio.sleep(0)
    session._lock.release()
    await asyncio.sleep(0)  # the release sees a command waiting, and leaves the link to it
    waiting.cancel()  # the command goes away before it runs
    with pytest.raises(asyncio.CancelledError):
        await waiting
    await asyncio.sleep(0.1)
    assert not session.connected and tap.disconnects == 1


async def test_close_waits_for_a_disconnect_it_started() -> None:
    tap = FakeTap(subscribe_delay=0.05, disconnect_delay=0.05)
    session = session_for(tap)
    task = asyncio.create_task(session.stop())
    await asyncio.sleep(0.01)  # connected, subscribing
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await session.close()
    assert tap.disconnects == 1


async def test_a_connect_limit_while_the_services_are_looked_up_again_leaves_no_connection_behind() -> None:
    tap = FakeTap(stale_cache=True, clear_cache_delay=0.2)
    session = session_for(tap, connect_timeout=0.1)
    with pytest.raises(ConnectError):
        await session.stop()
    await session.close()
    assert tap.connects == 1 and tap.disconnects == 1


async def test_a_command_cancelled_while_the_services_are_looked_up_again_leaves_no_connection_behind() -> None:
    tap = FakeTap(stale_cache=True, clear_cache_delay=0.2)
    session = session_for(tap)
    task = asyncio.create_task(session.stop())
    await asyncio.sleep(0.05)  # connected; the stored services lack the characteristic and are being cleared
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.01)
    assert tap.connects == 1 and tap.disconnects == 1 and not session.connected
    await session.close()


async def test_the_next_command_waits_until_a_connection_given_up_is_gone() -> None:
    # Letting go of a connection takes a moment, and the tap takes one connection at a time.
    tap = FakeTap(subscribe_delay=0.05, disconnect_delay=0.05)
    session = session_for(tap)
    await cancel_after(0.01, session.stop())  # connected, subscribing: that connection is let go
    assert (await session.stop()).success
    assert tap.connects == 2 and tap.disconnects == 1
    await session.close()


async def test_the_next_command_waits_until_a_connection_with_stale_services_is_gone() -> None:
    tap = FakeTap(stale_cache=True, clear_cache_delay=0.2, disconnect_delay=0.05)
    session = session_for(tap)
    await cancel_after(0.05, session.stop())  # the stored services are being cleared: that connection is let go
    assert (await session.stop()).success  # clears them once more, and connects again
    assert tap.cache_clears == 1 and tap.connects == 3 and tap.disconnects == 2
    await session.close()


async def test_a_retry_after_the_connect_limit_waits_until_the_connection_given_up_is_gone() -> None:
    tap = FakeTap(stale_cache=True, clear_cache_delay=0.5, disconnect_delay=0.05)
    session = session_for(tap, connect_timeout=0.3)
    with pytest.raises(ConnectError):
        await session.stop()  # out of time while the stored services are cleared
    tap.clear_cache_delay = 0.0
    assert (await session.stop()).success  # pressed again at once
    assert tap.connects == 3 and tap.disconnects == 2
    await session.close()


async def test_a_command_that_goes_away_while_waiting_does_not_stop_the_disconnect() -> None:
    tap = FakeTap(subscribe_delay=0.05, disconnect_delay=0.2)
    session = session_for(tap)
    await cancel_after(0.01, session.stop())  # that connection is let go, which takes 0.2 s
    await cancel_after(0.05, session.stop())  # waits for that, and goes away meanwhile
    await asyncio.sleep(0.2)
    assert tap.connects == 1 and tap.disconnects == 1
    await session.close()


async def test_a_command_that_goes_away_while_the_session_lets_go_does_not_stop_the_disconnect() -> None:
    tap = FakeTap(answers=False, disconnect_delay=0.2)
    session = session_for(tap, response_timeout=0.1)
    changes: list[bool] = []
    session.on_change = lambda: changes.append(session.connected)
    await cancel_after(0.15, session.stop())  # no answer within 0.1 s: the session lets go, which takes 0.2 s
    assert not session.connected
    # Reported although the command went away: the "Connected" sensor goes off. The disconnect's own
    # callback, when it comes, is ignored as news of an earlier connection.
    assert changes == [True, False]
    tap.answers = True
    assert (await session.stop()).success  # waits for that disconnect, then connects
    assert tap.connects == 2 and tap.disconnects == 1
    await session.close()


async def test_a_command_that_goes_away_while_stale_services_are_let_go_does_not_stop_the_disconnect() -> None:
    tap = FakeTap(stale_cache=True, disconnect_delay=0.2)
    session = session_for(tap)
    await cancel_after(0.05, session.stop())  # the services are cleared; the disconnect after that takes 0.2 s
    assert tap.cache_clears == 1 and tap.disconnects == 0
    assert (await session.stop()).success  # waits for that disconnect, then connects
    assert tap.connects == 2 and tap.disconnects == 1
    await session.close()


async def test_a_connect_limit_while_stale_services_are_let_go_does_not_stop_the_disconnect() -> None:
    tap = FakeTap(stale_cache=True, disconnect_delay=0.5)
    session = session_for(tap, connect_timeout=0.3)
    with pytest.raises(ConnectError):
        await session.stop()  # out of time while the connection with stale services is let go
    assert (await session.stop()).success  # pressed again at once
    assert tap.connects == 2 and tap.disconnects == 1
    await session.close()


async def test_a_command_that_goes_away_after_the_session_closed_does_not_stop_the_disconnect() -> None:
    tap = FakeTap(connect_delay=0.05, disconnect_delay=0.2)
    session = session_for(tap)
    task = asyncio.create_task(session.stop())
    await asyncio.sleep(0.01)  # connecting
    closing = asyncio.create_task(session.close())
    await asyncio.sleep(0.09)  # connected after the close: the session lets go, which takes 0.2 s
    assert tap.connects == 1 and tap.disconnects == 0 and not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await closing  # waits for that disconnect
    assert tap.disconnects == 1 and tap.client is not None and not tap.client.is_connected


async def give_up_a_connection(how: str) -> tuple[FakeTap, Session]:
    """Leave a connection that the session gave up, still on its way out: letting go takes 0.2 s."""
    if how == "cancelled_while_subscribing":
        tap = FakeTap(subscribe_delay=0.05, disconnect_delay=0.2)
        session = session_for(tap)
        await cancel_after(0.01, session.stop())
    elif how == "out_of_time_while_subscribing":
        tap = FakeTap(subscribe_delay=0.5, disconnect_delay=0.2)
        session = session_for(tap, connect_timeout=0.1)
        with pytest.raises(ConnectError):
            await session.stop()
        tap.subscribe_delay = 0.0
    elif how == "cancelled_while_stale_services_are_let_go":
        tap = FakeTap(stale_cache=True, disconnect_delay=0.2)
        session = session_for(tap)
        await cancel_after(0.05, session.stop())
    elif how == "cancelled_after_no_answer":
        tap = FakeTap(answers=False, disconnect_delay=0.2)
        session = session_for(tap, response_timeout=0.1)
        await cancel_after(0.15, session.stop())
        tap.answers = True
    else:
        raise ValueError(how)
    assert tap.client is not None and tap.client.is_connected and not session.connected
    return tap, session


@pytest.mark.parametrize(
    "how",
    [
        "cancelled_while_subscribing",
        "out_of_time_while_subscribing",
        "cancelled_while_stale_services_are_let_go",
        "cancelled_after_no_answer",
    ],
)
async def test_a_release_returns_once_a_connection_given_up_is_gone(how: str) -> None:
    # The check of a new key connects with a session of its own right after the integration's session
    # lets go (config_flow._async_check), and the tap takes one connection at a time.
    tap, session = await give_up_a_connection(how)
    await session.release()
    assert tap.client is not None and not tap.client.is_connected
    check = session_for(tap)
    assert (await check.stop()).success
    assert tap.connects == 2 and tap.disconnects == 1
    await check.close()
    await session.close()


async def test_a_command_cancelled_while_connecting_leaves_no_connection_behind() -> None:
    tap = FakeTap(subscribe_delay=0.1)
    session = session_for(tap)
    task = asyncio.create_task(session.stop())
    await asyncio.sleep(0.02)  # connected, subscribing to the answers
    assert tap.connects == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.01)
    assert tap.disconnects == 1 and not session.connected
    await session.close()


async def test_a_connection_that_takes_too_long_is_given_up_and_nothing_is_sent() -> None:
    tap = FakeTap(connect_delay=0.5)
    session = session_for(tap, connect_timeout=0.1)
    with pytest.raises(ConnectError):
        await session.dispense(100, WaterType.STILL)
    assert tap.received == [] and session.counters.connect_failures == 1
    await session.close()


async def test_commands_waiting_when_the_session_closes_are_not_sent() -> None:
    tap = FakeTap(connect_delay=0.05)
    session = session_for(tap)
    first = asyncio.create_task(session.dispense(100, WaterType.STILL))
    second = asyncio.create_task(session.stop())
    await asyncio.sleep(0.01)
    await session.close()
    results = await asyncio.gather(first, second, return_exceptions=True)
    assert all(isinstance(result, ConnectionLostError) for result in results), results
    assert tap.received == [] and not session.connected


async def test_stale_stored_services_are_dropped_and_looked_up_again() -> None:
    tap = FakeTap(stale_cache=True)
    session = session_for(tap)
    assert (await session.stop()).success
    assert tap.cache_clears == 1 and tap.connects == 2 and tap.disconnects == 1
    assert session.counters.services_forgotten == 1
    await session.close()


async def test_a_device_without_the_characteristic_is_not_kept_connected() -> None:
    tap = FakeTap(lacks_characteristic=True)
    session = session_for(tap)
    with pytest.raises(ConnectError):
        await session.stop()
    assert tap.connects == 2 and tap.disconnects == 2 and tap.received == []
    assert not session.connected


async def test_a_late_disconnect_callback_of_an_earlier_connection_changes_nothing() -> None:
    tap = FakeTap()
    session = session_for(tap, idle_disconnect=10.0)
    await session.stop()
    earlier = tap.client
    assert earlier is not None
    tap.drop()
    await session.stop()  # over a new connection
    assert tap.connects == 2 and session.connected
    earlier.on_disconnect()  # the earlier connection reports its end once more
    assert session.connected
    await session.close()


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
    diagnostics = session.diagnostics()
    assert diagnostics["responses_by_code"] == {"success": 1}
    assert diagnostics["pouring"] is True and diagnostics["busy"] is False
    await session.close()
