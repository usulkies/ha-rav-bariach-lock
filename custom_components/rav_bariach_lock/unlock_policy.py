"""Decides whether Home Assistant may send an unlock to the front door.

Every unlock from this integration passes through `unlock_permitted`. Locking
is never gated. The cloud API itself asks for no code, so this function is the
only thing standing between a Home Assistant service call and an open door.
"""
from __future__ import annotations


def unlock_permitted(caller_allowed: bool, code_configured: bool, code_correct: bool) -> bool:
    """Return True only if this unlock request should be sent to the door.

    caller_allowed:  the call was made by a Home Assistant user the owner put on
                     the unlock list. False for anything without a user behind
                     it, which includes automations.
    code_configured: the owner saved an unlock code in the integration's options.
    code_correct:    the caller supplied a code and it matches the saved one.

    Being on the list is always required; nobody is on it until the owner adds
    them. A configured code is required on top of that, never instead of it.
    """
    if not caller_allowed:
        return False
    return code_correct or not code_configured
