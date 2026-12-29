"""Unbound consumer ordering uses the queryset model to preserve one row per root.

Ordinary resolver arguments select a public Ordering value and call OrderSet.apply_sync.
The model-less and conflicting-Meta sets remain unbound to the native output type, as in
their programmatic use; no generated input factory or private owner assignment changes
their metadata before the request. A model-less related-only set wired as a type's
``Meta.orderset_class`` serves ``orderBy`` on a ``DjangoListField`` the same way, and so
does a ``RelatedOrder`` whose attribute name is its multi-hop relation path: its flattened
input field orders by its target set's terms and fires that set's gates. Criteria a resolver
assembles from an ordinary JSON argument are refused before any row is read when a key names
no order input field, or when a related branch is given a direction instead of its own input.
The keys are the order input's Python names: a declared ``shelves__code`` member is named
``shelves_code``, and its GraphQL name ``shelvesCode`` and its Django path name no field.

The last section holds the sequence of one apply, on the sync and the async route: gates run
before the input's keys are read, every path is checked before any type's ``get_queryset``
runs, a hiding type's hook runs once however many terms cross it, a branch whose target its
hop cannot scope by is refused only when its own term is reached, and a term with no direction
is dropped with its path unread. A ``pk`` term over a model keyed by a relation reads that
relation's visible rows.
"""

import asyncio
from collections.abc import Awaitable, Mapping

import pytest
import strawberry
from apps.library import models
from asgiref.sync import sync_to_async
from django.db import connection
from django.db.models import Model, QuerySet
from django.test.utils import CaptureQueriesContext
from graphql import GraphQLError
from graphql_client import (
    JSONObject,
    SchemaMount,
    captured_sql,
    graphql_payload,
    json_list,
    json_object,
    json_str,
    response_json,
    table_reads,
)
from typing_extensions import override

from django_strawberry_framework import (
    DjangoListField,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.orders import Ordering, OrderSet, RelatedOrder
from django_strawberry_framework.testing import AsyncTestClient

pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = SchemaMount(
    __name__,
    "graphql-order-arguments/",
    async_route="graphql-order-arguments-async/",
)
urlpatterns = _MOUNT.urlpatterns


def _schema(metadata: str) -> DjangoSchema:
    class ChildShelfOrder(OrderSet):
        class Meta:
            model = models.Shelf
            fields = ["code"]

    class ModellessBranchOrder(OrderSet):
        shelves = RelatedOrder(ChildShelfOrder, field_name="shelves")

    class ConflictingBranchOrder(OrderSet):
        shelves = RelatedOrder(ChildShelfOrder, field_name="shelves")

        class Meta:
            model = models.Book
            fields = ["title"]

    orders = {
        "model-less": ModellessBranchOrder,
        "conflicting-model": ConflictingBranchOrder,
    }[metadata]

    class BranchOutput(DjangoType):
        class Meta:
            model = models.Branch
            fields = ("name",)

    @strawberry.type
    class Query:
        def _rows(
            self,
            info: strawberry.Info[object, object],
            *,
            descending: bool = False,
        ) -> QuerySet[models.Branch]:
            return orders.apply_sync(
                [{"shelves": {"code": Ordering.DESC if descending else Ordering.ASC}}],
                models.Branch.objects.order_by("pk"),
                info,
            )

        def _all_rows(self) -> QuerySet[models.Branch]:
            return models.Branch.objects.order_by("pk")

        rows: QuerySet[models.Branch] = strawberry.field(
            resolver=_rows,
            graphql_type=list[BranchOutput],
        )
        all_rows: QuerySet[models.Branch] = strawberry.field(
            resolver=_all_rows,
            graphql_type=list[BranchOutput],
        )

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config(), error_policy={"enabled": False})


def _post(schema: DjangoSchema) -> JSONObject:
    return _MOUNT.payload(
        schema,
        """
            {
              rows(descending: false) {
                name
              }
              allRows {
                name
              }
            }
            """,
    )


