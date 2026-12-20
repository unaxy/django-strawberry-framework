"""A declared order hop is scoped by its target set's bound type only where its rows are the reached rows.

Ordinary resolvers call ``OrderSet.apply_sync`` on sets no type is wired to, so no
finalize audit reads them: a ``RelatedOrder`` whose target set is bound to a type of a
model the relation does not reach is refused when a term crosses it, naming the
declaration, whether the set declares that model or no model at all, and one whose
``field_name`` names a column is refused naming the path. A target bound to a
multi-table-inheritance parent or child of the reached model, keyed by the same column,
scopes the hop: a related row its type hides from the anonymous actor orders its parent
as a missing one, and staff sees it. An explicit empty ``field_name`` is refused at apply
naming the path, and an omitted one orders through the relation the declaration is named
for. A wired set's hop whose target set is keyed on a multi-table-inheritance descendant
of the reached model builds and orders through a relation only that descendant declares,
continuing the hop down the parent links.
"""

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
from graphql_client import JSONObject, SchemaMount, graphql_payload, json_list, json_str
from strawberry.types import Info
from typing_extensions import override

from django_strawberry_framework import (
    DjangoListField,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.orders import Ordering, OrderSet, RelatedOrder

pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = SchemaMount(__name__, "graphql-order-target-scope/")
urlpatterns = _MOUNT.urlpatterns


def _user_is_staff(info: object) -> bool:
    """Unwrap ``info.context`` -> request -> user and report ``is_staff``."""
    context = getattr(info, "context", None)
    request = getattr(context, "request", None) or context
    user = getattr(request, "user", None)
    return isinstance(user, AbstractUser) and user.is_staff


def _schema() -> DjangoSchema:
    class DeskOrder(OrderSet):
        class Meta:
            model = models.DeskProfile
            fields = ["code"]

    class ModellessDeskOrder(OrderSet):
        class Meta:
            fields = ["code"]

    class ShelfDeskOrder(OrderSet):
        shelf = RelatedOrder(DeskOrder, field_name="shelf")

        class Meta:
            model = models.Book
            fields = ["title"]

    class ShelfModellessOrder(OrderSet):
        shelf = RelatedOrder(ModellessDeskOrder, field_name="shelf")

        class Meta:
            model = models.Book
            fields = ["title"]

    class VenueScopeOrder(OrderSet):
        class Meta:
            model = models.Venue
            fields = ["name"]

    class DeskScopeOrder(OrderSet):
        class Meta:
            model = models.LendingDesk
            fields = ["name"]

    class VenueOrder(OrderSet):
        lendingdesk = RelatedOrder(VenueScopeOrder, field_name="lendingdesk")

        class Meta:
            model = models.Venue
            fields = ["name"]

    class TicketOrder(OrderSet):
        venue = RelatedOrder(DeskScopeOrder, field_name="venue")

        class Meta:
            model = models.RepairTicket
            fields = ["code"]

    class TicketColumnOrder(OrderSet):
        venue = RelatedOrder(DeskScopeOrder, field_name="code")

        class Meta:
            model = models.RepairTicket
            fields = ["code"]

    class DeskProfileType(DjangoType):
        class Meta:
            model = models.DeskProfile
            fields = ("code",)
            primary = True
            orderset_class = DeskOrder

    class ModellessDeskProfileType(DjangoType):
        class Meta:
            model = models.DeskProfile
            fields = ("code",)
            primary = False
            orderset_class = ModellessDeskOrder

    class HidingVenueType(DjangoType):
        class Meta:
            model = models.Venue
            fields = ("name",)
            primary = False
            orderset_class = VenueScopeOrder

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[models.Venue],
            info: Info,
            **kwargs: object,
        ) -> QuerySet[models.Venue]:
            return queryset if _user_is_staff(info) else queryset.exclude(name="hidden")

    class HidingLendingDeskType(DjangoType):
        class Meta:
            model = models.LendingDesk
            fields = ("name",)
            orderset_class = DeskScopeOrder

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[models.LendingDesk],
            info: Info,
            **kwargs: object,
        ) -> QuerySet[models.LendingDesk]:
            return queryset if _user_is_staff(info) else queryset.exclude(name="hidden")

    class BookOutput(DjangoType):
        class Meta:
            model = models.Book
            fields = ("title",)

    class VenueOutput(DjangoType):
        class Meta:
            model = models.Venue
            fields = ("name",)
            primary = True

    class TicketOutput(DjangoType):
        class Meta:
            model = models.RepairTicket
            fields = ("code",)

    @strawberry.type
    class Query:
        def _refused_forward(self, info: strawberry.Info[object, object]) -> QuerySet[models.Book]:
            return ShelfDeskOrder.apply_sync(
                [{"shelf": {"code": Ordering.ASC}}],
                models.Book.objects.all(),
                info,
            )

        def _refused_model_less(
            self,
            info: strawberry.Info[object, object],
        ) -> QuerySet[models.Book]:
            return ShelfModellessOrder.apply_sync(
                [{"shelf": {"code": Ordering.ASC}}],
                models.Book.objects.all(),
                info,
            )

        def _venues(self, info: strawberry.Info[object, object]) -> QuerySet[models.Venue]:
            return VenueOrder.apply_sync(
                [{"lendingdesk": {"name": Ordering.ASC_NULLS_LAST}}, {"name": Ordering.ASC}],
                models.Venue.objects.all(),
                info,
            )

        def _tickets(self, info: strawberry.Info[object, object]) -> QuerySet[models.RepairTicket]:
            return TicketOrder.apply_sync(
                [{"venue": {"name": Ordering.ASC_NULLS_LAST}}, {"code": Ordering.ASC}],
                models.RepairTicket.objects.all(),
                info,
            )

        def _refused_column(
            self,
            info: strawberry.Info[object, object],
        ) -> QuerySet[models.RepairTicket]:
            return TicketColumnOrder.apply_sync(
                [{"venue": {"name": Ordering.ASC}}],
                models.RepairTicket.objects.all(),
                info,
            )

        refused_forward: QuerySet[models.Book] = strawberry.field(
            resolver=_refused_forward,
            graphql_type=list[BookOutput],
        )
        refused_model_less: QuerySet[models.Book] = strawberry.field(
            resolver=_refused_model_less,
            graphql_type=list[BookOutput],
        )
        refused_column: QuerySet[models.RepairTicket] = strawberry.field(
            resolver=_refused_column,
            graphql_type=list[TicketOutput],
        )
        venues: QuerySet[models.Venue] = strawberry.field(
            resolver=_venues,
            graphql_type=list[VenueOutput],
        )
        tickets: QuerySet[models.RepairTicket] = strawberry.field(
            resolver=_tickets,
            graphql_type=list[TicketOutput],
        )

    finalize_django_types()
    return DjangoSchema(
        query=Query,
        types=[
            DeskProfileType,
            ModellessDeskProfileType,
            HidingVenueType,
            HidingLendingDeskType,
        ],
        config=strawberry_config(),
        error_policy={"enabled": False},
    )


