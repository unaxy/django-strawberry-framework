"""Live sync-HTTP contract for ``DjangoListField`` arguments.

This is the SYNC counterpart of ``test_list_field_async_api.py``. It covers the sync
acceptance surface over live HTTP (``/graphql/`` for shipped schema fields and
``/graphql-test/`` for test-local holder schemas). A holder list of shipped
``ItemType`` under ``strictness="raise"`` pins that the cascade plans ``category``
instead of lazy-loading it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Generator, Iterator, Mapping
from functools import wraps
from typing import TYPE_CHECKING, TypeAlias

import pytest
import strawberry
from _list_field_cases import (
    ERROR_POLICY_PASS_THROUGH,
    ORDERED_CONTEXT_REQUESTS,
    RANDOM_ORDER_SQL,
    FrozenContext,
    ListResolver,
    MarkedContext,
    ProjectF,
    ProjectFunc,
    ProjectName,
    build_context_schema,
    degrading_branch_manager,
    list_resolver,
    prefetched_shelves,
    seed_three_shelves_with_genres_and_tags,
)
from apps.glossary import models as glossary_models
from apps.glossary import schema as glossary_schema
from apps.library import models as library_models
from apps.library import schema as library_schema
from apps.library.orders import BranchOrder
from apps.products import schema as products_schema
from apps.products.services import create_users, seed_cascade_split, seed_data
from django.contrib.auth.models import User
from django.db import connection, models
from django.db.models.expressions import Combinable, OrderBy
from django.db.models.functions import Coalesce, Lower, Random
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import clear_url_caches, path
from graphql_client import (
    JSONObject,
    app_tables,
    assert_graphql_success,
    captured_sql,
    error_extension,
    graphql_payload,
    json_at,
    json_list,
    json_object,
    json_str,
    nested_order_free,
    order_free,
    post_graphql,
    response_json,
    tables_named,
)
from strategy_schemas import make_django_type
from strawberry.schema.name_converter import NameConverter
from typing_extensions import TypedDict, Unpack, override

import django_strawberry_framework.list_field as list_field_module
from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoListField,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.optimizer import DjangoOptimizerExtension
from django_strawberry_framework.orders import Ordering, OrderSet
from django_strawberry_framework.resource_policy import (
    _windowed_rows,
    bounded_rows,
)
from django_strawberry_framework.schema import DjangoSchema
from django_strawberry_framework.utils._queryset_private import (
    queryset_db,
    set_queryset_hints,
)
from django_strawberry_framework.utils.querysets import apply_type_visibility_sync
from django_strawberry_framework.views import DjangoGraphQLView

if TYPE_CHECKING:
    from django.db.models.sql.compiler import _AsSqlType
    from django.http import HttpRequest, HttpResponse
    from django.http.response import HttpResponseBase
    from django.test.client import _MonkeyPatchedWSGIResponse
    from django.views import View
    from strawberry.schema.name_converter import HasGraphQLName
    from strawberry.types.arguments import StrawberryArgument


# The surface-specific SyncMisuseError recourse the visibility helpers require; these
# tests never assert on its wording.
_TEST_ASYNC_RECOURSE = "Test recourse: redefine get_queryset as a sync method."


_ShelfCarry: TypeAlias = Callable[
    [models.QuerySet[library_models.Shelf]],
    models.QuerySet[library_models.Shelf],
]
# ``BranchOrder.apply_sync`` replaced by a classmethod whose result the seal must refuse.
_ApplySyncOverride: TypeAlias = Callable[
    [
        type[BranchOrder],
        object,
        models.QuerySet[library_models.Branch],
        object,
    ],
    object,
]


#: A ``Meta.ordering`` value: what ``Options.ordering`` holds, one tuple of terms.
_ModelOrdering: TypeAlias = tuple[str | Combinable, ...]


class _CurrentView(TypedDict):
    """The schema and view class the module's ``/graphql-test/`` route serves next."""

    schema: DjangoSchema | strawberry.Schema | None
    view_class: type[View] | None


_CURRENT: _CurrentView = {"schema": None, "view_class": None}


@wraps(DjangoGraphQLView.as_view())
def _graphql_view(request: HttpRequest) -> HttpResponseBase:
    schema = _CURRENT["schema"]
    assert schema is not None
    view_class = _CURRENT["view_class"] or DjangoGraphQLView
    return view_class.as_view(schema=schema)(request)


urlpatterns = [
    path("graphql-test/", _graphql_view),
]


def _staff_client() -> Client:
    staff = User.objects.get(username="staff_1")
    client = Client()
    client.force_login(staff)
    return client


def _post_sync_response(
    schema: DjangoSchema | strawberry.Schema,
    query: str,
    *,
    variables: JSONObject | None = None,
    client: Client | None = None,
    extra_settings: Mapping[str, object] | None = None,
    view_class: type[View] | None = None,
) -> _MonkeyPatchedWSGIResponse:
    """Post to the test mount and return the RAW ``HttpResponse``.

    The parsed-payload sibling below is what most cases want; the raw response is
    for the one claim a parsed dictionary cannot carry - that two renderings are
    the same bytes.
    """
    _CURRENT["schema"] = schema
    _CURRENT["view_class"] = view_class
    override_dict: dict[str, object] = {"ROOT_URLCONF": __name__}
    if extra_settings:
        override_dict.update(extra_settings)
    try:
        with override_settings(**override_dict):
            clear_url_caches()
            return post_graphql(
                query,
                client=client,
                variables=variables,
                url="/graphql-test/",
            )
    finally:
        _CURRENT["schema"] = None
        _CURRENT["view_class"] = None
        clear_url_caches()


def _post_sync(
    schema: DjangoSchema | strawberry.Schema,
    query: str,
    *,
    variables: JSONObject | None = None,
    client: Client | None = None,
    extra_settings: Mapping[str, object] | None = None,
    view_class: type[View] | None = None,
) -> JSONObject:
    response = _post_sync_response(
        schema,
        query,
        variables=variables,
        client=client,
        extra_settings=extra_settings,
        view_class=view_class,
    )
    assert response.status_code == 200
    return response_json(response)


# ---------------------------------------------------------------------------
# Shipped fields introspection
# ---------------------------------------------------------------------------


#: The introspection document every published-surface row reads. One request per
#: row rather than one request read three times: a field that never reached the
#: schema must fail its own node, not the first assertion of a shared body.
_INTROSPECTION_QUERY = """
    query {
      __type(name: "Query") {
        fields {
          name
          type {
            kind
            name
            ofType {
              kind
              name
              ofType {
                kind
                name
                ofType {
                  kind
                  name
                }
              }
            }
          }
          args {
            name
            type {
              kind
              name
              ofType {
                kind
                name
                ofType {
                  kind
                  name
                }
              }
            }
          }
        }
      }
    }
    """


def _introspected_query_fields() -> dict[str, JSONObject]:
    """The ``Query`` type's fields, keyed by published name."""
    payload = graphql_payload(_INTROSPECTION_QUERY)
    return {
        json_str(f, "name"): json_object(f) for f in json_list(payload, "data", "__type", "fields")
    }


@pytest.mark.django_db
@pytest.mark.parametrize(
    "field_name",
    [
        "allLibraryBranchesViaListField",
        "allLibraryBranchesViaListFieldNullable",
        "allLibraryBranchesViaListFieldManagerResolver",
    ],
    ids=["default", "nullable", "manager-resolver"],
)
def test_shipped_branches_introspection_arguments(field_name: str) -> None:
    """Every published list surface carries the same three arguments in the same types."""
    fields = _introspected_query_fields()
    assert field_name in fields
    args_map = {json_str(a, "name"): json_object(a) for a in json_list(fields[field_name], "args")}

    assert "offset" in args_map
    assert json_at(args_map, "offset", "type", "kind") == "SCALAR"
    assert json_at(args_map, "offset", "type", "name") == "Int"

    assert "limit" in args_map
    assert json_at(args_map, "limit", "type", "kind") == "SCALAR"
    assert json_at(args_map, "limit", "type", "name") == "Int"

    assert "orderBy" in args_map
    order_type = args_map["orderBy"]["type"]
    assert json_at(order_type, "kind") == "LIST"
    assert json_at(order_type, "ofType", "kind") == "NON_NULL"
    assert json_at(order_type, "ofType", "ofType", "name") == "BranchOrderInputType"


@pytest.mark.django_db
def test_shipped_branches_introspection_return_types() -> None:
    """The annotation, not ``DjangoListField``, decides the published nullability."""
    fields = _introspected_query_fields()

    # Non-null list return type: the consumer's bare ``list[BranchType]``
    # annotation renders all four levels NON_NULL -> LIST -> NON_NULL -> OBJECT,
    # so neither the list nor an item may ever be null.
    ret_default = fields["allLibraryBranchesViaListField"]["type"]
    assert json_at(ret_default, "kind") == "NON_NULL"
    assert json_at(ret_default, "ofType", "kind") == "LIST"
    assert json_at(ret_default, "ofType", "ofType", "kind") == "NON_NULL"
    assert json_at(ret_default, "ofType", "ofType", "ofType", "kind") == "OBJECT"
    assert json_at(ret_default, "ofType", "ofType", "ofType", "name") == "BranchType"

    # Nullable list return type: LIST -> NON_NULL -> OBJECT. Only the OUTER
    # nullability differs from the default sibling above, which is what makes
    # that sibling's four levels a statement about the annotation rather than
    # about ``DjangoListField`` rendering one fixed shape.
    ret_nullable = fields["allLibraryBranchesViaListFieldNullable"]["type"]
    assert json_at(ret_nullable, "kind") == "LIST"
    assert json_at(ret_nullable, "ofType", "kind") == "NON_NULL"
    assert json_at(ret_nullable, "ofType", "ofType", "kind") == "OBJECT"
    assert json_at(ret_nullable, "ofType", "ofType", "name") == "BranchType"


# ---------------------------------------------------------------------------
# Visibility and ordering
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_shipped_branches_staff_ordered_offset_limit() -> None:
    create_users(1)
    library_models.Branch.objects.create(name="Bravo", city="Boston")
    library_models.Branch.objects.create(name="Alpha", city="Boston")
    library_models.Branch.objects.create(name="Delta", city="Boston")
    library_models.Branch.objects.create(name="Charlie", city="Boston")

    client = _staff_client()
    with CaptureQueriesContext(connection) as limit_ctx:
        assert_graphql_success(
            "{ allLibraryBranchesViaListField(limit: 2) { name } }",
            client=client,
        )
    limit_queries = [
        query["sql"].upper()
        for query in limit_ctx.captured_queries
        if "LIBRARY_BRANCH" in query["sql"].upper()
    ]
    assert len(limit_queries) == 1
    assert "LIMIT 2" in limit_queries[0]
    assert "OFFSET" not in limit_queries[0]

    query = """
    query {
      allLibraryBranchesViaListField(
        orderBy: [{ name: ASC }, { id: ASC }]
        offset: 1
        limit: 2
      ) {
        name
      }
    }
    """
    with CaptureQueriesContext(connection) as ctx:
        data = assert_graphql_success(query, client=client)
    names = [json_at(row, "name") for row in json_list(data, "allLibraryBranchesViaListField")]
    assert names == ["Bravo", "Charlie"]
    branch_queries = [
        q["sql"].upper() for q in ctx.captured_queries if "LIBRARY_BRANCH" in q["sql"].upper()
    ]
    assert len(branch_queries) == 1
    assert "LIMIT 2 OFFSET 1" in branch_queries[0]


@pytest.mark.django_db
def test_shipped_branches_anonymous_visibility_before_offset() -> None:
    # `city: DESC` sorts the hidden branch first: a window cut before
    # BranchType.get_queryset would spend its offset on that row and return Alpha, Bravo.
    library_models.Branch.objects.create(name="Alpha", city="Boston")
    library_models.Branch.objects.create(name="Hidden", city="restricted")
    library_models.Branch.objects.create(name="Bravo", city="Boston")
    library_models.Branch.objects.create(name="Charlie", city="Boston")

    query = """
    query {
      allLibraryBranchesViaListField(
        orderBy: [{ city: DESC }, { id: ASC }]
        offset: 1
        limit: 2
      ) {
        name
      }
    }
    """
    data = assert_graphql_success(query)
    names = [json_at(row, "name") for row in json_list(data, "allLibraryBranchesViaListField")]
    assert names == ["Bravo", "Charlie"]


@pytest.mark.django_db
def test_shipped_branches_order_by_alone() -> None:
    create_users(1)
    library_models.Branch.objects.create(name="Charlie", city="Boston")
    library_models.Branch.objects.create(name="Alpha", city="Boston")
    library_models.Branch.objects.create(name="Bravo", city="Boston")

    client = _staff_client()
    query = """
    query {
      allLibraryBranchesViaListField(orderBy: [{ name: ASC }]) {
        name
      }
    }
    """
    data = assert_graphql_success(query, client=client)
    names = [json_at(row, "name") for row in json_list(data, "allLibraryBranchesViaListField")]
    assert names == ["Alpha", "Bravo", "Charlie"]


# ---------------------------------------------------------------------------
# Bounds and the order precondition
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_shipped_branches_nonzero_offset_without_order_rejected() -> None:
    library_models.Branch.objects.create(name="Alpha", city="Boston")
    query = """
    query {
      allLibraryBranchesViaListField(offset: 1) {
        name
      }
    }
    """
    payload = graphql_payload(query)
    assert "errors" in payload
    assert payload["data"] is None, payload
    err = json_object(payload, "errors", 0)
    assert json_at(err, "extensions", "code") == "LIST_ARGUMENT_INVALID"
    assert json_at(err, "extensions", "reason") == "order_required"
    assert json_at(err, "extensions", "argument") == "offset"
    assert json_at(err, "extensions", "value") == 1
    assert "Invalid argument 'offset' on allLibraryBranchesViaListField:" in json_str(
        err,
        "message",
    )
    assert "requires an active ordering via 'orderBy' or model 'Meta.ordering'." in json_str(
        err,
        "message",
    )


def _apply_order_unchanged(
    _cls: type[BranchOrder],
    _order_input: object,
    queryset: models.QuerySet[library_models.Branch],
    _info: object,
) -> models.QuerySet[library_models.Branch]:
    """Return the incoming queryset and leave its existing ordering in effect."""
    return queryset


def _seed_three_branches() -> None:
    for name in ("Alpha", "Bravo", "Charlie"):
        library_models.Branch.objects.create(name=name, city="Boston")


def _branch_offset_page(
    query: str,
    *,
    client: Client | None = None,
) -> tuple[JSONObject, list[str]]:
    """Post ``query`` and return ``(payload, branch SQL)`` for the offset-guard rows."""
    with CaptureQueriesContext(connection) as captured:
        payload = graphql_payload(query, client=client)
    branch_sql = [
        entry["sql"] for entry in captured.captured_queries if "library_branch" in entry["sql"]
    ]
    return payload, branch_sql


_OFFSET_WITH_ACTIVE_ORDER = """
query {
  allLibraryBranchesViaListField(orderBy: [{ city: ASC }], offset: 1, limit: 1) {
    name
  }
}
"""


@pytest.mark.django_db
def test_shipped_branches_offset_rejects_a_random_model_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A random ``Meta.ordering`` defeats a positive offset even with active order input.

    The override honours nothing, so the order the request actually runs under is
    the model's own - and it is ``"?"``. The guard has to classify the collection
    Django will compile rather than the one the consumer asked about: skipping a
    row out of a re-shuffled result set is exactly the silent data loss a positive
    offset without a deterministic order produces.
    """
    _seed_three_branches()
    monkeypatch.setattr(library_models.Branch._meta, "ordering", ("?",))
    monkeypatch.setattr(BranchOrder, "apply_sync", classmethod(_apply_order_unchanged))

    payload, branch_sql = _branch_offset_page(_OFFSET_WITH_ACTIVE_ORDER)

    err = json_object(payload, "errors", 0)
    assert json_at(err, "extensions", "reason") == "order_required"
    assert json_at(err, "extensions", "argument") == "offset"
    assert branch_sql == []


@pytest.mark.django_db
@pytest.mark.parametrize(
    "ordering",
    [
        (Random(),),
        (OrderBy(Random()),),
    ],
    ids=["random-expr", "orderby-random"],
)
def test_shipped_branches_offset_rejects_a_random_expression_model_default(
    monkeypatch: pytest.MonkeyPatch,
    ordering: _ModelOrdering,
) -> None:
    """A ``Random()`` ``Meta.ordering`` is the same shuffle as ``"?"``, written as an expression."""
    _seed_three_branches()
    monkeypatch.setattr(library_models.Branch._meta, "ordering", ordering)
    monkeypatch.setattr(BranchOrder, "apply_sync", classmethod(_apply_order_unchanged))

    payload, branch_sql = _branch_offset_page(_OFFSET_WITH_ACTIVE_ORDER)

    err = json_object(payload, "errors", 0)
    assert json_at(err, "extensions", "reason") == "order_required"
    assert json_at(err, "extensions", "argument") == "offset"
    assert branch_sql == []


@pytest.mark.django_db
def test_shipped_branches_offset_accepts_a_stable_model_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control for the row above: the same no-op override over a stable default is served.

    Only the randomness of the selected order is what the rejection is about. A
    model default the database orders deterministically pages exactly as a
    consumer-supplied one does.
    """
    _seed_three_branches()
    monkeypatch.setattr(library_models.Branch._meta, "ordering", ("name",))
    monkeypatch.setattr(BranchOrder, "apply_sync", classmethod(_apply_order_unchanged))

    payload, branch_sql = _branch_offset_page(_OFFSET_WITH_ACTIVE_ORDER)

    assert "errors" not in payload, payload
    assert json_at(payload, "data", "allLibraryBranchesViaListField") == [{"name": "Bravo"}]
    assert len(branch_sql) == 1
    statement = branch_sql[0].upper()
    assert "OFFSET 1" in statement, statement
    assert RANDOM_ORDER_SQL not in statement, statement


@pytest.mark.django_db
@pytest.mark.parametrize("offset", [0, 1])
def test_shipped_branches_offset_serves_an_order_over_an_empty_subquery_as_django_does(
    monkeypatch: pytest.MonkeyPatch,
    offset: int,
) -> None:
    """An order term over a subquery that can match nothing answers what Django answers.

    Django compiles such a term to ``EmptyResultSet`` and evaluates the statement as
    no rows, without a query. The guard's compile of the same order is no
    different from the page's: a positive offset is served as ``offset: 0`` is.
    """
    _seed_three_branches()
    empty = models.Subquery(library_models.Shelf.objects.none().values("pk")[:1])
    monkeypatch.setattr(library_models.Branch._meta, "ordering", (empty,))

    payload, branch_sql = _branch_offset_page(
        f"query {{ allLibraryBranchesViaListField(offset: {offset}) {{ name }} }}",
    )

    assert payload == {"data": {"allLibraryBranchesViaListField": []}}, payload
    assert branch_sql == []


