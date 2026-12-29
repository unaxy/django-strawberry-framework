"""Tests for the selection-traversal substrate (``optimizer/selections.py``).

Fragment/directive AST helpers and the converted-selection walks over hand-built
selections are not request-observable. Cache-key and window behavior through a real document is
``examples/fakeshop/test_query/test_library_api.py``.
"""

from collections.abc import Callable, Iterable
from types import SimpleNamespace
from typing import TYPE_CHECKING, Annotated

import pytest
import strawberry
from django.utils.text import camel_case_to_spaces
from graphql import parse
from graphql.language.ast import (
    DocumentNode,
    FieldNode,
    OperationDefinitionNode,
    SelectionNode,
)
from strawberry import Info
from strawberry.schema.config import StrawberryConfig
from strawberry.schema.name_converter import HasGraphQLName, NameConverter
from strawberry.types.nodes import FragmentSpread, InlineFragment, SelectedField, Selection
from typing_extensions import override

from django_strawberry_framework.optimizer._context import (
    begin_execution_frame,
    end_execution_frame,
    new_execution_frame,
)
from django_strawberry_framework.optimizer.selections import (
    PYTHON_NAME_ATTR,
    RESPONSE_KEYS_ATTR,
    _fragment_scope,
    _stamp,
    ast_child_selections,
    ast_to_converted_selections,
    connection_has_next_page_selected,
    connection_node_children,
    connection_page_requested,
    connection_total_count_requested,
    connection_total_count_selected,
    direct_child_selected,
    included_field_selections,
    is_fragment,
    named_children,
    node_children_with_runtime_prefix,
    python_arguments,
    response_key,
    response_keys,
    selection_python_name,
    should_include,
)
from django_strawberry_framework.utils._narrowing import is_list, read_attr, require
from tests._idioms import instances_of
from tests._info import make_info, raw_info_of

if TYPE_CHECKING:
    from graphql.type.definition import GraphQLNamedType, GraphQLResolveInfo


def _operation(doc: DocumentNode) -> OperationDefinitionNode:
    """The document's first definition, proven to be its operation."""
    operation = doc.definitions[0]
    assert isinstance(operation, OperationDefinitionNode)
    return operation


def _field(
    name: str,
    selections: list[SimpleNamespace] | None = None,
    directives: dict[str, object] | None = None,
    alias: str | None = None,
    python_name: str | None = None,
) -> SimpleNamespace:
    """A converted field selection stamped with the Python name its field was published from.

    ``python_name`` defaults to ``name`` read back through the default converter's
    camel-casing.
    """
    return SimpleNamespace(
        name=name,
        alias=alias,
        directives=directives or {},
        arguments={},
        selections=selections or [],
        **{
            PYTHON_NAME_ATTR: python_name
            if python_name is not None
            else camel_case_to_spaces(name).replace(" ", "_"),
        },
    )


def _fragment(
    selections: Iterable[SimpleNamespace] | None = None,
    directives: dict[str, object] | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        type_condition="T",
        directives=directives or {},
        selections=selections or [],
    )


# ---------------------------------------------------------------------------
# AST adapter
# ---------------------------------------------------------------------------


def test_ast_child_selections_returns_children_or_empty() -> None:
    """A field with a selection set yields its children; a leaf yields ``()``."""
    doc = parse("{ a { b c } d }")
    operation = _operation(doc)
    field_a, field_d = ast_child_selections(operation)
    assert {c.name.value for c in instances_of(FieldNode, ast_child_selections(field_a))} == {
        "b",
        "c",
    }
    assert ast_child_selections(field_d) == ()  # scalar leaf, no selection_set.


