"""Native HTTP relation filters over ancestor models, child models and admitted querysets.

Each consumer declares its RelatedFilter and applies a
public JSON argument to an explicit ordered root queryset. Plain output types
and an unfiltered sibling retain every root; target-type visibility and the
declaration's queryset constrain only the relation being filtered. A
declaration's queryset bounds only the paths whose walk crosses that
declaration: a dotted key on a set declaring no such branch, reaching the same
relation, answers for its hops' target types alone. Shipped filters do not
declare these ancestor/descendant target-set mismatches or the forward
nonnullable Shelf admission boundary. A flat key into a multi-table child fires the gate of
every name that child holds its key under, as the nested key filter does. A key named by its
column (``shelf_id``) or as ``pk`` walks the declared branch: its gates and its queryset. A key
whose target is keyed by another relation fires the gates of the key that relation holds.
"""

from collections.abc import Sequence

import pytest
import strawberry
from apps.library import models
from apps.products.services import create_users
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AbstractUser
from django.db import models as django_models
from django.test import Client
from django_filters import BooleanFilter, CharFilter, ModelChoiceFilter, NumberFilter
from graphql import GraphQLError
from graphql_client import (
    JSONObject,
    RecordCompiledSql,
    SchemaMount,
    graphql_payload,
    json_list,
    json_str,
    tables_named,
)
from strawberry import relay
from strawberry.scalars import JSON
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.filters import FilterSet, RelatedFilter
from tests._idioms import root_table_sql

pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = SchemaMount(__name__, "graphql-mti-queryset-boundaries/")
urlpatterns = _MOUNT.urlpatterns


def _schema(query: type[object], targets: Sequence[type[DjangoType]]) -> DjangoSchema:
    finalize_django_types()
    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=query,
        types=targets,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )


def _where(python_path: Sequence[str], value: object) -> JSONObject:
    """Keep the consumer's public FilterSet mapping unchanged across JSON transport."""
    assert python_path
    result: JSONObject = {python_path[-1]: value}
    for name in reversed(python_path[:-1]):
        result = {name: result}
    return result


def _post(
    schema: DjangoSchema,
    where: JSONObject,
    selection: str,
    *,
    extra: str = "",
) -> JSONObject:
    document = (
        "query($where: JSON!) { "
        f"rows(where: $where) {{ {selection} }} allRows {{ {selection} }} {extra} }}"
    )
    with _MOUNT.serving(schema):
        return graphql_payload(
            document,
            variables={"where": where},
            url="/graphql-mti-queryset-boundaries/",
        )


def _active_sql(
    sqls: Sequence[str],
    root_model: type[django_models.Model],
    targets: Sequence[type[django_models.Model]],
    carriers: Sequence[str],
) -> None:
    roots = root_table_sql(sqls, root_model)
    assert len(roots) == 2, sqls
    filtered = [sql for sql in roots if "EXISTS" in sql.upper()]
    assert len(filtered) == 1, roots
    assert all("DISTINCT" not in sql.upper() for sql in roots), roots
    for target in targets:
        assert f'"{target._meta.db_table}"' in filtered[0], filtered
    for column in carriers:
        assert f'"{column}"' in filtered[0], filtered


