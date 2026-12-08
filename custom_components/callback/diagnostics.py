"""Diagnostics download (Settings > Devices & services > Callback > ⋮)."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntry

from .const import CONF_FCM_SERVICE_ACCOUNT, CONF_PRIVATE_KEY, DOMAIN
from .data import CallbackConfigEntry, PhoneDevice, is_own_build

# Secrets, and identifiers that would let someone push to or impersonate a phone.
TO_REDACT = {
    CONF_PRIVATE_KEY,
    CONF_FCM_SERVICE_ACCOUNT,
    "voip_token",
    "fcm_token",
    "relay_token",
    "refresh_token_id",
    "user_id",
}


def _phone(entry: CallbackConfigEntry, device: PhoneDevice) -> dict[str, Any]:
    data = entry.runtime_data
    satellite = data.satellites.get(device.device_id)
    relays = data.relays
    return {
        **async_redact_data(asdict(device), TO_REDACT),
        "push_method": device.push_method,
        # Whether tokens were provided, without revealing them.
        "push_token_provided": device.push_method != "none",
        "voip_token_provided": bool(device.voip_token),
        "fcm_token_provided": bool(device.fcm_token),
        "relay_token_provided": bool(device.relay_token),
        "relay_error": (
            relays.data.get(device.relay_base_url)
            if relays and relays.data and device.relay_base_url
            else None
        ),
        "entity_id": satellite.entity_id if satellite else None,
        "in_call": any(c.device_id == device.device_id for c in data.calls.values()),
    }


def _relays(entry: CallbackConfigEntry) -> dict[str, Any]:
    relays = entry.runtime_data.relays
    if relays is None:
        return {}
    return {
        "connected": relays.connected,
        "problem": relays.problem,
        "checked_at": relays.checked_at,
        "status": dict(relays.data or {}),
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: CallbackConfigEntry
) -> dict[str, Any]:
    """Everything about the integration (no secrets)."""
    data = entry.runtime_data
    return {
        "mode": "own_build" if is_own_build(entry.data) else "app_store",
        "private_key_provided": bool(entry.data.get(CONF_PRIVATE_KEY)),
        "fcm_service_account_provided": bool(entry.data.get(CONF_FCM_SERVICE_ACCOUNT)),
        "config": async_redact_data(dict(entry.data), TO_REDACT),
        "options": dict(entry.options),
        "push_relays": _relays(entry),
        "pairing_code_active": data.pairing.active,
        "active_calls": len(data.calls),
        "phones": [_phone(entry, device) for device in data.devices],
    }


async def async_get_device_diagnostics(
    hass: HomeAssistant, entry: CallbackConfigEntry, device_entry: DeviceEntry
) -> dict[str, Any]:
    """One phone's details (or the integration's, for the Callback device)."""
    ids = {i for d, i in device_entry.identifiers if d == DOMAIN}
    for device in entry.runtime_data.devices:
        if device.device_id in ids:
            return {"phone": _phone(entry, device), "push_relays": _relays(entry)}
    return await async_get_config_entry_diagnostics(hass, entry)
