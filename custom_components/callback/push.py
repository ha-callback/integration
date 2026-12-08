"""Ring a phone: through the push relay (App Store app) or directly (own build:
APNs for Apple devices, FCM for Android)."""

from __future__ import annotations

import logging
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .apns import APNsError
from .data import CallbackData, PhoneDevice

_LOGGER = logging.getLogger(__name__)


async def async_ring(
    hass: HomeAssistant, data: CallbackData, device: PhoneDevice, payload: dict[str, Any]
) -> None:
    """Send the VoIP push that makes the phone ring. Raises APNsError."""
    if device.push_url and device.relay_token:
        await _async_ring_via_relay(hass, device, payload)
    elif data.apns is None and data.fcm is None:
        # Set up for a relay, but the phone still has its direct push token
        # (for example, right after switching from own keys to a relay).
        raise HomeAssistantError(
            f"{device.name} hasn't registered with the push relay yet. Open the "
            "Callback app on it"
        )
    elif device.platform == "android" and device.fcm_token:
        if data.fcm is None:
            raise HomeAssistantError(
                f"{device.name} runs a self-built Android app. Add your Firebase "
                "service account under Callback > Reconfigure"
            )
        await data.fcm.async_send(device.fcm_token, payload)
    elif device.voip_token:
        if data.apns is None:
            raise HomeAssistantError(
                f"{device.name} runs a self-built app. Add your APNs key under "
                "Callback > Reconfigure"
            )
        extra = {"mac_alert": True} if device.platform == "macos" else {}
        await data.apns.async_send_voip(
            device.voip_token, payload, sandbox=device.sandbox, **extra
        )
    else:
        raise HomeAssistantError(
            f"{device.name} has no push token. Open the Callback app on it"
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
