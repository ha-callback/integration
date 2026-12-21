"""Constants for Callback."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "callback"

# Config entry data
CONF_TEAM_ID: Final = "team_id"
CONF_KEY_ID: Final = "key_id"
CONF_BUNDLE_ID: Final = "bundle_id"
CONF_PRIVATE_KEY: Final = "private_key"
# Firebase service account JSON, for pushing to own builds of the Android app.
CONF_FCM_SERVICE_ACCOUNT: Final = "fcm_service_account"

# Options
CONF_RING_TIMEOUT: Final = "ring_timeout"
CONF_LINGER: Final = "linger"
CONF_CALLER_NAME: Final = "caller_name"
CONF_BARGE_IN: Final = "barge_in"
CONF_LISTEN_TONE: Final = "listen_tone"
CONF_BARGE_IN_SENSITIVITY: Final = "barge_in_sensitivity"
CONF_GREETING: Final = "greeting"
# The push relay for the App Store app (sent to phones that need it). Not set
# means Callback's own relay, DEFAULT_RELAY_URL.
CONF_RELAY_URL: Final = "relay_url"
DEFAULT_RELAY_URL: Final = "https://callback-relay.clouddotdot.com"

# Linked from the Reconfigure screens.
RELAY_REPO_URL: Final = "https://github.com/ha-callback/relay"
IOS_REPO_URL: Final = "https://github.com/ha-callback/ios"
ANDROID_REPO_URL: Final = "https://github.com/ha-callback/android"

DEFAULT_RING_TIMEOUT: Final = 30
DEFAULT_LINGER: Final = 6
# Pause before hanging up when nothing follows (seconds), e.g. the test call.
HANGUP_DELAY: Final = 0.3
TEST_CALL_MESSAGE: Final = "This is a test call from Home Assistant. Goodbye."
# Longest wait the app may ask for before a test call (seconds).
MAX_TEST_CALL_DELAY: Final = 300
# Empty: the home's name from Settings > System > General (location_name).
DEFAULT_CALLER_NAME: Final = ""
# What versions before 0.17 stored as the default; treated as "not set".
LEGACY_CALLER_NAME: Final = "Home Assistant"
# Shown under the home's name when a call rings, unless an action sets
# `subject`. Keyed by the action (or trigger) that placed the call.
DEFAULT_SUBJECTS: Final[dict[str, str]] = {
    "announce": "Notification",
    "ask_question": "Question",
    "start_conversation": "Conversation with AI",
    "test_call": "Test call",
}
DEFAULT_BARGE_IN: Final = True
DEFAULT_BARGE_IN_SENSITIVITY: Final = 2
# Interruption sensitivity, 1 (hardest to interrupt) to 5 (easiest):
# (VAD speech probability, ms of speech needed, seconds after playback
# starts before interrupting is possible).
BARGE_IN_LEVELS: Final[dict[int, tuple[float, int, float]]] = {
    1: (0.9, 1000, 1.5),
    2: (0.85, 700, 1.0),
    3: (0.75, 500, 0.8),
    4: (0.65, 400, 0.6),
    5: (0.6, 300, 0.4),
}
# When the phone beeps for "your turn": first (first time per call), always, never.
LISTEN_TONE_OPTIONS: Final = ["first", "always", "never"]
DEFAULT_LISTEN_TONE: Final = "first"
# Said at the start of every call (a template; empty = no greeting).
DEFAULT_GREETING: Final = "Hi."

# Extra seconds, on top of the ring timeout, that the phone gets to unlock,
# refresh its token and open the audio WebSocket after the user answers.
CONNECT_GRACE: Final = 20


# Audio exchanged with the phone: 16 kHz, 16-bit, mono PCM (little endian).
AUDIO_RATE: Final = 16000
AUDIO_WIDTH: Final = 2
AUDIO_CHANNELS: Final = 1
AUDIO_CHUNK_BYTES: Final = 3200  # 100 ms

APP_URL_SCHEME: Final = "hacallback"

SIGNAL_DEVICE_ADDED: Final = f"{DOMAIN}_device_added"
# Formatted with the device id: registration details or last call changed.
SIGNAL_DEVICE_UPDATED: Final = f"{DOMAIN}_device_updated_{{}}"

URL_OAUTH_REDIRECT: Final = "/api/callback/oauth/redirect"
# Where URL_OAUTH_REDIRECT sends the browser: the app's sign-in sheet
# (ASWebAuthenticationSession) intercepts this scheme.
APP_OAUTH_CALLBACK: Final = f"{APP_URL_SCHEME}://auth-callback"
URL_DEVICES: Final = "/api/callback/devices"
URL_DEVICE: Final = "/api/callback/devices/{device_id}"
URL_TEST_CALL: Final = "/api/callback/devices/{device_id}/test_call"
URL_CALLS: Final = "/api/callback/calls"
URL_DECLINE: Final = "/api/callback/calls/{call_id}/decline"
URL_CALL_WS: Final = "/api/callback/calls/{call_id}/ws"
