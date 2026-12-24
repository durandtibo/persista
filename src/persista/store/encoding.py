r"""Provide the conversions of keys and payloads to bytes that the
stores share."""

from __future__ import annotations

__all__ = ["encode_key", "encode_keys", "payload_to_bytes"]

import contextlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from persista.store.types import Payload


def encode_key(key: str, *, store: str) -> bytes:
    r"""Encode a key in UTF-8.

    Args:
        key: The key.
        store: The name of the store, shown in the error message.

    Returns:
        The key in UTF-8.

    Raises:
        ValueError: If the key contains a lone surrogate.

    Example:
        ```pycon
        >>> from persista.store.encoding import encode_key
        >>> encode_key("é", store="RedisStore")
        b'\xc3\xa9'

        ```
    """
    try:
        return key.encode()
    except UnicodeEncodeError as exc:
        msg = f"A key of {store} must be valid Unicode, but it has a lone surrogate: {key!r}"
        raise ValueError(msg) from exc


def encode_keys(keys: list[str], *, store: str) -> list[bytes]:
    r"""Encode several keys in UTF-8.

    Args:
        keys: The keys.
        store: The name of the store, shown in the error message.

    Returns:
        The keys in UTF-8, in the same order.

    Raises:
        ValueError: If a key contains a lone surrogate.

    Example:
        ```pycon
        >>> from persista.store.encoding import encode_keys
        >>> encode_keys(["a", "b"], store="RedisStore")
        [b'a', b'b']

        ```
    """
    # Fast path: encode all the keys at once.
    with contextlib.suppress(UnicodeEncodeError):
        return list(map(str.encode, keys))
    # A key is invalid: encode them one by one to report it.
    return [encode_key(key, store=store) for key in keys]


def payload_to_bytes(payload: Payload) -> bytes:
    r"""Return the bytes of a payload.

    Args:
        payload: A payload of a codec.

    Returns:
        The payload. A ``str`` is encoded in UTF-8.

    Example:
        ```pycon
        >>> from persista.store.encoding import payload_to_bytes
        >>> payload_to_bytes("{}"), payload_to_bytes(b"{}")
        (b'{}', b'{}')

        ```
    """
    return payload.encode() if isinstance(payload, str) else payload
