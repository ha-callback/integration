"""The app learns its phone's satellite entity id, to show in Profile."""

from __future__ import annotations

from homeassistant.core import HomeAssistant

from .test_call_flow import (
    SATELLITE,
    _sign_in_and_register,
    setup,  # noqa: F401  (fixture)
)

NEW_PHONE = "99999999-0000-0000-0000-000000000009"


async def _signed_in(hass, setup, hass_admin_user, hass_client_no_auth):  # noqa: F811
    client = await hass_client_no_auth()
    access = await _sign_in_and_register(hass, setup, hass_admin_user, client)
    return client, {"Authorization": f"Bearer {access}"}


async def test_registering_new_phone_returns_entity_id(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth  # noqa: F811
) -> None:
    client, headers = await _signed_in(hass, setup, hass_admin_user, hass_client_no_auth)

    resp = await client.post(
        "/api/callback/devices",
        headers=headers,
        json={"device_id": NEW_PHONE, "name": "Kitchen iPad"},
    )

    body = await resp.json()
    assert body["created"] is True
    assert body["entity_id"] == "assist_satellite.kitchen_ipad"


async def test_device_list_includes_entity_id(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth  # noqa: F811
) -> None:
    client, headers = await _signed_in(hass, setup, hass_admin_user, hass_client_no_auth)

    resp = await client.get("/api/callback/devices", headers=headers)

    devices = (await resp.json())["devices"]
    assert [d["entity_id"] for d in devices] == [SATELLITE]
