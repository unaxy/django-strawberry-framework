"""Unbound consumer ordering uses the queryset model to preserve one row per root.

Ordinary resolver arguments select a public Ordering value and call OrderSet.apply_sync.
The model-less and conflicting-Meta sets remain unbound to the native output type, as in
their programmatic use; no generated input factory or private owner assignment changes
their metadata before the request. A model-less related-only set wired as a type's
``Meta.orderset_class`` serves ``orderBy`` on a ``DjangoListField`` the same way, and so
does a ``RelatedOrder`` whose attribute name is its multi-hop relation path: its flattened
input field orders by its target set's terms and fires that set's gates.
"""

import pytest
import strawberry
from apps.library import models
from django.db import connection
from django.db.models import QuerySet
from django.test.utils import CaptureQueriesContext
from graphql import GraphQLError
from graphql_client import JSONObject, SchemaMount, graphql_payload, json_list, json_str

from django_strawberry_framework import (
    DjangoListField,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.orders import Ordering, OrderSet, RelatedOrder

pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = SchemaMount(__name__, "graphql-order-arguments/")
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
    assert len(captured.captured_queries) == 1, captured.captured_queries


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
