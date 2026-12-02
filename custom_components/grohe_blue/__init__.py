"""Grohe Blue Home water taps, controlled locally over Bluetooth LE."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .coordinator import GroheBlueConfigEntry, GroheBlueCoordinator
from .services import async_setup_services

PLATFORMS = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.NUMBER, Platform.SENSOR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions, once for every tap."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: GroheBlueConfigEntry) -> bool:
    """Set up one tap. Nothing is sent to it, and nothing to the cloud, until a command."""
    coordinator = GroheBlueCoordinator(hass, entry)
    entry.runtime_data = coordinator
    coordinator.async_start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GroheBlueConfigEntry) -> bool:
    """Unload one tap and release its connection."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.session.close()
    return unload_ok
