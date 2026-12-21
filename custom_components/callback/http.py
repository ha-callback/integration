"""HTTP API used by the phone app."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from html import escape
from http import HTTPStatus
from typing import Any
from urllib.parse import urlencode

import voluptuous as vol
from aiohttp import web
from homeassistant.auth.models import User
from homeassistant.components.http import (
    KEY_HASS,
    KEY_HASS_REFRESH_TOKEN_ID,
    KEY_HASS_USER,
    HomeAssistantView,
)
from homeassistant.components.http.data_validator import RequestDataValidator
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback, valid_entity_id
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .const import (
    APP_OAUTH_CALLBACK,
    CONF_RELAY_URL,
    DEFAULT_RELAY_URL,
    DOMAIN,
    MAX_TEST_CALL_DELAY,
    SIGNAL_DEVICE_ADDED,
    URL_CALL_WS,
    URL_CALLS,
    URL_DECLINE,
    URL_DEVICE,
    URL_DEVICES,
    URL_OAUTH_REDIRECT,
    URL_TEST_CALL,
)
from .data import CallbackConfigEntry, PhoneDevice, home_name, is_own_build
from .entity import phone_device_info

_LOGGER = logging.getLogger(__name__)

CLIENT_NAME = "Callback"
# How long registering a new phone waits for its satellite entity (2 s).
NEW_ENTITY_WAIT_STEPS = 20
NEW_ENTITY_WAIT_STEP = 0.1
PLATFORMS = ["ios", "android", "macos", "visionos"]


@callback
def async_register_views(hass: HomeAssistant) -> None:
    """Register the views (once, independent of the config entry)."""
    for view in (
        OAuthRedirectView,
        DevicesView,
        DeviceView,
        TestCallView,
        StartCallView,
        DeclineCallView,
        CallWebSocketView,
    ):
        hass.http.register_view(view())


def get_loaded_entry(hass: HomeAssistant) -> CallbackConfigEntry | None:
    """Return the loaded config entry, if any."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            return entry
    return None


def satellite_entity_id(hass: HomeAssistant, device_id: str) -> str | None:
    """The phone's assist satellite entity, the one actions target."""
    return er.async_get(hass).async_get_entity_id(
        "assist_satellite", DOMAIN, f"{device_id}-assist_satellite"
    )


def relay_url_for_phones(entry: CallbackConfigEntry) -> str | None:
    """The relay phones should register with, only when they need one:
    the custom relay if one is set, otherwise Callback's own.

    With the user's own keys (APNs, Firebase) Home Assistant pushes
    directly, so phones send their push token instead.
    """
    if is_own_build(entry.data):
        return None
    return entry.options.get(CONF_RELAY_URL) or DEFAULT_RELAY_URL


def _not_ready() -> web.Response:
    return web.json_response(
        {"message": "Callback is not set up"}, status=HTTPStatus.SERVICE_UNAVAILABLE
    )


def _may_use(user: User, device: PhoneDevice) -> bool:
    return user.is_admin or user.id == device.user_id


class OAuthRedirectView(HomeAssistantView):
    """OAuth redirect URI for the apps' "Sign in with Home Assistant".

    The apps use the server's own URL as client_id and this endpoint, on the
    same host, as redirect_uri, so Home Assistant accepts it without fetching
    anything (works offline, no hosted page needed). It forwards the
    authorization result to the app's URL scheme, where the system sign-in
    sheet hands it back to the app. The target is fixed, so this is not an
    open redirect; the code is useless without the app's PKCE verifier.
    """

    url = URL_OAUTH_REDIRECT
    name = "api:callback:oauth_redirect"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        """Forward code/state (or error) to the app."""
        params = {
            key: request.query[key]
            for key in ("code", "state", "error", "error_description")
            if key in request.query
        }
        if "code" not in params and "error" not in params:
            # Also lets the apps check that the integration is installed.
            return self.json_message("Missing code", HTTPStatus.BAD_REQUEST)
        target = f"{APP_OAUTH_CALLBACK}?{urlencode(params)}"
        # A plain 302 is enough for the sign-in sheet; the page is a fallback
        # for browsers that don't follow redirects to app URLs.
        return web.Response(
            status=HTTPStatus.FOUND,
            headers={"Location": target, "Cache-Control": "no-store"},
            content_type="text/html",
            text=(
                "<!doctype html><meta charset=utf-8><title>Callback</title>"
                f'<p><a href="{escape(target)}">Return to the Callback app</a></p>'
            ),
        )


