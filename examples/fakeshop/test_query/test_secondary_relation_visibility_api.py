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

A cascade asks the type each relation is published as: a row stays exactly when the
relation it publishes is served, whichever of the primary and the secondary hides more,
one hop down and two, over a required key and a nullable one, sync and async. A relation
the type leaves out, or serves through a resolver of its own with no class annotation,
asks the primary.
"""

import asyncio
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
from django.db.models import Model, Prefetch, QuerySet
from django.test import Client
from django.test.utils import CaptureQueriesContext, isolate_apps
from graphql_client import (
    JSONObject,
    RecordCompiledSql,
    SchemaMount,
    captured_sql,
    json_list,
    json_str,
    post_graphql,
    response_json,
    statement_table,
)
from strategy_schemas import make_django_type
from strawberry import relay
from strawberry.types import Info
from typing_extensions import Self, override

from django_strawberry_framework import (
    DjangoListField,
    DjangoSchema,
    DjangoType,
    OptimizerHint,
    aapply_cascade_permissions,
    apply_cascade_permissions,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.optimizer import DjangoOptimizerExtension
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import AsyncTestClient

pytestmark = pytest.mark.usefixtures("private_registry")

_MOUNT = SchemaMount(
    __name__,
    "graphql-secondary-relation-visibility/",
    async_route="graphql-secondary-relation-visibility-async/",
)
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


def _hiding(city: str, *, held: bool = False) -> Callable[..., QuerySet[models.Branch]]:
    """A branch hook hiding ``city``, by its own column or, ``held``, by a query of its own."""

    def _hook(
        _cls: type[DjangoType],
        queryset: QuerySet[models.Branch],
        _info: Info,
    ) -> QuerySet[models.Branch]:
        if held:
            return queryset.filter(pk__in=models.Branch.objects.exclude(city=city).values("pk"))
        return queryset.exclude(city=city)

    return _hook


def _cascade(cls: type[DjangoType], queryset: QuerySet[_ModelT], info: Info) -> QuerySet[_ModelT]:
    return apply_cascade_permissions(cls, queryset, info)


async def _async_cascade(
    cls: type[DjangoType],
    queryset: QuerySet[_ModelT],
    info: Info,
) -> QuerySet[_ModelT]:
    return await aapply_cascade_permissions(cls, queryset, info)


def _hooked_type(
    name: str,
    model: type[Model],
    fields: tuple[str, ...],
    hook: Callable[..., object],
    **annotations: object,
) -> type[DjangoType]:
    """A type running ``hook``: the primary, or a secondary publishing ``annotations``."""
    return make_django_type(
        name,
        model,
        fields,
        node=False,
        meta_extra={"primary": not name.startswith("Public")},
        namespace_extra={"__annotations__": annotations, "get_queryset": classmethod(hook)},
    )


def _branch_types(*, held: bool = False) -> type[DjangoType]:
    """The primary hides ``archived`` branches; the secondary, returned, ``restricted`` ones."""
    _ = _hooked_type("BranchType", models.Branch, ("name",), _hiding("archived", held=held))
    return _hooked_type(
        "PublicBranchType",
        models.Branch,
        ("name",),
        _hiding("restricted", held=held),
    )


def _listing_schema(
    *,
    optimizer: bool,
    strict: bool = True,
    **roots: type[DjangoType],
) -> DjangoSchema:
    """A schema listing each of ``roots`` under its name, refusing a lazy read when ``strict``."""
    namespace: dict[str, object] = {name: DjangoListField(root) for name, root in roots.items()}
    namespace["__annotations__"] = {name: list[root] for name, root in roots.items()}
    query = strawberry.type(type("Query", (), namespace))
    finalize_django_types()
    extension = DjangoOptimizerExtension(strictness="raise" if strict else "off")
    return DjangoSchema(
        query=query,
        config=strawberry_config(),
        extensions=[lambda: extension] if optimizer else [],
    )


def _cascade_schema(*, optimizer: bool, mode: str, held: bool = False) -> DjangoSchema:
    """Books over shelves over branches, and loans over a nullable lender, both ways published."""
    hook = _async_cascade if mode == "async" else _cascade
    branch = _branch_types(held=held)
    of_shelf, of_book, of_loan = ("code", "branch"), ("title", "shelf"), ("title", "lender")
    _ = _hooked_type("ShelfType", models.Shelf, of_shelf, _cascade)
    shelf = _hooked_type("PublicShelfType", models.Shelf, of_shelf, _cascade, branch=branch)
    loan = models.InterlibraryLoan
    return _listing_schema(
        optimizer=optimizer,
        books=_hooked_type("BookType", models.Book, of_book, hook),
        public_books=_hooked_type("PublicBookType", models.Book, of_book, hook, shelf=shelf),
        loans=_hooked_type("LoanType", loan, of_loan, hook),
        public_loans=_hooked_type("PublicLoanType", loan, of_loan, hook, lender=branch | None),
    )


def _seed_cascade(copies: int) -> None:
    """``copies`` books and loans on a branch in each city, and a loan with no lender."""
    models.InterlibraryLoan.objects.create(title="none")
    for city in ("open", "archived", "restricted"):
        for copy in range(copies):
            key = f"{city}-{copy}"
            branch = models.Branch.objects.create(name=key, city=city, isil=key)
            shelf = models.Shelf.objects.create(code=city, branch=branch)
            models.Book.objects.create(title=city, shelf=shelf)
            models.InterlibraryLoan.objects.create(title=city, lender=branch)


async def _post_async(query: str) -> JSONObject:
    result = await AsyncTestClient(
        path="/graphql-secondary-relation-visibility-async/",
    ).query(query, assert_no_errors=False)
    assert result.response.status_code == 200
    return response_json(result.response)


def _read(schema: DjangoSchema, query: str, mode: str) -> JSONObject:
    """Post ``query`` to the sync or async mount and return the whole payload."""
    if mode == "sync":
        return _post(schema, query)
    with _MOUNT.serving(schema):
        return asyncio.run(_post_async(query))


_MODES = pytest.mark.parametrize("mode", ["sync", "async"])


@_MODES
@_OPTIMIZER
@pytest.mark.parametrize("copies", [1, 3])
@pytest.mark.parametrize(
    ("root", "selection", "kept"),
    [
        ("books", "shelf { code branch { name } }", ["open", "restricted"]),
        ("publicBooks", "shelf { code branch { name } }", ["archived", "open"]),
        ("loans", "lender { name }", ["none", "open", "restricted"]),
        ("publicLoans", "lender { name }", ["archived", "none", "open"]),
    ],
)
@pytest.mark.django_db(transaction=True)
def test_a_cascade_keeps_the_rows_whose_published_relation_is_served(
    *,
    root: str,
    selection: str,
    kept: list[str],
    copies: int,
    optimizer: bool,
    mode: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The listed rows are the same with the relation selected and without, and none errors.

    Each root lists the rows whose key names a row the published type shows, a loan with no
    lender included, in one statement however many rows there are. The shelf a book is
    published over decides which branch type answers the second hop.
    """
    _seed_cascade(copies)
    schema = _cascade_schema(optimizer=optimizer, mode=mode)
    recorded = record_compiled_sql()

    plain = _read(schema, f"{{ rows: {root} {{ title }} }}", mode)
    assert len(recorded) == 1, recorded
    nested = _read(schema, f"{{ rows: {root} {{ title {selection} }} }}", mode)

    assert "errors" not in nested, nested
    titles = [json_str(row, "title") for row in json_list(nested, "data", "rows")]
    assert sorted(titles) == sorted(
        title for title in kept for _copy in range(1 if title == "none" else copies)
    )
    assert [json_str(row, "title") for row in json_list(plain, "data", "rows")] == titles


