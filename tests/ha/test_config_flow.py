"""Adding a tap, logging in again, and the options."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from fake_cloud import APPLIANCE_ID, EMAIL, PASSWORD, FakeCloud, blue_home, sense
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.grohe_blue.const import CONF_APPLIANCE_ID, CONF_REFRESH_TOKEN, DOMAIN

from .conftest import ONLINE, TITLE, state

LOGIN = {"email": EMAIL, "password": PASSWORD}


async def start(hass: HomeAssistant) -> dict[str, Any]:
    return dict(await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER}))


async def log_in(hass: HomeAssistant, user_input: dict[str, str] = LOGIN) -> dict[str, Any]:
    flow = await start(hass)
    assert flow["type"] is FlowResultType.FORM and flow["step_id"] == "user" and not flow["errors"]
    return dict(await hass.config_entries.flow.async_configure(flow["flow_id"], user_input))


def suggested(result: dict[str, Any]) -> dict[str, Any]:
    """Return what a form has filled in for the person."""
    return {
        str(marker): marker.description["suggested_value"]
        for marker in result["data_schema"].schema
        if marker.description
    }


async def test_add_a_tap(hass: HomeAssistant, cloud: FakeCloud) -> None:
    result = await log_in(hass)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE and result["version"] == 2
    assert result["data"] == {"email": EMAIL, CONF_REFRESH_TOKEN: "refresh-1", CONF_APPLIANCE_ID: APPLIANCE_ID}
    assert result["result"].unique_id == APPLIANCE_ID
    await hass.async_block_till_done()
    entry = result["result"]
    assert entry.state is ConfigEntryState.LOADED and state(hass, ONLINE) == "on"
    # The flow read the dashboard with the access token of the login. The entry that it made logs in with the refresh
    # token, once: the cloud replaces it, and the entry keeps the new one.
    assert [seen.body["refresh_token"] for seen in cloud.requests if seen.endpoint == "refresh"] == ["refresh-1"]
    assert entry.data[CONF_REFRESH_TOKEN] == "refresh-2" and "refresh-2" in cloud.refresh_tokens
    # The password was used for the login only.
    assert PASSWORD not in repr(entry.data) and PASSWORD not in repr(entry.options)


async def test_a_wrong_password_shows_the_form_again_with_the_email(hass: HomeAssistant, cloud: FakeCloud) -> None:
    flow = await start(hass)
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {**LOGIN, "password": "wrong"})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"
    assert result["errors"] == {"base": "invalid_auth"}
    assert suggested(result) == {"email": EMAIL}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_the_email_is_taken_without_spaces(hass: HomeAssistant, cloud: FakeCloud) -> None:
    result = await log_in(hass, {"email": f"  {EMAIL} ", "password": PASSWORD})
    assert result["type"] is FlowResultType.CREATE_ENTRY and result["data"]["email"] == EMAIL


@pytest.mark.parametrize(
    ("endpoint", "failure", "error"),
    [
        ("login", {"status": 503}, "cloud_unreachable"),
        ("login", {"status": 429}, "cloud_throttled"),
        ("login", {"drop": True, "times": 2}, "cloud_unreachable"),
        ("authenticate", {"status": 400}, "cloud_unexpected"),
        ("authenticate", {"status": 302, "headers": {"Location": "https://idp2-apigw.cloud.grohe.com/terms"}}, "cloud_unexpected"),
        ("token", {"status": 500}, "cloud_unreachable"),
        ("token", {"status": 200, "json": {"nothing": "useful"}}, "cloud_unexpected"),
        ("dashboard", {"status": 500}, "cloud_unreachable"),
        ("dashboard", {"status": 429}, "cloud_throttled"),
        ("dashboard", {"status": 403, "json": {"Message": "explicit deny"}}, "cloud_throttled"),
        ("dashboard", {"status": 200, "text": "not json"}, "cloud_unexpected"),
        ("dashboard", {"drop": True, "times": 2}, "cloud_unreachable"),
    ],
)  # fmt: skip
async def test_what_goes_wrong_with_the_cloud_is_said_and_can_be_tried_again(
    hass: HomeAssistant, cloud: FakeCloud, endpoint: str, failure: dict[str, Any], error: str
) -> None:
    cloud.fail(endpoint, **failure)
    result = await log_in(hass)
    assert result["type"] is FlowResultType.FORM and result["errors"] == {"base": error}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    "appliances",
    [[sense()], [], [{**blue_home(), "type": 105}], [{"appliance_id": "x"}]],
    ids=["only a Sense", "nothing", "only a Blue Professional", "an appliance without a type"],
)
async def test_an_account_without_a_blue_home(hass: HomeAssistant, cloud: FakeCloud, appliances: list) -> None:
    cloud.appliances = appliances
    result = await log_in(hass)
    assert result["type"] is FlowResultType.FORM and result["errors"] == {"base": "no_appliances"}


async def test_the_taps_of_an_account_are_offered_when_there_are_several(hass: HomeAssistant, cloud: FakeCloud) -> None:
    cloud.appliances.append(blue_home("appliance-2", "Office tap"))
    result = await log_in(hass)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "appliance"
    options = result["data_schema"].schema["appliance"].config["options"]
    assert [(option["value"], option["label"]) for option in options] == [
        (APPLIANCE_ID, f"Kitchen tap (SN-{APPLIANCE_ID})"),
        ("appliance-2", "Office tap (SN-appliance-2)"),
    ]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"appliance": "appliance-2"})
    assert result["type"] is FlowResultType.CREATE_ENTRY and result["title"] == "Office tap"
    assert result["data"][CONF_APPLIANCE_ID] == "appliance-2" and result["result"].unique_id == "appliance-2"


async def test_only_the_taps_that_are_not_set_up_yet_are_offered(hass: HomeAssistant, cloud: FakeCloud, entry) -> None:
    cloud.appliances.append(blue_home("appliance-2", "Office tap"))
    result = await log_in(hass)
    # One tap is left: no question to ask.
    assert result["type"] is FlowResultType.CREATE_ENTRY and result["title"] == "Office tap"


async def test_a_tap_that_is_set_up_is_not_added_again(hass: HomeAssistant, cloud: FakeCloud, entry) -> None:
    result = await log_in(hass)
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"


async def test_the_password_is_nowhere_in_the_log(
    hass: HomeAssistant, cloud: FakeCloud, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    cloud.fail("token", status=500, text=PASSWORD)
    await log_in(hass)
    await log_in(hass, {**LOGIN, "password": "wrong"})
    await log_in(hass)
    assert PASSWORD not in caplog.text and "wrong" not in caplog.text


# -- logging in again -----------------------------------------------------------------------------------------


@pytest.fixture
async def lapsed(hass: HomeAssistant, entry: MockConfigEntry, cloud: FakeCloud) -> dict[str, Any]:
    """Return the reauthentication flow of a tap whose stored login the cloud no longer knows."""
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_REFRESH_TOKEN: "ended"})
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    [flow] = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == SOURCE_REAUTH
    return dict(flow)


async def test_log_in_again(hass: HomeAssistant, entry, cloud: FakeCloud, lapsed: dict[str, Any]) -> None:
    result = await hass.config_entries.flow.async_configure(lapsed["flow_id"])
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"] == {"name": TITLE}
    assert suggested(result) == {"email": EMAIL}
    result = await hass.config_entries.flow.async_configure(lapsed["flow_id"], LOGIN)
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED and state(hass, ONLINE) == "on"
    assert entry.data[CONF_REFRESH_TOKEN] in cloud.refresh_tokens and entry.data["email"] == EMAIL
    assert entry.unique_id == APPLIANCE_ID and not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_logging_in_again_with_a_wrong_password(hass: HomeAssistant, entry, cloud: FakeCloud, lapsed) -> None:
    result = await hass.config_entries.flow.async_configure(lapsed["flow_id"], {**LOGIN, "password": "wrong"})
    assert result["type"] is FlowResultType.FORM and result["errors"] == {"base": "invalid_auth"}
    assert suggested(result) == {"email": EMAIL} and entry.data[CONF_REFRESH_TOKEN] == "ended"
    result = await hass.config_entries.flow.async_configure(lapsed["flow_id"], LOGIN)
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reauth_successful"


async def test_logging_in_again_with_another_account(hass: HomeAssistant, entry, cloud: FakeCloud, lapsed) -> None:
    cloud.appliances = [blue_home("somebody-elses-tap")]  # the account that logs in has other taps
    result = await hass.config_entries.flow.async_configure(lapsed["flow_id"], LOGIN)
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "wrong_account"
    assert entry.data[CONF_REFRESH_TOKEN] == "ended" and entry.state is ConfigEntryState.SETUP_ERROR


async def test_logging_in_again_when_the_cloud_is_busy(hass: HomeAssistant, entry, cloud: FakeCloud, lapsed) -> None:
    cloud.fail("dashboard", status=429)
    result = await hass.config_entries.flow.async_configure(lapsed["flow_id"], LOGIN)
    assert result["type"] is FlowResultType.FORM and result["errors"] == {"base": "cloud_throttled"}


# -- the options ------------------------------------------------------------------------------------------------


async def test_the_options(hass: HomeAssistant, setup, cloud: FakeCloud) -> None:
    entry = await setup()
    coordinator = entry.runtime_data
    # By default Home Assistant may pour, and it does not ask the tap for a measurement.
    assert coordinator.update_interval.total_seconds() == 15 * 60
    assert coordinator.allow_dispense and not coordinator.request_measurement
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["type"] is FlowResultType.FORM and flow["step_id"] == "init"
    assert flow["data_schema"].schema["scan_interval"].config["min"] == 1
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"allow_dispense": False, "scan_interval": 5, "request_measurement": True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options == {"allow_dispense": False, "scan_interval": 5, "request_measurement": True}
    assert entry.state is ConfigEntryState.LOADED and entry.runtime_data is not coordinator  # reloaded
    reloaded = entry.runtime_data
    assert reloaded.update_interval.total_seconds() == 5 * 60 and reloaded.request_measurement
    assert not reloaded.allow_dispense
    # The form shows what is set now.
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert suggested(flow) == {"allow_dispense": False, "scan_interval": 5, "request_measurement": True}


async def test_the_options_are_checked(hass: HomeAssistant, setup) -> None:
    entry = await setup()
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    for interval in (0, 121, -3):
        with pytest.raises(Exception):  # noqa: B017 - the schema's own error type
            await hass.config_entries.options.async_configure(
                flow["flow_id"], {"scan_interval": interval, "request_measurement": True}
            )
