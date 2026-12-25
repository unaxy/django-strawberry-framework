"""Root Relay refetch fields - ``DjangoNodeField`` / ``DjangoNodesField``.

The consumer-facing root ``node(id:)`` / ``nodes(ids:)`` surface
(``docs/SPECS/spec-032-full_relay-0_0_9.md`` Decisions 3/4/5/11). Both factories
return ``strawberry.field(resolver=...)`` values picked up by Strawberry's
class-body walk (the ``DjangoListField`` mechanism) and come in two forms:

- **Bare** - ``node: relay.Node | None = DjangoNodeField()`` /
  ``nodes: list[relay.Node | None] = DjangoNodesField()``: the Relay-spec
  canonical fields; the decoded id may resolve to any Relay-Node-shaped
  ``DjangoType`` the executing schema publishes and the annotation holds.
- **Typed** - ``genre: GenreType | None = DjangoNodeField(GenreType)``: the
  target is validated at construction time, and an id that decodes to a
  different type raises a ``GraphQLError`` naming the expected and received
  types as the executing schema published them (Decision 4).

Resolution is **nullable by contract**: dispatch is ``required=False``
unconditionally, so hidden, missing, and uncoercible-pk ids resolve to ``null``
(or a positional ``null`` list entry) and the optional annotation spelling
above is the supported shape (Decision 5). Malformed / undecodable ids are the
other failure family: every ``ConfigurationError`` from
``types/relay.py::decode_global_id`` converts to ``GraphQLError("Invalid
GlobalID: ...", extensions={"code": "GLOBALID_INVALID"})`` at the field
boundary - decode runs on payload data only, before any query, so nothing leaks
row existence. A well-formed id naming a Relay type the executing schema does
not publish (registered, but reached by no root, relation or ``types=`` entry:
an unwired type, or an id another schema over the same registry emitted) joins
that family: the decoded type is refused with the same code before any query
(``types/relay.py::require_published_node``), since the interface-typed
``node`` cannot return an object type outside its schema. So does an id for a
published type the field's annotated return type does not hold (a bare field
annotated with a union or a narrower interface, a typed field annotated with
another type): the return type is asked of the executing schema
(``types/relay.py::require_returned_node``), and a hidden or missing row of
such a type is refused like a visible one. Both fields decode under the schema
executing the request (``Info.schema``): a
``type``-strategy id carries the name that schema published for its type,
whatever ``NameConverter`` it runs, and resolves through that schema's own type
map.

Type source: the field's schema type comes from the consumer's class-body
annotation at the assignment site, exactly as spelled above - both factories'
resolvers carry an ``Any`` return annotation, so there is no framework-side
fallback. Omitting the annotation (``node = DjangoNodeField()``) surfaces at
``strawberry.Schema(...)`` build as graphql-core's ``TypeError: Query fields
cannot be resolved. Unexpected type 'typing.Any'`` - that message means
"annotate the assignment". The factory cannot see its assignment site, so the
typed form's annotation is checked against ``target_type`` once the schema is
built: ``DjangoSchema`` refuses a pairing like ``genre: AuthorType | None =
DjangoNodeField(GenreType)``, and a target the schema publishes nowhere, with a
``ConfigurationError`` naming the field (``refuse_unreturnable_node_targets``).
A plain ``strawberry.Schema`` builds it, and its queries answer only refusals:
an id of any type but ``GenreType`` gets the wrong-node-type ``GraphQLError``
and a ``GenreType`` id is ``GLOBALID_INVALID``, before any query.

The encode/decode internals stay in ``types/relay.py`` (spec-031 Decision 11
reserved this top-level module for the root fields).

Engine note (spec-032 Edge cases): Strawberry only registers schema types it
can reach. A schema whose *only* root field is the interface-typed bare
``node`` must pass its concrete types explicitly via
``strawberry.Schema(types=[...])`` or expose them through other fields; an id
for a type it does not reach is ``GLOBALID_INVALID``.
"""

from __future__ import annotations

import contextlib
import copy
import inspect
import weakref
from enum import Enum
from functools import cache, partial
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    Literal,
    NamedTuple,
    TypeVar,
    overload,
)

import strawberry
from django.core.exceptions import FieldDoesNotExist
from django.db import models
from graphql import GraphQLError, get_named_type, is_object_type, is_type
from strawberry import relay
from strawberry.schema import Schema
from strawberry.types import Info
from strawberry.utils.await_maybe import await_maybe

from .exceptions import ConfigurationError
from .list_field import _validate_relay_djangotype_target
from .registry import register_subsystem_clear
from .resource_policy import check_deadline
from .types.relay import (
    _node_lookup_order,
    decode_global_id,
    node_type_returned_by,
    published_node_type_name,
    require_published_node,
    require_returned_node,
    route_refetched_row,
    uses_default_resolve_nodes,
)
from .utils import introspection
from .utils._narrowing import (
    is_real_instance,
    optional_instance,
    read_attr,
    require,
)
from .utils._queryset_private import model_row_peers
from .utils.directives import validated_field_directives
from .utils.errors import GLOBALID_INVALID_ERROR_CODE, coded_error_extensions
from .utils.execution_mode import async_execution
from .utils.lazy import unwrap_lazy_object
from .utils.querysets import (
    base_queryset,
    coerce_field_value_or_none,
    identity_key,
    lookup_read_alias,
    model_for,
    reject_async_in_sync_context,
)
from .utils.typing import (
    graphql_fields,
    graphql_type_of,
    wrapped_resolver,
)
from .utils.write_transaction import current_write_pipeline

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence

    from strawberry.utils.await_maybe import AwaitableOrValue

    from .types.base import DjangoType
    from .types.relay import _RelayDjangoType
    from .utils.typing import ModelField

