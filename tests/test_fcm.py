"""Own builds of the Android app: Home Assistant sends FCM pushes itself."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
import pytest
from pytest_homeassistant.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component

from custom_components.callback.assist_satellite import CallbackSatellite
from custom_components.callback.const import DOMAIN
from custom_components.callback.fcm import parse_service_account

from .test_call_flow import EXTERNAL_URL, _p8, _sign_in_and_register, fake_resolve

TOKEN_URL = "https://oauth2.googleapis.com/token"
SEND_URL = "https://fcm.googleapis.com/v1/projects/my-project/messages:send"
DEVICE_ID = "11111111-2222-3333-4444-555555555555"
FCM_TOKEN = "fcm-token_" + "a" * 40
# The paired phone, re-registered as an Android phone (entity ids stay put).
SATELLITE = "assist_satellite.test_iphone"


def _service_account(**changes: Any) -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    account = {
        "type": "service_account",
        "project_id": "my-project",
        "client_email": "push@my-project.iam.gserviceaccount.com",
        "private_key": pem,
        "token_uri": TOKEN_URL,
        **changes,
    }
    return json.dumps(account)


async def _own_keys_flow(
    hass: HomeAssistant, apns: dict[str, Any], fcm: dict[str, Any]
) -> tuple[MockConfigEntry, dict[str, Any]]:
    """A developer switches an App Store set-up to their own keys."""
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, "homeassistant", {})
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_local"}
    )
    with (
        patch("custom_components.callback.async_setup_entry", return_value=True),
        patch("custom_components.callback.async_unload_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"apns": apns, "fcm": fcm}
        )
    return entry, result


async def _set_up(hass: HomeAssistant, data: dict[str, Any]) -> MockConfigEntry:
    await async_process_ha_core_config(hass, {"external_url": EXTERNAL_URL})
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "http", {})
    entry = MockConfigEntry(domain=DOMAIN, data=data, options={"linger": 0})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _register_pixel(hass, entry, hass_admin_user, client) -> None:
    access = await _sign_in_and_register(hass, entry, hass_admin_user, client)
    resp = await client.post(
        "/api/callback/devices",
        headers={"Authorization": f"Bearer {access}"},
        json={
            "device_id": DEVICE_ID,
            "name": "Test Pixel",
            "platform": "android",
            "fcm_token": FCM_TOKEN,
        },
    )
    assert resp.status == 200, await resp.text()


async def _announce(hass: HomeAssistant) -> None:
    assert hass.states.get(SATELLITE), hass.states.async_entity_ids("assist_satellite")
    with patch.object(CallbackSatellite, "_resolve_announcement_media_id", fake_resolve):
        await hass.services.async_call(
            "assist_satellite",
            "announce",
            {"entity_id": SATELLITE, "message": "hello"},
            blocking=True,
        )


def test_service_account_must_have_an_rsa_key() -> None:
    with pytest.raises(ValueError):
        parse_service_account(_service_account(private_key=_p8()))


def test_other_json_is_not_a_service_account() -> None:
    with pytest.raises(ValueError):
        parse_service_account(json.dumps({"type": "authorized_user"}))


async def test_own_keys_with_firebase_only(hass: HomeAssistant) -> None:
    account = _service_account()
    entry, _ = await _own_keys_flow(hass, {}, {"fcm_service_account": account})
    assert entry.data == {"fcm_service_account": account}


async def test_own_keys_reject_a_bad_service_account(hass: HomeAssistant) -> None:
    _, result = await _own_keys_flow(hass, {}, {"fcm_service_account": "{}"})
    assert result["errors"] == {"fcm_service_account": "invalid_service_account"}


async def test_own_keys_need_some_key(hass: HomeAssistant) -> None:
    _, result = await _own_keys_flow(hass, {}, {})
    assert result["errors"] == {"base": "no_keys"}


async def test_reconfigure_keeps_saved_secrets(hass: HomeAssistant) -> None:
    account = _service_account()
    p8 = _p8()
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={"fcm_service_account": account},
    )
    entry.add_to_hass(hass)
    assert await async_setup_component(hass, "homeassistant", {})
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_local"}
    )
    apns = {"team_id": "ABCDE12345", "key_id": "KEY1234567", "bundle_id": "a.b.c", "private_key": p8}
    with (
        patch("custom_components.callback.async_setup_entry", return_value=True),
        patch("custom_components.callback.async_unload_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"apns": apns, "fcm": {}}
        )
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["fcm_service_account"] == account
    assert entry.data["private_key"] == p8.strip()


async def test_no_relay_for_phones_with_firebase(hass: HomeAssistant, hass_client) -> None:
    await _set_up(hass, {"fcm_service_account": _service_account()})
    client = await hass_client()
    body = await (await client.get("/api/callback/devices")).json()
    assert "relay_url" not in body


async def test_registration_keeps_the_fcm_token(
    hass: HomeAssistant, hass_admin_user, hass_client_no_auth
) -> None:
    entry = await _set_up(hass, {"fcm_service_account": _service_account()})
    await _register_pixel(hass, entry, hass_admin_user, await hass_client_no_auth())
    device = entry.runtime_data.devices.get(DEVICE_ID)
    assert device.fcm_token == FCM_TOKEN
    assert device.push_method == "direct"


async def test_ring_sends_a_high_priority_data_message(
    hass: HomeAssistant, hass_admin_user, hass_client_no_auth, aioclient_mock
) -> None:
    entry = await _set_up(hass, {"fcm_service_account": _service_account()})
    await _register_pixel(hass, entry, hass_admin_user, await hass_client_no_auth())
    aioclient_mock.post(TOKEN_URL, json={"access_token": "ya29.x", "expires_in": 3600})
    # Answering is out of scope here: fail the send so the call ends at once.
    aioclient_mock.post(SEND_URL, status=503, json={"error": {"status": "UNAVAILABLE"}})

    with pytest.raises(HomeAssistantError, match="Could not ring"):
        await _announce(hass)

    _, url, sent, headers = aioclient_mock.mock_calls[1]
    assert str(url) == SEND_URL
    assert headers["authorization"] == "Bearer ya29.x"
    message = sent["message"]
    assert message["token"] == FCM_TOKEN
    assert message["android"] == {"priority": "HIGH", "ttl": "0s"}
    assert message["data"]["ring_timeout"] == "30"
    assert len(message["data"]["call_id"]) == 32


async def test_unregistered_token_is_dropped(
    hass: HomeAssistant, hass_admin_user, hass_client_no_auth, aioclient_mock
) -> None:
    entry = await _set_up(hass, {"fcm_service_account": _service_account()})
    await _register_pixel(hass, entry, hass_admin_user, await hass_client_no_auth())
    aioclient_mock.post(TOKEN_URL, json={"access_token": "ya29.x", "expires_in": 3600})
    aioclient_mock.post(
        SEND_URL,
        status=404,
        json={"error": {"status": "NOT_FOUND", "details": [{"errorCode": "UNREGISTERED"}]}},
    )

    with pytest.raises(HomeAssistantError, match="Could not ring"):
        await _announce(hass)

    assert entry.runtime_data.devices.get(DEVICE_ID).fcm_token is None


async def test_android_without_firebase_says_what_to_add(
    hass: HomeAssistant, hass_admin_user, hass_client_no_auth
) -> None:
    apns = {"team_id": "ABCDE12345", "key_id": "KEY1234567", "bundle_id": "a.b.c", "private_key": _p8()}
    entry = await _set_up(hass, apns)
    await _register_pixel(hass, entry, hass_admin_user, await hass_client_no_auth())

    with pytest.raises(HomeAssistantError, match="Firebase service account"):
        await _announce(hass)
