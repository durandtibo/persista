r"""Define when two metadata values of records are equal.

The identifiers derived by :meth:`persista.record.Record.from_metadata`
and the analyses of :mod:`persista.record.analysis` use this equality. It
is the canonical encoding of :mod:`persista.utils.canonical`, with the
values encoded as :func:`persista.store.predicate.values_equal`, which
the filters and ``Record.__eq__`` use, compares them:

- ``1``, ``"1"`` and ``True`` are three different values;
- ``1`` and ``1.0`` are equal, and so are ``0.0`` and ``-0.0``;
- the order of the keys of a ``dict`` does not matter;
- a ``list`` and a ``tuple`` with equal items are equal, and so are a
  ``set`` and a ``frozenset``: JSON does not tell them apart;
- ``NaN`` is equal to nothing, so a value that contains it raises
  ``ValueError``;
- only ``None``, ``bool``, ``int``, ``float``, ``str``, ``bytes``, ``list``,
  ``tuple``, ``dict``, ``set`` and ``frozenset`` can be compared. Any other
  object, such as a ``datetime``, a ``Decimal`` or an instance of a
  subclass of these types, raises ``TypeError``.
"""

from __future__ import annotations

__all__ = ["encode_value", "hash_metadata", "is_unordered_value"]

import math
from typing import TYPE_CHECKING, Any

from persista.utils.canonical import encode_canonical
from persista.utils.hashing import hash_bytes

if TYPE_CHECKING:
    from collections.abc import Mapping


def is_unordered_value(value: Any) -> bool:
    r"""Indicate whether a metadata value has no place in an order.

    The range filter and the sort of the records leave such a value out,
    as they leave out a record without the key.

    Args:
        value: The value to check.

    Returns:
        ``True`` if ``value`` is ``None``, which is an absent value, or a
        ``float`` ``NaN``, which is not ordered.

    Example:
        ```pycon
        >>> from persista.record.equality import is_unordered_value
        >>> is_unordered_value(None), is_unordered_value(float("nan")), is_unordered_value(0)
        (True, True, False)

        ```
    """
    return value is None or (isinstance(value, float) and math.isnan(value))


def encode_value(value: Any) -> bytes:
    r"""Encode a metadata value, so that equal values have the same
    encoding.

    Args:
        value: The value to encode.

    Returns:
        The encoding. Two values are equal if and only if they have the
        same encoding.

    Raises:
        TypeError: If ``value`` is, or contains, an object of a type that
            cannot be compared.
        ValueError: If ``value`` contains ``NaN``, or contains itself.
        RecursionError: If ``value`` is nested too deeply for the
            recursion limit of Python.

    Example:
        ```pycon
        >>> from persista.record.equality import encode_value
        >>> encode_value([1]) == encode_value([1.0])
        True
        >>> encode_value(1) == encode_value(True)
        False

        ```
    """
    return encode_canonical(value, numbers_by_value=True)


def hash_metadata(metadata: Mapping[str, Any]) -> str:
    r"""Hash the metadata of a record, so that equal metadata have the
    same hash.

    Args:
        metadata: The metadata to hash. Any mapping is hashed as a
            ``dict`` with the same items, for example the read-only
            metadata of a record.

    Returns:
        The BLAKE2b hash of the encoding of the metadata (see
        :func:`encode_value`), as 64 hexadecimal characters.

    Raises:
        TypeError: If a value of ``metadata`` is, or contains, an object
            of a type that cannot be compared.
        ValueError: If ``metadata`` contains ``NaN``, or a value that
            contains itself.
        RecursionError: If ``metadata`` is nested too deeply for the
            recursion limit of Python.

    Example:
        ```pycon
        >>> from persista.record.equality import hash_metadata
        >>> hash_metadata({"page": 1}) == hash_metadata({"page": 1.0})
        True
        >>> hash_metadata({"page": 1}) == hash_metadata({"page": "1"})
        False

        ```
    """
    return hash_bytes(encode_value(dict(metadata)))