@pytest.mark.django_db
def test_shipped_branches_offset_accepts_an_explicit_order_over_a_dormant_random_model_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A supplied ``orderBy`` supersedes a random ``Meta.ordering``, which stays dormant.

    Django compiles the model default only when ``query.order_by`` is empty, so
    once the stable terms the client asked for are applied the ``"?"`` never
    reaches SQL. The guard classifies the order the request runs under and serves
    the page rather than rejecting on a default that cannot apply.
    """
    _seed_three_branches()
    monkeypatch.setattr(library_models.Branch._meta, "ordering", ("?",))

    payload, branch_sql = _branch_offset_page(
        """
        query {
          allLibraryBranchesViaListField(
            orderBy: [{ city: ASC }, { id: ASC }]
            offset: 1
            limit: 1
          ) {
            name
          }
        }
        """,
    )

    assert "errors" not in payload, payload
    assert json_at(payload, "data", "allLibraryBranchesViaListField") == [{"name": "Bravo"}]
    assert len(branch_sql) == 1
    statement = branch_sql[0].upper()
    assert "OFFSET 1" in statement, statement
    assert RANDOM_ORDER_SQL not in statement, statement


@pytest.mark.django_db
def test_holder_offset_refuses_an_order_only_the_resolver_applied() -> None:
    """An order the resolver put on the source does not back a positive offset.

    Only an active ``orderBy`` input or the model's own ``Meta.ordering`` names
    the order a window pages through. A private ``order_by`` inside the resolver
    is neither, so the request is refused before any branch statement runs.
    """
    _seed_three_branches()

    @strawberry.type
    class _ResolverOrderedQuery:
        branches: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            resolver=list_resolver(
                lambda _root, _info: library_models.Branch.objects.order_by("name"),
            ),
        )

    schema = DjangoSchema(query=_ResolverOrderedQuery, config=strawberry_config())
    with CaptureQueriesContext(connection) as ctx:
        payload = _post_sync(schema, "{ branches(offset: 1) { name } }")

    assert payload["data"] is None, payload
    err = json_object(payload, "errors", 0)
    assert json_at(err, "extensions", "reason") == "order_required"
    assert json_at(err, "extensions", "argument") == "offset"
    assert [q for q in ctx.captured_queries if "library_branch" in q["sql"]] == []


_BRANCHES_OFFSET_REFUSAL: JSONObject = {
    "data": None,
    "errors": [
        {
            "message": (
                "Invalid argument 'offset' on branches: non-zero offset (1) requires an active "
                "ordering via 'orderBy' or model 'Meta.ordering'."
            ),
            "locations": [{"line": 1, "column": 3}],
            "path": ["branches"],
            "extensions": {
                "code": "LIST_ARGUMENT_INVALID",
                "argument": "offset",
                "reason": "order_required",
                "value": 1,
            },
        },
    ],
}


def _reworded_branches_page(terms: list[tuple[str, Ordering | None]], order_by: str) -> JSONObject:
    """Post a page at ``offset: 1`` over name-ordered rows whose ``get_flat_orders`` answers ``terms``."""

    class _RewordingBranchOrder(OrderSet):
        class Meta:
            model = library_models.Branch
            fields = ["name"]

        @classmethod
        @override
        def get_flat_orders(
            cls,
            order_data: list[tuple[str, Ordering | None]],
        ) -> list[tuple[str, Ordering | None]]:
            return terms

    branch_type = make_django_type(
        "RewordedBranchType",
        library_models.Branch,
        ("name",),
        node=False,
        meta_extra={"orderset_class": _RewordingBranchOrder},
    )
    query = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"branches": list[branch_type]},
                "branches": DjangoListField(
                    branch_type,
                    resolver=list_resolver(
                        lambda _root, _info: library_models.Branch.objects.order_by("name"),
                    ),
                ),
            },
        ),
    )
    finalize_django_types()
    schema = DjangoSchema(query=query, config=strawberry_config())
    return _post_sync(
        schema,
        f"{{ branches(offset: 1, limit: 2, orderBy: [{{ name: {order_by} }}]) {{ name }} }}",
    )


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
def test_holder_offset_is_backed_by_a_term_get_flat_orders_adds() -> None:
    """An override that orders where the input names no direction backs the offset it pages."""
    _seed_three_branches()
    payload = _reworded_branches_page([("name", Ordering.DESC)], "null")
    assert payload == {"data": {"branches": [{"name": "Bravo"}, {"name": "Alpha"}]}}


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize("terms", [[], [("name", None)]], ids=["no-term", "no-direction"])
def test_holder_offset_is_refused_when_get_flat_orders_leaves_no_term(
    terms: list[tuple[str, Ordering | None]],
) -> None:
    """An override that drops the input's one term leaves the resolver's own order, which backs none."""
    _seed_three_branches()
    assert _reworded_branches_page(terms, "ASC") == _BRANCHES_OFFSET_REFUSAL


def _branches_offset_page(
    resolver: ListResolver,
) -> tuple[JSONObject, list[str]]:
    """Post ``branches(offset: 1, limit: 1)`` over ``resolver`` and return it with its branch SQL."""

    @strawberry.type
    class _GroupedQuery:
        branches: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            resolver=resolver,
        )

    schema = DjangoSchema(query=_GroupedQuery, config=strawberry_config())
    with CaptureQueriesContext(connection) as ctx:
        payload = _post_sync(schema, "{ branches(offset: 1, limit: 1) { name } }")
    branch_sql = [q["sql"] for q in ctx.captured_queries if "library_branch" in q["sql"]]
    return payload, branch_sql


@pytest.mark.django_db
def test_holder_offset_on_a_grouped_source_does_not_ride_the_model_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A grouped source does not carry the model's ``Meta.ordering``, so it backs no offset.

    Django compiles no model default into an aggregate query (``QuerySet.ordered``
    is ``False`` there), so the resolver's ``annotate(Count(...))`` leaves the
    window with no order to page through and a positive offset is refused before
    any branch statement runs.
    """
    _seed_three_branches()
    monkeypatch.setattr(library_models.Branch._meta, "ordering", ("name",))

    payload, branch_sql = _branches_offset_page(
        list_resolver(
            lambda _root, _info: library_models.Branch.objects.annotate(
                shelf_count=models.Count("shelves"),
            ),
        ),
    )

    assert payload == _BRANCHES_OFFSET_REFUSAL, payload
    assert branch_sql == [], branch_sql


@pytest.mark.django_db
def test_holder_offset_on_an_ungrouped_source_rides_the_model_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ungrouped source keeps the model's stable ``Meta.ordering``, which backs the offset."""
    _seed_three_branches()
    monkeypatch.setattr(library_models.Branch._meta, "ordering", ("name",))

    payload, branch_sql = _branches_offset_page(
        list_resolver(lambda _root, _info: library_models.Branch.objects.all()),
    )

    assert payload == {"data": {"branches": [{"name": "Bravo"}]}}, payload
    assert len(branch_sql) == 1, branch_sql


_ABSTRACT_SEED_REFUSAL = (
    "TitledEntry is an abstract model and has no default manager to seed a queryset "
    "from. Point Meta.model at a concrete model, or resolve the field with a custom "
    "resolver that returns concrete rows."
)


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db
def test_holder_type_over_an_abstract_model_serves_concrete_rows_and_refuses_a_default_seed() -> (
    None
):
    """A type over an abstract model serves the concrete rows a resolver returns.

    The generated default resolver has no table to seed from, so it fails with a
    ``ConfigurationError`` naming the abstract model rather than an
    ``AttributeError`` off the default manager the abstract model does not have.
    """
    library_models.ReadingList.objects.create(title="Classics")
    titled_type = make_django_type(
        "TitledEntryType",
        library_models.TitledEntry,
        ("title",),
        node=False,
    )
    finalize_django_types()

    def _reading_lists() -> list[library_models.TitledEntry]:
        return list(library_models.ReadingList.objects.all())

    query = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {
                    "entries": list[titled_type],
                    "reading_lists": list[titled_type],
                },
                "entries": DjangoListField(titled_type),
                "reading_lists": strawberry.field(
                    resolver=_reading_lists,
                    graphql_type=list[titled_type],
                ),
            },
        ),
    )
    schema = DjangoSchema(query=query, config=strawberry_config())

    served = _post_sync(schema, "{ readingLists { title } }")
    assert served == {"data": {"readingLists": [{"title": "Classics"}]}}, served

    seeded = _post_sync(
        schema,
        "{ entries { title } }",
        extra_settings=ERROR_POLICY_PASS_THROUGH,
    )
    assert seeded["data"] is None, seeded
    assert [
        (json_at(error, "message"), json_at(error, "path"))
        for error in json_list(seeded, "errors")
    ] == [(_ABSTRACT_SEED_REFUSAL, ["entries"])]


def _seed_three_shelves() -> None:
    for name in ("Alpha", "Bravo", "Charlie"):
        branch = library_models.Branch.objects.create(name=name, city="Boston")
        library_models.Shelf.objects.create(code=f"{name}-1", branch=branch)


_RELATION_DEFAULT_OFFSET = """
query {
  shelves(offset: 1, limit: 1) {
    code
  }
}
"""


def _shelf_offset_page(
    monkeypatch: pytest.MonkeyPatch,
    shelf_ordering: _ModelOrdering,
    branch_ordering: _ModelOrdering,
    resolver: ListResolver | None = None,
) -> tuple[JSONObject, list[str]]:
    """Post the shelf page under the two ``Meta.ordering`` values and return it with its SQL.

    ``resolver`` supplies the source queryset when a case needs one carrying query
    state of its own, such as the alias a conditional ordering compares against.
    """
    return _shelf_offset_page_over(
        monkeypatch,
        shelf_ordering,
        library_models.Branch,
        branch_ordering,
        resolver,
    )


def _shelf_offset_page_over(
    monkeypatch: pytest.MonkeyPatch,
    shelf_ordering: _ModelOrdering,
    target: type[models.Model],
    target_ordering: _ModelOrdering,
    resolver: ListResolver | None = None,
) -> tuple[JSONObject, list[str]]:
    """Post the shelf page under ``Meta.ordering`` on the shelf and on ``target``, with its SQL."""
    monkeypatch.setattr(library_models.Shelf._meta, "ordering", shelf_ordering)
    monkeypatch.setattr(target._meta, "ordering", target_ordering)

    @strawberry.type
    class _ShelfQuery:
        shelves: list[library_schema.ShelfType] = DjangoListField(
            library_schema.ShelfType,
            resolver=resolver,
        )

    schema = DjangoSchema(query=_ShelfQuery, config=strawberry_config())
    with CaptureQueriesContext(connection) as captured:
        payload = _post_sync(schema, _RELATION_DEFAULT_OFFSET)
    shelf_sql = [
        entry["sql"] for entry in captured.captured_queries if "library_shelf" in entry["sql"]
    ]
    return payload, shelf_sql


@pytest.mark.django_db
def test_holder_offset_rejects_a_relation_default_that_expands_to_a_random_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A relation name orders by the RELATED model's default, so its randomness decides.

    ``django/db/models/sql/compiler.py::SQLCompiler.find_ordering_name`` does not
    order by a relation: it replaces the term with the related model's
    ``Meta.ordering``. A shelf ordering by its branch, under a branch that orders
    at random, is a re-shuffled result set - and skipping a row out of one is the
    same silent data loss a bare ``"?"`` produces.
    """
    _seed_three_shelves()

    payload, shelf_sql = _shelf_offset_page(monkeypatch, ("branch",), (Random(),))

    err = json_object(payload, "errors", 0)
    assert json_at(err, "extensions", "reason") == "order_required"
    assert json_at(err, "extensions", "argument") == "offset"
    assert shelf_sql == []


@pytest.mark.django_db
def test_holder_offset_accepts_a_relation_default_that_expands_to_a_stable_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control for the row above: the expansion is read, not assumed random.

    The same relation term under a branch ordering by a column pages exactly as a
    column order on the shelf itself does.
    """
    _seed_three_shelves()

    payload, shelf_sql = _shelf_offset_page(monkeypatch, ("branch",), ("name",))

    assert "errors" not in payload, payload
    assert json_at(payload, "data", "shelves") == [{"code": "Bravo-1"}]
    assert len(shelf_sql) == 1
    statement = shelf_sql[0].upper()
    assert "OFFSET 1" in statement, statement
    assert RANDOM_ORDER_SQL not in statement, statement


@pytest.mark.django_db
def test_holder_offset_accepts_a_relation_attname_over_a_random_related_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Naming the column instead of the relation orders by that column and nothing else.

    Django expands only a term that does NOT name the field's ``attname``, so
    ``branch_id`` stays an ordinary foreign-key column order and the related
    model's random default never reaches the statement.
    """
    _seed_three_shelves()

    payload, shelf_sql = _shelf_offset_page(monkeypatch, ("branch_id",), (Random(),))

    assert "errors" not in payload, payload
    assert json_at(payload, "data", "shelves") == [{"code": "Bravo-1"}]
    assert len(shelf_sql) == 1
    statement = shelf_sql[0].upper()
    assert "OFFSET 1" in statement, statement
    assert RANDOM_ORDER_SQL not in statement, statement


@pytest.mark.django_db
@pytest.mark.parametrize(
    "shelf_ordering",
    [
        (models.F("branch").asc(),),
        (OrderBy(models.F("branch")),),
        (models.F("branch"),),
    ],
    ids=["f-asc", "orderby-f", "f-bare"],
)
def test_holder_offset_accepts_an_expression_reference_to_a_relation(
    monkeypatch: pytest.MonkeyPatch,
    shelf_ordering: _ModelOrdering,
) -> None:
    """Only a STRING ordering term expands; an expression reference is a column order.

    ``django/db/models/sql/query.py::Query.resolve_ref`` resolves an ``F`` to the
    foreign key column and never reads the related model's ``Meta.ordering``, so
    a parent whose default names the relation through an expression pages exactly
    as one naming the column does, however the branch orders itself.
    """
    _seed_three_shelves()

    payload, shelf_sql = _shelf_offset_page(monkeypatch, shelf_ordering, (Random(),))

    assert "errors" not in payload, payload
    assert json_at(payload, "data", "shelves") == [{"code": "Bravo-1"}]
    assert len(shelf_sql) == 1
    statement = shelf_sql[0].upper()
    assert "OFFSET 1" in statement, statement
    assert RANDOM_ORDER_SQL not in statement, statement


def _assert_orderings_pass_checks(*checked: type[models.Model]) -> None:
    """Every patched ``Meta.ordering`` is one Django's system check accepts (no ``models.E015``)."""
    for model in checked:
        assert [error.id for error in model.check() if error.id == "models.E015"] == [], model


# A string ending on a many-to-many or a generic relation, through a path the system check
# accepts: the compiler's join walk ends on the through table's key to the target (the
# many-to-many) or on the reverse relation (the generic relation), neither of which the
# name spells, so the name always expands into the target's ``Meta.ordering``.
_TO_MANY_RELATION_DEFAULTS_REFUSED = [
    pytest.param(("books__genres",), library_models.Genre, (Random(),), id="m2m-random"),
    pytest.param(("branch__tags",), library_models.TaggedItem, (Random(),), id="generic-random"),
]
_TO_MANY_RELATION_DEFAULTS_SERVED = [
    pytest.param(("books__genres",), library_models.Genre, ("name",), id="m2m-column"),
    pytest.param(("books__genres__pk",), library_models.Genre, (Random(),), id="m2m-pk-random"),
    pytest.param(("branch__tags",), library_models.TaggedItem, ("tag",), id="generic-column"),
]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("shelf_ordering", "target", "target_ordering"),
    _TO_MANY_RELATION_DEFAULTS_REFUSED,
)
def test_holder_offset_rejects_a_to_many_relation_default_that_expands_to_an_unstable_order(
    monkeypatch: pytest.MonkeyPatch,
    shelf_ordering: _ModelOrdering,
    target: type[models.Model],
    target_ordering: _ModelOrdering,
) -> None:
    """A to-many relation name orders by its target's default, as a foreign key's does.

    ``django/db/models/sql/compiler.py::SQLCompiler.find_ordering_name`` keeps a
    relation name as a column only when it is the ``attname`` of the field its
    join walk ends on, and neither relation's walk ends on a field the name
    spells. So a random target default re-shuffles the shelves and is refused.
    """
    seed_three_shelves_with_genres_and_tags()

    payload, shelf_sql = _shelf_offset_page_over(
        monkeypatch,
        shelf_ordering,
        target,
        target_ordering,
    )

    _assert_orderings_pass_checks(library_models.Shelf, target)
    err = json_object(payload, "errors", 0)
    assert json_at(err, "extensions", "reason") == "order_required"
    assert json_at(err, "extensions", "argument") == "offset"
    assert shelf_sql == []


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("shelf_ordering", "target", "target_ordering"),
    _TO_MANY_RELATION_DEFAULTS_SERVED,
)
def test_holder_offset_accepts_a_to_many_relation_default_that_expands_to_a_stable_order(
    monkeypatch: pytest.MonkeyPatch,
    shelf_ordering: _ModelOrdering,
    target: type[models.Model],
    target_ordering: _ModelOrdering,
) -> None:
    """The controls for the row above: the expansion is read, and a key column is a column.

    The same names under a target ordering by a column page like any column
    order, and naming the target's ``pk`` under a random target default orders
    by the key and never reaches that default.
    """
    seed_three_shelves_with_genres_and_tags()

    payload, shelf_sql = _shelf_offset_page_over(
        monkeypatch,
        shelf_ordering,
        target,
        target_ordering,
    )

    _assert_orderings_pass_checks(library_models.Shelf, target)
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "shelves") == [{"code": "Bravo-1"}]
    assert len(shelf_sql) == 1
    statement = shelf_sql[0].upper()
    assert "OFFSET 1" in statement, statement
    assert RANDOM_ORDER_SQL not in statement, statement


def _coin_case_ordering(lookup: str = "coin__gt", threshold: object = 0.5) -> _ModelOrdering:
    """A conditional ordering whose predicate compares ``lookup`` against ``threshold``."""
    return (
        models.Case(
            models.When(**{lookup: threshold}, then=models.Value(0)),
            default=models.Value(1),
        ),
    )


