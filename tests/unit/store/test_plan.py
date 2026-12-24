from __future__ import annotations

import pytest

from persista.store.codec import DecodeError, JsonCodec, PickleCodec
from persista.store.plan import build_plan, collect_items

ITEMS = {"a": '{"y": 2}', "b": '{"y": 3}'}
EXISTING = {"a": '{"x": 1, "y": 1}'}


################################
#     Tests for build_plan     #
################################


@pytest.mark.parametrize("on_conflict", ["raise", "skip", "overwrite", "merge"])
def test_build_plan_without_conflict(on_conflict: str) -> None:
    assert build_plan(ITEMS, on_conflict, JsonCodec())({}) == ITEMS


def test_build_plan_without_conflict_returns_new_dict() -> None:
    assert build_plan(ITEMS, "raise", JsonCodec())({}) is not ITEMS


def test_build_plan_raise() -> None:
    plan = build_plan(ITEMS, "raise", JsonCodec())
    with pytest.raises(KeyError, match=r"already exist in the store: \['a'\]"):
        plan(EXISTING)


def test_build_plan_raise_lists_sorted_keys() -> None:
    plan = build_plan(ITEMS, "raise", JsonCodec())
    with pytest.raises(KeyError, match=r"\['a', 'b'\]"):
        plan({"b": "{}", "a": "{}"})


def test_build_plan_skip() -> None:
    assert build_plan(ITEMS, "skip", JsonCodec())(EXISTING) == {"b": '{"y": 3}'}


def test_build_plan_skip_every_key() -> None:
    assert build_plan(ITEMS, "skip", JsonCodec())({"a": "{}", "b": "{}"}) == {}


def test_build_plan_overwrite() -> None:
    assert build_plan(ITEMS, "overwrite", JsonCodec())(EXISTING) == ITEMS


def test_build_plan_merge() -> None:
    assert build_plan(ITEMS, "merge", JsonCodec())(EXISTING) == {
        "a": '{"x": 1, "y": 2}',
        "b": '{"y": 3}',
    }


def test_build_plan_merge_is_shallow() -> None:
    plan = build_plan({"a": '{"n": {"y": 2}}'}, "merge", JsonCodec())
    assert plan({"a": '{"n": {"x": 1}}'}) == {"a": '{"n": {"y": 2}}'}


def test_build_plan_merge_uses_codec() -> None:
    codec = PickleCodec()
    plan = build_plan({"a": codec.encode({"y": (2,)})}, "merge", codec)
    merged = plan({"a": codec.encode({1: "x"})})["a"]
    assert codec.decode(merged) == {1: "x", "y": (2,)}


@pytest.mark.parametrize("on_conflict", ["raise", "skip", "overwrite", "merge"])
def test_build_plan_ignores_other_existing_keys(on_conflict: str) -> None:
    assert build_plan(ITEMS, on_conflict, JsonCodec())({"c": "{}"}) == ITEMS


@pytest.mark.parametrize("on_conflict", ["skip", "overwrite", "merge"])
def test_build_plan_can_be_called_again(on_conflict: str) -> None:
    plan = build_plan(ITEMS, on_conflict, JsonCodec())
    assert plan(EXISTING) == plan(EXISTING)


@pytest.mark.parametrize("on_conflict", ["skip", "overwrite", "merge"])
def test_build_plan_does_not_mutate_inputs(on_conflict: str) -> None:
    items = dict(ITEMS)
    existing = dict(EXISTING)
    build_plan(items, on_conflict, JsonCodec())(existing)
    assert (items, existing) == (ITEMS, EXISTING)


###################################
#     Tests for collect_items     #
###################################


PAIRS = (("a", {"x": 1, "y": 1}), ("b", {"x": 2}), ("a", {"y": 3}))


@pytest.mark.parametrize("on_conflict", ["raise", "skip", "overwrite", "merge"])
def test_collect_items_empty(on_conflict: str) -> None:
    assert collect_items([], on_conflict) == {}


@pytest.mark.parametrize(
    ("on_conflict", "expected"),
    [
        ("overwrite", {"a": {"y": 3}, "b": {"x": 2}}),
        ("skip", {"a": {"x": 1, "y": 1}, "b": {"x": 2}}),
        ("merge", {"a": {"x": 1, "y": 3}, "b": {"x": 2}}),
    ],
)
def test_collect_items_duplicates(on_conflict: str, expected: dict) -> None:
    assert collect_items(PAIRS, on_conflict) == expected


def test_collect_items_keeps_the_order_of_first_appearance() -> None:
    assert list(collect_items(PAIRS, "overwrite")) == ["a", "b"]


def test_collect_items_duplicates_raise() -> None:
    with pytest.raises(KeyError, match=r"appear more than once: \['a'\]"):
        collect_items(PAIRS, "raise")


def test_collect_items_consumes_a_generator() -> None:
    assert collect_items((pair for pair in PAIRS[:2]), "raise") == dict(PAIRS[:2])


@pytest.mark.parametrize("pairs", [[("a", 1), ("a", {})], [("a", {}), ("a", 1)]])
def test_collect_items_merge_value_not_a_dict(pairs: list) -> None:
    with pytest.raises(TypeError, match=r"A value must be a dict, not int"):
        collect_items(pairs, "merge")


def test_collect_items_does_not_modify_the_values() -> None:
    first = {"x": 1}
    collect_items([("a", first), ("a", {"y": 2})], "merge")
    assert first == {"x": 1}


def test_build_plan_merge_unreadable_existing_raises() -> None:
    plan = build_plan({"a": "{}", "b": "{}", "c": "{}"}, "merge", JsonCodec())
    with pytest.raises(DecodeError, match=r"key\(s\): \['a', 'b'\]"):
        plan({"a": "[1]", "b": "{"})
