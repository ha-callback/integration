"""Buttons: place a test call."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import SIGNAL_DEVICE_ADDED
from .data import CallbackConfigEntry, PhoneDevice
from .entity import CallbackEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CallbackConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up buttons."""

    @callback
    def _add(device: PhoneDevice) -> None:
        async_add_entities([TestCallButton(entry, device)])

    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_DEVICE_ADDED, _add))
    async_add_entities(
        [TestCallButton(entry, device) for device in entry.runtime_data.devices]
    )


class TestCallButton(CallbackEntity, ButtonEntity):
    """Ring the phone and play a short message."""

    _attr_translation_key = "test_call"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: CallbackConfigEntry, device: PhoneDevice) -> None:
        """Initialize."""
        super().__init__(device)
        self._entry = entry
        self._attr_unique_id = f"{device.device_id}-test_call"

    async def async_press(self) -> None:
        """Place the test call."""
        satellite = self._entry.runtime_data.satellites.get(self._device.device_id)
        if satellite is None:
            raise HomeAssistantError("Satellite entity is not available")
        await satellite.async_test_call()
