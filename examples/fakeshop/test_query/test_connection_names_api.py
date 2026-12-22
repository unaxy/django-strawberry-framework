"""Live connection selection names and row-fetch elision under schema name conversion.

A holder is required for this consumer configuration: one library declaration is served under
both the default converter and a converter renaming every Relay selection and its page-size
argument. Offset and keyset variants share the same real Genre rows and native package mounts.
A node field whose arguments do not coerce leaves its error to the field that resolves it.
Two node types of one name, which a converter names apart with their connections and edges,
each serve their own rows and fields.
"""

import asyncio
from typing import ClassVar

import pytest
import strawberry
from apps.library import models
from django.db.models import QuerySet
from graphql_client import (
    JSONObject,
    RecordCompiledSql,
    SchemaMount,
    json_at,
    json_list,
    post_graphql,
    response_json,
)
from strategy_schemas import make_django_type
from strawberry import relay
from strawberry.schema.name_converter import HasGraphQLName, NameConverter
from strawberry.types.base import StrawberryObjectDefinition, get_object_definition
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.utils.typing import peel_strawberry_containers


class _RelayNameConverter(NameConverter):
    """Publish consumer-selected wire names for all Relay page inputs and outputs."""

    _NAMES: ClassVar[dict[str, str]] = {
        "edges": "rows",
        "node": "entry",
        "pageInfo": "window",
        "totalCount": "size",
        "first": "take",
    }

    @override
    def get_graphql_name(self, obj: HasGraphQLName) -> str:
        published = super().get_graphql_name(obj)
        return self._NAMES.get(published, published)


_MOUNT = SchemaMount(__name__, "graphql-names/", async_route="graphql-names-async/")
urlpatterns = _MOUNT.urlpatterns


def _schema(*, keyset: bool, renamed: bool) -> DjangoSchema:
    """Rung 3: two mutually exclusive cursor declarations under alternate consumer converters."""

    class NamedGenreType(DjangoType):
        class Meta:
            model = models.Genre
            fields = ("id", "name")
            interfaces = (relay.Node,)
            connection = {"total_count": True}
            cursor_field = ("name", "id") if keyset else None

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[models.Genre],
            info: strawberry.Info,
        ) -> QuerySet[models.Genre]:
            return queryset.order_by("name", "pk")

    finalize_django_types()

    @strawberry.type
    class Query:
        genres: DjangoConnection[NamedGenreType] = DjangoConnectionField(NamedGenreType)

    converter = _RelayNameConverter() if renamed else NameConverter()
    return DjangoSchema(query=Query, config=strawberry_config(name_converter=converter))


def _post(
    schema: strawberry.Schema,
    document: str,
    color: str,
    variables: JSONObject | None = None,
) -> JSONObject:
    """Drive a real native transport, reading the held schema only when the request arrives."""
    with _MOUNT.serving(schema):
        if color == "sync":
            return response_json(
                post_graphql(document, variables=variables, url="/graphql-names/"),
            )
        response = asyncio.run(
            AsyncTestClient("/graphql-names-async/").query(
                document,
                variables,
                assert_no_errors=False,
            ),
        )
        assert response.response.status_code == 200
        return response_json(response.response)


