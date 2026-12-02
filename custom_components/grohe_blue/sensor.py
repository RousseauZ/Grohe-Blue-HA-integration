"""The outcome of the last command."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import RESULT_OPTIONS
from .coordinator import GroheBlueConfigEntry, GroheBlueCoordinator
from .entity import GroheBlueEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: GroheBlueConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the sensor of one tap."""
    async_add_entities([LastResultSensor(entry.runtime_data)])


class LastResultSensor(GroheBlueEntity, SensorEntity, RestoreEntity):
    """What the tap answered to the last command, or why it could not answer.

    The attributes say which command it was and when.
    """

    _attr_translation_key = "last_result"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = RESULT_OPTIONS

    def __init__(self, coordinator: GroheBlueCoordinator) -> None:
        """Create the sensor."""
        super().__init__(coordinator, "last_result")
        self._restored: tuple[str | None, dict[str, Any]] = (None, {})

    async def async_added_to_hass(self) -> None:
        """Show the last result of before the restart until there is a new one."""
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None and last.state in RESULT_OPTIONS:
            self._restored = (last.state, dict(last.attributes))

    @property
    def available(self) -> bool:
        """Always: the last result stays true when the tap is out of reach."""
        return True

    @property
    def native_value(self) -> str | None:
        """Return the last result."""
        data = self.coordinator.data
        return self._restored[0] if data is None else data.result

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the command the result belongs to."""
        data = self.coordinator.data
        if data is None:
            keys = ("command", "amount_ml", "water_type", "code", "at")
            return {key: self._restored[1][key] for key in keys if key in self._restored[1]}
        return {
            "command": data.command,
            "amount_ml": data.amount_ml,
            "water_type": data.water_type,
            "code": data.code,
            "at": data.at.isoformat(),
        }