@pytest.mark.parametrize("copies", [1, 3])
@pytest.mark.parametrize(
    ("root", "relation", "tables"),
    [
        (
            "books",
            "shelf { branch { name } }",
            ["library_book", "library_shelf", "library_branch"],
        ),
        (
            "publicBooks",
            "shelf { branch { name } }",
            ["library_book", "library_shelf", "library_branch"],
        ),
        ("loans", "lender { name }", ["library_interlibraryloan", "library_branch"]),
        ("publicLoans", "lender { name }", ["library_interlibraryloan", "library_branch"]),
    ],
)
@pytest.mark.django_db
def test_a_planned_cascade_reads_each_level_once_at_any_size(
    *,
    root: str,
    relation: str,
    tables: list[str],
    copies: int,
) -> None:
    """The cascade is part of the root's statement, and each published level is one more."""
    _seed_cascade(copies)
    schema = _cascade_schema(optimizer=True, mode="sync")

    with CaptureQueriesContext(connection) as captured:
        payload = _post(schema, f"{{ {root} {{ {relation} }} }}")

    assert "errors" not in payload, payload
    assert [statement_table(statement) for statement in captured_sql(captured)] == tables


@_MODES
@pytest.mark.parametrize("held", [False, True], ids=["exists", "in"])
@pytest.mark.django_db(transaction=True)
def test_both_forms_of_a_nullable_edge_ask_the_published_type(
    *,
    held: bool,
    mode: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A nullable edge into the secondary is an ``EXISTS``, or an ``IN`` where its hook holds a query."""
    _seed_cascade(1)
    schema = _cascade_schema(optimizer=True, mode=mode, held=held)
    recorded = record_compiled_sql()

    payload = _read(schema, "{ publicLoans { title } }", mode)

    rows = json_list(payload, "data", "publicLoans")
    assert sorted(json_str(row, "title") for row in rows) == ["archived", "none", "open"]
    (sql,) = recorded
    assert ("EXISTS(SELECT" in sql) is not held, sql


def _own_shelf(root: object, _info: Info) -> object:
    """A consumer's own shelf resolver, reading the key whatever any hook says."""
    assert isinstance(root, models.Shelf)
    return root.branch


def _published_as(kind: str, public_branch: type[DjangoType]) -> type[DjangoType]:
    """A cascading shelf type publishing ``branch`` the way ``kind`` names."""
    annotated: dict[str, object] = {"__annotations__": {"branch": public_branch}}
    returning = strawberry.field(resolver=_own_shelf, graphql_type=public_branch)
    prefetch = OptimizerHint.prefetch(Prefetch("branch", models.Branch.objects.order_by("name")))
    namespace, hints = {
        "annotation": (annotated, {}),
        "annotated resolver": ({**annotated, "branch": strawberry.field(resolver=_own_shelf)}, {}),
        "skip hint": (annotated, {"branch": OptimizerHint.SKIP}),
        "prefetch hint": (annotated, {"branch": prefetch}),
        "resolver": ({"branch": returning}, {}),
        "left out": ({}, {}),
    }[kind]
    return make_django_type(
        "ShelfHolderType",
        models.Shelf,
        ("code",) if kind == "left out" else ("code", "branch"),
        node=False,
        meta_extra={"optimizer_hints": hints},
        namespace_extra={**namespace, "get_queryset": classmethod(_cascade)},
    )


@_OPTIMIZER
@pytest.mark.parametrize(
    ("kind", "kept"),
    [
        ("annotation", ["archived", "open"]),
        ("annotated resolver", ["archived", "open"]),
        ("skip hint", ["archived", "open"]),
        ("prefetch hint", ["archived", "open"]),
        ("resolver", ["open", "restricted"]),
        ("left out", ["open", "restricted"]),
    ],
)
@pytest.mark.django_db
def test_the_class_annotation_decides_which_type_a_cascade_asks(
    *,
    kind: str,
    kept: list[str],
    optimizer: bool,
) -> None:
    """An annotated relation asks the secondary, however it is fetched or resolved.

    One a bare resolver serves, or the type leaves out, asks the primary.
    """
    _seed_cascade(1)
    schema = _listing_schema(
        optimizer=optimizer,
        strict=kind != "skip hint",
        shelves=_published_as(kind, _branch_types()),
    )

    selected = "code" if kind == "left out" else "code branch { name }"
    payload = _post(schema, f"{{ shelves {{ {selected} }} }}")

    assert "errors" not in payload, payload
    rows = json_list(payload, "data", "shelves")
    assert sorted(json_str(row, "code") for row in rows) == kept


class _BranchRows(QuerySet[models.Branch]):
    """A project queryset class only the proxy declared over it is read through."""

    def unrestricted(self) -> Self:
        return self.exclude(city="restricted")


def _unrestricted(_cls: type[DjangoType], queryset: _BranchRows, _info: Info) -> _BranchRows:
    return queryset.unrestricted()


@isolate_apps("apps.library")
@pytest.mark.django_db
def test_a_cascade_hands_a_proxy_secondary_its_own_models_rows() -> None:
    """A key to ``Branch`` published over a proxy reads that proxy's queryset class."""
    _seed_cascade(1)
    _ = _branch_types()
    meta = type("Meta", (), {"proxy": True, "app_label": "library"})
    proxy = type(
        "RowsBranch",
        (models.Branch,),
        {"Meta": meta, "__module__": __name__, "objects": _BranchRows.as_manager()},
    )
    published = make_django_type(
        "RowsBranchType",
        proxy,
        ("name",),
        node=False,
        namespace_extra={"get_queryset": classmethod(_unrestricted)},
    )
    schema = _listing_schema(optimizer=False, shelves=_published_as("annotation", published))

    payload = _post(schema, "{ shelves { code branch { name } } }")

    assert "errors" not in payload, payload
    rows = json_list(payload, "data", "shelves")
    assert sorted(json_str(row, "code") for row in rows) == ["archived", "open"]
