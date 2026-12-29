"""Tests for ``django_strawberry_framework/utils/_narrowing.py``'s checked narrowings.

``require_instance``, ``require`` and ``require_class`` are the checked narrowings the package
applies to a value whose source guarantees its class but types it loosely. They inspect a
Python value, not a GraphQL request, so there is no live sibling in
``examples/fakeshop/test_query/``.
"""

from collections import UserDict
from collections.abc import Mapping
from typing import NamedTuple

import pytest
from django.db import models
from django.utils.functional import Promise, SimpleLazyObject, lazy
from django.utils.translation import gettext_lazy

from django_strawberry_framework import DjangoType
from django_strawberry_framework.utils._narrowing import (
    is_exact_pair,
    is_real_collection,
    is_real_instance,
    is_real_mapping,
    is_real_sequence,
    is_str,
    is_text_atom,
    require,
    require_class,
    require_instance,
)
from tests._idioms import ClaimsClassBase, ClassReadRaisesBase


def test_require_instance_returns_an_instance_of_the_class_unchanged() -> None:
    """A value of the class, a subclass included, comes back as the same object."""
    value = True

    assert require_instance(value, int) is value


def test_require_instance_refuses_a_value_of_another_class() -> None:
    """A value outside the class raises ``TypeError`` naming the class it had to be and its own."""
    with pytest.raises(TypeError, match=r"^expected an instance of int, got str$"):
        _ = require_instance("1", int)


def test_require_returns_a_value_the_predicate_accepts_unchanged() -> None:
    """A value the ``TypeIs`` predicate accepts comes back as the same object."""
    value = "text"

    assert require(value, is_str) is value


def test_require_refuses_a_value_the_predicate_rejects() -> None:
    """A value the predicate rejects raises ``TypeError`` naming the value's type."""
    with pytest.raises(TypeError, match=r"^expected the type the source guarantees, got int$"):
        _ = require(1, is_str)


def test_require_class_answers_by_the_real_mro() -> None:
    """``cls`` or a subclass comes back unchanged; another class or a non-class raises."""

    class _AbstractType(DjangoType):
        """A ``Meta``-less ``DjangoType`` subclass: an abstract base, registered nowhere."""

    assert require_class(_AbstractType, DjangoType) is _AbstractType
    assert require_class(DjangoType, DjangoType) is DjangoType
    with pytest.raises(TypeError, match=r"^expected the type the source guarantees, got Model$"):
        _ = require_class(models.Model, DjangoType)
    with pytest.raises(TypeError, match=r", got NoneType$"):
        _ = require_class(None, DjangoType)


class _StrSubclass(str):
    """A ``str`` subclass, which is still text."""

    __slots__ = ()


class _ClaimsStr(ClaimsClassBase):
    """A value whose ``__class__`` claims ``str``; its real class is not text."""

    __slots__ = ()
    claimed: type = str


class _ClaimsPromise(ClaimsClassBase):
    """A value whose ``__class__`` claims ``Promise``; its real class is not a lazy proxy."""

    __slots__ = ()
    claimed: type = Promise


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("text", True),
        (_StrSubclass("text"), True),
        (b"bytes", True),
        (bytearray(b"bytes"), True),
        (memoryview(b"bytes"), True),
        (["text"], False),
        ({"text": 1}, False),
        (1, False),
        (_ClaimsStr(), False),
    ],
    ids=[
        "str",
        "str_subclass",
        "bytes",
        "bytearray",
        "memoryview",
        "list",
        "dict",
        "int",
        "class_claims_str",
    ],
)
def test_is_text_atom_asks_the_real_class(*, value: object, expected: bool) -> None:
    """Text and bytes-like values pass, subclasses included; a ``__class__`` claim does not."""
    assert is_text_atom(value) is expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("text", True),
        (b"bytes", True),
        (memoryview(b"bytes"), True),
        (gettext_lazy("text"), True),
        (lazy(lambda: ["text"], list)(), True),
        (["text"], False),
        (1, False),
        (_ClaimsStr(), False),
        (_ClaimsPromise(), False),
    ],
    ids=[
        "str",
        "bytes",
        "memoryview",
        "gettext_lazy",
        "lazy_list",
        "list",
        "int",
        "class_claims_str",
        "class_claims_promise",
    ],
)
def test_is_text_atom_counts_a_lazy_promise_as_text(*, value: object, expected: bool) -> None:
    """A Django lazy ``Promise`` is text, judged by its real class and never evaluated.

    Every ``Promise`` counts, whatever its result class, since the proxy does not
    expose which one it stands for without evaluating it; Django's own
    ``smart_str`` reads every ``Promise`` as text the same way.
    """
    assert is_text_atom(value) is expected


