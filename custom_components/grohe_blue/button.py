"""Buttons that pour still, medium or sparkling water."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .cloud import WaterType
from .const import WATER_TYPES
from .coordinator import GroheBlueConfigEntry, GroheBlueCoordinator
from .entity import GroheBlueEntity

# The client sends the commands one at a time itself.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: GroheBlueConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the buttons of one tap, unless dispensing is switched off."""
    coordinator = entry.runtime_data
    if coordinator.allow_dispense:
        async_add_entities([DispenseButton(coordinator, name, water_type) for name, water_type in WATER_TYPES.items()])


class DispenseButton(GroheBlueEntity, ButtonEntity):
    """Pour the amount set in the entity "Amount", of one water type."""

    def __init__(self, coordinator: GroheBlueCoordinator, name: str, water_type: WaterType) -> None:
        """Create the button."""
        super().__init__(coordinator, f"dispense_{name}")
        self._attr_translation_key = f"dispense_{name}"
        self._water_type = water_type

    @property
    def available(self) -> bool:
        """Follow whether the cloud answers and the tap is online: a press on a tap that is off does nothing."""
        return super().available and self.coordinator.data.online is not False

    async def async_press(self) -> None:
        """Pour."""
        await self.coordinator.async_dispense(self.coordinator.amount_ml, self._water_type)
