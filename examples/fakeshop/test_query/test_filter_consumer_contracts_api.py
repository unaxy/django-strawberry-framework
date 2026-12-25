"""Consumer filters preserve queryset returns, distinctness and projected branch gates over HTTP.

Ordinary JSON reaches unbound public filtersets. A class-owned filter returning
an actual list is refused on each execution path. A customized projected child
walks its own related branch permission before returning any parent rows. A forward
relation choice keeps its authored DISTINCT on the parent query beside its visibility EXISTS.
An explicit related queryset must carry the target filterset's exact model whenever its branch
is active, including the distinction between a proxy and its concrete model; a callable one is
called with the HTTP request, on a nested branch and on a flat leaf walking it, and under
``apply_async`` off the event loop, so its own ORM reads run.

A filter a ``get_filters()`` override adds or re-keys is refused by the gate of its own name
and by the gates of its ``field_name``, relation hops included, whichever spelling reaches it.
"""

from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterator, Mapping
from typing import Annotated

import pytest
import strawberry
from apps.library import models
from asgiref.sync import sync_to_async
from django.db import connection
from django.db.models import Model, QuerySet
from django.http import HttpRequest
from django.test import AsyncClient, Client
from django.test.utils import CaptureQueriesContext
from django_filters import CharFilter, Filter, ModelChoiceFilter, NumberFilter
from graphql import GraphQLError
from graphql_client import (
    JSONObject,
    SchemaMount,
    graphql_payload,
    json_at,
    json_list,
    response_json,
)
from strategy_schemas import make_django_type
from strawberry.scalars import JSON
from typing_extensions import override

