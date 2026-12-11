"""End-to-end: pair a phone by QR code, register it, and call it."""

from __future__ import annotations

import asyncio
import io
import json
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse
import wave

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.components.assist_satellite import AssistSatelliteAnnouncement
from homeassistant.core import Context, HomeAssistant
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component

from custom_components.callback.assist_satellite import CallbackSatellite
from custom_components.callback.const import DOMAIN

EXTERNAL_URL = "https://ha.example.com"
SATELLITE = "assist_satellite.test_iphone"


def _p8() -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def _wav(seconds: float = 0.2) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * int(16000 * seconds))
    return buf.getvalue()


class FakeStream:
    """Stands in for a TTS ResultStream."""

    extension = "wav"

    async def async_stream_result(self):
        yield _wav()


async def fake_resolve(self, message, media_id, preannounce_media_id=None):
    return AssistSatelliteAnnouncement(
        message=message,
        media_id="/api/tts_proxy/x.wav",
        original_media_id="media-source://tts/x",
        tts_token="token",
        media_id_source="tts",
        preannounce_media_id=preannounce_media_id,
    )


async def fake_pipeline(hass, *, event_callback, stt_stream, **kwargs):
    """Consume a little audio and 'recognize' an answer."""
    event_callback(PipelineEvent(PipelineEventType.RUN_START, {}))
    event_callback(PipelineEvent(PipelineEventType.STT_START, {}))
    received = 0
    async for _chunk in stt_stream:
        received += 1
        if received >= 3:
            break
    event_callback(
        PipelineEvent(
            PipelineEventType.STT_END, {"stt_output": {"text": "yes turn it off"}}
        )
    )
    event_callback(PipelineEvent(PipelineEventType.RUN_END, {}))


@pytest.fixture
async def setup(hass: HomeAssistant):
    await async_process_ha_core_config(hass, {"external_url": EXTERNAL_URL})
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "http", {})
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "team_id": "ABCDE12345",
            "key_id": "KEY1234567",
            "bundle_id": "com.example.hacallback",
            "private_key": _p8(),
        },
        # No greeting, so tests below hear exactly their own messages.
        options={"linger": 0, "greeting": ""},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _pair_and_register(hass, entry, hass_admin_user, client) -> str:
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": "button.callback_new_pairing_code"},
        blocking=True,
        context=Context(user_id=hass_admin_user.id),
    )
    payload = entry.runtime_data.pairing.qr_payload
    # The same link is offered as a notification for camera-less devices.
    from homeassistant.components.persistent_notification import _async_get_or_create_notifications

    notes = _async_get_or_create_notifications(hass)
    assert payload in notes["callback_pairing"]["message"]
    parsed = urlparse(payload)
    assert parsed.scheme == "hacallback"
    query = parse_qs(parsed.query)
    assert query["url"] == [EXTERNAL_URL]
    code = query["code"][0]

    body = {"code": code, "client_id": f"{EXTERNAL_URL}/"}
    resp = await client.post("/api/callback/pair", json=body)
    assert resp.status == 200, await resp.text()
    tokens = await resp.json()
    assert tokens["refresh_token"] and tokens["access_token"]

    # Codes are single use, and the notification goes away once used.
    assert "callback_pairing" not in _async_get_or_create_notifications(hass)
    resp = await client.post("/api/callback/pair", json=body)
    assert resp.status == 401

    access = tokens["access_token"]
    resp = await client.post(
        "/api/callback/devices",
        headers={"Authorization": f"Bearer {access}"},
        json={
            "device_id": "11111111-2222-3333-4444-555555555555",
            "name": "Test iPhone",
            "model": "iPhone16,1",
            "app_version": "0.1.0",
            "voip_token": "abcdef0123456789",
            "sandbox": True,
        },
    )
    assert resp.status == 200, await resp.text()
    assert (await resp.json())["created"] is True
    await hass.async_block_till_done()
    assert hass.states.get(SATELLITE) is not None
    return access


