"""One BLE session with a Grohe Blue Home: connect on demand, send a command, wait for its answer.

The appliance takes a single BLE connection at a time, and the Grohe app needs
that same connection. The session therefore does not stay connected the way
grohe_blue_dial does. It connects when a command is sent and stays connected
for the predicted pour time and a margin, so that a stop command goes out
without a new connection. After that it disconnects and the tap is free again.

The connection itself comes from ``connect``. In Home Assistant that is
bleak-retry-connector's ``establish_connection``, which works through the local
adapter and ESPHome Bluetooth proxies alike. The tests pass a fake.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from .errors import ConnectError, ConnectionLostError, CredentialsError, DeviceNotFoundError, NoResponseError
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
    from bleak.exc import BleakError
except ImportError:  # pragma: no cover - only without bleak
    BleakError = OSError  # type: ignore[assignment,misc]

# What a broken or refused BLE link raises. TimeoutError is an OSError.
TRANSPORT_ERRORS: tuple[type[BaseException], ...] = (BleakError, OSError, EOFError)


class Client(Protocol):
    """The part of a BleakClient that the session uses."""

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

    # The reference waits for the response without a fixed limit; ten seconds is
    # the connect timeout it uses (ble_manager.cpp, kConnectTimeoutMs).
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
    unparsed_notifications: int = 0
    last_connect_seconds: float | None = None
    last_error: str | None = None
    responses_by_code: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """Return the counters as plain data."""
        return {
            "connects": self.connects,
            "connect_failures": self.connect_failures,
            "commands": self.commands,
            "responses": self.responses,
            "no_response": self.no_response,
            "connection_lost": self.connection_lost,
            "unparsed_notifications": self.unparsed_notifications,
            "last_connect_seconds": self.last_connect_seconds,
            "last_error": self.last_error,
            "responses_by_code": dict(self.responses_by_code),
        }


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
        self._pending: asyncio.Future[Response] | None = None
        self._disconnect_at: float | None = None  # loop time
        self._disconnect_timer: asyncio.TimerHandle | None = None
        self._disconnect_task: asyncio.Task[None] | None = None
        self._closed = False

    @property
    def connected(self) -> bool:
        """Return True while the session holds the appliance's only connection."""
        return self._client is not None and self._client.is_connected

    async def dispense(self, amount_ml: int, water_type: WaterType) -> Response:
        """Pour an amount of one water type and return the appliance's answer.

        ValueError for an amount or water type the dial never sends; nothing is sent then.
        """
        check_dispense(amount_ml, water_type)
        hold = predicted_duration(amount_ml, water_type) + self.options.dispense_margin
        return await self._command(
            f"dispense {amount_ml} ml {water_type.name.lower()}",
            lambda timestamp: build_dispense(self.credentials, timestamp, amount_ml, water_type),
            hold,
        )

    async def stop(self) -> Response:
        """Stop pouring. Also the check of the key: the reference sends a stop as its identity probe."""
        return await self._command("stop", lambda timestamp: build_stop(self.credentials, timestamp), None)

    async def release(self) -> None:
        """Disconnect now, for instance so that the Grohe app or a check of a new key can connect."""
        async with self._lock:
            await self._disconnect()

    async def close(self) -> None:
        """Disconnect and refuse further commands."""
        self._closed = True
        self._cancel_timer()
        async with self._lock:
            await self._disconnect()

    async def _command(self, label: str, build: Callable[[int], bytes], hold: float | None) -> Response:
        if self._closed:
            raise ConnectionLostError("the session is closed")
        try:
            self.credentials.check()
        except ValueError as err:
            raise CredentialsError(str(err)) from err
        async with self._lock:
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
                except TRANSPORT_ERRORS as err:
                    raise self._lost(err) from err
                try:
                    async with asyncio.timeout(self.options.response_timeout):
                        response = await future
                except TimeoutError as err:
                    self.counters.no_response += 1
                    self.counters.last_error = "no_response"
                    raise NoResponseError(f"{self.name} did not answer the {label} command") from err
            except (ConnectionLostError, NoResponseError):
                await self._disconnect()
                raise
            finally:
                self._pending = None
            self.counters.responses += 1
            self.counters.responses_by_code[response.name] = self.counters.responses_by_code.get(response.name, 0) + 1
            _LOGGER.debug("%s: %s answered %s", self.name, label, response.name)
            self._hold(hold if hold is not None and response.success else self.options.idle_disconnect)
            return response

    def _lost(self, err: BaseException) -> ConnectionLostError:
        self.counters.connection_lost += 1
        self.counters.last_error = f"connection_lost: {type(err).__name__}"
        return ConnectionLostError(f"the connection to {self.name} broke: {type(err).__name__}")

    async def _ensure_connected(self) -> Client:
        if self._client is not None and self._client.is_connected:
            return self._client
        self._client = None
        device = self._ble_device()
        if device is None:
            self.counters.last_error = "not_found"
            raise DeviceNotFoundError(f"no Bluetooth adapter or proxy sees {self.name}")
        started = time.monotonic()
        client: Client | None = None
        try:
            client = await self._connect(device, self.name, self._on_disconnect)
            await client.start_notify(READ_CHAR_UUID, self._on_notify)
        except TRANSPORT_ERRORS as err:
            self.counters.connect_failures += 1
            self.counters.last_error = f"connect_failed: {type(err).__name__}"
            if client is not None:
                await _quietly_disconnect(client)
            raise ConnectError(f"{self.name} did not accept a connection: {type(err).__name__}: {err}") from err
        self.counters.connects += 1
        self.counters.last_connect_seconds = round(time.monotonic() - started, 2)
        _LOGGER.debug("%s: connected in %.1f s", self.name, self.counters.last_connect_seconds)
        self._client = client
        self._changed()
        return client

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

    def _on_disconnect(self) -> None:
        _LOGGER.debug("%s: disconnected", self.name)
        self._client = None
        self._changed()
        self._cancel_timer()
        if self._pending is not None and not self._pending.done():
            self._pending.set_exception(ConnectionLostError(f"{self.name} disconnected"))

    def _hold(self, seconds: float) -> None:
        """Keep the link up for at least this long, then let it go."""
        loop = asyncio.get_running_loop()
        due = loop.time() + seconds
        if self._disconnect_at is not None and self._disconnect_at > due and self._disconnect_timer is not None:
            return  # a pour that is still running keeps its own, later deadline
        self._cancel_timer()
        self._disconnect_at = due
        self._disconnect_timer = loop.call_at(due, self._disconnect_when_idle)

    def _disconnect_when_idle(self) -> None:
        self._disconnect_timer = None
        self._disconnect_at = None
        self._disconnect_task = asyncio.get_running_loop().create_task(self._idle_disconnect())

    async def _idle_disconnect(self) -> None:
        async with self._lock:
            if self._disconnect_timer is None:  # no command came in meanwhile that set a new deadline
                await self._disconnect()

    def _cancel_timer(self) -> None:
        if self._disconnect_timer is not None:
            self._disconnect_timer.cancel()
        self._disconnect_timer = None
        self._disconnect_at = None

    async def _disconnect(self) -> None:
        self._cancel_timer()
        client, self._client = self._client, None
        if client is not None:
            await _quietly_disconnect(client)
            _LOGGER.debug("%s: released the connection", self.name)
            self._changed()

    def _changed(self) -> None:
        if self.on_change is not None:
            self.on_change()

    def diagnostics(self) -> dict[str, Any]:
        """Return the state and counters of the session."""
        return {"connected": self.connected, "options": dataclasses.asdict(self.options), **self.counters.as_dict()}


async def _quietly_disconnect(client: Client) -> None:
    try:
        await client.disconnect()
    except TRANSPORT_ERRORS as err:
        _LOGGER.debug("disconnect failed: %s", err)
