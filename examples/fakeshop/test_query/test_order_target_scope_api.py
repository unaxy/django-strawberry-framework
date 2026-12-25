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
continuing the hop down the parent links. A flat term naming a declared relation itself, or
spelling those parent links out, fires the gates its nested twin fires; where the target is a
multi-table child, a term naming the relation fires the gate of every name the child holds its
key under. A term naming the related key by its column (``shelf_id``) or as ``pk`` fires the
key's own gate, and one naming a relation whose target is keyed by another relation fires the
gates of the key that relation holds.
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
from graphql import GraphQLError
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


def _denied(_self: object, _request: object) -> None:
    raise GraphQLError("Ordering by this column is not allowed.")


def _gated_key_schema() -> DjangoSchema:
    """Serve books and tickets whose flat order terms reach a column its target set denies.

    ``shelf__branch`` names the ``branch`` relation itself, its nested twin the branch's
    ``id``. ``SelfServeDesk`` descends from the ``Venue`` that ``venue`` reaches, so
    ``venue__lendingdesk__selfservedesk__kiosk_code`` is ``desk: {kioskCode}`` spelled out;
    ``DeskOrder`` declares its model and ``ModellessDeskOrder`` takes the one it is served for.
    """

    class BranchOrder(OrderSet):
        check_id_permission = _denied

        class Meta:
            model = models.Branch
            fields = ["id", "name"]

    class ShelfOrder(OrderSet):
        branch = RelatedOrder(BranchOrder)

        class Meta:
            model = models.Shelf
            fields = ["code"]

    class BookOrder(OrderSet):
        shelf = RelatedOrder(ShelfOrder)

        class Meta:
            model = models.Book
            fields = ["title", "shelf__branch"]

    class DeskOrder(OrderSet):
        check_kiosk_code_permission = _denied

        class Meta:
            model = models.SelfServeDesk
            fields = ["kiosk_code", "name"]

    class ModellessDeskOrder(OrderSet):
        check_kiosk_code_permission = _denied

        class Meta:
            fields = ["kiosk_code", "name"]

    class TicketOrder(OrderSet):
        desk = RelatedOrder(DeskOrder, field_name="venue")

        class Meta:
            model = models.RepairTicket
            fields = [
                "venue__lendingdesk__selfservedesk__kiosk_code",
                "venue__lendingdesk__selfservedesk__name",
            ]

    class ModellessTicketOrder(OrderSet):
        desk = RelatedOrder(ModellessDeskOrder, field_name="venue")

        class Meta:
            model = models.RepairTicket
            fields = [
                "venue__lendingdesk__selfservedesk__kiosk_code",
                "venue__lendingdesk__selfservedesk__name",
            ]

    class GatedBook(DjangoType):
        class Meta:
            model = models.Book
            fields = ("title",)
            orderset_class = BookOrder

    class GatedTicket(DjangoType):
        class Meta:
            model = models.RepairTicket
            fields = ("code",)
            primary = True
            orderset_class = TicketOrder

    class ModellessGatedTicket(DjangoType):
        class Meta:
            model = models.RepairTicket
            fields = ("code",)
            orderset_class = ModellessTicketOrder

    class ModellessDesk(DjangoType):
        class Meta:
            model = models.SelfServeDesk
            fields = ("kiosk_code",)
            orderset_class = ModellessDeskOrder

    @strawberry.type
    class Query:
        books: list[GatedBook] = DjangoListField(GatedBook)
        tickets: list[GatedTicket] = DjangoListField(GatedTicket)
        modelless_tickets: list[ModellessGatedTicket] = DjangoListField(ModellessGatedTicket)

    finalize_django_types()
    return DjangoSchema(query=Query, types=[ModellessDesk], config=strawberry_config())


