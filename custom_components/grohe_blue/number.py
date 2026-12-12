"""The amount the dispense buttons pour."""

from __future__ import annotations

from homeassistant.components.number import NumberMode, RestoreNumber
from homeassistant.const import EntityCategory, UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import AMOUNT_STEP_ML, MAX_AMOUNT_ML, MIN_AMOUNT_ML
from .coordinator import GroheBlueConfigEntry, GroheBlueCoordinator
from .entity import GroheBlueEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: GroheBlueConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the amount of one tap, unless dispensing is switched off."""
    if entry.runtime_data.allow_dispense:
        async_add_entities([AmountNumber(entry.runtime_data)])


class AmountNumber(GroheBlueEntity, RestoreNumber):
    """How much the dispense buttons pour. A setting of Home Assistant; the tap does not store it."""

    _attr_translation_key = "amount"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_min_value = MIN_AMOUNT_ML
    _attr_native_max_value = MAX_AMOUNT_ML
    _attr_native_step = AMOUNT_STEP_ML
    _attr_native_unit_of_measurement = UnitOfVolume.MILLILITERS
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: GroheBlueCoordinator) -> None:
        """Create the amount."""
        super().__init__(coordinator, "amount")

    async def async_added_to_hass(self) -> None:
        """Take back the amount of before the restart."""
        await super().async_added_to_hass()
        last = await self.async_get_last_number_data()
        if last is not None and last.native_value is not None:
            value = int(last.native_value)
            if MIN_AMOUNT_ML <= value <= MAX_AMOUNT_ML:
                self.coordinator.amount_ml = value

    @property
    def available(self) -> bool:
        """Always settable: it is stored in Home Assistant, not in the tap."""
        return True

    @property
    def native_value(self) -> float:
        """Return the amount."""
        return self.coordinator.amount_ml

    async def async_set_native_value(self, value: float) -> None:
        """Set the amount."""
        self.coordinator.amount_ml = int(value)
        self.async_write_ha_state()
