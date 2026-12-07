"""Minimal APNs client for sending VoIP (PushKit) pushes.

Uses token based authentication (.p8 key from the Apple developer portal).
APNs only speaks HTTP/2, hence httpx2 (Home Assistant's HTTP client since
2026.12) with the h2 package.
"""

from __future__ import annotations

from functools import partial
import json
import logging
import time
from typing import Any

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import load_pem_private_key
import httpx2
import jwt

from homeassistant.core import HomeAssistant
from homeassistant.util.ssl import get_default_context

_LOGGER = logging.getLogger(__name__)

HOST_PRODUCTION = "https://api.push.apple.com"
HOST_SANDBOX = "https://api.sandbox.push.apple.com"

# Apple accepts provider tokens for up to 60 minutes; refresh well before.
TOKEN_LIFETIME = 50 * 60

# Responses that mean the device token will never work again.
DEAD_TOKEN_REASONS = {"BadDeviceToken", "Unregistered", "DeviceTokenNotForTopic"}


def mac_alert_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Native macOS has no CallKit/VoIP pushes: ring with a time-sensitive alert.

    The app shows Answer / Decline buttons for the HA_CALLBACK category.
    """
    return {
        "aps": {
            "alert": {"title": payload.get("caller", "Home Assistant"), "body": "Incoming call"},
            "sound": "default",
            "interruption-level": "time-sensitive",
            "category": "HA_CALLBACK",
        },
        **payload,
    }


class APNsError(Exception):
    """APNs rejected a push."""

    def __init__(self, status: int, reason: str) -> None:
        """Initialize."""
        super().__init__(f"APNs error {status}: {reason}")
        self.status = status
        self.reason = reason

    @property
    def token_is_dead(self) -> bool:
        """Return True if the device token should be discarded."""
        return self.status == 410 or self.reason in DEAD_TOKEN_REASONS


def validate_private_key(pem: str) -> None:
    """Raise ValueError if pem is not an EC P-256 private key."""
    key = load_pem_private_key(pem.strip().encode(), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
        raise ValueError("APNs keys are EC P-256 (.p8) keys")


class APNsClient:
    """Send VoIP pushes to iOS devices."""

    def __init__(
        self,
        hass: HomeAssistant,
        team_id: str,
        key_id: str,
        private_key: str,
        bundle_id: str,
    ) -> None:
        """Initialize."""
        self._hass = hass
        self._team_id = team_id
        self._key_id = key_id
        self._private_key = private_key.strip()
        self._bundle_id = bundle_id
        self._client: httpx2.AsyncClient | None = None
        self._jwt: str | None = None
        self._jwt_issued = 0.0

    async def _get_client(self) -> httpx2.AsyncClient:
        if self._client is None:
            # Building the client loads certificates: keep it off the event loop.
            self._client = await self._hass.async_add_executor_job(
                partial(
                    httpx2.AsyncClient,
                    http2=True,
                    verify=get_default_context(),
                    timeout=httpx2.Timeout(10.0),
                )
            )
        return self._client

    def _provider_token(self) -> str:
        now = time.time()
        if self._jwt is None or now - self._jwt_issued > TOKEN_LIFETIME:
            self._jwt = jwt.encode(
                {"iss": self._team_id, "iat": int(now)},
                self._private_key,
                algorithm="ES256",
                headers={"kid": self._key_id},
            )
            self._jwt_issued = now
        return self._jwt

    async def async_send_voip(
        self,
        device_token: str,
        payload: dict[str, Any],
        *,
        sandbox: bool,
        mac_alert: bool = False,
    ) -> None:
        """Send a VoIP push (or, for macOS, an alert). Raises APNsError."""
        client = await self._get_client()
        host = HOST_SANDBOX if sandbox else HOST_PRODUCTION
        if mac_alert:
            payload = mac_alert_payload(payload)
        headers = {
            "authorization": f"bearer {self._provider_token()}",
            "apns-topic": self._bundle_id if mac_alert else f"{self._bundle_id}.voip",
            "apns-push-type": "alert" if mac_alert else "voip",
            "apns-priority": "10",
            # A call that can't be delivered right now is useless later.
            "apns-expiration": "0",
        }
        try:
            resp = await client.post(
                f"{host}/3/device/{device_token}",
                headers=headers,
                content=json.dumps(payload).encode(),
            )
        except httpx2.HTTPError as err:
            raise APNsError(0, f"Connection failed: {err}") from err

        if resp.status_code == 200:
            _LOGGER.debug("VoIP push accepted (apns-id %s)", resp.headers.get("apns-id"))
            return

        try:
            reason = resp.json().get("reason", "Unknown")
        except ValueError:
            reason = resp.text or "Unknown"
        if reason in ("ExpiredProviderToken", "InvalidProviderToken"):
            self._jwt = None
        raise APNsError(resp.status_code, reason)

    async def async_close(self) -> None:
        """Close the HTTP client."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None
