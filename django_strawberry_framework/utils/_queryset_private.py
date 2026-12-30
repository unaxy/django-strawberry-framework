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
from dataclasses import dataclass
from functools import cache
from typing import TYPE_CHECKING, TypeGuard, TypeVar

from django.db import models, router
from django.db.models import Prefetch
from django.db.models.constants import LOOKUP_SEP
from django.db.models.query import ModelIterable
from typing_extensions import override

from ._narrowing import instance_state, is_class, is_queryset, list_of, read_attr, require
from .imports import import_attr_if_importable

if TYPE_CHECKING:
    from collections.abc import Generator, Iterable, Sequence
    from typing import TypeAlias

    from django.contrib.contenttypes.fields import GenericForeignKey
    from django.db.models.fetch_modes import FetchMode

    #: One ``prefetch_related`` lookup as Django stores it: a lookup path or a ``Prefetch``.
    PrefetchLookup: TypeAlias = str | Prefetch[str]

    _ModelIterable: TypeAlias = ModelIterable[models.Model]
    _Prefetch: TypeAlias = Prefetch[str]
else:
    _ModelIterable = ModelIterable  # Django's classes take no subscript
    _Prefetch = Prefetch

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
    *,
    noting: bool = False,
) -> tuple[_LookupT | _Prefetch, ...]:
    """Return ``lookups`` with each ``Prefetch``, at any depth, copied for one request.

    Django writes the parent rows into the routing hints of a ``Prefetch`` queryset, a
    dictionary its clones share, the one cached on each parent row included, and picks the
    database from it for as long as those rows live. A ``Prefetch`` kept beyond a request (a
    cached plan's, an ``OptimizerHint``'s) is therefore read only through this copy, whose
    querysets (a ``GenericPrefetch`` holds one per model) are clones with hints of their own.

    ``write_alias`` is the database a mutation's payload is read from. Each copied queryset
    that names no alias of its own reads it too, unless the router writes that model elsewhere.

    ``noting`` makes each lookup by name a ``NamedLookup``, for the rows of this one request.
    """
    # Django clones the querysets of a ``Prefetch`` it copies (``Prefetch.__getstate__``).
    copies = tuple(
        NamedLookup(lookup)
        if noting
        and (isinstance(lookup, str) or (type(lookup) is Prefetch and lookup.queryset is None))
        else copy.copy(lookup)
        for lookup in lookups
    )
    for lookup in copies:
        per_model = list_of(read_attr(lookup, "querysets", ()))
        for queryset in (read_attr(lookup, "queryset", None), *per_model):
            if is_queryset(queryset):
                set_queryset_hints(queryset, dict(queryset_hints(queryset)))
                nested = queryset_prefetch_lookups(queryset)
                nested = unshared_lookups(nested, write_alias, noting=noting)
                state = instance_state(queryset)
                state["_prefetch_related_lookups"] = nested
                _ = note_rows(queryset)
                if (
                    write_alias is not None
                    and queryset_db(queryset) is None
                    and router.db_for_write(queryset.model) == write_alias
                ):
                    state["_db"] = write_alias
                setattr(queryset.query, _NAMED_DB, queryset_db(queryset))
    return copies


#: The attribute the ``query`` of a ``Prefetch`` queryset, and of the rows cached from it, carries
#: the database that queryset names in.
_NAMED_DB = "_dst_named_db"


def restore_named_db(rows: models.QuerySet[models.Model]) -> None:
    """Route ``rows``, a relation's cached queryset, to the database its ``Prefetch`` named, if any.

    Django caches a ``GenericRelation``'s rows under the database the router names for the
    parent, whichever they were read from. An empty list has no row left to tell.
    """
    named: object = read_attr(instance_state(rows)["_query"], _NAMED_DB, None)
    if named is not None:
        instance_state(rows)["_db"] = named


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


