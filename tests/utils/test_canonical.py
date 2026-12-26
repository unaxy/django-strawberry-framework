"""Tests for the container read / ordering primitives (``utils/canonical.py``).

Every caller reaches the module only through its own gate. These tests exercise
the primitives DIRECTLY, because the properties that matter (a subclass's
overridden iteration never runs; a lying ``__repr__`` never collapses an order)
are properties of the primitive, not of any caller's walk. A test that could
only reach them through a caller would be testing the caller's gate.
No GraphQL document can observe those dunders; input SDL lives in
``examples/fakeshop/test_query/test_library_api.py``.
"""

from collections.abc import Callable, Collection, Iterator
from enum import Enum, IntEnum

import pytest
from typing_extensions import override

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.utils.canonical import (
    base_container_values,
    canonical_sort_key,
)


class _LyingDict(dict[str, object]):
    """A ``dict`` subclass whose overridden views report contents it does not hold."""

    @override
    # basedpyright: deliberately lying views, the hooks canonicalization must not dispatch through
    def items(self) -> list[tuple[str, str]]:  # pyright: ignore[reportIncompatibleMethodOverride]
        return [("lied", "pair")]

    @override
    # basedpyright: deliberately lying views, the hooks canonicalization must not dispatch through
    def keys(self) -> list[str]:  # pyright: ignore[reportIncompatibleMethodOverride]
        return ["lied"]

    @override
    # basedpyright: deliberately lying views, the hooks canonicalization must not dispatch through
    def values(self) -> list[str]:  # pyright: ignore[reportIncompatibleMethodOverride]
        return ["pair"]

    @override
    def __iter__(self) -> Iterator[str]:
        return iter(["lied"])

    @override
    def __len__(self) -> int:
        return 99


class _LyingSet(set[object]):
    @override
    def __iter__(self) -> Iterator[str]:
        return iter(["lied"])

    @override
    def __len__(self) -> int:
        return 99


class _LyingFrozenSet(frozenset[object]):
    @override
    def __iter__(self) -> Iterator[str]:
        return iter(["lied"])

    @override
    def __len__(self) -> int:
        return 99


class _LyingList(list[object]):
    @override
    def __iter__(self) -> Iterator[str]:
        return iter(["lied"])

    @override
    def __len__(self) -> int:
        return 99


class _LyingTuple(tuple[object, ...]):
    @override
    def __iter__(self) -> Iterator[str]:
        return iter(["lied"])

    @override
    def __len__(self) -> int:
        return 99


class _HostileIterable:
    """A non-base iterable whose ``__iter__`` detonates, recording that it ran."""

    def __init__(self) -> None:
        self.iter_calls = 0

    def __iter__(self) -> Iterator[str]:
        self.iter_calls += 1
        raise RuntimeError("hostile __iter__ detonated")


class _PlainIterable:
    """A well-behaved non-base iterable - still outside the readable domain."""

    def __iter__(self) -> Iterator[str]:
        return iter(["a", "b"])


class _ConstantRepr:
    """Distinct instances that all render identically, the collapse a bare key allows."""

    @override
    def __repr__(self) -> str:
        return "<same>"


class _RaisingRepr:
    @override
    def __repr__(self) -> str:
        raise RuntimeError("__repr__ detonated")


class _RaisingValueRepr:
    @override
    def __repr__(self) -> str:
        raise ValueError("__repr__ value error")


def test_base_container_values_reads_a_plain_dicts_items() -> None:
    assert base_container_values({"a": 1, "b": 2}) == (("a", 1), ("b", 2))


def test_base_container_values_reads_plain_members_for_the_other_four_containers() -> None:
    assert base_container_values({"only"}) == ("only",)
    assert base_container_values(frozenset({"only"})) == ("only",)
    assert base_container_values(["a", "b"]) == ("a", "b")
    assert base_container_values(("a", "b")) == ("a", "b")


def test_base_container_values_reads_a_dict_subclass_through_the_base_items_slot() -> None:
    """``dict.items`` is called unbound, so the override cannot decide what is seen."""
    value = _LyingDict({"real": 1})

    assert base_container_values(value) == (("real", 1),)
    # The overrides really are installed - the assertion above is not passing by
    # accident on a subclass that forgot to override anything.
    assert value.items() == [("lied", "pair")]
    assert list(iter(value)) == ["lied"]
    assert len(value) == 99


@pytest.mark.parametrize(
    ("factory", "expected"),
    [
        (lambda: _LyingSet({"real"}), ("real",)),
        (lambda: _LyingFrozenSet({"real"}), ("real",)),
        (lambda: _LyingList(["real"]), ("real",)),
        (lambda: _LyingTuple(("real",)), ("real",)),
    ],
    ids=[
        "set",
        "frozenset",
        "list",
        "tuple",
    ],
)
def test_base_container_values_reads_subclasses_through_the_base_iterator(
    factory: Callable[[], Collection[str]],
    expected: tuple[str, ...],
) -> None:
    """A subclass's ``__iter__`` / ``__len__`` override is bypassed on every shape."""
    value = factory()

    assert base_container_values(value) == expected
    assert list(iter(value)) == ["lied"]
    assert len(value) == 99