async def _phone(
    client, access: str, call_id: str, log: list, infos: list | None = None
) -> None:
    """Behave like the iOS app after the user taps Answer.

    `infos` collects call_info messages (kept out of `log`).
    """
    ws = await client.ws_connect(
        f"/api/callback/calls/{call_id}/ws",
        headers={"Authorization": f"Bearer {access}"},
    )
    await ws.send_json({"type": "log", "message": "audio session active, route=Receiver"})
    await ws.send_json({"type": "ready"})
    audio_bytes = 0
    async for msg in ws:
        if msg.type.name == "BINARY":
            audio_bytes += len(msg.data)
            continue
        if msg.type.name != "TEXT":
            break
        data = json.loads(msg.data)
        if data["type"] == "call_info":
            if infos is not None:
                infos.append(data)
            continue
        if data["type"] in ("stream_mic", "log"):
            continue
        log.append(data["type"])
        if data["type"] == "audio_end":
            log.append(("audio_bytes", audio_bytes))
            await ws.send_json({"type": "played", "id": data["id"]})
        elif data["type"] == "tone":
            await ws.send_json({"type": "played", "id": data["id"]})
        elif data["type"] == "listen":
            for _ in range(5):
                await ws.send_bytes(b"\x00" * 640)
        elif data["type"] == "hangup":
            break
    await ws.close()


async def test_pair_register_and_ask_question(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth
) -> None:
    """The phone is rung, hears the question, answers, and the call ends."""
    entry = setup
    client = await hass_client_no_auth()
    access = await _pair_and_register(hass, entry, hass_admin_user, client)

    log: list = []
    pushes: list = []
    phone_tasks: list = []

    async def fake_push(self, token, payload, *, sandbox):
        pushes.append((token, payload, sandbox))
        phone_tasks.append(
            hass.async_create_task(_phone(client, access, payload["call_id"], log))
        )

    with (
        patch(
            "custom_components.callback.apns.APNsClient.async_send_voip", fake_push
        ),
        patch.object(
            CallbackSatellite, "_resolve_announcement_media_id", fake_resolve
        ),
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            fake_pipeline,
        ),
        patch(
            "homeassistant.components.tts.async_get_stream",
            return_value=FakeStream(),
        ),
    ):
        result = await hass.services.async_call(
            "assist_satellite",
            "ask_question",
            {
                "entity_id": SATELLITE,
                "question": "Nobody is home and the AC is on. Turn it off?",
                "preannounce": True,
                "answers": [
                    {"id": "yes", "sentences": ["yes [please] [turn it off]"]},
                    {"id": "no", "sentences": ["no", "leave it"]},
                ],
            },
            blocking=True,
            return_response=True,
        )
        await asyncio.wait_for(asyncio.gather(*phone_tasks), 10)

    assert result["id"] == "yes"
    assert pushes[0][0] == "abcdef0123456789"
    assert pushes[0][2] is True  # sandbox
    # The home's name (Settings > System > General), and what it's about.
    assert pushes[0][1]["caller"] == hass.config.location_name
    assert pushes[0][1]["subject"] == "Question"
    assert pushes[0][1]["home_id"] == setup.runtime_data.home_id != ""
    assert log[0] == "tone"  # preannounce
    assert "audio_start" in log
    assert ("audio_bytes", 6400) in log  # 0.2 s of 16 kHz 16-bit audio
    assert "listen" in log and "stop_listening" in log
    assert log[-1] == "hangup"
    await hass.async_block_till_done()
    assert hass.states.get(SATELLITE).attributes["in_call"] is False
    assert not entry.runtime_data.calls

    # What happened is kept for the Last call sensor and diagnostics.
    details = entry.runtime_data.devices.get(
        "11111111-2222-3333-4444-555555555555"
    ).last_call_details
    assert details["phone_ready"] is True
    assert details["clips_sent"] == 1
    assert details["items_played"] == 2  # chime + speech
    assert details["playback_timeouts"] == 0
    assert details["audio_bytes_sent"] == 6400
    assert details["mic_bytes_received"] > 0
    assert details["phone_log"] == ["audio session active, route=Receiver"]
    last_call = hass.states.get("sensor.test_iphone_last_call")
    assert last_call.attributes["items_played"] == 2
    assert "phone_log" not in last_call.attributes


