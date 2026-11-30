"""Decides whether Home Assistant may send an unlock to the front door.

Every unlock from this integration passes through `unlock_permitted`. Locking
is never gated. The cloud API itself asks for no code, so this function is the
only thing standing between a Home Assistant service call and an open door.
"""
from __future__ import annotations


def unlock_permitted(entered_code: str | None, configured_code: str | None) -> bool:
    """Return True only if this unlock request should be sent to the door.

    entered_code:    what the caller typed in the Home Assistant code prompt,
                     or passed as `code:` in a service call; None when absent.
    configured_code: the code saved in the integration's options, or None when
                     the owner has not set one.

    TODO(owner): write the policy. Until then every unlock is refused.
    Things to decide:
      - No code configured: refuse (unlock only from the vendor app), or allow?
      - Comparing codes: `hmac.compare_digest` avoids leaking how many leading
        digits matched through timing.
    """
    return False
