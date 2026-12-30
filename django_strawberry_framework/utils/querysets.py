"""Shared query-source, field-coercion, sync/async hook, and visibility contracts.

Every framework-owned invocation of ``DjangoType.get_queryset`` goes through the two colored
runners, ``apply_type_visibility_sync`` and ``apply_type_visibility_async``: a mistake in
running that hook leaks rows, so the routing is not decided per surface. The seal they run is a
clone and a shape check, not a proof: the hook is application Python and is trusted (GOAL.md
"Trust boundary"). spec-045 holds the contract.

Cycle-safe by construction: at run time this module imports only ``..conf``, ``..exceptions``,
``..registry`` and its own ``utils`` siblings from the package, so ``types/relay.py`` (imported
at module top by ``types/base.py``) can import from here. It must never import filters / orders
/ mutations / permissions.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import datetime
import inspect
import math
from collections.abc import AsyncIterable, Iterable, Mapping
from decimal import Context as DecimalContext
from decimal import Decimal, InvalidOperation
from itertools import count
from typing import (
    TYPE_CHECKING,
    Generic,
    Literal,
    TypeGuard,
    TypeVar,
    cast,
    overload,
)
from weakref import ref

from asgiref.sync import sync_to_async
from django.core.exceptions import FieldDoesNotExist, FieldError, ValidationError
from django.db import connections, models, router
from django.db.models import sql
from django.db.models.constants import LOOKUP_SEP
from django.db.models.expressions import (
    BaseExpression,
    Col,
    Combinable,
    Exists,
    Expression,
    F,
    OrderBy,
)
from django.db.models.fields.reverse_related import ForeignObjectRel
from django.db.models.manager import BaseManager
from django.db.models.query import (
    ModelIterable,
)
from django.db.models.sql.datastructures import Join

from django_strawberry_framework.conf import django_setting
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.registry import registry

from . import introspection
from ._narrowing import (
    call_method,
    instance_state,
    is_awaitable,
    is_class,
    is_exact_dict,
    is_list,
    is_queryset,
    is_str,
    is_tuple,
    list_of,
    pk_of,
    read_attr,
    require,
)
from ._queryset_private import (
    WINDOW_ATTR_PREFIX,
    clone_without_known_related_objects,
    is_scoped_for,
    mark_scoped,
    model_row_peers,
    queryset_db,
    queryset_hints,
    queryset_prefetch_lookups,
    restore_named_db,
    scoped_source,
    set_queryset_hints,
)
from .errors import (
    _PROHIBIT_NULL_CHARACTERS,
    binds_integer,
    datetime_django_binds,
    refuses_numeric_format,
    refuses_utc_offset,
)
from .lazy import unwrap_lazy_object
from .relations import (
    generated_column,
    is_model_class,
    leading_relation_hops,
    order_column_paths,
    relation_path_fields,
    stored_value_link,
)
from .typing import _OptionsAny, is_async_callable, object_result
from .write_transaction import (
    current_write_pipeline,
    pin_write_queryset,
    pipeline_rows_visible_after_lock,
    pipeline_scoped_queryset,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Collection, Sequence
    from typing import TypeAlias

    from django.db.backends.base.base import BaseDatabaseWrapper
    from django.db.models.query_utils import PathInfo
    from typing_extensions import TypeIs

    from django_strawberry_framework.filters.sets import FilterSet
    from django_strawberry_framework.orders.sets import OrderSet
    from django_strawberry_framework.types.base import DjangoType

    from ._queryset_private import PrefetchLookup
    from .typing import ConcreteField, ModelField

    #: A resolver source after ``Manager`` coercion: a ``QuerySet`` flagged ``True``, or
    #: any other value (a list, a generator) flagged ``False``. The flag discriminates
    #: the union, so ``source[1] is True`` narrows ``source[0]`` to the queryset.
    NormalizedSource: TypeAlias = (
        tuple[models.QuerySet[models.Model, object], Literal[True]] | tuple[object, Literal[False]]
    )

    def is_manager(_value: object, /) -> TypeIs[BaseManager[models.Model]]:
        """Return whether the value is a model manager (a related manager included).

        ``BaseManager`` rather than ``Manager``: Django builds a related manager by
        subclassing the target's default manager class, which a
        ``BaseManager.from_queryset(...)`` declaration leaves outside ``Manager``.
        """
        ...

else:
    is_manager = BaseManager.__instancecheck__

_T = TypeVar("_T")
_QuerySetT = TypeVar("_QuerySetT", bound=models.QuerySet[models.Model, object])
_ModelT = TypeVar("_ModelT", bound=models.Model)
_RowT = TypeVar("_RowT")
_OrderT = TypeVar("_OrderT", bound="str | Combinable")
_RowT_co = TypeVar("_RowT_co", covariant=True)


class SyncMisuseError(ConfigurationError, RuntimeError):
    """Raised where synchronous execution meets what only asynchronous execution can complete.

    An awaitable from a consumer hook (``get_queryset``, a permission hook, a ``resolve_node``
    override), a sidecar's ``apply_sync`` or a resolver on a sync path, or an async-only
    iterable from a resolver. ``utils/execution_mode.py::async_execution`` raises it too, for a
    synchronous operation run while an event loop runs in its thread.

    Both ``except ConfigurationError`` and ``except RuntimeError`` match it.
    ``filters/sets.py::FilterSet.apply`` catches it and raises a plain ``RuntimeError`` from
    it. Consumers import it from ``django_strawberry_framework``; this module is private.
    """


def reject_async_in_sync_context(
    value: Awaitable[object] | _T,
    *,
    owner: str,
    method: str,
    context: str,
    recourse: str,
) -> _T:
    """Guard a synchronous hook result against any awaitable return.

    The caller is a sync seam that cannot await what an ``async def`` override of a consumer
    hook returns. The orphaned coroutine is truthy, so reading it as success would be an
    authorization BYPASS for a permission hook. An awaitable is disposed
    (``_dispose_sync_awaitable``) and raises ``SyncMisuseError``; any other ``value`` is
    returned unchanged.
    """
    if inspect.isawaitable(value):
        kind = "a coroutine" if inspect.iscoroutine(value) else "an awaitable"
        _dispose_sync_awaitable(value)
        raise SyncMisuseError(
            f"{owner}.{method} returned {kind} in a sync {context} context. {recourse}",
        )
    return value


def _disposed_awaitable(value: object) -> bool:
    """Return whether ``value`` was an awaitable, DISPOSING it when it was.

    The raise stays at the caller: a message passed in here would be built on every
    non-awaitable return, and these guards run on the hot path.
    """
    if not inspect.isawaitable(value):
        return False
    _dispose_sync_awaitable(value)
    return True


def _dispose_sync_awaitable(value: object) -> None:
    """Release a rejected awaitable without awaiting it, when possible.

    Native coroutines are closed and futures cancelled, so no "never awaited" warning escapes;
    other awaitables have no standard cleanup protocol. The async runners dispose a nested
    awaitable here too, since awaiting it could recurse over an unbounded chain.
    """
    if inspect.iscoroutine(value):
        value.close()
    elif asyncio.isfuture(value):
        _ = value.cancel()


def model_for(type_cls: type[DjangoType]) -> type[models.Model]:
    """Return the Django model registered to a ``DjangoType``.

    A ``type_cls`` with no definition raises a raw ``AttributeError``.
    """
    return type_cls.__django_strawberry_definition__.model


def base_queryset(model: type[_ModelT], *, using: str | None = None) -> models.QuerySet[_ModelT]:
    """Return a fresh unevaluated base queryset for ``model``, optionally alias-pinned.

    The ``_default_manager`` seed of a read that starts at ``model``, and of a many-side
    relation's planned child, which Django's own related managers read through the default
    manager's class. A read that reaches ``model`` across a join or a single-valued relation
    seeds from :func:`related_queryset` instead.

    The manager's ``get_queryset`` runs on the caller's thread, which under the asynchronous
    executor is the event loop for a seed taken outside a worker. Nothing here hops, so a
    default manager that reads the database raises there.

    ``using`` pins the seed to a database alias. An abstract model has no default manager and
    raises ``ConfigurationError``: a ``DjangoType`` over one serves rows only from a consumer
    resolver that returns concrete instances.
    """
    if model._meta.abstract:
        raise ConfigurationError(
            f"{introspection.name(model)} is an abstract model and has no default manager to seed a "
            f"queryset from. Point Meta.model at a concrete model, or resolve the field with "
            f"a custom resolver that returns concrete rows.",
        )
    manager = model._default_manager
    return manager.using(using).all() if using is not None else manager.all()


def manager_answers_per_request(model: type[models.Model]) -> bool:
    """Whether ``model``'s default manager declares its own seed method.

    Django calls ``get_queryset`` on every read, and an unpinned :func:`base_queryset` seed
    calls ``all()``, so an override of either may answer each request differently (the current
    tenant, language or time), and a plan carrying a queryset it seeded must never be cached
    across requests. ``as_manager()`` and ``from_queryset()`` managers inherit both of Django's
    methods.
    """
    manager_class = type(model._default_manager)
    django_manager = models.Manager[models.Model]
    return (
        manager_class.get_queryset is not django_manager.get_queryset
        or manager_class.all is not django_manager.all
    )


def _yields_model_rows(
    value: object,
) -> TypeIs[models.QuerySet[models.Model]]:
    """Whether ``value``'s own ``_iterable_class`` is a ``ModelIterable``.

    The queryset's class proves no row type: ``QuerySet.__init__`` stores the row iterable on
    the instance, and a subclass or a projection may store another (django-polymorphic's
    ``PolymorphicModelIterable`` yields model rows, a ``Values*`` iterable does not). Read from
    the instance ``__dict__``, so a class-level property dispatches nothing.
    """
    iterable = instance_state(value).get("_iterable_class")
    return is_class(iterable) and issubclass(iterable, ModelIterable)


def related_queryset(
    model: type[models.Model],
    *,
    using: str | None = None,
) -> models.QuerySet[models.Model]:
    """Return a fresh unevaluated queryset of every ``model`` row, in its default manager's class.

    The seed of a read that reaches ``model`` across a join or a single-valued relation, before
    the target type's ``get_queryset`` runs. A join reads no manager, and Django loads a single
    related row through ``_base_manager``, so a filtered ``_default_manager`` is not a
    visibility rule here. Its ``get_queryset`` runs only to supply the queryset class (whose
    methods a hook can call), the alias and the hints: no filter, annotation, ordering or other
    query state. ``Meta.base_manager_name`` is not read, since Django documents that a base
    manager must not filter.

    ``using`` pins the alias; unpinned, the manager's own stands. A class whose ``__init__``
    leaves a row iterable other than a ``ModelIterable`` raises ``ConfigurationError``, and an
    abstract model raises :func:`base_queryset`'s.
    """
    supplied = base_queryset(model)
    queryset_class = type(supplied)
    rows = queryset_class(model=model, using=using if using is not None else queryset_db(supplied))
    if not _yields_model_rows(rows):
        iterable = instance_state(rows).get("_iterable_class")
        raise ConfigurationError(
            f"{introspection.name(model)}'s default manager returns "
            f"{introspection.name(queryset_class)}, whose "
            f"__init__ leaves the row iterable {introspection.name(iterable)}. A relation's rows are "
            f"model instances: the QuerySet class must keep a ModelIterable row iterable.",
        )
    set_queryset_hints(rows, dict(queryset_hints(supplied)))
    return rows


def queryset_as(
    queryset: models.QuerySet[models.Model],
    model: type[models.Model],
) -> models.QuerySet[models.Model]:
    """Return ``queryset``'s rows as ``model``'s, in its default manager's class.

    ``model`` shares the table, so only the classes change: a hook can call the queryset methods
    of its own type's model, and Django builds the rows that type completes. Rows in their own
    model's default order (or none) keep it, as the same rows unhooked do.
    """
    if queryset.model is model:
        return queryset
    rows = related_queryset(model)
    instance_state(rows).update(instance_state(queryset.all()))
    query, own = rows.query, queryset.model
    if own._meta.ordering != model._meta.ordering and not (query.order_by or query.extra_order_by):
        query.add_ordering(*selected_order(query, own)[1])
    rows.model = query.model = model
    return rows


def row_as(row: object, model: type[models.Model]) -> object:
    """Return ``row``, of ``model``'s table or a child's, as ``model``'s own; else as given.

    Django joins and lazy-loads the relation's declared model only, and a relation can hold the
    row it was reached back from, of any model below. The result is a second
    instance, since ``row`` can be the parent another field is reading, built by ``from_db`` as
    any loaded row is; what else ``row`` holds is carried over. They share their ``_state``, so
    a relation either loads is loaded for both, and the new one joins the ``FETCH_PEERS`` peers.
    """
    row = unwrap_lazy_object(row)
    concrete = require(model._meta.concrete_model, is_model_class)
    if type(row) is model or not isinstance(row, concrete):
        return row
    # A child's row loads its own key and can defer the one it is read by here.
    keys = {key.attname: read_attr(row, key.attname) for key in model._meta.pk_fields}
    held = {**instance_state(row), **keys}
    names = [field.attname for field in model._meta.concrete_fields if field.attname in held]
    served = model.from_db(row._state.db, names, [held[name] for name in names])
    instance_state(served).update({**held, **instance_state(served), "_state": row._state})
    if is_list(peers := model_row_peers(row)):
        peers.append(ref(served))
    return served


def selected_order(
    query: sql.Query,
    model: type[models.Model],
) -> tuple[Literal["extra", "explicit", "model_default", "nothing"], tuple[str | Combinable, ...]]:
    """Return the ordering collection Django compiles for ``query``, as ``(source, terms)``.

    The collections are alternatives, never a union, so a term in one Django did not pick
    reaches no SQL (spec-050 Decision 6). Django reads ``Meta.ordering`` by truthiness, so
    ``None`` is no default order, never an iterable. ``model`` is the caller's rather than
    ``query.get_meta()``, so a connection's plan-time and resolve-time orders derive from one
    model read.

    A grouped query (``annotate(n=Count(...))``) compiles no ``"model_default"`` terms. They
    are still answered, since they name the order the rows are meant to have, and a caller
    needing them in the SQL asks ``QuerySet.ordered`` and writes them out. A ``.reverse()``'d
    query (``standard_ordering`` False) compiles each of these terms flipped.
    """
    if query.extra_order_by:
        return "extra", tuple(query.extra_order_by)
    if query.order_by:
        return "explicit", tuple(query.order_by)
    if query.default_ordering and model._meta.ordering:
        return "model_default", tuple(model._meta.ordering)
    return "nothing", ()


class _UnexpandableOrderError(Exception):
    """An order name the compiler reads as written: it rejects the expansion, or cannot run it."""


def _names_to_path(
    query: sql.Query,
    names: Sequence[str],
    opts: _OptionsAny,
) -> tuple[list[PathInfo], ModelField, tuple[object, ...], Sequence[str]]:
    """Return ``query.names_to_path(names, opts, allow_many=True, fail_on_missing=False)``.

    django-stubs types the path steps and the final field ``Any``; Django returns the
    ``PathInfo`` steps, the field the last resolved name names, its targets, and the
    names left over.
    """
    return query.names_to_path(names, opts, allow_many=True, fail_on_missing=False)


def lookup_target_fields(query: sql.Query, lookup: str) -> tuple[object, ...]:
    """Return the fields a filter on ``lookup`` holds its value to, over ``query``; ``()`` for none.

    Resolved as ``Query.build_filter`` resolves a filter argument, except that a name past a
    relation is never ``query``'s annotation (``_solve_lookup_type``). A path ending on a field
    answers its column (``occurred_at`` for ``occurred_at__year``), one ending on a relation
    the fields of the model its last hop reaches that the join compares, and an annotation its
    ``output_field``. ``()`` where Django refuses the path (``FieldError``): a name naming
    nothing, a generic foreign key hop, or an expression whose output field Django cannot
    resolve.
    """
    try:
        query, _lookups, field_parts, expression = _solve_lookup_type(query, lookup)
        if expression is not False:
            return (read_attr(expression, "output_field"),)
        return _names_to_path(query, field_parts, query.get_meta())[2]
    except FieldError:
        return ()


def _solve_lookup_type(
    query: sql.Query,
    lookup: str,
) -> tuple[sql.Query, Sequence[str], Sequence[str], Expression | Literal[False]]:
    """Return ``query.solve_lookup_type(lookup)`` with no annotation read past a relation, and its query.

    ``Query.names_to_path`` reads a name the model a relation reaches has no field for as
    ``query``'s own selected annotation, at any position of the path, though that expression is
    over ``query``'s model and never over the rows past the hop. A path ending on such a name
    is walked again over a clone of ``query`` selecting no annotation, so it is split as it is
    over the same rows unannotated. A name the path starts with is still read as ``query``'s
    annotation or alias. The first element is the query the answer was walked over, for a
    caller's later walk.
    """
    lookups, field_parts, expression = query.solve_lookup_type(lookup)
    # An annotation or alias the path starts with is ``expression``: a selected annotation
    # the walk ends on was read past a relation.
    if expression is not False or field_parts[-1] not in query.annotation_select:
        return query, lookups, field_parts, expression
    unselected = query.clone()
    unselected.set_annotation_mask(())
    return unselected, *unselected.solve_lookup_type(lookup)


def split_lookup(
    query: sql.Query,
    lookup: str,
) -> tuple[tuple[str, ...], ModelField | Expression, tuple[str, ...]]:
    """Split ``lookup`` as ``Query.build_filter`` splits a filter argument over ``query``.

    Returns the names the path is spelled with, what ``Query.build_lookup`` applies the
    leftover to, and the leftover transforms and lookup. The second is the expression an
    annotation or alias at the start of the path names, else the final field of the walk, which
    is the relation's own field where the path ends on a relation (a reverse relation's
    ``ForeignObjectRel``, a many-to-many's through key onto its target). A name past a relation
    is never ``query``'s annotation (``_solve_lookup_type``). Raises ``FieldError`` where
    Django refuses the path.
    """
    query, lookups, field_parts, expression = _solve_lookup_type(query, lookup)
    names = lookup.split(LOOKUP_SEP)
    start = (
        expression
        if expression is not False
        else _names_to_path(query, field_parts, query.get_meta())[1]
    )
    return tuple(names[: len(names) - len(lookups)]), start, tuple(lookups)


def joinless_relation_on(
    model: type[models.Model],
    lookup: str,
) -> tuple[ModelField, tuple[str, ...]] | None:
    """Return the relation Django builds no join for that a filter on ``lookup`` reaches; ``None``.

    Such a relation has no ``related_model`` (a ``GenericForeignKey``) and comes with the names
    ``lookup`` spells past it. ``lookup`` is walked name by name as ``Query.names_to_path``
    walks a filter argument, each name read on the model the hop before it reaches. ``None``
    where the walk reaches a column, a name the model does not carry (a queryset's annotation
    or alias, a typo, a lookup), or the end of ``lookup`` on a relation Django joins.
    """
    query = sql.Query(model)
    opts: _OptionsAny = model._meta
    names = lookup.split(LOOKUP_SEP)
    for position, name in enumerate(names):
        try:
            # One name: Django answers its hops, or raises for a name it cannot walk.
            steps, reached, _targets, _rest = _names_to_path(query, [name], opts)
        except FieldError:
            try:
                field = opts.get_field(name)
            except FieldDoesNotExist:
                return None
            joinless = field.is_relation and not field.related_model
            return (field, tuple(names[position + 1 :])) if joinless else None
        # A column ends the walk, a parent's inherited one included (its steps are the parent
        # hop): the names past it are its transforms and lookup, never fields.
        if not reached.is_relation:
            return None
        opts = steps[-1].to_opts
    return None


@dataclasses.dataclass(frozen=True, slots=True)
class ResolvedOrderName:
    """An order name as ``Query.setup_joins`` resolves it (``resolve_order_name``).

    ``path`` is the ``PathInfo`` steps of the joins the name sets up. ``final_field`` is the
    field the walk ends on: a local column, or the join field of the last hop (for a
    many-to-many the through table's key to the target, for a generic relation its reverse
    relation). ``lookups`` is the pieces left over once one names no field. ``related_opts`` is
    the model the last hop reaches when nothing is left over. ``substitute`` is the related
    ``Meta.ordering`` the compiler orders the name by instead of a column, or ``None``.
    """

    path: Sequence[PathInfo]
    final_field: ModelField
    lookups: Sequence[str]
    related_opts: _OptionsAny | None
    substitute: Sequence[str | Combinable] | None


def resolve_order_name(query: sql.Query, name: str, opts: _OptionsAny) -> ResolvedOrderName:
    """Resolve ``name`` (no direction) against ``opts`` the way the compiler resolves an order name.

    Reads ``query`` only for the annotation and filtered-relation names the walk falls back to,
    and adds no join to it. Raises ``FieldError`` where Django raises: a first piece naming
    nothing, or a generic foreign key.

    ``substitute`` is set under the condition ``SQLCompiler.find_ordering_name`` tests on what
    ``setup_joins`` returns: a relation whose model declares an ordering, named neither
    ``"pk"`` nor by the final field's ``attname`` (``"author_id"``). A plain
    ``ForeignObject``'s ``attname`` is its name, so it keeps its carrier columns. A reverse
    relation has no ``attname``, which the compiler reads as ``None`` too, and a many-to-many's
    final field is the through key (``"genre_id"``), so neither one's name is kept as a column
    when the related model declares an ordering.
    """
    path, final_field, _targets, rest = _names_to_path(query, name.split(LOOKUP_SEP), opts)
    related_opts: _OptionsAny | None = path[-1].to_opts if path and not rest else None
    substitute = (
        related_opts.ordering
        if related_opts is not None
        and related_opts.ordering
        and final_field.is_relation
        and getattr(final_field, "attname", None) != name.rsplit(LOOKUP_SEP, maxsplit=1)[-1]
        and name != "pk"
        else None
    )
    return ResolvedOrderName(path, final_field, rest, related_opts, substitute)


def _expanded_order_name(
    query: sql.Query,
    name: str,
    *,
    descending: bool,
    opts: _OptionsAny,
    prefix: str,
    start: object,
    seen: set[tuple[object, ...]],
) -> list[str | F | Expression]:
    """Expand one order name the way ``SQLCompiler.find_ordering_name`` does, as order terms.

    ``prefix`` is the relation path the expansion descended through, so the terms are spelled
    from ``query``'s model. A name the compiler does not expand is spelled as the columns it
    orders by: a carrier-backed relation as its carriers
    (``utils/relations.py::order_column_paths``), a ``"pk"`` reached through a relation as that
    model's key column. Raises ``_UnexpandableOrderError`` for a name that resolves to no field
    (a related ``"?"``), a relation step ``seen`` already holds (an ordering loop), and an
    ordering item that is neither a name nor an order expression.
    """
    try:
        resolved = resolve_order_name(query, name, opts)
    except FieldError:
        raise _UnexpandableOrderError(name) from None
    ordering = resolved.substitute
    related_opts = resolved.related_opts
    if related_opts is None or ordering is None:
        # A transform left over is never spelled by carriers either.
        terminal: ModelField | None = None if resolved.lookups else resolved.final_field
        sign = "-" if descending else ""
        # ``"pk"`` inside a related ordering is never expanded there; spelled from the
        # outer query it must name the key column, or a relation key would expand.
        spelled = opts.pk.attname if prefix and name == "pk" else name
        return [f"{sign}{column}" for column in order_column_paths(f"{prefix}{spelled}", terminal)]
    # ``SQLCompiler.find_ordering_name``'s ``already_seen`` key: the join columns of the
    # expansion's start (``start``) and of every join its path adds.
    step = (
        start,
        *(
            tuple(
                tuple(read_attr(side, "column") for side in require(pair, is_tuple))
                for pair in list_of(call_method(hop.join_field, "get_joining_fields"))
            )
            for hop in resolved.path
        ),
    )
    if step in seen:
        raise _UnexpandableOrderError(name)
    seen.add(step)
    nested = f"{prefix}{name}{LOOKUP_SEP}"
    expanded: list[str | F | Expression] = []
    for item in ordering:
        if isinstance(item, str):
            expanded.extend(
                _expanded_order_name(
                    query,
                    item.removeprefix("-"),
                    descending=descending != item.startswith("-"),
                    opts=related_opts,
                    prefix=nested,
                    start=step[-1],
                    seen=seen,
                ),
            )
            continue
        if not isinstance(item, (F, BaseExpression)):
            # The compiler calls ``asc()`` on any other item and fails there.
            raise _UnexpandableOrderError(name)
        # An ``OrderBy`` is lifted as written - ``-relation`` does not invert it - while a
        # bare expression takes the relation term's direction.
        ordered = item if isinstance(item, OrderBy) else item.desc() if descending else item.asc()
        expanded.append(ordered.prefix_references(nested))
    return expanded


def expand_relation_order(
    order_by: Iterable[_OrderT],
    query: sql.Query,
) -> list[_OrderT | str | F | Expression]:
    """Return ``order_by`` with every relation-name term replaced by what the compiler orders by.

    The compiler orders a STRING term ending on a relation by the related model's
    ``Meta.ordering``, recursively (``resolve_order_name`` holds the exceptions). A ``Window``
    order resolves the same string as an ``F``, the relation's key column, so a window ordered
    by the terms as written numbers its rows in another order than the statement compiling
    them. Both read an expanded term the same way: a column path, or an expression spelled from
    ``query``'s model.

    A string the compiler reads before the field path (an annotation, an ``extra`` name) stays
    as written, and so does a name ``Query.names_to_path`` cannot resolve (``"?"``) or whose
    expansion the compiler rejects (a related ``"?"``, an ordering loop), so Django raises its
    own ``FieldError`` where it raises one.
    """
    return [spelled for term in order_by for spelled in _expanded_order_term(term, query)]


def _expanded_order_term(
    term: _OrderT,
    query: sql.Query,
) -> Sequence[_OrderT | str | F | Expression]:
    """Expand one ``expand_relation_order`` term, or return it as written."""
    if not isinstance(term, str):
        return (term,)
    name = term.removeprefix("-")
    if name in query.annotations or name in query.extra:
        # The compiler reads these before the field path, as the term written.
        return (term,)
    try:
        return _expanded_order_name(
            query,
            name,
            descending=term.startswith("-"),
            opts=query.get_meta(),
            prefix="",
            start=None,
            seen=set(),
        )
    except _UnexpandableOrderError:
        return (term,)


def initial_queryset(type_cls: type[DjangoType]) -> models.QuerySet[models.Model]:
    """Return ``model._default_manager.all()`` for a ``DjangoType``'s model.

    The type-keyed form of :func:`base_queryset`.
    """
    return base_queryset(model_for(type_cls))


def normalize_query_source(source: object) -> NormalizedSource:
    """Coerce a ``Manager`` to its ``QuerySet`` and report whether the result is one.

    Returns ``(source, is_queryset)``. A manager (any ``BaseManager``) becomes what its
    ``all()`` returns, and fails closed when that is no ``QuerySet``
    (``_coerced_manager_queryset``): it must NEVER fall into the ``False`` branch, which is for
    a list or generator a consumer returned on purpose and skips visibility. Any other value
    passes through unchanged. An asynchronous caller coerces a ``Manager`` in a worker first
    (``manager_queryset_async``).
    """
    if is_manager(source):
        return _coerced_manager_queryset(source), True
    if isinstance(source, models.QuerySet):
        return source, True
    return source, False


async def manager_queryset_async(source: object) -> object:
    """Return ``source`` with a manager (``is_manager``) coerced to its ``QuerySet`` in a worker.

    A Manager's ``all()`` can query (a reverse foreign key's related manager reloads a deferred
    ``to_field`` key, a project ``get_queryset`` may read the database), so it runs in one
    thread-sensitive worker. Any other source comes back unchanged, with no hop.
    """
    if is_manager(source):
        return await sync_to_async(_coerced_manager_queryset)(source)
    return source


def identity_key(field: ModelField | None, value: object) -> object:
    """Return the key one identity of ``field``'s column compares by: the column's own value.

    The basis on which the package matches an identity it decoded against the rows a query
    returned. ``field.to_python`` casts both sides, so they compare by value, not by spelling
    (spec-032 Decision 5): ``2.50`` is the stored ``2.5``, ``"07"`` is the integer pk ``7``, an
    upper-case UUID is its lower-case form, and an aware datetime is its instant in any UTC
    offset. A naive datetime under ``USE_TZ`` keys as the aware value Django binds for it
    (``column_python_value``). Equality a database collation adds is no part of the column's
    value, so an id the lookup matched only through it misses.

    A side with no column to cast against (``field`` is ``None`` or no concrete
    ``models.Field``: a ``relay.NodeID`` attribute naming no model field) keys by ``str``, and
    so does a value the cast leaves unhashable (a list from a composite or array column).
    """
    if not isinstance(field, models.Field):
        return str(value)
    key = column_python_value(field, value)
    if isinstance(key, datetime.datetime):
        offset = key.utcoffset()
        if offset is not None:
            # An aware datetime keys by its instant, a ``timedelta`` from ``datetime.min``
            # that no instant overflows. PEP 495 makes a wall clock its zone repeats or
            # skips (a DST fold or gap) unequal to the same instant in any other zone, so
            # a naive id made aware in the default zone would never equal its UTC row.
            utc = datetime.timezone.utc
            origin = datetime.datetime.min.replace(tzinfo=utc)
            return key.replace(tzinfo=utc) - origin - offset
    try:
        _ = hash(key)
    except TypeError:
        return str(key)
    return key


def names_row(row: models.Model, pk: object) -> bool:
    """Whether ``pk`` names ``row`` by the primary key column's own value (``identity_key``).

    The gate a write decode applies to the row its ``pk`` lookup returned: the lookup compares
    under the column's collation, so a key matching the stored one only there (``ABC`` for
    ``abc``) names no row, the answer ``node(id:)`` gives it. A composite key compares member
    by member.
    """
    fields = row._meta.pk_fields
    if len(fields) == 1:
        return identity_key(fields[0], pk) == identity_key(fields[0], pk_of(row))
    return all(
        identity_key(field, value) == identity_key(field, held)
        for field, value, held in zip(fields, list_of(pk), list_of(pk_of(row)), strict=True)
    )


def _value_codecs(field: ConcreteField) -> tuple[ConcreteField, ...]:
    """Return the fields whose ``to_python`` / ``get_db_prep_value`` code ``field``'s value, in order.

    ``field`` first, so a consumer subclass's own methods hold (Django's
    ``ForeignKey.to_python`` / ``get_db_prep_value`` delegate to the column the key
    references). When the value is stored in a ``GeneratedField`` (``field`` itself or the
    ``to_field`` its key links reach), that delegation ends on the generated field's own
    methods, the identity, so the column it computes (``relations.py::generated_column``)
    codes the value next: a key subclass's cast and the computed column's both apply.
    """
    stored: ConcreteField = field
    while isinstance(stored, models.ForeignKey):
        stored = stored.target_field
    column = generated_column(stored)
    return (field,) if column is None else (field, column)


def _cast_value(field: ConcreteField, value: object) -> object:
    """Return ``value`` cast by each of ``_value_codecs(field)``'s ``to_python`` in turn."""
    for codec in _value_codecs(field):
        value = object_result(codec.to_python, value)
    return value


