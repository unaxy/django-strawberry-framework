"""Primitives for canonically reading consumer-controlled containers.

A walk over a consumer-controlled container keeps its own OUTPUT encoding; what
it must not spell for itself is how it READS the container, because the two
halves of that read are where a walk stops being trustworthy:

* **Iteration.** ``for x in value`` on a ``dict`` / ``list`` / ``set`` SUBCLASS
  dispatches the subclass's own ``__iter__`` / ``items`` / ``keys``. A value that
  reports different contents on different calls would hand the walk a different
  container each time it reads. The five built-in containers are read through
  their base slots; a value outside that set has no base slot to read, so it is
  refused with a typed ``ConfigurationError`` rather than iterated on the
  consumer's terms.
* **Ordering.** Unordered containers must be sorted to canonicalize
  deterministically, and a bare ``repr`` sort key that returns a CONSTANT
  collapses distinct values onto one sort key.

``utils/inputs.py`` canonicalizes ``Meta`` field-name declarations through both
reads rather than spelling them per walk, and ``utils/input_values.py`` reads a
filter or order input's ``dict`` and ``list`` values through
``base_container_values``.
"""

from __future__ import annotations

from typing import TypeVar, overload

from django_strawberry_framework.exceptions import ConfigurationError

from . import introspection
from ._narrowing import (
    dict_items,
    frozenset_iter,
    is_real_instance,
    list_iter,
    set_iter,
    tuple_iter,
)

__all__ = ["base_container_values", "canonical_sort_key"]

_KeyT = TypeVar("_KeyT")
_ValueT = TypeVar("_ValueT")


@overload
def base_container_values(value: dict[_KeyT, _ValueT]) -> tuple[tuple[_KeyT, _ValueT], ...]: ...
@overload
def base_container_values(
    value: set[_ValueT] | frozenset[_ValueT] | list[_ValueT] | tuple[_ValueT, ...],
) -> tuple[_ValueT, ...]: ...
@overload
def base_container_values(value: object) -> tuple[object, ...]: ...
def base_container_values(value: object) -> tuple[object, ...]:
    """Read a built-in container through its BASE iterator, never an override.

    A ``dict`` yields its ``(key, value)`` pairs; every other built-in container
    yields its members. The unbound slot (``dict.items``, ``list.__iter__``, ...)
    is called explicitly so a subclass that overrides iteration cannot decide
    what the walk sees.

    Anything that is not one of the five built-in containers is REFUSED rather
    than iterated. ``tuple(value)`` on such a value would dispatch the consumer's
    own ``__iter__``, which is the exact escape this module exists to close:
    containing the exception it raises would not help, because the worse failure
    is the silent one - an ``__iter__`` that returns DIFFERENT members per call
    hands the walk a lie without raising anything. There is no base slot to read
    for a type the interpreter does not define, so the honest answer is a typed
    refusal. Every caller gates on the five built-in types before arriving here,
    so the refusal fires only for a future caller that widened its gate without
    deciding how an arbitrary iterable should be read.
    """
    if is_real_instance(value, dict):
        return tuple(dict_items(value))
    if is_real_instance(value, set):
        return tuple(set_iter(value))
    if is_real_instance(value, frozenset):
        return tuple(frozenset_iter(value))
    if is_real_instance(value, list):
        return tuple(list_iter(value))
    if is_real_instance(value, tuple):
        return tuple(tuple_iter(value))
    raise ConfigurationError(
        f"Cannot canonically read a {introspection.kind(value)} value: only the built-in "
        "dict / set / frozenset / list / tuple containers (and their subclasses) have a "
        "base iterator that consumer code cannot override.",
    )


def canonical_sort_key(value: object) -> tuple[str, int, int]:
    """Return a TOTAL ordering key for a consumer value.

    Three parts, in order of decreasing usefulness and increasing reliability:
    the value spelled by ``utils/introspection.py::describe``, then the type's
    identity, then the value's identity. The last two make the key total - two
    values whose spellings collide still order deterministically within a
    process - which is what a spelling alone cannot promise: a ``__repr__``
    returning a constant would otherwise let structurally different values
    sort as equal.

    The spelling is ``describe`` rather than a bare ``repr`` so the key never
    dispatches a consumer ``__repr__`` for a builtin scalar family: an ``int``
    or ``str`` subclass (a ``StrEnum`` / ``TextChoices`` / ``IntEnum`` member)
    renders through the builtin's own ``__repr__`` slot, an int too long for
    CPython to print reads ``an unprintable`` instead of raising, and distinct
    texts therefore key distinctly - a constant ``__repr__`` on a ``str``
    subclass cannot collapse two field names onto one key part and leave
    their order to identity, which differs between processes. Any other
    type renders through its own ``__repr__``, whose exceptions propagate -
    except a builtin container slot rendering an int too long to print,
    which reads ``an unprintable`` instead of escaping the gate sorting it.
    """
    return (introspection.describe(value), id(type(value)), id(value))
