"""A relation annotated to a secondary type resolves its rows through that secondary's row rule.

``Meta.primary`` names the type auto-synthesized relations bind to, and an annotation
override may publish a relation as a secondary type instead. The rows such a relation
serves are the rows of the type it publishes: a forward key to a row the secondary's
``get_queryset`` hides resolves as missing, and a reverse many side drops it, with the
optimizer planning the relation and without it. A relation left to the primary keeps the
primary's rule, and staff, whom the secondary admits, reads every row. The optimizer
plans the level below such a relation against the secondary's own fields, so a relation
only the secondary publishes is fetched in the plan's statements, never lazily per row,
and a connection only the secondary synthesizes is window-planned. A relation annotated
through ``strawberry.lazy`` reads the secondary it names.
"""

import sys
from typing import Annotated

import pytest
import strawberry
from apps.library import models
from apps.products.services import create_users
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractUser
from django.db import connection
from django.db.models import QuerySet
from django.test import Client
from django.test.utils import CaptureQueriesContext
from graphql_client import (
    JSONObject,
    SchemaMount,
    captured_sql,
    post_graphql,
    response_json,
    statement_table,
)
from strawberry import relay
from strawberry.types import Info
from typing_extensions import override

from django_strawberry_framework import (
    DjangoListField,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.optimizer import DjangoOptimizerExtension

pytestmark = pytest.mark.usefixtures("private_registry")

_MOUNT = SchemaMount(__name__, "graphql-secondary-relation-visibility/")
urlpatterns = _MOUNT.urlpatterns

_SECONDARY_QUERY = """{
  branches { name shelves { code branch { name } } }
  books { title shelf { code branch { name } } }
}"""


def _user_is_staff(info: object) -> bool:
    """Unwrap ``info.context`` -> request -> user and report ``is_staff``."""
    context = getattr(info, "context", None)
    request = getattr(context, "request", None) or context
    user = getattr(request, "user", None)
    return isinstance(user, AbstractUser) and user.is_staff


def _schema(*, optimizer: bool) -> DjangoSchema:
    class ShelfType(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("code",)
            primary = True

    class HidingShelfType(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("code", "branch")

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[models.Shelf],
            info: Info,
            **kwargs: object,
        ) -> QuerySet[models.Shelf]:
            return queryset if _user_is_staff(info) else queryset.exclude(topic="secret")

    class BranchType(DjangoType):
        shelves: list[HidingShelfType]

        class Meta:
            model = models.Branch
            fields = ("name", "shelves")

    class PrimaryBranchType(DjangoType):
        class Meta:
            model = models.Branch
            fields = ("name", "shelves")
            primary = True

    class BookType(DjangoType):
        shelf: HidingShelfType | None

        class Meta:
            model = models.Book
            fields = ("title", "shelf")

    class PrimaryBookType(DjangoType):
        class Meta:
            model = models.Book
            fields = ("title", "shelf")
            primary = True

    @strawberry.type
    class Query:
        branches: list[BranchType] = DjangoListField(BranchType)
        books: list[BookType] = DjangoListField(BookType)
        primary_branches: list[PrimaryBranchType] = DjangoListField(PrimaryBranchType)
        primary_books: list[PrimaryBookType] = DjangoListField(PrimaryBookType)
        shelves: list[ShelfType] = DjangoListField(ShelfType)

    finalize_django_types()
    extension = DjangoOptimizerExtension(strictness="raise")
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: extension] if optimizer else [],
    )


def _seed() -> None:
    branch = models.Branch.objects.create(name="Central", city="Boston")
    public = models.Shelf.objects.create(code="A-1", topic="Fiction", branch=branch)
    secret = models.Shelf.objects.create(code="S-1", topic="secret", branch=branch)
    models.Book.objects.create(title="Kindred", shelf=public)
    models.Book.objects.create(title="Hidden", shelf=secret)


