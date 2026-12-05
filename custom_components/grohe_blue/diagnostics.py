"""Diagnostics download: the state of the tap and the poll, without the login, the email or the ids."""

from __future__ import annotations

import dataclasses
from datetime import datetime
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_EMAIL
from homeassistant.core import HomeAssistant

from .const import CONF_APPLIANCE_ID, CONF_REFRESH_TOKEN
from .coordinator import GroheBlueConfigEntry, GroheBlueCoordinator

TO_REDACT = {
    CONF_EMAIL,
    CONF_REFRESH_TOKEN,
    CONF_APPLIANCE_ID,
    "appliance_id",
    "location_id",
    "room_id",
    "serial_number",
    "name",
    "unique_id",
    "title",
    "discovery_keys",
}


def _plain(values: dict[str, Any]) -> dict[str, Any]:
    return {key: value.isoformat() if isinstance(value, datetime) else value for key, value in values.items()}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: GroheBlueConfigEntry) -> dict[str, Any]:
    """Return what helps to find out why a tap does not answer."""
    about_entry = {"entry": async_redact_data(entry.as_dict(), TO_REDACT), "entry_state": entry.state.value}
    coordinator: GroheBlueCoordinator | None = getattr(entry, "runtime_data", None)
    if coordinator is None:
        return about_entry
    last = coordinator.last_result
    return {
        **about_entry,
        "update_interval_seconds": coordinator.update_interval.total_seconds() if coordinator.update_interval else None,
        "last_update_success": coordinator.last_update_success,
        "throttled_updates": coordinator.throttled_updates,
        "amount_ml": coordinator.amount_ml,
        "appliance": async_redact_data(_plain(dataclasses.asdict(coordinator.data)), TO_REDACT),
        "last_result": None if last is None else _plain(dataclasses.asdict(last)),
    }