def _ancestor_schema() -> DjangoSchema:
    class AncestorChild(FilterSet):
        class Meta:
            model = models.Venue
            fields = {"name": ["exact"]}

    class KioskParent(FilterSet):
        branch = RelatedFilter(AncestorChild, field_name="lendingdesk_ptr")

        class Meta:
            model = models.SelfServeDesk
            fields = {"id": ["exact"]}

    class VenueTarget(DjangoType):
        class Meta:
            model = models.Venue
            fields = ("name",)

    class KioskOutput(DjangoType):
        class Meta:
            model = models.SelfServeDesk
            fields = ("name", "kiosk_code")

    @strawberry.type
    class Query:
        def _rows(
            self,
            info: strawberry.Info[object, object],
            where: JSON,
        ) -> django_models.QuerySet[models.SelfServeDesk]:
            return KioskParent.apply_sync(where, models.SelfServeDesk.objects.order_by("pk"), info)

        def _all_rows(self) -> django_models.QuerySet[models.SelfServeDesk]:
            return models.SelfServeDesk.objects.order_by("pk")

        def _all_venues(self) -> django_models.QuerySet[models.Venue]:
            return models.Venue.objects.order_by("pk")

        rows: django_models.QuerySet[models.SelfServeDesk] = strawberry.field(
            resolver=_rows,
            graphql_type=list[KioskOutput],
        )
        all_rows: django_models.QuerySet[models.SelfServeDesk] = strawberry.field(
            resolver=_all_rows,
            graphql_type=list[KioskOutput],
        )
        all_venues: django_models.QuerySet[models.Venue] = strawberry.field(
            resolver=_all_venues,
            graphql_type=list[VenueTarget],
        )

    return _schema(Query, (VenueTarget,))


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("kiosk", [{"name": "kiosk", "kioskCode": "kiosk-code"}], id="kiosk"),
        pytest.param(
            "other kiosk",
            [{"name": "other kiosk", "kioskCode": "other kiosk-code"}],
            id="other-kiosk",
        ),
        pytest.param("plain", [], id="plain-venue"),
    ],
)
@pytest.mark.parametrize(
    "path",
    [
        pytest.param(("branch__name",), id="expanded"),
        pytest.param(("branch", "name"), id="nested"),
    ],
)
def test_parent_link_branch_can_filter_with_its_venue_ancestor_set(
    name: str,
    expected: list[JSONObject],
    path: tuple[str, ...],
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A Venue child set matches each kiosk's inherited name, never an unrelated plain Venue."""
    models.Venue.objects.create(name="plain")
    for label in ("kiosk", "other kiosk"):
        models.SelfServeDesk.objects.create(name=label, kiosk_code=label + "-code")
    schema = _ancestor_schema()
    all_kiosks = [
        {"name": label, "kioskCode": label + "-code"} for label in ("kiosk", "other kiosk")
    ]
    sql = record_compiled_sql()
    assert _post(
        schema,
        _where(path, name),
        "name kioskCode",
        extra="allVenues { name }",
    ) == {
        "data": {
            "rows": expected,
            "allRows": all_kiosks,
            "allVenues": [{"name": label} for label in ("plain", "kiosk", "other kiosk")],
        },
    }
    _active_sql(
        sql,
        models.SelfServeDesk,
        (models.LendingDesk, models.Venue),
        ("lendingdesk_ptr_id", "venue_ptr_id"),
    )


def _descendant_schema(*, include_no_desk: bool) -> DjangoSchema:
    class DeskChild(FilterSet):
        class Meta:
            model = models.LendingDesk
            fields = {"window_count": ["exact"]}

    class TicketParent(FilterSet):
        desk = RelatedFilter(DeskChild, field_name="venue")
        if include_no_desk:
            no_desk = BooleanFilter(field_name="venue", lookup_expr="isnull")

        class Meta:
            model = models.RepairTicket
            fields = {"code": ["exact"]}

    class ScopedDesk(DjangoType):
        class Meta:
            model = models.LendingDesk
            fields = ("name", "window_count")

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: django_models.QuerySet[models.LendingDesk],
            info: strawberry.Info[object, object],
        ) -> django_models.QuerySet[models.LendingDesk]:
            del info
            return queryset.exclude(name__startswith="secret")

    class TicketOutput(DjangoType):
        class Meta:
            model = models.RepairTicket
            fields = ("code",)

    @strawberry.type
    class Query:
        def _rows(
            self,
            info: strawberry.Info[object, object],
            where: JSON,
        ) -> django_models.QuerySet[models.RepairTicket]:
            return TicketParent.apply_sync(where, models.RepairTicket.objects.order_by("pk"), info)

        def _all_rows(self) -> django_models.QuerySet[models.RepairTicket]:
            return models.RepairTicket.objects.order_by("pk")

        rows: django_models.QuerySet[models.RepairTicket] = strawberry.field(
            resolver=_rows,
            graphql_type=list[TicketOutput],
        )
        all_rows: django_models.QuerySet[models.RepairTicket] = strawberry.field(
            resolver=_all_rows,
            graphql_type=list[TicketOutput],
        )

    return _schema(Query, (ScopedDesk,))