def column_python_value(field: ConcreteField, value: object) -> object:
    """Return ``field.to_python(value)``, a ``DateTimeField``'s naive value read as Django binds it.

    The cast is ``_value_codecs``'. When the column the value is stored in is a
    ``DateTimeField``, a date or naive datetime is the datetime Django's lookup and save bind
    for it: under ``USE_TZ``, aware in the default time zone
    (``errors.py::datetime_django_binds``). Django makes that projection with a
    ``RuntimeWarning``; reading it here is silent. Every other value is ``to_python``'s.
    """
    if not isinstance(stored_value_link(field)[0], models.DateTimeField):
        return _cast_value(field, value)
    stamp = value if isinstance(value, datetime.date) else _cast_value(field, value)
    if not isinstance(stamp, datetime.date):
        return stamp
    return datetime_django_binds(stamp, use_tz=bool(django_setting("USE_TZ")))


def truncates_to_integer(field: ModelField | None, value: object) -> bool:
    """Whether ``value`` is a fractional number the integer column ``field`` would truncate.

    ``IntegerField.to_python`` turns ``Decimal("1.5")`` into ``1``, but a fractional number
    equals no integer, so it names no row. The number answers for its own integrality and is
    never cast to an integer to be compared with it: django-filter caps a decimal only from
    above, and each such cast or comparison of ``-1E+1000000``, a million-digit integer, costs
    seconds. ``False`` for a number equal to its integer cast, a non-finite one, a ``bool``, a
    string, any other type, and a non-integer ``field``.
    """
    if not isinstance(field, models.IntegerField):
        return False
    if isinstance(value, Decimal):
        return value.is_finite() and value != value.to_integral_value()
    return isinstance(value, float) and math.isfinite(value) and not value.is_integer()