def test_base_container_values_refuses_a_non_base_iterable() -> None:
    """Outside the five built-ins there is no base slot to read, so the answer is typed.

    The refusal is the contract every caller already assumes: each gates on the
    five built-in container types before calling in, so no reachable path relies
    on an arbitrary ``__iter__`` being walked.
    """
    with pytest.raises(ConfigurationError, match="Cannot canonically read a _PlainIterable"):
        base_container_values(_PlainIterable())


def test_base_container_values_refuses_a_hostile_iterable_without_running_its_iter() -> None:
    """A detonating ``__iter__`` never runs: the refusal precedes the dispatch.

    Containing the ``RuntimeError`` would be the weaker fix - an ``__iter__`` that
    returns different members per call lies without raising at all, and only a
    refusal answers that.
    """
    value = _HostileIterable()

    with pytest.raises(ConfigurationError, match="Cannot canonically read a _HostileIterable"):
        base_container_values(value)

    assert value.iter_calls == 0


def test_base_container_values_refusal_is_not_chained_to_a_consumer_error() -> None:
    """No ``__cause__``: nothing of the consumer's ran, so there is no cause to chain."""
    with pytest.raises(ConfigurationError) as exc_info:
        base_container_values(_HostileIterable())

    assert exc_info.value.__cause__ is None


def test_canonical_sort_key_totally_orders_mutually_unorderable_types() -> None:
    """Eight types that ``<`` cannot compare pairwise still sort deterministically."""
    values = [
        1,
        2.5,
        "text",
        b"bytes",
        None,
        True,
        (1, 2),
        object(),
    ]

    # Sorting a ROTATED permutation as well proves the order is a property of the
    # key, not of the input sequence: a key that failed to separate two of these
    # values would let the two runs disagree on their relative position.
    rotated = values[4:] + values[:4]
    first = sorted(values, key=canonical_sort_key)
    second = sorted(rotated, key=canonical_sort_key)

    assert [id(item) for item in first] == [id(item) for item in second]
    assert len(first) == len(values)


def test_canonical_sort_key_keeps_identical_reprs_distinct() -> None:
    """A constant ``__repr__`` cannot collapse two values onto one key.

    Without the identity parts, two structurally different values sharing a key
    would sort as equal.
    """
    left = _ConstantRepr()
    right = _ConstantRepr()

    assert repr(left) == repr(right)
    assert canonical_sort_key(left) != canonical_sort_key(right)


def test_canonical_sort_key_repr_error_propagates() -> None:
    """A consumer ``__repr__`` outside the builtin scalar families still propagates."""
    with pytest.raises(RuntimeError, match="__repr__ detonated"):
        canonical_sort_key(_RaisingRepr())


class _ConstantReprStr(str):
    @override
    def __repr__(self) -> str:
        return "CONSTANT"


class _RaisingReprStr(str):
    @override
    def __repr__(self) -> str:
        raise RuntimeError("str subclass __repr__ detonated")


class _FieldName(str, Enum):
    NAME = "name"
    LABEL = "label"


class _Level(IntEnum):
    HIGH = 3


def test_canonical_sort_key_renders_str_subclasses_by_their_text() -> None:
    """A ``str`` subclass keys by the builtin text repr, never its own ``__repr__``.

    Distinct texts stay distinct key parts, so a set of field names stored through the
    key orders by text in every process instead of by identity. Enum members, whose
    ``__repr__`` spells the class and member rather than the value, key by value text.
    """
    alpha, beta = _ConstantReprStr("alpha"), _ConstantReprStr("beta")

    ordered = sorted([beta, alpha], key=canonical_sort_key)

    assert [str(member) for member in ordered] == ["alpha", "beta"]
    assert canonical_sort_key(alpha)[0].endswith(repr("alpha"))
    assert canonical_sort_key(_RaisingReprStr("name"))[0].endswith(repr("name"))
    assert canonical_sort_key(_FieldName.NAME)[0].endswith(repr("name"))
    assert canonical_sort_key(_Level.HIGH)[0].endswith(" 3")


def test_canonical_sort_key_renders_an_unprintable_int_without_raising() -> None:
    """An int too long for CPython to print keys as ``an unprintable`` instead of raising.

    Declaration members reach the key before the field-name gate refuses them, so the
    gate - not a ``ValueError`` from ``repr`` - must be what answers.
    """
    huge, other = 10**5000, 10**5000 + 10**4000

    assert canonical_sort_key(huge)[0] == "an unprintable int"
    assert canonical_sort_key(huge) != canonical_sort_key(other)


def test_canonical_sort_key_reads_a_container_holding_an_unprintable_int() -> None:
    """A container member keys unprintable instead of escaping the gate sorting it.

    Declaration members reach the key before the field-name gate refuses them, so a
    tuple holding an unprintable int must key here and refuse typed there.
    """
    huge = 10**5000

    assert canonical_sort_key((huge,))[0] == "an unprintable tuple"
    assert canonical_sort_key([huge])[0] == "an unprintable list"


def test_canonical_sort_key_value_repr_error_propagates() -> None:
    """A consumer ``__repr__`` raising ``ValueError`` still propagates.

    Only a builtin container slot rendering an unprintable member is absorbed by
    ``describe``; a consumer repr's own ``ValueError`` is not the int-print limit.
    """
    with pytest.raises(ValueError, match="value error"):
        canonical_sort_key(_RaisingValueRepr())
