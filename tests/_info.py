"""Real Strawberry ``Info`` objects for tests that call a resolver-side entry point directly.

A package entry point that takes ``strawberry.Info`` reads it the way a resolver does:
``context``, ``selected_fields``, ``path``, ``schema`` (and its config), ``field_name``,
``variable_values``. ``make_info`` builds the object Strawberry's resolver wrapper builds,
the schema's ``info_class`` over a graphql-core ``GraphQLResolveInfo`` and a
``StrawberryField``, from a one-field operation parsed (not validated) against a small
schema, so each test states only what it varies. ``response_path`` builds the graphql-core
response path a resolver several levels deep sees.

The operation keyword (``query`` / ``mutation`` / ``subscription``) and a whole document with
several operations are both accepted: the document is parsed, never validated, so the
small schema needs no mutation or subscription root. Every built info's ``parent_type`` is
that schema's query root, which publishes the default field ``field`` and a
``connectionField`` returning an ``XConnection`` (``edges { node }``, ``pageInfo``,
``totalCount``), so a selection under either carries the Python names its fields were
published from. Its ``return_type`` is the named field's, or ``field``'s for a name the
schema does not publish.

``unread_info`` is a real ``Info`` that refuses every attribute read. A test whose claim is
that the path under test never reads ``info`` passes it: any read fails the test with the
attribute's name, where a placeholder ``None`` would only fail on some reads and pass a
``getattr`` default through.
"""

from collections.abc import Mapping
from typing import TYPE_CHECKING, TypeAlias, TypeGuard, TypeVar

import strawberry
from graphql import (
    FieldNode,
    FragmentDefinitionNode,
    FragmentSpreadNode,
    GraphQLResolveInfo,
    GraphQLResolveInfoHelpers,
    InlineFragmentNode,
    OperationDefinitionNode,
    OperationType,
    get_named_type,
    is_composite_type,
    is_leaf_type,
    parse,
)
from graphql.pyutils import Path, gather_with_cancel
from strawberry.annotation import StrawberryAnnotation
from strawberry.execution import optimized_is_awaitable
from strawberry.schema.config import StrawberryConfig
from strawberry.types.field import StrawberryField
from typing_extensions import override

from django_strawberry_framework.utils.typing import graphql_fields, graphql_type_of

if TYPE_CHECKING:
    from collections.abc import Awaitable, Sequence

    from graphql import (
        GraphQLEnumType,
        GraphQLInterfaceType,
        GraphQLList,
        GraphQLNonNull,
        GraphQLObjectType,
        GraphQLScalarType,
        GraphQLType,
        GraphQLUnionType,
    )

    _GraphQLNullableOutputType: TypeAlias = (
        GraphQLScalarType
        | GraphQLObjectType
        | GraphQLInterfaceType
        | GraphQLUnionType
        | GraphQLEnumType
        | GraphQLList[GraphQLType]
    )
    #: graphql-core's ``GraphQLOutputType``, with the list member it leaves bare
    #: parametrized by ``GraphQLList``'s own bound.
    _GraphQLOutputType: TypeAlias = (
        _GraphQLNullableOutputType | GraphQLNonNull[_GraphQLNullableOutputType]
    )


_ContextT = TypeVar("_ContextT")
_RootT = TypeVar("_RootT")


@strawberry.type
class _XNode:
    """A connection node publishing its own ``total_count``, a name the connection also uses."""

    total_count: int = 0


@strawberry.type
class _XEdge:
    """A connection edge, its node under ``node``."""

    node: _XNode = strawberry.field(default_factory=_XNode)


@strawberry.type
class _XPageInfo:
    """A connection's page info, publishing ``has_next_page``."""

    has_next_page: bool = False


@strawberry.type(name="XConnection")
class _XConnection:
    """A connection shape: ``edges``, ``page_info`` and ``total_count``, by Python name."""

    edges: list[_XEdge] = strawberry.field(default_factory=list)
    page_info: _XPageInfo = strawberry.field(default_factory=_XPageInfo)
    total_count: int = 0


@strawberry.type
class _Query:
    """The query root every built ``Info`` hangs off; no test resolves its fields.

    ``page`` declares the Relay pagination arguments, so the schema publishes their
    default wire names: the optimizer's plan-cache key reads that vocabulary off the
    executing schema.
    """

    field: str = ""
    connection_field: _XConnection = strawberry.field(default_factory=_XConnection)

    @strawberry.field
    def page(
        self,
        first: int | None = None,
        last: int | None = None,
        before: str | None = None,
        after: str | None = None,
    ) -> str:
        """Publish the four Relay pagination arguments; never resolved."""
        del first, last, before, after  # Strawberry derives the arguments; the body never runs
        return ""


_DEFAULT_SCHEMA = strawberry.Schema(query=_Query)


def _is_output_type(value: "GraphQLType") -> "TypeGuard[_GraphQLOutputType]":
    """Whether ``value`` is an output type: graphql-core's ``is_output_type``, as a guard.

    Asked of the named type: a scalar, an enum, an object, an interface or a union
    under any list / non-null wrapping.
    """
    named = get_named_type(value)
    return is_leaf_type(named) or is_composite_type(named)


def _is_awaitable(value: object) -> "TypeGuard[Awaitable[object]]":
    """Strawberry's own resolver predicate, as its executor hands it to a resolve info."""
    return optimized_is_awaitable(value)