_TargetT = TypeVar("_TargetT")
_ValueT = TypeVar("_ValueT")
_ResultT = TypeVar("_ResultT")

__all__ = ("DjangoNodeField", "DjangoNodesField")


# Record validated node-field declarations for the finalizer's Node-type check
# (spec-032 Decision 8). The registry clears the ledger.
_node_fields_declared: list[str] = []
register_subsystem_clear(_node_fields_declared.clear, owner="relay.node_fields")


class _NodeTarget(NamedTuple):
    """What a typed node field's resolver is stamped with (``NODE_TARGET_MARKER``)."""

    factory: str
    target: type[DjangoType]


# A typed resolver carries its target for the published-field check at schema construction.
NODE_TARGET_MARKER = "_dsf_node_target"


def refuse_unreturnable_node_targets(schema: Schema) -> None:
    """Refuse a typed node field whose published return type cannot return its target.

    ``DjangoSchema`` asks this once it is built: ``genre: AuthorType | None =
    DjangoNodeField(GenreType)`` answers only refusals (a ``GenreType`` id cannot
    complete as an ``AuthorType``, any other id is the wrong-node-type error), so
    it is a configuration error, reported at construction. The return type is
    asked of the built schema (``types/relay.py::node_type_returned_by``); a
    target the schema does not publish is returned by no field, and is refused
    as such.

    Raises:
        ConfigurationError: a typed node field's target is unpublished, or its
            annotation cannot return the target.

    """
    for type_name, named in schema._schema.type_map.items():
        if not is_object_type(named):
            continue
        for field_name, field in graphql_fields(named).items():
            marker = read_attr(wrapped_resolver(field), NODE_TARGET_MARKER, None)
            marked = optional_instance(marker, _NodeTarget)
            if marked is None:
                continue
            field_type = graphql_type_of(field)
            published = published_node_type_name(schema, marked.target)
            if published is None:
                target_name = marked.target.__django_strawberry_definition__.graphql_type_name
                raise ConfigurationError(
                    f"{type_name}.{field_name}: {marked.factory}({target_name}) targets a type "
                    "this schema does not publish; reach it from a root or relation field, "
                    "or list it in the schema's types=.",
                )
            if not node_type_returned_by(schema, field_type, published):
                raise ConfigurationError(
                    f"{type_name}.{field_name}: {marked.factory}({published}) returns "
                    f"{get_named_type(field_type).name}, which cannot return a {published} "
                    f"row; annotate the field with {published}, or an interface or union "
                    f"{published} belongs to.",
                )


_SYNC_RESOLVER_RECOURSE = (
    "DjangoNodeField and DjangoNodesField execute resolve_node(s) synchronously "
    "under schema.execute_sync(); make the consumer override synchronous or run "
    "the schema asynchronously."
)


def _decode_or_graphql_error(gid: str, schema: Schema) -> tuple[type[_RelayDjangoType], str]:
    """Decode ``gid`` under ``schema``, converting ``ConfigurationError`` to the wire error.

    ``schema`` is the executing Strawberry schema (``Info.schema``),
    the naming authority a type-name slot resolves through: a ``type``-strategy
    id carries the name THIS schema published for its type, so it decodes by
    that schema's own type map rather than by a registry-wide spelling.
    Every ``ConfigurationError`` from ``types/relay.py::decode_global_id``
    (malformed base64, non-``type:id`` payload, unresolvable label/name,
    strategy-forbidden shape, no recorded strategy) converts to
    ``GraphQLError`` with the ``GLOBALID_INVALID`` extensions code - the
    ``FilterSet`` ``FILTER_INVALID`` precedent (Decision 5).

    SCOPE IS NARROW: this wraps the decode call
    ONLY. The ``resolve_node`` / ``resolve_nodes`` dispatch runs OUTSIDE it,
    because ``SyncMisuseError`` subclasses ``ConfigurationError`` and a
    sync/async-``get_queryset`` misconfiguration must surface as itself,
    never mislabeled ``GLOBALID_INVALID``.
    """
    try:
        return decode_global_id(gid, schema=schema)
    except ConfigurationError as exc:
        raise _globalid_invalid(exc) from exc


def _globalid_invalid(exc: ConfigurationError) -> GraphQLError:
    """Return the ``GLOBALID_INVALID`` wire error for a refused id."""
    return GraphQLError(
        f"Invalid GlobalID: {exc}",
        extensions=coded_error_extensions(GLOBALID_INVALID_ERROR_CODE),
    )


def _require_published(
    resolved: type[_RelayDjangoType],
    gid: str,
    schema: Schema,
    info: Info[object, object],
) -> None:
    """Refuse, as ``GLOBALID_INVALID``, a decoded type this field cannot return.

    Runs after ``_check_typed_match`` and before the id-slot coercion (so no
    consumer ``resolve_id_attr`` or ``DATABASE_ROUTERS`` read routing) and any
    query, in two steps. An id for a Relay type registered in the process but
    published by no root, relation or ``types=`` entry of this schema (an
    unwired type, or an id minted by another schema over the same registry)
    names no type this schema can return, so it is refused as an id naming no
    type is (``types/relay.py::require_published_node``). An id for a published
    type the field's annotated return type does not hold (a union or narrower
    interface on the bare form, an annotation naming another type on the typed
    form) is refused the same way (``types/relay.py::require_returned_node``):
    neither is resolved through that type's queryset, so a hidden or missing row
    of such a type is refused like a visible one.
    """
    try:
        published = require_published_node(schema, resolved, gid)
        return_type = require(read_attr(read_attr(info, "_raw_info"), "return_type"), is_type)
        require_returned_node(schema, return_type, published, gid)
    except ConfigurationError as exc:
        raise _globalid_invalid(exc) from exc


