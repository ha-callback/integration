"""Minimal Firebase Cloud Messaging (HTTP v1) client for Android phones.

Own builds of the app: Home Assistant sends the high-priority data message
that makes an Android phone ring, signed with the user's Firebase service
account, the way it signs APNs pushes with their .p8 key.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import aiohttp
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .apns import APNsError

_LOGGER = logging.getLogger(__name__)

SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
SEND_URL = "https://fcm.googleapis.com/v1/projects/{project_id}/messages:send"
# Refresh the OAuth access token this long before it expires.
TOKEN_MARGIN = 300


def parse_service_account(text: str) -> dict[str, Any]:
    """The service account JSON as a dict. Raises ValueError if it isn't one."""
    try:
        account = json.loads(text)
    except (TypeError, json.JSONDecodeError) as err:
        raise ValueError("not JSON") from err
    if not isinstance(account, dict) or account.get("type") != "service_account":
        raise ValueError("not a service account")
    for key in ("project_id", "client_email", "private_key"):
        if not isinstance(account.get(key), str) or not account[key]:
            raise ValueError(f"missing {key}")
    key = load_pem_private_key(account["private_key"].encode(), password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        # ValueError like every other bad input here: callers catch only that.
        raise ValueError("not an RSA key")  # noqa: TRY004
    return account


class FCMClient:
    """Send data messages to Android phones."""

    def __init__(self, hass: HomeAssistant, service_account: dict[str, Any]) -> None:
        """Initialize."""
        self._hass = hass
        self._account = service_account
        self._token: str | None = None
        self._token_expiry = 0.0

    @property
    def project_id(self) -> str:
        """The Firebase project phones must belong to."""
        return self._account["project_id"]

    async def _access_token(self, session: aiohttp.ClientSession) -> str:
        if self._token and time.time() < self._token_expiry - TOKEN_MARGIN:
            return self._token
        now = int(time.time())
        token_uri = self._account.get("token_uri") or DEFAULT_TOKEN_URI
        assertion = jwt.encode(
            {
                "iss": self._account["client_email"],
                "scope": SCOPE,
                "aud": token_uri,
                "iat": now,
                "exp": now + 3600,
            },
            self._account["private_key"],
            algorithm="RS256",
        )
        async with session.post(
            token_uri,
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            },
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            body = await resp.json(content_type=None)
            if resp.status != 200 or "access_token" not in (body or {}):
                reason = (body or {}).get("error_description") or (body or {}).get("error")
                raise APNsError(resp.status, f"Firebase sign-in failed: {reason or resp.status}")
        self._token = body["access_token"]
        self._token_expiry = now + int(body.get("expires_in", 3600))
        return self._token

    async def async_send(self, device_token: str, payload: dict[str, Any]) -> None:
        """Send the call as a data message. Raises APNsError (410 = dead token)."""
        session = async_get_clientsession(self._hass)
        message = {
            "message": {
                "token": device_token,
                # Data only, so the app's service always handles it, even in
                # the background. FCM wants string values.
                "data": {k: str(v) for k, v in payload.items()},
                # A call that can't be delivered right now is useless later.
                "android": {"priority": "HIGH", "ttl": "0s"},
            }
        }
        try:
            token = await self._access_token(session)
            async with session.post(
                SEND_URL.format(project_id=self.project_id),
                json=message,
                headers={"authorization": f"Bearer {token}"},
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status == 200:
                    return
                try:
                    error = (await resp.json(content_type=None) or {}).get("error", {})
                except ValueError:
                    error = {}
        except (aiohttp.ClientError, TimeoutError) as err:
            raise APNsError(0, f"Firebase unreachable: {err}") from err

        codes = [
            d.get("errorCode")
            for d in error.get("details", [])
            if isinstance(d, dict) and d.get("errorCode")
        ]
        reason = codes[0] if codes else error.get("status") or "Unknown"
        if resp.status == 401:
            self._token = None
        if reason == "UNREGISTERED" or resp.status == 404:
            raise APNsError(410, "Unregistered")
        if reason == "SENDER_ID_MISMATCH":
            raise APNsError(
                resp.status,
                "this phone's app belongs to a different Firebase project than the "
                "service account",
            )
        _LOGGER.debug("FCM rejected the push: %s %s", resp.status, error)
        raise APNsError(resp.status, reason)
