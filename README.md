<p align="center">
  <img src="custom_components/callback/brand/icon@2x.png" alt="Callback logo" width="240">
</p>

<h1 align="center">Callback for Home Assistant</h1>

<p align="center">
  <a href="https://github.com/ha-callback/integration/actions/workflows/validate.yml"><img src="https://github.com/ha-callback/integration/actions/workflows/validate.yml/badge.svg?branch=main" alt="Validate and test"></a>
  <a href="https://github.com/ha-callback/integration/actions/workflows/validate.yml"><img src="https://img.shields.io/endpoint?url=https%3A%2F%2Fraw.githubusercontent.com%2Fha-callback%2Fintegration%2Fbadges%2Fcoverage.json" alt="Coverage"></a>
  <a href="https://github.com/ha-callback/integration/releases/latest"><img src="https://img.shields.io/github/v/release/ha-callback/integration?label=version" alt="Latest version"></a>
  <img src="https://img.shields.io/badge/Home%20Assistant-2026.12%2B-18bcf2?logo=homeassistant&logoColor=white" alt="Home Assistant 2026.12 or newer">
  <a href="LICENSE"><img src="https://img.shields.io/github/license/ha-callback/integration" alt="MIT licence"></a>
</p>

Home Assistant calls your phone. It rings like a real call, speaks to you
with Home Assistant's own text-to-speech, and listens to your answer with its
own speech-to-text.

> "Nobody is home and the living room AC is still on. Should I turn it off?"
> "Yes please." → AC off.

Callback has two parts: **this integration**, which you add to Home Assistant,
and the **Callback app** on your phone, from the App Store (iPhone, iPad, Mac
and Apple Vision Pro) or Google Play (Android). Calls ring through Callback's
own push service, so there's nothing for you to host.

Want to run your own push relay, build the apps yourself or help out? See
**[DEVELOPER.md](DEVELOPER.md)**.

<p align="center">
  <img src="docs/overview.svg" alt="Home Assistant rings a phone through the push relay and Apple Push or Firebase; call audio goes directly between the phone and Home Assistant" width="820">
</p>

Your phone rings through Callback's push relay and Apple's or Google's push
service. The call itself goes straight between your phone and Home Assistant.

## What you need

- Home Assistant 2026.12 or newer.
- A voice assistant with speech-to-text and text-to-speech (Home Assistant
  Cloud, or Whisper + Piper), under Settings → Voice assistants.
- The Callback app on your phone.
- Remote access (Home Assistant Cloud or your own HTTPS address) if you want
  calls when you're away from home.

## Install

1. Open **Marketplace** in Home Assistant's sidebar and add
   `https://github.com/ha-callback/integration` as a custom repository of type
   *Integration*. Marketplace asks you to connect GitHub the first time you add
   a repository that isn't in its catalog; the connection is read-only. Then
   install **Callback** and restart Home Assistant.
2. Settings → Devices & services → Add integration → **Callback**. There's
   nothing to enter: it's set up for the Callback app from the App Store and
   Google Play.
3. Optional, under ⋯ → Configure: the home name phones show (empty: your home's
   name from Settings → System → General), ring time, and how long the line
   stays open after the last message so the next action in the same
   automation reuses the call.

