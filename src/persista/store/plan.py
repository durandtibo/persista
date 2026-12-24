r"""Provide the rules of the conflicts: between the pairs of one write,
and with the values that exist."""

from __future__ import annotations

__all__ = ["build_plan", "collect_items"]

from typing import TYPE_CHECKING, Any

from persista.store.codec import decode_items, payload_decoder, validate_is_dict

if TYPE_CHECKING:
    from collections.abc import Iterable

    from persista.store.codec import Codec
    from persista.store.types import OnConflict, Payload, Plan


def build_plan(items: dict[str, Payload], on_conflict: OnConflict, codec: Codec) -> Plan:
    r"""Build the plan that writes ``items`` with a conflict strategy.

    :class:`~persista.store.BaseStore` gives this plan to the ``_update``
    method of a backend, which reads the existing keys, calls the plan,
    and writes its result atomically.

    Args:
        items: The payloads to write, keyed by their unique key. The
            plan does not modify it.
        on_conflict: The normalized strategy for the keys that already
            exist. See :meth:`~persista.store.BaseStore.set` for the
            meaning of each option.
        codec: The codec of the store, used by ``"merge"`` to decode the
            two values and encode the merged one.

    Returns:
        A function that takes the payloads of the existing keys and
        returns the payloads to write. It raises ``KeyError`` if
        ``on_conflict`` is ``"raise"`` and a key of ``items`` exists, and
        :class:`~persista.store.DecodeError` if ``on_conflict`` is
        ``"merge"`` and a payload cannot be decoded.

    Example:
        ```pycon
        >>> from persista.store import JsonCodec
        >>> from persista.store.plan import build_plan
        >>> plan = build_plan({"a": '{"y": 2}', "b": '{"y": 3}'}, "merge", JsonCodec())
        >>> plan({"a": '{"x": 1}'})
        {'a': '{"x": 1, "y": 2}', 'b': '{"y": 3}'}

        ```
    """

    def plan(existing: dict[str, Payload]) -> dict[str, Payload]:
        r"""Return the payloads to write.

        Args:
            existing: The payloads of the keys that exist in the store.
                Keys that are not in ``items`` are ignored.

        Returns:
            The payloads to write.

        Raises:
            KeyError: If ``on_conflict`` is ``"raise"`` and a key of
                ``items`` exists.
            DecodeError: If ``on_conflict`` is ``"merge"`` and a payload
                cannot be decoded.
        """
        conflicts = items.keys() & existing.keys()
        if not conflicts or on_conflict == "overwrite":
            return dict(items)
        if on_conflict == "raise":
            msg = f"Key(s) already exist in the store: {sorted(conflicts)}"
            raise KeyError(msg)
        if on_conflict == "skip":
            return {key: payload for key, payload in items.items() if key not in conflicts}
        decode = payload_decoder(codec)
        keys = [key for key in items if key in conflicts]
        old = decode_items(decode, {key: existing[key] for key in keys})
        new = decode_items(decode, {key: items[key] for key in keys})
        return {
            key: codec.encode({**old[key], **new[key]}) if key in conflicts else payload
            for key, payload in items.items()
        }

    return plan


def collect_items(
    pairs: Iterable[tuple[str, dict[str, Any]]], on_conflict: OnConflict
) -> dict[str, dict[str, Any]]:
    r"""Collect the pairs of one write, resolving those that share a key.

    Two pairs of a key follow ``on_conflict``, like two writes: the
    result does not depend on how the pairs are split into batches.

    Args:
        pairs: The ``(key, value)`` pairs to write, in order.
        on_conflict: The normalized strategy. See
            :meth:`~persista.store.BaseStore.set` for the meaning of each
            option.

    Returns:
        The value of each key, in the order in which each key first
        appears. The values of ``pairs`` are not modified.

    Raises:
        KeyError: If ``on_conflict`` is ``"raise"`` and a key appears
            more than once.
        TypeError: If ``on_conflict`` is ``"merge"`` and a value of a
            repeated key is not a ``dict``.

    Example:
        ```pycon
        >>> from persista.store.plan import collect_items
        >>> collect_items([("a", {"x": 1}), ("a", {"y": 2})], "merge")
        {'a': {'x': 1, 'y': 2}}
        >>> collect_items([("a", {"x": 1}), ("a", {"y": 2})], "skip")
        {'a': {'x': 1}}

        ```
    """
    items: dict[str, dict[str, Any]] = {}
    duplicates: set[str] = set()
    for key, value in pairs:
        if key not in items or on_conflict == "overwrite":
            items[key] = value
        elif on_conflict == "merge":
            validate_is_dict(items[key])
            validate_is_dict(value)
            items[key] = {**items[key], **value}
        elif on_conflict == "raise":
            duplicates.add(key)
    if duplicates:
        msg = f"Key(s) appear more than once: {sorted(duplicates)}"
        raise KeyError(msg)
    return items
