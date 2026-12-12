"""Streaming replies, barge-in (interrupting) and the listen tone option."""

from __future__ import annotations

import asyncio
import io
import json
from types import SimpleNamespace
from unittest.mock import patch
import wave

from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.core import HomeAssistant

from custom_components.callback.assist_satellite import CallbackSatellite
from custom_components.callback.audio import SpeechDetector

from .test_call_flow import (
    SATELLITE,
    FakeStream,
    _sign_in_and_register,
    fake_resolve,
    setup,  # noqa: F401  (fixture)
)

SPEECH = b"\x01\x02" * 160  # 10 ms of "speech" (see is_speech below)
SILENCE = b"\x00\x00" * 160


def fake_is_speech(self, frame: bytes) -> bool:
    """Non-zero audio counts as speech (the real VAD needs real voices)."""
    return any(frame)


async def _duplex_phone(client, access, call_id, messages, script):
    """A phone that streams its microphone (stream_mic) and runs `script`.

    script(ws, msg) is called for each JSON message and may send audio.
    """
    ws = await client.ws_connect(
        f"/api/callback/calls/{call_id}/ws",
        headers={"Authorization": f"Bearer {access}"},
    )
    await ws.send_json({"type": "ready"})
    async for msg in ws:
        if msg.type.name == "BINARY":
            messages.append(("binary", len(msg.data)))
            continue
        if msg.type.name != "TEXT":
            break
        data = json.loads(msg.data)
        messages.append(data)
        await script(ws, data)
        if data["type"] == "hangup":
            break
    await ws.close()


async def test_barge_in_during_question(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth  # noqa: F811
) -> None:
    """Talking over the question stops it and starts the caller's turn."""
    client = await hass_client_no_auth()
    access = await _sign_in_and_register(hass, setup, hass_admin_user, client)
    # Most sensitive: 0.3 s of speech, 0.4 s after the question starts.
    hass.config_entries.async_update_entry(
        setup, options={**setup.options, "barge_in_sensitivity": 5}
    )
    await hass.async_block_till_done()
    messages: list = []
    tasks = []
    heard: list[bytes] = []

    async def script(ws, msg):
        if msg["type"] == "audio_end":
            # Don't confirm playback: the question is still playing. Start
            # talking after the hold-off (silence first, then 0.4 s of speech).
            for _ in range(50):
                await ws.send_bytes(SILENCE)
            await asyncio.sleep(0.45)
            for _ in range(40):
                await ws.send_bytes(SPEECH)

    async def fake_push(self, token, payload, *, sandbox):
        tasks.append(
            hass.async_create_task(
                _duplex_phone(client, access, payload["call_id"], messages, script)
            )
        )

    async def pipeline(hass, *, event_callback, stt_stream, **kwargs):
        event_callback(PipelineEvent(PipelineEventType.RUN_START, {}))
        async for chunk in stt_stream:
            heard.append(chunk)
            if len(heard) >= 60:
                break
        event_callback(PipelineEvent(PipelineEventType.STT_END, {"stt_output": {"text": "yes"}}))
        event_callback(PipelineEvent(PipelineEventType.RUN_END, {}))

    with (
        patch("custom_components.callback.apns.APNsClient.async_send_voip", fake_push),
        patch.object(CallbackSatellite, "_resolve_announcement_media_id", fake_resolve),
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            pipeline,
        ),
        patch("homeassistant.components.tts.async_get_stream", return_value=FakeStream()),
        patch.object(SpeechDetector, "is_speech", fake_is_speech),
    ):
        result = await hass.services.async_call(
            "callback",
            "ask_question",
            {
                "entity_id": SATELLITE,
                "question": "Should I turn it off?",
                "preannounce": False,
                "confirm": False,
                "answers": [{"id": "yes", "sentences": ["yes"]}],
            },
            blocking=True,
            return_response=True,
        )
        await asyncio.wait_for(asyncio.gather(*tasks), 10)
        await hass.async_block_till_done()

    assert result["id"] == "yes"
    types = [m["type"] if isinstance(m, dict) else m[0] for m in messages]
    assert "stream_mic" in types
    stop = types.index("stop_playback")
    listen = types.index("listen")
    assert stop < listen
    assert messages[listen]["tone"] is False  # they're already talking
    # Speech-to-text got the 0.6 s kept from before "listen": the silence
    # before, then the 0.3 s of speech that triggered the barge-in.
    assert len(heard) == 60
    assert sum(1 for chunk in heard if any(chunk)) == 30
    assert all(any(chunk) for chunk in heard[30:])
    details = setup.runtime_data.devices.get(
        "11111111-2222-3333-4444-555555555555"
    ).last_call_details
    assert details["barge_ins"] == 1


