"""Calling one, several or all phones."""

from __future__ import annotations

import asyncio
import contextlib
import json
from unittest.mock import patch

import pytest

from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr

from custom_components.callback.assist_satellite import CallbackSatellite
from custom_components.callback.const import DOMAIN

from .test_call_flow import (
    FakeStream,
    _sign_in_and_register,
    fake_pipeline,
    fake_resolve,
    setup,  # noqa: F401  (fixture)
)

PHONES = {
    "aaaaaaaa-0000-0000-0000-000000000001": "Phone A",
    "bbbbbbbb-0000-0000-0000-000000000002": "Phone B",
    "cccccccc-0000-0000-0000-000000000003": "Phone C",
}


async def _register_phones(hass, client, access) -> None:
    for i, (device_id, name) in enumerate(PHONES.items()):
        resp = await client.post(
            "/api/callback/devices",
            headers={"Authorization": f"Bearer {access}"},
            json={"device_id": device_id, "name": name, "voip_token": f"{i:02x}" * 16},
        )
        assert resp.status == 200
    await hass.async_block_till_done()


async def _phone(client, access, call_id, log, *, answer, delay=0.0):
    """The app: connects while ringing, then answers (or not)."""
    ws = await client.ws_connect(
        f"/api/callback/calls/{call_id}/ws",
        headers={"Authorization": f"Bearer {access}"},
    )
    await ws.send_json({"type": "ringing"})

    async def pick_up():
        await asyncio.sleep(delay)
        if not ws.closed:
            await ws.send_json({"type": "ready"})

    picker = asyncio.get_running_loop().create_task(pick_up()) if answer else None
    async for msg in ws:
        if msg.type.name == "BINARY":
            continue
        if msg.type.name != "TEXT":
            break
        data = json.loads(msg.data)
        if data["type"] in ("stream_mic", "log"):
            continue
        log.append(data["type"])
        if data["type"] in ("audio_end", "tone"):
            await ws.send_json({"type": "played", "id": data["id"]})
        elif data["type"] == "listen":
            for _ in range(5):
                await ws.send_bytes(b"\x00" * 640)
        elif data["type"] in ("hangup", "cancel"):
            log.append(("reason", data["reason"]))
            break
    if picker is not None:
        picker.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await picker
    await ws.close()


@pytest.fixture
async def phones(hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth):  # noqa: F811
    client = await hass_client_no_auth()
    access = await _sign_in_and_register(hass, setup, hass_admin_user, client)
    await _register_phones(hass, client, access)
    return client, access


def _patches(fake_push):
    return (
        patch("custom_components.callback.apns.APNsClient.async_send_voip", fake_push),
        patch.object(CallbackSatellite, "_resolve_announcement_media_id", fake_resolve),
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            fake_pipeline,
        ),
        patch("homeassistant.components.tts.async_get_stream", return_value=FakeStream()),
    )


async def test_first_to_answer_wins(hass: HomeAssistant, phones) -> None:
    """All phones ring; B answers first, the others are told to stop ringing."""
    client, access = phones
    tokens = {f"{i:02x}" * 16: name for i, name in enumerate(PHONES.values())}
    logs: dict[str, list] = {}
    tasks = []

    async def fake_push(self, token, payload, *, sandbox):
        name = tokens.get(token, "Test iPhone")
        logs[name] = []
        answer = name in ("Phone B", "Phone C")
        delay = 0.05 if name == "Phone B" else 0.5
        tasks.append(
            hass.async_create_task(
                _phone(client, access, payload["call_id"], logs[name], answer=answer, delay=delay)
            )
        )

    p1, p2, p3, p4 = _patches(fake_push)
    with p1, p2, p3, p4:
        result = await hass.services.async_call(
            DOMAIN,
            "ask_question",
            {
                "question": "The AC is on. Turn it off?",
                "answers": [{"id": "yes", "sentences": ["yes [please] [turn it off]"]}],
            },
            blocking=True,
            return_response=True,
        )
        await asyncio.wait_for(asyncio.gather(*tasks), 10)

    # No target: every phone (3 + the one from pairing) was rung.
    assert len(logs) == 4
    assert result["answered_by"] == "assist_satellite.phone_b"
    assert result["id"] == "yes"
    assert "listen" in logs["Phone B"]
    for name in ("Phone A", "Phone C", "Test iPhone"):
        assert logs[name] == ["cancel", ("reason", "answered_elsewhere")], name
    await hass.async_block_till_done()


