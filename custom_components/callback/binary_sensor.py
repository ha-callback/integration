"""Push relay connectivity."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .data import CallbackConfigEntry
from .entity import hub_device_info
from .status import RelayMonitor


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CallbackConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the relay connectivity sensor."""
    assert entry.runtime_data.relays is not None
    async_add_entities([RelayConnectivity(entry, entry.runtime_data.relays)])


class RelayConnectivity(CoordinatorEntity[RelayMonitor], BinarySensorEntity):
    """On when every push relay the phones use answers its health check."""

    _attr_has_entity_name = True
    _attr_translation_key = "push_relay"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: CallbackConfigEntry, monitor: RelayMonitor) -> None:
        """Initialize."""
        super().__init__(monitor)
        self._attr_unique_id = f"{entry.entry_id}-push_relay"
        self._attr_device_info = hub_device_info(entry)

    @property
    def available(self) -> bool:
        """Stay available so failures show as "Disconnected", not "Unavailable"."""
        return True

    @property
    def is_on(self) -> bool:
        """Connected."""
        return self.coordinator.connected

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Which relays were checked and why they failed."""
        return {
            "relays": self.coordinator.relay_urls,
            "error": self.coordinator.problem,
            "checked_at": self.coordinator.checked_at,
        }