class SlowStream:
    """TTS that won't finish until the phone has received the first piece."""

    extension = "wav"

    def __init__(self, first_piece_received: asyncio.Event) -> None:
        self._received = first_piece_received

    async def async_stream_result(self):
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\x01\x00" * 1600)  # 0.1 s
        data = buf.getvalue()
        yield data[:44]  # header
        yield data[44:]  # first piece
        await asyncio.wait_for(self._received.wait(), 5)
        yield b"\x02\x00" * 1600  # second piece, only after the first was heard


async def test_reply_streams_while_generated(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth  # noqa: F811
) -> None:
    """An AI reply is played as it's produced (intent-progress), not after."""
    client = await hass_client_no_auth()
    access = await _sign_in_and_register(hass, setup, hass_admin_user, client)
    messages: list = []
    tasks = []
    first_piece = asyncio.Event()
    turns = {"n": 0}

    async def script(ws, msg):
        if msg["type"] == "audio_end":
            await ws.send_json({"type": "played", "id": msg["id"]})
        elif msg["type"] == "listen" and turns["n"] < 2:
            for _ in range(5):
                await ws.send_bytes(SPEECH)

    async def watch_binary(ws_task):
        while not first_piece.is_set():
            if sum(1 for m in messages if isinstance(m, tuple)) >= 2:
                first_piece.set()
            await asyncio.sleep(0.01)

    async def fake_push(self, token, payload, *, sandbox):
        tasks.append(
            hass.async_create_task(
                _duplex_phone(client, access, payload["call_id"], messages, script)
            )
        )

    async def pipeline(hass, *, event_callback, stt_stream, **kwargs):
        turns["n"] += 1
        event_callback(
            PipelineEvent(PipelineEventType.RUN_START, {"tts_output": {"token": "reply"}})
        )
        async for _chunk in stt_stream:
            break
        event_callback(PipelineEvent(PipelineEventType.STT_END, {"stt_output": {"text": "hi"}}))
        # An AI agent's reply starts streaming into TTS before it's complete.
        event_callback(PipelineEvent(PipelineEventType.INTENT_PROGRESS, {"tts_start_streaming": True}))
        event_callback(
            PipelineEvent(
                PipelineEventType.INTENT_END,
                {"intent_output": {"continue_conversation": False}},
            )
        )
        event_callback(PipelineEvent(PipelineEventType.TTS_END, {"tts_output": {"token": "reply"}}))
        event_callback(PipelineEvent(PipelineEventType.RUN_END, {}))

    def get_stream(hass, token):
        return SlowStream(first_piece) if token == "reply" else FakeStream()

    with (
        patch("custom_components.callback.apns.APNsClient.async_send_voip", fake_push),
        patch.object(CallbackSatellite, "_resolve_announcement_media_id", fake_resolve),
        patch(
            "homeassistant.components.assist_satellite.entity.async_get_pipeline",
            return_value=SimpleNamespace(conversation_engine="conversation.llm"),
        ),
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            pipeline,
        ),
        patch("homeassistant.components.tts.async_get_stream", get_stream),
    ):
        watcher = hass.async_create_task(watch_binary(None))
        await hass.services.async_call(
            "assist_satellite",
            "start_conversation",
            {"entity_id": SATELLITE, "start_message": "Hello", "preannounce": False},
            blocking=True,
        )
        await asyncio.wait_for(asyncio.gather(*tasks), 10)
        watcher.cancel()

    # The reply arrived in pieces (it would deadlock if we waited for all of it).
    assert first_piece.is_set()
    audio_starts = [m for m in messages if isinstance(m, dict) and m["type"] == "audio_start"]
    assert len(audio_starts) == 2  # greeting + reply
    assert messages[-1]["type"] == "hangup"


