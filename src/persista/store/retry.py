r"""Provide the pause of the writes that conflict, for the stores whose
writes are optimistic."""

from __future__ import annotations

__all__ = ["retry_delay"]

import secrets

# The longest pause, in milliseconds, before a write runs again.
_MAX_RETRY_DELAY_MS = 100


def retry_delay(attempt: int) -> float:
    r"""Return the pause before a write that conflicted runs again.

    Args:
        attempt: The number of pauses already made.

    Returns:
        A random number of seconds, at most ``2**attempt`` milliseconds and
        at most 0.1 second, so that the writers that conflicted do not
        conflict again.

    Example:
        ```pycon
        >>> from persista.store.retry import retry_delay
        >>> 0.0 <= retry_delay(3) <= 0.008
        True

        ```
    """
    limit = min(2 ** min(attempt, 10), _MAX_RETRY_DELAY_MS)
    return secrets.randbelow(limit * 1000 + 1) / 1_000_000
