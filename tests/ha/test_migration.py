"""A tap of the Bluetooth version (0.1.0) carries over to the cloud: its device and its entities stay."""

from __future__ import annotations

import pytest
from fake_cloud import APPLIANCE_ID, EMAIL, PASSWORD, FakeCloud
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.grohe_blue.const import CONF_REFRESH_TOKEN, DOMAIN

from .conftest import press, state

ADDRESS = "AA:BB:CC:DD:EE:FF"
# What version 1 registered: the unique id of an entity was the Bluetooth address and its key.
KEPT = {
    "button": ["dispense_still", "dispense_medium", "dispense_sparkling"],
    "number": ["amount"],
    "sensor": ["last_result"],
}
DROPPED = {"button": ["stop"], "binary_sensor": ["connected"]}


@pytest.fixture
def old_entry(hass: HomeAssistant) -> MockConfigEntry:
    """Return the entry of a tap as version 1 left it, with its device and entities in the registries."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Kitchen",
        unique_id=ADDRESS,
        version=1,
        data={"address": ADDRESS, "user_id": "a-user-id", "preshared_key": "a-key", "appliance_id": APPLIANCE_ID},
    )
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, ADDRESS)},
        connections={(dr.CONNECTION_BLUETOOTH, ADDRESS)},
        name="Kitchen",
        manufacturer="Grohe",
        model="Blue Home",
    )
    registry = er.async_get(hass)
    for table in (KEPT, DROPPED):
        for domain, keys in table.items():
            for key in keys:
                registry.async_get_or_create(
                    domain,
                    DOMAIN,
                    f"{ADDRESS}_{key}",
                    config_entry=entry,
                    device_id=device.id,
                    suggested_object_id=f"kitchen_{key}",
                    translation_key=key,
                )
    return entry


async def test_an_old_entry_is_carried_over_and_asks_for_a_login(
    hass: HomeAssistant, old_entry: MockConfigEntry, cloud: FakeCloud
) -> None:
    devices, entities = dr.async_get(hass), er.async_get(hass)
    device_id = devices.async_get_device_by_identifier((DOMAIN, ADDRESS), old_entry.entry_id).id
    ids_before = {(found.domain, found.unique_id): found.entity_id for found in entities.entities.values()}
    assert not await hass.config_entries.async_setup(old_entry.entry_id)
    await hass.async_block_till_done()
    # The Bluetooth key and user id are of no use any more, and are gone; the tap is known by its appliance id.
    assert old_entry.version == 2 and old_entry.data == {"appliance_id": APPLIANCE_ID}
    assert old_entry.unique_id == APPLIANCE_ID and old_entry.title == "Kitchen"
    assert old_entry.state is ConfigEntryState.SETUP_ERROR
    # Without a login, setting it up asks for one.
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == SOURCE_REAUTH and flow["context"]["entry_id"] == old_entry.entry_id
    assert cloud.requests == []
    # The device is the same, now named after the appliance, without the Bluetooth connection.
    device = devices.async_get(device_id)
    assert device is not None and device.identifiers == {(DOMAIN, APPLIANCE_ID)} and not device.connections
    # The entities that carry over keep their entity ids (so that automations keep working); the others are gone.
    remaining = {(found.domain, found.unique_id): found.entity_id for found in entities.entities.values()}
    assert remaining == {
        (domain, f"{APPLIANCE_ID}_{key}"): ids_before[(domain, f"{ADDRESS}_{key}")]
        for domain, keys in KEPT.items()
        for key in keys
    }


async def test_after_logging_in_the_old_entities_work_again(
    hass: HomeAssistant, old_entry: MockConfigEntry, cloud: FakeCloud
) -> None:
    assert not await hass.config_entries.async_setup(old_entry.entry_id)
    await hass.async_block_till_done()
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {"email": EMAIL, "password": PASSWORD})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert old_entry.state is ConfigEntryState.LOADED
    assert old_entry.data == {
        "appliance_id": APPLIANCE_ID,
        "email": EMAIL,
        CONF_REFRESH_TOKEN: old_entry.data[CONF_REFRESH_TOKEN],
    }
    # The buttons, the amount and the last result are the ones of before; the new sensors are added to the device.
    assert state(hass, "number.kitchen_amount") == "500" and state(hass, "sensor.kitchen_last_result") == "unknown"
    await press(hass, "button.kitchen_dispense_sparkling")
    assert cloud.commands() == [{"type": 104, "command": {"tap_type": 3, "tap_amount": 500}}]
    assert state(hass, "sensor.kitchen_last_result") == "accepted"
    registered = er.async_entries_for_config_entry(er.async_get(hass), old_entry.entry_id)
    assert len(registered) == 10 and {found.device_id for found in registered} == {registered[0].device_id}
    assert hass.states.get("button.kitchen_stop") is None and hass.states.get("binary_sensor.kitchen_connected") is None


async def test_an_old_entry_without_an_appliance_cannot_be_carried_over(hass: HomeAssistant, cloud: FakeCloud) -> None:
    entry = MockConfigEntry(domain=DOMAIN, title="Kitchen", unique_id=ADDRESS, version=1, data={"address": ADDRESS})
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.MIGRATION_ERROR and entry.version == 1 and entry.unique_id == ADDRESS


async def test_an_entry_of_a_newer_version_is_left_alone(hass: HomeAssistant, cloud: FakeCloud) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Kitchen",
        unique_id=APPLIANCE_ID,
        version=3,
        data={"email": EMAIL, CONF_REFRESH_TOKEN: "x", "appliance_id": APPLIANCE_ID},
    )
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.MIGRATION_ERROR and entry.version == 3 and cloud.requests == []
    assert entry.data[CONF_REFRESH_TOKEN] == "x"
