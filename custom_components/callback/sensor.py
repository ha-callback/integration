"""Diagnostic sensors: how each phone is reached, its last call, push mode."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import (
    CONF_BUNDLE_ID,
    CONF_KEY_ID,
    CONF_PRIVATE_KEY,
    CONF_TEAM_ID,
    SIGNAL_DEVICE_ADDED,
    SIGNAL_DEVICE_UPDATED,
)
from .data import CallbackConfigEntry, PhoneDevice, is_own_build
from .entity import CallbackEntity, hub_device_info

PUSH_METHODS = ["relay", "direct", "none"]
CALL_RESULTS = [
    "done",
    "remote_hangup",
    "declined",
    "missed",
    "busy",
    "no_answer",
    "answered_elsewhere",
    "push_failed",
    "unavailable",
    "ended",
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CallbackConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up sensors."""

    @callback
    def _add(device: PhoneDevice) -> None:
        async_add_entities(
            [PushMethodSensor(entry, device), LastCallSensor(entry, device)]
        )

    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_DEVICE_ADDED, _add))
    async_add_entities([PushModeSensor(entry)])
    for device in entry.runtime_data.devices:
        _add(device)


class _PhoneSensor(CallbackEntity, SensorEntity):
    """A diagnostic sensor that follows a phone's stored record."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    # Used for the unique id and the translation key.
    entity_description_key = ""

    def __init__(self, entry: CallbackConfigEntry, device: PhoneDevice) -> None:
        super().__init__(device)
        self._entry = entry
        self._attr_unique_id = f"{device.device_id}-{self.entity_description_key}"
        self._attr_translation_key = self.entity_description_key

    @property
    def _record(self) -> PhoneDevice:
        return self._entry.runtime_data.devices.get(self._device.device_id) or self._device

    async def async_added_to_hass(self) -> None:
        """Update when the phone registers again or a call ends."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_DEVICE_UPDATED.format(self._device.device_id),
                self.async_write_ha_state,
            )
        )


class PushMethodSensor(_PhoneSensor):
    """How Home Assistant rings this phone."""

    entity_description_key = "push"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = PUSH_METHODS

    @property
    def native_value(self) -> str:
        """relay / direct / none."""
        return self._record.push_method

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Where pushes go, and the device's own report."""
        record = self._record
        return {
            "token_provided": record.push_method != "none",
            "relay": record.relay_base_url,
            "apns_environment": "sandbox" if record.sandbox else "production",
            "registered_at": record.registered_at,
        }


class LastCallSensor(_PhoneSensor):
    """When the last call ended, and how."""

    entity_description_key = "last_call"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self) -> datetime | None:
        """End time of the last call."""
        if at := self._record.last_call_at:
            return dt_util.parse_datetime(at)
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """How it ended, and what happened (the phone's log is in diagnostics)."""
        details = dict(self._record.last_call_details or {})
        details.pop("phone_log", None)
        return {"result": self._record.last_call_result, **details}


class PushModeSensor(SensorEntity):
    """App Store build (via relay) or own build (direct APNs with your key)."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "push_mode"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM

    def __init__(self, entry: CallbackConfigEntry) -> None:
        """Initialize."""
        self._entry = entry
        self._attr_options = ["app_store", "own_build"]
        self._attr_unique_id = f"{entry.entry_id}-push_mode"
        self._attr_device_info = hub_device_info(entry)

    @property
    def native_value(self) -> str:
        """Which kind of app this integration is set up for."""
        return "own_build" if is_own_build(self._entry.data) else "app_store"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """The keys' identifiers for own builds; never the keys themselves."""
        data = self._entry.data
        attributes: dict[str, Any] = {}
        if data.get(CONF_PRIVATE_KEY):
            attributes |= {
                "team_id": data.get(CONF_TEAM_ID),
                "key_id": data.get(CONF_KEY_ID),
                "bundle_id": data.get(CONF_BUNDLE_ID),
            }
        if (fcm := self._entry.runtime_data.fcm) is not None:
            attributes["firebase_project"] = fcm.project_id
        return attributes