@cache
def _node_id_slot(
    resolved_type: type[_RelayDjangoType],
) -> tuple[str, ModelField | None]:
    """Resolve a Relay type's id slot to ``(id_attr, get_field result or None)``.

    The single statement of "which model attribute backs the GlobalID id slot"
    shared by the READ coercer (``_coerce_pk_or_none``, which needs the field to
    coerce against) and the WRITE pk-mapper (``_resolve_real_pks_batched``, which
    needs the attr name to filter on plus its concreteness):
    ``resolved_type.resolve_id_attr()`` names the slot - the literal ``"pk"``
    maps to ``model._meta.pk``, any other value resolves through
    ``model._meta.get_field`` - and the three non-concrete shapes each take
    their own path: a name that is no model field at all
    (``FieldDoesNotExist``) yields ``None`` (no column to coerce or filter on:
    a read passes the raw literal on, a write refuses the id in
    ``_decode_and_coerce``); a
    reverse relation yields its ``Rel`` object, which the coercer maps to
    ``None`` (read: ``null`` with no query; write: ``UNCOERCIBLE_PK``); a
    non-concrete forward field (e.g. ``GenericForeignKey``) yields the field
    object and the raw literal flows onward to the filter.

    A finalized type's slot is fixed, so it is computed once per type; the memo
    is cleared by ``registry.clear()``.
    """
    id_attr = resolved_type.resolve_id_attr()
    model = model_for(resolved_type)
    if id_attr == "pk":
        return id_attr, model._meta.pk
    try:
        return id_attr, model._meta.get_field(id_attr)
    except FieldDoesNotExist:
        return id_attr, None


register_subsystem_clear(_node_id_slot.cache_clear, owner="relay.node_id_slot")


def _coerce_pk_or_none(
    resolved_type: type[_RelayDjangoType],
    node_id: object,
    *,
    alias: str | None = None,
) -> object:
    """Coerce ``node_id`` to the resolution field's Python type; ``None`` if uncoercible.

    ``decode_global_id`` validates payload SHAPE only, so a well-formed
    ``library.genre:abc`` decodes to ``(GenreType, "abc")``; a raw
    ``qs.filter(<id_attr>="abc")`` against an integer column would leak Django's
    ``ValueError: Field 'id' expected a number``. A coercion failure is treated
    as "identifies no row" -> ``null`` (single) / positional ``null`` hole
    (batch), with no query issued, so the no-existence-oracle property is
    unaffected (Decision 5). The coercion mechanics (``to_python``, then the bind
    the lookup makes on the database ``alias`` it reads, by default the read alias of the
    type's model (``utils/querysets.py::lookup_read_alias``), and the column's storage
    domain, so neither the node lookup nor the relation ``pk__in`` visibility query
    can raise a backend error; the field's own validators are not run, so an id
    they would refuse still resolves a row that holds it) are the shared
    ``utils/querysets.py::coerce_field_value_or_none`` primitive; this function's only job is
    picking WHICH field to coerce against.

    The coercion field is the SAME one the resolution filters on - the concrete
    field behind ``resolved_type.resolve_id_attr()`` (the value
    ``types/relay.py::_resolve_nodes_default`` builds its ``__in`` filter
    from), NOT ``model._meta.pk`` unconditionally. They coincide for the
    default (``"pk"``) but diverge for a consumer ``id: relay.NodeID[...]``
    annotation, which makes the id slot a non-pk column (and is the documented
    composite-pk escape hatch where ``_meta.pk`` is a ``CompositePrimaryKey``
    with no single-column ``to_python``). Coercing against ``_meta.pk`` there
    would mis-type the value (``"007"`` -> ``7`` -> filters ``code=7``
    !=``"007"``) or spuriously reject an existing row. The slot-to-field
    mapping (including a NodeID attr naming no model field at all, which
    skips coercion and passes the raw string) is the shared
    ``_node_id_slot`` rule.
    """
    using = lookup_read_alias(model_for(resolved_type)) if alias is None else alias
    field = _node_id_slot(resolved_type)[1]
    if field is None:
        return node_id
    return coerce_field_value_or_none(field, node_id, alias=using)


def _check_typed_match(
    target_type: type[DjangoType] | None,
    resolved: type[_RelayDjangoType],
    schema: Schema,
) -> None:
    """Raise the typed-form mismatch ``GraphQLError``; no-op for the bare form.

    Identity comparison (``resolved is not target_type``) on the decoded
    candidate. The error names the expected and received types by the name the
    executing ``schema`` published for each (the client's ``__typename``),
    falling back to the consumer-facing ``graphql_type_name`` (honoring
    ``Meta.name``) when the schema publishes no such type. It deliberately
    carries NO ``extensions`` code - the spec assigns a code only to
    ``GLOBALID_INVALID`` (Decision 4 / Error shapes).
    """
    if target_type is None or resolved is target_type:
        return
    expected = _client_type_name(target_type, schema)
    received = _client_type_name(resolved, schema)
    raise GraphQLError(f"Wrong node type: expected a {expected} id, received a {received} id.")


