"""Which door position to show: the cloud's reading or the last command sent.

Some locks are driven by the hub over a one-way radio link. The cloud then
keeps the position from the last time the lock's info was read, which a later
command does not update, so on its own it can report the opposite of what the
door was just told to do.

Every reading carries the stamp of the lock info behind it. Stamps are only
ever compared with each other, never with a clock: the cloud does not issue
them in UTC.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any


def _stamp(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _optional_stamp_ok(value: Any) -> bool:
    return value is None or _stamp(value) is not None


@dataclass(frozen=True)
class Command:
    """A door command the cloud accepted.

    `mark` is the newest stamp seen before the command was sent, `floor` the
    stamp of the first reading taken after it was accepted. Info stamped above
    the floor reached the cloud after the command; info between the two may
    have arrived on either side of it.
    """

    locked: bool
    mark: int | None
    floor: int | None = None

    def as_stored(self) -> dict[str, Any]:
        return {"locked": self.locked, "mark": self.mark, "floor": self.floor}

    @classmethod
    def from_stored(cls, stored: Any) -> Command | None:
        if not isinstance(stored, dict) or not isinstance(stored.get("locked"), bool):
            return None
        if "mark" not in stored or not _optional_stamp_ok(stored["mark"]):
            return None
        if not _optional_stamp_ok(stored.get("floor")):
            return None
        return cls(locked=stored["locked"], mark=stored["mark"], floor=stored.get("floor"))


def judge(
    reading: dict[str, Any], command: Command | None, *, taken_after: bool = True
) -> tuple[bool | None, bool, Command | None]:
    """(locked, assumed, command to keep) for a reading and the last accepted command.

    `taken_after` is False for a reading that may have been taken before the
    command was accepted; such a reading cannot serve as the floor.

    An accepted command says the hub was asked to move the bolt, not that the
    bolt moved, so a position taken from one is always marked as assumed. When
    the reading contradicts the command and their order cannot be told, the
    position is unknown.
    """
    if command is None:
        return reading.get("locked"), False, None

    stamp = _stamp(reading.get("info_at"))
    agrees = reading.get("locked") is command.locked
    is_news = predates = False
    if stamp is not None and command.mark is not None:
        if command.floor is None and taken_after and stamp >= command.mark:
            command = replace(command, floor=stamp)
        if command.floor is None:
            predates = stamp == command.mark
        elif stamp > command.floor:
            is_news = True
        elif stamp == command.floor:
            predates = stamp == command.mark
            is_news = not predates and agrees

    if is_news:
        return reading.get("locked"), False, None
    if predates or agrees:
        return command.locked, True, command
    return None, True, command