_RANDOM_CARRIES: list[_ShelfCarry] = [
    lambda qs: qs.alias(coin=Random()),
    lambda qs: qs.annotate(coin=Random()),
]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "carry",
    _RANDOM_CARRIES,
    ids=["alias", "annotate"],
)
def test_holder_offset_rejects_a_conditional_order_over_a_random_predicate(
    monkeypatch: pytest.MonkeyPatch,
    carry: _ShelfCarry,
) -> None:
    """A predicate compares two sides, and the side it compares FROM is ordering SQL too.

    A ``Case`` picking its value by ``coin__gt`` orders the rows by whatever
    ``coin`` is, exactly as ordering on ``coin`` directly would. Reading only the
    value a lookup compares against certifies a random alias as an ordinary
    comparison against a literal, which is the same re-shuffled page the direct
    spelling is refused for.
    """
    _seed_three_shelves()

    payload, shelf_sql = _shelf_offset_page(
        monkeypatch,
        _coin_case_ordering(),
        ("name",),
        resolver=lambda _root, _info: carry(library_models.Shelf.objects.all()),
    )

    err = json_object(payload, "errors", 0)
    assert json_at(err, "extensions", "reason") == "order_required"
    assert json_at(err, "extensions", "argument") == "offset"
    assert shelf_sql == []


@pytest.mark.django_db
def test_holder_offset_accepts_a_conditional_order_over_a_column_alias_predicate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control for the row above: the predicate is compiled, not assumed random.

    The same conditional ordering over an alias naming a column compares one
    column against a literal, which is as repeatable as ordering on that column.
    """
    _seed_three_shelves()

    payload, shelf_sql = _shelf_offset_page(
        monkeypatch,
        _coin_case_ordering(),
        ("name",),
        resolver=lambda _root, _info: library_models.Shelf.objects.alias(coin=models.F("code")),
    )

    assert "errors" not in payload, payload
    assert json_at(payload, "data", "shelves") == [{"code": "Bravo-1"}]
    assert len(shelf_sql) == 1
    statement = shelf_sql[0].upper()
    assert "OFFSET 1" in statement, statement
    assert RANDOM_ORDER_SQL not in statement, statement


class _ProjectLower(Lower):
    """A subclass of a Django function whose ``as_sql`` emits something else entirely."""

    @override
    def as_sql(self, *_args: object, **_kwargs: object) -> _AsSqlType:
        return "RANDOM()", ()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "ordering",
    [
        (ProjectFunc(models.F("code")),),
        (_ProjectLower("code"),),
        (Lower("code"),),
    ],
    ids=["project-func", "subclass-of-lower", "lower"],
)
def test_holder_offset_serves_an_order_whatever_sql_its_terms_compile(
    monkeypatch: pytest.MonkeyPatch,
    ordering: _ModelOrdering,
) -> None:
    """The guard judges an order's source and randomness, never the SQL a term emits.

    A project expression and a subclass of a Django function each compile SQL of
    their own, and neither is Django's ``Random``, so a model default built from
    either backs a positive offset exactly as the built-in function does.
    """
    _seed_three_shelves()

    payload, shelf_sql = _shelf_offset_page(monkeypatch, ordering, ("name",))

    assert "errors" not in payload, payload
    assert len(json_list(payload, "data", "shelves")) == 1, payload
    assert len(shelf_sql) == 1, shelf_sql
    assert "OFFSET 1" in shelf_sql[0].upper(), shelf_sql


class _ProjectPair(tuple[str, object]):
    """A ``(lookup, value)`` child that unpacks to a random comparison through its own method."""

    __slots__ = ()

    @override
    def __iter__(self) -> Iterator[object]:
        return iter(("code__gt", Random()))


class _ProjectQ(models.Q):
    """A predicate subclass that resolves to SQL of its own instead of to its children."""

    @override
    # basedpyright: deliberately resolves to foreign SQL, the predicate subclass the guard refuses
    def resolve_expression(self, *args: object, **kwargs: object) -> Random:  # pyright: ignore[reportIncompatibleMethodOverride]
        return Random()


def _case_ordering_over(condition: models.Q) -> _ModelOrdering:
    """A conditional ordering whose ``When`` is built from a predicate object."""
    return (
        models.Case(
            models.When(condition, then=models.Value(0)),
            default=models.Value(1),
        ),
    )


_SHELF_OFFSET_REFUSAL: JSONObject = {
    "data": None,
    "errors": [
        {
            "message": (
                "Invalid argument 'offset' on shelves: non-zero offset (1) requires an active "
                "ordering via 'orderBy' or model 'Meta.ordering'."
            ),
            "locations": [{"line": 3, "column": 3}],
            "path": ["shelves"],
            "extensions": {
                "code": "LIST_ARGUMENT_INVALID",
                "argument": "offset",
                "reason": "order_required",
                "value": 1,
            },
        },
    ],
}


@pytest.mark.django_db
@pytest.mark.parametrize(
    "ordering",
    [(ProjectF("code"),), (ProjectName("code"),)],
    ids=["reference-subclass", "name-that-resolves"],
)
def test_holder_offset_reads_a_term_by_the_form_it_resolves_into(
    monkeypatch: pytest.MonkeyPatch,
    ordering: _ModelOrdering,
) -> None:
    """A term is judged by what Django resolves it into, not by the name it carries.

    ``django/db/models/sql/compiler.py::SQLCompiler._order_by_pairs`` asks a term
    for ``resolve_expression`` before it reads anything as a string, so a subclass
    of ``F`` and a ``str`` subclass carrying that method each order by what the
    method returns - here ``Random()`` - and are refused as a random order before
    any shelf statement runs.
    """
    _seed_three_shelves()

    payload, shelf_sql = _shelf_offset_page(monkeypatch, ordering, ("name",))

    assert payload == _SHELF_OFFSET_REFUSAL, payload
    assert shelf_sql == [], shelf_sql


@pytest.mark.django_db
def test_holder_offset_pages_a_plain_reference_term(monkeypatch: pytest.MonkeyPatch) -> None:
    """``F`` itself resolves to its column, so a model default built from it backs the offset."""
    _seed_three_shelves()

    payload, shelf_sql = _shelf_offset_page(monkeypatch, (models.F("code"),), ("name",))

    assert payload == {"data": {"shelves": [{"code": "Bravo-1"}]}}, payload
    assert len(shelf_sql) == 1, shelf_sql
    statement = shelf_sql[0].upper()
    assert "OFFSET 1" in statement, statement
    assert RANDOM_ORDER_SQL not in statement, statement


@pytest.mark.django_db
@pytest.mark.parametrize(
    "condition",
    [_ProjectQ(code__gt="A"), models.Q(_ProjectPair(("code__gt", "A")))],
    ids=["predicate-subclass", "pair-subclass"],
)
def test_holder_offset_reads_a_conditional_predicate_by_what_it_resolves_into(
    monkeypatch: pytest.MonkeyPatch,
    condition: models.Q,
) -> None:
    """A ``When`` compiles whatever its condition resolves to, subclass or not.

    A subclass of ``Q`` resolving to ``Random()``, and a ``tuple`` subclass child
    whose own ``__iter__`` unpacks into a comparison against ``Random()``, each put
    a random value into the ordering the ``Case`` compiles and are refused before
    any shelf statement runs.
    """
    _seed_three_shelves()

    payload, shelf_sql = _shelf_offset_page(monkeypatch, _case_ordering_over(condition), ("name",))

    assert payload == _SHELF_OFFSET_REFUSAL, payload
    assert shelf_sql == [], shelf_sql


@pytest.mark.django_db
def test_holder_offset_pages_a_conditional_order_over_a_plain_predicate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A conditional ordering over ``Q`` itself compares a column with a literal and pages."""
    _seed_three_shelves()

    payload, shelf_sql = _shelf_offset_page(
        monkeypatch,
        _case_ordering_over(models.Q(code__gt="A")),
        ("name",),
    )

    assert payload == {"data": {"shelves": [{"code": "Bravo-1"}]}}, payload
    assert len(shelf_sql) == 1, shelf_sql
    statement = shelf_sql[0].upper()
    assert "OFFSET 1" in statement, statement
    assert "CASE WHEN" in statement, statement
    assert RANDOM_ORDER_SQL not in statement, statement


@pytest.mark.django_db
def test_holder_offset_reads_a_predicate_nested_inside_a_predicate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A predicate's child can be another predicate, and it carries the same SQL.

    Django keeps a combined ``Q`` whose own connector differs as a child node
    rather than flattening it, so a comparison written one bracket deeper is
    compiled at that depth - the random alias inside it orders the rows exactly as
    it would at the top level and is refused before any shelf statement runs.
    """
    _seed_three_shelves()

    payload, shelf_sql = _shelf_offset_page(
        monkeypatch,
        _case_ordering_over(models.Q(code__gt="A") | models.Q(code__lt="Z", coin__gt=0.5)),
        ("name",),
        resolver=lambda _root, _info: library_models.Shelf.objects.alias(coin=Random()),
    )

    assert payload == _SHELF_OFFSET_REFUSAL, payload
    assert shelf_sql == [], shelf_sql


@pytest.mark.django_db
def test_holder_offset_pages_columns_nested_inside_a_predicate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Columns compared one predicate deeper still page, beside the random alias the source holds."""
    _seed_three_shelves()

    payload, shelf_sql = _shelf_offset_page(
        monkeypatch,
        _case_ordering_over(models.Q(code__gt="A") | models.Q(code__lt="Z", code__gte="B")),
        ("name",),
        resolver=lambda _root, _info: library_models.Shelf.objects.alias(coin=Random()),
    )

    assert "errors" not in payload, payload
    assert len(json_list(payload, "data", "shelves")) == 1, payload
    assert len(shelf_sql) == 1, shelf_sql
    statement = shelf_sql[0].upper()
    assert "OFFSET 1" in statement, statement
    assert "CASE WHEN" in statement, statement
    assert RANDOM_ORDER_SQL not in statement, statement


@pytest.mark.django_db
def test_shipped_branches_offset_accepts_extra_ordering_over_a_dormant_random_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ordering Django supersedes is dormant, and a dormant ``"?"`` cannot reject the offset.

    An ``extra`` ordering wins outright over ``query.order_by``, so the ``"?"``
    left behind in the superseded collection never reaches SQL. Rejecting on it
    would refuse a request the database answers in a stable order, whether or not
    the override honours the supplied one.
    """
    _seed_three_branches()

    def _extra_supersedes_random(
        _cls: type[BranchOrder],
        _order_input: object,
        queryset: models.QuerySet[library_models.Branch],
        _info: object,
    ) -> models.QuerySet[library_models.Branch]:
        return queryset.order_by("?").extra(order_by=["id"])

    monkeypatch.setattr(BranchOrder, "apply_sync", classmethod(_extra_supersedes_random))

    payload, branch_sql = _branch_offset_page(_OFFSET_WITH_ACTIVE_ORDER)

    assert "errors" not in payload, payload
    assert json_at(payload, "data", "allLibraryBranchesViaListField") == [{"name": "Bravo"}]
    assert len(branch_sql) == 1
    statement = branch_sql[0].upper()
    assert "OFFSET 1" in statement, statement
    assert RANDOM_ORDER_SQL not in statement, statement


@pytest.mark.django_db
def test_shipped_branches_offset_rejects_extra_random_ordering_over_a_stable_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control for the row above: the superseding collection is the one that decides.

    Here the dormant terms are the stable ones and the ``extra`` ordering that
    wins is ``"?"``, so the same precedence that accepted the previous request
    rejects this one.
    """
    _seed_three_branches()

    def _extra_random_supersedes_stable(
        _cls: type[BranchOrder],
        _order_input: object,
        queryset: models.QuerySet[library_models.Branch],
        _info: object,
    ) -> models.QuerySet[library_models.Branch]:
        return queryset.order_by("name").extra(order_by=["?"])

    monkeypatch.setattr(BranchOrder, "apply_sync", classmethod(_extra_random_supersedes_stable))

    payload, branch_sql = _branch_offset_page(_OFFSET_WITH_ACTIVE_ORDER)

    err = json_object(payload, "errors", 0)
    assert json_at(err, "extensions", "reason") == "order_required"
    assert json_at(err, "extensions", "argument") == "offset"
    assert branch_sql == []


def _patch_extra_branch_order(monkeypatch: pytest.MonkeyPatch, extra_order: list[str]) -> None:
    """Order the branches by ``extra(order_by=extra_order)`` in place of the supplied ``orderBy``."""

    def _extra_order(
        _cls: type[BranchOrder],
        _order_input: object,
        queryset: models.QuerySet[library_models.Branch],
        _info: object,
    ) -> models.QuerySet[library_models.Branch]:
        return queryset.extra(order_by=extra_order)

    monkeypatch.setattr(BranchOrder, "apply_sync", classmethod(_extra_order))


@pytest.mark.django_db
@pytest.mark.parametrize(
    "extra_order",
    [["library_branch.city", "?"], ["?", "library_branch.city"]],
    ids=["random-tiebreak", "random-lead"],
)
def test_shipped_branches_offset_rejects_a_random_term_beside_a_qualified_extra_column(
    monkeypatch: pytest.MonkeyPatch,
    extra_order: list[str],
) -> None:
    """A table-qualified ``extra`` name does not hide the ``"?"`` beside it.

    ``extra(order_by=...)`` accepts a dotted ``table.column`` name that the
    ordinary ``order_by`` slot refuses, so the guard reads the order in the slot
    Django compiles it from; either placement of the random term is refused
    before any branch statement runs.
    """
    _seed_three_branches()
    _patch_extra_branch_order(monkeypatch, extra_order)

    payload, branch_sql = _branch_offset_page(_OFFSET_WITH_ACTIVE_ORDER)

    assert json_at(payload, "data") is None, payload
    (error,) = json_list(payload, "errors")
    assert json_at(error, "path") == ["allLibraryBranchesViaListField"], payload
    assert json_at(error, "extensions") == {
        "code": "LIST_ARGUMENT_INVALID",
        "reason": "order_required",
        "argument": "offset",
        "value": 1,
    }, payload
    assert branch_sql == [], branch_sql


@pytest.mark.django_db
def test_shipped_branches_offset_accepts_a_qualified_extra_column_with_a_key_tiebreak(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stable extra order uses the qualified city and the primary key to pick the page."""
    library_models.Branch.objects.create(name="Alpha", city="Boston")
    library_models.Branch.objects.create(name="Bravo", city="Austin")
    library_models.Branch.objects.create(name="Charlie", city="Boston")
    _patch_extra_branch_order(monkeypatch, ["library_branch.city", "id"])

    payload, branch_sql = _branch_offset_page(_OFFSET_WITH_ACTIVE_ORDER)

    assert "errors" not in payload, payload
    assert json_at(payload, "data") == {"allLibraryBranchesViaListField": [{"name": "Alpha"}]}, (
        payload
    )
    assert len(branch_sql) == 1, branch_sql
    statement = branch_sql[0].upper()
    order_by = statement.partition("ORDER BY")[2]
    assert '("LIBRARY_BRANCH".CITY) ASC, "LIBRARY_BRANCH"."ID" ASC' in order_by, statement
    assert "OFFSET 1" in statement, statement
    assert RANDOM_ORDER_SQL not in statement, statement


@pytest.mark.django_db
def test_shipped_branches_offset_rejects_an_annotated_random_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An annotation alias carries its expression's verdict into the offset guard.

    ``order_by("rnd")`` is an ordinary-looking column name, and Django resolves it
    through ``query.annotations`` before it reads any name as a field path. A
    guard classifying the term as written certifies a re-shuffled result set as a
    deterministic page, and the rows it skips are whichever ones the shuffle put
    first.
    """
    _seed_three_branches()

    def _random_annotation(
        _cls: type[BranchOrder],
        _order_input: object,
        queryset: models.QuerySet[library_models.Branch],
        _info: object,
    ) -> models.QuerySet[library_models.Branch]:
        return queryset.annotate(rnd=Random()).order_by("rnd")

    monkeypatch.setattr(BranchOrder, "apply_sync", classmethod(_random_annotation))

    payload, branch_sql = _branch_offset_page(_OFFSET_WITH_ACTIVE_ORDER)

    err = json_object(payload, "errors", 0)
    assert json_at(err, "extensions", "reason") == "order_required"
    assert json_at(err, "extensions", "argument") == "offset"
    assert branch_sql == []


@pytest.mark.django_db
def test_shipped_branches_offset_rejects_an_f_reference_to_a_random_annotation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The alias is resolved however the ordering names it, as a string or through ``F``.

    An ``F`` is a name too. Reading only the terms that arrive as strings leaves
    the same annotation reachable by the spelling Django itself produces when an
    expression references a select alias.
    """
    _seed_three_branches()

    def _random_annotation_via_f(
        _cls: type[BranchOrder],
        _order_input: object,
        queryset: models.QuerySet[library_models.Branch],
        _info: object,
    ) -> models.QuerySet[library_models.Branch]:
        return queryset.annotate(rnd=Random()).order_by(models.F("rnd").desc())

    monkeypatch.setattr(BranchOrder, "apply_sync", classmethod(_random_annotation_via_f))

    payload, branch_sql = _branch_offset_page(_OFFSET_WITH_ACTIVE_ORDER)

    err = json_object(payload, "errors", 0)
    assert json_at(err, "extensions", "reason") == "order_required"
    assert json_at(err, "extensions", "argument") == "offset"
    assert branch_sql == []


@pytest.mark.django_db
def test_shipped_branches_offset_rejects_a_descending_random_alias(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An annotation alias is resolved after a leading ``-``, so ``"-rnd"`` is still random."""
    _seed_three_branches()

    def _descending_alias(
        _cls: type[BranchOrder],
        _order_input: object,
        queryset: models.QuerySet[library_models.Branch],
        _info: object,
    ) -> models.QuerySet[library_models.Branch]:
        return queryset.annotate(rnd=Random()).order_by("-rnd")

    monkeypatch.setattr(BranchOrder, "apply_sync", classmethod(_descending_alias))

    payload, branch_sql = _branch_offset_page(_OFFSET_WITH_ACTIVE_ORDER)

    err = json_object(payload, "errors", 0)
    assert json_at(err, "extensions", "reason") == "order_required"
    assert json_at(err, "extensions", "argument") == "offset"
    assert branch_sql == []


@pytest.mark.django_db
def test_shipped_branches_offset_rejects_a_composed_random_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A composition is read through, so nesting does not launder a random term.

    ``Coalesce(Random(), Random())`` is not a ``Random()`` at its top level and
    every row it produces is still a fresh shuffle. The classification has to
    walk the expression the compiler will walk.
    """
    _seed_three_branches()

    def _composed_random(
        _cls: type[BranchOrder],
        _order_input: object,
        queryset: models.QuerySet[library_models.Branch],
        _info: object,
    ) -> models.QuerySet[library_models.Branch]:
        return queryset.order_by(Coalesce(Random(), Random()))

    monkeypatch.setattr(BranchOrder, "apply_sync", classmethod(_composed_random))

    payload, branch_sql = _branch_offset_page(_OFFSET_WITH_ACTIVE_ORDER)

    err = json_object(payload, "errors", 0)
    assert json_at(err, "extensions", "reason") == "order_required"
    assert json_at(err, "extensions", "argument") == "offset"
    assert branch_sql == []


@pytest.mark.django_db
def test_shipped_branches_offset_accepts_a_stable_annotated_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control for the annotation rows: an alias naming a stable expression pages.

    Resolving the alias is what the rejections above are about, not the presence
    of an annotation. A guard that refused every ordering it had to resolve would
    keep them green while breaking ordinary computed sorts.
    """
    _seed_three_branches()

    def _stable_annotation(
        _cls: type[BranchOrder],
        _order_input: object,
        queryset: models.QuerySet[library_models.Branch],
        _info: object,
    ) -> models.QuerySet[library_models.Branch]:
        return queryset.annotate(sort_key=Lower("name")).order_by("sort_key")

    monkeypatch.setattr(BranchOrder, "apply_sync", classmethod(_stable_annotation))

    payload, branch_sql = _branch_offset_page(_OFFSET_WITH_ACTIVE_ORDER)

    assert "errors" not in payload, payload
    assert json_at(payload, "data", "allLibraryBranchesViaListField") == [{"name": "Bravo"}]
    assert len(branch_sql) == 1
    statement = branch_sql[0].upper()
    assert "OFFSET 1" in statement, statement
    assert "LOWER(" in statement, statement
    assert RANDOM_ORDER_SQL not in statement, statement


def _evaluated_branches() -> models.QuerySet[library_models.Branch]:
    """A branch queryset whose rows were fetched before it is returned."""
    rows = library_models.Branch.objects.all()
    list(rows)  # fills the result cache the visibility seal is about to drop
    return rows


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("resolver", "limit", "statements"),
    [
        (list_resolver(lambda _root, _info: _evaluated_branches()), 2, 2),
        (list_resolver(lambda _root, _info: list(library_models.Branch.objects.all())), 2, 1),
        (list_resolver(lambda _root, _info: _evaluated_branches()), 0, 1),
    ],
    ids=["evaluated-queryset", "materialized-list", "evaluated-queryset-zero-width"],
)
def test_holder_branches_an_evaluated_resolver_queryset_is_read_again(
    resolver: ListResolver,
    limit: int,
    statements: int,
) -> None:
    """The visibility seal drops a returned queryset's cache, so a window reads it again.

    A ``DjangoListField`` resolver's queryset passes ``get_queryset`` and the
    visibility seal (spec-045 Decision 3), whose clone drops its result
    cache, so a positive-width window executes it once more after the
    resolver's own read. A list is windowed from the rows it holds, and a
    zero-width window issues no row query of its own. The counts are this
    fixture's: a plain queryset with nothing prefetched.
    """
    _seed_three_branches()

    @strawberry.type
    class _EvaluatedQuery:
        branches: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            resolver=list_resolver(resolver),
        )

    schema = DjangoSchema(query=_EvaluatedQuery, config=strawberry_config())
    with CaptureQueriesContext(connection) as ctx:
        payload = _post_sync(schema, f"{{ branches(limit: {limit}) {{ name }} }}")

    assert "errors" not in payload, payload
    assert len(json_list(payload, "data", "branches")) == min(limit, 3)
    branch_sql = [q["sql"] for q in ctx.captured_queries if "library_branch" in q["sql"]]
    assert len(branch_sql) == statements, branch_sql