_DESK_LINKS = "venueLendingdeskSelfservedesk"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "selection",
    [
        pytest.param("books(orderBy: [{ shelfBranch: ASC }]) { title }", id="relation-key"),
        pytest.param(
            "books(orderBy: [{ shelf: { branch: { id: ASC } } }]) { title }",
            id="relation-key-nested",
        ),
        pytest.param(
            f"tickets(orderBy: [{{ {_DESK_LINKS}KioskCode: ASC }}]) {{ code }}",
            id="parent-links",
        ),
        pytest.param(
            "tickets(orderBy: [{ desk: { kioskCode: ASC } }]) { code }",
            id="parent-links-nested",
        ),
        pytest.param(
            f"modellessTickets(orderBy: [{{ {_DESK_LINKS}KioskCode: ASC }}]) {{ code }}",
            id="parent-links-into-a-model-less-set",
        ),
        pytest.param(
            "modellessTickets(orderBy: [{ desk: { kioskCode: ASC } }]) { code }",
            id="parent-links-into-a-model-less-set-nested",
        ),
    ],
)
def test_a_flat_term_fires_the_target_gate_its_nested_twin_fires(selection: str) -> None:
    """A column ``check_<field>_permission`` denies is denied under both spellings."""
    payload = _post(_gated_key_schema(), f"{{ {selection} }}")
    assert payload["data"] is None
    assert [json_str(error, "message") for error in json_list(payload, "errors")] == [
        "Ordering by this column is not allowed.",
    ]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "term",
    [f"{_DESK_LINKS}Name: ASC", "desk: { name: ASC }"],
    ids=["spelled-out", "nested"],
)
@pytest.mark.parametrize("root", ["tickets", "modellessTickets"])
def test_a_term_spelling_the_parent_links_orders_as_its_nested_twin(root: str, term: str) -> None:
    """The spelled-out path crosses three joins for one declared hop, and orders by its column."""
    for code, name in (("first", "Zulu"), ("second", "Alpha")):
        desk = models.SelfServeDesk.objects.create(name=name, kiosk_code=code)
        _ = models.RepairTicket.objects.create(code=code, venue=desk)
    assert _post(_gated_key_schema(), f"{{ {root}(orderBy: [{{ {term} }}]) {{ code }} }}") == {
        "data": {root: [{"code": "second"}, {"code": "first"}]},
    }


def _gated_child_key_schema(gated: str) -> DjangoSchema:
    """Serve faults whose flat ``kiosk`` term reaches a multi-table child denying ``gated``."""

    class KioskOrder(OrderSet):
        class Meta:
            model = models.SelfServeDesk
            fields = [
                "id",
                "venue_ptr",
                "lendingdesk_ptr",
                "kiosk_code",
            ]

    setattr(KioskOrder, f"check_{gated}_permission", _denied)

    class FaultOrder(OrderSet):
        desk = RelatedOrder(KioskOrder, field_name="kiosk")

        class Meta:
            model = models.KioskFault
            fields = ["kiosk"]

    class FaultOutput(DjangoType):
        class Meta:
            model = models.KioskFault
            fields = ("note",)
            orderset_class = FaultOrder

    @strawberry.type
    class Query:
        faults: list[FaultOutput] = DjangoListField(FaultOutput)

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("gated", "nested"),
    [("id", "id"), ("venue_ptr", "venuePtr"), ("lendingdesk_ptr", "lendingdeskPtr")],
    ids=["root-key", "grandparent-link", "parent-link"],
)
def test_a_term_naming_a_relation_into_a_multi_table_child_fires_every_key_gate(
    gated: str,
    nested: str,
) -> None:
    """``kiosk`` orders by the key the child holds under three names, so each one's gate denies it."""
    schema = _gated_child_key_schema(gated)
    refused = [
        _post(schema, f"{{ faults(orderBy: [{{ {term} }}]) {{ note }} }}")
        for term in ("kiosk: ASC", f"desk: {{ {nested}: ASC }}")
    ]
    assert [payload["data"] for payload in refused] == [None, None]
    assert [
        json_str(error, "message") for payload in refused for error in json_list(payload, "errors")
    ] == ["Ordering by this column is not allowed."] * 2


@pytest.mark.django_db
def test_a_term_naming_a_relation_into_a_multi_table_child_orders_by_its_key() -> None:
    """A gate on a column that is not the key leaves the flat term served, in key order."""
    first = models.SelfServeDesk.objects.create(name="first", kiosk_code="k1")
    second = models.SelfServeDesk.objects.create(name="second", kiosk_code="k2")
    for kiosk, note in ((second, "late"), (first, "early")):
        _ = models.KioskFault.objects.create(kiosk=kiosk, note=note)
    schema = _gated_child_key_schema("kiosk_code")
    assert _post(schema, "{ faults(orderBy: [{ kiosk: ASC }]) { note } }") == {
        "data": {"faults": [{"note": "early"}, {"note": "late"}]},
    }


def _gated_key_alias_schema(gated: str) -> DjangoSchema:
    """Serve books ordered by their shelf's key under Django's other names for it."""

    class ShelfOrder(OrderSet):
        class Meta:
            model = models.Shelf
            fields = ["id", "pk", "code"]

    setattr(ShelfOrder, f"check_{gated}_permission", _denied)

    class BookOrder(OrderSet):
        shelf = RelatedOrder(ShelfOrder)

        class Meta:
            model = models.Book
            fields = ["shelf_id", "shelf__pk"]

    class KeyedBook(DjangoType):
        class Meta:
            model = models.Book
            fields = ("title",)
            orderset_class = BookOrder

    @strawberry.type
    class Query:
        books: list[KeyedBook] = DjangoListField(KeyedBook)

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


