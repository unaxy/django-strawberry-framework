"""Selection-tree traversal substrate - the AST and converted-selection adapters.

The AST child accessor exposes a node's own selection set to the cache-key
walk, the stamping pass and the document walk. The cache walk in
``optimizer/extension.py`` follows spread definitions and collects
cache-relevant variables, including those referenced by directives at the
spread site. The document walk answers the two questions a resolving connection
asks of its own selection. It converts directive arguments and no selection.

The converted adapter calls Strawberry's converter and stamps names and
arguments from the executing schema. It filters directives, inlines fragments
and preserves response paths for plan construction and for the walker's key-only
check of a forward relation. It also reads and clones the selection shapes the
walker builds. The active optimizer execution frame holds the conversions and
the kept answers.
"""

from __future__ import annotations

from functools import wraps
from types import SimpleNamespace
from typing import TYPE_CHECKING, TypeGuard, cast

from graphql import GraphQLError, get_named_type, is_composite_type, print_ast
from graphql.execution.values import VariableValues, get_argument_values
from graphql.language.ast import FieldNode, FragmentSpreadNode, InlineFragmentNode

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
    return_type_of,
    variable_names,
)

from ._context import converted_selections_memo, selection_answers_memo

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence
    from typing import TypeAlias

    from graphql.language.ast import DirectiveNode, Node, SelectionNode, SelectionSetNode
    from graphql.type.definition import GraphQLField, GraphQLNamedType, GraphQLResolveInfo
    from strawberry.types.nodes import SelectedField, Selection

    from ._context import ConvertedMemoKey, SelectionQuestion

    #: One converted selection as this adapter reads it: a Strawberry
    #: ``SelectedField`` / ``FragmentSpread`` / ``InlineFragment`` or a
    #: ``SimpleNamespace`` clone the walker synthesizes in their shape.
    ConvertedSelection: TypeAlias = Selection | SimpleNamespace
    #: A converted FIELD selection (never a fragment): Strawberry's
    #: ``SelectedField`` or the walker's field-shaped ``SimpleNamespace`` clone.
    FieldSelection: TypeAlias = SelectedField | SimpleNamespace
    #: One field read off the document: its Python name (``None`` for one Strawberry did
    #: not declare), its node, and the named type its own selections are read on.
    DocumentField: TypeAlias = tuple[str | None, FieldNode, GraphQLNamedType | None]

    def _convert_directives(
        _info: GraphQLResolveInfo[object],
        _nodes: Iterable[DirectiveNode],
        /,
    ) -> Mapping[str, Mapping[str, object]]:
        """Return each directive's converted arguments by name: Strawberry's ``convert_directives``.

        ``convert_selections`` puts the same mapping on each selection. Typed for this
        module because upstream annotates ``info`` with graphql-core's bare generic.
        """
        ...

else:
    from strawberry.types.nodes import convert_directives as _convert_directives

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


# Two readers bring one field-node group here more than once in an execution. A
# fragment spread under two aliases reaches the same nodes at two paths, each
# with a plan of its own, and ``walker.py::field_node_is_key_only`` is asked up to
# once per row. graphql-core can build a fresh wrapper list around the same nodes,
# so the memo keys the ordered node ids, which are good for the document of the
# operation that opened the frame. The ``on_execute`` frame owns the memo, so each
# group converts once while the frame is active. An unmanaged call converts fresh.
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
    for every plan built from it and every row ``walker.py::field_node_is_key_only``
    is asked for. A connection's own checks convert no selection
    (``connection_page_requested``, ``connection_total_count_requested``).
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


def _published_field(
    info: GraphQLResolveInfo[object],
    node: FieldNode,
    read_on: GraphQLNamedType | None,
) -> GraphQLField | None:
    """Return the field ``node`` selects on ``read_on``, ``None`` where the schema publishes none."""
    return info.schema.get_field(read_on, node.name.value) if is_composite_type(read_on) else None


