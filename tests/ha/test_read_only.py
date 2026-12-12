"""Home Assistant as a reader only: no pouring, and no request for a measurement, so that no command is sent at all.

This is what a person needs who only wants to see the filter and the CO2 that are left, and would rather not tell the
Grohe cloud when or how much water is poured.
"""

from __future__ import annotations

from typing import Any

import pytest
from fake_cloud import APPLIANCE_ID, FakeCloud, blue_home
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.grohe_blue.cloud import WaterType
from custom_components.grohe_blue.config_flow import OPTIONS_SCHEMA
from custom_components.grohe_blue.const import CONF_APPLIANCE_ID, CONF_REFRESH_TOKEN, DISPENSING_ENTITY_KEYS, DOMAIN

from .conftest import (
    AMOUNT,
    CO2,
    FILTER,
    LAST_RESULT,
    MEASURED,
    MEDIUM,
    ONLINE,
    SPARKLING,
    STILL,
    UPDATE,
    poll,
    press,
    state,
)

READ_ONLY = {"allow_dispense": False}
DISPENSING = (STILL, MEDIUM, SPARKLING, AMOUNT, LAST_RESULT)
# The keys of the entities that stay when dispensing is off: what the tap reports.
READING = {"remaining_filter", "remaining_co2", "measured_at", "online", "update_available"}


def endpoints(cloud: FakeCloud) -> list[str]:
    return [seen.endpoint for seen in cloud.requests]


def keys(hass: HomeAssistant, entry: MockConfigEntry) -> set[str]:
    """Return the keys of the entities that the registry holds for the tap."""
    registered = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    return {found.unique_id.removeprefix(f"{APPLIANCE_ID}_") for found in registered}


async def set_options(hass: HomeAssistant, entry: MockConfigEntry, **changes: Any) -> None:
    """Change the options through the form, as a person does, and wait for the entry to reload."""
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], {**OPTIONS_SCHEMA({}), **entry.options, **changes}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()


def device_id(hass: HomeAssistant, entry: MockConfigEntry) -> str:
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, entry.unique_id), entry.entry_id)
    assert device is not None
    return device.id


# -- the defaults ---------------------------------------------------------------------------------------------------


def test_the_options_default_to_pouring_allowed_and_no_request_for_a_measurement() -> None:
    assert OPTIONS_SCHEMA({}) == {"allow_dispense": True, "scan_interval": 15, "request_measurement": False}


async def test_by_default_the_tap_may_pour_and_is_not_asked_to_measure(
    hass: HomeAssistant, setup, cloud: FakeCloud, freezer
) -> None:
    entry = await setup()
    assert entry.options == {}
    assert entry.runtime_data.allow_dispense and not entry.runtime_data.request_measurement
    assert state(hass, STILL) == "unknown"  # the buttons are there
    await poll(hass, freezer)
    assert endpoints(cloud) == ["refresh", "dashboard", "dashboard"]  # a poll reads the dashboard and sends nothing


async def test_options_saved_before_this_option_keep_their_choices(
    hass: HomeAssistant, entry, cloud: FakeCloud
) -> None:
    # What version 0.2.0 saved: no "allow_dispense", and a request for a measurement that was chosen on purpose.
    hass.config_entries.async_update_entry(entry, options={"scan_interval": 15, "request_measurement": True})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.allow_dispense and entry.runtime_data.request_measurement
    assert state(hass, STILL) == "unknown" and state(hass, LAST_RESULT) == "unknown"


# -- a tap that may not pour ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("entry_options", [READ_ONLY])
async def test_a_tap_that_may_not_pour_has_only_the_sensors(hass: HomeAssistant, setup) -> None:
    entry = await setup()
    assert keys(hass, entry) == READING
    for entity_id in DISPENSING:
        assert hass.states.get(entity_id) is None, entity_id
    assert state(hass, FILTER) == "80.0" and state(hass, CO2) == "60.0"
    assert state(hass, ONLINE) == "on" and state(hass, UPDATE) == "off" and state(hass, MEASURED) != "unknown"


@pytest.mark.parametrize("entry_options", [READ_ONLY])
async def test_a_tap_that_may_not_pour_is_sent_no_command_at_all(
    hass: HomeAssistant, setup, cloud: FakeCloud, freezer
) -> None:
    await setup()
    for _ in range(8):  # two hours of updates
        await poll(hass, freezer)
    assert cloud.count("dashboard") == 9  # the setup and the eight updates
    assert cloud.count("command") == 0
    assert set(endpoints(cloud)) <= {"refresh", "dashboard"}  # the login is renewed, the dashboard is read


