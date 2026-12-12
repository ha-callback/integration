"""Device details, diagnostic sensors, relay connectivity and diagnostics."""

from __future__ import annotations

import json

from pytest_homeassistant.components.diagnostics import (
    get_diagnostics_for_config_entry,
    get_diagnostics_for_device,
)

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from custom_components.callback.const import DOMAIN

from .test_call_flow import _sign_in_and_register, setup  # noqa: F401

DEVICE_ID = "11111111-2222-3333-4444-555555555555"


async def _register(client, access, **extra) -> None:
    resp = await client.post(
        "/api/callback/devices",
        headers={"Authorization": f"Bearer {access}"},
        json={
            "device_id": DEVICE_ID,
            "name": "Test iPhone",
            "platform": "ios",
            "manufacturer": "Apple",
            "model": "iPhone",
            "model_id": "iPhone16,1",
            "os_version": "iOS 26.1",
            "app_version": "0.3.0",
            **extra,
        },
    )
    assert resp.status == 200, await resp.text()


async def test_device_details_and_sensors(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth  # noqa: F811
) -> None:
    """The device page shows the phone; diagnostic sensors show push state."""
    entry = setup
    client = await hass_client_no_auth()
    access = await _sign_in_and_register(hass, entry, hass_admin_user, client)
    await _register(client, access, voip_token="abcdef0123456789", sandbox=True)
    await hass.async_block_till_done()

    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, DEVICE_ID), entry.entry_id
    )
    assert device.manufacturer == "Apple"
    assert device.model == "iPhone"
    assert device.model_id == "iPhone16,1"
    assert device.sw_version == "iOS 26.1, Callback 0.3.0"

    push = hass.states.get("sensor.test_iphone_push")
    assert push.state == "direct"
    assert push.attributes["apns_environment"] == "sandbox"
    assert push.attributes["token_provided"] is True
    assert push.attributes["registered_at"]
    assert hass.states.get("sensor.test_iphone_last_call").state == "unknown"

    # Own build: identifiers of the APNs key are shown, the key never is.
    mode = hass.states.get("sensor.callback_push_mode")
    assert mode.state == "own_build"
    assert mode.attributes["team_id"] == "ABCDE12345"
    assert mode.attributes["key_id"] == "KEY1234567"
    assert mode.attributes["bundle_id"] == "com.example.hacallback"
    assert "private_key" not in mode.attributes

    # No relay in use yet: shown as disconnected, with the reason.
    relay = hass.states.get("binary_sensor.callback_push_relay")
    assert relay.state == "off"
    assert relay.attributes["error"] == "No phone uses a push relay"

    # A call result updates the last-call sensor.
    entry.runtime_data.devices.async_record_call(DEVICE_ID, "declined")
    await hass.async_block_till_done()
    last = hass.states.get("sensor.test_iphone_last_call")
    assert last.state != "unknown"
    assert last.attributes["result"] == "declined"

    # Re-registering keeps the call history.
    await _register(client, access, voip_token="abcdef0123456789", os_version="iOS 26.2")
    await hass.async_block_till_done()
    assert hass.states.get("sensor.test_iphone_last_call").attributes["result"] == "declined"
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, DEVICE_ID), entry.entry_id
    )
    assert device.sw_version == "iOS 26.2, Callback 0.3.0"


async def test_relay_connectivity(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth, aioclient_mock  # noqa: F811
) -> None:
    """The relay sensor checks /healthz of the relays the phones use."""
    entry = setup
    client = await hass_client_no_auth()
    access = await _sign_in_and_register(hass, entry, hass_admin_user, client)

    aioclient_mock.get("https://relay.example.com/healthz", status=503)
    await _register(
        client, access, push_url="https://relay.example.com/v1/call", relay_token="v1.x"
    )
    await hass.async_block_till_done()
    relay = hass.states.get("binary_sensor.callback_push_relay")
    assert relay.state == "off"
    assert relay.attributes["relays"] == ["https://relay.example.com"]
    assert "HTTP 503" in relay.attributes["error"]
    assert hass.states.get("sensor.test_iphone_push").state == "relay"

    aioclient_mock.clear_requests()
    aioclient_mock.get("https://relay.example.com/healthz", text="ok")
    await entry.runtime_data.relays.async_refresh()
    await hass.async_block_till_done()
    relay = hass.states.get("binary_sensor.callback_push_relay")
    assert relay.state == "on"
    assert relay.attributes["error"] is None


async def test_diagnostics_redact_secrets(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth, hass_client  # noqa: F811
) -> None:
    """Diagnostics show the setup and phones without secrets."""
    entry = setup
    client = await hass_client_no_auth()
    access = await _sign_in_and_register(hass, entry, hass_admin_user, client)
    await _register(client, access, voip_token="abcdef0123456789")
    await hass.async_block_till_done()

    diag = await get_diagnostics_for_config_entry(hass, hass_client, entry)
    assert diag["mode"] == "own_build"
    assert diag["config"]["team_id"] == "ABCDE12345"
    assert diag["config"]["private_key"] == "**REDACTED**"
    assert diag["private_key_provided"] is True
    phone = diag["phones"][0]
    assert phone["model_id"] == "iPhone16,1"
    assert phone["os_version"] == "iOS 26.1"
    assert phone["voip_token"] == "**REDACTED**"
    assert phone["push_method"] == "direct"
    assert phone["push_token_provided"] is True
    assert phone["voip_token_provided"] is True
    assert phone["relay_token_provided"] is False
    dumped = json.dumps(diag)
    assert "BEGIN PRIVATE KEY" not in dumped
    assert "abcdef0123456789" not in dumped

    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, DEVICE_ID), entry.entry_id
    )
    diag = await get_diagnostics_for_device(hass, hass_client, entry, device)
    assert diag["phone"]["model"] == "iPhone"
    assert "abcdef0123456789" not in json.dumps(diag)