@pytest.mark.django_db
@pytest.mark.parametrize("metadata", ["model-less", "conflicting-model"])
def test_an_unbound_order_aggregates_using_the_actual_root_queryset_model(metadata: str) -> None:
    """Each order uses a row-preserving MIN despite absent or conflicting model metadata."""
    alpha = models.Branch.objects.create(name="Alpha", city="X")
    models.Shelf.objects.create(code="z", branch=alpha)
    models.Shelf.objects.create(code="y", branch=alpha)
    beta = models.Branch.objects.create(name="Beta", city="Y")
    models.Shelf.objects.create(code="a", branch=beta)
    models.Shelf.objects.create(code="b", branch=beta)
    schema = _schema(metadata)

    with CaptureQueriesContext(connection) as captured:
        assert _post(schema) == {
            "data": {
                "rows": [{"name": "Beta"}, {"name": "Alpha"}],
                "allRows": [{"name": "Alpha"}, {"name": "Beta"}],
            },
        }

    ordered_statements = [
        row["sql"]
        for row in captured.captured_queries
        if 'FROM "library_branch"' in row["sql"] and "MIN(" in row["sql"].upper()
    ]
    assert len(ordered_statements) == 1, captured.captured_queries


def _wired_schema() -> DjangoSchema:
    class WiredShelfOrder(OrderSet):
        class Meta:
            model = models.Shelf
            fields = ["code"]

    class WiredModellessBranchOrder(OrderSet):
        shelves = RelatedOrder(WiredShelfOrder, field_name="shelves")

    class WiredShelfOutput(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("code",)

    class WiredBranchOutput(DjangoType):
        class Meta:
            model = models.Branch
            fields = ("name",)
            orderset_class = WiredModellessBranchOrder

    @strawberry.type
    class Query:
        branches: list[WiredBranchOutput] = DjangoListField(WiredBranchOutput)

    finalize_django_types()
    return DjangoSchema(
        query=Query,
        types=[WiredShelfOutput],
        config=strawberry_config(),
        error_policy={"enabled": False},
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("direction", "names"),
    [("ASC", ["Beta", "Alpha"]), ("DESC", ["Alpha", "Beta"])],
    ids=["asc", "desc"],
)
def test_a_wired_related_only_order_without_meta_model_serves_order_by(
    direction: str,
    names: list[str],
) -> None:
    """A model-less related-only set wired as ``Meta.orderset_class`` orders its owner's rows.

    Order paths resolve against the queryset's model, so the wired set needs no
    ``Meta.model``: ``orderBy`` orders each branch by its shelves' MIN (ascending) or MAX
    (descending) code in the one list query.
    """
    alpha = models.Branch.objects.create(name="Alpha", city="X")
    models.Shelf.objects.create(code="z", branch=alpha)
    models.Shelf.objects.create(code="c", branch=alpha)
    beta = models.Branch.objects.create(name="Beta", city="Y")
    models.Shelf.objects.create(code="a", branch=beta)
    models.Shelf.objects.create(code="b", branch=beta)
    with (
        _MOUNT.serving(_wired_schema()),
        CaptureQueriesContext(connection) as captured,
    ):
        payload = graphql_payload(
            f"{{ branches(orderBy: [{{shelves: {{code: {direction}}}}}]) {{ name }} }}",
            url="/graphql-order-arguments/",
        )
    assert payload == {"data": {"branches": [{"name": name} for name in names]}}
    sql = captured_sql(captured)
    assert table_reads(sql, "library_branch", "library_shelf") == {
        "library_branch": 1,
        "library_shelf": 0,
    }, sql


def _path_named_schema(fired: list[str]) -> DjangoSchema:
    class PathBranchOrder(OrderSet):
        class Meta:
            model = models.Branch
            fields = ["name", "city"]

        @classmethod
        def check_city_permission(cls, _request: object) -> None:
            raise GraphQLError("city ordering denied")

    class PathBookOrder(OrderSet):
        shelf__branch = RelatedOrder(PathBranchOrder)

        class Meta:
            model = models.Book
            fields = ["title"]

        @classmethod
        def check_shelf_branch_permission(cls, _request: object) -> None:
            fired.append("shelf__branch")

    class PathBookOutput(DjangoType):
        class Meta:
            model = models.Book
            fields = ("title",)
            orderset_class = PathBookOrder

    @strawberry.type
    class Query:
        books: list[PathBookOutput] = DjangoListField(PathBookOutput)

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config(), error_policy={"enabled": False})


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("direction", "titles"),
    [("ASC", ["on-alpha", "on-zed"]), ("DESC", ["on-zed", "on-alpha"])],
    ids=["asc", "desc"],
)
def test_a_related_order_named_by_its_relation_path_orders_through_its_target_set(
    direction: str,
    titles: list[str],
) -> None:
    """``shelf__branch = RelatedOrder(...)`` publishes ``shelfBranch`` and orders by its terms.

    The declaration name is the relation path when ``field_name`` is omitted, and the
    input field is the name flattened, so a supplied ``shelfBranch`` is the declared branch:
    each book orders by its shelf's branch name and the branch gate fires once.
    """
    zed = models.Branch.objects.create(name="Zed")
    alpha = models.Branch.objects.create(name="Alpha")
    models.Book.objects.create(
        title="on-zed",
        shelf=models.Shelf.objects.create(code="z", branch=zed),
    )
    models.Book.objects.create(
        title="on-alpha",
        shelf=models.Shelf.objects.create(code="a", branch=alpha),
    )
    fired: list[str] = []
    with _MOUNT.serving(_path_named_schema(fired)):
        payload = graphql_payload(
            f"{{ books(orderBy: [{{shelfBranch: {{name: {direction}}}}}]) {{ title }} }}",
            url="/graphql-order-arguments/",
        )
    assert payload == {"data": {"books": [{"title": title} for title in titles]}}
    assert fired == ["shelf__branch"]