async def test_declined_call_raises(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth
) -> None:
    """Declining on the phone fails the action instead of waiting."""
    entry = setup
    client = await hass_client_no_auth()
    access = await _pair_and_register(hass, entry, hass_admin_user, client)

    async def fake_push(self, token, payload, *, sandbox):
        async def decline():
            resp = await client.post(
                f"/api/callback/calls/{payload['call_id']}/decline",
                headers={"Authorization": f"Bearer {access}"},
            )
            assert resp.status == 200

        hass.async_create_task(decline())

    with (
        patch(
            "custom_components.callback.apns.APNsClient.async_send_voip", fake_push
        ),
        patch.object(
            CallbackSatellite, "_resolve_announcement_media_id", fake_resolve
        ),
        pytest.raises(HomeAssistantError, match="declined"),
    ):
        await hass.services.async_call(
            "assist_satellite",
            "announce",
            {"entity_id": SATELLITE, "message": "hello"},
            blocking=True,
        )
    assert not entry.runtime_data.calls


async def test_bad_pairing_code(hass: HomeAssistant, setup, hass_client_no_auth):
    """Wrong codes are rejected."""
    client = await hass_client_no_auth()
    resp = await client.post(
        "/api/callback/pair",
        json={"code": "nope", "client_id": f"{EXTERNAL_URL}/"},
    )
    assert resp.status == 401


async def test_apns_jwt(hass: HomeAssistant) -> None:
    """Provider tokens are ES256 JWTs with the key id in the header."""
    import jwt

    from custom_components.callback.apns import APNsClient

    client = APNsClient(hass, "ABCDE12345", "KEY1234567", _p8(), "com.example.app")
    token = client._provider_token()
    assert jwt.get_unverified_header(token) == {
        "alg": "ES256",
        "kid": "KEY1234567",
        "typ": "JWT",
    }
    assert jwt.decode(token, options={"verify_signature": False})["iss"] == "ABCDE12345"


async def _reconfigure_apple_key(hass: HomeAssistant, private_key: str):
    """A developer switches an App Store set-up to their own Apple key."""
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, "homeassistant", {})
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_local"}
    )
    base = {"team_id": "ABCDE12345", "key_id": "KEY1234567", "bundle_id": "a.b.c"}
    with (
        patch("custom_components.callback.async_setup_entry", return_value=True),
        patch("custom_components.callback.async_unload_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"apns": {**base, "private_key": private_key}, "fcm": {}}
        )
    return entry, result


async def test_own_apple_key_must_be_valid(hass: HomeAssistant) -> None:
    _, result = await _reconfigure_apple_key(hass, "garbage")
    assert result["errors"] == {"private_key": "invalid_key"}


async def test_own_apple_key_is_saved(hass: HomeAssistant) -> None:
    entry, _ = await _reconfigure_apple_key(hass, _p8())
    assert entry.data["team_id"] == "ABCDE12345"


async def test_start_conversation_multi_turn(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth
) -> None:
    """The agent asks a follow-up; the phone keeps listening, then hangs up."""
    from types import SimpleNamespace

    entry = setup
    client = await hass_client_no_auth()
    access = await _pair_and_register(hass, entry, hass_admin_user, client)

    log: list = []
    phone_tasks: list = []
    turns = {"n": 0}

    async def fake_push(self, token, payload, *, sandbox):
        phone_tasks.append(
            hass.async_create_task(_phone(client, access, payload["call_id"], log))
        )

    async def agent_pipeline(hass, *, event_callback, stt_stream, **kwargs):
        turns["n"] += 1
        event_callback(PipelineEvent(PipelineEventType.RUN_START, {}))
        event_callback(PipelineEvent(PipelineEventType.STT_START, {}))
        async for _chunk in stt_stream:
            break
        event_callback(
            PipelineEvent(PipelineEventType.STT_END, {"stt_output": {"text": "hi"}})
        )
        event_callback(
            PipelineEvent(
                PipelineEventType.INTENT_END,
                {
                    "intent_output": {
                        "continue_conversation": turns["n"] == 1,
                        "response": {"speech": {"plain": {"speech": "Anything else?"}}},
                    }
                },
            )
        )
        event_callback(
            PipelineEvent(PipelineEventType.TTS_END, {"tts_output": {"token": "t"}})
        )
        event_callback(PipelineEvent(PipelineEventType.RUN_END, {}))

    with (
        patch(
            "custom_components.callback.apns.APNsClient.async_send_voip", fake_push
        ),
        patch.object(
            CallbackSatellite, "_resolve_announcement_media_id", fake_resolve
        ),
        patch(
            "homeassistant.components.assist_satellite.entity.async_get_pipeline",
            return_value=SimpleNamespace(conversation_engine="conversation.llm"),
        ),
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            agent_pipeline,
        ),
        patch(
            "homeassistant.components.tts.async_get_stream",
            return_value=FakeStream(),
        ),
    ):
        await hass.services.async_call(
            "assist_satellite",
            "start_conversation",
            {"entity_id": SATELLITE, "start_message": "The AC is on.", "preannounce": False},
            blocking=True,
        )
        await asyncio.wait_for(asyncio.gather(*phone_tasks), 10)

    assert turns["n"] == 2
    assert log.count("listen") == 2
    # Announcement plus one spoken reply per turn.
    assert log.count("audio_start") == 3
    assert log[-1] == "hangup"