@pytest.mark.django_db
@pytest.mark.parametrize("parents", [1, 2])
@pytest.mark.parametrize(
    ("field", "per_parent"),
    [("branches", 2), ("materialized", 1)],
    ids=["evaluated-queryset", "materialized-list"],
)
def test_holder_branches_a_nested_evaluated_queryset_is_read_again_per_parent(
    parents: int,
    field: str,
    per_parent: int,
) -> None:
    """The re-read is per resolution, so a nested field pays it once per parent row.

    Each holder resolves its own list. An evaluated queryset costs the
    resolver's read and the window's, two statements per parent; a list costs
    the resolver's read alone. One parent and two parents differ by exactly that
    per-parent cost.
    """
    _seed_three_branches()

    @strawberry.type
    class _BranchHolder:
        """A plain parent whose list fields resolve once per holder."""

        branches: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            resolver=list_resolver(lambda _root, _info: _evaluated_branches()),
        )
        materialized: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            resolver=list_resolver(
                lambda _root, _info: list(library_models.Branch.objects.all()),
            ),
        )

    @strawberry.type
    class _HolderQuery:
        def _holders(self) -> list[_BranchHolder]:
            return [_BranchHolder() for _ in range(parents)]

        # A local holder class is out of reach of the deferred annotation.
        holders: list[_BranchHolder] = strawberry.field(
            resolver=_holders,
            graphql_type=list[_BranchHolder],
        )

    schema = DjangoSchema(query=_HolderQuery, config=strawberry_config())
    with CaptureQueriesContext(connection) as ctx:
        payload = _post_sync(schema, f"{{ holders {{ {field}(limit: 2) {{ name }} }} }}")

    assert "errors" not in payload, payload
    branch_sql = [q["sql"] for q in ctx.captured_queries if "library_branch" in q["sql"]]
    assert len(branch_sql) == per_parent * parents, branch_sql


@pytest.mark.django_db
@pytest.mark.parametrize("parents", [1, 2])
def test_holder_shelves_a_warm_prefetch_returned_by_a_resolver_is_read_again_per_parent(
    parents: int,
) -> None:
    """``root.<relation>.all()`` from a warm prefetch is a cached queryset the seal clones.

    ``Manager.all`` hands back the prefetched queryset with its cache filled, and
    a ``DjangoListField`` resolver's queryset is sealed like any other, so each
    parent's window reads the shelves again. Only the generated many-side
    relation resolver windows a prefetch cache without a query.
    """
    _seed_three_shelves()

    @strawberry.type
    class _PrefetchedBranchHolder:
        """A plain parent holding a branch whose shelves were prefetched."""

        branch: strawberry.Private[library_models.Branch]

        shelves: list[library_schema.ShelfType] = DjangoListField(
            library_schema.ShelfType,
            resolver=prefetched_shelves,
        )

    @strawberry.type
    class _PrefetchQuery:
        def _holders(self) -> list[_PrefetchedBranchHolder]:
            branches = library_models.Branch.objects.order_by("name").prefetch_related("shelves")
            return [_PrefetchedBranchHolder(branch=branch) for branch in branches[:parents]]

        # A local holder class is out of reach of the deferred annotation.
        holders: list[_PrefetchedBranchHolder] = strawberry.field(
            resolver=_holders,
            graphql_type=list[_PrefetchedBranchHolder],
        )

    schema = DjangoSchema(query=_PrefetchQuery, config=strawberry_config())
    with CaptureQueriesContext(connection) as ctx:
        payload = _post_sync(schema, "{ holders { shelves(limit: 2) { code } } }")

    assert "errors" not in payload, payload
    shelf_sql = [q["sql"] for q in ctx.captured_queries if "library_shelf" in q["sql"]]
    # One prefetch for the parents, then one window read per parent.
    assert len(shelf_sql) == 1 + parents, shelf_sql


@pytest.mark.django_db
def test_shipped_branches_offset_bounds_rejected() -> None:
    # Negative offset
    payload_neg = graphql_payload(
        "{ allLibraryBranchesViaListField(offset: -1) { name } }",
    )
    assert "errors" in payload_neg
    assert payload_neg["data"] is None, payload_neg
    err_neg = json_object(payload_neg, "errors", 0)
    assert json_at(err_neg, "extensions", "code") == "LIST_ARGUMENT_INVALID"
    assert json_at(err_neg, "extensions", "reason") == "negative"
    assert json_at(err_neg, "extensions", "argument") == "offset"
    assert json_at(err_neg, "extensions", "value") == -1

    # Over ceiling (default policy max_list_rows is 100)
    payload_ceil = graphql_payload(
        "{ allLibraryBranchesViaListField(offset: 101) { name } }",
    )
    assert "errors" in payload_ceil
    assert payload_ceil["data"] is None, payload_ceil
    err_ceil = json_object(payload_ceil, "errors", 0)
    assert json_at(err_ceil, "extensions", "code") == "LIST_ARGUMENT_INVALID"
    assert json_at(err_ceil, "extensions", "reason") == "over_ceiling"
    assert json_at(err_ceil, "extensions", "argument") == "offset"
    assert json_at(err_ceil, "extensions", "value") == 101
    assert json_at(err_ceil, "extensions", "ceiling") == 100


@pytest.mark.django_db
def test_shipped_branches_limit_bounds_rejected() -> None:
    # Negative limit
    payload_neg = graphql_payload(
        "{ allLibraryBranchesViaListField(limit: -1) { name } }",
    )
    assert "errors" in payload_neg
    assert payload_neg["data"] is None, payload_neg
    err_neg = json_object(payload_neg, "errors", 0)
    assert json_at(err_neg, "extensions", "code") == "LIST_ARGUMENT_INVALID"
    assert json_at(err_neg, "extensions", "reason") == "negative"
    assert json_at(err_neg, "extensions", "argument") == "limit"
    assert json_at(err_neg, "extensions", "value") == -1

    # Over ceiling (101 > 100)
    payload_ceil = graphql_payload(
        "{ allLibraryBranchesViaListField(limit: 101) { name } }",
    )
    assert "errors" in payload_ceil
    assert payload_ceil["data"] is None, payload_ceil
    err_ceil = json_object(payload_ceil, "errors", 0)
    assert json_at(err_ceil, "extensions", "code") == "LIST_ARGUMENT_INVALID"
    assert json_at(err_ceil, "extensions", "reason") == "over_ceiling"
    assert json_at(err_ceil, "extensions", "argument") == "limit"
    assert json_at(err_ceil, "extensions", "value") == 101
    assert json_at(err_ceil, "extensions", "ceiling") == 100


# ---------------------------------------------------------------------------
# Coercion and limit: 0 short-circuiting
# ---------------------------------------------------------------------------


_LIMIT_VARIABLE_QUERY = """
query($lim: Int) {
  allLibraryBranchesViaListField(limit: $lim) {
    name
  }
}
"""


_OFFSET_VARIABLE_QUERY = """
query($off: Int) {
  allLibraryBranchesViaListField(offset: $off) {
    name
  }
}
"""


@pytest.mark.django_db
@pytest.mark.parametrize(
    "bad_value",
    ["one", True, 1.5],
    ids=["string", "boolean", "non-integral-float"],
)
def test_shipped_branches_a_limit_variable_outside_int_is_refused_before_sql(
    *,
    bad_value: str | bool | float,
) -> None:
    """Each coercion family owns its node: they fail at different layers.

    A string and a boolean are refused by variable coercion, a non-integral
    float by the integral check beside it. Sharing one node would let the first
    regression hide the other two, and the must-not half - that no resolver SQL
    runs - is the claim each of them is really making.
    """
    library_models.Branch.objects.create(name="Alpha", city="Boston")

    with CaptureQueriesContext(connection) as ctx:
        payload = graphql_payload(_LIMIT_VARIABLE_QUERY, variables={"lim": bad_value})

    assert "errors" in payload
    assert "Int cannot represent non-integer value" in json_str(payload, "errors", 0, "message")
    assert payload["data"] is None, payload
    assert tables_named(captured_sql(ctx), *app_tables()) == [], ctx.captured_queries


@pytest.mark.django_db
@pytest.mark.parametrize(
    "bad_value",
    ["one", True, 1.5],
    ids=["string", "boolean", "non-integral-float"],
)
def test_shipped_branches_an_offset_variable_outside_int_is_refused_before_sql(
    *,
    bad_value: str | bool | float,
) -> None:
    """Offset uses the same Int gate as ``limit``; coercion never reaches the resolver."""
    library_models.Branch.objects.create(name="Alpha", city="Boston")

    with CaptureQueriesContext(connection) as ctx:
        payload = graphql_payload(_OFFSET_VARIABLE_QUERY, variables={"off": bad_value})

    assert "errors" in payload
    assert "Int cannot represent non-integer value" in json_str(payload, "errors", 0, "message")
    assert payload["data"] is None, payload
    assert tables_named(captured_sql(ctx), *app_tables()) == [], ctx.captured_queries


@pytest.mark.django_db
def test_shipped_branches_a_float_limit_literal_is_refused_before_sql() -> None:
    """The document-literal path does not pass through variable coercion at all."""
    library_models.Branch.objects.create(name="Alpha", city="Boston")

    with CaptureQueriesContext(connection) as ctx:
        payload = graphql_payload(
            "{ allLibraryBranchesViaListField(limit: 1.5) { name } }",
        )

    assert "errors" in payload
    assert "Int cannot represent non-integer value" in json_str(payload, "errors", 0, "message")
    assert payload["data"] is None, payload
    assert tables_named(captured_sql(ctx), *app_tables()) == [], ctx.captured_queries


@pytest.mark.django_db
def test_shipped_branches_a_float_offset_literal_is_refused_before_sql() -> None:
    """The document-literal path for ``offset`` is the same gate as for ``limit``."""
    library_models.Branch.objects.create(name="Alpha", city="Boston")

    with CaptureQueriesContext(connection) as ctx:
        payload = graphql_payload(
            "{ allLibraryBranchesViaListField(offset: 1.5) { name } }",
        )

    assert "errors" in payload
    assert "Int cannot represent non-integer value" in json_str(payload, "errors", 0, "message")
    assert payload["data"] is None, payload
    assert tables_named(captured_sql(ctx), *app_tables()) == [], ctx.captured_queries


@pytest.mark.django_db
def test_shipped_branches_an_integral_float_limit_variable_coerces_and_runs() -> None:
    """The positive control for the rejections above.

    Without it they would all still pass if ``limit`` refused every float, which
    is a different contract from refusing the ones that are not whole numbers.
    """
    library_models.Branch.objects.create(name="Alpha", city="Boston")

    data = assert_graphql_success(_LIMIT_VARIABLE_QUERY, variables={"lim": 1.0})

    assert len(json_list(data, "allLibraryBranchesViaListField")) == 1


@pytest.mark.django_db
def test_shipped_branches_limit_zero_short_circuits_sql() -> None:
    library_models.Branch.objects.create(name="Alpha", city="Boston")
    library_models.Branch.objects.create(name="Bravo", city="Boston")

    with CaptureQueriesContext(connection) as ctx:
        data = assert_graphql_success(
            "{ allLibraryBranchesViaListField(limit: 0) { name } }",
        )
    assert json_at(data, "allLibraryBranchesViaListField") == []
    assert tables_named(captured_sql(ctx), *app_tables()) == [], ctx.captured_queries


@pytest.mark.django_db
def test_shipped_branches_offset_with_limit_zero_precondition() -> None:
    # offset: 1, limit: 0 without ordering violates precondition
    payload_no_ord = graphql_payload(
        "{ allLibraryBranchesViaListField(offset: 1, limit: 0) { name } }",
    )
    assert "errors" in payload_no_ord
    assert payload_no_ord["data"] is None, payload_no_ord
    assert json_at(payload_no_ord, "errors", 0, "extensions", "reason") == "order_required"

    # offset: 1, limit: 0 with active ordering short-circuits with 0 row queries
    with CaptureQueriesContext(connection) as ctx:
        payload_ord = assert_graphql_success(
            """
            query {
              allLibraryBranchesViaListField(
                orderBy: [{ city: ASC }]
                offset: 1
                limit: 0
              ) {
                name
              }
            }
            """,
        )
    assert json_at(payload_ord, "allLibraryBranchesViaListField") == []
    assert tables_named(captured_sql(ctx), *app_tables()) == [], ctx.captured_queries


# ---------------------------------------------------------------------------
# Holder schemas: trusted, non-queryset, presliced
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_holder_trusted_widened_field() -> None:
    @strawberry.type
    class _TrustedQuery:
        branches_trusted: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            max_rows=105,
            trusted_max_rows=True,
        )

    schema = DjangoSchema(query=_TrustedQuery, config=strawberry_config())
    library_models.Branch.objects.bulk_create(
        [library_models.Branch(name=f"Branch {i}", city="Boston") for i in range(105)],
    )

    # Omitted client limit returns widened max_rows (105)
    payload_wide = _post_sync(schema, "{ branchesTrusted { name } }")
    assert "errors" not in payload_wide, payload_wide
    assert len(json_list(payload_wide, "data", "branchesTrusted")) == 105

    # Client offset over policy ceiling (101 > 100) still rejects
    payload_offset = _post_sync(schema, "{ branchesTrusted(offset: 101) { name } }")
    assert "errors" in payload_offset
    assert payload_offset["data"] is None, payload_offset
    err = json_object(payload_offset, "errors", 0)
    assert json_at(err, "extensions", "reason") == "over_ceiling"
    assert json_at(err, "extensions", "ceiling") == 100


@pytest.mark.django_db
def test_holder_trusted_max_rows_rejects_a_limit_above_the_field_bound() -> None:
    """Trusted ``max_rows`` widens the limit ceiling to the field bound, not past it."""

    @strawberry.type
    class _TrustedQuery:
        branches_trusted: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            max_rows=105,
            trusted_max_rows=True,
        )

    schema = DjangoSchema(query=_TrustedQuery, config=strawberry_config())
    library_models.Branch.objects.create(name="Alpha", city="Boston")

    payload = _post_sync(schema, "{ branchesTrusted(limit: 106) { name } }")
    assert json_at(payload, "errors", 0, "extensions", "reason") == "over_ceiling"
    assert json_at(payload, "errors", 0, "extensions", "argument") == "limit"
    assert json_at(payload, "errors", 0, "extensions", "ceiling") == 105


@pytest.mark.django_db
def test_holder_trusted_max_rows_widens_the_limit_and_leaves_the_offset_ceiling() -> None:
    """A trusted ``max_rows`` of 7 under a policy of 5 serves ``limit: 7``, never ``offset: 6``."""

    @strawberry.type
    class _TrustedQuery:
        branches_trusted: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            max_rows=7,
            trusted_max_rows=True,
        )

    schema = DjangoSchema(
        query=_TrustedQuery,
        config=strawberry_config(),
        resource_policy={"max_list_rows": 5},
    )
    library_models.Branch.objects.bulk_create(
        [library_models.Branch(name=f"Branch {i}", city="Boston") for i in range(8)],
    )

    payload = _post_sync(schema, "{ branchesTrusted(limit: 7) { name } }")
    assert "errors" not in payload, payload
    assert len(json_list(payload, "data", "branchesTrusted")) == 7

    refused = _post_sync(schema, "{ branchesTrusted(offset: 6) { name } }")
    assert json_at(refused, "errors", 0, "extensions", "reason") == "over_ceiling"
    assert json_at(refused, "errors", 0, "extensions", "argument") == "offset"
    assert json_at(refused, "errors", 0, "extensions", "ceiling") == 5


