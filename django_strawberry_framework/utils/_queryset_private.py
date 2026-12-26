"""Typed reads and writes of the ``QuerySet`` and row state Django keeps in private attributes.

The visibility seal, the optimizer and the write pipeline read and write a
queryset's routing (``_db``, ``_hints``), its pending prefetches and a related
manager's parent instances. Django keeps these as private ``QuerySet``
attributes that django-stubs does not declare, so every direct access is an
unknown attribute to the type checker. Each one is spelled here once, under the
type Django stores, and every caller goes through these functions instead of
the attribute. A slot read or written through the instance ``__dict__``
(``instance_state``) needs no attribute access, so it may be spelled at its
callers instead.

Only Django's own fetch modes are admitted (``is_django_fetch_mode``), so the write
pipeline's base-manager read carries only a mode Django defines.

The model-row state Django's queryset iterators set is read here too: the
``_state.peers`` list of weak references an iteration under a peer-tracking
fetch mode shares across the rows it yields. A row may come from a consumer
``resolve_nodes`` override, so the read goes through the instance ``__dict__``
and dispatches nothing; django-stubs declares ``ModelState.peers``, so the write
is a plain assignment at its caller.
"""

from __future__ import annotations

import copy
import copyreg
import operator
from functools import cache
from typing import TYPE_CHECKING, TypeGuard, TypeVar

from django.db import router
from django.db.models.query import ModelIterable
from typing_extensions import override

from ._narrowing import instance_state, is_class, is_queryset, list_of, read_attr, require
from .imports import import_attr_if_importable

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable
    from typing import TypeAlias

    from django.db import models
    from django.db.models import Prefetch
    from django.db.models.fetch_modes import FetchMode

    #: One ``prefetch_related`` lookup as Django stores it: a lookup path or a ``Prefetch``.
    PrefetchLookup: TypeAlias = str | Prefetch[str]

    _ModelIterable: TypeAlias = ModelIterable[models.Model]
else:
    _ModelIterable = ModelIterable  # Django's class takes no subscript

_LookupT = TypeVar("_LookupT", bound="PrefetchLookup")
_QuerySetT = TypeVar("_QuerySetT", bound="models.QuerySet[models.Model, object]")


#: Opens every attribute a planned relation connection's page lands on
#: (``utils/connections.py::relation_connection_to_attr``); the package reserves it.
WINDOW_ATTR_PREFIX = "_dst_"


def queryset_db(queryset: models.QuerySet[models.Model, object]) -> str | None:
    """Return the alias ``using()`` pinned, or ``None`` when the router decides."""
    # basedpyright: django-stubs omits QuerySet._db, reported as an unknown attribute
    return queryset._db  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownVariableType]


def queryset_hints(queryset: models.QuerySet[models.Model, object]) -> dict[str, object]:
    """Return the router hints dict ``queryset`` holds (the object itself, not a copy)."""
    # basedpyright: django-stubs omits QuerySet._hints, reported as an unknown attribute
    return queryset._hints  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownVariableType]


def set_queryset_hints(
    queryset: models.QuerySet[models.Model, object],
    hints: dict[str, object],
) -> None:
    """Replace the router hints dict ``queryset`` holds."""
    # basedpyright: django-stubs omits QuerySet._hints, reported as an unknown attribute
    queryset._hints = hints  # pyright: ignore[reportAttributeAccessIssue]


def queryset_prefetch_lookups(
    queryset: models.QuerySet[models.Model, object],
) -> tuple[PrefetchLookup, ...]:
    """Return the ``prefetch_related`` lookups ``queryset`` will run, in order."""
    # basedpyright: django-stubs omits QuerySet._prefetch_related_lookups, reported as an
    # unknown attribute
    return queryset._prefetch_related_lookups  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownVariableType]


def unshared_lookups(
    lookups: Iterable[_LookupT],
    write_alias: str | None = None,
) -> tuple[_LookupT, ...]:
    """Return ``lookups`` with each ``Prefetch``, at any depth, copied for one request.

    Django writes the parent rows into the routing hints of a ``Prefetch`` queryset, a
    dictionary its clones share, the one cached on each parent row included, and picks the
    database from it for as long as those rows live. A ``Prefetch`` kept beyond a request (a
    cached plan's, an ``OptimizerHint``'s) is therefore read only through this copy, whose
    querysets (a ``GenericPrefetch`` holds one per model) are clones with hints of their own.

    ``write_alias`` is the database a mutation's payload is read from. Each copied queryset
    that names no alias of its own reads it too, unless the router writes that model elsewhere.
    """
    # Django clones the querysets of a ``Prefetch`` it copies (``Prefetch.__getstate__``).
    copies = tuple(map(copy.copy, lookups))
    for lookup in copies:
        per_model = list_of(read_attr(lookup, "querysets", ()))
        for queryset in (read_attr(lookup, "queryset", None), *per_model):
            if is_queryset(queryset):
                set_queryset_hints(queryset, dict(queryset_hints(queryset)))
                nested = unshared_lookups(queryset_prefetch_lookups(queryset), write_alias)
                state = instance_state(queryset)
                state["_prefetch_related_lookups"] = nested
                if (
                    write_alias is not None
                    and queryset_db(queryset) is None
                    and router.db_for_write(queryset.model) == write_alias
                ):
                    state["_db"] = write_alias
    return copies