def _ticket_world(window_count: int) -> None:
    venues = [
        ("plain", models.Venue.objects.create(name="plain")),
        ("desk", models.LendingDesk.objects.create(name="desk", window_count=window_count)),
        (
            "secret",
            models.LendingDesk.objects.create(name="secret desk", window_count=window_count),
        ),
    ]
    for code, venue in venues:
        models.RepairTicket.objects.create(code=code, venue=venue)


def _tickets(codes: Sequence[str]) -> JSONObject:
    return {
        "data": {
            "rows": [{"code": code} for code in codes],
            "allRows": [{"code": code} for code in ("plain", "desk", "secret")],
        },
    }


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("path", "value", "codes"),
    [
        pytest.param(("desk", "window_count"), 0, ["desk"], id="visible-child"),
        pytest.param(("no_desk",), True, ["plain", "secret"], id="no-visible-child"),
    ],
)
def test_child_model_branch_distinguishes_plain_venues_from_visible_and_hidden_desks(
    path: tuple[str, ...],
    codes: list[str],
    record_compiled_sql: RecordCompiledSql,
    *,
    value: int | bool,
) -> None:
    """A child-set branch correlates a Venue FK with only visible LendingDesk PKs."""
    _ticket_world(0)
    schema = _descendant_schema(include_no_desk=True)
    sql = record_compiled_sql()
    assert _post(schema, _where(path, value), "code") == _tickets(codes)
    _active_sql(
        sql,
        models.RepairTicket,
        (models.LendingDesk, models.Venue),
        ("venue_id", "venue_ptr_id"),
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("path", "value", "codes"),
    [
        (("desk__window_count",), 2, ["desk"]),
        (("desk", "window_count"), 2, ["desk"]),
        (("desk__window_count",), 0, []),
        (("desk", "window_count"), 0, []),
    ],
    ids=[
        "matching-flat",
        "matching-nested",
        "missing-flat",
        "missing-nested",
    ],
)
def test_expanded_child_column_runs_on_the_descendant_model_where_it_resolves(
    path: tuple[str, ...],
    value: int,
    codes: list[str],
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The desk-only column works flat/nested through one correlated EXISTS over the desk rows.

    An absent flat value is
    ``test_an_absent_expanded_child_column_leaves_every_ticket_root_unfiltered``.
    """
    _ticket_world(2)
    schema = _descendant_schema(include_no_desk=False)
    sql = record_compiled_sql()
    assert _post(schema, _where(path, value), "code") == _tickets(codes)
    _active_sql(
        sql,
        models.RepairTicket,
        (models.LendingDesk, models.Venue),
        ("venue_id", "venue_ptr_id"),
    )


@pytest.mark.django_db
def test_an_absent_expanded_child_column_leaves_every_ticket_root_unfiltered(
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A ``null`` flat desk-only value filters nothing and reads neither desk nor venue table.

    Two guards in series hold it, so the row fails only with both removed: the set input
    walk skips a ``null`` field as not supplied
    (``django_strawberry_framework/utils/input_values.py::iter_active_fields``), and a
    supplied walked leaf whose filter returns its rows unchanged constrains nothing
    (``django_strawberry_framework/filters/sets.py::FilterSet._apply_relation_leaf``).
    """
    _ticket_world(2)
    schema = _descendant_schema(include_no_desk=False)
    sql = record_compiled_sql()
    assert _post(schema, _where(("desk__window_count",), None), "code") == _tickets(
        ["plain", "desk", "secret"],
    )
    roots = root_table_sql(sql, models.RepairTicket)
    assert len(roots) == 2, sql
    assert [statement for statement in roots if "EXISTS" in statement.upper()] == [], roots
    assert tables_named(sql, "library_lendingdesk", "library_venue") == [], sql


def _admission_schema() -> DjangoSchema:
    class ShelfChild(FilterSet):
        class Meta:
            model = models.Shelf
            fields = {"topic": ["exact"]}

    class BookParent(FilterSet):
        shelf = RelatedFilter(
            ShelfChild,
            field_name="shelf",
            queryset=models.Shelf.objects.filter(code="kept"),
        )
        no_shelf = BooleanFilter(field_name="shelf", lookup_expr="isnull")
        not_topic = CharFilter(field_name="shelf__topic", exclude=True)

        class Meta:
            model = models.Book
            fields = {"shelf__topic": ["exact"]}

    class ShelfTarget(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("code", "topic")

    class BookOutput(DjangoType):
        class Meta:
            model = models.Book
            fields = ("title",)

    @strawberry.type
    class Query:
        def _rows(
            self,
            info: strawberry.Info[object, object],
            where: JSON,
        ) -> django_models.QuerySet[models.Book]:
            return BookParent.apply_sync(where, models.Book.objects.order_by("pk"), info)

        def _all_rows(self) -> django_models.QuerySet[models.Book]:
            return models.Book.objects.order_by("pk")

        rows: django_models.QuerySet[models.Book] = strawberry.field(
            resolver=_rows,
            graphql_type=list[BookOutput],
        )
        all_rows: django_models.QuerySet[models.Book] = strawberry.field(
            resolver=_all_rows,
            graphql_type=list[BookOutput],
        )

    return _schema(Query, (ShelfTarget,))


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "path",
        "value",
        "titles",
        "columns",
    ),
    [
        (
            ("shelf__topic",),
            "t",
            ["kept"],
            ("shelf_id", "code", "topic"),
        ),
        (
            ("no_shelf",),
            True,
            ["outside"],
            ("shelf_id", "code"),
        ),
        (
            ("not_topic",),
            "t",
            ["outside", "kept-other"],
            ("shelf_id", "code", "topic"),
        ),
    ],
    ids=["matching-admitted", "excluded-is-absent", "exclude-matching-admitted"],
)
def test_declaration_queryset_is_absence_for_a_forward_nonnullable_relation(
    *,
    path: tuple[str, ...],
    value: str | bool,
    titles: list[str],
    columns: tuple[str, ...],
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """An excluded existing Shelf is absent to null/exclude; admitted nonmatches remain distinct."""
    branch = models.Branch.objects.create(name="Admission boundary")
    other_branch = models.Branch.objects.create(name="Other admitted parent")
    kept = models.Shelf.objects.create(branch=branch, code="kept", topic="t")
    outside = models.Shelf.objects.create(branch=branch, code="outside", topic="t")
    kept_other = models.Shelf.objects.create(branch=other_branch, code="kept", topic="other")
    for title, shelf in [("kept", kept), ("outside", outside), ("kept-other", kept_other)]:
        models.Book.objects.create(title=title, shelf=shelf)
    schema = _admission_schema()
    sql = record_compiled_sql()
    assert _post(schema, _where(path, value), "title") == {
        "data": {
            "rows": [{"title": title} for title in titles],
            "allRows": [{"title": title} for title in ("kept", "outside", "kept-other")],
        },
    }
    _active_sql(sql, models.Book, (models.Shelf,), columns)


_PERMANENT = "permanent collection"


def _user_is_staff(info: object) -> bool:
    """Unwrap ``info.context`` -> request -> user and report ``is_staff``."""
    context = getattr(info, "context", None)
    request = getattr(context, "request", None) or context
    user = getattr(request, "user", None)
    return isinstance(user, AbstractUser) and user.is_staff


def _declare_hiding_shelf() -> type[DjangoType]:
    """Register a ``Shelf`` type hiding ``topic="secret"`` shelves from non-staff viewers."""

    class HidingShelf(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("code",)

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: django_models.QuerySet[models.Shelf],
            info: strawberry.Info[object, object],
            **kwargs: object,
        ) -> django_models.QuerySet[models.Shelf]:
            return queryset if _user_is_staff(info) else queryset.exclude(topic="secret")

    return HidingShelf


def _crossing_schema(*, declares_branch: bool) -> DjangoSchema:
    class ShelfLeaf(FilterSet):
        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"]}

    class ScopedBranch(FilterSet):
        shelves = RelatedFilter(
            ShelfLeaf,
            field_name="shelves",
            queryset=models.Shelf.objects.filter(topic=_PERMANENT),
        )

        class Meta:
            model = models.Branch
            fields = {"name": ["exact"]}

    class DeclaringShelfSet(FilterSet):
        branch = RelatedFilter(ScopedBranch, field_name="branch")

        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"], "branch__shelves__topic": ["exact"]}

    class BareShelfSet(FilterSet):
        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"], "branch__shelves__topic": ["exact"]}

    class BranchTarget(DjangoType):
        class Meta:
            model = models.Branch
            fields = ("name",)

    hiding_shelf = _declare_hiding_shelf()
    shelf_set = DeclaringShelfSet if declares_branch else BareShelfSet

    @strawberry.type
    class Query:
        @strawberry.field
        def rows(self, info: strawberry.Info[object, object], where: JSON) -> list[str]:
            shelves = shelf_set.apply_sync(where, models.Shelf.objects.order_by("pk"), info)
            return [shelf.code for shelf in shelves]

    return _schema(Query, (BranchTarget, hiding_shelf))


def _post_codes(schema: DjangoSchema, where: JSONObject, client: Client) -> JSONObject:
    with _MOUNT.serving(schema):
        return graphql_payload(
            "query($where: JSON!) { rows(where: $where) }",
            client=client,
            variables={"where": where},
            url="/graphql-mti-queryset-boundaries/",
        )


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "declares_branch",
        "topic",
        "anonymous",
        "staff",
    ),
    [
        (
            False,
            _PERMANENT,
            ["P1", "G1", "X1"],
            ["P1", "G1", "X1"],
        ),
        (
            False,
            "general",
            [
                "P1",
                "G1",
                "X1",
                "G2",
            ],
            [
                "P1",
                "G1",
                "X1",
                "G2",
            ],
        ),
        (
            False,
            "secret",
            [],
            [
                "P1",
                "G1",
                "X1",
                "X2",
            ],
        ),
        (
            True,
            _PERMANENT,
            ["P1", "G1", "X1"],
            ["P1", "G1", "X1"],
        ),
        (
            True,
            "general",
            [],
            [],
        ),
        (
            True,
            "secret",
            [],
            [],
        ),
    ],
    ids=[
        "undeclared-permanent",
        "undeclared-general",
        "undeclared-secret",
        "declared-permanent",
        "declared-general",
        "declared-secret",
    ],
)
def test_declaration_queryset_bounds_only_a_dotted_key_whose_walk_crosses_it(
    *,
    declares_branch: bool,
    topic: str,
    anonymous: list[str],
    staff: list[str],
) -> None:
    """``branch__shelves__topic`` is bounded by ``ScopedBranch.shelves`` only through ``branch``.

    On a Shelf set declaring ``branch = RelatedFilter(ScopedBranch)`` the key walks
    the declared ``shelves`` hop and matches only shelves inside its ``queryset=``.
    On a Shelf set that declares no ``branch`` the same key crosses no declaration:
    it matches through a shelf outside that queryset, and only the target type's
    ``get_queryset`` applies, so a shelf hidden from the anonymous actor never matches.
    """
    create_users(1)
    branch = models.Branch.objects.create(name="Mixed")
    general = models.Branch.objects.create(name="General only")
    hidden = models.Branch.objects.create(name="Secret only")
    for code, topic_value, owner in [
        ("P1", _PERMANENT, branch),
        ("G1", "general", branch),
        ("X1", "secret", branch),
        ("G2", "general", general),
        ("X2", "secret", hidden),
    ]:
        models.Shelf.objects.create(code=code, topic=topic_value, branch=owner)
    staff_client = Client()
    staff_client.force_login(get_user_model().objects.get(username="staff_1"))
    schema = _crossing_schema(declares_branch=declares_branch)
    where = _where(("branch__shelves__topic",), topic)
    viewers = {"anonymous": Client(), "staff": staff_client}
    assert {name: _post_codes(schema, where, client) for name, client in viewers.items()} == {
        "anonymous": {"data": {"rows": anonymous}},
        "staff": {"data": {"rows": staff}},
    }