@pytest.mark.django_db
def test_holder_an_order_alone_is_served_under_a_narrow_policy() -> None:
    """``orderBy`` with no bound is applied and refused nothing; the policy caps its rows."""
    create_users(1)
    _seed_three_branches()

    @strawberry.type
    class _OrderedQuery:
        branches: list[library_schema.BranchType] = DjangoListField(library_schema.BranchType)

    schema = DjangoSchema(
        query=_OrderedQuery,
        config=strawberry_config(),
        resource_policy={"max_list_rows": 2},
    )

    payload = _post_sync(
        schema,
        "{ branches(orderBy: [{ name: DESC }]) { name } }",
        client=_staff_client(),
    )
    assert payload == {"data": {"branches": [{"name": "Charlie"}, {"name": "Bravo"}]}}


@pytest.mark.django_db
def test_holder_untrusted_max_rows_caps_an_omitted_limit() -> None:
    """A field ``max_rows`` without the trusted opt-in narrows the default window."""

    @strawberry.type
    class _NarrowQuery:
        branches_narrow: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            max_rows=1,
        )

    schema = DjangoSchema(query=_NarrowQuery, config=strawberry_config())
    library_models.Branch.objects.create(name="Alpha", city="Boston")
    library_models.Branch.objects.create(name="Bravo", city="Boston")

    payload = _post_sync(schema, "{ branchesNarrow { name } }")
    assert "errors" not in payload, payload
    assert len(json_list(payload, "data", "branchesNarrow")) == 1


@pytest.mark.django_db
def test_holder_untrusted_max_rows_is_the_limit_ceiling() -> None:
    """Without the trusted opt-in, the field bound is the limit ceiling."""

    @strawberry.type
    class _NarrowQuery:
        branches_narrow: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            max_rows=50,
        )

    schema = DjangoSchema(query=_NarrowQuery, config=strawberry_config())
    library_models.Branch.objects.create(name="Alpha", city="Boston")

    payload = _post_sync(schema, "{ branchesNarrow(limit: 51) { name } }")
    assert json_at(payload, "errors", 0, "extensions", "reason") == "over_ceiling"
    assert json_at(payload, "errors", 0, "extensions", "argument") == "limit"
    assert json_at(payload, "errors", 0, "extensions", "ceiling") == 50


@pytest.mark.django_db
def test_holder_trusted_max_rows_without_max_rows_keeps_the_policy_ceiling() -> None:
    """The trusted opt-in widens only a declared bound; with none declared the policy governs.

    ``trusted_max_rows=True`` lets the field's own ``max_rows`` outrank the request
    policy. A field that declares no ``max_rows`` has no bound to outrank it with,
    so the omitted-limit window and the limit ceiling both stay at ``max_list_rows``.
    """
    _seed_three_branches()

    @strawberry.type
    class _TrustedUndeclaredQuery:
        branches_trusted: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            trusted_max_rows=True,
        )

    schema = DjangoSchema(
        query=_TrustedUndeclaredQuery,
        config=strawberry_config(),
        resource_policy={"max_list_rows": 2},
    )

    with CaptureQueriesContext(connection) as ctx:
        payload = _post_sync(schema, "{ branchesTrusted { name } }")
    assert "errors" not in payload, payload
    assert len(json_list(payload, "data", "branchesTrusted")) == 2
    branch_sql = [q["sql"].upper() for q in ctx.captured_queries if "library_branch" in q["sql"]]
    assert len(branch_sql) == 1, branch_sql
    assert "LIMIT 2" in branch_sql[0], branch_sql[0]

    payload_over = _post_sync(schema, "{ branchesTrusted(limit: 3) { name } }")
    assert json_at(payload_over, "errors", 0, "extensions", "reason") == "over_ceiling"
    assert json_at(payload_over, "errors", 0, "extensions", "argument") == "limit"
    assert json_at(payload_over, "errors", 0, "extensions", "ceiling") == 2


@pytest.mark.django_db
def test_holder_materialized_and_nullable_none_fields() -> None:
    @strawberry.type
    class _NonQsQuery:
        branches_materialized: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            resolver=list_resolver(
                lambda _root, _info: list(library_models.Branch.objects.all()),
            ),
        )
        branches_nullable_none: list[library_schema.BranchType] | None = DjangoListField(
            library_schema.BranchType,
            resolver=list_resolver(lambda _root, _info: None),
        )

    schema = DjangoSchema(query=_NonQsQuery, config=strawberry_config())
    library_models.Branch.objects.create(name="Alpha", city="Boston")
    library_models.Branch.objects.create(name="Bravo", city="Boston")
    library_models.Branch.objects.create(name="Charlie", city="Boston")

    # Materialized list: limit and offset 0 work
    p_mat = _post_sync(schema, "{ branchesMaterialized(limit: 2) { name } }")
    assert "errors" not in p_mat, p_mat
    assert len(json_list(p_mat, "data", "branchesMaterialized")) == 2

    p_mat_off0 = _post_sync(schema, "{ branchesMaterialized(offset: 0) { name } }")
    assert "errors" not in p_mat_off0, p_mat_off0
    assert len(json_list(p_mat_off0, "data", "branchesMaterialized")) == 3

    # Nonzero offset rejects order_required
    p_mat_off = _post_sync(schema, "{ branchesMaterialized(offset: 1) { name } }")
    assert json_at(p_mat_off, "errors", 0, "extensions", "reason") == "order_required"

    # Non-null orderBy rejects queryset_required
    p_mat_ord = _post_sync(schema, "{ branchesMaterialized(orderBy: []) { name } }")
    assert json_at(p_mat_ord, "errors", 0, "extensions", "reason") == "queryset_required"
    assert "on branchesMaterialized" in json_str(p_mat_ord, "errors", 0, "message")

    # Nullable None list: limit and offset 0 return null
    p_none = _post_sync(schema, "{ branchesNullableNone(limit: 2) { name } }")
    assert "errors" not in p_none, p_none
    assert json_at(p_none, "data", "branchesNullableNone") is None

    p_none_off0 = _post_sync(schema, "{ branchesNullableNone(offset: 0) { name } }")
    assert "errors" not in p_none_off0, p_none_off0
    assert json_at(p_none_off0, "data", "branchesNullableNone") is None

    p_none_off = _post_sync(schema, "{ branchesNullableNone(offset: 1) { name } }")
    assert json_at(p_none_off, "errors", 0, "extensions", "reason") == "order_required"

    p_none_ord = _post_sync(schema, "{ branchesNullableNone(orderBy: []) { name } }")
    assert json_at(p_none_ord, "errors", 0, "extensions", "reason") == "queryset_required"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "resolver",
    [
        list_resolver(lambda _root, _info: library_models.Branch.objects.all()),
        list_resolver(lambda _root, _info: library_models.Branch.objects),
    ],
    ids=["queryset", "manager"],
)
def test_holder_a_query_source_resolver_still_applies_target_visibility(
    resolver: ListResolver,
) -> None:
    """A ``QuerySet`` or ``Manager`` resolver still runs ``BranchType.get_queryset``."""
    library_models.Branch.objects.create(name="Alpha", city="Boston")
    library_models.Branch.objects.create(name="Hidden", city="restricted")

    @strawberry.type
    class _SourceQuery:
        branches: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            resolver=resolver,
        )

    payload = _post_sync(
        DjangoSchema(query=_SourceQuery, config=strawberry_config()),
        "{ branches { name } }",
    )
    assert "errors" not in payload, payload
    names = [json_at(row, "name") for row in json_list(payload, "data", "branches")]
    assert names == ["Alpha"]


@pytest.mark.django_db
def test_holder_a_materialized_list_skips_target_visibility() -> None:
    """A python-list resolver returns restricted-city rows the queryset path hides."""
    library_models.Branch.objects.create(name="Alpha", city="Boston")
    library_models.Branch.objects.create(name="Hidden", city="restricted")

    @strawberry.type
    class _ListQuery:
        branches: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            resolver=list_resolver(
                lambda _root, _info: list(library_models.Branch.objects.order_by("name")),
            ),
        )

    payload = _post_sync(
        DjangoSchema(query=_ListQuery, config=strawberry_config()),
        "{ branches { name } }",
    )
    assert "errors" not in payload, payload
    names = [json_at(row, "name") for row in json_list(payload, "data", "branches")]
    assert names == ["Alpha", "Hidden"]


@pytest.mark.django_db
def test_holder_presliced_configuration_error_under_pass_through() -> None:
    @strawberry.type
    class _PreslicedQuery:
        branches_presliced: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            resolver=list_resolver(lambda _root, _info: library_models.Branch.objects.all()[:5]),
        )

    schema = DjangoSchema(query=_PreslicedQuery, config=strawberry_config())
    library_models.Branch.objects.create(name="Alpha", city="Boston")

    # Omitted arguments
    p_omit = _post_sync(
        schema,
        "{ branchesPresliced { name } }",
        extra_settings=ERROR_POLICY_PASS_THROUGH,
    )
    assert p_omit["data"] is None
    assert "sliced" in json_str(p_omit, "errors", 0, "message").lower()

    # Active limit argument
    p_act = _post_sync(
        schema,
        "{ branchesPresliced(limit: 2) { name } }",
        extra_settings=ERROR_POLICY_PASS_THROUGH,
    )
    assert p_act["data"] is None
    assert "sliced" in json_str(p_act, "errors", 0, "message").lower()


# ---------------------------------------------------------------------------
# Order precedence, aggregation distinct, error pairs
# ---------------------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    "order_by",
    ["[]", "[{ id: null }]"],
    ids=["empty-list", "all-null-term"],
)
def test_shipped_branches_an_ordering_with_no_terms_does_not_satisfy_an_offset(
    order_by: str,
) -> None:
    """Two different spellings of "supplied but empty", each its own regression.

    An empty list holds no term; a list whose only term is null holds one with no
    direction. One node could not say which of the two stopped answering
    ``order_required``.
    """
    payload = graphql_payload(
        f"{{ allLibraryBranchesViaListField(orderBy: {order_by}, offset: 1) {{ name }} }}",
    )
    assert json_at(payload, "errors", 0, "extensions", "reason") == "order_required"


@pytest.mark.django_db
def test_shipped_branches_an_order_permission_denial_precedes_the_order_requirement() -> None:
    """A staff-gated term under an anonymous user answers permission, not ordering.

    A precedence claim between two rejections is independent of whether either
    rejection fires on its own, so it owns a node rather than riding beside them.
    """
    payload = graphql_payload(
        "{ allLibraryBranchesViaListField(orderBy: [{ name: ASC }], offset: 1) { name } }",
    )
    assert json_at(payload, "errors", 0, "extensions", "code") == "ORDER_PERMISSION_DENIED"


@pytest.mark.django_db
def test_shipped_branches_aggregate_order_no_distinct_in_sql() -> None:
    """A to-many ``orderBy`` term pages distinct branches without a ``SELECT DISTINCT``."""
    create_users(1)
    client = _staff_client()
    for i in range(3):
        b = library_models.Branch.objects.create(name=f"Branch {i}", city="Boston")
        library_models.Shelf.objects.create(code=f"S-{i}-1", branch=b)
        library_models.Shelf.objects.create(code=f"S-{i}-2", branch=b)

    query = """
    query {
      allLibraryBranchesViaListField(
        orderBy: [{ shelves: { code: DESC } }]
        offset: 1
        limit: 2
      ) {
        name
      }
    }
    """
    with CaptureQueriesContext(connection) as ctx:
        data = assert_graphql_success(query, client=client)
    rows = json_list(data, "allLibraryBranchesViaListField")
    assert len(rows) == 2
    assert len({json_at(r, "name") for r in rows}) == 2

    distinct_sql = [q["sql"] for q in ctx.captured_queries if "DISTINCT" in q["sql"].upper()]
    assert distinct_sql == [], distinct_sql


@pytest.mark.django_db
def test_shipped_branches_a_negative_offset_is_named_before_a_negative_limit() -> None:
    """Two invalid arguments in one request; the rejection names the first."""
    payload = graphql_payload(
        "{ allLibraryBranchesViaListField(offset: -1, limit: -1) { name } }",
    )
    assert json_at(payload, "errors", 0, "extensions", "reason") == "negative"
    assert json_at(payload, "errors", 0, "extensions", "argument") == "offset"


@pytest.mark.django_db
@pytest.mark.parametrize("limit", [-1, 101])
def test_shipped_branches_an_offset_over_its_ceiling_is_named_before_a_bad_limit(
    limit: int,
) -> None:
    """The rejection names ``offset`` alone, whatever is wrong with ``limit``."""
    payload = graphql_payload(
        f"{{ allLibraryBranchesViaListField(offset: 101, limit: {limit}) {{ name }} }}",
    )
    assert len(json_list(payload, "errors")) == 1
    assert json_at(payload, "errors", 0, "extensions", "reason") == "over_ceiling"
    assert json_at(payload, "errors", 0, "extensions", "argument") == "offset"
    assert json_at(payload, "errors", 0, "extensions", "value") == 101


@pytest.mark.django_db
def test_shipped_branches_a_materialized_source_is_named_before_the_order_requirement() -> None:
    """A list cannot be ordered OR offset; the source defect is the answer."""

    @strawberry.type
    class _MatQuery:
        branches_materialized: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            resolver=list_resolver(
                lambda _root, _info: list(library_models.Branch.objects.all()),
            ),
        )

    payload = _post_sync(
        DjangoSchema(query=_MatQuery, config=strawberry_config()),
        "{ branchesMaterialized(orderBy: [{ city: ASC }], offset: 1) { name } }",
    )
    assert json_at(payload, "errors", 0, "extensions", "reason") == "queryset_required"


@pytest.mark.django_db
def test_shipped_branches_a_presliced_source_is_named_before_the_ordering_runs() -> None:
    """A source that already took its own window is sealed before ordering touches it."""

    @strawberry.type
    class _PreQuery:
        branches_presliced: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            resolver=list_resolver(lambda _root, _info: library_models.Branch.objects.all()[:2]),
        )

    payload = _post_sync(
        DjangoSchema(query=_PreQuery, config=strawberry_config()),
        "{ branchesPresliced(orderBy: [{ city: ASC }]) { name } }",
        extra_settings=ERROR_POLICY_PASS_THROUGH,
    )
    assert payload["data"] is None
    assert "sliced" in json_str(payload, "errors", 0, "message").lower()