def lookup_read_alias(model: type[models.Model]) -> str:
    """Return the database a lookup of ``model``'s rows reads when no queryset is in hand.

    The write pipeline's pinned alias inside ``open_write_pipeline``, the router's read
    database for ``model`` everywhere else. An identity decode coerces against this alias
    (``coerce_field_value_or_none``), so the value is prepared for the connection the lookup
    binds it on.
    """
    pipeline = current_write_pipeline()
    if pipeline is not None:
        return pipeline.alias
    return router.db_for_read(model)


def coerce_field_value_or_none(field: ModelField | None, value: object, *, alias: str) -> object:
    """Coerce ``value`` to what ``field``'s column can hold on ``alias``; ``None`` if it names no row.

    spec-032 Decision 5 holds the contract: the value is cast (``column_python_value``),
    prepared as Django's own lookup prepares it (``Field.get_db_prep_value``), then held to the
    storage domain of the column storing it (``relations.py::stored_value_link``). The field's
    validators are never run: ``objects.create``, ``bulk_create``, ``QuerySet.update`` and a
    migration all skip ``full_clean``, so a row a validator would refuse can still be stored.

    ``alias`` is the database the lookup reads: the filtered queryset's ``db``, or
    ``lookup_read_alias``. A value only that backend refuses names no row there, and only
    there. A lazy value is read as the object it stands for. Text holding an embedded NUL names
    no row on any backend: no mutation stores one (``write_values.py::unstorable_text_error``),
    and PostgreSQL refuses to bind one. A ``ForeignObjectRel`` or ``None`` field has no column,
    so it answers ``None`` too.

    ``OverflowError`` is caught because ``DurationField.to_python`` raises it past
    ``timedelta``'s range and ``IntegerField.to_python`` for an infinity. One error is not: on
    PostgreSQL a project integer field naming an internal type Django's psycopg adapter does
    not know raises Django's own ``KeyError`` from the bind (``adapt_integerfield_value``), as
    a Django filter on it does.
    """
    if not isinstance(field, models.Field):
        return None
    connection = connections[alias]
    # The declared field casts and prepares the value, then for a generated column the
    # column it computes (``_value_codecs``); the storage-domain checks below read the
    # column the value is stored in (``stored_value_link``).
    try:
        coerced = column_python_value(field, unwrap_lazy_object(value))
        if is_str(coerced):
            _PROHIBIT_NULL_CHARACTERS(coerced)
        bound = coerced
        for codec in _value_codecs(field):
            bound = object_result(codec.get_db_prep_value, bound, connection, prepared=False)
    except (
        ValidationError,
        TypeError,
        ValueError,
        OverflowError,
    ):
        return None
    column = stored_value_link(field)[0]
    if truncates_to_integer(column, value):
        return None
    # The adapter refusals ran in ``get_db_prep_value`` above; PostgreSQL's passes an aware
    # datetime or time through, and its server may refuse the UTC offset.
    if isinstance(column, models.DateTimeField | models.TimeField) and refuses_utc_offset(
        connection,
        [coerced],
    ):
        return None
    if (
        isinstance(bound, int)
        and not isinstance(bound, bool)
        and not binds_integer(connection, column, bound)
    ):
        return None
    if isinstance(coerced, Decimal) and isinstance(column, models.DecimalField):
        return _stored_decimal_or_none(coerced, column, connection)
    return coerced


def _stored_decimal_or_none(
    number: Decimal,
    column: ModelField,
    connection: BaseDatabaseWrapper,
) -> Decimal | None:
    """Return the value ``column`` stores that equals ``number``, or ``None`` when none does.

    ``number`` is quantized to ``decimal_places`` within ``max_digits``: one needing more
    integer digits than the column holds, or a finer fraction than it keeps, equals no stored
    value. A column declared without ``max_digits`` (django-stubs types it ``int``, Django
    accepts ``None``) is ``_unconstrained_decimal_or_none``'s.
    """
    digits = read_attr(column, "max_digits")
    if not isinstance(digits, int):
        return _unconstrained_decimal_or_none(number, connection)
    places = read_attr(column, "decimal_places")
    try:
        held = number.quantize(
            Decimal(1).scaleb(-places if isinstance(places, int) else 0),
            context=DecimalContext(prec=digits),
        )
    except InvalidOperation:
        return None
    return held if held == number else None


def _unconstrained_decimal_or_none(
    number: Decimal,
    connection: BaseDatabaseWrapper,
) -> Decimal | None:
    """Return ``number`` as an unconstrained ``numeric`` on ``connection`` binds it, else ``None``.

    A zero on PostgreSQL drops its scale and exponent (``0``, sign kept), which ``numeric``
    parses on every server version, so ``refuses_numeric_format`` is never asked about one:
    whether the server parses a zero at its exponent endpoint depends on its version, and
    reading that may open a connection, which Django refuses on the event loop an async node id
    decode runs on.

    Any other spelling binds as written when ``refuses_numeric_format`` does not refuse it (on
    every backend but PostgreSQL, always); otherwise the trailing fractional zeros go from the
    coefficient itself, never through ``Decimal.normalize``, whose context precision would
    round a long coefficient. A spelling still refused equals no stored value.
    """
    sign, coefficient, _ = number.as_tuple()
    if number.is_zero() and connection.vendor == "postgresql":
        return Decimal((sign, (0,), 0))
    if not refuses_numeric_format(connection, (number,)):
        return number
    exponent = number.adjusted() - len(coefficient) + 1
    kept = len(coefficient)
    while exponent < 0 and kept > 1 and coefficient[kept - 1] == 0:
        kept -= 1
        exponent += 1
    stripped = Decimal((sign, coefficient[:kept], exponent))
    return None if refuses_numeric_format(connection, (stripped,)) else stripped


def sync_pipeline_recourse(flavor_noun: str) -> str:
    """Build the ``SyncMisuseError`` recourse a sync write pipeline appends.

    Each write flavor's own ``*_ASYNC_RECOURSE`` constant is computed from it. NOT used for the
    Relay recourse (``types/relay.py::_RELAY_ASYNC_RECOURSE``: async IS possible there) or the
    permission recourses (about the permission hooks, not ``get_queryset``).
    """
    return (
        f"A {flavor_noun} runs its ORM pipeline synchronously (under one sync_to_async "
        "call on the async surface), so it cannot await an async get_queryset hook; "
        "redefine the target type's get_queryset as a sync method."
    )


def sync_execute_recourse(subject_clause: str) -> str:
    """Build the ``SyncMisuseError`` recourse a read seam under ``schema.execute_sync()`` appends.

    The connection field, the list field and the generated relation resolvers refuse an
    ``async def get_queryset`` under the synchronous executor with the same guidance; only
    the subject clause naming the seam differs, so each surface's own ``*_ASYNC_RECOURSE``
    constant is computed from it. NOT used for the Relay node defaults
    (``types/relay.py::_RELAY_ASYNC_RECOURSE``: the async branch awaits the hook, so the
    recourse is to invoke them from an async resolver), the write pipelines
    (``sync_pipeline_recourse``: no ``schema.execute()`` alternative reaches them), or the
    permission recourses (about the permission hooks, not ``get_queryset``).
    """
    return (
        f"{subject_clause} under schema.execute_sync(), which cannot await an async "
        "get_queryset hook; run the operation with await schema.execute() (or the async "
        "view), or redefine get_queryset as a sync method."
    )


def apply_async_recourse(subject_clause: str, async_clause: str) -> str:
    """Build the ``SyncMisuseError`` recourse a related filter/order sync read appends.

    ``FilterSet.apply_sync`` / ``OrderSet.apply_sync`` read a relation target's
    ``get_queryset`` synchronously; their ``apply_async`` counterparts are the recourse.
    Only the subject clause and the ``apply_async`` clause differ (the filter clause notes
    a connection field reaches it under ``await schema.execute()``), so each set family's
    own ``*_ASYNC_RECOURSE`` constant is computed from it.
    """
    return f"{subject_clause}; {async_clause} instead, or redefine get_queryset as a sync method."


def is_async_only_iterable(value: object) -> TypeGuard[AsyncIterable[object]]:
    """Whether ``value`` iterates only asynchronously.

    The ``not Iterable`` half is essential: a Django ``QuerySet`` is both sync and async
    iterable and must never classify as async-only.
    """
    return isinstance(value, AsyncIterable) and not isinstance(value, Iterable)