def _client_type_name(type_cls: type[DjangoType], schema: Schema) -> str:
    """Return the name a client of ``schema`` sees for ``type_cls`` (its ``__typename``).

    The schema-published name when ``schema`` publishes the type; otherwise the
    definition's ``graphql_type_name`` (the default converter's spelling).
    Error-path only.
    """
    published = published_node_type_name(schema, type_cls)
    if published is not None:
        return published
    return type_cls.__django_strawberry_definition__.graphql_type_name


class GlobalIDDecode(Enum):
    """The outcome code of a typed ``GlobalID`` decode.

    A non-raising classification the caller maps to its own error surface
    (``FieldError`` on ``id`` / relation ``FieldError`` / ``GraphQLError``), so the
    decode + model-check + pk-coercion contract is single-sourced while the error
    shape stays caller-specific.
    """

    OK = "ok"
    DECODE_FAILED = "decode_failed"  # malformed / unresolvable type slot.
    WRONG_MODEL = "wrong_model"  # decoded to a type whose model != the expected one.
    UNCOERCIBLE_PK = "uncoercible_pk"  # right model, but no column value names a row by this id.


class DecodeOk(NamedTuple):
    """The ``GlobalIDDecode.OK`` result of ``decode_model_global_id``.

    ``pk`` is the primary-key value mapped from the decoded NodeID attribute by
    ``_resolve_real_pks_batched``.
    ``resolved_type`` is the decoded ``DjangoType``.
    """

    status: Literal[GlobalIDDecode.OK]
    pk: object
    resolved_type: type[_RelayDjangoType]


class DecodeRefusal(NamedTuple):
    """A refused result of ``decode_model_global_id``: every status but ``OK``.

    ``pk`` is ``None``; ``resolved_type`` is the decoded ``DjangoType`` when decode
    itself succeeded (``None`` when ``DECODE_FAILED``).
    """

    status: Literal[
        GlobalIDDecode.DECODE_FAILED,
        GlobalIDDecode.WRONG_MODEL,
        GlobalIDDecode.UNCOERCIBLE_PK,
    ]
    pk: None
    resolved_type: type[_RelayDjangoType] | None


#: The structured result of ``decode_model_global_id``, told apart by ``status``.
DecodeResult = DecodeOk | DecodeRefusal


def _real_pk_source(resolved_type: type[_RelayDjangoType]) -> models.QuerySet[models.Model]:
    """Return the default-manager queryset the NodeID -> real-pk lookups read.

    Every write decode runs inside ``open_write_pipeline``, which pins the
    transaction alias, so the lookup reads through that alias instead of the
    router's default read database. Standalone decode callers have no pipeline
    and keep the default-manager read.
    """
    pipeline = current_write_pipeline()
    using = None if pipeline is None else pipeline.alias
    return base_queryset(model_for(resolved_type), using=using)


def _decode_and_coerce(
    value: object,
    expected_model: type[models.Model],
    *,
    schema: Schema | None = None,
) -> DecodeResult:
    """Decode + model-check + coerce a typed ``GlobalID`` WITHOUT the real-pk lookup.

    The query-free half of ``decode_model_global_id`` shared by the single-id
    primitive and the batched set decode
    (``utils/write_values.py::decode_visible_relation_ids``): decode the value
    via ``decode_global_id`` (shape-only, under ``schema``, the executing
    schema whose published type names a ``type``-strategy slot carries), verify the resolved type's model
    **is** ``expected_model``, and coerce ``node_id`` through the resolved
    type's id field via ``_coerce_pk_or_none`` (the SAME coercer the node field
    uses, so an uncoercible literal never reaches the ORM as a raw
    ``ValueError``). A NodeID attribute that is no model field is refused as
    ``UNCOERCIBLE_PK``: a write finds its row by a column, and the id's text taken as
    a primary key could name another row.

    Returns a :class:`DecodeResult` whose ``pk`` is the COERCED id-attr value -
    NOT yet the real primary key - when ``status is GlobalIDDecode.OK`` (the
    caller maps it through ``_resolve_real_pks_batched``,
    where a value matching no row becomes ``UNCOERCIBLE_PK``); every other
    status is final.
    """
    try:
        resolved_type, node_id = decode_global_id(value, schema=schema)
    except Exception:  # noqa: BLE001 - consumer code may raise anything
        return DecodeRefusal(GlobalIDDecode.DECODE_FAILED, None, None)
    if model_for(resolved_type) is not expected_model:
        return DecodeRefusal(GlobalIDDecode.WRONG_MODEL, None, resolved_type)
    has_field = _node_id_slot(resolved_type)[1] is not None
    pk = _coerce_pk_or_none(resolved_type, node_id) if has_field else None
    if pk is None:
        return DecodeRefusal(GlobalIDDecode.UNCOERCIBLE_PK, None, resolved_type)
    return DecodeOk(GlobalIDDecode.OK, pk, resolved_type)