def _fragment_scope(
    info: GraphQLResolveInfo[object],
    node: SelectionNode,
    read_on: GraphQLNamedType | None,
) -> tuple[GraphQLNamedType | None, tuple[SelectionNode, ...]] | None:
    """Return the type a fragment's members are read on, and the members; ``None`` for a field.

    That type is the fragment's condition, or ``read_on`` for a typeless ``... { f }``.
    """
    if isinstance(node, InlineFragmentNode):
        condition = node.type_condition
        below = read_on if condition is None else info.schema.get_type(condition.name.value)
        return below, ast_child_selections(node)
    if isinstance(node, FragmentSpreadNode):
        fragment = info.fragments[node.name.value]
        below = info.schema.get_type(fragment.type_condition.name.value)
        return below, ast_child_selections(fragment)
    return None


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
        fragment = _fragment_scope(info, node, read_on)
        if fragment is not None:
            below, members = fragment
            _stamp(info, selection.selections, members, below)
        else:
            field_node = require_instance(node, FieldNode)
            field_def = _published_field(info, field_node, read_on)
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


def _document_fields(
    info: GraphQLResolveInfo[object],
    nodes: Iterable[SelectionNode],
    read_on: GraphQLNamedType | None,
    entered: set[str],
) -> Iterator[DocumentField]:
    """Yield each included field ``nodes`` select on ``read_on``, through fragments.

    One level of the document, read without converting the selection
    (``ast_to_converted_selections`` converts every field below it): a field is yielded with
    the type its own selections are read on, and the caller decides whether to go deeper.
    It shares ``_published_field`` and ``_fragment_scope`` with ``_stamp``, and
    ``should_include`` with the readers of converted selections, so both forms agree on
    which fields a selection holds and on their names.

    ``entered`` names the fragments already walked: following every spread would double the
    walk at each level of fragments that spread twice. A second spread of one adds no field
    to the same level. A caller shares ``entered`` between levels only when a field's level
    does not matter, as for the page.
    """
    for node in nodes:
        if node.directives and not should_include(_convert_directives(info, node.directives)):
            continue
        fragment = _fragment_scope(info, node, read_on)
        if fragment is None:
            field_node = require_instance(node, FieldNode)
            field_def = _published_field(info, field_node, read_on)
            if field_def is None:
                yield None, field_node, None
            else:
                below = get_named_type(graphql_type_of(field_def))
                yield published_python_name(field_def), field_node, below
            continue
        if isinstance(node, FragmentSpreadNode):
            if node.name.value in entered:
                continue
            entered.add(node.name.value)
        below, members = fragment
        yield from _document_fields(info, members, below, entered)


# ---------------------------------------------------------------------------
# AST adapter - graphql-core nodes (``optimizer/extension.py``)
# ---------------------------------------------------------------------------


def ast_child_selections(node: Node) -> tuple[SelectionNode, ...]:
    """Return the AST node's selection-set children as a tuple, or ``()``.

    The optimizer's one reader of a node's selection set, for the cache-key walk in
    ``optimizer/extension.py`` and the walks here. A fragment spread occurrence has no
    selection set of its own. The caller follows the fragment definition to visit its
    children.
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


def should_include(directives: Mapping[str, Mapping[str, object]] | None) -> bool:
    """Return whether a node carrying ``directives`` is selected, by ``@skip`` / ``@include``.

    ``directives`` is Strawberry's mapping of directive name to converted arguments, which
    a converted selection carries and ``_document_fields`` converts from the node.
    """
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
        if is_fragment(selection) or not should_include(selection.directives):
            break
    else:
        # The probe loop found no fragment, so every member is a field selection.
        return cast("Sequence[FieldSelection]", selections)
    result: list[FieldSelection] = []
    for selection in selections:
        if not should_include(selection.directives):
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
        with_runtime_prefix(child, runtime_prefixes)
        for child in members
        if should_include(child.directives)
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
    wrappers only (``direct_child_selected``), matched by its Python name
    ``total_count``, so the answer never depends on the wire name the schema
    publishes it under. The plan asks this of the selection merged across
    aliases; ``connection_total_count_requested`` asks it of one resolving field.
    """
    children: Sequence[ConvertedSelection] = getattr(selection, "selections", None) or []
    return direct_child_selected(children, _TOTAL_COUNT)