def _gather(values: "Sequence[Awaitable[object]]") -> "Awaitable[list[object]]":
    """graphql-core's own resolver gather, as its executor hands it to resolvers."""
    return gather_with_cancel(*values)


def _track(_values: "Sequence[object]") -> None:
    """Track nothing: the helper's info belongs to no running executor."""


def response_path(*keys: str | int) -> Path:
    """Build the graphql-core response path ``keys`` names, outermost key first."""
    path: Path | None = None
    for key in keys:
        path = Path(path, key, None)
    assert path is not None, "a response path needs at least one key"
    return path


def make_info(
    *,
    context: object = None,
    field_name: str | None = None,
    selections: str = "",
    fragments: str = "",
    path: Path | None = None,
    variables: Mapping[str, object] | None = None,
    config: StrawberryConfig | None = None,
    operation: OperationType = OperationType.QUERY,
    document: str | None = None,
    operation_name: str | None = None,
) -> strawberry.Info[object, object]:
    """Build the ``Info`` a resolver for ``field_name`` receives.

    ``selections`` is the GraphQL selection set under the field (``"{ edges totalCount }"``),
    read back through ``Info.selected_fields``; ``fragments`` holds the fragment definitions
    its spreads name. ``operation`` is the operation keyword the one-field document opens
    with. ``document`` replaces that one-field document with a whole document (fragments
    included): the info belongs to the operation ``operation_name`` names (the first one
    when ``None``) and to that operation's first root field (reached through any root
    fragment spread), whose name is the ``field_name`` unless one is given. ``path``
    defaults to the root field's own path. ``variables`` are the operation's variable
    values. ``config`` builds a schema of its own, so ``info.schema.config`` carries it (for
    example ``relay_max_results``). The info's ``return_type`` is the one the schema
    publishes ``field_name`` with, or ``field``'s where the schema has no such field.
    """
    schema = _DEFAULT_SCHEMA if config is None else strawberry.Schema(query=_Query, config=config)
    if document is None:
        assert operation_name is None, "operation_name picks an operation out of a document"
        resolved_name = field_name or "field"
        document = f"{operation.value} {{ {resolved_name} {selections} }} {fragments}"
    else:
        assert not selections, "a whole document carries its own selections"
        assert not fragments, "a whole document carries its own selections"
        assert operation is OperationType.QUERY, "a whole document spells its own operations"
    parsed = parse(document)
    operation_node = next(
        definition
        for definition in parsed.definitions
        if isinstance(definition, OperationDefinitionNode)
        and (operation_name is None or getattr(definition.name, "value", None) == operation_name)
    )
    fragment_map = {
        definition.name.value: definition
        for definition in parsed.definitions
        if isinstance(definition, FragmentDefinitionNode)
    }
    field_node = _first_root_field(operation_node, fragment_map)
    resolved_name = field_name or field_node.name.value
    graphql_schema = schema._schema
    query_type = graphql_schema.query_type
    assert query_type is not None
    published = graphql_fields(query_type)
    return_type = graphql_type_of(published.get(resolved_name, published["field"]))
    assert _is_output_type(return_type), return_type
    raw_info = GraphQLResolveInfo(
        resolved_name,
        [field_node],
        return_type,
        query_type,
        path or response_path(resolved_name),
        graphql_schema,
        fragment_map,
        None,
        operation_node,
        # basedpyright: Strawberry's executor hands resolvers the coerced dict
        # (``StrawberryGraphQLCoreExecutionContext.build_resolve_info``), not graphql-core's
        # ``VariableValues``
        dict(variables or {}),  # pyright: ignore[reportArgumentType]
        context,
        _is_awaitable,
        None,
        GraphQLResolveInfoHelpers(gather=_gather, track=_track),
    )
    field = StrawberryField(python_name=resolved_name, type_annotation=StrawberryAnnotation(str))
    return schema.config.info_class(_raw_info=raw_info, _field=field)


def raw_info_of(info: strawberry.Info[_ContextT, _RootT]) -> GraphQLResolveInfo[object]:
    """The graphql-core resolve info ``info`` wraps."""
    raw_info: GraphQLResolveInfo[object] | None = getattr(info, "_raw_info", None)
    assert raw_info is not None, "a Strawberry Info wraps its graphql-core info at _raw_info"
    return raw_info


def _first_root_field(
    operation: OperationDefinitionNode,
    fragments: Mapping[str, FragmentDefinitionNode],
) -> FieldNode:
    """The operation's first root field, looking through root fragment spreads and inline ones."""
    selections = list(operation.selection_set.selections)
    while selections:
        selection = selections.pop(0)
        if isinstance(selection, FieldNode):
            return selection
        if isinstance(selection, FragmentSpreadNode):
            selections[:0] = fragments[selection.name.value].selection_set.selections
        else:
            assert isinstance(selection, InlineFragmentNode)
            selections[:0] = selection.selection_set.selections
    raise AssertionError("the operation selects no root field")


class _UnreadInfo(strawberry.Info[object, object]):
    """An ``Info`` whose every attribute read fails the test."""

    @override
    def __getattribute__(self, name: str) -> object:
        """Refuse every attribute read; ``type()`` and an exact ``isinstance`` never ask."""
        raise AssertionError(f"read info.{name}; the path under test must not read info")


def unread_info() -> strawberry.Info[object, object]:
    """Build an ``Info`` the path under test must never read (``tests/test_info.py`` proves it)."""
    built = make_info()
    return _UnreadInfo(_raw_info=raw_info_of(built), _field=built._field)
