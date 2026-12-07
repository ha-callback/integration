"""Per-phone Assist pipeline and voice detection sensitivity selects."""

from __future__ import annotations

from homeassistant.components.assist_pipeline import (
    AssistPipelineSelect,
    VadSensitivitySelect,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN, SIGNAL_DEVICE_ADDED
from .data import AssistCallConfigEntry, PhoneDevice
from .entity import AssistCallEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AssistCallConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up selects."""

    @callback
    def _add(device: PhoneDevice) -> None:
        async_add_entities(
            [PhonePipelineSelect(hass, device), PhoneVadSensitivitySelect(hass, device)]
        )

    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_DEVICE_ADDED, _add))
    for device in entry.runtime_data.devices:
        _add(device)


class PhonePipelineSelect(AssistCallEntity, AssistPipelineSelect):
    """Which Assist pipeline (STT/agent/TTS) to use on calls."""

    def __init__(self, hass: HomeAssistant, device: PhoneDevice) -> None:
        """Initialize."""
        AssistCallEntity.__init__(self, device)
        AssistPipelineSelect.__init__(self, hass, DOMAIN, device.device_id)


class PhoneVadSensitivitySelect(AssistCallEntity, VadSensitivitySelect):
    """How long a pause ends your reply."""

    def __init__(self, hass: HomeAssistant, device: PhoneDevice) -> None:
        """Initialize."""
        AssistCallEntity.__init__(self, device)
        VadSensitivitySelect.__init__(self, hass, device.device_id)
