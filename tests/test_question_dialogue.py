"""callback.ask_question as a short dialogue: confirm, act, retry, hand off."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.core import HomeAssistant, ServiceCall

from custom_components.callback.assist_satellite import CallbackSatellite
from custom_components.callback.const import DOMAIN

from .test_call_flow import (
    SATELLITE,
    FakeStream,
    _phone,
    _sign_in_and_register,
    fake_resolve,
    setup,  # noqa: F401  (fixture)
)

QUESTION = "It is 5pm and bedroom 3 downlights are on. Should we turn it off?"
LIGHT = "light.bedroom_3_downlights"
ANSWERS = [
    {
        "id": "yes",
        "sentences": ["yes [please]", "turn [it|them] off"],
        "response": "OK, turning off {{ state_attr('" + LIGHT + "', 'friendly_name') }}.",
        "action": [
            {
                "action": "test.record",
                "data": {"answer": "{{ answer.id }}", "entities": "{{ entities }}"},
            }
        ],
    },
    {"id": "no", "sentences": ["no", "leave [it|them] on"], "response": "OK, leaving them on."},
]


def _pipeline(said: list[str]):
    """A pipeline whose speech-to-text hears `said` one turn at a time ("" = silence)."""
    turns = iter(said)

    async def pipeline(hass, *, event_callback, stt_stream, **kwargs):
        event_callback(PipelineEvent(PipelineEventType.RUN_START, {}))
        async for _chunk in stt_stream:
            break
        if text := next(turns, ""):
            event_callback(
                PipelineEvent(PipelineEventType.STT_END, {"stt_output": {"text": text}})
            )
        event_callback(PipelineEvent(PipelineEventType.RUN_END, {}))

    return pipeline


async def _ask(hass, client, access, said: list[str], **extra):
    """Run callback.ask_question against a simulated phone; return (response, log, spoken)."""
    log: list = []
    tasks = []
    spoken: list[str] = []

    async def fake_push(self, token, payload, *, sandbox):
        tasks.append(hass.async_create_task(_phone(client, access, payload["call_id"], log)))

    async def resolve(self, message, media_id, preannounce_media_id=None):
        spoken.append(message)
        return await fake_resolve(self, message, media_id, preannounce_media_id)

    with (
        patch("custom_components.callback.apns.APNsClient.async_send_voip", fake_push),
        patch.object(CallbackSatellite, "_resolve_announcement_media_id", resolve),
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            _pipeline(said),
        ),
        patch("homeassistant.components.tts.async_get_stream", return_value=FakeStream()),
    ):
        result = await hass.services.async_call(
            DOMAIN,
            "ask_question",
            {
                "entity_id": SATELLITE,
                "question": QUESTION,
                "preannounce": False,
                "answers": ANSWERS,
                "entities": [LIGHT],
                **extra,
            },
            blocking=True,
            return_response=True,
        )
        await asyncio.wait_for(asyncio.gather(*tasks), 10)
    return result, log, spoken


@pytest.fixture
async def phone(hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth):  # noqa: F811
    hass.states.async_set(LIGHT, "on", {"friendly_name": "Bedroom 3 downlights", "brightness": 255})
    client = await hass_client_no_auth()
    access = await _sign_in_and_register(hass, setup, hass_admin_user, client)
    recorded: list[ServiceCall] = []
    hass.services.async_register("test", "record", recorded.append)
    return client, access, recorded


async def test_matched_answer_confirms_then_acts(hass: HomeAssistant, phone) -> None:
    """'yes please': say the response on the same call, then run the action."""
    client, access, recorded = phone
    result, log, spoken = await _ask(hass, client, access, ["yes please"])

    assert result["id"] == "yes"
    assert result["sentence"] == "yes please"
    assert result["handled_by"] == "answer"
    assert result["response"] == "OK, turning off Bedroom 3 downlights."
    assert spoken == [QUESTION, "OK, turning off Bedroom 3 downlights."]
    # One call: question and confirmation both played on it, then hung up.
    assert log.count("audio_start") == 2
    assert log[-1] == "hangup"
    assert len(recorded) == 1
    assert recorded[0].data["answer"] == "yes"
    assert recorded[0].data["entities"] == [LIGHT]


async def test_other_answer_goes_to_assistant(hass: HomeAssistant, phone) -> None:
    """'dim them to 20 percent' matches nothing: the assistant handles it."""
    client, access, recorded = phone
    seen: dict = {}

    async def converse(hass, **kwargs):
        seen.update(kwargs)
        return SimpleNamespace(
            response=SimpleNamespace(speech={"plain": {"speech": "Dimmed to 20 percent."}})
        )

    with patch("custom_components.callback.services.conversation.async_converse", converse):
        result, _log, spoken = await _ask(
            hass, client, access, ["dim them to 20 percent"], fallback_to_assistant=True
        )

    assert result["id"] is None
    assert result["handled_by"] == "assistant"
    assert result["response"] == "Dimmed to 20 percent."
    assert spoken[-1] == "Dimmed to 20 percent."
    assert seen["text"] == "dim them to 20 percent"
    assert f'said: "{QUESTION}"' in seen["extra_system_prompt"]
    assert "Bedroom 3 downlights (light.bedroom_3_downlights): on" in seen["extra_system_prompt"]
    assert recorded == []  # the answer's action only runs for its own answer


async def test_silence_asks_again(hass: HomeAssistant, phone) -> None:
    """Silence, then 'no': apologise, ask again, and handle the answer."""
    client, access, recorded = phone
    result, log, spoken = await _ask(hass, client, access, ["", "leave them on"])

    assert result["id"] == "no"
    assert spoken == [QUESTION, f"Sorry, I didn't get that. {QUESTION}", "OK, leaving them on."]
    assert log.count("listen") == 2
    assert recorded == []


async def test_no_answer_at_all(hass: HomeAssistant, phone) -> None:
    """Silence three times: ask again, list the answers, then give up."""
    client, access, _recorded = phone
    result, log, spoken = await _ask(hass, client, access, ["", "", ""])

    assert result["id"] is None
    assert result["handled_by"] is None
    assert "error" in result
    assert spoken == [
        QUESTION,
        f"Sorry, I didn't get that. {QUESTION}",
        "I still didn't get that. You can say 'yes' or 'no'.",
        "Sorry, I didn't get an answer.",
    ]
    assert log.count("listen") == 3
    assert log[-1] == "hangup"


async def test_unclear_answers_get_hints(hass: HomeAssistant, phone) -> None:
    """Unclear twice, then 'no': apologise, list the answers, then handle it."""
    client, access, recorded = phone
    result, _log, spoken = await _ask(
        hass, client, access, ["mumble", "the weather is nice", "leave them on"]
    )

    assert result["id"] == "no"
    assert result["handled_by"] == "answer"
    assert spoken == [
        QUESTION,
        f"Sorry, I didn't get that. {QUESTION}",
        "I still didn't get that. You can say 'yes' or 'no'.",
        "OK, leaving them on.",
    ]
    assert recorded == []


async def test_unclear_to_the_end(hass: HomeAssistant, phone) -> None:
    """Never understood: report the last words heard."""
    client, access, _recorded = phone
    result, _log, spoken = await _ask(hass, client, access, ["mumble", "hmm", "what"])

    assert result["id"] is None
    assert result["sentence"] == "what"
    assert result["error"] == "Answer not understood"
    assert spoken[-1] == "Sorry, I didn't get an answer."


def test_plain_sentence_and_hints() -> None:
    """Hints use the first sentence of each answer, without optional parts."""
    from custom_components.callback.services import answer_hints, plain_sentence

    assert plain_sentence("yes [please]") == "yes"
    assert plain_sentence("(turn | switch) [it|them] off") == "turn off"
    assert plain_sentence("[please] set it to {level}") == "set it to ..."
    assert plain_sentence("[(yes|yeah) ] ok") == "ok"
    assert answer_hints(ANSWERS) == "'yes' or 'no'"
    assert (
        answer_hints(
            [
                {"id": "a", "sentences": ["warmer [please]"]},
                {"id": "b", "sentences": ["(cooler|colder)"]},
                {"id": "c", "sentences": ["leave it"]},
            ]
        )
        == "'warmer', 'cooler' or 'leave it'"
    )


async def test_answers_from_the_ui(hass: HomeAssistant, phone) -> None:
    """As the UI form makes them: no ids, blank fields, several actions."""
    client, access, recorded = phone
    answers = [
        {
            "sentences": ["yes [please]", "turn [it|them] off", ""],
            "response": "",
            "action": [
                {"action": "test.record", "data": {"step": 1, "answer": "{{ answer.id }}"}},
                {"delay": {"milliseconds": 10}},
                {"action": "test.record", "data": {"step": 2}},
            ],
            "response_after": "Done, {{ answer.id }}.",
        },
        {"sentences": ["no"], "response": "OK, leaving them on.", "action": []},
    ]
    result, _log, spoken = await _ask(hass, client, access, ["turn them off"], answers=answers)

    assert result["id"] == "yes"  # from the first sentence
    # Blank response: confirm what was heard; then the actions, then the after.
    assert spoken == [QUESTION, 'I heard "turn them off".', "Done, yes."]
    assert result["response_after"] == "Done, yes."
    assert [c.data["step"] for c in recorded] == [1, 2]
    assert recorded[0].data["answer"] == "yes"


async def test_duplicate_answer_ids_rejected(hass: HomeAssistant, phone) -> None:
    """Two answers starting 'yes' need ids of their own."""
    import voluptuous as vol

    with pytest.raises(vol.Invalid, match="share the id yes"):
        await hass.services.async_call(
            DOMAIN,
            "ask_question",
            {
                "entity_id": SATELLITE,
                "question": QUESTION,
                "answers": [{"sentences": ["yes"]}, {"sentences": ["yes [please]"]}],
            },
            blocking=True,
            return_response=True,
        )