@dataclass(eq=False, slots=True)
class _ScopedFor:
    """Names the ``DjangoType`` whose ``get_queryset`` scoped a queryset and its rows, if one did.

    ``source`` is the queryset a planned ``Prefetch`` was built from, before the visibility
    boundary sealed it for that hook. A pickled row or queryset, or a deep-copied row, carries
    ``None`` in the mark's place, so a row kept beyond its request is scoped for no type, and
    pickling one never needs the type.
    """

    type_cls: type | None
    source: models.QuerySet[models.Model] | None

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
    # A clone shares its lookups with the queryset it came from, which another task may be reading.
    lookups = tuple(
        NamedLookup(lookup, of_one_read=True) if isinstance(lookup, NamedLookup) else lookup
        for lookup in queryset_prefetch_lookups(queryset)
    )
    instance_state(queryset)["_prefetch_related_lookups"] = lookups
    # Its ``query``, which every clone shares, names the lists only where Django took the lookups.
    own = [entry.rows for entry in lookups if isinstance(entry, NamedLookup)]
    shared = list_of(read_attr(queryset.query, _NOTED_IN, ()))
    noted = own or [held for held in shared if isinstance(held, _NotedRows)]
    # A clone read without its lookups leaves its rows in those.
    for held in noted:
        held.clear()
    for row in rows:
        setattr(row._state, _SCOPED_FOR, mark)
        for held in noted:
            held.note(row)
        yield row


#: The attribute a queryset's ``query`` carries the lists its rows are noted in.
_NOTED_IN = "_dst_noted_in"


class _NotedRows(list[models.Model]):
    """The rows Django has loaded for a lookup since it last asked for their querysets.

    Django asks after each chunk of ``iterator(chunk_size)``, and twice after the rows of a reverse
    one-to-one, so an ask only marks them, and the next row starts the list again.
    """

    asked: bool = False

    def note(self, row: models.Model) -> None:
        """Add ``row``, dropping the rows of a chunk Django has asked for."""
        if self.asked:
            self.clear()
            self.asked = False
        self.append(row)


class NamedLookup(_Prefetch):
    """A lookup by name that reads a ``GenericForeignKey`` where the rows holding it were read.

    Django prefetches such a key by name from the database the router names, with no hint of those
    rows, where the key's own read takes its row's. A router may follow a row, or answer each ask
    differently, so that database is known only once the rows are read. ``rows`` are those the
    lookup starts from (``scoped_rows`` notes them), one list for every copy Django makes. Asked for
    the querysets of a key, wherever in the path, it names one for each content type, on the
    database of the rows holding it. Any other name is Django's.

    The last ask empties the list, which a loaded row reaches through its cached queryset, unless
    the lookup is one read's own (``of_one_read``): no row reaches that, and Django asks twice for a
    reverse one-to-one, which it reads with its lookups on.
    """

    def __init__(self, lookup: PrefetchLookup, *, of_one_read: bool = False) -> None:
        """Take the path of ``lookup``, and its ``to_attr``, with no rows noted."""
        named = Prefetch(lookup) if isinstance(lookup, str) else lookup
        super().__init__(named.prefetch_through, to_attr=named.to_attr)
        self.path: str = named.prefetch_through
        self.rows: _NotedRows = _NotedRows()
        self.of_one_read: bool = of_one_read

    @override
    def get_current_querysets(self, level: int) -> Sequence[models.QuerySet[models.Model]] | None:
        """Return the rows of each model the key at ``level`` names, or ``None`` for another name."""
        # Django prefixes ``prefetch_through`` below a ``Prefetch``, so the levels count from the end.
        beyond = self.prefetch_through.count(LOOKUP_SEP) - level
        *heads, name = self.path.rsplit(LOOKUP_SEP, beyond)[0].split(LOOKUP_SEP)
        rows = [*self.rows]
        self.rows.asked = True
        if not beyond and not self.of_one_read:
            self.rows.clear()
        for head in heads:
            rows = [held for row in rows for held in _rows_held(read_attr(row, head, None))]
        keys = filter(_is_generic_key, list_of(rows[0]._meta.private_fields) if rows else [])
        key = next((each for each in keys if read_attr(each, "name") == name), None)
        if key is None:
            return None
        # As Django does: the rows this lookup has not loaded, and one of them to place each type by.
        to_attr, as_attr = self.get_current_to_attr(level)
        placed: dict[int, str | None] = {}
        for row in rows:
            using = row._state.db  # Read first: loading a deferred column asks the router.
            loaded = to_attr in instance_state(row) if as_attr else key.is_cached(row)
            pk = None if loaded else read_attr(row, f"{key.ct_field}_id")
            if isinstance(pk, int):
                _ = placed.setdefault(pk, using)
        kinds = [(key.get_content_type(id=pk, using=using), using) for pk, using in placed.items()]
        # Django matches no queryset to a proxy's content type under a key that stores the
        # concrete model's.
        return [
            model._base_manager.using(using)
            for kind, using in kinds
            if (model := kind.model_class()) is not None
            and key.get_content_type(model=model, using=using) == kind
        ]


