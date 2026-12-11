"""Runtime data: paired phones and QR pairing codes."""

from __future__ import annotations

import hmac
import secrets
import time
from collections.abc import Iterator, Mapping
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    APP_URL_SCHEME,
    CONF_CALLER_NAME,
    CONF_FCM_SERVICE_ACCOUNT,
    CONF_PRIVATE_KEY,
    DEFAULT_SUBJECTS,
    DOMAIN,
    LEGACY_CALLER_NAME,
    PAIRING_CODE_TTL,
    PAIRING_MAX_FAILURES,
    SIGNAL_DEVICE_UPDATED,
    SIGNAL_PAIRING_UPDATED,
)

if TYPE_CHECKING:
    from .apns import APNsClient
    from .assist_satellite import CallbackSatellite
    from .call import CallSession
    from .fcm import FCMClient
    from .status import RelayMonitor

type CallbackConfigEntry = ConfigEntry[CallbackData]


def is_own_build(entry_data: Mapping[str, Any]) -> bool:
    """Set up for self-built apps: Home Assistant pushes with the user's own keys."""
    return bool(entry_data.get(CONF_PRIVATE_KEY) or entry_data.get(CONF_FCM_SERVICE_ACCOUNT))

STORAGE_VERSION = 1
PAIRING_NOTIFICATION_ID = f"{DOMAIN}_pairing"


@dataclass
class PhoneDevice:
    """A paired phone running the Callback app."""

    device_id: str
    name: str
    user_id: str
    platform: str = "ios"
    manufacturer: str | None = None
    model: str | None = None  # e.g. "iPhone", "iPad", "Mac", "Google Pixel 8"
    model_id: str | None = None  # e.g. "iPhone16,1"
    os_version: str | None = None  # e.g. "iOS 26.1"
    app_version: str | None = None
    voip_token: str | None = None  # raw APNs token (own-build mode)
    fcm_token: str | None = None  # raw FCM token (own-build mode, Android)
    sandbox: bool = False
    refresh_token_id: str | None = None
    push_url: str | None = None  # relay endpoint (App Store mode)
    relay_token: str | None = None
    registered_at: str | None = None  # ISO time of the last registration
    last_call_at: str | None = None  # ISO time the last call ended
    last_call_result: str | None = None  # how it ended, e.g. "done", "declined"
    last_call_details: dict[str, Any] | None = None  # CallSession.stats + phone log

    @property
    def push_method(self) -> str:
        """How this phone is rung: relay, direct, or none."""
        if self.push_url and self.relay_token:
            return "relay"
        if self.voip_token or self.fcm_token:
            return "direct"
        return "none"

    @property
    def relay_base_url(self) -> str | None:
        """The relay's base URL (push_url without /v1/call)."""
        if not self.push_url:
            return None
        return self.push_url.removesuffix("/v1/call").rstrip("/")


class DeviceStore:
    """Persisted list of paired phones."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize."""
        self._hass = hass
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.devices"
        )
        self._devices: dict[str, PhoneDevice] = {}

    async def async_load(self) -> None:
        """Load from disk."""
        data = await self._store.async_load() or {}
        known = set(PhoneDevice.__dataclass_fields__)
        self._devices = {
            d["device_id"]: PhoneDevice(**{k: v for k, v in d.items() if k in known})
            for d in data.get("devices", [])
        }

    def _data(self) -> dict[str, Any]:
        return {"devices": [asdict(d) for d in self._devices.values()]}

    @callback
    def _schedule_save(self) -> None:
        self._store.async_delay_save(self._data, 1)

    async def async_flush(self) -> None:
        """Write pending changes now (before a reload re-reads the file)."""
        await self._store.async_save(self._data())

    def __iter__(self) -> Iterator[PhoneDevice]:
        """Iterate devices."""
        return iter(list(self._devices.values()))

    def get(self, device_id: str) -> PhoneDevice | None:
        """Get a device."""
        return self._devices.get(device_id)

    @callback
    def async_upsert(self, device: PhoneDevice) -> bool:
        """Insert or update a device. Returns True if it is new."""
        previous = self._devices.get(device.device_id)
        if previous is not None:
            # Registration doesn't know about calls; keep their history.
            device.last_call_at = previous.last_call_at
            device.last_call_result = previous.last_call_result
            device.last_call_details = previous.last_call_details
        self._devices[device.device_id] = device
        self._schedule_save()
        if previous is not None:
            async_dispatcher_send(
                self._hass, SIGNAL_DEVICE_UPDATED.format(device.device_id)
            )
        return previous is None

    @callback
    def async_remove(self, device_id: str) -> PhoneDevice | None:
        """Remove a device."""
        device = self._devices.pop(device_id, None)
        self._schedule_save()
        return device

    @callback
    def async_record_call(
        self, device_id: str, result: str, details: dict[str, Any] | None = None
    ) -> None:
        """Remember when and how the last call to a phone ended."""
        if device := self._devices.get(device_id):
            device.last_call_at = dt_util.utcnow().isoformat()
            device.last_call_result = result
            device.last_call_details = details
            self._schedule_save()
            async_dispatcher_send(
                self._hass, SIGNAL_DEVICE_UPDATED.format(device_id)
            )

    @callback
    def async_clear_token(self, device_id: str) -> None:
        """Forget a push token APNs reported as dead."""
        if device := self._devices.get(device_id):
            device.voip_token = None
            device.fcm_token = None
            device.relay_token = None
            self._schedule_save()


