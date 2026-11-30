"""Confirm a door command against fresh readings taken after it."""
from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Iterable

# The hub relays the command over BLE and reports back several seconds later,
# so the first read waits and later ones give a slow door time to finish.
CONFIRM_DELAYS_SECONDS = (6, 6, 10)


async def wait_for_lock_state(
    read: Callable[[], Awaitable[dict[str, Any] | None]],
    expected_locked: bool,
    delays: Iterable[float] = CONFIRM_DELAYS_SECONDS,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    is_current: Callable[[], bool] = lambda: True,
) -> bool:
    """Read until an online hub reports the expected state; True if it did.

    `read` takes a fresh reading and returns None when that failed. It is the
    reader's job to record what it saw; nothing is cached or assumed here.
    `is_current` turns False once a newer command has taken over, which ends
    the wait without another read.
    """
    for delay in delays:
        await sleep(delay)
        if not is_current():
            return False
        reading = await read()
        if reading and reading.get("available") and reading.get("locked") is expected_locked:
            return True
    return False