def _post(schema: DjangoSchema, query: str, *, client: Client | None = None) -> JSONObject:
    with _MOUNT.serving(schema):
        response = post_graphql(
            query,
            client=client,
            url="/graphql-secondary-relation-visibility/",
        )
    assert response.status_code == 200
    return response_json(response)


def _staff_client() -> Client:
    create_users(1)
    client = Client()
    client.force_login(get_user_model().objects.get(username="staff_1"))
    return client


_OPTIMIZER = pytest.mark.parametrize("optimizer", [False, True], ids=["resolver", "optimizer"])


_ANONYMOUS_SECONDARY_DATA: JSONObject = {
    "data": {
        "branches": [
            {"name": "Central", "shelves": [{"code": "A-1", "branch": {"name": "Central"}}]},
        ],
        "books": [
            {"title": "Kindred", "shelf": {"code": "A-1", "branch": {"name": "Central"}}},
            {"title": "Hidden", "shelf": None},
        ],
    },
}


@_OPTIMIZER
@pytest.mark.django_db
def test_anonymous_secondary_relations_apply_the_secondary_rule(*, optimizer: bool) -> None:
    """The secondary hides the secret shelf from both relation directions for an anonymous viewer."""
    _seed()

    payload = _post(_schema(optimizer=optimizer), _SECONDARY_QUERY)

    assert payload == _ANONYMOUS_SECONDARY_DATA


@pytest.mark.django_db
def test_planned_secondary_relations_read_each_root_and_one_shelf_prefetch_apiece() -> None:
    """Planned, the anonymous read is each root and one shelf ``Prefetch`` per relation.

    Each ``Prefetch`` carries the secondary's rule and the branch join only the secondary
    publishes, so no shelf or branch is loaded per row.
    """
    _seed()
    schema = _schema(optimizer=True)

    with CaptureQueriesContext(connection) as captured:
        payload = _post(schema, _SECONDARY_QUERY)

    assert payload == _ANONYMOUS_SECONDARY_DATA
    sql = captured_sql(captured)
    assert [statement_table(statement) for statement in sql] == [
        "library_branch",
        "library_shelf",
        "library_book",
        "library_shelf",
    ], sql


@_OPTIMIZER
@pytest.mark.django_db
def test_staff_secondary_relations_keep_every_row(*, optimizer: bool) -> None:
    """Staff, whom the secondary admits, reads the secret shelf through both relations."""
    client = _staff_client()
    _seed()

    payload = _post(_schema(optimizer=optimizer), _SECONDARY_QUERY, client=client)

    central = {"name": "Central"}
    assert payload == {
        "data": {
            "branches": [
                {
                    "name": "Central",
                    "shelves": [
                        {"code": "A-1", "branch": central},
                        {"code": "S-1", "branch": central},
                    ],
                },
            ],
            "books": [
                {"title": "Kindred", "shelf": {"code": "A-1", "branch": central}},
                {"title": "Hidden", "shelf": {"code": "S-1", "branch": central}},
            ],
        },
    }


@_OPTIMIZER
@pytest.mark.django_db
def test_primary_bound_relations_keep_the_primary_rule(*, optimizer: bool) -> None:
    """Relations bound to the primary type serve the rows its identity rule admits."""
    _seed()

    payload = _post(
        _schema(optimizer=optimizer),
        "{ primaryBranches { name shelves { code } } primaryBooks { title shelf { code } } }",
    )

    assert payload == {
        "data": {
            "primaryBranches": [
                {"name": "Central", "shelves": [{"code": "A-1"}, {"code": "S-1"}]},
            ],
            "primaryBooks": [
                {"title": "Kindred", "shelf": {"code": "A-1"}},
                {"title": "Hidden", "shelf": {"code": "S-1"}},
            ],
        },
    }


