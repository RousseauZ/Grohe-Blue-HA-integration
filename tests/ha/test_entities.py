"""The buttons, the amount, the sensors and the actions."""

from __future__ import annotations

import asyncio

import pytest
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr

from .conftest import ADDRESS, state

AMOUNT = "number.kitchen_amount"
LAST_RESULT = "sensor.kitchen_last_result"
CONNECTED = "binary_sensor.kitchen_connected"


async def press(hass: HomeAssistant, entity_id: str) -> None:
    await hass.services.async_call("button", "press", {"entity_id": entity_id}, blocking=True)


async def test_the_entities_of_a_tap(hass: HomeAssistant, setup) -> None:
    entry = await setup()
    for entity_id in (
        "button.kitchen_dispense_still",
        "button.kitchen_dispense_medium",
        "button.kitchen_dispense_sparkling",
        "button.kitchen_stop",
    ):
        assert state(hass, entity_id) == "unknown"
    assert state(hass, AMOUNT) == "500"
    assert state(hass, LAST_RESULT) == "unknown"
    assert state(hass, CONNECTED) == "off"
    device = dr.async_get(hass).async_get_device_by_identifier(("grohe_blue", ADDRESS), entry.entry_id)
    assert device is not None and device.manufacturer == "Grohe" and device.model == "Blue Home"


async def test_a_button_pours_the_set_amount_of_its_water_type(hass: HomeAssistant, setup, tap) -> None:
    await setup()
    await hass.services.async_call("number", "set_value", {"entity_id": AMOUNT, "value": 250}, blocking=True)
    await press(hass, "button.kitchen_dispense_sparkling")
    assert tap.received[-1].split(":")[2:4] == ["250", "3"]
    assert state(hass, LAST_RESULT) == "success"
    attributes = hass.states.get(LAST_RESULT).attributes
    assert attributes["command"] == "dispense" and attributes["amount_ml"] == 250
    assert attributes["water_type"] == "sparkling" and attributes["code"] == 0
    # Home Assistant holds the connection for the pour, so the stop button goes out at once.
    assert state(hass, CONNECTED) == "on"
    await press(hass, "button.kitchen_stop")
    assert tap.received[-1].split(":")[2:4] == ["0", "0"] and tap.connects == 1


async def test_the_connection_is_released_after_the_pour(hass: HomeAssistant, setup, tap) -> None:
    await setup()
    await hass.services.async_call("number", "set_value", {"entity_id": AMOUNT, "value": 100}, blocking=True)
    await press(hass, "button.kitchen_dispense_still")
    # 0.82 s + 100 ml x 0.0297 s/ml + the test margin of 0.1 s
    await asyncio.sleep(4.0)
    await hass.async_block_till_done()
    assert state(hass, CONNECTED) == "off" and tap.disconnects == 1


async def test_no_second_pour_while_the_first_runs_but_stop_always_goes_out(hass: HomeAssistant, setup, tap) -> None:
    await setup()
    await press(hass, "button.kitchen_dispense_still")
    with pytest.raises(HomeAssistantError) as raised:
        await press(hass, "button.kitchen_dispense_sparkling")
    assert raised.value.translation_key == "still_pouring"
    assert raised.value.translation_placeholders == {"name": "Kitchen"}
    # Refused before anything was sent: the last result is still the tap's answer to the first pour.
    assert state(hass, LAST_RESULT) == "success"
    assert hass.states.get(LAST_RESULT).attributes["water_type"] == "still"
    await press(hass, "button.kitchen_stop")
    await press(hass, "button.kitchen_dispense_sparkling")
    assert [text.split(":")[2:4] for text in tap.received] == [["500", "1"], ["0", "0"], ["500", "3"]]


async def test_a_dispense_refused_as_busy_leaves_the_last_result(hass: HomeAssistant, setup, tap) -> None:
    await setup()
    await press(hass, "button.kitchen_stop")
    before = hass.states.get(LAST_RESULT)
    tap.answer_delay = 0.2
    first = hass.async_create_task(press(hass, "button.kitchen_stop"))
    while len(tap.received) < 2:  # the second stop is on its way
        await asyncio.sleep(0.005)
    with pytest.raises(HomeAssistantError) as raised:
        await press(hass, "button.kitchen_dispense_sparkling")
    assert raised.value.translation_key == "busy"
    # Refused before anything was sent: "Last result" is still the answer to the first stop.
    after = hass.states.get(LAST_RESULT)
    assert len(tap.received) == 2 and (after.state, after.attributes) == (before.state, before.attributes)
    await first


