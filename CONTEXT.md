# CONTEXT: integration

Handoff notes for picking this project up in a new session. Read this first,
then `README.md` (for people using the store apps and the hosted relay) and
`DEVELOPER.md` (own relay, fully local, how it works, the spec, tests,
releases). Keep that split when editing them. The other repos have their own
`CONTEXT.md`.

## The project

**Callback for Home Assistant**: Home Assistant phones you. It rings the phone
like a real call (CallKit on Apple, Telecom on Android), speaks with Home
Assistant's text-to-speech, listens with its speech-to-text, and acts on the
answer. It can call one phone, several, or all paired phones.

Four repos in the GitHub org `ha-callback`, all MIT:

| Repo | What | Stack |
| --- | --- | --- |
| `integration` | Home Assistant custom integration, domain `callback` | Python 3.14, Home Assistant 2026.12+ |
| `ios` | One universal app: iPhone, iPad, Apple Vision Pro, plus a native macOS app (not Catalyst) | Swift / SwiftUI, XcodeGen |
| `android` | Android app | Kotlin / Jetpack Compose |
| `relay` | Stateless push relay, so the publisher's APNs/Firebase keys never ship in the apps | Python 3.13, aiohttp, Docker |

The apps are distributed through the App Store and Google Play; the integration
through Home Assistant's Marketplace (core 2026.12, the successor to HACS, which
still reads `hacs.json` and the `hacs/default` catalog).

Brand: "Callback for Home Assistant". URL scheme: `hacallback://`. Bundle and
application id are still the placeholder `com.example.hacallback`.

### How a call works

