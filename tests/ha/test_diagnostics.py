"""The diagnostics download holds no login, e-mail address or id."""

from __future__ import annotations

import json
from typing import Any

from fake_cloud import APPLIANCE_ID, EMAIL, FakeCloud
from homeassistant.core import HomeAssistant
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry

from custom_components.grohe_blue.diagnostics import async_get_config_entry_diagnostics

from .conftest import STILL, press

# Everything that identifies the person, the account or the tap, in the stand-in's dashboard and in the entry.
PRIVATE = (EMAIL, "refresh-", "access-", APPLIANCE_ID, f"SN-{APPLIANCE_ID}", "Kitchen tap", "location-1", "room-1")


async def test_diagnostics_hold_the_state_and_nothing_private(
    hass: HomeAssistant, hass_client: Any, setup, cloud: FakeCloud
) -> None:
    entry = await setup()
    await press(hass, STILL)
    data = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    text = json.dumps(data)
    assert not [secret for secret in PRIVATE if secret in text]
    assert data["entry"]["data"] == {
        "email": "**REDACTED**",
        "refresh_token": "**REDACTED**",
        "appliance_id": "**REDACTED**",
    }
    assert data["entry_state"] == "loaded" and data["last_update_success"] is True
    assert data["update_interval_seconds"] == 900 and data["throttled_updates"] == 0 and data["amount_ml"] == 500
    assert (
        data["appliance"].items()
        >= {
            "type": 104,
            "online": True,
            "update_available": False,
            "remaining_filter": 80.0,
            "remaining_co2": 60.0,
            "measured_at": "2026-12-05T08:00:00+00:00",
            "firmware": "01.02.03",
        }.items()
    )
    assert data["last_result"]["result"] == "accepted" and data["last_result"]["status_code"] == 201
    assert (data["last_result"]["amount_ml"], data["last_result"]["water_type"]) == (500, "still")


async def test_diagnostics_of_a_tap_that_could_not_be_set_up(hass: HomeAssistant, entry, cloud: FakeCloud) -> None:
    cloud.fail("dashboard", status=500)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    data = await async_get_config_entry_diagnostics(hass, entry)
    assert set(data) == {"entry", "entry_state"} and data["entry_state"] == "setup_retry"
    text = json.dumps(data)
    assert not [secret for secret in PRIVATE if secret in text]


async def test_diagnostics_before_the_first_command(hass: HomeAssistant, setup) -> None:
    entry = await setup()
    data = await async_get_config_entry_diagnostics(hass, entry)
    assert data["last_result"] is None
