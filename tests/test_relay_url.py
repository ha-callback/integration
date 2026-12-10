"""Phones learn the push relay from Home Assistant, only when they need one."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component

from custom_components.callback.const import (
    ANDROID_REPO_URL,
    DEFAULT_RELAY_URL,
    DOMAIN,
    IOS_REPO_URL,
    RELAY_REPO_URL,
)
from custom_components.callback.data import PhoneDevice
from custom_components.callback.push import async_ring

from .test_call_flow import _p8

RELAY = "https://relay.example.com"
OWN_KEY = {
    "team_id": "ABCDE12345",
    "key_id": "KEY1234567",
    "bundle_id": "com.example.hacallback",
    "private_key": _p8(),
}


async def _set_up(
    hass: HomeAssistant, *, data: dict[str, Any], options: dict[str, Any]
) -> MockConfigEntry:
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "http", {})
    entry = MockConfigEntry(domain=DOMAIN, data=data, options=options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _devices(hass_client) -> dict[str, Any]:
    client = await hass_client()
    resp = await client.get("/api/callback/devices")
    assert resp.status == 200
    return await resp.json()


async def _submit_options(hass: HomeAssistant, entry, **changes: Any) -> dict[str, Any]:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"caller_name": "Home Assistant", **changes}
    )


async def test_relay_sent_to_phones_that_need_it(hass: HomeAssistant, hass_client) -> None:
    await _set_up(hass, data={}, options={"relay_url": RELAY})

    assert (await _devices(hass_client))["relay_url"] == RELAY


async def test_callbacks_relay_when_none_is_set(hass: HomeAssistant, hass_client) -> None:
    await _set_up(hass, data={}, options={})

    assert (await _devices(hass_client))["relay_url"] == DEFAULT_RELAY_URL


async def test_no_relay_with_own_apns_key(hass: HomeAssistant, hass_client) -> None:
    await _set_up(hass, data=OWN_KEY, options={"relay_url": RELAY})

    assert "relay_url" not in await _devices(hass_client)


async def test_options_save_relay(hass: HomeAssistant) -> None:
    entry = await _set_up(hass, data={}, options={})

    result = await _submit_options(hass, entry, relay_url=f" {RELAY}/ ")

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["relay_url"] == RELAY


async def test_options_reject_plain_http_relay(hass: HomeAssistant) -> None:
    entry = await _set_up(hass, data={}, options={})

    result = await _submit_options(hass, entry, relay_url="http://relay.example.com")

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"relay_url": "invalid_relay_url"}


async def test_options_hide_relay_with_own_apns_key(hass: HomeAssistant) -> None:
    entry = await _set_up(hass, data=OWN_KEY, options={})

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert "relay_url" not in result["data_schema"].schema


async def _switch_to_relay(hass: HomeAssistant, entry, relay_url: str) -> dict[str, Any]:
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_custom_relay"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"relay_url": relay_url}
    )
    await hass.async_block_till_done()
    return result


async def test_reconfigure_offers_three_ways_to_ring(hass: HomeAssistant) -> None:
    entry = await _set_up(hass, data=OWN_KEY, options={})

    result = await entry.start_reconfigure_flow(hass)

    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == [
        "reconfigure_default_relay",
        "reconfigure_custom_relay",
        "reconfigure_local",
    ]


async def test_switching_to_relay_forgets_own_keys(hass: HomeAssistant) -> None:
    entry = await _set_up(hass, data=OWN_KEY, options={})

    result = await _switch_to_relay(hass, entry, RELAY)

    assert result["reason"] == "switched_to_custom_relay"
    assert entry.data == {}


async def test_switching_to_relay_saves_it_with_other_options(hass: HomeAssistant) -> None:
    entry = await _set_up(hass, data=OWN_KEY, options={"caller_name": "House"})

    await _switch_to_relay(hass, entry, f" {RELAY}/ ")

    assert entry.options == {"caller_name": "House", "relay_url": RELAY}


async def test_switching_to_relay_tells_phones(hass: HomeAssistant, hass_client) -> None:
    entry = await _set_up(hass, data=OWN_KEY, options={})

    await _switch_to_relay(hass, entry, RELAY)

    assert (await _devices(hass_client))["relay_url"] == RELAY


async def test_switching_to_relay_keeps_paired_phones(hass: HomeAssistant, hass_admin_user) -> None:
    entry = await _set_up(hass, data=OWN_KEY, options={})
    entry.runtime_data.devices.async_upsert(
        PhoneDevice(device_id="phone-12345", name="Phone", user_id=hass_admin_user.id)
    )

    await _switch_to_relay(hass, entry, RELAY)

    assert entry.runtime_data.devices.get("phone-12345") is not None


async def test_switching_to_relay_rejects_plain_http(hass: HomeAssistant) -> None:
    entry = await _set_up(hass, data=OWN_KEY, options={})

    result = await _switch_to_relay(hass, entry, "http://relay.example.com")

    assert result["errors"] == {"relay_url": "invalid_relay_url"}
    assert entry.data == OWN_KEY


async def test_switching_to_relay_suggests_the_saved_relay(hass: HomeAssistant) -> None:
    entry = await _set_up(hass, data={}, options={"relay_url": RELAY})

    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_custom_relay"}
    )

    [field] = result["data_schema"].schema
    assert field.description == {"suggested_value": RELAY}


async def _switch_to_default_relay(hass: HomeAssistant, entry) -> dict[str, Any]:
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_default_relay"}
    )
    await hass.async_block_till_done()
    return result


async def _open(hass: HomeAssistant, step: str) -> dict[str, Any]:
    entry = await _set_up(hass, data={}, options={})
    result = await entry.start_reconfigure_flow(hass)
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def test_default_relay_asks_nothing(hass: HomeAssistant) -> None:
    entry = await _set_up(hass, data=OWN_KEY, options={})

    result = await _switch_to_default_relay(hass, entry)

    assert result["reason"] == "switched_to_default_relay"


async def test_default_relay_forgets_own_keys(hass: HomeAssistant) -> None:
    entry = await _set_up(hass, data=OWN_KEY, options={})

    await _switch_to_default_relay(hass, entry)

    assert entry.data == {}


async def test_default_relay_forgets_a_custom_relay(hass: HomeAssistant) -> None:
    entry = await _set_up(hass, data={}, options={"caller_name": "House", "relay_url": RELAY})

    await _switch_to_default_relay(hass, entry)

    assert entry.options == {"caller_name": "House"}


async def test_default_relay_tells_phones(hass: HomeAssistant, hass_client) -> None:
    entry = await _set_up(hass, data=OWN_KEY, options={})

    await _switch_to_default_relay(hass, entry)

    assert (await _devices(hass_client))["relay_url"] == DEFAULT_RELAY_URL


async def test_custom_relay_screen_links_to_the_relay_and_apps(hass: HomeAssistant) -> None:
    result = await _open(hass, "reconfigure_custom_relay")

    assert result["description_placeholders"] == {
        "relay_repo": RELAY_REPO_URL,
        "ios_repo": IOS_REPO_URL,
        "android_repo": ANDROID_REPO_URL,
        # hassfest doesn't allow addresses in strings, even as examples.
        "example_url": "https://relay.example.com",
    }


async def test_local_screen_links_to_both_apps(hass: HomeAssistant) -> None:
    result = await _open(hass, "reconfigure_local")

    assert result["description_placeholders"] == {
        "ios_repo": IOS_REPO_URL,
        "android_repo": ANDROID_REPO_URL,
    }


async def test_phone_not_yet_on_the_relay_is_told_to_open_the_app(
    hass: HomeAssistant,
) -> None:
    device = PhoneDevice(device_id="phone-12345", name="Phone", user_id="u", voip_token="ab")
    data = SimpleNamespace(apns=None, fcm=None)

    with pytest.raises(HomeAssistantError, match="registered with the push relay"):
        await async_ring(hass, data, device, {})
