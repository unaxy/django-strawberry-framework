"""Consumer filters preserve queryset returns, distinctness and projected branch gates over HTTP.

Ordinary JSON reaches unbound public filtersets. A class-owned filter returning
an actual list is refused on each execution path. A customized projected child
walks its own related branch permission before returning any parent rows. A forward
relation choice keeps its authored DISTINCT on the parent query beside its visibility EXISTS.
An explicit related queryset must carry the target filterset's exact model whenever its branch
is active, including the distinction between a proxy and its concrete model; a callable one is
called with the HTTP request, on a nested branch and on a flat leaf walking it, and under
``apply_async`` off the event loop, so its own ORM reads run.
"""

from collections.abc import Awaitable, Callable

import pytest
import strawberry
from apps.library import models
from asgiref.sync import sync_to_async
from django.db import connection
from django.db.models import Model, QuerySet
from django.http import HttpRequest
from django.test import AsyncClient, Client
from django.test.utils import CaptureQueriesContext
from django_filters import CharFilter, Filter, ModelChoiceFilter
from graphql import GraphQLError
from graphql_client import (
    JSONObject,
    SchemaMount,
    graphql_payload,
    json_at,
    json_list,
    response_json,
)
from strawberry.scalars import JSON

from django_strawberry_framework import (
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.filters import FilterSet, RelatedFilter
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.utils._narrowing import require
from django_strawberry_framework.utils.relations import is_model_class
from tests._idioms import saved_pk

pytestmark = pytest.mark.usefixtures("private_registry")
_ConsumerShelfProxy = type(
    "ConsumerShelfProxy",
    (models.Shelf,),
    {"__module__": __name__, "Meta": type("Meta", (), {"proxy": True, "app_label": "library"})},
)


_MOUNT = SchemaMount(
    __name__,
    "graphql-filter-contracts/",
    async_route="graphql-filter-contracts-async/",
)
urlpatterns = _MOUNT.urlpatterns


def _returns_a_list(_self: Filter, _queryset: object, _value: object) -> list[object]:
    return []


def _bad_return_parent(field_name: str) -> type[FilterSet]:
    class ShelfChild(FilterSet):
        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"]}

    probe = type("ListReturningFilter", (CharFilter,), {"filter": _returns_a_list})(
        field_name=field_name,
    )
    return type(
        "BookParent",
        (FilterSet,),
        {
            "shelf": RelatedFilter(ShelfChild, field_name="shelf"),
            "probe": probe,
            "Meta": type("Meta", (), {"model": models.Book, "fields": {"title": ["exact"]}}),
        },
    )


def _gated_parent() -> type[FilterSet]:
    class BookChild(FilterSet):
        class Meta:
            model = models.Book
            fields = {"title": ["exact"]}

    class GenreChild(FilterSet):
        books = RelatedFilter(BookChild, field_name="books")
        named = CharFilter(field_name="books__title")

        class Meta:
            model = models.Genre
            fields = {"name": ["exact"]}

        def __init__(
            self,
            data: dict[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)

        def check_books_permission(self, request: HttpRequest) -> None:
            if request.headers.get("X-Refuse-Books") == "yes":
                raise GraphQLError("books denied")

    class BookParent(FilterSet):
        genres = RelatedFilter(GenreChild, field_name="genres")

        class Meta:
            model = models.Book
            fields = {"title": ["exact"]}

    return BookParent


def _schema(parent: type[FilterSet], *, hide_secret: bool = False) -> DjangoSchema:
    def visible_shelves(
        _cls: type[DjangoType],
        queryset: QuerySet[models.Shelf],
        _info: object,
    ) -> QuerySet[models.Shelf]:
        return queryset.exclude(topic="secret") if hide_secret else queryset

    shelf_output = type(
        "ShelfOutput",
        (DjangoType,),
        {
            "Meta": type("Meta", (), {"model": models.Shelf, "fields": ("code",)}),
            "get_queryset": classmethod(visible_shelves),
        },
    )

    class GenreOutput(DjangoType):
        class Meta:
            model = models.Genre
            fields = ("name",)

    class BookOutput(DjangoType):
        class Meta:
            model = models.Book
            fields = ("title",)

    def resolve_rows(
        root: object,
        info: strawberry.Info[object, object],
        where: JSON,
    ) -> QuerySet[models.Book]:
        del root
        return parent.apply_sync(where, models.Book.objects.order_by("title"), info)

    def resolve_all(root: object) -> QuerySet[models.Book]:
        del root
        return models.Book.objects.order_by("title")

    @strawberry.type
    class Query:
        rows: QuerySet[models.Book] = strawberry.field(
            resolver=resolve_rows,
            graphql_type=list[BookOutput],
        )
        all_rows: QuerySet[models.Book] = strawberry.field(
            resolver=resolve_all,
            graphql_type=list[BookOutput],
        )

    finalize_django_types()
    extension = DjangoOptimizerExtension()
    return DjangoSchema(
        query=Query,
        types=[shelf_output, GenreOutput],
        config=strawberry_config(),
        extensions=[lambda: extension],
        error_policy={"enabled": False},
    )


def _world() -> None:
    branch = models.Branch.objects.create(name="contracts")
    shelf = models.Shelf.objects.create(branch=branch, code="match")
    genre = models.Genre.objects.create(name="shared")
    match = models.Book.objects.create(shelf=shelf, title="match")
    match.genres.add(genre)
    models.Book.objects.create(shelf=shelf, title="other")
    models.Book.objects.create(shelf=shelf, title="unlinked")


def _post(
    schema: DjangoSchema,
    where: JSONObject,
    *,
    denied: bool = False,
    label: str = "title",
) -> JSONObject:
    with _MOUNT.serving(schema):
        return graphql_payload(
            "query($where: JSON!) { rows(where: $where) { "
            + label
            + " } allRows { "
            + label
            + " } }",
            variables={"where": where},
            client=Client(headers={"X-Refuse-Books": "yes" if denied else "no"}),
            url="/graphql-filter-contracts/",
        )


def _refusal(payload: JSONObject, message: str) -> None:
    assert json_at(payload, "data") is None, payload
    errors = json_list(payload, "errors")
    assert len(errors) == 1, payload
    assert json_at(errors[0], "path") == ["rows"], payload
    assert json_at(errors[0], "message") == message, payload


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("field_name", "named"),
    [
        ("title", "'BookParent.probe'"),
        ("shelf", "'BookParent' filter 'shelf'"),
        ("shelf__code", "'BookParent' filter 'code'"),
    ],
    ids=["own-column", "relation-key", "through-branch"],
)
def test_class_owned_filter_returning_a_list_is_refused_on_each_public_leaf_path(
    field_name: str,
    named: str,
) -> None:
    """Each path reports its real production QuerySet assertion instead of accepting a consumer list."""
    _world()
    payload = _post(_schema(_bad_return_parent(field_name)), {"probe": "match"})
    _refusal(payload, f"Expected {named} to return a QuerySet, but got a list instead.")


# The projected leaf and its nested twin reaching the gated ``books`` child.
_GATED_CHILD_WHERE = [
    pytest.param({"genres__named": "match"}, id="projected"),
    pytest.param({"genres": {"books": {"title": "match"}}}, id="nested"),
]


@pytest.mark.django_db
@pytest.mark.parametrize("where", _GATED_CHILD_WHERE)
def test_customized_projected_child_serves_the_rows_its_allowed_branch_gate_admits(
    where: JSONObject,
) -> None:
    """The projected child and its nested twin filter ordinarily once the child gate allows.

    The denied twin is ``test_customized_projected_child_walks_its_own_related_branch_permission``.
    """
    _world()
    payload = _post(_schema(_gated_parent()), where, denied=False)
    assert payload == {
        "data": {
            "rows": [{"title": "match"}],
            "allRows": [{"title": title} for title in ("match", "other", "unlinked")],
        },
    }, payload


@pytest.mark.django_db
@pytest.mark.parametrize("where", _GATED_CHILD_WHERE)
def test_customized_projected_child_walks_its_own_related_branch_permission(
    where: JSONObject,
) -> None:
    """The projected child and its nested twin both run the child's own gate, which refuses."""
    _world()
    payload = _post(_schema(_gated_parent()), where, denied=True)
    _refusal(payload, "books denied")


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("target_code", "rows"),
    [
        pytest.param("visible", [{"title": "visible"}], id="visible-target"),
        pytest.param("hidden", [], id="hidden-target"),
    ],
)
def test_a_forward_model_choice_keeps_consumer_distinctness_on_the_parent_rows(
    target_code: str,
    rows: list[JSONObject],
) -> None:
    """The parent owns DISTINCT while one correlated EXISTS enforces the target visibility."""

    class ShelfChild(FilterSet):
        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"]}

    class BookParent(FilterSet):
        shelf = RelatedFilter(ShelfChild, field_name="shelf")
        shelf_is = ModelChoiceFilter(
            field_name="shelf",
            queryset=models.Shelf.objects.all(),
            distinct=True,
        )

        class Meta:
            model = models.Book
            fields = {"title": ["exact"]}

    branch = models.Branch.objects.create(name="forward distinct")
    visible = models.Shelf.objects.create(branch=branch, code="visible", topic="open")
    secret = models.Shelf.objects.create(branch=branch, code="hidden", topic="secret")
    models.Book.objects.create(shelf=visible, title="visible")
    models.Book.objects.create(shelf=secret, title="hidden")
    schema = _schema(BookParent, hide_secret=True)
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            schema,
            {"shelf_is": saved_pk({"visible": visible, "hidden": secret}[target_code])},
        )
    assert payload == {
        "data": {"rows": rows, "allRows": [{"title": "hidden"}, {"title": "visible"}]},
    }, payload
    filtered = [
        entry["sql"]
        for entry in captured.captured_queries
        if 'FROM "library_book"' in entry["sql"] and "EXISTS" in entry["sql"].upper()
    ]
    assert len(filtered) == 1, captured.captured_queries
    assert filtered[0].upper().startswith("SELECT DISTINCT"), filtered
    assert filtered[0].upper().count("EXISTS") == 1, filtered