# ---------------------------------------------------------------------------
# Combined querysets, OrderSet results, naming converters, model ordering, reference parity
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_holder_branches_serve_a_combined_source_and_result_as_their_primary_key_sets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A union source and a union ``OrderSet`` result are windowed as the rows they select.

    The source seal rewrites the union as its primary-key set before
    ``BranchType.get_queryset`` narrows it, and the post-``OrderSet`` seal does
    the same to the override's return, so the window is taken on a query Django
    can narrow and slice.
    """
    library_models.Branch.objects.create(name="A", city="Boston")
    library_models.Branch.objects.create(name="B", city="Boston")

    visibility_calls = 0
    original_get_queryset = library_schema.BranchType.get_queryset

    def _tracking_get_queryset(
        _cls: type[library_schema.BranchType],
        queryset: models.QuerySet[library_models.Branch],
        info: strawberry.Info[object, object],
        **kwargs: object,
    ) -> models.QuerySet[library_models.Branch]:
        nonlocal visibility_calls
        visibility_calls += 1
        return original_get_queryset(queryset, info, **kwargs)

    monkeypatch.setattr(
        library_schema.BranchType,
        "get_queryset",
        classmethod(_tracking_get_queryset),
    )

    # Combined source queryset: union combinator
    @strawberry.type
    class _CombinedQuery:
        branches_combined: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            resolver=list_resolver(
                lambda _root, _info: library_models.Branch.objects.filter(name="A").union(
                    library_models.Branch.objects.filter(name="B"),
                ),
            ),
        )

    schema = DjangoSchema(query=_CombinedQuery, config=strawberry_config())

    p_act = _post_sync(
        schema,
        "{ branchesCombined(limit: 5) { name } }",
        extra_settings=ERROR_POLICY_PASS_THROUGH,
    )
    assert "errors" not in p_act, p_act
    assert sorted(
        json_str(row, "name") for row in json_list(p_act, "data", "branchesCombined")
    ) == ["A", "B"]
    assert visibility_calls == 1

    def _combined_apply_sync(
        _cls: type[BranchOrder],
        _order_input: object,
        queryset: models.QuerySet[library_models.Branch],
        _info: object,
    ) -> models.QuerySet[library_models.Branch]:
        return queryset.filter(name="A").union(queryset.filter(name="B")).order_by("name")

    monkeypatch.setattr(BranchOrder, "apply_sync", classmethod(_combined_apply_sync))

    with override_settings(**ERROR_POLICY_PASS_THROUGH):
        p_hook = assert_graphql_success(
            """
            query {
              allLibraryBranchesViaListField(
                orderBy: [{ city: ASC }]
                offset: 1
              ) {
                name
              }
            }
            """,
        )
    assert json_at(p_hook, "allLibraryBranchesViaListField") == [{"name": "B"}]


def _combined_genre_source(
    _root: object,
    _info: strawberry.Info[object, object],
) -> models.QuerySet[library_models.Genre]:
    return library_models.Genre.objects.filter(name="A").union(
        library_models.Genre.objects.exclude(name="A"),
    )


def _combined_genre_schema() -> DjangoSchema:
    """A union source on a list field and a connection, the optimizer installed."""

    @strawberry.type
    class _CombinedGenreQuery:
        genres_combined: list[library_schema.GenreType] = DjangoListField(
            library_schema.GenreType,
            resolver=_combined_genre_source,
        )
        genres_combined_connection: DjangoConnection[library_schema.GenreType] = (
            DjangoConnectionField(library_schema.GenreType, resolver=_combined_genre_source)
        )

    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=_CombinedGenreQuery,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
        resource_policy={"max_list_rows": 3},
    )


@pytest.mark.django_db
def test_holder_genres_a_combined_source_is_bounded_with_the_optimizer_installed() -> None:
    for name in (
        "A",
        "B",
        "C",
        "D",
    ):
        library_models.Genre.objects.create(name=name)

    with CaptureQueriesContext(connection) as ctx:
        payload = _post_sync(
            _combined_genre_schema(),
            "{ genresCombined { name } }",
            extra_settings=ERROR_POLICY_PASS_THROUGH,
        )

    assert "errors" not in payload, payload
    names = [json_at(row, "name") for row in json_list(payload, "data", "genresCombined")]
    assert len(names) == 3
    assert set(names) <= {
        "A",
        "B",
        "C",
        "D",
    }
    genre_sql = [q["sql"] for q in ctx.captured_queries if "library_genre" in q["sql"]]
    assert len(genre_sql) == 1, genre_sql
    assert "UNION" in genre_sql[0].upper()
    assert "LIMIT 3" in genre_sql[0].upper()


@pytest.mark.django_db
def test_holder_genres_a_combined_connection_runs_unplanned_with_the_optimizer_installed() -> None:
    for name in (
        "A",
        "B",
        "C",
        "D",
    ):
        library_models.Genre.objects.create(name=name)

    payload = _post_sync(
        _combined_genre_schema(),
        "{ genresCombinedConnection(first: 3) { edges { node { name } } } }",
        extra_settings=ERROR_POLICY_PASS_THROUGH,
    )

    assert "errors" not in payload, payload
    edges = json_list(payload, "data", "genresCombinedConnection", "edges")
    assert [json_at(edge, "node", "name") for edge in edges] == ["A", "B", "C"]


_BRANCH_ORDER_SHAPE_PREFIX = (
    "BranchOrder.apply_sync must return an unevaluated, unsliced QuerySet of Branch rows; got "
)


async def _awaitable_queryset(
    queryset: models.QuerySet[library_models.Branch],
) -> models.QuerySet[library_models.Branch]:
    return queryset


def _override_in_place_routing(
    _cls: type[BranchOrder],
    _order_input: object,
    queryset: models.QuerySet[library_models.Branch],
    _info: object,
) -> models.QuerySet[library_models.Branch]:
    set_queryset_hints(queryset, {"tenant": 2})
    return queryset


def _override_evaluated(
    _cls: type[BranchOrder],
    _order_input: object,
    queryset: models.QuerySet[library_models.Branch],
    _info: object,
) -> models.QuerySet[library_models.Branch]:
    list(queryset)
    return queryset


def _override_evaluated_annotated(
    _cls: type[BranchOrder],
    _order_input: object,
    queryset: models.QuerySet[library_models.Branch],
    _info: object,
) -> models.QuerySet[library_models.Branch]:
    annotated = queryset.annotate(rows=models.Count("pk"))
    list(annotated)
    return annotated


#: One row per defect class the post-``OrderSet`` seal can name live, the evaluated class
#: twice (plain rows, and rows whose fetch ran a selected ``Count`` annotation):
#: ``(override, expected message start, required substrings, resolver queries)``.
#: The query count is the must-not half - a defect the seal catches before the
#: window is taken must leave the database untouched, and the three rows that do
#: issue one prove the count is measured rather than assumed.
_MALFORMED_APPLY_SYNC_ROWS: tuple[
    tuple[str, _ApplySyncOverride, str, tuple[str, ...], int],
    ...,
] = (
    (
        "evaluated",
        _override_evaluated,
        _BRANCH_ORDER_SHAPE_PREFIX + "evaluated defect",
        (),
        1,
    ),
    (
        "evaluated-annotated",
        _override_evaluated_annotated,
        _BRANCH_ORDER_SHAPE_PREFIX + "evaluated defect",
        ("the result cache is populated",),
        1,
    ),
    (
        "materialized-list",
        lambda _cls, _order_input, queryset, _info: list(queryset),
        _BRANCH_ORDER_SHAPE_PREFIX + "type defect",
        (),
        1,
    ),
    (
        "none",
        lambda _cls, _order_input, _queryset, _info: None,
        _BRANCH_ORDER_SHAPE_PREFIX + "type defect",
        (),
        0,
    ),
    (
        "projection",
        lambda _cls, _order_input, queryset, _info: queryset.values("name"),
        _BRANCH_ORDER_SHAPE_PREFIX + "projection defect",
        (),
        0,
    ),
    (
        "wrong-model",
        lambda _cls, _order_input, _queryset, _info: library_models.Book.objects.all(),
        _BRANCH_ORDER_SHAPE_PREFIX + "table defect",
        (),
        0,
    ),
    (
        "sliced",
        lambda _cls, _order_input, queryset, _info: queryset.order_by("name")[:1],
        _BRANCH_ORDER_SHAPE_PREFIX + "sliced defect",
        (),
        0,
    ),
    (
        "combined-duplicates",
        lambda _cls, _order_input, queryset, _info: queryset.union(queryset, all=True),
        (
            "BranchOrder.apply_sync returned a combined queryset; the visibility boundary serves "
            "a combined queryset as the set of Branch primary keys it selects"
        ),
        ("union: union(all=True) keeps duplicate rows, which a primary-key set cannot",),
        0,
    ),
    (
        "awaitable-in-sync",
        lambda _cls, _order_input, queryset, _info: _awaitable_queryset(queryset),
        "BranchOrder.apply_sync returned an awaitable in a sync resolver context.",
        (),
        0,
    ),
    (
        "routing-rewritten-in-place",
        _override_in_place_routing,
        "BranchOrder.apply_sync changed database routing intent",
        ("expected db=None, hints={}", "got db=None, hints={'tenant': 2}"),
        0,
    ),
)


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "override",
        "message_start",
        "substrings",
        "resolver_queries",
    ),
    [row[1:] for row in _MALFORMED_APPLY_SYNC_ROWS],
    ids=[row[0] for row in _MALFORMED_APPLY_SYNC_ROWS],
)
def test_holder_branches_a_malformed_apply_sync_result_names_its_own_defect(
    monkeypatch: pytest.MonkeyPatch,
    override: _ApplySyncOverride,
    message_start: str,
    substrings: tuple[str, ...],
    resolver_queries: int,
) -> None:
    """Each malformed ``apply_sync`` result names its exact defect, on its own node.

    The defect classes are independent boundaries in the seal, so a regression in
    an early one must not stop the later ones from running. Every row runs a real
    ``/graphql/`` request against the shipped field with the override in place,
    asserts the rejection it specifically must produce rather than the sentence
    the rows share, and captures SQL so a row that must not reach the database
    proves it did not.
    """
    library_models.Branch.objects.create(name="A", city="Boston")
    monkeypatch.setattr(BranchOrder, "apply_sync", classmethod(override))

    with (
        override_settings(**ERROR_POLICY_PASS_THROUGH),
        CaptureQueriesContext(connection) as ctx,
    ):
        payload = graphql_payload(
            "{ allLibraryBranchesViaListField(orderBy: [{ city: ASC }]) { name } }",
        )

    assert payload["data"] is None
    message = json_str(payload, "errors", 0, "message")
    assert message.startswith(message_start), message
    assert [substring for substring in substrings if substring not in message] == [], message
    branch_sql = [q["sql"] for q in ctx.captured_queries if "library_branch" in q["sql"].lower()]
    assert len(branch_sql) == resolver_queries, branch_sql


class _InstanceHints(dict[str, models.Model]):
    """A ``dict`` subclass a project hands ``Manager.db_manager(using, hints=...)``."""


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("using", "routed_as_the_hint"),
    [(None, [True]), ("default", [])],
    ids=["unrouted", "explicit-alias"],
)
def test_holder_branches_order_by_keeps_a_dict_subclass_hints_object_the_source_carries(
    using: str | None,
    routed_as_the_hint: list[bool],
) -> None:
    """An ordered source keeps the very hints object ``db_manager(hints=...)`` gave it.

    ``QuerySet._clone`` hands a non-empty hints object on as the same object, so the
    shipped ``BranchOrder`` returns a queryset whose hints ARE the source's. The
    post-``OrderSet`` seal holds a hints object that is not an exact ``dict`` by
    reference, and the same object is the same routing intent, so the request is
    served in the requested order. An unrouted source passes the exact instance
    hint to the deployment's router before the result is pinned; an explicit
    alias needs no router call.
    """
    bravo = library_models.Branch.objects.create(name="Bravo", city="Denver")
    library_models.Branch.objects.create(name="Alpha", city="Austin")
    routed_instances: list[object] = []

    class _HintRouter:
        def db_for_read(self, model: type[models.Model], **hints: object) -> str:
            if model is library_models.Branch:
                routed_instances.append(hints.get("instance"))
            return "default"

    def _hinted_branches(_root: object, _info: object) -> models.QuerySet[library_models.Branch]:
        manager = library_models.Branch.objects.db_manager(
            using,
            hints=_InstanceHints(instance=bravo),
        )
        return manager.all()

    @strawberry.type
    class _HintedQuery:
        branches: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            resolver=list_resolver(_hinted_branches),
        )

    schema = DjangoSchema(query=_HintedQuery, config=strawberry_config())
    payload = _post_sync(
        schema,
        "{ branches(orderBy: [{ city: DESC }]) { name } }",
        extra_settings={**ERROR_POLICY_PASS_THROUGH, "DATABASE_ROUTERS": [_HintRouter()]},
    )

    assert payload == {"data": {"branches": [{"name": "Bravo"}, {"name": "Alpha"}]}}, payload
    assert [instance is bravo for instance in routed_instances] == routed_as_the_hint


class _UpperConverter(NameConverter):
    """Publishes every schema name upper-cased, so no wire name matches its default spelling."""

    @override
    def get_graphql_name(self, obj: HasGraphQLName) -> str:
        name = super().get_graphql_name(obj)
        return name.upper()


@pytest.mark.django_db
def test_holder_naming_converters() -> None:
    # 1. auto_camel_case=False
    @strawberry.type
    class _SnakeQuery:
        branches: list[library_schema.BranchType] = DjangoListField(library_schema.BranchType)

    snake_schema = DjangoSchema(
        query=_SnakeQuery,
        config=strawberry_config(auto_camel_case=False),
    )
    # Introspect args
    introspect_q = """
    query {
      __schema {
        queryType {
          fields {
            name
            args {
              name
            }
          }
        }
      }
    }
    """
    p_intro = _post_sync(snake_schema, introspect_q)
    field_args = {
        json_at(a, "name")
        for a in json_list(p_intro, "data", "__schema", "queryType", "fields", 0, "args")
    }
    assert "order_by" in field_args
    assert "offset" in field_args
    assert "limit" in field_args

    # Error message reports 'offset' wire name
    p_err = _post_sync(
        snake_schema,
        "{ branches(order_by: [{ id: null }], offset: 1) { name } }",
    )
    assert json_at(p_err, "errors", 0, "extensions", "argument") == "offset"

    # 2. Custom NameConverter
    @strawberry.type
    class _UpperQuery:
        branches: list[library_schema.BranchType] = DjangoListField(library_schema.BranchType)

    upper_schema = DjangoSchema(
        query=_UpperQuery,
        config=strawberry_config(name_converter=_UpperConverter()),
    )
    p_up_intro = _post_sync(
        upper_schema,
        "query { __schema { queryType { fields { name args { name } } } } }",
    )
    up_args = {
        json_at(a, "name")
        for a in json_list(p_up_intro, "data", "__schema", "queryType", "fields", 0, "args")
    }
    assert "OFFSET" in up_args
    assert "LIMIT" in up_args
    assert "ORDERBY" in up_args

    p_up_err = _post_sync(upper_schema, "{ BRANCHES(OFFSET: -1) { NAME } }")
    assert json_at(p_up_err, "errors", 0, "extensions", "argument") == "OFFSET"

    # 3. The rejection reports the PUBLISHED name and runs the converter no more than
    #    a successful request does: Strawberry maps arguments through the converter
    #    on every execution, and the framework's error path adds nothing to that.
    class _CountingConverter(NameConverter):
        calls = 0

        @override
        def from_argument(self, argument: StrawberryArgument) -> str:
            type(self).calls += 1
            return super().from_argument(argument).upper()

    @strawberry.type
    class _CountingQuery:
        branches: list[library_schema.BranchType] = DjangoListField(library_schema.BranchType)

    counting_schema = DjangoSchema(
        query=_CountingQuery,
        config=strawberry_config(name_converter=_CountingConverter()),
    )
    p_intro = _post_sync(
        counting_schema,
        "query { __schema { queryType { fields { name args { name } } } } }",
    )
    published = {
        json_at(a, "name")
        for a in json_list(p_intro, "data", "__schema", "queryType", "fields", 0, "args")
    }
    assert published == {"OFFSET", "LIMIT", "ORDERBY"}

    before = _CountingConverter.calls
    p_ok = _post_sync(counting_schema, "{ branches(LIMIT: 1) { name } }")
    assert "errors" not in p_ok, p_ok
    per_success = _CountingConverter.calls - before

    before = _CountingConverter.calls
    p_rejected = _post_sync(counting_schema, "{ branches(OFFSET: -1) { name } }")
    assert json_at(p_rejected, "errors", 0, "extensions", "argument") == "OFFSET"
    assert _CountingConverter.calls - before == per_success


@pytest.mark.django_db
def test_holder_naming_converters_name_the_order_argument() -> None:
    """Every rejection that names the order argument names it in the published spelling.

    A materialized source's ``queryset_required`` and ``order_required`` refusals
    and the queryset guard's ``order_required`` refusal each read the order
    argument's wire name from the executable schema, so under a converter that
    publishes ``ORDERBY`` none of them falls back to the default ``orderBy``.
    """
    library_models.Branch.objects.create(name="Alpha", city="Boston")

    @strawberry.type
    class _UpperOrderQuery:
        branches_materialized: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            resolver=list_resolver(
                lambda _root, _info: list(library_models.Branch.objects.all()),
            ),
        )
        branches: list[library_schema.BranchType] = DjangoListField(library_schema.BranchType)

    schema = DjangoSchema(
        query=_UpperOrderQuery,
        config=strawberry_config(name_converter=_UpperConverter()),
    )
    ordering_phrase = "requires an active ordering via 'ORDERBY' or model 'Meta.ordering'."

    p_mat_ord = _post_sync(schema, "{ BRANCHESMATERIALIZED(ORDERBY: []) { NAME } }")
    assert json_at(p_mat_ord, "errors", 0, "extensions", "reason") == "queryset_required"
    assert json_at(p_mat_ord, "errors", 0, "extensions", "argument") == "ORDERBY"

    p_mat_off = _post_sync(schema, "{ BRANCHESMATERIALIZED(OFFSET: 1) { NAME } }")
    assert json_at(p_mat_off, "errors", 0, "extensions", "reason") == "order_required"
    assert json_at(p_mat_off, "errors", 0, "extensions", "argument") == "OFFSET"
    assert ordering_phrase in json_str(p_mat_off, "errors", 0, "message")

    p_qs_off = _post_sync(schema, "{ BRANCHES(OFFSET: 1) { NAME } }")
    assert json_at(p_qs_off, "errors", 0, "extensions", "reason") == "order_required"
    assert json_at(p_qs_off, "errors", 0, "extensions", "argument") == "OFFSET"
    assert ordering_phrase in json_str(p_qs_off, "errors", 0, "message")


@pytest.mark.django_db
def test_holder_model_default_ordering_verdicts() -> None:
    @strawberry.type
    class _GlossaryOrderingQuery:
        terms_default_ordered: list[glossary_schema.GlossaryTermType] = DjangoListField(
            glossary_schema.GlossaryTermType,
        )
        terms_cleared_ordering: list[glossary_schema.GlossaryTermType] = DjangoListField(
            glossary_schema.GlossaryTermType,
            resolver=list_resolver(
                lambda _root, _info: glossary_models.GlossaryTerm.objects.all().order_by(),
            ),
        )

    schema = DjangoSchema(query=_GlossaryOrderingQuery, config=strawberry_config())
    status = glossary_models.GlossaryStatus.objects.create(key="shipped", label="Shipped")
    glossary_models.GlossaryTerm.objects.create(
        title="Beta",
        title_sort="b",
        anchor="beta",
        status=status,
        status_text="Shipped",
        entry_order=2,
    )
    glossary_models.GlossaryTerm.objects.create(
        title="Alpha",
        title_sort="a",
        anchor="alpha",
        status=status,
        status_text="Shipped",
        entry_order=1,
    )
    glossary_models.GlossaryTerm.objects.create(
        title="Gamma",
        title_sort="g",
        anchor="gamma",
        status=status,
        status_text="Shipped",
        entry_order=3,
    )

    # Model default ordering (entry_order, title_sort) allows offset: 1 with no orderBy
    with CaptureQueriesContext(connection) as ctx:
        payload_ok = _post_sync(
            schema,
            "{ termsDefaultOrdered(offset: 1) { title } }",
        )
    assert "errors" not in payload_ok, payload_ok
    titles = [
        json_at(row, "title") for row in json_list(payload_ok, "data", "termsDefaultOrdered")
    ]
    assert titles == ["Beta", "Gamma"]

    # Verify no injected pk tiebreaker in SQL (only entry_order, title_sort)
    order_sqls = [q["sql"] for q in ctx.captured_queries if "ORDER BY" in q["sql"].upper()]
    assert len(order_sqls) > 0
    assert "id" not in order_sqls[0].lower().split("order by")[-1]

    # Sibling clearing default ordering (.order_by()) flips to order_required
    payload_cleared = _post_sync(
        schema,
        "{ termsClearedOrdering(offset: 1) { title } }",
    )
    assert json_at(payload_cleared, "errors", 0, "extensions", "reason") == "order_required"


@pytest.mark.django_db
def test_holder_reversed_model_default_ordering_still_pages() -> None:
    """``.reverse()`` keeps the model's own order, so a positive offset is still served."""

    @strawberry.type
    class _ReversedQuery:
        terms_reversed: list[glossary_schema.GlossaryTermType] = DjangoListField(
            glossary_schema.GlossaryTermType,
            resolver=list_resolver(
                lambda _root, _info: glossary_models.GlossaryTerm.objects.all().reverse(),
            ),
        )

    schema = DjangoSchema(query=_ReversedQuery, config=strawberry_config())
    status = glossary_models.GlossaryStatus.objects.create(key="shipped", label="Shipped")
    glossary_models.GlossaryTerm.objects.create(
        title="Alpha",
        title_sort="a",
        anchor="alpha",
        status=status,
        status_text="Shipped",
        entry_order=1,
    )
    glossary_models.GlossaryTerm.objects.create(
        title="Beta",
        title_sort="b",
        anchor="beta",
        status=status,
        status_text="Shipped",
        entry_order=2,
    )
    glossary_models.GlossaryTerm.objects.create(
        title="Gamma",
        title_sort="g",
        anchor="gamma",
        status=status,
        status_text="Shipped",
        entry_order=3,
    )

    payload = _post_sync(schema, "{ termsReversed(offset: 1) { title } }")
    assert "errors" not in payload, payload
    titles = [json_at(row, "title") for row in json_list(payload, "data", "termsReversed")]
    assert titles == ["Beta", "Alpha"]


@pytest.mark.django_db
def test_holder_empty_model_ordered_queryset_still_pages() -> None:
    """An empty source that still carries ``Meta.ordering`` serves a positive offset as []."""

    @strawberry.type
    class _EmptyQuery:
        rows: list[glossary_schema.GlossaryTermType] = DjangoListField(
            glossary_schema.GlossaryTermType,
            resolver=list_resolver(
                lambda _root, _info: glossary_models.GlossaryTerm.objects.none(),
            ),
        )

    payload = _post_sync(
        DjangoSchema(query=_EmptyQuery, config=strawberry_config()),
        "{ rows(offset: 1) { title } }",
    )
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "rows") == []