def test_stamp_refuses_a_selection_node_the_parser_never_builds() -> None:
    """A selection-set member other than a field or a fragment is a forged AST, refused.

    graphql-core's parser builds only field, inline-fragment and fragment-spread
    nodes into a selection set, so the field branch reads a ``FieldNode`` and any
    other ``SelectionNode`` raises before a selection is stamped.
    """

    class _ForeignSelection(SelectionNode):
        __slots__ = ()

    selection = SelectedField(name="x", directives={}, arguments={}, selections=[])
    with pytest.raises(
        TypeError,
        match="expected an instance of FieldNode, got _ForeignSelection",
    ):
        _stamp(raw_info_of(make_info()), [selection], [_ForeignSelection()], None)
    assert not hasattr(selection, PYTHON_NAME_ATTR)


# ---------------------------------------------------------------------------
# Converted-selection adapter
# ---------------------------------------------------------------------------


def test_is_fragment_discriminates_on_type_condition() -> None:
    """A selection with ``type_condition`` is a fragment; a field is not."""
    assert is_fragment(_fragment()) is True
    assert is_fragment(_field("a")) is False


@pytest.mark.parametrize(
    ("directives", "included"),
    [
        (None, True),
        ({}, True),
        ({"skip": {"if": True}}, False),
        ({"skip": {"if": False}}, True),
        ({"include": {"if": False}}, False),
        ({"include": {"if": True}}, True),
        ({"skip": {"if": True}, "include": {"if": True}}, False),
        ({"skip": {"if": None}}, True),
    ],
)
def test_should_include_honors_skip_and_include(
    directives: dict[str, dict[str, object]] | None,
    *,
    included: bool,
) -> None:
    """``@skip(if: true)`` and ``@include(if: false)`` each exclude; a non-boolean decides nothing."""
    assert should_include(directives) is included


def test_response_key_prefers_alias() -> None:
    """``response_key`` returns the alias when present, else the field name."""
    assert response_key(_field("a")) == "a"
    assert response_key(_field("a", alias="b")) == "b"


def test_response_keys_reads_merged_marker_or_falls_back() -> None:
    """``response_keys`` reads the optimizer marker, else falls back to the single key."""
    assert response_keys(_field("a", alias="b")) == ("b",)
    merged = _field("a")
    setattr(merged, RESPONSE_KEYS_ATTR, ["b", "c"])
    assert response_keys(merged) == ("b", "c")


def test_included_field_selections_inlines_fragments_and_filters_directives() -> None:
    """Fragment bodies are inlined and ``@skip``-ped fields dropped, flat."""
    selections = [
        _field("keep"),
        _field("dropped", directives={"skip": {"if": True}}),
        _fragment(selections=[_field("from_fragment")]),
    ]
    names = [s.name for s in included_field_selections(selections)]
    assert names == ["keep", "from_fragment"]


def test_named_children_recurses_through_fragments() -> None:
    """``named_children`` finds direct children of ``name`` through fragment wrappers."""
    connection = _field(
        "booksConnection",
        selections=[
            _field("edges", selections=[_field("node")]),
            _fragment(selections=[_field("edges", selections=[_field("node")])]),
            _field("pageInfo"),
        ],
    )
    edges = named_children(connection, "edges")
    assert len(edges) == 2  # the direct edges + the fragment-wrapped edges.


def test_node_children_with_runtime_prefix_clones_with_prefix() -> None:
    """Node children are cloned carrying the connection-aware runtime prefix."""
    node = _field("node", selections=[_field("title"), _field("author")])
    children = node_children_with_runtime_prefix(node, runtime_prefixes=(("booksConnection",),))
    assert {read_attr(c, "name") for c in children} == {"title", "author"}
    assert all(
        read_attr(c, "_optimizer_runtime_prefixes") == [("booksConnection",)] for c in children
    )


