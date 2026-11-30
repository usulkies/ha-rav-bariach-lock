"""Keeps what `position.Memory` holds across restarts."""
from __future__ import annotations

import asyncio
import logging

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .position import Memory

_LOGGER = logging.getLogger(__name__)


def _store(hass: HomeAssistant, entry_id: str) -> Store:
    return Store(hass, 1, f"{DOMAIN}.{entry_id}")


class CommandMemory:
    """The memory in use, written to storage in the background.

    Updating never waits for the disk, so a slow write cannot hold a door
    command or a reading. One writer runs at a time and always writes the
    latest state; a write that raises is retried at the next update.
    """

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._hass = hass
        self._store = _store(hass, entry_id)
        self.state = Memory()
        # Counts accepted commands, so a reader can tell that one landed mid-read.
        self.accepted = 0
        self._saved: Memory | None = None
        self._writer: asyncio.Task | None = None
        self._closed = False

    async def async_load(self) -> None:
        try:
            stored = await self._store.async_load()
        except Exception:  # noqa: BLE001 - an unreadable file must not stop the lock from loading
            _LOGGER.warning("Rav-Bariach: the saved door state could not be read; starting without it")
            return
        self.state = Memory.from_stored(stored)
        self._saved = self.state

    def update(self, state: Memory) -> None:
        self.state = state
        if self._closed or state == self._saved:
            return
        if self._writer is None or self._writer.done():
            self._writer = self._hass.async_create_background_task(
                self._write(), f"{DOMAIN}_save_door_state"
            )

    async def _write(self) -> None:
        while self.state != self._saved:
            writing = self.state
            try:
                await self._store.async_save(writing.as_stored())
            except Exception:  # noqa: BLE001 - a full disk must not fail a door command
                _LOGGER.warning("Rav-Bariach: the door state could not be saved; will try again")
                return
            self._saved = writing

    async def async_close(self) -> None:
        """Finish writing and write nothing afterwards."""
        self._closed = True
        if self._writer is not None:
            await self._writer
        await self._write()


async def async_forget(hass: HomeAssistant, entry_id: str) -> None:
    await _store(hass, entry_id).async_remove()
