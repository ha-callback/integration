# Assist Call

Home Assistant calls your iPhone, rings it as a real call with CallKit, speaks
to you with Home Assistant's own text-to-speech, and listens to your answer
with its own speech-to-text.

```
automation ──► assist_satellite.ask_question ──► Assist Call integration
                                                     │ relay token + call id
                                                     ▼
                                     your push relay (holds the APNs key)
                                                     │ VoIP push via APNs
                                                     ▼
                                     iPhone rings (CallKit), you answer
                                                     │ WebSocket: /api/assist_call/calls/<id>/ws
                         TTS audio (16 kHz PCM) ◄────┤────► mic audio (16 kHz PCM)
                                                     ▼
                     Assist pipeline (STT → answer matching / conversation agent → TTS)
```

It has three parts:

| Part | Who runs it | What it does |
| --- | --- | --- |
| `ios/` | Your users, from the App Store | SwiftUI app with PushKit + CallKit. Signs in with a Home Assistant username and password, or by scanning a QR code shown in Home Assistant. |
| `custom_components/assist_call` | Your users, in their Home Assistant (via HACS) | Custom integration. Each paired phone becomes an **Assist satellite** entity, so the built-in actions `assist_satellite.announce`, `ask_question` and `start_conversation` call the phone. |
| `relay/` | You (the publisher) | Small stateless push relay that holds your APNs key, so it never ships with the app or the integration. |

It is an integration, not an add-on, so it also works on Home Assistant
Container and Core installs.

## Why there is a relay

Apple only accepts a VoIP push for your app if it is signed with your
developer account's APNs key. That key can push to every app on your account,
so it must not go to users. Instead:

1. On launch the app sends its VoIP token to your relay (`POST /v1/register`).
   It gets back a **relay token**: the VoIP token encrypted with a secret only
   the relay knows.
2. The app registers with the user's Home Assistant with the relay URL and
   relay token, never the raw VoIP token.
3. To ring the phone, Home Assistant posts `{relay_token, call_id, caller,
   ring_timeout}` to the relay (`POST /v1/call`). The relay decrypts the token
   and sends the VoIP push to Apple.

The relay only ever sends that fixed call payload, never accepts a raw device
token, and rings each phone at most 10 times per 10 minutes. A leaked relay
token can ring only that one phone. It stores nothing, and never sees the call
audio, which goes directly between the phone and Home Assistant.

People who build the app themselves can skip the relay. Leave
`AssistCallRelayURL` empty and choose **"My own build of the app"** when
adding the integration. Home Assistant then signs pushes with their own key.

## Publishing (you, once)

### 1. Apple developer portal

1. **Identifiers**: register an App ID, e.g. `com.yourname.assistcall`, with
   **Push Notifications**.
2. **Keys**: create a key with **Apple Push Notifications service (APNs)**.
   Download the `.p8` file (you can only download it once), and note the **Key
   ID** and your **Team ID**.

### 2. Deploy the relay

It is a single Docker container with no database. Any HTTPS host works:
Google Cloud Run, Fly.io, a VPS behind Caddy, etc. (Cloudflare Workers can't be
used, because APNs requires HTTP/2 to Apple.)

```bash
docker build -t assist-call-relay relay/
```

Environment variables:

