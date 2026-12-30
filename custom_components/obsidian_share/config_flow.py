"""Einrichtung und Optionen."""

from __future__ import annotations

import os
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_EDITORS,
    CONF_EXTERNAL_URL,
    CONF_EXTRA_VAULTS,
    CONF_IMAGE_HOSTS,
    CONF_READERS,
    CONF_VAULT_PATH,
    DEFAULT_VAULT_PATH,
    DOMAIN,
)
from .render import clean_host


class ObsidianShareConfigFlow(ConfigFlow, domain=DOMAIN):
    """Vault-Pfad abfragen."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            path = os.path.normpath(user_input[CONF_VAULT_PATH].strip())
            if await self.hass.async_add_executor_job(os.path.isdir, path):
                return self.async_create_entry(title="Obsidian Share", data={CONF_VAULT_PATH: path})
            errors[CONF_VAULT_PATH] = "not_found"
        schema = vol.Schema(
            {vol.Required(CONF_VAULT_PATH, default=DEFAULT_VAULT_PATH): TextSelector()}
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return ObsidianShareOptionsFlow()


class ObsidianShareOptionsFlow(OptionsFlow):
    """Weitere Vaults, Rechte und externe URL."""

    async def _check_vaults(self, paths: list[str]) -> tuple[list[str], str | None]:
        """Pfade prüfen → (bereinigt, Fehler)."""
        main = os.path.normpath(self.config_entry.data[CONF_VAULT_PATH])
        clean = [os.path.normpath(p.strip()) for p in paths if p.strip()]
        for path in clean:
            if not os.path.isabs(path) or not await self.hass.async_add_executor_job(
                os.path.isdir, path
            ):
                return clean, "not_found"
        # Der Ordnername ist die Vault-ID in Links und muss eindeutig sein
        names = [os.path.basename(p) for p in (main, *clean)]
        if "" in names or len(set(names)) != len(names):
            return clean, "duplicate_name"
        return clean, None

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            data = dict(user_input)
            data[CONF_EXTRA_VAULTS], error = await self._check_vaults(
                data.get(CONF_EXTRA_VAULTS) or []
            )
            if error:
                errors[CONF_EXTRA_VAULTS] = error
            hosts = [h for h in data.get(CONF_IMAGE_HOSTS) or [] if h.strip()]
            cleaned = [clean_host(h) for h in hosts]
            if None in cleaned:
                errors[CONF_IMAGE_HOSTS] = "invalid_host"
                data[CONF_IMAGE_HOSTS] = hosts
            else:
                data[CONF_IMAGE_HOSTS] = list(dict.fromkeys(cleaned))
            data[CONF_EXTERNAL_URL] = (data.get(CONF_EXTERNAL_URL) or "").strip()
            if not errors:
                return self.async_create_entry(data=data)

        users = [
            u
            for u in await self.hass.auth.async_get_users()
            if not u.system_generated and u.is_active and not u.is_admin
        ]
        valid = {u.id for u in users}
        choices = [SelectOptionDict(value=u.id, label=u.name or u.id) for u in users]
        user_select = SelectSelector(
            SelectSelectorConfig(options=choices, multiple=True, mode=SelectSelectorMode.LIST)
        )
        opts = self.config_entry.options if user_input is None else user_input
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_EXTRA_VAULTS,
                    description={"suggested_value": opts.get(CONF_EXTRA_VAULTS, [])},
                ): TextSelector(TextSelectorConfig(multiple=True)),
                vol.Optional(
                    CONF_IMAGE_HOSTS,
                    description={"suggested_value": opts.get(CONF_IMAGE_HOSTS, [])},
                ): TextSelector(TextSelectorConfig(multiple=True)),
                vol.Optional(
                    CONF_EDITORS, default=[u for u in opts.get(CONF_EDITORS, []) if u in valid]
                ): user_select,
                vol.Optional(
                    CONF_READERS, default=[u for u in opts.get(CONF_READERS, []) if u in valid]
                ): user_select,
                vol.Optional(
                    CONF_EXTERNAL_URL,
                    description={"suggested_value": opts.get(CONF_EXTERNAL_URL, "")},
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.URL)),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
