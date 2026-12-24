r"""Near-duplicate record detection using MinHash/LSH."""

from __future__ import annotations

from coola.validation import validate_gt, validate_int

__all__ = ["find_near_duplicate_record_ids"]

import hashlib
from typing import TYPE_CHECKING, Any

from persista.record.equality import encode_value

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from persista.record import Record


def _base_hash(item: bytes, seed: int) -> int:
    """Hash the encoding of a ``(key, value)`` item of metadata with a
    given seed."""
    digest = hashlib.sha256(b"%d:%s" % (seed, item)).digest()
    return int.from_bytes(digest[:8], "big")


def _minhash_signature(metadata: Mapping[str, Any], num_hashes: int) -> tuple[int, ...]:
    """Compute a MinHash signature for a record's metadata.

    Treats the metadata as a set of ``(key, value)`` tokens, encoded by
    :func:`persista.record.equality.encode_value`, and computes
    ``num_hashes`` independent minimum hash values over that set,
    approximating the Jaccard similarity between two records' metadata
    sets by the fraction of signature positions on which they agree.
    """
    items = [encode_value((key, value)) for key, value in metadata.items()]
    if not items:
        # Empty metadata: distinct sentinel per position, so two empty
        # records agree everywhere and match nothing else.
        return tuple(-1 for _ in range(num_hashes))
    return tuple(min(_base_hash(item, seed) for item in items) for seed in range(num_hashes))


def find_near_duplicate_record_ids(
    records: Iterable[Record],
    *,
    num_hashes: int = 32,
    num_bands: int = 8,
) -> list[list[Any]]:
    r"""Group record ids whose metadata is *approximately* similar,
    using MinHash signatures and locality-sensitive hashing (LSH)
    banding.

    Unlike ``find_duplicate_record_ids`` (which only groups records
    with equal metadata), this catches records whose
    metadata overlaps substantially but not completely - e.g. the same
    document re-ingested with one extra or corrected field, or
    metadata differing only in a timestamp key.

    Each record's metadata is treated as a set of ``(key, value)``
    tokens: two tokens are the same if their keys and their values are
    equal as defined by :mod:`persista.record.equality`. A
    ``num_hashes``-sized MinHash signature approximates the Jaccard
    similarity between two records' token sets; signatures are then
    split into ``num_bands`` bands, and any two records sharing an
    identical band are considered candidate near-duplicates and
    merged into the same group (via union-find). More bands (with
    fewer rows each) increases recall (catches less similar pairs) at
    the cost of more false positives; fewer bands does the opposite.
    The result is therefore approximate: records with equal metadata
    are always grouped (unless the metadata are empty), but similar
    records can be missed, and quite different ones can be grouped.

    Records are consumed one at a time, so this works with generators
    or other iterables whose full contents cannot fit in memory for
    the signature computation itself, though - like
    ``find_duplicate_record_ids`` - the signatures and grouping
    structure are retained for the whole corpus, so memory usage
    grows with the number of records (O(number of records x
    num_hashes)).

    Args:
        records: A list, generator, or other iterable of
            ``persista.record.Record`` objects. Consumed exactly once;
            if a generator/iterator is passed in, it will be exhausted
            by this call.
        num_hashes: Number of hash functions in each MinHash
            signature. Must be positive and evenly divisible by
            ``num_bands``.
        num_bands: Number of LSH bands the signature is split into.
            Must be positive and evenly divide ``num_hashes``.

    Returns:
        A list of groups of record ``id``s considered near-duplicates
        of each other, in the order their records were encountered.
        Each group contains two or more ids. Records with no
        near-duplicate are not included. Records with empty metadata
        are never grouped with each other or with anything else.

    Raises:
        TypeError: If ``num_hashes`` or ``num_bands`` is not an ``int``.
        ValueError: If ``num_hashes`` or ``num_bands`` is not positive, if
            ``num_hashes`` is not evenly divisible by ``num_bands``, or if
            the metadata of a record contains ``NaN`` or a value that
            contains itself.
        TypeError: If the metadata of a record contains an object that
            cannot be compared (see :mod:`persista.record.equality`).

    Example:
        ```pycon
        >>> from persista.record import Record
        >>> from persista.record.analysis import find_near_duplicate_record_ids
        >>> records = [
        ...     Record(id="a", metadata={"source": "a.pdf", "page": 1, "lang": "en"}),
        ...     Record(id="b", metadata={"source": "a.pdf", "page": 1, "lang": "fr"}),
        ...     Record(id="c", metadata={"source": "z.pdf", "page": 9}),
        ... ]
        >>> find_near_duplicate_record_ids(records, num_hashes=4, num_bands=4)
        [['a', 'b']]

        ```

    See Also:
        ``find_duplicate_record_ids``: an exact variant that only
        groups records with equal metadata.
    """
    validate_int(num_hashes, name="num_hashes")
    validate_gt(num_hashes, 0, name="num_hashes")
    validate_int(num_bands, name="num_bands")
    validate_gt(num_bands, 0, name="num_bands")
    if num_hashes % num_bands != 0:
        msg = f"num_hashes ({num_hashes}) must be evenly divisible by num_bands ({num_bands})"
        raise ValueError(msg)
    rows_per_band = num_hashes // num_bands

    ids: list[Any] = []
    signatures: list[tuple[int, ...]] = []
    for record in records:
        ids.append(record.id)
        signatures.append(_minhash_signature(record.metadata, num_hashes))

    union_find = _UnionFind(len(ids))
    for band in range(num_bands):
        start = band * rows_per_band
        _union_band(signatures, start, start + rows_per_band, union_find)

    groups: dict[int, list[Any]] = {}
    for i, record_id in enumerate(ids):
        groups.setdefault(union_find.find(i), []).append(record_id)
    return [group for group in groups.values() if len(group) > 1]


class _UnionFind:
    r"""Disjoint-set structure with path compression."""

    def __init__(self, size: int) -> None:
        self._parent = list(range(size))

    def find(self, i: int) -> int:
        while self._parent[i] != i:
            self._parent[i] = self._parent[self._parent[i]]
            i = self._parent[i]
        return i

    def union(self, i: int, j: int) -> None:
        root_i, root_j = self.find(i), self.find(j)
        if root_i != root_j:
            self._parent[root_j] = root_i


def _union_band(
    signatures: list[tuple[int, ...]], start: int, end: int, union_find: _UnionFind
) -> None:
    r"""Merge records whose signatures share an identical band."""
    buckets: dict[tuple[int, ...], int] = {}
    for i, signature in enumerate(signatures):
        if signature[start] == -1:
            # Sentinel signature (empty metadata) - never bucket together.
            # Checking only position `start` is sufficient because
            # _minhash_signature applies the -1 sentinel uniformly to every
            # position when metadata is empty, so no partial band can be -1.
            continue
        band_key = signature[start:end]
        if band_key in buckets:
            union_find.union(i, buckets[band_key])
        else:
            buckets[band_key] = i
