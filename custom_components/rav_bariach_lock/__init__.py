"""Rav-Bariach LockApp integration for Home Assistant."""
from __future__ import annotations

import asyncio
import logging
import socket
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import RavBariachAPI, RavBariachAuthError, RavBariachError
from .command_memory import CommandMemory, async_forget_command, command_memory
from .const import (
    CONF_DEVICE_ID,
    CONF_LOCK_ID,
    CONF_PASSWORD,
    CONF_POLL_INTERVAL,
    CONF_POLLING_ENABLED,
    CONF_UNLOCK_CODE,
    CONF_UNLOCK_CODE_VERIFIER,
    CONF_USER_TOKEN,
    DOMAIN,
    POLL_INTERVAL_DEFAULT,
)
from .position import Command, judge
from .unlock_code import make_verifier

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [
    Platform.LOCK,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.NUMBER,
    Platform.EVENT,
    Platform.BUTTON,
    Platform.BINARY_SENSOR,
]


def _get_update_interval(entry: ConfigEntry) -> timedelta | None:
    """Return polling interval from options, or None if polling is disabled."""
    enabled = entry.options.get(CONF_POLLING_ENABLED, True)
    if not enabled:
        return None
    minutes = entry.options.get(CONF_POLL_INTERVAL, POLL_INTERVAL_DEFAULT)
    return timedelta(minutes=int(minutes))


class RavBariachCoordinator(DataUpdateCoordinator):
    """Holds the last cloud reading and the last accepted command, and announces state changes."""

    def __init__(
        self, hass: HomeAssistant, api: RavBariachAPI, entry: ConfigEntry, memory: CommandMemory
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=_get_update_interval(entry),
        )
        self.api = api
        self.entry = entry
        self._last_action: dict | None = None
        self._lock_change_listeners: list[Callable] = []
        # One read at a time, so a slow reply taken earlier can never be
        # installed after a newer one.
        self._read_lock = asyncio.Lock()
        self._memory = memory

    @property
    def position(self) -> tuple[bool | None, bool]:
        """(locked, assumed) as it should be shown."""
        if self.data is None:
            return None, False
        # The floor, if this reading could set one, was set when it arrived.
        return judge(self.data, self._memory.command, taken_after=False)[:2]

    @property
    def info_mark(self) -> int | None:
        """The newest lock-info stamp seen; take it before sending a command."""
        return (self.data or {}).get("info_at")

    async def async_note_command(self, locked: bool, mark: int | None) -> None:
        """Record a command the cloud accepted. It replaces any earlier one."""
        self._memory.accepted += 1
        await self._memory.async_set(Command(locked=locked, mark=mark))
        self.async_update_listeners()

    def async_add_lock_change_listener(self, listener: Callable) -> Callable:
        """Register listener(locked: bool, event_type: str, source: str); returns an unsubscribe."""
        self._lock_change_listeners.append(listener)

        def _remove() -> None:
            self._lock_change_listeners.remove(listener)

        return _remove

    def _fire_lock_changed(self, locked: bool, event_type: str, source: str) -> None:
        self._last_action = {
            "locked": locked,
            "event_type": event_type,
            "source": source,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
        for listener in list(self._lock_change_listeners):
            try:
                listener(locked, event_type, source)
            except Exception:
                _LOGGER.exception("Rav-Bariach: error in lock change listener")

    @property
    def last_action(self) -> dict | None:
        return self._last_action

    @property
    def polling_active(self) -> bool:
        return self.update_interval is not None

    def _announce_transition(self, new: dict[str, Any], source: str) -> None:
        # A door event is a change between two known readings taken while the
        # hub was online. Unknown, offline or first readings never count.
        old = self.data or {}
        old_locked, new_locked = old.get("locked"), new.get("locked")
        if old_locked is None or new_locked is None:
            return
        if not old.get("available") or not new.get("available"):
            return
        if new_locked != old_locked:
            event_type = "NGP_LOCK_EVENT" if new_locked else "NGP_UNLOCK_EVENT"
            self._fire_lock_changed(new_locked, event_type, source)

    async def _async_update_data(self) -> dict:
        session = async_get_clientsession(self.hass)
        async with self._read_lock:
            accepted = self._memory.accepted
            try:
                result = await self.api.get_status(session)
            except RavBariachAuthError as err:
                raise ConfigEntryAuthFailed("The cloud rejected the stored sign-in") from err
            except RavBariachError as err:
                raise UpdateFailed(str(err)) from err
            self._announce_transition(result, "poll")
            # A reading that overlapped a command may have been taken before it.
            kept = judge(
                result, self._memory.command, taken_after=accepted == self._memory.accepted
            )[2]
            await self._memory.async_set(kept)
            return result


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if CONF_PASSWORD in entry.data:
        # Entries created by earlier versions kept the account password; drop it.
        hass.config_entries.async_update_entry(
            entry, data={k: v for k, v in entry.data.items() if k != CONF_PASSWORD}
        )

    if CONF_UNLOCK_CODE in entry.options:
        # An earlier revision kept the unlock code itself; keep only its hash.
        options = {k: v for k, v in entry.options.items() if k != CONF_UNLOCK_CODE}
        if entry.options[CONF_UNLOCK_CODE] and not options.get(CONF_UNLOCK_CODE_VERIFIER):
            options[CONF_UNLOCK_CODE_VERIFIER] = await hass.async_add_executor_job(
                make_verifier, str(entry.options[CONF_UNLOCK_CODE])
            )
        hass.config_entries.async_update_entry(entry, options=options)

    if not entry.data.get(CONF_USER_TOKEN):
        raise ConfigEntryAuthFailed("No sign-in stored")

    api = RavBariachAPI(
        device_id=entry.data[CONF_DEVICE_ID],
        user_token=entry.data[CONF_USER_TOKEN],
        lock_id=entry.data[CONF_LOCK_ID],
        ipv4_session=lambda: async_get_clientsession(hass, family=socket.AF_INET),
    )
    memory = command_memory(hass, entry.entry_id)
    await memory.async_load()
    coordinator = RavBariachCoordinator(hass, api, entry, memory)
    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {"coordinator": coordinator}
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    options_at_setup = dict(entry.options)

    async def _reload_when_options_change(hass: HomeAssistant, updated: ConfigEntry) -> None:
        # Data updates (re-authentication) reload on their own; reacting to them
        # here as well would reload twice.
        if dict(updated.options) != options_at_setup:
            await hass.config_entries.async_reload(updated.entry_id)

    entry.async_on_unload(entry.add_update_listener(_reload_when_options_change))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id)
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await async_forget_command(hass, entry.entry_id)
