"""The Grohe Blue Home BLE protocol: commands, their signature and the response.

Ported from grohe_blue_dial (github.com/JonSche/grohe_blue_dial, MIT), which
tested it on a real Grohe Blue Home: ``components/grohe_ble/ble_constants.hpp``,
``grohe_protocol.cpp``, ``grohe_auth.cpp``, ``water_type.hpp`` and
``dispense_duration.cpp``. Nothing here is re-derived; where the port differs
in form, the comment says so.

A command is the ASCII text ``userId:timestamp:amountMl:taste:signature``. The
signature is the standard base64 of an HMAC-SHA256 over ``userId:timestamp:
amountMl:taste``, keyed with the base64-decoded preshared key. The appliance
answers on the notify characteristic with ``timestamp:responseCode``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
from dataclasses import dataclass
from enum import IntEnum

# The service the appliance advertises (ble_constants.hpp, kGroheServiceUuid).
SERVICE_UUID = "33f31bba-9782-43e2-b7d0-2439e8dbb0f1"
# Commands are written here, as a write with response (ble_gattc_write_flat).
WRITE_CHAR_UUID = "00001705-0000-1000-8000-00805f9b34fb"
# The response arrives here as a notification.
READ_CHAR_UUID = "00001706-0000-1000-8000-00805f9b34fb"

# The amounts the dial offers (dial_state.hpp, kMinAmountMl / kMaxAmountMl).
MIN_AMOUNT_ML = 100
MAX_AMOUNT_ML = 2000


class WaterType(IntEnum):
    """The "taste" field of a command (water_type.hpp)."""

    UNKNOWN = 0  # only in a stop command
    STILL = 1
    MEDIUM = 2
    SPARKLING = 3
    # The protocol also knows HOT = 4 and HOT_MIXED = 5. The dial never sends them and
    # they were not tested, so they are left out here on purpose.


# The water types this integration dispenses.
DISPENSE_TYPES = (WaterType.STILL, WaterType.MEDIUM, WaterType.SPARKLING)


class ResponseCode(IntEnum):
    """The second field of a response (grohe_protocol.cpp, ResponseCodeToString)."""

    SUCCESS = 0
    INVALID_HMAC = 1
    TIMESTAMP_EXPIRED = 2
    GUEST_MODE_DISABLED = 3
    APPLIANCE_INTERNAL_ERROR = 4


@dataclass(frozen=True, slots=True)
class Credentials:
    """What signs a command: the account's user id and the appliance's preshared key."""

    user_id: str
    preshared_key: str  # base64, exactly as the Grohe cloud returns it

    def check(self) -> None:
        """Raise ValueError when these credentials cannot sign a command."""
        if not self.user_id or ":" in self.user_id:
            raise ValueError("the user id is empty or holds a colon")
        if not self.key_bytes():
            raise ValueError("the preshared key is empty")

    def key_bytes(self) -> bytes:
        """Return the decoded preshared key; ValueError when it is not base64."""
        try:
            # Differs in form from mbedtls_base64_decode in the reference, on purpose: whitespace
            # anywhere is dropped (mbedtls allows it only at line ends), and a key with missing
            # or extra padding is refused (mbedtls drops its last bits, so the tap would refuse
            # the signature anyway). The key comes from the Grohe dashboard verbatim.
            return base64.b64decode("".join(self.preshared_key.split()), validate=True)
        except (binascii.Error, ValueError) as err:
            raise ValueError("the preshared key is not valid base64") from err


@dataclass(frozen=True, slots=True)
class Response:
    """A parsed response of the appliance."""

    timestamp: int
    code: int

    @property
    def success(self) -> bool:
        """Return True when the appliance accepted the command."""
        return self.code == ResponseCode.SUCCESS

    @property
    def name(self) -> str:
        """Return the code as a lower-case name, or ``unknown_<n>`` for a code nobody has seen."""
        try:
            return ResponseCode(self.code).name.lower()
        except ValueError:
            return f"unknown_{self.code}"


def sign(credentials: Credentials, message: str) -> str:
    """Return the base64 HMAC-SHA256 of the message (grohe_auth.cpp, ComputeHmacSha256Base64)."""
    digest = hmac.new(credentials.key_bytes(), message.encode("ascii"), hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def build_command(credentials: Credentials, timestamp: int, amount_ml: int, taste: int) -> bytes:
    """Return a signed command (grohe_protocol.cpp, BuildDispensePayload)."""
    credentials.check()
    message = f"{credentials.user_id}:{int(timestamp)}:{int(amount_ml)}:{int(taste)}"
    return f"{message}:{sign(credentials, message)}".encode("ascii")


def check_dispense(amount_ml: int, water_type: WaterType) -> None:
    """Raise ValueError for an amount or water type the dial never sends."""
    if water_type not in DISPENSE_TYPES:
        raise ValueError(f"water type {water_type!r} is not one this integration dispenses")
    if not MIN_AMOUNT_ML <= amount_ml <= MAX_AMOUNT_ML:
        raise ValueError(f"amount {amount_ml} ml is outside {MIN_AMOUNT_ML}-{MAX_AMOUNT_ML} ml")


def build_dispense(credentials: Credentials, timestamp: int, amount_ml: int, water_type: WaterType) -> bytes:
    """Return a signed dispense command; ValueError for an amount or water type the dial never sends."""
    check_dispense(amount_ml, water_type)
    return build_command(credentials, timestamp, amount_ml, water_type)


def build_stop(credentials: Credentials, timestamp: int) -> bytes:
    """Return a signed stop command: amount 0, taste 0 (BuildStopPayload)."""
    return build_command(credentials, timestamp, 0, WaterType.UNKNOWN)


# One field of an answer, as std::strtol reads it in TryParseResponse: C whitespace
# first, if any, then an optional sign and digits, and nothing after them.
_FIELD = re.compile(r"[ \t\n\v\f\r]*[+-]?[0-9]+")
# TryParseResponse refuses a payload that does not fit its buffer
# (BleCharacteristicEvent::kMaxPayloadSize: the largest notification at its MTU of 256).
_MAX_PAYLOAD = 253


def parse_response(payload: bytes | bytearray) -> Response | None:
    """Parse ``timestamp:responseCode``; None for anything else (TryParseResponse).

    As in the reference, each field is read the way std::strtol reads it, and a
    payload in another format is not an error: it is logged by the caller and
    left alone. One difference in form: a number is not cut off at 32 bits, as
    strtol's long is on the ESP32.
    """
    if not payload or len(payload) >= _MAX_PAYLOAD:
        return None
    try:
        text = bytes(payload).decode("ascii")
    except UnicodeDecodeError:
        return None
    first, sep, second = text.partition(":")
    if not sep or not _FIELD.fullmatch(first) or not _FIELD.fullmatch(second):
        return None  # also refuses a third field: "1:2:3" leaves "2:3" in second
    return Response(timestamp=int(first), code=int(second))


# The pour time model of grohe_blue_dial (dispense_duration.cpp): a fit of
# measurements on the real appliance, from the acknowledgement to the moment
# the water stopped. Measured for Still/Medium from 250 to 1500 ml and for
# Sparkling from 100 to 1000 ml. The appliance meters the amount itself; this
# only predicts how long it takes.
_DURATION_MODEL: dict[WaterType, tuple[float, float]] = {
    WaterType.STILL: (0.82, 0.02970),
    WaterType.MEDIUM: (0.82, 0.02439),
    WaterType.SPARKLING: (1.32, 0.04026),
}


def predicted_duration(amount_ml: int, water_type: WaterType) -> float:
    """Return the predicted pour time in seconds; other types use the Sparkling model, as in the reference."""
    overhead, per_ml = _DURATION_MODEL.get(water_type, _DURATION_MODEL[WaterType.SPARKLING])
    return overhead + amount_ml * per_ml