def _resolve_real_pks_batched(
    pending: list[tuple[type[_RelayDjangoType], object]],
) -> list[object]:
    """Map coerced NodeID-attr values to real pks with one query per ``(type, id_attr)``.

    Write consumers use the result as an actual primary key (``get(pk=...)``, a relation
    ``pk__in``), so a NodeID over a non-pk column must map to the row's pk.
    ``pending`` carries one ``(resolved_type, coerced)`` pair per successful
    ``_decode_and_coerce`` result. The default primary-key shape passes
    through without a query. Each remaining group reads via
    ``_real_pk_source`` in one ``id_attr__in`` query. Each requested slot takes
    the primary key of the last fetched row holding the requested field
    value by ``identity_key``, matching ``types/relay.py::_order_nodes``. Both
    paths order by pk when the queryset has no order. An unmatched value maps to
    ``None`` and the caller reports ``UNCOERCIBLE_PK``. Callers apply the
    visibility check downstream.
    """
    results: list[object] = [None] * len(pending)
    groups: dict[tuple[type[_RelayDjangoType], str, ModelField | None], list[int]] = {}
    for index, (resolved_type, _coerced) in enumerate(pending):
        id_attr, field = _node_id_slot(resolved_type)
        if id_attr == "pk":
            results[index] = pending[index][1]
            continue
        groups.setdefault((resolved_type, id_attr, field), []).append(index)
    for (resolved_type, id_attr, field), indices in groups.items():
        source = _real_pk_source(resolved_type).filter(
            **{f"{id_attr}__in": [pending[i][1] for i in indices]},
        )
        source = _node_lookup_order(source, id_attr)
        pairs: list[tuple[object, object]] = list(source.values_list(id_attr, "pk"))
        found: dict[object, object] = {}
        for attr, pk in pairs:
            found[identity_key(field, attr)] = pk
        for i in indices:
            results[i] = found.get(identity_key(field, pending[i][1]))
    return results


def decode_model_global_id(
    value: object,
    expected_model: type[models.Model],
    *,
    schema: Schema | None = None,
) -> DecodeResult:
    """Decode a typed GlobalID for a model and return its lookup status.

    The optional executing ``schema`` supplies the published names used by the
    ``type`` strategy. The decoded model must match ``expected_model``. The id
    slot is coerced through ``_coerce_pk_or_none`` and a non-pk model field is
    resolved through ``_resolve_real_pks_batched`` on the active write
    pipeline's alias when one is bound.

    A decode failure, a different model, a key that identifies no row, or a NodeID
    without a model field returns a ``GlobalIDDecode`` status for the caller to translate.
    Coercion and database exceptions outside the decode call can propagate.

    The batched set decoder uses the same query-free ``_decode_and_coerce``
    step, followed by ``_resolve_real_pks_batched``.
    """
    intermediate = _decode_and_coerce(value, expected_model, schema=schema)
    if intermediate.status is not GlobalIDDecode.OK:
        return intermediate
    resolved_type = intermediate.resolved_type
    real_pk = _resolve_real_pks_batched([(resolved_type, intermediate.pk)])[0]
    if real_pk is None:
        return DecodeRefusal(GlobalIDDecode.UNCOERCIBLE_PK, None, resolved_type)
    return DecodeOk(GlobalIDDecode.OK, real_pk, resolved_type)


def _validate_node_target(target_type: type[object], *, field: str) -> type[DjangoType]:
    """Run the four shared target guards plus the Relay-Node-shaped fifth guard.

    Thin wrapper over ``list_field.py::_validate_relay_djangotype_target`` -- the
    Relay-shaped target guard shared with ``connection.py::DjangoConnectionField``.
    A refetch field has no ``resolver=`` seam, so ``None``
    is passed; ``field`` is interpolated into the messages so each factory
    (``DjangoNodeField`` / ``DjangoNodesField``) names itself. Returns the validated
    registered ``DjangoType`` the target resolved to.
    """
    return _validate_relay_djangotype_target(
        target_type,
        None,
        field=field,
        relay_error_message=(
            f"{field} requires a Relay-Node-shaped DjangoType target; add "
            "`relay.Node` to `Meta.interfaces` (or inherit `relay.Node` directly)"
        ),
    ).origin


def _interleave(
    positions: Sequence[tuple[type[_RelayDjangoType], int] | None],
    per_type_results: Mapping[type[_RelayDjangoType], Sequence[object]],
) -> list[object]:
    """Reassemble per-type result lists into input order with ``null`` holes.

    ``positions`` has one entry per input id. Each grouped id records its
    decoded type and within-group index. A fallback coercion refusal for a
    consumer override leaves a hole in ``positions`` represented by ``None``.
    The default places its uncoercible, hidden, and missing results inside
    the per-type list via ``_order_nodes`` under ``required=False``. The sync
    branch and the gathering coroutine share this reassembly.

    Indexing by ``within-group index`` is what makes the per-type
    ``resolve_nodes`` return contract load-bearing - see
    ``_check_and_stamp_nodes`` and the ``DjangoNodesField`` override note.
    """
    return [
        None if position is None else per_type_results[position[0]][position[1]]
        for position in positions
    ]


def _check_and_stamp_nodes(
    resolved_type: type[_RelayDjangoType],
    result: Iterable[object],
    node_ids: Sequence[str],
    path: object,
) -> list[object]:
    """Validate a ``resolve_nodes`` return is 1:1 with ``node_ids``, then stamp the group at ``path``.

    ``_interleave`` indexes each result by its within-group position, so a
    consumer ``resolve_nodes`` override that returns an unordered, shrunk, or
    duplicate-collapsed list (the obvious
    ``get_queryset().filter(pk__in=node_ids)`` spelling) would otherwise yield
    silently wrong rows or an ``IndexError``. The cheap structural length check
    converts the shrunk / duplicate-collapsed case into a named
    ``ConfigurationError``; the framework default's ``_order_nodes`` shape
    always satisfies it. (Ordering itself is the documented override contract -
    see ``DjangoNodesField`` - not re-validated here.)

    The rows are materialized into a list first, so a generator or iterator
    return reaches the length check (and ``_interleave``'s positional indexing)
    instead of dying on a bare ``len()`` ``TypeError``. A return that is not
    iterable at all (the missing-``return`` ``None``) takes the same named
    refusal; a ``TypeError`` raised while iterating a generator stays the
    consumer's own.
    """
    try:
        iterator = iter(result)
    except TypeError as exc:
        raise ConfigurationError(
            f"{introspection.name(resolved_type)}.resolve_nodes returned a non-iterable "
            f"{type(result).__name__}; a resolve_nodes override must return a list "
            "input-ordered and 1:1 with node_ids (None for missing) - the "
            "_resolve_nodes_default / _order_nodes shape.",
        ) from exc
    result = list(iterator)
    if len(result) != len(node_ids):
        raise ConfigurationError(
            f"{introspection.name(resolved_type)}.resolve_nodes returned {len(result)} row(s) for "
            f"{len(node_ids)} requested id(s); a resolve_nodes override must return a list "
            "input-ordered and 1:1 with node_ids (None for missing) - the "
            "_resolve_nodes_default / _order_nodes shape.",
        )
    return _stamp_nodes(resolved_type, result, path)