def reject_async_iterable_in_sync_context(
    value: object,
    *,
    flavor_noun: str,
    async_executor: bool,
) -> None:
    """Reject an async-only resolver SOURCE under synchronous GraphQL execution.

    Strawberry's sync completion would route such a value to its synchronous slicer, which
    fails with a blank ``AssertionError``. Under async execution this is a no-op.

    ``async_executor`` is the CALLER's answer to which executor is driving
    (``utils/execution_mode.py::operation_is_async``), never a reading of the ambient event
    loop: the two disagree whenever a synchronous operation is started while a loop is running
    in its thread, and a guard that sampled the loop would pass a value the executor cannot
    consume.
    """
    if is_async_only_iterable(value) and not async_executor:
        raise SyncMisuseError(
            f"A {flavor_noun} resolver returned an AsyncIterable in a sync execution "
            "context. Use `await schema.execute(...)` for async iterable resolvers.",
        )


def _concrete_or_none(candidate: object) -> type[models.Model] | None:
    """Return ``candidate._meta.concrete_model`` if ``candidate`` is a model class, else ``None``.

    ``models.Model`` itself carries no ``_meta`` and answers ``None``.
    """
    meta: object = getattr(candidate, "_meta", None) if is_model_class(candidate) else None
    concrete: type[models.Model] | None = getattr(meta, "concrete_model", None)
    return concrete


class VisibleRowExists(Exists):
    """The framework's visibility test over related rows: Django's ``Exists``, under its own name.

    Built by ``optimizer/predicates.py::visible_row_exists``. It defines nothing of its own: it
    is a distinct exact type so the keyset order state can recognize the framework's test and
    nothing else.
    """


def _prefetch_relation_target_or_none(
    parent_model: type[models.Model],
    path: object,
) -> type[models.Model] | None:
    """Return the model the prefetch lookup ``path`` terminates on, or ``None``.

    Each part is read in Django's prefetch spelling (``utils/relations.py::_relation_spelled``
    under ``"accessor"``: a reverse relation by ``get_accessor_name()``, a forward field by its
    name), then in the query spelling, which a hinted ``Prefetch`` may also name a reverse
    relation in (the optimizer rebases it onto the accessor); so ``"items__entries"`` answers
    the target of ``entries`` on the child model. A part naming no relation with a model
    target (an unknown name, a column, a ``GenericForeignKey``, an unresolved lazy-FK string)
    answers ``None`` and the fetch-time traversal is left to Django.
    """
    if not is_str(path):
        return None
    hops = relation_path_fields(parent_model, path, source="accessor", fallback="query")
    return require(read_attr(hops[-1], "related_model"), is_model_class) if hops else None


@dataclasses.dataclass(frozen=True, slots=True)
class _SealPolicy(Generic[_RowT_co]):
    """The per-surface option set ``_seal_or_defect`` runs under, declared once.

    The type parameter is the row type a sealed queryset yields under the policy:
    ``models.Model`` when ``require_model_rows`` holds, ``object`` otherwise. A new option is a
    field here plus its check in the seal, never a keyword threaded through the boundary chain,
    which a runner could silently miss. spec-045 Decisions 4 and 5 hold what the first three
    refuse and why.

    - ``require_model_rows``: the row iterable must be a ``ModelIterable``. Off only for the
      cascade, which re-projects the sealed queryset and never iterates its rows.
    - ``reject_sliced``: a sliced query is a defect. INDEPENDENT of ``require_model_rows``,
      since the cascade takes a projection and refuses a slice. Off only where something
      downstream answers for the slice (``_PREFETCH_CHILD_POLICY``).
    - ``require_shared_alias``: the candidate's explicit ``_db`` must EQUAL the outer effective
      alias, INCLUDING when that alias is ``None``, so a sealed child never leaves its parent's
      connection. Set only by the two child policies.
    - ``require_unevaluated``: the candidate's ``_result_cache`` must be ``None``. On only for
      a post-sidecar result, where rows already fetched mean the override answered another
      query than the one about to run. No ``get_queryset`` seal sets it, because one hook's
      verdict must not depend on which field called it (spec-050 Decision 8).
    - ``link_table``: the many-to-many link a ``Prefetch`` child will be read through, which
      its hook's joins are kept apart from (``_hold_hook_joins``).
    """

    require_model_rows: bool = True
    reject_sliced: bool = True
    require_shared_alias: bool = False
    require_unevaluated: bool = False
    link_table: str | None = None


# What a seal runs under when its surface passes none of the policies below.
_DEFAULT_SEAL_POLICY: _SealPolicy[models.Model] = _SealPolicy()
# ``apply_cascade_permissions`` at BOTH of its ends: the root it is handed and every target
# hook's return. A ``.values()`` projection is supported input there. A slice is not: the
# walk narrows by ``.filter(...)``, which Django refuses after one.
_CASCADE_SEAL_POLICY: _SealPolicy[object] = _SealPolicy(require_model_rows=False)
# The optimizer walker's NESTED-CONNECTION ``Prefetch`` child. Its own gate
# (``nested_fetch.py::unwindowable_child_queryset_reason``) degrades a sliced child to the
# per-parent pipeline WITHOUT recomposing onto it.
_PREFETCH_CHILD_POLICY: _SealPolicy[models.Model] = _SealPolicy(
    reject_sliced=False,
    require_shared_alias=True,
)
# The optimizer walker's PLAIN-LIST-relation ``Prefetch`` child, and the source
# ``related_manager_rows`` seals again. No gate classifies a slice here: Django re-applies the
# relation's own filters to the child (``RelatedManager._apply_rel_filters``), which raises a
# raw ``TypeError`` on a sliced query.
_LIST_RELATION_CHILD_POLICY: _SealPolicy[models.Model] = _SealPolicy(require_shared_alias=True)
# Every public ``FilterSet.apply_*`` and ``OrderSet.apply_*`` return.
_SIDECAR_RESULT_POLICY: _SealPolicy[models.Model] = _SealPolicy(require_unevaluated=True)


def _routing_hints_equal(cand_hints: object, orig_hints: object) -> bool:
    """Compare raw routing hints by key set and value identity.

    Exact dictionaries match when their key sets match and each value is the same object. Other
    hints objects match only by identity. Absent (``None``) and empty (``{}``) hints differ.
    """
    if cand_hints is orig_hints:
        return True
    if not is_exact_dict(cand_hints) or not is_exact_dict(orig_hints):
        return False
    same_keys = cand_hints.keys() == orig_hints.keys()
    return same_keys and all(cand_hints[k] is v for k, v in orig_hints.items())


@dataclasses.dataclass(frozen=True, slots=True)
class _RoutingIntent:
    """The source queryset's routing, frozen before a consumer sidecar method receives it.

    ``db`` and ``hints`` are the raw ``QuerySet`` state a returned candidate is compared
    against. ``effective_alias`` is the connection that state resolved to, and the accepted
    result is PINNED to it: a hint value is an arbitrary consumer object whose mutable state a
    router may read, so unchanged hints prove nothing about the connection a later read would
    pick (spec-050 Decision 5).
    """

    db: str | None
    hints: dict[str, object] | None
    effective_alias: str


def _snapshot_routing_intent(queryset: models.QuerySet[models.Model]) -> _RoutingIntent:
    """Freeze a sealed source's routing BEFORE consumer code receives it.

    The sidecar method is handed the very same queryset object, so its routing cannot be read
    afterwards. Hints in an exact ``dict`` are copied, so an in-place edit cannot rewrite the
    expectation either; any other hints object is held as itself.

    An unrouted source's alias is resolved through Django's own ``QuerySet.db`` and frozen as
    its exact text, a ``TextChoices`` / ``StrEnum`` member included. An explicit alias, the
    empty string included, is taken as it stands without asking the router. The router is the
    deployment's own code and is trusted: whatever it raises propagates.
    """
    db = queryset_db(queryset)
    hints: dict[str, object] | None = queryset_hints(queryset)
    if type(hints) is dict:
        hints = dict(hints)
    effective_alias = introspection.text(queryset.db) if db is None else db
    return _RoutingIntent(db=db, hints=hints, effective_alias=effective_alias)


def _validate_post_orderset_result(
    expected_routing: _RoutingIntent,
    post_order_candidate: object,
    method_name: str,
    *,
    model: type[models.Model],
) -> models.QuerySet[models.Model]:
    """Validate and seal a public sidecar ``apply_sync`` / ``apply_async`` return.

    ``method_name`` names the ``FilterSet`` or ``OrderSet`` method that produced
    ``post_order_candidate``. ``expected_routing`` was frozen before that method ran; the
    source queryset itself is never read here, because by now the override has had it.
    ``model`` is the model the field captured, not a fresh read of the target.
    """
    sealed, defect = _seal_or_defect(
        post_order_candidate,
        model,
        expected_routing.effective_alias,
        _SIDECAR_RESULT_POLICY,
        expected_routing=expected_routing,
    )
    if defect is not None:
        model_name = introspection.name(model)
        # Every SHAPE defect renders one wording; ``routing``, ``combined`` and ``windowed`` have
        # their own. An explicit per-code map, so a code added to the seal without an arm here
        # still names itself as a framework defect.
        #
        # ``alias`` has no arm because ``routing`` subsumes it at THIS site: the candidate's
        # ``_db`` already equals the frozen one, which is the effective alias whenever it is
        # not ``None``, and an unrouted candidate is never an ``alias`` defect. A surface that
        # seals WITHOUT a routing record owes ``alias`` its own wording.
        shape_message = (
            f"{method_name} must return an unevaluated, unsliced "
            f"QuerySet of {model_name} rows; got {defect[0]} defect ({defect[1]})."
        )
        messages: dict[str, str] = dict.fromkeys(
            (
                "type",
                "table",
                "evaluated",
                "sliced",
                "projection",
            ),
            shape_message,
        )
        messages["combined"] = f"{method_name} returned a combined queryset; " + (
            _COMBINED_WHAT.format(model=model_name, detail=defect[1])
        )
        messages["windowed"] = f"{method_name} returned a queryset that " + (
            _WINDOWED_WHAT.format(model=model_name, detail=defect[1])
        )
        messages["routing"] = f"{method_name} changed database routing intent; {defect[1]}."
        raise ConfigurationError(_defect_message(messages, defect, method_name))
    # ``_seal_or_defect`` returns a queryset exactly when it returns no defect, and
    # ``_SIDECAR_RESULT_POLICY`` requires model rows.
    return cast("models.QuerySet[models.Model]", sealed)


def require_orderset_class(
    target_type: type[DjangoType],
    orderset_class: type[OrderSet] | None,
) -> type[OrderSet]:
    """Return the field's captured ``OrderSet``, or reject an ordering call without one.

    Reachable only through a direct call that supplies ``order_by`` to a field
    whose target declares no ``Meta.orderset_class``; over the wire the argument
    is simply not published.
    """
    if orderset_class is None:
        raise ConfigurationError(
            f"Field target {introspection.name(target_type)} has no orderset_class configured.",
        )
    return orderset_class


def apply_sidecar_sync(
    set_class: type[FilterSet | OrderSet],
    queryset: models.QuerySet[models.Model],
    input_value: object,
    info: object,
    *,
    model: type[models.Model],
) -> models.QuerySet[models.Model]:
    """Call a sidecar set's ``apply_sync`` and re-seal what it returned.

    The one post-sidecar seal of the list field and the Relay connection field: the routing is
    frozen before the consumer override receives the queryset, and its return is checked under
    ``_SIDECAR_RESULT_POLICY`` before any later step sees it. The seal checks shape, table,
    routing and laziness. It cannot prove that an override kept the visibility predicates of
    the queryset it was handed, so an override must derive its result from that queryset
    (spec-050 Decision 5).
    """
    method_name = f"{introspection.name(set_class)}.apply_sync"
    expected_routing = _snapshot_routing_intent(queryset)
    candidate = set_class.apply_sync(input_value, queryset, info)
    if _disposed_awaitable(candidate):
        raise SyncMisuseError(
            f"{method_name} returned an awaitable in a sync resolver context. "
            f"Make apply_sync synchronous or execute the query asynchronously.",
        )
    return _validate_post_orderset_result(
        expected_routing,
        candidate,
        method_name,
        model=model,
    )


async def apply_sidecar_async(
    set_class: type[FilterSet | OrderSet],
    queryset: models.QuerySet[models.Model],
    input_value: object,
    info: object,
    *,
    model: type[models.Model],
) -> models.QuerySet[models.Model]:
    """Async sibling of :func:`apply_sidecar_sync`, running the same one seal.

    A public method that returned no awaitable, or whose awaitable resolved to another one,
    raises ``ConfigurationError``.
    """
    method_name = f"{introspection.name(set_class)}.apply_async"
    expected_routing = _snapshot_routing_intent(queryset)
    candidate_awaitable = set_class.apply_async(input_value, queryset, info)
    if not inspect.isawaitable(candidate_awaitable):
        raise ConfigurationError(
            f"{method_name} returned a non-awaitable value "
            f"({introspection.kind(candidate_awaitable)}); expected an awaitable coroutine or Future.",
        )
    candidate = await candidate_awaitable
    if _disposed_awaitable(candidate):
        raise ConfigurationError(
            f"{method_name} returned a residual awaitable value "
            f"({introspection.kind(candidate)}); expected a QuerySet.",
        )
    return _validate_post_orderset_result(
        expected_routing,
        candidate,
        method_name,
        model=model,
    )


def _order_term_name(entry: object) -> str | None:
    """Return the name a string, an exact ``F`` or an exact ``OrderBy`` over one orders by."""
    if isinstance(entry, str):
        return entry.removeprefix("-")
    if type(entry) is OrderBy:
        entry = entry.expression
    if type(entry) is not F:
        return None
    # django-stubs does not declare ``F.name``, so it is read and proven a string.
    name: object = getattr(entry, "name", None)
    return name if isinstance(name, str) else None