def test_connection_node_children_unwraps_edges_node_with_prefixes() -> None:
    """``connection_node_children`` owns the edges->node composition + prefix walk."""
    connection = _field(
        "booksConnection",
        selections=[
            _field(
                "edges",
                selections=[
                    _field("node", selections=[_field("title"), _field("author")]),
                ],
            ),
            _field("totalCount"),
            _fragment(
                selections=[
                    _field(
                        "edges",
                        alias="more",
                        selections=[
                            _field("node", selections=[_field("isbn")]),
                        ],
                    ),
                ],
            ),
        ],
    )
    children = connection_node_children(
        connection,
        runtime_prefixes=(("booksConnection",),),
    )
    by_name = {read_attr(c, "name"): c for c in children}
    assert set(by_name) == {"title", "author", "isbn"}
    assert read_attr(by_name["title"], "_optimizer_runtime_prefixes") == [
        ("booksConnection", "edges", "node"),
    ]
    assert read_attr(by_name["isbn"], "_optimizer_runtime_prefixes") == [
        ("booksConnection", "more", "node"),
    ]


def test_connection_node_children_empty_without_edges_node() -> None:
    """Scalar-only connection selections yield no node children."""
    connection = _field(
        "booksConnection",
        selections=[_field("totalCount"), _field("pageInfo")],
    )
    assert connection_node_children(connection, runtime_prefixes=(("booksConnection",),)) == []


# ---------------------------------------------------------------------------
# direct_child_selected -- the connection totalCount detection
# ---------------------------------------------------------------------------


def test_direct_child_selected_matches_direct_and_fragment_wrapped() -> None:
    """A direct ``totalCount`` and a fragment-wrapped one both match."""
    direct = [_field("edges"), _field("totalCount")]
    assert direct_child_selected(direct, "total_count") is True

    wrapped = [_field("edges"), _fragment(selections=[_field("totalCount")])]
    assert direct_child_selected(wrapped, "total_count") is True


def test_direct_child_selected_honors_skip_include() -> None:
    """A directive-excluded ``totalCount`` does NOT match, direct or fragment-wrapped.

    ``direct_child_selected`` is a converted-selection walk and must apply the same
    ``should_include`` gate as ``included_field_selections`` / ``named_children``:
    Strawberry's ``convert_selections`` carries live ``@skip`` / ``@include`` args on
    the selection (it does not pre-drop the node), so a ``totalCount @skip(if: true)``
    that reaches the connection resolver would otherwise fire a spurious ``COUNT``.
    The ``@skip(if: false)`` / ``@include(if: true)`` cases still match.
    """
    # Direct field excluded by @skip(if: true) / @include(if: false).
    assert (
        direct_child_selected(
            [_field("edges"), _field("totalCount", directives={"skip": {"if": True}})],
            "total_count",
        )
        is False
    )
    assert (
        direct_child_selected(
            [_field("totalCount", directives={"include": {"if": False}})],
            "total_count",
        )
        is False
    )
    # A @skip(if: true) fragment shell prunes its whole subtree, hiding totalCount.
    assert (
        direct_child_selected(
            [_fragment(selections=[_field("totalCount")], directives={"skip": {"if": True}})],
            "total_count",
        )
        is False
    )
    # Directives that resolve to "keep" still match (no over-pruning).
    assert (
        direct_child_selected(
            [_field("totalCount", directives={"skip": {"if": False}})],
            "total_count",
        )
        is True
    )
    assert (
        direct_child_selected(
            [_fragment(selections=[_field("totalCount")], directives={"include": {"if": True}})],
            "total_count",
        )
        is True
    )


def test_direct_child_selected_ignores_nested_field_selections() -> None:
    """A ``totalCount`` nested inside a regular field's selections does NOT match.

    The load-bearing contract for nested connections: a node-level ``totalCount``
    deep inside ``edges { node { ... } }`` must not trip the OUTER connection's
    count predicate (only fragment wrappers are descended, not regular fields).
    """
    roots = [
        _field("edges", selections=[_field("node", selections=[_field("totalCount")])]),
        _field("pageInfo"),
    ]
    assert direct_child_selected(roots, "total_count") is False