def _sliced_branch_schema() -> DjangoSchema:
    """``rows``: a branch connection whose ``shelves`` branch reads the first two shelves."""

    class SlicedShelfLeaf(FilterSet):
        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"]}

    class SlicedBranchSet(FilterSet):
        shelves = RelatedFilter(
            SlicedShelfLeaf,
            field_name="shelves",
            queryset=models.Shelf.objects.order_by("pk")[:2],
        )

        class Meta:
            model = models.Branch
            fields = {"name": ["exact"]}

    class SlicedBranchNode(DjangoType):
        class Meta:
            model = models.Branch
            fields = ("id", "name")
            interfaces = (relay.Node,)
            filterset_class = SlicedBranchSet

    hiding_shelf = _declare_hiding_shelf()

    @strawberry.type
    class Query:
        rows = DjangoConnectionField(SlicedBranchNode)

    return _schema(Query, (hiding_shelf,))


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("code", "anonymous", "staff"),
    [
        pytest.param("S-open", ["Home"], ["Home"], id="inside-visible"),
        pytest.param("S-secret", [], ["Home"], id="inside-hidden"),
        pytest.param("S-secret-only", [], [], id="outside-slice"),
    ],
)
def test_a_sliced_declaration_queryset_admits_only_the_visible_rows_the_slice_holds(
    code: str,
    anonymous: list[str],
    staff: list[str],
) -> None:
    """A served ``filter:`` through a branch whose ``queryset=`` is sliced matches inside the slice.

    The slice holds the first two shelves (``S-open`` and the secret ``S-secret``): a shelf
    past it matches no branch for any viewer, and one in it only as the viewer sees it.
    """
    create_users(1)
    home = models.Branch.objects.create(name="Home")
    secret_only = models.Branch.objects.create(name="Secret only")
    models.Shelf.objects.create(code="S-open", topic="general", branch=home)
    models.Shelf.objects.create(code="S-secret", topic="secret", branch=home)
    models.Shelf.objects.create(code="S-secret-only", topic="secret", branch=secret_only)
    staff_client = Client()
    staff_client.force_login(get_user_model().objects.get(username="staff_1"))
    schema = _sliced_branch_schema()
    document = (
        f'{{ rows(filter: {{shelves: {{ some: {{code: {{exact: "{code}"}}}} }}}}) '
        "{ edges { node { name } } } }"
    )
    viewers = {"anonymous": Client(), "staff": staff_client}

    with _MOUNT.serving(schema):
        payloads = {
            name: graphql_payload(document, client=client, url="/graphql-mti-queryset-boundaries/")
            for name, client in viewers.items()
        }

    assert payloads == {
        name: {"data": {"rows": {"edges": [{"node": {"name": branch}} for branch in names]}}}
        for name, names in (("anonymous", anonymous), ("staff", staff))
    }


