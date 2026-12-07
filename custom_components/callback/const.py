"""Constants for Callback."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "callback"

# Config entry data
CONF_TEAM_ID: Final = "team_id"
CONF_KEY_ID: Final = "key_id"
CONF_BUNDLE_ID: Final = "bundle_id"
CONF_PRIVATE_KEY: Final = "private_key"

# Options
CONF_RING_TIMEOUT: Final = "ring_timeout"
CONF_LINGER: Final = "linger"
CONF_CALLER_NAME: Final = "caller_name"

DEFAULT_RING_TIMEOUT: Final = 30
DEFAULT_LINGER: Final = 6
DEFAULT_CALLER_NAME: Final = "Home Assistant"

# Extra seconds, on top of the ring timeout, that the phone gets to unlock,
# refresh its token and open the audio WebSocket after the user answers.
CONNECT_GRACE: Final = 20

PAIRING_CODE_TTL: Final = 600  # seconds
PAIRING_MAX_FAILURES: Final = 5

# Audio exchanged with the phone: 16 kHz, 16-bit, mono PCM (little endian).
AUDIO_RATE: Final = 16000
AUDIO_WIDTH: Final = 2
AUDIO_CHANNELS: Final = 1
AUDIO_CHUNK_BYTES: Final = 3200  # 100 ms

APP_URL_SCHEME: Final = "hacallback"

SIGNAL_DEVICE_ADDED: Final = f"{DOMAIN}_device_added"
# Formatted with the device id: registration details or last call changed.
SIGNAL_DEVICE_UPDATED: Final = f"{DOMAIN}_device_updated_{{}}"
SIGNAL_PAIRING_UPDATED: Final = f"{DOMAIN}_pairing_updated"

URL_PAIR: Final = "/api/callback/pair"
URL_OAUTH_REDIRECT: Final = "/api/callback/oauth/redirect"
# Where URL_OAUTH_REDIRECT sends the browser: the app's sign-in sheet
# (ASWebAuthenticationSession) intercepts this scheme.
APP_OAUTH_CALLBACK: Final = f"{APP_URL_SCHEME}://auth-callback"
URL_DEVICES: Final = "/api/callback/devices"
URL_DEVICE: Final = "/api/callback/devices/{device_id}"
URL_CALLS: Final = "/api/callback/calls"
URL_DECLINE: Final = "/api/callback/calls/{call_id}/decline"
URL_CALL_WS: Final = "/api/callback/calls/{call_id}/ws"