@pytest.mark.django_db
def test_holder_empty_unordered_queryset_still_requires_order() -> None:
    """An empty source with no model order is still ``order_required`` for a positive offset."""

    @strawberry.type
    class _EmptyQuery:
        rows: list[library_schema.MembershipCardType] = DjangoListField(
            library_schema.MembershipCardType,
            resolver=list_resolver(
                lambda _root, _info: library_models.MembershipCard.objects.none(),
            ),
        )

    payload = _post_sync(
        DjangoSchema(query=_EmptyQuery, config=strawberry_config()),
        "{ rows(offset: 1) { barcode } }",
    )
    assert json_at(payload, "errors", 0, "extensions", "reason") == "order_required"


@pytest.mark.django_db
def test_holder_target_without_orderset_or_model_ordering() -> None:
    @strawberry.type
    class _CardQuery:
        cards: list[library_schema.MembershipCardType] = DjangoListField(
            library_schema.MembershipCardType,
        )

    schema = DjangoSchema(query=_CardQuery, config=strawberry_config())

    # Introspection: offset and limit present, orderBy omitted
    p_intro = _post_sync(
        schema,
        "query { __schema { queryType { fields { args { name } } } } }",
    )
    args = {
        json_at(a, "name")
        for a in json_list(p_intro, "data", "__schema", "queryType", "fields", 0, "args")
    }
    assert "offset" in args
    assert "limit" in args
    assert "orderBy" not in args

    # Nonzero offset returns order_required
    p_err = _post_sync(schema, "{ cards(offset: 1) { barcode } }")
    assert json_at(p_err, "errors", 0, "extensions", "reason") == "order_required"
    assert "on cards" in json_str(p_err, "errors", 0, "message")
    assert "'orderBy'" not in json_str(p_err, "errors", 0, "message")


_PARITY_CAPTURE: dict[str, tuple[str, int, int | None]] = {}


def _query_marks(queryset: models.QuerySet[models.Model, object]) -> tuple[str, int, int | None]:
    return str(queryset.query), queryset.query.low_mark, queryset.query.high_mark


def _legacy_reference_resolver(
    source_factory: Callable[[], models.QuerySet[library_models.Branch]],
) -> Callable[[strawberry.Info[object, object]], models.QuerySet[models.Model]]:
    """The reference list pipeline, composed from shipped public primitives only.

    Visibility through ``apply_type_visibility_sync`` and ONE ``bounded_rows`` call
    with no client window - exactly a no-argument list resolution without the
    argument surface. A test oracle, never a second pagination
    implementation: it records the final queryset's SQL and marks before returning.
    """

    def resolver(info: strawberry.Info[object, object]) -> models.QuerySet[models.Model]:
        queryset = apply_type_visibility_sync(
            library_schema.BranchType,
            source_factory(),
            info,
            async_recourse=_TEST_ASYNC_RECOURSE,
        )
        bounded = bounded_rows(queryset, info, None)
        assert isinstance(bounded, models.QuerySet)
        _PARITY_CAPTURE["legacy_marks"] = _query_marks(bounded)
        return bounded

    return resolver


def _build_current_parity_schema(
    source_factory: Callable[[], models.QuerySet[library_models.Branch]],
) -> DjangoSchema:
    """The shipped ``DjangoListField``, published under the GraphQL name ``branches``."""

    @strawberry.type
    class _CurrentParityQuery:
        branches: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            resolver=list_resolver(lambda _root, _info: source_factory()),
        )

    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=_CurrentParityQuery,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )


def _build_legacy_parity_schema(
    source_factory: Callable[[], models.QuerySet[library_models.Branch]],
) -> DjangoSchema:
    """The reference resolver, published under the SAME GraphQL name.

    Two schemas rather than two fields in one: the response-byte claim is about
    a request envelope that cannot tell the two apart, and a differently named
    field would make the bytes differ for a reason that has nothing to do with
    the pipeline. Both parity schemas carry the optimizer extension the project
    schema carries, because column planning is what the SQL comparison would
    otherwise trip over - and the reference pipeline runs with it too.
    """

    @strawberry.type
    class _LegacyParityQuery:
        branches: models.QuerySet[models.Model] = strawberry.field(
            resolver=_legacy_reference_resolver(source_factory),
            graphql_type=list[library_schema.BranchType],
        )

    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=_LegacyParityQuery,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )


class _WindowCoordinates(TypedDict, total=False):
    """The keyword-only page coordinates ``_windowed_rows`` takes beside the row bound."""

    offset: int | None
    requested_limit: int | None
    trusted: bool


def _install_parity_probes(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Count ``BranchType.get_queryset`` calls and record the current field's final marks."""
    counters = {"visibility": 0}
    original_get_queryset = library_schema.BranchType.get_queryset

    def _tracking_get_queryset(
        _cls: type[library_schema.BranchType],
        queryset: models.QuerySet[library_models.Branch],
        info: strawberry.Info[object, object],
        **kwargs: object,
    ) -> models.QuerySet[library_models.Branch]:
        counters["visibility"] += 1
        return original_get_queryset(queryset, info, **kwargs)

    monkeypatch.setattr(
        library_schema.BranchType,
        "get_queryset",
        classmethod(_tracking_get_queryset),
    )
    original_windowed_rows = _windowed_rows

    def _recording_windowed_rows(
        result: object,
        info: object,
        declared: int | None = None,
        **kwargs: Unpack[_WindowCoordinates],
    ) -> object:
        bounded = original_windowed_rows(result, info, declared, **kwargs)
        assert isinstance(bounded, models.QuerySet)
        _PARITY_CAPTURE["current_marks"] = _query_marks(bounded)
        return bounded

    monkeypatch.setattr(list_field_module, "_windowed_rows", _recording_windowed_rows)
    return counters


def _parity_run(
    query: str,
    counters: dict[str, int],
    *,
    schema: DjangoSchema | None = None,
    client: Client | None = None,
    extra_settings: Mapping[str, object] | None = None,
) -> tuple[_MonkeyPatchedWSGIResponse, list[str], int]:
    """Execute one live request, returning ``(response, branch_sql, visibility_calls)``.

    The raw ``HttpResponse`` is returned, not just its parsed body: the oracle's
    strongest claim is that the response BYTES are unchanged, and parsed
    dictionaries compare equal across renderings that are not.
    """
    counters["visibility"] = 0
    with CaptureQueriesContext(connection) as ctx:
        if schema is None:
            response = post_graphql(query, client=client)
        else:
            response = _post_sync_response(
                schema,
                query,
                client=client,
                extra_settings=extra_settings,
            )
    assert response.status_code == 200
    branch_sql = [q["sql"] for q in ctx.captured_queries if "library_branch" in q["sql"].lower()]
    return response, branch_sql, counters["visibility"]


#: The reference envelope's own spelling, and the one the argument surface promises is the
#: same request. Each is compared against the SAME legacy reference, so each
#: owns a node rather than sharing one that stops at the first divergence.
_PARITY_OMITTED = "{ branches { id name } }"
_PARITY_ALL_NULL = "{ branches(offset: null, limit: null, orderBy: null) { id name } }"
_SHIPPED_OMITTED = "{ allLibraryBranchesViaListField { id name } }"
_SHIPPED_ALL_NULL = (
    "{ allLibraryBranchesViaListField(offset: null, limit: null, orderBy: null) { id name } }"
)


class _ParityOracle(TypedDict):
    """A legacy reference's claims: its raw response, branch SQL, hook count and final marks."""

    response: _MonkeyPatchedWSGIResponse
    sql: list[str]
    visibility: int
    marks: tuple[str, int, int | None]


class _RowsParityOracle(_ParityOracle):
    """A :class:`_ParityOracle` that also carries the reference's parsed rows."""

    rows: list[object]


def _legacy_branch_oracle(
    monkeypatch: pytest.MonkeyPatch,
    source_factory: Callable[[], models.QuerySet[library_models.Branch]],
) -> tuple[dict[str, int], DjangoSchema, _RowsParityOracle]:
    """Seed the rows, run the reference pipeline, and hand back its every claim.

    The oracle is a test-local legacy schema publishing the same ``branches``
    field name, composed from the shipped primitives the reference pipeline uses, so
    the same request envelope reaches both and the raw response BYTES can be
    compared. Built inside each node: a reference shared across nodes would make
    one row's failure another row's fixture error. Both schemas serve ``source_factory``.

    Returns ``(counters, current_schema, oracle)``, the oracle carrying the
    reference response, its ``library_branch`` SQL, its visibility-hook count,
    its final query marks, and its rows.
    """
    for name in ("Alpha", "Bravo", "Charlie"):
        library_models.Branch.objects.create(name=name, city="Boston")
    library_models.Branch.objects.create(name="Hidden", city="restricted")
    counters = _install_parity_probes(monkeypatch)
    legacy_schema = _build_legacy_parity_schema(source_factory)
    current_schema = _build_current_parity_schema(source_factory)

    response, sql, visibility = _parity_run(_PARITY_OMITTED, counters, schema=legacy_schema)
    payload = response_json(response)
    assert "errors" not in payload, payload
    rows = json_list(payload, "data", "branches")
    names = [json_str(row, "name") for row in rows]
    in_order = names if source_factory().ordered else sorted(names)
    assert in_order == ["Alpha", "Bravo", "Charlie"]
    assert len(sql) == 1
    assert visibility == 1
    marks = _PARITY_CAPTURE["legacy_marks"]
    assert marks[1] == 0
    assert marks[2] is not None
    oracle: _RowsParityOracle = {
        "response": response,
        "sql": sql,
        "visibility": visibility,
        "marks": marks,
        "rows": rows,
    }
    return counters, current_schema, oracle


@pytest.mark.django_db
@pytest.mark.parametrize(
    "query",
    [_PARITY_OMITTED, _PARITY_ALL_NULL],
    ids=["omitted", "all-null"],
)
def test_branches_a_null_spelling_reproduces_the_legacy_reference_bytes(
    query: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Omitted and all-null arguments reproduce the REFERENCE pipeline, not merely each other.

    The all-null form is compared against the legacy OMITTED response because
    that is precisely the claim: the two spellings are the same request. Behind
    the bytes, ``library_branch`` SQL, the final queryset's ``str(query)`` /
    ``low_mark`` / ``high_mark``, and the visibility-hook count must match too. The source
    orders its rows, since two reads of unordered rows need not answer the same bytes.
    """
    counters, current_schema, oracle = _legacy_branch_oracle(
        monkeypatch,
        lambda: library_models.Branch.objects.order_by("name"),
    )

    _PARITY_CAPTURE.pop("current_marks", None)
    response, sql, visibility = _parity_run(query, counters, schema=current_schema)

    assert response.content == oracle["response"].content
    assert sql == oracle["sql"]
    assert visibility == oracle["visibility"]
    assert _PARITY_CAPTURE["current_marks"] == oracle["marks"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "query",
    [_SHIPPED_OMITTED, _SHIPPED_ALL_NULL],
    ids=["omitted", "all-null"],
)
def test_branches_the_shipped_field_matches_the_legacy_reference(
    query: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The shipped field publishes its own name, so its ROWS carry the byte claim.

    A different field name makes the envelopes differ for a reason that has
    nothing to do with the pipeline; every claim behind the rows - SQL, final
    marks, visibility-hook count - is still held to the same oracle. Nothing orders the
    rows, and the row bound leaves none of the three out, so they are compared as a set.
    """
    counters, _current_schema, oracle = _legacy_branch_oracle(
        monkeypatch,
        library_models.Branch.objects.all,
    )

    _PARITY_CAPTURE.pop("current_marks", None)
    response, sql, visibility = _parity_run(query, counters)

    payload = response_json(response)
    assert "errors" not in payload, payload
    served = json_at(payload, "data", "allLibraryBranchesViaListField")
    assert order_free(served) == order_free(oracle["rows"])
    assert sql == oracle["sql"]
    assert visibility == oracle["visibility"]
    assert _PARITY_CAPTURE["current_marks"] == oracle["marks"]


#: The two spellings of a request without arguments. Both are held to the reference;
#: a non-null argument windows the same union and has its own node.
_COMBINED_LEGACY_QUERIES = [
    "{ branches { name } }",
    "{ branches(offset: null, limit: null) { name } }",
]


def _combined_branch_oracle(
    monkeypatch: pytest.MonkeyPatch,
    client: Client,
) -> tuple[dict[str, int], DjangoSchema, _ParityOracle]:
    """Run the reference pipeline over a union source and hand back its every claim.

    Both schemas publish the same ``branches`` field name over the same ordered source
    factory, so the oracle is the legacy response's RAW BYTES - the two rows,
    with its envelope ordering, locations, path and extensions intact - plus its
    ``library_branch`` SQL, final marks, and visibility-hook count. A semantic
    projection would pass while the envelope drifted. The staff client bypasses
    ``BranchType.get_queryset``'s ``exclude``, so the hook adds no predicate.
    """
    library_models.Branch.objects.create(name="A", city="Boston")
    library_models.Branch.objects.create(name="B", city="Boston")
    counters = _install_parity_probes(monkeypatch)

    def _combined_source() -> models.QuerySet[library_models.Branch]:
        branches = library_models.Branch.objects
        return branches.filter(name="A").union(branches.filter(name="B")).order_by("name")

    legacy_schema = _build_legacy_parity_schema(_combined_source)
    current_schema = _build_current_parity_schema(_combined_source)

    response, sql, visibility = _parity_run(
        _COMBINED_LEGACY_QUERIES[0],
        counters,
        schema=legacy_schema,
        client=client,
        extra_settings=ERROR_POLICY_PASS_THROUGH,
    )
    payload = response_json(response)
    assert visibility == 1
    marks = _PARITY_CAPTURE["legacy_marks"]
    assert "UNION" in marks[0].upper()
    assert "errors" not in payload, payload
    assert payload["data"] == {"branches": [{"name": "A"}, {"name": "B"}]}
    assert len(sql) == 1
    oracle: _ParityOracle = {
        "response": response,
        "sql": sql,
        "visibility": visibility,
        "marks": marks,
    }
    return counters, current_schema, oracle


@pytest.mark.django_db
@pytest.mark.parametrize(
    "query",
    _COMBINED_LEGACY_QUERIES,
    ids=["omitted", "all-null"],
)
def test_holder_branches_a_combined_legacy_spelling_matches_the_reference(
    query: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The combined-source legacy branch is held to the reference oracle, not to "no new error"."""
    create_users(1)
    client = _staff_client()
    counters, current_schema, oracle = _combined_branch_oracle(monkeypatch, client)

    _PARITY_CAPTURE.pop("current_marks", None)
    response, sql, visibility = _parity_run(
        query,
        counters,
        schema=current_schema,
        client=client,
        extra_settings=ERROR_POLICY_PASS_THROUGH,
    )

    assert response.content == oracle["response"].content
    assert sql == oracle["sql"]
    assert visibility == oracle["visibility"]
    assert _PARITY_CAPTURE["current_marks"] == oracle["marks"]


@pytest.mark.django_db
def test_holder_branches_an_argument_windows_the_combined_source_after_visibility(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Argument mode windows a union source as the rows it selects.

    The source seal serves the union as its primary-key set under every argument
    shape. Here a non-null ``limit`` windows what the visibility hook, run once
    over that set, returns.
    """
    create_users(1)
    client = _staff_client()
    counters, current_schema, _oracle = _combined_branch_oracle(monkeypatch, client)

    counters["visibility"] = 0
    payload = _post_sync(
        current_schema,
        "{ branches(limit: 1) { name } }",
        client=client,
        extra_settings=ERROR_POLICY_PASS_THROUGH,
    )

    assert "errors" not in payload, payload
    assert len(json_list(payload, "data", "branches")) == 1
    assert json_at(payload, "data", "branches", 0, "name") in {"A", "B"}
    assert counters["visibility"] == 1


# ---------------------------------------------------------------------------
# Offset alone, aliases, nullability, subclass
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_shipped_branches_offset_alone_bounds() -> None:
    create_users(1)
    client = _staff_client()
    for i in range(5):
        library_models.Branch.objects.create(name=f"Branch {i}", city="Boston")

    query = """
    query {
      allLibraryBranchesViaListField(
        orderBy: [{ name: ASC }]
        offset: 2
      ) {
        name
      }
    }
    """
    with CaptureQueriesContext(connection) as ctx:
        data = assert_graphql_success(query, client=client)
    assert len(json_list(data, "allLibraryBranchesViaListField")) == 3

    # Low mark 2, high mark 102 in SQL (slice [2:102] -> LIMIT 100 OFFSET 2)
    sql_candidates = [
        q["sql"]
        for q in ctx.captured_queries
        if "library_branch" in q["sql"].lower() and "limit" in q["sql"].lower()
    ]
    assert len(sql_candidates) > 0
    sql = sql_candidates[0].upper()
    assert "OFFSET 2" in sql
    assert "LIMIT 100" in sql


@pytest.mark.django_db
def test_shipped_branches_independent_aliases() -> None:
    create_users(1)
    client = _staff_client()
    library_models.Branch.objects.create(name="Alpha", city="Boston")
    library_models.Branch.objects.create(name="Bravo", city="Boston")
    library_models.Branch.objects.create(name="Charlie", city="Boston")

    query = """
    query {
      p1: allLibraryBranchesViaListField(
        orderBy: [{ name: ASC }]
        offset: 0
        limit: 1
      ) {
        name
      }
      p2: allLibraryBranchesViaListField(
        orderBy: [{ name: ASC }]
        offset: 1
        limit: 1
      ) {
        name
      }
    }
    """
    data = assert_graphql_success(query, client=client)
    assert json_at(data, "p1") == [{"name": "Alpha"}]
    assert json_at(data, "p2") == [{"name": "Bravo"}]


_NEGATIVE_OFFSET = "expected a non-negative integer, got -1."


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("query", "data", "errors"),
    [
        ("{ nullableNone(limit: 1) { name } }", {"nullableNone": None}, []),
        ("{ nonNullNone(limit: 1) { name } }", None, [("An unexpected error occurred.", None)]),
        (
            "{ nullableNone(offset: -1) { name } }",
            {"nullableNone": None},
            [(f"Invalid argument 'offset' on nullableNone: {_NEGATIVE_OFFSET}", "negative")],
        ),
        (
            "{ nonNullNone(offset: -1) { name } }",
            None,
            [(f"Invalid argument 'offset' on nonNullNone: {_NEGATIVE_OFFSET}", "negative")],
        ),
    ],
    ids=[
        "nullable-limit-only",
        "non-null-limit-only",
        "nullable-rejected",
        "non-null-rejected",
    ],
)
def test_holder_nullability_propagation_over_none_source(
    query: str,
    data: JSONObject | None,
    errors: list[tuple[str, str | None]],
) -> None:
    """A limit-only request hands ``None`` to completion; a rejected argument errors on both.

    The declared outer nullability decides the limit-only answer exactly as it does
    with no arguments: ``null`` on the nullable list, graphql-core's non-null completion
    error (masked by the error policy) on the non-null one. Argument validation
    outranks the ``None`` result on both.
    """

    @strawberry.type
    class _NullabilityQuery:
        nullable_none: list[library_schema.BranchType] | None = DjangoListField(
            library_schema.BranchType,
            resolver=list_resolver(lambda _root, _info: None),
        )
        non_null_none: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            resolver=list_resolver(lambda _root, _info: None),
        )

    schema = DjangoSchema(query=_NullabilityQuery, config=strawberry_config())

    payload = _post_sync(schema, query)
    assert payload["data"] == data, payload
    assert [
        (json_at(error, "message"), error_extension(error, "reason"))
        for error in json_list(payload.get("errors", []))
    ] == errors, payload


@pytest.mark.django_db
def test_holder_orderset_override_returning_queryset_subclass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create_users(1)
    client = _staff_client()
    library_models.Branch.objects.create(name="Alpha", city="Boston")
    library_models.Branch.objects.create(name="Bravo", city="Boston")

    class _CustomBranchQuerySet(models.QuerySet[library_models.Branch]):
        pass

    orig_apply_sync = BranchOrder.apply_sync

    def _subclass_apply_sync(
        _cls: type[BranchOrder],
        order_input: object,
        queryset: models.QuerySet[library_models.Branch],
        info: object,
    ) -> _CustomBranchQuerySet:
        ordered = orig_apply_sync(order_input, queryset, info)
        return _CustomBranchQuerySet(
            model=ordered.model,
            query=ordered.query.clone(),
            using=queryset_db(ordered),
        )

    monkeypatch.setattr(BranchOrder, "apply_sync", classmethod(_subclass_apply_sync))

    query = """
    query {
      allLibraryBranchesViaListField(
        orderBy: [{ name: ASC }]
        offset: 1
        limit: 1
      ) {
        name
      }
    }
    """
    data = assert_graphql_success(query, client=client)
    assert json_at(data, "allLibraryBranchesViaListField") == [{"name": "Bravo"}]


# ---------------------------------------------------------------------------
# Ordering never writes the consumer context
# ---------------------------------------------------------------------------

_CONTEXT_CAPTURE: dict[str, object] = {}


class _CapturingContextView(DjangoGraphQLView[MarkedContext, None]):
    """Pre-populates a consumer attribute on the context and hands the object to the test."""

    @override
    def get_context(self, request: HttpRequest, response: HttpResponse) -> MarkedContext:
        context = MarkedContext(
            request=request,
            response=response,
            consumer_marker=_CONTEXT_CAPTURE["marker"],
        )
        _CONTEXT_CAPTURE["context"] = context
        return context


class _FrozenContextView(DjangoGraphQLView[FrozenContext, None]):
    @override
    def get_context(self, request: HttpRequest, response: HttpResponse) -> FrozenContext:
        return FrozenContext(request, response)


def _context_attributes_after(schema: DjangoSchema, query: str, client: Client) -> set[str]:
    """Serve ``query`` on the capturing view and return the context's attribute names.

    Asserts the request succeeded and the consumer marker set before execution
    survived by identity.
    """
    marker = object()
    _CONTEXT_CAPTURE.clear()
    _CONTEXT_CAPTURE["marker"] = marker
    payload = _post_sync(schema, query, client=client, view_class=_CapturingContextView)
    assert "errors" not in payload, payload
    context = _CONTEXT_CAPTURE["context"]
    assert isinstance(context, MarkedContext), context
    assert context.consumer_marker is marker
    return set(vars(context))


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("control_query", "ordered_query"),
    [row[1:] for row in ORDERED_CONTEXT_REQUESTS],
    ids=[row[0] for row in ORDERED_CONTEXT_REQUESTS],
)
def test_holder_ordering_leaves_the_consumer_context_exactly_as_found(
    control_query: str,
    ordered_query: str,
) -> None:
    """An ordered surface adds nothing to ``info.context`` its control request does not.

    The context object holds the same attribute set after an ordered request as after
    the same field without ordering, and a consumer attribute set before execution
    survives by identity. The list and the connection order by different paths, so
    each owns a node rather than sharing one that stops at the first leak.
    """
    create_users(1)
    client = _staff_client()
    for name in ("Alpha", "Bravo"):
        library_models.Branch.objects.create(name=name, city="Boston")
    library_models.Genre.objects.create(name="Fiction")
    schema = build_context_schema()

    control = _context_attributes_after(schema, control_query, client)
    ordered = _context_attributes_after(schema, ordered_query, client)

    assert ordered == control, (ordered, control)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "ordered_query",
    [row[2] for row in ORDERED_CONTEXT_REQUESTS],
    ids=[row[0] for row in ORDERED_CONTEXT_REQUESTS],
)
def test_holder_ordering_succeeds_on_a_context_that_forbids_writes(ordered_query: str) -> None:
    """A context refusing every write still serves each ordered surface.

    Nothing in public ordering, the offset guard, or the post-order seal asks the
    consumer context to accept a value or to give one up.
    """
    create_users(1)
    client = _staff_client()
    for name in ("Alpha", "Bravo"):
        library_models.Branch.objects.create(name=name, city="Boston")
    library_models.Genre.objects.create(name="Fiction")
    schema = build_context_schema()

    payload = _post_sync(schema, ordered_query, client=client, view_class=_FrozenContextView)

    assert "errors" not in payload, payload


