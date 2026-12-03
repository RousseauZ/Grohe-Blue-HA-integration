"""Grohe Blue Home water taps, controlled locally over Bluetooth LE."""

from __future__ import annotations

from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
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


async def async_setup_entry(hass: HomeAssistant, entry: GroheBlueConfigEntry) -> None:
    """Set up one tap. Nothing is sent to it, and nothing to the cloud, until a command."""
    coordinator = GroheBlueCoordinator(hass, entry)
    entry.runtime_data = coordinator
    coordinator.async_start()

    stop_listener: CALLBACK_TYPE | None = None

    async def stop(_: Event) -> None:
        # Home Assistant does not unload its entries when it stops: let go of the tap's only connection here.
        nonlocal stop_listener
        stop_listener = None  # a one-time listener is gone once it has fired
        await coordinator.session.close()

    @callback
    def remove_stop_listener() -> None:
        if stop_listener is not None:
            stop_listener()

    stop_listener = hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop)
    entry.async_on_unload(remove_stop_listener)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: GroheBlueConfigEntry) -> None:
    """Unload one tap and release its connection."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)
    await entry.runtime_data.session.close()