def test_ast_to_converted_selections_memoized_per_execution() -> None:
    """The converted-selection tree is reused within one installed memo lifecycle.

    A plan built at a second path and ``walker.py::field_node_is_key_only`` asked
    for another row can each bring a rebuilt wrapper around the same ordered field
    nodes. The execution memo keys the node identities, returning the same converted
    list for that group. Without a frame, each call converts fresh.
    """
    doc = parse("{ items { name } books { title } }")
    field_nodes = instances_of(FieldNode, _operation(doc).selection_set.selections)
    info = raw_info_of(make_info())
    single = field_nodes[:1]

    frame = begin_execution_frame(new_execution_frame({}, nested=False))
    try:
        first = ast_to_converted_selections(info, single)
        assert ast_to_converted_selections(info, single) is first  # single-node id key
        pair = ast_to_converted_selections(info, field_nodes)
        # The package key uses node ids, so a rebuilt wrapper still hits.
        assert ast_to_converted_selections(info, list(field_nodes)) is pair
    finally:
        end_execution_frame(frame)

    # No memo installed: every call converts fresh.
    assert ast_to_converted_selections(info, single) is not first


def test_included_field_selections_returns_input_list_when_already_flat() -> None:
    """The fragment-free, fully-included shape passes through without a rebuild.

    The common query shape (no fragments, nothing directive-excluded) would
    flatten to an identical list, so the helper returns the INPUT list object -
    the walker calls this once per level, and both callers only iterate the
    result. A fragment or a directive-excluded field anywhere forces the
    rebuild path (asserted via identity: the result is a fresh list).
    """
    flat = [_field("a"), _field("b")]
    assert included_field_selections(flat) is flat

    # ``@include(if: False)``-excluded field: rebuild (a fresh, filtered list).
    with_excluded = [_field("a"), _field("b", directives={"include": {"if": False}})]
    rebuilt = included_field_selections(with_excluded)
    assert rebuilt is not with_excluded
    assert [s.name for s in rebuilt] == ["a"]

    # Fragment present: rebuild with the fragment body inlined.
    with_fragment = [_field("a"), _fragment(selections=[_field("c")])]
    inlined = included_field_selections(with_fragment)
    assert inlined is not with_fragment
    assert [s.name for s in inlined] == ["a", "c"]


def _count_observers(selection: SimpleNamespace) -> tuple[bool, bool]:
    """Return ``(totalCount selected, hasNextPage selected)`` for one connection selection."""
    return (
        connection_total_count_selected(selection),
        connection_has_next_page_selected(selection),
    )


def test_connection_count_observers_matrix() -> None:
    """The two count observers fire on ``totalCount`` / ``pageInfo.hasNextPage`` only.

    The plan-time half of the conditional ``_dst_total_count`` contract
    (spec-033 Decision 4): cursors and ``hasPreviousPage`` derive from the row
    number alone, so neither keeps the count; fragment wrappers are descended
    at both levels; directive-excluded observers do not fire (live ``@skip``
    args are already evaluated on converted selections).
    """
    edges_only = _field("conn", selections=[_field("edges", selections=[_field("node")])])
    assert _count_observers(edges_only) == (False, False)

    total = _field("conn", selections=[_field("edges"), _field("totalCount")])
    assert _count_observers(total) == (True, False)

    has_next = _field(
        "conn",
        selections=[_field("pageInfo", selections=[_field("hasNextPage")])],
    )
    assert _count_observers(has_next) == (False, True)

    previous_only = _field(
        "conn",
        selections=[
            _field("pageInfo", selections=[_field("hasPreviousPage"), _field("endCursor")]),
        ],
    )
    assert _count_observers(previous_only) == (False, False)

    # Fragment wrappers descend at the connection level AND inside pageInfo.
    fragment_wrapped = _field(
        "conn",
        selections=[
            _fragment(
                selections=[
                    _field("pageInfo", selections=[_fragment(selections=[_field("hasNextPage")])]),
                ],
            ),
        ],
    )
    assert _count_observers(fragment_wrapped) == (False, True)

    # Directive-excluded observers do not fire.
    skipped = _field(
        "conn",
        selections=[_field("totalCount", directives={"skip": {"if": True}})],
    )
    assert _count_observers(skipped) == (False, False)

    # A node-level totalCount deep inside edges { node { ... } } is the INNER
    # connection's business, not this one's.
    nested_only = _field(
        "conn",
        selections=[
            _field(
                "edges",
                selections=[_field("node", selections=[_field("totalCount")])],
            ),
        ],
    )
    assert _count_observers(nested_only) == (False, False)