from django_strawberry_framework import (
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.filters import FilterSet, RelatedFilter, filter_input_type
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.utils._narrowing import optional_annotation, require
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
    pytest.param({"genres": {"some": {"books": {"some": {"title": "match"}}}}}, id="nested"),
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
        {"shelves": {"some": {"code": "match"}}},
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
        {"shelves": {"some": {"code": "match"}}},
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
    [{"shelves": {"some": {"code": "match"}}}, {"shelves__code": "match"}],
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
    [{"shelves": {"some": {"code": "match"}}}, {"shelves__code": "match"}],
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


#: Each ``check_<name>_permission`` the override sets fired, in order, across one request.
_FIRED: list[str] = []


@pytest.fixture
def fired() -> Iterator[list[str]]:
    """Yield the gates the request fires, empty before and after the test."""
    _FIRED.clear()
    yield _FIRED
    _FIRED.clear()


def _recording_gates(
    owner: str,
    *names: str,
) -> dict[str, Callable[[FilterSet, HttpRequest], None]]:
    """A gate per name recording ``<owner>.<name>``, refusing when ``X-Refuse`` lists it."""

    def gate(label: str) -> Callable[[FilterSet, HttpRequest], None]:
        def check(_self: FilterSet, request: HttpRequest) -> None:
            _FIRED.append(label)
            if label in request.headers.get("X-Refuse", "").split(","):
                raise GraphQLError(f"{label} denied")

        return check

    return {f"check_{name}_permission": gate(f"{owner}.{name}") for name in names}


def _override_sets() -> dict[type[Model], type[FilterSet]]:
    """Gated sets over branch, shelf, book and loan whose ``get_filters()`` overrides add and re-key.

    The shelf set adds ``extra``, ``spare__icontains`` and, beside the declared ``named``,
    ``named__icontains`` over ``topic``, ``housed`` over ``branch__name`` and a ``startswith``
    over ``code`` under the generated ``topic`` head, re-keys ``code`` as ``barcode``, puts a
    filter over ``topic`` under its flat copy's key ``branch__city`` and replaces
    ``topic_length`` under its own name. The book set re-keys its flat copies
    ``shelf__topic`` as ``topical`` and ``shelf__named``, a declared filter's, as ``handle``.
    The loan set reaches both through ``lent``, a branch spelled otherwise than its relation
    ``book``.
    """

    class BranchBase(FilterSet):
        class Meta:
            model = models.Branch
            fields = {"name": ["exact"], "city": ["exact"]}

    branch_gates = _recording_gates("Branch", "name", "city")
    branch_set = type("GatedBranch", (BranchBase,), dict(branch_gates))

    class ShelfBase(FilterSet):
        branch = RelatedFilter(branch_set, field_name="branch")
        named = CharFilter(field_name="code")

        class Meta:
            model = models.Shelf
            fields = {
                "code": ["exact", "icontains"],
                "topic": ["exact"],
                "topic_length": ["exact"],
            }

        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            filters = super().get_filters()
            filters["extra"] = CharFilter(field_name="topic", lookup_expr="icontains")
            filters["spare__icontains"] = CharFilter(field_name="topic", lookup_expr="icontains")
            filters["named__icontains"] = CharFilter(field_name="topic", lookup_expr="icontains")
            filters["housed"] = CharFilter(field_name="branch__name")
            filters["topic__startswith"] = CharFilter(field_name="code", lookup_expr="startswith")
            filters["branch__city"] = CharFilter(field_name="topic")
            filters["barcode"] = filters.pop("code")
            filters["topic_length"] = NumberFilter(field_name="topic_length")
            return filters

    shelf_gates = _recording_gates(
        "Shelf",
        "extra",
        "spare",
        "spare_icontains",
        "topic",
        "housed",
        "named",
        "branch_name",
        "branch_city",
        "branch",
        "barcode",
        "code",
        "code_icontains",
        "topic_length",
    )
    shelf_set = type("GatedShelf", (ShelfBase,), dict(shelf_gates))

    class BookBase(FilterSet):
        shelf = RelatedFilter(shelf_set, field_name="shelf")
        subtitle = CharFilter(field_name="subtitle")

        class Meta:
            model = models.Book
            fields = {"title": ["exact"], "subtitle": ["icontains"]}

        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            # The class-creation table holds no flat copy yet.
            rekeyed = {"shelf__topic": "topical", "shelf__named": "handle"}
            return OrderedDict(
                (rekeyed.get(name, name), leaf) for name, leaf in super().get_filters().items()
            )

    book_gates = _recording_gates(
        "Book",
        "title",
        "shelf",
        "shelf_extra",
        "shelf_topic",
        "topical",
        "handle",
        "subtitle",
    )
    book_set = type("GatedBook", (BookBase,), dict(book_gates))

    class LoanBase(FilterSet):
        lent = RelatedFilter(book_set, field_name="book")

        class Meta:
            model = models.Loan
            fields = {"note": ["exact"]}

    loan_gates = _recording_gates(
        "Loan",
        "lent",
        "lent_title",
        "book_title",
        "lent_subtitle",
        "book_subtitle",
        "lent_topical",
    )
    loan_set = type("GatedLoan", (LoanBase,), dict(loan_gates))
    return {
        models.Branch: branch_set,
        models.Shelf: shelf_set,
        models.Book: book_set,
        models.Loan: loan_set,
    }


def _override_field(
    model: type[Model],
    filterset: type[FilterSet],
    output: type[DjangoType],
    *,
    use_async: bool,
) -> object:
    """A list of ``model`` rows filtered by the generated ``filter`` input or a raw ``where`` mapping."""
    argument = optional_annotation(filter_input_type(filterset))

    def resolve(
        info: strawberry.Info[object, object],
        criteria: Annotated[
            object,
            strawberry.argument(name="filter", graphql_type=argument),
        ] = None,
        where: JSON | None = None,
    ) -> QuerySet[Model]:
        supplied = where if criteria is None else criteria
        return filterset.apply_sync(supplied, model._default_manager.order_by("pk"), info)

    async def resolve_async(
        info: strawberry.Info[object, object],
        criteria: Annotated[
            object,
            strawberry.argument(name="filter", graphql_type=argument),
        ] = None,
        where: JSON | None = None,
    ) -> list[Model]:
        supplied = where if criteria is None else criteria
        queryset = model._default_manager.order_by("pk")
        return await sync_to_async(list)(await filterset.apply_async(supplied, queryset, info))

    return strawberry.field(
        resolver=resolve_async if use_async else resolve,
        graphql_type=list[output],
    )


def _take_each_others_names(filters: OrderedDict[str, Filter]) -> None:
    """Swap the generated ``code`` and ``topic``: each holds the other's ``field_name``."""
    filters["code"], filters["topic"] = filters["topic"], filters["code"]


def _take_a_paths_name(filters: OrderedDict[str, Filter]) -> None:
    """Name one filter ``branch__city``, the path ``town`` walks beside a lookup over ``code``."""
    filters["branch__city"] = CharFilter(field_name="topic")
    filters["town"] = CharFilter(field_name="branch__city")
    filters["town__icontains"] = CharFilter(field_name="code", lookup_expr="icontains")


def _colliding_sets(
    reshape: Callable[[OrderedDict[str, Filter]], None],
) -> dict[type[Model], type[FilterSet]]:
    """Gated branch, shelf and book sets whose shelf override gives one leaf another's path as name."""

    class BranchBase(FilterSet):
        class Meta:
            model = models.Branch
            fields = {"name": ["exact"], "city": ["exact"]}

    branch_gates = _recording_gates("Branch", "name", "city")
    branch_set = type("CollidingBranch", (BranchBase,), dict(branch_gates))

    class ShelfBase(FilterSet):
        branch = RelatedFilter(branch_set, field_name="branch")

        class Meta:
            model = models.Shelf
            fields = {"code": ["exact", "icontains"], "topic": ["exact"]}

        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            filters = super().get_filters()
            reshape(filters)
            return filters

    shelf_gates = _recording_gates("Shelf", "code", "topic", "town", "branch", "branch_city")
    shelf_set = type("CollidingShelf", (ShelfBase,), dict(shelf_gates))

    class BookBase(FilterSet):
        shelf = RelatedFilter(shelf_set, field_name="shelf")

        class Meta:
            model = models.Book
            fields = {"title": ["exact"]}

    book_set = type("CollidingBook", (BookBase,), dict(_recording_gates("Book", "shelf")))
    return {models.Branch: branch_set, models.Shelf: shelf_set, models.Book: book_set}


def _override_schema(
    sets: Mapping[type[Model], type[FilterSet]],
    *,
    use_async: bool = False,
) -> DjangoSchema:
    """``shelves``, ``books`` and ``loans``, each root whose model ``sets`` holds a set for."""
    columns: dict[type[Model], str] = {
        models.Branch: "name",
        models.Shelf: "code",
        models.Book: "title",
        models.Loan: "note",
    }
    outputs = {
        model: make_django_type(
            f"Override{model.__name__}",
            model,
            (columns[model],),
            node=False,
            meta_extra={"filterset_class": filterset},
        )
        for model, filterset in sets.items()
    }
    finalize_django_types()
    roots = {"shelves": models.Shelf, "books": models.Book, "loans": models.Loan}
    query = strawberry.type(
        type(
            "Query",
            (),
            {
                name: _override_field(model, sets[model], outputs[model], use_async=use_async)
                for name, model in roots.items()
                if model in sets
            },
        ),
    )
    return DjangoSchema(
        query=query,
        types=list(outputs.values()),
        config=strawberry_config(),
        error_policy={"enabled": False},
    )


def _override_world() -> None:
    """Two branches, each with one shelf, one book on it and one loan of that book."""
    patron = models.Patron.objects.create(name="reader")
    for city, code, topic, title, note in (
        (
            "North",
            "S1",
            "alpha",
            "One",
            "first",
        ),
        (
            "South",
            "S2",
            "beta",
            "Two",
            "second",
        ),
    ):
        branch = models.Branch.objects.create(name=city)
        shelf = models.Shelf.objects.create(branch=branch, code=code, topic=topic)
        book = models.Book.objects.create(shelf=shelf, title=title, subtitle=title)
        _ = models.Loan.objects.create(book=book, patron=patron, note=note)


def _override_post(
    document: str,
    refused: tuple[str, ...] = (),
    sets: Mapping[type[Model], type[FilterSet]] | None = None,
) -> JSONObject:
    """POST ``document`` to the sync mount with the gates in ``refused`` refusing."""
    with _MOUNT.serving(_override_schema(sets or _override_sets())):
        return graphql_payload(
            document,
            client=Client(headers={"X-Refuse": ",".join(refused)}),
            url="/graphql-filter-contracts/",
        )


async def _override_post_async(
    document: str,
    refused: tuple[str, ...] = (),
    sets: Mapping[type[Model], type[FilterSet]] | None = None,
) -> JSONObject:
    """POST ``document`` to the async mount, whose resolvers run ``apply_async``."""
    await sync_to_async(_override_world)()
    with _MOUNT.serving(_override_schema(sets or _override_sets(), use_async=True)):
        result = await AsyncTestClient(client=AsyncClient()).query(
            document,
            headers={"X-Refuse": ",".join(refused)},
            assert_no_errors=False,
            url="/graphql-filter-contracts-async/",
        )
    assert result.response.status_code == 200
    return response_json(result.response)


def _denial(label: str) -> JSONObject:
    """The whole response of a document whose one ``rows`` field ``label``'s gate refuses."""
    return {
        "data": None,
        "errors": [
            {
                "message": f"{label} denied",
                "locations": [{"line": 1, "column": 3}],
                "path": ["rows"],
            },
        ],
    }


#: Every spelling of the shelf set's added ``extra: { iContains: "alp" }``: the document and the
#: rows it keeps.
_EXTRA_SPELLINGS = {
    "own": (
        '{ rows: shelves(filter: { extra: { iContains: "alp" } }) { code } }',
        [{"code": "S1"}],
    ),
    "own-and": (
        '{ rows: shelves(filter: { and: [{ extra: { iContains: "alp" } }] }) { code } }',
        [{"code": "S1"}],
    ),
    "own-or": (
        '{ rows: shelves(filter: { or: [{ extra: { iContains: "alp" } }] }) { code } }',
        [{"code": "S1"}],
    ),
    "own-not": (
        '{ rows: shelves(filter: { not: { extra: { iContains: "alp" } } }) { code } }',
        [{"code": "S2"}],
    ),
    "nested": (
        '{ rows: books(filter: { shelf: { extra: { iContains: "alp" } } }) { title } }',
        [{"title": "One"}],
    ),
    "nested-not": (
        '{ rows: books(filter: { not: { shelf: { extra: { iContains: "alp" } } } }) { title } }',
        [{"title": "Two"}],
    ),
    "flat": (
        '{ rows: books(filter: { shelfExtra: { iContains: "alp" } }) { title } }',
        [{"title": "One"}],
    ),
    "flat-and": (
        '{ rows: books(filter: { and: [{ shelfExtra: { iContains: "alp" } }] }) { title } }',
        [{"title": "One"}],
    ),
    "flat-or": (
        '{ rows: books(filter: { or: [{ shelfExtra: { iContains: "alp" } }] }) { title } }',
        [{"title": "One"}],
    ),
    "flat-not": (
        '{ rows: books(filter: { not: { shelfExtra: { iContains: "alp" } } }) { title } }',
        [{"title": "Two"}],
    ),
    "mapping": ('{ rows: shelves(where: { extra: "alp" }) { code } }', [{"code": "S1"}]),
    "mapping-nested": (
        '{ rows: books(where: { shelf: { extra: "alp" } }) { title } }',
        [{"title": "One"}],
    ),
    "mapping-form-key": (
        '{ rows: books(where: { shelf__extra: "alp" }) { title } }',
        [{"title": "One"}],
    ),
    "mapping-input-attr": (
        '{ rows: books(where: { shelf_extra: "alp" }) { title } }',
        [{"title": "One"}],
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize("spelling", list(_EXTRA_SPELLINGS))
def test_a_filter_a_get_filters_override_adds_answers_once_both_its_gates_allow(
    spelling: str,
) -> None:
    """``extra`` over ``topic`` filters under every spelling while neither gate refuses."""
    document, rows = _EXTRA_SPELLINGS[spelling]
    _override_world()
    assert _override_post(document) == {"data": {"rows": rows}}


@pytest.mark.django_db
@pytest.mark.parametrize("refused", ["Shelf.extra", "Shelf.topic"])
@pytest.mark.parametrize("spelling", list(_EXTRA_SPELLINGS))
def test_either_gate_of_a_filter_a_get_filters_override_adds_refuses_every_spelling(
    spelling: str,
    refused: str,
) -> None:
    """``check_extra_permission`` and ``check_topic_permission`` each refuse ``extra`` alone."""
    _override_world()
    assert _override_post(_EXTRA_SPELLINGS[spelling][0], (refused,)) == _denial(refused)


@pytest.mark.django_db
@pytest.mark.parametrize("spelling", list(_EXTRA_SPELLINGS))
def test_both_gates_of_a_filter_a_get_filters_override_adds_refusing_name_the_field_gate(
    spelling: str,
) -> None:
    """With both gates refusing, a client reads the ``field_name`` gate's error on every spelling."""
    _override_world()
    document = _EXTRA_SPELLINGS[spelling][0]
    assert _override_post(document, ("Shelf.extra", "Shelf.topic")) == _denial("Shelf.topic")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("spelling", list(_EXTRA_SPELLINGS))
async def test_a_filter_a_get_filters_override_adds_answers_once_both_gates_allow_async(
    spelling: str,
) -> None:
    """``apply_async`` answers the rows ``apply_sync`` does under every spelling."""
    document, rows = _EXTRA_SPELLINGS[spelling]
    assert await _override_post_async(document) == {"data": {"rows": rows}}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "refused",
    [("Shelf.extra",), ("Shelf.topic",)],
    ids=["own-name", "field-name"],
)
@pytest.mark.parametrize("spelling", list(_EXTRA_SPELLINGS))
async def test_either_gate_of_a_filter_a_get_filters_override_adds_refuses_async(
    spelling: str,
    refused: tuple[str, ...],
) -> None:
    """``apply_async`` fires the gates ``apply_sync`` does under every spelling."""
    payload = await _override_post_async(_EXTRA_SPELLINGS[spelling][0], refused)
    assert payload == _denial(refused[0])


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("spelling", list(_EXTRA_SPELLINGS))
async def test_both_gates_of_a_filter_a_get_filters_override_adds_refusing_name_the_field_gate_async(
    spelling: str,
) -> None:
    """``apply_async`` names the gate ``apply_sync`` names when both refuse."""
    document = _EXTRA_SPELLINGS[spelling][0]
    payload = await _override_post_async(document, ("Shelf.extra", "Shelf.topic"))
    assert payload == _denial("Shelf.topic")


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("document", "rows", "gates"),
    [
        pytest.param(
            '{ rows: shelves(filter: { extra: { iContains: "alp" } }) { code } }',
            [{"code": "S1"}],
            ["Shelf.topic", "Shelf.extra"],
            id="added",
        ),
        pytest.param(
            '{ rows: books(filter: { shelf: { extra: { iContains: "alp" } } }) { title } }',
            [{"title": "One"}],
            ["Shelf.topic", "Shelf.extra", "Book.shelf"],
            id="added-nested",
        ),
        pytest.param(
            '{ rows: books(filter: { shelfExtra: { iContains: "alp" } }) { title } }',
            [{"title": "One"}],
            [
                "Book.shelf_topic",
                "Book.shelf",
                "Shelf.topic",
                "Book.shelf_extra",
                "Shelf.extra",
            ],
            id="added-flat",
        ),
        pytest.param(
            '{ rows: shelves(filter: { barcode: { exact: "S1" } }) { code } }',
            [{"code": "S1"}],
            ["Shelf.code", "Shelf.barcode"],
            id="rekeyed",
        ),
        pytest.param(
            '{ rows: books(filter: { shelf: { barcode: { exact: "S1" } } }) { title } }',
            [{"title": "One"}],
            ["Shelf.code", "Shelf.barcode", "Book.shelf"],
            id="rekeyed-nested",
        ),
        pytest.param(
            '{ rows: books(filter: { shelfBarcode: { exact: "S1" } }) { title } }',
            [{"title": "One"}],
            ["Book.shelf", "Shelf.code", "Shelf.barcode"],
            id="rekeyed-flat",
        ),
        pytest.param(
            '{ rows: shelves(filter: { housed: { exact: "North" } }) { code } }',
            [{"code": "S1"}],
            [
                "Shelf.branch_name",
                "Shelf.branch",
                "Branch.name",
                "Shelf.housed",
            ],
            id="over-a-relation",
        ),
        pytest.param(
            '{ rows: books(filter: { shelf: { housed: { exact: "North" } } }) { title } }',
            [{"title": "One"}],
            [
                "Shelf.branch_name",
                "Shelf.branch",
                "Branch.name",
                "Shelf.housed",
                "Book.shelf",
            ],
            id="over-a-relation-nested",
        ),
        pytest.param(
            '{ rows: books(filter: { shelfHoused: { exact: "North" } }) { title } }',
            [{"title": "One"}],
            [
                "Book.shelf",
                "Shelf.branch",
                "Branch.name",
                "Shelf.branch_name",
                "Shelf.housed",
            ],
            id="over-a-relation-flat",
        ),
        pytest.param(
            '{ rows: shelves(filter: { topic: { startsWith: "S1" } }) { code } }',
            [{"code": "S1"}],
            ["Shelf.topic", "Shelf.code"],
            id="under-a-generated-head",
        ),
        pytest.param(
            '{ rows: shelves(filter: { named: { iContains: "alp" } }) { code } }',
            [{"code": "S1"}],
            ["Shelf.named", "Shelf.topic"],
            id="under-a-declared-head",
        ),
        pytest.param(
            '{ rows: shelves(filter: { branchCity: { exact: "alpha" } }) { code } }',
            [{"code": "S1"}],
            ["Shelf.topic", "Shelf.branch_city"],
            id="named-like-a-relation-path",
        ),
        pytest.param(
            "{ rows: shelves(filter: { topicLength: { exact: 5 } }) { code } }",
            [{"code": "S1"}],
            ["Shelf.topic_length"],
            id="replaced-under-its-field-name",
        ),
        pytest.param(
            '{ rows: shelves(filter: { topic: { exact: "alpha" } }) { code } }',
            [{"code": "S1"}],
            ["Shelf.topic"],
            id="generated",
        ),
        pytest.param(
            '{ rows: loans(filter: { lentTitle: { exact: "One" } }) { note } }',
            [{"note": "first"}],
            ["Loan.book_title", "Loan.lent", "Book.title"],
            id="generated-copy-under-a-renamed-branch",
        ),
        pytest.param(
            '{ rows: books(filter: { topical: { exact: "alpha" } }) { title } }',
            [{"title": "One"}],
            [
                "Book.shelf_topic",
                "Book.shelf",
                "Shelf.topic",
                "Book.topical",
            ],
            id="rekeyed-copy",
        ),
        pytest.param(
            '{ rows: loans(filter: { lent: { topical: { exact: "alpha" } } }) { note } }',
            [{"note": "first"}],
            [
                "Book.shelf_topic",
                "Book.shelf",
                "Shelf.topic",
                "Book.topical",
                "Loan.lent",
            ],
            id="rekeyed-copy-nested",
        ),
        pytest.param(
            '{ rows: loans(filter: { lentTopical: { exact: "alpha" } }) { note } }',
            [{"note": "first"}],
            [
                "Loan.lent",
                "Book.shelf",
                "Shelf.topic",
                "Loan.lent_topical",
                "Book.shelf_topic",
                "Book.topical",
            ],
            id="rekeyed-copy-flat",
        ),
        pytest.param(
            '{ rows: loans(filter: { lent: { handle: { exact: "S1" } } }) { note } }',
            [{"note": "first"}],
            [
                "Book.handle",
                "Book.shelf",
                "Shelf.named",
                "Loan.lent",
            ],
            id="rekeyed-copy-of-a-declared-filter-nested",
        ),
        pytest.param(
            '{ rows: loans(filter: { lentHandle: { exact: "S1" } }) { note } }',
            [{"note": "first"}],
            [
                "Loan.lent",
                "Book.handle",
                "Book.shelf",
                "Shelf.named",
            ],
            id="rekeyed-copy-of-a-declared-filter-flat",
        ),
        pytest.param(
            '{ rows: shelves(filter: { spare: { iContains: "alp" } }) { code } }',
            [{"code": "S1"}],
            ["Shelf.topic", "Shelf.spare"],
            id="added-under-a-lookup-suffix",
        ),
        pytest.param(
            '{ rows: shelves(filter: { code: { iContains: "S1" } }) { code } }',
            [{"code": "S1"}],
            ["Shelf.code"],
            id="generated-lookup",
        ),
        pytest.param(
            '{ rows: loans(filter: { lentSubtitle: { iContains: "on" } }) { note } }',
            [{"note": "first"}],
            ["Loan.lent_subtitle", "Loan.lent", "Book.subtitle"],
            id="generated-lookup-of-a-declared-head-under-a-renamed-branch",
        ),
        pytest.param(
            "{ rows: shelves(filter: { extra: { iContains: null } }) { code } }",
            [{"code": "S1"}, {"code": "S2"}],
            ["Shelf.topic"],
            id="null-lookup",
        ),
    ],
)
def test_a_leaf_fires_each_gate_of_its_name_and_its_field_name_once(
    fired: list[str],
    document: str,
    rows: list[JSONObject],
    gates: list[str],
) -> None:
    """An added or re-keyed leaf fires its ``field_name``'s gate, then its head's; no gate twice.

    The head is the name less its lookup suffix. A generated leaf, one under a branch spelled
    otherwise than its relation included, and one replaced under its own ``field_name`` gain
    none. A ``null`` lookup supplies no filter, so it asks the ``field_name`` gate alone.
    """
    _override_world()
    assert _override_post(document) == {"data": {"rows": rows}}
    assert fired == gates


@pytest.mark.django_db
@pytest.mark.parametrize("refused", ["Book.shelf_extra", "Book.shelf_topic", "Book.shelf"])
def test_a_flat_copy_of_an_added_filter_is_refused_by_the_parents_gates(refused: str) -> None:
    """``shelfExtra`` fires the book set's gate of its own name, of its path and of its branch."""
    _override_world()
    document = _EXTRA_SPELLINGS["flat"][0]
    assert _override_post(document, (refused,)) == _denial(refused)


#: Leaves whose ``field_name`` path, or name, another filter of one override also spells: the
#: override, the document, and each gate of the leaf that refuses it alone.
_COLLIDING_LEAVES = [
    pytest.param(
        _take_each_others_names,
        '{ rows: books(filter: { shelfCode: { iContains: "S" } }) { title } }',
        "Shelf.topic",
        id="swapped-flat-replaced-head",
    ),
    pytest.param(
        _take_each_others_names,
        '{ rows: books(filter: { shelfCode: { iContains: "S" } }) { title } }',
        "Shelf.code",
        id="swapped-flat-own-head",
    ),
    pytest.param(
        _take_each_others_names,
        '{ rows: books(filter: { shelf: { code: { iContains: "S" } } }) { title } }',
        "Shelf.topic",
        id="swapped-nested-replaced-head",
    ),
    pytest.param(
        _take_each_others_names,
        '{ rows: books(filter: { shelf: { code: { iContains: "S" } } }) { title } }',
        "Shelf.code",
        id="swapped-nested-own-head",
    ),
    pytest.param(
        _take_a_paths_name,
        '{ rows: shelves(filter: { town: { iContains: "S" } }) { code } }',
        "Branch.city",
        id="taken-path-own",
    ),
    pytest.param(
        _take_a_paths_name,
        '{ rows: books(filter: { shelfTown: { iContains: "S" } }) { title } }',
        "Shelf.branch",
        id="taken-path-flat",
    ),
]


@pytest.mark.django_db
@pytest.mark.parametrize(("reshape", "document", "refused"), _COLLIDING_LEAVES)
def test_a_leaf_keeps_its_gates_where_an_override_names_another_after_its_path(
    reshape: Callable[[OrderedDict[str, Filter]], None],
    document: str,
    refused: str,
) -> None:
    """A path another filter's name spells still fires its gate and the hops it walks."""
    _override_world()
    assert _override_post(document, (refused,), _colliding_sets(reshape)) == _denial(refused)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("reshape", "document", "refused"), _COLLIDING_LEAVES)