def clone_without_known_related_objects(queryset: _QuerySetT) -> _QuerySetT:
    """Return ``queryset.all()`` with no related manager's parent instances.

    A reverse many-to-one related manager's queryset holds its parent in
    ``_known_related_objects``, and Django's ``ModelIterable`` caches it on each
    fetched row before any ``Prefetch`` runs, so a ``Prefetch`` of that relation
    (a target type's ``get_queryset``) is skipped; below Django 6.1 it also reads
    each row's foreign key to do so, a column an ``.only()`` can defer. The clone
    starts with none, so its rows load as an unplanned read's do: a fresh dict,
    leaving the source's own (shared with its other clones) untouched. The
    visibility seal (``_seal_or_defect``) and the optimizer's plan
    application (``DjangoOptimizerExtension.apply_to``) clone through it.
    """
    clone = queryset.all()
    # django-stubs does not declare the slot, so it is written in the instance namespace.
    instance_state(clone)["_known_related_objects"] = {}
    return clone


#: The attribute a scoped queryset's ``query`` and its rows' ``_state`` carry their mark in.
_SCOPED_FOR = "_dst_scoped_for"


class _ScopedFor:
    """Names the ``DjangoType`` whose ``get_queryset`` scoped a queryset and its rows.

    ``source`` is the queryset a planned ``Prefetch`` was built from, before the visibility
    boundary sealed it for that hook. A pickled row or queryset, or a deep-copied row, carries
    ``None`` in the mark's place, so a row kept beyond its request is scoped for no type, and
    pickling one never needs the type.
    """

    __slots__: tuple[str, ...] = ("source", "type_cls")

    def __init__(self, type_cls: type, source: models.QuerySet[models.Model] | None) -> None:
        self.type_cls: type = type_cls
        self.source: models.QuerySet[models.Model] | None = source

    @override
    def __reduce__(self) -> tuple[type[None], tuple[()]]:
        return type(None), ()


class _ScopedRows(_ModelIterable):
    """A model-row iterable marking each row it yields as its queryset is marked."""

    @override
    def __iter__(self) -> Generator[models.Model]:
        yield from scoped_rows(self.queryset, super().__iter__())


class _ScopedIterableType(type):
    """The class of a generated row iterable, which pickles as the iterable it marks for."""


copyreg.pickle(_ScopedIterableType, lambda cls: (operator.getitem, (cls.__bases__[1:], 0)))


@cache
def _scoped_iterable(iterable: type[_ModelIterable]) -> type:
    """Return ``iterable`` marking the rows it yields, whatever instances those are.

    A subclass of it, so a queryset class's own iterable (django-polymorphic's, which
    yields rows of the child models) still builds them and still answers ``issubclass``.
    One with a metaclass of its own keeps it, and its marked querysets do not pickle.
    """
    if iterable is ModelIterable:
        return _ScopedRows
    generated = _ScopedIterableType if type(iterable) is type else type
    return generated(iterable.__name__, (_ScopedRows, iterable), {})


def scoped_rows(
    queryset: models.QuerySet[models.Model],
    rows: Iterable[models.Model],
) -> Generator[models.Model]:
    """Yield ``rows``, each carrying the mark of the ``queryset`` that loaded it, if any."""
    mark: object = read_attr(queryset.query, _SCOPED_FOR, None)
    for row in rows:
        setattr(row._state, _SCOPED_FOR, mark)
        yield row


def mark_scoped(
    queryset: models.QuerySet[models.Model, object],
    type_cls: type,
    source: models.QuerySet[models.Model] | None = None,
) -> None:
    """Mark ``queryset`` (the caller's own clone) and the rows it will yield as ``type_cls``'s.

    The mark on ``query`` follows every clone, so the queryset Django's prefetch caches for
    a many-side relation carries it, and ``source`` with it (``scoped_source``). An
    iterable that yields no model rows is kept.
    """
    setattr(queryset.query, _SCOPED_FOR, _ScopedFor(type_cls, source))
    state = instance_state(queryset)
    iterable = require(state["_iterable_class"], is_class)
    if issubclass(iterable, ModelIterable) and not issubclass(iterable, _ScopedRows):
        state["_iterable_class"] = _scoped_iterable(iterable)