def _post(schema: DjangoSchema, query: str, client: Client | None = None) -> JSONObject:
    with _MOUNT.serving(schema):
        return graphql_payload(query, client=client, url="/graphql-order-target-scope/")


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("field", "target"),
    [("refusedForward", "DeskOrder"), ("refusedModelLess", "ModellessDeskOrder")],
    ids=["set-declaring-an-unrelated-model", "model-less-set-served-by-an-unrelated-type"],
)
def test_a_direct_order_whose_target_type_is_unrelated_is_refused_naming_the_declaration(
    field: str,
    target: str,
) -> None:
    """``Book.shelf`` ordered through a set bound to a ``DeskProfile`` type is refused.

    The comparison reads the type the target is bound to, so a model-less set served
    by a ``DeskProfile`` type is refused as a set declaring ``DeskProfile`` is.
    """
    create_users(1)
    owner = {"refusedForward": "ShelfDeskOrder", "refusedModelLess": "ShelfModellessOrder"}[field]
    bound = {"refusedForward": "DeskProfileType", "refusedModelLess": "ModellessDeskProfileType"}
    payload = _post(_schema(), f"{{ {field} {{ title }} }}")
    assert payload["data"] is None
    expected = (
        f"OrderSet _schema.<locals>.{owner}: RelatedOrder 'shelf' has field_name 'shelf', which "
        f"reaches Shelf, but its target OrderSet _schema.<locals>.{target} is bound to "
        f"_schema.<locals>.{bound[field]}, whose model is DeskProfile. A RelatedOrder's target "
        "OrderSet must be bound to a type of Shelf, a proxy of it, or a "
        "multi-table-inheritance parent or child of it keyed by the same column."
    )
    assert [json_str(error, "message") for error in json_list(payload, "errors")] == [expected]


