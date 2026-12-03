"""Local BLE control of a Grohe Blue Home water tap, without Home Assistant.

Nothing in this package imports Home Assistant. ``protocol`` holds the command
and response format, ``session`` one connection to one appliance.
"""

from __future__ import annotations

from .errors import (
    BluelinkError,
    BusyError,
    ConnectError,
    ConnectionLostError,
    CredentialsError,
    DeviceNotFoundError,
    NoResponseError,
    StillPouringError,
)
from .protocol import (
    MAX_AMOUNT_ML,
    MIN_AMOUNT_ML,
    SERVICE_UUID,
    Credentials,
    Response,
    ResponseCode,
    WaterType,
    predicted_duration,
)
from .session import Session, SessionOptions

__all__ = [
    "MAX_AMOUNT_ML",
    "MIN_AMOUNT_ML",
    "SERVICE_UUID",
    "BluelinkError",
    "BusyError",
    "ConnectError",
    "ConnectionLostError",
    "Credentials",
    "CredentialsError",
    "DeviceNotFoundError",
    "NoResponseError",
    "Response",
    "ResponseCode",
    "Session",
    "SessionOptions",
    "StillPouringError",
    "WaterType",
    "predicted_duration",
]
