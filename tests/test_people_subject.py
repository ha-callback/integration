"""Calls carry the home's name and a subject; people pick phones by user;
the app can rename its phone and change its entity id."""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from custom_components.callback.assist_satellite import CallbackSatellite
from custom_components.callback.data import default_subject, home_name

from .test_call_flow import (
    SATELLITE,
    FakeStream,
    _sign_in_and_register,
    _phone,
    fake_resolve,
    setup,  # noqa: F401  (fixture)
)

DEVICE_ID = "11111111-2222-3333-4444-555555555555"


async def _announce(hass, client, access, **data) -> list[dict]:
    """Run callback.announce against a simulated phone; return the pushes."""
    pushes: list[dict] = []
    tasks = []

    async def fake_push(self, token, payload, *, sandbox):
        pushes.append(payload)
        tasks.append(hass.async_create_task(_phone(client, access, payload["call_id"], [])))

    with (
        patch("custom_components.callback.apns.APNsClient.async_send_voip", fake_push),
        patch.object(CallbackSatellite, "_resolve_announcement_media_id", fake_resolve),
        patch("homeassistant.components.tts.async_get_stream", return_value=FakeStream()),
    ):
        await hass.services.async_call(
            "callback",
            "announce",
            {"message": "Washing is done.", "preannounce": False, **data},
            blocking=True,
        )
        await asyncio.wait_for(asyncio.gather(*tasks), 10)
    return pushes


async def test_home_name_and_default_subject(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth  # noqa: F811
) -> None:
    client = await hass_client_no_auth()
    access = await _sign_in_and_register(hass, setup, hass_admin_user, client)
    hass.config.location_name = "Sunny Villa"

    pushes = await _announce(hass, client, access, entity_id=SATELLITE)

    assert pushes[0]["caller"] == "Sunny Villa"
    assert pushes[0]["subject"] == "Notification"
    assert pushes[0]["home_id"] == setup.runtime_data.home_id


async def test_subject_and_home_name_overrides(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth  # noqa: F811
) -> None:
    client = await hass_client_no_auth()
    access = await _sign_in_and_register(hass, setup, hass_admin_user, client)
    hass.config_entries.async_update_entry(
        setup, options={**setup.options, "caller_name": "The Beach House"}
    )
    await hass.async_block_till_done()

    pushes = await _announce(hass, client, access, subject="Laundry")

    assert pushes[0]["caller"] == "The Beach House"
    assert pushes[0]["subject"] == "Laundry"


def test_home_name_falls_back_to_location_name(hass: HomeAssistant) -> None:
    hass.config.location_name = "Sunny Villa"
    assert home_name(hass, {}) == "Sunny Villa"
    assert home_name(hass, {"caller_name": ""}) == "Sunny Villa"
    # The default before 0.17 counts as not set.
    assert home_name(hass, {"caller_name": "Home Assistant"}) == "Sunny Villa"
    assert home_name(hass, {"caller_name": " Beach "}) == "Beach"


def test_default_subjects() -> None:
    assert default_subject("callback.announce") == "Notification"
    assert default_subject("assist_satellite.ask_question") == "Question"
    assert default_subject("callback.start_conversation") == "Conversation with AI"
    assert default_subject("test_call") == "Test call"
    assert default_subject("app") is None
    assert default_subject(None) is None


async def test_people_call_their_phones(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth  # noqa: F811
) -> None:
    """The phone signed in as Alex's user is rung for person.alex."""
    client = await hass_client_no_auth()
    access = await _sign_in_and_register(hass, setup, hass_admin_user, client)
    hass.states.async_set("person.alex", "home", {"user_id": hass_admin_user.id})
    hass.states.async_set("person.sam", "home", {"user_id": "someone-else"})
    hass.states.async_set("person.guest", "home", {"friendly_name": "Guest"})

    assert len(await _announce(hass, client, access, people=["person.alex"])) == 1

    with pytest.raises(ServiceValidationError, match="None of the selected"):
        await _announce(hass, client, access, people=["person.sam"])
    with pytest.raises(ServiceValidationError, match="Guest has no Home Assistant user"):
        await _announce(hass, client, access, people=["person.guest"])


async def test_devices_list_names_the_home_and_user(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth  # noqa: F811
) -> None:
    client = await hass_client_no_auth()
    access = await _sign_in_and_register(hass, setup, hass_admin_user, client)
    hass.config.location_name = "Sunny Villa"

    resp = await client.get(
        "/api/callback/devices", headers={"Authorization": f"Bearer {access}"}
    )
    body = await resp.json()

    assert body["home_id"] == setup.runtime_data.home_id
    assert body["home_name"] == "Sunny Villa"
    assert body["user_name"] == hass_admin_user.name


async def test_rename_phone_and_entity_id(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth  # noqa: F811
) -> None:
    client = await hass_client_no_auth()
    access = await _sign_in_and_register(hass, setup, hass_admin_user, client)
    headers = {"Authorization": f"Bearer {access}"}
    url = f"/api/callback/devices/{DEVICE_ID}"

    resp = await client.patch(
        url, headers=headers, json={"name": "Kitchen iPad", "entity_id": "assist_satellite.kitchen"}
    )
    assert resp.status == 200, await resp.text()
    assert await resp.json() == {
        "device_id": DEVICE_ID,
        "name": "Kitchen iPad",
        "entity_id": "assist_satellite.kitchen",
    }
    assert setup.runtime_data.devices.get(DEVICE_ID).name == "Kitchen iPad"
    assert er.async_get(hass).async_get("assist_satellite.kitchen") is not None

    for bad in ("light.kitchen", "assist_satellite.Not Valid"):
        resp = await client.patch(url, headers=headers, json={"entity_id": bad})
        assert resp.status == 400, bad

    hass.states.async_set("assist_satellite.taken", "idle")
    er.async_get(hass).async_get_or_create(
        "assist_satellite", "other", "x", suggested_object_id="taken"
    )
    resp = await client.patch(url, headers=headers, json={"entity_id": "assist_satellite.taken"})
    assert resp.status == 409

    resp = await client.patch(
        "/api/callback/devices/unknown-device", headers=headers, json={"name": "x"}
    )
    assert resp.status == 404
