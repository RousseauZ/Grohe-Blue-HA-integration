"""The diagnostics download holds no key, user id or address."""

from __future__ import annotations

from fake_tap import KEY, USER_ID
from homeassistant.core import HomeAssistant

from custom_components.grohe_blue.diagnostics import async_get_config_entry_diagnostics

from .conftest import ADDRESS


async def test_diagnostics_hold_no_secrets(hass: HomeAssistant, setup) -> None:
    entry = await setup()
    await hass.services.async_call("button", "press", {"entity_id": "button.kitchen_stop"}, blocking=True)
    data = await async_get_config_entry_diagnostics(hass, entry)
    text = repr(data)
    assert KEY not in text
    assert USER_ID not in text
    assert ADDRESS not in text
    assert data["session"]["responses_by_code"] == {"success": 1}
    assert data["last_result"]["result"] == "success"