def _denied(_self: object, _request: object) -> None:
    raise GraphQLError("Filtering by this column is not allowed.")


def _gated_child_key_schema(gated: str) -> DjangoSchema:
    """Serve faults whose flat ``kiosk`` key reaches a multi-table child denying ``gated``."""

    class KioskFilter(FilterSet):
        class Meta:
            model = models.SelfServeDesk
            fields = {"id": ["exact"], "kiosk_code": ["exact"]}

    setattr(KioskFilter, f"check_{gated}_permission", _denied)

    class FaultFilter(FilterSet):
        desk = RelatedFilter(KioskFilter, field_name="kiosk")

        class Meta:
            model = models.KioskFault
            fields = {"kiosk": ["exact"]}

    class KioskTarget(DjangoType):
        class Meta:
            model = models.SelfServeDesk
            fields = ("kiosk_code",)

    class FaultOutput(DjangoType):
        class Meta:
            model = models.KioskFault
            fields = ("note",)
            filterset_class = FaultFilter
            interfaces = (relay.Node,)

    @strawberry.type
    class Query:
        faults: DjangoConnection[FaultOutput] = DjangoConnectionField(FaultOutput)

    return _schema(Query, (KioskTarget,))


def _post_faults(schema: DjangoSchema, where: str) -> JSONObject:
    with _MOUNT.serving(schema):
        return graphql_payload(
            f"{{ faults(filter: {{ {where} }}) {{ edges {{ node {{ note }} }} }} }}",
            url="/graphql-mti-queryset-boundaries/",
        )


