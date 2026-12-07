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
    _pair_and_register,
    _phone,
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
    access = await _pair_and_register(hass, setup, hass_admin_user, client)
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
        result, log, spoken = await _ask(hass, client, access, ["dim them to 20 percent"])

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
    assert spoken == [QUESTION, f"Sorry, I didn't catch that. {QUESTION}", "OK, leaving them on."]
    assert log.count("listen") == 2
    assert recorded == []


async def test_no_answer_at_all(hass: HomeAssistant, phone) -> None:
    """Silence twice: say so, and report it instead of failing silently."""
    client, access, recorded = phone
    result, log, spoken = await _ask(hass, client, access, ["", ""])

    assert result["id"] is None
    assert result["handled_by"] is None
    assert "error" in result
    assert spoken[-1] == "Sorry, I didn't get an answer."
    assert log[-1] == "hangup"