_KEY_TERMS = (
    "shelfId: ASC",
    "shelfPk: ASC",
    "shelf: { pk: ASC }",
    "shelf: { id: ASC }",
)


@pytest.mark.django_db
@pytest.mark.parametrize("term", _KEY_TERMS)
def test_a_term_spelling_the_key_another_way_fires_the_key_gate(term: str) -> None:
    """``shelf_id`` and ``shelf__pk`` order by ``Shelf.id``, so ``check_id_permission`` denies them."""
    payload = _post(
        _gated_key_alias_schema("id"),
        f"{{ books(orderBy: [{{ {term} }}]) {{ title }} }}",
    )
    assert payload["data"] is None
    assert [json_str(error, "message") for error in json_list(payload, "errors")] == [
        "Ordering by this column is not allowed.",
    ]


@pytest.mark.django_db
@pytest.mark.parametrize("term", _KEY_TERMS)
def test_a_term_spelling_the_key_another_way_orders_by_it(term: str) -> None:
    """A gate on ``code`` does not name the key, so each spelling orders by it."""
    branch = models.Branch.objects.create(name="Main")
    first, second = (models.Shelf.objects.create(code=code, branch=branch) for code in ("a", "b"))
    for shelf, title in ((second, "late"), (first, "early")):
        _ = models.Book.objects.create(title=title, shelf=shelf)
    payload = _post(
        _gated_key_alias_schema("code"),
        f"{{ books(orderBy: [{{ {term} }}]) {{ title }} }}",
    )
    assert payload == {"data": {"books": [{"title": "early"}, {"title": "late"}]}}


def _gated_key_chain_schema(gated: str) -> DjangoSchema:
    """Serve annotations ordered by a profile, itself keyed by the patron denying ``gated``."""

    class PatronOrder(OrderSet):
        class Meta:
            model = models.Patron
            fields = ["id", "name"]

    setattr(PatronOrder, f"check_{gated}_permission", _denied)

    class ProfileOrder(OrderSet):
        owner = RelatedOrder(PatronOrder, field_name="patron")

        class Meta:
            model = models.PatronProfile
            fields = ["postal_code"]

    class AnnotationOrder(OrderSet):
        page = RelatedOrder(ProfileOrder, field_name="profile")

        class Meta:
            model = models.Annotation
            fields = ["profile", "profile__pk"]

    class KeyedAnnotation(DjangoType):
        class Meta:
            model = models.Annotation
            fields = ("body",)
            orderset_class = AnnotationOrder

    @strawberry.type
    class Query:
        annotations: list[KeyedAnnotation] = DjangoListField(KeyedAnnotation)

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


_KEY_CHAIN_TERMS = ("profile: ASC", "profilePk: ASC", "page: { owner: { id: ASC } }")


@pytest.mark.django_db
@pytest.mark.parametrize("term", _KEY_CHAIN_TERMS)
def test_a_term_naming_a_key_that_is_a_relation_fires_the_gate_behind_it(term: str) -> None:
    """A profile's key is ``Patron.id``, so the patron set's ``check_id_permission`` denies each term."""
    payload = _post(
        _gated_key_chain_schema("id"),
        f"{{ annotations(orderBy: [{{ {term} }}]) {{ body }} }}",
    )
    assert payload["data"] is None
    assert [json_str(error, "message") for error in json_list(payload, "errors")] == [
        "Ordering by this column is not allowed.",
    ]


@pytest.mark.django_db
@pytest.mark.parametrize("term", _KEY_CHAIN_TERMS)
def test_a_term_naming_a_key_that_is_a_relation_orders_by_it(term: str) -> None:
    """A gate on the patron's ``name`` does not name the key, so each spelling orders by it."""
    first, second = (
        models.PatronProfile.objects.create(patron=models.Patron.objects.create(name=name))
        for name in ("Ada", "Bo")
    )
    for profile, body in ((second, "late"), (first, "early")):
        _ = models.Annotation.objects.create(profile=profile, body=body)
    payload = _post(
        _gated_key_chain_schema("name"),
        f"{{ annotations(orderBy: [{{ {term} }}]) {{ body }} }}",
    )
    assert payload == {"data": {"annotations": [{"body": "early"}, {"body": "late"}]}}