def test_is_text_atom_never_evaluates_a_lazy_promise() -> None:
    """The verdict on a lazy proxy is read from its class: the wrapped function never runs."""
    calls: list[str] = []

    def translate() -> str:
        calls.append("run")
        return "text"

    assert is_text_atom(lazy(translate, str)()) is True
    assert calls == []


class _ClaimsMapping(ClaimsClassBase):
    """A value whose ``__class__`` claims ``Mapping``; its real class is not one."""

    __slots__ = ()
    claimed: type = Mapping


class _ClaimsList(ClaimsClassBase):
    """A value whose ``__class__`` claims ``list``; its real class is not one."""

    __slots__ = ()
    claimed: type = list


class _ListSubclass(list[object]):
    """A ``list`` subclass, which is still a list."""

    __slots__ = ()


class _RaisingClass(ClassReadRaisesBase):
    """A value whose ``__class__`` read raises; its real class is neither list nor tuple."""

    __slots__ = ()


class _NamedPair(NamedTuple):
    """A ``tuple`` subclass of two members."""

    first: int
    second: int


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ((1, 2), True),
        ((1,), False),
        ((1, 2, 3), False),
        (_NamedPair(1, 2), False),
        ([1, 2], False),
    ],
    ids=[
        "pair",
        "one_member",
        "three_members",
        "tuple_subclass",
        "list",
    ],
)
def test_is_exact_pair_accepts_only_a_builtin_tuple_of_two(
    *,
    value: object,
    expected: bool,
) -> None:
    """Another length, a ``tuple`` subclass or another sequence is not an exact pair."""
    assert is_exact_pair(value) is expected


def test_is_real_mapping_asks_the_real_class() -> None:
    """A ``Mapping`` (a virtual subclass included) passes; a ``__class__`` claim does not."""
    assert is_real_mapping({"a": 1}) is True
    mapping: UserDict[str, int] = UserDict()
    assert is_real_mapping(mapping) is True
    assert is_real_mapping([("a", 1)]) is False
    assert is_real_mapping(_ClaimsMapping()) is False


def test_is_real_sequence_and_collection_ask_the_real_class() -> None:
    """A real ``Sequence``/``Collection`` passes; a ``__class__`` claim of one does not."""
    assert is_real_sequence([1, 2]) is True
    assert is_real_sequence(1) is False
    assert is_real_sequence(_ClaimsStr()) is False
    assert is_real_collection([1, 2]) is True
    assert is_real_collection((1, 2)) is True
    assert is_real_collection(1) is False
    assert is_real_collection(_ClaimsStr()) is False


def test_is_real_instance_asks_the_real_class_and_never_evaluates_a_lazy_proxy() -> None:
    """A subclass instance passes; a lazy proxy of one is judged as itself, its factory unrun."""

    def setup() -> object:
        pytest.fail("the lazy proxy was evaluated")

    assert is_real_instance(UserDict[str, int](), Mapping) is True
    assert is_real_instance("x", int) is False
    assert is_real_instance(SimpleLazyObject(setup), str) is False
    assert is_real_instance(SimpleLazyObject(setup), SimpleLazyObject) is True


def test_is_real_instance_accepts_a_class_tuple_asked_of_the_real_class() -> None:
    """A tuple of classes answers their disjunction by the real class, lazy proxies included."""

    def setup() -> object:
        pytest.fail("the lazy proxy was evaluated")

    classes: tuple[type[object], ...] = (list, tuple)
    assert is_real_instance(["x"], classes) is True
    assert is_real_instance(("x",), classes) is True
    assert is_real_instance(_ListSubclass(), classes) is True
    assert is_real_instance("x", classes) is False
    assert is_real_instance(_ClaimsList(), (list, tuple)) is False
    assert is_real_instance(_RaisingClass(), (list, tuple)) is False
    assert is_real_instance(SimpleLazyObject(setup), (list, tuple)) is False