def _stamp_node_type(resolved_type: type[_RelayDjangoType], node: object, path: object) -> object:
    """Route a fetched node instance to the decode-resolved ``DjangoType`` at the field's ``path``.

    Without a route, the installed ``is_type_of`` predicate can accept several
    Relay types that share one model. The route selects the type named by the
    GlobalID where the refetch field at ``path`` completes the row, and replaces
    any consumer cast on the copy (``types/relay.py::route_refetched_row``).

    ``None`` (hidden/missing/uncoercible -> ``null``) passes through. Model
    instances are shallow-copied before stamping so a consumer that reuses
    the same ORM object in another field or request cannot retain the route
    of the earlier refetch. The copy keeps the row's fetch mode but not
    its ``FETCH_PEERS`` peers (``ModelState.__getstate__`` drops the weak
    references), so the ``nodes`` field stamps a whole ``resolve_nodes`` group
    through ``_stamp_nodes``, which links the copies to each other. A consumer
    ``resolve_node(s)`` override may return a non-model object that rejects
    attribute writes (``__slots__``); the route is best-effort there - such
    objects fall back to the ``isinstance`` behavior. A Django lazy proxy (a ``resolve_node``
    override returning ``request.user``) is unwrapped first, so the row it
    stands for is the one copied and stamped, never the shared proxied object.
    """
    if node is None:
        return node
    node = unwrap_lazy_object(node)
    if isinstance(node, model_for(resolved_type)):
        node = copy.copy(node)
    with contextlib.suppress(AttributeError):
        route_refetched_row(node, resolved_type, path)
    return node


def _stamp_nodes(
    resolved_type: type[_RelayDjangoType],
    rows: Iterable[object],
    path: object,
) -> list[object]:
    """Stamp one ``resolve_nodes`` group's rows at ``path``, keeping ``FETCH_PEERS`` batching.

    An iteration under a fetch mode that tracks peers gives every row it yields
    one shared list of weak references to those rows, so a deferred-field or
    relation load on one row loads it for all of them in one query
    (``django/db/models/query.py::ModelIterable.__iter__``); Django sets that
    list on no other row. A shallow copy loses its peer list. Copies of rows
    that shared a list get a fresh list of weak references to those copies, in
    result order. Rows with no original peer list and rows returned without a
    copy keep their existing state.
    """
    stamped: list[object] = []
    # Keyed by the identity of each original peers list, which the entry holds alive.
    peer_groups: dict[int, tuple[object, list[models.Model]]] = {}
    for row in rows:
        original = unwrap_lazy_object(row)
        node = _stamp_node_type(resolved_type, original, path)
        stamped.append(node)
        # Only a copy is re-linked; it and its original are rows of the type's model.
        if (
            node is original
            or not is_real_instance(original, models.Model)
            or not is_real_instance(node, models.Model)
        ):
            continue
        peers = model_row_peers(original)
        if peers is not None:
            peer_groups.setdefault(id(peers), (peers, []))[1].append(node)
    for _, copies in peer_groups.values():
        shared = [weakref.ref(peer) for peer in copies]
        for peer in copies:
            peer._state.peers = shared
    return stamped


async def _await_then(
    then: Callable[[_ValueT], _ResultT],
    awaitable: Awaitable[_ValueT],
) -> _ResultT:
    """Await ``awaitable``, then hand its value to ``then`` (a refetch's async tail)."""
    return then(await awaitable)


def _sync_checked_nodes(
    resolved_type: type[_RelayDjangoType],
    result: AwaitableOrValue[Iterable[object]],
    node_ids: Sequence[str],
    path: object,
) -> list[object]:
    """Refuse an awaitable ``resolve_nodes`` return under a sync executor, then check it."""
    # The guard reads ``owner`` only to refuse an awaitable, so the name is built for
    # that one value and the success path builds none.
    rows = reject_async_in_sync_context(
        result,
        owner=introspection.name(resolved_type) if inspect.isawaitable(result) else "",
        method="resolve_nodes",
        context="Relay refetch",
        recourse=_SYNC_RESOLVER_RECOURSE,
    )
    return _check_and_stamp_nodes(resolved_type, rows, node_ids, path)


