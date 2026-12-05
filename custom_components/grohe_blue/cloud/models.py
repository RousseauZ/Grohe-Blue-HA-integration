"""What the Grohe cloud tells about an appliance, and the words of the commands that are sent to it."""

from __future__ import annotations

import enum
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from .errors import CloudResponseError

APPLIANCE_TYPE_BLUE_HOME = 104
"""The ``type`` of a Grohe Blue Home in the dashboard (105 is the Blue Professional, 101 to 103 are Sense devices)."""


class WaterType(enum.IntEnum):
    """The ``tap_type`` of a dispense command."""

    STILL = 1
    MEDIUM = 2
    SPARKLING = 3  # "carbonated" in the cloud and in the grohe package


@dataclass(frozen=True, slots=True)
class Tokens:
    """The tokens the cloud gives at a login or a refresh."""

    access_token: str
    refresh_token: str
    expires_in: float
    """Seconds the access token stays valid, counted from when it was received."""


@dataclass(frozen=True, slots=True)
class Appliance:
    """One appliance of the account, with the state the dashboard shows."""

    appliance_id: str
    location_id: str
    room_id: str
    type: int
    name: str
    serial_number: str | None = None
    firmware: str | None = None
    online: bool | None = None
    update_available: bool | None = None
    remaining_filter: float | None = None
    """Percent of the filter that is left."""
    remaining_co2: float | None = None
    """Percent of the CO2 cylinder that is left."""
    measured_at: datetime | None = None
    """When the tap reported its last measurement."""


def tokens_from_response(data: Any, previous_refresh_token: str | None = None) -> Tokens:
    """Return the tokens of a login or refresh answer; a refresh that rotates no token keeps the previous one."""
    if not isinstance(data, dict):
        raise CloudResponseError("the token answer is not a JSON object")
    access_token = data.get("access_token")
    refresh_token = data.get("refresh_token") or previous_refresh_token
    if not isinstance(access_token, str) or not access_token:
        raise CloudResponseError("the token answer has no access token")
    if not isinstance(refresh_token, str) or not refresh_token:
        raise CloudResponseError("the token answer has no refresh token")
    expires_in = _number(data.get("expires_in"))
    return Tokens(access_token, refresh_token, expires_in if expires_in is not None and expires_in > 0 else 0.0)


def parse_dashboard(dashboard: Any) -> list[Appliance]:
    """Return every appliance of the dashboard that can be addressed: one with an id, a type, a location and a room."""
    if not isinstance(dashboard, dict):
        raise CloudResponseError("the dashboard is not a JSON object")
    found: list[Appliance] = []
    for location in _objects(dashboard.get("locations")):
        location_id = _text(location.get("id"))
        for room in _objects(location.get("rooms")):
            room_id = _text(room.get("id"))
            for raw in _objects(room.get("appliances")):
                appliance = _appliance(raw, location_id, room_id)
                if appliance is not None:
                    found.append(appliance)
    return found


def _appliance(raw: dict[str, Any], location_id: str | None, room_id: str | None) -> Appliance | None:
    appliance_id = _text(raw.get("appliance_id"))
    appliance_type = _integer(raw.get("type"))
    if appliance_id is None or appliance_type is None or location_id is None or room_id is None:
        return None  # without these it cannot be addressed
    status = {
        item["type"]: item.get("value") for item in _objects(raw.get("status")) if isinstance(item.get("type"), str)
    }
    data_latest = raw.get("data_latest")
    measurement = data_latest.get("measurement") if isinstance(data_latest, dict) else None
    if not isinstance(measurement, dict):
        measurement = {}
    return Appliance(
        appliance_id=appliance_id,
        location_id=location_id,
        room_id=room_id,
        type=appliance_type,
        name=_text(raw.get("name")) or appliance_id,
        serial_number=_text(raw.get("serial_number")),
        firmware=_text(raw.get("version")),
        online=_flag(status.get("connection")),
        update_available=_flag(status.get("update_available")),
        remaining_filter=_number(measurement.get("remaining_filter")),
        remaining_co2=_number(measurement.get("remaining_co2")),
        measured_at=_timestamp(measurement.get("timestamp")),
    )


def _objects(value: Any) -> list[dict[str, Any]]:
    """Return the JSON objects in a list; anything else in the dashboard is left alone."""
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _text(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    return value.strip() or None if isinstance(value, str) else None


def _integer(value: Any) -> int | None:
    number = _number(value)
    return int(number) if number is not None and number == int(number) else None


def _number(value: Any) -> float | None:
    """Return a finite number: from a JSON number or a numeric string, never from a boolean."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return None
    if isinstance(value, int | float) and math.isfinite(value):
        return float(value)
    return None


def _flag(value: Any) -> bool | None:
    """Return a flag from a boolean, 0 or 1, or the words true and false; anything else is not known."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        return {"1": True, "true": True, "0": False, "false": False}.get(value.strip().lower())
    return None


def _timestamp(value: Any) -> datetime | None:
    """Return an ISO 8601 time; one without a zone is taken as UTC."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
