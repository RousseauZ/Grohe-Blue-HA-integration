"""Fixtures for the Home Assistant layer: a simulated tap behind Home Assistant's own Bluetooth stack.

These tests need Home Assistant 2026.11 or newer and ``pytest-homeassistant``.
Without them the directory is skipped, so that the protocol tests still run
on a plain Python.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

collect_ignore_glob: list[str] = []
try:
    import pytest_homeassistant  # noqa: F401
except ImportError:
    collect_ignore_glob = ["test_*.py"]

_ROOT = Path(__file__).resolve().parents[2]
_PACKAGE = _ROOT / "custom_components" / "grohe_blue" / "bluelink"
if "bluelink" not in sys.modules:
    _spec = importlib.util.spec_from_file_location(
        "bluelink", _PACKAGE / "__init__.py", submodule_search_locations=[str(_PACKAGE)]
    )
    assert _spec is not None and _spec.loader is not None
    _module = importlib.util.module_from_spec(_spec)
    sys.modules["bluelink"] = _module
    _spec.loader.exec_module(_module)
if str(_ROOT / "tests" / "bluelink") not in sys.path:
    sys.path.insert(0, str(_ROOT / "tests" / "bluelink"))

ADDRESS = "AA:BB:CC:DD:EE:01"
SERVICE_UUID = "33f31bba-9782-43e2-b7d0-2439e8dbb0f1"
APPLIANCE_ID = "appliance-1"


def jwt_with_sub(sub: str) -> str:
    """Return an unsigned JWT with a ``sub`` claim, shaped like the cloud's access token."""

    def part(data: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    return f"{part({'alg': 'RS256'})}.{part({'sub': sub, 'exp': 0})}.signature"


if not collect_ignore_glob:
    from fake_tap import KEY, USER_ID, FakeTap
    from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
    from homeassistant.const import CONF_ADDRESS
    from homeassistant.core import HomeAssistant
    from pytest_homeassistant.common import MockConfigEntry
    from pytest_homeassistant.components.bluetooth import (
        generate_advertisement_data,
        generate_ble_device,
        inject_bluetooth_service_info_bleak,
    )
    from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

    from custom_components.grohe_blue.bluelink import SessionOptions
    from custom_components.grohe_blue.cloud import DASHBOARD_URL, LOGIN_URL
    from custom_components.grohe_blue.const import CONF_APPLIANCE_ID, CONF_PRESHARED_KEY, CONF_USER_ID, DOMAIN

    FAST = SessionOptions(response_timeout=0.3, idle_disconnect=0.05, dispense_margin=0.1)

    def service_info(address: str = ADDRESS, name: str | None = None, uuids: list[str] | None = None) -> Any:
        """Return an advertisement of a tap, as an adapter or proxy reports it.

        Without ``name`` the advertisement has none, as the reference saw the tap's
        (ARCHITECTURE.md); Home Assistant then gives the address as the name.
        """
        uuids = [SERVICE_UUID] if uuids is None else uuids
        return BluetoothServiceInfoBleak(
            name=name or address,
            address=address,
            rssi=-60,
            manufacturer_data={},
            service_data={},
            service_uuids=uuids,
            source="local",
            device=generate_ble_device(address, name),
            advertisement=generate_advertisement_data(local_name=name, service_uuids=uuids),
            time=time.monotonic(),
            connectable=True,
            tx_power=-127,
        )

    @pytest.fixture(autouse=True)
    def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
        """Load the integration from custom_components."""

    @pytest.fixture
    def hass_config_dir(hass_tmp_config_dir: str) -> str:
        """Give every test a configuration directory of its own, so that none leaves files in the repository."""
        return hass_tmp_config_dir

    @pytest.fixture
    def tap(monkeypatch: pytest.MonkeyPatch) -> FakeTap:
        """Return the simulated tap; every session of the integration connects to it."""
        device = FakeTap(clock=time.time)
        monkeypatch.setattr("custom_components.grohe_blue.coordinator.CONNECT", device.connect)
        monkeypatch.setattr("custom_components.grohe_blue.coordinator.SESSION_OPTIONS", FAST)
        return device

    @pytest.fixture
    async def in_reach(hass: HomeAssistant, enable_bluetooth: None) -> None:
        """Let Home Assistant's Bluetooth stack see the tap."""
        inject_bluetooth_service_info_bleak(hass, service_info())
        await hass.async_block_till_done()

    @pytest.fixture
    def entry(hass: HomeAssistant) -> MockConfigEntry:
        """Return a config entry for the simulated tap, added to Home Assistant."""
        config_entry = MockConfigEntry(
            domain=DOMAIN,
            title="Kitchen",
            unique_id=ADDRESS,
            data={
                CONF_ADDRESS: ADDRESS,
                CONF_USER_ID: USER_ID,
                CONF_PRESHARED_KEY: KEY,
                CONF_APPLIANCE_ID: APPLIANCE_ID,
            },
        )
        config_entry.add_to_hass(hass)
        return config_entry

    @pytest.fixture
    def setup(hass: HomeAssistant, entry: MockConfigEntry, tap: FakeTap, in_reach: None) -> Callable[[], Any]:
        """Return a coroutine function that sets the entry up."""

        async def run() -> MockConfigEntry:
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
            return entry

        return run

    def mock_cloud(
        aioclient_mock: AiohttpClientMocker,
        *,
        appliances: list[dict[str, Any]] | None = None,
        login_status: int = 302,
        location: str = "ondus://idp2-apigw.cloud.grohe.com/v3/iot/oidc/token?code=abc",
        dashboard_status: int = 200,
    ) -> None:
        """Answer the four requests of the one-time login like the Grohe cloud does."""
        if appliances is None:
            appliances = [{"appliance_id": APPLIANCE_ID, "name": "Kitchen tap", "type": 104, "presharedkey": KEY}]
        aioclient_mock.get(
            LOGIN_URL,
            text='<html><form id="kc-form-login" action="/auth/login-actions/authenticate?session_code=x&amp;tab_id=y"'
            ' method="post"></form></html>',
        )
        aioclient_mock.post(
            "https://idp2-apigw.cloud.grohe.com/auth/login-actions/authenticate",
            status=login_status,
            headers={"Location": location} if login_status == 302 else None,
            text="<html><form action='/again'></form></html>",
        )
        aioclient_mock.get(
            "https://idp2-apigw.cloud.grohe.com/v3/iot/oidc/token",
            json={"access_token": jwt_with_sub(USER_ID), "refresh_token": "refresh"},
        )
        aioclient_mock.get(
            DASHBOARD_URL,
            status=dashboard_status,
            json={"locations": [{"rooms": [{"appliances": [{"appliance_id": "sense", "type": 101}, *appliances]}]}]},
        )


def state(hass: Any, entity_id: str) -> str:
    """Return the state of an entity that has to exist."""
    found = hass.states.get(entity_id)
    assert found is not None, f"{entity_id} does not exist"
    return str(found.state)
