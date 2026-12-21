# How Callback fits together

Callback for Home Assistant is four repositories in the
[`ha-callback`](https://github.com/ha-callback) organisation:

| Repo | What it is |
| --- | --- |
| [`integration`](https://github.com/ha-callback/integration) | The Home Assistant integration (this repo) |
| [`ios`](https://github.com/ha-callback/ios) | The app for iPhone, iPad, Apple Vision Pro and Mac |
| [`android`](https://github.com/ha-callback/android) | The Android app |
| [`relay`](https://github.com/ha-callback/relay) | A stateless push relay, so the push keys never ship in the apps |

## At a glance

<p align="center">
  <img src="overview.svg" alt="Home Assistant rings a phone through the push relay and Apple Push or Firebase; call audio goes directly between the phone and Home Assistant" width="820">
</p>

Home Assistant rings a phone through the relay and Apple's or Google's push
service. Once it rings, the phone talks to Home Assistant directly.

## The pieces in detail

<p align="center">
  <img src="components.svg" alt="Inside Home Assistant, automations and the Assist pipeline work with the Callback integration. It rings phones through the push relay and Apple Push or Firebase; call audio goes directly between each phone and the integration." width="100%">
</p>

Dashed lines ring the phone. The thick blue lines are the call itself: speech
and microphone audio go straight between the phone and Home Assistant, never
through the relay.

- **Ringing** goes through the relay. It only ever sends one message: "ring for
  this call, from this caller". A relay token is the phone's push token
  encrypted with the relay's secret, so the relay needs no database.
- **Audio** never goes through the relay. The phone connects straight to Home
  Assistant over a WebSocket as soon as it rings.
- **Fully local**: with your own APNs key or Firebase service account (only for
  apps you build yourself), the integration pushes directly and no relay is
  involved.

## Adding a phone

```mermaid
sequenceDiagram
    autonumber
    participant App as App
    participant HA as Home Assistant
    participant Relay as Push relay

    App->>HA: Open Home Assistant's login page (OAuth with PKCE)
    HA-->>App: Back to hacallback://auth-callback with a code
    App->>HA: Swap the code for tokens (/auth/token)
    App->>HA: GET /api/callback/devices
    HA-->>App: relay_url (when phones should use a relay)
    App->>Relay: POST /v1/register with the push token
    Relay-->>App: relay_token (the push token, encrypted)
    App->>HA: POST /api/callback/devices (relay_token, or push token if no relay)
    HA-->>App: The phone's satellite entity_id
```

## A call

```mermaid
sequenceDiagram
    autonumber
    participant Auto as Automation
    participant HA as Callback integration
    participant Relay as Push relay
    participant Push as APNs / FCM
    participant Phone as Phone

    Auto->>HA: callback.ask_question
    HA->>Relay: POST /v1/call (relay_token, call_id, caller, subject)
    Relay->>Push: Ring
    Push->>Phone: Push message
    Note over Phone: Rings like a phone call
    Phone->>HA: Open /api/callback/calls/{call_id}/ws
    Phone->>HA: ringing
    Note over Phone: You answer
    Phone->>HA: ready
    loop Each turn
        HA->>Phone: audio_start, speech (16 kHz PCM), audio_end
        Phone->>HA: played
        HA->>Phone: listen
        Phone->>HA: Microphone audio
        Note over HA: Speech-to-text, then match the answer<br/>or ask the conversation agent
        HA->>Phone: transcript
    end
    HA->>Phone: hangup
    HA-->>Auto: The answer (response variable)
```

When several phones ring, the first to answer gets the call and the others are
sent `cancel` ("answered elsewhere"). With "Let me interrupt" on, the phone
streams its microphone for the whole call, and Home Assistant sends
`stop_playback` when you talk over it.

The messages are specified in [`spec/openapi.yaml`](../spec/openapi.yaml) (HTTP)
and [`spec/asyncapi.yaml`](../spec/asyncapi.yaml) (the call WebSocket). The
relay's API is in the relay repo's `openapi.yaml`.

## How each piece is built and shipped

<p align="center">
  <img src="shipping.svg" alt="The integration ships through GitHub releases to the Home Assistant Marketplace; iOS through Xcode Cloud to TestFlight and the App Store; Android through GitHub Actions to Google Play; the relay through GitHub Actions to Fly.io and a container image." width="720">
</p>

Every repo runs its tests in GitHub Actions on each push to `main`.
