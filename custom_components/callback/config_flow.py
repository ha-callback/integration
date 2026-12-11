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
from homeassistant.data_entry_flow import section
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
from .data import is_own_build
from .fcm import parse_service_account
from .const import (
    CONF_BARGE_IN,
    CONF_BARGE_IN_SENSITIVITY,
    CONF_BUNDLE_ID,
    CONF_CALLER_NAME,
    LEGACY_CALLER_NAME,
    CONF_FCM_SERVICE_ACCOUNT,
    CONF_GREETING,
    CONF_KEY_ID,
    CONF_LINGER,
    CONF_LISTEN_TONE,
    CONF_PRIVATE_KEY,
    ANDROID_REPO_URL,
    CONF_RELAY_URL,
    CONF_RING_TIMEOUT,
    CONF_TEAM_ID,
    IOS_REPO_URL,
    RELAY_REPO_URL,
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


_APNS_FIELDS = (CONF_TEAM_ID, CONF_KEY_ID, CONF_BUNDLE_ID, CONF_PRIVATE_KEY)
# Left empty when reconfiguring: keep the one already saved.
_SECRET_FIELDS = (CONF_PRIVATE_KEY, CONF_FCM_SERVICE_ACCOUNT)


# Form sections; saved flat in the entry's data.
SECTION_APNS = "apns"
SECTION_FCM = "fcm"


def _keys_schema(defaults: dict[str, Any]) -> vol.Schema:
    """Apple's APNs key (iPhone, iPad, Mac, Vision Pro) and Firebase's service
    account (Android), each in its own section. Either or both."""
    return vol.Schema(
        {
            vol.Required(SECTION_APNS): section(
                vol.Schema(
                    {
                        vol.Optional(
                            CONF_TEAM_ID, default=defaults.get(CONF_TEAM_ID, "")
                        ): str,
                        vol.Optional(
                            CONF_KEY_ID, default=defaults.get(CONF_KEY_ID, "")
                        ): str,
                        vol.Optional(
                            CONF_BUNDLE_ID, default=defaults.get(CONF_BUNDLE_ID, "")
                        ): str,
                        vol.Optional(CONF_PRIVATE_KEY): TextSelector(
                            TextSelectorConfig(multiline=True)
                        ),
                    }
                ),
                {"collapsed": False},
            ),
            vol.Required(SECTION_FCM): section(
                vol.Schema(
                    {
                        vol.Optional(CONF_FCM_SERVICE_ACCOUNT): TextSelector(
                            TextSelectorConfig(multiline=True)
                        ),
                    }
                ),
                {"collapsed": False},
            ),
        }
    )


def _flatten(user_input: dict[str, Any]) -> dict[str, Any]:
    """The sections' fields as one dict."""
    return {
        **user_input.get(SECTION_APNS, {}),
        **user_input.get(SECTION_FCM, {}),
    }


def _validate(user_input: dict[str, Any]) -> dict[str, str]:
    errors: dict[str, str] = {}
    if any(user_input.get(f) for f in _APNS_FIELDS):
        try:
            validate_private_key(user_input.get(CONF_PRIVATE_KEY, ""))
        except (ValueError, TypeError):
            errors[CONF_PRIVATE_KEY] = "invalid_key"
        if len(user_input.get(CONF_TEAM_ID, "")) != 10:
            errors[CONF_TEAM_ID] = "invalid_team_id"
        if len(user_input.get(CONF_KEY_ID, "")) != 10:
            errors[CONF_KEY_ID] = "invalid_key_id"
        if not user_input.get(CONF_BUNDLE_ID):
            errors[CONF_BUNDLE_ID] = "invalid_bundle_id"
    elif not user_input.get(CONF_FCM_SERVICE_ACCOUNT):
        errors["base"] = "no_keys"
    if service_account := user_input.get(CONF_FCM_SERVICE_ACCOUNT):
        try:
            parse_service_account(service_account)
        except ValueError:
            errors[CONF_FCM_SERVICE_ACCOUNT] = "invalid_service_account"
    return errors


def _is_https_url(text: str) -> bool:
    url = URL(text)
    return url.scheme == "https" and bool(url.host)


def _clean(user_input: dict[str, Any]) -> dict[str, Any]:
    """Trimmed, without empty fields."""
    return {k: v.strip() for k, v in user_input.items() if v and v.strip()}


def _caller_name(value: str) -> str:
    """The Caller name option to show: empty when it's the old default."""
    return "" if value == LEGACY_CALLER_NAME else value


class CallbackConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up Callback."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Set up for the App Store / Play Store app: nothing to enter. Phones
        bring their push relay's details when they pair. Developers with their
        own build switch to their own keys under Reconfigure."""
        return self.async_create_entry(title="Callback", data={})

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """How phones are rung: Callback's push relay (the default), the
        user's own relay, or fully local with their own build of the app."""
        return self.async_show_menu(
            step_id="reconfigure",
            menu_options=[
                "reconfigure_default_relay",
                "reconfigure_custom_relay",
                "reconfigure_local",
            ],
        )

    async def async_step_reconfigure_default_relay(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Callback's own push relay: nothing to enter. Forgets saved keys and
        any custom relay; phones stay paired."""
        entry = self._get_reconfigure_entry()
        options = {k: v for k, v in entry.options.items() if k != CONF_RELAY_URL}
        return self.async_update_reload_and_abort(
            entry, data={}, options=options, reason="switched_to_default_relay"
        )

    async def async_step_reconfigure_custom_relay(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """A push relay the user runs on their own domain: forget the saved
        keys (phones stay paired) and keep the relay's address in the
        options."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            relay_url = user_input[CONF_RELAY_URL].strip().rstrip("/")
            if _is_https_url(relay_url):
                return self.async_update_reload_and_abort(
                    entry,
                    data={},
                    options={**entry.options, CONF_RELAY_URL: relay_url},
                    reason="switched_to_custom_relay",
                )
            errors[CONF_RELAY_URL] = "invalid_relay_url"
        return self.async_show_form(
            step_id="reconfigure_custom_relay",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_RELAY_URL): TextSelector(
                            TextSelectorConfig(type=TextSelectorType.URL)
                        )
                    }
                ),
                user_input or {CONF_RELAY_URL: entry.options.get(CONF_RELAY_URL, "")},
            ),
            description_placeholders={
                "relay_repo": RELAY_REPO_URL,
                "ios_repo": IOS_REPO_URL,
                "android_repo": ANDROID_REPO_URL,
                "example_url": "https://relay.example.com",
            },
            errors=errors,
        )

    async def async_step_reconfigure_local(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Fully local: no relay. Home Assistant pushes to the user's own build
        of the app with their own APNs key and/or Firebase service account.
        Secrets left empty keep the saved ones."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = _clean(_flatten(user_input))
            for field in _SECRET_FIELDS:
                if field not in data and entry.data.get(field):
                    data[field] = entry.data[field]
            errors = await self.hass.async_add_executor_job(_validate, data)
            if not errors:
                return self.async_update_reload_and_abort(entry, data=data)
        return self.async_show_form(
            step_id="reconfigure_local",
            data_schema=_keys_schema(_flatten(user_input or {}) or dict(entry.data)),
            description_placeholders={
                "ios_repo": IOS_REPO_URL,
                "android_repo": ANDROID_REPO_URL,
            },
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
        uses_relay = not is_own_build(self.config_entry.data)
        if user_input is not None:
            # An emptied (optional) greeting means no greeting.
            user_input.setdefault(CONF_GREETING, "")
            # An emptied home name means the home's own name.
            user_input[CONF_CALLER_NAME] = user_input.get(CONF_CALLER_NAME, "").strip()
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
            # to directly with the user's own keys.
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
                    # Empty: the home's name (Settings > System > General).
                    vol.Optional(
                        CONF_CALLER_NAME,
                        description={
                            "suggested_value": _caller_name(
                                opts.get(CONF_CALLER_NAME, DEFAULT_CALLER_NAME)
                            )
                        },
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