async def test_a_dispense_is_refused_while_the_answer_to_a_cancelled_one_may_still_come(
    hass: HomeAssistant, setup, tap
) -> None:
    await setup()
    await press(hass, "button.kitchen_stop")
    before = hass.states.get(LAST_RESULT)
    tap.answer_delay = 0.2
    first = hass.async_create_task(press(hass, "button.kitchen_dispense_still"))
    while len(tap.received) < 2:
        await asyncio.sleep(0.005)
    first.cancel()  # as when an automation is stopped: the dispense reached the tap, its answer is still to come
    with pytest.raises(asyncio.CancelledError):
        await first
    with pytest.raises(HomeAssistantError) as raised:
        await press(hass, "button.kitchen_dispense_sparkling")
    assert raised.value.translation_key == "busy"
    after = hass.states.get(LAST_RESULT)
    assert len(tap.received) == 2 and (after.state, after.attributes) == (before.state, before.attributes)
    await asyncio.sleep(0.3)  # the answer comes, and the link is held for the pour it started
    assert state(hass, CONNECTED) == "on"


async def test_the_dispense_action(hass: HomeAssistant, setup, tap) -> None:
    await setup()
    await hass.services.async_call("grohe_blue", "dispense", {"amount_ml": 1500, "water_type": "medium"}, blocking=True)
    assert tap.received[-1].split(":")[2:4] == ["1500", "2"]
    await hass.services.async_call("grohe_blue", "stop", {}, blocking=True)
    assert tap.received[-1].split(":")[2:4] == ["0", "0"]


async def test_the_actions_take_a_device(hass: HomeAssistant, setup, tap, caplog: pytest.LogCaptureFixture) -> None:
    entry = await setup()
    device = dr.async_get(hass).async_get_device_by_identifier(("grohe_blue", ADDRESS), entry.entry_id)
    await hass.services.async_call(
        "grohe_blue", "dispense", {"device_id": device.id, "amount_ml": 200, "water_type": "still"}, blocking=True
    )
    assert len(tap.received) == 1
    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call("grohe_blue", "stop", {"device_id": "nope"}, blocking=True)
    assert raised.value.translation_key == "unknown_device"
    # No use of what Home Assistant has deprecated, such as DeviceEntry.config_entries.
    assert "Detected that custom integration" not in caplog.text


@pytest.mark.parametrize("data", [{"amount_ml": 50, "water_type": "still"}, {"amount_ml": 500, "water_type": "hot"}])
async def test_the_dispense_action_refuses_what_the_dial_never_sends(hass: HomeAssistant, setup, tap, data) -> None:
    await setup()
    with pytest.raises(Exception):  # noqa: B017 - the schema's own error type
        await hass.services.async_call("grohe_blue", "dispense", data, blocking=True)
    assert tap.received == []


async def test_a_refused_key_shows_an_error_and_asks_for_the_key_again(hass: HomeAssistant, setup, tap) -> None:
    tap.key = b"the key after pairing again"
    entry = await setup()
    with pytest.raises(HomeAssistantError) as raised:
        await press(hass, "button.kitchen_dispense_still")
    assert raised.value.translation_key == "invalid_hmac"
    assert state(hass, LAST_RESULT) == "invalid_hmac"
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler("grohe_blue")
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]
    assert flows[0]["context"]["entry_id"] == entry.entry_id


@pytest.mark.parametrize(
    ("quirk", "value", "key"),
    [
        ("refuse_connect", True, "connect_failed"),
        ("answers", False, "no_response"),
        ("break_on_write", True, "connection_lost"),
        ("forced_code", 4, "appliance_internal_error"),
        ("forced_code", 3, "guest_mode_disabled"),
        ("forced_code", 2, "timestamp_expired"),
    ],
)
async def test_failures_are_errors_and_the_last_result(hass: HomeAssistant, setup, tap, quirk, value, key) -> None:
    setattr(tap, quirk, value)
    await setup()
    with pytest.raises(HomeAssistantError) as raised:
        await press(hass, "button.kitchen_stop")
    assert raised.value.translation_key == key
    assert state(hass, LAST_RESULT) == key


async def test_an_unknown_answer(hass: HomeAssistant, setup, tap) -> None:
    tap.forced_code = 9
    await setup()
    with pytest.raises(HomeAssistantError) as raised:
        await press(hass, "button.kitchen_stop")
    assert raised.value.translation_key == "unknown_code"
    assert hass.states.get(LAST_RESULT).attributes["code"] == 9


async def test_a_tap_out_of_reach(hass: HomeAssistant, entry, tap, enable_bluetooth) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert state(hass, "button.kitchen_stop") == "unavailable"
    # Settings and results of Home Assistant itself stay usable.
    assert state(hass, AMOUNT) == "500" and state(hass, CONNECTED) == "off"
    with pytest.raises(HomeAssistantError) as raised:
        await entry.runtime_data.async_stop()
    assert raised.value.translation_key == "not_found"


async def test_unloading_releases_the_tap(hass: HomeAssistant, setup, tap) -> None:
    entry = await setup()
    await press(hass, "button.kitchen_dispense_still")
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert tap.disconnects == 1