async def test_config_flow_app_store(hass: HomeAssistant) -> None:
    """Setup asks nothing: it's always for the App Store / Play Store app."""
    assert await async_setup_component(hass, "homeassistant", {})
    with patch("custom_components.callback.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": "user"}
        )
    assert result["type"] == "create_entry"
    assert result["data"] == {}
    with patch("custom_components.callback.async_unload_entry", return_value=True):
        await hass.config_entries.async_remove(result["result"].entry_id)


async def test_ring_via_relay(
    hass: HomeAssistant, hass_admin_user, hass_client_no_auth, aioclient_mock
) -> None:
    """App Store mode: HA posts to the phone's relay; a dead token is dropped."""
    await async_process_ha_core_config(hass, {"external_url": EXTERNAL_URL})
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "http", {})
    entry = MockConfigEntry(domain=DOMAIN, data={}, options={"linger": 0})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.apns is None

    client = await hass_client_no_auth()
    access = await _pair_and_register(hass, entry, hass_admin_user, client)
    device_id = "11111111-2222-3333-4444-555555555555"
    resp = await client.post(
        "/api/callback/devices",
        headers={"Authorization": f"Bearer {access}"},
        json={
            "device_id": device_id,
            "name": "Test iPhone",
            "push_url": "https://relay.example.com/v1/call",
            "relay_token": "v1.sealed",
        },
    )
    assert resp.status == 200

    aioclient_mock.post(
        "https://relay.example.com/v1/call",
        status=410,
        json={"reason": "Unregistered"},
    )
    with (
        patch.object(
            CallbackSatellite, "_resolve_announcement_media_id", fake_resolve
        ),
        pytest.raises(HomeAssistantError, match="Could not ring"),
    ):
        await hass.services.async_call(
            "assist_satellite",
            "announce",
            {"entity_id": SATELLITE, "message": "hello"},
            blocking=True,
        )

    assert aioclient_mock.call_count == 1
    sent = aioclient_mock.mock_calls[0][2]
    assert sent["relay_token"] == "v1.sealed"
    assert len(sent["call_id"]) == 32
    assert sent["ring_timeout"] == 30
    assert entry.runtime_data.devices.get(device_id).relay_token is None
    assert not entry.runtime_data.calls


async def test_registration_rejects_http_push_url(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth
) -> None:
    """Relays must be HTTPS."""
    client = await hass_client_no_auth()
    access = await _pair_and_register(hass, setup, hass_admin_user, client)
    resp = await client.post(
        "/api/callback/devices",
        headers={"Authorization": f"Bearer {access}"},
        json={
            "device_id": "11111111-2222-3333-4444-555555555555",
            "name": "x",
            "push_url": "http://169.254.169.254/latest",
            "relay_token": "v1.x",
        },
    )
    assert resp.status == 400


