"""Whether Home Assistant holds the tap's only BLE connection."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import GroheBlueConfigEntry, GroheBlueCoordinator
from .entity import GroheBlueEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: GroheBlueConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the connection sensor of one tap."""
    async_add_entities([ConnectedSensor(entry.runtime_data)])


class ConnectedSensor(GroheBlueEntity, BinarySensorEntity):
    """On while Home Assistant is connected; the Grohe app cannot connect then.

    The connection is made for a command and released a few seconds after it,
    or after the predicted pour time and a margin.
    """

    _attr_translation_key = "connected"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: GroheBlueCoordinator) -> None:
        """Create the sensor."""
        super().__init__(coordinator, "connected")

    @property
    def available(self) -> bool:
        """Always: "not connected" is true also when the tap is out of reach."""
        return True

    @property
    def is_on(self) -> bool:
        """Return True while connected."""
        return self.coordinator.session.connected
