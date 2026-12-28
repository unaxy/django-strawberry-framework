"""Root Relay refetch fields - ``DjangoNodeField`` / ``DjangoNodesField``.

The consumer-facing root ``node(id:)`` / ``nodes(ids:)`` surface
(``docs/SPECS/spec-032-full_relay-0_0_9.md`` Decisions 3/4/5/11), in two forms:

- **Bare** - ``node: relay.Node | None = DjangoNodeField()`` /
  ``nodes: list[relay.Node | None] = DjangoNodesField()``: the Relay-spec
  canonical fields; the decoded id may resolve to any Relay-Node-shaped
  ``DjangoType`` the executing schema publishes and the annotation holds.
- **Typed** - ``genre: GenreType | None = DjangoNodeField(GenreType)``: the
  target is validated at construction time, and an id that decodes to a
  different type raises a ``GraphQLError`` naming the expected and received
  types as the executing schema published them.

Resolution is **nullable by contract**: hidden, missing, and uncoercible-pk ids resolve to
``null`` (or a positional ``null`` list entry), so the optional annotation spelling above is
the supported shape. A malformed id, an id for a type the executing schema does not publish
and an id for a type the annotated return type does not hold are each a ``GraphQLError`` with
the ``GLOBALID_INVALID`` code, raised before any query, so nothing leaks row existence. Both
fields decode under the schema executing the request (``Info.schema``): a ``type``-strategy id
carries the name that schema published for its type, whatever ``NameConverter`` it runs.

Type source: the field's schema type comes from the consumer's class-body annotation. The
resolvers carry an ``Any`` return annotation, so omitting it (``node = DjangoNodeField()``)
surfaces at ``strawberry.Schema(...)`` build as graphql-core's ``TypeError: Query fields
cannot be resolved. Unexpected type 'typing.Any'`` - that message means "annotate the
assignment". ``DjangoSchema`` refuses a typed field whose annotation cannot return its target
(``refuse_unreturnable_node_targets``); a plain ``strawberry.Schema`` builds it, and its
queries answer only refusals.

Engine note (spec-032 Edge cases): Strawberry only registers schema types it
can reach. A schema whose *only* root field is the interface-typed bare
``node`` must pass its concrete types explicitly via
``strawberry.Schema(types=[...])`` or expose them through other fields; an id
for a type it does not reach is ``GLOBALID_INVALID``.
"""

from __future__ import annotations

import copy
import inspect
import weakref
from functools import partial
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    NamedTuple,
    TypeVar,
    overload,
)

import strawberry
from django.db import models
from graphql import GraphQLError, get_named_type, is_object_type, is_type
from strawberry import relay
from strawberry.schema import Schema
from strawberry.types import Info
from strawberry.utils.aio import resolve_awaitable
from strawberry.utils.await_maybe import await_maybe