@dataclass
class PairingManager:
    """One-time codes shown as a QR code to pair a phone without a password."""

    hass: HomeAssistant
    code: str | None = None
    user_id: str | None = None
    expires_at: float = 0
    base_url: str | None = None
    failures: int = 0
    _expire_unsub: CALLBACK_TYPE | None = field(default=None, repr=False)

    @callback
    def async_new_code(self, user_id: str, base_url: str) -> str:
        """Create a new pairing code, replacing any previous one."""
        self.async_clear(notify=False)
        self.code = secrets.token_urlsafe(24)
        self.user_id = user_id
        self.base_url = base_url
        self.expires_at = time.time() + PAIRING_CODE_TTL
        self.failures = 0
        self._expire_unsub = async_call_later(
            self.hass, PAIRING_CODE_TTL, lambda _now: self.async_clear()
        )
        async_dispatcher_send(self.hass, SIGNAL_PAIRING_UPDATED)
        # Devices without a usable camera (Mac, Vision Pro) open this link
        # instead of scanning the QR code.
        link = self.qr_payload
        persistent_notification.async_create(
            self.hass,
            "Scan the **Pairing QR code** with the Callback app, or on a Mac "
            f"or Apple Vision Pro [open this link]({link}) with the app "
            "installed (or copy it and use *Paste pairing link*):\n\n"
            f"`{link}`\n\nThe code works once and expires in 10 minutes.",
            title="Callback pairing",
            notification_id=PAIRING_NOTIFICATION_ID,
        )
        return self.code

    @property
    def active(self) -> bool:
        """Return True if a code can currently be redeemed."""
        return self.code is not None and time.time() < self.expires_at

    @property
    def qr_payload(self) -> str | None:
        """The text encoded in the QR code."""
        if not self.active or self.base_url is None:
            return None
        query = urlencode({"url": self.base_url, "code": self.code})
        return f"{APP_URL_SCHEME}://pair?{query}"

    @callback
    def async_redeem(self, code: str) -> str | None:
        """Consume a code. Returns the user id it was issued for."""
        if not self.active:
            return None
        assert self.code is not None
        if not hmac.compare_digest(code.encode(), self.code.encode()):
            self.failures += 1
            if self.failures >= PAIRING_MAX_FAILURES:
                self.async_clear()
            return None
        user_id = self.user_id
        self.async_clear()
        return user_id

    @callback
    def async_clear(self, notify: bool = True) -> None:
        """Invalidate the current code."""
        if self._expire_unsub:
            self._expire_unsub()
            self._expire_unsub = None
        self.code = None
        self.user_id = None
        self.base_url = None
        self.expires_at = 0
        persistent_notification.async_dismiss(self.hass, PAIRING_NOTIFICATION_ID)
        if notify:
            async_dispatcher_send(self.hass, SIGNAL_PAIRING_UPDATED)


@dataclass
class CallbackData:
    """Runtime data for the config entry."""

    apns: APNsClient | None  # only when the user configured their own APNs key
    devices: DeviceStore
    pairing: PairingManager
    fcm: FCMClient | None = None  # only with the user's Firebase service account
    relays: RelayMonitor | None = None
    # This Home Assistant's instance id: tells apps with several homes which
    # home a call comes from.
    home_id: str = ""
    calls: dict[str, CallSession] = field(default_factory=dict)
    satellites: dict[str, CallbackSatellite] = field(default_factory=dict)


def home_name(hass: HomeAssistant, options: Mapping[str, Any]) -> str:
    """The name phones show for this home: the Caller name option if set,
    else the home's name (Settings > System > General)."""
    name = str(options.get(CONF_CALLER_NAME) or "").strip()
    if name and name != LEGACY_CALLER_NAME:
        return name
    return hass.config.location_name or LEGACY_CALLER_NAME


def default_subject(trigger: str | None) -> str | None:
    """The subject for a call placed by `trigger` ("callback.ask_question",
    "assist_satellite.announce", "test_call"...), or None."""
    if not trigger:
        return None
    return DEFAULT_SUBJECTS.get(trigger.rsplit(".", 1)[-1])