def _kept_for_the_operation(question: SelectionQuestion) -> SelectionQuestion:
    """Answer ``question`` from the execution frame, walking the document once per key.

    The connections one field resolves for many parents ask the same thing of the same
    field nodes. The key is the question, the field's return type, the operation's variable
    values and the nodes. The walk also reads the schema and the document's fragments, which
    come with the return type and the nodes. The variable values and the nodes are keyed by
    id and kept beside the answer, so no id is reused while the entry lives. With no frame
    active nothing is kept, and each call walks the document.
    """

    @wraps(question)
    def ask(info: GraphQLResolveInfo[object]) -> bool:
        answers = selection_answers_memo()
        if answers is None:
            return question(info)
        nodes, variables = info.field_nodes, info.variable_values
        key = (
            question,
            return_type_of(info),
            id(variables),
            tuple(map(id, nodes)),
        )
        kept = answers.get(key)
        if kept is None:
            kept = answers[key] = (question(info), variables, nodes)
        return kept[0]

    return ask


def _connection_fields(
    info: GraphQLResolveInfo[object],
    entered: set[str],
) -> Iterator[DocumentField]:
    """Yield the fields selected directly on the connection ``info`` resolves.

    Read from the resolved field's children, on its return type: the executor has already
    looked the field up and applied its directives.
    """
    read_on = get_named_type(return_type_of(info))
    for node in info.field_nodes:
        yield from _document_fields(info, ast_child_selections(node), read_on, entered)


@_kept_for_the_operation
def connection_total_count_requested(info: GraphQLResolveInfo[object]) -> bool:
    """Return whether the connection field ``info`` resolves selects ``totalCount``.

    The resolve-time half of the conditional ``_dst_total_count`` contract, whose plan-time
    half is ``connection_total_count_selected``: a direct child, through fragments only, so
    a ``totalCount`` inside ``edges { node { ... } }`` never makes the outer connection
    count. This half starts at the resolved field's children, read on its return type, and
    its answer is kept while an execution frame is active; without one each call walks again.

    The two are separate walks under the same rules (``_document_fields``). Asked for where
    the plan did not count, ``connection.py::_resolve_from_window`` refuses the window and
    the per-parent pipeline runs, so each parent refused costs queries of its own. Not asked
    for although selected, the field has no value and errors. Neither answers a wrong count.
    """
    return any(name == _TOTAL_COUNT for name, _, _ in _connection_fields(info, set()))


@_kept_for_the_operation
def connection_page_requested(info: GraphQLResolveInfo[object]) -> bool:
    """Return whether the field ``info`` resolves selects a connection's ``edges`` or ``pageInfo``.

    Both read the page's rows, so a connection reads its rows when either is selected and
    none when neither is. Searched at any depth below the resolved field, as Strawberry's
    ``strawberry/relay/utils.py::should_resolve_list_connection_edges`` searches, so a
    ``ListConnection.resolve_connection`` a parent field's resolver calls with its own
    ``info`` still finds the page selected a level or more down. The fields are matched by
    the Python names they were declared under. Strawberry's check matches the wire names
    ``edges`` / ``pageInfo`` and answers ``False`` when a ``NameConverter`` respells each
    one the query selects (``page_info`` alone under ``auto_camel_case=False``), which
    serves an empty page with ``hasNextPage: false``; before strawberry-graphql 0.343.3 it
    also matches a fragment spread named ``edges``. The keyset page, the offset page's
    empty page and the rebound ``_strawberry_patches.py::_edges_requested`` therefore ask
    this alone. The search starts at the resolved field's children, read on its return type,
    and its answer is kept while an execution frame is active; without one each call walks
    again.
    """
    entered: set[str] = set()
    pending = [_connection_fields(info, entered)]
    while pending:
        for name, node, below in pending.pop():
            if name in (_EDGES, _PAGE_INFO):
                return True
            pending.append(_document_fields(info, ast_child_selections(node), below, entered))
    return False


def connection_has_next_page_selected(selection: ConvertedSelection) -> bool:
    """Return whether ``selection`` selects ``pageInfo { hasNextPage }``.

    The ``hasNextPage`` sibling of ``connection_total_count_selected``: a
    direct page-info child (through fragment wrappers, alias-merged via
    ``named_children``), then a direct has-next-page child under it. Only the plan
    asks it: a page answers the flag from how its window was fetched
    (``connection.py::_resolve_from_window``).
    """
    return any(
        direct_child_selected(getattr(page_info, "selections", None) or [], _HAS_NEXT_PAGE)
        for page_info in named_children(selection, _PAGE_INFO)
    )
