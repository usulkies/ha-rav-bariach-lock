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


def _is_optional_stamp(value: Any) -> bool:
    return value is None or _stamp(value) is not None


@dataclass(frozen=True)
class Command:
    """A door command the cloud accepted.

    `locked` is None for a command that may or may not have been delivered.
    `mark` is the newest stamp seen before the command was sent, `floor` the
    stamp of the first reading taken after it was accepted. Info stamped above
    the floor reached the cloud after the command; info above the mark but not
    above the floor may have arrived on either side of it.
    """

    locked: bool | None
    mark: int | None
    floor: int | None = None


@dataclass(frozen=True)
class Memory:
    """What is known so far: the newest lock info seen and the last accepted command.

    `high_locked` is None when that info was reported with two different positions.
    """

    high: int | None = None
    high_locked: bool | None = None
    command: Command | None = None

    def as_stored(self) -> dict[str, Any]:
        command = self.command
        return {
            "high": self.high,
            "high_locked": self.high_locked,
            "command": None
            if command is None
            else {"locked": command.locked, "mark": command.mark, "floor": command.floor},
        }

    @classmethod
    def from_stored(cls, stored: Any) -> Memory:
        """Rebuild a saved memory; anything unusable starts from nothing."""
        if not isinstance(stored, dict):
            return cls()
        high, high_locked, raw = stored.get("high"), stored.get("high_locked"), stored.get("command")
        if not _is_optional_stamp(high) or high_locked not in (True, False, None):
            return cls()
        command = None
        if raw is not None:
            if (
                not isinstance(raw, dict)
                or "locked" not in raw
                or "mark" not in raw
                or raw["locked"] not in (True, False, None)
                or not _is_optional_stamp(raw.get("mark"))
                or not _is_optional_stamp(raw.get("floor"))
            ):
                return cls()
            command = Command(locked=raw["locked"], mark=raw.get("mark"), floor=raw.get("floor"))
        return cls(high=high, high_locked=high_locked, command=command)


def judge(
    reading: dict[str, Any], memory: Memory, *, taken_after: bool = True
) -> tuple[bool | None, bool, Memory]:
    """(locked, uncertain, memory to keep) for a reading and what was known before it.

    `taken_after` is False for a reading that may have been taken before the
    last command was accepted; such a reading cannot serve as its floor.

    An accepted command says the hub was asked to move the bolt, not that the
    bolt moved, so a position taken from one is always uncertain. A reading
    that contradicts what is known without being provably newer leaves the
    position unknown.
    """
    locked = reading.get("locked")
    stamp = _stamp(reading.get("info_at"))
    command = memory.command
    # Info older than something already seen, or undated, proves nothing new.
    dated = stamp is not None and (memory.high is None or stamp >= memory.high)

    if dated:
        # The same info reported with a second position settles neither.
        disputed = stamp == memory.high and locked != memory.high_locked
        memory = replace(memory, high=stamp, high_locked=None if disputed else locked)

    if command is None:
        if dated or memory.high is None or locked == memory.high_locked:
            shown = memory.high_locked if dated else locked
            return shown, shown is None, memory
        return None, True, memory

    predates = False
    if dated:
        if command.floor is not None and stamp > command.floor:
            return memory.high_locked, memory.high_locked is None, replace(memory, command=None)
        if command.floor is None and taken_after:
            memory = replace(memory, command=replace(command, floor=stamp))
        predates = stamp == command.mark
    if predates or locked is command.locked:
        return command.locked, True, memory
    return None, True, memory
