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
from typing import (
    TYPE_CHECKING,
    Annotated,
    Any,
    NamedTuple,
    TypeVar,
    overload,
)

import strawberry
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
    require_returnable_node,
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
    from collections.abc import Callable, Iterable, Sequence

    from django.db import models
    from strawberry.utils.await_maybe import AwaitableOrValue

    from .types.base import DjangoType
    from .types.relay import _RelayDjangoType

_TargetT = TypeVar("_TargetT")
_ReturnedT = TypeVar("_ReturnedT")
_AnswerT = TypeVar("_AnswerT")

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


def _decode_or_graphql_error(
    info: Info[object, object],
    pinned: type[DjangoType] | None,
    gids: Sequence[str],
) -> list[tuple[type[_RelayDjangoType], str]]:
    """Decode every id of ``gids``, then refuse each decoded type this field cannot return.

    A bad id anywhere precedes every type refusal, and each distinct type is asked once, in the
    order of its first id: the typed form's mismatch, then ``require_returnable_node``. Every
    refusal but the mismatch is ``GLOBALID_INVALID`` (spec-032 Decision 5), and all of them
    precede the id-slot coercion, any consumer hook, read routing and any query, so a hidden or
    missing row of a refused type is refused like a visible one.

    SCOPE IS NARROW: no resolver runs inside this ``try``. ``SyncMisuseError`` subclasses
    ``ConfigurationError``, so a dispatch here would mislabel a sync/async misconfiguration
    ``GLOBALID_INVALID``.
    """
    schema = info.schema
    return_type = require(read_attr(read_attr(info, "_raw_info"), "return_type"), is_type)
    try:
        decoded = [decode_global_id(gid, schema=schema) for gid in gids]
        first_ids: dict[type[_RelayDjangoType], str] = {}
        for gid, (resolved, _) in zip(gids, decoded, strict=True):
            _ = first_ids.setdefault(resolved, gid)
        for resolved, gid in first_ids.items():
            _check_typed_match(pinned, resolved, gid, schema)
            require_returnable_node(schema, return_type, resolved, gid)
    except ConfigurationError as exc:
        raise GraphQLError(
            f"Invalid GlobalID: {exc}",
            extensions=coded_error_extensions(GLOBALID_INVALID_ERROR_CODE),
        ) from exc
    return decoded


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


