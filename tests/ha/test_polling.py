"""Polling the cloud: the interval, the request for a measurement, and a cloud that holds back or does not answer."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from fake_cloud import EMAIL, PASSWORD, FakeCloud, sense
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed

from .conftest import AMOUNT, CO2, FILTER, LAST_RESULT, MEASURED, ONLINE, STILL, poll, state

QUARTER = timedelta(minutes=15)


@pytest.fixture
def entry_options() -> dict[str, Any]:
    """Most of these tests are about the request for a measurement, which is off by default: switch it on."""
    return {"request_measurement": True}


def endpoints(cloud: FakeCloud) -> list[str]:
    return [seen.endpoint for seen in cloud.requests]


def warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Return what the integration warned about (Home Assistant and asyncio have their own warnings)."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING and record.name.startswith("custom_components.grohe_blue")
    ]


async def test_the_tap_is_polled_every_quarter_of_an_hour(
    hass: HomeAssistant, setup, cloud: FakeCloud, freezer
) -> None:
    entry = await setup()
    assert entry.runtime_data.update_interval == QUARTER and endpoints(cloud) == ["refresh", "dashboard"]
    await poll(hass, freezer, 14)
    assert endpoints(cloud) == ["refresh", "dashboard"]  # not yet
    await poll(hass, freezer, 1)
    # The tap is asked to measure, then the dashboard is read.
    assert endpoints(cloud)[2:] == ["command", "dashboard"]
    assert cloud.requests[2].body == {"type": 104, "command": {"get_current_measurement": True}}
    assert state(hass, FILTER) == "79.0"  # what the tap measured meanwhile
    assert datetime.fromisoformat(state(hass, MEASURED)) == datetime(2026, 12, 5, 8, 5, tzinfo=UTC)
    await poll(hass, freezer)
    assert endpoints(cloud)[4:] == ["command", "dashboard"] and state(hass, FILTER) == "78.0"


async def test_the_interval_is_an_option(hass: HomeAssistant, entry, cloud: FakeCloud, freezer) -> None:
    hass.config_entries.async_update_entry(entry, options={"scan_interval": 5, "request_measurement": True})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await poll(hass, freezer, 4)
    assert endpoints(cloud) == ["refresh", "dashboard"]
    await poll(hass, freezer, 1)
    assert endpoints(cloud)[2:] == ["command", "dashboard"]


async def test_without_the_option_the_tap_is_not_asked_to_measure(
    hass: HomeAssistant, entry, cloud: FakeCloud, freezer
) -> None:
    hass.config_entries.async_update_entry(entry, options={"request_measurement": False})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await poll(hass, freezer)
    assert endpoints(cloud) == ["refresh", "dashboard", "dashboard"] and state(hass, FILTER) == "80.0"


async def test_the_poll_gives_the_tap_a_moment_to_report(
    hass: HomeAssistant, setup, cloud: FakeCloud, freezer, monkeypatch: pytest.MonkeyPatch
) -> None:
    await setup()
    waits: list[tuple[float, list[str]]] = []

    async def sleep(delay: float) -> None:
        waits.append((delay, endpoints(cloud)))

    monkeypatch.setattr("custom_components.grohe_blue.coordinator.MEASUREMENT_DELAY", 10.0)
    monkeypatch.setattr("custom_components.grohe_blue.coordinator.asyncio", SimpleNamespace(sleep=sleep))
    await poll(hass, freezer)
    # The wait comes after the request, and the dashboard is read after the wait.
    assert waits == [(10.0, ["refresh", "dashboard", "command"])]
    assert endpoints(cloud) == ["refresh", "dashboard", "command", "dashboard"]


async def test_a_measurement_request_that_fails_is_no_error(
    hass: HomeAssistant, setup, cloud: FakeCloud, freezer, caplog: pytest.LogCaptureFixture
) -> None:
    await setup()
    cloud.fail("command", status=500)
    await poll(hass, freezer)
    assert endpoints(cloud)[2:] == ["command", "dashboard"]  # the dashboard is read all the same
    assert state(hass, FILTER) == "80.0" and state(hass, ONLINE) == "on"
    assert not warnings(caplog)


async def test_a_measurement_request_that_is_held_back_holds_back_the_update(
    hass: HomeAssistant, setup, cloud: FakeCloud, freezer
) -> None:
    entry = await setup()
    cloud.fail("command", status=429)
    await poll(hass, freezer)
    assert endpoints(cloud)[2:] == ["command"]  # no more requests to a cloud that says it has enough
    assert entry.runtime_data.throttled_updates == 1 and entry.runtime_data.update_interval == 2 * QUARTER
    assert state(hass, FILTER) == "80.0" and state(hass, ONLINE) == "on"


async def test_a_cloud_that_holds_back_keeps_the_values_and_is_asked_less_often(
    hass: HomeAssistant, setup, cloud: FakeCloud, freezer, caplog: pytest.LogCaptureFixture
) -> None:
    entry = await setup()
    coordinator = entry.runtime_data
    cloud.fail("dashboard", status=429, times=2)
    await poll(hass, freezer)
    # The last values stay, nothing becomes unavailable, and the next update comes later.
    assert state(hass, FILTER) == "80.0" and state(hass, ONLINE) == "on" and state(hass, STILL) == "unknown"
    assert coordinator.last_update_success and coordinator.throttled_updates == 1
    assert coordinator.update_interval == 2 * QUARTER
    assert len(warnings(caplog)) == 1 and "holds back" in warnings(caplog)[0]
    requests = len(cloud.requests)
    await poll(hass, freezer)
    assert len(cloud.requests) == requests  # 15 minutes were not enough
    await poll(hass, freezer)  # 30 minutes after the first
    assert coordinator.throttled_updates == 2 and coordinator.update_interval == 4 * QUARTER  # the longest wait
    assert len(warnings(caplog)) == 1  # said once, not at every update
    await poll(hass, freezer, 60)
    assert coordinator.throttled_updates == 0 and coordinator.update_interval == QUARTER
    assert state(hass, FILTER) == "77.0"  # a measurement was asked for at each of the three updates
    assert any("answers again" in record.getMessage() for record in caplog.records)
    assert len(warnings(caplog)) == 1


@pytest.mark.parametrize(
    ("retry_after", "expected"), [("2400", 40), ("60", 30), ("86400", 60)], ids=["longer", "shorter", "too long"]
)
async def test_the_cloud_can_say_how_long_to_wait(
    hass: HomeAssistant, setup, cloud: FakeCloud, freezer, retry_after: str, expected: int
) -> None:
    entry = await setup()
    cloud.fail("dashboard", status=429, headers={"Retry-After": retry_after})
    await poll(hass, freezer)
    assert entry.runtime_data.update_interval == timedelta(minutes=expected)


async def test_a_cloud_that_does_not_answer_makes_the_tap_unavailable_until_it_does(
    hass: HomeAssistant, setup, cloud: FakeCloud, freezer, caplog: pytest.LogCaptureFixture
) -> None:
    entry = await setup()
    cloud.fail("dashboard", status=500)
    await poll(hass, freezer)
    assert {state(hass, entity_id) for entity_id in (STILL, FILTER, CO2, ONLINE)} == {"unavailable"}
    # What belongs to Home Assistant, and not to the cloud, stays.
    assert state(hass, AMOUNT) == "500" and state(hass, LAST_RESULT) == "unknown"
    assert not entry.runtime_data.last_update_success and entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.update_interval == QUARTER  # an error is tried again at the usual time
    assert "Grohe cloud could not be reached" in caplog.text
    await poll(hass, freezer)
    assert state(hass, FILTER) == "78.0" and state(hass, ONLINE) == "on" and state(hass, STILL) == "unknown"


async def test_a_tap_that_leaves_the_account_makes_the_entities_unavailable(
    hass: HomeAssistant, setup, cloud: FakeCloud, freezer
) -> None:
    entry = await setup()
    tap, cloud.appliances = cloud.appliances, [sense()]
    await poll(hass, freezer)
    assert state(hass, FILTER) == "unavailable"
    error = entry.runtime_data.last_exception
    assert isinstance(error, UpdateFailed) and error.translation_key == "appliance_missing"
    cloud.appliances = tap  # it was added to the account again
    await poll(hass, freezer)
    assert state(hass, FILTER) != "unavailable"


async def test_a_login_that_ends_during_a_poll_asks_for_a_new_one(
    hass: HomeAssistant, setup, cloud: FakeCloud, freezer
) -> None:
    entry = await setup()
    cloud.revoke_access_tokens()
    cloud.revoke_refresh_tokens()
    await poll(hass, freezer)
    assert state(hass, FILTER) == "unavailable"
    assert isinstance(entry.runtime_data.last_exception, ConfigEntryAuthFailed)
    [flow] = hass.config_entries.flow.async_progress_by_handler("grohe_blue")
    assert flow["context"]["source"] == SOURCE_REAUTH and flow["context"]["entry_id"] == entry.entry_id
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {"email": EMAIL, "password": PASSWORD})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED and state(hass, FILTER) == "80.0" and state(hass, ONLINE) == "on"


async def test_unloading_stops_the_polling(hass: HomeAssistant, setup, cloud: FakeCloud, freezer) -> None:
    entry = await setup()
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    requests = len(cloud.requests)
    await poll(hass, freezer, 120)
    assert len(cloud.requests) == requests
