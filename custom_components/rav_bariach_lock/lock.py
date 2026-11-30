"""Lock entity for Rav-Bariach LockApp."""
from __future__ import annotations

import asyncio
import functools
import logging
import re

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
from .const import (
    CONF_LOCK_ID,
    CONF_UNLOCK_CODE_VERIFIER,
    CONF_UNLOCK_USERS,
    DOMAIN,
    CODE_PROMPT_PATTERN,
    UNLOCK_CODE_PATTERN,
)
from .unlock_code import code_matches
from .unlock_policy import unlock_permitted

_LOGGER = logging.getLogger(__name__)

# Wrong unlock codes in a row before code entry is refused for a while.
CODE_MAX_FAILURES = 5
CODE_LOCKOUT_SECONDS = 300


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator: RavBariachCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    async_add_entities([RavBariachLock(coordinator, entry)])


class RavBariachLock(CoordinatorEntity[RavBariachCoordinator], LockEntity):
    """The door lock.

    The position shown is the cloud's reading, unless a command was accepted
    since the lock info behind that reading; then it is the command, marked as
    assumed, or unknown when the two disagree and their order cannot be told.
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
        # Two counters, on purpose. `_arrivals` numbers every command that will
        # be sent: a lock as it comes in, an unlock once it has been authorised.
        # An unlock notes the count when it arrives and is dropped if it moved
        # while its code was being checked, so it cannot land after a later
        # command; an unlock that is refused never moves it, so it cannot
        # displace anyone. `_owner` is the command that last went out to the
        # cloud: only it may change the pending indication or run the
        # confirmation.
        self._arrivals = 0
        self._owner = 0
        self._confirm_task: asyncio.Task | None = None
        self._caller: tuple | None = None
        self._removed = False
        self._code_check = asyncio.Lock()

    @property
    def _code_verifier(self) -> str | None:
        return self._entry.options.get(CONF_UNLOCK_CODE_VERIFIER) or None

    @property
    def code_format(self) -> str | None:
        # Setting this makes the lock card ask for a code, which is the only way
        # to give one from the card. Not offered while unlocked, so locking an
        # open door shows no prompt.
        if self._code_verifier and self.is_locked is not False:
            return CODE_PROMPT_PATTERN
        return None

    @property
    def is_locked(self) -> bool | None:
        return self.coordinator.position[0]

    @property
    def assumed_state(self) -> bool:
        return self.coordinator.position[1]

    @property
    def available(self) -> bool:
        return (
            self.coordinator.last_update_success
            and self.coordinator.data is not None
            and self.coordinator.data.get("available", False)
        )

    def async_set_context(self, context) -> None:
        super().async_set_context(context)
        # Home Assistant sets the context and then starts the service method
        # in the same step, so the caller is offered for that step only.
        offer = (context.user_id, object())
        self._caller = offer
        self.hass.loop.call_soon(self._withdraw_caller, offer)

    def _withdraw_caller(self, offer: tuple) -> None:
        if self._caller is offer:
            self._caller = None

    def _take_caller(self) -> str | None:
        """The user behind the service call now starting, used once.

        Home Assistant's own copy of the context lingers on the entity, so a
        bare call to `async_unlock` could otherwise inherit an earlier caller.
        """
        offer, self._caller = self._caller, None
        return offer[0] if offer is not None else None

    async def _user_may_unlock(self, user_id: str | None) -> bool:
        if user_id is None:
            return False
        # The list holds ids; the account may have been disabled or deleted
        # since. Looked up first, so everything after it is decided in one
        # step with nothing awaited in between.
        user = await self.hass.auth.async_get_user(user_id)
        return (
            not self._removed
            and user_id in self._entry.options.get(CONF_UNLOCK_USERS, ())
            and user is not None
            and user.is_active
            and not user.system_generated
        )

    def _code_guard(self, caller: str) -> dict:
        # Per caller, so one account's wrong guesses cannot lock out another's.
        # Kept outside the entity so reloading the integration does not reset it.
        guards = self.hass.data[DOMAIN].setdefault("code_guard", {})
        return guards.setdefault((self._lock_id, caller), {"failures": 0, "locked_until": 0.0})

    async def _check_code(self, caller: str, code: str | None, verifier: str) -> bool:
        if not code:
            return False
        guard = self._code_guard(caller)
        # The limit is read and updated under the same lock as the check, so
        # guesses sent together cannot all slip in before the first one counts.
        async with self._code_check:
            if self.hass.loop.time() < guard["locked_until"]:
                raise HomeAssistantError("Too many wrong unlock codes. Try again later.")
            # The prompt pattern accepts anything, so the shape is checked here;
            # a malformed code is a wrong guess and is never hashed.
            correct = bool(re.fullmatch(UNLOCK_CODE_PATTERN, code)) and (
                await self.hass.async_add_executor_job(code_matches, code, verifier)
            )
            if correct:
                guard["failures"] = 0
                return True
            guard["failures"] += 1
            if guard["failures"] >= CODE_MAX_FAILURES:
                guard["failures"] = 0
                guard["locked_until"] = self.hass.loop.time() + CODE_LOCKOUT_SECONDS
            return False

    async def async_lock(self, **kwargs) -> None:
        self._take_caller()
        await self._send(self._arrive(), locking=True)

    async def async_unlock(self, **kwargs) -> None:
        # Taken before anything is awaited, so it belongs to this call.
        caller = self._take_caller()
        seen = self._arrivals
        caller_allowed = await self._user_may_unlock(caller)
        verifier = self._code_verifier
        # A code is only looked at for a caller on the list, so nobody else can
        # use this call to test guesses.
        code_correct = (
            caller_allowed
            and bool(verifier)
            and await self._check_code(caller, kwargs.get("code"), verifier)
        )
        if not unlock_permitted(
            caller_allowed=caller_allowed,
            code_configured=bool(verifier),
            code_correct=code_correct,
        ):
            raise HomeAssistantError("Unlock refused by this integration's unlock policy")
        if seen != self._arrivals:
            raise HomeAssistantError("Unlock dropped: a newer command was issued meanwhile")

        turn = self._arrive()

        async def still_allowed() -> bool:
            # Asked again just before sending. Any command requested since,
            # even one that then failed, means this unlock is no longer the
            # owner's latest wish; and the account, the list and the code
            # requirement may all have changed while it waited.
            user_allowed = await self._user_may_unlock(caller)
            return user_allowed and turn == self._arrivals and self._code_verifier == verifier

        await self._send(turn, locking=False, guard=still_allowed)

    def _arrive(self) -> int:
        self._arrivals += 1
        return self._arrivals

    async def _send(self, turn: int, *, locking: bool, guard=None) -> None:
        self._owner = turn
        if self._confirm_task is not None:
            self._confirm_task.cancel()
            self._confirm_task = None
        self._attr_is_locking = locking
        self._attr_is_unlocking = not locking
        self.async_write_ha_state()

        api = self.coordinator.api
        session = async_get_clientsession(self.hass)
        mark = self.coordinator.info_mark
        accepted = functools.partial(self.coordinator.note_command, locking, mark)
        unsure = functools.partial(self.coordinator.note_command, None, mark)
        try:
            if locking:
                await api.lock(session, accepted, unsure)
            else:
                await api.unlock(session, guard, accepted, unsure)
        except RavBariachError as err:
            # Whatever went wrong, the door is read back: an earlier command may
            # have moved it, and a rejected sign-in surfaces through that read.
            self._start_confirmation(turn, locking)
            if isinstance(err, RavBariachAuthError):
                raise HomeAssistantError("The cloud rejected the door command") from err
            raise HomeAssistantError(f"Door command failed ({err})") from err
        except BaseException:
            # Cancelled, or failed in a way nobody planned for: the request may
            # already have reached the door, so read it back either way.
            self._start_confirmation(turn, locking)
            raise
        self._start_confirmation(turn, locking)

    def _start_confirmation(self, turn: int, locking: bool) -> None:
        if turn != self._owner:
            return
        self._confirm_task = self._entry.async_create_background_task(
            self.hass, self._confirm(turn, locking), f"{DOMAIN}_confirm_{self._lock_id}"
        )

    async def _confirm(self, turn: int, locking: bool) -> None:
        async def read() -> dict | None:
            # Through the coordinator, so polls and confirmations share one
            # ordered path and a rejected sign-in starts re-authentication.
            await self.coordinator.async_refresh()
            return self.coordinator.data if self.coordinator.last_update_success else None

        try:
            await wait_for_lock_state(
                read, locking, is_current=lambda: turn == self._owner
            )
        finally:
            # Also when the wait fails, or the entity would stay "locking".
            if turn == self._owner:
                self._confirm_task = None
            self._clear_pending(turn)

    def _clear_pending(self, turn: int) -> None:
        if turn != self._owner:
            return
        self._attr_is_locking = False
        self._attr_is_unlocking = False
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        self._removed = True
        self._owner = self._arrive()
        if self._confirm_task is not None:
            self._confirm_task.cancel()
            self._confirm_task = None
        await super().async_will_remove_from_hass()