def _explicit_queryset_schema(
    queryset: QuerySet[Model] | Callable[[HttpRequest], QuerySet[Model]],
    *,
    use_async: bool = False,
) -> DjangoSchema:
    class ShelfChild(FilterSet):
        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"]}

    parent = type(
        "ExplicitBranchParent",
        (FilterSet,),
        {
            "shelves": RelatedFilter(ShelfChild, field_name="shelves", queryset=queryset),
            "Meta": type(
                "Meta",
                (),
                {
                    "model": models.Branch,
                    "fields": {"name": ["exact"], "shelves__code": ["exact"]},
                },
            ),
        },
    )

    class ShelfOutput(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("code",)

    class BranchOutput(DjangoType):
        class Meta:
            model = models.Branch
            fields = ("name",)

    def resolve_rows(
        root: object,
        info: strawberry.Info[object, object],
        where: JSON,
    ) -> QuerySet[models.Branch]:
        del root
        return parent.apply_sync(where, models.Branch.objects.order_by("name"), info)

    async def resolve_rows_async(
        root: object,
        info: strawberry.Info[object, object],
        where: JSON,
    ) -> list[models.Branch]:
        del root
        rows = await parent.apply_async(where, models.Branch.objects.order_by("name"), info)
        return await sync_to_async(list)(rows)

    def resolve_all(root: object) -> QuerySet[models.Branch]:
        del root
        return models.Branch.objects.order_by("name")

    @strawberry.type
    class Query:
        rows: QuerySet[models.Branch] | Awaitable[list[models.Branch]] = strawberry.field(
            resolver=resolve_rows_async if use_async else resolve_rows,
            graphql_type=list[BranchOutput],
        )
        all_rows: QuerySet[models.Branch] = strawberry.field(
            resolver=resolve_all,
            graphql_type=list[BranchOutput],
        )

    finalize_django_types()
    return DjangoSchema(
        query=Query,
        types=[ShelfOutput],
        config=strawberry_config(),
        error_policy={"enabled": False},
    )


def _two_matching_branches() -> None:
    """Seed two branches holding a ``match`` shelf (one open, one closed) and a shelfless one."""
    first = models.Branch.objects.create(name="alpha")
    models.Shelf.objects.create(branch=first, code="match", topic="open")
    second = models.Branch.objects.create(name="beta")
    models.Shelf.objects.create(branch=second, code="match", topic="closed")
    models.Branch.objects.create(name="gamma")


def _explicit_child_queryset(kind: str) -> QuerySet[Model]:
    """The explicit ``queryset=`` of each kind: another model, a Shelf proxy, open Shelf rows."""
    if kind == "wrong-model":
        return models.Book.objects.all()
    if kind == "proxy":
        return require(_ConsumerShelfProxy, is_model_class)._default_manager.all()
    return models.Shelf.objects.filter(topic="open")


_ALL_BRANCH_ROWS = [{"name": name} for name in ("alpha", "beta", "gamma")]


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["wrong-model", "proxy", "concrete"])
def test_related_queryset_is_neither_checked_nor_applied_on_an_inactive_branch(kind: str) -> None:
    """An inactive declaration leaves every root alone, whatever model its ``queryset=`` holds."""
    _two_matching_branches()
    payload = _post(_explicit_queryset_schema(_explicit_child_queryset(kind)), {}, label="name")
    assert payload == {"data": {"rows": _ALL_BRANCH_ROWS, "allRows": _ALL_BRANCH_ROWS}}, payload