def orders_by_own_columns(
    queryset: models.QuerySet[_ModelT, _RowT],
    order_by: Iterable[str | Combinable] | None = None,
) -> bool:
    """Return whether every order term names a column of the queryset's own model.

    ``order_by`` of ``None`` reads the collection Django compiles (``selected_order``). A
    column is named by its ``attname`` or ``pk``: a relation's own name is not one, since the
    compiler expands it into the related ``Meta.ordering``. The compiler reads an annotation
    before a field, so a name one holds is not a column either. It reads an ``extra`` select
    first too, but that is raw SQL, which ``optimizer/plans.py::has_random_term`` does not
    inspect. A subclass of ``str``, ``F`` or ``OrderBy`` can resolve into anything, so it is
    not read by its name.
    """
    query = queryset.query
    terms = selected_order(query, queryset.model)[1] if order_by is None else order_by
    fields = queryset.model._meta.concrete_fields
    return all(
        type(term) in (str, F, OrderBy)
        and (name := _order_term_name(term)) not in query.annotations
        and (name == "pk" or any(name == field.attname for field in fields))
        for term in terms
    )


def _is_carried_order_term(entry: object, model: type[models.Model]) -> bool:
    """Return whether a combinator's outer ``order_by`` ``entry`` orders by a ``model`` column.

    Carried: a column name (``"title"``, ``"-title"``, ``"pk"``, a forward relation's ``name``
    or ``attname``), an exact ``F`` over one, and an exact ``OrderBy`` wrapping such an ``F``
    (any nulls placement). The rewritten single-table query has no column for the value of a
    lookup, relation span, transform or other expression, or would multiply rows to reach it.
    """
    name = _order_term_name(entry)
    fields = model._meta.concrete_fields
    return name == "pk" or any(name in (field.name, field.attname) for field in fields)


def _rewrite_order_term(entry: str | Combinable, model: type[models.Model]) -> str | Combinable:
    """Spell a carried outer ``order_by`` ``entry`` so the rewrite orders exactly as the combinator.

    A combinator orders a string term by the selected column itself, while a plain queryset
    expands a forward relation's ``name`` into the related model's ``Meta.ordering``, so a
    string naming a concrete field is spelled by its ``attname`` (``"-shelf"`` becomes
    ``"-shelf_id"``). Every other carried term already resolves to the column on both.
    """
    if not isinstance(entry, str):
        return entry
    sign = "-" if entry.startswith("-") else ""
    name = entry.removeprefix("-")
    for field in model._meta.concrete_fields:
        if field.name == name:
            return f"{sign}{field.attname}"
    return entry


# Django facts the two functions below rest on, read in every release 5.2.16 .. 6.1.1. The
# outer query of a combinator is a clone of branch 0 whose ordering (``extra_order_by``
# included) ``_combinator_query`` clears, and ``extra()`` after a combinator raises, so there
# is no outer ``extra(order_by=)`` ordering to lose. ``values(...)`` after a combinator sets
# only the OUTER projection, which the compiler copies into every branch without a
# ``values()`` of its own. ``reverse()`` flips the outer ``standard_ordering``. An outer
# ``select_for_update()`` never emits ``FOR UPDATE`` (``SQLCompiler.as_sql``), so it is no
# lost property.
# The ``windowed`` check rests on ``SQLCompiler.pre_sql_setup`` splitting the ``where`` by
# ``WhereNode.contains_over_clause`` before ``get_qualify_sql`` nests the other conditions
# inside the window's subquery (5.2.16 .. 5.2.20, 6.0 .. 6.0.10, 6.1 .. 6.1.4).


def _combined_lost_property(
    query: sql.Query,
    model: type[models.Model],
    *,
    outer: bool,
) -> str | None:
    """Name the property a primary-key-set rewrite of ``query`` would lose, or ``None``.

    The rewrite keeps exactly the SET of primary keys the combinator selects, so anything the
    combinator carries beyond that set is a lost property (spec-045 Decision 5 lists them), and
    the caller fails closed on it rather than serving different rows. ``outer`` is ``False``
    for a nested combinator branch, whose own ordering and slice stay inside the subquery the
    rewrite keeps.

    A branch over another model is not checked here: the seal runs ``_foreign_combined_model``
    first, and the optimizer walker's ``OptimizerHint.prefetch`` path trusts its schema
    configuration.
    """
    if query.combinator_all:
        return "union(all=True) keeps duplicate rows, which a primary-key set cannot"
    if outer:
        for entry in query.order_by:
            if not _is_carried_order_term(entry, model):
                return (
                    f"its ordering by {entry!r} is not a {introspection.name(model)} column, so the "
                    "rewritten query cannot carry it (it carries a column name or an F() "
                    "over a column, with .asc() / .desc(); never a lookup, transform or "
                    "other expression)"
                )
        if query.is_sliced:
            return "it is sliced, and a LIMIT/OFFSET cannot ride inside the primary-key subquery"
    if query.values_select:
        combined_values: tuple[object, ...] = query.values_select
        cols = ", ".join(repr(col) for col in combined_values)
        if outer:
            return (
                f"it projects .values({cols}) after the combinator, which computes the "
                "combinator over those columns instead of the primary key"
            )
        return (
            f"a nested combinator projects .values({cols}), which the primary-key "
            "subquery cannot re-project"
        )
    # Django's ``_combinator_query`` builds ``combined_queries`` from each branch's
    # ``QuerySet.query``, so every member is a ``sql.Query``.
    branches: tuple[sql.Query, ...] = query.combined_queries
    for branch in branches:
        if branch.combinator:
            nested = _combined_lost_property(branch, model, outer=False)
            if nested is not None:
                return nested
            continue
        if branch.annotation_select:
            names = ", ".join(repr(name) for name in branch.annotation_select)
            return f"a branch selects annotations ({names}) that would be dropped from the rows"
        if branch.extra_select:
            names = ", ".join(repr(name) for name in branch.extra_select)
            return f"a branch selects extra(select=...) aliases ({names}) that would be dropped"
        if branch.values_select:
            branch_values: tuple[object, ...] = branch.values_select
            cols = ", ".join(repr(col) for col in branch_values)
            return (
                f"a branch projects .values({cols}), which the primary-key subquery "
                "cannot re-project"
            )
        if branch.select_for_update:
            return (
                "a branch carries select_for_update(), which the database refuses inside "
                "a compound query"
            )
    return None


def _pk_membership_query_or_defect(
    query: sql.Query,
    model: type[models.Model],
) -> tuple[sql.Query, None] | tuple[None, tuple[str, str]]:
    """Rewrite a combined ``query`` as ``<model>.filter(pk__in=<combined>.values("pk"))``.

    Returns ``(rewritten, None)``: a fresh single-table ``sql.Query`` with the outer ordering
    and its direction re-applied. A surface can narrow, project and prefetch through it, which
    Django supports on no combinator. Returns ``(None, ("combined", detail))``, where
    ``detail`` is ``"<combinator>: <lost property>"``, for a shape the rewrite would serve
    different rows for (``_combined_lost_property``).
    """
    lost = _combined_lost_property(query, model, outer=True)
    if lost is not None:
        return None, ("combined", f"{query.combinator}: {lost}")
    combined: models.QuerySet[models.Model] = models.QuerySet(model=model, query=query)
    unfiltered: models.QuerySet[models.Model] = models.QuerySet(model=model)
    rewritten = unfiltered.filter(pk__in=combined.order_by().values("pk"))
    if query.order_by:
        rewritten = rewritten.order_by(
            *(_rewrite_order_term(entry, model) for entry in query.order_by),
        )
    # ``reverse()`` after a combinator flips only this flag; carried, the rewrite
    # keeps the reversed order (including a reversed ``Meta.ordering``).
    rewritten.query.standard_ordering = query.standard_ordering
    return rewritten.query, None


def _foreign_combined_model(query: sql.Query, concrete: type[models.Model] | None) -> str | None:
    """Return the name of the first combinator branch's model off ``concrete``'s table, else ``None``.

    The primary-key rewrite would match this model's rows by that unrelated table's primary
    keys. Nested combinators are walked branch by branch.
    """
    # Django's ``_combinator_query`` builds ``combined_queries`` from each branch's
    # ``QuerySet.query``, so every member is a ``sql.Query`` with its model.
    branches: tuple[sql.Query, ...] = query.combined_queries
    for branch in branches:
        branch_model = branch.model
        if branch_model is None or branch_model._meta.concrete_model is not concrete:
            return introspection.name(branch_model)
        if branch.combinator:
            nested = _foreign_combined_model(branch, concrete)
            if nested is not None:
                return nested
    return None


def _with_prefetch_children_served(
    queryset: _QuerySetT,
    alias: str | None,
) -> tuple[_QuerySetT, None] | tuple[None, tuple[str, str]]:
    """Check and serve each ``Prefetch`` child of ``queryset``, at any depth.

    Django hands a child's rows to the lookup's relation without checking the child's model
    (Django ticket #37267), so a child whose concrete model is neither its relation target's
    nor a subclass of it would populate the relation with rows the related type's visibility
    hook never saw. spec-045 Decisions 2 and 5 hold what is refused: that child, one explicitly
    routed off ``alias`` (the outer effective alias, ``None`` for an unrouted parent) and an
    uncombined one that filters by a window function's value are the ``prefetch`` defect. A
    path ``_prefetch_relation_target_or_none`` cannot resolve is left to Django. An unrouted
    child follows its parent at fetch. Each queryset of a ``GenericPrefetch`` is a child too,
    without the model check, and Django reads an unrouted one where the router says.

    A combined child is rewritten the way a combined hook result is, or refused as ``table`` or
    ``combined``: Django filters a child by its relation, which it refuses after a combinator,
    and hoists the child's own lookups into the outer prefetch, whose relation predicate a
    combinator's compiler ignores.

    The pages the optimizer planned below a relation (``WINDOW_ATTR_PREFIX``) are left out,
    since a read that starts from the relation's cached queryset selects its own. ``queryset``
    is returned as it is when no child below it changed.
    """
    rewritten: list[PrefetchLookup] = []
    changed = False
    parent = queryset.model
    for lookup in queryset_prefetch_lookups(queryset):
        if is_str(lookup):
            rewritten.append(lookup)
            continue
        # A ``GenericPrefetch`` holds one queryset per model where a plain
        # ``Prefetch`` holds its single ``queryset`` (``None`` with no custom
        # child, which Django builds from the relation itself).
        generic = read_attr(lookup, "querysets", None)
        if generic is None and lookup.queryset is None:
            rewritten.append(lookup)
            continue
        if (lookup.to_attr or "").startswith(WINDOW_ATTR_PREFIX):
            changed = True
            continue
        path = lookup.prefetch_through
        target = _prefetch_relation_target_or_none(parent, path)
        target_concrete = _concrete_or_none(target)
        children: list[object] = list_of(generic) if generic is not None else [lookup.queryset]
        served_entries: list[models.QuerySet[models.Model, object]] = []
        entry_changed = False
        for entry in (require(child, is_queryset) for child in children):
            child_concrete = _concrete_or_none(entry.model)
            if (
                target_concrete is not None
                and child_concrete is not None
                and not issubclass(child_concrete, target_concrete)
            ):
                return None, (
                    "prefetch",
                    (
                        f"{introspection.name(parent)} prefetch {path!r} queryset is over "
                        f"{introspection.name(entry.model)} rows, but the {path!r} relation targets "
                        f"{introspection.name(target)} rows; a prefetch child over an unrelated table "
                        "would populate the relation with rows the related type's visibility "
                        "hook never saw"
                    ),
                )
            child_db = queryset_db(entry)
            if child_db is not None and child_db != alias:
                return None, (
                    "prefetch",
                    (
                        f"{introspection.name(parent)} prefetch {path!r} queryset is routed to alias "
                        f"{child_db!r}, but this resolution reads alias {alias!r}; one "
                        "resolution never spans two database connections"
                    ),
                )
            if not entry.query.combinator and entry.query.where.contains_over_clause:
                return None, (
                    "prefetch",
                    f"{introspection.name(parent)} prefetch {path!r} queryset "
                    + _WINDOWED_WHAT.format(
                        model=introspection.name(entry.model),
                        detail=_window_filter_detail(entry.query),
                    ).removesuffix("."),
                )
            served = _served_prefetch_child(entry, alias)
            if served[1] is not None:
                return None, served[1]
            served_entries.append(served[0])
            entry_changed = entry_changed or served[0] is not entry
        if not entry_changed:
            rewritten.append(lookup)
            continue
        replaced = copy.copy(lookup)
        if generic is not None:
            instance_state(replaced)["querysets"] = served_entries
        else:
            instance_state(replaced)["queryset"] = served_entries[0]
        rewritten.append(replaced)
        changed = True
    if not changed:
        return queryset, None
    return queryset.prefetch_related(None).prefetch_related(*rewritten), None


def _served_prefetch_child(
    child: _QuerySetT,
    alias: str | None,
) -> tuple[_QuerySetT, None] | tuple[None, tuple[str, str]]:
    """Return ``child`` with its own children checked and combinators served as primary-key sets.

    ``child`` itself is returned when nothing in it changed.
    """
    nested = _with_prefetch_children_served(child, alias)
    if nested[1] is not None:
        return None, nested[1]
    served = nested[0]
    if not served.query.combinator:
        return served, None
    foreign = _foreign_combined_model(served.query, served.model._meta.concrete_model)
    if foreign is not None:
        return None, ("table", foreign)
    served_query = _pk_membership_query_or_defect(served.query, served.model)
    if served_query[1] is not None:
        return None, served_query[1]
    served = served.all()
    served.query = served_query[0]
    return served, None


