"""Callback: Home Assistant calls your phone (CallKit) and talks to you."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import (
    config_validation as cv,
)
from homeassistant.helpers import (
    device_registry as dr,
)
from homeassistant.helpers import (
    entity_registry as er,
)
from homeassistant.helpers import (
    instance_id,
)
from homeassistant.helpers.typing import ConfigType

from .apns import APNsClient
from .const import (
    CONF_BUNDLE_ID,
    CONF_FCM_SERVICE_ACCOUNT,
    CONF_KEY_ID,
    CONF_PRIVATE_KEY,
    CONF_TEAM_ID,
    DOMAIN,
)
from .data import CallbackConfigEntry, CallbackData, DeviceStore
from .fcm import FCMClient, parse_service_account
from .http import async_register_views
from .services import async_register_services
from .status import RelayMonitor

PLATFORMS = [
    Platform.ASSIST_SATELLITE,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.SELECT,
    Platform.SENSOR,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the HTTP API."""
    async_register_views(hass)
    async_register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: CallbackConfigEntry) -> bool:
    """Set up Callback."""
    devices = DeviceStore(hass)
    await devices.async_load()
    apns = None
    if entry.data.get(CONF_PRIVATE_KEY):
        # Own build of the app: Home Assistant signs pushes itself.
        apns = APNsClient(
            hass,
            team_id=entry.data[CONF_TEAM_ID],
            key_id=entry.data[CONF_KEY_ID],
            private_key=entry.data[CONF_PRIVATE_KEY],
            bundle_id=entry.data[CONF_BUNDLE_ID],
        )
    fcm = None
    if service_account := entry.data.get(CONF_FCM_SERVICE_ACCOUNT):
        # Own build of the Android app: Home Assistant sends FCM pushes itself.
        fcm = FCMClient(hass, parse_service_account(service_account))
    entry.runtime_data = CallbackData(
        apns=apns,
        fcm=fcm,
        devices=devices,
        home_id=await instance_id.async_get(hass),
    )
    entry.runtime_data.relays = RelayMonitor(hass, entry)
    # Not async_config_entry_first_refresh: an unreachable relay must not
    # stop the integration from loading.
    await entry.runtime_data.relays.async_refresh()

    # Drop registry devices whose phone was removed while we were not running.
    dev_reg = dr.async_get(hass)
    for dev_entry in dr.async_entries_for_config_entry(dev_reg, entry.entry_id):
        ids = {i for d, i in dev_entry.identifiers if d == DOMAIN}
        if entry.entry_id not in ids and not any(devices.get(i) for i in ids):
            dev_reg.async_update_device(
                dev_entry.id, remove_config_entry_id=entry.entry_id
            )

    # QR pairing was removed in 0.18: drop its button and image.
    ent_reg = er.async_get(hass)
    for platform, suffix in (("button", "new_pairing_code"), ("image", "pairing_qr")):
        if entity_id := ent_reg.async_get_entity_id(
            platform, DOMAIN, f"{entry.entry_id}-{suffix}"
        ):
            ent_reg.async_remove(entity_id)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def _async_reload(hass: HomeAssistant, entry: CallbackConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: CallbackConfigEntry) -> bool:
    """Unload."""
    data = entry.runtime_data
    for cancel in data.scheduled_test_calls.values():
        cancel()
    data.scheduled_test_calls.clear()
    for call in list(data.calls.values()):
        await call.async_hangup("unavailable")
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await data.devices.async_flush()
        if data.apns is not None:
            await data.apns.async_close()
    return unloaded


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: CallbackConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Allow deleting a phone from the UI; this also signs the app out."""
    ids = {i for d, i in device_entry.identifiers if d == DOMAIN}
    if entry.entry_id in ids:
        return False  # the hub device stays
    for device_id in ids:
        device = entry.runtime_data.devices.async_remove(device_id)
        if device and device.refresh_token_id and (
            token := hass.auth.async_get_refresh_token(device.refresh_token_id)
        ):
            hass.auth.async_remove_refresh_token(token)
    return True