async def test_target_one_device(hass: HomeAssistant, phones) -> None:
    """Targeting a device only rings that phone."""
    client, access = phones
    pushed = []
    tasks = []

    async def fake_push(self, token, payload, *, sandbox):
        pushed.append(token)
        tasks.append(
            hass.async_create_task(
                _phone(client, access, payload["call_id"], [], answer=True)
            )
        )

    entry = hass.config_entries.async_entries(DOMAIN)[0]
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, "cccccccc-0000-0000-0000-000000000003"), entry.entry_id
    )
    p1, p2, p3, p4 = _patches(fake_push)
    with p1, p2, p3, p4:
        result = await hass.services.async_call(
            DOMAIN,
            "announce",
            {"device_id": device.id, "message": "Hi C"},
            blocking=True,
            return_response=True,
        )
        await asyncio.wait_for(asyncio.gather(*tasks), 10)
    assert pushed == ["02" * 16]
    assert result == {"answered_by": "assist_satellite.phone_c"}


async def test_everyone_mode(hass: HomeAssistant, phones) -> None:
    """Each selected phone is called separately; unanswered ones are reported."""
    client, access = phones
    tokens = {f"{i:02x}" * 16: name for i, name in enumerate(PHONES.values())}
    tasks = []

    async def fake_push(self, token, payload, *, sandbox):
        if tokens[token] == "Phone B":
            # B declines over the socket.
            async def decline():
                ws = await client.ws_connect(
                    f"/api/callback/calls/{payload['call_id']}/ws",
                    headers={"Authorization": f"Bearer {access}"},
                )
                await ws.send_json({"type": "decline"})
                await ws.close()

            tasks.append(hass.async_create_task(decline()))
            return
        tasks.append(
            hass.async_create_task(
                _phone(client, access, payload["call_id"], [], answer=True)
            )
        )

    p1, p2, p3, p4 = _patches(fake_push)
    with p1, p2, p3, p4:
        result = await hass.services.async_call(
            DOMAIN,
            "ask_question",
            {
                "entity_id": ["assist_satellite.phone_a", "assist_satellite.phone_b"],
                "question": "Turn it off?",
                "mode": "everyone",
                "answers": [{"id": "yes", "sentences": ["yes [please] [turn it off]"]}],
            },
            blocking=True,
            return_response=True,
        )
        await asyncio.wait_for(asyncio.gather(*tasks), 10)

    assert result["answered"] == ["assist_satellite.phone_a"]
    assert result["responses"]["assist_satellite.phone_a"]["id"] == "yes"
    assert result["responses"]["assist_satellite.phone_b"]["answered"] is False
    assert "declined" in result["responses"]["assist_satellite.phone_b"]["error"]


async def test_nobody_answers(hass: HomeAssistant, phones) -> None:
    """With mode first and no answer, the response says so instead of failing."""
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    hass.config_entries.async_update_entry(entry, options={"linger": 0, "ring_timeout": 10})
    await hass.async_block_till_done()

    async def fake_push(self, token, payload, *, sandbox):
        pass  # phones never connect

    p1, p2, p3, p4 = _patches(fake_push)
    with (
        p1,
        p2,
        p3,
        p4,
        # Ring for 10 s minus this "grace" = 0.2 s, to keep the test fast.
        patch("custom_components.callback.assist_satellite.CONNECT_GRACE", -9.8),
    ):
        result = await hass.services.async_call(
            DOMAIN,
            "announce",
            {"entity_id": "assist_satellite.phone_a", "message": "hi"},
            blocking=True,
            return_response=True,
        )
    assert result == {"answered_by": None}
    assert not entry.runtime_data.calls