def _seal_or_defect(
    candidate: object,
    model: type[models.Model],
    required_alias: str | None,
    policy: _SealPolicy[object] = _DEFAULT_SEAL_POLICY,
    *,
    expected_routing: _RoutingIntent | None = None,
) -> tuple[models.QuerySet[models.Model, object], None] | tuple[None, tuple[str, str]]:
    """Return a fresh clone of ``candidate`` for a surface to compose onto, or its defect.

    The single sealing primitive every boundary site runs (spec-045 Decisions 2 to 6). Returns
    ``(sealed_queryset, None)``, or ``(None, (code, detail))`` on the first defect. The sealed
    queryset is ``candidate.all()``, pinned with ``.using(required_alias)`` when the candidate
    is unrouted and an alias is required. Django's clone keeps the candidate's class, query,
    routing, prefetches and fetch mode and bakes a related manager's pending filter in; it has
    no fetched rows and none of a related manager's parent instances
    (``clone_without_known_related_objects``).

    A code added here owes an arm at every message-building site that can reach it, unless
    ``_defect_message`` words it for them all. ``distinct_on`` is not checked here: it compares
    a hook's result with its source (``_normalized_visibility_result``). The checks run in this
    order:

    - ``type``: not a ``QuerySet`` at all.
    - ``table``: the queryset's model is not the registered type's concrete table (a proxy of
      it is). A combinator branch over another model answers this code too, at the ``combined``
      step.
    - ``routing``: ``expected_routing`` is given (a sidecar result) and the candidate's ``_db``
      or router hints differ from it.
    - ``evaluated``: ``policy.require_unevaluated``, and the result cache is populated.
    - ``sliced``: ``policy.reject_sliced``, and a ``LIMIT`` / ``OFFSET`` was taken. Django
      refuses to refilter or reorder such a query with a raw ``TypeError``. The connection
      guard rejects a sliced resolver source one step earlier with a wire-facing
      ``GraphQLError``.
    - ``projection``: ``policy.require_model_rows``, and the row iterable is not a
      ``ModelIterable``.
    - ``combined``: a combinator ``_pk_membership_query_or_defect`` cannot rewrite to its
      primary-key set without changing its rows. Every other combinator is SERVED as that set.
    - ``windowed``: an uncombined query that filters by a window function's value. Django
      evaluates it over the rows the other filters keep, so a surface's own filter would
      recompute the window. It is refused, not served as a primary-key set, because that set
      depends on the source rows, which differ by surface. A combinator's outer ``where`` is an
      unread copy of its first branch's, so it is not checked.
    - ``alias``: explicitly routed off ``required_alias``. An UNROUTED candidate never is. With
      no required alias, an explicit route is a defect only under
      ``policy.require_shared_alias``.
    - ``prefetch``: a ``Prefetch`` child ``_with_prefetch_children_served`` refuses. A combined
      child it cannot serve answers ``table`` or ``combined``.
    """
    if not is_queryset(candidate):
        return None, ("type", introspection.kind(candidate))
    concrete = model._meta.concrete_model
    if candidate.model._meta.concrete_model is not concrete:
        return None, ("table", introspection.name(candidate.model))
    db = queryset_db(candidate)
    if expected_routing is not None:
        hints = queryset_hints(candidate)
        if db != expected_routing.db or not _routing_hints_equal(hints, expected_routing.hints):
            return None, (
                "routing",
                (
                    f"expected db={expected_routing.db!r}, "
                    f"hints={expected_routing.hints!r}, got "
                    f"db={db!r}, hints={hints!r}"
                ),
            )
    # Read before the clone: ``all()`` starts the clone with no fetched rows.
    if policy.require_unevaluated and candidate._result_cache is not None:
        return None, ("evaluated", "the result cache is populated")
    # A related manager's parent instance would be cached on every row before any
    # ``Prefetch`` the hook added runs, and Django skips a ``Prefetch`` on a relation it
    # finds cached, so the clone starts with none: the rows load as an unplanned read does.
    queryset = clone_without_known_related_objects(candidate)
    query = queryset.query
    if policy.reject_sliced and query.is_sliced:
        return None, ("sliced", f"rows {query.low_mark}:{query.high_mark}")
    if policy.require_model_rows and not _yields_model_rows(queryset):
        return None, ("projection", introspection.name(queryset._iterable_class))
    if query.combinator:
        foreign = _foreign_combined_model(query, concrete)
        if foreign is not None:
            return None, ("table", foreign)
        rewritten = _pk_membership_query_or_defect(query, queryset.model)
        if rewritten[1] is not None:
            return None, rewritten[1]
        queryset.query = rewritten[0]
    elif query.where.contains_over_clause:
        return None, ("windowed", _window_filter_detail(query))
    if db not in (None, required_alias) and (
        policy.require_shared_alias or required_alias is not None
    ):
        return None, ("alias", str(db))
    with_children = _with_prefetch_children_served(
        queryset,
        db if db is not None else required_alias,
    )
    if with_children[1] is not None:
        return None, with_children[1]
    queryset = with_children[0]
    if required_alias is not None and db is None:
        queryset = queryset.using(required_alias)
    return queryset, None


class _HeldJoin(Join):
    """A to-many join no later path shares.

    ``Query.join`` reuses a join it holds when it equals the one asked for, and a join's
    equality (``Join.identity``) reads its class.
    """


class _RelationJoin(_HeldJoin):
    """The join a parent's rows are read by, held while their type's hook runs."""


def _reclass_joins(query: sql.Query, aliases: Iterable[str], join_class: type[Join]) -> None:
    """Make the to-many joins ``query``, the caller's own clone, holds in ``aliases`` ``join_class``."""
    for alias in aliases:
        join = query.alias_map[alias]
        if (
            isinstance(join, Join)
            and isinstance(join.join_field, ForeignObjectRel)
            and not join.join_field.one_to_one
        ):
            join = copy.copy(join)
            join.__class__ = join_class
            query.alias_map[alias] = join


def _hold_hook_joins(
    rows: models.QuerySet[models.Model, object],
    source: sql.Query,
    link_table: str | None,
) -> None:
    """Keep the to-many joins of a hook's rows apart from the one its relation is read by.

    ``rows``, the caller's own clone, is the hook's result, and ``source`` the query the hook
    was given, which per parent holds the relation's ``_RelationJoin``
    (``related_manager_rows``). ``link_table`` names the many-to-many link a ``Prefetch`` will
    read ``rows`` through instead. Django narrows them to the parents through any equal join
    they hold (``_filter_prefetch_queryset``) and reads each row's parent under the table's
    bare name, which the hook's join may hold for another path. So the hook's joins on either
    link, and on a ``Prefetch``'s the default manager's and an earlier run's, take unused
    aliases and are shared with nothing, while a consumer's own ``Prefetch`` queryset keeps its
    joins (spec-045 Decision 1, which holds the rows a shared join would drop). An order
    reading through the hook's joins is bound to them first, since Django resolves it only when
    it compiles; any other reads through the relation's join, on both reads.
    """
    query = rows.query
    held = [alias for alias, join in source.alias_map.items() if isinstance(join, _RelationJoin)]
    _reclass_joins(query, query.alias_map.keys() & held, Join)
    links = {link_table, *(source.alias_map[alias].table_name for alias in held)}
    kept: Collection[str] = held or source.alias_map
    linked = source.table_map.get(link_table or "")  # An earlier run leaves an empty list.
    if linked == [] or (linked and link_table in base_queryset(rows.model).query.table_map):
        kept = ()
    moved = [
        alias
        for alias, join in query.alias_map.items()
        if isinstance(join, Join) and alias not in kept
    ]
    if links.isdisjoint(query.alias_map[alias].table_name for alias in moved):
        return
    fresh = (name for n in count() if (name := f"dst_hook_{n}") not in query.alias_map)
    names: dict[str | None, str] = dict(zip(moved, fresh, strict=False))
    # A clone shares its lists of aliases with the query it was cloned from.
    query.table_map = {table: [*aliases] for table, aliases in query.table_map.items()}
    query.change_aliases(names)
    if rows.ordered and not query.extra_order_by and not orders_by_own_columns(rows):
        query.order_by = tuple(
            _bound_order_term(term, query, names.values())
            for term in expand_relation_order(selected_order(query, rows.model)[1], query)
        )
    # Last, the joins the order added among them: a table whose list is empty gives the next
    # join on it, the relation's own, the bare name, and a relabel still finds the list.
    if link_table in query.table_map.keys() - query.alias_map:
        query.table_map[link_table] = []
    _reclass_joins(query, query.alias_map.keys() - kept, _HeldJoin)


def _bound_order_term(
    term: str | Combinable,
    query: sql.Query,
    held: Collection[str],
) -> str | Combinable:
    """Resolve order ``term`` on ``query`` if it reads through a join in ``held``, else leave it.

    Left as written, it is resolved after the relation's own join and reads through that one,
    as an order Django compiles for a related manager's rows does.
    """
    ordering = term
    if isinstance(term, str) and (name := term.removeprefix("-")) not in ("?", *query.extra):
        ordering = OrderBy(F(name), descending=term.startswith("-"))
    if not isinstance(ordering, (F, BaseExpression)):
        # ``"?"`` or an ``extra`` name: neither reads through a join.
        return term
    probe = query.clone()
    _ = ordering.resolve_expression(probe)
    if all(probe.alias_refcount[alias] == query.alias_refcount[alias] for alias in held):
        return term
    return ordering.resolve_expression(query)


def related_manager_rows(
    instance: object,
    accessor_name: str,
    read_as: type | None = None,
    *,
    hooked: bool = False,
) -> models.QuerySet[models.Model]:
    """Return the queryset of the many-side rows ``instance`` holds under ``accessor_name``.

    The one many-side read the generated list field and its ``<field>Connection`` sibling
    share. Building it can query: a deferred ``to_field`` key reloads (a many-to-many manager
    reads it on construction, a reverse foreign key in ``all()``) and a ``GenericRelation``
    manager looks up its content type, so an asynchronous caller runs it in a ``sync_to_async``
    hop.

    Over a prefetch cache the optimizer loaded, the rows start again from the source its
    ``Prefetch`` was built from, sealed as it was for the hook, never from the rows a type's
    hook left (spec-045 Decision 4) and free of the columns and lookups planned for the list,
    which a connection would take as the consumer's own. The cache entry itself stays, for the
    fields published as that type. Where no hook narrowed it, its fetched rows are the answer's
    too. Rows not loaded yet start from a clone, so no ``filter()`` the default manager ends in
    shares the parent's join.

    Rows loaded as ``read_as``, the type the list field publishes, are returned as cached, as
    are rows no hook narrowed: its hook admits them again, and their queryset carries what the
    plan nested below them. ``hooked`` rows are a clone whose join to ``instance``, and no
    other, is kept from a hook: the one their last test reads, where ``_apply_rel_filters``
    puts the parent's key.
    """
    manager = require(read_attr(instance, accessor_name), is_manager)
    rows = manager.all()
    restore_named_db(rows)
    source = scoped_source(rows, hooked=read_as is not None)
    served = None
    if source is None and rows._result_cache is None:
        served = base_queryset(rows.model).all()
    elif source is not None and (read_as is None or not is_scoped_for(rows, read_as)):
        served = _seal_or_defect(source, source.model, None, _LIST_RELATION_CHILD_POLICY)[0]
    if served is not None:
        fetched = rows._result_cache if scoped_source(rows) is None else None
        # The database a mutation's payload pinned the list's ``Prefetch`` to. The manager names
        # it, since a ``GenericRelation``'s asks the router over what ``served`` names.
        manager = manager.db_manager(queryset_db(rows))
        filtered: object = call_method(manager, "_apply_rel_filters", served)
        rows = require(filtered, _yields_model_rows)
        rows._result_cache = fetched
    if hooked:
        rows = rows.all()
        key = read_attr([None, *rows.query.where.leaves()][-1], "lhs", None)
        if isinstance(key, Col):
            _reclass_joins(rows.query, (key.alias,), _RelationJoin)
    # Django writes the parent it reads for into the hints every clone of a ``Prefetch`` queryset
    # shares, so another page's run of that ``Prefetch`` would change these rows' routing.
    set_queryset_hints(rows, {**queryset_hints(rows), "instance": instance})
    return rows


# The clause every site renders for the ``combined`` defect (``{model}`` is the model whose
# primary keys the rewrite selects, ``{detail}`` the seal's ``"<combinator>: <lost property>"``).
_COMBINED_WHAT = (
    "the visibility boundary serves a combined queryset as the set of {model} primary keys "
    "it selects (every surface narrows, projects or prefetches through that set with "
    ".filter(pk__in=...)), and this one cannot be reduced to that set without changing its "
    "rows: {detail}. Return an uncombined QuerySet (compose the branches with Q objects or "
    "pk__in subqueries) or drop that property from the branches."
)
# The clause every site renders for the ``windowed`` defect.
_WINDOWED_WHAT = (
    "filters by a window function's value ({detail}), which Django evaluates over the rows "
    "the query's other filters keep, so each filter the surface adds (a Relay id, a filter "
    "argument, a cursor, a relation) would recompute the window and serve other rows. "
    "Rank {model}.objects in a subquery instead: return queryset.filter(pk__in=<{model}"
    '.objects ranked>.values("pk")), whose ranks no row a surface hands the hook can change.'
)
# The clause every site renders for the ``distinct_on`` defect.
_DISTINCT_ON_WHAT = (
    "keeps one row per value of distinct({detail}), a DISTINCT ON the database applies after "
    "the query's other filters, so each filter the surface adds (a Relay id, a filter "
    "argument, a cursor, a relation) would change which rows it keeps and serve rows the "
    "hook hides. Pick the rows from {model}.objects in a subquery instead: return "
    "queryset.filter(pk__in={model}.objects.order_by(...).distinct({detail})"
    '.values("pk")). An annotation named in distinct(...) does not survive .values("pk"); '
    "keep the first row of a Window ranking in that subquery instead."
)


#: What every surface says of these defects after its own ``got`` or ``returned``: the word
#: before its noun for the queryset, and the clause behind it.
_SHARED_CLAUSES: Mapping[str, tuple[str, str]] = {
    "combined": ("combined ", f"; {_COMBINED_WHAT}"),
    "windowed": ("", f" that {_WINDOWED_WHAT}"),
    "distinct_on": ("", f" that {_DISTINCT_ON_WHAT}"),
}


