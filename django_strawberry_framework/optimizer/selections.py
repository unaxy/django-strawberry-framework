"""Selection-tree traversal substrate - the AST and converted-selection adapters.

The AST child accessor exposes a node's own selection set to the cache-key
walk and the stamping pass. The cache walk in ``optimizer/extension.py``
follows spread definitions and collects cache-relevant variables, including
those referenced by directives at the spread site.

The converted adapter calls Strawberry's converter and stamps names and
arguments from the executing schema. It filters directives, inlines fragments
and preserves response paths for plan construction and Relay selection
observers. It also reads and clones the selection shapes the walker builds.
The converted-selection memo belongs to the active optimizer execution
frame.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, TypeGuard, cast

from graphql import GraphQLError, get_named_type, is_composite_type, print_ast
from graphql.execution.values import VariableValues, get_argument_values
from graphql.language.ast import FieldNode, FragmentSpreadNode, InlineFragmentNode
from graphql.type.definition import GraphQLResolveInfo

# basedpyright: Strawberry annotates both helpers' ``info`` as graphql-core's bare generic
# ``GraphQLResolveInfo``, so each reads as partially Unknown
from strawberry.types.nodes import (
    convert_selections,  # pyright: ignore[reportUnknownVariableType]
    get_variable_values,  # pyright: ignore[reportUnknownVariableType]
)

from django_strawberry_framework.utils._narrowing import (
    is_str,
    read_attr,
    require_instance,
)
from django_strawberry_framework.utils.connections import (
    CONNECTION_FILTER_KWARG,
    CONNECTION_ORDER_KWARG,
)
from django_strawberry_framework.utils.typing import (
    graphql_type_of,
    published_python_name,
    variable_names,
)

from ._context import converted_selections_memo

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence
    from typing import TypeAlias

    from graphql.language.ast import Node, SelectionNode, SelectionSetNode
    from graphql.type.definition import GraphQLField, GraphQLNamedType
    from strawberry.types.nodes import SelectedField, Selection

    from django_strawberry_framework.utils.typing import EitherInfo

    from ._context import ConvertedMemoKey

    #: One converted selection as this adapter reads it: a Strawberry
    #: ``SelectedField`` / ``FragmentSpread`` / ``InlineFragment`` or a
    #: ``SimpleNamespace`` clone the walker synthesizes in their shape.
    ConvertedSelection: TypeAlias = Selection | SimpleNamespace
    #: A converted FIELD selection (never a fragment): Strawberry's
    #: ``SelectedField`` or the walker's field-shaped ``SimpleNamespace`` clone.
    FieldSelection: TypeAlias = SelectedField | SimpleNamespace

# ---------------------------------------------------------------------------
# AST -> converted-selection adapter - Strawberry's ``convert_selections``, stamped
# ---------------------------------------------------------------------------

#: The marker a converted field selection carries its arguments under, keyed by
#: their declared Python names and coerced by graphql-core, including defaults.
#: Strawberry's own ``arguments`` map carries converted explicit arguments under
#: wire names, including resolved variables. ``with_runtime_prefix`` and the
#: walker's merge carry the same mapping on, and ``python_arguments`` reads it.
PYTHON_ARGUMENTS_ATTR = "_optimizer_python_arguments"

#: The marker a converted field selection carries the Python name of the field
#: it selects under: the name the schema published the field from
#: (``utils/typing.py::published_python_name``), whatever wire name the
#: ``NameConverter`` gave it. ``ast_to_converted_selections`` writes it,
#: ``with_runtime_prefix`` and the walker's merge copy it, and
#: ``selection_python_name`` reads it.
PYTHON_NAME_ATTR = "_optimizer_python_name"

#: A converted field selection carries the combined printed text of the supplied,
#: declared ``filter`` and ``order_by`` arguments when one of them reads a variable.
#: Differing stamped text on repeated response keys can make a plan ineligible for
#: the shared cache. The AST cache-key walk separately tracks direct sidecar
#: variable suppliedness (spec-033 Decision 7).
SIDECAR_TEXT_ATTR = "_optimizer_sidecar_variable_text"


def selection_python_name(selection: object) -> str | None:
    """Return the Python name of the field a converted field selection selects.

    The name ``ast_to_converted_selections`` stamped on the selection: the
    declaration the executing schema published the selected field from, so a
    reader matches a selection to a model field, a synthesized connection or a
    connection's own ``edges`` / ``node`` / ``page_info`` / ``total_count`` /
    ``has_next_page`` by the name it was declared under, never by the wire name
    a ``NameConverter`` gave it. ``None`` for a selection whose field Strawberry did
    not declare (a meta field such as ``__typename``).
    """
    name = read_attr(selection, PYTHON_NAME_ATTR, None)
    return name if is_str(name) else None


def sidecar_variable_text(selection: object) -> str | None:
    """Return the stamped combined sidecar argument text, if present."""
    text = read_attr(selection, SIDECAR_TEXT_ATTR, None)
    return text if is_str(text) else None


def python_arguments(selection: object) -> Mapping[str, object]:
    """Return a converted field selection's arguments by Python name, coerced.

    The map ``ast_to_converted_selections`` stamped on the selection: the value
    graphql-core coerced for each supplied or defaulted field argument, keyed
    by the declared Python name. Strawberry's own arguments carry explicit
    values under wire names. The mapping is empty for a selection without a
    Strawberry field declaration. It is the stamp itself, shared with every
    other reader and clone, so a caller never mutates it.
    """
    arguments: Mapping[str, object] = getattr(selection, PYTHON_ARGUMENTS_ATTR, {})
    return arguments


def _coerced_python_arguments(
    field_def: GraphQLField,
    node: FieldNode,
    variable_values: dict[str, object],
) -> dict[str, object]:
    """Coerce ``node``'s arguments against ``field_def``; key each by its Python name.

    ``graphql.execution.values.get_argument_values`` is the executor's own
    coercion, including resolved variables and argument defaults. It keys
    each value by the argument's ``out_name`` when present, or its wire name
    otherwise. The stamp uses the Python name ``published_python_name`` reads
    from the schema declaration. Coercion reads the variable values Strawberry
    exposes through ``get_variable_values``. The ``sources`` map is only used
    for variable replacement, so it can be empty here.

    Empty when the arguments do not coerce: the executor raises that same error as
    the field's own error when it resolves the field, and a field a ``@skip`` /
    ``@include`` leaves out never resolves, so a valid request (a nullable
    variable that is ``null`` on a skipped field's non-null argument) runs, and
    the selection is planned with no arguments rather than failing its root.
    """
    try:
        coerced = get_argument_values(field_def, node, VariableValues({}, variable_values))
    except GraphQLError:
        return {}
    by_python_name: dict[str, object] = {}
    for wire_name, argument in field_def.args.items():
        out_name = argument.out_name or wire_name
        python_name = published_python_name(argument)
        if python_name is not None and out_name in coerced:
            by_python_name[python_name] = coerced[out_name]
    return by_python_name


# A connection observer calls the conversion entry point when its field
# resolves. Fallback connections can invoke it once per parent row, and
# graphql-core can build a fresh wrapper list around the same field nodes.
# The package memo keys the ordered node identities, which stay alive for
# the execution. Fragment definitions and variable values also belong to
# that execution. The ``on_execute`` frame owns the memo, so each group
# converts once while the frame is active. An unmanaged call converts fresh.
# Readers share the result as read-only data, and the walker clones before
# mutating it.


def ast_to_converted_selections(
    info: GraphQLResolveInfo[object],
    field_nodes: Sequence[FieldNode],
) -> list[Selection]:
    """Convert ``field_nodes`` with Strawberry's ``convert_selections``, stamped by Python name.

    The list is Strawberry's own - its ``SelectedField`` / ``FragmentSpread`` /
    ``InlineFragment`` dataclasses, a typeless inline fragment (``... { f }``) carrying
    ``type_condition=None`` - the shape ``Info.selected_fields`` holds. ``_stamp`` then
    walks it beside the AST it came from, tracking the GraphQL type each selection set
    is read on (the resolver's ``parent_type`` at the top, a field's named type below
    it, a fragment's type condition inside it), and gives each field selection the
    schema publishes the Python name of its field (``PYTHON_NAME_ATTR``, read through
    ``selection_python_name``) and its arguments by Python name, coerced by graphql-core
    (``PYTHON_ARGUMENTS_ATTR``, read through ``python_arguments``), plus its sidecar
    arguments' text when one reads a variable (``SIDECAR_TEXT_ATTR``, read through
    ``sidecar_variable_text``). The markers sit beside the dataclass fields, so what
    Strawberry's own readers see is unchanged.

    Memoized per execution on the execution frame (see the comment above):
    within one ``on_execute`` lifecycle the same field-node group converts once,
    so the per-parent-row ``connection.py::_connection_field_requested`` calls
    of a fallback connection pipeline reuse the first row's list instead of
    re-running the conversion for every parent.
    """
    memo = converted_selections_memo()
    memo_key: ConvertedMemoKey | None = None
    if memo is not None:
        # A single-node group uses its node id directly to skip the tuple build.
        memo_key = id(field_nodes[0]) if len(field_nodes) == 1 else tuple(map(id, field_nodes))
        converted = memo.get(memo_key)
        if converted is not None:
            return converted

    converted = convert_selections(info, field_nodes)
    _stamp(info, converted, field_nodes, info.parent_type)
    if memo is not None and memo_key is not None:
        memo[memo_key] = converted
    return converted


def _stamp(
    info: GraphQLResolveInfo[object],
    selections: Iterable[Selection],
    nodes: Iterable[SelectionNode],
    read_on: GraphQLNamedType | None,
) -> None:
    """Mark each field selection under ``nodes`` with its Python name and arguments.

    ``selections`` is ``nodes`` converted, one for one in order: ``convert_selections``
    converts a selection set member by member, and a spread's body comes from the
    same ``info.fragments`` entry. ``read_on`` is the type the selection set is read
    on, ``None`` for one the schema does not publish, where no field resolves and
    nothing is stamped. graphql-core's parser fills a selection set only with field,
    inline-fragment and fragment-spread nodes; any other ``SelectionNode`` raises
    ``TypeError``.
    """
    for selection, node in zip(selections, nodes, strict=True):
        if isinstance(node, InlineFragmentNode):
            condition = node.type_condition
            below = read_on if condition is None else info.schema.get_type(condition.name.value)
            _stamp(info, selection.selections, ast_child_selections(node), below)
        elif isinstance(node, FragmentSpreadNode):
            fragment = info.fragments[node.name.value]
            below = info.schema.get_type(fragment.type_condition.name.value)
            _stamp(info, selection.selections, ast_child_selections(fragment), below)
        else:
            field_node = require_instance(node, FieldNode)
            field_def = (
                info.schema.get_field(read_on, field_node.name.value)
                if is_composite_type(read_on)
                else None
            )
            below = None
            if field_def is not None:
                python_name = published_python_name(field_def)
                if python_name is not None:
                    setattr(selection, PYTHON_NAME_ATTR, python_name)
                if field_def.args:
                    setattr(
                        selection,
                        PYTHON_ARGUMENTS_ATTR,
                        _coerced_python_arguments(
                            field_def,
                            field_node,
                            get_variable_values(info),
                        ),
                    )
                    # An undeclared argument (validation disabled) is no sidecar. The
                    # stamp runs on every execution, so a literal is never printed.
                    sidecars = [
                        argument
                        for argument in field_node.arguments or ()
                        if (declared := field_def.args.get(argument.name.value)) is not None
                        and published_python_name(declared)
                        in (CONNECTION_FILTER_KWARG, CONNECTION_ORDER_KWARG)
                    ]
                    if any(True for sidecar in sidecars for _ in variable_names(sidecar.value)):
                        setattr(selection, SIDECAR_TEXT_ATTR, " ".join(map(print_ast, sidecars)))
                below = get_named_type(graphql_type_of(field_def))
            _stamp(info, selection.selections, ast_child_selections(field_node), below)


# ---------------------------------------------------------------------------
# AST adapter - graphql-core nodes (``optimizer/extension.py``)
# ---------------------------------------------------------------------------


def ast_child_selections(node: Node) -> tuple[SelectionNode, ...]:
    """Return the AST node's selection-set children as a tuple, or ``()``.

    The cache-key walk and ``_stamp`` use this accessor. A fragment spread
    occurrence has no selection set of its own. The caller follows the
    fragment definition to visit its children.
    """
    # Every graphql-core node that has a ``selection_set`` types it as a
    # ``SelectionSetNode`` (optional on ``FieldNode``).
    selection_set: SelectionSetNode | None = getattr(node, "selection_set", None)
    if selection_set is None:
        return ()
    return tuple(selection_set.selections or ())


# ---------------------------------------------------------------------------
# Converted-selection adapter - Strawberry converted selections + the
# ``SimpleNamespace`` shapes the walker synthesizes (``optimizer/walker.py`` +
# the connection optimizer seam).
# ---------------------------------------------------------------------------


def is_fragment(selection: object) -> bool:
    """Return ``True`` if the selection is a fragment spread or inline fragment.

    Duck-typed on ``type_condition`` so it matches both Strawberry's
    ``InlineFragment`` / ``FragmentSpread`` and the ``SimpleNamespace`` fragment
    shells the walker clones - a regular field selection has no
    ``type_condition``. This is the SINGLE fragment-vs-field discriminator for
    converted selections, so no reader can drift on what counts as a fragment.
    """
    return hasattr(selection, "type_condition")


def coerced_variable_values(info: GraphQLResolveInfo[object]) -> dict[str, object]:
    """Return the operation's coerced variable values, through Strawberry's reader."""
    return get_variable_values(info)


def is_field_selection(selection: ConvertedSelection) -> TypeGuard[FieldSelection]:
    """Return whether ``selection`` is a field selection: ``is_fragment``'s complement."""
    return not is_fragment(selection)


def should_include(selection: object) -> bool:
    """Evaluate ``@skip`` / ``@include`` directives on a converted selection."""
    # Strawberry's converted selections (and the walker clones copying them) carry
    # ``Directives``: directive name -> converted argument payload.
    directives: Mapping[str, Mapping[str, object]] | None = getattr(selection, "directives", None)
    # Directive-free selections are the overwhelmingly common shape, and this
    # predicate runs once per selection per walk level; skip the two dict
    # probes when there is nothing to evaluate.
    if not directives:
        return True
    skip = directives.get("skip")
    if skip is not None:
        value = skip.get("if")
        if value is True:
            return False
    include = directives.get("include")
    if include is not None:
        value = include.get("if")
        if value is False:
            return False
    return True


def response_key(selection: FieldSelection) -> str:
    """Return the GraphQL response key for a field selection."""
    return getattr(selection, "alias", None) or selection.name


#: Ordered response keys carried on a merged field selection.
RESPONSE_KEYS_ATTR = "_optimizer_response_keys"

#: What the walker's merge records per response key for the connection planner: each
#: key's arguments and sidecar text, and whether occurrences of one key differ in either.
RESPONSE_KEY_ARGUMENTS_ATTR = "_optimizer_response_key_arguments"
RESPONSE_KEY_SIDECAR_TEXTS_ATTR = "_optimizer_response_key_sidecar_texts"
RESPONSE_KEY_ARGUMENT_CONFLICT_ATTR = "_optimizer_response_key_argument_conflict"
RESPONSE_KEY_COMPARES_VARIABLES_ATTR = "_optimizer_response_key_compares_variables"


def response_keys(selection: FieldSelection) -> tuple[str, ...]:
    """Return all response keys represented by a possibly merged selection."""
    return tuple(
        getattr(selection, RESPONSE_KEYS_ATTR, None) or (response_key(selection),),
    )


# TODO(BACKLOG polymorphic_interface_connections - the abstract-return optimizer entry card): add a
# tri-state fragment classifier to this converted selection inliner, but keep the default path
# byte-for-byte unconditional. Design contract: spec-035 Decision 6 (the tri-state classifier and
# its accept set) and Decision 7 (narrow, do not multi-plan). Reachability: an abstract
# (interface/union) root field never reaches the walker today - registry.get_definition returns
# None for the abstract origin, so _optimize passes the queryset through before this inliner runs;
# the classifier therefore ships nothing until that card first builds the abstract-return
# production-entry contract (spec-035 Decision 6). Pseudocode: no classifier means INLINE-all
# for connection and mutation-payload extraction callers; a walker-supplied classifier returns
# INLINE, SKIP, or RECURSE_FRAGMENTS_ONLY. The recursion mode drops direct fields for an unknown
# composite/union condition while still re-checking nested fragments.
def included_field_selections(
    selections: Sequence[ConvertedSelection],
) -> Sequence[FieldSelection]:
    """Return included fields with fragment bodies inlined before field merging.

    Directive filtering happens on both fragment nodes and their nested field
    selections. Returning a flat field list lets alias/relation merging combine
    duplicate relation branches before generated child ``Prefetch`` querysets
    are built.

    Fast path: when no selection is a fragment and none is directive-excluded
    (the overwhelmingly common query shape), the flatten/filter loop would
    rebuild an identical list - so the input list is returned unchanged
    instead, mirroring ``walker._merge_aliased_selections``'s passthrough.
    The result may be the input list itself; callers only iterate it, so
    sharing it is safe.
    """
    for selection in selections:
        if is_fragment(selection) or not should_include(selection):
            break
    else:
        # The probe loop found no fragment, so every member is a field selection.
        return cast("Sequence[FieldSelection]", selections)
    result: list[FieldSelection] = []
    for selection in selections:
        if not should_include(selection):
            continue
        if is_field_selection(selection):
            result.append(selection)
            continue
        # No defensive ``list(...)`` copy: the recursion only iterates the
        # child collection, so any sequence shape passes through as-is.
        result.extend(included_field_selections(getattr(selection, "selections", None) or []))
    return result


def named_children(selection: ConvertedSelection, name: str) -> list[FieldSelection]:
    """Return included direct children selecting the field Python-named ``name``, through fragments.

    A member matches by ``selection_python_name``: the name the selected field
    was declared under, whatever wire name the schema's ``NameConverter``
    published it as. ``included_field_selections`` enters fragment wrappers and
    never a field's own sub-selections, and drops every directive-excluded member.
    """
    members: Sequence[ConvertedSelection] = getattr(selection, "selections", None) or []
    return [s for s in included_field_selections(members) if selection_python_name(s) == name]


def field_node_is_id_only(info: EitherInfo, pk_name: str | None) -> bool:
    """Return whether ``info``'s field nodes select only the target key below them.

    FK-id elision serves a pk-only stub built from the parent row's FK
    column, which answers an id-only selection exactly and every other
    column with a model default. The elision stash key alone cannot prove
    this node's selection is id-only: resolver keys embed the runtime
    response path without the object type each segment ran on, so one
    concrete branch of a union- or interface-typed field that selected
    only ``id`` publishes the key every sibling branch under the same
    response path then reads. The generated relation resolver asks here,
    per execution of its own field node, whether the included selections
    under it name nothing but the key: the Relay ``id`` declaration, the
    target key's Python name, or ``__typename``, which the runtime answers
    for the stub as for a loaded row. Directive-excluded and fragment
    wrapped members are read through ``included_field_selections``, the
    same inclusion the walker plans from. A node with no included child
    selects nothing fuller than the key either - every member was
    directive-excluded, or a direct caller built an info whose field node
    carries no selection set - so it reads as id-only and the caller
    keeps the stub such a caller was already served.
    """
    raw_info: GraphQLResolveInfo[object] | None = getattr(info, "_raw_info", None)
    if raw_info is None and isinstance(info, GraphQLResolveInfo):
        raw_info = info
    if raw_info is None:
        return True
    field_nodes: Sequence[FieldNode] = getattr(raw_info, "field_nodes", None) or ()
    if not field_nodes:
        return True
    converted = ast_to_converted_selections(raw_info, field_nodes)
    allowed: set[str] = {"id", "__typename"} | ({pk_name} if pk_name is not None else set())
    names: set[str] = set()
    for field_selection in included_field_selections(converted):
        children: Sequence[ConvertedSelection] = getattr(field_selection, "selections", None) or []
        for child in included_field_selections(children):
            names.add(selection_python_name(child) or response_key(child))
    return names <= allowed


#: Runtime-path prefixes carried on converted field clones.
RUNTIME_PREFIXES_ATTR = "_optimizer_runtime_prefixes"


def with_runtime_prefix(
    selection: ConvertedSelection,
    runtime_prefixes: tuple[tuple[str, ...], ...],
) -> SimpleNamespace:
    """Clone a node-level selection carrying runtime prefixes for the walker.

    Fragments are descended, never marked; the ``RUNTIME_PREFIXES_ATTR``
    marker lands on field leaves only. A fragment shell carrying the prefix
    would be meaningless - prefixes belong on the field selections the walker
    eventually plans.
    """
    if not is_field_selection(selection):
        members: Sequence[ConvertedSelection] = getattr(selection, "selections", None) or []
        return SimpleNamespace(
            name=getattr(selection, "name", None),
            # ``is_fragment`` accepted it, so it carries a ``type_condition``.
            type_condition=read_attr(selection, "type_condition"),
            directives=getattr(selection, "directives", None) or {},
            selections=[with_runtime_prefix(child, runtime_prefixes) for child in members],
        )
    return SimpleNamespace(
        name=selection.name,
        alias=getattr(selection, "alias", None),
        directives=getattr(selection, "directives", None) or {},
        arguments=getattr(selection, "arguments", None) or {},
        selections=list(getattr(selection, "selections", None) or []),
        **{
            RUNTIME_PREFIXES_ATTR: list(runtime_prefixes),
            PYTHON_NAME_ATTR: selection_python_name(selection),
            PYTHON_ARGUMENTS_ATTR: python_arguments(selection),
            SIDECAR_TEXT_ATTR: sidecar_variable_text(selection),
        },
    )


def node_children_with_runtime_prefix(
    node_selection: ConvertedSelection,
    *,
    runtime_prefixes: tuple[tuple[str, ...], ...],
) -> list[SimpleNamespace]:
    """Clone node children with a connection-aware runtime prefix."""
    members: Sequence[ConvertedSelection] = getattr(node_selection, "selections", None) or []
    return [
        with_runtime_prefix(child, runtime_prefixes) for child in members if should_include(child)
    ]


# The Python names of a Relay connection's own fields, the names Strawberry's
# ``relay.Connection`` / ``Edge`` / ``PageInfo`` and ``connection.py``'s
# ``total_count`` declare them under. Every walk below matches a selection to
# them through ``selection_python_name``, so the wire names the executing
# schema's ``NameConverter`` publishes them as never enter the match.
_EDGES = "edges"
_NODE = "node"
_PAGE_INFO = "page_info"
_TOTAL_COUNT = "total_count"
_HAS_NEXT_PAGE = "has_next_page"


def connection_node_children(
    selection: ConvertedSelection,
    *,
    runtime_prefixes: tuple[tuple[str, ...], ...],
) -> list[SimpleNamespace]:
    """Unwrap a Relay connection's ``edges { node { ... } }`` child selections.

    Single owner of the edges->node composition that accumulates response-key
    prefixes and clones node children for the walker. Shared by the root
    connection apply seam (``extension.py``) and nested-connection planning
    (``nested_planner.py``) so fragment / directive / prefix semantics cannot
    drift between those call sites. Returns an empty list when the selection
    has no ``edges { node }`` (e.g. ``pageInfo`` / ``totalCount`` only). Both
    levels match by Python name (``named_children``), so the unwrap holds under
    any wire names the schema publishes them as.
    """
    node_children: list[SimpleNamespace] = []
    for edge_selection in named_children(selection, _EDGES):
        edge_path_prefixes = tuple((*rp, response_key(edge_selection)) for rp in runtime_prefixes)
        for node_selection in named_children(edge_selection, _NODE):
            node_path_prefixes = tuple(
                (*ep, response_key(node_selection)) for ep in edge_path_prefixes
            )
            node_children.extend(
                node_children_with_runtime_prefix(
                    node_selection,
                    runtime_prefixes=node_path_prefixes,
                ),
            )
    return node_children


def direct_child_selected(selection_roots: Sequence[ConvertedSelection], name: str) -> bool:
    """Return whether the field Python-named ``name`` is a direct child, through fragments only.

    A same-named field deep inside ``edges { node { ... } }`` (a nested
    connection's ``totalCount``) does not trip the outer connection's predicate,
    and a ``totalCount @skip(if: true)`` (or a ``@skip``-ped fragment wrapping it)
    does not fire the connection ``COUNT`` (``included_field_selections``).
    """
    return any(
        selection_python_name(s) == name for s in included_field_selections(selection_roots)
    )


def connection_total_count_selected(selection: ConvertedSelection) -> bool:
    """Return whether ``selection`` (a connection field) selects ``totalCount``.

    The count field as a DIRECT child of the connection, through fragment
    wrappers only (``direct_child_selected``). The single implementation of
    the count-observability walk, so the plan-time and resolve-time halves of
    the conditional ``_dst_total_count`` contract share one walk by
    construction - and match the field by its Python name ``total_count``,
    so neither depends on the wire name the schema publishes it under.
    """
    children: Sequence[ConvertedSelection] = getattr(selection, "selections", None) or []
    return direct_child_selected(children, _TOTAL_COUNT)


def connection_page_selected(selection: ConvertedSelection) -> bool:
    """Return whether ``selection`` (a connection field) selects ``edges`` or ``pageInfo``.

    A direct edges or page-info child, through fragment wrappers
    (``named_children``), matched by Python name. Both read the page's rows, so a
    connection resolves its rows when either is selected and skips them when
    neither is. ``strawberry/relay/utils.py::should_resolve_list_connection_edges``
    asks the same question of the wire names ``edges`` / ``pageInfo`` and answers
    ``False`` under a ``NameConverter`` that spells them otherwise (``page_info``
    under ``auto_camel_case=False``), so ``connection.py::_page_requested`` asks
    this one instead.
    """
    return bool(named_children(selection, _EDGES) or named_children(selection, _PAGE_INFO))


def connection_has_next_page_selected(selection: ConvertedSelection) -> bool:
    """Return whether ``selection`` selects ``pageInfo { hasNextPage }``.

    The ``hasNextPage`` sibling of ``connection_total_count_selected``: a
    direct page-info child (through fragment wrappers, alias-merged via
    ``named_children``), then a direct has-next-page child under it. The one
    has-next-page walk, so plan time and resolve time cannot disagree on it.
    """
    return any(
        direct_child_selected(getattr(page_info, "selections", None) or [], _HAS_NEXT_PAGE)
        for page_info in named_children(selection, _PAGE_INFO)
    )