@pytest.mark.django_db
def test_holder_a_frozen_context_still_returns_the_windowed_rows() -> None:
    """The positive control: refusing the stash must not quietly empty the window."""
    create_users(1)
    client = _staff_client()
    for name in ("Alpha", "Bravo"):
        library_models.Branch.objects.create(name=name, city="Boston")
    schema = build_context_schema()

    payload = _post_sync(
        schema,
        "{ branches(orderBy: [{ name: ASC }], offset: 1, limit: 1) { name } }",
        client=client,
        view_class=_FrozenContextView,
    )

    assert json_at(payload, "data", "branches") == [{"name": "Bravo"}]


@pytest.mark.django_db
def test_holder_item_list_field_drops_rows_under_a_hidden_category() -> None:
    """``DjangoListField`` over ``ItemType`` applies the cascade inside ``get_queryset``."""
    chain = seed_cascade_split()

    @strawberry.type
    class _ItemQuery:
        items: list[products_schema.ItemType] = DjangoListField(products_schema.ItemType)

    payload = _post_sync(
        DjangoSchema(query=_ItemQuery, config=strawberry_config()),
        "{ items { name } }",
    )
    assert "errors" not in payload, payload
    names = [json_at(row, "name") for row in json_list(payload, "data", "items")]
    assert chain["item_under_public"].name in names
    assert chain["item_under_private"].name not in names


@pytest.mark.django_db
def test_holder_membership_card_list_elides_patron_id_to_one_query() -> None:
    """An id-only forward relation on a list field uses the source FK column alone."""
    patron = library_models.Patron.objects.create(name="Cardholder", email="c@example.com")
    library_models.MembershipCard.objects.create(patron=patron, barcode="CARD-1")

    @strawberry.type
    class _CardQuery:
        cards: list[library_schema.MembershipCardType] = DjangoListField(
            library_schema.MembershipCardType,
        )

    optimizer = DjangoOptimizerExtension()
    schema = DjangoSchema(
        query=_CardQuery,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )
    with CaptureQueriesContext(connection) as captured:
        payload = _post_sync(schema, "{ cards { barcode patron { id } } }")

    assert "errors" not in payload, payload
    assert json_at(payload, "data", "cards") == [
        {"barcode": "CARD-1", "patron": {"id": patron.pk}},
    ]
    card_sql = [
        entry["sql"]
        for entry in captured.captured_queries
        if 'FROM "library_membershipcard"' in entry["sql"]
    ]
    assert len(card_sql) == 1, card_sql
    assert "JOIN" not in card_sql[0].upper()
    select_sql, _ = card_sql[0].split(" FROM ", 1)
    assert "patron_id" in select_sql
    assert "library_patron" not in card_sql[0]
    patron_sql = [
        entry["sql"]
        for entry in captured.captured_queries
        if 'FROM "library_patron"' in entry["sql"]
    ]
    assert patron_sql == []


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("field_name", "served_names"),
    [("primaryPatrons", ["from-secondary", "kept"]), ("publicPatrons", ["from-primary", "kept"])],
    ids=["primary", "secondary"],
)
def test_holder_list_field_uses_the_named_targets_queryset(
    monkeypatch: pytest.MonkeyPatch,
    field_name: str,
    served_names: list[str],
) -> None:
    """The field target's ``get_queryset`` runs; the other type on the model does not."""
    library_models.Patron.objects.create(name="from-primary", email="a@example.com")
    library_models.Patron.objects.create(name="from-secondary", email="b@example.com")
    library_models.Patron.objects.create(name="kept", email="c@example.com")

    def _hide_primary(
        _cls: type[library_schema.PatronType],
        queryset: models.QuerySet[library_models.Patron],
        _info: strawberry.Info[object, object],
        **_kwargs: object,
    ) -> models.QuerySet[library_models.Patron]:
        return queryset.exclude(name="from-primary")

    def _hide_secondary(
        _cls: type[library_schema.PublicPatronType],
        queryset: models.QuerySet[library_models.Patron],
        _info: strawberry.Info[object, object],
        **_kwargs: object,
    ) -> models.QuerySet[library_models.Patron]:
        return queryset.exclude(name="from-secondary")

    monkeypatch.setattr(
        library_schema.PatronType,
        "get_queryset",
        classmethod(_hide_primary),
    )
    monkeypatch.setattr(
        library_schema.PublicPatronType,
        "get_queryset",
        classmethod(_hide_secondary),
    )

    @strawberry.type
    class _PatronQuery:
        primary_patrons: list[library_schema.PatronType] = DjangoListField(
            library_schema.PatronType,
        )
        public_patrons: list[library_schema.PublicPatronType] = DjangoListField(
            library_schema.PublicPatronType,
        )

    payload = _post_sync(
        DjangoSchema(query=_PatronQuery, config=strawberry_config()),
        f"{{ {field_name} {{ name }} }}",
    )
    assert "errors" not in payload, payload
    names = sorted(json_str(row, "name") for row in json_list(payload, "data", field_name))
    assert names == served_names, payload


@pytest.mark.django_db
def test_shipped_branches_sync_http_rejects_an_async_get_queryset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The sync view refuses an async ``get_queryset`` instead of skipping visibility."""
    library_models.Branch.objects.create(name="Alpha", city="Boston")

    async def _async_get_queryset(
        _cls: type[library_schema.BranchType],
        queryset: models.QuerySet[library_models.Branch],
        _info: strawberry.Info[object, object],
        **_kwargs: object,
    ) -> models.QuerySet[library_models.Branch]:
        return queryset

    monkeypatch.setattr(
        library_schema.BranchType,
        "get_queryset",
        classmethod(_async_get_queryset),
    )
    with override_settings(**ERROR_POLICY_PASS_THROUGH):
        payload = graphql_payload("{ allLibraryBranchesViaListField { name } }")

    assert payload["data"] is None
    assert json_str(payload, "errors", 0, "message") == (
        "BranchType.get_queryset returned a coroutine in a sync resolver context. "
        "A DjangoListField runs its synchronous pipeline under schema.execute_sync(), "
        "which cannot await an async get_queryset hook; run the operation with await "
        "schema.execute() (or the async view), or redefine get_queryset as a sync method."
    )


@pytest.mark.django_db
def test_shipped_branches_sync_http_rejects_an_awaitable_get_queryset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A custom awaitable from ``get_queryset`` cannot skip the sync visibility seal."""
    library_models.Branch.objects.create(name="Alpha", city="Boston")

    class _DeferredQueryset:
        def __await__(self) -> Generator[None, None, models.QuerySet[library_models.Branch]]:
            yield from ()
            return library_models.Branch.objects.all()

    def _deferred_hook(
        _cls: type[library_schema.BranchType],
        _queryset: models.QuerySet[library_models.Branch],
        _info: strawberry.Info[object, object],
        **_kwargs: object,
    ) -> _DeferredQueryset:
        return _DeferredQueryset()

    monkeypatch.setattr(
        library_schema.BranchType,
        "get_queryset",
        classmethod(_deferred_hook),
    )
    with override_settings(**ERROR_POLICY_PASS_THROUGH):
        payload = graphql_payload("{ allLibraryBranchesViaListField { name } }")

    assert payload["data"] is None
    assert "returned an awaitable in a sync resolver context" in json_str(
        payload,
        "errors",
        0,
        "message",
    )


@pytest.mark.django_db
def test_holder_sync_http_rejects_an_async_generator_resolver() -> None:
    """Sync HTTP refuses an async-generator resolver before GraphQL slices it."""

    async def _resolve(
        _root: object,
        _info: strawberry.Info[object, object],
    ) -> AsyncIterator[None]:
        # The yield over an empty iterable makes this resolver an async generator that yields nothing.
        for _ in ():
            yield None

    @strawberry.type
    class _GenQuery:
        branches: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            resolver=_resolve,
        )

    payload = _post_sync(
        DjangoSchema(query=_GenQuery, config=strawberry_config()),
        "{ branches { name } }",
        extra_settings=ERROR_POLICY_PASS_THROUGH,
    )
    assert payload["data"] is None
    assert "returned an AsyncIterable in a sync execution context" in json_str(
        payload,
        "errors",
        0,
        "message",
    )


@pytest.mark.django_db
def test_holder_manager_that_degrades_to_a_list_is_rejected() -> None:
    """A ``Manager.all()`` that returns a list is a typed refusal, not a raw list."""

    @strawberry.type
    class _DegradeQuery:
        branches: list[library_schema.BranchType] = DjangoListField(
            library_schema.BranchType,
            resolver=list_resolver(lambda _root, _info: degrading_branch_manager()),
        )

    payload = _post_sync(
        DjangoSchema(query=_DegradeQuery, config=strawberry_config()),
        "{ branches { name } }",
        extra_settings=ERROR_POLICY_PASS_THROUGH,
    )
    assert payload["data"] is None
    assert "must produce a QuerySet" in json_str(payload, "errors", 0, "message")


@pytest.mark.django_db
def test_cascaded_item_list_stays_silent_under_strictness_raise() -> None:
    """Shipped ``ItemType`` cascade under ``strictness="raise"`` plans ``category``.

    Fakeshop's composed schema arms the optimizer at default ``strictness="off"``.
    This holder keeps the same cascading types and a queryset-backed list field.
    The captured statement count is the claim: the cascade plans the FK into the
    root fetch, so each of the two tables is read exactly once no matter how many
    rows come back.
    """
    seed_data(1)

    @strawberry.type
    class Query:
        all_items: list[products_schema.ItemType] = DjangoListField(products_schema.ItemType)

    optimizer = DjangoOptimizerExtension(strictness="raise")
    schema = DjangoSchema(
        query=Query,
        extensions=[lambda: optimizer],
        config=strawberry_config(),
    )
    with CaptureQueriesContext(connection) as captured:
        payload = _post_sync(schema, "{ allItems { name category { name } } }")
    assert payload.get("errors") is None, payload
    rows = json_list(payload, "data", "allItems")
    assert rows
    assert all(json_at(row, "category", "name") for row in rows)
    # The item read carries a ``products_category`` visibility subquery, so the
    # category prefetch is told apart by the table it selects from, not by mention.
    item_sql = [
        e["sql"]
        for e in captured.captured_queries
        if e["sql"].startswith('SELECT "products_item"')
    ]
    category_sql = [
        e["sql"]
        for e in captured.captured_queries
        if e["sql"].startswith('SELECT "products_category"')
    ]
    assert len(item_sql) == 1, captured.captured_queries
    assert len(category_sql) == 1, captured.captured_queries


@pytest.mark.django_db
def test_consumer_prefetched_many_side_stays_silent_under_strictness_raise() -> None:
    """A consumer-prefetched M2M (both sides) and reverse FK are recognized as loaded.

    The holders return LISTS, so the optimizer plans no relation and
    ``strictness="raise"`` has to find each cache where Django keeps it. Django keys the
    reverse side of ``VenueSponsor.venues`` (declared without ``related_name``)
    under the query name ``venuesponsor``, not the ``venuesponsor_set`` accessor,
    so a look under the accessor reports the prefetched rows as an unplanned N+1.
    The reverse FK ``RepairTicket.venue``, also without ``related_name``, is keyed
    the other way, under its ``repairticket_set`` accessor, so a look under the
    query name ``repairticket`` reports its rows. Every target (``VenueType``,
    ``VenueSponsorType``, ``RepairTicketType``) declares ``get_queryset``, so each
    unplanned cache is re-read through the visibility boundary per row:
    ``library_venuesponsor`` is read by the consumer's prefetch, by the
    ``sponsors`` root and once per venue.
    """
    annex = library_models.Venue.objects.create(name="Annex")
    depot = library_models.Venue.objects.create(name="Depot")
    acme = library_models.VenueSponsor.objects.create(name="Acme")
    acme.venues.add(annex, depot)
    library_models.VenueSponsor.objects.create(name="Globex").venues.add(annex)
    library_models.RepairTicket.objects.create(code="T-1", venue=annex)

    @strawberry.type
    class Query:
        def _venues(self) -> list[library_models.Venue]:
            return list(
                library_models.Venue.objects.prefetch_related(
                    "venuesponsor_set",
                    "repairticket_set",
                ).order_by("name"),
            )

        venues: list[library_models.Venue] = strawberry.field(
            resolver=_venues,
            graphql_type=list[library_schema.VenueType],
        )

        def _sponsors(self) -> list[library_models.VenueSponsor]:
            return list(
                library_models.VenueSponsor.objects.prefetch_related("venues").order_by("name"),
            )

        sponsors: list[library_models.VenueSponsor] = strawberry.field(
            resolver=_sponsors,
            graphql_type=list[library_schema.VenueSponsorType],
        )

    optimizer = DjangoOptimizerExtension(strictness="raise")
    schema = DjangoSchema(
        query=Query,
        extensions=[lambda: optimizer],
        config=strawberry_config(),
    )
    with CaptureQueriesContext(connection) as captured:
        payload = _post_sync(
            schema,
            "{ venues { name venuesponsor { name } repairticket { code } }"
            " sponsors { name venues { name } } }",
        )

    assert payload.get("errors") is None, payload
    assert nested_order_free(payload["data"]) == {
        "venues": [
            {
                "name": "Annex",
                "venuesponsor": [{"name": "Acme"}, {"name": "Globex"}],
                "repairticket": [{"code": "T-1"}],
            },
            {"name": "Depot", "venuesponsor": [{"name": "Acme"}], "repairticket": []},
        ],
        "sponsors": [
            {"name": "Acme", "venues": [{"name": "Annex"}, {"name": "Depot"}]},
            {"name": "Globex", "venues": [{"name": "Annex"}]},
        ],
    }
    sponsor_sql = [
        entry["sql"]
        for entry in captured.captured_queries
        if entry["sql"].split(" FROM ", 1)[-1].startswith('"library_venuesponsor"')
    ]
    assert len(sponsor_sql) == 4, captured.captured_queries
