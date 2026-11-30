"""Rav-Bariach LockApp integration for Home Assistant."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import RavBariachAPI, RavBariachAuthError, RavBariachError
from .const import (
    CONF_DEVICE_ID,
    CONF_LOCK_ID,
    CONF_PASSWORD,
    CONF_POLL_INTERVAL,
    CONF_POLLING_ENABLED,
    CONF_USER_TOKEN,
    DOMAIN,
    POLL_INTERVAL_DEFAULT,
)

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
    """Holds the last lock reading from the cloud and announces state changes."""

    def __init__(self, hass: HomeAssistant, api: RavBariachAPI, entry: ConfigEntry) -> None:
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
        # Only a change between two known readings from an online hub is a door
        # event; an unknown or offline reading must never look like an unlock.
        old_locked = (self.data or {}).get("locked")
        new_locked = new.get("locked")
        if old_locked is None or new_locked is None or not new.get("available"):
            return
        if new_locked != old_locked:
            event_type = "NGP_LOCK_EVENT" if new_locked else "NGP_UNLOCK_EVENT"
            self._fire_lock_changed(new_locked, event_type, source)

    def publish(self, reading: dict[str, Any], source: str) -> None:
        """Adopt a reading obtained outside the polling schedule."""
        self._announce_transition(reading, source)
        self.async_set_updated_data(reading)

    async def _async_update_data(self) -> dict:
        session = async_get_clientsession(self.hass)
        try:
            result = await self.api.get_status(session)
        except RavBariachAuthError as err:
            raise ConfigEntryAuthFailed("The cloud rejected the stored sign-in") from err
        except RavBariachError as err:
            raise UpdateFailed(str(err)) from err
        self._announce_transition(result, "poll")
        return result


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if CONF_PASSWORD in entry.data:
        # Entries created by earlier versions kept the account password; drop it.
        hass.config_entries.async_update_entry(
            entry, data={k: v for k, v in entry.data.items() if k != CONF_PASSWORD}
        )

    if not entry.data.get(CONF_USER_TOKEN):
        raise ConfigEntryAuthFailed("No sign-in stored")

    api = RavBariachAPI(
        device_id=entry.data[CONF_DEVICE_ID],
        user_token=entry.data[CONF_USER_TOKEN],
        lock_id=entry.data[CONF_LOCK_ID],
    )
    coordinator = RavBariachCoordinator(hass, api, entry)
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
