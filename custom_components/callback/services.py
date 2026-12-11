"""Actions that call one, several or all paired phones.

Target phones like any action (entities, devices, areas, labels). With no
target, every paired phone is called.

mode: first     ring all selected phones; the first to answer gets the call
                and the others stop ringing ("answered elsewhere")
mode: everyone  call every selected phone independently and in parallel
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import TYPE_CHECKING, Any

import voluptuous as vol

from homeassistant.components import conversation
from homeassistant.components.assist_pipeline import async_get_pipeline
from homeassistant.components.assist_satellite import AssistSatelliteAnswer
from homeassistant.components.homeassistant.exposed_entities import (
    async_should_expose,
)
from homeassistant.const import (
    ATTR_AREA_ID,
    ATTR_DEVICE_ID,
    ATTR_ENTITY_ID,
    ATTR_FLOOR_ID,
    ATTR_LABEL_ID,
    ENTITY_MATCH_ALL,
)
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.script import Script, async_validate_actions_config
from homeassistant.helpers.target import (
    TargetSelection,
    async_extract_referenced_entity_ids,
)

from .call import CALL_SUBJECT, CALL_TRIGGER, CallSession
from .const import DOMAIN

if TYPE_CHECKING:
    from .assist_satellite import CallbackSatellite

_LOGGER = logging.getLogger(__name__)

MODE_FIRST = "first"
MODE_EVERYONE = "everyone"
TARGET_KEYS = (ATTR_ENTITY_ID, ATTR_DEVICE_ID, ATTR_AREA_ID, ATTR_FLOOR_ID, ATTR_LABEL_ID)

_BASE = {
    **cv.ENTITY_SERVICE_FIELDS,
    # Also call the phones signed in as these people's Home Assistant users.
    vol.Optional("people"): vol.All(cv.ensure_list, [cv.entity_domain("person")]),
    # Shown on the phone with the home's name; defaults per action.
    vol.Optional("subject"): vol.All(cv.string, vol.Length(max=64)),
    vol.Optional("mode", default=MODE_FIRST): vol.In([MODE_FIRST, MODE_EVERYONE]),
    vol.Optional("preannounce", default=True): cv.boolean,
}

ANNOUNCE_SCHEMA = vol.Schema({**_BASE, vol.Required("message"): cv.string})

SORRY_RETRY = "Sorry, I didn't get that."
SORRY_STILL = "I still didn't get that."
SORRY_GIVE_UP = "Sorry, I didn't get an answer."
# Ask, apologise and ask again, then list the possible answers.
MAX_ATTEMPTS = 3


def plain_sentence(template: str) -> str:
    """A sentence template as something to say: "yes [please]" -> "yes".

    Optional parts are dropped, the first of each set of alternatives is
    used ("(turn | switch) it off" -> "turn it off").
    """
    text = template
    previous = None
    while previous != text:  # innermost optional parts first
        previous = text
        text = re.sub(r"\[[^\[\]]*\]", "", text)
    previous = None
    while previous != text:  # innermost alternatives first
        previous = text
        text = re.sub(r"\(([^()|]*)(?:\|[^()]*)?\)", r"\1", text)
    text = re.sub(r"\{[^}]*\}", "...", text)  # slot lists
    return " ".join(text.split())


def answer_hints(answers: list[dict[str, Any]]) -> str:
    """E.g. "'yes' or 'no'", from the first sentence of each answer."""
    phrases: list[str] = []
    for answer in answers:
        if (
            answer["sentences"]
            and (phrase := plain_sentence(answer["sentences"][0]))
            and phrase not in phrases
        ):
            phrases.append(phrase)
    quoted = [f"'{phrase}'" for phrase in phrases]
    if len(quoted) <= 1:
        return "".join(quoted)
    return f"{', '.join(quoted[:-1])} or {quoted[-1]}"


def _drop_blanks(answer: Any) -> Any:
    """The UI form leaves empty fields ("" response, blank sentence rows)."""
    if not isinstance(answer, dict):
        return answer
    answer = {k: v for k, v in answer.items() if v not in (None, "", [])}
    if isinstance(sentences := answer.get("sentences"), list):
        answer["sentences"] = [x for x in sentences if not isinstance(x, str) or x.strip()]
    return answer


def _answer_id(answer: dict[str, Any]) -> dict[str, Any]:
    """Answers made in the UI have no id: use the first sentence ("yes")."""
    if not answer.get("id"):
        answer = {**answer, "id": plain_sentence(answer["sentences"][0])}
    return answer


def _unique_ids(answers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ids = [answer["id"] for answer in answers]
    if dupes := sorted({i for i in ids if ids.count(i) > 1}):
        raise vol.Invalid(f"answers share the id {', '.join(dupes)}: give them ids")
    return answers


ANSWER_SCHEMA = vol.All(
    _drop_blanks,
    vol.Schema(
        {
            vol.Optional("id"): cv.string,
            vol.Required("sentences"): vol.All(
                cv.ensure_list, [cv.string], vol.Length(min=1)
            ),
            # Said on the same call when this answer is heard (template).
            vol.Optional("response"): cv.template,
            # Run after the response: a sequence of actions, as in a script.
            vol.Optional("action"): cv.SCRIPT_SCHEMA,
            # Said after the actions have run (template).
            vol.Optional("response_after"): cv.template,
        }
    ),
    _answer_id,
)

ASK_QUESTION_SCHEMA = vol.Schema(
    {
        **_BASE,
        vol.Required("question"): cv.string,
        vol.Optional("answers"): vol.All(cv.ensure_list, [ANSWER_SCHEMA], _unique_ids),
        # Not in the UI (use "Call and ask a question (AI)" for that), but
        # still accepted: context for answers handed to the assistant.
        vol.Optional("entities"): cv.entity_ids,
        # Say what was heard when the matched answer has no response.
        vol.Optional("confirm", default=True): cv.boolean,
        # Not understood: apologise and ask again, then list what to say.
        vol.Optional("retry", default=True): cv.boolean,
        # Said answers that match none of the sentences go to the phone's
        # assistant (instead of asking again).
        vol.Optional("fallback_to_assistant", default=False): cv.boolean,
    }
)


START_CONVERSATION_SCHEMA = vol.Schema(
    {
        **_BASE,
        vol.Required("start_message"): cv.string,
        vol.Optional("entities"): cv.entity_ids,
        vol.Optional("extra_system_prompt"): cv.string,
    }
)

# Attributes worth telling the agent about, when an entity has them.
CONTEXT_ATTRIBUTES = (
    "hvac_mode",
    "hvac_action",
    "current_temperature",
    "temperature",
    "target_temp_low",
    "target_temp_high",
    "brightness",
    "current_position",
    "unit_of_measurement",
)

CALL_INSTRUCTIONS = (
    "The user is answering by voice on a phone call. Act on their answer with "
    "your tools (for example, turn a device off), then confirm in one short "
    "sentence. If the answer is unclear, ask once more. Keep every reply short "
    "and natural for a phone call."
)


def build_call_prompt(
    hass: HomeAssistant,
    start_message: str,
    entity_ids: list[str],
    extra: str | None,
) -> str:
    """Instructions for the conversation agent on this call."""
    parts = [
        f'You phoned the user through Home Assistant and said: "{start_message}"',
        CALL_INSTRUCTIONS,
    ]
    lines = []
    for entity_id in entity_ids:
        if (state := hass.states.get(entity_id)) is None:
            lines.append(f"- {entity_id}: not found")
            continue
        details = ", ".join(
            f"{key} {state.attributes[key]}"
            for key in CONTEXT_ATTRIBUTES
            if key in state.attributes
        )
        lines.append(
            f"- {state.name} ({entity_id}): {state.state}"
            + (f"; {details}" if details else "")
        )
    if lines:
        parts.append(
            "Entities this call is about, with their current state:\n" + "\n".join(lines)
        )
    if extra:
        parts.append(extra)
    return "\n\n".join(parts)


@callback
def async_register_services(hass: HomeAssistant) -> None:
    """Register the actions."""

    async def announce(call: ServiceCall) -> ServiceResponse:
        kwargs = {"message": call.data["message"], "preannounce": call.data["preannounce"]}
        return await _async_run(
            hass, call, lambda sat: sat.async_internal_announce(**kwargs)
        )

    async def start_conversation(call: ServiceCall) -> ServiceResponse:
        sats = _async_targets(hass, call)
        for sat in sats:
            pipeline = async_get_pipeline(hass, sat._resolve_pipeline())  # noqa: SLF001
            if pipeline.conversation_engine == conversation.HOME_ASSISTANT_AGENT:
                raise ServiceValidationError(
                    f"{sat.entity_id} uses the built-in Assist agent, which cannot "
                    "start conversations. Pick an AI agent in its Assistant select, "
                    "or use ask_question"
                )
        entity_ids = call.data.get("entities", [])
        if unexposed := [
            e for e in entity_ids if not async_should_expose(hass, "conversation", e)
        ]:
            _LOGGER.warning(
                "%s not exposed to Assist, so the conversation agent can't control "
                "them. Expose them under Settings > Voice assistants > Expose",
                ", ".join(unexposed),
            )
        kwargs = {
            "start_message": call.data["start_message"],
            "extra_system_prompt": build_call_prompt(
                hass,
                call.data["start_message"],
                entity_ids,
                call.data.get("extra_system_prompt"),
            ),
            "preannounce": call.data["preannounce"],
        }
        return await _async_run(
            hass,
            call,
            lambda sat: sat.async_internal_start_conversation(**kwargs),
            sats,
        )

    async def ask_question(call: ServiceCall) -> ServiceResponse:
        return await _async_run(
            hass, call, lambda sat: async_question_dialogue(hass, call, sat)
        )

    hass.services.async_register(
        DOMAIN, "announce", announce, ANNOUNCE_SCHEMA, SupportsResponse.OPTIONAL
    )
    hass.services.async_register(
        DOMAIN,
        "start_conversation",
        start_conversation,
        START_CONVERSATION_SCHEMA,
        SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, "ask_question", ask_question, ASK_QUESTION_SCHEMA, SupportsResponse.OPTIONAL
    )


def _async_targets(hass: HomeAssistant, call: ServiceCall) -> list[CallbackSatellite]:
    """Phones selected by the call's target; all phones if there is none."""
    from .http import get_loaded_entry  # noqa: PLC0415

    if (entry := get_loaded_entry(hass)) is None:
        raise ServiceValidationError("Callback is not set up")
    satellites = list(entry.runtime_data.satellites.values())
    if not satellites:
        raise ServiceValidationError("No phones are paired with Callback")

    people: list[str] = call.data.get("people") or []
    targeted = any(call.data.get(key) for key in TARGET_KEYS)
    if call.data.get(ATTR_ENTITY_ID) in (ENTITY_MATCH_ALL, [ENTITY_MATCH_ALL]) or (
        not targeted and not people
    ):
        return satellites

    wanted: set[str] = set()
    if targeted:
        selected = async_extract_referenced_entity_ids(hass, TargetSelection(call.data))
        wanted = selected.referenced | selected.indirectly_referenced
    users = _people_user_ids(hass, people)
    devices = entry.runtime_data.devices
    chosen = [
        sat
        for device_id, sat in entry.runtime_data.satellites.items()
        if sat.entity_id in wanted
        or ((device := devices.get(device_id)) is not None and device.user_id in users)
    ]
    if not chosen:
        raise ServiceValidationError(
            "None of the selected targets or people has a phone paired with Callback"
        )
    return chosen


