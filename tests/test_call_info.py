"""The phone is told why it was called and which assistant answers."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import patch

import pytest

from homeassistant.core import HomeAssistant

from custom_components.callback.assist_satellite import CallbackSatellite
from custom_components.callback.call import CALL_TRIGGER

from .test_call_flow import (
    SATELLITE,
    FakeStream,
    _sign_in_and_register,
    _phone,
    fake_resolve,
    setup,  # noqa: F401  (fixture)
)


@pytest.fixture
async def answering_phone(hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth):  # noqa: F811
    """Answers every call; returns the call_info messages it received."""
    client = await hass_client_no_auth()
    access = await _sign_in_and_register(hass, setup, hass_admin_user, client)
    infos: list[dict[str, Any]] = []
    tasks: list[asyncio.Task] = []

    async def fake_push(self, token, payload, *, sandbox):
        tasks.append(
            hass.async_create_task(_phone(client, access, payload["call_id"], [], infos))
        )

    with (
        patch("custom_components.callback.apns.APNsClient.async_send_voip", fake_push),
        patch.object(CallbackSatellite, "_resolve_announcement_media_id", fake_resolve),
        patch("homeassistant.components.tts.async_get_stream", return_value=FakeStream()),
    ):
        yield infos, tasks


async def _call(hass: HomeAssistant, phone, domain: str, service: str, data: dict) -> dict:
    infos, tasks = phone
    await hass.services.async_call(domain, service, data, blocking=True)
    await asyncio.wait_for(asyncio.gather(*tasks), 5)
    assert len(infos) == 1
    return infos[0]


async def test_names_assist_satellite_announce(hass: HomeAssistant, answering_phone) -> None:
    info = await _call(
        hass, answering_phone, "assist_satellite", "announce",
        {"entity_id": SATELLITE, "message": "Hello", "preannounce": False},
    )

    assert info["trigger"] == "assist_satellite.announce"


async def test_names_callback_announce(hass: HomeAssistant, answering_phone) -> None:
    info = await _call(
        hass, answering_phone, "callback", "announce",
        {"entity_id": SATELLITE, "message": "Hello", "preannounce": False},
    )

    assert info["trigger"] == "callback.announce"


async def test_names_test_call(hass: HomeAssistant, answering_phone) -> None:
    info = await _call(
        hass, answering_phone, "button", "press", {"entity_id": "button.test_iphone_test_call"}
    )

    assert info["trigger"] == "test_call"


async def test_describes_assistant(hass: HomeAssistant, answering_phone) -> None:
    info = await _call(
        hass, answering_phone, "assist_satellite", "announce",
        {"entity_id": SATELLITE, "message": "Hello", "preannounce": False},
    )

    assistant = info["assistant"]
    assert assistant["name"]
    assert assistant["language"]
    assert set(assistant) == {
        "name", "language", "conversation_agent", "speech_to_text", "text_to_speech"
    }


async def test_trigger_does_not_outlive_its_action(hass: HomeAssistant, answering_phone) -> None:
    await _call(
        hass, answering_phone, "callback", "announce",
        {"entity_id": SATELLITE, "message": "Hello", "preannounce": False},
    )

    assert CALL_TRIGGER.get() is None
