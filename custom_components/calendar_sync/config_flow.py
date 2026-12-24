"""Settings screens."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import CONF_INTERVAL, DEFAULT_INTERVAL, DEFAULT_URL, DOMAIN
from .dav import DavAuthError, DavError, DavServer

PASSWORD = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
)


async def _error(hass: HomeAssistant, data: Mapping[str, Any]) -> str | None:
    server = DavServer(
        data[CONF_URL], data[CONF_USERNAME], data[CONF_PASSWORD], data.get(CONF_VERIFY_SSL, True)
    )
    try:
        found = await hass.async_add_executor_job(server.connect)
    except DavAuthError:
        return "invalid_auth"
    except DavError:
        return "cannot_connect"
    return None if found else "no_calendars"


class CalendarSyncFlow(ConfigFlow, domain=DOMAIN):
    """Add the calendar account."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the account."""
        errors = {}
        if user_input is not None:
            if error := await _error(self.hass, user_input):
                errors["base"] = error
            else:
                return self.async_create_entry(title=user_input[CONF_USERNAME], data=user_input)
        given = user_input or {}
        schema = vol.Schema(
            {
                vol.Required(CONF_URL, default=given.get(CONF_URL, DEFAULT_URL)): str,
                vol.Required(CONF_USERNAME, default=given.get(CONF_USERNAME, vol.UNDEFINED)): str,
                vol.Required(CONF_PASSWORD): PASSWORD,
                vol.Required(CONF_VERIFY_SSL, default=given.get(CONF_VERIFY_SSL, True)): bool,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """The password no longer works."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new password."""
        entry = self._get_reauth_entry()
        errors = {}
        if user_input is not None:
            if error := await _error(self.hass, {**entry.data, **user_input}):
                errors["base"] = error
            else:
                return self.async_update_reload_and_abort(entry, data_updates=user_input)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD}),
            description_placeholders={"username": entry.data[CONF_USERNAME]},
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """The settings after adding."""
        return CalendarSyncOptions()


class CalendarSyncOptions(OptionsFlow):
    """How often to check."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the time between checks."""
        if user_input is not None:
            return self.async_create_entry(data={CONF_INTERVAL: int(user_input[CONF_INTERVAL])})
        now = self.config_entry.options.get(CONF_INTERVAL, DEFAULT_INTERVAL)
        number = NumberSelector(
            NumberSelectorConfig(
                min=1, max=60, step=1, unit_of_measurement="min", mode=NumberSelectorMode.BOX
            )
        )
        return self.async_show_form(
            step_id="init", data_schema=vol.Schema({vol.Required(CONF_INTERVAL, default=now): number})
        )
