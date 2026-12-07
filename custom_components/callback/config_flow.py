"""Config flow for Callback."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from yarl import URL

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .apns import validate_private_key
from .const import (
    CONF_BARGE_IN,
    CONF_BARGE_IN_SENSITIVITY,
    CONF_BUNDLE_ID,
    CONF_CALLER_NAME,
    CONF_GREETING,
    CONF_KEY_ID,
    CONF_LINGER,
    CONF_LISTEN_TONE,
    CONF_PRIVATE_KEY,
    CONF_RELAY_URL,
    CONF_RING_TIMEOUT,
    CONF_TEAM_ID,
    DEFAULT_BARGE_IN,
    DEFAULT_BARGE_IN_SENSITIVITY,
    DEFAULT_CALLER_NAME,
    DEFAULT_GREETING,
    DEFAULT_LINGER,
    DEFAULT_LISTEN_TONE,
    DEFAULT_RING_TIMEOUT,
    DOMAIN,
    LISTEN_TONE_OPTIONS,
)


def _apns_schema(defaults: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_TEAM_ID, default=defaults.get(CONF_TEAM_ID, "")): str,
            vol.Required(CONF_KEY_ID, default=defaults.get(CONF_KEY_ID, "")): str,
            vol.Required(
                CONF_BUNDLE_ID, default=defaults.get(CONF_BUNDLE_ID, "")
            ): str,
            vol.Required(CONF_PRIVATE_KEY): TextSelector(
                TextSelectorConfig(multiline=True)
            ),
        }
    )


def _validate(user_input: dict[str, Any]) -> dict[str, str]:
    errors: dict[str, str] = {}
    try:
        validate_private_key(user_input[CONF_PRIVATE_KEY])
    except (ValueError, TypeError):
        errors[CONF_PRIVATE_KEY] = "invalid_key"
    if len(user_input[CONF_TEAM_ID].strip()) != 10:
        errors[CONF_TEAM_ID] = "invalid_team_id"
    if len(user_input[CONF_KEY_ID].strip()) != 10:
        errors[CONF_KEY_ID] = "invalid_key_id"
    return errors


def _is_https_url(text: str) -> bool:
    url = URL(text)
    return url.scheme == "https" and bool(url.host)


def _clean(user_input: dict[str, Any]) -> dict[str, Any]:
    return {k: v.strip() for k, v in user_input.items()}


class CallbackConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up Callback."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose between the App Store app and a self-built app."""
        return self.async_show_menu(
            step_id="user", menu_options=["app_store", "own_app"]
        )

    async def async_step_app_store(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """App Store app: phones bring their own push relay details."""
        return self.async_create_entry(title="Callback", data={})

    async def async_step_own_app(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Self-built app: enter the APNs key to sign pushes here."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self.hass.async_add_executor_job(_validate, user_input)
            if not errors:
                return self.async_create_entry(
                    title="Callback", data=_clean(user_input)
                )
        return self.async_show_form(
            step_id="own_app",
            data_schema=self.add_suggested_values_to_schema(
                _apns_schema(user_input or {}), user_input
            ),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add or replace the APNs key for a self-built app."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await self.hass.async_add_executor_job(_validate, user_input)
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates=_clean(user_input)
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=_apns_schema(user_input or dict(entry.data)),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Options."""
        return CallbackOptionsFlow()


class CallbackOptionsFlow(OptionsFlow):
    """Call behaviour."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit options."""
        errors: dict[str, str] = {}
        uses_relay = CONF_PRIVATE_KEY not in self.config_entry.data
        if user_input is not None:
            # An emptied (optional) greeting means no greeting.
            user_input.setdefault(CONF_GREETING, "")
            if uses_relay:
                relay_url = user_input.get(CONF_RELAY_URL, "").strip().rstrip("/")
                user_input[CONF_RELAY_URL] = relay_url
                if relay_url and not _is_https_url(relay_url):
                    errors[CONF_RELAY_URL] = "invalid_relay_url"
            if not errors:
                return self.async_create_entry(data=user_input)
        opts = {**self.config_entry.options, **(user_input or {})}
        relay_field: dict[Any, Any] = {}
        if uses_relay:
            # Only the App Store app uses a relay; a self-built one is pushed
            # to directly with the APNs key.
            relay_field = {
                vol.Optional(
                    CONF_RELAY_URL,
                    description={"suggested_value": opts.get(CONF_RELAY_URL, "")},
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.URL)),
            }
        return self.async_show_form(
            step_id="init",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_CALLER_NAME,
                        default=opts.get(CONF_CALLER_NAME, DEFAULT_CALLER_NAME),
                    ): str,
                    vol.Optional(
                        CONF_GREETING,
                        description={
                            "suggested_value": opts.get(CONF_GREETING, DEFAULT_GREETING)
                        },
                    ): TextSelector(),
                    vol.Required(
                        CONF_RING_TIMEOUT,
                        default=opts.get(CONF_RING_TIMEOUT, DEFAULT_RING_TIMEOUT),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=10, max=120, step=5, unit_of_measurement="s",
                            mode=NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Required(
                        CONF_LINGER, default=opts.get(CONF_LINGER, DEFAULT_LINGER)
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=0, max=60, step=1, unit_of_measurement="s",
                            mode=NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Required(
                        CONF_BARGE_IN,
                        default=opts.get(CONF_BARGE_IN, DEFAULT_BARGE_IN),
                    ): bool,
                    vol.Required(
                        CONF_BARGE_IN_SENSITIVITY,
                        default=opts.get(
                            CONF_BARGE_IN_SENSITIVITY, DEFAULT_BARGE_IN_SENSITIVITY
                        ),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=1, max=5, step=1, mode=NumberSelectorMode.SLIDER
                        )
                    ),
                    vol.Required(
                        CONF_LISTEN_TONE,
                        default=opts.get(CONF_LISTEN_TONE, DEFAULT_LISTEN_TONE),
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=LISTEN_TONE_OPTIONS,
                            translation_key=CONF_LISTEN_TONE,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    **relay_field,
                }
            ),
        )