@overload
def DjangoNodeField(
    target_type: None = None,
    *,
    description: str | None = None,
    deprecation_reason: str | None = None,
    directives: Sequence[object] = (),
) -> relay.Node | None: ...
@overload
def DjangoNodeField(
    target_type: type[_TargetT],
    *,
    description: str | None = None,
    deprecation_reason: str | None = None,
    directives: Sequence[object] = (),
) -> _TargetT | None: ...
def DjangoNodeField(  # noqa: N802 - PascalCase for graphene-django parity
    target_type: type[object] | None = None,
    *,
    description: str | None = None,
    deprecation_reason: str | None = None,
    directives: Sequence[object] = (),
) -> object:
    """Build the root ``node(id: ID!)`` Relay refetch field.

    Bare form (``target_type=None``) resolves any Relay-Node-shaped
    ``DjangoType`` the executing schema publishes and the annotation holds; the
    typed form pins one target and rejects mismatched ids with a
    ``GraphQLError``. See the module docstring for the full contract
    (nullable-by-contract dispatch, the ``GLOBALID_INVALID`` boundary, the id of
    an unpublished type or of one the annotation does not hold, and the
    bare-field ``strawberry.Schema(types=[...])`` engine note).

    The id is read through the resolved type's ``resolve_nodes`` with ``[node_id]``,
    the call Strawberry's ``Node.resolve_node`` makes, made here so the return meets
    the ``DjangoNodesField`` override contract: a return not 1:1 with the one id is
    the same named ``ConfigurationError``, and an awaitable under a sync executor the
    same ``SyncMisuseError`` naming ``resolve_nodes``. A type that overrides
    ``resolve_node`` is answered by its override instead.

    The declared return type is the value the field resolves to, not the object
    returned: at run time this returns a ``StrawberryField``. The overloads state
    the resolved value, as ``strawberry.field``'s own overloads do, so a
    consumer's class-body ``node: T | None = DjangoNodeField(T)`` or
    ``node: relay.Node | None = DjangoNodeField()`` type-checks.
    """
    pinned = (
        None
        if target_type is None
        else _validate_node_target(target_type, field="DjangoNodeField")
    )
    # Validate the directives BEFORE the declaration ledger is appended: a
    # rejected construction must not leave a phantom entry behind the finalize-time
    # no-Node-types check. See ``utils/directives.py::validated_field_directives`` -
    # Strawberry would build a field out of a bare string's characters; the gate
    # refuses it here, at the declaring line.
    directives = validated_field_directives("DjangoNodeField", directives)
    _node_fields_declared.append("DjangoNodeField")

    def _resolve(
        info: Info[object, object],
        # The argument is ``node(id: ID!)``, the Relay-spec signature; ``name="id"`` keeps
        # the wire name while the Python parameter avoids shadowing the builtin.
        # ``strawberry.ID`` (the raw string), never ``relay.GlobalID``: a
        # GlobalID-annotated argument is parsed by Strawberry's ``convert_argument``
        # BEFORE the resolver runs, so malformed ids would never reach the package.
        id_: Annotated[strawberry.ID, strawberry.argument(name="id")],
    ) -> object:
        # Check the cooperative deadline before the decode and refetch work (spec-047 Decision 9).
        check_deadline(info)
        schema = info.schema
        resolved, node_id = _decode_or_graphql_error(id_, schema)
        # Everything below runs OUTSIDE the decode try/except so a dispatch-time
        # ``SyncMisuseError`` surfaces as itself (see ``_decode_or_graphql_error``).
        _check_typed_match(pinned, resolved, schema)
        _require_published(resolved, id_, schema, info)
        single_override = introspection.overrides(resolved, relay.Node, "resolve_node")
        # A consumer override receives the original id after the fallback bind check.
        custom = single_override or not uses_default_resolve_nodes(resolved)
        if custom and _coerce_pk_or_none(resolved, node_id) is None:
            return None
        # Mode first: an async override called before a refusal leaves its coroutine unawaited.
        is_async = async_execution()
        if not single_override:
            # Strawberry's ``Node.resolve_node`` reads one id as ``resolve_nodes`` and takes
            # a bare ``next(iter(...))``; the field makes that call itself, under the guards
            # ``DjangoNodesField`` applies to it.
            result = resolved.resolve_nodes(info=info, node_ids=[node_id], required=False)
            if is_async and inspect.isawaitable(result):
                return _await_then(
                    lambda rows: _check_and_stamp_nodes(resolved, rows, [node_id], info.path)[0],
                    result,
                )
            return _sync_checked_nodes(resolved, result, [node_id], info.path)[0]
        # A consumer ``resolve_node`` override is called as written. In async context it
        # may return a coroutine Strawberry's executor awaits as a plain-field return
        # (Edge cases "Async end-to-end") - the stamp then rides inside
        # ``_await_then``. It receives the decoded ``node_id`` string, exactly what
        # Strawberry's own ``relay.node()`` field passes (``Node.resolve_node(node_id:
        # str)``).
        result = resolved.resolve_node(node_id, info=info, required=False)
        if not is_async and inspect.isawaitable(result):
            result = reject_async_in_sync_context(
                result,
                owner=introspection.name(resolved),
                method="resolve_node",
                context="Relay refetch",
                recourse=_SYNC_RESOLVER_RECOURSE,
            )
        if inspect.isawaitable(result):
            return _await_then(partial(_stamp_node_type, resolved, path=info.path), result)
        return _stamp_node_type(resolved, result, info.path)

    if pinned is not None:
        setattr(_resolve, NODE_TARGET_MARKER, _NodeTarget("DjangoNodeField", pinned))
    # Strawberry reads the resolver's return annotation when the assignment carries none,
    # and ``Any`` is what keeps the module docstring's "Unexpected type 'typing.Any'" build
    # error for an unannotated assignment.
    _resolve.__annotations__["return"] = Any
    return strawberry.field(
        resolver=_resolve,
        description=description,
        deprecation_reason=deprecation_reason,
        directives=directives,
    )