async def test_a_leaf_keeps_its_gates_where_an_override_names_another_after_its_path_async(
    reshape: Callable[[OrderedDict[str, Filter]], None],
    document: str,
    refused: str,
) -> None:
    """``apply_async`` fires the gates ``apply_sync`` does over colliding names."""
    payload = await _override_post_async(document, (refused,), _colliding_sets(reshape))
    assert payload == _denial(refused)


#: A supplied added filter beside a nested branch whose value the branch refuses.
_REFUSED_BRANCH_BESIDE_EXTRA = (
    '{ rows: shelves(filter: { extra: { iContains: "alp" },'
    ' branch: { name: { exact: "a\\u0000" } } }) { code } }'
)

#: The gate that refuses the request, if any, and the one error message its caller reads.
_ANSWERS_BESIDE_A_REFUSED_BRANCH = [
    pytest.param((), "Invalid filter input", id="allowed"),
    pytest.param(("Shelf.extra",), "Shelf.extra denied", id="denied"),
]


@pytest.mark.django_db
@pytest.mark.parametrize(("refused", "message"), _ANSWERS_BESIDE_A_REFUSED_BRANCH)
def test_an_added_filters_denial_answers_before_a_nested_branch_refuses_its_value(
    refused: tuple[str, ...],
    message: str,
) -> None:
    """A denied caller reads the denial, never what the branch says of its value."""
    _override_world()
    _refusal(_override_post(_REFUSED_BRANCH_BESIDE_EXTRA, refused), message)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("refused", "message"), _ANSWERS_BESIDE_A_REFUSED_BRANCH)
async def test_an_added_filters_denial_answers_before_a_nested_branch_refuses_async(
    refused: tuple[str, ...],
    message: str,
) -> None:
    """``apply_async`` answers the denial before the branch's refusal, as ``apply_sync`` does."""
    _refusal(await _override_post_async(_REFUSED_BRANCH_BESIDE_EXTRA, refused), message)