@pytest.mark.django_db
def test_a_related_order_named_by_its_relation_path_fires_its_target_set_gates() -> None:
    """A term under a path-named branch fires the target set's gate before any row is read."""
    models.Book.objects.create(
        title="on-alpha",
        shelf=models.Shelf.objects.create(code="a", branch=models.Branch.objects.create(name="A")),
    )
    with _MOUNT.serving(_path_named_schema([])):
        payload = graphql_payload(
            "{ books(orderBy: [{shelfBranch: {city: ASC}}]) { title } }",
            url="/graphql-order-arguments/",
        )
    assert payload["data"] is None
    assert [json_str(error, "message") for error in json_list(payload, "errors")] == [
        "city ordering denied",
    ]


def _criteria_schema() -> DjangoSchema:
    class CriteriaShelfOrder(OrderSet):
        class Meta:
            model = models.Shelf
            fields = ["code"]

    class CriteriaBranchOrder(OrderSet):
        shelves = RelatedOrder(CriteriaShelfOrder, field_name="shelves")

        class Meta:
            model = models.Branch
            fields = ["name", "shelves__code"]

    class CriteriaBranchOutput(DjangoType):
        class Meta:
            model = models.Branch
            fields = ("name",)

    @strawberry.type
    class Query:
        def _rows(
            self,
            info: strawberry.Info[object, object],
            by: strawberry.scalars.JSON,
        ) -> QuerySet[models.Branch]:
            # The client names each order field and its direction; the resolver reads
            # the direction text as an ``Ordering`` member.
            criteria = {key: Ordering[json_str(by, key)] for key in json_object(by)}
            return CriteriaBranchOrder.apply_sync(
                criteria,
                models.Branch.objects.order_by("pk"),
                info,
            )

        rows: QuerySet[models.Branch] = strawberry.field(
            resolver=_rows,
            graphql_type=list[CriteriaBranchOutput],
        )

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config(), error_policy={"enabled": False})


def _post_criteria(by: JSONObject) -> JSONObject:
    return _MOUNT.payload(
        _criteria_schema(),
        "query($by: JSON!) { rows(by: $by) { name } }",
        {"by": by},
    )