def test_connection_predicates_match_python_names_not_wire_names() -> None:
    """Each connection walk matches the stamped Python name, whatever the wire name.

    A selection published under ``count`` / ``paging`` / ``more`` / ``links`` /
    ``item`` from ``total_count`` / ``page_info`` / ``has_next_page`` / ``edges`` /
    ``node`` is the connection's own field; one spelled ``totalCount`` on the wire
    but published from another name is not.
    """
    connection = _field(
        "conn",
        selections=[
            _field("count", python_name="total_count"),
            _field(
                "paging",
                python_name="page_info",
                selections=[_field("more", python_name="has_next_page")],
            ),
            _field(
                "links",
                python_name="edges",
                selections=[
                    _field("item", python_name="node", selections=[_field("title")]),
                ],
            ),
        ],
    )
    assert _count_observers(connection) == (True, True)
    node_children = connection_node_children(connection, runtime_prefixes=(("conn",),))
    assert [read_attr(child, "name") for child in node_children] == ["title"]
    assert read_attr(node_children[0], "_optimizer_runtime_prefixes") == [
        ("conn", "links", "item"),
    ]

    impostor = _field("conn", selections=[_field("totalCount", python_name="tally")])
    assert _count_observers(impostor) == (False, False)


def test_ast_to_converted_selections_converts_anonymous_and_named_fragments() -> None:
    """``ast_to_converted_selections`` converts field nodes, named/anonymous fragments, and spreads.

    A resolve info's field nodes are field nodes, so the fragments sit under one.
    """
    doc = parse(
        "query Q($incl: Boolean!) { root { "
        "  item(id: 1) @include(if: $incl) { name } "
        "  ... on Book { title } "
        "  ... { isbn } "
        "  ...Frag "
        "} } "
        "fragment Frag on Author { penName }",
    )
    operation = doc.definitions[0]
    assert isinstance(operation, OperationDefinitionNode)
    field_nodes = instances_of(FieldNode, operation.selection_set.selections)
    info = raw_info_of(
        make_info(
            fragments="fragment Frag on Author { penName }",
            variables={"incl": True},
        ),
    )

    (root,) = ast_to_converted_selections(info, field_nodes)
    assert isinstance(root, SelectedField)
    converted = root.selections
    assert len(converted) == 4

    # 1. SelectedField with arguments, directives, and children
    field_sel = converted[0]
    assert isinstance(field_sel, SelectedField)
    assert field_sel.name == "item"
    assert field_sel.arguments == {"id": "1"}
    assert field_sel.directives == {"include": {"if": True}}
    assert len(field_sel.selections) == 1
    assert isinstance(field_sel.selections[0], SelectedField)
    assert field_sel.selections[0].name == "name"

    # 2. Named InlineFragment
    inline_named = converted[1]
    assert isinstance(inline_named, InlineFragment)
    assert inline_named.type_condition == "Book"
    assert len(inline_named.selections) == 1
    assert isinstance(inline_named.selections[0], SelectedField)
    assert inline_named.selections[0].name == "title"

    # 3. Anonymous InlineFragment (type_condition is None, never crashes)
    inline_anon = converted[2]
    assert isinstance(inline_anon, InlineFragment)
    assert inline_anon.type_condition is None
    assert len(inline_anon.selections) == 1
    assert isinstance(inline_anon.selections[0], SelectedField)
    assert inline_anon.selections[0].name == "isbn"

    # 4. FragmentSpread (spreads to definition in info.fragments)
    spread = converted[3]
    assert isinstance(spread, FragmentSpread)
    assert spread.name == "Frag"
    assert spread.type_condition == "Author"
    assert len(spread.selections) == 1
    assert isinstance(spread.selections[0], SelectedField)
    assert spread.selections[0].name == "penName"


