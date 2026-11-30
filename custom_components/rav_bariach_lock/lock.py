"""Lock entity for Rav-Bariach LockApp."""
from __future__ import annotations

import asyncio
import logging

from homeassistant.components.lock import LockEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import RavBariachCoordinator
from .api import RavBariachAuthError, RavBariachError
from .confirm import wait_for_lock_state
from .const import CONF_LOCK_ID, CONF_UNLOCK_CODE_VERIFIER, DOMAIN, UNLOCK_CODE_PATTERN
from .unlock_code import code_matches
from .unlock_policy import unlock_permitted

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: RavBariachCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    async_add_entities([RavBariachLock(coordinator, entry)])


class RavBariachLock(CoordinatorEntity[RavBariachCoordinator], LockEntity):
    """The door lock.

    The position shown is always the coordinator's last reading from the cloud.
    A command only switches the entity to "locking"/"unlocking" until fresh
    readings have been taken; it never decides the position itself.
    """

    _attr_has_entity_name = True
    _attr_name = "Lock"

    def __init__(self, coordinator: RavBariachCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._lock_id = entry.data[CONF_LOCK_ID]
        self._attr_unique_id = f"rav_bariach_{self._lock_id}_lock"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(self._lock_id))},
            name=f"Rav-Bariach Lock #{self._lock_id}",
            manufacturer="Rav-Bariach",
            model="LockApp",
        )
        self._attr_is_locking = False
        self._attr_is_unlocking = False
        # Counts commands. Only the newest one may change the pending
        # indication or own the confirmation task.
        self._generation = 0
        self._confirm_task: asyncio.Task | None = None

    @property
    def _code_verifier(self) -> str | None:
        return self._entry.options.get(CONF_UNLOCK_CODE_VERIFIER) or None

    @property
    def code_format(self) -> str | None:
        # Home Assistant shows its code prompt, and demands a code on every lock
        # service, only while this is set. Limiting it to a locked door keeps
        # locking an open door free of the prompt.
        if self._code_verifier and self.is_locked:
            return UNLOCK_CODE_PATTERN
        return None

    @property
    def is_locked(self) -> bool | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("locked")

    @property
    def available(self) -> bool:
        return (
            self.coordinator.last_update_success
            and self.coordinator.data is not None
            and self.coordinator.data.get("available", False)
        )

    async def async_lock(self, **kwargs) -> None:
        await self._send(self._claim_turn(), locking=True)

    async def async_unlock(self, **kwargs) -> None:
        # The turn is claimed before the code check, which takes time: an unlock
        # that a later command overtook meanwhile is dropped, not sent last.
        generation = self._claim_turn()
        verifier = self._code_verifier
        code_correct = bool(verifier) and await self.hass.async_add_executor_job(
            code_matches, kwargs.get("code"), verifier
        )
        if not unlock_permitted(code_configured=bool(verifier), code_correct=code_correct):
            raise HomeAssistantError("Unlock refused by this integration's unlock policy")
        if generation != self._generation:
            raise HomeAssistantError("Unlock dropped: a newer command was issued meanwhile")
        await self._send(generation, locking=False)

    def _claim_turn(self) -> int:
        self._generation += 1
        return self._generation

    async def _send(self, generation: int, *, locking: bool) -> None:
        if self._confirm_task is not None:
            self._confirm_task.cancel()
            self._confirm_task = None
        self._attr_is_locking = locking
        self._attr_is_unlocking = not locking
        self.async_write_ha_state()

        api = self.coordinator.api
        session = async_get_clientsession(self.hass)
        try:
            if locking:
                await api.lock(session)
            else:
                await api.unlock(session)
        except RavBariachError as err:
            # Whatever went wrong, the door is read back: an earlier command may
            # have moved it, and a rejected sign-in surfaces through that read.
            self._start_confirmation(generation, locking)
            if isinstance(err, RavBariachAuthError):
                raise HomeAssistantError("The cloud rejected the door command") from err
            raise HomeAssistantError(f"Door command failed ({err})") from err
        except asyncio.CancelledError:
            # The request may already have reached the door.
            self._start_confirmation(generation, locking)
            raise
        self._start_confirmation(generation, locking)

    def _start_confirmation(self, generation: int, locking: bool) -> None:
        if generation != self._generation:
            return
        self._confirm_task = self._entry.async_create_background_task(
            self.hass, self._confirm(generation, locking), f"{DOMAIN}_confirm_{self._lock_id}"
        )

    async def _confirm(self, generation: int, locking: bool) -> None:
        async def read() -> dict | None:
            # Through the coordinator, so polls and confirmations share one
            # ordered path and a rejected sign-in starts re-authentication.
            await self.coordinator.async_refresh()
            return self.coordinator.data if self.coordinator.last_update_success else None

        await wait_for_lock_state(
            read, locking, is_current=lambda: generation == self._generation
        )
        if generation == self._generation:
            self._confirm_task = None
        self._clear_pending(generation)

    def _clear_pending(self, generation: int) -> None:
        if generation != self._generation:
            return
        self._attr_is_locking = False
        self._attr_is_unlocking = False
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        self._generation += 1
        if self._confirm_task is not None:
            self._confirm_task.cancel()
            self._confirm_task = None
        await super().async_will_remove_from_hass()