def _people_user_ids(hass: HomeAssistant, people: list[str]) -> set[str]:
    """The Home Assistant users of these person entities."""
    users: set[str] = set()
    for entity_id in people:
        state = hass.states.get(entity_id)
        if state is None:
            raise ServiceValidationError(f"{entity_id} doesn't exist")
        if not (user_id := state.attributes.get("user_id")):
            raise ServiceValidationError(
                f"{state.name} has no Home Assistant user, so no phone is signed in "
                "as them. Pick a user for them under Settings > People"
            )
        users.add(user_id)
    return users


async def _async_run(
    hass: HomeAssistant,
    call: ServiceCall,
    action: Any,
    sats: list[CallbackSatellite] | None = None,
) -> ServiceResponse:
    if sats is None:
        sats = _async_targets(hass, call)
    # Calls placed below (and in tasks started from here) say which action.
    token = CALL_TRIGGER.set(f"{call.domain}.{call.service}")
    subject = CALL_SUBJECT.set(call.data.get("subject") or None)
    try:
        return await _async_run_action(call, action, sats)
    finally:
        CALL_SUBJECT.reset(subject)
        CALL_TRIGGER.reset(token)


async def _async_run_action(
    call: ServiceCall, action: Any, sats: list[CallbackSatellite]
) -> ServiceResponse:
    is_question = call.service == "ask_question"

    if call.data["mode"] == MODE_EVERYONE:
        results = await asyncio.gather(
            *(action(sat) for sat in sats), return_exceptions=True
        )
        responses: dict[str, Any] = {}
        for sat, result in zip(sats, results, strict=True):
            if isinstance(result, BaseException):
                if not isinstance(result, HomeAssistantError):
                    _LOGGER.error("Calling %s failed", sat.entity_id, exc_info=result)
                responses[sat.entity_id] = {"answered": False, "error": str(result)}
            else:
                responses[sat.entity_id] = {"answered": True}
                if is_question:
                    responses[sat.entity_id].update(_answer(result))
        return {
            "responses": responses,
            "answered": [eid for eid, r in responses.items() if r["answered"]],
        }

    winner = await async_ring_first(sats)
    response: dict[str, Any] = {"answered_by": winner.entity_id if winner else None}
    if is_question:
        response.update(_answer(None))
    if winner is None:
        return response
    try:
        result = await action(winner)
    except HomeAssistantError as err:
        response["error"] = str(err)
        return response
    if is_question:
        response.update(_answer(result))
    return response


