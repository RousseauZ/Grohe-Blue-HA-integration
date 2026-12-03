"""One BLE session with a Grohe Blue Home: connect on demand, send a command, wait for its answer.

The appliance takes a single BLE connection at a time, and the Grohe app needs
that same connection. The session therefore does not stay connected the way
grohe_blue_dial does. It connects when a command is sent and stays connected
for the predicted pour time and a margin, so that a stop command goes out
without a new connection. A few seconds after a stop, or once that time has
passed, it disconnects and the tap is free again.

As in the reference, one command is in flight at a time, and no dispense goes
out while another command is on its way or a pour is predicted to be running:
such a dispense is refused, not queued (DialController::RequestDispenseAction).
As there, a pour is forgotten when the link is lost. A stop is never refused,
unlike in the reference: it waits for the command before it, and it goes out
even when no pour is known, because Home Assistant cannot know of a pour
started elsewhere.

The connection itself comes from ``connect``. In Home Assistant that is
bleak-retry-connector's ``establish_connection``, which works through the local
adapter and ESPHome Bluetooth proxies alike. The tests pass a fake.
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import logging
import time
from collections.abc import Awaitable, Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any, Protocol

from .errors import (
    BusyError,
    ConnectError,
    ConnectionLostError,
    CredentialsError,
    DeviceNotFoundError,
    NoResponseError,
    StillPouringError,
)
from .protocol import (
    READ_CHAR_UUID,
    WRITE_CHAR_UUID,
    Credentials,
    Response,
    WaterType,
    build_dispense,
    build_stop,
    check_dispense,
    parse_response,
    predicted_duration,
)

_LOGGER = logging.getLogger(__name__)

try:  # bleak is part of Home Assistant; the protocol tests run without it.
    from bleak.exc import BleakCharacteristicNotFoundError as CharacteristicNotFoundError
    from bleak.exc import BleakError
except ImportError:  # only without bleak
    BleakError = OSError  # type: ignore[assignment,misc]

    class CharacteristicNotFoundError(BleakError):  # type: ignore[no-redef]
        """Stands in for bleak's error of the same meaning when bleak is not installed."""


# What a broken or refused BLE link raises. TimeoutError is an OSError.
TRANSPORT_ERRORS: tuple[type[BaseException], ...] = (BleakError, OSError, EOFError)


class Client(Protocol):
    """The part of a BleakClient that the session uses.

    The session also calls ``clear_cache()`` when the client has it, as
    bleak-retry-connector's BleakClientWithServiceCache does.
    """

    @property
    def is_connected(self) -> bool:
        """Return True while the link is up."""

    async def start_notify(self, char_specifier: str, callback: Callable[[Any, bytearray], None]) -> None:
        """Subscribe to notifications."""

    async def write_gatt_char(self, char_specifier: str, data: bytes, response: bool = ...) -> None:
        """Write a value."""

    async def disconnect(self) -> None:
        """Close the link."""


# connect(device, name, on_disconnect) -> a connected client
type Connector = Callable[[Any, str, Callable[[], None]], Awaitable[Client]]


@dataclass(frozen=True, slots=True)
class SessionOptions:
    """The timings of a session; the tests make them short."""

    # How long a command waits for a connection, retries included. The reference
    # makes one attempt of ten seconds (ble_manager.cpp, kConnectTimeoutMs); through
    # a proxy a connection can take longer, and bleak-retry-connector gives one
    # attempt twenty seconds. A command that cannot connect in time is not sent.
    connect_timeout: float = 20.0
    # The reference waits for the response without a fixed limit; ten seconds is
    # the connect timeout it uses.
    response_timeout: float = 10.0
    # How long the link stays up after a stop or a check of the key.
    idle_disconnect: float = 5.0
    # Added to the predicted pour time before disconnecting after a dispense.
    dispense_margin: float = 10.0


@dataclass(slots=True)
class Counters:
    """What happened in this session, for the diagnostics."""

    connects: int = 0
    connect_failures: int = 0
    commands: int = 0
    responses: int = 0
    no_response: int = 0
    connection_lost: int = 0
    cancelled: int = 0
    refused_busy: int = 0
    services_forgotten: int = 0
    unparsed_notifications: int = 0
    last_connect_seconds: float | None = None
    last_error: str | None = None
    responses_by_code: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """Return the counters as plain data."""
        return dataclasses.asdict(self)