from .exceptions import ConfigurationError
from .list_field import _validate_relay_djangotype_target
from .resource_policy import check_deadline
from .types.relay import (
    _coerce_pk_or_none,
    _node_fields_declared,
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
from .utils.directives import factory_field
from .utils.errors import GLOBALID_INVALID_ERROR_CODE, coded_error_extensions
from .utils.execution_mode import async_execution
from .utils.lazy import unwrap_lazy_object
from .utils.querysets import (
    model_for,
    reject_async_in_sync_context,
)
from .utils.typing import (
    graphql_fields,
    graphql_type_of,
    wrapped_resolver,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from strawberry.utils.await_maybe import AwaitableOrValue

    from .types.base import DjangoType
    from .types.relay import _RelayDjangoType

_TargetT = TypeVar("_TargetT")

__all__ = ("DjangoNodeField", "DjangoNodesField")


class _NodeTarget(NamedTuple):
    """What a typed node field's resolver is stamped with (``NODE_TARGET_MARKER``)."""

    factory: str
    target: type[DjangoType]


# A typed resolver carries its target for the published-field check at schema construction.
NODE_TARGET_MARKER = "_dsf_node_target"


def refuse_unreturnable_node_targets(schema: Schema) -> None:
    """Refuse a typed node field whose published return type cannot return its target.

    ``DjangoSchema`` asks this once it is built, because ``genre: AuthorType | None =
    DjangoNodeField(GenreType)`` answers only refusals (spec-032 Decision 4).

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

    ``schema`` is the executing Strawberry schema (``Info.schema``), whose published names a
    ``type``-strategy id carries. Every decode refusal converts to ``GraphQLError`` with the
    ``GLOBALID_INVALID`` extensions code (spec-032 Decision 5).

    SCOPE IS NARROW: this wraps the decode call ONLY. ``SyncMisuseError`` subclasses
    ``ConfigurationError``, so a ``resolve_node`` / ``resolve_nodes`` dispatch inside this
    ``try`` would mislabel a sync/async-``get_queryset`` misconfiguration ``GLOBALID_INVALID``.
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

    That is a type the executing schema does not publish, or one the field's annotated return
    type does not hold (spec-032 Decision 5). Runs after ``_check_typed_match`` and before the
    id-slot coercion (so no consumer ``resolve_id_attr`` or ``DATABASE_ROUTERS`` read routing) and
    any query, so a hidden or missing row of such a type is refused like a visible one.
    """
    try:
        published = require_published_node(schema, resolved, gid)
        return_type = require(read_attr(read_attr(info, "_raw_info"), "return_type"), is_type)
        require_returned_node(schema, return_type, published, gid)
    except ConfigurationError as exc:
        raise _globalid_invalid(exc) from exc


def _check_typed_match(
    target_type: type[DjangoType] | None,
    resolved: type[_RelayDjangoType],
    gid: str,
    schema: Schema,
) -> None:
    """Raise the typed-form mismatch ``GraphQLError``; no-op for the bare form.

    The error names each type as the executing ``schema`` published it. An expected type it does
    not publish is named by its ``graphql_type_name``, and a received one by the type slot of
    ``gid`` alone: the slot may be a model label, which does not tell the client that type's name.
    It deliberately carries NO ``extensions`` code (spec-032 Error shapes).
    """
    if target_type is None or resolved is target_type:
        return
    expected = (
        published_node_type_name(schema, target_type)
        or target_type.__django_strawberry_definition__.graphql_type_name
    )
    received = published_node_type_name(schema, resolved) or relay.GlobalID.from_id(gid).type_name
    raise GraphQLError(f"Wrong node type: expected a {expected} id, received a {received} id.")


def _validate_node_target(target: type[object] | None, *, field: str) -> type[DjangoType] | None:
    """Run the four shared target guards plus the Relay-Node-shaped fifth guard.

    ``field`` is the factory name the messages carry. Returns the validated registered
    ``DjangoType``, or ``None`` for the bare form's ``None``.
    """
    if target is None:
        return None
    return _validate_relay_djangotype_target(
        target,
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

    ``positions`` has one entry per input id: its decoded type and within-group index, or
    ``None`` where the fallback coercion refused the id for a consumer override. Indexing by that
    position is what makes the ``resolve_nodes`` return contract load-bearing
    (``_check_and_stamp_nodes``).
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
    """Validate a ``resolve_nodes`` return is 1:1 with ``node_ids``, then route its rows at ``path``.

    ``_interleave`` indexes by position, so a shrunk or duplicate-collapsed return (the obvious
    ``get_queryset().filter(pk__in=node_ids)`` spelling) would yield silently wrong rows or an
    ``IndexError``. The rows are materialized first, so a generator reaches the length check. A
    wrong length and a non-iterable return are each a named ``ConfigurationError``; a
    ``TypeError`` raised while iterating a generator stays the consumer's own.

    Ordering is the documented override obligation (spec-032 Decision 4), not checked here.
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
    if not uses_default_resolve_nodes(resolved_type):
        return _stamp_nodes(resolved_type, result, path)
    # The default's own query loaded these rows for this field, so none is an object a consumer
    # returned; a repeated id is one row at each of its positions.
    for row in result:
        if row is not None:
            route_refetched_row(row, resolved_type, path)
    return result


def _stamp_node_type(resolved_type: type[_RelayDjangoType], node: object, path: object) -> object:
    """Route a node a consumer override returned to the decode-resolved type at ``path``.

    ``None`` passes through. An instance of the type's model is shallow-copied before stamping,
    so the consumer's own instance is never routed (spec-032 Decision 4). Any other object is
    routed itself, if it takes the attribute. A Django lazy proxy (a ``resolve_node`` override
    returning ``request.user``) is unwrapped first, so the row it stands for is copied like any
    other. The copy loses its ``FETCH_PEERS`` peers (``ModelState.__getstate__`` drops the weak
    references); ``_stamp_nodes`` links the copies of rows that were peers.
    """
    if node is None:
        return node
    node = unwrap_lazy_object(node)
    if isinstance(node, model_for(resolved_type)):
        node = copy.copy(node)
    route_refetched_row(node, resolved_type, path)
    return node


def _stamp_nodes(
    resolved_type: type[_RelayDjangoType],
    rows: Iterable[object],
    path: object,
) -> list[object]:
    """Stamp a ``resolve_nodes`` override's rows at ``path``, keeping ``FETCH_PEERS`` batching.

    Rows Django built together under a fetch mode that tracks peers share one list
    of weak references to each other, so a deferred-field or relation load on one
    loads it for all of them in one query. A shallow copy loses that list. Copies
    of rows that shared a list get a fresh list of weak references to those copies,
    in result order. Rows with no original peer list and rows returned without a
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
    (nullable-by-contract dispatch, the ``GLOBALID_INVALID`` boundary, and the
    bare-field ``strawberry.Schema(types=[...])`` engine note).

    The id is read through the resolved type's ``resolve_nodes`` with ``[node_id]``, under the
    ``DjangoNodesField`` override contract. A type that overrides ``resolve_node`` is answered by
    its override instead (spec-032 Decision 3).

    The declared return type is the value the field resolves to, as ``strawberry.field``'s own
    overloads state it, so a consumer's class-body ``node: T | None = DjangoNodeField(T)`` or
    ``node: relay.Node | None = DjangoNodeField()`` type-checks. At run time this returns a
    ``StrawberryField``.
    """
    pinned = _validate_node_target(target_type, field="DjangoNodeField")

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
        _check_typed_match(pinned, resolved, id_, schema)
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
                return resolve_awaitable(
                    result,
                    lambda rows: _check_and_stamp_nodes(resolved, rows, [node_id], info.path)[0],
                )
            return _sync_checked_nodes(resolved, result, [node_id], info.path)[0]
        # A consumer ``resolve_node`` override is called as written. In async context it
        # may return a coroutine Strawberry's executor awaits as a plain-field return
        # (Edge cases "Async end-to-end") - the stamp then rides inside
        # ``resolve_awaitable``. It receives the decoded ``node_id`` string, exactly what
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
            return resolve_awaitable(result, partial(_stamp_node_type, resolved, path=info.path))
        return _stamp_node_type(resolved, result, info.path)

    if pinned is not None:
        setattr(_resolve, NODE_TARGET_MARKER, _NodeTarget("DjangoNodeField", pinned))
    # Strawberry reads the resolver's return annotation when the assignment carries none,
    # and ``Any`` is what keeps the module docstring's "Unexpected type 'typing.Any'" build
    # error for an unannotated assignment.
    _resolve.__annotations__["return"] = Any
    field = factory_field("DjangoNodeField", _resolve, description, deprecation_reason, directives)
    # Appended last: a rejected construction (``utils/directives.py::validated_field_directives``)
    # must not leave a phantom entry behind the finalize-time no-Node-types check.
    _node_fields_declared.append("DjangoNodeField")
    return field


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

    The overloads state the resolved value, as ``strawberry.field``'s own overloads
    do, so a consumer's class-body ``nodes: list[T | None] = DjangoNodesField(T)`` or
    ``nodes: list[relay.Node | None] = DjangoNodesField()`` type-checks.

    Input order is preserved and every position of a repeated id is answered. A hidden, missing
    or uncoercible id is a positional ``null``. A malformed id, an id for a type the executing
    schema does not publish or the annotated item type does not hold, or a wrong-type id under
    the typed form, ANYWHERE, fails the WHOLE field: the ``[Node]!`` non-null nulls the enclosing
    ``data`` (spec-032 Decision 5).

    A consumer ``resolve_nodes`` override returns an input-ordered iterable with one result per
    requested id and ``None`` for a missing row; a raw ``get_queryset().filter(pk__in=node_ids)``
    breaks both rules. A wrong length is a ``ConfigurationError`` naming the type; the order is
    not checked. The async executor also accepts an awaitable of the iterable, which the sync
    executor refuses with ``SyncMisuseError``.
    """
    pinned = _validate_node_target(target_type, field="DjangoNodesField")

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
            _check_typed_match(pinned, resolved, raw_id, schema)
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
    field = factory_field(
        "DjangoNodesField",
        _resolve,
        description,
        deprecation_reason,
        directives,
    )
    _node_fields_declared.append("DjangoNodesField")
    return field