class DevicesView(HomeAssistantView):
    """List and register phones."""

    url = URL_DEVICES
    name = "api:callback:devices"

    async def get(self, request: web.Request) -> web.Response:
        """List the caller's phones. Also lets the app check the integration."""
        hass = request.app[KEY_HASS]
        if (entry := get_loaded_entry(hass)) is None:
            return _not_ready()
        user: User = request[KEY_HASS_USER]
        body: dict[str, Any] = {
            # Which home this is, for apps signed in to several.
            "home_id": entry.runtime_data.home_id,
            "home_name": home_name(hass, entry.options),
            # Who the app is signed in as: calls to this person ring it.
            "user_name": user.name,
            "devices": [
                {
                    "device_id": d.device_id,
                    "name": d.name,
                    "entity_id": satellite_entity_id(hass, d.device_id),
                }
                for d in entry.runtime_data.devices
                if _may_use(user, d)
            ]
        }
        if relay_url := relay_url_for_phones(entry):
            body["relay_url"] = relay_url
        return self.json(body)

    @RequestDataValidator(
        vol.Schema(
            {
                vol.Required("device_id"): vol.All(str, vol.Length(8, 64)),
                vol.Required("name"): vol.All(str, vol.Length(1, 100)),
                vol.Optional("platform", default="ios"): vol.In(PLATFORMS),
                vol.Optional("manufacturer"): vol.All(str, vol.Length(max=100)),
                vol.Optional("model"): vol.All(str, vol.Length(max=100)),
                vol.Optional("model_id"): vol.All(str, vol.Length(max=100)),
                vol.Optional("os_version"): vol.All(str, vol.Length(max=100)),
                vol.Optional("app_version"): vol.All(str, vol.Length(max=100)),
                vol.Optional("voip_token"): vol.Any(None, vol.Match(r"^[0-9a-fA-F]+$")),
                vol.Optional("fcm_token"): vol.Any(
                    None, vol.All(str, vol.Match(r"^[A-Za-z0-9_:\-]{32,4096}$"))
                ),
                vol.Optional("sandbox", default=False): bool,
                vol.Optional("push_url"): vol.Any(
                    None, vol.All(str, vol.Match(r"^https://[^\s]+$"), vol.Length(max=512))
                ),
                vol.Optional("relay_token"): vol.Any(None, vol.All(str, vol.Length(max=1024))),
            }
        )
    )
    async def post(self, request: web.Request, data: dict[str, Any]) -> web.Response:
        """Register a phone or update its push token."""
        hass = request.app[KEY_HASS]
        if (entry := get_loaded_entry(hass)) is None:
            return _not_ready()
        user: User = request[KEY_HASS_USER]
        store = entry.runtime_data.devices

        existing = store.get(data["device_id"])
        if existing is not None and not _may_use(user, existing):
            return self.json_message("Not your device", HTTPStatus.FORBIDDEN)

        device = PhoneDevice(
            device_id=data["device_id"],
            name=data["name"],
            user_id=existing.user_id if existing else user.id,
            platform=data["platform"],
            manufacturer=data.get("manufacturer"),
            model=data.get("model"),
            model_id=data.get("model_id"),
            os_version=data.get("os_version"),
            app_version=data.get("app_version"),
            voip_token=data.get("voip_token"),
            fcm_token=data.get("fcm_token"),
            sandbox=data["sandbox"],
            refresh_token_id=request.get(KEY_HASS_REFRESH_TOKEN_ID),
            push_url=data.get("push_url"),
            relay_token=data.get("relay_token"),
            registered_at=dt_util.utcnow().isoformat(),
        )
        relay_changed = (existing.relay_base_url if existing else None) != device.relay_base_url
        is_new = store.async_upsert(device)
        if relay_changed and (relays := entry.runtime_data.relays):
            await relays.async_request_refresh()

        dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id, **phone_device_info(device)
        )
        if is_new:
            async_dispatcher_send(hass, SIGNAL_DEVICE_ADDED, device)
        # Existing entities read the push token from the store when calling.

        entity_id = satellite_entity_id(hass, device.device_id)
        for _ in range(NEW_ENTITY_WAIT_STEPS):
            if entity_id is not None or not is_new:
                break
            # A new phone's entities are added in the background.
            await asyncio.sleep(NEW_ENTITY_WAIT_STEP)
            entity_id = satellite_entity_id(hass, device.device_id)
        return self.json(
            {"device_id": device.device_id, "created": is_new, "entity_id": entity_id}
        )