def _answer(result: AssistSatelliteAnswer | dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(result, dict):
        return result
    if result is None:
        return {"id": None, "sentence": None, "slots": {}}
    return {"id": result.id, "sentence": result.sentence, "slots": result.slots}


async def async_question_dialogue(
    hass: HomeAssistant, call: ServiceCall, sat: CallbackSatellite
) -> dict[str, Any]:
    """Ask, then confirm and act on the answer, all on the same call.

    1. Ask. Not understood (silence, or words matching no answer): "Sorry, I
       didn't get that." and the question again; then "I still didn't get
       that. You can say 'yes' or 'no'."; then give up.
    2. A matched answer: say its response (or what was heard), then run its
       action.
    3. Anything else: hand the words to the phone's assistant, with the
       question and the hinted entities as context, and say its reply.
    """
    data = call.data
    answers: list[dict[str, Any]] = data.get("answers") or []
    by_id = {answer["id"]: answer for answer in answers}
    question: str = data["question"]
    entity_ids: list[str] = data.get("entities", [])
    attempts = MAX_ATTEMPTS if data["retry"] else 1
    hints = answer_hints(answers)

    def prompt(attempt: int) -> str:
        if attempt == 0:
            return question
        if attempt == 1 or not hints:
            return f"{SORRY_RETRY if attempt == 1 else SORRY_STILL} {question}"
        return f"{SORRY_STILL} You can say {hints}."

    outcome: dict[str, Any] = {
        **_answer(None),
        "handled_by": None,
        "response": None,
    }

    sat.hold_call()
    try:
        result: AssistSatelliteAnswer | None = None
        unclear: AssistSatelliteAnswer | None = None  # last words not understood
        last_error: str | None = None
        for attempt in range(attempts):
            try:
                result = await sat.async_internal_ask_question(
                    question=prompt(attempt),
                    preannounce=data["preannounce"] if attempt == 0 else False,
                    answers=[
                        {"id": a["id"], "sentences": a["sentences"]} for a in answers
                    ]
                    or None,
                )
            except HomeAssistantError as err:
                # Nothing was said (or the call ended).
                if attempt == 0 and not sat.in_call:
                    raise
                last_error = str(err)
                result = None
                if not sat.in_call:
                    break
                continue
            if result.id is not None or not answers:
                break  # understood (or an open question: any words will do)
            if data["fallback_to_assistant"] and result.sentence:
                break  # the assistant handles it below
            unclear, result = result, None  # not understood: ask again

        if result is None:
            if unclear is not None:
                outcome.update(_answer(unclear))
            outcome["error"] = last_error if unclear is None else "Answer not understood"
            if sat.in_call:
                await _async_say(sat, SORRY_GIVE_UP)
            return outcome

        outcome.update(_answer(result))
        variables = {
            "answer": _answer(result),
            "entities": entity_ids,
            "question": question,
        }

        if result.id is not None:
            answer = by_id.get(result.id, {})
            if (template := answer.get("response")) is not None:
                outcome["response"] = template.async_render(variables, parse_result=False)
            elif data["confirm"]:
                outcome["response"] = f'I heard "{result.sentence}".'
            if outcome["response"]:
                await _async_say(sat, outcome["response"])
            outcome["handled_by"] = "answer"
            if actions := answer.get("action"):
                await _async_run_actions(hass, call, actions, variables, result.id)
            if (
                (template := answer.get("response_after")) is not None
                and sat.in_call
                and (after := template.async_render(variables, parse_result=False))
            ):
                outcome["response_after"] = after
                await _async_say(sat, after)
            return outcome

        if answers and data["fallback_to_assistant"] and result.sentence:
            outcome["response"] = await _async_ask_assistant(
                hass, call, sat, question, result.sentence, entity_ids
            )
            outcome["handled_by"] = "assistant"
            if outcome["response"]:
                await _async_say(sat, outcome["response"])
            return outcome

        if answers:
            await _async_say(sat, SORRY_GIVE_UP)
        elif data["confirm"] and result.sentence:
            outcome["response"] = f'I heard "{result.sentence}".'
            await _async_say(sat, outcome["response"])
        return outcome
    finally:
        sat.release_call()


async def _async_say(sat: CallbackSatellite, message: str) -> None:
    """Speak on the current call (it is held open, so this doesn't ring)."""
    try:
        await sat.async_internal_announce(message=message, preannounce=False)
    except HomeAssistantError as err:
        _LOGGER.warning("Couldn't say %r on %s: %s", message, sat.entity_id, err)


async def _async_run_actions(
    hass: HomeAssistant,
    call: ServiceCall,
    actions: list[dict[str, Any]],
    variables: dict[str, Any],
    answer_id: str,
) -> None:
    actions = await async_validate_actions_config(hass, actions)
    script = Script(
        hass, actions, f"Callback answer {answer_id}", DOMAIN, logger=_LOGGER
    )
    await script.async_run(run_variables=variables, context=call.context)


async def _async_ask_assistant(
    hass: HomeAssistant,
    call: ServiceCall,
    sat: CallbackSatellite,
    question: str,
    sentence: str,
    entity_ids: list[str],
) -> str:
    """Let the phone's assistant handle an answer that matched no sentence."""
    pipeline = async_get_pipeline(hass, sat._resolve_pipeline())  # noqa: SLF001
    result = await conversation.async_converse(
        hass,
        text=sentence,
        conversation_id=None,
        context=call.context,
        language=pipeline.conversation_language,
        agent_id=pipeline.conversation_engine,
        device_id=sat.registry_entry.device_id if sat.registry_entry else None,
        satellite_id=sat.entity_id,
        extra_system_prompt=build_call_prompt(hass, question, entity_ids, None),
    )
    speech = result.response.speech.get("plain", {}).get("speech", "")
    return str(speech)


async def async_ring_first(
    sats: list[CallbackSatellite],
) -> CallbackSatellite | None:
    """Ring all phones; return the first to answer and stop the rest ringing."""
    started = await asyncio.gather(
        *(sat.async_start_ring() for sat in sats), return_exceptions=True
    )
    calls: dict[CallSession, CallbackSatellite] = {}
    for sat, result in zip(sats, started, strict=True):
        if isinstance(result, CallSession):
            calls[result] = sat
        else:
            _LOGGER.warning("Could not ring %s: %s", sat.entity_id, result)
    if not calls:
        return None

    waiters = {
        asyncio.ensure_future(call.async_wait_answered()): call for call in calls
    }
    pending = set(waiters)
    winner: CallSession | None = None
    try:
        while pending and winner is None:
            done, pending = await asyncio.wait(
                pending, return_when=asyncio.FIRST_COMPLETED
            )
            for task in done:
                if task.exception() is None and winner is None:
                    winner = waiters[task]
    finally:
        for task in pending:
            task.cancel()
        for call in calls:
            if call is not winner and not call.ended:
                await call.async_cancel(
                    "answered_elsewhere" if winner is not None else "no_answer"
                )
    return calls[winner] if winner is not None else None