@pytest.mark.django_db
def test_assembled_json_criteria_naming_an_order_field_order_the_rows() -> None:
    """Criteria naming a declared order field order the rows by it."""
    models.Branch.objects.create(name="Alpha")
    models.Branch.objects.create(name="Beta")
    assert _post_criteria({"name": "DESC"}) == {
        "data": {"rows": [{"name": "Beta"}, {"name": "Alpha"}]},
    }


@pytest.mark.django_db
def test_assembled_json_criteria_naming_a_path_members_input_name_order_the_rows() -> None:
    """A declared ``shelves__code`` member is keyed by its input name ``shelves_code``.

    ``Beta``'s shelf code sorts before ``Alpha``'s, so the rows reverse the name order.
    """
    for name, code in (("Alpha", "Z-1"), ("Beta", "A-1")):
        branch = models.Branch.objects.create(name=name)
        models.Shelf.objects.create(code=code, topic="Fiction", branch=branch)
    assert _post_criteria({"shelves_code": "ASC"}) == {
        "data": {"rows": [{"name": "Beta"}, {"name": "Alpha"}]},
    }


def _not_an_order_field(key: str) -> str:
    return (
        f"OrderSet _criteria_schema.<locals>.CriteriaBranchOrder: {key!r} is not an "
        "order input field; it would apply nothing."
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("by", "message"),
    [
        ({"nmae": "DESC"}, _not_an_order_field("nmae")),
        ({"shelvesCode": "ASC"}, _not_an_order_field("shelvesCode")),
        ({"shelves__code": "ASC"}, _not_an_order_field("shelves__code")),
        (
            {"shelves": "ASC"},
            "Order input must be a dict or dataclass value, or a list of them; received Ordering.",
        ),
    ],
    ids=[
        "unknown-key",
        "graphql-name",
        "django-path",
        "direction-for-a-branch",
    ],
)
def test_assembled_json_criteria_that_order_nothing_are_refused(
    by: JSONObject,
    message: str,
) -> None:
    """A key naming no order input field, or a direction given to a branch, is refused.

    Either would order nothing; the request answers the refusal and no rows.
    """
    models.Branch.objects.create(name="Alpha")
    payload = _post_criteria(by)
    assert payload["data"] is None
    assert [json_str(error, "message") for error in json_list(payload, "errors")] == [message]


# ---------------------------------------------------------------------------
# The sequence of one apply
# ---------------------------------------------------------------------------


_ENTRIES = pytest.mark.parametrize("entry", ["sync", "async"])


async def _async_payload(query: str) -> JSONObject:
    result = await AsyncTestClient(path="/graphql-order-arguments-async/").query(
        query,
        assert_no_errors=False,
    )
    assert result.response.status_code == 200
    return response_json(result.response)


def _post_to(entry: str, schema: DjangoSchema, query: str) -> JSONObject:
    """POST ``query`` to the route that orders through ``apply_<entry>``."""
    if entry == "sync":
        return _MOUNT.payload(schema, query)
    with _MOUNT.serving(schema):
        return asyncio.run(_async_payload(query))


def _messages(payload: JSONObject) -> list[str]:
    return [json_str(error, "message") for error in json_list(payload, "errors")]


def _hiding_type(
    model: type[models.Branch | models.Shelf | models.Genre | models.Patron],
    calls: list[str],
    *,
    is_async: bool = False,
    **hidden: str,
) -> type[DjangoType]:
    """Register a type over ``model`` whose hook records its run and hides the ``hidden`` rows."""

    def get_queryset(
        _cls: type[DjangoType],
        queryset: QuerySet[Model],
        _info: object,
        **_kwargs: object,
    ) -> QuerySet[Model]:
        calls.append(model.__name__)
        return queryset.exclude(**hidden)

    async def async_get_queryset(
        cls: type[DjangoType],
        queryset: QuerySet[Model],
        info: object,
        **kwargs: object,
    ) -> QuerySet[Model]:
        return get_queryset(cls, queryset, info, **kwargs)

    return type(
        f"Hiding{model.__name__}Output",
        (DjangoType,),
        {
            "Meta": type("Meta", (), {"model": model, "fields": tuple(hidden)}),
            "get_queryset": (
                classmethod(async_get_queryset) if is_async else classmethod(get_queryset)
            ),
        },
    )