@pytest.mark.django_db
@pytest.mark.parametrize("where", ["kiosk", "desk: { id"], ids=["flat", "nested"])
def test_a_key_into_a_multi_table_child_fires_the_inherited_key_gate(where: str) -> None:
    """``kiosk`` compares the ``Venue.id`` the child inherits, so ``check_id_permission`` denies it."""
    kiosk = models.SelfServeDesk.objects.create(name="desk", kiosk_code="k1")
    closing = " }" * where.count("{")
    payload = _post_faults(
        _gated_child_key_schema("id"),
        f"{where}: {{ exact: {kiosk.pk} }}{closing}",
    )
    assert payload["data"] is None
    assert [json_str(error, "message") for error in json_list(payload, "errors")] == [
        "Filtering by this column is not allowed.",
    ]


@pytest.mark.django_db
def test_a_key_into_a_multi_table_child_is_served_beside_a_gate_on_another_column() -> None:
    """A gate on ``kiosk_code`` does not name the key, so the flat key filters."""
    kiosk = models.SelfServeDesk.objects.create(name="desk", kiosk_code="k1")
    other = models.SelfServeDesk.objects.create(name="other", kiosk_code="k2")
    _ = models.KioskFault.objects.create(kiosk=kiosk, note="mine")
    _ = models.KioskFault.objects.create(kiosk=other, note="theirs")
    schema = _gated_child_key_schema("kiosk_code")
    assert _post_faults(schema, f"kiosk: {{ exact: {kiosk.pk} }}") == {
        "data": {"faults": {"edges": [{"node": {"note": "mine"}}]}},
    }