class DeviceView(HomeAssistantView):
    """Unregister a phone (the app calls this on sign out)."""

    url = URL_DEVICE
    name = "api:callback:device"

    async def delete(self, request: web.Request, device_id: str) -> web.Response:
        """Remove the phone and its entities."""
        hass = request.app[KEY_HASS]
        if (entry := get_loaded_entry(hass)) is None:
            return _not_ready()
        device = entry.runtime_data.devices.get(device_id)
        if device is None:
            return self.json_message("Unknown device", HTTPStatus.NOT_FOUND)
        if not _may_use(request[KEY_HASS_USER], device):
            return self.json_message("Not your device", HTTPStatus.FORBIDDEN)

        dev_reg = dr.async_get(hass)
        if dev_entry := dev_reg.async_get_device_by_identifier(
            (DOMAIN, device_id), entry.entry_id
        ):
            # Removes the device and its entities. The app revokes its own token.
            dev_reg.async_update_device(
                dev_entry.id, remove_config_entry_id=entry.entry_id
            )
        entry.runtime_data.devices.async_remove(device_id)
        return self.json_message("Removed")

    @RequestDataValidator(
        vol.Schema(
            {
                vol.Optional("name"): vol.All(str, vol.Strip, vol.Length(1, 100)),
                vol.Optional("entity_id"): vol.All(str, vol.Strip, vol.Lower),
            }
        )
    )
    async def patch(
        self, request: web.Request, data: dict[str, Any], device_id: str
    ) -> web.Response:
        """Rename the phone, or change its assist satellite's entity id."""
        hass = request.app[KEY_HASS]
        if (entry := get_loaded_entry(hass)) is None:
            return _not_ready()
        store = entry.runtime_data.devices
        device = store.get(device_id)
        if device is None:
            return self.json_message("Unknown device", HTTPStatus.NOT_FOUND)
        if not _may_use(request[KEY_HASS_USER], device):
            return self.json_message("Not your device", HTTPStatus.FORBIDDEN)

        entity_id = satellite_entity_id(hass, device_id)
        if (new_id := data.get("entity_id")) and new_id != entity_id:
            if entity_id is None:
                return self.json_message("Phone not ready", HTTPStatus.SERVICE_UNAVAILABLE)
            if not new_id.startswith("assist_satellite.") or not valid_entity_id(new_id):
                return self.json_message(
                    "The entity id must look like assist_satellite.my_phone",
                    HTTPStatus.BAD_REQUEST,
                )
            try:
                er.async_get(hass).async_update_entity(entity_id, new_entity_id=new_id)
            except ValueError as err:
                return self.json_message(str(err), HTTPStatus.CONFLICT)
            entity_id = new_id

        if (name := data.get("name")) and name != device.name:
            device.name = name
            store.async_upsert(device)
            dr.async_get(hass).async_get_or_create(
                config_entry_id=entry.entry_id, **phone_device_info(device)
            )
        return self.json(
            {"device_id": device_id, "name": device.name, "entity_id": entity_id}
        )


