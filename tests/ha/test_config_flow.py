"""Adding a tap, and fetching its key again."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from typing import Any

import pytest
from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_USER
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info_bleak

from .conftest import ADDRESS, APPLIANCE_ID, FAST, mock_cloud, service_info

LOGIN = {"email": "someone@example.com", "password": "secret"}


async def discovered_flow(hass: HomeAssistant, info: Any = None) -> dict:
    """Return the flow of a tap that Home Assistant's Bluetooth stack saw.

    Home Assistant starts it by itself, through the matcher in the manifest, but
    not always before the test gets here; then the test starts it the same way.
    """
    flows: list = []
    for _ in range(100):  # the discovery runs as a background task, which async_block_till_done does not wait for
        await hass.async_block_till_done()
        if flows := hass.config_entries.flow.async_progress_by_handler("grohe_blue"):
            break
        await asyncio.sleep(0.01)
    if not flows:
        return dict(
            await hass.config_entries.flow.async_init(
                "grohe_blue", context={"source": SOURCE_BLUETOOTH}, data=info or service_info()
            )
        )
    assert len(flows) == 1 and flows[0]["context"]["source"] == SOURCE_BLUETOOTH
    return dict(flows[0])


async def test_add_a_tap_found_by_bluetooth(hass: HomeAssistant, tap, in_reach, aioclient_mock) -> None:
    from fake_tap import KEY, USER_ID

    mock_cloud(aioclient_mock)
    flow = await discovered_flow(hass)
    assert flow["step_id"] == "bluetooth_confirm"
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    assert result["step_id"] == "cloud"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Kitchen tap"
    assert result["data"] == {
        CONF_ADDRESS: ADDRESS,
        "user_id": USER_ID,
        "preshared_key": KEY,
        "appliance_id": APPLIANCE_ID,
    }
    assert result["result"].unique_id == ADDRESS
    # The password went to the login form only, and the key was checked on the tap with a stop.
    assert all("secret" not in repr(value) for value in result["data"].values())
    assert tap.received and tap.received[0].split(":")[2:4] == ["0", "0"]
    form_post = [call for call in aioclient_mock.mock_calls if call[0].lower() == "post"]
    assert form_post[0][2] == {"username": "someone@example.com", "password": "secret"}


async def test_add_a_tap_from_the_list(hass: HomeAssistant, tap, in_reach, aioclient_mock) -> None:
    mock_cloud(aioclient_mock)
    # The list is open while the discovery that Home Assistant started still waits for a confirmation.
    result = await hass.config_entries.flow.async_init("grohe_blue", context={"source": SOURCE_USER})
    assert result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_ADDRESS: ADDRESS})
    assert result["step_id"] == "cloud"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("advertised", "shown"),
    [
        (None, "Grohe Blue"),  # no name, as the reference saw the tap advertise
        ("AA-BB-CC-DD-EE-01", "Grohe Blue"),  # the address as a name, as BlueZ gives it
        ("GROHE Blue", "GROHE Blue"),
    ],
)
async def test_a_tap_is_shown_by_its_name_or_as_grohe_blue(
    hass: HomeAssistant, enable_bluetooth, advertised: str | None, shown: str
) -> None:
    info = service_info(name=advertised)
    inject_bluetooth_service_info_bleak(hass, info)
    flow = await discovered_flow(hass, info)
    assert flow["context"]["title_placeholders"] == {"name": shown}
    result = await hass.config_entries.flow.async_init("grohe_blue", context={"source": SOURCE_USER})
    options = next(iter(result["data_schema"].schema.values())).config["options"]
    assert options == [{"value": ADDRESS, "label": f"{shown} ({ADDRESS})"}]


async def test_no_tap_in_reach(hass: HomeAssistant, enable_bluetooth) -> None:
    result = await hass.config_entries.flow.async_init("grohe_blue", context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "no_devices_found"


async def test_other_devices_are_not_offered(hass: HomeAssistant, enable_bluetooth) -> None:
    inject_bluetooth_service_info_bleak(hass, service_info("AA:BB:CC:DD:EE:99", "Other", uuids=[]))
    await hass.async_block_till_done()
    result = await hass.config_entries.flow.async_init("grohe_blue", context={"source": SOURCE_USER})
    assert result["reason"] == "no_devices_found"


async def test_a_tap_that_is_set_up_is_not_offered_again(hass: HomeAssistant, entry, in_reach) -> None:
    result = await hass.config_entries.flow.async_init(
        "grohe_blue", context={"source": SOURCE_BLUETOOTH}, data=service_info()
    )
    assert result["reason"] == "already_configured"
    result = await hass.config_entries.flow.async_init("grohe_blue", context={"source": SOURCE_USER})
    assert result["reason"] == "no_devices_found"


async def start_at_login(hass: HomeAssistant) -> str:
    result = await hass.config_entries.flow.async_configure((await discovered_flow(hass))["flow_id"], {})
    return result["flow_id"]


async def test_a_wrong_password(hass: HomeAssistant, tap, in_reach, aioclient_mock) -> None:
    mock_cloud(aioclient_mock, login_status=200)
    flow_id = await start_at_login(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, LOGIN)
    assert result["errors"] == {"base": "invalid_auth"} and tap.received == []


async def test_the_cloud_out_of_reach(hass: HomeAssistant, tap, in_reach, aioclient_mock) -> None:
    mock_cloud(aioclient_mock, dashboard_status=503)
    flow_id = await start_at_login(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, LOGIN)
    assert result["errors"] == {"base": "cloud_unreachable"}


async def test_an_account_without_a_blue(hass: HomeAssistant, tap, in_reach, aioclient_mock) -> None:
    mock_cloud(aioclient_mock, appliances=[])
    flow_id = await start_at_login(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, LOGIN)
    assert result["errors"] == {"base": "no_appliances"}


async def test_the_key_is_checked_on_the_tap(hass: HomeAssistant, tap, in_reach, aioclient_mock) -> None:
    tap.key = b"another key"
    mock_cloud(aioclient_mock)
    flow_id = await start_at_login(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, LOGIN)
    assert result["step_id"] == "appliance" and result["errors"] == {"base": "invalid_key"}


@pytest.mark.parametrize("code", [2, 3, 4])
async def test_only_a_refused_key_fails_the_check(
    hass: HomeAssistant, tap, in_reach, aioclient_mock, caplog: pytest.LogCaptureFixture, code: int
) -> None:
    # As in the reference's identity probe: any answer but INVALID_HMAC means that the tap knows the key.
    tap.forced_code = code
    mock_cloud(aioclient_mock)
    flow_id = await start_at_login(hass)
    with caplog.at_level(logging.WARNING):
        result = await hass.config_entries.flow.async_configure(flow_id, LOGIN)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert "the tap answered the check with" in caplog.text


@pytest.mark.parametrize("status", [401, 403, 429])
async def test_a_dashboard_that_refuses_after_the_login(
    hass: HomeAssistant, tap, in_reach, aioclient_mock, status: int
) -> None:
    # The password was accepted; the dashboard refusing, a rate limit for instance, is not a wrong password.
    mock_cloud(aioclient_mock, dashboard_status=status)
    flow_id = await start_at_login(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, LOGIN)
    assert result["errors"] == {"base": "cloud_unexpected"} and tap.received == []


async def test_the_grohe_app_holds_the_connection(hass: HomeAssistant, tap, in_reach, aioclient_mock) -> None:
    tap.refuse_connect = True
    mock_cloud(aioclient_mock)
    flow_id = await start_at_login(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, LOGIN)
    assert result["errors"] == {"base": "cannot_connect"}
    # Once the app lets go, trying again works.
    tap.refuse_connect = False
    result = await hass.config_entries.flow.async_configure(flow_id, {"appliance": "0"})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_an_account_with_two_blues_lets_you_choose(hass: HomeAssistant, tap, in_reach, aioclient_mock) -> None:
    from fake_tap import KEY

    other = {"appliance_id": "office", "name": "Office tap", "presharedkey": "b3RoZXI="}
    mine = {"appliance_id": APPLIANCE_ID, "name": "Kitchen tap", "presharedkey": KEY}
    mock_cloud(aioclient_mock, appliances=[other, mine])
    flow_id = await start_at_login(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, LOGIN)
    assert result["step_id"] == "appliance" and not result["errors"]
    result = await hass.config_entries.flow.async_configure(flow_id, {"appliance": "0"})
    assert result["errors"] == {"base": "invalid_key"}
    result = await hass.config_entries.flow.async_configure(flow_id, {"appliance": "1"})
    assert result["type"] is FlowResultType.CREATE_ENTRY and result["title"] == "Kitchen tap"


async def test_refetch_the_key(hass: HomeAssistant, setup, tap, aioclient_mock) -> None:
    entry = await setup()
    # The tap was paired again: it has a new key, which the cloud now returns.
    tap.key = b"new key"
    import base64

    new_key = base64.b64encode(b"new key").decode()
    mock_cloud(
        aioclient_mock, appliances=[{"appliance_id": APPLIANCE_ID, "name": "Kitchen tap", "presharedkey": new_key}]
    )
    result = await entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "cloud"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "key_refetched"
    assert entry.data["preshared_key"] == new_key
    await hass.async_block_till_done()
    await hass.services.async_call("button", "press", {"entity_id": "button.kitchen_stop"}, blocking=True)
    assert hass.states.get("sensor.kitchen_last_result").state == "success"


async def test_reauth_after_a_refused_key(hass: HomeAssistant, setup, tap, aioclient_mock) -> None:
    import base64

    entry = await setup()
    tap.key = b"new key"
    new_key = base64.b64encode(b"new key").decode()
    mock_cloud(
        aioclient_mock, appliances=[{"appliance_id": APPLIANCE_ID, "name": "Kitchen tap", "presharedkey": new_key}]
    )
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reauth_successful"
    # The integration's own text, not Home Assistant's general one.
    assert "translation_domain" not in result
    assert entry.data["preshared_key"] == new_key


@pytest.mark.parametrize("source", ["reauth", "reconfigure"])
async def test_a_new_key_is_checked_while_the_integration_holds_the_tap(
    hass: HomeAssistant, setup, tap, aioclient_mock, source: str
) -> None:
    # Right after a dispense the integration keeps its connection for the pour, and the tap takes
    # one connection at a time: the check of the key has to make the integration let go first.
    entry = await setup()
    await hass.services.async_call("button", "press", {"entity_id": "button.kitchen_dispense_still"}, blocking=True)
    assert entry.runtime_data.session.connected and tap.connects == 1
    mock_cloud(aioclient_mock)
    if source == "reauth":
        result = await entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    else:
        result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == {"reauth": "reauth_successful", "reconfigure": "key_refetched"}[source]
    # The check made a connection of its own, and its stop reached the tap.
    assert tap.connects == 2 and tap.received[-1].split(":")[2:4] == ["0", "0"]
    await hass.async_block_till_done()


@pytest.mark.parametrize("source", ["reauth", "reconfigure"])
async def test_a_new_key_is_checked_once_a_connection_given_up_is_gone(
    hass: HomeAssistant, setup, tap, aioclient_mock, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    # A press that ran out of time while subscribing leaves its connection on its way out, which can take
    # a moment (through a proxy, say). The check of the key waits until it is gone, instead of finding
    # the tap still taken and reporting "cannot connect".
    monkeypatch.setattr(
        "custom_components.grohe_blue.coordinator.SESSION_OPTIONS", dataclasses.replace(FAST, connect_timeout=0.2)
    )
    entry = await setup()
    tap.subscribe_delay, tap.disconnect_delay = 0.5, 0.3
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call("button", "press", {"entity_id": "button.kitchen_stop"}, blocking=True)
    assert tap.client is not None and tap.client.is_connected  # still on its way out
    tap.subscribe_delay = 0.0
    mock_cloud(aioclient_mock)
    if source == "reauth":
        result = await entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    else:
        result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == {"reauth": "reauth_successful", "reconfigure": "key_refetched"}[source]
    assert tap.connects == 2 and tap.received[-1].split(":")[2:4] == ["0", "0"]
    await hass.async_block_till_done()


async def test_a_key_that_cannot_be_used_is_not_sent(hass: HomeAssistant, tap, in_reach, aioclient_mock) -> None:
    mock_cloud(
        aioclient_mock,
        appliances=[{"appliance_id": APPLIANCE_ID, "name": "Kitchen tap", "presharedkey": "not base64!"}],
    )
    flow_id = await start_at_login(hass)
    result = await hass.config_entries.flow.async_configure(flow_id, LOGIN)
    # Not "the tap refused the key": the tap was not asked.
    assert result["step_id"] == "appliance" and result["errors"] == {"base": "unusable_key"}
    assert tap.connects == 0 and tap.received == []
