"""Home Assistant as a reader only: no pouring, and no request for a measurement, so that no command is sent at all.

This is what a person needs who only wants to see the filter and the CO2 that are left, and would rather not tell the
Grohe cloud when or how much water is poured.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest
from fake_cloud import APPLIANCE_ID, FakeCloud, blue_home
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import async_get_platforms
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
# Nothing is poured and nothing is asked: the setting in which Home Assistant sends no command at all.
SILENT = {"allow_dispense": False, "request_measurement": False}
DISPENSING = (STILL, MEDIUM, SPARKLING, AMOUNT, LAST_RESULT)
# The keys of the entities that stay when dispensing is off: what the tap reports.
READING = {"remaining_filter", "remaining_co2", "measured_at", "online", "update_available"}
OFFICE_ID = "appliance-2"


def endpoints(cloud: FakeCloud) -> list[str]:
    return [seen.endpoint for seen in cloud.requests]


def keys(hass: HomeAssistant, entry: MockConfigEntry, appliance_id: str = APPLIANCE_ID) -> set[str]:
    """Return the keys of the entities that the registry holds for the tap."""
    registered = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    return {found.unique_id.removeprefix(f"{appliance_id}_") for found in registered}


def noisy(caplog: pytest.LogCaptureFixture) -> list[tuple[str, str]]:
    """Return the warnings and errors that were logged, but not the one that Home Assistant gives every custom integration."""
    return [
        (record.name, record.getMessage())
        for record in caplog.records
        if record.levelno >= logging.WARNING and not record.name.startswith("homeassistant.loader")
    ]


def add_the_office_tap(hass: HomeAssistant, cloud: FakeCloud, options: dict[str, Any]) -> MockConfigEntry:
    """Add a second tap of the same account to Home Assistant, without setting it up."""
    cloud.appliances.append(blue_home(OFFICE_ID, "Office tap"))
    cloud.refresh_tokens["other-seed"] = "someone@example.com"
    office = MockConfigEntry(
        domain=DOMAIN,
        title="Office tap",
        unique_id=OFFICE_ID,
        version=2,
        data={"email": "someone@example.com", CONF_REFRESH_TOKEN: "other-seed", CONF_APPLIANCE_ID: OFFICE_ID},
        options=options,
    )
    office.add_to_hass(hass)
    return office


async def let_them_queue() -> None:
    """Give tasks that were just started the time to reach the command lock and wait there."""
    for _ in range(5):
        await asyncio.sleep(0)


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


@pytest.mark.parametrize("entry_options", [SILENT])
@pytest.mark.parametrize("status", [429, 500])
async def test_no_command_follows_an_update_that_failed(
    hass: HomeAssistant, setup, cloud: FakeCloud, freezer, status: int
) -> None:
    await setup()
    cloud.fail("dashboard", status=status)  # the cloud holds the first update back, or fails it
    for minutes in (15, 30, 30):  # that update, the one after the longer wait that follows, and one more
        await poll(hass, freezer, minutes)
    assert cloud.count("dashboard") == 4  # the setup and the three updates: it went on reading
    assert cloud.count("command") == 0


@pytest.mark.parametrize("entry_options", [SILENT])
async def test_no_command_is_sent_to_a_tap_that_is_offline(
    hass: HomeAssistant, setup, cloud: FakeCloud, freezer
) -> None:
    await setup()
    cloud.set_status("connection", 0)
    for _ in range(2):
        await poll(hass, freezer)
    assert state(hass, ONLINE) == "off"
    assert cloud.count("dashboard") == 3 and cloud.count("command") == 0


@pytest.mark.parametrize("entry_options", [SILENT])
async def test_no_command_is_sent_when_the_login_has_ended(
    hass: HomeAssistant, setup, cloud: FakeCloud, freezer
) -> None:
    await setup()
    cloud.revoke_access_tokens()
    cloud.revoke_refresh_tokens()
    await poll(hass, freezer)
    assert hass.config_entries.flow.async_progress_by_handler("grohe_blue")  # a new login is asked for
    assert cloud.count("command") == 0


@pytest.mark.parametrize("entry_options", [READ_ONLY])
async def test_a_tap_that_may_not_pour_is_set_up_without_a_warning(hass: HomeAssistant, setup, caplog) -> None:
    await setup()
    assert noisy(caplog) == []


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


@pytest.mark.parametrize("entry_options", [READ_ONLY])
async def test_dispensing_that_is_off_is_what_a_pour_is_refused_for_when_the_tap_is_offline_too(
    hass: HomeAssistant, setup, cloud: FakeCloud
) -> None:
    entry = await setup()
    cloud.set_status("connection", 0)
    await entry.runtime_data.async_refresh()
    assert state(hass, ONLINE) == "off"
    for call in (
        hass.services.async_call(DOMAIN, "dispense", {"amount_ml": 250, "water_type": "still"}, blocking=True),
        entry.runtime_data.async_dispense(250, WaterType.STILL),
    ):
        with pytest.raises(ServiceValidationError) as raised:
            await call
        assert raised.value.translation_key == "dispensing_disabled"
    assert entry.runtime_data.last_result is None  # the refusal for an offline tap would have been recorded
    assert cloud.count("command") == 0


# -- switching it ---------------------------------------------------------------------------------------------------


async def test_switching_dispensing_off_removes_its_entities_and_on_brings_them_back(
    hass: HomeAssistant, setup, cloud: FakeCloud, caplog: pytest.LogCaptureFixture
) -> None:
    entry = await setup()
    everything = keys(hass, entry)
    assert DISPENSING_ENTITY_KEYS < everything
    platforms = list(async_get_platforms(hass, DOMAIN))
    caplog.clear()
    await set_options(hass, entry, allow_dispense=False)
    assert noisy(caplog) == []
    # Every platform was set up anew: none of the old ones is left loaded next to the new ones.
    assert not [old for old in platforms if any(old is new for new in async_get_platforms(hass, DOMAIN))]
    assert entry.state is ConfigEntryState.LOADED
    # They are gone from the registry, not left behind as unavailable entities, and nothing else went with them.
    assert everything - keys(hass, entry) == DISPENSING_ENTITY_KEYS
    assert keys(hass, entry) == READING
    assert [hass.states.get(entity_id) for entity_id in DISPENSING] == [None] * len(DISPENSING)
    assert state(hass, FILTER) == "80.0"
    caplog.clear()
    await set_options(hass, entry, allow_dispense=True)
    assert noisy(caplog) == []
    assert keys(hass, entry) == everything
    await press(hass, STILL)
    assert cloud.commands() == [{"type": 104, "command": {"tap_type": 1, "tap_amount": 500}}]


async def test_the_option_belongs_to_one_tap(hass: HomeAssistant, entry, setup, cloud: FakeCloud) -> None:
    await setup()  # the first tap is set up completely first, so that its entities are in the registry
    office = add_the_office_tap(hass, cloud, READ_ONLY)
    assert await hass.config_entries.async_setup(office.entry_id)
    await hass.async_block_till_done()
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


async def test_switching_one_tap_off_leaves_the_other_tap_alone(
    hass: HomeAssistant, entry, setup, cloud: FakeCloud
) -> None:
    office = add_the_office_tap(hass, cloud, {})
    await setup()  # both taps, with the defaults
    assert office.state is ConfigEntryState.LOADED
    kitchen_keys = keys(hass, entry)
    kitchen_states = {entity_id: state(hass, entity_id) for entity_id in DISPENSING}
    assert DISPENSING_ENTITY_KEYS < kitchen_keys
    await set_options(hass, office, allow_dispense=False)
    assert keys(hass, office, OFFICE_ID) == READING
    assert hass.states.get("button.office_tap_dispense_still") is None
    assert keys(hass, entry) == kitchen_keys  # nothing of the first tap went with it
    assert {entity_id: state(hass, entity_id) for entity_id in DISPENSING} == kitchen_states


# -- what was left behind -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("entry_options", [READ_ONLY])
async def test_the_entities_of_an_earlier_setup_are_removed_when_the_tap_starts_read_only(
    hass: HomeAssistant, entry, setup
) -> None:
    registry = er.async_get(hass)
    seeded = [
        registry.async_get_or_create(platform, DOMAIN, f"{APPLIANCE_ID}_{key}", config_entry=entry).entity_id
        for platform, key in (
            ("button", "dispense_still"),
            ("button", "dispense_medium"),
            ("button", "dispense_sparkling"),
            ("number", "amount"),
            ("sensor", "last_result"),
        )
    ]
    assert keys(hass, entry) == DISPENSING_ENTITY_KEYS
    await setup()
    assert keys(hass, entry) == READING
    assert [hass.states.get(entity_id) for entity_id in seeded] == [None] * len(seeded)


async def test_the_entities_of_dispensing_go_when_the_cloud_cannot_be_reached_either(
    hass: HomeAssistant, setup, cloud: FakeCloud
) -> None:
    entry = await setup()
    cloud.fail("dashboard", status=503, times=100)
    await set_options(hass, entry, allow_dispense=False)
    assert entry.state is ConfigEntryState.SETUP_RETRY  # the setup waits for the cloud...
    assert keys(hass, entry) == READING  # ...but the entities of pouring do not wait as unavailable ones
    assert [hass.states.get(entity_id) for entity_id in DISPENSING] == [None] * len(DISPENSING)


# -- a pour that waits for its turn ---------------------------------------------------------------------------------


async def test_pours_that_wait_for_their_turn_are_refused_when_dispensing_is_switched_off(
    hass: HomeAssistant, setup, cloud: FakeCloud
) -> None:
    entry = await setup()
    coordinator = entry.runtime_data
    cloud.command_gate = asyncio.Event()
    pours = [asyncio.create_task(coordinator.async_dispense(250, WaterType.STILL)) for _ in range(3)]
    await asyncio.wait_for(cloud.command_arrived.wait(), 10)  # the first is in the cloud, the others wait for it
    await let_them_queue()
    await set_options(hass, entry, allow_dispense=False)
    assert entry.state is ConfigEntryState.LOADED and not entry.runtime_data.allow_dispense
    cloud.command_gate.set()
    first, *others = await asyncio.gather(*pours, return_exceptions=True)
    assert first is None  # it had left before the option was saved: nobody can call it back
    assert [type(error) for error in others] == [ServiceValidationError] * 2
    assert {error.translation_key for error in others} == {"dispensing_disabled"}
    assert cloud.commands() == [{"type": 104, "command": {"tap_type": 1, "tap_amount": 250}}]
    assert coordinator.last_result is not None and coordinator.last_result.result == "accepted"


@pytest.mark.parametrize("entry_options", [{"request_measurement": True}])
async def test_a_pour_that_waits_behind_a_request_for_a_measurement_is_refused_too(
    hass: HomeAssistant, setup, cloud: FakeCloud
) -> None:
    entry = await setup()
    coordinator = entry.runtime_data
    cloud.command_gate = asyncio.Event()
    update = asyncio.create_task(coordinator.async_refresh())  # asks the tap to measure first
    await asyncio.wait_for(cloud.command_arrived.wait(), 10)
    pour = asyncio.create_task(coordinator.async_dispense(250, WaterType.STILL))
    await let_them_queue()
    await set_options(hass, entry, allow_dispense=False)
    cloud.command_gate.set()
    await update
    with pytest.raises(ServiceValidationError) as raised:
        await pour
    assert raised.value.translation_key == "dispensing_disabled"
    assert cloud.count("command") == 1 and cloud.commands() == []  # the measurement request only