def _window_filter_detail(query: sql.Query) -> str:
    """Name the window annotations ``query`` carries (compared or not), for ``windowed``."""
    names = [repr(name) for name, value in query.annotations.items() if value.contains_over_clause]
    return (
        f"its window annotations: {', '.join(names)}" if names else "an inline Window expression"
    )


def _coerced_manager_queryset(
    manager: BaseManager[models.Model],
) -> models.QuerySet[models.Model]:
    """Coerce a ``Manager`` to its ``QuerySet``, or fail closed when ``all()`` is not one.

    A list or generator a custom Manager's ``all()`` returns by mistake would otherwise be
    taken for the deliberate plain-iterable bypass and skip the visibility hook. Whatever
    ``all()`` raises propagates, and since it can query, the asynchronous executor runs this in
    a worker (``manager_queryset_async``).
    """
    queryset = manager.all()
    if not is_queryset(queryset):
        raise ConfigurationError(
            f"A {introspection.kind(manager)}.all() coercion must produce a QuerySet, but "
            f"returned {introspection.kind(queryset)}; a Manager that degrades into a list "
            f"or other non-queryset cannot enter the visibility boundary and must not "
            f"be treated as the deliberate plain-iterable bypass.",
        )
    return queryset


def _defect_message(
    messages: Mapping[str, str],
    defect: tuple[str, str],
    subject: str,
    shared: tuple[str, str, type[models.Model]] | None = None,
) -> str:
    """Return ``subject``'s wording for a ``(code, detail)`` seal defect.

    ``messages`` holds the site's own prose for the codes it can reach. ``shared`` (its verb
    phrase, its noun for the queryset and the model) composes the ``_SHARED_CLAUSES``, and
    ``prefetch`` is rendered here for every site. A code with no wording says exactly that: a
    ladder ending in an unconditional branch for its last code would MISLABEL a code added to
    the seal later.
    """
    code, detail = defect
    if code == "prefetch":
        return f"{subject} was refused: its {detail}."
    message = messages.get(code)
    if message is None and shared is not None and code in _SHARED_CLAUSES:
        (said, noun, model), (kind, clause) = shared, _SHARED_CLAUSES[code]
        clause = clause.format(model=introspection.name(model), detail=detail)
        return f"{said} a {kind}{noun}{clause}"
    if message is None:
        return (
            f"{subject} was rejected by the visibility boundary with the {code!r} defect "
            f"({detail}), which this surface declares no wording for. This is a framework "
            f"defect: a seal defect code was added without an arm at this site."
        )
    return message


def _visibility_result_error(
    type_cls: type[DjangoType],
    model: type[models.Model],
    required_alias: str | None,
    defect: tuple[str, str],
    render_error: Callable[[str, str], str] | None,
) -> ConfigurationError:
    """Build the fail-closed error for a defective ``get_queryset`` result.

    ``render_error``, a ``(code, detail) -> str`` callable, replaces the default wording
    wholesale; the cascade passes one that names the edge (spec-045 Decision 6).
    """
    code, detail = defect
    if render_error is not None:
        return ConfigurationError(render_error(code, detail))
    name = introspection.name(type_cls)
    model_name = introspection.name(model)
    return ConfigurationError(
        _defect_message(
            {
                "type": (
                    f"{name}.get_queryset must return a QuerySet or Manager of "
                    f"{model_name} rows; got {detail}. A list / generator / iterable has no "
                    f"lazy query for the surface to compose into, and None discards the "
                    f"visibility contract entirely."
                ),
                "table": (
                    f"{name}.get_queryset returned a {detail} queryset; the "
                    f"visibility contract composes over {model_name}'s concrete table "
                    f"(proxy siblings are compatible, MTI children and unrelated models "
                    f"are not)."
                ),
                "sliced": (
                    f"{name}.get_queryset returned a sliced queryset ({detail}); "
                    f"the surface composes further filters and ordering onto the hook result, "
                    f"and Django forbids refiltering or reordering a sliced query, so the next "
                    f"transform would raise a raw TypeError outside the visibility contract. "
                    f"Return the unsliced queryset and let the surface paginate."
                ),
                "projection": (
                    f"{name}.get_queryset returned a {detail} projection; the "
                    f"visibility contract composes over {model_name} model rows, not a "
                    f".values() / .values_list() (or custom-iterable) projection whose rows "
                    f"are not {model_name} instances. Return a queryset of model rows."
                ),
                "alias": (
                    f"{name}.get_queryset returned a queryset routed to alias "
                    f"{detail!r}, but this resolution is pinned to alias {required_alias!r}; "
                    f"a visibility hook cannot re-route a pinned resolution. Remove the "
                    f".using(...) call."
                ),
            },
            defect,
            f"{name}.get_queryset",
            (f"{name}.get_queryset returned", "queryset", model),
        ),
    )


@overload
def _prepared_visibility_source(
    type_cls: type[DjangoType],
    queryset: _QuerySetT,
    *,
    model: type[models.Model] | None = ...,
    render_error: Callable[[str, str], str] | None = ...,
    policy: _SealPolicy[object] = ...,
) -> tuple[_QuerySetT, str | None]: ...
@overload
def _prepared_visibility_source(
    type_cls: type[DjangoType],
    queryset: object,
    *,
    model: type[models.Model] | None = ...,
    render_error: Callable[[str, str], str] | None = ...,
    policy: _SealPolicy[object] = ...,
) -> tuple[models.QuerySet[models.Model, object], str | None]: ...
def _prepared_visibility_source(
    type_cls: type[DjangoType],
    queryset: object,
    *,
    model: type[models.Model] | None = None,
    render_error: Callable[[str, str], str] | None = None,
    policy: _SealPolicy[object] = _DEFAULT_SEAL_POLICY,
) -> tuple[models.QuerySet[models.Model, object], str | None]:
    """Validate and SEAL the source queryset before the visibility hook runs.

    Returns ``(sealed_queryset, required_alias)`` and executes zero SQL. The hook receives a
    fresh clone of the source's own class, never the caller's object (spec-045 Decision 1).

    An already-evaluated source seals to a fresh, unevaluated queryset, so cached rows never
    reach the hook. The required alias is, in priority order:

    1. An active write pipeline's alias: ``pin_write_queryset`` pins the sealed source to it
       and fail-closes an explicitly divergent one.
    2. The source's own explicit ``_db``, kept through the hook.
    3. ``None``: an unpinned read hook may choose ``.using(alias)`` itself.

    ``render_error`` is ``_visibility_result_error``'s seam.
    ``permissions.py::apply_cascade_permissions``, whose source is a consumer hook's own
    argument, passes one so a source defect is attributed to the call the consumer made.
    ``model`` is the model the caller captured; omitted, it is read from ``type_cls``.

    A source typed as a ``QuerySet`` class seals to that class (the first overload): the seal
    returns the source's own clone, and its combinator rewrite yields model rows only from a
    model-row combinator, so neither the class, the model nor the row type changes.
    """
    model = model_for(type_cls) if model is None else model
    candidate = _seal_or_defect(queryset, model, None, policy)
    if candidate[1] is not None:
        defect = candidate[1]
        code, detail = defect
        if render_error is not None:
            raise ConfigurationError(render_error(code, detail))
        name = introspection.name(type_cls)
        model_name = introspection.name(model)
        raise ConfigurationError(
            _defect_message(
                {
                    "type": (
                        f"apply_type_visibility requires a QuerySet of {model_name} rows "
                        f"for {name}; got {detail}. Coerce a Manager with .all(); "
                        f"a list has no lazy query for the hook to narrow."
                    ),
                    "table": (
                        f"apply_type_visibility for {name} requires a QuerySet over "
                        f"{model_name}'s concrete table; got a {detail} queryset (proxy "
                        f"siblings are compatible, MTI children and unrelated models are not)."
                    ),
                    "sliced": (
                        f"apply_type_visibility for {name} got a sliced source "
                        f"queryset ({detail}); the visibility hook and the surface compose "
                        f"further filters and ordering onto the source, and Django forbids "
                        f"refiltering or reordering a sliced query. Pass the unsliced queryset "
                        f"and let the surface paginate."
                    ),
                    "projection": (
                        f"apply_type_visibility for {name} got a {detail} projection "
                        f"source; the visibility contract composes over {model_name} model "
                        f"rows, not a .values() / .values_list() (or custom-iterable) "
                        f"projection."
                    ),
                    "alias": (
                        f"apply_type_visibility for {name} got a source queryset routed to "
                        f"alias {detail!r}, but a prefetch child shares its parent's database "
                        f"connection and this one's parent is unrouted. Remove the "
                        f".using(...) call."
                    ),
                },
                defect,
                f"The apply_type_visibility source for {name}",
                (f"apply_type_visibility for {name} got", "source queryset", model),
            ),
        )
    sealed = candidate[0]
    # Rows a plan loaded hold the joins of the hook that ran for it; this run shares them.
    spent = [a for a, join in sealed.query.alias_map.items() if type(join) is _HeldJoin]
    _reclass_joins(sealed.query, spent, Join)
    pipeline = current_write_pipeline()
    if pipeline is not None:
        sealed = pin_write_queryset(
            sealed,
            pipeline.alias,
            owner=f"The {introspection.name(type_cls)} visibility source",
        )
        required_alias = pipeline.alias
    else:
        required_alias = queryset_db(sealed)
    return sealed, required_alias


def _normalized_visibility_result(
    type_cls: type[DjangoType],
    result: object,
    required_alias: str | None,
    render_error: Callable[[str, str], str] | None = None,
    *,
    model: type[models.Model] | None = None,
    policy: _SealPolicy[object] = _DEFAULT_SEAL_POLICY,
    source: sql.Query,
) -> models.QuerySet[models.Model, object]:
    """Normalize a ``get_queryset`` hook result into a composable, correctly-routed queryset.

    A ``Manager`` is coerced (the async runner has done it in a worker), and the value is
    SEALED through ``_seal_or_defect``, so a shape ``policy`` refuses fails closed and the
    surface never composes onto or windows the hook's own object. Only a manager's own code can
    query here. An unrouted result is pinned onto ``required_alias`` and an explicitly
    divergent one is the ``alias`` defect; with no required alias the hook's own ``_db`` is
    preserved.

    ``source`` is the query the hook was given, copied before it ran: the result does not share
    the join its relation is read by (``_hold_hook_joins``). Non-empty ``distinct_fields`` that
    differ from the source's are the ``distinct_on`` defect: ``DISTINCT ON`` picks its rows
    after every ``WHERE``, so a filter the surface adds would pick rows the hook hides. It is
    refused, not served as a primary-key set, for the reason ``windowed`` is (spec-045
    Decision 5).

    A custom hook's result is marked as ``type_cls``'s (``_queryset_private.py::mark_scoped``),
    so a generated resolver can tell rows this hook scoped from rows anything else loaded.

    ``model`` must be the value ``_prepared_visibility_source`` took for this call, so the two
    seals of one resolution validate against one model.
    """
    model = model_for(type_cls) if model is None else model
    result = normalize_query_source(result)[0]
    sealed = _seal_or_defect(result, model, required_alias, policy)
    if sealed[1] is not None:
        raise _visibility_result_error(type_cls, model, required_alias, sealed[1], render_error)
    _hold_hook_joins(sealed[0], source, policy.link_table)
    distinct = sealed[0].query.distinct_fields
    if distinct and distinct != source.distinct_fields:
        defect = ("distinct_on", ", ".join(map(repr, distinct)))
        raise _visibility_result_error(type_cls, model, required_alias, defect, render_error)
    if introspection.mro_attr(type_cls, "_is_default_get_queryset", default=False) is not True:
        mark_scoped(sealed[0], type_cls)
    return sealed[0]


@overload
def apply_type_visibility_sync(
    type_cls: type[DjangoType],
    queryset: models.QuerySet[models.Model, object],
    info: object,
    async_recourse: str,
    *,
    model: type[models.Model] | None = ...,
    render_error: Callable[[str, str], str] | None = ...,
) -> models.QuerySet[models.Model]: ...
@overload
def apply_type_visibility_sync(
    type_cls: type[DjangoType],
    queryset: models.QuerySet[models.Model, object],
    info: object,
    async_recourse: str,
    *,
    model: type[models.Model] | None = ...,
    render_error: Callable[[str, str], str] | None = ...,
    policy: _SealPolicy[_RowT],
) -> models.QuerySet[models.Model, _RowT]: ...
def apply_type_visibility_sync(
    type_cls: type[DjangoType],
    queryset: models.QuerySet[models.Model, object],
    info: object,
    async_recourse: str,
    *,
    model: type[models.Model] | None = None,
    render_error: Callable[[str, str], str] | None = None,
    policy: _SealPolicy[object] = _DEFAULT_SEAL_POLICY,
) -> models.QuerySet[models.Model, object]:
    """Run ``type_cls.get_queryset`` in a sync context; reject async hooks loudly.

    The source is sealed before the hook runs and the result after it (spec-045 Decision 1),
    both under ``policy``, so the two seals of one call cannot diverge. An awaitable result is
    disposed and raises ``SyncMisuseError``; every other defect is a plain
    ``ConfigurationError``.

    ``async_recourse`` is the surface's own advice, appended to that error. The cascade's async
    twin wraps this same sync walk, so its recourse must not send the consumer to an async
    resolver. ``render_error`` words a defective result (``_visibility_result_error``), not a
    defective source. ``model`` is the model the caller captured; omitted, it is read from
    ``type_cls``.
    """
    queryset, required_alias = _prepared_visibility_source(
        type_cls,
        queryset,
        model=model,
        policy=policy,
    )
    source = queryset.query.clone()
    result = type_cls.get_queryset(queryset, info)
    result = reject_async_in_sync_context(
        result,
        owner=introspection.name(type_cls),
        method="get_queryset",
        context="resolver",
        recourse=async_recourse,
    )
    # No identity fast path (spec-045 Decision 3): a hook can evaluate or re-route the sealed
    # source and return the SAME object, so the result is ALWAYS re-sealed.
    return _normalized_visibility_result(
        type_cls,
        result,
        required_alias,
        render_error,
        model=model,
        policy=policy,
        source=source,
    )


