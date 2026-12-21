# Developing Callback

This page is for people who want to run their own push relay, build the apps
themselves, or work on the integration. To just use Callback with the app from
the App Store or Google Play, the [README](README.md) has everything.

## The repositories

| Repository | What it is |
| --- | --- |
| **ha-callback/integration** (this one) | Custom integration + OpenAPI/AsyncAPI specs |
| [ha-callback/ios](https://github.com/ha-callback/ios) | App for iPhone, iPad, Mac and Apple Vision Pro (SwiftUI) |
| [ha-callback/android](https://github.com/ha-callback/android) | App for Android (Kotlin, Jetpack Compose) |
| [ha-callback/relay](https://github.com/ha-callback/relay) | Push relay run by the app publisher; holds the Apple and Firebase keys |

This repository holds the Home Assistant integration and the **protocol
specification** the apps implement.

## How it fits together

<p align="center">
  <img src="docs/overview.svg" alt="Home Assistant rings a phone through the push relay and Apple Push or Firebase; call audio goes directly between the phone and Home Assistant" width="820">
</p>

More diagrams (the pieces in detail, adding a phone, a call, how each
repository ships) are in [docs/architecture.md](docs/architecture.md).

## How phones are rung

Phones are rung through Callback's push relay (`https://callback-relay.clouddotdot.com`).
To change that, open ⋯ → **Reconfigure** and choose:

- **Callback's push relay**: the default, for the app from the App Store or
  Google Play. Nothing to enter.
- **Your own push relay**: your own build of the app
  ([iOS](https://github.com/ha-callback/ios),
  [Android](https://github.com/ha-callback/android)) and a relay you
  [run yourself](https://github.com/ha-callback/relay#deploy) on your own
  domain. Enter the relay's address.
- **Your own build of the app without a relay**: rung directly.
  Enter your APNs key (for your bundle ID) and/or your Firebase service
  account.

Switching removes any saved keys and keeps your phones paired; open the
Callback app on each phone afterwards so it registers with the new relay.

## How it works

- **Ringing**: the integration asks the phone's push relay to ring it. The relay
  sends an APNs VoIP push (iPhone, iPad, Vision Pro: CallKit), an FCM
  high-priority message (Android: Telecom + full-screen call notification),
  or a time-sensitive notification with Answer / Decline buttons (Mac, which has
  no CallKit). Self-built Apple apps can be pushed directly with your own APNs key.
- **Audio**: as soon as the phone rings it connects a WebSocket to Home
  Assistant, so Home Assistant can stop the ringing if someone else answers. After
  you answer, Home Assistant streams TTS audio, the phone beeps when it's your
  turn and streams the microphone (with echo cancellation). The Assist
  pipeline's voice activity detection decides when you've finished speaking.
- **Sign-in**: the apps open Home Assistant's own login page (OAuth with
  PKCE, `/auth/authorize` → `/auth/token`) with the server's URL as client id,
  so no extra hosting is needed. QR pairing was removed in 0.18.

## Protocol specification

The contract between this integration and the apps:

- [`spec/openapi.yaml`](spec/openapi.yaml): HTTP API (device
  registration, declining, the call WebSocket's URL). OpenAPI 3.1.
- [`spec/asyncapi.yaml`](spec/asyncapi.yaml): messages on the call WebSocket,
  plus the call lifecycle. AsyncAPI 3.0.
- The relay's API is specified in the relay repository.

`tests/test_spec_contract.py` fails if the integration's endpoints, registration
fields or WebSocket messages drift from the specs. Version the specs with the
integration's releases, and have the apps say which spec version they implement.

## Running the tests

Python 3.14 is required, as for Home Assistant 2026.12.

```bash
pip install -r requirements_test.txt
```

```bash
pytest
```

The tests sign a phone in, register phones, ring one / several / all
of them against simulated apps over the real WebSocket, and check the
contract with the specs. APNs, the relay and the speech engines are stubbed.

To see the test coverage locally:

```bash
pytest --cov=custom_components/callback --cov-report=term
```

CI runs the tests, [hassfest](https://developers.home-assistant.io/blog/2020/04/16/hassfest/)
and the Marketplace (HACS) checks on every push, and publishes the coverage
badge from `main`.

To try a change in Home Assistant, copy `custom_components/callback` into your
Home Assistant's `config/custom_components/` and restart it.

## Releases

Marketplace takes the integration's version from this repository's
GitHub releases; without a release it installs the latest commit on `main`.
Tag releases `vX.Y.Z` to match `manifest.json`. `hacs.json` keeps its name:
Marketplace reads it (minimum Home Assistant version, display name).

Publish a release with `gh release create vX.Y.Z --title X.Y.Z --generate-notes`
after bumping `manifest.json`.

## Licence

[MIT](LICENSE)