def _listed_schema(orderset: type[OrderSet], model: type[Model], field: str) -> DjangoSchema:
    """Serve ``rows``, a list field over ``model`` ordered by ``orderset``, last ``field`` first."""
    meta = {"model": model, "fields": (field,), "orderset_class": orderset}
    output = type("ListedOutput", (DjangoType,), {"Meta": type("Meta", (), meta)})

    def source(_root: object, _info: object) -> QuerySet[Model]:
        return model._default_manager.order_by(f"-{field}")

    query = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"rows": list[output]},
                "rows": DjangoListField(output, resolver=source),
            },
        ),
    )
    finalize_django_types()
    return DjangoSchema(query=query, config=strawberry_config(), error_policy={"enabled": False})


def _answering_order(terms: list[tuple[str, Ordering | None]]) -> type[OrderSet]:
    """A book order set whose ``get_flat_orders`` answers ``terms`` for any input."""

    class AnsweringBookOrder(OrderSet):
        class Meta:
            model = models.Book
            fields = ["title"]

        @classmethod
        @override
        def get_flat_orders(
            cls,
            order_data: list[tuple[str, Ordering | None]],
        ) -> list[tuple[str, Ordering | None]]:
            return terms

    return AnsweringBookOrder


def _applied_schema(
    entry: str,
    orderset: type[OrderSet],
    criteria: Mapping[str, object] | list[Mapping[str, object]],
) -> DjangoSchema:
    """Serve ``rows``: every book, ordered by ``criteria`` a resolver hands ``apply_<entry>``."""

    class AppliedBookOutput(DjangoType):
        class Meta:
            model = models.Book
            fields = ("title",)

    def order_rows(info: strawberry.Info[object, object]) -> QuerySet[models.Book]:
        return orderset.apply_sync(criteria, models.Book.objects.all(), info)

    async def order_rows_async(
        info: strawberry.Info[object, object],
    ) -> list[models.Book]:
        ordered = await orderset.apply_async(criteria, models.Book.objects.all(), info)
        return await sync_to_async(list)(ordered)

    @strawberry.type
    class Query:
        rows: QuerySet[models.Book] | Awaitable[list[models.Book]] = strawberry.field(
            resolver=order_rows_async if entry == "async" else order_rows,
            graphql_type=list[AppliedBookOutput],
        )

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config(), error_policy={"enabled": False})


def _seed_hidden_and_open_books() -> None:
    """Two books on shelves ``a`` (topic ``secret``) and ``b``, named for what a viewer sees."""
    branch = models.Branch.objects.create(name="Main")
    for title, code, topic in (("on-hidden", "a", "secret"), ("on-open", "b", "open")):
        shelf = models.Shelf.objects.create(code=code, topic=topic, branch=branch)
        _ = models.Book.objects.create(title=title, shelf=shelf)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("entry", "is_async"),
    [("sync", False), ("async", False), ("async", True)],
    ids=["sync", "async", "async-only-hook"],
)
def test_a_hiding_types_hook_runs_once_however_many_terms_cross_it(
    entry: str,
    *,
    is_async: bool,
) -> None:
    """A nested and a flat term over one shelf share its type's rows, derived once.

    The hidden shelf's code sorts first, so its book comes last only as a missing value.
    """
    _seed_hidden_and_open_books()
    calls: list[str] = []
    _ = _hiding_type(models.Shelf, calls, is_async=is_async, topic="secret")

    class CrossingShelfOrder(OrderSet):
        class Meta:
            model = models.Shelf
            fields = ["code"]

    class CrossingBookOrder(OrderSet):
        shelf = RelatedOrder(CrossingShelfOrder, field_name="shelf")

        class Meta:
            model = models.Book
            fields = ["shelf__code"]

    payload = _post_to(
        entry,
        _listed_schema(CrossingBookOrder, models.Book, "title"),
        "{ rows(orderBy: [{shelf: {code: ASC_NULLS_LAST}}, {shelfCode: DESC}]) { title } }",
    )
    assert payload == {"data": {"rows": [{"title": "on-open"}, {"title": "on-hidden"}]}}
    assert calls == ["Shelf"]


