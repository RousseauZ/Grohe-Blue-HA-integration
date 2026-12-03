"""A restart, Home Assistant stopping, a refresh on request, a stopped automation, and a tap that is out of reach."""

from __future__ import annotations

import asyncio
import logging

import pytest
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import mock_restore_cache_with_extra_data

from .conftest import state

AMOUNT = "number.kitchen_amount"
LAST_RESULT = "sensor.kitchen_last_result"
CONNECTED = "binary_sensor.kitchen_connected"
STOP = "button.kitchen_stop"


async def test_the_amount_and_the_last_result_survive_a_restart(hass: HomeAssistant, setup, tap) -> None:
    before = {"command": "stop", "amount_ml": None, "water_type": None, "code": 2, "at": "2026-12-01T08:00:00+00:00"}
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(AMOUNT, "250"),
                {
                    "native_max_value": 2000.0,
                    "native_min_value": 100.0,
                    "native_step": 10.0,
                    "native_unit_of_measurement": "mL",
                    "native_value": 250.0,
                },
            ),
            (State(LAST_RESULT, "timestamp_expired", before), {}),
        ],
    )
    await setup()
    assert state(hass, AMOUNT) == "250"
    assert state(hass, LAST_RESULT) == "timestamp_expired"
    assert dict(hass.states.get(LAST_RESULT).attributes).items() >= before.items()
    # The restored amount is the one the buttons pour, and a new command replaces the restored result.
    await hass.services.async_call("button", "press", {"entity_id": "button.kitchen_dispense_still"}, blocking=True)
    assert tap.received[-1].split(":")[2:4] == ["250", "1"]
    assert state(hass, LAST_RESULT) == "success"
    assert hass.states.get(LAST_RESULT).attributes["command"] == "dispense"


async def test_an_amount_outside_the_range_is_not_restored(hass: HomeAssistant, setup) -> None:
    mock_restore_cache_with_extra_data(
        hass,
        [(State(AMOUNT, "5000"), {"native_value": 5000.0, "native_unit_of_measurement": "mL"})],
    )
    await setup()
    assert state(hass, AMOUNT) == "500"


async def test_home_assistant_stopping_releases_the_tap(
    hass: HomeAssistant, setup, tap, caplog: pytest.LogCaptureFixture
) -> None:
    entry = await setup()
    await hass.services.async_call("button", "press", {"entity_id": "button.kitchen_dispense_still"}, blocking=True)
    assert state(hass, CONNECTED) == "on"
    # Home Assistant does not unload its entries when it stops; the integration lets go by itself.
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert tap.disconnects == 1 and not entry.runtime_data.session.connected
    # Nothing is sent after that, and unloading afterwards goes without errors.
    with pytest.raises(HomeAssistantError):
        await entry.runtime_data.async_stop()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert len(tap.received) == 1
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


async def test_a_refresh_on_request_asks_nothing_of_the_tap(
    hass: HomeAssistant, setup, tap, caplog: pytest.LogCaptureFixture
) -> None:
    assert await async_setup_component(hass, "homeassistant", {})
    await setup()
    await hass.services.async_call("button", "press", {"entity_id": STOP}, blocking=True)
    await hass.services.async_call(
        "homeassistant",
        "update_entity",
        {"entity_id": [AMOUNT, LAST_RESULT, CONNECTED, STOP]},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert len(tap.received) == 1 and state(hass, LAST_RESULT) == "success"
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


async def test_a_script_stopped_while_the_tap_does_not_answer_logs_no_error(
    hass: HomeAssistant, setup, tap, caplog: pytest.LogCaptureFixture
) -> None:
    entry = await setup()
    script = {"sequence": [{"action": "button.press", "target": {"entity_id": STOP}}]}
    assert await async_setup_component(hass, "script", {"script": {"stop_tap": script}})
    tap.answers = False
    await hass.services.async_call("script", "turn_on", {"entity_id": "script.stop_tap"})
    while not tap.received:
        await asyncio.sleep(0.005)
    # Stopping the script cancels its press while the stop waits for the tap's answer.
    await hass.services.async_call("script", "turn_off", {"entity_id": "script.stop_tap"}, blocking=True)
    assert entry.runtime_data.session.counters.cancelled == 1
    await asyncio.sleep(0.2)  # the short wait after a stop passes, and the link goes without an answer
    await hass.async_block_till_done()
    assert state(hass, CONNECTED) == "off"
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


async def test_a_script_stopped_while_the_tap_is_let_go_turns_connected_off(
    hass: HomeAssistant, setup, tap, caplog: pytest.LogCaptureFixture
) -> None:
    entry = await setup()
    session = entry.runtime_data.session
    script = {"sequence": [{"action": "button.press", "target": {"entity_id": STOP}}]}
    assert await async_setup_component(hass, "script", {"script": {"stop_tap": script}})
    tap.answers = False
    tap.disconnect_delay = 0.5  # letting go takes a moment, as through a proxy
    await hass.services.async_call("script", "turn_on", {"entity_id": "script.stop_tap"})
    while not session.counters.no_response:
        await asyncio.sleep(0.005)
    # No answer within 0.3 s: the session lets go of the tap, and the script is stopped meanwhile.
    await hass.services.async_call("script", "turn_off", {"entity_id": "script.stop_tap"}, blocking=True)
    await hass.async_block_till_done()
    assert state(hass, CONNECTED) == "off"
    await asyncio.sleep(0.6)  # the disconnect goes on, and its own callback changes nothing
    await hass.async_block_till_done()
    assert tap.disconnects == 1 and state(hass, CONNECTED) == "off"
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


async def test_a_press_on_an_unavailable_button_is_skipped_but_the_action_raises(
    hass: HomeAssistant, entry, tap, enable_bluetooth, caplog: pytest.LogCaptureFixture
) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert state(hass, STOP) == "unavailable"
    # Home Assistant skips an entity that is unavailable, with a warning only: the press raises nothing.
    await hass.services.async_call("button", "press", {"entity_id": STOP}, blocking=True)
    assert tap.received == [] and state(hass, LAST_RESULT) == "unknown"
    assert f"Referenced entities {STOP} are missing or not currently available" in caplog.text
    # The actions of the integration do raise, so an automation can tell that nothing was poured.
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(
            "grohe_blue", "dispense", {"amount_ml": 200, "water_type": "still"}, blocking=True
        )
    assert raised.value.translation_key == "not_found"
    assert state(hass, LAST_RESULT) == "not_found"
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call("grohe_blue", "stop", {}, blocking=True)
    assert raised.value.translation_key == "not_found"
