"""``DjangoOptimizerExtension`` - Strawberry schema extension solving N+1 via queryset plans.

Opt-in at schema construction::

    _optimizer = DjangoOptimizerExtension()
    schema = DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: _optimizer],
    )

The extension hooks Strawberry's ``resolve`` middleware. It plans the merged
child selections of each eligible root queryset and applies the plan's
``select_related`` and ``prefetch_related`` paths. Non-root fields skip this
planning step. Subscription resolvers enter their operation scope before
dispatch, including while awaiting an asynchronous result.

Load-bearing rule: when a related field's target ``DjangoType``
defines a non-default ``get_queryset``, generate a
``Prefetch(...)`` keyed on the filtered queryset instead of a
``select_related``. This is the visibility-leak fix from
strawberry-graphql-django #572 / #583. We copy the behaviour, not the
API.

Architecture modeled on ``strawberry_django/optimizer.py`` - same
root-gate pattern, same per-execution state lifecycle, same recursive
type-tracing through graphql-core wrappers.
"""

from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import replace
from typing import TYPE_CHECKING, NamedTuple, TypeVar, cast
from weakref import WeakKeyDictionary

from asgiref.sync import sync_to_async
from django.db import models
from graphql.language import OperationType
from graphql.language.ast import (
    DocumentNode,
    FieldNode,
    FragmentSpreadNode,
    VariableNode,
)
from graphql.language.printer import print_ast
from graphql.pyutils import Path
from graphql.type.definition import (
    GraphQLInterfaceType,
    GraphQLObjectType,
    GraphQLUnionType,
    get_named_type,
)
from graphql.type.schema import GraphQLSchema
from graphql.utilities.separate_operations import separate_operations
from strawberry import Schema
from typing_extensions import override

from django_strawberry_framework.extensions.operation_state import (
    OperationState,
    _OperationBoundExtension,
    operation_is_nested,
)
from django_strawberry_framework.registry import register_subsystem_clear, registry
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    is_awaitable,
    is_dict,
    is_list_or_tuple,
    is_set_or_frozenset,
    is_str,
    optional_instance,
    read_attr,
    require,
    require_instance,
)
from django_strawberry_framework.utils._queryset_private import (
    clone_without_known_related_objects,
    is_scoped_for,
    mark_scoped,
    unshared_lookups,
)
from django_strawberry_framework.utils.connections import (
    CONNECTION_FILTER_KWARG,
    CONNECTION_ORDER_KWARG,
    is_supplied,
    resolve_relay_max_results,
)
from django_strawberry_framework.utils.execution_mode import operation_is_async
from django_strawberry_framework.utils.querysets import (
    is_manager,
    manager_queryset_async,
    normalize_query_source,
)
from django_strawberry_framework.utils.typing import (
    graphql_fields,
    graphql_type_of,
    published_python_name,
    return_type_of,
    strawberry_schema_from_info,
)

from . import logger
from ._context import (
    DST_OPTIMIZER_FK_ID_ELISIONS,
    DST_OPTIMIZER_LOOKUP_PATHS,
    DST_OPTIMIZER_PLAN,
    DST_OPTIMIZER_PLANNED,
    DST_OPTIMIZER_STRICTNESS,
    active_optimizer,
    begin_execution_frame,
    cache_key_parts_memo,
    clear_optimizer_context,
    end_execution_frame,
    execution_plan_memo,
    operation_publishes_to_context,
    optimizer_value,
    publish_planned_windows,
    publish_scoped_relations,
    resolver_read_scope,
    stash_for_optimizer,
)
from .hints import hint_is_skip
from .nested_fetch import NestedConnectionStrategy, StrategySelection, resolve_strategy
from .plans import (
    diff_plan_for_queryset,
    lookups_fill_rows,
    runtime_path_from_info,
    seals_consumer_prefetch,
    supplied_rows,
)
from .selections import (
    ast_child_selections,
    ast_to_converted_selections,
    coerced_variable_values,
    connection_node_children,
    named_children,
    node_children_with_runtime_prefix,
    response_key,
)
from .walker import plan_optimizations

if TYPE_CHECKING:
    from collections.abc import Iterable
    from collections.abc import Set as AbstractSet
    from types import SimpleNamespace
    from typing import TypeAlias

    from graphql.language.ast import (
        DirectiveNode,
        FragmentDefinitionNode,
        Node,
        OperationDefinitionNode,
    )
    from graphql.type.definition import GraphQLResolveInfo, GraphQLType
    from strawberry.types.execution import ExecutionContext
    from strawberry.types.nodes import Selection

    from django_strawberry_framework.types.base import DjangoType
    from django_strawberry_framework.types.definition import DjangoTypeDefinition
    from django_strawberry_framework.utils.typing import EitherInfo

    from ._context import FrozenVariableValue, PlanCacheKey
    from .plans import OptimizationPlan
    from .selections import ConvertedSelection

    #: One ``_doc_key_cache`` key: source body, operation name, both wire-name sets.
    _DocCacheKey: TypeAlias = tuple[str, str | None, frozenset[str], frozenset[str]]
    #: One ``_doc_key_cache`` entry: document key, variable names, sidecar variable names.
    _DocCacheEntry: TypeAlias = tuple[str, frozenset[str], frozenset[str]]

_M = TypeVar("_M", bound=models.Model)

_MAX_PLAN_CACHE_SIZE = 256

#: The strictness vocabulary ``DjangoOptimizerExtension`` accepts, keyed by name so a
#: match answers with the module's own constant and the validator and the rejection
#: message cannot drift apart.
_STRICTNESS_MODES = {mode: mode for mode in ("off", "warn", "raise")}


# The Python names of the Relay pagination arguments whose variable-supplied
# values must key the plan cache when they appear on a NON-ROOT field node (the
# planner bakes those resolved values into windowed prefetch querysets, so two
# requests differing only in a nested ``first: $n`` value need distinct cached
# plans -- spec-033 Decision 7). The document names them by the wire names the
# executing schema published them under (``_SchemaCacheRecord.pagination_wire_names``). Single
# source of truth for the family; a future ``search:`` extension
# would extend it here, not re-spell it inline.
_PAGINATION_PARAMETERS = frozenset(
    {
        "first",
        "last",
        "before",
        "after",
    },
)


class _SchemaCacheRecord(NamedTuple):
    """What the plan cache reads off one executable schema, built once per schema."""

    #: A fresh ``object()`` naming the schema in every plan-cache key. A plan bakes
    #: values the schema decides (its ``relay_max_results`` and resource-policy page
    #: caps, its published names), so one optimizer instance serving two schemas
    #: must never hand one schema's plan to the other. Neither ``id(schema)``
    #: (reused once the schema is collected) nor the schema itself (a strong
    #: reference from a long-lived cache would pin it).
    token: object
    #: Every wire name the schema publishes a pagination argument under.
    pagination_wire_names: frozenset[str]
    #: Every wire name the schema publishes a sidecar argument under.
    sidecar_wire_names: frozenset[str]


#: ``{executable schema: its _SchemaCacheRecord}``, built once per schema and
#: dropped with it. Keyed per schema because one document can be executed against
#: schemas whose ``NameConverter`` spells the arguments differently, and because
#: one optimizer instance can serve several schemas.
_schema_cache_records: "WeakKeyDictionary[GraphQLSchema, _SchemaCacheRecord]" = WeakKeyDictionary()


def _schema_cache_record(schema: "GraphQLSchema") -> _SchemaCacheRecord:
    """Return ``schema``'s plan-cache record, building it on first sight.

    The pagination and sidecar wire names are read back off the published field
    maps: an argument whose declaration's Python name (``published_python_name``)
    is one of ``_PAGINATION_PARAMETERS`` or a sidecar's (``filter`` / ``order_by``) gives
    the name a client sends it under, so a converter renaming ``first`` keys the
    renamed variable and a converter swapping ``first`` and ``last`` keys both.
    Each set spans every field, which keeps the collection a superset by name
    (spec-033 Decision 7). Memoized for
    the schema's lifetime, so the schema's token stays the same across its
    operations.
    """
    memoized = _schema_cache_records.get(schema)
    if memoized is not None:
        return memoized
    published = [
        (wire_name, published_python_name(argument))
        for named_type in schema.type_map.values()
        if isinstance(named_type, (GraphQLObjectType, GraphQLInterfaceType))
        for field in graphql_fields(named_type).values()
        for wire_name, argument in field.args.items()
    ]
    # ``setdefault`` publishes the first record built for ``schema``: two threads
    # meeting a new schema at once both answer with one token.
    return _schema_cache_records.setdefault(
        schema,
        _SchemaCacheRecord(
            token=object(),
            pagination_wire_names=frozenset(
                wire for wire, python in published if python in _PAGINATION_PARAMETERS
            ),
            sidecar_wire_names=frozenset(
                wire
                for wire, python in published
                if python in (CONNECTION_FILTER_KWARG, CONNECTION_ORDER_KWARG)
            ),
        ),
    )