async def test_target_that_is_not_a_phone(hass: HomeAssistant, phones) -> None:
    """Selecting something else is a validation error, not a silent no-op."""
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "announce",
            {"entity_id": "light.kitchen", "message": "hi"},
            blocking=True,
            return_response=True,
        )


async def test_llm_conversation_with_entity_hints(hass: HomeAssistant, phones) -> None:
    """The question and the hinted entities reach the AI agent's prompt."""
    from types import SimpleNamespace

    client, access = phones
    hass.states.async_set(
        "climate.living_room",
        "cool",
        {"friendly_name": "Living room AC", "temperature": 22, "current_temperature": 26},
    )
    prompts: list = []
    tasks = []

    async def fake_push(self, token, payload, *, sandbox):
        if token == "00" * 16:  # Phone A answers
            tasks.append(
                hass.async_create_task(
                    _phone(client, access, payload["call_id"], [], answer=True)
                )
            )

    async def agent_pipeline(hass, *, event_callback, stt_stream, **kwargs):
        prompts.append(kwargs.get("conversation_extra_system_prompt"))
        event_callback(PipelineEvent(PipelineEventType.RUN_START, {}))
        async for _chunk in stt_stream:
            break
        event_callback(
            PipelineEvent(PipelineEventType.STT_END, {"stt_output": {"text": "yes"}})
        )
        event_callback(
            PipelineEvent(
                PipelineEventType.INTENT_END,
                {
                    "intent_output": {
                        "continue_conversation": False,
                        "response": {"speech": {"plain": {"speech": "Done, it's off."}}},
                    }
                },
            )
        )
        event_callback(PipelineEvent(PipelineEventType.RUN_END, {}))

    with (
        patch("custom_components.callback.apns.APNsClient.async_send_voip", fake_push),
        patch.object(CallbackSatellite, "_resolve_announcement_media_id", fake_resolve),
        patch(
            "homeassistant.components.assist_satellite.entity.async_get_pipeline",
            return_value=SimpleNamespace(conversation_engine="conversation.llm"),
        ),
        patch(
            "custom_components.callback.services.async_get_pipeline",
            return_value=SimpleNamespace(conversation_engine="conversation.llm"),
        ),
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            agent_pipeline,
        ),
        patch("homeassistant.components.tts.async_get_stream", return_value=FakeStream()),
    ):
        result = await hass.services.async_call(
            DOMAIN,
            "start_conversation",
            {
                "entity_id": "assist_satellite.phone_a",
                "start_message": "Nobody is home and the living room AC is still on. Should I turn it off?",
                "entities": ["climate.living_room"],
                "preannounce": False,
            },
            blocking=True,
            return_response=True,
        )
        await asyncio.wait_for(asyncio.gather(*tasks), 10)

    assert result == {"answered_by": "assist_satellite.phone_a"}
    prompt = prompts[0]
    assert 'said: "Nobody is home and the living room AC is still on. Should I turn it off?"' in prompt
    assert "- Living room AC (climate.living_room): cool; current_temperature 26, temperature 22" in prompt
    assert "Act on their answer with your tools" in prompt



async def test_ask_question_without_response_variable(
    hass: HomeAssistant, phones
) -> None:
    """ask_question runs without response_variable; every phone rings."""
    client, access = phones
    pushed = []
    tasks = []

    async def fake_push(self, token, payload, *, sandbox):
        pushed.append(token)
        # One phone answers. (Phones answering at the same moment as the
        # others are cancelled leave aiohttp heartbeat timers behind.)
        answer = len(pushed) == 1
        tasks.append(
            hass.async_create_task(
                _phone(client, access, payload["call_id"], [], answer=answer, delay=0.05)
            )
        )

    p1, p2, p3, p4 = _patches(fake_push)
    with p1, p2, p3, p4:
        result = await hass.services.async_call(
            DOMAIN,
            "ask_question",
            {
                "question": "Turn it off?",
                "answers": [{"id": "yes", "sentences": ["yes [please] [turn it off]"]}],
            },
            blocking=True,
        )
        await asyncio.wait_for(asyncio.gather(*tasks), 10)
    assert result is None
    assert len(pushed) == 4
    await hass.async_block_till_done()