async def test_listen_tone_policy(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth  # noqa: F811
) -> None:
    """'first' beeps only on the first turn of a call; 'never' never does."""
    client = await hass_client_no_auth()
    access = await _sign_in_and_register(hass, setup, hass_admin_user, client)
    headers = {"Authorization": f"Bearer {access}"}

    async def run(policy: str) -> list[bool]:
        hass.config_entries.async_update_entry(
            setup, options={**setup.options, "listen_tone": policy}
        )
        await hass.async_block_till_done()
        messages: list = []
        turns = {"n": 0}

        async def script(ws, msg):
            if msg["type"] in ("audio_end", "tone"):
                await ws.send_json({"type": "played", "id": msg["id"]})
            elif msg["type"] == "listen":
                for _ in range(3):
                    await ws.send_bytes(SPEECH)

        async def pipeline(hass, *, event_callback, stt_stream, **kwargs):
            turns["n"] += 1
            event_callback(PipelineEvent(PipelineEventType.RUN_START, {}))
            async for _chunk in stt_stream:
                break
            text = "lights" if turns["n"] <= 2 else ""
            event_callback(PipelineEvent(PipelineEventType.STT_END, {"stt_output": {"text": text}}))
            event_callback(PipelineEvent(PipelineEventType.RUN_END, {}))

        with patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            pipeline,
        ):
            resp = await client.post(
                "/api/callback/calls",
                headers=headers,
                json={"device_id": "11111111-2222-3333-4444-555555555555"},
            )
            call_id = (await resp.json())["call_id"]
            await asyncio.wait_for(_duplex_phone(client, access, call_id, messages, script), 10)
            await hass.async_block_till_done()
        return [m["tone"] for m in messages if isinstance(m, dict) and m["type"] == "listen"]

    assert await run("first") == [True, False, False, False]
    assert await run("never") == [False, False, False, False]


def test_no_barge_in_when_not_playing() -> None:
    """Speech while nothing plays (or within the hold-off) doesn't interrupt."""
    from custom_components.callback.call import CallSession

    hass = SimpleNamespace(loop=asyncio.new_event_loop())
    call = CallSession(hass, "c", "d", barge_in=True)  # type: ignore[arg-type]
    call.expect_reply = True
    with patch.object(SpeechDetector, "is_speech", fake_is_speech):
        for _ in range(60):
            call._on_mic_audio(SPEECH)  # noqa: SLF001
    assert call.stats["barge_ins"] == 0
    assert not call.barged_in
    hass.loop.close()


def test_sensitivity_levels() -> None:
    """Lower sensitivity needs more speech, later, before it interrupts."""
    from custom_components.callback.call import CallSession

    hass = SimpleNamespace(loop=asyncio.new_event_loop())

    def frames_to_interrupt(level: int) -> int:
        call = CallSession(hass, "c", "d", barge_in=True, barge_in_sensitivity=level)  # type: ignore[arg-type]
        call.expect_reply = True
        call._playing[1] = 0.0  # noqa: SLF001  (playing for a long time)
        hit: list[bool] = []
        with (
            patch.object(SpeechDetector, "is_speech", fake_is_speech),
            patch.object(CallSession, "_async_barge_in", lambda self: hit.append(True)),
        ):
            for n in range(1, 200):
                call._on_mic_audio(SPEECH)  # noqa: SLF001
                if hit:
                    return n
        return 0

    assert frames_to_interrupt(5) == 30
    assert frames_to_interrupt(2) == 70  # the default
    assert frames_to_interrupt(1) == 100
    assert frames_to_interrupt(99) == 30  # clamped
    hass.loop.close()