def _gated_key_alias_schema(gated: str) -> DjangoSchema:
    """Serve books filtered by their shelf's key under Django's other names for it."""

    class ShelfFilter(FilterSet):
        class Meta:
            model = models.Shelf
            fields = {"id": ["exact"], "code": ["exact"]}

    setattr(ShelfFilter, f"check_{gated}_permission", _denied)

    class BookFilter(FilterSet):
        shelf = RelatedFilter(
            ShelfFilter,
            queryset=models.Shelf.objects.exclude(code="closed"),
        )
        by_column = ModelChoiceFilter(
            field_name="shelf_id",
            queryset=models.Shelf.objects.order_by("pk"),
        )
        by_key = NumberFilter(field_name="shelf__pk")

        class Meta:
            model = models.Book
            fields = {"title": ["exact"]}

    class ShelfTarget(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("code",)

    class KeyedBook(DjangoType):
        class Meta:
            model = models.Book
            fields = ("title",)
            filterset_class = BookFilter
            interfaces = (relay.Node,)

    @strawberry.type
    class Query:
        books: DjangoConnection[KeyedBook] = DjangoConnectionField(KeyedBook)

    return _schema(Query, (ShelfTarget,))


def _post_books(schema: DjangoSchema, where: str) -> JSONObject:
    with _MOUNT.serving(schema):
        return graphql_payload(
            f"{{ books(filter: {{ {where} }}) {{ edges {{ node {{ title }} }} }} }}",
            url="/graphql-mti-queryset-boundaries/",
        )


_KEY_SPELLINGS = pytest.mark.parametrize(
    "where",
    [
        pytest.param("byColumn: {{ exact: {key} }}", id="column"),
        pytest.param("byKey: {{ exact: {key} }}", id="pk"),
        pytest.param("shelfId: {{ exact: {key} }}", id="flat-copy"),
        pytest.param("shelf: {{ id: {{ exact: {key} }} }}", id="nested"),
    ],
)


@pytest.mark.django_db
@_KEY_SPELLINGS
def test_a_key_spelled_another_way_fires_the_key_gate(where: str) -> None:
    """``shelf_id`` and ``shelf__pk`` compare ``Shelf.id``, so ``check_id_permission`` denies them."""
    payload = _post_books(_gated_key_alias_schema("id"), where.format(key=1))
    assert payload["data"] is None
    assert [json_str(error, "message") for error in json_list(payload, "errors")] == [
        "Filtering by this column is not allowed.",
    ]


@pytest.mark.django_db
@_KEY_SPELLINGS
def test_a_key_spelled_another_way_reads_the_branch_rows(where: str) -> None:
    """Each spelling walks the ``shelf`` branch, so its ``queryset=`` hides the closed shelf."""
    branch = models.Branch.objects.create(name="Main")
    schema = _gated_key_alias_schema("code")
    served: list[JSONObject] = []
    for code in ("open", "closed"):
        shelf = models.Shelf.objects.create(code=code, branch=branch)
        _ = models.Book.objects.create(title=code, shelf=shelf)
        served.append(_post_books(schema, where.format(key=shelf.pk)))
    assert served == [
        {"data": {"books": {"edges": [{"node": {"title": "open"}}]}}},
        {"data": {"books": {"edges": []}}},
    ]


def _gated_key_chain_schema(gated: str) -> DjangoSchema:
    """Serve annotations filtered by a profile, itself keyed by the patron denying ``gated``."""

    class PatronFilter(FilterSet):
        class Meta:
            model = models.Patron
            fields = {"id": ["exact"], "name": ["exact"]}

    setattr(PatronFilter, f"check_{gated}_permission", _denied)

    class ProfileFilter(FilterSet):
        owner = RelatedFilter(PatronFilter, field_name="patron")

        class Meta:
            model = models.PatronProfile
            fields = {"postal_code": ["exact"]}

    class AnnotationFilter(FilterSet):
        page = RelatedFilter(ProfileFilter, field_name="profile")

        class Meta:
            model = models.Annotation
            fields = {"profile": ["exact"]}

    class PatronTarget(DjangoType):
        class Meta:
            model = models.Patron
            fields = ("name",)

    class ProfileTarget(DjangoType):
        class Meta:
            model = models.PatronProfile
            fields = ("postal_code",)

    class KeyedAnnotation(DjangoType):
        class Meta:
            model = models.Annotation
            fields = ("body",)
            filterset_class = AnnotationFilter
            interfaces = (relay.Node,)

    @strawberry.type
    class Query:
        annotations: DjangoConnection[KeyedAnnotation] = DjangoConnectionField(KeyedAnnotation)

    return _schema(Query, (PatronTarget, ProfileTarget))


def _post_annotations(schema: DjangoSchema, where: str) -> JSONObject:
    with _MOUNT.serving(schema):
        return graphql_payload(
            f"{{ annotations(filter: {{ {where} }}) {{ edges {{ node {{ body }} }} }} }}",
            url="/graphql-mti-queryset-boundaries/",
        )


_KEY_CHAIN_SPELLINGS = pytest.mark.parametrize(
    "where",
    [
        pytest.param("profile: {{ exact: {key} }}", id="flat"),
        pytest.param("page: {{ owner: {{ id: {{ exact: {key} }} }} }}", id="nested"),
    ],
)


@pytest.mark.django_db
@_KEY_CHAIN_SPELLINGS
def test_a_key_that_is_a_relation_fires_the_gate_behind_it(where: str) -> None:
    """A profile's key is ``Patron.id``, so the patron set's ``check_id_permission`` denies it."""
    payload = _post_annotations(_gated_key_chain_schema("id"), where.format(key=1))
    assert payload["data"] is None
    assert [json_str(error, "message") for error in json_list(payload, "errors")] == [
        "Filtering by this column is not allowed.",
    ]


@pytest.mark.django_db
@_KEY_CHAIN_SPELLINGS
def test_a_key_that_is_a_relation_filters_beside_a_gate_on_another_column(where: str) -> None:
    """A gate on the patron's ``name`` does not name the key, so each spelling filters by it."""
    patrons = [models.Patron.objects.create(name=name) for name in ("Ada", "Bo")]
    for patron in patrons:
        profile = models.PatronProfile.objects.create(patron=patron)
        _ = models.Annotation.objects.create(profile=profile, body=patron.name)
    payload = _post_annotations(
        _gated_key_chain_schema("name"),
        where.format(key=patrons[0].pk),
    )
    assert payload == {"data": {"annotations": {"edges": [{"node": {"body": "Ada"}}]}}}
