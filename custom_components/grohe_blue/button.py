"""Buttons that pour still, medium or sparkling water, and one that stops."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .bluelink import WaterType
from .const import WATER_TYPES
from .coordinator import GroheBlueConfigEntry, GroheBlueCoordinator
from .entity import GroheBlueEntity

# The session sends one command at a time itself: it refuses a dispense while another command
# is on its way, and lets a stop wait for it.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: GroheBlueConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the buttons of one tap."""
    coordinator = entry.runtime_data
    async_add_entities(
        [DispenseButton(coordinator, name, water_type) for name, water_type in WATER_TYPES.items()]
        + [StopButton(coordinator)]
    )


class DispenseButton(GroheBlueEntity, ButtonEntity):
    """Pour the amount set in the entity "Amount", of one water type."""

    def __init__(self, coordinator: GroheBlueCoordinator, name: str, water_type: WaterType) -> None:
        """Create the button."""
        super().__init__(coordinator, f"dispense_{name}")
        self._attr_translation_key = f"dispense_{name}"
        self._water_type = water_type

    async def async_press(self) -> None:
        """Pour."""
        await self.coordinator.async_dispense(self.coordinator.amount_ml, self._water_type)


class StopButton(GroheBlueEntity, ButtonEntity):
    """Stop pouring."""

    _attr_translation_key = "stop"

    def __init__(self, coordinator: GroheBlueCoordinator) -> None:
        """Create the button."""
        super().__init__(coordinator, "stop")

    async def async_press(self) -> None:
        """Stop."""
        await self.coordinator.async_stop()
