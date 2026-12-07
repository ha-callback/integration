"""QR code image used to pair a phone without typing a password."""

from __future__ import annotations

import io

import segno

from homeassistant.components.image import ImageEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import SIGNAL_PAIRING_UPDATED
from .data import AssistCallConfigEntry
from .entity import hub_device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AssistCallConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the QR image."""
    async_add_entities([PairingQRImage(hass, entry)])


def _render(payload: str | None) -> bytes:
    buf = io.BytesIO()
    if payload is None:
        # Grey placeholder that decodes to a hint rather than a pairing link.
        segno.make("Press 'New pairing code'", error="l").save(
            buf, kind="png", scale=6, border=2, dark="#bbbbbb"
        )
    else:
        segno.make(payload, error="m").save(buf, kind="png", scale=8, border=3)
    return buf.getvalue()


class PairingQRImage(ImageEntity):
    """Shows the current pairing QR code; empty once used or expired."""

    _attr_has_entity_name = True
    _attr_translation_key = "pairing_qr"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_content_type = "image/png"

    def __init__(self, hass: HomeAssistant, entry: AssistCallConfigEntry) -> None:
        """Initialize."""
        super().__init__(hass)
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}-pairing_qr"
        self._attr_device_info = hub_device_info(entry)
        self._attr_image_last_updated = dt_util.utcnow()

    async def async_added_to_hass(self) -> None:
        """Refresh when the code changes."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(self.hass, SIGNAL_PAIRING_UPDATED, self._updated)
        )

    @callback
    def _updated(self) -> None:
        self._attr_image_last_updated = dt_util.utcnow()
        self.async_write_ha_state()

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """Expose expiry so dashboards can show it."""
        pairing = self._entry.runtime_data.pairing
        return {
            "active": pairing.active,
            "expires_at": (
                dt_util.utc_from_timestamp(pairing.expires_at).isoformat()
                if pairing.active
                else None
            ),
        }

    async def async_image(self) -> bytes | None:
        """Render the QR code."""
        payload = self._entry.runtime_data.pairing.qr_payload
        return await self.hass.async_add_executor_job(_render, payload)
