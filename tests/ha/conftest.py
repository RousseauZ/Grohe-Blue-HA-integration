"""Fixtures for the Home Assistant layer: the stand-in of the Grohe cloud behind the integration's own sessions.

These tests need Home Assistant 2026.11 or newer and ``pytest-homeassistant``. Without them the directory is
skipped, so that the tests of the cloud client still run on a plain Python.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

collect_ignore_glob: list[str] = []
try:
    import pytest_homeassistant  # noqa: F401
except ImportError:
    collect_ignore_glob = ["test_*.py"]

_CLOUD_TESTS = Path(__file__).resolve().parents[1] / "cloud"
if str(_CLOUD_TESTS) not in sys.path:
    sys.path.insert(0, str(_CLOUD_TESTS))  # for fake_cloud

TITLE = "Kitchen tap"
SEED = "refresh-seed"  # the refresh token of the stored login
STILL = "button.kitchen_tap_dispense_still"
MEDIUM = "button.kitchen_tap_dispense_medium"
SPARKLING = "button.kitchen_tap_dispense_sparkling"
AMOUNT = "number.kitchen_tap_amount"
LAST_RESULT = "sensor.kitchen_tap_last_result"
FILTER = "sensor.kitchen_tap_remaining_filter"
CO2 = "sensor.kitchen_tap_remaining_co2"
MEASURED = "sensor.kitchen_tap_last_measurement"
ONLINE = "binary_sensor.kitchen_tap_online"
UPDATE = "binary_sensor.kitchen_tap_update_available"

if not collect_ignore_glob:
    from fake_cloud import APPLIANCE_ID, EMAIL, FakeCloud, serve
    from homeassistant.core import HomeAssistant
    from pytest_homeassistant.common import MockConfigEntry

    from custom_components.grohe_blue.const import CONF_APPLIANCE_ID, CONF_REFRESH_TOKEN, DOMAIN

    @pytest.fixture(autouse=True)
    def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
        """Load the integration from custom_components."""

    @pytest.fixture
    def hass_config_dir(hass_tmp_config_dir: str) -> str:
        """Give every test a configuration directory of its own, so that none leaves files in the repository."""
        return hass_tmp_config_dir

    @pytest.fixture
    async def cloud(tmp_path: Path, socket_enabled: None, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FakeCloud]:
        """Run the stand-in of the cloud, and make every session of the integration reach it."""
        async with serve(tmp_path) as fake:
            fake.refresh_tokens[SEED] = EMAIL
            shared = fake.session()
            monkeypatch.setattr("custom_components.grohe_blue.async_get_clientsession", lambda hass: shared)
            monkeypatch.setattr("custom_components.grohe_blue.config_flow.async_get_clientsession", lambda hass: shared)
            # The login's own session has a cookie jar, and is detached after the login.
            monkeypatch.setattr(
                "custom_components.grohe_blue.config_flow.async_create_clientsession",
                lambda hass, **kwargs: fake.session(cookies=True),
            )
            monkeypatch.setattr("custom_components.grohe_blue.coordinator.MEASUREMENT_DELAY", 0.0)
            yield fake
            await shared.close()

    @pytest.fixture
    def entry_options() -> dict[str, Any]:
        """The options of the config entry: none, so the defaults. A module or a test can set its own."""
        return {}

    @pytest.fixture
    def entry(hass: HomeAssistant, entry_options: dict[str, Any]) -> MockConfigEntry:
        """Return a config entry for the tap of the stand-in, with the login it stored, added to Home Assistant."""
        config_entry = MockConfigEntry(
            domain=DOMAIN,
            title=TITLE,
            unique_id=APPLIANCE_ID,
            version=2,
            data={"email": EMAIL, CONF_REFRESH_TOKEN: SEED, CONF_APPLIANCE_ID: APPLIANCE_ID},
            options=entry_options,
        )
        config_entry.add_to_hass(hass)
        return config_entry

    @pytest.fixture
    def setup(
        hass: HomeAssistant, entry: MockConfigEntry, cloud: FakeCloud
    ) -> Callable[[], Awaitable[MockConfigEntry]]:
        """Return a coroutine function that sets the entry up."""

        async def run() -> MockConfigEntry:
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
            return entry

        return run


def state(hass: Any, entity_id: str) -> str:
    """Return the state of an entity that has to exist."""
    found = hass.states.get(entity_id)
    assert found is not None, f"{entity_id} does not exist"
    return str(found.state)


async def poll(hass: Any, freezer: Any, minutes: float = 15) -> None:
    """Let a number of minutes (and a second, for the little delay that Home Assistant adds) pass, and wait until done."""
    from pytest_homeassistant.common import async_fire_time_changed

    freezer.tick(timedelta(minutes=minutes, seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def press(hass: Any, entity_id: str) -> None:
    """Press a button, and wait for the command to be done."""
    await hass.services.async_call("button", "press", {"entity_id": entity_id}, blocking=True)