1. An automation runs `callback.announce`, `callback.ask_question` or
   `callback.start_conversation` (shown in the UI as "Call and ask a question
   (AI)"), or the standard `assist_satellite.*` actions on a phone's satellite
   entity.
2. The integration asks the relay to ring the phone: APNs VoIP push (iOS,
   iPadOS, visionOS), APNs time-sensitive alert (macOS), or FCM high-priority
   data message (Android). Relay tokens are the push token AES-GCM-encrypted
   with the relay's secret, so the relay has no database.
3. The phone rings, and connects a WebSocket to
   `/api/callback/calls/{call_id}/ws` on Home Assistant as soon as it rings
   (so other phones can be told "answered elsewhere").
4. On that socket, server to app: `audio_start`, binary 16 kHz 16-bit mono
   PCM (streamed as it's synthesized), `audio_end`, `tone`, `play_url`,
   `listen{tone}`, `stop_listening`, `stream_mic{enabled}`, `stop_playback`,
   `transcript`, `hangup`, `cancel`. App to server: `ringing`, `ready`,
   `played`, `decline{reason}`, `hangup`, `log{message}`, binary microphone
   audio.
5. Barge-in: with `stream_mic` the app streams its mic for the whole call
   (with echo cancellation). Home Assistant runs its micro VAD while audio
   plays. When the caller talks over it, it sends `stop_playback` and starts
   the caller's turn with a 0.6 s pre-roll, then `listen` with `tone: false`.
   Sensitivity is an integration option (1–5, default 2).
6. Audio never goes through the relay.

Diagrams of the whole system (components, adding a phone, a call, how each
repo ships) are in `docs/architecture.md`. The flowcharts are hand-drawn SVGs
(`docs/overview.svg`, also at the top of the README, `docs/components.svg`,
`docs/shipping.svg`); the two sequence diagrams are Mermaid. Keep them in step.

The protocol is specified in the integration repo: `spec/openapi.yaml` (HTTP)
and `spec/asyncapi.yaml` (WebSocket). `tests/test_spec_contract.py` checks the
code against them. Keep the spec, the integration and both apps in step.

Sign-in: **OAuth** with Home Assistant's own login page (IndieAuth
`client_id` = the Home Assistant origin + `/`, `redirect_uri` =
`<origin>/api/callback/oauth/redirect`, which forwards to
`hacallback://auth-callback`, PKCE S256). QR pairing was removed in 0.18
(its button and image entities are deleted from old installs at setup).

### Working conventions

- Commit and push straight to `main` (no PRs so far). CI runs on every push;
  check it went green.
- Coverage: CI runs pytest with pytest-cov, writes the line coverage to the
  run summary and, on main, force-pushes `coverage.json` (a shields.io endpoint
  file) to the `badges` branch for the README badge. No outside service.
  Locally: `pytest --cov=custom_components/callback --cov-report=term`.
- Don't add model names to commits or code. Commits end with a
  `Co-Authored-By:` trailer.
- Bump the integration's `manifest.json` version for user-visible changes,
  then publish a matching GitHub release (`gh release create vX.Y.Z --title
  X.Y.Z --generate-notes`). Cloud Claude sessions can't create releases
  (GitHub refuses), so there ask the user to publish it. Don't skip it:
  without a release, users never see the new version. The Marketplace offers releases; with none it
  falls back to the latest commit. First release: v0.14.1 (2026-12-11).
- Home Assistant APIs move fast. Check against the installed 2026.12 source,
  not memory (e.g. `async_accept_pipeline_from_satellite(..., context=...)`,
  `helpers.target`, object selector `fields`).

## This repo

The Home Assistant integration, domain `callback`, version **1.1.0**.
Needs Home Assistant 2026.12.0+ (`hacs.json`).

```
custom_components/callback/
  __init__.py        setup; registers the actions in async_setup
  config_flow.py     setup (asks nothing: always the App Store / Play Store app
                     through the relay), reconfigure (a menu: Callback's
                     relay, the default, which clears keys and relay_url;
                     own relay; or fully local: own keys, an APNs key and/or
                     Firebase service account in two form sections, where
                     empty secrets keep the saved ones; the own relay
                     clears the keys, keeps phones and saves
                     relay_url in the options), options
                     (incl. the push relay address, App Store mode only)
  assist_satellite.py  CallbackSatellite: one assist_satellite entity per phone;
                     announce / ask_question / start_conversation, greeting,
                     streaming replies, barge-in turns, hold_call/release_call
  call.py            CallSession: the per-call WebSocket, playback ids, mic
                     queue, barge-in detection (pre-roll, hold-off)
  audio.py           TTS WAV streaming to PCM, SpeechDetector (micro VAD)
  services.py        callback.announce / ask_question / start_conversation,
                     ring-first vs everyone, the ask_question dialogue
  http.py            OAuth redirect, device registration, call API, WS;
                     GET devices sends `relay_url` only when phones need a relay
                     (no own keys and a relay set), else phones send voip_token
                     (Apple) or fcm_token (Android);
                     GET/POST devices also return the phone's satellite `entity_id`
                     (a new phone's POST waits up to 2 s for it);
                     POST devices/{id}/test_call (1.1+, `delay` 0–300 s,
                     answers 202 with `ring_at`): the app's "Ring me in 30
                     seconds"; async_call_later, one waiting per phone in
                     runtime_data.scheduled_test_calls (a new request
                     replaces it, unload cancels it)
  push.py, apns.py,  ringing through the relay, or directly: APNs for Apple,
  fcm.py             FCM HTTP v1 for Android (service account → OAuth token)
  (call_info)        after `ready`, call.py sends `call_info` (trigger: the
                     action that placed the call via the CALL_TRIGGER contextvar,
                     plus the assistant pipeline's name/agent/STT/TTS/language)
  data.py, status.py, sensor.py, binary_sensor.py, button.py (Test call, via
  CallbackSatellite.async_test_call, shared with the test_call endpoint), select.py,
  image.py, diagnostics.py, entity.py
  services.yaml, strings.json, translations/en.json
spec/openapi.yaml, spec/asyncapi.yaml   the app protocol (source of truth)
examples/*.yaml                         example automations
tests/                                  pytest, 100 tests
```

## Options (Settings → Devices & services → Callback → Configure)

Caller name, **Greeting** (default "Hi.", template, empty = none), ring
timeout, linger, **Let me interrupt** (barge-in, on), **Interruption
sensitivity** (slider 1–5, default 2; levels in `const.BARGE_IN_LEVELS`:
VAD threshold, ms of speech needed, hold-off after playback starts),
**"Your turn" tone** (first / always / never).

## The actions

All three take any target, `people` (person entities: the phones signed in
as their users) and `subject` (shown under the home's name while ringing).

- `callback.announce`: call, say a message, hang up.
- `callback.ask_question` ("Call and ask a question"): a structured dialogue,
  built fully in the UI. `answers` is an object selector list. Each answer has
  `sentences`, `response` (said first), `action` (the standard action editor,
  any sequence), `response_after` (said after the actions), and an optional
  `id` (defaults to the first sentence without optional words). If an answer
  isn't understood: "Sorry, I didn't get that." + the question, then "I still
  didn't get that. You can say 'yes' or 'no'.", then give up. Options
  (confirm, retry, mode, preannounce) sit in a collapsed section. `entities`
  and `fallback_to_assistant` are still accepted in YAML, but are hidden from
  the UI.
- `callback.start_conversation` ("Call and ask a question (AI)"): the phone's
  AI conversation agent handles the reply. `entities` (names and state go into
  the prompt), `extra_system_prompt` (shown as "Instructions"). It refuses the
  built-in Assist agent.
- All of them take any target, or none (= every phone). `mode: first` rings
  all phones and the first to answer wins; `mode: everyone` calls each phone.
- All three return a response optionally (`SupportsResponse.OPTIONAL`), so
  `response_variable` can be left out (ask_question needed it until 0.14.1).
- The target picker (frontend) always has entity, device, area and label
  sections, but lists only the ones holding a Callback satellite: an area or
  label shows up once a phone's device is in it. services.yaml also filters
  devices by `integration: callback`.

## Develop and test

```bash
python3.14 -m venv .venv && . .venv/bin/activate
```

```bash
pip install -r requirements_test.txt
```

```bash
pytest
```

The tests use the official `pytest-homeassistant==2026.12.0`. The old
`pytest-homeassistant-custom-component` doesn't work with 2026.12. CI
(`.github/workflows/validate.yml`) runs hassfest, the HACS/Marketplace action
and pytest. Lint with `ruff check custom_components tests --select
E,F,W,B,UP,SIM --ignore E501`.

hassfest rules that have bitten us (pytest doesn't catch them; CI does):

- No `device:` filter on an action's `target` in `services.yaml`. The
  `entity:` filter (`integration: callback`, `domain: assist_satellite`)
  already makes the picker offer only devices, areas and labels that hold a
  phone.
- No URLs in `strings.json` / `translations/en.json`, not even as examples:
  pass them as `description_placeholders` (`{example_url}`, `{relay_repo}`).

Tests simulate the phone over the real WebSocket (`tests/test_call_flow.py`:
`_pair_and_register`, `_phone`, `FakeStream`, `fake_resolve`), and patch
`async_pipeline_from_audio_stream` to script what speech-to-text "hears".
`SpeechDetector.is_speech` is patched in barge-in tests (any non-zero audio
counts as speech).

To check the UI, run Home Assistant 2026.12 with this folder symlinked into
`config/custom_components` and `callback:` in `configuration.yaml`. The
actions register in `async_setup`, so they appear even without a config
entry. Then open a script in the editor. The "No target set" badge on our
actions is the frontend's and can't be turned off: no target means all phones.

## History, briefly

- 0.7: ask_question became a dialogue (confirm, act, retry with hints).
- 0.8: streaming TTS and replies, barge-in, listen-tone option.
- 0.9: greeting at the start of every call.
- 0.10: interruption sensitivity slider, less sensitive by default.
- 0.11: ask_question built in the UI; AI version renamed; `response_after`.
- 0.14: own-build mode sends FCM itself (Firebase service account).
- 0.14.1: ask_question no longer needs `response_variable`. Reconfigure can
  switch from own keys to a push relay. Until a phone re-registers with the
  relay, ringing it says to open the app (push.py).
- 0.15.0: setup no longer asks which app; it's always the App Store / Play
  Store app. Developers with their own build switch to their own APNs key or
  Firebase service account under Reconfigure. (Home Assistant deprecated
  Advanced mode for flows, `show_advanced_options` always returns True, so
  it can't hide the choice.)
- 0.16.0: with no relay_url set, phones get DEFAULT_RELAY_URL
  (callback-relay.clouddotdot.com, const.py). Reconfigure offers Callback's
  relay, your own relay, or fully local; the last two link to the app and
  relay repos (description placeholders, since hassfest rejects URLs in
  strings).
- 0.16.1: the first Reconfigure option is shorter, with a second line
  (menu_option_descriptions), so it isn't cut off.
- 0.16.2: hassfest fixes (no device filter on targets; no URL in strings).
- 0.17.0: calls show the home's name (Caller name option, renamed Home name,
  now defaults to Settings > System > General's name; the old default "Home
  Assistant" counts as unset) and a `subject` (action field, defaults
  Notification / Question / Conversation with AI / Test call), in the push
  and in `call_info` (`home`, `home_id`, `subject`). Pushes carry `home_id`
  (instance id) so multi-home apps know which home calls; `GET devices`
  returns `home_id`, `home_name`, `user_name`. `PATCH
  /api/callback/devices/{id}` renames the phone or changes its satellite's
  entity id. Actions take `people` (person entities -> their users' phones).
- 0.18.0: QR pairing removed (button, QR image, `POST /api/callback/pair`,
  PairingManager, segno). Apps sign in with Home Assistant's login page only.
  Old installs lose the button and image entities at setup.
- 1.0.0: Callback's push relay moved to Fly.io behind Cloudflare; the
  default is now `https://callback-relay.clouddotdot.com`
  (test-relay.clouddotdot.com, the old one, was removed the same day;
  phones still on it ring again once their app is opened). Ruff clean.
- 1.1.0: `POST /api/callback/devices/{id}/test_call`: the apps' "Ring me in
  30 seconds" button on a home's page asks Home Assistant to place the
  Test call after a wait, so the phone can be locked first. Apps show
  "update the Callback integration (1.1.0 or newer)" on a 404/405.

Earlier fixes worth knowing: TTS is synthesized before ringing (so a TTS
failure doesn't give a silent call). `context=` must be passed explicitly to
`async_accept_pipeline_from_satellite` in 2026.12.

## Open items

- Nothing tested on a real device since 0.8: streaming, barge-in, sensitivity
  levels, the greeting, `response_after`. Ask the user how calls behave.
- Brand icon: `custom_components/callback/brand/icon.png` (256 px) and
  `icon@2x.png` (512 px), shown by Home Assistant 2026.3+ without a
  `home-assistant/brands` entry. Source: `ios/design/ha-brand-icon.svg`.
  Not yet checked in a running Home Assistant.
- Marketplace submission: set the GitHub description and topics, add a
  `home-assistant/brands` entry, then remove the `ignore:` line in
  `validate.yml`.
- The Android app doesn't yet support `stream_mic`, `stop_playback`, the
  `listen.tone` flag or streamed playback (see the android repo's
  CONTEXT.md). The integration copes: barge-in simply never triggers.
