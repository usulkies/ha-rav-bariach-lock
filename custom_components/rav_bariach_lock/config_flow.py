"""Config flow for Rav-Bariach LockApp integration."""
from __future__ import annotations

import logging
import re
import socket
import uuid
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import RavBariachAPI, RavBariachAuthError, RavBariachError
from .unlock_code import make_verifier
from .const import (
    CONF_CLEAR_UNLOCK_CODE,
    CONF_DEVICE_ID,
    CONF_EMAIL,
    CONF_LOCK_ID,
    CONF_POLL_INTERVAL,
    CONF_POLLING_ENABLED,
    CONF_UNLOCK_CODE,
    CONF_UNLOCK_CODE_VERIFIER,
    CONF_UNLOCK_USERS,
    CONF_USER_TOKEN,
    DOMAIN,
    POLL_INTERVAL_DEFAULT,
    POLL_INTERVAL_MAX,
    POLL_INTERVAL_MIN,
    POLL_INTERVAL_STEP,
    UNLOCK_CODE_PATTERN,
)

_LOGGER = logging.getLogger(__name__)

_PASSWORD_FIELD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

STEP_CREDENTIALS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): str,
        vol.Required("password"): _PASSWORD_FIELD,
    }
)

STEP_REAUTH_SCHEMA = vol.Schema({vol.Required("password"): _PASSWORD_FIELD})


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Sign in, then pick a lock. The password is used for sign-in and not saved."""

    VERSION = 1

    def __init__(self) -> None:
        self._email: str = ""
        self._device_id: str = ""
        self._api: RavBariachAPI | None = None
        self._discovered_locks: list[dict] = []

    def _ipv4_session(self):
        return async_get_clientsession(self.hass, family=socket.AF_INET)

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            self._email = user_input[CONF_EMAIL].strip()
            self._device_id = str(uuid.uuid4())
            self._api = RavBariachAPI(
                device_id=self._device_id, ipv4_session=self._ipv4_session
            )
            session = async_get_clientsession(self.hass)
            try:
                await self._api.login(session, self._email, user_input["password"])
                self._discovered_locks = await self._api.get_smart_locks(session)
            except RavBariachAuthError:
                errors["base"] = "invalid_auth"
            except RavBariachError as err:
                _LOGGER.warning("Rav-Bariach: sign-in could not be completed (%s)", err)
                errors["base"] = "cannot_connect"
            else:
                if not self._discovered_locks:
                    errors["base"] = "no_locks_found"
                else:
                    return await self.async_step_pick_lock()

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_CREDENTIALS_SCHEMA,
            errors=errors,
        )

    async def async_step_pick_lock(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        errors: dict[str, str] = {}
        known = {str(lock["id"]): lock for lock in self._discovered_locks}

        if user_input is not None:
            chosen = known.get(str(user_input[CONF_LOCK_ID]))
            if chosen is None:
                errors["base"] = "lock_not_found"
            else:
                await self.async_set_unique_id(f"rav_bariach_{chosen['id']}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Rav-Bariach {chosen['name']}",
                    data={
                        CONF_EMAIL: self._email,
                        CONF_LOCK_ID: chosen["id"],
                        CONF_DEVICE_ID: self._device_id,
                        CONF_USER_TOKEN: self._api.user_token,
                    },
                )

        options = [
            SelectOptionDict(
                value=key,
                label=f"{lock['name']} ({lock['mac']})" if lock["mac"] else lock["name"],
            )
            for key, lock in known.items()
        ]
        return self.async_show_form(
            step_id="pick_lock",
            data_schema=vol.Schema(
                {vol.Required(CONF_LOCK_ID): SelectSelector(SelectSelectorConfig(options=options))}
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> config_entries.ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        errors: dict[str, str] = {}
        entry = self.hass.config_entries.async_get_entry(self.context["entry_id"])

        if user_input is not None:
            api = RavBariachAPI(
                device_id=entry.data[CONF_DEVICE_ID], ipv4_session=self._ipv4_session
            )
            session = async_get_clientsession(self.hass)
            try:
                await api.login(session, entry.data[CONF_EMAIL], user_input["password"])
            except RavBariachAuthError:
                errors["base"] = "invalid_auth"
            except RavBariachError as err:
                _LOGGER.warning("Rav-Bariach: re-authentication could not be completed (%s)", err)
                errors["base"] = "cannot_connect"
            else:
                return self.async_update_reload_and_abort(
                    entry,
                    data={**entry.data, CONF_USER_TOKEN: api.user_token},
                    reason="reauth_successful",
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=STEP_REAUTH_SCHEMA,
            errors=errors,
        )

    @staticmethod
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> config_entries.OptionsFlow:
        return OptionsFlowHandler()


def _label(user) -> str:
    """Display name plus login name, so two people with similar names can be told apart."""
    name = user.name or user.id
    logins = [
        credential.data.get("username")
        for credential in user.credentials
        if isinstance(credential.data.get("username"), str)
    ]
    if logins and logins[0] and logins[0] != name:
        return f"{name} ({logins[0]})"
    return name


class OptionsFlowHandler(config_entries.OptionsFlow):
    """Polling settings and the code Home Assistant must be given before unlocking."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        errors: dict[str, str] = {}
        current = self.config_entry.options
        # Only people can be put on the unlock list: no system accounts.
        people = {
            user.id: _label(user)
            for user in await self.hass.auth.async_get_users()
            if user.is_active and not user.system_generated
        }

        if user_input is not None:
            code = (user_input.get(CONF_UNLOCK_CODE) or "").strip()
            chosen = list(user_input.get(CONF_UNLOCK_USERS) or [])
            if code and not re.fullmatch(UNLOCK_CODE_PATTERN, code):
                errors[CONF_UNLOCK_CODE] = "invalid_unlock_code"
            elif any(user_id not in people for user_id in chosen):
                errors[CONF_UNLOCK_USERS] = "unknown_user"
            else:
                # The code is kept only as a salted hash, and a blank field
                # leaves the saved one in place, so it is never sent back out.
                verifier = current.get(CONF_UNLOCK_CODE_VERIFIER, "")
                if code:
                    verifier = await self.hass.async_add_executor_job(make_verifier, code)
                elif user_input.get(CONF_CLEAR_UNLOCK_CODE):
                    verifier = ""
                return self.async_create_entry(
                    title="",
                    data={
                        CONF_POLLING_ENABLED: user_input[CONF_POLLING_ENABLED],
                        CONF_POLL_INTERVAL: user_input[CONF_POLL_INTERVAL],
                        CONF_UNLOCK_USERS: chosen,
                        CONF_UNLOCK_CODE_VERIFIER: verifier,
                    },
                )

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_POLLING_ENABLED, default=current.get(CONF_POLLING_ENABLED, True)
                    ): BooleanSelector(),
                    vol.Required(
                        CONF_POLL_INTERVAL,
                        default=float(current.get(CONF_POLL_INTERVAL, POLL_INTERVAL_DEFAULT)),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=POLL_INTERVAL_MIN,
                            max=POLL_INTERVAL_MAX,
                            step=POLL_INTERVAL_STEP,
                            unit_of_measurement="min",
                            mode=NumberSelectorMode.SLIDER,
                        )
                    ),
                    vol.Optional(
                        CONF_UNLOCK_USERS,
                        default=[u for u in current.get(CONF_UNLOCK_USERS, []) if u in people],
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=user_id, label=name)
                                for user_id, name in people.items()
                            ],
                            multiple=True,
                        )
                    ),
                    vol.Optional(CONF_UNLOCK_CODE): _PASSWORD_FIELD,
                    vol.Optional(CONF_CLEAR_UNLOCK_CODE, default=False): BooleanSelector(),
                }
            ),
            errors=errors,
        )
