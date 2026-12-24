from __future__ import annotations

import math
import weakref
from typing import TYPE_CHECKING

import pytest

from persista.record import Record
from persista.record.analysis import find_orphan_references

if TYPE_CHECKING:
    from collections.abc import Iterator

############################################
#     Tests for find_orphan_references     #
############################################


class WeakRecord(Record):
    r"""A record that can be weakly referenced."""


def test_find_orphan_references_no_orphans() -> None:
    records = [
        Record(id="doc1", metadata={}),
        Record(id="chunk1", metadata={"parent_id": "doc1"}),
    ]
    assert find_orphan_references(records, reference_key="parent_id") == []


def test_find_orphan_references_one_orphan() -> None:
    records = [
        Record(id="doc1", metadata={}),
        Record(id="chunk1", metadata={"parent_id": "missing"}),
    ]
    assert find_orphan_references(records, reference_key="parent_id") == ["chunk1"]


def test_find_orphan_references_multiple_orphans_in_order() -> None:
    records = [
        Record(id="chunk1", metadata={"parent_id": "missing1"}),
        Record(id="chunk2", metadata={"parent_id": "missing2"}),
    ]
    assert find_orphan_references(records, reference_key="parent_id") == [
        "chunk1",
        "chunk2",
    ]


def test_find_orphan_references_missing_key_not_an_orphan() -> None:
    records = [Record(id="a", metadata={})]
    assert find_orphan_references(records, reference_key="parent_id") == []


def test_find_orphan_references_none_value_not_an_orphan() -> None:
    records = [Record(id="a", metadata={"parent_id": None})]
    assert find_orphan_references(records, reference_key="parent_id") == []


def test_find_orphan_references_empty_input() -> None:
    assert find_orphan_references([], reference_key="parent_id") == []


def test_find_orphan_references_self_reference_not_orphan() -> None:
    records = [Record(id="a", metadata={"parent_id": "a"})]
    assert find_orphan_references(records, reference_key="parent_id") == []


def test_find_orphan_references_accepts_single_use_generator() -> None:
    """A single-use generator must work, not just a re-iterable list."""

    def gen() -> Iterator[Record]:
        yield Record(id="doc1", metadata={})
        yield Record(id="chunk1", metadata={"parent_id": "missing"})

    assert find_orphan_references(gen(), reference_key="parent_id") == ["chunk1"]


@pytest.mark.parametrize("reference", [1, 1.0, True, b"1", ("1",), math.nan])
def test_find_orphan_references_reference_of_another_type(reference: object) -> None:
    records = [Record(id="1"), Record(id="b", metadata={"parent_id": reference})]
    assert find_orphan_references(records, reference_key="parent_id") == ["b"]


def test_find_orphan_references_unhashable_reference() -> None:
    records = [Record(id="a", metadata={"parent_id": ["a"]})]
    with pytest.raises(TypeError, match=r"unhashable type|as a set element"):
        find_orphan_references(records, reference_key="parent_id")


def test_find_orphan_references_does_not_keep_the_records() -> None:
    alive: list[bool] = []

    def gen() -> Iterator[Record]:
        first = WeakRecord(id="a", metadata={"parent_id": "b"})
        reference = weakref.ref(first)
        yield first
        del first
        yield WeakRecord(id="b")
        yield WeakRecord(id="c")
        alive.append(reference() is not None)

    find_orphan_references(gen(), reference_key="parent_id")
    assert alive == [False]


def test_find_orphan_references_does_not_modify_input() -> None:
    records = [Record(id="a", metadata={"parent_id": "b"})]
    find_orphan_references(records, reference_key="parent_id")
    assert records == [Record(id="a", metadata={"parent_id": "b"})]
