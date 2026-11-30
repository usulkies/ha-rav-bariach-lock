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
from .const import CONF_LOCK_ID, CONF_UNLOCK_CODE, DOMAIN, UNLOCK_CODE_PATTERN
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

    The state shown is always the last reading from the cloud. A command only
    switches the entity to "locking"/"unlocking" until a fresh reading arrives.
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
        self._confirm_task: asyncio.Task | None = None

    @property
    def _configured_code(self) -> str | None:
        return self._entry.options.get(CONF_UNLOCK_CODE) or None

    @property
    def code_format(self) -> str | None:
        # Home Assistant shows its code prompt only while this is set, so it is
        # offered for unlocking and never gets in the way of locking.
        if self._configured_code and self.is_locked:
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
        await self._send(locking=True)

    async def async_unlock(self, **kwargs) -> None:
        if not unlock_permitted(
            entered_code=kwargs.get("code"), configured_code=self._configured_code
        ):
            raise HomeAssistantError("Unlock refused by this integration's unlock policy")
        await self._send(locking=False)

    async def _send(self, *, locking: bool) -> None:
        if self._confirm_task is not None:
            self._confirm_task.cancel()
            self._confirm_task = None
        api = self.coordinator.api
        session = async_get_clientsession(self.hass)
        self._set_pending(locking=locking, unlocking=not locking)
        try:
            if locking:
                await api.lock(session)
            else:
                await api.unlock(session)
        except RavBariachAuthError as err:
            self._set_pending(locking=False, unlocking=False)
            self._entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                "The cloud rejected the stored sign-in. Re-authenticate the integration."
            ) from err
        except RavBariachError as err:
            self._set_pending(locking=False, unlocking=False)
            # The command may or may not have reached the door: show what the cloud says.
            await self.coordinator.async_request_refresh()
            raise HomeAssistantError(f"Door command failed ({err})") from err
        except BaseException:
            self._set_pending(locking=False, unlocking=False)
            raise

        self._confirm_task = self._entry.async_create_background_task(
            self.hass, self._confirm(locking), f"{DOMAIN}_confirm_{self._lock_id}"
        )

    async def _confirm(self, locking: bool) -> None:
        api = self.coordinator.api
        session = async_get_clientsession(self.hass)
        reading = await wait_for_lock_state(lambda: api.get_status(session), locking)
        # Not reached when a newer command cancelled this task, so the newer
        # command's "locking"/"unlocking" indication is left alone.
        self._confirm_task = None
        self._attr_is_locking = False
        self._attr_is_unlocking = False
        if reading is not None:
            self.coordinator.publish(reading, "command")
        else:
            await self.coordinator.async_request_refresh()
        self.async_write_ha_state()

    def _set_pending(self, *, locking: bool, unlocking: bool) -> None:
        self._attr_is_locking = locking
        self._attr_is_unlocking = unlocking
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._confirm_task is not None:
            self._confirm_task.cancel()
            self._confirm_task = None
        await super().async_will_remove_from_hass()
