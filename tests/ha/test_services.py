"""The action grohe_blue.dispense."""

from __future__ import annotations

from typing import Any

import pytest
from fake_cloud import APPLIANCE_ID, FakeCloud, blue_home
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant.common import MockConfigEntry

from custom_components.grohe_blue.cloud import WaterType
from custom_components.grohe_blue.const import CONF_APPLIANCE_ID, CONF_REFRESH_TOKEN, DOMAIN

from .conftest import LAST_RESULT, state


async def dispense(hass: HomeAssistant, **data: Any) -> None:
    await hass.services.async_call(DOMAIN, "dispense", data, blocking=True)


def device_id(hass: HomeAssistant, appliance_id: str = APPLIANCE_ID) -> str:
    [entry] = [found for found in hass.config_entries.async_entries(DOMAIN) if found.unique_id == appliance_id]
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, appliance_id), entry.entry_id)
    assert device is not None
    return device.id


@pytest.fixture
async def two_taps(hass: HomeAssistant, setup, cloud: FakeCloud) -> MockConfigEntry:
    """Set up the tap of the stand-in and a second one of the same account."""
    cloud.appliances.append(blue_home("appliance-2", "Office tap"))
    cloud.refresh_tokens["other-seed"] = "someone@example.com"
    second = MockConfigEntry(
        domain=DOMAIN,
        title="Office tap",
        unique_id="appliance-2",
        version=2,
        data={"email": "someone@example.com", CONF_REFRESH_TOKEN: "other-seed", CONF_APPLIANCE_ID: "appliance-2"},
    )
    second.add_to_hass(hass)
    await setup()  # Home Assistant sets up every entry of the integration together
    return second


@pytest.mark.parametrize(
    ("water", "tap_type"), [("still", 1), ("medium", 2), ("sparkling", 3)], ids=["still", "medium", "sparkling"]
)
async def test_the_action_pours(hass: HomeAssistant, setup, cloud: FakeCloud, water: str, tap_type: int) -> None:
    await setup()
    await dispense(hass, amount_ml=250, water_type=water)  # one tap: no device needed
    assert cloud.commands() == [{"type": 104, "command": {"tap_type": tap_type, "tap_amount": 250}}]
    assert state(hass, LAST_RESULT) == "accepted"


async def test_the_action_takes_the_device_and_an_amount_as_text(hass: HomeAssistant, setup, cloud: FakeCloud) -> None:
    await setup()
    await dispense(hass, device_id=device_id(hass), amount_ml="1500", water_type="sparkling")
    assert cloud.commands() == [{"type": 104, "command": {"tap_type": 3, "tap_amount": 1500}}]


@pytest.mark.parametrize(
    "data",
    [
        {"amount_ml": 99, "water_type": "still"},
        {"amount_ml": 2001, "water_type": "still"},
        {"amount_ml": "a lot", "water_type": "still"},
        {"amount_ml": 250, "water_type": "hot"},
        {"amount_ml": 250},
        {"water_type": "still"},
    ],
    ids=["too little", "too much", "not a number", "unknown water", "no water type", "no amount"],
)
async def test_the_action_refuses_what_it_cannot_pour(
    hass: HomeAssistant, setup, cloud: FakeCloud, data: dict[str, Any]
) -> None:
    await setup()
    with pytest.raises(Exception) as raised:
        await dispense(hass, **data)
    assert not isinstance(raised.value, HomeAssistantError)
    assert cloud.commands() == [] and state(hass, LAST_RESULT) == "unknown"


async def test_the_borders_of_the_range_are_allowed(hass: HomeAssistant, setup, cloud: FakeCloud) -> None:
    await setup()
    await dispense(hass, amount_ml=100, water_type="still")
    await dispense(hass, amount_ml=2000, water_type="still")
    assert [command["command"]["tap_amount"] for command in cloud.commands()] == [100, 2000]


async def test_the_coordinator_refuses_an_amount_out_of_range_too(hass: HomeAssistant, setup, cloud: FakeCloud) -> None:
    entry = await setup()
    with pytest.raises(ServiceValidationError) as raised:
        await entry.runtime_data.async_dispense(50, WaterType.STILL)
    assert raised.value.translation_key == "amount_out_of_range"
    assert raised.value.translation_placeholders == {"name": "Kitchen tap", "amount": "50", "min": "100", "max": "2000"}
    assert cloud.commands() == [] and state(hass, LAST_RESULT) == "unknown"  # nothing was sent, nothing recorded


async def test_with_several_taps_the_device_decides(hass: HomeAssistant, two_taps, cloud: FakeCloud) -> None:
    await dispense(hass, device_id=device_id(hass, "appliance-2"), amount_ml=300, water_type="medium")
    await dispense(hass, device_id=device_id(hass), amount_ml=200, water_type="still")
    commands = [
        (seen.path.split("/")[-2], seen.body["command"]) for seen in cloud.requests if seen.endpoint == "command"
    ]
    assert commands == [
        ("appliance-2", {"tap_type": 2, "tap_amount": 300}),
        (APPLIANCE_ID, {"tap_type": 1, "tap_amount": 200}),
    ]
    assert state(hass, LAST_RESULT) == "accepted" and state(hass, "sensor.office_tap_last_result") == "accepted"


async def test_with_several_taps_the_device_has_to_be_chosen(hass: HomeAssistant, two_taps, cloud: FakeCloud) -> None:
    with pytest.raises(ServiceValidationError) as raised:
        await dispense(hass, amount_ml=300, water_type="still")
    assert raised.value.translation_key == "choose_device" and cloud.commands() == []


async def test_a_device_that_does_not_exist(hass: HomeAssistant, setup, cloud: FakeCloud) -> None:
    await setup()
    with pytest.raises(ServiceValidationError) as raised:
        await dispense(hass, device_id="no-such-device", amount_ml=300, water_type="still")
    assert raised.value.translation_key == "unknown_device" and cloud.commands() == []


async def test_an_empty_device_is_no_device(hass: HomeAssistant, setup, cloud: FakeCloud) -> None:
    await setup()
    await dispense(hass, device_id="", amount_ml=300, water_type="still")  # the only tap is used
    assert len(cloud.commands()) == 1


async def test_a_device_of_another_integration(hass: HomeAssistant, setup, cloud: FakeCloud) -> None:
    entry = await setup()
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("other", "x")}, name="Something else"
    )
    with pytest.raises(ServiceValidationError) as raised:
        await dispense(hass, device_id=device.id, amount_ml=300, water_type="still")
    assert raised.value.translation_key == "unknown_device" and cloud.commands() == []
    assert entry.runtime_data.last_result is None


async def test_without_a_loaded_tap(hass: HomeAssistant, setup, cloud: FakeCloud) -> None:
    entry = await setup()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    with pytest.raises(ServiceValidationError) as raised:
        await dispense(hass, amount_ml=300, water_type="still")
    assert raised.value.translation_key == "no_tap" and cloud.commands() == []
    # The device of a tap that is not loaded is not one to pour from either.
    with pytest.raises(ServiceValidationError) as raised:
        await dispense(hass, device_id=device_id(hass), amount_ml=300, water_type="still")
    assert raised.value.translation_key == "unknown_device"
