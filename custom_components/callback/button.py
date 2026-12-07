"""Buttons: create a pairing QR code, and place a test call."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import network
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .call import CALL_TRIGGER
from .const import SIGNAL_DEVICE_ADDED
from .data import CallbackConfigEntry, PhoneDevice
from .entity import CallbackEntity, hub_device_info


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
        [
            PairingButton(entry),
            *(TestCallButton(entry, device) for device in entry.runtime_data.devices),
        ]
    )


class PairingButton(ButtonEntity):
    """Create a one-time QR code that the app scans to sign in."""

    _attr_has_entity_name = True
    _attr_translation_key = "new_pairing_code"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: CallbackConfigEntry) -> None:
        """Initialize."""
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}-new_pairing_code"
        self._attr_device_info = hub_device_info(entry)

    async def async_press(self) -> None:
        """Create a new code for the user who pressed the button."""
        user = None
        if self._context is not None and self._context.user_id:
            user = await self.hass.auth.async_get_user(self._context.user_id)
        if user is None or user.system_generated:
            # Pressed from an automation: fall back to the owner.
            user = await self.hass.auth.async_get_owner()
        if user is None:
            raise HomeAssistantError("No user to pair the phone for")

        try:
            # The phone needs a URL it can reach, so prefer the external one.
            base_url = network.get_url(self.hass, prefer_external=True)
        except network.NoURLAvailableError as err:
            raise HomeAssistantError(
                "Set an external or internal URL under Settings > System > Network"
            ) from err
        self._entry.runtime_data.pairing.async_new_code(user.id, base_url)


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
        token = CALL_TRIGGER.set("test_call")
        try:
            await satellite.async_internal_announce(
                message="This is a test call from Home Assistant. Goodbye.",
                preannounce=False,
            )
        finally:
            CALL_TRIGGER.reset(token)
        # Nothing follows a test call: end it shortly after "Goodbye".
        satellite.hang_up_soon()
