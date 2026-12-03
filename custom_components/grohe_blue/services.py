"""The actions grohe_blue.dispense and grohe_blue.stop."""

from __future__ import annotations

import probatio
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr

from .bluelink import MAX_AMOUNT_ML, MIN_AMOUNT_ML
from .const import ATTR_AMOUNT, ATTR_DEVICE_ID, ATTR_WATER_TYPE, DOMAIN, SERVICE_DISPENSE, SERVICE_STOP, WATER_TYPES
from .coordinator import GroheBlueCoordinator

STOP_SCHEMA = probatio.Schema({probatio.Optional(ATTR_DEVICE_ID): cv.string})
DISPENSE_SCHEMA = STOP_SCHEMA.extend(
    {
        probatio.Required(ATTR_AMOUNT): probatio.All(
            probatio.Coerce(int), probatio.Range(min=MIN_AMOUNT_ML, max=MAX_AMOUNT_ML)
        ),
        probatio.Required(ATTR_WATER_TYPE): probatio.In(list(WATER_TYPES)),
    }
)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions."""

    async def dispense(call: ServiceCall) -> None:
        coordinator = _coordinator(hass, call)
        await coordinator.async_dispense(call.data[ATTR_AMOUNT], WATER_TYPES[call.data[ATTR_WATER_TYPE]])

    async def stop(call: ServiceCall) -> None:
        await _coordinator(hass, call).async_stop()

    hass.services.async_register(DOMAIN, SERVICE_DISPENSE, dispense, schema=DISPENSE_SCHEMA)
    hass.services.async_register(DOMAIN, SERVICE_STOP, stop, schema=STOP_SCHEMA)


def _coordinator(hass: HomeAssistant, call: ServiceCall) -> GroheBlueCoordinator:
    """Return the tap the action is for: the chosen device, or the only tap there is."""
    entries = [entry for entry in hass.config_entries.async_entries(DOMAIN) if entry.state is ConfigEntryState.LOADED]
    device_id = call.data.get(ATTR_DEVICE_ID)
    if device_id:
        device = dr.async_get(hass).async_get(device_id)
        chosen = [entry for entry in entries if device is not None and entry.entry_id == device.config_entry_id]
        if not chosen:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="unknown_device")
        return chosen[0].runtime_data
    if len(entries) == 1:
        return entries[0].runtime_data
    raise ServiceValidationError(
        translation_domain=DOMAIN, translation_key="no_tap" if not entries else "choose_device"
    )
