"""Setting up a tap, the entities it gets, and a restart."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fake_cloud import APPLIANCE_ID, FakeCloud
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.grohe_blue.const import CONF_REFRESH_TOKEN

from .conftest import AMOUNT, CO2, FILTER, LAST_RESULT, MEASURED, ONLINE, SEED, SPARKLING, STILL, UPDATE, state


async def test_the_entities_of_a_tap(hass: HomeAssistant, setup) -> None:
    entry = await setup()
    assert entry.state is ConfigEntryState.LOADED
    for entity_id in (STILL, "button.kitchen_tap_dispense_medium", SPARKLING):
        assert state(hass, entity_id) == "unknown"  # a button has no state until it is pressed
    assert state(hass, AMOUNT) == "500"
    assert state(hass, LAST_RESULT) == "unknown"
    assert state(hass, FILTER) == "80.0" and state(hass, CO2) == "60.0"
    assert datetime.fromisoformat(state(hass, MEASURED)) == datetime(2026, 12, 5, 8, 0, tzinfo=UTC)
    assert state(hass, ONLINE) == "on" and state(hass, UPDATE) == "off"
    device = dr.async_get(hass).async_get_device_by_identifier(("grohe_blue", APPLIANCE_ID), entry.entry_id)
    assert device is not None and device.manufacturer == "Grohe" and device.model == "Blue Home"
    assert device.name == "Kitchen tap" and device.sw_version == "01.02.03"
    assert device.serial_number == f"SN-{APPLIANCE_ID}"
    registered = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert sorted(found.unique_id for found in registered) == sorted(
        f"{APPLIANCE_ID}_{key}"
        for key in (
            "dispense_still", "dispense_medium", "dispense_sparkling", "amount", "last_result",
            "remaining_filter", "remaining_co2", "measured_at", "online", "update_available",
        )
    )  # fmt: skip


async def test_the_diagnostic_entities_are_marked_so(hass: HomeAssistant, setup) -> None:
    await setup()
    registry = er.async_get(hass)
    categories = {
        entity_id: registry.async_get(entity_id).entity_category for entity_id in (AMOUNT, MEASURED, ONLINE, UPDATE)
    }
    assert {key: str(value) for key, value in categories.items()} == {
        AMOUNT: "config",
        MEASURED: "diagnostic",
        ONLINE: "diagnostic",
        UPDATE: "diagnostic",
    }


async def test_setup_reads_the_dashboard_once_and_asks_the_tap_nothing(
    hass: HomeAssistant, setup, cloud: FakeCloud
) -> None:
    await setup()
    assert [seen.endpoint for seen in cloud.requests] == ["refresh", "dashboard"]


async def test_the_new_refresh_token_is_stored_without_reloading_the_entry(
    hass: HomeAssistant, setup, cloud: FakeCloud
) -> None:
    entry = await setup()
    coordinator = entry.runtime_data
    assert entry.data[CONF_REFRESH_TOKEN] == "refresh-1"  # the cloud replaced the stored one
    assert SEED not in cloud.refresh_tokens
    cloud.revoke_access_tokens()  # the next request renews the tokens again
    await coordinator.async_refresh()
    assert entry.data[CONF_REFRESH_TOKEN] == "refresh-2"
    assert entry.runtime_data is coordinator and entry.state is ConfigEntryState.LOADED  # no reload


async def test_after_a_restart_the_stored_login_is_used(hass: HomeAssistant, setup, cloud: FakeCloud) -> None:
    entry = await setup()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED and entry.data[CONF_REFRESH_TOKEN] == "refresh-2"
    assert state(hass, ONLINE) == "on"


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        ({"endpoint": "dashboard", "status": 500}, ConfigEntryState.SETUP_RETRY),
        ({"endpoint": "dashboard", "status": 429, "headers": {"Retry-After": "90"}}, ConfigEntryState.SETUP_RETRY),
        ({"endpoint": "dashboard", "status": 403, "json": {"Message": "explicit deny"}}, ConfigEntryState.SETUP_RETRY),
        ({"endpoint": "refresh", "status": 503}, ConfigEntryState.SETUP_RETRY),
        ({"endpoint": "dashboard", "drop": True, "times": 2}, ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_a_cloud_that_does_not_answer_is_tried_again_later(
    hass: HomeAssistant, entry, cloud: FakeCloud, failure: dict, expected: ConfigEntryState
) -> None:
    cloud.fail(failure.pop("endpoint"), **failure)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is expected
    assert not hass.config_entries.flow.async_progress_by_handler("grohe_blue")  # no reauth: the login is fine


async def test_a_tap_that_is_not_on_the_account_is_tried_again_later(
    hass: HomeAssistant, entry, cloud: FakeCloud
) -> None:
    cloud.appliances = [appliance for appliance in cloud.appliances if appliance["appliance_id"] != APPLIANCE_ID]
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


@pytest.mark.parametrize("token", ["not-a-token", ""])
async def test_a_login_that_no_longer_works_asks_for_a_new_one(
    hass: HomeAssistant, entry, cloud: FakeCloud, token
) -> None:
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_REFRESH_TOKEN: token})
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler("grohe_blue")
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]
    assert flows[0]["context"]["entry_id"] == entry.entry_id
    assert cloud.count("dashboard") == 0


async def test_two_taps_of_one_account(hass: HomeAssistant, setup, cloud: FakeCloud, entry) -> None:
    from fake_cloud import blue_home
    from pytest_homeassistant.common import MockConfigEntry

    cloud.appliances.append(blue_home("appliance-2", "Office tap"))
    cloud.refresh_tokens["other-seed"] = "someone@example.com"
    second = MockConfigEntry(
        domain="grohe_blue",
        title="Office tap",
        unique_id="appliance-2",
        version=2,
        data={"email": "someone@example.com", CONF_REFRESH_TOKEN: "other-seed", "appliance_id": "appliance-2"},
    )
    second.add_to_hass(hass)
    await setup()  # Home Assistant sets up every entry of the integration together
    assert second.state is ConfigEntryState.LOADED
    assert state(hass, "number.office_tap_amount") == "500" and state(hass, AMOUNT) == "500"