async def test_pairing_image(hass: HomeAssistant, setup, hass_admin_user) -> None:
    """No code: a plain hint image (not a QR). After pressing: the QR code."""
    from homeassistant.components.image import async_get_image

    image = await async_get_image(hass, "image.callback_pairing_qr_code")
    assert image.content_type == "image/svg+xml"
    assert b"New pairing code" in image.content
    assert b"\\u" not in image.content

    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": "button.callback_new_pairing_code"},
        blocking=True,
        context=Context(user_id=hass_admin_user.id),
    )
    await hass.async_block_till_done()
    image = await async_get_image(hass, "image.callback_pairing_qr_code")
    assert image.content_type == "image/png"
    assert image.content.startswith(b"\x89PNG")


async def test_oauth_redirect(hass: HomeAssistant, setup, hass_client_no_auth) -> None:
    """The OAuth redirect URI forwards code/state to the app, nothing else."""
    from homeassistant.components.auth import indieauth

    client = await hass_client_no_auth()
    resp = await client.get(
        "/api/callback/oauth/redirect",
        params={"code": "abc", "state": "s t&x", "storeToken": "true"},
        allow_redirects=False,
    )
    assert resp.status == 302
    assert resp.headers["Location"] == "hacallback://auth-callback?code=abc&state=s+t%26x"
    assert resp.headers["Cache-Control"] == "no-store"

    resp = await client.get(
        "/api/callback/oauth/redirect",
        params={"error": "access_denied"},
        allow_redirects=False,
    )
    assert resp.headers["Location"] == "hacallback://auth-callback?error=access_denied"

    # Without a code it answers 400: the apps use this to check the
    # integration is installed before opening the sign-in sheet.
    resp = await client.get("/api/callback/oauth/redirect", allow_redirects=False)
    assert resp.status == 400

    # Home Assistant accepts it as redirect_uri for the server's own URL as
    # client_id, without fetching a client page (so it works offline).
    with patch.object(indieauth, "fetch_redirect_uris", side_effect=AssertionError):
        assert await indieauth.verify_redirect_uri(
            hass,
            f"{EXTERNAL_URL}/",
            f"{EXTERNAL_URL}/api/callback/oauth/redirect",
            request_scheme="https",
            request_netloc="ha.example.com",
        )
        for local in ("http://homeassistant.local:8123", "http://192.168.1.10:8123"):
            assert await indieauth.verify_redirect_uri(
                hass,
                f"{local}/",
                f"{local}/api/callback/oauth/redirect",
                request_scheme="http",
                request_netloc=local.split("//")[1],
            )


class FailingStream:
    """A TTS stream whose engine returns no audio (like the cloud error)."""

    extension = "wav"

    async def async_stream_result(self):
        raise HomeAssistantError('No text-to-speech audio from Home Assistant Link for "hi".')
        yield b""  # pragma: no cover


async def test_tts_failure_does_not_ring(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth
) -> None:
    """Speech is made before ringing; if TTS fails the phone is not called."""
    client = await hass_client_no_auth()
    await _pair_and_register(hass, setup, hass_admin_user, client)
    pushes: list = []

    async def fake_push(self, token, payload, *, sandbox):
        pushes.append(payload)

    with (
        patch("custom_components.callback.apns.APNsClient.async_send_voip", fake_push),
        patch.object(CallbackSatellite, "_resolve_announcement_media_id", fake_resolve),
        patch("homeassistant.components.tts.async_get_stream", return_value=FailingStream()),
        pytest.raises(HomeAssistantError, match="The phone was not called"),
    ):
        await hass.services.async_call(
            "assist_satellite",
            "announce",
            {"entity_id": SATELLITE, "message": "hi"},
            blocking=True,
        )
    assert pushes == []
    assert not setup.runtime_data.calls


