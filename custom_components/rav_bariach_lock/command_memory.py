"""The last accepted door command, kept across reloads and restarts."""
from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .position import Command

_LOGGER = logging.getLogger(__name__)
_MEMORIES = "command_memory"


class CommandMemory:
    """One per config entry, shared by every coordinator the entry ever gets.

    A command still in flight when the entry reloads is recorded by the old
    coordinator; sharing the memory lets the new one see it.
    """

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store = Store(hass, 1, f"{DOMAIN}.{entry_id}")
        self.command: Command | None = None
        # Counts accepted commands, so a reader can tell that one landed mid-read.
        self.accepted = 0
        self._loaded = False
        self._forgotten = False

    async def async_load(self) -> None:
        if not self._loaded:
            self._loaded = True
            self.command = Command.from_stored(await self._store.async_load())

    async def async_set(self, command: Command | None) -> None:
        if command == self.command or self._forgotten:
            return
        self.command = command
        try:
            await self._store.async_save(command.as_stored() if command else {})
        except Exception:  # noqa: BLE001 - a full disk must not fail a door command
            _LOGGER.warning("Rav-Bariach: the last door command could not be saved")

    async def async_forget(self) -> None:
        # Set first, so a command finishing later cannot write the file back.
        self._forgotten = True
        self.command = None
        await self._store.async_remove()


def command_memory(hass: HomeAssistant, entry_id: str) -> CommandMemory:
    memories = hass.data.setdefault(DOMAIN, {}).setdefault(_MEMORIES, {})
    if entry_id not in memories:
        memories[entry_id] = CommandMemory(hass, entry_id)
    return memories[entry_id]


async def async_forget_command(hass: HomeAssistant, entry_id: str) -> None:
    memory = command_memory(hass, entry_id)
    hass.data[DOMAIN][_MEMORIES].pop(entry_id)
    await memory.async_forget()