__all__ = (
    "CacheInfo",
    "DjangoOptimizerExtension",
    "apply_connection_optimization",
    "apply_connection_optimization_async",
)


def _walk_cache_relevant_vars(
    node: "Node",
    fragments: "Mapping[str, FragmentDefinitionNode]",
    visited_fragments: "set[tuple[str, int]]",
    depth: int,
    names: set[str],
    sidecar_names: set[str],
    pagination_wire_names: frozenset[str],
    sidecar_wire_names: frozenset[str],
) -> None:
    """Collect the cache-relevant variable families into ``names`` / ``sidecar_names`` in one walk.

    One descent collects three families on different axes:

    * **Directive variables** - ``@skip`` / ``@include`` variable references on
      EVERY node, independent of depth.
    * **Nested pagination variables** - variable references under an argument
      named one of ``pagination_wire_names`` (the wire names the executing
      schema publishes ``first`` / ``last`` / ``before`` / ``after`` under,
      ``_SchemaCacheRecord.pagination_wire_names``) only when the current node
      is a ``FieldNode`` at response-path depth >= 1 (root-field pagination stays out: a root
      connection's slicing happens post-plan in ``ConnectionExtension`` and plan
      content is invariant in those, so hashing them would fragment the cache
      across every page of a pagination loop).
    * **Nested sidecar variables** - into ``sidecar_names``, a variable that IS a
      ``sidecar_wire_names`` argument's value on a ``FieldNode`` at depth >= 1: the
      planner reads only whether sidecar input is supplied
      (``utils/connections.py::has_connection_sidecar_kwargs``), so that alone keys;
      a plan whose repeated response key carries differing sidecar text, one
      reading a variable, is not cached (spec-033 Decision 6).

    Depth increments only when descending into a **field** node's selection set;
    descending into a resolved fragment definition keeps the SPREAD-SITE depth (a
    fragment is a transparent wrapper at its spread site -- spec-033 Decision 7's "depth at
    the spread SITE, not raw fragment-definition nesting"), so a spread at the
    root contributes root-depth fields and a spread inside a nested node
    contributes nested-depth fields. The cycle guard keys ``visited_fragments``
    on ``(fragment_name, spread-site depth)`` so a fragment spread twice at the
    SAME depth is walked once, while the SAME fragment spread at two DIFFERENT
    depths is walked once per depth: pagination collection is depth-sensitive, so
    a name-only guard would let the first-visited spread site (e.g. a root spread,
    where pagination is excluded) suppress a later nested spread of the same
    fragment and silently drop its nested pagination variable from the cache key
    -- a correctness bug (spec-033 Decision 7: "under-collection serves wrong data").
    Termination still holds: graphql-core rejects fragment cycles before the
    optimizer runs, and a defensive cycle that does not cross a field node keeps
    depth constant, so ``(name, depth)`` repeats and the descent stops.

    One walker for all three families rather than a directive walker and a
    pagination / sidecar walker: the collection RULES differ but the
    child-traversal, fragment-spread descent, and cycle-guard plumbing are
    identical, and keeping them apart would risk a future fragment-depth or cycle
    fix landing on only one path.
    """
    # Directive variables: collected on every node, depth-independent. Only a variable
    # inside ``@skip`` / ``@include`` changes the selection tree.
    directives: Iterable[DirectiveNode] = getattr(node, "directives", ()) or ()
    for directive in directives:
        if directive.name.value in ("skip", "include"):
            for arg in directive.arguments or ():
                if isinstance(arg.value, VariableNode):
                    names.add(arg.value.name.value)
    # Nested pagination and sidecar variables: only on a field node at depth >= 1.
    if depth >= 1 and isinstance(node, FieldNode):
        for arg in node.arguments or ():
            if not isinstance(arg.value, VariableNode):
                continue
            if arg.name.value in pagination_wire_names:
                names.add(arg.value.name.value)
            elif arg.name.value in sidecar_wire_names:
                sidecar_names.add(arg.value.name.value)
    # A field node deepens the response path for its children; a fragment
    # wrapper does not, so its body inherits the field node's depth here.
    child_depth = depth + 1 if isinstance(node, FieldNode) else depth
    for child in ast_child_selections(node):
        # A spread's fragment is walked once per ``(name, spread-site depth)``, so an earlier
        # root-depth spread cannot drop nested pagination variables (spec-033 Decision 7).
        frag_def = None
        if isinstance(child, FragmentSpreadNode):
            visit_key = (child.name.value, child_depth)
            if visit_key not in visited_fragments:
                visited_fragments.add(visit_key)
                frag_def = fragments[child.name.value]
        # The child is walked for its own directives (a spread node has no ``selection_set``);
        # the fragment it names is walked at the spread-site depth.
        for target in (child, frag_def):
            if target is not None:
                _walk_cache_relevant_vars(
                    target,
                    fragments,
                    visited_fragments,
                    child_depth,
                    names,
                    sidecar_names,
                    pagination_wire_names,
                    sidecar_wire_names,
                )


def _collect_cache_relevant_var_names(
    operation: "OperationDefinitionNode",
    fragments: "Mapping[str, FragmentDefinitionNode]",
    pagination_wire_names: frozenset[str],
    sidecar_wire_names: frozenset[str],
) -> tuple[frozenset[str], frozenset[str]]:
    """Collect the variable names used by the plan cache in one AST traversal.

    Variable values contribute through the ``if`` argument of ``@skip`` and
    ``@include`` or through a published pagination argument on a non-root
    field. A direct variable in a published non-root sidecar argument
    contributes only whether its resolved value is active. Missing values,
    ``None`` and Strawberry ``UNSET`` are inactive. A non-null GraphQL variable
    default is active. The collector walks the operation and its reachable
    fragments under the executing schema's wire names. ``_doc_cache_entry``
    memoizes both name sets beside the printed key.
    """
    names: set[str] = set()
    sidecar_names: set[str] = set()
    _walk_cache_relevant_vars(
        operation,
        fragments,
        set(),
        0,
        names,
        sidecar_names,
        pagination_wire_names,
        sidecar_wire_names,
    )
    return frozenset(names), frozenset(sidecar_names)


def _hashable_variable_value(value: object) -> "FrozenVariableValue":
    """Return a hashable cache identity for one variable value.

    ``_build_cache_key`` stores cache-relevant ``(name, value)`` pairs in a
    ``frozenset``. GraphQL lists and input objects arrive as unhashable builtin
    containers, and a custom scalar parser may return any Python value; the
    nested-pagination collector over-collects by argument name, so a plain
    nested field such as ``logs(after: $values)`` can put any input type on
    this cache boundary.

    Builtin ``dict`` / ``set`` / ``frozenset`` / ``list`` / ``tuple`` values are
    frozen member by member; any other hashable value keys as itself. Every
    identity is tagged with its value's type, so ``1`` and ``True``, or a list
    and a tuple, never share a key, and unordered containers stay deterministic
    through their frozen members. A value of an unhashable class keys as a fresh
    opaque token: that request misses the cross-request plan cache.
    """
    value_type_id = id(type(value))
    if is_dict(value):
        return (
            "mapping",
            value_type_id,
            frozenset(
                (_hashable_variable_value(key), _hashable_variable_value(item))
                for key, item in value.items()
            ),
        )
    if is_set_or_frozenset(value):
        return ("set", value_type_id, frozenset(map(_hashable_variable_value, value)))
    if is_list_or_tuple(value):
        return ("sequence", value_type_id, tuple(map(_hashable_variable_value, value)))
    try:
        _ = hash(value)
    except TypeError:
        return ("opaque", value_type_id, object())
    return ("scalar", value_type_id, value)