@pytest.mark.parametrize("entry_options", [{"allow_dispense": False, "request_measurement": True}])
async def test_the_two_options_are_independent(hass: HomeAssistant, setup, cloud: FakeCloud, freezer) -> None:
    await setup()
    await poll(hass, freezer)
    # Asking the tap to measure is the business of its own option; nothing that pours is ever sent.
    assert endpoints(cloud) == ["refresh", "dashboard", "command", "dashboard"]
    assert cloud.requests[2].body == {"type": 104, "command": {"get_current_measurement": True}}
    assert cloud.commands() == []


@pytest.mark.parametrize("entry_options", [READ_ONLY])
async def test_the_action_is_refused_and_sends_nothing(hass: HomeAssistant, setup, cloud: FakeCloud) -> None:
    await setup()
    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(DOMAIN, "dispense", {"amount_ml": 250, "water_type": "still"}, blocking=True)
    assert raised.value.translation_domain == DOMAIN and raised.value.translation_key == "dispensing_disabled"
    assert raised.value.translation_placeholders == {"name": "Kitchen tap"}
    assert str(raised.value).startswith("Dispensing is switched off for Kitchen tap")
    assert endpoints(cloud) == ["refresh", "dashboard"]  # nothing was sent for it


@pytest.mark.parametrize("entry_options", [READ_ONLY])
async def test_the_coordinator_itself_refuses_and_records_nothing(hass: HomeAssistant, setup, cloud: FakeCloud) -> None:
    entry = await setup()
    for amount in (250, 50):  # a bad amount as well: the first thing that is refused is the pouring itself
        with pytest.raises(ServiceValidationError) as raised:
            await entry.runtime_data.async_dispense(amount, WaterType.STILL)
        assert raised.value.translation_key == "dispensing_disabled"
    assert entry.runtime_data.last_result is None
    assert endpoints(cloud) == ["refresh", "dashboard"]


# -- switching it ---------------------------------------------------------------------------------------------------


async def test_switching_dispensing_off_removes_its_entities_and_on_brings_them_back(
    hass: HomeAssistant, setup, cloud: FakeCloud
) -> None:
    entry = await setup()
    everything = keys(hass, entry)
    assert DISPENSING_ENTITY_KEYS < everything
    await set_options(hass, entry, allow_dispense=False)
    assert entry.state is ConfigEntryState.LOADED
    # They are gone from the registry, not left behind as unavailable entities, and nothing else went with them.
    assert everything - keys(hass, entry) == DISPENSING_ENTITY_KEYS
    assert keys(hass, entry) == READING
    assert [hass.states.get(entity_id) for entity_id in DISPENSING] == [None] * len(DISPENSING)
    assert state(hass, FILTER) == "80.0"
    await set_options(hass, entry, allow_dispense=True)
    assert keys(hass, entry) == everything
    await press(hass, STILL)
    assert cloud.commands() == [{"type": 104, "command": {"tap_type": 1, "tap_amount": 500}}]


async def test_the_option_belongs_to_one_tap(hass: HomeAssistant, entry, setup, cloud: FakeCloud) -> None:
    cloud.appliances.append(blue_home("appliance-2", "Office tap"))
    cloud.refresh_tokens["other-seed"] = "someone@example.com"
    office = MockConfigEntry(
        domain=DOMAIN,
        title="Office tap",
        unique_id="appliance-2",
        version=2,
        data={"email": "someone@example.com", CONF_REFRESH_TOKEN: "other-seed", CONF_APPLIANCE_ID: "appliance-2"},
        options=READ_ONLY,
    )
    office.add_to_hass(hass)
    await setup()  # Home Assistant sets up every entry of the integration together
    assert office.state is ConfigEntryState.LOADED
    assert state(hass, STILL) == "unknown" and hass.states.get("button.office_tap_dispense_still") is None
    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(
            DOMAIN,
            "dispense",
            {"device_id": device_id(hass, office), "amount_ml": 250, "water_type": "still"},
            blocking=True,
        )
    assert raised.value.translation_key == "dispensing_disabled"
    assert raised.value.translation_placeholders == {"name": "Office tap"}
    assert cloud.commands() == []
    await hass.services.async_call(
        DOMAIN,
        "dispense",
        {"device_id": device_id(hass, entry), "amount_ml": 250, "water_type": "still"},
        blocking=True,
    )
    assert [seen.path.split("/")[-2] for seen in cloud.requests if seen.endpoint == "command"] == [APPLIANCE_ID]