@pytest.mark.django_db(transaction=True)
@_ENTRIES
def test_a_hidden_row_mid_path_hides_the_visible_row_past_it(entry: str) -> None:
    """Both books stand in one visible branch; the hidden shelf's book still orders as without one."""
    _seed_hidden_and_open_books()
    calls: list[str] = []
    _ = _hiding_type(models.Shelf, calls, topic="secret")
    _ = _hiding_type(models.Branch, calls, name="elsewhere")

    class BranchedBookOrder(OrderSet):
        class Meta:
            model = models.Book
            fields = ["title", "shelf__branch__name"]

    payload = _post_to(
        entry,
        _listed_schema(BranchedBookOrder, models.Book, "title"),
        "{ rows(orderBy: [{shelfBranchName: ASC_NULLS_LAST}, {title: ASC}]) { title } }",
    )
    assert payload == {"data": {"rows": [{"title": "on-open"}, {"title": "on-hidden"}]}}
    assert calls == ["Shelf", "Branch"]


@pytest.mark.django_db(transaction=True)
@_ENTRIES
def test_every_path_is_checked_before_a_hook_runs(entry: str) -> None:
    """A path that resolves nowhere is refused though an earlier term crosses a hiding type."""
    calls: list[str] = []
    _ = _hiding_type(models.Shelf, calls, topic="secret")
    orderset = _answering_order([("shelf__code", Ordering.ASC), ("nope", Ordering.ASC)])
    payload = _post_to(
        entry,
        _listed_schema(orderset, models.Book, "title"),
        "{ rows(orderBy: [{title: ASC}]) { title } }",
    )
    assert payload["data"] is None
    assert _messages(payload) == [
        (
            "OrderSet _answering_order.<locals>.AnsweringBookOrder received invalid order path "
            "'nope' for model Book: Cannot classify path 'nope' on model library.Book: segment "
            "'nope' is not a traversable model-field relation."
        ),
    ]
    assert calls == []


@pytest.mark.django_db(transaction=True)
@_ENTRIES
def test_a_target_its_hop_cannot_scope_by_is_refused_after_the_earlier_terms_hook(
    entry: str,
) -> None:
    """The shelf branch answers for a desk profile type; the genre term before it has been read."""
    calls: list[str] = []
    _ = _hiding_type(models.Genre, calls, name="secret")

    class DeskOrder(OrderSet):
        class Meta:
            model = models.DeskProfile
            fields = ["code"]

    class LateMismatchOrder(OrderSet):
        shelf = RelatedOrder(DeskOrder, field_name="shelf")

        class Meta:
            model = models.Book
            fields = ["genres__name"]

    _ = type(
        "DeskProfileOutput",
        (DjangoType,),
        {
            "Meta": type(
                "Meta",
                (),
                {"model": models.DeskProfile, "fields": ("code",), "orderset_class": DeskOrder},
            ),
        },
    )
    schema = _applied_schema(
        entry,
        LateMismatchOrder,
        [{"genres_name": Ordering.ASC}, {"shelf": {"code": Ordering.ASC}}],
    )
    payload = _post_to(entry, schema, "{ rows { title } }")
    assert payload["data"] is None
    (message,) = _messages(payload)
    assert "must be bound to a type of Shelf, a proxy of it" in message
    assert calls == ["Genre"]


