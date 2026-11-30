"""Rav-Bariach LockApp integration for Home Assistant."""
from __future__ import annotations

import asyncio
import logging
import socket
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import RavBariachAPI, RavBariachAuthError, RavBariachError
from .command_memory import CommandMemory, async_forget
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
from .position import Command, Memory, judge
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
    """Holds the last cloud reading and what is remembered about the door, and announces state changes."""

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
        # (stamp, locked) of the last online, undisputed lock info: what a door event is measured from.
        self._event_baseline: tuple[int, bool] | None = None

    @property
    def position(self) -> tuple[bool | None, bool]:
        """(locked, uncertain) as it should be shown."""
        if self.data is None:
            return None, False
        # The memory already reflects this reading; judging again changes nothing.
        return judge(self.data, self._memory.state, taken_after=False)[:2]

    @property
    def info_mark(self) -> int | None:
        """The newest lock-info stamp seen; take it before sending a command."""
        return self._memory.state.high

    def note_command(self, locked: bool | None, mark: int | None) -> None:
        """Record a command the cloud accepted, or with None one that may have been delivered.

        It replaces any earlier one. Called while the client still holds its
        command lock, so entities are told afterwards, outside it.
        """
        self._memory.accepted += 1
        self._memory.update(replace(self._memory.state, command=Command(locked=locked, mark=mark)))
        self.hass.loop.call_soon(self.async_update_listeners)

    async def async_close(self) -> None:
        """Let a command or a reading in flight finish, then stop writing to storage."""
        await self.api.async_close()
        async with self._read_lock:
            pass
        await self._memory.async_close()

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

    def _announce_transition(self, known: Memory, new: dict[str, Any], source: str) -> None:
        # A door event is a change between two known positions, each read
        # while the hub was online, the second from newer lock info than the
        # first. Unknown, offline, first, stale or disputed readings never count.
        if known.high is None:
            # A cloud that does not stamp its readings: consecutive replies are all there is.
            old = self.data or {}
            if not old.get("available") or not new.get("available"):
                return
            self._fire_if_changed(old.get("locked"), new.get("locked"), source)
            return
        baseline = self._event_baseline
        if (
            baseline is not None
            and new.get("info_at") == baseline[0]
            and new.get("locked") != baseline[1]
        ):
            # The baseline's own info, now reported with another position.
            self._event_baseline = baseline = None
        if (
            not new.get("available")
            or new.get("info_at") != known.high
            or known.high_locked is None
            or (baseline is not None and known.high <= baseline[0])
        ):
            return
        self._event_baseline = (known.high, known.high_locked)
        if baseline is not None:
            self._fire_if_changed(baseline[1], known.high_locked, source)

    def _fire_if_changed(self, old_locked: bool | None, new_locked: bool | None, source: str) -> None:
        if old_locked is None or new_locked is None or new_locked == old_locked:
            return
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
            # Nothing is awaited from here until the reading is installed, so
            # the memory and the reading it was judged against change together.
            known = judge(
                result,
                self._memory.state,
                # A reading that overlapped a command may have been taken before it.
                taken_after=accepted == self._memory.accepted,
            )[2]
            self._announce_transition(known, result, "poll")
            self._memory.update(known)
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
    memory = CommandMemory(hass, entry.entry_id)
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
        # Before a replacement is set up or the stored state is deleted.
        await hass.data[DOMAIN].pop(entry.entry_id)["coordinator"].async_close()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await async_forget(hass, entry.entry_id)