def _scoped_mark(loaded: object) -> _ScopedFor | None:
    """Return the mark on ``loaded``, a relation's cached queryset or row, if any.

    A queryset's query is read as stored. Its ``query`` property would first apply the related
    manager's pending filter, work each parent row pays, which refuses a deleted parent.
    """
    holder: object = (
        instance_state(loaded)["_query"]
        if is_queryset(loaded)
        else read_attr(loaded, "_state", None)
    )
    mark = read_attr(holder, _SCOPED_FOR, None)
    return mark if isinstance(mark, _ScopedFor) else None


def is_scoped_for(loaded: object, type_cls: type) -> bool:
    """Whether ``loaded``, a relation's cached queryset or row, is marked as ``type_cls``'s."""
    mark = _scoped_mark(loaded)
    return mark is not None and mark.type_cls is type_cls


def scoped_source(rows: object) -> models.QuerySet[models.Model] | None:
    """Return the queryset a hook narrowed to ``rows``, a many-side relation's cached queryset.

    ``None`` when no planned ``Prefetch`` ran a hook to load them.
    """
    mark = _scoped_mark(rows)
    return None if mark is None else mark.source


def queryset_fetch_mode(queryset: models.QuerySet[models.Model, object]) -> object | None:
    """Return the queryset's fetch mode, or ``None`` on Django before 6.1."""
    return instance_state(queryset).get("_fetch_mode")


_DJANGO_FETCH_ONE = import_attr_if_importable("django.db.models.fetch_modes", "FETCH_ONE")


def queryset_uses_default_fetch_mode(queryset: models.QuerySet[models.Model, object]) -> bool:
    """Return whether the queryset loads rows with Django's ``FETCH_ONE`` (always before 6.1)."""
    return queryset_fetch_mode(queryset) is _DJANGO_FETCH_ONE


def _django_fetch_mode_classes() -> frozenset[type[object]]:
    """Return Django's own fetch-mode classes, empty on a release without fetch modes.

    Django 6.1 added ``QuerySet.fetch_mode`` and ``django.db.models.fetch_modes``;
    ``FETCH_ONE`` / ``FETCH_PEERS`` / ``FETCH_RAISE`` are the one stateless instance
    of each class (``__slots__ = ()``), so an instance of exactly one of these
    classes behaves as that singleton. Below 6.1 the module does not exist, no
    queryset carries ``_fetch_mode``, and the set is never consulted.
    """
    classes: list[type[object]] = []
    for class_name in ("FetchOne", "FetchPeers", "FetchRaise"):
        fetch_mode_class = import_attr_if_importable("django.db.models.fetch_modes", class_name)
        if is_class(fetch_mode_class):
            classes.append(fetch_mode_class)
    return frozenset(classes)


# The fetch modes the framework carries from one queryset onto another it builds: an
# instance of exactly one of Django's own fetch-mode classes. ``FetchMode.fetch`` runs on
# every deferred-field and uncached single-valued relation load of the queryset's rows, so
# anything else (a ``FetchMode`` subclass, a foreign object) is consumer code at row load.
_DJANGO_FETCH_MODE_CLASSES = _django_fetch_mode_classes()


def is_django_fetch_mode(value: object) -> TypeGuard[FetchMode]:
    """Return whether ``value`` is an instance of exactly one of Django's own fetch-mode classes."""
    return type(value) in _DJANGO_FETCH_MODE_CLASSES


def model_row_peers(row: models.Model) -> object | None:
    """Return the peers list ``row``'s queryset iteration shares across its rows, or ``None``.

    ``None`` for a row whose ``_state.peers`` is ``ModelState``'s class default ``()``:
    one no peer-tracking iteration yielded, or one copied or unpickled since
    (``ModelState.__getstate__`` drops the weak references).
    """
    return instance_state(instance_state(row)["_state"]).get("peers")


def super_clone_queryset(owner: type[_QuerySetT], queryset: _QuerySetT) -> _QuerySetT:
    """Return ``super(owner, queryset)._clone()``: the clone the class after ``owner`` makes.

    For a ``QuerySet`` subclass's own ``_clone`` override, which extends the copy its
    superclass makes.
    """
    # basedpyright: django-stubs omits QuerySet._clone, reported as an unknown attribute
    return super(owner, queryset)._clone()  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownVariableType]