async def test_app_started_open_call(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth
) -> None:
    """The app calls Home Assistant; the conversation stays open until silence."""
    client = await hass_client_no_auth()
    access = await _pair_and_register(hass, setup, hass_admin_user, client)
    headers = {"Authorization": f"Bearer {access}"}
    device_id = "11111111-2222-3333-4444-555555555555"
    contexts: list = []
    turns = {"n": 0}

    async def assistant(hass, *, event_callback, stt_stream, context, **kwargs):
        turns["n"] += 1
        contexts.append(context)
        event_callback(PipelineEvent(PipelineEventType.RUN_START, {}))
        async for _chunk in stt_stream:
            break
        said = "how many lights are on" if turns["n"] == 1 else ""
        event_callback(PipelineEvent(PipelineEventType.STT_END, {"stt_output": {"text": said}}))
        if said:
            event_callback(
                PipelineEvent(
                    PipelineEventType.INTENT_END,
                    {
                        "intent_output": {
                            "continue_conversation": False,
                            "response": {"speech": {"plain": {"speech": "3 lights are on."}}},
                        }
                    },
                )
            )
            event_callback(PipelineEvent(PipelineEventType.TTS_END, {"tts_output": {"token": "t"}}))
        else:
            event_callback(PipelineEvent(PipelineEventType.ERROR, {"code": "stt-no-text-recognized"}))
        event_callback(PipelineEvent(PipelineEventType.RUN_END, {}))

    log: list = []
    with (
        patch(
            "homeassistant.components.assist_satellite.entity.async_pipeline_from_audio_stream",
            assistant,
        ),
        patch("homeassistant.components.tts.async_get_stream", return_value=FakeStream()),
    ):
        resp = await client.post("/api/callback/calls", headers=headers, json={"device_id": device_id})
        assert resp.status == 201
        call_id = (await resp.json())["call_id"]

        # Only one call at a time.
        resp = await client.post("/api/callback/calls", headers=headers, json={"device_id": device_id})
        assert resp.status == 409

        await asyncio.wait_for(_phone(client, access, call_id, log), 10)
        await hass.async_block_till_done()

    assert turns["n"] == 3  # one question, then two silent turns
    assert log.count("listen") == 3
    assert "audio_start" in log  # the answer was spoken
    assert log[-1] == "hangup"
    assert all(c.user_id == hass_admin_user.id for c in contexts)
    assert not setup.runtime_data.calls

    resp = await client.post("/api/callback/calls", headers=headers, json={"device_id": "nope-nope"})
    assert resp.status == 404


async def test_options_flow(hass: HomeAssistant, setup) -> None:
    """Barge-in and the listen tone can be changed."""
    result = await hass.config_entries.options.async_init(setup.entry_id)
    assert result["type"] == "form"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "caller_name": "Home",
            "ring_timeout": 30,
            "linger": 0,
            "barge_in": False,
            "listen_tone": "never",
        },
    )
    assert result["type"] == "create_entry"
    assert setup.options["greeting"] == ""  # emptied: no greeting
    assert setup.options["barge_in"] is False
    assert setup.options["listen_tone"] == "never"


async def test_test_call_hangs_up_without_lingering(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth
) -> None:
    """The test call ends right after its message, not after the linger time."""
    entry = setup
    client = await hass_client_no_auth()
    access = await _pair_and_register(hass, entry, hass_admin_user, client)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "linger": 600}
    )
    await hass.async_block_till_done()

    log: list = []
    phone_tasks: list = []

    async def fake_push(self, token, payload, *, sandbox):
        phone_tasks.append(
            hass.async_create_task(_phone(client, access, payload["call_id"], log))
        )

    with (
        patch(
            "custom_components.callback.apns.APNsClient.async_send_voip", fake_push
        ),
        patch.object(
            CallbackSatellite, "_resolve_announcement_media_id", fake_resolve
        ),
        patch(
            "homeassistant.components.tts.async_get_stream",
            return_value=FakeStream(),
        ),
    ):
        await hass.services.async_call(
            "button",
            "press",
            {"entity_id": "button.test_iphone_test_call"},
            blocking=True,
        )
        # With a 600 s linger, only an immediate hangup ends the phone's side.
        await asyncio.wait_for(asyncio.gather(*phone_tasks), 5)

    assert "audio_end" in log
    assert log[-1] == "hangup"
    await hass.async_block_till_done()
    assert hass.states.get(SATELLITE).attributes["in_call"] is False