@overload
def DjangoNodesField(
    target_type: None = None,
    *,
    description: str | None = None,
    deprecation_reason: str | None = None,
    directives: Sequence[object] = (),
) -> list[relay.Node | None]: ...
@overload
def DjangoNodesField(
    target_type: type[_TargetT],
    *,
    description: str | None = None,
    deprecation_reason: str | None = None,
    directives: Sequence[object] = (),
) -> list[_TargetT | None]: ...
def DjangoNodesField(  # noqa: N802 - PascalCase for graphene-django parity
    target_type: type[object] | None = None,
    *,
    description: str | None = None,
    deprecation_reason: str | None = None,
    directives: Sequence[object] = (),
) -> object:
    """Build the root ``nodes(ids: [ID!]!)`` batch Relay refetch field.

    The declared return type is the value the field resolves to, not the object
    returned: at run time this returns a ``StrawberryField``. The overloads state
    the resolved value, as ``strawberry.field``'s own overloads do, so a
    consumer's class-body ``nodes: list[T | None] = DjangoNodesField(T)`` or
    ``nodes: list[relay.Node | None] = DjangoNodesField()`` type-checks.

    Input order is preserved; positional ``null`` is reserved for
    well-formed-but-invisible/missing/uncoercible ids; a malformed id, an id
    naming a type the executing schema does not publish or the annotated item
    type does not hold (or a wrong-type id under the typed form) ANYWHERE fails
    the WHOLE field - the ``[Node]!`` non-null nulls the enclosing ``data``
    (Decision 5). Every id decodes before any type check, so a malformed id
    answers ahead of an earlier unpublished, unreturnable or wrong-type one.
    Duplicate ids resolve per position. Each dispatched type group calls
    ``resolve_nodes`` once (Decision 4).

    A consumer ``resolve_nodes`` override returns an input-ordered iterable with
    one result per requested id and ``None`` for a missing row. A raw
    ``get_queryset().filter(pk__in=node_ids)`` can omit missing or duplicate
    positions and does not follow the requested order. The field materializes
    iterators before checking length and reports a wrong length with a
    ``ConfigurationError`` naming the type. The async executor also accepts an
    awaitable of the iterable. The sync executor refuses an awaitable with
    ``SyncMisuseError``.
    """
    pinned = (
        None
        if target_type is None
        else _validate_node_target(target_type, field="DjangoNodesField")
    )
    # Same validation and same ordering rationale as ``DjangoNodeField``'s.
    directives = validated_field_directives("DjangoNodesField", directives)
    _node_fields_declared.append("DjangoNodesField")

    def _resolve(
        info: Info[object, object],
        # Raw strings for the same reason as ``DjangoNodeField``'s ``id``
        # argument.
        ids: list[strawberry.ID],
    ) -> object:
        if not ids:
            return []
        # The cooperative deadline (spec-047 Decision 9), after the empty batch and before decode.
        check_deadline(info)
        # A decode error anywhere takes precedence over type admission (spec-032 Decision 5).
        schema = info.schema
        decoded = [_decode_or_graphql_error(raw_id, schema) for raw_id in ids]
        uses_default: dict[type[_RelayDjangoType], bool] = {}
        for raw_id, (resolved, _) in zip(ids, decoded, strict=True):
            if resolved in uses_default:
                continue
            _check_typed_match(pinned, resolved, schema)
            _require_published(resolved, raw_id, schema, info)
            uses_default[resolved] = uses_default_resolve_nodes(resolved)
        # Default groups coerce on the visibility queryset's alias. For an override,
        # the fallback bind check only records null holes. It leaves the submitted id
        # strings intact for Strawberry's ``Node.resolve_nodes`` contract.
        groups: dict[type[_RelayDjangoType], list[str]] = {}
        positions: list[tuple[type[_RelayDjangoType], int] | None] = []
        for resolved, node_id in decoded:
            if not uses_default[resolved] and _coerce_pk_or_none(resolved, node_id) is None:
                positions.append(None)
                continue
            node_ids = groups.setdefault(resolved, [])
            positions.append((resolved, len(node_ids)))
            node_ids.append(node_id)
        if async_execution():
            # ONE gathering coroutine; per-call dispatch, as every package field
            # colors its work by the executor driving the call.
            # Sequential awaits, not asyncio.gather - Django async-ORM
            # connection safety, and the spec requires only "a single
            # gathering coroutine".

            async def _gather() -> list[object]:
                # A synchronous override can return its iterable immediately.
                per_type = {
                    resolved_type: _check_and_stamp_nodes(
                        resolved_type,
                        await await_maybe(
                            resolved_type.resolve_nodes(
                                info=info,
                                node_ids=node_ids,
                                required=False,
                            ),
                        ),
                        node_ids,
                        info.path,
                    )
                    for resolved_type, node_ids in groups.items()
                }
                return _interleave(positions, per_type)

            return _gather()
        per_type = {
            resolved_type: _sync_checked_nodes(
                resolved_type,
                resolved_type.resolve_nodes(info=info, node_ids=node_ids, required=False),
                node_ids,
                info.path,
            )
            for resolved_type, node_ids in groups.items()
        }
        return _interleave(positions, per_type)

    if pinned is not None:
        setattr(_resolve, NODE_TARGET_MARKER, _NodeTarget("DjangoNodesField", pinned))
    # Strawberry reads the resolver's return annotation when the assignment carries none,
    # and ``Any`` is what keeps the module docstring's "Unexpected type 'typing.Any'" build
    # error for an unannotated assignment.
    _resolve.__annotations__["return"] = Any
    return strawberry.field(
        resolver=_resolve,
        description=description,
        deprecation_reason=deprecation_reason,
        directives=directives,
    )
