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
from .data import CallbackConfigEntry
from .entity import hub_device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CallbackConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the QR image."""
    async_add_entities([PairingQRImage(hass, entry)])


# Shown while no code is active. Deliberately not a QR code: a scannable
# placeholder looks like a pairing code that "does nothing" when scanned.
PLACEHOLDER_SVG = b"""<svg xmlns="http://www.w3.org/2000/svg" width="320" height="320" viewBox="0 0 320 320">
<rect width="320" height="320" rx="16" fill="#f2f2f2"/>
<rect x="40" y="40" width="240" height="240" rx="12" fill="none" stroke="#c4c4c4" stroke-width="4" stroke-dasharray="14 10"/>
<g font-family="sans-serif" text-anchor="middle" fill="#555">
<text x="160" y="148" font-size="20" font-weight="bold">No pairing code</text>
<text x="160" y="180" font-size="15">Press &#8220;New pairing code&#8221;</text>
<text x="160" y="202" font-size="15">to show one here</text>
</g>
</svg>"""


def _render_qr(payload: str) -> bytes:
    buf = io.BytesIO()
    segno.make(payload, error="m").save(buf, kind="png", scale=8, border=3)
    return buf.getvalue()


class PairingQRImage(ImageEntity):
    """Shows the current pairing QR code; empty once used or expired."""

    _attr_has_entity_name = True
    _attr_translation_key = "pairing_qr"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_content_type = "image/svg+xml"

    def __init__(self, hass: HomeAssistant, entry: CallbackConfigEntry) -> None:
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
        active = self._entry.runtime_data.pairing.active
        self._attr_content_type = "image/png" if active else "image/svg+xml"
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
        """Render the QR code, or the placeholder when no code is active."""
        payload = self._entry.runtime_data.pairing.qr_payload
        if payload is None:
            return PLACEHOLDER_SVG
        return await self.hass.async_add_executor_job(_render_qr, payload)
