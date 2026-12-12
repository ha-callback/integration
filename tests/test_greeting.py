"""The greeting at the start of every call."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.core import HomeAssistant

from custom_components.callback.assist_satellite import CallbackSatellite

from .test_call_flow import (
    SATELLITE,
    FakeStream,
    _sign_in_and_register,
    _phone,
    fake_resolve,
    setup,  # noqa: F401  (fixture)
)

DEVICE_ID = "11111111-2222-3333-4444-555555555555"


def _said(texts: list[str]):
    turns = iter(texts)

    async def pipeline(hass, *, event_callback, stt_stream, **kwargs):
        event_callback(PipelineEvent(PipelineEventType.RUN_START, {}))
        async for _chunk in stt_stream:
            break
        if text := next(turns, ""):
            event_callback(PipelineEvent(PipelineEventType.STT_END, {"stt_output": {"text": text}}))
        event_callback(PipelineEvent(PipelineEventType.RUN_END, {}))

    return pipeline


async def _set_greeting(hass, entry, greeting: str) -> None:
    hass.config_entries.async_update_entry(entry, options={**entry.options, "greeting": greeting})
    await hass.async_block_till_done()


async def test_greeting_once_per_call(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth  # noqa: F811
) -> None:
    """'Hi.' first (after the chime), and not again for the confirmation."""
    client = await hass_client_no_auth()
    access = await _sign_in_and_register(hass, setup, hass_admin_user, client)
    await _set_greeting(hass, setup, "Hi.")
    spoken: list[str] = []
    log: list = []
    tasks = []

    async def resolve(self, message, media_id, preannounce_media_id=None):
        spoken.append(message)
        return await fake_resolve(self, message, media_id, preannounce_media_id)

    async def fake_push(self, token, payload, *, sandbox):
        tasks.append(hass.async_create_task(_phone(client, access, payload["call_id"], log)))

    with (
        patch("custom_components.callback.apns.APNsClient.async_send_voip", fake_push),
        patch.object(CallbackSatellite, "_resolve_announcement_media_id", resolve),
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            _said(["yes"]),
        ),
        patch("homeassistant.components.tts.async_get_stream", return_value=FakeStream()),
    ):
        result = await hass.services.async_call(
            "callback",
            "ask_question",
            {
                "entity_id": SATELLITE,
                "question": "Should I turn it off?",
                "preannounce": True,
                "answers": [{"id": "yes", "sentences": ["yes"], "response": "OK."}],
            },
            blocking=True,
            return_response=True,
        )
        await asyncio.wait_for(asyncio.gather(*tasks), 10)

    assert result["id"] == "yes"
    # The question's text is made first (to fail before ringing), then the
    # greeting; on the call: chime, "Hi.", question, then "OK." (no 2nd hi).
    assert sorted(spoken[:2]) == sorted(["Should I turn it off?", "Hi."])
    assert spoken[2:] == ["OK."]
    assert log[0] == "tone"
    assert log.count("audio_start") == 3  # greeting, question, "OK."


async def test_app_call_starts_with_greeting(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth  # noqa: F811
) -> None:
    """Talk to Home Assistant: the greeting (a template here), then listening."""
    client = await hass_client_no_auth()
    access = await _sign_in_and_register(hass, setup, hass_admin_user, client)
    await _set_greeting(hass, setup, "{{ 'Hello' }} there.")
    spoken: list[str] = []
    log: list = []

    async def resolve(self, message, media_id, preannounce_media_id=None):
        spoken.append(message)
        return await fake_resolve(self, message, media_id, preannounce_media_id)

    with (
        patch.object(CallbackSatellite, "_resolve_announcement_media_id", resolve),
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            _said([]),
        ),
        patch("homeassistant.components.tts.async_get_stream", return_value=FakeStream()),
    ):
        resp = await client.post(
            "/api/callback/calls",
            headers={"Authorization": f"Bearer {access}"},
            json={"device_id": DEVICE_ID},
        )
        call_id = (await resp.json())["call_id"]
        await asyncio.wait_for(_phone(client, access, call_id, log), 10)
        await hass.async_block_till_done()

    assert spoken == ["Hello there."]
    assert log.index("audio_start") < log.index("listen")


async def test_no_or_broken_greeting(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth  # noqa: F811
) -> None:
    """Empty means none; a broken template is skipped, the call goes ahead."""
    client = await hass_client_no_auth()
    access = await _sign_in_and_register(hass, setup, hass_admin_user, client)

    for greeting in ("", "{{ broken"):
        await _set_greeting(hass, setup, greeting)
        spoken: list[str] = []
        tasks = []

        async def resolve(self, message, media_id, preannounce_media_id=None, spoken=spoken):
            spoken.append(message)
            return await fake_resolve(self, message, media_id, preannounce_media_id)

        async def fake_push(self, token, payload, *, sandbox, tasks=tasks):
            tasks.append(hass.async_create_task(_phone(client, access, payload["call_id"], [])))

        with (
            patch("custom_components.callback.apns.APNsClient.async_send_voip", fake_push),
            patch.object(CallbackSatellite, "_resolve_announcement_media_id", resolve),
            patch("homeassistant.components.tts.async_get_stream", return_value=FakeStream()),
        ):
            await hass.services.async_call(
                "assist_satellite",
                "announce",
                {"entity_id": SATELLITE, "message": "Washing is done.", "preannounce": False},
                blocking=True,
            )
            await asyncio.wait_for(asyncio.gather(*tasks), 10)
        assert spoken == ["Washing is done."], greeting