def _check_and_stamp_nodes(
    resolved_type: type[_RelayDjangoType],
    result: Iterable[object],
    node_ids: Sequence[str],
    path: object,
) -> list[object]:
    """Validate a ``resolve_nodes`` return is 1:1 with ``node_ids``, then route its rows at ``path``.

    Each id takes its type's next row, so a shrunk or duplicate-collapsed return (the obvious
    ``get_queryset().filter(pk__in=node_ids)`` spelling) would answer the wrong id. The rows
    are materialized first, so a generator reaches the length check. A wrong length and a
    non-iterable return are each a named ``ConfigurationError``; a ``TypeError`` raised while
    iterating a generator stays the consumer's own.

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


def _stamp_nodes(
    resolved_type: type[_RelayDjangoType],
    rows: Iterable[object],
    path: object,
) -> list[object]:
    """Route the rows a consumer override returned to the decode-resolved type at ``path``.

    A row of the type's model is shallow-copied before stamping, so the consumer's own instance
    is never routed (spec-032 Decision 4). Any other object is routed itself, if it takes the
    attribute; ``None`` passes through. A Django lazy proxy (an override returning
    ``request.user``) is unwrapped first, so the row it stands for is copied like any other.

    Rows Django built together under a fetch mode that tracks peers (``FETCH_PEERS``) share one
    list of weak references to each other, so a deferred-field or relation load on one loads it
    for all of them in one query. A shallow copy loses that list, so the copies of rows that
    shared one get a fresh list of weak references to those copies, in result order.
    """
    model = model_for(resolved_type)
    # Keyed by the identity of each original peers list, which its row holds alive.
    peer_groups: dict[int, list[weakref.ref[models.Model]]] = {}
    stamped: list[object] = []
    for row in rows:
        node = unwrap_lazy_object(row)
        if isinstance(node, model):
            # A stand-in only claims the class (``Mock(spec=...)``) and has no peers to read.
            peers = model_row_peers(node) if is_real_instance(node, model) else None
            node = copy.copy(node)
            if peers is not None:
                shared = peer_groups.setdefault(id(peers), [])
                shared.append(weakref.ref(node))
                node._state.peers = shared
        route_refetched_row(node, resolved_type, path)
        stamped.append(node)
    return stamped


def _settled(
    resolved_type: type[_RelayDjangoType],
    method: str,
    returned: AwaitableOrValue[_ReturnedT],
    finish: Callable[[_ReturnedT], _AnswerT],
    *,
    is_async: bool,
) -> AwaitableOrValue[_AnswerT]:
    """Return ``finish`` of what the type's ``method`` returned, once awaited if it must be.

    A sync executor closes and refuses an awaitable. A value is answered as a value under either
    mode: a plain schema's ``execute_sync`` inside a running loop reads as async and awaits nothing.
    """
    if is_async and inspect.isawaitable(returned):
        return resolve_awaitable(returned, finish)
    return finish(
        reject_async_in_sync_context(
            returned,
            owner=resolved_type.__name__,
            method=method,
            context="Relay refetch",
            recourse=_SYNC_RESOLVER_RECOURSE,
        ),
    )


def _declared(
    factory: str,
    resolver: Callable[..., object],
    pinned: type[DjangoType] | None,
    description: str | None,
    deprecation_reason: str | None,
    directives: Sequence[object],
) -> object:
    """Build ``factory``'s field over ``resolver``, stamped with its target, and record it."""
    if pinned is not None:
        setattr(resolver, NODE_TARGET_MARKER, _NodeTarget(factory, pinned))
    # Strawberry reads the resolver's return annotation when the assignment carries none,
    # and ``Any`` is what keeps the module docstring's "Unexpected type 'typing.Any'" build
    # error for an unannotated assignment.
    resolver.__annotations__["return"] = Any
    field = factory_field(factory, resolver, description, deprecation_reason, directives)
    # Appended last: a rejected construction (``utils/directives.py::validated_field_directives``)
    # must not leave a phantom entry behind the finalize-time no-Node-types check.
    _node_fields_declared.append(factory)
    return field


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
        [(resolved, node_id)] = _decode_or_graphql_error(info, pinned, [id_])
        single_override = introspection.overrides(resolved, relay.Node, "resolve_node")
        # A consumer override receives the original id after the fallback bind check.
        custom = single_override or not uses_default_resolve_nodes(resolved)
        if custom and _coerce_pk_or_none(resolved, node_id) is None:
            return None
        # Mode first: an async override called before a refusal leaves its coroutine unawaited.
        is_async = async_execution()
        if single_override:
            # Called as written, with the decoded string Strawberry's own ``relay.node()``
            # field passes (``Node.resolve_node(node_id: str)``).
            return _settled(
                resolved,
                "resolve_node",
                resolved.resolve_node(node_id, info=info, required=False),
                lambda node: _stamp_nodes(resolved, [node], info.path)[0],
                is_async=is_async,
            )
        # Strawberry's ``Node.resolve_node`` reads one id as ``resolve_nodes`` and takes
        # a bare ``next(iter(...))``; the field makes that call itself, under the guards
        # ``DjangoNodesField`` applies to it.
        return _settled(
            resolved,
            "resolve_nodes",
            resolved.resolve_nodes(info=info, node_ids=[node_id], required=False),
            lambda rows: _check_and_stamp_nodes(resolved, rows, [node_id], info.path)[0],
            is_async=is_async,
        )

    return _declared(
        "DjangoNodeField",
        _resolve,
        pinned,
        description,
        deprecation_reason,
        directives,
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
        decoded = _decode_or_graphql_error(info, pinned, ids)
        # Default groups coerce on the visibility queryset's alias. For an override,
        # the fallback bind check only leaves null holes. It leaves the submitted id
        # strings intact for Strawberry's ``Node.resolve_nodes`` contract.
        asked: dict[type[_RelayDjangoType], list[int]] = {}
        for position, (resolved, node_id) in enumerate(decoded):
            if (
                uses_default_resolve_nodes(resolved)
                or _coerce_pk_or_none(resolved, node_id) is not None
            ):
                asked.setdefault(resolved, []).append(position)
        answers: list[object] = [None] * len(ids)
        is_async = async_execution()

        def _read(
            resolved: type[_RelayDjangoType],
            positions: list[int],
        ) -> AwaitableOrValue[None]:
            node_ids = [decoded[position][1] for position in positions]

            def _place(rows: Iterable[object]) -> None:
                checked = _check_and_stamp_nodes(resolved, rows, node_ids, info.path)
                for position, row in zip(positions, checked, strict=True):
                    answers[position] = row

            return _settled(
                resolved,
                "resolve_nodes",
                resolved.resolve_nodes(info=info, node_ids=node_ids, required=False),
                _place,
                is_async=is_async,
            )

        if is_async:
            # ONE gathering coroutine; per-call dispatch, as every package field
            # colors its work by the executor driving the call.
            # Sequential awaits, not asyncio.gather - Django async-ORM
            # connection safety, and the spec requires only "a single
            # gathering coroutine".

            async def _gather() -> list[object]:
                for resolved, positions in asked.items():
                    await await_maybe(_read(resolved, positions))
                return answers

            return _gather()
        for resolved, positions in asked.items():
            _ = _read(resolved, positions)
        return answers

    return _declared(
        "DjangoNodesField",
        _resolve,
        pinned,
        description,
        deprecation_reason,
        directives,
    )
