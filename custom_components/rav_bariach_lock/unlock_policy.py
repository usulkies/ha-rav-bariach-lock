"""Decides whether Home Assistant may send an unlock to the front door.

Every unlock from this integration passes through `unlock_permitted`. Locking
is never gated. The cloud API itself asks for no code, so this function is the
only thing standing between a Home Assistant service call and an open door.
"""
from __future__ import annotations


def unlock_permitted(code_configured: bool, code_correct: bool) -> bool:
    """Return True only if this unlock request should be sent to the door.

    code_configured: the owner saved an unlock code in the integration's options.
    code_correct:    the caller supplied a code and it matches the saved one.
                     Always False when no code is configured.

    TODO(owner): write the policy. Until then every unlock is refused.
    The decision to make: when no code is configured, should Home Assistant be
    able to unlock at all, or only the vendor app?
    """
    return False