@pytest.mark.django_db
def test_related_queryset_of_the_exact_child_model_scopes_an_active_branch() -> None:
    """An active branch whose ``queryset=`` is the target filterset's own model scopes the rows.

    Its refused twin is
    ``test_related_queryset_requires_the_exact_child_model_on_an_active_branch``.
    """
    _two_matching_branches()
    payload = _post(
        _explicit_queryset_schema(_explicit_child_queryset("concrete")),
        {"shelves": {"code": "match"}},
        label="name",
    )
    assert payload == {"data": {"rows": [{"name": "alpha"}], "allRows": _ALL_BRANCH_ROWS}}, payload


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("kind", "model_name"),
    [("wrong-model", "Book"), ("proxy", "ConsumerShelfProxy")],
)
def test_related_queryset_requires_the_exact_child_model_on_an_active_branch(
    kind: str,
    model_name: str,
) -> None:
    """An active branch refuses a ``queryset=`` keyed on any model but the target's, proxies too."""
    _two_matching_branches()
    payload = _post(
        _explicit_queryset_schema(_explicit_child_queryset(kind)),
        {"shelves": {"code": "match"}},
        label="name",
    )
    _refusal(
        payload,
        "RelatedFilter ExplicitBranchParent.shelves: the explicit ``queryset=`` is keyed on "
        f"{model_name} but the target filterset is keyed on Shelf. Pass a queryset of Shelf "
        "instances to ``RelatedFilter(queryset=...)``; its model must be the target "
        "filterset's own, so proxy and multi-table-inheritance children are NOT accepted.",
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "where",
    [{"shelves": {"code": "match"}}, {"shelves__code": "match"}],
    ids=["nested", "flat"],
)
def test_a_callable_related_queryset_is_called_with_the_request(where: JSONObject) -> None:
    """django-filter's request-aware ``queryset=`` scopes the branch with the HTTP request."""
    first = models.Branch.objects.create(name="alpha")
    models.Shelf.objects.create(branch=first, code="match", topic="open")
    second = models.Branch.objects.create(name="beta")
    models.Shelf.objects.create(branch=second, code="match", topic="closed")
    seen: list[str] = []

    def open_shelves(request: HttpRequest) -> QuerySet[Model]:
        seen.append(request.path)
        return models.Shelf.objects.filter(topic="open")

    payload = _post(_explicit_queryset_schema(open_shelves), where, label="name")
    assert payload == {
        "data": {"rows": [{"name": "alpha"}], "allRows": [{"name": "alpha"}, {"name": "beta"}]},
    }, payload
    assert seen
    assert set(seen) == {"/graphql-filter-contracts/"}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "where",
    [{"shelves": {"code": "match"}}, {"shelves__code": "match"}],
    ids=["nested", "flat"],
)
async def test_a_callable_related_queryset_reads_the_orm_off_the_event_loop(
    where: JSONObject,
) -> None:
    """Under ``apply_async`` the callable runs in the sync worker, so a blocking read in it works."""

    def seed() -> None:
        first = models.Branch.objects.create(name="alpha")
        models.Shelf.objects.create(branch=first, code="match", topic="open")
        second = models.Branch.objects.create(name="beta")
        models.Shelf.objects.create(branch=second, code="match", topic="closed")

    await sync_to_async(seed)()

    def open_shelves(_request: HttpRequest) -> QuerySet[Model]:
        # A blocking read: on the event loop Django raises ``SynchronousOnlyOperation``.
        open_pks = list(models.Shelf.objects.filter(topic="open").values_list("pk", flat=True))
        return models.Shelf.objects.filter(pk__in=open_pks)

    with _MOUNT.serving(_explicit_queryset_schema(open_shelves, use_async=True)):
        result = await AsyncTestClient(client=AsyncClient()).query(
            "query($where: JSON!) { rows(where: $where) { name } }",
            variables={"where": where},
            assert_no_errors=False,
            url="/graphql-filter-contracts-async/",
        )
    assert result.response.status_code == 200
    payload = response_json(result.response)
    assert payload == {"data": {"rows": [{"name": "alpha"}]}}, payload