@pytest.mark.django_db
def test_a_direct_order_whose_field_name_is_a_column_is_refused_before_any_query() -> None:
    """A ``RelatedOrder`` whose ``field_name`` names a column cannot be joined.

    No finalize audit reads a set no type is wired to, so the term crossing it is refused
    at apply naming the path, and no ticket query runs.
    """
    create_users(1)
    _seed_venues()
    schema = _schema()
    with CaptureQueriesContext(connection) as captured:
        payload = _post(schema, "{ refusedColumn { code } }")
    assert payload["data"] is None
    expected = (
        "OrderSet _schema.<locals>.TicketColumnOrder received invalid order path 'code__name' "
        "for model RepairTicket: Cannot classify path 'code__name' on model "
        "library.RepairTicket: segment 'code' is not a traversable model-field relation."
    )
    assert [json_str(error, "message") for error in json_list(payload, "errors")] == [expected]
    assert not [
        query for query in captured.captured_queries if "library_repairticket" in query["sql"]
    ]


def _seed_venues() -> None:
    plain = models.Venue.objects.create(name="aa-plain")
    hidden = models.LendingDesk.objects.create(name="hidden")
    second = models.LendingDesk.objects.create(name="b")
    first = models.LendingDesk.objects.create(name="a")
    for code, venue in (
        ("c1", plain),
        ("c2", hidden),
        ("c3", second),
        ("c4", first),
    ):
        _ = models.RepairTicket.objects.create(code=code, venue=venue)


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "query",
        "field",
        "key",
        "staff",
        "anonymous",
    ),
    [
        (
            "{ venues { name } }",
            "venues",
            "name",
            [
                "a",
                "b",
                "hidden",
                "aa-plain",
            ],
            [
                "a",
                "b",
                "aa-plain",
                "hidden",
            ],
        ),
        (
            "{ tickets { code } }",
            "tickets",
            "code",
            [
                "c4",
                "c3",
                "c2",
                "c1",
            ],
            [
                "c4",
                "c3",
                "c1",
                "c2",
            ],
        ),
    ],
    ids=["parent-set-across-a-reverse-one-to-one", "child-set-across-a-forward-foreign-key"],
)
def test_a_direct_order_through_an_mti_relative_hides_the_rows_its_type_hides(
    query: str,
    field: str,
    key: str,
    staff: list[str],
    anonymous: list[str],
) -> None:
    """A hidden lending desk orders its venue or ticket as a missing one for the anonymous actor.

    ``Venue.lendingdesk`` is scoped by a ``Venue`` type (the parent of the reached
    ``LendingDesk``), ``RepairTicket.venue`` by a ``LendingDesk`` type (a child of the
    reached ``Venue``: a venue that is no lending desk reads as missing for everyone).
    """
    create_users(1)
    _seed_venues()
    staff_client = Client()
    staff_client.force_login(get_user_model().objects.get(username="staff_1"))
    schema = _schema()
    served = {
        "staff": _post(schema, query, staff_client),
        "anonymous": _post(schema, query, Client()),
    }
    assert served == {
        "staff": {"data": {field: [{key: value} for value in staff]}},
        "anonymous": {"data": {field: [{key: value} for value in anonymous]}},
    }


def _descendant_target_schema(*, wire_middle: bool) -> DjangoSchema:
    """Serve tickets ordered through a ``venue`` hop whose target set is keyed on ``SelfServeDesk``.

    ``MiddleOrder.leaf`` declares ``faults``, a relation ``SelfServeDesk`` carries and the
    reached ``Venue`` does not; ``wire_middle`` binds ``MiddleOrder`` to a type of its own.
    The leaf keeps walking through ``kiosk`` from the descendant-only relation.
    """

    class LeafOrder(OrderSet):
        kiosk = RelatedOrder(None, field_name="kiosk")

        class Meta:
            model = models.KioskFault
            fields = ["note"]

    class MiddleOrder(OrderSet):
        leaf = RelatedOrder(LeafOrder, field_name="faults")

        class Meta:
            model = models.SelfServeDesk
            fields = ["kiosk_code"]

    class OwnerOrder(OrderSet):
        mid = RelatedOrder(MiddleOrder, field_name="venue")

        class Meta:
            model = models.RepairTicket
            fields = ["code"]

    class OwnerType(DjangoType):
        class Meta:
            model = models.RepairTicket
            fields = ("code",)
            orderset_class = OwnerOrder

    types: list[type[DjangoType]] = []
    if wire_middle:

        class MiddleType(DjangoType):
            class Meta:
                model = models.SelfServeDesk
                fields = ("kiosk_code",)
                orderset_class = MiddleOrder

        types.append(MiddleType)

    @strawberry.type
    class Query:
        tickets: list[OwnerType] = DjangoListField(OwnerType)

    finalize_django_types()
    return DjangoSchema(query=Query, types=types, config=strawberry_config())


