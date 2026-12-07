"""Base entities."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .data import PhoneDevice


def phone_device_info(device: PhoneDevice) -> DeviceInfo:
    """Device registry info for a paired phone."""
    software = ", ".join(
        part
        for part in (
            device.os_version,
            f"Callback {device.app_version}" if device.app_version else None,
        )
        if part
    )
    return DeviceInfo(
        identifiers={(DOMAIN, device.device_id)},
        name=device.name,
        manufacturer=device.manufacturer
        or ("Apple" if device.platform in ("ios", "macos", "visionos") else None),
        model=device.model,
        model_id=device.model_id,
        sw_version=software or None,
    )


def hub_device_info(entry: ConfigEntry) -> DeviceInfo:
    """Device registry info for the integration itself."""
    return DeviceInfo(identifiers={(DOMAIN, entry.entry_id)}, name="Callback")


class CallbackEntity(Entity):
    """An entity that belongs to a paired phone."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, device: PhoneDevice) -> None:
        """Initialize."""
        self._device = device
        self._attr_device_info = phone_device_info(device)
