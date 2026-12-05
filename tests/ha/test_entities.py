"""The buttons, the amount, the last result, and what the sensors show."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fake_cloud import FakeCloud
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from pytest_homeassistant.common import mock_restore_cache_with_extra_data

from .conftest import AMOUNT, CO2, FILTER, LAST_RESULT, MEASURED, MEDIUM, ONLINE, SPARKLING, STILL, UPDATE, press, state

ACTION = ("grohe_blue", "dispense")


def attributes(hass: HomeAssistant, entity_id: str) -> dict[str, Any]:
    found = hass.states.get(entity_id)
    assert found is not None
    return dict(found.attributes)


async def refresh(hass: HomeAssistant, entry: Any) -> None:
    """Read the dashboard again now, as the next poll would, but without asking the tap to measure first.

    That request makes the stand-in report a newer measurement, which would change the values that these tests set.
    """
    entry.runtime_data.request_measurement = False
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


# -- the buttons and the amount -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("button", "tap_type", "water"), [(STILL, 1, "still"), (MEDIUM, 2, "medium"), (SPARKLING, 3, "sparkling")]
)
async def test_a_button_pours_the_amount_of_its_water_type(
    hass: HomeAssistant, setup, cloud: FakeCloud, freezer, button: str, tap_type: int, water: str
) -> None:
    await setup()
    freezer.move_to("2026-12-05 09:30:00+00:00")
    await press(hass, button)
    assert cloud.commands() == [{"type": 104, "command": {"tap_type": tap_type, "tap_amount": 500}}]
    assert state(hass, LAST_RESULT) == "accepted"
    shown = attributes(hass, LAST_RESULT)
    assert (shown["amount_ml"], shown["water_type"], shown["status_code"]) == (500, water, 201)
    assert datetime.fromisoformat(shown["at"]) == datetime(2026, 12, 5, 9, 30, tzinfo=UTC)


async def test_the_amount_is_what_the_buttons_pour(hass: HomeAssistant, setup, cloud: FakeCloud) -> None:
    await setup()
    shown = attributes(hass, AMOUNT)
    assert (shown["min"], shown["max"], shown["step"], shown["unit_of_measurement"]) == (100, 2000, 10, "mL")
    assert shown["mode"] == "box"
    await hass.services.async_call("number", "set_value", {"entity_id": AMOUNT, "value": 250}, blocking=True)
    assert state(hass, AMOUNT) == "250"
    await press(hass, MEDIUM)
    assert cloud.commands()[-1]["command"] == {"tap_type": 2, "tap_amount": 250}
    for value in (50, 2010):
        with pytest.raises(ServiceValidationError):
            await hass.services.async_call("number", "set_value", {"entity_id": AMOUNT, "value": value}, blocking=True)
    assert state(hass, AMOUNT) == "250"


async def test_the_amount_can_be_changed_while_the_cloud_is_down(hass: HomeAssistant, setup, cloud: FakeCloud) -> None:
    entry = await setup()
    cloud.fail("dashboard", status=500)
    await refresh(hass, entry)
    assert state(hass, STILL) == "unavailable" and state(hass, FILTER) == "unavailable"
    await hass.services.async_call("number", "set_value", {"entity_id": AMOUNT, "value": 300}, blocking=True)
    assert state(hass, AMOUNT) == "300" and state(hass, LAST_RESULT) == "unknown"


# -- what becomes of a command ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("failure", "result", "status", "attempts"),
    [
        ({"status": 429}, "throttled", None, 1),
        ({"status": 403, "json": {"Message": "explicit deny"}}, "throttled", None, 1),
        ({"status": 503}, "unreachable", None, 1),
        ({"drop": True}, "unreachable", None, 1),
        ({"status": 400, "json": {"code": 400}}, "rejected", 400, 1),
        ({"status": 404}, "rejected", 404, 1),
        ({"status": 401, "times": 2}, "login_required", None, 2),
    ],
    ids=["held back", "denied", "cloud error", "dropped", "bad request", "not found", "login refused"],
)
async def test_a_command_that_the_cloud_does_not_take(
    hass: HomeAssistant, setup, cloud: FakeCloud, failure: dict, result: str, status: int | None, attempts: int
) -> None:
    await setup()
    cloud.fail("command", **failure)
    with pytest.raises(HomeAssistantError) as raised:
        await press(hass, SPARKLING)
    assert raised.value.translation_domain == "grohe_blue" and raised.value.translation_key == result
    assert raised.value.translation_placeholders["name"] == "Kitchen tap"
    assert state(hass, LAST_RESULT) == result
    shown = attributes(hass, LAST_RESULT)
    assert (shown["amount_ml"], shown["water_type"], shown["status_code"]) == (500, "sparkling", status)
    # A command that may have reached the tap is not sent again (only a login that ended is renewed once).
    assert cloud.count("command") == attempts
    await press(hass, SPARKLING)  # the next press goes through
    assert state(hass, LAST_RESULT) == "accepted" and cloud.count("command") == attempts + 1


async def test_a_login_that_ended_asks_for_a_new_one(hass: HomeAssistant, setup, cloud: FakeCloud) -> None:
    entry = await setup()
    cloud.revoke_access_tokens()
    cloud.revoke_refresh_tokens()
    with pytest.raises(HomeAssistantError) as raised:
        await press(hass, STILL)
    assert raised.value.translation_key == "login_required" and state(hass, LAST_RESULT) == "login_required"
    flows = hass.config_entries.flow.async_progress_by_handler("grohe_blue")
    assert [(flow["context"]["source"], flow["context"]["entry_id"]) for flow in flows] == [
        (SOURCE_REAUTH, entry.entry_id)
    ]
    # The command was refused with the access token that ended, and the refresh token no longer works: no second try.
    assert [seen.endpoint for seen in cloud.requests] == ["refresh", "dashboard", "command", "refresh"]


async def test_a_tap_that_is_offline_gets_no_command(
    hass: HomeAssistant, setup, cloud: FakeCloud, caplog: pytest.LogCaptureFixture
) -> None:
    entry = await setup()
    cloud.set_status("connection", 0)
    await refresh(hass, entry)
    assert state(hass, ONLINE) == "off"
    assert {state(hass, button) for button in (STILL, MEDIUM, SPARKLING)} == {"unavailable"}
    assert state(hass, AMOUNT) == "500" and state(hass, LAST_RESULT) == "unknown" and state(hass, FILTER) == "80.0"
    # Home Assistant skips a press on an unavailable button, with a warning only.
    await press(hass, STILL)
    assert f"Referenced entities {STILL} are missing or not currently available" in caplog.text
    # The action raises, so that an automation knows that nothing was poured, and nothing is sent.
    with pytest.raises(HomeAssistantError) as raised:
        await hass.services.async_call(*ACTION, {"amount_ml": 200, "water_type": "still"}, blocking=True)
    assert raised.value.translation_key == "offline" and state(hass, LAST_RESULT) == "offline"
    assert attributes(hass, LAST_RESULT)["amount_ml"] == 200 and attributes(hass, LAST_RESULT)["status_code"] is None
    assert cloud.commands() == []
    # The tap comes back: the buttons work again.
    cloud.set_status("connection", 1)
    await refresh(hass, entry)
    assert state(hass, ONLINE) == "on" and state(hass, STILL) == "unknown"
    await press(hass, STILL)
    assert len(cloud.commands()) == 1 and state(hass, LAST_RESULT) == "accepted"


async def test_a_tap_without_a_connection_status_is_tried_anyway(hass: HomeAssistant, setup, cloud: FakeCloud) -> None:
    entry = await setup()
    cloud.appliance()["status"] = []
    await refresh(hass, entry)
    assert state(hass, ONLINE) == "unknown" and state(hass, STILL) == "unknown"
    await press(hass, STILL)
    assert len(cloud.commands()) == 1 and state(hass, LAST_RESULT) == "accepted"


# -- what the tap reports -----------------------------------------------------------------------------------------


async def test_the_sensors_follow_the_dashboard(hass: HomeAssistant, setup, cloud: FakeCloud) -> None:
    entry = await setup()
    measurement = cloud.appliance()["data_latest"]["measurement"]
    measurement.update(timestamp="2026-12-05T10:15:00+00:00", remaining_filter=71.5, remaining_co2=12)
    cloud.set_status("update_available", 1)
    await refresh(hass, entry)
    assert state(hass, FILTER) == "71.5" and state(hass, CO2) == "12.0"
    assert datetime.fromisoformat(state(hass, MEASURED)) == datetime(2026, 12, 5, 10, 15, tzinfo=UTC)
    assert state(hass, UPDATE) == "on" and state(hass, ONLINE) == "on"
    assert (
        attributes(hass, FILTER)["unit_of_measurement"] == "%"
        and attributes(hass, FILTER)["state_class"] == "measurement"
    )


async def test_a_value_the_tap_does_not_report_is_unknown(hass: HomeAssistant, setup, cloud: FakeCloud) -> None:
    entry = await setup()
    cloud.appliance()["data_latest"]["measurement"].pop("remaining_co2")
    await refresh(hass, entry)
    assert state(hass, CO2) == "unknown" and state(hass, FILTER) == "80.0"
    cloud.appliance().pop("data_latest")
    await refresh(hass, entry)
    assert {state(hass, entity_id) for entity_id in (FILTER, CO2, MEASURED)} == {"unknown"}
    assert state(hass, ONLINE) == "on" and state(hass, STILL) == "unknown"  # the buttons still work


# -- a restart ----------------------------------------------------------------------------------------------------


async def test_the_amount_and_the_last_result_survive_a_restart(hass: HomeAssistant, setup, cloud: FakeCloud) -> None:
    before = {"amount_ml": 250, "water_type": "sparkling", "status_code": 201, "at": "2026-12-01T08:00:00+00:00"}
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
            (State(LAST_RESULT, "rejected", before), {}),
        ],
    )
    await setup()
    assert state(hass, AMOUNT) == "250" and state(hass, LAST_RESULT) == "rejected"
    assert attributes(hass, LAST_RESULT).items() >= before.items()
    # The restored amount is the one the buttons pour, and a new command replaces the restored result.
    await press(hass, STILL)
    assert cloud.commands()[-1]["command"] == {"tap_type": 1, "tap_amount": 250}
    assert state(hass, LAST_RESULT) == "accepted" and attributes(hass, LAST_RESULT)["water_type"] == "still"


async def test_what_cannot_be_restored_is_left_out(hass: HomeAssistant, setup) -> None:
    mock_restore_cache_with_extra_data(
        hass,
        [
            (State(AMOUNT, "5000"), {"native_value": 5000.0, "native_unit_of_measurement": "mL"}),
            # A result that the Bluetooth version of 0.1.0 knew, and this one does not.
            (State(LAST_RESULT, "success", {"command": "dispense", "code": 0}), {}),
        ],
    )
    await setup()
    assert state(hass, AMOUNT) == "500"
    assert state(hass, LAST_RESULT) == "unknown" and "command" not in attributes(hass, LAST_RESULT)