| Variable | Value |
| --- | --- |
| `APNS_TEAM_ID`, `APNS_KEY_ID` | from step 1 |
| `APNS_BUNDLE_ID` | your App ID's bundle id |
| `APNS_PRIVATE_KEY` | contents of the `.p8` (use your host's secret store) |
| `RELAY_SECRET` | 32+ random characters, e.g. `openssl rand -base64 48`. Keep it stable: changing it invalidates every relay token until the phones re-open the app. |
| `PUBLIC_URL` | the relay's public HTTPS URL |

The rate limiter is in memory, so run a single instance, or move it to Redis
before scaling out. `GET /healthz` is the health check.

### 3. Build the app

```bash
brew install xcodegen
```

```bash
cd ios && xcodegen
```

In `ios/project.yml` set `AssistCallRelayURL` to the relay's URL, and set
`PRODUCT_BUNDLE_IDENTIFIER` and your team. In Xcode the Push Notifications
capability and the Voice over IP and Audio background modes are already set.
Xcode builds use the APNs sandbox, and TestFlight and App Store builds use
production. The app detects which, and the relay routes accordingly.

### 4. Publish the integration

Put this repository on GitHub. Users add it in HACS as a custom repository.
Later you can submit it to the HACS default list, which requires GitHub
releases and passing the HACS and hassfest validation actions.

### App Store review checklist

- **China**: Apple rejects apps that use CallKit in the China storefront.
  Remove China from availability in App Store Connect.
- **Reviewers need a working server.** Give them a demo Home Assistant
  instance reachable from the internet, with the integration installed, a test
  user, and a short video of a call. Use the review notes to explain that the
  app only works with Home Assistant.
- **VoIP background mode**: every VoIP push must show a call. The app always
  reports one, even when it is signed out or busy, and ends it right away.
- **Privacy**: you need a privacy policy URL. The relay receives each
  phone's push token and IP address. Audio and voice never touch your servers.
- **Name and branding**: Home Assistant is a trademark of the Open Home
  Foundation. Don't present the app as official. "Assist Call for Home
  Assistant" style naming and no Home Assistant logo is the usual approach.
  Check their brand guidelines.

## Setting it up (your users)

What a user needs:

- Home Assistant 2025.7 or newer, with an Assist pipeline that has speech-to-text and
  text-to-speech (Home Assistant Cloud, or Whisper + Piper), set under
  Settings → Voice assistants.
- Remote access (Home Assistant Cloud or their own HTTPS URL) for calls away
  from home.

Steps:

1. Install **Assist Call** from HACS and restart Home Assistant.
2. Settings → Devices & services → Add integration → **Assist Call** →
   **"The Assist Call app from the App Store"**. There is nothing to enter.
3. Install the app and sign in, either way:
   - **QR code**: on the **Assist Call** device page press **New pairing
     code** and scan the **Pairing QR code** with the app or the Camera app.
     The code works once, expires after 10 minutes, and links the phone to
     the user who pressed the button.
   - **Username and password**: enter the Home Assistant URL and sign in.
     Two-factor codes are supported.
4. Allow microphone access. The phone appears as a device with an
   `assist_satellite.<phone>` entity, **Assistant** and **Finished speaking
   detection** selects, and a **Test call** button.

Integration options (⋯ → Configure): caller name, ring time, and how long the
line stays open after the last message so the next action in the same
automation reuses the call.

## Use it in automations

The example from the request (nobody home, AC on: call and ask) is in
[`examples/ac_left_on.yaml`](examples/ac_left_on.yaml). The core of it:

```yaml
- action: assist_satellite.ask_question
  target:
    entity_id: assist_satellite.my_iphone
  data:
    question: "Nobody is home and the living room AC is still on. Should I turn it off?"
    preannounce: false
    answers:
      - id: "yes"
        sentences: ["yes [please]", "sure", "(turn | switch) it off"]
      - id: "no"
        sentences: ["no [thanks]", "leave it [on]"]
  response_variable: answer
  continue_on_error: true
- if: "{{ answer is defined and answer.id == 'yes' }}"
  then:
    - action: climate.turn_off
      target: { entity_id: climate.living_room }
    - action: assist_satellite.announce
      target: { entity_id: assist_satellite.my_iphone }
      data: { message: "Done, the AC is off." }
```

Which action to use:

| Action | On the phone | Needs |
| --- | --- | --- |
| `assist_satellite.announce` | Rings, speaks the message, hangs up. | Any TTS |
| `assist_satellite.ask_question` | Rings, asks, listens once. Returns `{id, sentence, slots}`, matched against your `answers`. | STT + TTS. Works with the built-in Assist agent. |
| `assist_satellite.start_conversation` | Rings, speaks, then has an open conversation with your conversation agent; it can control devices itself ("yes, and close the blinds too"). Keeps listening while the agent asks follow-up questions. | An LLM conversation agent (OpenAI, Anthropic, Google, Ollama...). Home Assistant does not allow this action with the built-in agent. |

If you decline the call, miss it, or hang up before answering, the action fails with an
error. Use `continue_on_error: true` and check `answer is defined`, as in the example.

## Calling several phones

Every phone gets its own `assist_satellite.<phone>` entity, so the built-in
actions work on one phone. To call several phones, or all of them, use the
integration's own actions. They take any target: phones, devices, areas,
labels, or **no target at all, which means every paired phone**.

| Action | Returns |
| --- | --- |
| `assist_call.announce` | `answered_by` (first) / `answered` list (everyone) |
| `assist_call.ask_question` | `answered_by`, `id`, `sentence`, `slots` (first) / per-phone `responses` (everyone) |
| `assist_call.start_conversation` | like `announce` |

`mode` decides who gets the call:

- **`first`** (default): all selected phones ring at once. The first person to
  answer gets the call, and the other phones stop ringing, shown as "answered
  elsewhere", like a household phone line.
- **`everyone`**: each phone is called separately and in parallel. Use it when
  everyone must hear the message, or when you want each person's answer.

Nobody answering is not an error here. `answered_by` is `null`, so
automations can branch on it:

```yaml
# Ask whoever picks up first, on any paired phone.
- action: assist_call.ask_question
  data:
    question: "Nobody is home and the AC is on. Should I turn it off?"
    answers:
      - id: "yes"
        sentences: ["yes [please]", "(turn | switch) it off"]
      - id: "no"
        sentences: ["no [thanks]", "leave it [on]"]
  response_variable: answer
- if: "{{ answer.id == 'yes' }}"
  then:
    - action: climate.turn_off
      target: { entity_id: climate.living_room }
    # Confirm to the person who answered, on the same call.
    - action: assist_satellite.announce
      target: { entity_id: "{{ answer.answered_by }}" }
      data: { message: "Done, the AC is off." }
```

```yaml
# Two specific phones, each asked separately.
- action: assist_call.ask_question
  target:
    entity_id: [assist_satellite.alex_iphone, assist_satellite.sam_iphone]
  data:
    question: "Are you coming home for dinner?"
    mode: everyone
    answers:
      - { id: "yes", sentences: ["yes", "yeah", "I am"] }
      - { id: "no", sentences: ["no", "not today"] }
  response_variable: dinner
# dinner.responses["assist_satellite.alex_iphone"].id -> "yes" / "no" / null
```

How "stop ringing" works: when a phone rings, the app connects to Home
Assistant straight away and waits. When someone else answers, Home Assistant
tells the other phones to end their incoming call. If a phone couldn't
connect while ringing (no network, for example), it rings until its own ring
timeout runs out.

## How it works

- **Ringing**: a VoIP push (`apns-push-type: voip`), sent by the relay, or by
  Home Assistant itself for self-built apps. The app reports it to CallKit,
  so it rings like a normal call, including on the lock screen.
- **Audio**: when you answer, the app opens a WebSocket to
  `/api/assist_call/calls/<call_id>/ws` using its Home Assistant access token.
  Home Assistant sends TTS audio as 16 kHz PCM. When it's your turn the app
  beeps and streams the microphone, through Apple's echo cancellation, at 16 kHz.
  The Assist pipeline's voice activity detection decides when you've finished
  speaking. The protocol is documented at the top of
  [`call.py`](custom_components/assist_call/call.py).
- **Sign-in**: the app uses Home Assistant's own login API (`/auth/login_flow`
  → `/auth/token`) natively, with the server's own URL as the client id, so it
  needs no web page or extra hosting. QR pairing exchanges a single-use code at
  `/api/assist_call/pair` for the same kind of refresh token. Failed code
  attempts count toward Home Assistant's IP ban.
