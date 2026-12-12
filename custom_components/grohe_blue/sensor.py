"""What the tap reports (the filter, the CO2 and when it measured), and what became of the last dispense."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .cloud import Appliance
from .const import RESULT_OPTIONS
from .coordinator import GroheBlueConfigEntry, GroheBlueCoordinator
from .entity import GroheBlueEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class GroheBlueSensorDescription(SensorEntityDescription):
    """A sensor that reads one value of the appliance."""

    value_fn: Callable[[Appliance], float | datetime | None]


SENSORS = (
    GroheBlueSensorDescription(
        key="remaining_filter",
        translation_key="remaining_filter",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda appliance: appliance.remaining_filter,
    ),
    GroheBlueSensorDescription(
        key="remaining_co2",
        translation_key="remaining_co2",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda appliance: appliance.remaining_co2,
    ),
    GroheBlueSensorDescription(
        key="measured_at",
        translation_key="measured_at",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda appliance: appliance.measured_at,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: GroheBlueConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    """Add the sensors of one tap. "Last result" only comes with dispensing: nothing else sets it."""
    coordinator = entry.runtime_data
    sensors: list[SensorEntity] = [ApplianceSensor(coordinator, description) for description in SENSORS]
    if coordinator.allow_dispense:
        sensors.append(LastResultSensor(coordinator))
    async_add_entities(sensors)


class ApplianceSensor(GroheBlueEntity, SensorEntity):
    """A value that the tap reported to the cloud."""

    entity_description: GroheBlueSensorDescription

    def __init__(self, coordinator: GroheBlueCoordinator, description: GroheBlueSensorDescription) -> None:
        """Create the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float | datetime | None:
        """Return the value."""
        return self.entity_description.value_fn(self.coordinator.data)


class LastResultSensor(GroheBlueEntity, SensorEntity, RestoreEntity):
    """What became of the last dispense command: taken by the cloud, or why not.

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
        """Always: the last result stays true when the cloud cannot be reached."""
        return True

    @property
    def native_value(self) -> str | None:
        """Return the last result."""
        result = self.coordinator.last_result
        return self._restored[0] if result is None else result.result

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the command the result belongs to."""
        result = self.coordinator.last_result
        if result is None:
            keys = ("amount_ml", "water_type", "status_code", "at")
            return {key: self._restored[1][key] for key in keys if key in self._restored[1]}
        return {
            "amount_ml": result.amount_ml,
            "water_type": result.water_type,
            "status_code": result.status_code,
            "at": result.at.isoformat(),
        }