class TestCallView(HomeAssistantView):
    """The app asks Home Assistant to call it, now or after a wait.

    The wait lets the user lock the phone first, to check it rings the way a
    real call from Home Assistant does. A new request replaces a waiting one.
    """

    url = URL_TEST_CALL
    name = "api:callback:device:test_call"

    @RequestDataValidator(
        vol.Schema(
            {
                vol.Optional("delay", default=0): vol.All(
                    int, vol.Range(min=0, max=MAX_TEST_CALL_DELAY)
                )
            }
        ),
        allow_empty=True,
    )
    async def post(
        self, request: web.Request, data: dict[str, Any], device_id: str
    ) -> web.Response:
        """Schedule the test call."""
        hass = request.app[KEY_HASS]
        if (entry := get_loaded_entry(hass)) is None:
            return _not_ready()
        device = entry.runtime_data.devices.get(device_id)
        if device is None:
            return self.json_message("Unknown device", HTTPStatus.NOT_FOUND)
        if not _may_use(request[KEY_HASS_USER], device):
            return self.json_message("Not your device", HTTPStatus.FORBIDDEN)
        if device_id not in entry.runtime_data.satellites:
            return self.json_message("Phone not ready", HTTPStatus.SERVICE_UNAVAILABLE)

        scheduled = entry.runtime_data.scheduled_test_calls
        if cancel := scheduled.pop(device_id, None):
            cancel()

        async def _ring(_now: Any) -> None:
            scheduled.pop(device_id, None)
            if (satellite := entry.runtime_data.satellites.get(device_id)) is None:
                return
            try:
                await satellite.async_test_call()
            except HomeAssistantError as err:
                _LOGGER.warning("Test call to %s failed: %s", device.name, err)

        delay = data["delay"]
        scheduled[device_id] = async_call_later(hass, delay, _ring)
        ring_at = dt_util.utcnow() + timedelta(seconds=delay)
        return self.json({"ring_at": ring_at.isoformat()}, HTTPStatus.ACCEPTED)


class StartCallView(HomeAssistantView):
    """The app calls Home Assistant: an open conversation with the assistant."""

    url = URL_CALLS
    name = "api:callback:calls"

    @RequestDataValidator(vol.Schema({vol.Required("device_id"): str}))
    async def post(self, request: web.Request, data: dict[str, Any]) -> web.Response:
        """Start the call; the app then connects to the call's WebSocket."""
        hass = request.app[KEY_HASS]
        if (entry := get_loaded_entry(hass)) is None:
            return _not_ready()
        device = entry.runtime_data.devices.get(data["device_id"])
        if device is None:
            return self.json_message("Unknown device", HTTPStatus.NOT_FOUND)
        if not _may_use(request[KEY_HASS_USER], device):
            return self.json_message("Not your device", HTTPStatus.FORBIDDEN)
        satellite = entry.runtime_data.satellites.get(device.device_id)
        if satellite is None:
            return self.json_message("Phone not ready", HTTPStatus.SERVICE_UNAVAILABLE)
        try:
            call = await satellite.async_start_app_call()
        except HomeAssistantError as err:
            return self.json_message(str(err), HTTPStatus.CONFLICT)
        return self.json({"call_id": call.call_id}, HTTPStatus.CREATED)


class DeclineCallView(HomeAssistantView):
    """The user declined (or missed) the call on the phone."""

    url = URL_DECLINE
    name = "api:callback:decline"

    async def post(self, request: web.Request, call_id: str) -> web.Response:
        """End a ringing call."""
        hass = request.app[KEY_HASS]
        if (entry := get_loaded_entry(hass)) is None:
            return _not_ready()
        call = entry.runtime_data.calls.get(call_id)
        if call is None:
            return self.json_message("Unknown call", HTTPStatus.NOT_FOUND)
        device = entry.runtime_data.devices.get(call.device_id)
        if device is None or not _may_use(request[KEY_HASS_USER], device):
            return self.json_message("Not your call", HTTPStatus.FORBIDDEN)
        reason = request.query.get("reason", "declined")
        call.async_end(reason if reason in ("declined", "missed", "busy") else "declined")
        return self.json_message("OK")


class CallWebSocketView(HomeAssistantView):
    """Audio WebSocket for an answered call."""

    url = URL_CALL_WS
    name = "api:callback:call_ws"

    async def get(
        self, request: web.Request, call_id: str
    ) -> web.StreamResponse:
        """Upgrade to WebSocket."""
        hass = request.app[KEY_HASS]
        if (entry := get_loaded_entry(hass)) is None:
            return _not_ready()
        call = entry.runtime_data.calls.get(call_id)
        if call is None or call.ended:
            return self.json_message("Unknown call", HTTPStatus.NOT_FOUND)
        device = entry.runtime_data.devices.get(call.device_id)
        if device is None or not _may_use(request[KEY_HASS_USER], device):
            return self.json_message("Not your call", HTTPStatus.FORBIDDEN)
        return await call.async_handle_websocket(request)
