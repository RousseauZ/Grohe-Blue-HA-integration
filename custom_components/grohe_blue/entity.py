"""Base class of the Grohe Blue entities."""

from __future__ import annotations

from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import GroheBlueCoordinator


class GroheBlueEntity(CoordinatorEntity[GroheBlueCoordinator]):
    """An entity of one tap."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: GroheBlueCoordinator, key: str) -> None:
        """Set the identity; ``key`` is the stable part of the unique id."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.address}_{key}"
        self._attr_device_info = coordinator.device_info

    @property
    def available(self) -> bool:
        """Follow whether an adapter or proxy can reach the tap."""
        return self.coordinator.available
