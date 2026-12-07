# Assist Call

Home Assistant calls your iPhone, rings it as a real call with CallKit, speaks
to you with Home Assistant's own text-to-speech, and listens to your answer
with its own speech-to-text.

```
automation ──► assist_satellite.ask_question ──► Assist Call integration
                                                     │ VoIP push (APNs, direct from HA)
                                                     ▼
                                     iPhone rings (CallKit), you answer
                                                     │ WebSocket: /api/assist_call/calls/<id>/ws
                         TTS audio (16 kHz PCM) ◄────┤────► mic audio (16 kHz PCM)
                                                     ▼
                     Assist pipeline (STT → answer matching / conversation agent → TTS)
```

It has two parts:

| Part | Where | What it does |
| --- | --- | --- |
| `custom_components/assist_call` | Home Assistant | A custom integration. Each paired phone becomes an **Assist satellite** entity, so the built-in actions `assist_satellite.announce`, `assist_satellite.ask_question` and `assist_satellite.start_conversation` call the phone. It sends the VoIP push itself; no relay server. |
| `ios/` | Your iPhone | A SwiftUI app with PushKit + CallKit. Signs in with your Home Assistant username and password, or by scanning a QR code shown in Home Assistant. |

It is an integration, not an add-on, so it also works on Home Assistant
Container and Core installs.

## What you need

- Home Assistant 2025.7 or newer (for `assist_satellite.ask_question`).
- An Assist pipeline with speech-to-text and text-to-speech (for example Home
  Assistant Cloud, or Whisper + Piper). Set it under Settings → Voice
  assistants.
- A paid Apple Developer account. VoIP pushes need an APNs key, and
  PushKit does not work in the simulator, so test on a real iPhone.
- If you want calls when you're away from home, the phone must reach Home
  Assistant from outside (Home Assistant Cloud remote access, or your own
  HTTPS URL). Set it under Settings → System → Network.

## Set up

### 1. Apple developer portal

1. **Identifiers** → register an App ID, e.g. `com.yourname.assistcall`, with
   the **Push Notifications** capability.
2. **Keys** → create a key with **Apple Push Notifications service (APNs)**.
   Download the `.p8` file (you can only download it once) and note the
   **Key ID** and your **Team ID** (top right of the portal).

### 2. iOS app

```bash
brew install xcodegen
```

```bash
cd ios && xcodegen
```

Open `AssistCall.xcodeproj`, then in the AssistCall target:

- **Signing & Capabilities**: choose your team and set the bundle ID to the
  App ID from step 1. Push Notifications and the Voice over IP / Audio
  background modes are already in the project.
- Run it on your iPhone.

Builds run from Xcode use the APNs *sandbox*; TestFlight and App Store builds
use *production*. The app detects which one it is and tells Home Assistant.

### 3. Home Assistant integration

Copy `custom_components/assist_call` into your Home Assistant `config/custom_components/`
folder (or add this repository to HACS as a custom repository), then restart
Home Assistant.

Settings → Devices & services → Add integration → **Assist Call**, and enter:

- Team ID, Key ID
- App bundle ID (exactly as in Xcode)
- the full contents of the `.p8` file

Options (⋯ → Configure on the integration): caller name, ring time, and how long the line
stays open after the last message so the next action in the same automation
can reuse the call.

### 4. Sign the app in

Either:

- **QR code**: open the **Assist Call** device in Home Assistant, press
  **New pairing code**, and scan the **Pairing QR code** image with the app
  (or the iPhone Camera app). The code works once and expires after 10 minutes.
  The phone is linked to the Home Assistant user who pressed the button.
- **Username and password**: type your Home Assistant URL and sign in. Two-factor
  codes work too.

Allow microphone access when asked. The phone then shows up as a device with:

- `assist_satellite.<phone>`: the entity your automations call
- **Assistant** and **Finished speaking detection** selects: which Assist
  pipeline to use for calls, and how long a pause ends your reply
- **Test call** button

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

## How it works

- **Ringing**: the integration signs a JWT with your `.p8` key and sends a
  VoIP push over HTTP/2 straight to Apple (`apns-push-type: voip`). The app
  reports it to CallKit, so it rings like a normal call, including on the
  lock screen.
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
pytest
```

The tests pair a phone by QR code, register it, and run `ask_question`
against a simulated phone over the real WebSocket (APNs and the speech engines are stubbed).

## Known limits / next steps

- **Android**: the server side does not depend on the platform. An Android app needs FCM
  high-priority data messages plus `ConnectionService` / a full-screen intent, and
  an FCM sender in `apns.py`'s place. `platform: android` is already accepted at registration.
- One call at a time per phone; a second call while one is active is rejected as busy.
- Announcements from a media URL (not TTS) are fetched and played by the phone,
  which works for mp3/wav/m4a.
- iOS requires that every VoIP push shows a call. Don't send other kinds of
  notifications through this key/topic.
