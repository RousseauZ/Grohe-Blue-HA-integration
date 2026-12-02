"""Diagnostics download: the session's counters and the last result, without the key or the user id."""

from __future__ import annotations

import dataclasses
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant

from .const import CONF_APPLIANCE_ID, CONF_PRESHARED_KEY, CONF_USER_ID
from .coordinator import GroheBlueConfigEntry, GroheBlueCoordinator

TO_REDACT = {CONF_PRESHARED_KEY, CONF_USER_ID, CONF_APPLIANCE_ID, CONF_ADDRESS, "unique_id", "title", "discovery_keys"}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: GroheBlueConfigEntry) -> dict[str, Any]:
    """Return what helps to find out why a tap does not pour."""
    about_entry = {"entry": async_redact_data(entry.as_dict(), TO_REDACT), "entry_state": entry.state.value}
    coordinator: GroheBlueCoordinator | None = getattr(entry, "runtime_data", None)
    if coordinator is None:
        return about_entry
    last = coordinator.data
    return {
        **about_entry,
        "seen_by_bluetooth": coordinator.present,
        "amount_ml": coordinator.amount_ml,
        "session": coordinator.session.diagnostics(),
        "last_result": None if last is None else {**dataclasses.asdict(last), "at": last.at.isoformat()},
    }