def related_visibility_queryset(
    related_model: type[models.Model],
    info: object,
    async_recourse: str,
) -> models.QuerySet[models.Model] | None:
    """Return the related model's visibility-scoped queryset, or ``None`` when it has no primary.

    ``None`` means the related model has no registered primary ``DjangoType`` and so no
    visibility contract; each caller decides what that means for it. An ``async def
    get_queryset`` met here raises ``SyncMisuseError``.
    """
    related_type = registry.get(related_model)
    if related_type is None:
        return None
    return apply_type_visibility_sync(
        related_type,
        initial_queryset(related_type),
        info,
        async_recourse,
    )


def related_visibility_queryset_or_default(
    related_model: type[models.Model],
    info: object,
    async_recourse: str,
) -> models.QuerySet[models.Model]:
    """Return the visibility-scoped queryset, falling back to the default manager.

    A related model with no registered primary ``DjangoType`` has no visibility contract and
    gets its plain ``_default_manager.all()``, which answers existence only.
    """
    queryset = related_visibility_queryset(related_model, info, async_recourse)
    if queryset is None:
        return base_queryset(related_model)
    return queryset


def relation_target_type(
    related_model: type[models.Model],
    *,
    root: type[DjangoType] | None = None,
) -> type[DjangoType] | None:
    """Return the ``DjangoType`` a relation path reaching ``related_model`` rows answers for.

    The resolution for a relation hop no ``RelatedFilter`` / ``RelatedOrder`` declares, the
    intermediate models of a declaration whose ``field_name`` spans several relations included.
    ``root`` is the exact type the walking set is bound to: a path re-entering its table
    answers with ``root`` itself, never the model's primary type, so a set bound to a secondary
    type reads the secondary's hook.

    Re-entry is by table (one ``_meta.concrete_model``): a proxy shares its concrete model's, a
    multi-table-inheritance parent and child do not. Any other model answers with
    ``registry.get``'s type; ``None`` when it has none.
    """
    if (
        root is not None
        and model_for(root)._meta.concrete_model is related_model._meta.concrete_model
    ):
        return root
    return registry.get(related_model)


def relation_path_visibility_types(
    model: type[models.Model],
    relation_path: str,
    *,
    root: type[DjangoType] | None = None,
) -> tuple[type[DjangoType] | None, ...]:
    """Return the type whose ``get_queryset`` scopes each model ``relation_path`` reaches.

    One entry per relation hop ``utils/relations.py::leading_relation_hops`` reads from
    ``model``, in path order: ``relation_target_type``'s type when it declares a
    ``get_queryset`` of its own. ``None`` for a model with no registered type and for a type
    keeping the identity default hook: such a hop reads the raw relation, as Django's join
    does.
    """
    hops = leading_relation_hops(model, relation_path)
    targets = (relation_target_type(hop.target_model, root=root) for hop in hops)
    return tuple(
        target if target is not None and target.has_custom_get_queryset() else None
        for target in targets
    )


def pks_present(
    queryset: models.QuerySet[models.Model],
    query_pks: Iterable[object],
    key_attname: str | None = None,
) -> dict[object, object]:
    """Map the ``identity_key`` of each pk among ``query_pks`` present in ``queryset`` to its key.

    The caller keys the requested pks by ``identity_key`` too, so one matches the row whose pk
    holds the same column value however it is spelled (``"3"`` and ``3``). Each value is the
    key a relation stores for that row: the pk itself when ``key_attname`` is ``None``, else
    that column (a ``to_field``), read over ``linkable_rows`` only.

    Inside an active write pipeline the query is pinned to the operation's write alias (a
    hook-re-routed queryset fails closed) and, when the operation locks, doubles as the
    relation-target row lock (``pipeline_scoped_queryset``). The locked rows are then confirmed
    by a fresh visibility read (``pipeline_rows_visible_after_lock``): a row a concurrent
    commit hid while this read waited on its lock is absent.
    """
    scoped = _present_rows(queryset, query_pks, key_attname)
    rows: list[tuple[object, object]] = list(scoped.values_list("pk", key_attname or "pk"))
    return _by_identity_after_lock(queryset, rows)


def objects_present(
    queryset: models.QuerySet[models.Model],
    query_pks: Iterable[object],
    key_attname: str | None = None,
) -> dict[object, models.Model]:
    """``pks_present`` answering each present row itself, for a caller that projects the object."""
    rows = [(pk_of(row), row) for row in _present_rows(queryset, query_pks, key_attname)]
    return _by_identity_after_lock(queryset, rows)


def _present_rows(
    queryset: models.QuerySet[models.Model],
    query_pks: Iterable[object],
    key_attname: str | None,
) -> models.QuerySet[models.Model]:
    """Scope ``queryset`` to the linkable rows among ``query_pks``, pinned and locked for a write."""
    scoped = pipeline_scoped_queryset(queryset, queryset.model)
    return linkable_rows(scoped, key_attname).filter(pk__in=list(query_pks))


def _by_identity_after_lock(
    queryset: models.QuerySet[models.Model],
    rows: list[tuple[object, _T]],
) -> dict[object, _T]:
    """Key each ``(pk, value)`` still visible after its lock by the pk's ``identity_key``."""
    model = queryset.model
    still_visible = pipeline_rows_visible_after_lock(queryset, model, [pk for pk, _ in rows])
    return {
        identity_key(model._meta.pk, pk): value
        for pk, value in rows
        if still_visible is None or pk in still_visible
    }


def linkable_rows(
    queryset: models.QuerySet[_ModelT, _RowT],
    key_attname: str | None,
) -> models.QuerySet[_ModelT, _RowT]:
    """Narrow ``queryset`` to the rows a relation storing ``key_attname`` can link.

    A relation keyed by a column other than the related pk (a ``to_field``; the
    ``key_attname`` of ``utils/relations.py::non_pk_relation_key_attname``) stores that
    column's value. A row whose key is ``NULL`` names no row through it: storing the
    key would clear the relation rather than link the row. So the row is left out,
    the same absence as a hidden or missing row. ``None`` (a relation keyed by the
    pk) keeps every row.
    """
    if key_attname is None:
        return queryset
    return queryset.filter(**{f"{key_attname}__isnull": False})


def visible_related_object(
    related_model: type[models.Model],
    pk: object,
    info: object,
    async_recourse: str,
    key_attname: str | None = None,
) -> models.Model | None:
    """Resolve the VISIBLE related object by pk through the related primary's ``get_queryset``.

    The SAME visibility hook every read surface applies, so a writer cannot attach a row they
    could not *see*. Hidden, missing and unlinkable (``linkable_rows``) rows are all ``None``,
    and so is a row ``pk`` matches only through the primary key column's collation
    (``names_row``); the caller maps ``None`` to one indistinguishable error. A model with no
    primary resolves via the default manager (no visibility contract to apply). An ``async def
    get_queryset`` met here raises ``SyncMisuseError`` with ``async_recourse``.

    ``pk`` is a raw pk AFTER the flavor's decoder has chosen that branch. ``key_attname`` names
    the column a relation keyed by another column stores. Inside an active write pipeline the
    read is pinned, locked and re-read as ``pks_present``'s is.
    """
    queryset = related_visibility_queryset_or_default(related_model, info, async_recourse)
    obj = (
        linkable_rows(pipeline_scoped_queryset(queryset, related_model), key_attname)
        .filter(pk=pk)
        .first()
    )
    if obj is None or not names_row(obj, pk):
        return None
    still_visible = pipeline_rows_visible_after_lock(queryset, related_model, [pk_of(obj)])
    return None if still_visible is not None and pk_of(obj) not in still_visible else obj


def names_visible_row(
    related_model: type[models.Model],
    lookup: dict[str, object],
    info: object,
    async_recourse: str,
) -> bool:
    """Report whether ``lookup`` matches a row of ``related_model`` the request may see.

    The visibility read of a link written through its carrier columns (a forward
    ``ForeignObject`` that is not a ``ForeignKey``): ``lookup`` maps each target column to the
    value its carrier holds. The scoping, alias pin, row lock and post-lock re-read are
    ``visible_related_object``'s, so a hidden row and a missing row answer alike.
    """
    queryset = related_visibility_queryset_or_default(related_model, info, async_recourse)
    pks: list[object] = list(
        pipeline_scoped_queryset(queryset, related_model)
        .filter(**lookup)
        .values_list("pk", flat=True),
    )
    still_visible = pipeline_rows_visible_after_lock(queryset, related_model, pks)
    return bool(pks) if still_visible is None else any(pk in still_visible for pk in pks)


async def apply_type_visibility_async(
    type_cls: type[DjangoType],
    queryset: models.QuerySet[models.Model, object],
    info: object,
    *,
    model: type[models.Model] | None = None,
) -> models.QuerySet[models.Model]:
    """Run ``type_cls.get_queryset`` in an async context, awaiting awaitables.

    A custom synchronous ``get_queryset`` runs in ONE thread-sensitive worker, never on the
    event loop: a hook may read the database, which Django refuses there. The identity default
    does no I/O and runs inline. An ``async def`` hook is called here and awaited, and so is an
    awaitable a synchronous hook returns. AT MOST ONE returned awaitable is awaited; a
    second-level one fails closed. A ``Manager`` the hook returns is coerced in a worker too,
    since its ``all()`` can query.

    The source and result are sealed as in the sync runner, always under
    ``_DEFAULT_SEAL_POLICY`` and with the default wording: the cascade and the walker, whose
    seals differ, walk synchronously on either executor. Every defect here is a plain
    ``ConfigurationError``, since ``SyncMisuseError`` is reserved for sync boundaries.
    ``model`` is the model the caller captured.
    """
    queryset, required_alias = _prepared_visibility_source(type_cls, queryset, model=model)
    source = queryset.query.clone()
    hook = type_cls.get_queryset
    # ``_is_default_get_queryset`` is stamped at class creation
    # (``DjangoType.has_custom_get_queryset`` reads it): the identity default does no I/O.
    identity = introspection.mro_attr(type_cls, "_is_default_get_queryset", default=False)
    result: object = (
        hook(queryset, info)
        if identity is True or is_async_callable(hook)
        else await sync_to_async(hook)(queryset, info)
    )
    if is_awaitable(result):
        result = await result
        if _disposed_awaitable(result):
            raise ConfigurationError(
                f"{introspection.name(type_cls)}.get_queryset resolved to a nested awaitable; an "
                f"async get_queryset must resolve to a QuerySet (or Manager) after ONE "
                f"await, and an unbounded awaitable chain is never consumed.",
            )
    # No identity fast path (spec-045 Decision 3): object identity
    # is not immutability, so a hook can mutate the sealed source's
    # state and return it. The result is ALWAYS re-sealed.
    rows = _normalized_visibility_result(
        type_cls,
        await manager_queryset_async(result),
        required_alias,
        model=model,
        source=source,
    )
    return require(rows, _yields_model_rows)


def reject_awaitable_sync_source(source: object, type_cls: type[DjangoType]) -> None:
    """Reject an awaitable source from a sync list or connection resolver.

    A plain ``def`` that returns an awaitable is committed to the sync field path. Passed
    onward, the value would either skip queryset visibility or leak a Strawberry pagination
    error.
    """
    if not _disposed_awaitable(source):
        return
    raise SyncMisuseError(
        f"A sync {introspection.name(type_cls)} consumer resolver returned an awaitable. "
        "Declare the resolver `async def` (or use an async callable) so the "
        "field awaits it and applies the get_queryset visibility hook; a plain "
        "`def` resolver that returns an awaitable is committed to the sync path "
        "and passing it through would silently skip get_queryset.",
    )


def reject_residual_async_source(source: object, type_cls: type[DjangoType]) -> None:
    """Reject a residual awaitable from an already-awaited async consumer resolver.

    A value STILL awaitable after its one await is neither a ``QuerySet`` nor a legitimate
    plain iterable, so the non-queryset branch would pass it through and silently SKIP the
    ``get_queryset`` visibility hook. It is disposed, never awaited again, and the resolution
    fails closed.
    """
    if not _disposed_awaitable(source):
        return
    raise ConfigurationError(
        f"An async {introspection.name(type_cls)} consumer resolver resolved to another "
        f"awaitable after being awaited; a nested awaitable is neither a QuerySet "
        f"nor a plain iterable, and passing it through would silently skip the "
        f"get_queryset visibility hook. Return the queryset (or iterable) directly.",
    )


def prepared_resolver_source(
    result: object,
    type_cls: type[DjangoType],
    *,
    async_guard: Callable[[object, type[DjangoType]], None],
    non_queryset_guard: Callable[[object], None] | None = None,
    queryset_guard: Callable[[models.QuerySet[models.Model, object]], None] | None = None,
) -> NormalizedSource:
    """Refuse the wrong async shape, coerce a Manager, and report what the source IS.

    The async refusal comes FIRST: a value that slips past it reaches the NON-QUERYSET branch
    and is passed through, skipping the ``get_queryset`` visibility hook entirely.

    ``async_guard`` is the caller's colored refusal (``reject_awaitable_sync_source`` on a sync
    path, ``reject_residual_async_source`` on an already-awaited one). ``queryset_guard`` /
    ``non_queryset_guard`` are the surface's own checks of the branch the value landed in.
    Returns ``(source, is_queryset)``, so each caller keeps its colored visibility step
    explicit. An asynchronous caller coerces a ``Manager`` in a worker first
    (``manager_queryset_async``), so none is coerced here on the event loop.
    """
    async_guard(result, type_cls)
    normalized = normalize_query_source(result)
    if normalized[1] is False:
        if non_queryset_guard is not None:
            non_queryset_guard(normalized[0])
        return normalized[0], False
    if queryset_guard is not None:
        queryset_guard(normalized[0])
    return normalized[0], True
