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
through ``strawberry.lazy`` reads the secondary it names. A relation targeting a proxy
model reads a secondary declared over its concrete model the same way.
"""

import sys
from collections.abc import Callable
from typing import Annotated, TypeVar

import pytest
import strawberry
from apps.library import models
from apps.products.services import create_users
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractUser
from django.db import connection
from django.db.models import Model, QuerySet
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
from django_strawberry_framework.registry import registry

pytestmark = pytest.mark.usefixtures("private_registry")

_MOUNT = SchemaMount(__name__, "graphql-secondary-relation-visibility/")
urlpatterns = _MOUNT.urlpatterns

_ModelT = TypeVar("_ModelT", bound=Model)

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


def _in_key_order(model: type[_ModelT]) -> Callable[[object, object], QuerySet[_ModelT]]:
    """A root list resolver returning every row of ``model`` by primary key."""

    def _resolve(_root: object, _info: object) -> QuerySet[_ModelT]:
        return model._default_manager.order_by("pk")

    return _resolve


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
        branches: list[BranchType] = DjangoListField(
            BranchType,
            resolver=_in_key_order(models.Branch),
        )
        books: list[BookType] = DjangoListField(BookType, resolver=_in_key_order(models.Book))
        primary_branches: list[PrimaryBranchType] = DjangoListField(
            PrimaryBranchType,
            resolver=_in_key_order(models.Branch),
        )
        primary_books: list[PrimaryBookType] = DjangoListField(
            PrimaryBookType,
            resolver=_in_key_order(models.Book),
        )
        shelves: list[ShelfType] = DjangoListField(ShelfType)

    finalize_django_types()
    extension = DjangoOptimizerExtension(strictness="raise")
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: extension] if optimizer else [],
    )


def _seed() -> None:
    """A public and a secret shelf, one per branch so no nested list needs an order."""
    central = models.Branch.objects.create(name="Central", city="Boston")
    annex = models.Branch.objects.create(name="Annex", city="Boston")
    public = models.Shelf.objects.create(code="A-1", topic="Fiction", branch=central)
    secret = models.Shelf.objects.create(code="S-1", topic="secret", branch=annex)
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
            {"name": "Annex", "shelves": []},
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

    public = {"code": "A-1", "branch": {"name": "Central"}}
    secret = {"code": "S-1", "branch": {"name": "Annex"}}
    assert payload == {
        "data": {
            "branches": [
                {"name": "Central", "shelves": [public]},
                {"name": "Annex", "shelves": [secret]},
            ],
            "books": [{"title": "Kindred", "shelf": public}, {"title": "Hidden", "shelf": secret}],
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
                {"name": "Central", "shelves": [{"code": "A-1"}]},
                {"name": "Annex", "shelves": [{"code": "S-1"}]},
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
        branches: list[BranchType] = DjangoListField(
            BranchType,
            resolver=_in_key_order(models.Branch),
        )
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
                ],
            },
            {
                "shelves": [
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

    monkeypatch.setattr(sys.modules[__name__], "LazyShelfType", LazyShelfType, raising=False)

    class BookType(DjangoType):
        shelf: Annotated["LazyShelfType", strawberry.lazy(__name__)] | None

        class Meta:
            model = models.Book
            fields = ("title", "shelf")

    @strawberry.type
    class Query:
        books: list[BookType] = DjangoListField(BookType, resolver=_in_key_order(models.Book))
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


def _proxy_fk_schema(*, optimizer: bool) -> DjangoSchema:
    """A proxy-targeted FK annotated to a concrete-model hiding secondary.

    ``BranchNote.branch`` targets ``ProxyBranch``, so the registered target is a
    type over the proxy. The annotation publishes the relation as the secondary
    over the concrete ``Branch`` model instead: the two models share a table,
    so the relation serves the secondary's rows.
    """

    class BranchHidingType(DjangoType):
        class Meta:
            model = models.Branch
            fields = ("id", "name", "city")

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[models.Branch],
            info: Info,
            **kwargs: object,
        ) -> QuerySet[models.Branch]:
            return queryset if _user_is_staff(info) else queryset.exclude(city="restricted")

    class ProxyBranchType(DjangoType):
        class Meta:
            model = models.ProxyBranch
            fields = ("id", "name", "city")

    class BranchNoteType(DjangoType):
        branch: BranchHidingType | None

        class Meta:
            model = models.BranchNote
            fields = ("id", "body", "branch")

    @strawberry.type
    class Query:
        notes: list[BranchNoteType] = DjangoListField(
            BranchNoteType,
            resolver=_in_key_order(models.BranchNote),
        )

    finalize_django_types()
    assert registry.get(models.ProxyBranch) is ProxyBranchType
    extension = DjangoOptimizerExtension(strictness="raise")
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: extension] if optimizer else [],
    )


def _seed_proxy_fk_notes() -> None:
    """One note per branch, each through the proxy the FK targets."""
    central = models.Branch.objects.create(name="Central", city="Boston")
    restricted = models.Branch.objects.create(name="Restricted", city="restricted")
    models.BranchNote.objects.create(
        body="n1",
        branch=models.ProxyBranch.objects.get(pk=central.pk),
    )
    models.BranchNote.objects.create(
        body="n2",
        branch=models.ProxyBranch.objects.get(pk=restricted.pk),
    )


_PROXY_FK_QUERY = "{ notes { body branch { name } } }"


@_OPTIMIZER
@pytest.mark.django_db
def test_anonymous_proxy_fk_applies_the_concrete_secondary_rule(*, optimizer: bool) -> None:
    """A proxy FK annotated to the concrete secondary hides the restricted branch."""
    _seed_proxy_fk_notes()

    payload = _post(_proxy_fk_schema(optimizer=optimizer), _PROXY_FK_QUERY)

    assert payload == {
        "data": {
            "notes": [
                {"body": "n1", "branch": {"name": "Central"}},
                {"body": "n2", "branch": None},
            ],
        },
    }


@_OPTIMIZER
@pytest.mark.django_db
def test_staff_proxy_fk_reads_every_branch_through_the_concrete_secondary(
    *,
    optimizer: bool,
) -> None:
    """Staff, whom the concrete secondary admits, reads every branch over the proxy FK."""
    client = _staff_client()
    _seed_proxy_fk_notes()

    payload = _post(_proxy_fk_schema(optimizer=optimizer), _PROXY_FK_QUERY, client=client)

    assert payload == {
        "data": {
            "notes": [
                {"body": "n1", "branch": {"name": "Central"}},
                {"body": "n2", "branch": {"name": "Restricted"}},
            ],
        },
    }