def _print_operation_with_reachable_fragments(
    operation: "OperationDefinitionNode",
    fragments: "Mapping[str, FragmentDefinitionNode]",
) -> str:
    """Render the plan-cache document key.

    Prints the operation together with every fragment definition reachable
    from it, as graphql-core's ``separate_operations`` selects them (document
    order). This is the load-bearing distinction from a bare
    ``print_ast(operation)``: two operations with identical bodies but
    different reachable fragment bodies render to different strings, so they
    never share a cached plan built for the wrong fragment shape, while an
    unreachable fragment leaves the key unchanged.
    """
    (separated,) = separate_operations(
        DocumentNode(definitions=(operation, *fragments.values())),
    ).values()
    return print_ast(separated)


_MAX_DOC_KEY_CACHE_SIZE = 256


class _DocCacheRecord(NamedTuple):
    """One candidate's executed AST and the memoized values derived from it."""

    operation: "OperationDefinitionNode"
    fragments: "tuple[tuple[str, FragmentDefinitionNode], ...]"
    entry: "_DocCacheEntry"


# Source text, operation name, and the schema's wire names select a candidate.
# The candidate is usable only when graphql-core's actual ASTs compare equal.
# Parser extensions can transform the AST while retaining source locations.
_doc_key_cache: "OrderedDict[_DocCacheKey, _DocCacheRecord]" = OrderedDict()


def clear_document_key_cache() -> None:
    """Empty the cross-request document-key memo shared by every extension instance.

    Registered with ``registry.clear()`` so a registry-clearing test also drops
    it. Correctness-neutral like the memo itself: the next request per document
    recomputes its key and variable-name set.
    """
    _doc_key_cache.clear()


register_subsystem_clear(clear_document_key_cache, owner="optimizer.document_key_cache")


def _doc_cache_entry(
    operation: "OperationDefinitionNode",
    fragments: "Mapping[str, FragmentDefinitionNode]",
    pagination_wire_names: frozenset[str],
    sidecar_wire_names: frozenset[str],
) -> "_DocCacheEntry":
    """Memoize the selected printed document and its two variable-name sets.

    For located operations, the raw source, operation name and published
    wire names identify a candidate. Reuse requires matching graphql-core
    operation and ordered fragment nodes. Including the fragment mapping's
    keys preserves the collector's lookup inputs. An operation without a
    location computes the entry directly. The plan cache still keys it by
    the printed operation and its reachable fragments.
    """
    name = operation.name.value if operation.name is not None else None
    loc = operation.loc
    key = (
        None
        if loc is None
        else (
            loc.source.body,
            name,
            pagination_wire_names,
            sidecar_wire_names,
        )
    )
    fragment_items = tuple(fragments.items()) if key is not None else ()
    if (
        key is not None
        and (cached := _doc_key_cache.get(key)) is not None
        and cached.operation == operation
        and cached.fragments == fragment_items
    ):
        with suppress(KeyError):
            _doc_key_cache.move_to_end(key)
        return cached.entry
    entry = (
        _print_operation_with_reachable_fragments(operation, fragments),
        *_collect_cache_relevant_var_names(
            operation,
            fragments,
            pagination_wire_names,
            sidecar_wire_names,
        ),
    )
    if key is None:
        return entry
    _doc_key_cache[key] = _DocCacheRecord(operation, fragment_items, entry)
    if len(_doc_key_cache) > _MAX_DOC_KEY_CACHE_SIZE:
        with suppress(KeyError):
            _ = _doc_key_cache.popitem(last=False)
    return entry


SelectionExtractor = Callable[
    [list["Selection"], "GraphQLResolveInfo[object]"],
    Sequence["ConvertedSelection"],
]


def _root_child_selections(
    selections: "list[Selection]",
    _info: "GraphQLResolveInfo[object]",
) -> "list[Selection]":
    """Flatten children from every converted root field node.

    GraphQL merges repeated root fields with the same response key
    into one resolver call but exposes every contributing ``FieldNode``
    in ``info.field_nodes``. After ``convert_selections``, the returned
    list has one entry per field node, and the walker needs the union
    of their children. Reading only ``selections[0].selections`` would
    drop relations selected by the second node, so
    ``{ allItems { name } allItems { category { name } } }`` would
    skip planning ``category``. The walker's existing alias merging
    (``_merge_aliased_selections``) deduplicates within the flattened
    list, so the order in which we flatten does not matter for plan
    correctness.
    """
    return [child for selection in selections for child in selection.selections]


def _connection_node_child_selections(
    selections: "list[Selection]",
    info: "GraphQLResolveInfo[object]",
) -> "list[SimpleNamespace]":
    """Return node-level selections from a Relay connection wrapper.

    Connection resolvers optimize the pre-slice node queryset, so the ORM walker
    must see the same child selection list it would receive for a list field over
    the node type. The GraphQL runtime path still includes ``edges`` and
    ``node``, though, so node children carry selection-specific prefixes for
    strictness and FK-id-elision resolver keys. The edges->node composition itself
    lives in ``selections.connection_node_children`` (shared with nested planning);
    this extractor only supplies the root response path from ``info``.
    """
    root_path = runtime_path_from_info(info)
    return [
        child
        for connection_selection in selections
        for child in connection_node_children(connection_selection, runtime_prefixes=(root_path,))
    ]


def mutation_payload_child_selections(slot: str) -> SelectionExtractor:
    """Build a selection extractor for a mutation payload's object slot (spec-036 Decision 9).

    A mutation field returns ``<field> { <slot> { ...children } errors { ... } }``
    where ``<slot>`` is ``node`` (Relay-Node target) or ``result`` (non-Node). The
    post-write re-fetch must plan the SAME child-selection list a list field over
    the node type would, so the walker sees the response selection rooted at the
    node type - exactly the connection extractor's job, but navigating one
    ``<slot>`` level instead of ``edges { node }``. Returns a closure over ``slot``
    so the resolver passes ``mutation_payload_child_selections(slot)`` to
    ``apply_connection_optimization``.
    """

    def _extract(
        selections: "list[Selection]",
        info: "GraphQLResolveInfo[object]",
    ) -> "list[SimpleNamespace]":
        root_path = runtime_path_from_info(info)
        return [
            child
            for field_selection in selections
            for selected in named_children(field_selection, slot)
            for child in node_children_with_runtime_prefix(
                selected,
                runtime_prefixes=((*root_path, response_key(selected)),),
            )
        ]

    return _extract


class CacheInfo(NamedTuple):
    """Plan-cache statistics (hits, misses, current size)."""

    hits: int
    misses: int
    size: int


def _collect_schema_reachable_types(schema: object) -> "set[type[DjangoType]]":
    """Return the set of ``DjangoType`` classes reachable from the schema's root types.

    Traverses from ``query_type``, ``mutation_type``, and
    ``subscription_type`` through their field return types recursively,
    descending into object fields, union members, and the concrete
    implementations of any interface type encountered (so a
    ``DjangoType`` reachable only via an interface-typed root field -
    e.g. ``relay.Node`` implementers - still participates in the
    ``check_schema`` audit).  Only types reachable from a root
    operation are included; orphan types passed via ``types=[]`` at
    schema construction are excluded to avoid false-positive audit
    warnings.
    """
    reachable: set[type[DjangoType]] = set()
    strawberry_schema = require_instance(schema, Schema)
    # Strawberry's ``Schema.__init__`` stores the graphql-core schema it builds at
    # ``_schema``.
    gql_schema = require_instance(read_attr(strawberry_schema, "_schema"), GraphQLSchema)
    visited_type_names: set[str] = set()

    def _walk_gql_type(gql_type: "GraphQLType") -> None:
        """Recursively collect DjangoType origins from a graphql-core type."""
        named = get_named_type(gql_type)
        type_name = named.name
        if type_name in visited_type_names:
            return
        visited_type_names.add(type_name)
        # Check if this type is a DjangoType.
        definition = strawberry_schema.get_type_by_name(type_name)
        if definition is not None:
            registered = registry.get_definition(read_attr(definition, "origin", None))
            if registered is not None:
                reachable.add(registered.origin)
        # Recurse into fields; an output walk reaches no input object type.
        if isinstance(named, (GraphQLObjectType, GraphQLInterfaceType)):
            for field_obj in graphql_fields(named).values():
                _walk_gql_type(graphql_type_of(field_obj))

        # Recurse into a union's members and an interface's implementations, so a
        # ``DjangoType`` reachable only via an abstract-typed root field (e.g. a
        # ``relay.Node`` implementer) still participates in the audit.
        if isinstance(named, (GraphQLUnionType, GraphQLInterfaceType)):
            for possible_type in gql_schema.get_possible_types(named):
                _walk_gql_type(possible_type)

    for root_type in (
        gql_schema.query_type,
        gql_schema.mutation_type,
        gql_schema.subscription_type,
    ):
        if root_type is not None:
            _walk_gql_type(root_type)
    return reachable