async def bleak_connect(device: Any, name: str, on_disconnect: Callable[[], None]) -> Client:
    """Connect with bleak-retry-connector, which retries and knows the Bluetooth proxies."""
    from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

    return await establish_connection(
        BleakClientWithServiceCache, device, name, disconnected_callback=lambda _client: on_disconnect()
    )


class Session:
    """Sends commands to one appliance, one at a time."""

    def __init__(
        self,
        name: str,
        ble_device: Callable[[], Any | None],
        credentials: Credentials,
        *,
        connect: Connector = bleak_connect,
        options: SessionOptions | None = None,
        clock: Callable[[], float] = time.time,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        """Prepare the session; nothing is sent before the first command."""
        self.name = name
        self.credentials = credentials
        self.options = options or SessionOptions()
        self.counters = Counters()
        self._ble_device = ble_device
        self._connect = connect
        self._clock = clock
        # Called whenever the connection comes or goes.
        self.on_change = on_change
        self._lock = asyncio.Lock()
        self._client: Client | None = None
        # Numbers the connections, so that a late disconnect callback of an earlier one changes nothing.
        self._link = 0
        # Commands that wait for the link or use it.
        self._commands = 0
        self._pending: asyncio.Future[Response] | None = None
        # How long the answer to a cancelled command is still waited for (time.monotonic()).
        self._pending_until = 0.0
        # The predicted end of the last pour (time.monotonic()), until a stop ends it.
        self._pour_until: float | None = None
        self._disconnect_at: float | None = None  # loop time
        self._disconnect_timer: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        # Disconnects under way; the next connect and a release wait for them (see _until_let_go).
        self._letting_go: set[asyncio.Task[Any]] = set()
        self._closed = False

    @property
    def connected(self) -> bool:
        """Return True while the session holds the appliance's only connection."""
        return self._client is not None and self._client.is_connected

    @property
    def pouring(self) -> bool:
        """Return True while the last dispense is predicted to be pouring."""
        return self._pour_until is not None and time.monotonic() < self._pour_until

    async def dispense(self, amount_ml: int, water_type: WaterType) -> Response:
        """Pour an amount of one water type and return the appliance's answer.

        Nothing is sent for an amount or water type the dial never sends
        (ValueError), while another command is on its way (BusyError), or while
        the last pour is predicted to run (StillPouringError).
        """
        check_dispense(amount_ml, water_type)
        return await self._command(
            f"dispense {amount_ml} ml {water_type.name.lower()}",
            lambda timestamp: build_dispense(self.credentials, timestamp, amount_ml, water_type),
            predicted_duration(amount_ml, water_type),
        )

    async def stop(self) -> Response:
        """Stop pouring. Also the check of the key: the reference sends a stop as its identity probe."""
        return await self._command("stop", lambda timestamp: build_stop(self.credentials, timestamp), None)

    async def release(self) -> None:
        """Disconnect now, for instance so that the Grohe app or a check of a new key can connect.

        Returns once the session holds no connection to the tap: one given up earlier, and still on its way
        out, is gone by then too.
        """
        async with self._lock:
            await self._disconnect()
            await self._until_let_go()

    async def close(self) -> None:
        """Disconnect, and send nothing more: not even a command that is already waiting."""
        self._closed = True
        self._cancel_timer()
        async with self._lock:
            await self._disconnect()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _command(self, label: str, build: Callable[[int], bytes], pour: float | None) -> Response:
        """Send one command: a dispense with its predicted pour time, or a stop (``pour`` None)."""
        self._check_open()
        try:
            self.credentials.check()
        except ValueError as err:
            raise CredentialsError(str(err)) from err
        if pour is not None:
            if self._commands or self._awaiting_late_answer():
                self.counters.refused_busy += 1
                raise BusyError(f"{self.name} is busy with another command")
            if self.pouring:
                self.counters.refused_busy += 1
                raise StillPouringError(f"{self.name} is still pouring")
        self._commands += 1
        try:
            async with self._lock:
                self._check_open()  # closed while this command waited
                return await self._send(label, build, pour)
        finally:
            self._commands -= 1
            if self._disconnect_timer is None and self.connected and not self._commands:
                self._hold(self.options.idle_disconnect)  # never keep the tap without a deadline

    async def _send(self, label: str, build: Callable[[int], bytes], pour: float | None) -> Response:
        await self._await_late_answer()
        self._check_open()  # closed while this command waited for that answer
        client = await self._ensure_connected()
        # Signed after connecting, which can take seconds: the appliance checks the timestamp.
        payload = build(int(self._clock()))
        future: asyncio.Future[Response] = asyncio.get_running_loop().create_future()
        self._pending = future
        self.counters.commands += 1
        _LOGGER.debug("%s: sending %s (%d bytes)", self.name, label, len(payload))
        try:
            try:
                await client.write_gatt_char(WRITE_CHAR_UUID, payload, response=True)
            except CharacteristicNotFoundError as err:
                await self._forget_services(client)
                raise ConnectionLostError(f"{self.name} lacks the write characteristic") from err
            except TRANSPORT_ERRORS as err:
                raise ConnectionLostError(f"the connection to {self.name} broke: {type(err).__name__}") from err
            try:
                async with asyncio.timeout(self.options.response_timeout):
                    # Waited for, not cancelled with the caller: when the caller goes away, the answer
                    # still finds this future (see _abandon). Not asyncio.shield: from Python 3.14 on,
                    # it reports an error set on the future after that as one that nobody handled.
                    await asyncio.wait([future])
            except TimeoutError as err:
                self.counters.no_response += 1
                self.counters.last_error = "no_response"
                raise NoResponseError(f"{self.name} did not answer the {label} command") from err
            response = future.result()  # the answer, or the ConnectionLostError of a lost link
        except asyncio.CancelledError:
            self._abandon(future, pour)
            raise
        except (ConnectionLostError, NoResponseError) as err:
            if isinstance(err, ConnectionLostError):
                self.counters.connection_lost += 1
                cause = type(err.__cause__).__name__ if err.__cause__ is not None else "disconnected"
                self.counters.last_error = f"connection_lost: {cause}"
            self._forget(future)
            self._pour_until = None  # the link is given up: as on a lost link, the pour is forgotten
            await self._disconnect()
            raise
        self._forget(future)
        self._settle(response, pour)
        _LOGGER.debug("%s: %s answered %s", self.name, label, response.name)
        return response

    def _forget(self, future: asyncio.Future[Response]) -> None:
        """Stop waiting for this future, and take its error, so that asyncio does not log it as unseen."""
        if self._pending is future:
            self._pending = None
        if future.done() and not future.cancelled():
            future.exception()

    def _abandon(self, future: asyncio.Future[Response], pour: float | None) -> None:
        """The caller went away (an automation stopped, say) while the command may have reached the tap.

        Its answer is still taken as its own, not as the next command's, and the
        link stays up for as long as the command may need it.
        """
        self.counters.cancelled += 1
        if future.done():
            self._late_answer(future, pour)
            return
        self._pending_until = time.monotonic() + self.options.response_timeout
        future.add_done_callback(functools.partial(self._late_answer, pour=pour))
        if pour is not None and self._client is not None:
            self._pour_until = time.monotonic() + pour  # it may pour; its answer will tell
            self._hold(pour + self.options.dispense_margin)
        else:
            self._hold(self.options.idle_disconnect)

    def _late_answer(self, future: asyncio.Future[Response], pour: float | None) -> None:
        if self._pending is future:
            self._pending = None
        if future.cancelled() or future.exception() is not None:
            return
        response = future.result()
        _LOGGER.debug("%s: the cancelled command was answered %s", self.name, response.name)
        self._settle(response, pour, late=True)

    def _awaiting_late_answer(self) -> bool:
        """Return True while the answer to a cancelled command may still come."""
        pending = self._pending
        return pending is not None and not pending.done() and time.monotonic() < self._pending_until

    async def _await_late_answer(self) -> None:
        """Let the answer to a cancelled command come first, so that it is not taken for the next one's."""
        earlier = self._pending
        if earlier is None or earlier.done():
            return
        remaining = self._pending_until - time.monotonic()
        if remaining > 0:
            await asyncio.wait([earlier], timeout=remaining)
        if self._pending is earlier:
            self._pending = None

    def _settle(self, response: Response, pour: float | None, *, late: bool = False) -> None:
        """Count an answer, and keep the link for as long as the tap may need it.

        ``late`` is the answer to a cancelled command, which came after its caller went away.
        """
        self.counters.responses += 1
        self.counters.responses_by_code[response.name] = self.counters.responses_by_code.get(response.name, 0) + 1
        if pour is not None and response.success:
            # A link lost right after the answer forgets the pour, as any lost link does.
            if self._client is not None:
                # Pouring: keep the link, so that a stop goes out without a new connection.
                self._pour_until = time.monotonic() + pour
                self._hold(pour + self.options.dispense_margin)
        elif response.success:
            # A stop the tap took: nothing pours any more, so the pour's deadline goes too.
            self._pour_until = None
            self._hold(self.options.idle_disconnect, replace=True)
        else:
            if pour is not None:
                self._pour_until = None  # a refused dispense pours nothing
            # A refused stop keeps a running pour's later deadline. A cancelled dispense that
            # the tap refused drops the deadline that _abandon guessed for its pour.
            self._hold(self.options.idle_disconnect, replace=late and pour is not None)

    async def _ensure_connected(self) -> Client:
        if self._client is not None and self._client.is_connected:
            return self._client
        self._client = None
        device = self._ble_device()
        if device is None:
            self.counters.last_error = "not_found"
            raise DeviceNotFoundError(f"no Bluetooth adapter or proxy sees {self.name}")
        started = time.monotonic()
        try:
            async with asyncio.timeout(self.options.connect_timeout):
                await self._until_let_go()
                client = await self._open(device)
        except TRANSPORT_ERRORS as err:  # the TimeoutError of the limit above included
            self.counters.connect_failures += 1
            self.counters.last_error = f"connect_failed: {type(err).__name__}"
            raise ConnectError(f"{self.name} did not accept a connection: {type(err).__name__}: {err}") from err
        if self._closed:  # closed while connecting: send nothing
            await asyncio.wait([self._let_go(client)])
            raise ConnectionLostError("the session is closed")
        self.counters.connects += 1
        self.counters.last_connect_seconds = round(time.monotonic() - started, 2)
        _LOGGER.debug("%s: connected in %.1f s", self.name, self.counters.last_connect_seconds)
        self._client = client
        self._changed()
        return client

    async def _open(self, device: Any) -> Client:
        """Connect and subscribe to the answers; when the stored services are stale, look them up once more."""
        for attempt in (1, 2):
            self._link += 1
            client: Client | None = None
            try:
                client = await self._connect(device, self.name, functools.partial(self._on_disconnect, self._link))
                await client.start_notify(READ_CHAR_UUID, self._on_notify)
            except CharacteristicNotFoundError:
                if client is not None:
                    await self._forget_services(client)
                if client is None or attempt == 2:
                    raise
                continue
            except BaseException:
                if client is not None:
                    # Failed or cancelled after the connect: do not leave the tap's only connection behind.
                    self._let_go(client)
                raise
            return client
        raise AssertionError("unreachable")  # pragma: no cover

    async def _forget_services(self, client: Client) -> None:
        """The stored services of the tap lack its characteristic: drop them, so that the next connect looks again."""
        self.counters.services_forgotten += 1
        _LOGGER.warning(
            "%s: the stored Bluetooth services lack the tap's characteristic; looking them up again", self.name
        )
        try:
            clear_cache = getattr(client, "clear_cache", None)
            if clear_cache is not None:
                try:
                    await clear_cache()
                except TRANSPORT_ERRORS as err:
                    _LOGGER.debug("%s: clearing the stored services failed: %s", self.name, err)
        finally:
            # Also when cancelled, or out of time, while clearing: let go of the connection.
            letting_go = self._let_go(client)
        await asyncio.wait([letting_go])

    def _on_notify(self, _characteristic: Any, data: bytearray) -> None:
        response = parse_response(data)
        if response is None:
            self.counters.unparsed_notifications += 1
            _LOGGER.debug("%s: notification in an unknown format: %s", self.name, bytes(data).hex())
            return
        if self._pending is not None and not self._pending.done():
            self._pending.set_result(response)
        else:
            _LOGGER.debug("%s: response %s without a command waiting", self.name, response.name)

    def _on_disconnect(self, link: int) -> None:
        if link != self._link:
            return  # a late callback of an earlier connection, or of a disconnect of the session's own
        _LOGGER.debug("%s: disconnected", self.name)
        self._client = None
        # As in the reference (DialController::HandleConnectionLost), a lost link ends the known pour.
        self._pour_until = None
        self._cancel_timer()
        self._fail_pending()
        self._changed()

    def _fail_pending(self) -> None:
        if self._pending is not None and not self._pending.done():
            self._pending.set_exception(ConnectionLostError(f"{self.name} disconnected"))

    def _hold(self, seconds: float, *, replace: bool = False) -> None:
        """Keep the link up for at least this long, then let it go; ``replace`` drops a later deadline."""
        if self._closed or self._client is None:
            return
        loop = asyncio.get_running_loop()
        due = loop.time() + seconds
        later = self._disconnect_timer is not None and self._disconnect_at is not None and self._disconnect_at > due
        if later and not replace:
            return  # a pour that is still running keeps its own, later deadline
        self._cancel_timer()
        self._disconnect_at = due
        self._disconnect_timer = loop.call_at(due, self._disconnect_when_idle)

    def _disconnect_when_idle(self) -> None:
        self._disconnect_timer = None
        self._disconnect_at = None
        self._spawn(self._idle_disconnect())

    async def _idle_disconnect(self) -> None:
        async with self._lock:
            # Not when a command came in meanwhile: it sets a deadline of its own.
            if self._disconnect_timer is None and not self._commands:
                await self._disconnect()

    def _cancel_timer(self) -> None:
        if self._disconnect_timer is not None:
            self._disconnect_timer.cancel()
        self._disconnect_timer = None
        self._disconnect_at = None

    async def _disconnect(self) -> None:
        self._cancel_timer()
        self._link += 1  # the callback of this disconnect is not news
        client, self._client = self._client, None
        self._fail_pending()
        if client is not None:
            try:
                await asyncio.wait([self._let_go(client)])
                _LOGGER.debug("%s: released the connection", self.name)
            finally:
                self._changed()  # also when the caller went away meanwhile: the session is no longer connected

    def _check_open(self) -> None:
        if self._closed:
            raise ConnectionLostError("the session is closed")

    def _spawn(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        """Run a coroutine of the session's own, kept until it is done."""
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _let_go(self, client: Client) -> asyncio.Task[Any]:
        """Disconnect a client in a task of the session's own, which a caller that goes away does not stop.

        Letting go takes a moment, and the tap takes one connection at a time: the
        next connect, and a release, wait for it (see _until_let_go).
        """
        task = self._spawn(_quietly_disconnect(client))
        self._letting_go.add(task)
        task.add_done_callback(self._letting_go.discard)
        return task

    async def _until_let_go(self) -> None:
        """Wait until the connections the session gave up are gone: the tap takes one connection at a time.

        A caller that goes away does not stop the disconnects (see _let_go). Nothing in a disconnect takes the
        lock, so this may hold it.
        """
        if self._letting_go:
            await asyncio.wait(set(self._letting_go))

    def _changed(self) -> None:
        if self.on_change is not None:
            self.on_change()

    def diagnostics(self) -> dict[str, Any]:
        """Return the state and counters of the session."""
        return {
            "connected": self.connected,
            "pouring": self.pouring,
            "busy": bool(self._commands),
            "options": dataclasses.asdict(self.options),
            **self.counters.as_dict(),
        }


async def _quietly_disconnect(client: Client) -> None:
    try:
        await client.disconnect()
    except TRANSPORT_ERRORS as err:
        _LOGGER.debug("disconnect failed: %s", err)
