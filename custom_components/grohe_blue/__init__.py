"""Grohe Blue Home water taps, through the Grohe cloud."""

from __future__ import annotations

from functools import partial

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .cloud import GroheClient, Tokens
from .const import CONF_APPLIANCE_ID, CONF_REFRESH_TOKEN, DISPENSING_ENTITY_KEYS, DOMAIN
from .coordinator import GroheBlueConfigEntry, GroheBlueCoordinator
from .services import async_setup_services

PLATFORMS = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.NUMBER, Platform.SENSOR]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

# The entities of version 1 (Bluetooth) that carry over to the cloud; the others (Stop, Connected) are removed.
KEPT_ENTITIES = {"dispense_still", "dispense_medium", "dispense_sparkling", "amount", "last_result"}


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the action, once for every tap."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: GroheBlueConfigEntry) -> None:
    """Set up one tap: log in with the stored refresh token, and read the tap's state."""
    refresh_token = entry.data.get(CONF_REFRESH_TOKEN)
    if not refresh_token:
        # An entry of version 1 (Bluetooth) has no login yet: ask for one.
        raise ConfigEntryAuthFailed(translation_domain=DOMAIN, translation_key="login_required")
    client = GroheClient.from_refresh_token(
        async_get_clientsession(hass), refresh_token, on_tokens=partial(_store_tokens, hass, entry)
    )
    coordinator = GroheBlueCoordinator(hass, entry, client)
    if not coordinator.allow_dispense:
        # Before the first read: while the cloud cannot be reached the setup is retried, and the entities of
        # dispensing must not wait as unavailable ones until it can.
        _remove_dispensing_entities(hass, entry, coordinator.appliance_id)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)


async def async_unload_entry(hass: HomeAssistant, entry: GroheBlueConfigEntry) -> None:
    """Unload one tap."""
    await hass.config_entries.async_unload_platforms_or_raise(entry, PLATFORMS)


@callback
def _store_tokens(hass: HomeAssistant, entry: GroheBlueConfigEntry, tokens: Tokens) -> None:
    """Keep the refresh token that the cloud just gave: it replaced the one that was used, which no longer works.

    The entry has no update listener, so this does not reload it.
    """
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_REFRESH_TOKEN: tokens.refresh_token})


@callback
def _remove_dispensing_entities(hass: HomeAssistant, entry: GroheBlueConfigEntry, appliance_id: str) -> None:
    """Remove the entities of dispensing from the registry, so that a tap that may not pour has none left over.

    The platforms add none of them while dispensing is off. Without this, the ones that an earlier setup made
    would stay in the registry as unavailable entities until someone removed them by hand.
    """
    gone = {f"{appliance_id}_{key}" for key in DISPENSING_ENTITY_KEYS}
    entities = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(entities, entry.entry_id):
        if entity.unique_id in gone:
            entities.async_remove(entity.entity_id)


async def async_migrate_entry(hass: HomeAssistant, entry: GroheBlueConfigEntry) -> bool:
    """Carry an entry of version 1 (Bluetooth, 0.1.0) over to the cloud.

    The tap keeps its device and its buttons, amount and last result. The entry has no login yet, so setting it
    up asks for one: the Bluetooth key and user id are of no use here and are dropped.
    """
    if entry.version > 2:
        return False
    if entry.version == 1:
        appliance_id = entry.data.get(CONF_APPLIANCE_ID)
        if not appliance_id:
            return False
        _migrate_registries(hass, entry, entry.data.get("address"), appliance_id)
        hass.config_entries.async_update_entry(
            entry, data={CONF_APPLIANCE_ID: appliance_id}, unique_id=appliance_id, version=2
        )
    return True


def _migrate_registries(
    hass: HomeAssistant, entry: GroheBlueConfigEntry, address: str | None, appliance_id: str
) -> None:
    """Name the entities and the device after the appliance instead of the Bluetooth address."""
    entities = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(entities, entry.entry_id):
        prefix = f"{address}_"
        key = entity.unique_id.removeprefix(prefix) if address and entity.unique_id.startswith(prefix) else None
        if key in KEPT_ENTITIES:
            entities.async_update_entity(entity.entity_id, new_unique_id=f"{appliance_id}_{key}")
        else:
            entities.async_remove(entity.entity_id)
    devices = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(devices, entry.entry_id):
        devices.async_update_device(device.id, new_identifiers={(DOMAIN, appliance_id)}, new_connections=set())
