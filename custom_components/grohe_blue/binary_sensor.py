"""Whether the tap is online, and whether it has a firmware update."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .cloud import Appliance
from .coordinator import GroheBlueConfigEntry, GroheBlueCoordinator
from .entity import GroheBlueEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class GroheBlueBinarySensorDescription(BinarySensorEntityDescription):
    """A binary sensor that reads one status of the appliance."""

    value_fn: Callable[[Appliance], bool | None]


BINARY_SENSORS = (
    GroheBlueBinarySensorDescription(
        key="online",
        translation_key="online",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda appliance: appliance.online,
    ),
    GroheBlueBinarySensorDescription(
        key="update_available",
        translation_key="update_available",
        device_class=BinarySensorDeviceClass.UPDATE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda appliance: appliance.update_available,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: GroheBlueConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the binary sensors of one tap."""
    async_add_entities([ApplianceBinarySensor(entry.runtime_data, description) for description in BINARY_SENSORS])


class ApplianceBinarySensor(GroheBlueEntity, BinarySensorEntity):
    """A status that the tap reported to the cloud."""

    entity_description: GroheBlueBinarySensorDescription

    def __init__(self, coordinator: GroheBlueCoordinator, description: GroheBlueBinarySensorDescription) -> None:
        """Create the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        """Return the status; None while the cloud does not say."""
        return self.entity_description.value_fn(self.coordinator.data)