def _connection_schema(*, optimizer: bool) -> DjangoSchema:
    class BookNode(DjangoType):
        class Meta:
            model = models.Book
            fields = ("title",)
            interfaces = (relay.Node,)

    class ShelfNode(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("code",)
            interfaces = (relay.Node,)
            primary = True

    class BookShelfNode(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("code", "books")
            interfaces = (relay.Node,)
            relation_shapes = {"books": "connection"}

    class BranchType(DjangoType):
        shelves: list[BookShelfNode]

        class Meta:
            model = models.Branch
            fields = ("name", "shelves")

    @strawberry.type
    class Query:
        branches: list[BranchType] = DjangoListField(BranchType)
        shelves: list[ShelfNode] = DjangoListField(ShelfNode)
        books: list[BookNode] = DjangoListField(BookNode)

    finalize_django_types()
    extension = DjangoOptimizerExtension(strictness="raise")
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: extension] if optimizer else [],
    )


_SECONDARY_CONNECTION_QUERY = (
    "{ branches { shelves { code booksConnection(first: 5) { edges { node { title } } } } } }"
)
_SECONDARY_CONNECTION_DATA: JSONObject = {
    "data": {
        "branches": [
            {
                "shelves": [
                    {
                        "code": "A-1",
                        "booksConnection": {"edges": [{"node": {"title": "Kindred"}}]},
                    },
                    {"code": "S-1", "booksConnection": {"edges": [{"node": {"title": "Hidden"}}]}},
                ],
            },
        ],
    },
}


@_OPTIMIZER
@pytest.mark.django_db
def test_secondary_connection_below_an_override_pages_its_rows(*, optimizer: bool) -> None:
    """A connection only the published secondary synthesizes pages its rows below the override."""
    _seed()

    payload = _post(_connection_schema(optimizer=optimizer), _SECONDARY_CONNECTION_QUERY)

    assert payload == _SECONDARY_CONNECTION_DATA


@pytest.mark.django_db
def test_secondary_connection_below_an_override_is_window_planned() -> None:
    """Planned, the secondary's connection is one window statement.

    It runs beside the branch root and the shelf ``Prefetch``, never one page per shelf.
    """
    _seed()
    schema = _connection_schema(optimizer=True)

    with CaptureQueriesContext(connection) as captured:
        payload = _post(schema, _SECONDARY_CONNECTION_QUERY)

    assert payload == _SECONDARY_CONNECTION_DATA
    sql = captured_sql(captured)
    assert [statement_table(statement) for statement in sql] == [
        "library_branch",
        "library_shelf",
        "library_book",
    ], sql
    assert "ROW_NUMBER" in sql[2], sql


@_OPTIMIZER
@pytest.mark.django_db
def test_a_lazily_annotated_relation_applies_the_secondary_rule(
    monkeypatch: pytest.MonkeyPatch,
    *,
    optimizer: bool,
) -> None:
    """A ``strawberry.lazy`` annotation publishes the secondary it names, whose rule hides a row."""

    class ShelfType(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("code",)
            primary = True

    class LazyShelfType(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("code",)

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[models.Shelf],
            info: Info,
            **kwargs: object,
        ) -> QuerySet[models.Shelf]:
            return queryset.exclude(topic="secret")

    def books_by_key(_root: object, _info: object) -> QuerySet[models.Book]:
        return models.Book.objects.order_by("pk")

    monkeypatch.setattr(sys.modules[__name__], "LazyShelfType", LazyShelfType, raising=False)

    class BookType(DjangoType):
        shelf: Annotated["LazyShelfType", strawberry.lazy(__name__)] | None

        class Meta:
            model = models.Book
            fields = ("title", "shelf")

    @strawberry.type
    class Query:
        books: list[BookType] = DjangoListField(BookType, resolver=books_by_key)
        shelves: list[ShelfType] = DjangoListField(ShelfType)

    finalize_django_types()
    extension = DjangoOptimizerExtension(strictness="raise")
    schema = DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: extension] if optimizer else [],
    )
    _seed()

    assert _post(schema, "{ books { title shelf { code } } }") == {
        "data": {
            "books": [
                {"title": "Kindred", "shelf": {"code": "A-1"}},
                {"title": "Hidden", "shelf": None},
            ],
        },
    }