def test_connection_total_count_and_has_next_page_selected_direct() -> None:
    """``connection_total_count_selected`` and ``connection_has_next_page_selected`` isolate their paths."""
    total_only = _field("conn", selections=[_field("totalCount")])
    assert connection_total_count_selected(total_only) is True
    assert connection_has_next_page_selected(total_only) is False

    next_only = _field(
        "conn",
        selections=[_field("pageInfo", selections=[_field("hasNextPage")])],
    )
    assert connection_total_count_selected(next_only) is False
    assert connection_has_next_page_selected(next_only) is True

    prev_only = _field(
        "conn",
        selections=[_field("pageInfo", selections=[_field("hasPreviousPage")])],
    )
    assert connection_total_count_selected(prev_only) is False
    assert connection_has_next_page_selected(prev_only) is False


def _counts_the_connection(selections: str, fragments: str = "") -> bool:
    """What ``connection_total_count_requested`` answers for a connection's own selection."""
    info = make_info(field_name="connectionField", selections=selections, fragments=fragments)
    return connection_total_count_requested(raw_info_of(info))


def test_total_count_requested_true_when_selected() -> None:
    """A connection selecting ``totalCount`` counts."""
    assert _counts_the_connection("{ edges totalCount }") is True


def test_total_count_requested_false_when_absent() -> None:
    """A connection selecting its page alone does not count."""
    assert _counts_the_connection("{ edges pageInfo }") is False


def test_total_count_requested_scoped_to_direct_children() -> None:
    """A ``totalCount`` nested in ``edges { node { ... } }`` does not count the connection.

    The node publishes a ``total_count`` of its own, so the name alone does not decide.
    """
    assert _counts_the_connection("{ edges { node { totalCount } } pageInfo }") is False


def test_total_count_requested_recurses_through_fragments() -> None:
    """A ``totalCount`` reached through a fragment on the connection counts it."""
    fields = "fragment ConnFields on XConnection { totalCount }"
    assert _counts_the_connection("{ edges ...ConnFields }", fields) is True
    assert _counts_the_connection("{ ... on XConnection { pageInfo } }") is False


@pytest.mark.parametrize("levels", [2, 8])
@pytest.mark.parametrize("ask", [connection_page_requested, connection_total_count_requested])
def test_a_fragment_spread_twice_is_walked_once(
    monkeypatch: pytest.MonkeyPatch,
    ask: Callable[["GraphQLResolveInfo[object]"], bool],
    levels: int,
) -> None:
    """The nodes a check reads grow with the document, not with the paths through its fragments.

    Each fragment spreads the next one twice, so following every spread would double the
    walk at each level.
    """
    chain = "".join(
        f"fragment F{level} on XConnection {{ ...F{level + 1} ...F{level + 1} }} "
        for level in range(levels)
    )
    info = make_info(
        field_name="connectionField",
        selections="{ ...F0 }",
        fragments=f"{chain} fragment F{levels} on XConnection {{ __typename }}",
    )
    read: list[SelectionNode] = []

    def _scope(
        raw_info: "GraphQLResolveInfo[object]",
        node: SelectionNode,
        read_on: "GraphQLNamedType | None",
    ) -> "tuple[GraphQLNamedType | None, tuple[SelectionNode, ...]] | None":
        read.append(node)
        return _fragment_scope(raw_info, node, read_on)

    monkeypatch.setattr(f"{_fragment_scope.__module__}._fragment_scope", _scope)

    assert ask(raw_info_of(info)) is False
    # Its spread, two spreads in each fragment of the chain, the last one's member.
    assert len(read) == 2 * levels + 2