def _resolve_model_from_return_type(
    info: "GraphQLResolveInfo[object]",
) -> "DjangoTypeDefinition | None":
    """Trace ``info.return_type`` through graphql-core wrappers to its ``DjangoTypeDefinition``.

    graphql-core wraps resolver return types in layers of
    ``GraphQLNonNull`` and ``GraphQLList``. This function reads the named
    type under them through graphql-core's ``get_named_type``, then looks
    up the corresponding Strawberry type definition via the schema by its
    name and reverse-maps to the registered definition, whose ``origin``
    feeds plan-cache identity and whose ``model`` feeds the walker.

    Returns ``None`` when any step fails (non-object leaf, missing
    schema backref, missing schema type, unregistered origin). The
    caller treats ``None`` as "nothing to optimize" and passes the
    queryset through unchanged.
    """
    type_name = get_named_type(return_type_of(info)).name
    strawberry_schema = strawberry_schema_from_info(info)
    if strawberry_schema is None:
        return None
    definition = strawberry_schema.get_type_by_name(type_name)
    if definition is None:
        return None
    return registry.get_definition(read_attr(definition, "origin", None))


class _OptimizerOperationState(OperationState):
    """One operation's optimizer state, for the extension answering it.

    ``stashes`` is this operation's own plan / elision / planned-relation /
    lookup-path / strictness store. The request context object is shared - a
    resolver may hand its own ``info.context`` to an inner execution - and the
    inner operation's start-of-execution clear would otherwise erase values the
    outer one is still resolving against.
    """

    __slots__: tuple[str, ...] = ("stashes",)

    def __init__(self, execution_context: "ExecutionContext") -> None:
        super().__init__(execution_context)
        self.stashes: dict[str, object] = {}


