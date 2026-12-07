"""Phones learn the push relay from Home Assistant, only when they need one."""

from __future__ import annotations

from typing import Any

from pytest_homeassistant.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component

from custom_components.callback.const import DOMAIN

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


async def test_no_relay_when_none_is_set(hass: HomeAssistant, hass_client) -> None:
    await _set_up(hass, data={}, options={})

    assert "relay_url" not in await _devices(hass_client)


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