@pytest.mark.django_db(transaction=True)
@_ENTRIES
@pytest.mark.parametrize(
    ("terms", "titles"),
    [
        ([("nope", None), ("title", Ordering.ASC)], ["Alpha", "Beta"]),
        ([("title", None)], ["Beta", "Alpha"]),
    ],
    ids=["beside-a-term", "alone"],
)
def test_a_term_without_a_direction_is_dropped_with_its_path_unread(
    entry: str,
    terms: list[tuple[str, Ordering | None]],
    titles: list[str],
) -> None:
    """Even a path no model field spells is no fault, and with no term left the rows keep their order."""
    shelf = models.Shelf.objects.create(code="a", branch=models.Branch.objects.create(name="A"))
    for title in ("Alpha", "Beta"):
        _ = models.Book.objects.create(title=title, shelf=shelf)
    payload = _post_to(
        entry,
        _listed_schema(_answering_order(terms), models.Book, "title"),
        "{ rows(orderBy: [{title: DESC}]) { title } }",
    )
    assert payload == {"data": {"rows": [{"title": title} for title in titles]}}


@pytest.mark.django_db(transaction=True)
@_ENTRIES
def test_a_gate_answers_before_the_assembled_keys_are_judged(entry: str) -> None:
    """Criteria naming a denied field and no field at all answer the denial, not the bad key."""

    class DeniedTitleOrder(OrderSet):
        class Meta:
            model = models.Book
            fields = ["title"]

        def check_title_permission(self, _request: object) -> None:
            raise GraphQLError("title ordering denied")

    schema = _applied_schema(
        entry,
        DeniedTitleOrder,
        {"title": Ordering.ASC, "nope": Ordering.ASC},
    )
    payload = _post_to(entry, schema, "{ rows { title } }")
    assert payload["data"] is None
    assert _messages(payload) == ["title ordering denied"]


@pytest.mark.django_db(transaction=True)
@_ENTRIES
def test_a_pk_term_over_a_relation_keyed_model_reads_the_visible_related_rows(entry: str) -> None:
    """``pk`` on a profile is its patron, so a hidden patron's profile orders as a missing one's.

    The hidden patron's key is the greatest, so descending would lead with it.
    """
    calls: list[str] = []
    _ = _hiding_type(models.Patron, calls, name="secret")
    for name, code in (("Ada", "1"), ("Bo", "2"), ("secret", "3")):
        patron = models.Patron.objects.create(name=name)
        _ = models.PatronProfile.objects.create(patron=patron, postal_code=code)

    class ProfileKeyOrder(OrderSet):
        class Meta:
            model = models.PatronProfile
            fields = ["pk"]

    payload = _post_to(
        entry,
        _listed_schema(ProfileKeyOrder, models.PatronProfile, "postal_code"),
        "{ rows(orderBy: [{pk: DESC_NULLS_LAST}]) { postalCode } }",
    )
    assert payload == {
        "data": {"rows": [{"postalCode": "2"}, {"postalCode": "1"}, {"postalCode": "3"}]},
    }
    assert calls == ["Patron"]


@pytest.mark.django_db(transaction=True)
@_ENTRIES
def test_a_path_that_is_also_a_branch_naming_a_column_reads_the_visible_related_rows(
    entry: str,
) -> None:
    """Only finalize refuses a branch over a column, so an unwired set's own path meets one.

    The branch ends on no relation and scopes none; the shelf before it still answers for its
    type, so the hidden shelf's book comes last though its code sorts first.
    """
    _seed_hidden_and_open_books()
    calls: list[str] = []
    _ = _hiding_type(models.Shelf, calls, topic="secret")

    class ColumnBranchOrder(OrderSet):
        coded = RelatedOrder(None, field_name="shelf__code")

        class Meta:
            model = models.Book
            fields = ["shelf__code"]

    schema = _applied_schema(entry, ColumnBranchOrder, {"shelf_code": Ordering.ASC_NULLS_LAST})
    assert _post_to(entry, schema, "{ rows { title } }") == {
        "data": {"rows": [{"title": "on-open"}, {"title": "on-hidden"}]},
    }
    assert calls == ["Shelf"]