class DjangoOptimizerExtension(_OperationBoundExtension[_OptimizerOperationState]):
    """Strawberry schema extension that optimizes Django querysets per request.

    Pass a module-level singleton wrapped in a factory - that preserves
    the instance-bound plan cache (Strawberry runs the callable per
    request and gets the same instance back) and emits no deprecation
    warning (the entry is a callable, not an instance)::

        _optimizer = DjangoOptimizerExtension()
        schema = DjangoSchema(
            query=Query,
            config=strawberry_config(),
            extensions=[lambda: _optimizer],  # singleton wrapped in a factory
        )

    The plan cache is correctness-safe under concurrent / async access
    (a missed insert or a double-evict only reduces hit rate; it cannot
    return wrong data), but the hit-rate and counter introspection
    exposed via ``cache_info()`` is best-effort - see ``cache_info``
    for the full caveat.

    Hooks:

    - ``on_execute`` - opens the execution frame that marks the optimizer
      as active for the operation's lifetime, and closes it at the end.
    - ``resolve`` - dispatches the resolver, entering the operation scope
      for subscription fields. It plans the merged child selections for each
      eligible root queryset using the model from the graphql-core return type.

    Resolver-shape contract: a root resolver that returns a Django
    ``Manager`` (e.g. ``Model.objects`` shorthand) is coerced to a
    ``QuerySet`` via ``.all()`` (in a worker under the asynchronous executor)
    before the ``isinstance(QuerySet)`` gate in ``_optimize``, so the optimizer
    is applied uniformly whether the consumer wrote ``Model.objects`` or
    ``Model.objects.all()``.

    ``strictness`` is always the vocabulary's own plain ``str`` (``"off"`` /
    ``"warn"`` / ``"raise"``), whatever ``str`` subclass spelled it at
    construction, so every per-request comparison is the package's and never
    the caller's.
    """

    def __init__(
        self,
        strictness: str = "off",
        *,
        execution_context: "ExecutionContext | None" = None,
        nested_connection_strategy: StrategySelection | None = None,
    ) -> None:
        """Set the N+1 ``strictness`` and the nested-connection strategy for this instance."""
        # Strawberry assigns ``extension.execution_context`` once per
        # operation. The documented singleton-factory form returns this SAME
        # extension instance to concurrent and to NESTED operations, so the
        # engine's assignment is taken as a handoff and this operation's context
        # is read from the state the package runner binds
        # (``extensions/operation_state.py``); the plan cache below remains
        # intentionally instance-shared.
        super().__init__()
        # ``execution_context`` stays accepted for direct-construction
        # compatibility only: at the ``strawberry-graphql>=0.328.0`` floor the
        # engine invokes class/factory entries in ``extensions=[...]`` with
        # ZERO arguments and assigns ``extension.execution_context`` afterward,
        # so Strawberry itself never passes this keyword (spec-044 Decision 6
        # migration notes). Unknown consumer kwargs still raise ``TypeError``
        # at construction so typos (``strict=True``) surface at the call site
        # rather than being silently absorbed.
        self.execution_context: ExecutionContext | None = execution_context
        # The stored mode is the vocabulary's own constant, never the candidate.
        # Whether the candidate is a ``str`` is asked of its real type
        # (``utils/_narrowing.py::is_str``), so a ``__class__`` property can
        # neither claim ``str`` nor raise.
        accepted_strictness = _STRICTNESS_MODES.get(strictness) if is_str(strictness) else None
        if accepted_strictness is None:
            msg = f"strictness must be 'off', 'warn', or 'raise', got {strictness!r}"
            raise ValueError(msg)
        # Construction fixes the extension's default strategy. ``None`` reads
        # ``NESTED_CONNECTION_STRATEGY``, with windowed as the built-in default.
        # One cached plan can use this default alongside schema-static field
        # overrides. An auto-planned lateral wrapper chooses its SQL at fetch
        # time using the effective database alias (``optimizer/nested_fetch.py``).
        # Unknown names raise ``ConfigurationError`` at construction.
        self.strictness: str = accepted_strictness
        self.nested_connection_strategy: NestedConnectionStrategy = resolve_strategy(
            nested_connection_strategy,
        )
        self._plan_cache: OrderedDict[PlanCacheKey, OptimizationPlan] = OrderedDict()
        self._cache_hits: int = 0
        self._cache_misses: int = 0

    @override
    def _new_operation_state(
        self,
        execution_context: "ExecutionContext",
    ) -> _OptimizerOperationState:
        """Build this operation's optimizer state."""
        return _OptimizerOperationState(execution_context)

    def cache_info(self) -> CacheInfo:
        """Return plan-cache statistics (hits, misses, current size).

        The extension instance is shared across requests, and the plan
        cache and counters are mutated without a lock. Under concurrent
        or async access the hit/miss counters and the reported ``size``
        are best-effort: two threads racing ``+= 1`` can drop a count,
        and two concurrent inserts at the eviction threshold can evict
        twice. The cache itself is correctness-neutral - a missed insert
        or a double-evict only reduces hit rate; it cannot return wrong
        data.
        """
        return CacheInfo(
            hits=self._cache_hits,
            misses=self._cache_misses,
            size=len(self._plan_cache),
        )

    def cache_clear(self) -> None:
        """Empty this instance's plan cache and zero its hit and miss counters.

        The next request per selection shape builds its plan again. The
        module-level document-key memo is shared across instances and stays
        warm; ``clear_document_key_cache`` empties it. Safe beside concurrent
        requests for the reason ``cache_info`` gives: a request racing the
        clear only loses a hit or a count, never gets a wrong plan.
        """
        self._plan_cache.clear()
        self._cache_hits = 0
        self._cache_misses = 0

    @override
    def on_execute(self) -> Iterator[None]:
        """Open this execution's frame, and close it however the operation ends.

        One frame carries everything the execution publishes to itself - this
        instance, its nested-fetch strategy and strictness, the stash store, the
        planned-relation keys and the three per-execution memos - because all of
        them end together (``_context.py::_ExecutionFrame``).
        """
        # ``execution_context.context`` is the same object resolvers see as
        # ``info.context`` (Strawberry wires both to ``context_value``), and it
        # is ``None`` for a direct caller that invokes ``on_execute`` outside
        # any operation.
        state = self._operation_state()
        execution_context: ExecutionContext | None = self.execution_context
        # This operation's own store for every optimizer stash. What the package
        # reads back is here, so an operation running inside another one can
        # neither erase nor answer for the outer operation's plan; the request's
        # own operation publishes there as well, as introspection. Which one
        # this is comes from the runner that owns the operation rather than from
        # where in the hook order the store is opened - an operation started
        # from a consumer extension's teardown begins after the outer
        # optimizer's frame was closed and is still inside the outer request.
        frame = begin_execution_frame(
            {} if state is None else state.stashes,
            nested=operation_is_nested(),
            optimizer=self,
            strategy=self.nested_connection_strategy,
            strictness=self.strictness,
        )
        # Drop any optimizer stashes left on a reused ``context_value`` before
        # this operation publishes, and only for the operation that object
        # describes. Without it, sequential ``execute_sync`` calls sharing one
        # context object would show a consumer reading the published plan off
        # their request a prior operation's FK-id elisions and planned-resolver
        # keys; the package's own reads answer from ``frame`` and never see them.
        if operation_publishes_to_context():
            clear_optimizer_context(getattr(execution_context, "context", None))
        try:
            yield
        finally:
            end_execution_frame(frame)

    @override
    def resolve(
        self,
        _next: Callable[..., object],
        root: object,
        info: "GraphQLResolveInfo[object]",
        *args: object,
        **kwargs: object,
    ) -> object:
        """Dispatch the resolver and plan eligible root querysets.

        Only root-level resolvers enter ordinary planning. Each eligible
        root queryset gets one plan for its merged selections. Subscription
        fields enter their operation scope for resolver dispatch and for any
        await of the result.

        Under either synchronous or asynchronous resolvers, the async
        executor applies the same boundary: it builds a missing plan off
        the event loop and applies a reused plan there if consumer-prefetch
        reconciliation calls a target hook. Other reused plans apply on the
        event loop. The hook returns the planned queryset unevaluated, so
        async list completion fetches its rows separately.
        """
        if info.operation.operation is not OperationType.SUBSCRIPTION:
            return self._resolve(_next, root, info, *args, **kwargs)
        state = self._operation_state()
        stashes = {} if state is None else state.stashes
        nested = operation_is_nested()
        with resolver_read_scope(stashes, self.strictness, nested=nested):
            # graphql-core calls the source subscriber directly; middleware sees
            # the root only when executing an emitted event. Each event must
            # declare its own planned keys, even when its root is materialized.
            if read_attr(info.path, "prev") is None:
                stashes.clear()
                if operation_publishes_to_context():
                    clear_optimizer_context(info.context)
            result = self._resolve(_next, root, info, *args, **kwargs)
        if is_awaitable(result):

            async def _await_scoped() -> object:
                with resolver_read_scope(stashes, self.strictness, nested=nested):
                    return await result

            return _await_scoped()
        return result

    def _resolve(
        self,
        _next: Callable[..., object],
        root: object,
        info: "GraphQLResolveInfo[object]",
        *args: object,
        **kwargs: object,
    ) -> object:
        """Resolve a field and optimize a root queryset, in its read scope.

        Under the asynchronous executor a root ``Manager``, returned or awaited, is
        coerced in a worker (``utils/querysets.py::manager_queryset_async``) before
        ``_needs_sync_boundary`` asks about it.
        """
        result = _next(root, info, *args, **kwargs)
        if read_attr(info.path, "prev") is not None:
            return result
        if operation_is_async() and is_manager(result):
            # Its ``all()`` can query, so it is coerced in a worker first.
            result = manager_queryset_async(result)
        if is_awaitable(result):

            async def _async_optimize() -> object:
                value = await manager_queryset_async(await result)
                if self._needs_sync_boundary(value, info):
                    return await sync_to_async(self._optimize)(value, info)
                return self._optimize(value, info)

            return _async_optimize()
        if operation_is_async() and self._needs_sync_boundary(result, info):
            return sync_to_async(self._optimize)(result, info)
        return self._optimize(result, info)

    def _optimize(self, result: object, info: "GraphQLResolveInfo[object]") -> object:
        """Apply the selection-tree walker's plan to a root-level ``QuerySet`` (middleware path).

        Steps:

        1. ``Manager`` results are coerced via ``.all()`` so a resolver
           returning ``Model.objects`` (the Django shorthand) is
           optimized instead of being silently passed through. The
           manager's ``.all()`` returns a fresh unevaluated ``QuerySet``;
           no rows are fetched at this step. Under the asynchronous executor
           ``_resolve`` coerces it in a worker first, since a related manager's
           ``all()`` can reload a deferred key.
        2. Non-``QuerySet`` results pass through unchanged.

           Steps 1-2 are the shared ``utils/querysets.py::normalize_query_source``
           contract - the same Manager-coercion + is-queryset decision the
           list / connection field consumer paths use, so the middleware never
           decides it independently.
        3. An already-evaluated queryset (``_result_cache`` populated) is
           returned unchanged (``spec-035`` Decision 3). The consumer's
           root resolver already ran the SQL (a ``len(qs)`` guard, a
           ``bool(qs)`` branch, a loop logging rows); past this point
           :meth:`apply_to` clones the queryset to attach ``.only()`` /
           ``select_related``, and a clone of an evaluated queryset silently
           re-executes that SQL - a doubled query invisible to the consumer.
           This extends queryset diffing's "respect what the consumer already did" posture
           from optimization state to execution state.
        4. Trace the graphql-core return type to its registered ``DjangoTypeDefinition``.
        5. Delegate the plan-build-and-apply tail to :meth:`apply_to`, passing
           the resolved ``origin`` / ``model`` explicitly - the SAME helper
           the connection field's ``apply_connection_optimization`` calls, so
           the two share one plan-application implementation (spec-030 Decision 11).
           The middleware path is behavior-identical: ``_optimize`` only adds
           the return-type resolution the connection field does NOT need
           (the connection field's return type is the connection type, not the
           node type). A combined queryset passes through ``apply_to``
           unplanned.

        """
        normalized = normalize_query_source(result)
        if normalized[1] is False:
            return normalized[0]
        inner_result = normalized[0]
        # spec-035 Decision 3: a consumer-evaluated root queryset passes
        # through unchanged. Placement is load-bearing in both directions - it
        # sits AFTER the Manager coercion (a coerced ``.all()`` is always a
        # fresh unevaluated queryset, so a ``Model.objects``-returning resolver
        # still optimizes) and BEFORE the return-type resolution / ``apply_to``
        # clone (which would re-execute the SQL). ``is not None`` is the exact,
        # allocation-free signal upstream uses: ``_result_cache`` is ``None``
        # until evaluated and a (possibly empty) list after, so truthiness would
        # mis-handle an evaluated-but-empty queryset. The gate above proves a
        # queryset (``normalize_query_source`` narrows here), and Django's
        # ``QuerySet.__init__`` always sets the slot, so the typed read is
        # exact - a non-queryset returns at the gate and never reaches this line.
        if inner_result._result_cache is not None:
            return inner_result
        resolved = _resolve_model_from_return_type(info)
        if resolved is None:
            logger.debug(
                "Optimizer: return type for %s has no registered DjangoType; "
                "passing queryset through unchanged.",
                info.field_name,
            )
            return inner_result
        # Trusted, not checked: the root queryset's rows are planned as model instances
        # (a ``values()`` root is not refused before ``apply_to``).
        root_queryset = cast("models.QuerySet[models.Model]", inner_result)
        return self.apply_to(resolved.origin, resolved.model, root_queryset, info)

    def _needs_sync_boundary(self, result: object, info: "GraphQLResolveInfo[object]") -> bool:
        """Whether root planning or reconciliation needs to leave the event loop.

        Only the asynchronous executor asks, and ``_resolve`` has already coerced a
        ``Manager`` in a worker (``utils/querysets.py::manager_queryset_async``), so
        the gate skips anything that is not a ``QuerySet`` and an evaluated queryset.
        An eligible root crosses the boundary when the walker must build a plan or
        when applying a reused plan seals a matching consumer prefetch through the
        target's ``get_queryset``. Reuse without that reconciliation remains on the
        event loop.
        """
        if not isinstance(result, models.QuerySet) or result._result_cache is not None:
            return False
        resolved = _resolve_model_from_return_type(info)
        return resolved is not None and self._builds_plan(
            info,
            resolved.model,
            resolved.origin,
            result,
        )

    def _builds_plan(
        self,
        info: "GraphQLResolveInfo[object]",
        target_model: type[models.Model],
        origin: "type[DjangoType] | None",
        queryset: "models.QuerySet[models.Model, object]",
    ) -> bool:
        """Whether ``apply_to`` would build a plan or run a consumer prefetch hook.

        Mirrors ``apply_to``'s two pass-throughs (no root field nodes, a combined
        queryset), which plan nothing, then ``_get_or_build_plan``'s two lookups
        (the cross-request cache, then the execution memo), which reuse a plan.
        The remaining case runs the walker and so consumer hooks; so does reusing a
        plan that a consumer ``Prefetch`` of ``queryset`` has walked again, or sealed
        through its target type's hook (``plans.py::seals_consumer_prefetch``).
        """
        if not info.field_nodes or queryset.query.combinator:
            return False
        cache_key = self._build_cache_key(info, target_model, origin, queryset)
        reused = self._plan_cache.get(cache_key)
        exec_memo = execution_plan_memo()
        if reused is None and exec_memo is not None:
            reused = exec_memo.get(cache_key)
        return reused is None or seals_consumer_prefetch(reused, queryset)

    def apply_to(
        self,
        target_type: "type[DjangoType] | None",
        target_model: type[models.Model],
        queryset: "models.QuerySet[_M]",
        info: "GraphQLResolveInfo[object]",
        *,
        selection_extractor: SelectionExtractor = _root_child_selections,
    ) -> "models.QuerySet[_M]":
        """Build and apply the plan to ``queryset`` given ``target_type`` / ``target_model``.

        The plan-build-and-apply tail ``_optimize`` and ``apply_connection_optimization``
        share (spec-030 Decision 11). Takes the node type / model **directly** rather than
        inferring them from ``info.return_type`` - the connection field's root return
        type is the connection type, not the node type, so the inference the
        middleware path uses would resolve the wrong model.

        Steps:

        1. Build (or fetch from cache) an ``OptimizationPlan`` via ``_get_or_build_plan``
           (passing ``target_type`` as ``origin`` so plans cache-separate by node type exactly
           as middleware plans do), or this request's own where a consumer ``Prefetch`` supplies
           a window's rows, and take a copy of its prefetches (``unshared_lookups``).
        2. Reconcile a non-empty plan against the consumer's existing queryset
           optimizations (``diff_plan_for_queryset``): a consumer ``Prefetch``
           carrying a queryset keeps the rows of its path, so the planned JOIN
           or FK-id elision there and every planned prefetch it wins leave the
           plan with their resolver keys, and on a target whose type declares
           ``get_queryset`` the consumer's queryset is sealed through the hook
           (with ``info``) in place of the planned ``Prefetch``.
        3. Publish the reconciled plan + strictness sentinels via
           ``_publish_plan_to_context``, so a relation the plan no longer loads
           is never published as optimizer-scoped.
        4. Apply the plan to a clone of ``queryset`` with no related manager's
           parent instances, as the visibility seal clones a source: Django would
           assign the parent to each row before a planned ``Prefetch`` of that
           relation (the target type's ``get_queryset``) runs, and skip that
           ``Prefetch``; below Django 6.1 it would also read each row's foreign
           key to do so, a column the plan's ``.only()`` can defer.

        Returns ``queryset`` unchanged when there are no root field nodes, when
        ``queryset`` is combined (``union`` / ``intersection`` / ``difference``),
        or when the plan is empty. Django refuses ``only`` / ``select_related`` /
        ``prefetch_related`` on a combined queryset with ``NotSupportedError``, so
        a combined root runs unplanned and publishes no plan: a relation it
        selects resolves per row, so ``strictness="raise"`` raises
        ``OptimizerError`` for it.
        """
        if not info.field_nodes:
            return queryset
        if queryset.query.combinator:
            logger.debug(
                "Optimizer: %s returned a combined (%s) queryset; passing it through unplanned.",
                info.field_name,
                queryset.query.combinator,
            )
            return queryset

        # The selection-tree walker expects the children of the root field, so we build
        # the Strawberry-shaped selection list from ``field_nodes`` through
        # ``ast_to_converted_selections``: Strawberry's ``convert_selections``, stamped
        # with the Python names the walker resolves selections by.
        #
        # Deferred behind a thunk: the conversion + extraction allocate a
        # per-node ``SelectedField`` tree (with ``convert_arguments`` /
        # ``convert_directives``), yet on a plan-cache HIT - the steady-state
        # production path - that list is used for nothing. ``_get_or_build_plan``
        # invokes the thunk ONLY when it actually has to build a plan, so a cache
        # hit never pays the conversion.
        def _node_selections() -> "Sequence[ConvertedSelection]":
            selections = ast_to_converted_selections(info, info.field_nodes)
            return selection_extractor(selections, info)

        plan = self._get_or_build_plan(
            _node_selections,
            target_model,
            info,
            target_type,
            queryset,
        )
        supplied = supplied_rows(queryset, windows=plan.window_fetches)
        if supplied is not None:
            plan = plan_optimizations(
                _node_selections(),
                target_model,
                info=info,
                source_type=target_type,
                rows_apart=plan.rows_apart,
                supplied=supplied,
            )
        # Before the diffing, which can move an entry into a consumer ``Prefetch``.
        plan = replace(plan, prefetch_related=unshared_lookups(plan.prefetch_related))
        # Queryset diffing: reconcile against consumer queryset optimizations BEFORE
        # publishing sentinels. Consumer-wins drops must strip coupled
        # ``planned_resolver_keys`` / FK-id elisions (via
        # ``select_path_resolver_keys`` / ``prefetch_path_resolver_keys``)
        # before ``_publish_plan_to_context``:
        # a published key reads as optimizer-scoped, so the resolver would skip
        # the target type's ``get_queryset`` on rows the consumer's own
        # ``Prefetch`` loaded.
        # Reconciliation may return both inputs unchanged. An adjusted plan
        # is a finalized replacement, and an absorbed consumer prefetch can
        # also rewrite the queryset. The cached plan stays read-only.
        if not plan.is_empty:
            plan, queryset = diff_plan_for_queryset(plan, queryset, info=info)
        self._publish_plan_to_context(plan, info)
        if plan.is_empty:
            return queryset
        queryset = clone_without_known_related_objects(queryset)
        # A relation leading back to a root row (``loans { patron }``) is served by that row.
        # A plan that runs no hook is cacheable, and no relation in it asks for the mark.
        if target_type is not None and not plan.cacheable:
            mark_scoped(queryset, target_type)
        return plan.apply(queryset)

    def _get_or_build_plan(
        self,
        selections: "Sequence[ConvertedSelection] | Callable[[], Sequence[ConvertedSelection]]",
        target_model: type[models.Model],
        info: "GraphQLResolveInfo[object]",
        origin: "type[DjangoType] | None",
        queryset: "models.QuerySet[models.Model, object] | None" = None,
    ) -> "OptimizationPlan":
        """Return the cached plan for ``(info, target_model, origin)`` or build a new one.

        Plan cache: hits increment ``_cache_hits`` and refresh
        recency; misses run the walker, evict the least-recently-used quarter
        when full, insert iff the plan is ``cacheable``, and increment
        ``_cache_misses``.

        ``selections`` is either the converted selection list or a zero-arg
        callable that produces it. The callable form lets the caller defer the
        AST -> converted-selection conversion until a build is actually needed,
        so a cache hit never pays for it; it is invoked at most once, only on the
        build path. Direct/test callers may still pass a plain list.

        A second, per-execution memo (the execution frame's ``plans``) sits
        between the cross-request cache and the walker for ``cacheable = False``
        plans: those
        never enter ``_plan_cache``, so a nested fallback connection pipeline that
        calls this once per parent row (identical cache key each time) would
        otherwise rebuild the same plan for every parent. An intra-execution memo
        hit reuses that plan and does NOT touch the ``_cache_hits`` /
        ``_cache_misses`` counters - those stay a report on the cross-request
        instance cache alone (``cache_info``); the miss counter therefore counts
        actual walker builds, one per distinct plan per execution.

        ``origin`` carries the resolver's actual Strawberry return type
        so primary-return and secondary-return resolvers on the same
        model do not share a cached plan. The extension's ``_plan_cache``
        is root-only - this helper is the sole insertion site, so
        ``origin`` always receives the concrete root origin in
        production; ``None`` is reserved for direct/test-only callers
        that deliberately build a plan without an origin.
        """
        cache_key = self._build_cache_key(info, target_model, origin, queryset)
        cached_plan = self._plan_cache.get(cache_key)
        if cached_plan is not None:
            # ``move_to_end`` is the LRU promotion. Guard the rare race where a
            # concurrent request's eviction sweep drops this key between the
            # ``get`` above and here (one extension instance is shared across an
            # ASGI/threaded execution). A lost promotion is harmless - the plan
            # we already hold is still the correct, cacheable plan. The
            # ``suppress`` context-manager overhead is once-per-request
            # (root-only cache), not per-row, so it stays off the row-scaled
            # hot path.
            with suppress(KeyError):
                self._plan_cache.move_to_end(cache_key)
            self._cache_hits += 1
            return cached_plan
        # Per-execution reuse of an uncacheable plan already built this execution
        # (the nested-fallback per-parent-row case). ``None`` outside an
        # ``on_execute`` lifecycle, so direct/test callers skip this entirely.
        exec_memo = execution_plan_memo()
        memoized_plan = None if exec_memo is None else exec_memo.get(cache_key)
        if memoized_plan is not None:
            return memoized_plan
        # Both caches missed: resolve the selections now (calling the thunk if the
        # caller deferred conversion) and run the walker.
        resolved_selections = selections() if callable(selections) else selections
        plan = plan_optimizations(
            resolved_selections,
            target_model,
            info=info,
            source_type=origin,
            rows_apart=cache_key[-1],
        )
        if plan.cacheable and len(self._plan_cache) >= _MAX_PLAN_CACHE_SIZE:
            # LRU eviction: drop the least-recently-used quarter at once to
            # amortise eviction cost across many subsequent inserts. Cache hits
            # move entries to the most-recent end above, so hot plans survive a
            # sweep even when they were inserted early.
            to_remove = max(1, _MAX_PLAN_CACHE_SIZE // 4)
            for _ in range(min(to_remove, len(self._plan_cache))):
                # One extension instance is shared across a threaded / ASGI
                # execution; another request's eviction sweep can drain the
                # cache between the length read above and this pop, exactly
                # like the concurrent-eviction races the hit path and the
                # document-key cache guard with ``suppress``. A lost eviction
                # only costs a stale entry, so the sweep absorbs the KeyError.
                with suppress(KeyError):
                    _ = self._plan_cache.popitem(last=False)
        if plan.cacheable:
            self._plan_cache[cache_key] = plan
        elif exec_memo is not None:
            # Uncacheable across requests, but reusable within THIS execution: a
            # nested fallback connection re-entering per parent row gets the plan
            # (and its already-built child queryset) back instead of re-walking.
            exec_memo[cache_key] = plan
        self._cache_misses += 1
        return plan

    def _publish_plan_to_context(
        self,
        plan: "OptimizationPlan",
        info: "GraphQLResolveInfo[object]",
    ) -> None:
        """Publish the plan and resolver metadata for the current operation.

        Write to the operation's stash, and mirror stashed values on the
        consumer context when the operation owns publication. When publishing
        a plan with an active execution frame, record its relation and window
        metadata in the frame regardless of strictness. When strictness is
        active, also stash the planned-resolver keys, lookup paths and mode.
        """
        # UNION the correctness sentinels into any existing frozenset stash
        # rather than overwriting (spec-033 Decision 8). Nested FALLBACK
        # connection pipelines are real optimizer runs that re-enter this
        # publish per parent; they must NOT destroy the parent plan's
        # planned / FK-id-elision / lookup-path sets (especially under
        # ``"warn"``, where execution continues after the nested connection
        # returns). Resolver keys and FK-id-elision keys embed runtime paths, so
        # parent and nested-connection plans coexist without collision.
        # ``DST_OPTIMIZER_PLAN`` stays LAST-WINS introspection data (not a
        # correctness sentinel - do not union it).
        context = read_attr(info, "context")
        stash_for_optimizer(context, DST_OPTIMIZER_PLAN, plan)
        fk_id_elisions = require(plan.finalized_fk_id_elisions, is_set_or_frozenset)
        self._stash_union(context, DST_OPTIMIZER_FK_ID_ELISIONS, fk_id_elisions)
        planned_resolver_keys = require(plan.finalized_planned_resolver_keys, is_set_or_frozenset)
        # An active frame records each published plan's relation keys under
        # default strictness too. Generated relation resolvers can then read
        # the keys even when execution has no ``context_value``.
        publish_scoped_relations(planned_resolver_keys)
        # An active frame also records the plan's windows. The relation resolver
        # uses the fetch bounds and the cursor vocabulary even with strictness off.
        publish_planned_windows(plan.planned_windows)
        if self.strictness != "off":
            plan_lookup_paths = require(plan.finalized_lookup_paths, is_set_or_frozenset)
            self._stash_union(context, DST_OPTIMIZER_PLANNED, planned_resolver_keys)
            self._stash_union(context, DST_OPTIMIZER_LOOKUP_PATHS, plan_lookup_paths)
            stash_for_optimizer(context, DST_OPTIMIZER_STRICTNESS, self.strictness)

    @staticmethod
    def _stash_union(context: object, key: str, new: "AbstractSet[object]") -> None:
        """Merge ``new`` into the set read through ``optimizer_value``.

        An existing set or frozenset already covering ``new`` needs no write.
        Store ``new`` if the value is absent or is another type. Nested fallback
        plans can then publish their own keys alongside the parent's keys.
        """
        existing = optimizer_value(context, key)
        if is_set_or_frozenset(existing):
            # Subset early-out: a nested fallback connection re-publishes the
            # SAME plan once per parent row, so after the first row ``new`` is
            # already contained in the stash. Skipping the union avoids
            # reallocating a growing frozenset per row - membership is
            # observably identical either way.
            if new <= existing:
                return
            merged = existing | new
        else:
            merged = new
        stash_for_optimizer(context, key, merged)

    @staticmethod
    def check_schema(schema: object) -> list[str]:
        """Report exposed relations with unregistered targets in a built Strawberry schema.

        Audit reachable registered types, honoring their optimizer skip hints.
        Return one warning per source model and field. The caller decides how
        to handle the report.
        """
        reachable = _collect_schema_reachable_types(schema)
        # A secondary registered type can expose a relation its primary hides.
        # Audit every reachable type and deduplicate by source model and field.
        warnings: dict[tuple[type[models.Model], str], str] = {}
        for type_cls, definition in registry.iter_definitions():
            if type_cls not in reachable:
                continue
            model = definition.model
            field_map = definition.field_map
            hints = definition.optimizer_hints or {}
            for field_name, meta in field_map.items():
                if not meta.is_relation:
                    continue
                # Skip fields opted out via OptimizerHint.SKIP.
                if hint_is_skip(hints.get(field_name)):
                    continue
                if meta.related_model is not None and registry.get(meta.related_model) is None:
                    _ = warnings.setdefault(
                        (model, field_name),
                        f"{introspection.name(type_cls)} ({introspection.name(model)}.{field_name}) "
                        "has no registered target DjangoType",
                    )
        return list(warnings.values())

    @staticmethod
    def _build_cache_key(
        info: "GraphQLResolveInfo[object]",
        target_model: type[models.Model],
        origin: "type[DjangoType] | None" = None,
        queryset: "models.QuerySet[models.Model, object] | None" = None,
    ) -> "PlanCacheKey":
        """Build the plan-cache key from resolver info, target model, and origin type.

        Key components:
        1. The selected operation's printed AST plus the printed definitions
           of any named fragments reachable from it.  ``print_ast(operation)``
           includes the operation name and its own selection set only, so
           reachable fragment definitions are appended to keep same-shaped
           operation bodies with different fragment bodies from sharing a
           plan.  Multi-operation documents (``query A {...} query B {...}``)
           still never collide - using the raw source body would, because
           ``loc.source.body`` is the entire document.  We store the printed
           string (not its ``hash``) to eliminate the rare-but-real chance of
           two distinct document shapes sharing a 64-bit hash and silently
           sharing a cached plan.
        2. Frozenset of ``(var_name, var_value)`` for the variables
           referenced in ``@skip``/``@include`` directives and in
           the arguments the schema publishes ``first``/``last``/``before``/
           ``after`` under, on non-root
           field nodes (nested pagination values are baked into windowed
           prefetch plans, so they must key the cache; root
           pagination variables stay out -- root slicing is post-plan),
           plus ``(var_name, supplied)`` for a variable that is a non-root
           ``filter`` / ``order_by`` argument (supplied sidecar input leaves
           that response key unwindowed; a plan whose repeated response key
           carries differing sidecar text, one reading a variable, is not
           cached, spec-033 Decision 6).
        3. The target Django model class (different root fields in the
           same operation can return different models).
        4. The root response path with the object type each of its fields
           ran on (``_typed_response_path``), so multiple root fields
           returning the same model do not share a plan within one operation,
           and two type-conditioned selections an abstract-typed field reaches
           under one response path (``... on A { reviews { ... } }`` /
           ``... on B { reviews { ... } }``) do not share one either.
        5. The resolver's origin Strawberry type so primary-return and
           secondary-return resolvers for the same model do not share a
           cached plan. Direct/test-only callers may pass ``None``.
        6. The operation's effective connection cap
           (``utils/connections.py::resolve_relay_max_results``: the schema's
           ``relay_max_results`` under the operation's resource-policy
           ``max_page_size``). A planned nested window bakes it, and a policy
           a plain ``strawberry.Schema`` builds per operation can change it
           between two operations on one schema.
        7. The executing schema's token (``_SchemaCacheRecord.token``), so one
           optimizer instance installed on several schemas keeps each schema's
           plans apart: a plan reads the schema's published names and type
           map as well as its caps. Two schemas with identical settings do not
           share a plan either; a second operation on the same schema does.
        8. Whether each path to a row is planned by itself.
        """
        operation = info.operation
        fragments = info.fragments or {}
        # Memoize the operation-constant key parts per execution: the rendered
        # document key, the resolved ``(name, value)`` variable frozenset, the
        # effective connection cap and the schema's token.
        # Many root resolvers in one operation share the same operation node,
        # and a nested fallback connection pipeline calls this once per parent
        # row - both the document rendering and the variable resolution are
        # constants for the operation (``info.variable_values`` is fixed per
        # execution), so one dict hit replaces the AST work and the per-row
        # frozenset rebuild.  On a memo miss the document-derived halves come
        # from the cross-request ``_doc_cache_entry`` LRU. A matching located
        # operation and fragment map reuse the rendered key and variable names.
        # The value resolution runs per execution. The memo lives
        # on the execution frame ``on_execute`` opens; if the extension is
        # invoked outside an ``on_execute`` lifecycle (some test fixtures call
        # ``_build_cache_key`` directly), fall back to recomputing -- spec-033
        # Decision 7.
        memo = cache_key_parts_memo()
        parts = memo.get(id(operation)) if memo is not None else None
        if parts is None:
            schema_record = _schema_cache_record(info.schema)
            doc_key, relevant_var_names, sidecar_var_names = _doc_cache_entry(
                operation,
                fragments,
                schema_record.pagination_wire_names,
                schema_record.sidecar_wire_names,
            )
            variable_values: Mapping[str, object] = dict[str, object](
                coerced_variable_values(info),
            )
            # The name-keyed pagination collector deliberately over-collects, so
            # any GraphQL input shape (including an arbitrary custom-scalar
            # result) can reach this frozenset through a same-named argument on a
            # non-connection field. Normalize every value at the cache boundary.
            relevant_vars = frozenset(
                (k, _hashable_variable_value(variable_values[k]))
                for k in relevant_var_names
                if k in variable_values
            ) | frozenset(
                # A nested sidecar variable keys by whether it is supplied, never its payload.
                (k, _hashable_variable_value(is_supplied(variable_values.get(k))))
                for k in sidecar_var_names
            )
            parts = (
                doc_key,
                relevant_vars,
                resolve_relay_max_results(info, None),
                schema_record.token,
            )
            if memo is not None:
                memo[id(operation)] = parts
        doc_key, relevant_vars, connection_cap, schema_token = parts
        return (
            doc_key,
            relevant_vars,
            target_model,
            _typed_response_path(info),
            origin,
            connection_cap,
            schema_token,
            # Whether each path to a row is planned by itself. So it is for rows their type's
            # ``get_queryset`` has not met: a relation prefetched for a longer way back would
            # lead to such a row, which its own reload through a hook hides.
            queryset is not None
            and (
                lookups_fill_rows(queryset)
                or (
                    origin is not None
                    and origin.has_custom_get_queryset()
                    and not is_scoped_for(queryset, origin)
                )
            ),
        )


def _typed_response_path(info: "GraphQLResolveInfo[object]") -> tuple[tuple[str, str | None], ...]:
    """Return ``info``'s response path as ``(response key, parent object type name)`` pairs.

    The plan-cache key's path component. Response keys alone
    (``plans.py::runtime_path_from_info``) leave out which object type each
    field ran on, and below an abstract-typed field that type decides which
    selection reaches the path. List indexes are dropped, as there.
    """
    segments: list[tuple[str, str | None]] = []
    path = optional_instance(read_attr(info, "path", None), Path)
    while path is not None:
        if is_str(path.key):
            segments.append((path.key, path.typename))
        path = path.prev
    return tuple(reversed(segments))


def apply_connection_optimization(
    target_type: "type[DjangoType]",
    queryset: "models.QuerySet[_M]",
    info: "EitherInfo",
    *,
    selection_extractor: SelectionExtractor = _connection_node_child_selections,
) -> "models.QuerySet[_M]":
    """Apply the optimizer plan to a connection field's pre-slice queryset.

    The connection field's own optimizer cooperation point (spec-030 Decision 11), also
    reused by the mutation re-fetch (spec-036 Decision 9). Strawberry's
    ``ConnectionExtension`` returns a connection object, so the schema middleware
    (``DjangoOptimizerExtension.resolve``) never sees the pre-slice queryset and
    cannot optimize it; the connection resolver calls this helper as the last
    pipeline step before handing the queryset to ``ConnectionExtension`` for
    slicing.

    Resolves ``target_model`` from ``target_type``'s registered definition
    (NOT from ``info.return_type``, which is the connection type) and delegates
    to ``DjangoOptimizerExtension.apply_to``. The active extension instance is
    discovered from the execution frame ``on_execute`` opens
    (``_context.py::active_optimizer``) so the connection field shares the
    instance-bound plan cache. Without an active optimizer in the current
    execution, the helper returns the queryset unchanged.

    ``selection_extractor`` defaults to the connection ``edges { node { ... } }``
    navigator; a caller whose response selection nests the node type under a
    different slot passes its own (the mutation re-fetch passes a
    ``<payload>.node`` / ``<payload>.result`` extractor - spec-036 Decision 9), so
    the walker sees the same child-selection list a list field over the node type
    would. ``apply_to`` already accepts the extractor; this helper just forwards
    it instead of hardcoding the connection shape.

    Returns ``queryset`` unchanged when ``target_type`` has no registered
    model, when the current execution has no active optimizer, or when
    ``apply_to`` passes a combined queryset through unplanned.
    """
    target_model = registry.model_for_type(target_type)
    if target_model is None:
        return queryset
    optimizer = active_optimizer()
    if optimizer is None:
        return queryset
    # The connection resolver receives Strawberry's wrapped ``Info``; the plan
    # machinery (``_build_cache_key`` / ``convert_selections`` / the
    # ``info.context`` stash) expects the raw graphql-core ``GraphQLResolveInfo``
    # the middleware path uses. ``Info._raw_info`` is that object; the
    # ``getattr`` fallback keeps the helper usable when a caller already passes
    # a raw info (e.g. a direct test).
    return optimizer.apply_to(
        target_type,
        target_model,
        queryset,
        _raw_resolve_info(info),
        selection_extractor=selection_extractor,
    )


def _raw_resolve_info(info: "EitherInfo") -> "GraphQLResolveInfo[object]":
    """Return the graphql-core info behind ``info`` (a Strawberry ``Info`` or a raw one)."""
    # A Strawberry ``Info`` carries its raw info at ``_raw_info``; a raw info is itself.
    return cast("GraphQLResolveInfo[object]", getattr(info, "_raw_info", info))


async def apply_connection_optimization_async(
    target_type: "type[DjangoType]",
    queryset: "models.QuerySet[_M]",
    info: "EitherInfo",
) -> "models.QuerySet[_M]":
    """``apply_connection_optimization`` for the asynchronous connection pipeline.

    Without an active optimizer, return the queryset unchanged. Run plan
    construction and any reused-plan reconciliation that calls a target hook
    off the event loop. Apply other reused plans on the event loop.
    """
    target_model = registry.model_for_type(target_type)
    optimizer = active_optimizer()
    if (
        target_model is not None
        and optimizer is not None
        and optimizer._builds_plan(_raw_resolve_info(info), target_model, target_type, queryset)
    ):
        return await sync_to_async(apply_connection_optimization)(target_type, queryset, info)
    return apply_connection_optimization(target_type, queryset, info)
