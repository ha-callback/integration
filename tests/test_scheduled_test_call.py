"""The app asks Home Assistant to ring it with a test call after a wait."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.callback.assist_satellite import CallbackSatellite

from .test_call_flow import (
    _sign_in_and_register,
    setup,  # noqa: F401  (fixture)
)

PHONE = "11111111-2222-3333-4444-555555555555"
URL = f"/api/callback/devices/{PHONE}/test_call"


@pytest.fixture
def test_call():
    """Stands in for the call itself: these tests are about when it starts."""
    with patch.object(CallbackSatellite, "async_test_call", AsyncMock()) as mock:
        yield mock


async def _signed_in(hass, setup, hass_admin_user, hass_client_no_auth):  # noqa: F811
    client = await hass_client_no_auth()
    access = await _sign_in_and_register(hass, setup, hass_admin_user, client)
    return client, {"Authorization": f"Bearer {access}"}


def _after(hass: HomeAssistant, seconds: float) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))


async def test_rings_after_the_delay(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth, test_call  # noqa: F811
) -> None:
    client, headers = await _signed_in(hass, setup, hass_admin_user, hass_client_no_auth)

    resp = await client.post(URL, headers=headers, json={"delay": 30})
    assert resp.status == 202
    _after(hass, 31)
    await hass.async_block_till_done()

    test_call.assert_awaited_once()


async def test_does_not_ring_before_the_delay(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth, test_call  # noqa: F811
) -> None:
    client, headers = await _signed_in(hass, setup, hass_admin_user, hass_client_no_auth)

    await client.post(URL, headers=headers, json={"delay": 30})
    _after(hass, 20)
    await hass.async_block_till_done()

    test_call.assert_not_awaited()


async def test_answer_says_when_it_rings(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth, test_call  # noqa: F811
) -> None:
    client, headers = await _signed_in(hass, setup, hass_admin_user, hass_client_no_auth)
    before = dt_util.utcnow()

    resp = await client.post(URL, headers=headers, json={"delay": 30})

    ring_at = dt_util.parse_datetime((await resp.json())["ring_at"])
    assert ring_at is not None
    assert timedelta(seconds=29) < ring_at - before < timedelta(seconds=31)


async def test_no_delay_rings_straight_away(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth, test_call  # noqa: F811
) -> None:
    client, headers = await _signed_in(hass, setup, hass_admin_user, hass_client_no_auth)

    resp = await client.post(URL, headers=headers)
    assert resp.status == 202
    _after(hass, 1)
    await hass.async_block_till_done()

    test_call.assert_awaited_once()


async def test_new_request_replaces_waiting_one(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth, test_call  # noqa: F811
) -> None:
    client, headers = await _signed_in(hass, setup, hass_admin_user, hass_client_no_auth)

    await client.post(URL, headers=headers, json={"delay": 10})
    await client.post(URL, headers=headers, json={"delay": 30})
    _after(hass, 31)
    await hass.async_block_till_done()

    test_call.assert_awaited_once()


async def test_delay_over_the_limit_is_refused(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth, test_call  # noqa: F811
) -> None:
    client, headers = await _signed_in(hass, setup, hass_admin_user, hass_client_no_auth)

    resp = await client.post(URL, headers=headers, json={"delay": 301})

    assert resp.status == 400


async def test_unknown_phone_is_not_found(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth, test_call  # noqa: F811
) -> None:
    client, headers = await _signed_in(hass, setup, hass_admin_user, hass_client_no_auth)

    resp = await client.post(
        "/api/callback/devices/nope/test_call", headers=headers, json={"delay": 30}
    )

    assert resp.status == 404


async def test_other_users_phone_is_forbidden(
    hass: HomeAssistant,
    setup,  # noqa: F811
    hass_admin_user,
    hass_read_only_user,
    hass_client_no_auth,
    test_call,
) -> None:
    client, _ = await _signed_in(hass, setup, hass_admin_user, hass_client_no_auth)
    refresh = await hass.auth.async_create_refresh_token(
        hass_read_only_user, client_id="https://ha.example.com/"
    )
    other = {"Authorization": f"Bearer {hass.auth.async_create_access_token(refresh)}"}

    resp = await client.post(URL, headers=other, json={"delay": 30})

    assert resp.status == 403


async def test_unloading_cancels_a_waiting_call(
    hass: HomeAssistant, setup, hass_admin_user, hass_client_no_auth, test_call  # noqa: F811
) -> None:
    client, headers = await _signed_in(hass, setup, hass_admin_user, hass_client_no_auth)

    await client.post(URL, headers=headers, json={"delay": 30})
    assert await hass.config_entries.async_unload(setup.entry_id)
    _after(hass, 31)
    await hass.async_block_till_done()

    test_call.assert_not_awaited()