- **Signing out / removing**: signing out in the app unregisters the phone and
  revokes its token. Deleting the phone's device in Home Assistant also revokes
  the token, which signs the app out.

## Development

```bash
pip install pytest-homeassistant-custom-component h2==4.4.1 segno==1.6.6 hassil home-assistant-intents pymicro-vad pyspeex-noise mutagen ha-ffmpeg
```

```bash
pytest tests
```

```bash
cd relay && pytest test_relay.py -p no:homeassistant -c /dev/null
```

The integration tests pair a phone by QR code, register it, and run `ask_question`
against a simulated phone over the real WebSocket (APNs and the speech engines are stubbed).

## Known limits / next steps

- **Android**: not built yet. The Home Assistant side works for any phone, and
  `platform: android` is accepted at registration. Still needed: an Android app
  using FCM high-priority data messages + `ConnectionService` / a full-screen
  call notification, and an FCM sender in the relay (`/v1/register` with
  `platform: android`). The call WebSocket and audio protocol stay the same.
- **Relay hardening**: anyone who knows a phone's raw VoIP token could get a
  relay token for it. VoIP tokens are not public, but before launch consider
  requiring an [App Attest](https://developer.apple.com/documentation/devicecheck/establishing-your-app-s-integrity)
  assertion on `/v1/register` so only your genuine app can register.
- One call at a time per phone. An automation that targets a phone already on an
  Assist Call reuses that call, and a second call from elsewhere is rejected as busy.
- Announcements from a media URL (not TTS) are fetched and played by the phone,
  which works for mp3/wav/m4a.
- iOS requires that every VoIP push shows a call. Don't send other kinds of
  notifications through this key/topic.