@pytest.mark.django_db
@pytest.mark.parametrize("wire_middle", [False, True], ids=["middle-unwired", "middle-wired"])
def test_a_relation_only_a_descendant_target_declares_orders_through_the_parent_links(
    *,
    wire_middle: bool,
) -> None:
    """A term through a descendant target's own relation continues ``venue`` down the parent links.

    The schema builds although ``Venue`` lacks ``faults``, and the term orders each ticket
    by its desk's earliest fault note: ``early`` (``a``), ``late`` (``b``, ``z``), and the
    ticket on a venue that is no desk last.
    """
    late = models.SelfServeDesk.objects.create(name="late", kiosk_code="k1")
    early = models.SelfServeDesk.objects.create(name="early", kiosk_code="k2")
    plain = models.Venue.objects.create(name="plain")
    for kiosk, note in ((late, "b"), (late, "z"), (early, "a")):
        _ = models.KioskFault.objects.create(kiosk=kiosk, note=note)
    for code, venue in (("plain", plain), ("late", late), ("early", early)):
        _ = models.RepairTicket.objects.create(code=code, venue=venue)
    payload = _post(
        _descendant_target_schema(wire_middle=wire_middle),
        "{ tickets(orderBy: [{ mid: { leaf: { note: ASC_NULLS_LAST } } }]) { code } }",
    )
    assert payload == {
        "data": {"tickets": [{"code": "early"}, {"code": "late"}, {"code": "plain"}]},
    }


def _declaration_name_schema() -> DjangoSchema:
    """Serve books ordered through ``shelf`` by sets no type is wired to.

    ``EmptyNameOrder.shelf`` spells ``field_name=""``; ``DeclaredNameOrder.shelf`` omits it.
    """

    class ShelfCodeOrder(OrderSet):
        class Meta:
            model = models.Shelf
            fields = ["code"]

    class EmptyNameOrder(OrderSet):
        shelf = RelatedOrder(ShelfCodeOrder, field_name="")

        class Meta:
            model = models.Book
            fields = ["title"]

    class DeclaredNameOrder(OrderSet):
        shelf = RelatedOrder(ShelfCodeOrder)

        class Meta:
            model = models.Book
            fields = ["title"]

    class BookOutput(DjangoType):
        class Meta:
            model = models.Book
            fields = ("title",)

    @strawberry.type
    class Query:
        def _empty_name(self, info: strawberry.Info[object, object]) -> QuerySet[models.Book]:
            return EmptyNameOrder.apply_sync(
                [{"shelf": {"code": Ordering.ASC}}],
                models.Book.objects.all(),
                info,
            )

        def _declared_name(self, info: strawberry.Info[object, object]) -> QuerySet[models.Book]:
            return DeclaredNameOrder.apply_sync(
                [{"shelf": {"code": Ordering.ASC}}],
                models.Book.objects.all(),
                info,
            )

        empty_name: QuerySet[models.Book] = strawberry.field(
            resolver=_empty_name,
            graphql_type=list[BookOutput],
        )
        declared_name: QuerySet[models.Book] = strawberry.field(
            resolver=_declared_name,
            graphql_type=list[BookOutput],
        )

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config(), error_policy={"enabled": False})


def _seed_shelved_books() -> None:
    """``Alpha`` on shelf ``B-2`` and ``Zulu`` on ``A-1``: shelf order reverses title order."""
    branch = models.Branch.objects.create(name="Central", city="Boston")
    for code, title in (("B-2", "Alpha"), ("A-1", "Zulu")):
        shelf = models.Shelf.objects.create(code=code, topic="Fiction", branch=branch)
        _ = models.Book.objects.create(title=title, shelf=shelf)


@pytest.mark.django_db
def test_a_direct_order_whose_field_name_is_empty_is_refused_before_any_query() -> None:
    """An explicit empty ``field_name`` is refused at apply, never read as the declaration name."""
    _seed_shelved_books()
    schema = _declaration_name_schema()
    with CaptureQueriesContext(connection) as captured:
        payload = _post(schema, "{ emptyName { title } }")
    assert payload["data"] is None
    expected = (
        "OrderSet _declaration_name_schema.<locals>.EmptyNameOrder received invalid order path "
        "'__code' for model Book: Cannot classify path '__code' on model library.Book: segment '' "
        "is not a traversable model-field relation."
    )
    assert [json_str(error, "message") for error in json_list(payload, "errors")] == [expected]
    assert not [query for query in captured.captured_queries if "library_book" in query["sql"]]


@pytest.mark.django_db
def test_a_direct_order_whose_field_name_is_omitted_orders_by_the_declaration_name() -> None:
    """An omitted ``field_name`` orders through the relation the declaration is named for."""
    _seed_shelved_books()
    assert _post(_declaration_name_schema(), "{ declaredName { title } }") == {
        "data": {"declaredName": [{"title": "Zulu"}, {"title": "Alpha"}]},
    }
