"""Which door position to show: the cloud's reading or the last command sent.

Some locks are driven by the hub over a one-way radio link. The cloud then
keeps the position from the last time the lock's info was read, which a later
command does not update, so on its own it can report the opposite of what the
door was just told to do.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


def _stamp(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


@dataclass(frozen=True)
class Command:
    """A door command the cloud accepted.

    `info_mark` is the cloud's lock-info stamp just before the command went
    out. Stamps are only ever compared with each other, never with a clock:
    the cloud does not issue them in UTC.
    """

    locked: bool
    info_mark: int

    def as_stored(self) -> dict[str, Any]:
        return {"locked": self.locked, "info_mark": self.info_mark}

    @classmethod
    def from_stored(cls, stored: Any) -> Command | None:
        if not isinstance(stored, dict):
            return None
        locked, info_mark = stored.get("locked"), _stamp(stored.get("info_mark"))
        if not isinstance(locked, bool) or info_mark is None:
            return None
        return cls(locked=locked, info_mark=info_mark)


def cloud_has_news(info_at: Any, command: Command) -> bool:
    """True once the cloud holds lock info taken after the command."""
    stamp = _stamp(info_at)
    return stamp is None or stamp > command.info_mark


def shown_position(reading: dict[str, Any], command: Command | None) -> tuple[bool | None, bool]:
    """(locked, assumed) for a reading and the last accepted command, if any.

    An accepted command says the hub was asked to move the bolt, not that the
    bolt moved, so a position taken from one is always marked as assumed.
    """
    if command is None or cloud_has_news(reading.get("info_at"), command):
        return reading.get("locked"), False
    return command.locked, True