def test_kept_answers_are_apart_by_question_and_field_nodes() -> None:
    """Each question keeps its own answer for each group of field nodes, a merged field's included."""
    page = raw_info_of(make_info(field_name="connectionField", selections="{ edges }"))
    count = raw_info_of(make_info(field_name="connectionField", selections="{ totalCount }"))
    # The nodes alone differ, so nothing else in a key can keep the answers apart.
    count = page._replace(field_nodes=count.field_nodes)
    merged = page._replace(field_nodes=[*page.field_nodes, *count.field_nodes])

    scope = begin_execution_frame(new_execution_frame({}, nested=False))
    try:
        assert [
            (connection_page_requested(info), connection_total_count_requested(info))
            for info in (page, count, merged)
        ] == [(True, False), (False, True), (True, True)]
    finally:
        end_execution_frame(scope)


@strawberry.type
class _Linked:
    """Publishes ``links`` under the wire name a connection publishes its ``edges`` under."""

    links: list[str] = strawberry.field(name="edges", default_factory=list)


def test_one_field_node_on_two_return_types_is_read_on_each() -> None:
    """An answer kept for one return type is not given for another the same node resolves on.

    ``edges`` is the connection's page on ``XConnection`` and another field on ``_Linked``.
    The answers last as long as the frame.
    """
    linked = strawberry.Schema(query=_Linked)._schema.query_type
    assert linked is not None
    on_connection = raw_info_of(make_info(field_name="connectionField", selections="{ edges }"))
    on_linked = on_connection._replace(return_type=linked)

    scope = begin_execution_frame(new_execution_frame({}, nested=False))
    try:
        assert connection_page_requested(on_connection) is True
        assert connection_page_requested(on_linked) is False
        assert connection_page_requested(on_connection) is True
        assert len(scope.frame.selection_answers) == 2
    finally:
        end_execution_frame(scope)
    assert scope.frame.selection_answers == {}


@strawberry.type
class _Shelf:
    @strawberry.field
    def books(self, first: int | None = None) -> list[str]:
        del first  # Strawberry derives the argument from it; the body never runs
        return []


@strawberry.type
class _Desk:
    label: str = ""


@strawberry.type
class _UnionQuery:
    @strawberry.field
    def place(
        self,
        info: Info[object, object],
    ) -> Annotated[_Shelf | _Desk, strawberry.union("Place")]:
        _CAPTURED.append(
            ast_to_converted_selections(raw_info_of(info), raw_info_of(info).field_nodes),
        )
        return _Shelf()


class _RenameFirst(NameConverter):
    """Publishes ``first`` as ``take``."""

    @override
    def get_graphql_name(self, obj: HasGraphQLName) -> str:
        name = super().get_graphql_name(obj)
        return "take" if name == "first" else name


_CAPTURED: list[list[Selection]] = []


def test_converter_keys_arguments_by_python_name_under_a_union() -> None:
    """A union's own ``__typename`` carries no arguments; a member's field carries them by Python name.

    No fakeshop schema publishes a union, so the union arm of the published-field
    read is reached here: the union has no field map, and the fragment's type
    condition hands the member type to the field below it.
    """
    schema = strawberry.Schema(
        query=_UnionQuery,
        config=StrawberryConfig(name_converter=_RenameFirst()),
    )
    _CAPTURED.clear()
    result = schema.execute_sync(
        "query Q($n: Int) { place { __typename ... on Shelf { books(take: $n) } } }",
        variable_values={"n": 2},
    )
    assert result.errors is None, result.errors
    (place,) = _CAPTURED.pop()
    assert selection_python_name(place) == "place"
    typename, fragment = require(read_attr(place, "selections"), is_list)
    assert python_arguments(typename) == {}
    assert selection_python_name(typename) is None
    (books,) = require(read_attr(fragment, "selections"), is_list)
    assert selection_python_name(books) == "books"
    assert python_arguments(books) == {"first": 2}
    assert read_attr(books, "arguments") == {"take": 2}