That's all: phones ring through Callback's push relay. To use your own relay
or your own build of the app, see [DEVELOPER.md](DEVELOPER.md#how-phones-are-rung).

## Add a phone

In the app, press **Log in with Home Assistant**, enter your Home Assistant's
address, and sign in on its own login page (two-factor codes work). The phone
is linked to the user you sign in as. To add another home, open the app's
**Settings** tab and press **Add home** under Homes.

Each phone becomes a device with:

- `assist_satellite.<phone>`: the entity automations call
- **Assistant** and **Finished speaking detection** selects: the Assist
  pipeline used for calls, and how long a pause ends your reply
- **Test call** button

Deleting the device in Home Assistant signs the app out.

## Try it

Press **Test call** on the phone's device page in Home Assistant, or **Ring me
in 30 seconds** on the app's Settings tab. The phone rings, and when you answer
you hear "This is a test call from Home Assistant".

## Use it in automations

A complete example (nobody home and the AC is on: call and ask) is in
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
The target picker lists the areas, devices and labels that have a phone in
them, so to call "everyone in the kitchen", put the phone's device in that
area (or give it a label) under Settings > Devices & services.
`response_variable` is optional: leave it out when you don't need the answer.

**People**: `people` (person entities) also calls the phones signed in as
those people's Home Assistant users, together with any target. A phone is
linked to the user it signed in as. The person must
have a user under Settings → People.

**Subject**: while a phone rings it shows the home's name and the call's
subject. The default is the action's: *Notification* (announce), *Question*
(ask_question), *Conversation with AI* (start_conversation). Set `subject`
(up to 64 characters) for your own:

```yaml
- action: callback.announce
  data:
    people: [person.alex]
    subject: Laundry
    message: The washing machine is done.
```

| Action | Returns |
| --- | --- |
| `callback.announce` | `answered_by` (first) / `answered` list (everyone) |
| `callback.ask_question` | `answered_by`, `id`, `sentence`, `slots` (first) / per-phone `responses` (everyone) |
| `callback.start_conversation` | like `announce` |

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
- action: callback.ask_question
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
- action: callback.ask_question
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

## Two ways to ask a question

Both are in the automation and script editors' action picker, and both can be
built entirely in the UI.

| In the UI | Action | Who handles the answer |
| --- | --- | --- |
| **Call and ask a question** | `callback.ask_question` | Your answers: each has sentences, a response to say and actions to run. Works with the built-in Assist agent. |
| **Call and ask a question (AI)** | `callback.start_conversation` | The phone's AI conversation agent, told about the entities you list. |

### Call and ask a question

Add answers with **Add** under **Answers**. Each answer opens a form:

- **Sentence**: what can be said, one per row, e.g. `yes [please]`, `turn
  [it|them] off` (`[optional]`, `(one|or|other)`).
- **Response**: said on the same call when that answer is heard (templates
  work). Empty: it says what it heard ("I heard \"yes please\".").
- **Actions**: the standard action editor: as many steps as you like, with
  delays, conditions and so on. They run after the response. Variables:
  `answer.id`, `answer.sentence`, `answer.slots`, `question`.
- **Response after actions**: said once the actions have finished, e.g.
  "Done, they're off." (templates work, so it can report the new state).
- **ID** (optional): what the response variable reports as `id`. It defaults
  to the first sentence without optional words (`yes`).

When it doesn't understand (silence, or words matching no answer) it says
"Sorry, I didn't get that." and asks again, then "I still didn't get that.
You can say 'yes' or 'no'." (the first sentence of each answer), then gives
up. **Confirm**, **Ask again**, **Who gets the call** and **Preannounce** are
under **Options**.

In YAML:

```yaml
- action: callback.ask_question
  target:
    entity_id: assist_satellite.iphone
  data:
    question: It is 5pm and bedroom 3 downlights are on. Should we turn them off?
    answers:
      - sentences: ["yes [please]", "turn [it|them] off"]
        response: OK, turning off the bedroom 3 downlights.
        action:
          - action: light.turn_off
            target:
              entity_id: light.bedroom_3_downlights
          - delay: "00:00:05"
          - action: notify.notify
            data:
              message: Bedroom 3 downlights turned off.
        response_after: Done, they're off.
      - sentences: ["no", "leave [it|them] on"]
        response: OK, I'll leave them on.
```

The response also reports `handled_by` (`answer` or none) and what was said
(`response`, `response_after`). Full example:
[`examples/lights_left_on.yaml`](examples/lights_left_on.yaml).

(Older YAML still works: answers with an `id`, plus `entities` and
`fallback_to_assistant: true`, which hands answers matching none of the
sentences to the phone's assistant. They're not shown in the UI; use the AI
version for that.)

### Call and ask a question (AI)

With an AI conversation agent (OpenAI, Anthropic, Google, Ollama, ...) set as
the phone's assistant, this asks the question and the agent acts on whatever
you answer, e.g. "yes", "turn it off", or "leave it on but set it to 26". Pick
the **Entities** the question is about: their names, current state and
temperatures are given to the agent along with the question. **Instructions**
adds anything else the agent should know.

```yaml
- action: callback.start_conversation
  data:
    start_message: "Nobody is home and the living room AC is still on. Should I turn it off?"
    entities:
      - climate.living_room
    extra_system_prompt: If they say yes, also close the living room blinds.
```

The agent can only control entities exposed to Assist (Settings → Voice
assistants → Expose); Callback logs a warning for listed entities that aren't.
The conversation continues while the agent asks follow-up questions, then the
call ends. Full example:
[`examples/ac_left_on_llm.yaml`](examples/ac_left_on_llm.yaml).

In the editor, an action with no phone picked shows **No target set**: that
means every paired phone gets the call.

## Call Home Assistant from the app

**Talk to Home Assistant** in the app calls your Home Assistant's assistant: the
phone's Assist pipeline, set in its "Assistant" setting. Ask anything it can do,
e.g. "how many lights are on?" or "turn off the kitchen". It keeps listening
after each answer, and the call ends when you hang up or stay quiet twice in a row.
The assistant runs as the Home Assistant user the phone signed in as. With an
AI agent that can control Home Assistant, it knows about every entity you've exposed to Assist.

## Natural conversations

- **Streaming:** speech is sent while it's being made, and the phone starts
  playing straight away. With an AI agent, the reply is spoken while the agent
  is still writing it.
- **Interrupting (barge-in):** the phone's microphone stays open during the
  call (with echo cancellation). Talk over Home Assistant and it stops
  speaking and listens; what you said becomes your next turn. Works best on
  the earpiece: on speakerphone, echo can occasionally cut a reply short. Turn
  it off with **Let me interrupt** in Callback's options.
- **Interruption sensitivity:** a slider from 1 to 5 (default 2). At 1 you
  need about a second of clear speech, starting at least 1.5 s into what Home
  Assistant is saying; at 5 a short word does it, 0.4 s in. Lower it if
  background noise or echo cuts Home Assistant off; raise it if it's hard to
  get a word in.
- **Greeting:** every call starts with "Hi." (option **Greeting**; a
  template like `{{ 'Good morning' if now().hour < 12 else 'Hello' }}` works;
  empty for none). It's said once per call, after the chime if there is one.
- **"Your turn" tone:** by default the phone beeps only the first time it
  listens in a call (**"Your turn" tone**: first turn only / every turn /
  never).

Needs the iOS app with streaming support; older app builds keep the
turn-by-turn behaviour.

## Good to know

- One call at a time per phone. An automation that targets a phone already on a
  Callback call reuses that call; a call from elsewhere is rejected as busy.
- If a phone can't connect while ringing (no network), it rings until its
  own ring timeout even when another phone has answered.
- Non-TTS announcements (a media URL) are downloaded and played by the phone.

## For developers

How it works, running your own relay, the protocol specification and the tests
are in [DEVELOPER.md](DEVELOPER.md). Diagrams of the whole system are in
[docs/architecture.md](docs/architecture.md).

## Licence

[MIT](LICENSE)
