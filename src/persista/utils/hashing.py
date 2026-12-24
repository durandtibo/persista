r"""Contain utilities to hash data."""

from __future__ import annotations

__all__ = ["hash_bytes"]

import hashlib


def hash_bytes(value: bytes) -> str:
    r"""Return the BLAKE2b hash of bytes.

    Identifiers that are already stored depend on the output, so the
    algorithm and the digest size must not change.

    Args:
        value: The bytes to hash.

    Returns:
        The hash, a lowercase hexadecimal string of 64 characters.

    Example:
        ```pycon
        >>> from persista.utils.hashing import hash_bytes
        >>> len(hash_bytes(b"hello"))
        64

        ```
    """
    return hashlib.blake2b(value, digest_size=32).hexdigest()
