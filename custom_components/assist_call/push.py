"""Ring a phone: through the push relay (App Store app) or directly (own build)."""

from __future__ import annotations

import logging
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .apns import APNsError
from .data import AssistCallData, PhoneDevice

_LOGGER = logging.getLogger(__name__)


async def async_ring(
    hass: HomeAssistant, data: AssistCallData, device: PhoneDevice, payload: dict[str, Any]
) -> None:
    """Send the VoIP push that makes the phone ring. Raises APNsError."""
    if device.push_url and device.relay_token:
        await _async_ring_via_relay(hass, device, payload)
    elif device.voip_token:
        if data.apns is None:
            raise HomeAssistantError(
                f"{device.name} runs a self-built app. Add your APNs key under "
                "Assist Call > Reconfigure"
            )
        extra = {"mac_alert": True} if device.platform == "macos" else {}
        await data.apns.async_send_voip(
            device.voip_token, payload, sandbox=device.sandbox, **extra
        )
    else:
        raise HomeAssistantError(
            f"{device.name} has no push token. Open the Assist Call app on it"
        )


async def _async_ring_via_relay(
    hass: HomeAssistant, device: PhoneDevice, payload: dict[str, Any]
) -> None:
    assert device.push_url and device.relay_token
    session = async_get_clientsession(hass)
    try:
        async with session.post(
            device.push_url,
            json={"relay_token": device.relay_token, **payload},
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            if resp.status == 200:
                return
            try:
                reason = (await resp.json(content_type=None) or {}).get("reason")
            except ValueError:
                reason = None
            raise APNsError(resp.status, reason or f"Relay returned {resp.status}")
    except (aiohttp.ClientError, TimeoutError) as err:
        raise APNsError(0, f"Push relay unreachable: {err}") from err