_DEFAULT_NAMES = (
    "edges",
    "node",
    "pageInfo",
    "totalCount",
    "first",
)
_RENAMED_NAMES = (
    "rows",
    "entry",
    "window",
    "size",
    "take",
)


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("keyset", [False, True], ids=["offset", "keyset"])
@pytest.mark.parametrize(
    ("renamed", "names"),
    [(False, _DEFAULT_NAMES), (True, _RENAMED_NAMES)],
    ids=["default-names", "renamed"],
)
@pytest.mark.parametrize("color", ["sync", "async"])
@pytest.mark.parametrize(
    ("selection", "statements"),
    [
        pytest.param("edges", (0, [True]), id="edges"),
        pytest.param("page-info", (0, [True]), id="page-info"),
        pytest.param("count", (1, list[bool]()), id="count"),
        pytest.param("typename", (0, list[bool]()), id="typename"),
    ],
)
def test_connection_selected_pages_and_unselected_rows_follow_wire_names(
    record_compiled_sql: RecordCompiledSql,
    selection: str,
    statements: tuple[int, list[bool]],
    color: str,
    names: tuple[str, str, str, str, str],
    *,
    keyset: bool,
    renamed: bool,
) -> None:
    """Each transport fetches selected pages and counts without fetching unselected node rows.

    ``statements`` is the genre read's shape: its ``COUNT(`` statements, then one flag per
    row statement saying it windows the page with ``LIMIT 3``.
    """
    for name in ("C", "A", "B"):
        models.Genre.objects.create(name=name)
    schema = _schema(keyset=keyset, renamed=renamed)
    edge, node, page, count, first = names
    documents = {
        "edges": (
            edge + " { " + node + " { name } }",
            {edge: [{node: {"name": "A"}}, {node: {"name": "B"}}]},
        ),
        "page-info": (
            page + " { hasNextPage hasPreviousPage }",
            {page: {"hasNextPage": True, "hasPreviousPage": False}},
        ),
        "count": (count, {count: 3}),
        "typename": ("__typename", {"__typename": "NamedGenreTypeConnection"}),
    }
    fields, expected = documents[selection]
    sql = record_compiled_sql('FROM "library_genre"')
    payload = _post(schema, "{ genres(" + first + ": 2) { " + fields + " } }", color)
    assert payload == {"data": {"genres": expected}}, payload
    count_sql = [statement for statement in sql if "COUNT(" in statement.upper()]
    row_sql = [statement for statement in sql if "COUNT(" not in statement.upper()]
    assert (
        len(count_sql),
        ["LIMIT 3" in statement.upper() for statement in row_sql],
    ) == statements, sql


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_a_last_only_page_selecting_only_the_count_runs_no_row_query(
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A ``last``-only page that selects only the count runs the count and no row query."""
    for name in ("C", "A", "B"):
        models.Genre.objects.create(name=name)
    schema = _schema(keyset=False, renamed=False)
    sql = record_compiled_sql('FROM "library_genre"')
    payload = _post(schema, "{ genres(last: 2) { totalCount } }", "async")
    assert payload == {"data": {"genres": {"totalCount": 3}}}, payload
    count_sql = [statement for statement in sql if "COUNT(" in statement.upper()]
    row_sql = [statement for statement in sql if "COUNT(" not in statement.upper()]
    assert len(count_sql) == 1, sql
    assert row_sql == [], sql


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("keyset", [False, True], ids=["offset", "keyset"])
@pytest.mark.parametrize("color", ["sync", "async"])
def test_renamed_connection_selection_survives_aliases_and_anonymous_fragments(
    record_compiled_sql: RecordCompiledSql,
    color: str,
    *,
    keyset: bool,
) -> None:
    """Aliases retain response keys while anonymous fragments retain the renamed page selection."""
    for name in ("C", "A", "B"):
        models.Genre.objects.create(name=name)
    schema = _schema(keyset=keyset, renamed=True)
    sql = record_compiled_sql('FROM "library_genre"')
    payload = _post(
        schema,
        "{ page: genres(take: 2) { ... { picked: rows { entry { name } } } } }",
        color,
    )
    assert payload == {
        "data": {"page": {"picked": [{"entry": {"name": "A"}}, {"entry": {"name": "B"}}]}},
    }, payload
    assert len(sql) == 1, sql
    assert "COUNT(" not in sql[0].upper(), sql
    assert "LIMIT 3" in sql[0].upper(), sql


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("keyset", [False, True], ids=["offset", "keyset"])
@pytest.mark.parametrize("color", ["sync", "async"])
def test_a_fragment_named_edges_does_not_select_the_connection_field(
    record_compiled_sql: RecordCompiledSql,
    color: str,
    *,
    keyset: bool,
) -> None:
    """A fragment name is not a published field: typename alone performs no row query."""
    for name in ("C", "A", "B"):
        models.Genre.objects.create(name=name)
    schema = _schema(keyset=keyset, renamed=False)
    sql = record_compiled_sql('FROM "library_genre"')
    payload = _post(
        schema,
        "{ genres(first: 2) { ...edges } } fragment edges on NamedGenreTypeConnection { __typename }",
        color,
    )
    assert payload == {"data": {"genres": {"__typename": "NamedGenreTypeConnection"}}}, payload
    assert sql == []


def _shout_schema() -> DjangoSchema:
    """A connection whose node publishes a field with a non-null argument."""

    class ShoutGenreType(DjangoType):
        class Meta:
            model = models.Genre
            fields = ("id", "name")
            interfaces = (relay.Node,)

        @strawberry.field
        @staticmethod
        def shout(root: strawberry.Parent[models.Genre], times: int) -> str | None:
            return root.name * times

    finalize_django_types()

    @strawberry.type
    class Query:
        genres: DjangoConnection[ShoutGenreType] = DjangoConnectionField(ShoutGenreType)

    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(query=Query, config=strawberry_config(), extensions=[lambda: optimizer])


def _post_shout(directive: str, color: str) -> JSONObject:
    """Post a node field whose ``$n`` variable carries ``null`` to its non-null ``times``."""
    models.Genre.objects.create(name="A")
    document = (
        "query($n: Int = 2) { genres(first: 1) { edges { node { name shout(times: $n) "
        + directive
        + " } } } }"
    )
    return _post(_shout_schema(), document, color, {"n": None})


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("color", ["sync", "async"])
@pytest.mark.parametrize(
    "directive",
    ["@skip(if: true)", "@include(if: false)"],
    ids=["skip", "include"],
)
def test_an_argument_a_directive_leaves_out_never_coerces(color: str, directive: str) -> None:
    """A field a directive leaves out never resolves, so the request answers its siblings.

    The planner reads the node field's arguments without coercing them; the selected
    field's coercion error is
    ``test_an_argument_that_does_not_coerce_fails_only_the_field_that_resolves_it``.
    """
    assert _post_shout(directive, color) == {
        "data": {"genres": {"edges": [{"node": {"name": "A"}}]}},
    }


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("color", ["sync", "async"])
def test_an_argument_that_does_not_coerce_fails_only_the_field_that_resolves_it(
    color: str,
) -> None:
    """The planner reads a node field's arguments; the executor owns their coercion error.

    A nullable variable with a non-null default may carry ``null`` to a non-null argument:
    the selected field answers the coercion error at its own path and its siblings resolve.
    """
    assert _post_shout("", color) == {
        "data": {"genres": {"edges": [{"node": {"name": "A", "shout": None}}]}},
        "errors": [
            {
                "message": (
                    "Argument 'times' has invalid value: Expected variable '$n' provided to "
                    "non-null type 'Int!' not to be None."
                ),
                "locations": [{"line": 1, "column": 74}],
                "path": [
                    "genres",
                    "edges",
                    0,
                    "node",
                    "shout",
                ],
            },
        ],
    }


class _PrefixedNodeNames(NameConverter):
    """Publish a node type, and each connection and edge over it, under its ``wire_prefix``."""

    @override
    def from_object(self, object_type: StrawberryObjectDefinition) -> str:
        edges = object_type.get_field("edges")
        holder = object_type
        if edges is not None:
            edge = peel_strawberry_containers(edges.resolve_type(type_definition=object_type))[1]
            holder = get_object_definition(edge, strict=True)
        node = next(iter(holder.type_var_map.values()), holder.origin)
        return f"{getattr(node, 'wire_prefix', '')}{super().from_object(object_type)}"


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("color", ["sync", "async"])
def test_a_converter_naming_two_node_types_apart_serves_each_its_own_rows(color: str) -> None:
    """Two ``BranchNode`` types: the public connection never serves the staff type's fields."""
    models.Branch.objects.create(name="Central", city="Boston")
    roots = {
        root: DjangoConnectionField(
            make_django_type(
                "BranchNode",
                models.Branch,
                fields,
                meta_extra={"primary": root == "staff"},
                namespace_extra={"wire_prefix": root.capitalize()},
            ),
        )
        for root, fields in (("staff", ("id", "name", "city")), ("public", ("id", "name")))
    }
    finalize_django_types()
    schema = DjangoSchema(
        query=strawberry.type(type("Query", (), roots)),
        config=strawberry_config(name_converter=_PrefixedNodeNames()),
    )
    page = "__typename edges { __typename node { __typename name %s } }"
    payload = _post(
        schema,
        f"{{ staff {{ {page % 'city'} }} public {{ {page % ''} }} }}",
        color,
    )
    assert payload == {
        "data": {
            root: {
                "__typename": f"{prefix}BranchNodeConnection",
                "edges": [
                    {
                        "__typename": f"{prefix}BranchNodeEdge",
                        "node": {"__typename": f"{prefix}BranchNode", "name": "Central", **extra},
                    },
                ],
            }
            for root, prefix, extra in (
                ("staff", "Staff", {"city": "Boston"}),
                ("public", "Public", {}),
            )
        },
    }, payload
    refused = _post(schema, f"{{ public {{ {page % 'city'} }} }}", color)
    assert len(json_list(refused, "errors")) == 1, refused
    assert (
        json_at(refused, "errors", 0, "message")
        == "Cannot query field 'city' on type 'PublicBranchNode'."
    )
