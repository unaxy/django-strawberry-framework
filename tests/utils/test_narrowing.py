"""Tests for ``django_strawberry_framework/utils/_narrowing.py``'s checked narrowings.

``require_instance``, ``require`` and ``require_class`` are the checked narrowings the package
applies to a value whose source guarantees its class but types it loosely. They inspect a
Python value, not a GraphQL request, so there is no live sibling in
``examples/fakeshop/test_query/``.
"""

from collections import UserDict
from collections.abc import Mapping

import pytest
from django.db import models
from django.db.models.lookups import Exact
from django.db.models.sql.where import WhereNode
from django.utils.functional import Promise, SimpleLazyObject, lazy
from django.utils.translation import gettext_lazy

from django_strawberry_framework import DjangoType
from django_strawberry_framework.utils._narrowing import (
    del_item,
    get_item,
    is_concrete_field,
    is_instance,
    is_lookup,
    is_queryset,
    is_real_instance,
    is_real_mapping,
    is_str,
    is_text_atom,
    iter_of,
    optional_annotation,
    require,
    require_class,
    require_instance,
    set_item,
)
from tests._idioms import ClaimsClassBase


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


def test_is_concrete_field_accepts_a_model_field_and_refuses_a_reverse_relation() -> None:
    """A model ``Field`` passes; a reverse ``ForeignObjectRel`` and a non-field do not."""
    forward: models.TextField[str, str] = models.TextField()
    reverse = models.ManyToOneRel(models.ForeignKey("self", models.CASCADE), models.Model, "id")

    assert is_concrete_field(forward) is True
    assert is_concrete_field(reverse) is False
    assert is_concrete_field("text") is False


def test_is_queryset_accepts_a_queryset_and_refuses_a_manager_and_a_list() -> None:
    """A ``QuerySet`` passes whatever its rows; a manager or a list does not."""
    queryset: models.QuerySet[models.Model, object] = models.QuerySet(models.Model)

    assert is_queryset(queryset) is True
    manager: models.Manager[models.Model] = models.Manager()
    assert is_queryset(manager) is False
    assert is_queryset([]) is False


def test_is_instance_is_isinstance() -> None:
    """``is_instance`` answers what ``isinstance`` answers, a subclass instance included."""
    assert (is_instance(1, object), is_instance("1", int)) == (True, False)


def test_is_lookup_accepts_a_lookup_and_refuses_an_expression_and_a_where_node() -> None:
    """A ``Lookup`` subclass instance passes; an expression or a ``WhereNode`` does not."""
    column = models.F("name")

    assert is_lookup(Exact(column, "x")) is True
    assert is_lookup(column) is False
    assert is_lookup(WhereNode()) is False


class _ClaimsMapping(ClaimsClassBase):
    """A value whose ``__class__`` claims ``Mapping``; its real class is not one."""

    __slots__ = ()
    claimed: type = Mapping


def test_is_real_mapping_asks_the_real_class() -> None:
    """A ``Mapping`` (a virtual subclass included) passes; a ``__class__`` claim does not."""
    assert is_real_mapping({"a": 1}) is True
    mapping: UserDict[str, int] = UserDict()
    assert is_real_mapping(mapping) is True
    assert is_real_mapping([("a", 1)]) is False
    assert is_real_mapping(_ClaimsMapping()) is False


def test_is_real_instance_asks_the_real_class_and_never_evaluates_a_lazy_proxy() -> None:
    """A subclass instance passes; a lazy proxy of one is judged as itself, its factory unrun."""

    def setup() -> object:
        pytest.fail("the lazy proxy was evaluated")

    assert is_real_instance(UserDict[str, int](), Mapping) is True
    assert is_real_instance("x", int) is False
    assert is_real_instance(SimpleLazyObject(setup), str) is False
    assert is_real_instance(SimpleLazyObject(setup), SimpleLazyObject) is True


def test_optional_annotation_widens_an_annotation_with_none() -> None:
    """A class widens to ``class | None``; a value with no ``|`` raises what the expression raises."""
    assert optional_annotation(int) == int | None
    with pytest.raises(TypeError):
        _ = optional_annotation(1)


def test_item_slots_run_the_subscript_operations() -> None:
    """``get_item`` / ``set_item`` / ``del_item`` are ``container[key]``, ``= value`` and ``del``."""
    container: dict[str, int] = {}

    set_item(container, "a", 1)

    assert get_item(container, "a") == 1
    del_item(container, "a")
    assert container == {}
    with pytest.raises(KeyError):
        _ = get_item(container, "a")
    with pytest.raises(TypeError):
        _ = get_item(object(), "a")


def test_iter_of_iterates_an_iterable_and_refuses_a_value_that_is_not() -> None:
    """``iter_of`` is ``iter``: an iterable yields its members, a bare value raises ``TypeError``."""
    assert list(iter_of([1, 2])) == [1, 2]
    with pytest.raises(TypeError):
        _ = iter_of(1)
