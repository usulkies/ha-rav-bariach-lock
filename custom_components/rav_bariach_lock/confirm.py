"""Confirm a door command by reading the state back from the cloud."""
from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Iterable

# The hub relays the command over BLE and reports back several seconds later,
# so the first read waits and later ones give a slow door time to finish.
CONFIRM_DELAYS_SECONDS = (6, 6, 10)


async def wait_for_lock_state(
    fetch: Callable[[], Awaitable[dict[str, Any]]],
    expected_locked: bool,
    delays: Iterable[float] = CONFIRM_DELAYS_SECONDS,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict[str, Any] | None:
    """Poll until an online hub reports the expected state.

    Returns the last reading obtained, or None if no read succeeded. The caller
    publishes that reading as the truth; nothing here assumes the command worked.
    """
    last: dict[str, Any] | None = None
    for delay in delays:
        await sleep(delay)
        try:
            last = await fetch()
        except Exception:  # noqa: BLE001 - a failed read only means "not confirmed yet"
            continue
        if last.get("available") and last.get("locked") is expected_locked:
            break
    return last