def _rows_held(value: object) -> list[models.Model]:
    """Return the rows of a loaded relation, given what its attribute answers."""
    if isinstance(value, models.Model):
        return [value]
    every: object = read_attr(value, "all", None)
    held = list_of(every() if callable(every) else value or ())
    return [row for row in held if isinstance(row, models.Model)]


def _is_generic_key(field: object) -> TypeGuard[GenericForeignKey]:
    """Whether ``field`` is a ``GenericForeignKey``, whose module needs the content types app."""
    return read_attr(field, "ct_field", None) is not None


def note_rows(queryset: _QuerySetT) -> _QuerySetT:
    """Return ``queryset``, the caller's own clone, noting its rows on each ``NamedLookup`` it holds.

    Its ``query`` names them, since Django takes the lookups off a prefetch before it runs it.
    """
    lookups = queryset_prefetch_lookups(queryset)
    if noted := tuple(entry.rows for entry in lookups if isinstance(entry, NamedLookup)):
        setattr(queryset.query, _NOTED_IN, noted)
        _yield_scoped(queryset)
    return queryset


def mark_scoped(
    queryset: models.QuerySet[models.Model, object],
    type_cls: type | None,
    source: models.QuerySet[models.Model] | None = None,
) -> None:
    """Mark ``queryset`` (the caller's own clone) and the rows it will yield as ``type_cls``'s.

    A planned ``Prefetch`` no hook narrows passes ``None``, which marks the queryset alone.

    The mark on ``query`` follows every clone, so the queryset Django's prefetch caches for
    a many-side relation carries it, and ``source`` with it (``scoped_source``). An
    iterable that yields no model rows is kept.
    """
    setattr(queryset.query, _SCOPED_FOR, _ScopedFor(type_cls, source))
    if type_cls is not None:
        _yield_scoped(queryset)


def _yield_scoped(queryset: models.QuerySet[models.Model, object]) -> None:
    """Have ``queryset`` yield its rows through ``scoped_rows``, if it yields model rows."""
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


def scoped_source(rows: object, *, hooked: bool = True) -> models.QuerySet[models.Model] | None:
    """Return the queryset a hook narrowed to ``rows``, a many-side relation's cached queryset.

    ``None`` when no planned ``Prefetch`` ran a hook to load them. ``hooked=False`` answers for
    a ``Prefetch`` planned without one too: ``None`` then means the plan did not load them.
    """
    mark = _scoped_mark(rows)
    return None if mark is None or (hooked and mark.type_cls is None) else mark.source


def queryset_fetch_mode(queryset: models.QuerySet[models.Model, object]) -> object | None:
    """Return the queryset's fetch mode, or ``None`` on Django before 6.1."""
    return instance_state(queryset).get("_fetch_mode")


# Django's own fetch modes. Django 6.1 added ``QuerySet.fetch_mode`` and
# ``django.db.models.fetch_modes``, where each of the three is the one stateless instance of its
# class (``__slots__ = ()``), so an instance of exactly one of these classes behaves as that
# singleton. Below 6.1 the module does not exist, no queryset carries ``_fetch_mode``, and each
# is ``None``.
_DJANGO_FETCH_MODES = tuple(
    import_attr_if_importable("django.db.models.fetch_modes", name)
    for name in ("FETCH_ONE", "FETCH_PEERS", "FETCH_RAISE")
)


def queryset_uses_default_fetch_mode(queryset: models.QuerySet[models.Model, object]) -> bool:
    """Return whether the queryset loads rows with Django's ``FETCH_ONE`` (always before 6.1)."""
    return queryset_fetch_mode(queryset) is _DJANGO_FETCH_MODES[0]


# The fetch modes the framework carries from one queryset onto another it builds: an
# instance of exactly one of Django's own fetch-mode classes. Django can call ``FetchMode.fetch`` when
# a row needs a deferred field or an uncached single-valued relation, so
# anything else (a ``FetchMode`` subclass, a foreign object) is consumer code at row load.
_DJANGO_FETCH_MODE_CLASSES = frozenset(map(type, _DJANGO_FETCH_MODES)) - {type(None)}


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
