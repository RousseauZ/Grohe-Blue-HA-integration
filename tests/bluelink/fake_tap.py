"""A simulated Grohe Blue Home, at the level of a BleakClient.

It checks every command the way the appliance does as far as it is known: the
format, the HMAC with the preshared key, and the timestamp. It answers
``timestamp:responseCode`` on the notify characteristic.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

READ = "00001706-0000-1000-8000-00805f9b34fb"
WRITE = "00001705-0000-1000-8000-00805f9b34fb"

USER_ID = "11111111-2222-3333-4444-555555555555"
KEY = base64.b64encode(b"secret-key").decode()
NOW = 1764684000


@dataclass
class FakeTap:
    """The appliance: what it accepts, what it received, and how it behaves."""

    key: bytes = b"secret-key"
    clock: Callable[[], float] = lambda: NOW
    answer_delay: float = 0.0
    answers: bool = True
    refuse_connect: bool = False
    connect_delay: float = 0.0
    subscribe_delay: float = 0.0
    break_on_write: bool = False
    # The services a proxy or adapter stored for the tap lack its characteristic, until the cache is cleared.
    stale_cache: bool = False
    # The tap itself lacks the characteristic (not a Grohe Blue Home after all).
    lacks_characteristic: bool = False
    # An answer to send instead of the one the command deserves.
    forced_code: int | None = None
    # How long clearing the stored services and disconnecting take (a round trip to a proxy, say).
    clear_cache_delay: float = 0.0
    disconnect_delay: float = 0.0
    # The link breaks right after an answer, delivered together with it (as a proxy or D-Bus can).
    drop_after_answer: bool = False
    received: list[str] = field(default_factory=list)
    connects: int = 0
    disconnects: int = 0
    cache_clears: int = 0
    client: FakeClient | None = None

    def code_for(self, text: str) -> int:
        """Return the response code the appliance gives a command."""
        if self.forced_code is not None:
            return self.forced_code
        message, _, signature = text.rpartition(":")
        expected = base64.b64encode(hmac.new(self.key, message.encode(), hashlib.sha256).digest()).decode()
        if not hmac.compare_digest(signature, expected):
            return 1  # INVALID_HMAC
        timestamp = int(message.split(":")[1])
        if abs(timestamp - self.clock()) > 60:
            return 2  # TIMESTAMP_EXPIRED
        return 0

    async def connect(self, device: Any, name: str, on_disconnect: Callable[[], None]) -> FakeClient:
        """The connector the session gets in the tests."""
        if self.connect_delay:
            await asyncio.sleep(self.connect_delay)
        if self.refuse_connect:
            raise TimeoutError("connect timed out")
        if self.client is not None and self.client.is_connected:
            raise TimeoutError("the tap takes one connection at a time")
        self.connects += 1
        self.client = FakeClient(self, on_disconnect)
        return self.client

    def drop(self) -> None:
        """Break the link from the appliance's side."""
        if self.client is not None and self.client.is_connected:
            self.client.cancel_timers()
            self.client.connected = False
            self.client.on_disconnect()


class FakeClient:
    """The BleakClient of one connection to the fake tap."""

    def __init__(self, tap: FakeTap, on_disconnect: Callable[[], None]) -> None:
        self.tap = tap
        self.on_disconnect = on_disconnect
        self.connected = True
        self.notify: Callable[[Any, bytearray], None] | None = None
        self.timers: list[asyncio.TimerHandle] = []

    @property
    def is_connected(self) -> bool:
        return self.connected

    async def start_notify(self, char: str, callback: Callable[[Any, bytearray], None]) -> None:
        assert char == READ
        if self.tap.subscribe_delay:
            await asyncio.sleep(self.tap.subscribe_delay)
        if self.tap.stale_cache or self.tap.lacks_characteristic:
            from bluelink.session import CharacteristicNotFoundError

            raise CharacteristicNotFoundError(char)
        self.notify = callback

    async def clear_cache(self) -> bool:
        if self.tap.clear_cache_delay:
            await asyncio.sleep(self.tap.clear_cache_delay)
        self.tap.cache_clears += 1
        self.tap.stale_cache = False
        return True

    async def write_gatt_char(self, char: str, data: bytes, response: bool = False) -> None:
        assert char == WRITE and response is True
        if not self.connected:
            raise EOFError("not connected")
        if self.tap.break_on_write:
            self.tap.drop()
            raise EOFError("link lost")
        text = bytes(data).decode("ascii")
        self.tap.received.append(text)
        if self.tap.answers:
            code = self.tap.code_for(text)
            answer = f"{text.split(':')[1]}:{code}".encode()
            self.timers.append(asyncio.get_running_loop().call_later(self.tap.answer_delay, self._answer, answer))

    def _answer(self, answer: bytes) -> None:
        if self.connected and self.notify is not None:
            self.notify(None, bytearray(answer))
            if self.tap.drop_after_answer:
                self.tap.drop()

    def cancel_timers(self) -> None:
        for timer in self.timers:
            timer.cancel()
        self.timers.clear()

    async def disconnect(self) -> None:
        self.cancel_timers()
        if self.tap.disconnect_delay:
            await asyncio.sleep(self.tap.disconnect_delay)
        if self.connected:
            self.connected = False
            self.tap.disconnects += 1
            self.on_disconnect()  # as bleak does, also when the disconnect was asked for
