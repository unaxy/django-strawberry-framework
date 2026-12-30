"""Live GraphQL HTTP tests for the library inheritance, proxy, and relation-shape surface.

Each row reads one shape off the wire and, where the claim is a cost or a
query shape, off the SQL the request emitted:

- Multi-table inheritance: ``LendingDesk`` and ``SelfServeDesk`` project their
  inherited ``Venue`` columns through the parent-link join in one statement,
  order by the inherited ``opened_on`` column, and are hidden with their
  ``Venue`` row because the visibility cascade walks the ``<parent>_ptr``
  link (transitively for the two-level chain).
- Reverse relations declared without ``related_name``:
  ``VenueType.repairticket`` / ``venuebadge`` / ``venuesponsor`` resolve
  through Django's default accessors, each batched once, and the rows the
  badge and sponsor hooks hide are absent from those accessors and from both
  roots.
- The nullable ``Venue.lead_ticket`` <-> ``RepairTicket.venue`` cycle:
  ``VenueType`` cascades over the nullable key (a venue with no lead ticket
  stays visible, one whose lead ticket is hidden does not) and
  ``RepairTicketType`` does not cascade back, so the walk never re-enters.
- The SQL of a cascade's edges on a private schema, sync and async: a nullable edge is an
  ``EXISTS`` over the target column its key stores (a ``to_field`` key too), beside its null
  test; a required edge, a nullable one whose hook holds a query of its own (a permission
  table's rows, a ranking, a cascade), and every edge of a cascade inside a hook, is an ``IN``.
- Proxies with a filtering default manager: ``allLibraryOpenVenues`` is the
  ``OpenVenue`` manager's rows, and a ``BranchSignage`` row declared to the
  ``VisibleBranch`` proxy is hidden when ``VisibleBranchType``'s hook hides its
  branch (the manager alone does not reach across the relation). On a private
  schema whose branch type declares no rule (or returns its input), every read
  across ``branch`` reaches the branch the manager hides: declared and flat
  filter hops, an undeclared hooked path and relation key, related orderings,
  the cascade on list and connection roots, and the non-null ``branch``
  optimized and unoptimized, each sync and async.
- A ``RelatedFilter`` set over a multi-table descendant of its relation's target:
  ``RepairTicket.venue`` into a set over ``SelfServeDesk`` (or ``LendingDesk``) answers a
  flat key (``venueFaults``, ``venueKioskCode``, ``venueWindowCount``, ``venueName``,
  ``venueSelfservedesk``) with the rows its nested spelling does, generated or overridden
  at class level, in one statement; ``venueWindowCount`` keeps the ``Decimal`` input its
  declaration's spelling types, and the set's plain django-filter ``.qs`` builds.
- A ``RelatedOrder`` set over such a descendant: a ``venue`` term sorts by the kiosk's own
  and its inherited columns, and beside a branch declared on the kiosk's ``faults`` down the
  parent links each term reads the rows of its own branch's type, each sync and async.
- A key below a branch whose set is over another model of the inheritance chain: the kiosk's
  ``pk`` under ``venue__lendingdesk`` and the venue's under ``kiosk`` read the branch's own
  type, sync and async, and a second branch on the parent link that key is fails the build,
  in either spelling and either declaration order.
- A consumer ``Prefetch("venue")`` over the multi-table child ``LendingDesk`` is not sealed
  through the ``Venue`` type's hook: its statement runs as written, and each ticket's venue is
  read through the hook, sync and async.
- A badge read from a desk or a kiosk leads back to that row as its venue: a ``leadTicket``
  the venue type's own resolver answers is not joined there either. A kiosk's inherited
  ``venuePtr`` loads the venues, each joined with its lead ticket, in one statement.
- ``CirculationDesk``, one model carrying every relation kind: its reverse
  ``children`` / ``profile`` resolve, and its cascade scoped to ``branch`` /
  ``shelf`` serves rows despite the generic foreign key a full walk refuses.
- A multi-column forward ``ForeignObject``: ``ShelfLabel.shelf`` is held in
  ``branch`` and ``shelf_code``; the ``"__all__"`` ``ShelfLabelOrder`` publishes
  it after its carriers, a ``shelf`` term orders by both carriers in one
  statement, and a label on a shelf ``ShelfType`` hides, or naming no shelf at
  all, stays listed and sorts as one with none, under a ``shelfRow: { code }``
  term past the relation as well; behind the to-many
  ``BranchOrder.shelf_labels`` hop each carrier is aggregated per branch and
  correlated to the label's own carrier columns. ``ShelfLabelFilter`` filters by
  it: ``exact`` / ``in`` take the shelf's primary key and match both carriers,
  never a hidden shelf, and ``isNull`` is a Boolean answered over the shelves
  the viewer sees (a hidden shelf and a missing one alike), in one statement.
  Selecting ``shelf`` on a label whose shelf is hidden is a masked completion
  error for an anonymous viewer, while staff are served the shelf.
- Multi-table updates: ``updateLendingDesk`` and its ``ViaForm`` / ``ViaSerializer``
  siblings write the ``Venue`` table and the desk's own as two ``UPDATE`` s, the model and
  ``ModelForm`` flavors naming every loaded non-key column in ``update_fields``; a desk
  deleted after authorization (the whole row, or only the desk's table) is the in-band
  ``conflict`` envelope, never re-INSERTed by the model or ``ModelForm`` flavor, and the
  serializer's re-INSERT is refused the same way and rolled back; an ``id`` past
  ``Venue.id``'s range is the not-found error in every flavor, the desk kept.
- A serializer write saving a row of its model's family: over ``Venue``, ``OpenVenue``
  and ``LendingDesk``, a ``create()`` / ``update()`` saving a proxy, a proxy of a proxy,
  a multi-table child or grandchild or a proxy of a child (test-local proxies included)
  answers that row; the concrete base under the proxy is refused as no ``OpenVenue``; a
  create saving a child over a stored plain ``Venue`` is that child's INSERT, and an
  INSERT through the concrete base or a sibling proxy under the ``OpenVenue`` update is
  no re-INSERT.
- A key into a parent-link chain: ``createKioskFault`` and its ``ViaForm`` /
  ``ViaSerializer`` siblings name a non-Relay ``SelfServeDesk``, whose primary key is
  the ``lendingdesk_ptr`` -> ``venue_ptr`` chain, so ``kioskId`` is typed ``Int!`` from
  ``Venue.id``; a visible kiosk stores, and a kiosk under a closed venue or a missing
  one is the relation error with nothing written.
- A create through a multi-table child whose parent is keyed by the client: both rows are
  INSERTed with no UPDATE tried on either table, and a parent row a competing writer keyed
  after the uniqueness check is the ``constraint`` envelope, never overwritten and adopted.
- Rows at an interface, ``relay.Node``, union or connection position: a venue, its proxy, a
  desk and a kiosk answer as the possible type over the nearest model, in either type
  order; ``strawberry.cast`` decides otherwise, and an object position takes a child row.
- A relation published as a union of a child's type and its parent's, or of a model's type and
  its proxy's, each with a hook: every row answers as one of them, whose hook hides a place,
  sync and async, optimized or not. A Relay type whose interface declares a reverse relation
  by its query name serves the list ``Meta.relation_shapes`` asks for, hook applied. A badge's
  venue that is the row it was reached from, loaded as a proxy or a desk, answers as the
  venue's type.
- The ``id`` filter of a Relay type over a multi-table child, on a private schema: the
  GlobalID the row publishes finds it (a child, a grandchild, a proxy of a child, a child
  naming its own parent link), directly and across a relation, in one statement; the raw
  key, the parent's GlobalID, an ordering lookup and a ``callable`` strategy are refused,
  while a declared ``NumberFilter`` compares the raw key; a second parent's key, the
  inherited ``id`` of a child with its own key and a non-Relay child's stay plain columns.
- The id a Relay row is sent with, on private schemas: a ``relay.NodeID`` (or a
  ``resolve_id_attr`` override) naming a relation carries that relation's column, never the
  related row's ``str()``, with no related row loaded; a desk with its own key that Django hands
  back as its badge's venue carries the venue's key. Each reads, updates and deletes its row.
  A desk a note's key names, published as its venue's type, through a union or an interface, or
  as a type with a ``resolve_id`` of its own, is joined whole for its id in the notes' one
  statement, and so is one a union lists its own type and its venue's for.
- Write-input requiredness: ``Book.archive_genres`` (``editable=False``) is
  absent from both generated ``Book`` inputs, and ``MediaSpecimen``'s optional
  file columns are optional through the ``blank`` arm and the ``null`` arm
  separately.
"""

import asyncio
import copy
import datetime
import re
from collections.abc import Callable, Generator, Mapping, Sequence
from string import Template
from types import UnionType
from typing import Annotated, NamedTuple, TypeVar

import pytest
import strawberry
from apps.library import models
from apps.library import schema as library_schema
from apps.products.services import create_users
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.db import models as db_models
from django.db.models import F, Model, Prefetch, QuerySet, Window
from django.db.models.functions import RowNumber
from django.db.models.signals import pre_save
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django_filters import CharFilter, NumberFilter
from graphql_client import (
    CONFLICT_ERRORS,
    DeleteAfterAuthorization,
    JSONObject,
    RecordCompiledSql,
    SchemaMount,
    assert_graphql_success,
    captured_sql,
    graphql_payload,
    json_at,
    json_list,
    json_object,
    json_str,
    order_free,
    post_lock_reread_shapes,
    response_json,
    select_tables_after_last_delete,
    statement_counts,
    statement_shapes,
    statement_shapes_after_last_delete,
    table_reads,
    tables_named,
)
from strategy_schemas import make_django_type
from strawberry import relay
from strawberry.scalars import JSON
from strawberry.utils.str_converters import to_camel_case
from typing_extensions import Self, override

from django_strawberry_framework import (
    DjangoConnectionField,
    DjangoListField,
    DjangoMutation,
    DjangoMutationField,
    DjangoNodeField,
    DjangoNodesField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    OptimizerHint,
    SerializerMutation,
    aapply_cascade_permissions,
    apply_cascade_permissions,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.connection import _connection_type_for
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.filters import FilterSet, GlobalIDFilter, RelatedFilter
from django_strawberry_framework.orders import OrderSet, RelatedOrder
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.utils._narrowing import (
    read_attr,
    require_class,
    require_instance,
)
from django_strawberry_framework.utils.typing import object_result
from tests._idioms import ModelSerializerBase, PingQuery, model_tables, saved_pk


def _sql_from_table(captured: CaptureQueriesContext, table: str) -> list[str]:
    """Return captured SQL whose OUTER ``FROM`` is ``table``, not a subquery's."""
    return [
        entry["sql"]
        for entry in captured.captured_queries
        if entry["sql"].split(" FROM ", 1)[-1].startswith(f'"{table}"')
    ]


def _select_list(sql: str) -> str:
    """Return the projection of ``sql``: the text between ``SELECT`` and the first ``FROM``."""
    return sql.split(" FROM ", 1)[0]


def _seed_desks() -> None:
    """Three lending desks, one under a closed venue, and two kiosks, one closed."""
    models.LendingDesk.objects.create(
        name="North Desk",
        opened_on=datetime.date(2020, 1, 1),
        window_count=2,
    )
    models.LendingDesk.objects.create(
        name="Closed East Desk",
        opened_on=datetime.date(2019, 1, 1),
        window_count=1,
    )
    models.LendingDesk.objects.create(
        name="South Desk",
        opened_on=datetime.date(2021, 1, 1),
        window_count=3,
    )
    models.SelfServeDesk.objects.create(
        name="Lobby Kiosk",
        opened_on=datetime.date(2022, 1, 1),
        window_count=0,
        kiosk_code="K-1",
    )
    models.SelfServeDesk.objects.create(
        name="Closed Annex Kiosk",
        opened_on=datetime.date(2018, 1, 1),
        window_count=0,
        kiosk_code="K-2",
    )


def _introspect_input_fields(type_name: str) -> dict[str, dict[str, object]]:
    """Return ``{field name: type}`` for the input object ``type_name`` over HTTP."""
    data = assert_graphql_success(
        f'{{ __type(name: "{type_name}") {{ inputFields {{ name type {{ kind name ofType '
        "{ kind name } } } } }",
    )
    return {
        json_str(field, "name"): json_object(field, "type")
        for field in json_list(data, "__type", "inputFields")
    }


@pytest.mark.django_db
def test_lending_desk_projects_inherited_columns_through_the_parent_link_join() -> None:
    """``name`` is read from ``library_venue`` in the same statement as ``windowCount``.

    ``LendingDesk`` stores only ``window_count`` on its own table; ``name`` and
    ``opened_on`` live on ``library_venue`` behind the ``venue_ptr`` parent
    link. The optimizer's projection names the inherited column, so the page is
    one ``library_lendingdesk`` statement joining ``library_venue`` - and the
    unselected inherited ``opened_on`` is not projected.
    """
    _seed_desks()

    with CaptureQueriesContext(connection) as captured:
        data = assert_graphql_success("{ allLibraryLendingDesks { name windowCount } }")

    assert order_free(data["allLibraryLendingDesks"]) == [
        {"name": "Lobby Kiosk", "windowCount": 0},
        {"name": "North Desk", "windowCount": 2},
        {"name": "South Desk", "windowCount": 3},
    ], data
    sql = captured_sql(captured)
    assert table_reads(sql, "library_lendingdesk", "library_venue", "library_selfservedesk") == {
        "library_lendingdesk": 1,
        "library_venue": 0,
        "library_selfservedesk": 0,
    }, sql
    desk_sql = _sql_from_table(captured, "library_lendingdesk")
    assert 'INNER JOIN "library_venue"' in desk_sql[0], desk_sql[0]
    projection = _select_list(desk_sql[0])
    assert '"library_venue"."name"' in projection, projection
    assert '"library_lendingdesk"."window_count"' in projection, projection
    assert '"library_venue"."opened_on"' not in projection, projection


@pytest.mark.django_db
def test_self_serve_desk_reads_both_parent_tables_in_one_statement() -> None:
    """A two-level chain joins both parent tables and projects a column from each.

    ``SelfServeDesk`` extends ``LendingDesk``, which extends ``Venue``, so
    ``kioskCode`` is local, ``windowCount`` one parent link away and ``name``
    two. One statement carries all three, and the unselected ``opened_on``
    stays out of the projection.
    """
    _seed_desks()

    with CaptureQueriesContext(connection) as captured:
        data = assert_graphql_success(
            "{ allLibrarySelfServeDesks { name windowCount kioskCode } }",
        )

    assert data["allLibrarySelfServeDesks"] == [
        {"name": "Lobby Kiosk", "windowCount": 0, "kioskCode": "K-1"},
    ], data
    statements = captured_sql(captured)
    assert table_reads(
        statements,
        "library_selfservedesk",
        "library_lendingdesk",
        "library_venue",
    ) == {"library_selfservedesk": 1, "library_lendingdesk": 0, "library_venue": 0}, statements
    sql = statements[0]
    assert 'INNER JOIN "library_lendingdesk"' in sql, sql
    assert 'INNER JOIN "library_venue"' in sql, sql
    projection = _select_list(sql)
    assert '"library_venue"."name"' in projection, projection
    assert '"library_lendingdesk"."window_count"' in projection, projection
    assert '"library_venue"."opened_on"' not in projection, projection


@pytest.mark.django_db
def test_lending_desks_order_by_the_inherited_opened_on_column() -> None:
    """``orderBy: openedOn`` sorts desks by the parent table's column, in each direction.

    ``opened_on`` is declared on ``Venue``; ``LendingDeskOrder`` publishes it,
    and the ``ORDER BY`` names ``library_venue`` rather than the child table.
    Both directions are read so a lost direction cannot pass.
    """
    _seed_desks()

    with CaptureQueriesContext(connection) as captured:
        descending = assert_graphql_success(
            "{ allLibraryLendingDesks(orderBy: [{ openedOn: DESC }]) { name } }",
        )
    # Read the capture before the next request: Django clears the query log on
    # every ``request_started``, and the capture slices that log lazily.
    (sql,) = _sql_from_table(captured, "library_lendingdesk")
    ascending = assert_graphql_success(
        "{ allLibraryLendingDesks(orderBy: [{ openedOn: ASC }]) { name } }",
    )

    assert [json_at(row, "name") for row in json_list(descending, "allLibraryLendingDesks")] == [
        "Lobby Kiosk",
        "South Desk",
        "North Desk",
    ], descending
    assert [json_at(row, "name") for row in json_list(ascending, "allLibraryLendingDesks")] == [
        "North Desk",
        "South Desk",
        "Lobby Kiosk",
    ], ascending
    assert 'ORDER BY "library_venue"."opened_on" DESC' in sql, sql


@pytest.mark.django_db
def test_parent_link_cascade_hides_a_desk_whose_venue_is_hidden() -> None:
    """A desk under a closed ``Venue`` is hidden through the ``<parent>_ptr`` cascade.

    ``VenueType.get_queryset`` hides venues named ``Closed ...``;
    ``LendingDeskType`` cascades over ``venue_ptr`` and ``SelfServeDeskType``
    over ``lendingdesk_ptr`` into it, so the closed desk and the closed kiosk
    drop out of both roots while their rows still exist. A parent link is never
    null, so the desk statement tests ``venue_ptr_id`` membership with no
    ``IS NULL`` branch beside it.
    """
    _seed_desks()

    with CaptureQueriesContext(connection) as captured:
        desks = assert_graphql_success("{ allLibraryLendingDesks { name } }")
    (desk_sql,) = _sql_from_table(captured, "library_lendingdesk")
    kiosks = assert_graphql_success("{ allLibrarySelfServeDesks { name } }")

    assert sorted(json_str(row, "name") for row in json_list(desks, "allLibraryLendingDesks")) == [
        "Lobby Kiosk",
        "North Desk",
        "South Desk",
    ], desks
    assert [json_at(row, "name") for row in json_list(kiosks, "allLibrarySelfServeDesks")] == [
        "Lobby Kiosk",
    ], kiosks
    assert models.LendingDesk.objects.filter(name="Closed East Desk").exists()
    assert models.SelfServeDesk.objects.filter(name="Closed Annex Kiosk").exists()
    assert '"library_lendingdesk"."venue_ptr_id" IN (SELECT' in desk_sql, desk_sql
    assert '"library_lendingdesk"."venue_ptr_id" IS NULL' not in desk_sql, desk_sql


@pytest.mark.django_db
def test_venue_reverse_relations_without_related_name_resolve_through_default_accessors() -> None:
    """``repairticket`` / ``venuebadge`` / ``venuesponsor`` read the default accessors.

    None of the three relations declares ``related_name``, so each is published
    under its query name while rows live behind ``repairticket_set``,
    ``venuebadge`` and ``venuesponsor_set``. The page is one venue statement
    and one prefetch per relation (each target's hook keeps the badge out of
    a join); the withdrawn ``VOID-`` ticket stays hidden and a venue with no
    badge answers ``null``.
    """
    annex = models.Venue.objects.create(name="Annex")
    depot = models.Venue.objects.create(name="Depot")
    models.RepairTicket.objects.create(code="T-1", venue=annex)
    models.RepairTicket.objects.create(code="T-2", venue=annex)
    models.RepairTicket.objects.create(code="VOID-3", venue=annex)
    models.RepairTicket.objects.create(code="T-4", venue=depot)
    models.VenueBadge.objects.create(code="STEP-FREE", venue=annex)
    acme = models.VenueSponsor.objects.create(name="Acme")
    acme.venues.add(annex, depot)
    models.VenueSponsor.objects.create(name="Globex").venues.add(annex)

    with CaptureQueriesContext(connection) as captured:
        data = assert_graphql_success(
            """
            query {
              allLibraryVenues {
                name
                repairticket { code }
                venuebadge { code }
                venuesponsor { name }
              }
            }
            """,
        )

    assert order_free(data["allLibraryVenues"]) == [
        {
            "name": "Annex",
            "repairticket": [{"code": "T-1"}, {"code": "T-2"}],
            "venuebadge": {"code": "STEP-FREE"},
            "venuesponsor": [{"name": "Acme"}, {"name": "Globex"}],
        },
        {
            "name": "Depot",
            "repairticket": [{"code": "T-4"}],
            "venuebadge": None,
            "venuesponsor": [{"name": "Acme"}],
        },
    ], data
    sql = captured_sql(captured)
    assert table_reads(
        sql,
        "library_venue",
        "library_repairticket",
        "library_venuebadge",
        "library_venuesponsor",
        "library_venuesponsor_venues",
    ) == {
        "library_venue": 1,
        "library_repairticket": 1,
        "library_venuebadge": 1,
        "library_venuesponsor": 1,
        "library_venuesponsor_venues": 0,
    }, sql


def _seed_withdrawn_badge_and_sponsor() -> None:
    """Two venues, each with a visible and a withdrawn row on the no-``related_name`` relations.

    ``Annex`` holds the visible ``STEP-FREE`` badge and ``Depot`` the withdrawn
    ``VOID-RAMP`` one; both venues are funded by the visible ``Acme`` and the
    withdrawn ``Withdrawn Initech``.
    """
    annex = models.Venue.objects.create(name="Annex")
    depot = models.Venue.objects.create(name="Depot")
    models.VenueBadge.objects.create(code="STEP-FREE", venue=annex)
    models.VenueBadge.objects.create(code="VOID-RAMP", venue=depot)
    models.VenueSponsor.objects.create(name="Acme").venues.add(annex, depot)
    models.VenueSponsor.objects.create(name="Withdrawn Initech").venues.add(annex, depot)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("query", "visible", "expected"),
    [
        (
            "{ allLibraryVenues { name venuebadge { code } venuesponsor { name } } }",
            ("STEP-FREE", "Acme"),
            {
                "allLibraryVenues": [
                    {
                        "name": "Annex",
                        "venuebadge": {"code": "STEP-FREE"},
                        "venuesponsor": [{"name": "Acme"}],
                    },
                    {"name": "Depot", "venuebadge": None, "venuesponsor": [{"name": "Acme"}]},
                ],
            },
        ),
        (
            "{ allLibraryVenueBadges { code venue { name } } }",
            ("STEP-FREE",),
            {"allLibraryVenueBadges": [{"code": "STEP-FREE", "venue": {"name": "Annex"}}]},
        ),
        (
            "{ allLibraryVenueSponsors { name venues { name } } }",
            ("Acme",),
            {
                "allLibraryVenueSponsors": [
                    {"name": "Acme", "venues": [{"name": "Annex"}, {"name": "Depot"}]},
                ],
            },
        ),
    ],
    ids=["reverse-relations-from-venue", "badge-root", "sponsor-root"],
)
def test_withdrawn_badges_and_sponsors_are_absent_from_every_read_path(
    query: str,
    visible: tuple[str, ...],
    expected: dict[str, object],
) -> None:
    """A withdrawn badge or sponsor is absent from the wire, never an error.

    ``VenueBadgeType`` hides ``VOID-`` badges and ``VenueSponsorType`` hides
    ``Withdrawn`` sponsors. Through the reverse accessors a venue whose only
    badge is withdrawn answers ``null`` and the sponsor list drops the
    withdrawn sponsor; the roots drop both rows outright.
    """
    _seed_withdrawn_badge_and_sponsor()
    assert models.VenueBadge.objects.filter(code="VOID-RAMP", venue__name="Depot").exists()
    assert models.VenueSponsor.objects.filter(
        name="Withdrawn Initech",
        venues__name="Annex",
    ).exists()

    data = assert_graphql_success(query)

    assert all(marker in str(data) for marker in visible), data
    assert "VOID-RAMP" not in str(data), data
    assert "Withdrawn" not in str(data), data
    assert order_free(data) == order_free(expected), data


@pytest.mark.django_db
def test_nullable_lead_ticket_cycle_cascades_one_way() -> None:
    """The nullable half of the ``Venue`` <-> ``RepairTicket`` cycle keeps unled venues.

    ``VenueType`` cascades over ``lead_ticket``: ``Shed``, whose lead ticket is
    withdrawn, is hidden; ``Depot``, which has no lead ticket, stays visible
    through the ``IS NULL`` disjunct a nullable edge adds beside its ``EXISTS``.
    ``RepairTicketType`` does not cascade back over ``venue``, so the request
    resolves instead of raising the cycle error, and ``leadTicket { venue }``
    walks the cycle back to its own venue.
    """
    annex = models.Venue.objects.create(name="Annex")
    models.Venue.objects.create(name="Depot")
    shed = models.Venue.objects.create(name="Shed")
    annex.lead_ticket = models.RepairTicket.objects.create(code="T-1", venue=annex)
    annex.save()
    shed.lead_ticket = models.RepairTicket.objects.create(code="VOID-9", venue=shed)
    shed.save()

    with CaptureQueriesContext(connection) as captured:
        data = assert_graphql_success(
            "{ allLibraryVenues { name leadTicket { code venue { name } } } }",
        )

    # ``Venue`` declares no ordering, so the rows compare by name, never by storage order.
    assert sorted(json_list(data, "allLibraryVenues"), key=lambda row: json_str(row, "name")) == [
        {"name": "Annex", "leadTicket": {"code": "T-1", "venue": {"name": "Annex"}}},
        {"name": "Depot", "leadTicket": None},
    ], data
    # The root venues, their lead tickets, and the tickets' venues: one statement each.
    sql = captured_sql(captured)
    assert table_reads(sql, "library_venue", "library_repairticket") == {
        "library_venue": 2,
        "library_repairticket": 1,
    }, sql
    root_sql = sql[0]
    assert _select_list(root_sql).endswith('"library_venue"."lead_ticket_id"'), root_sql
    assert '"library_venue"."lead_ticket_id" IS NULL' in root_sql, root_sql
    assert "EXISTS(SELECT" in root_sql, root_sql
    assert "IN (SELECT" not in root_sql, root_sql


@pytest.mark.django_db
def test_open_venues_are_the_proxy_default_manager_rows() -> None:
    """``allLibraryOpenVenues`` serves ``OpenVenue.objects``, which hides unopened venues.

    ``OpenVenueType`` declares no hook, so the only filter is the proxy's
    default manager; the same unopened row is served by ``allLibraryVenues``,
    whose seed is ``Venue``'s plain manager.
    """
    models.Venue.objects.create(name="Annex", opened_on=datetime.date(2020, 5, 1))
    models.Venue.objects.create(name="Planned Wing")

    open_venues = assert_graphql_success("{ allLibraryOpenVenues { name openedOn } }")
    all_venues = assert_graphql_success("{ allLibraryVenues { name } }")

    assert open_venues["allLibraryOpenVenues"] == [
        {"name": "Annex", "openedOn": "2020-05-01"},
    ], open_venues
    assert sorted(json_str(row, "name") for row in json_list(all_venues, "allLibraryVenues")) == [
        "Annex",
        "Planned Wing",
    ], all_venues


@pytest.mark.django_db
def test_signage_on_a_city_less_branch_is_hidden_by_the_proxy_type_hook() -> None:
    """The cascade hides a sign whose branch the ``VisibleBranchType`` hook hides.

    ``BranchSignage.branch`` is declared to ``VisibleBranch``, whose hook (and
    default manager) hide city-less branches. The cascade seeds the target from
    every branch, as the forward descriptor's base manager loads them, and runs
    the hook, so the sign on the city-less branch is hidden over the wire
    although ``sign.branch`` still loads that branch.
    """
    main = models.Branch.objects.create(name="Main", city="Metro")
    outpost = models.Branch.objects.create(name="Outpost", city="")
    models.BranchSignage.objects.create(code="S-MAIN", branch_id=main.pk)
    hidden = models.BranchSignage.objects.create(code="S-OUTPOST", branch_id=outpost.pk)

    data = assert_graphql_success("{ allLibraryBranchSignage { code branch { name } } }")

    assert data["allLibraryBranchSignage"] == [
        {"code": "S-MAIN", "branch": {"name": "Main"}},
    ], data
    assert models.BranchSignage.objects.get(pk=hidden.pk).branch.name == "Outpost"
    assert not models.VisibleBranch.objects.filter(pk=outpost.pk).exists()


_MODES = ["sync", "async"]
_BRANCH_MOUNT = SchemaMount(
    __name__,
    "graphql-branch-reads/",
    async_route="graphql-branch-reads-async/",
)
#: The private schema ``_post_family`` serves, set for one request.
_FAMILY_MOUNT = SchemaMount(__name__, "graphql-venue-family/")
_KEYED_DESK_MOUNT = SchemaMount(__name__, "graphql-keyed-desk/")
# Served only while ``_branch_reads``, ``_post_family`` or ``_create_keyed_desk`` serves its mount.
urlpatterns = [
    *_BRANCH_MOUNT.urlpatterns,
    *_FAMILY_MOUNT.urlpatterns,
    *_KEYED_DESK_MOUNT.urlpatterns,
]


async def _branch_reads_async(document: str) -> JSONObject:
    result = await AsyncTestClient(path="/graphql-branch-reads-async/").query(
        document,
        assert_no_errors=False,
    )
    assert result.response.status_code == 200
    return response_json(result.response)


def _branch_reads(schema: DjangoSchema, document: str, mode: str) -> JSONObject:
    """Post ``document`` to ``schema``'s sync or async mount and return the whole payload."""
    with _BRANCH_MOUNT.serving(schema):
        if mode == "async":
            return asyncio.run(_branch_reads_async(document))
        return graphql_payload(document, url="/graphql-branch-reads/")


def _seed_branch_signage() -> int:
    """Signs ``S-MAIN`` on ``Main`` and ``S-OUTPOST`` on the city-less ``Outpost``; its pk."""
    main = models.Branch.objects.create(name="Main", city="Metro")
    outpost = models.Branch.objects.create(name="Outpost", city="")
    models.BranchSignage.objects.create(code="S-MAIN", branch_id=main.pk)
    models.BranchSignage.objects.create(code="S-OUTPOST", branch_id=outpost.pk)
    assert outpost.pk is not None
    return outpost.pk


def _passthrough_hook(
    _cls: type[DjangoType],
    queryset: QuerySet[Model],
    _info: object,
    **_kwargs: object,
) -> QuerySet[Model]:
    return queryset


def _cascade_hook(
    cls: type[DjangoType],
    queryset: QuerySet[Model],
    info: object,
    **_kwargs: object,
) -> QuerySet[Model]:
    return apply_cascade_permissions(cls, queryset, info)


async def _async_cascade_hook(
    cls: type[DjangoType],
    queryset: QuerySet[Model],
    info: object,
    **_kwargs: object,
) -> QuerySet[Model]:
    return await aapply_cascade_permissions(cls, queryset, info)


def _branch_type(hook: str, **meta: object) -> type[DjangoType]:
    """``VisibleBranch`` with no hook (``identity``) or one returning its input (``passthrough``)."""
    namespace: dict[str, object] = {}
    if hook == "passthrough":
        namespace["get_queryset"] = classmethod(_passthrough_hook)
    return make_django_type(
        "SignBranchNode",
        models.VisibleBranch,
        ("id", "name"),
        node=False,
        meta_extra=meta,
        namespace_extra=namespace,
    )


def _branch_filterset() -> type[FilterSet]:
    return type(
        "SignBranchFilter",
        (FilterSet,),
        {"Meta": type("Meta", (), {"model": models.VisibleBranch, "fields": {"name": ["exact"]}})},
    )


def _signage_schema(
    *,
    hook: Callable[..., object] | None = None,
    optimizer: bool = True,
    **meta: object,
) -> DjangoSchema:
    """A ``BranchSignage`` connection (``rows``) and list (``listed``) over the declared types."""
    namespace: dict[str, object] = {} if hook is None else {"get_queryset": classmethod(hook)}
    signage = make_django_type(
        "SignNode",
        models.BranchSignage,
        ("id", "code", "branch"),
        meta_extra=meta,
        namespace_extra=namespace,
    )
    finalize_django_types()
    query = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {
                    "rows": _connection_type_for(signage.__django_strawberry_definition__),
                    "listed": list[signage],
                },
                "rows": DjangoConnectionField(signage),
                "listed": DjangoListField(signage),
            },
        ),
    )
    extension = DjangoOptimizerExtension()
    return DjangoSchema(
        query=query,
        extensions=[lambda: extension] if optimizer else [],
        error_policy={"enabled": False},
    )


def _signage_rows(*codes: str) -> JSONObject:
    return {"data": {"rows": {"edges": [{"node": {"code": code}} for code in codes]}}}


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("hook", ["identity", "passthrough"])
@pytest.mark.parametrize(
    "where",
    ['{branch: {name: {exact: "Outpost"}}}', '{branchName: {exact: "Outpost"}}'],
    ids=["nested", "flat"],
)
def test_signage_filter_through_the_declared_branch_hop_reads_every_branch(
    *,
    mode: str,
    hook: str,
    where: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A declared ``RelatedFilter`` hop seeds every branch, not the proxy manager's rows.

    ``VisibleBranch``'s default manager hides the city-less ``Outpost``, and the
    branch type declares no rule of its own (no hook, or one returning its
    input), so a nested branch filter and a flat leaf through the declared hop
    both reach ``Outpost``, as Django's join across ``branch`` does.
    """
    _seed_branch_signage()
    branch_filterset = _branch_filterset()
    _branch_type(hook, filterset_class=branch_filterset)
    signage_filterset = type(
        "SignFilter",
        (FilterSet,),
        {
            "branch": RelatedFilter(branch_filterset, field_name="branch"),
            "Meta": type(
                "Meta",
                (),
                {
                    "model": models.BranchSignage,
                    "fields": {"code": ["exact"], "branch__name": ["exact"]},
                },
            ),
        },
    )
    schema = _signage_schema(filterset_class=signage_filterset)
    recorded = record_compiled_sql()

    payload = _branch_reads(
        schema,
        f"{{ rows(filter: {where}) {{ edges {{ node {{ code }} }} }} }}",
        mode,
    )

    assert payload == _signage_rows("S-OUTPOST"), payload
    assert table_reads(recorded, "library_branchsignage", "library_branch") == {
        "library_branchsignage": 1,
        "library_branch": 0,
    }, recorded


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize(
    "where",
    ['{branchName: {exact: "Outpost"}}', "{branch: {exact: OUTPOST}}"],
    ids=["path", "key"],
)
def test_signage_filter_across_an_undeclared_hooked_branch_hop_reads_every_branch(
    *,
    mode: str,
    where: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """An undeclared hop into a hooked branch type runs the hook over every branch.

    The flat ``branch__name`` path and the ``branch`` relation key are scoped by
    the branch type's ``get_queryset``, which returns its input, so the rows it
    scopes are every branch and ``Outpost``'s sign matches.
    """
    outpost = _seed_branch_signage()
    _branch_type("passthrough")
    signage_filterset = type(
        "SignFilter",
        (FilterSet,),
        {
            "Meta": type(
                "Meta",
                (),
                {
                    "model": models.BranchSignage,
                    "fields": {"code": ["exact"], "branch__name": ["exact"], "branch": ["exact"]},
                },
            ),
        },
    )
    schema = _signage_schema(filterset_class=signage_filterset)
    recorded = record_compiled_sql()
    document = f"{{ rows(filter: {where}) {{ edges {{ node {{ code }} }} }} }}"

    payload = _branch_reads(schema, document.replace("OUTPOST", str(outpost)), mode)

    assert payload == _signage_rows("S-OUTPOST"), payload
    assert table_reads(recorded, "library_branchsignage", "library_branch") == {
        "library_branchsignage": 1,
        "library_branch": 0,
    }, recorded


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize(
    ("term", "order_by"),
    [("declared", "{branch: {name: DESC}}"), ("undeclared", "{branchName: DESC}")],
    ids=["declared", "undeclared"],
)
def test_signage_order_by_a_hooked_branch_hop_reads_every_branch(
    *,
    mode: str,
    term: str,
    order_by: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A related ordering into a hooked branch type sorts by every branch's name.

    The hook returns its input, so ``Outpost`` is a row it admits and sorts
    ahead of ``Main`` descending; a branch the manager alone hides is not sorted
    as a missing one.
    """
    _seed_branch_signage()
    branch_orderset = type(
        "SignBranchOrder",
        (OrderSet,),
        {"Meta": type("Meta", (), {"model": models.VisibleBranch, "fields": ["name"]})},
    )
    _branch_type("passthrough", orderset_class=branch_orderset)
    signage_attrs: dict[str, object] = {}
    fields = ["code"]
    if term == "declared":
        signage_attrs["branch"] = RelatedOrder(branch_orderset, field_name="branch")
    else:
        fields.append("branch__name")
    signage_attrs["Meta"] = type("Meta", (), {"model": models.BranchSignage, "fields": fields})
    signage_orderset = type("SignOrder", (OrderSet,), signage_attrs)
    schema = _signage_schema(orderset_class=signage_orderset)
    recorded = record_compiled_sql()

    payload = _branch_reads(
        schema,
        f"{{ rows(orderBy: [{order_by}]) {{ edges {{ node {{ code }} }} }} }}",
        mode,
    )

    assert payload == _signage_rows("S-OUTPOST", "S-MAIN"), payload
    assert table_reads(recorded, "library_branchsignage", "library_branch") == {
        "library_branchsignage": 1,
        "library_branch": 0,
    }, recorded


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize(
    "document",
    ["{ rows { edges { node { code } } } }", "{ listed { code } }"],
    ids=["connection", "list"],
)
def test_signage_cascade_over_an_identity_branch_type_reads_every_branch(
    *,
    mode: str,
    document: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The cascade composes a registered identity branch type over every branch.

    The branch type declares no hook, so no rule hides ``Outpost`` and its sign
    stays listed on both roots; the proxy's filtering default manager is not a
    visibility rule.
    """
    _seed_branch_signage()
    _branch_type("identity")
    schema = _signage_schema(hook=_async_cascade_hook if mode == "async" else _cascade_hook)
    recorded = record_compiled_sql()

    payload = _branch_reads(schema, document, mode)

    data = json_object(payload, "data")
    rows = (
        [json_at(edge, "node", "code") for edge in json_list(data, "rows", "edges")]
        if "rows" in data
        else [json_at(row, "code") for row in json_list(data, "listed")]
    )
    assert "errors" not in payload, payload
    assert sorted(map(str, rows)) == ["S-MAIN", "S-OUTPOST"], payload
    assert table_reads(recorded, "library_branchsignage", "library_branch") == {
        "library_branchsignage": 1,
        "library_branch": 0,
    }, recorded


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize(
    ("optimizer", "branch_reads"),
    [(True, 1), (False, 4)],
    ids=["optimized", "unoptimized"],
)
def test_signage_branch_through_a_hooked_branch_type_resolves_every_branch(
    *,
    mode: str,
    optimizer: bool,
    branch_reads: int,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A sign's non-null ``branch`` resolves a branch only the proxy manager hides.

    The hooked branch type returns its input, so the planned child (optimized)
    and the resolver's re-check of the loaded row (unoptimized) both read every
    branch, as ``sign.branch`` does: ``Outpost`` resolves, never a null
    completion error.
    """
    _seed_branch_signage()
    _branch_type("passthrough")
    schema = _signage_schema(optimizer=optimizer)
    recorded = record_compiled_sql()

    payload = _branch_reads(
        schema,
        "{ rows { edges { node { code branch { name } } } } }",
        mode,
    )

    assert payload == {
        "data": {
            "rows": {
                "edges": [
                    {"node": {"code": "S-MAIN", "branch": {"name": "Main"}}},
                    {"node": {"code": "S-OUTPOST", "branch": {"name": "Outpost"}}},
                ],
            },
        },
    }, payload
    assert table_reads(recorded, "library_branchsignage", "library_branch") == {
        "library_branchsignage": 1,
        "library_branch": branch_reads,
    }, recorded


class _TicketsNarrowingAgain(QuerySet[models.RepairTicket]):
    """A project class whose own ``filter`` drops ticket ``T-1`` as well."""

    @override
    def filter(self, *args: object, **kwargs: object) -> Self:
        return super().filter(*args, **kwargs).exclude(code="T-1")


def _hide_void_tickets(
    _cls: type[DjangoType],
    queryset: QuerySet[Model],
    _info: object,
) -> QuerySet[Model]:
    return queryset.exclude(code__startswith="VOID-")


def _void_tickets_hidden_by_a_project_class(
    _cls: type[DjangoType],
    _queryset: QuerySet[Model],
    _info: object,
) -> QuerySet[models.RepairTicket]:
    return _TicketsNarrowingAgain(models.RepairTicket).exclude(code__startswith="VOID-")


def _first_ticket_per_venue(
    _cls: type[DjangoType],
    queryset: QuerySet[Model],
    _info: object,
) -> QuerySet[Model]:
    rank = Window(RowNumber(), partition_by=F("venue"), order_by=F("code").asc())
    first = models.RepairTicket.objects.alias(rank=rank).filter(rank=1)
    return queryset.filter(pk__in=first.exclude(code__startswith="VOID-").values("pk"))


def _tickets_another_table_grants(
    _cls: type[DjangoType],
    queryset: QuerySet[Model],
    _info: object,
) -> QuerySet[Model]:
    grants = models.Venue.objects.exclude(name__endswith="Void")
    return queryset.filter(pk__in=grants.values("lead_ticket"))


def _hide_closed_venues(
    _cls: type[DjangoType],
    queryset: QuerySet[Model],
    _info: object,
) -> QuerySet[Model]:
    return queryset.exclude(name__startswith="Closed")


def _hide_city_less_branches(
    _cls: type[DjangoType],
    queryset: QuerySet[Model],
    _info: object,
) -> QuerySet[Model]:
    return queryset.exclude(city="")


class _Edge(NamedTuple):
    """A root's cascade: the hook of each target type, the edge's SQL and the rows it keeps.

    ``exists`` and ``members`` count the statement's ``EXISTS`` and ``IN`` subqueries; the
    kiosk root's last ``IN`` is its own parent link to ``Venue``.
    """

    root: type[Model]
    label: str
    targets: dict[type[Model], Callable[..., object]]
    sql: str
    exists: int
    members: int
    kept: list[str]


_LEAD_TICKET = '= ("library_venue"."lead_ticket_id")'
_LEAD_TICKET_MEMBER = '"library_venue"."lead_ticket_id" IN (SELECT'
#: Every venue, kiosks included, but the two a ``VOID-`` ticket leads.
_LED_VENUES = [
    "Closed",
    "Kiosk Closed",
    "Kiosk Shown",
    "Kiosk Unled",
    "Shown",
    "Unled",
]
_EDGES = {
    "nullable": _Edge(
        root=models.Venue,
        label="name",
        targets={models.RepairTicket: _hide_void_tickets},
        sql=_LEAD_TICKET,
        exists=1,
        members=0,
        kept=_LED_VENUES,
    ),
    "to-field": _Edge(
        root=models.InterlibraryLoan,
        label="title",
        targets={models.Branch: _hide_city_less_branches},
        sql='= ("library_interlibraryloan"."lender_id")',
        exists=1,
        members=0,
        kept=["from none", "from shown"],
    ),
    "project-class": _Edge(
        root=models.Venue,
        label="name",
        targets={models.RepairTicket: _void_tickets_hidden_by_a_project_class},
        sql=_LEAD_TICKET,
        exists=1,
        members=0,
        kept=_LED_VENUES,
    ),
    "permission-table": _Edge(
        root=models.Venue,
        label="name",
        targets={models.RepairTicket: _tickets_another_table_grants},
        sql=_LEAD_TICKET_MEMBER,
        exists=0,
        members=2,
        kept=_LED_VENUES,
    ),
    "ranked": _Edge(
        root=models.Venue,
        label="name",
        targets={models.RepairTicket: _first_ticket_per_venue},
        sql=_LEAD_TICKET_MEMBER,
        exists=0,
        members=2,
        kept=_LED_VENUES,
    ),
    "nullable-over-required": _Edge(
        root=models.SelfServeDesk,
        label="name",
        targets={models.RepairTicket: _cascade_hook, models.Venue: _hide_closed_venues},
        sql=_LEAD_TICKET_MEMBER,
        exists=0,
        members=3,
        kept=["Kiosk Shown", "Kiosk Unled", "Kiosk Void"],
    ),
    "required-over-nullable": _Edge(
        root=models.KioskFault,
        label="note",
        targets={models.SelfServeDesk: _cascade_hook, models.RepairTicket: _hide_void_tickets},
        sql='."lead_ticket_id" IN (SELECT',
        exists=0,
        members=2,
        kept=["on Kiosk Closed", "on Kiosk Shown", "on Kiosk Unled"],
    ),
}


def _seed_edges() -> None:
    """Venues, kiosks and their faults led by a shown, a void, a closed venue's and no ticket.

    One loan each from a branch with a city, from one without and from none.
    """
    for name, code in (
        ("Shown", "T-1"),
        ("Void", "VOID-1"),
        ("Closed", "T-2"),
        ("Unled", None),
    ):
        venue = models.Venue.objects.create(name=name)
        ticket = code and models.RepairTicket.objects.create(code=code, venue=venue)
        venue.lead_ticket = ticket or None
        venue.save()
        kiosk = models.SelfServeDesk.objects.create(
            name=f"Kiosk {name}",
            lead_ticket=ticket or None,
            kiosk_code=name,
        )
        models.KioskFault.objects.create(kiosk=kiosk, note=f"on Kiosk {name}")
    for name, city in (("shown", "Metro"), ("hidden", "")):
        lender = models.Branch.objects.create(name=name, city=city, isil=f"X-{name}")
        models.InterlibraryLoan.objects.create(title=f"from {name}", lender=lender)
    models.InterlibraryLoan.objects.create(title="from none")


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("shape", list(_EDGES))
def test_a_cascades_nullable_edge_is_an_exists_unless_its_hook_holds_a_query(
    *,
    mode: str,
    shape: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """One statement keeps the rows whose keys name a visible target or none.

    A project class's own ``filter`` never narrows the hook's rows again (it would drop
    ``Shown``).
    """
    _seed_edges()
    edge = _EDGES[shape]
    for model, hook in edge.targets.items():
        make_django_type(
            f"Edge{model.__name__}Node",
            model,
            ("id",),
            node=False,
            namespace_extra={"get_queryset": classmethod(hook)},
        )
    cascade = _async_cascade_hook if mode == "async" else _cascade_hook
    listed = make_django_type(
        "EdgeRootNode",
        edge.root,
        ("id", edge.label),
        node=False,
        namespace_extra={"get_queryset": classmethod(cascade)},
    )
    finalize_django_types()
    query = strawberry.type(
        type(
            "Query",
            (),
            {"__annotations__": {"listed": list[listed]}, "listed": DjangoListField(listed)},
        ),
    )
    recorded = record_compiled_sql()

    payload = _branch_reads(DjangoSchema(query=query), f"{{ listed {{ {edge.label} }} }}", mode)

    assert "errors" not in payload, payload
    rows = json_list(payload, "data", "listed")
    assert sorted(json_str(row, edge.label) for row in rows) == edge.kept, payload
    (sql,) = recorded
    assert edge.sql in sql, sql
    assert (sql.count("EXISTS(SELECT"), sql.count(" IN (SELECT")) == (edge.exists, edge.members)


class _OverriddenText(CharFilter):
    """A ``CharFilter`` overriding ``filter`` at class level, delegating to its own."""

    @override
    def filter(self, qs: QuerySet[Model], value: object) -> QuerySet[Model]:
        return super().filter(qs, value)


class _OverriddenGlobalID(GlobalIDFilter):
    """A ``GlobalIDFilter`` overriding ``filter`` at class level, delegating to its own."""

    @override
    def filter(self, qs: QuerySet[Model], value: object) -> QuerySet[Model]:
        return super().filter(qs, value)


def _seed_desk_tickets() -> dict[str, str]:
    """A ticket on a plain venue, a lending desk and two kiosks; one fault on kiosk ``kc``.

    Answers the GlobalIDs the rows below send: the fault's and kiosk ``kc``'s.
    """
    venue = models.Venue.objects.create(name="pv")
    desk = models.LendingDesk.objects.create(name="ld", window_count=2)
    kiosk = models.SelfServeDesk.objects.create(name="ss", window_count=3, kiosk_code="kc")
    other = models.SelfServeDesk.objects.create(name="ss2", window_count=3, kiosk_code="kc2")
    for code, at in (
        ("t-pv", venue),
        ("t-ld", desk),
        ("t-ss", kiosk),
        ("t-ss2", other),
    ):
        models.RepairTicket.objects.create(code=code, venue=at)
    fault = models.KioskFault.objects.create(kiosk=kiosk, note="jammed")
    return {
        "fault": str(relay.GlobalID("library.kioskfault", str(fault.pk))),
        "kiosk": str(relay.GlobalID("library.selfservedesk", str(kiosk.pk))),
    }


def _desk_child_filterset(model: type[Model], *, overridden: bool) -> type[FilterSet]:
    """A set over ``model``, ``SelfServeDesk`` or ``LendingDesk``, keyed on its own and inherited fields.

    ``overridden`` declares the text and key filters as subclasses overriding ``filter``.
    """
    names = (
        (
            "kiosk_code",
            "window_count",
            "name",
            "faults",
        )
        if model is models.SelfServeDesk
        else ("window_count", "name", "selfservedesk")
    )
    namespace: dict[str, object] = {}
    fields: dict[str, list[str]] = {}
    for name in names:
        if overridden and name in {"kiosk_code", "name"}:
            namespace[name] = _OverriddenText(field_name=name)
        elif overridden and name in {"faults", "selfservedesk"}:
            namespace[name] = _OverriddenGlobalID(field_name=name)
        else:
            fields[name] = ["exact"]
    namespace["Meta"] = type("Meta", (), {"model": model, "fields": fields})
    return type(f"Ticket{model.__name__}Filter", (FilterSet,), namespace)


def _ticket_filterset(child: type[FilterSet]) -> type[FilterSet]:
    """``RepairTicket``'s set: ``venue = RelatedFilter(child, field_name="venue")``."""
    return type(
        "TicketDeskFilter",
        (FilterSet,),
        {
            "venue": RelatedFilter(child, field_name="venue"),
            "Meta": type(
                "Meta",
                (),
                {"model": models.RepairTicket, "fields": {"code": ["exact"]}},
            ),
        },
    )


def _desk_ticket_schema(child: type[FilterSet]) -> DjangoSchema:
    """A ``RepairTicket`` connection (``rows``) filtered by ``_ticket_filterset(child)``.

    ``raw(where:)`` answers the ``.qs`` of that set, which its resolver builds over the
    request's criteria.
    """
    model_strategy = {"globalid_strategy": "model"}
    make_django_type(
        "TicketFaultNode",
        models.KioskFault,
        ("id", "note"),
        meta_extra=model_strategy,
    )
    make_django_type("TicketVenueNode", models.Venue, ("id", "name"), meta_extra=model_strategy)
    make_django_type(
        "TicketDeskNode",
        models.LendingDesk,
        ("id", "window_count"),
        meta_extra=model_strategy,
    )
    make_django_type(
        "TicketKioskNode",
        models.SelfServeDesk,
        ("id", "kiosk_code"),
        meta_extra=model_strategy,
    )
    tickets = _ticket_filterset(child)
    ticket = make_django_type(
        "TicketNode",
        models.RepairTicket,
        ("id", "code", "venue"),
        meta_extra={**model_strategy, "filterset_class": tickets},
    )
    finalize_django_types()

    def _raw(where: JSON) -> QuerySet[models.RepairTicket]:
        return tickets(json_object(where), models.RepairTicket.objects.order_by("code")).qs

    query = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {
                    "rows": _connection_type_for(ticket.__django_strawberry_definition__),
                },
                "rows": DjangoConnectionField(ticket),
                "raw": strawberry.field(resolver=_raw, graphql_type=list[ticket]),
            },
        ),
    )
    return DjangoSchema(query=query, error_policy={"enabled": False})


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("tickets", [1, 3])
def test_a_consumer_prefetch_over_a_multi_table_child_is_not_sealed(
    *,
    mode: str,
    tickets: int,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A consumer ``Prefetch`` over a child of the relation's target model is left as written.

    ``RepairTicket.venue`` targets ``Venue``, whose type declares ``get_queryset``. A
    queryset over ``LendingDesk`` reads a table of its own, so it cannot be handed to that
    hook as the type's rows, as one over ``Venue`` or a proxy of it is: its one statement
    runs, and each ticket's venue is read through the hook, which hides the closed desk.
    """
    for index in range(tickets):
        desk = models.LendingDesk.objects.create(name=f"desk {index}")
        models.RepairTicket.objects.create(code=f"t-{index}", venue=desk)
    make_django_type(
        "SeededVenueNode",
        models.Venue,
        ("id", "name"),
        node=False,
        namespace_extra={"get_queryset": classmethod(_hide_closed_venues)},
    )
    ticket = make_django_type(
        "SeededTicketNode",
        models.RepairTicket,
        ("id", "code", "venue"),
        node=False,
    )
    finalize_django_types()

    def _tickets() -> QuerySet[models.RepairTicket]:
        desks = Prefetch("venue", queryset=models.LendingDesk.objects.all())
        return models.RepairTicket.objects.order_by("pk").prefetch_related(desks)

    query = strawberry.type(
        type(
            "Query",
            (),
            {"tickets": strawberry.field(resolver=_tickets, graphql_type=list[ticket])},
        ),
    )
    extension = DjangoOptimizerExtension()
    schema = DjangoSchema(
        query=query,
        extensions=[lambda: extension],
        error_policy={"enabled": False},
    )
    recorded = record_compiled_sql()

    payload = _branch_reads(schema, "{ tickets { code venue { name } } }", mode)

    assert payload == {
        "data": {
            "tickets": [
                {"code": f"t-{index}", "venue": {"name": f"desk {index}"}}
                for index in range(tickets)
            ],
        },
    }, payload
    reads = {"library_repairticket": 1, "library_lendingdesk": 1, "library_venue": tickets}
    assert table_reads(recorded, *reads) == reads, recorded

    closed = models.LendingDesk.objects.create(name="Closed desk")
    models.RepairTicket.objects.create(code="t-closed", venue=closed)

    withheld = _branch_reads(schema, "{ tickets { code venue { name } } }", mode)

    assert withheld["data"] is None, withheld
    assert [json_at(error, "path") for error in json_list(withheld, "errors")] == [
        ["tickets", tickets, "venue"],
    ]


def _ticket_rows(*codes: str) -> JSONObject:
    return {"data": {"rows": {"edges": [{"node": {"code": code}} for code in codes]}}}


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("overridden", [False, True], ids=["plain", "overridden"])
@pytest.mark.parametrize("spelling", ["flat", "nested"])
@pytest.mark.parametrize(
    (
        "child_model",
        "key",
        "value",
        "codes",
    ),
    [
        (
            models.SelfServeDesk,
            "faults",
            "[{fault}]",
            ("t-ss",),
        ),
        (
            models.SelfServeDesk,
            "kioskCode",
            '"kc"',
            ("t-ss",),
        ),
        (
            models.SelfServeDesk,
            "windowCount",
            "3",
            ("t-ss", "t-ss2"),
        ),
        (
            models.SelfServeDesk,
            "name",
            '"ss"',
            ("t-ss",),
        ),
        (
            models.LendingDesk,
            "selfservedesk",
            "{kiosk}",
            ("t-ss",),
        ),
    ],
    ids=[
        "descendant-to-many",
        "descendant-column",
        "inherited-int",
        "inherited",
        "child-link",
    ],
)
def test_ticket_keys_into_a_desk_set_read_the_desk_rows(
    *,
    child_model: type[Model],
    key: str,
    value: str,
    codes: tuple[str, ...],
    spelling: str,
    overridden: bool,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A key into a ``RelatedFilter`` set over a multi-table descendant reads that descendant's rows.

    ``RepairTicket.venue`` reaches ``Venue``; its set is over ``SelfServeDesk`` (or
    ``LendingDesk``), so a flat key (``venueFaults``) reads the rows its nested spelling
    (``venue: {faults: ...}``) does, down the parent links: a reverse relation the
    descendant declares, its own and inherited columns, and a child's parent link, with
    the filter as generated and overridden at class level alike.
    """
    gids = _seed_desk_tickets()
    schema = _desk_ticket_schema(
        _desk_child_filterset(child_model, overridden=overridden),
    )
    sent = value.format(fault=f'"{gids["fault"]}"', kiosk=f'"{gids["kiosk"]}"')
    if overridden:
        # The overriding ``GlobalIDFilter`` takes one key where the generated one takes a list.
        sent = sent.removeprefix("[").removesuffix("]")
    term = f"{{exact: {sent}}}"
    where = (
        f"{{venue{key[0].upper()}{key[1:]}: {term}}}"
        if spelling == "flat"
        else f"{{venue: {{{key}: {term}}}}}"
    )
    recorded = record_compiled_sql()

    payload = _branch_reads(
        schema,
        f"{{ rows(filter: {where}) {{ edges {{ node {{ code }} }} }} }}",
        "sync",
    )

    assert payload == _ticket_rows(*codes), payload
    assert table_reads(
        recorded,
        "library_repairticket",
        "library_venue",
        "library_lendingdesk",
        "library_selfservedesk",
    ) == {
        "library_repairticket": 1,
        "library_venue": 0,
        "library_lendingdesk": 0,
        "library_selfservedesk": 0,
    }, recorded


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_a_flat_copy_of_a_descendant_column_keeps_the_input_its_declaration_types() -> None:
    """``venueWindowCount`` publishes the input ``venue__window_count`` types on ``RepairTicket``.

    The flat copy reads ``SelfServeDesk`` rows down the parent links, but its published
    input is decided by the declaration's spelling, which names no ``RepairTicket``
    column: ``NumberFilter``'s ``Decimal``, so ``3.0`` answers the kiosks with three
    windows. The nested spelling is typed from the column itself (``Int``).
    """
    _seed_desk_tickets()
    schema = _desk_ticket_schema(
        _desk_child_filterset(models.SelfServeDesk, overridden=False),
    )
    bag = "{ inputFields { name type { name } } }"

    payload = _branch_reads(
        schema,
        f'{{ flat: __type(name: "TicketDeskFilterVenueWindowCountFilterInputType") {bag} '
        f'nested: __type(name: "TicketSelfServeDeskFilterWindowCountFilterInputType") {bag} '
        "rows(filter: {venueWindowCount: {exact: 3.0}}) { edges { node { code } } } }",
        "sync",
    )

    assert payload == {
        "data": {
            "flat": {"inputFields": [{"name": "exact", "type": {"name": "Decimal"}}]},
            "nested": {"inputFields": [{"name": "exact", "type": {"name": "Int"}}]},
            "rows": {"edges": [{"node": {"code": "t-ss"}}, {"node": {"code": "t-ss2"}}]},
        },
    }, payload


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("where", "codes"),
    [
        (
            "{}",
            [
                "t-ld",
                "t-pv",
                "t-ss",
                "t-ss2",
            ],
        ),
        ('{code: "t-ss"}', ["t-ss"]),
    ],
    ids=["empty", "own-key"],
)
def test_a_set_over_an_overridden_descendant_branch_filters_as_a_plain_filterset(
    where: str,
    codes: list[str],
) -> None:
    """django-filter's ``FilterSet(data, queryset).qs`` builds over a descendant branch.

    The ticket set's flat copies of the kiosk set's overridden filters read their
    relation down the parent links, so the plain django-filter entry point answers its
    rows for every request, one sending no key included.
    """
    _seed_desk_tickets()
    schema = _desk_ticket_schema(_desk_child_filterset(models.SelfServeDesk, overridden=True))

    payload = _branch_reads(schema, f"{{ raw(where: {where}) {{ code }} }}", "sync")

    assert payload == {"data": {"raw": [{"code": code} for code in codes]}}, payload


@pytest.mark.django_db
def test_circulation_desk_publishes_children_and_profile_under_a_scoped_cascade() -> None:
    """Every relation kind on one model; the explicit reverse names resolve.

    ``DeskShift.desk`` and ``DeskProfile.desk`` publish on the desk as
    ``children`` and ``profile``. The desk also carries a generic foreign key
    (set on ``Front``) and a generic relation, both outside ``Meta.fields``;
    ``CirculationDeskType`` cascades with ``fields=["branch", "shelf"]``, so the
    request is served instead of refused over the generic key, and the desk on
    the ``restricted`` branch is hidden from an anonymous viewer while a staff
    viewer sees it.
    """
    create_users(1)
    main = models.Branch.objects.create(name="Main", city="Metro")
    vault = models.Branch.objects.create(name="Vault", city="restricted")
    genre = models.Genre.objects.create(name="Reference")
    front = models.CirculationDesk.objects.create(
        name="Front",
        branch=main,
        shelf=models.Shelf.objects.create(code="A-1", branch=main),
        content_type=ContentType.objects.get_for_model(models.Genre),
        object_id=genre.pk,
    )
    front.genres.add(genre)
    models.CirculationDesk.objects.create(
        name="Vault Desk",
        branch=vault,
        shelf=models.Shelf.objects.create(code="V-1", branch=vault),
    )
    models.DeskShift.objects.create(name="Morning", desk=front)
    models.DeskShift.objects.create(name="Evening", desk=front)
    models.DeskProfile.objects.create(code="LATE-OPENING", desk=front)
    document = """
    query {
      allLibraryCirculationDesks {
        name
        branch { name }
        shelf { code }
        genres { name }
        children { name }
        profile { code }
      }
    }
    """

    anonymous = assert_graphql_success(document)
    staff_client = Client()
    staff_client.force_login(get_user_model().objects.get(username="staff_1"))
    staff = assert_graphql_success(document, client=staff_client)

    assert order_free(anonymous["allLibraryCirculationDesks"]) == [
        {
            "name": "Front",
            "branch": {"name": "Main"},
            "shelf": {"code": "A-1"},
            "genres": [{"name": "Reference"}],
            "children": [{"name": "Evening"}, {"name": "Morning"}],
            "profile": {"code": "LATE-OPENING"},
        },
    ], anonymous
    assert sorted(
        json_str(row, "name") for row in json_list(staff, "allLibraryCirculationDesks")
    ) == ["Front", "Vault Desk"], staff


def _seed_shelf_labels() -> None:
    """Four labels over two branches, one naming the ``secret`` shelf, inserted out of order.

    ``Central`` is created first, so its primary key sorts before ``Annex``'s
    although its name sorts after. Carrier order is ``(branch, shelf_code)``:
    ``central-a1``, ``central-c3``, ``annex-b2``, ``annex-s9``, which neither
    insertion order nor ``shelf_code`` alone reproduces.
    """
    central = models.Branch.objects.create(name="Central")
    annex = models.Branch.objects.create(name="Annex")
    for branch, code, topic in (
        (central, "A1", ""),
        (central, "C3", ""),
        (annex, "B2", ""),
        (annex, "S9", "secret"),
    ):
        models.Shelf.objects.create(branch=branch, code=code, topic=topic)
    for text, branch, code in (
        ("annex-b2", annex, "B2"),
        ("central-c3", central, "C3"),
        ("annex-s9", annex, "S9"),
        ("central-a1", central, "A1"),
    ):
        models.ShelfLabel.objects.create(text=text, branch=branch, shelf_code=code)


def _shelf_label_texts(
    direction: str,
    client: Client | None = None,
) -> tuple[list[str], list[str]]:
    """Return the label texts ordered by ``shelf`` in ``direction`` and the label statements."""
    with CaptureQueriesContext(connection) as captured:
        data = assert_graphql_success(
            f"{{ allLibraryShelfLabels(orderBy: [{{shelf: {direction}}}]) {{ text }} }}",
            client=client,
        )
    texts = [json_str(row, "text") for row in json_list(data, "allLibraryShelfLabels")]
    return texts, _sql_from_table(captured, "library_shelflabel")


#: Every ``Ordering`` member: the bare pair defers ``NULL`` placement to the
#: database, the four ``NULLS`` members fix it on every backend.
_DIRECTIONS = (
    "ASC",
    "ASC_NULLS_FIRST",
    "ASC_NULLS_LAST",
    "DESC",
    "DESC_NULLS_FIRST",
    "DESC_NULLS_LAST",
)


def _ordered_with_missing(direction: str, present: list[str], *missing: str) -> list[str]:
    """``present`` (given ascending) in ``direction``, with the rows ordering as ``NULL`` placed.

    A ``NULLS`` member places it where it says. A bare ``ASC`` / ``DESC`` leaves
    it to the database (``orders/inputs.py::Ordering``), which Django names
    ``nulls_order_largest``: PostgreSQL sorts ``NULL`` above every value, so
    last ascending and first descending, and SQLite below every value.
    """
    ascending = direction.startswith("ASC")
    if direction.endswith("NULLS_FIRST"):
        missing_first = True
    elif direction.endswith("NULLS_LAST"):
        missing_first = False
    else:
        missing_first = ascending != connection.features.nulls_order_largest
    ordered = present if ascending else present[::-1]
    return [*missing, *ordered] if missing_first else [*ordered, *missing]


def test_shelf_label_order_input_publishes_the_foreign_object_beside_its_carriers() -> None:
    """``"__all__"`` publishes the multi-column ``shelf`` relation as an order leaf.

    ``ShelfLabelOrder`` declares ``fields = "__all__"``. ``shelf`` has no column
    of its own (its value is the ``branch`` / ``shelf_code`` pair), and it is
    published after its carriers in model field order, like every other field.
    The ``shelf_row`` branch over the same relation follows under its own name,
    so the ``shelf`` leaf stays an ``Ordering``.
    """
    fields = _introspect_input_fields("ShelfLabelOrderInputType")

    assert list(fields) == [
        "id",
        "text",
        "branch",
        "shelfCode",
        "shelf",
        "shelfRow",
    ], fields
    assert fields["shelf"] == {"kind": "ENUM", "name": "Ordering", "ofType": None}, fields
    assert fields["shelfRow"] == {
        "kind": "INPUT_OBJECT",
        "name": "ShelfOrderInputType",
        "ofType": None,
    }, fields


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("direction", "expected"),
    [
        (
            "ASC",
            [
                "central-a1",
                "central-c3",
                "annex-b2",
                "annex-s9",
            ],
        ),
        (
            "DESC",
            [
                "annex-s9",
                "annex-b2",
                "central-c3",
                "central-a1",
            ],
        ),
    ],
    ids=["asc", "desc"],
)
def test_shelf_labels_order_by_shelf_sorts_by_both_carriers(
    direction: str,
    expected: list[str],
) -> None:
    """A ``shelf`` term orders by ``branch_id`` then ``shelf_code``, each in the term's direction.

    The relation is ordered the way Django's ``order_by("shelf")`` orders it:
    one key per carrier column in link order, never ``Shelf``'s own columns.
    The viewer is staff, so ``ShelfType`` hides no shelf and each carrier keeps
    its value; the page is one ``library_shelflabel`` statement.
    """
    create_users(1)
    _seed_shelf_labels()
    staff_client = Client()
    staff_client.force_login(get_user_model().objects.get(username="staff_1"))

    texts, label_sql = _shelf_label_texts(direction, staff_client)

    assert texts == expected, texts
    assert len(label_sql) == 1, label_sql
    order_clause = label_sql[0].split(" ORDER BY ", 1)[1]
    assert re.findall(
        r'"library_shelflabel"\."(branch_id|shelf_code)" ELSE NULL END (ASC|DESC)',
        order_clause,
    ) == [("branch_id", direction), ("shelf_code", direction)], order_clause


@pytest.mark.django_db
@pytest.mark.parametrize("direction", _DIRECTIONS)
def test_shelf_labels_order_a_hidden_shelf_as_a_missing_one(direction: str) -> None:
    """A label on a shelf ``ShelfType`` hides from the viewer sorts as one with no shelf.

    Anonymous viewers do not see the ``secret`` shelf, so both of
    ``annex-s9``'s carriers order as ``NULL``, where the direction places a
    ``NULL``. The label itself stays listed.
    """
    _seed_shelf_labels()

    texts, label_sql = _shelf_label_texts(direction)

    assert texts == _ordered_with_missing(
        direction,
        ["central-a1", "central-c3", "annex-b2"],
        "annex-s9",
    ), texts
    assert len(label_sql) == 1, label_sql


@pytest.mark.django_db
@pytest.mark.parametrize("direction", _DIRECTIONS)
def test_shelf_labels_keep_a_label_naming_no_shelf_and_sort_it_as_missing(direction: str) -> None:
    """A label whose ``(branch, shelf_code)`` matches no shelf stays listed and sorts as missing.

    No database constraint holds a ``ForeignObject``, so ``central-zz`` names a
    shelf that does not exist. ``ShelfType`` declares ``get_queryset``, so each
    carrier is read under a visibility test; the test correlates on the link's
    carrier / target columns, adds no join to ``library_shelf`` and so drops no
    label, and the label with no shelf reads ``NULL`` on both carriers, placed
    where the direction places a ``NULL``. The viewer is staff, so every
    existing shelf keeps its value.
    """
    create_users(1)
    _seed_shelf_labels()
    models.ShelfLabel.objects.create(
        text="central-zz",
        branch=models.Branch.objects.get(name="Central"),
        shelf_code="ZZ",
    )
    staff_client = Client()
    staff_client.force_login(get_user_model().objects.get(username="staff_1"))

    texts, label_sql = _shelf_label_texts(direction, staff_client)

    assert texts == _ordered_with_missing(
        direction,
        [
            "central-a1",
            "central-c3",
            "annex-b2",
            "annex-s9",
        ],
        "central-zz",
    ), texts
    assert len(label_sql) == 1, label_sql
    assert "JOIN" not in label_sql[0], label_sql[0]


@pytest.mark.django_db
@pytest.mark.parametrize("direction", _DIRECTIONS)
@pytest.mark.parametrize(
    ("staff", "missing"),
    [(True, ["central-zz"]), (False, ["annex-s9", "central-zz"])],
    ids=["staff", "anonymous"],
)
def test_shelf_labels_keep_a_label_naming_no_shelf_under_a_term_past_the_relation(
    *,
    direction: str,
    staff: bool,
    missing: list[str],
) -> None:
    """``shelfRow: { code: ... }`` keeps the label naming no shelf and sorts it as missing.

    ``shelf__code`` is a target column of the ``shelf`` link, so Django trims the
    value to the label's ``shelf_code`` carrier and the plain term joins nothing.
    ``ShelfType`` hides the ``secret`` shelf from anonymous viewers, so the hop is
    scoped; its test correlates the shelf's ``(branch, code)`` to the label's
    carriers, so it adds no ``library_shelf`` join either: ``central-zz`` stays
    listed and reads as a label with no shelf, as ``annex-s9`` does for an
    anonymous viewer. Ties among them keep the ``text`` order. The label page is
    one statement; staff add their session and user reads.
    """
    create_users(1)
    _seed_shelf_labels()
    models.ShelfLabel.objects.create(
        text="central-zz",
        branch=models.Branch.objects.get(name="Central"),
        shelf_code="ZZ",
    )
    client = Client()
    if staff:
        client.force_login(get_user_model().objects.get(username="staff_1"))

    with CaptureQueriesContext(connection) as captured:
        data = assert_graphql_success(
            f"{{ allLibraryShelfLabels(orderBy: [{{shelfRow: {{code: {direction}}}}}, "
            "{text: ASC}]) { text } }",
            client=client,
        )

    texts = [json_str(row, "text") for row in json_list(data, "allLibraryShelfLabels")]
    present = [
        "central-a1",
        "annex-b2",
        "central-c3",
        "annex-s9",
    ]
    assert texts == _ordered_with_missing(
        direction,
        [text for text in present if text not in missing],
        *missing,
    ), texts
    sql = captured_sql(captured)
    assert table_reads(
        sql,
        "library_shelflabel",
        "library_shelf",
        "django_session",
        "auth_user",
    ) == {
        "library_shelflabel": 1,
        "library_shelf": 0,
        "django_session": int(staff),
        "auth_user": int(staff),
    }, sql
    label_sql = _sql_from_table(captured, "library_shelflabel")
    assert "JOIN" not in label_sql[0], label_sql[0]


@pytest.mark.django_db
@pytest.mark.parametrize("direction", _DIRECTIONS)
def test_branches_order_by_label_shelves_aggregate_each_carrier_behind_the_labels(
    direction: str,
) -> None:
    """``shelfLabels: { shelf: ... }`` orders branches by one aggregate per carrier, keeping every branch.

    ``BranchOrder.shelf_labels`` is a to-many hop, so the ``shelf`` term is
    ``Min`` / ``Max`` of each carrier (``branch_id``, then ``shelf_code``) over
    a branch's labels. ``ShelfType`` hides the ``secret`` shelf from this
    anonymous viewer, and each aggregate's visibility test correlates the
    shelf's ``(branch, code)`` to the label's own carriers through the label
    join of the aggregate's subquery, adding no join to ``library_shelf``: ``Vault``'s only label names a
    shelf that does not exist, so both its aggregates are ``NULL`` and it sorts
    where the direction places a ``NULL``, still listed. One statement serves
    the page.
    """
    _seed_shelf_labels()
    vault = models.Branch.objects.create(name="Vault")
    models.ShelfLabel.objects.create(text="vault-zz", branch=vault, shelf_code="ZZ")

    with CaptureQueriesContext(connection) as captured:
        data = assert_graphql_success(
            f"{{ allLibraryBranches(orderBy: [{{shelfLabels: {{shelf: {direction}}}}}]) "
            "{ name } }",
        )

    assert [
        json_at(row, "name") for row in json_list(data, "allLibraryBranches")
    ] == _ordered_with_missing(
        direction,
        ["Central", "Annex"],
        "Vault",
    ), data
    sql = captured_sql(captured)
    assert table_reads(sql, "library_branch", "library_shelflabel", "library_shelf") == {
        "library_branch": 1,
        "library_shelflabel": 0,
        "library_shelf": 0,
    }, sql
    # Django 6 quotes the subquery aliases (``"U0"``); 5.2 does not. ``V1`` is the label the
    # aggregate's own subquery joined.
    branch_sql = sql[0].replace('"U0"', "U0").replace('"V1"', "V1")
    correlation = 'U0."branch_id" = (V1."branch_id") AND U0."code" = (V1."shelf_code")'
    assert branch_sql.count('JOIN "library_shelflabel" V1 ON') == 2, branch_sql
    assert branch_sql.count(correlation) == 2, branch_sql
    assert 'JOIN "library_shelf"' not in branch_sql, branch_sql


def _filtered_shelf_label_texts(
    filter_input: str,
    client: Client | None = None,
) -> tuple[list[str], list[str]]:
    """Return the label texts ``filter_input`` keeps and the label statements it ran."""
    with CaptureQueriesContext(connection) as captured:
        data = assert_graphql_success(
            f"{{ allLibraryShelfLabelsFiltered(filter: {filter_input}) {{ text }} }}",
            client=client,
        )
    texts = sorted(
        json_str(row, "text") for row in json_list(data, "allLibraryShelfLabelsFiltered")
    )
    return texts, _sql_from_table(captured, "library_shelflabel")


def test_shelf_label_filter_input_publishes_the_foreign_object_key_with_a_boolean_null_test() -> (
    None
):
    """The multi-column ``shelf`` key takes the shelf's primary key and ``isNull`` a Boolean.

    ``ShelfType`` is not a Relay node, so ``exact`` takes one raw ``Int`` primary key
    and ``in`` a list of them; ``isNull`` is the Boolean null test a ``ForeignKey``
    key carries, never an identity.
    """
    fields = _introspect_input_fields("ShelfLabelFilterShelfFilterInputType")

    assert fields == {
        "exact": {"kind": "SCALAR", "name": "Int", "ofType": None},
        "in": {"kind": "LIST", "name": None, "ofType": {"kind": "NON_NULL", "name": None}},
        "isNull": {"kind": "SCALAR", "name": "Boolean", "ofType": None},
    }, fields


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("staff", "is_null", "expected"),
    [
        (False, True, ["annex-s9", "central-zz"]),
        (False, False, ["annex-b2", "central-a1", "central-c3"]),
        (True, True, ["central-zz"]),
        (
            True,
            False,
            [
                "annex-b2",
                "annex-s9",
                "central-a1",
                "central-c3",
            ],
        ),
    ],
    ids=[
        "anonymous-true",
        "anonymous-false",
        "staff-true",
        "staff-false",
    ],
)
def test_shelf_labels_filter_shelf_isnull_over_the_shelves_the_viewer_sees(
    *,
    staff: bool,
    is_null: bool,
    expected: list[str],
) -> None:
    """``shelf: { isNull }`` asks whether a label reaches a shelf ``ShelfType`` shows the viewer.

    ``central-zz`` names no shelf, so it is null for everyone; anonymous viewers do
    not see the ``secret`` shelf, so ``annex-s9`` is null for them and not for staff.
    The answer is one ``library_shelflabel`` statement whose visibility test
    correlates on both carriers and joins no ``library_shelf``.
    """
    create_users(1)
    _seed_shelf_labels()
    models.ShelfLabel.objects.create(
        text="central-zz",
        branch=models.Branch.objects.get(name="Central"),
        shelf_code="ZZ",
    )
    client = None
    if staff:
        client = Client()
        client.force_login(get_user_model().objects.get(username="staff_1"))

    texts, label_sql = _filtered_shelf_label_texts(
        f"{{ shelf: {{ isNull: {'true' if is_null else 'false'} }} }}",
        client,
    )

    assert texts == expected, texts
    assert len(label_sql) == 1, label_sql
    # Django 6 quotes the subquery alias (``"U0"``); 5.2 does not.
    sql = label_sql[0].replace('"U0"', "U0")
    assert 'U0."branch_id" = ("library_shelflabel"."branch_id")' in sql, sql
    assert 'U0."code" = ("library_shelflabel"."shelf_code")' in sql, sql
    assert "JOIN" not in sql, sql


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("lookup", "shelves", "expected"),
    [
        ("exact", ["central_a1"], ["central-a1"]),
        ("exact", ["annex_a1"], []),
        ("exact", ["secret"], []),
        ("in", ["central_a1", "secret"], ["central-a1"]),
        ("in", ["annex_a1", "central_c3"], ["central-c3"]),
    ],
    ids=[
        "exact-central-a1",
        "exact-same-code-other-branch",
        "exact-hidden",
        "in-visible-and-hidden",
        "in-same-code-other-branch-and-visible",
    ],
)
def test_shelf_labels_filter_shelf_key_matches_both_carriers_and_never_a_hidden_shelf(
    *,
    lookup: str,
    shelves: list[str],
    expected: list[str],
) -> None:
    """``shelf: { exact }`` / ``{ in }`` match the shelf's ``(branch, code)``, hiding ``secret``.

    ``Annex`` also holds an ``"A1"`` shelf, which no label names: ``central-a1``
    matches only ``Central``'s ``"A1"``. The anonymous viewer's key naming the
    hidden ``secret`` shelf matches nothing, as a missing shelf would. Each answer
    is one ``library_shelflabel`` statement.
    """
    _seed_shelf_labels()
    pks = {
        "annex_a1": models.Shelf.objects.create(
            branch=models.Branch.objects.get(name="Annex"),
            code="A1",
        ).pk,
        "central_a1": models.Shelf.objects.get(branch__name="Central", code="A1").pk,
        "central_c3": models.Shelf.objects.get(branch__name="Central", code="C3").pk,
        "secret": models.Shelf.objects.get(topic="secret").pk,
    }
    value = (
        str(pks[shelves[0]])
        if lookup == "exact"
        else "[" + ", ".join(str(pks[name]) for name in shelves) + "]"
    )

    texts, label_sql = _filtered_shelf_label_texts(f"{{ shelf: {{ {lookup}: {value} }} }}")

    assert texts == expected, texts
    assert len(label_sql) == 1, label_sql


_SHELF_LABEL_SHELF_CODES = (
    "query { allLibraryShelfLabels(orderBy: [{ text: ASC }]) { text shelf { code } } }"
)


@pytest.mark.django_db
def test_shelf_label_on_a_hidden_shelf_reads_its_shelf_as_missing_for_anonymous() -> None:
    """A listed label whose non-null ``shelf`` the viewer cannot see is a masked error.

    ``ShelfLabelType`` keeps every label (the cascade helper cannot walk the
    multi-column ``shelf``), so ``annex-s9`` is listed while ``ShelfType`` hides
    its shelf: the relation resolves as a missing row, the non-null ``shelf`` field
    is a completion error at that label's path, masked by the default error policy,
    and the non-null list nulls ``data``.
    """
    _seed_shelf_labels()

    payload = graphql_payload(_SHELF_LABEL_SHELF_CODES)
    correlation_id = json_str(payload, "errors", 0, "extensions", "correlationId")

    assert re.fullmatch(r"[0-9a-f]{32}", correlation_id), correlation_id
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": "An unexpected error occurred.",
                "locations": [{"line": 1, "column": 64}],
                "path": ["allLibraryShelfLabels", 1, "shelf"],
                "extensions": {"correlationId": correlation_id},
            },
        ],
    }, payload


@pytest.mark.django_db
def test_shelf_label_on_a_hidden_shelf_serves_its_shelf_to_staff() -> None:
    """Staff see the ``secret`` shelf, so every label answers with its shelf."""
    create_users(1)
    _seed_shelf_labels()
    client = Client()
    client.force_login(get_user_model().objects.get(username="staff_1"))

    payload = graphql_payload(_SHELF_LABEL_SHELF_CODES, client=client)

    assert payload == {
        "data": {
            "allLibraryShelfLabels": [
                {"text": "annex-b2", "shelf": {"code": "B2"}},
                {"text": "annex-s9", "shelf": {"code": "S9"}},
                {"text": "central-a1", "shelf": {"code": "A1"}},
                {"text": "central-c3", "shelf": {"code": "C3"}},
            ],
        },
    }, payload


@pytest.mark.parametrize(
    "input_name",
    ["BookInput", "BookPartialInput"],
    ids=["create", "partial"],
)
def test_book_write_inputs_omit_the_non_editable_archive_genres(input_name: str) -> None:
    """``archiveGenres`` is absent from the generated ``Book`` input; ``genres`` is present.

    ``Book.archive_genres`` is a forward many-to-many declared
    ``editable=False``. The editable ``genres`` beside it is the control: a
    generator that stopped reading ``editable`` would publish both.
    """
    fields = _introspect_input_fields(input_name)

    assert "genres" in fields, fields
    assert "archiveGenres" not in fields, fields


@pytest.mark.parametrize("name", ["optionalAttachment", "spareImage"], ids=["blank", "null"])
def test_media_specimen_create_input_requiredness_reads_blank_and_null_separately(
    name: str,
) -> None:
    """Each optional file column is optional through its own arm of the requiredness rule.

    ``optionalAttachment`` is ``blank=True`` only and ``spareImage`` is
    ``null=True`` only, and each renders as a nullable ``Upload``; the required
    ``attachment`` control is pinned by
    ``test_uploads_api.py::test_media_specimen_input_exposes_upload_over_http``.
    """
    fields = _introspect_input_fields("MediaSpecimenInput")

    assert fields[name] == {"kind": "SCALAR", "name": "Upload", "ofType": None}, fields


# ===========================================================================
# Multi-table update writes: every table as an UPDATE, a deleted row ``conflict``
# ===========================================================================

_DESK_UPDATE_INPUTS = {
    "updateLendingDesk": "LendingDeskPartialInput",
    "updateLendingDeskViaForm": "LendingDeskFormPartialInput",
    "updateLendingDeskViaSerializer": "LendingDeskSerializerPartialInput",
}


def _desk_update_mutation(mutation: str) -> type[DjangoMutation]:
    """The mutation class the rebuilt schema serves, read off its module at test time."""
    return {
        "updateLendingDesk": library_schema.UpdateLendingDesk,
        "updateLendingDeskViaForm": library_schema.UpdateLendingDeskViaForm,
        "updateLendingDeskViaSerializer": library_schema.UpdateLendingDeskViaSerializer,
    }[mutation]


def _post_desk_update(mutation: str, desk: models.LendingDesk) -> tuple[object, list[str]]:
    """Rename ``desk`` and change its window count; return the payload and the SQL."""
    query = (
        f"mutation($id: ID!, $d: {_DESK_UPDATE_INPUTS[mutation]}!) {{ "
        f"{mutation}(id: $id, data: $d) {{ result {{ name windowCount }} "
        "errors { field messages codes } } }"
    )
    with CaptureQueriesContext(connection) as captured:
        data = assert_graphql_success(
            query,
            variables={"id": desk.pk, "d": {"name": "Renamed Desk", "windowCount": 9}},
        )
    return json_at(data, mutation), [query["sql"] for query in captured.captured_queries]


def _stored_desk(desk_pk: int | None) -> tuple[list[tuple[str, int]], list[str]]:
    """The desk's stored columns, and its parent ``Venue`` row's name alone."""
    return (
        list(
            models.LendingDesk._base_manager.filter(pk=desk_pk).values_list(
                "name",
                "window_count",
            ),
        ),
        list(models.Venue._base_manager.filter(pk=desk_pk).values_list("name", flat=True)),
    )


#: A desk update's statements in every flavor: the locate (and its post-lock re-read where
#: rows lock), then both tables UPDATEd inside the write's own savepoint (the forced update's,
#: or the serializer save's), the re-fetch.
_DESK_UPDATE = [
    "SAVEPOINT",
    "SAVEPOINT",
    'SELECT "library_lendingdesk"',
    *post_lock_reread_shapes("library_lendingdesk", 1),
    "SAVEPOINT",
    'UPDATE "library_venue"',
    'UPDATE "library_lendingdesk"',
    "RELEASE",
    'SELECT "library_lendingdesk"',
    "RELEASE",
    "RELEASE",
]

#: The pipeline's tail after a write it refuses: its rollback and releases.
_REFUSED_TAIL = ["ROLLBACK", "RELEASE", "RELEASE"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("mutation", "update_fields"),
    [
        pytest.param(
            "updateLendingDesk",
            frozenset(
                {
                    "name",
                    "opened_on",
                    "lead_ticket",
                    "window_count",
                },
            ),
            id="updateLendingDesk",
        ),
        pytest.param(
            "updateLendingDeskViaForm",
            frozenset(
                {
                    "name",
                    "opened_on",
                    "lead_ticket",
                    "window_count",
                },
            ),
            id="updateLendingDeskViaForm",
        ),
        pytest.param(
            "updateLendingDeskViaSerializer",
            None,
            id="updateLendingDeskViaSerializer",
        ),
    ],
)
def test_lending_desk_update_writes_both_tables_over_http(
    mutation: str,
    update_fields: frozenset[str] | None,
) -> None:
    """A ``LendingDesk`` update writes its ``Venue`` table and its own, each as an ``UPDATE``.

    The model and ``ModelForm`` flavors save the multi-table row with ``force_update`` and
    every loaded non-key column of both tables in ``update_fields``, which a ``pre_save``
    receiver sees: Django's update-only save on each table, so the statements are the two
    ``UPDATE`` s a plain save runs. The serializer flavor's DRF save is a plain one
    (``update_fields=None``) with the same two statements.
    """
    desk = models.LendingDesk.objects.create(name="Desk", window_count=2)
    seen: list[object] = []

    def _record(sender: object, **kwargs: object) -> None:
        del sender
        seen.append(kwargs["update_fields"])

    pre_save.connect(_record, sender=models.LendingDesk, weak=False)
    try:
        result, sql = _post_desk_update(mutation, desk)
    finally:
        _ = pre_save.disconnect(_record, sender=models.LendingDesk)

    assert result == {"result": {"name": "Renamed Desk", "windowCount": 9}, "errors": []}
    assert seen == [update_fields]
    assert statement_shapes(sql) == _DESK_UPDATE
    assert _stored_desk(desk.pk) == ([("Renamed Desk", 9)], ["Renamed Desk"])


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("mutation", "deleted", "writes"),
    [
        pytest.param(
            "updateLendingDesk",
            "row",
            [
                "SAVEPOINT",
                'UPDATE "library_venue"',
                "ROLLBACK",
                "RELEASE",
                'SELECT "library_lendingdesk"',
            ],
            id="updateLendingDesk-row",
        ),
        pytest.param(
            "updateLendingDesk",
            "desk-table",
            [
                "SAVEPOINT",
                'UPDATE "library_venue"',
                'UPDATE "library_lendingdesk"',
                "ROLLBACK",
                "RELEASE",
                'SELECT "library_lendingdesk"',
            ],
            id="updateLendingDesk-desk-table",
        ),
        pytest.param(
            "updateLendingDeskViaForm",
            "row",
            [
                "SAVEPOINT",
                'UPDATE "library_venue"',
                "ROLLBACK",
                "RELEASE",
                'SELECT "library_lendingdesk"',
            ],
            id="updateLendingDeskViaForm-row",
        ),
        pytest.param(
            "updateLendingDeskViaForm",
            "desk-table",
            [
                "SAVEPOINT",
                'UPDATE "library_venue"',
                'UPDATE "library_lendingdesk"',
                "ROLLBACK",
                "RELEASE",
                'SELECT "library_lendingdesk"',
            ],
            id="updateLendingDeskViaForm-desk-table",
        ),
        pytest.param(
            "updateLendingDeskViaSerializer",
            "row",
            [
                "SAVEPOINT",
                'UPDATE "library_venue"',
                'INSERT "library_venue"',
                'INSERT "library_lendingdesk"',
                "RELEASE",
            ],
            id="updateLendingDeskViaSerializer-row",
        ),
        pytest.param(
            "updateLendingDeskViaSerializer",
            "desk-table",
            [
                "SAVEPOINT",
                'UPDATE "library_venue"',
                'UPDATE "library_lendingdesk"',
                'INSERT "library_lendingdesk"',
                "RELEASE",
            ],
            id="updateLendingDeskViaSerializer-desk-table",
        ),
    ],
)
def test_lending_desk_update_of_a_row_deleted_after_authorization_is_conflict_over_http(
    mutation: str,
    deleted: str,
    writes: list[str],
    delete_after_authorization: DeleteAfterAuthorization,
) -> None:
    """A ``LendingDesk`` update whose row is deleted after authorization is ``conflict``.

    ``row`` deletes the whole multi-table row (its ``Venue`` parent with it); ``desk-table``
    deletes only the desk's own table (``keep_parents=True``). The model and ``ModelForm``
    flavors UPDATE each table with ``update_fields`` named, so the table that matches no row
    raises Django's zero-row signal inside the forced update's savepoint and nothing is
    INSERTed: neither the vanished parent row nor the desk row is re-created. The
    serializer flavor's DRF save keeps Django's update-else-insert and re-INSERTs the row,
    which its write witness answers with ``conflict``. Every flavor rolls the transaction
    back, the stand-in delete with it, so the stored desk is as before the request.
    """
    desk = models.LendingDesk.objects.create(name="Desk", window_count=2)
    before = _stored_desk(desk.pk)
    delete_after_authorization(
        _desk_update_mutation(mutation),
        (lambda: models.Venue._base_manager.filter(pk=desk.pk).delete())
        if deleted == "row"
        else (lambda: models.LendingDesk._base_manager.get(pk=desk.pk).delete(keep_parents=True)),
    )

    result, sql = _post_desk_update(mutation, desk)

    assert result == {"result": None, "errors": CONFLICT_ERRORS}
    assert statement_shapes_after_last_delete(sql) == [*writes, *_REFUSED_TAIL]
    assert _stored_desk(desk.pk) == before


@pytest.mark.django_db
@pytest.mark.parametrize("mutation", list(_DESK_UPDATE_INPUTS))
def test_lending_desk_update_out_of_range_id_is_not_found_over_http(mutation: str) -> None:
    """A desk update ``id`` past ``Venue.id``'s range is the not-found error; the desk is kept.

    ``LendingDeskType`` is non-Relay, so the ``id`` is the raw primary key, the
    ``venue_ptr`` parent link. The id is held to the integer range the database stores
    for ``Venue.id``, the column the link stores, before the locate query runs, never
    reaching it as a backend ``OverflowError``.
    """
    desk = models.LendingDesk.objects.create(name="Desk", window_count=2)
    before = _stored_desk(desk.pk)

    data = assert_graphql_success(
        f"mutation($id: ID!, $d: {_DESK_UPDATE_INPUTS[mutation]}!) {{ "
        f"{mutation}(id: $id, data: $d) {{ result {{ name }} errors {{ field messages }} }} }}",
        variables={"id": str(2**70), "d": {"name": "Renamed Desk"}},
    )

    assert json_at(data, mutation) == {
        "result": None,
        "errors": [{"field": "id", "messages": ["No matching row found."]}],
    }
    assert _stored_desk(desk.pk) == before


@pytest.mark.django_db
def test_lending_desk_update_naming_a_ticket_that_vanished_with_the_row_is_conflict_over_http(
    delete_after_authorization: DeleteAfterAuthorization,
) -> None:
    """A desk update naming its lead ticket, deleted whole with its tickets, is ``conflict``.

    The stand-in deletes the multi-table desk through its ``Venue`` parent after
    authorization, and the ``CASCADE`` takes the repair ticket the input names as
    ``leadTicketId``. The relation lookup refuses the ticket; the pipeline probes the located
    desk (through its own table), finds it gone and answers ``conflict`` on ``id`` instead of
    the relation's ``invalid``. The transaction rolls back: the desk, its venue row and its
    ticket are stored as before.
    """
    desk = models.LendingDesk.objects.create(name="Desk", window_count=2)
    ticket = models.RepairTicket.objects.create(code="T-1", venue=desk)
    _ = models.Venue._base_manager.filter(pk=desk.pk).update(lead_ticket=ticket)

    def stored() -> object:
        return (
            _stored_desk(desk.pk),
            list(models.Venue._base_manager.filter(pk=desk.pk).values_list("lead_ticket_id")),
            models.RepairTicket._base_manager.filter(venue_id=desk.pk).count(),
        )

    before = stored()
    delete_after_authorization(
        library_schema.UpdateLendingDesk,
        lambda: models.Venue._base_manager.filter(pk=desk.pk).delete(),
    )

    with CaptureQueriesContext(connection) as captured:
        data = assert_graphql_success(
            "mutation($id: ID!, $d: LendingDeskPartialInput!) { "
            "updateLendingDesk(id: $id, data: $d) { result { name } "
            "errors { field messages codes } } }",
            variables={"id": desk.pk, "d": {"name": "Renamed Desk", "leadTicketId": ticket.pk}},
        )

    assert json_at(data, "updateLendingDesk") == {"result": None, "errors": CONFLICT_ERRORS}
    sql = [query["sql"] for query in captured.captured_queries]
    assert statement_shapes_after_last_delete(sql) == [
        'SELECT "library_repairticket"',
        'SELECT "library_lendingdesk"',
        *_REFUSED_TAIL,
    ]
    assert select_tables_after_last_delete(sql) == [
        '"library_repairticket"',
        '"library_lendingdesk"',
    ]
    assert stored() == before


# ===========================================================================
# A key into a parent-link chain: typed and checked through the column it stores
# ===========================================================================

_KIOSK_FAULT_CREATES = {
    "createKioskFault": "KioskFaultInput",
    "createKioskFaultViaForm": "KioskFaultFormInput",
    "createKioskFaultViaSerializer": "KioskFaultSerializerInput",
}


@pytest.mark.parametrize("mutation", list(_KIOSK_FAULT_CREATES))
def test_kiosk_fault_inputs_type_the_kiosk_key_from_the_column_its_chain_stores(
    mutation: str,
) -> None:
    """``kioskId`` is ``Int!`` in every flavor: the ``Venue.id`` two parent links down.

    ``SelfServeDeskType`` is non-Relay, so the key is a raw id typed from the target's
    primary key, and that key is the ``lendingdesk_ptr`` parent link, which stores
    ``LendingDesk.venue_ptr``, which stores ``Venue.id``. A walk stopping one link short
    lands on ``venue_ptr``, a relation with no scalar.
    """
    fields = _introspect_input_fields(_KIOSK_FAULT_CREATES[mutation])

    assert fields == {
        "kioskId": {"kind": "NON_NULL", "name": None, "ofType": {"kind": "SCALAR", "name": "Int"}},
        "note": {"kind": "NON_NULL", "name": None, "ofType": {"kind": "SCALAR", "name": "String"}},
    }


def _post_kiosk_fault(mutation: str, kiosk_id: int | None) -> object:
    """Create a fault naming ``kiosk_id`` through ``mutation``; return its payload."""
    data = assert_graphql_success(
        f"mutation($d: {_KIOSK_FAULT_CREATES[mutation]}!) {{ {mutation}(data: $d) {{ "
        "result { note kiosk { kioskCode } } errors { field messages codes path } } }",
        variables={"d": {"kioskId": kiosk_id, "note": "Jammed"}},
    )
    return json_at(data, mutation)


@pytest.mark.django_db
@pytest.mark.parametrize("mutation", list(_KIOSK_FAULT_CREATES))
def test_kiosk_fault_create_naming_a_visible_kiosk_stores_it(mutation: str) -> None:
    """A visible kiosk's id stores the fault against that kiosk."""
    _seed_desks()
    kiosk = models.SelfServeDesk.objects.get(name="Lobby Kiosk")

    result = _post_kiosk_fault(mutation, kiosk.pk)

    assert result == {"result": {"note": "Jammed", "kiosk": {"kioskCode": "K-1"}}, "errors": []}
    assert list(models.KioskFault.objects.values_list("kiosk_id", "note")) == [
        (kiosk.pk, "Jammed"),
    ]


@pytest.mark.django_db
@pytest.mark.parametrize("mutation", list(_KIOSK_FAULT_CREATES))
@pytest.mark.parametrize("kiosk", ["hidden", "missing"])
def test_kiosk_fault_create_naming_a_hidden_or_missing_kiosk_is_the_relation_error(
    mutation: str,
    kiosk: str,
) -> None:
    """A kiosk under a closed venue, or no kiosk at all, is the relation error; nothing is written.

    ``SelfServeDeskType`` cascades over its parent links into ``VenueType``, which hides
    venues named ``Closed ...``, so the ``Closed Annex Kiosk`` row exists but is not
    visible; the missing id is one past every venue.
    """
    _seed_desks()
    hidden = models.SelfServeDesk.objects.get(name="Closed Annex Kiosk")
    last = models.Venue.objects.order_by("pk").last()
    assert last is not None
    assert last.pk is not None
    kiosk_id = {"hidden": hidden.pk, "missing": last.pk + 1}[kiosk]

    result = _post_kiosk_fault(mutation, kiosk_id)

    assert result == {
        "result": None,
        "errors": [
            {
                "field": "kioskId",
                "messages": ["Invalid id for relation 'kioskId'."],
                "codes": ["invalid"],
                "path": ["kioskId"],
            },
        ],
    }
    assert not models.KioskFault.objects.exists()


# ===========================================================================
# A serializer write saving a proxy or multi-table child of its model's rows
# ===========================================================================

_FAMILY_DAY = datetime.date(2024, 1, 2)

_VenueT = TypeVar("_VenueT", bound=models.Venue)

#: The request's consumer scenario: what the write does (``scenario``), the class key of
#: the row it saves (``saved``) and, for a create promoting a stored venue, its key.
_FAMILY: dict[str, str] = {}

#: The classes the scenario keys name, rebuilt per request (the proxies are test-local).
_FAMILY_CLASSES: dict[str, type[models.Venue]] = {}


def _proxy_of(base: type[_VenueT], name: str) -> type[_VenueT]:
    """Declare a test-local proxy of ``base``; the registry restore drops it after the test."""
    meta = type("Meta", (), {"proxy": True, "app_label": "library"})
    made = type(name, (base,), {"Meta": meta, "__module__": __name__})
    assert issubclass(made, base)
    return made


def _install_family_classes() -> None:
    """Key the shipped ``Venue`` family and three test-local proxies for the scenario."""
    _FAMILY_CLASSES.update(
        venue=models.Venue,
        venue_proxy=_proxy_of(models.Venue, "SavedVenueProxy"),
        open_venue=models.OpenVenue,
        open_venue_proxy=_proxy_of(models.OpenVenue, "SavedOpenVenueProxy"),
        desk=models.LendingDesk,
        desk_proxy=_proxy_of(models.LendingDesk, "SavedLendingDeskProxy"),
        self_serve=models.SelfServeDesk,
    )


def _child_values(cls: type[models.Venue]) -> dict[str, object]:
    """The local columns a new row of ``cls`` stores beside its ``Venue`` ones."""
    values: dict[str, object] = {}
    if issubclass(cls, models.LendingDesk):
        values["window_count"] = 3
    if issubclass(cls, models.SelfServeDesk):
        values["kiosk_code"] = "K-9"
    return values


def _family_write(instance: models.Venue | None) -> models.Venue:
    """The consumer's ``create()`` / ``update()``: save the scenario's row, return it.

    ``save`` saves a new row of the class (create) or the located row loaded as it
    (update), named ``Saved``. ``promote`` saves a new row of the multi-table class over a
    stored plain ``Venue`` row, turning that row into a child. ``replace`` deletes the
    located row, stores it again through the class and then saves the located instance,
    renamed ``Saved``.
    """
    scenario = _FAMILY["scenario"]
    cls = _FAMILY_CLASSES[_FAMILY["saved"]]
    if scenario == "save":
        if instance is None:
            row = cls(name="Saved", opened_on=_FAMILY_DAY, **_child_values(cls))
        else:
            row = cls._base_manager.get(**{instance._meta.pk.attname: instance.pk})
            row.name = "Saved"
        row.save()
        return row
    if scenario == "promote":
        child = cls(
            pk=int(_FAMILY["promoted"]),
            name="Promoted",
            opened_on=_FAMILY_DAY,
            **_child_values(cls),
        )
        child.save()
        return child
    assert instance is not None
    _ = models.Venue._base_manager.filter(pk=instance.pk).delete()
    cls(pk=instance.pk, name="Replaced", opened_on=_FAMILY_DAY).save()
    instance.name = "Saved"
    instance.save()
    return instance


class FamilySerializer(ModelSerializerBase[models.Venue]):
    """A ``Venue``-family serializer whose ``create()`` / ``update()`` save the scenario's row."""

    @override
    def create(self, validated_data: dict[str, object]) -> models.Venue:
        return _family_write(None)

    @override
    def update(self, instance: models.Venue, validated_data: dict[str, object]) -> models.Venue:
        return _family_write(instance)


class FamilyVenueSerializer(FamilySerializer):
    """The ``Venue`` serializer."""

    class Meta:
        model = models.Venue
        fields = ("name",)


class FamilyOpenVenueSerializer(FamilySerializer):
    """The ``OpenVenue`` proxy's serializer."""

    class Meta:
        model = models.OpenVenue
        fields = ("name",)


class FamilyLendingDeskSerializer(FamilySerializer):
    """The ``LendingDesk`` child's serializer."""

    class Meta:
        model = models.LendingDesk
        fields = ("name",)


def _family_schema() -> DjangoSchema:
    """A serializer create and update per backing model: ``Venue``, a proxy, a child."""

    class VenueNode(DjangoType):
        class Meta:
            model = models.Venue
            fields = ("id", "name")

    class OpenVenueNode(DjangoType):
        class Meta:
            model = models.OpenVenue
            fields = ("id", "name")

    class LendingDeskNode(DjangoType):
        class Meta:
            model = models.LendingDesk
            fields = ("id", "name")

    class CreateVenueFamily(SerializerMutation):
        class Meta:
            serializer_class = FamilyVenueSerializer
            operation = "create"
            permission_classes = []

    class UpdateVenueFamily(SerializerMutation):
        class Meta:
            serializer_class = FamilyVenueSerializer
            operation = "update"
            permission_classes = []

    class CreateOpenVenueFamily(SerializerMutation):
        class Meta:
            serializer_class = FamilyOpenVenueSerializer
            operation = "create"
            permission_classes = []

    class UpdateOpenVenueFamily(SerializerMutation):
        class Meta:
            serializer_class = FamilyOpenVenueSerializer
            operation = "update"
            permission_classes = []

    class CreateLendingDeskFamily(SerializerMutation):
        class Meta:
            serializer_class = FamilyLendingDeskSerializer
            operation = "create"
            permission_classes = []

    class UpdateLendingDeskFamily(SerializerMutation):
        class Meta:
            serializer_class = FamilyLendingDeskSerializer
            operation = "update"
            permission_classes = []

    @strawberry.type
    class Mutation:
        create_venue_family = DjangoMutationField(CreateVenueFamily)
        update_venue_family = DjangoMutationField(UpdateVenueFamily)
        create_open_venue_family = DjangoMutationField(CreateOpenVenueFamily)
        update_open_venue_family = DjangoMutationField(UpdateOpenVenueFamily)
        create_lending_desk_family = DjangoMutationField(CreateLendingDeskFamily)
        update_lending_desk_family = DjangoMutationField(UpdateLendingDeskFamily)

    del VenueNode, OpenVenueNode, LendingDeskNode
    finalize_django_types()
    return DjangoSchema(query=PingQuery, mutation=Mutation, error_policy={"enabled": False})


#: (root field suffix, serializer class name) per backing model.
_FAMILY_BACKINGS = {
    "venue": ("VenueFamily", "FamilyVenueSerializer"),
    "open_venue": ("OpenVenueFamily", "FamilyOpenVenueSerializer"),
    "desk": ("LendingDeskFamily", "FamilyLendingDeskSerializer"),
}


def _post_family(
    backing: str,
    located: int | None,
    *,
    result_fields: str = "name",
) -> tuple[JSONObject, list[str], int]:
    """POST ``backing``'s create, or its update of ``located``.

    Returns the payload, the SQL and the root field's 1-based column in the document.
    """
    suffix, serializer = _FAMILY_BACKINGS[backing]
    result = f"result {{ {result_fields} }} errors {{ field messages codes }}"
    if located is None:
        root = f"create{suffix}"
        document = f"mutation($d: {serializer}Input!) {{ {root}(data: $d) {{ {result} }} }}"
        variables: JSONObject = {"d": {"name": "Sent"}}
    else:
        root = f"update{suffix}"
        document = (
            f"mutation($id: ID!, $d: {serializer}PartialInput!) "
            f"{{ {root}(id: $id, data: $d) {{ {result} }} }}"
        )
        variables = {"id": located, "d": {"name": "Sent"}}
    _install_family_classes()
    schema = _family_schema()
    try:
        with (
            _FAMILY_MOUNT.serving(schema),
            CaptureQueriesContext(connection) as captured,
        ):
            payload = graphql_payload(document, variables=variables, url="/graphql-venue-family/")
    finally:
        _FAMILY_CLASSES.clear()
    return payload, [query["sql"] for query in captured.captured_queries], document.index(root) + 1


def _family_writes(sql: list[str]) -> list[str]:
    """The ``INSERT`` and ``UPDATE`` shapes of ``sql``, in order."""
    return [shape for shape in statement_shapes(sql) if shape.split()[0] in {"INSERT", "UPDATE"}]


def _stored_venues() -> tuple[list[tuple[int | None, str]], list[int | None], list[int | None]]:
    """Every venue's key and name, every desk's key and every kiosk's key."""
    return (
        list(models.Venue._base_manager.order_by("pk").values_list("pk", "name")),
        list(models.LendingDesk._base_manager.order_by("pk").values_list("pk", flat=True)),
        list(models.SelfServeDesk._base_manager.order_by("pk").values_list("pk", flat=True)),
    )


def _plain_venue(name: str) -> int:
    """Store a plain, opened ``Venue`` row; return its key."""
    return saved_pk(models.Venue.objects.create(name=name, opened_on=_FAMILY_DAY))


@pytest.fixture
def family_scenario() -> Generator[dict[str, str], None, None]:
    """The family scenario, cleared after the test."""
    try:
        yield _FAMILY
    finally:
        _FAMILY.clear()


@pytest.fixture
def independent_venue_child(transactional_db: None) -> Generator[type[models.Venue]]:
    """Give a test-local venue child its own key/table; the root fixture restores its registry."""
    _ = transactional_db
    meta = type(
        "Meta",
        (),
        {"app_label": "library", "managed": False, "db_table": "live_independent_venue_child"},
    )
    child = type(
        "IndependentVenueChild",
        (models.Venue,),
        {
            "__module__": __name__,
            "Meta": meta,
            "desk_number": db_models.IntegerField(primary_key=True, default=101),
        },
    )
    assert issubclass(child, models.Venue)
    with connection.schema_editor() as editor:
        editor.create_model(child)
    try:
        yield child
    finally:
        _ = _FAMILY_CLASSES.pop("independent", None)
        with connection.schema_editor() as editor:
            editor.delete_model(child)


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True, reset_sequences=True)
def test_a_serializer_creating_a_child_with_its_own_key_answers_the_backing_row(
    independent_venue_child: type[models.Venue],
    family_scenario: dict[str, str],
) -> None:
    """A created child's independent key does not replace its backing venue's identity."""
    child = independent_venue_child
    _FAMILY_CLASSES["independent"] = child
    family_scenario.update(scenario="save", saved="independent")

    payload, _sql, _column = _post_family("venue", None, result_fields="id name")

    saved = child.objects.get()
    venue = models.Venue.objects.get()
    assert saved.pk != venue.pk
    assert models.Venue._meta.pk.value_from_object(saved) == venue.pk
    assert venue.name == "Saved"
    assert payload == {
        "data": {
            "createVenueFamily": {"result": {"id": venue.pk, "name": "Saved"}, "errors": []},
        },
    }


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True, reset_sequences=True)
def test_a_serializer_updating_a_child_with_its_own_key_answers_the_located_venue(
    independent_venue_child: type[models.Venue],
    family_scenario: dict[str, str],
) -> None:
    """An updated child's independent key does not replace the located venue's identity."""
    child = independent_venue_child
    _ = child.objects.create(name="Before", opened_on=_FAMILY_DAY)
    located = saved_pk(models.Venue.objects.get())
    _FAMILY_CLASSES["independent"] = child
    family_scenario.update(scenario="save", saved="independent")

    payload, _sql, _column = _post_family("venue", located, result_fields="id name")

    saved = child.objects.get()
    venue = models.Venue.objects.get()
    assert saved.pk != venue.pk
    assert models.Venue._meta.pk.value_from_object(saved) == venue.pk
    assert venue.pk == located
    assert venue.name == "Saved"
    assert payload == {
        "data": {
            "updateVenueFamily": {"result": {"id": venue.pk, "name": "Saved"}, "errors": []},
        },
    }


#: (serializer backing, class the consumer saves, desk rows and kiosk rows the
#: created row adds): a proxy, a proxy of a proxy, a multi-table child or grandchild,
#: a proxy of a child.
_FAMILY_SAVES = [
    pytest.param("venue", "venue", 0, 0, id="venue-venue"),
    pytest.param("venue", "open_venue", 0, 0, id="venue-proxy"),
    pytest.param("venue", "open_venue_proxy", 0, 0, id="venue-proxy-of-proxy"),
    pytest.param("venue", "desk", 1, 0, id="venue-child"),
    pytest.param("venue", "desk_proxy", 1, 0, id="venue-proxy-of-child"),
    pytest.param("venue", "self_serve", 1, 1, id="venue-grandchild"),
    pytest.param("open_venue", "open_venue", 0, 0, id="proxy-proxy"),
    pytest.param("open_venue", "open_venue_proxy", 0, 0, id="proxy-proxy-of-proxy"),
    pytest.param("desk", "desk", 1, 0, id="child-child"),
    pytest.param("desk", "desk_proxy", 1, 0, id="child-proxy-of-child"),
    pytest.param("desk", "self_serve", 1, 1, id="child-grandchild"),
]


def _seed_family_kiosk() -> int:
    """Store one ``SelfServeDesk`` row; return its key."""
    return saved_pk(
        models.SelfServeDesk.objects.create(
            name="Kiosk",
            opened_on=_FAMILY_DAY,
            window_count=1,
            kiosk_code="K-0",
        ),
    )


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "backing",
        "saved",
        "desk_rows",
        "kiosk_rows",
    ),
    _FAMILY_SAVES,
)
def test_a_serializer_create_saving_a_row_of_its_models_family_answers_the_inserted_row(
    backing: str,
    saved: str,
    desk_rows: int,
    kiosk_rows: int,
    family_scenario: dict[str, str],
) -> None:
    """A ``create()`` saving a proxy or child row of the model answers that INSERTED row.

    The consumer saves a row of another class and returns it. Django sends its
    ``post_save`` with that class, and each saves the model's rows, so the write witness
    records the save and the returned row is the one observed being INSERTED, and the
    payload answers it; a child or grandchild adds its own tables' rows under the new key.
    """
    _ = _seed_family_kiosk()
    venues, desks, kiosks = _stored_venues()
    family_scenario.update(scenario="save", saved=saved)

    payload, _sql, _column = _post_family(backing, None)

    assert payload == {
        "data": {
            f"create{_FAMILY_BACKINGS[backing][0]}": {"result": {"name": "Saved"}, "errors": []},
        },
    }
    stored_venues, stored_desks, stored_kiosks = _stored_venues()
    [(new, name)] = [entry for entry in stored_venues if entry not in venues]
    assert name == "Saved"
    assert stored_desks == [*desks, *[new] * desk_rows]
    assert stored_kiosks == [*kiosks, *[new] * kiosk_rows]


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db
@pytest.mark.parametrize(
    ("backing", "saved"),
    [pytest.param(*case.values[:2], id=case.id) for case in _FAMILY_SAVES],
)
def test_a_serializer_update_saving_a_row_of_its_models_family_answers_the_updated_row(
    backing: str,
    saved: str,
    family_scenario: dict[str, str],
) -> None:
    """An ``update()`` saving a proxy or child row of the model answers that UPDATED row.

    The consumer saves the located row through another class and returns it. Django
    sends its ``post_save`` with that class, so the write witness records the save, the
    returned row is the one observed being UPDATED, and the payload answers it; no row
    is added to any table.
    """
    located = _seed_family_kiosk()
    _venues, desks, kiosks = _stored_venues()
    family_scenario.update(scenario="save", saved=saved)

    payload, _sql, _column = _post_family(backing, located)

    assert payload == {
        "data": {
            f"update{_FAMILY_BACKINGS[backing][0]}": {"result": {"name": "Saved"}, "errors": []},
        },
    }
    assert _stored_venues() == ([(located, "Saved")], desks, kiosks)


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db
@pytest.mark.parametrize("op", ["create", "update"])
def test_a_proxy_serializer_returning_its_concrete_base_row_is_refused(
    op: str,
    family_scenario: dict[str, str],
) -> None:
    """The ``OpenVenue`` serializer's write returning a plain ``Venue`` row is refused.

    The concrete base is not a subclass of the proxy, so the returned row is not an
    ``OpenVenue`` instance: a ``ConfigurationError``, the write rolled back.
    """
    located = _plain_venue("Located") if op == "update" else None
    before = _stored_venues()
    family_scenario.update(scenario="save", saved="venue")

    payload, _sql, column = _post_family("open_venue", located)

    mutation = f"{op.title()}OpenVenueFamily"
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": (
                    f"SerializerMutation {mutation}: save() returned <Venue: Saved>; the "
                    "serializer's create()/update() must persist and return the written "
                    "OpenVenue row."
                ),
                "locations": [{"line": 1, "column": column}],
                "path": [f"{op}OpenVenueFamily"],
            },
        ],
    }
    assert _stored_venues() == before


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db
@pytest.mark.parametrize(
    ("saved", "writes", "kiosk_rows"),
    [
        pytest.param(
            "desk",
            [
                'UPDATE "library_venue"',
                'UPDATE "library_lendingdesk"',
                'INSERT "library_lendingdesk"',
            ],
            0,
            id="child",
        ),
        pytest.param(
            "self_serve",
            [
                'UPDATE "library_venue"',
                'UPDATE "library_lendingdesk"',
                'INSERT "library_lendingdesk"',
                'INSERT "library_selfservedesk"',
            ],
            1,
            id="grandchild",
        ),
    ],
)
def test_a_create_promoting_a_stored_venue_to_a_child_is_its_insert(
    saved: str,
    writes: list[str],
    kiosk_rows: int,
    family_scenario: dict[str, str],
) -> None:
    """A create saving a child row over a stored plain ``Venue`` answers the child.

    The consumer's ``create()`` saves a new ``LendingDesk`` (or ``SelfServeDesk``) whose key
    is a stored plain venue's: Django UPDATEs the ``Venue`` row and INSERTs the child's own
    table rows, and its ``post_save`` reports ``created=True``. The witness takes that
    answer as the create's INSERT, so the payload answers the promoted row.
    """
    promoted = _plain_venue("Plain")
    family_scenario.update(scenario="promote", saved=saved, promoted=str(promoted))

    payload, sql, _column = _post_family("venue", None)

    assert payload == {
        "data": {"createVenueFamily": {"result": {"name": "Promoted"}, "errors": []}},
    }
    assert _family_writes(sql) == writes
    assert _stored_venues() == ([(promoted, "Promoted")], [promoted], [promoted] * kiosk_rows)


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db
@pytest.mark.parametrize(
    "saved",
    [pytest.param("venue", id="concrete-base"), pytest.param("venue_proxy", id="sibling-proxy")],
)
def test_an_update_restoring_its_row_through_a_class_outside_the_family_answers_the_payload(
    saved: str,
    family_scenario: dict[str, str],
) -> None:
    """A row the ``OpenVenue`` update INSERTs through the concrete base or a sibling is unread.

    The consumer's ``update()`` deletes the located row, stores it again under its key
    through ``Venue`` or another proxy of it, then saves the located ``OpenVenue``, an
    UPDATE. Neither class is a subclass of the proxy, so their INSERT under the
    authorized key is not recorded and is never read as the re-INSERT of a vanished row:
    the observed UPDATE answers the payload.
    """
    located = _plain_venue("Located")
    family_scenario.update(scenario="replace", saved=saved)

    payload, sql, _column = _post_family("open_venue", located)

    assert payload == {
        "data": {"updateOpenVenueFamily": {"result": {"name": "Saved"}, "errors": []}},
    }
    # The restore's update-else-insert, then the located row's UPDATE.
    assert _family_writes(sql) == [
        'UPDATE "library_venue"',
        'INSERT "library_venue"',
        'UPDATE "library_venue"',
    ]
    assert _stored_venues() == ([(located, "Saved")], [], [])


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("hide_kiosk", "expected_descendant", "expected_inherited"),
    [
        pytest.param(
            False,
            ["early", "late", "base"],
            ["base", "early", "late"],
            id="kiosk-shown",
        ),
        pytest.param(
            True,
            ["late", "base", "early"],
            ["late", "base", "early"],
            id="kiosk-hidden",
        ),
    ],
)
def test_related_order_joins_descendant_columns_and_keeps_inherited_orders(
    transport: str,
    *,
    hide_kiosk: bool,
    expected_descendant: list[str],
    expected_inherited: list[str],
) -> None:
    """A short RelatedOrder reaches kiosk columns and retains the inherited sort."""
    ordinary = models.Venue.objects.create(name="First")
    late_code = models.SelfServeDesk.objects.create(name="Middle", kiosk_code="Z")
    early_code = models.SelfServeDesk.objects.create(name="Last", kiosk_code="A")
    for code, venue in (("base", ordinary), ("late", late_code), ("early", early_code)):
        _ = models.RepairTicket.objects.create(code=code, venue=venue)

    class KioskOrder(OrderSet):
        class Meta:
            model = models.SelfServeDesk
            fields = ("name", "kiosk_code")

    class KioskType(DjangoType):
        class Meta:
            model = models.SelfServeDesk
            fields = ("name", "kiosk_code")
            orderset_class = KioskOrder

        if hide_kiosk:

            @classmethod
            @override
            def get_queryset(
                cls,
                queryset: QuerySet[models.SelfServeDesk],
                info: strawberry.Info,
            ) -> QuerySet[models.SelfServeDesk]:
                del cls, info
                return queryset.exclude(name="Last")

    class TicketOrder(OrderSet):
        venue = RelatedOrder(KioskOrder, field_name="venue")

        class Meta:
            model = models.RepairTicket
            fields = ("code",)

    class TicketType(DjangoType):
        class Meta:
            model = models.RepairTicket
            fields = ("code",)
            orderset_class = TicketOrder

    @strawberry.type
    class Query:
        tickets: list[TicketType] = DjangoListField(TicketType)

    finalize_django_types()
    schema = DjangoSchema(query=Query, types=(KioskType,))
    reply = _branch_reads(
        schema,
        """
        {
          descendant: tickets(orderBy:[{venue:{kioskCode:ASC_NULLS_LAST}}, {code:ASC}]) { code }
          inherited: tickets(orderBy:[{venue:{name:ASC_NULLS_LAST}}, {code:ASC}]) { code }
        }
        """,
        transport,
    )

    assert reply == {
        "data": {
            "descendant": [{"code": code} for code in expected_descendant],
            "inherited": [{"code": code} for code in expected_inherited],
        },
    }, reply


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_related_order_reads_its_own_type_beside_a_branch_on_the_continued_path(
    transport: str,
) -> None:
    """``venue: {faults}`` and a branch on the kiosk's ``faults`` each read their own type's rows.

    ``venue`` targets a set over the third level, whose rows sit down the parent links the
    second branch spells out. A term keeps the path its branch declares, so the two never meet:
    the fault one type hides orders its ticket last there, and first where the other type
    shows it.
    """
    for code, note in (("late", "z"), ("early", "a hidden one")):
        kiosk = models.SelfServeDesk.objects.create(name=code, kiosk_code=code)
        _ = models.KioskFault.objects.create(kiosk=kiosk, note=note)
        _ = models.RepairTicket.objects.create(code=code, venue=kiosk)

    class ShownFaultOrder(OrderSet):
        class Meta:
            model = models.KioskFault
            fields = ("note",)

    class ShownFaultType(DjangoType):
        class Meta:
            model = models.KioskFault
            fields = ("note",)
            orderset_class = ShownFaultOrder
            primary = True

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[models.KioskFault],
            info: strawberry.Info,
        ) -> QuerySet[models.KioskFault]:
            del cls, info
            return queryset.exclude(note__contains="hidden")

    class EveryFaultOrder(OrderSet):
        class Meta:
            model = models.KioskFault
            fields = ("note",)

    class EveryFaultType(DjangoType):
        class Meta:
            model = models.KioskFault
            fields = ("note",)
            orderset_class = EveryFaultOrder

    class KioskOrder(OrderSet):
        faults = RelatedOrder(ShownFaultOrder, field_name="faults")

        class Meta:
            model = models.SelfServeDesk
            fields = ("kiosk_code",)

    class KioskType(DjangoType):
        class Meta:
            model = models.SelfServeDesk
            fields = ("kiosk_code",)
            orderset_class = KioskOrder

    class TicketOrder(OrderSet):
        venue = RelatedOrder(KioskOrder, field_name="venue")
        every_fault = RelatedOrder(
            EveryFaultOrder,
            field_name="venue__lendingdesk__selfservedesk__faults",
        )

        class Meta:
            model = models.RepairTicket
            fields = ("code",)

    class TicketType(DjangoType):
        class Meta:
            model = models.RepairTicket
            fields = ("code",)
            orderset_class = TicketOrder

    @strawberry.type
    class Query:
        tickets: list[TicketType] = DjangoListField(TicketType)

    finalize_django_types()
    schema = DjangoSchema(query=Query, types=(KioskType, ShownFaultType, EveryFaultType))
    reply = _branch_reads(
        schema,
        """
        {
          shown: tickets(orderBy:[{venue:{faults:{note:ASC_NULLS_LAST}}}]) { code }
          every: tickets(orderBy:[{everyFault:{note:ASC_NULLS_LAST}}]) { code }
        }
        """,
        transport,
    )

    assert reply == {
        "data": {
            "shown": [{"code": "late"}, {"code": "early"}],
            "every": [{"code": "early"}, {"code": "late"}],
        },
    }, reply


def _hide_last(
    _cls: type[DjangoType],
    queryset: QuerySet[Model],
    _info: object,
) -> QuerySet[Model]:
    return queryset.exclude(name="Last")


def _wire_kiosk_key_order(*parent_links: str, parent_first: bool = False) -> type[DjangoType]:
    """Build a ticket type ordering by the kiosk's key, beside a venue branch on each parent link.

    The kiosk type hides the venue named ``Last``; the venue type hides nothing.
    """

    class KioskOrder(OrderSet):
        class Meta:
            model = models.SelfServeDesk
            fields = ("pk",)

    class VenueOrder(OrderSet):
        class Meta:
            model = models.Venue
            fields = ("name",)

    kiosk = {"kiosk": RelatedOrder(KioskOrder, field_name="venue__lendingdesk")}
    parents = {
        f"parent_{link}": RelatedOrder(VenueOrder, field_name=f"venue__lendingdesk__{link}")
        for link in parent_links
    }
    meta = type("Meta", (), {"model": models.RepairTicket, "fields": ("code",)})
    branches = {**parents, **kiosk} if parent_first else {**kiosk, **parents}
    ticket_order = type("TicketOrder", (OrderSet,), {"Meta": meta, **branches})
    for name, model, orderset, hooks in (
        (
            "KioskType",
            models.SelfServeDesk,
            KioskOrder,
            {"get_queryset": classmethod(_hide_last)},
        ),
        (
            "PlainVenueType",
            models.Venue,
            VenueOrder,
            {},
        ),
    ):
        _ = make_django_type(
            name,
            model,
            ("name",),
            meta_extra={"orderset_class": orderset},
            namespace_extra=hooks,
        )
    return make_django_type(
        "TicketType",
        models.RepairTicket,
        ("code",),
        meta_extra={"orderset_class": ticket_order},
    )


def _wire_venue_key_filter(*desk_links: str, desk_first: bool = False) -> type[DjangoType]:
    """Build a fault type filtering by its venue's key, beside a desk branch on each parent link.

    The venue type hides the venue named ``Last``; the desk type hides nothing.
    """
    venue_filter = _key_filterset(
        "VenueFilter",
        models.Venue,
        {},
        key=NumberFilter(field_name="pk"),
    )
    desk_filter = _key_filterset("DeskFilter", models.LendingDesk, {"name": ["exact"]})
    venue = {"venue": RelatedFilter(venue_filter, field_name="kiosk")}
    desks = {
        f"desk_{link}": RelatedFilter(desk_filter, field_name=f"kiosk__{link}")
        for link in desk_links
    }
    branches = {**desks, **venue} if desk_first else {**venue, **desks}
    for name, model, filterset, hooks in (
        (
            "HiddenVenueType",
            models.Venue,
            venue_filter,
            {"get_queryset": classmethod(_hide_last)},
        ),
        (
            "DeskType",
            models.LendingDesk,
            desk_filter,
            {},
        ),
    ):
        _ = make_django_type(
            name,
            model,
            ("name",),
            meta_extra={"filterset_class": filterset},
            namespace_extra=hooks,
        )
    return _key_type(
        "FaultType",
        models.KioskFault,
        _key_filterset("FaultFilter", models.KioskFault, {}, **branches),
        fields=("note",),
    )


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_an_order_by_the_key_below_a_branch_reads_the_branches_own_type(transport: str) -> None:
    """``kiosk: {pk}`` sorts a hidden kiosk's ticket last, though its key is the greatest."""
    for code, name in (("late", "Middle"), ("early", "Last")):
        kiosk = models.SelfServeDesk.objects.create(name=name, kiosk_code=code)
        _ = models.RepairTicket.objects.create(code=code, venue=kiosk)
    schema = _key_schema(_wire_kiosk_key_order())

    reply = _branch_reads(
        schema,
        "{ rows(orderBy:[{kiosk:{pk:DESC_NULLS_LAST}}]) { edges { node { code } } } }",
        transport,
    )

    assert reply == {
        "data": {"rows": {"edges": [{"node": {"code": "late"}}, {"node": {"code": "early"}}]}},
    }, reply


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_filter_by_the_key_below_a_branch_reads_the_branches_own_type(transport: str) -> None:
    """A venue's key matches its fault flat and nested, and a hidden venue's key matches none."""
    shown, hidden = (
        models.SelfServeDesk.objects.create(name=name, kiosk_code=name)
        for name in ("Middle", "Last")
    )
    _ = models.KioskFault.objects.create(kiosk=shown, note="shown")
    _ = models.KioskFault.objects.create(kiosk=hidden, note="hidden")
    schema = _key_schema(_wire_venue_key_filter())
    kept = {
        f"{{venueKey: {{exact: {shown.pk}}}}}": ["shown"],
        f"{{venue: {{key: {{exact: {shown.pk}}}}}}}": ["shown"],
        f"{{venueKey: {{exact: {hidden.pk}}}}}": [],
        f"{{venue: {{key: {{exact: {hidden.pk}}}}}}}": [],
    }

    assert {where: _key_rows(schema, where, transport, field="note") for where in kept} == kept


@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize("parent_link", ["venue_ptr", "pk"])
@pytest.mark.parametrize("parent_first", [False, True], ids=["kiosk-first", "parent-first"])
def test_a_related_order_on_the_key_another_branch_reaches_is_refused_at_finalize(
    parent_link: str,
    *,
    parent_first: bool,
) -> None:
    """``kiosk: {pk}`` would order by the hidden kiosk's key through the venue type's rows."""
    _ = _wire_kiosk_key_order(parent_link, parent_first=parent_first)
    with pytest.raises(
        ConfigurationError,
        match=(
            rf"'parent_{parent_link}' declares the relation 'venue__lendingdesk__venue_ptr', "
            r"which continues the relation 'venue__lendingdesk' of 'kiosk' into 'venue_ptr'"
        ),
    ):
        finalize_django_types()


@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize("desk_first", [False, True], ids=["venue-first", "desk-first"])
def test_a_related_filter_on_the_key_another_branch_reaches_is_refused_at_finalize(
    *,
    desk_first: bool,
) -> None:
    """``venueKey`` would match a hidden venue's key through the desk type's rows."""
    _ = _wire_venue_key_filter("lendingdesk_ptr", desk_first=desk_first)
    with pytest.raises(
        ConfigurationError,
        match=(
            r"'desk_lendingdesk_ptr' declares the relation 'kiosk__lendingdesk_ptr', "
            r"which continues the relation 'kiosk' of 'venue' into 'lendingdesk_ptr'"
        ),
    ):
        finalize_django_types()


class _KeyedDesk(NamedTuple):
    """A venue keyed by the client's ``code`` and its multi-table child, on their own tables."""

    venue: type[Model]
    desk: type[Model]

    def stored(self) -> tuple[list[tuple[object, ...]], list[tuple[object, ...]]]:
        """Every venue's code and name, and every desk's code and seats."""
        return (
            list(self.venue._base_manager.values_list("code", "name")),
            list(self.desk._base_manager.values_list("code", "seats")),
        )


@pytest.fixture
def keyed_desk(transactional_db: None) -> Generator[_KeyedDesk]:
    """The client-keyed venue and its child desk; no fakeshop model inherits such a parent."""
    del transactional_db

    def declare(name: str, base: type[Model], /, **columns: object) -> type[Model]:
        meta = {"app_label": "library", "managed": False, "db_table": f"live_{name.lower()}"}
        namespace = {"__module__": __name__, "Meta": type("Meta", (), meta), **columns}
        return type(name, (base,), namespace)

    venue = declare(
        "KeyedVenue",
        Model,
        code=db_models.TextField(primary_key=True),
        name=db_models.TextField(blank=True, default=""),
    )
    desk = declare("KeyedDesk", venue, seats=db_models.IntegerField(default=0))
    with model_tables(venue, desk):
        yield _KeyedDesk(venue, desk)


def _create_keyed_desk(desk: type[Model]) -> tuple[JSONObject, list[str]]:
    """POST a create of ``desk`` under the client's key ``K1``; return the payload and the SQL."""

    class KeyedDeskType(DjangoType):
        class Meta:
            model = desk
            fields = ("code", "name", "seats")

    class CreateKeyedDesk(DjangoMutation):
        class Meta:
            model = desk
            fields = ("code", "name", "seats")
            operation = "create"
            permission_classes = []

    @strawberry.type
    class Mutation:
        create_keyed_desk = DjangoMutationField(CreateKeyedDesk)

    del KeyedDeskType
    finalize_django_types()
    schema = DjangoSchema(query=PingQuery, mutation=Mutation, error_policy={"enabled": False})
    with _KEYED_DESK_MOUNT.serving(schema), CaptureQueriesContext(connection) as captured:
        payload = graphql_payload(
            "mutation($d: KeyedDeskInput!) { createKeyedDesk(data: $d) "
            "{ result { code name seats } errors { field messages codes path } } }",
            variables={"d": {"code": "K1", "name": "Desk", "seats": 3}},
            url="/graphql-keyed-desk/",
        )
    return payload, captured_sql(captured)


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_a_child_create_inserts_its_client_keyed_parent_row(keyed_desk: _KeyedDesk) -> None:
    """A create under a free key INSERTs the parent row and the child's, trying no UPDATE."""
    payload, sql = _create_keyed_desk(keyed_desk.desk)

    assert payload == {
        "data": {
            "createKeyedDesk": {
                "result": {"code": "K1", "name": "Desk", "seats": 3},
                "errors": [],
            },
        },
    }
    assert _family_writes(sql) == ['INSERT "live_keyedvenue"', 'INSERT "live_keyeddesk"']
    assert keyed_desk.stored() == ([("K1", "Desk")], [("K1", 3)])


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_a_child_create_never_adopts_a_parent_row_a_competing_writer_keyed_first(
    keyed_desk: _KeyedDesk,
) -> None:
    """A client-keyed parent row stored after the uniqueness check is the ``constraint`` envelope.

    A ``pre_save`` receiver stands in for the competing writer, on the create's own
    connection: its venue rolls back with the create, never updated and adopted as the
    desk's parent.
    """
    venue = keyed_desk.venue

    def insert_competing_venue(**_kwargs: object) -> None:
        _ = venue._base_manager.bulk_create([venue(code="K1", name="Competing")])

    pre_save.connect(insert_competing_venue, sender=keyed_desk.desk, weak=False)
    try:
        payload, sql = _create_keyed_desk(keyed_desk.desk)
    finally:
        _ = pre_save.disconnect(insert_competing_venue, sender=keyed_desk.desk)

    assert payload == {
        "data": {
            "createKeyedDesk": {
                "result": None,
                "errors": [
                    {
                        "field": "__all__",
                        "messages": ["A database constraint was violated."],
                        "codes": ["constraint"],
                        "path": [],
                    },
                ],
            },
        },
    }
    # The competing venue's INSERT, then the create's own, which the taken key refuses.
    assert _family_writes(sql) == ['INSERT "live_keyedvenue"', 'INSERT "live_keyedvenue"']
    assert keyed_desk.stored() == ([], [])


@strawberry.interface
class _Place:
    """The interface each place type below lists beside ``relay.Node``."""

    name: str


#: The place types by published name, each with the model it is declared over.
_PLACE_MODELS: dict[str, type[models.Venue]] = {
    "VenuePlace": models.Venue,
    "OpenVenuePlace": models.OpenVenue,
    "DeskPlace": models.LendingDesk,
    "KioskPlace": models.SelfServeDesk,
}


def _place_type(name: str, model: type[Model], **meta: object) -> type[DjangoType]:
    return make_django_type(
        name,
        model,
        ("id", "name"),
        meta_extra={"interfaces": (relay.Node, _Place), **meta},
    )


def _place_rows() -> dict[str, models.Venue]:
    """One saved row of each class, by name, read back as that class."""
    opened = datetime.date(2020, 1, 1)
    for name, model in (
        ("Hall", models.Venue),
        ("Desk", models.LendingDesk),
        ("Kiosk", models.SelfServeDesk),
    ):
        model.objects.create(name=name, opened_on=opened)
    return {
        "venue": models.Venue.objects.get(name="Hall"),
        "proxy": models.OpenVenue.objects.get(name="Hall"),
        "desk": models.LendingDesk.objects.get(name="Desk"),
        "deferred desk": models.LendingDesk.objects.only("window_count").get(name="Desk"),
        "kiosk": models.SelfServeDesk.objects.get(name="Kiosk"),
    }


def _places_schema(
    types: list[type[DjangoType]],
    rows: list[object],
    *,
    optimizer: bool = True,
) -> DjangoSchema:
    """Answer ``rows`` at interface, ``relay.Node``, union and connection positions."""

    def node_rows() -> list[object]:
        return rows

    # The connection reads its node type off this annotation; the rows are model instances.
    node_rows.__annotations__["return"] = list[relay.Node]

    members: type | UnionType = types[0]
    for member in types[1:]:
        members |= member
    annotations = {
        "places": list[_Place],
        "nodes": list[relay.Node],
        "either": list[Annotated[members, strawberry.union("AnyPlace")]],
    }
    namespace: dict[str, object] = {
        name: strawberry.field(resolver=lambda: rows, graphql_type=annotation)
        for name, annotation in annotations.items()
    }
    namespace["paged"] = relay.connection(relay.ListConnection[relay.Node], resolver=node_rows)
    finalize_django_types()
    extension = DjangoOptimizerExtension()
    return DjangoSchema(
        query=strawberry.type(type("Query", (), namespace)),
        types=types,
        extensions=[lambda: extension] if optimizer else [],
        error_policy={"enabled": False},
    )


_PLACE_READS = """{
  places { __typename }
  nodes { __typename }
  either { ... on Node { __typename } }
  paged { edges { node { __typename } } }
}"""


def _answers(*typenames: str) -> JSONObject:
    rows: list[object] = [{"__typename": name} for name in typenames]
    return {
        "data": {
            "places": rows,
            "nodes": rows,
            "either": rows,
            "paged": {"edges": [{"node": row} for row in rows]},
        },
    }


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("optimizer", [True, False], ids=["optimized", "unoptimized"])
@pytest.mark.parametrize("reverse", [False, True], ids=["parent-first", "child-first"])
@pytest.mark.parametrize(
    ("declared", "answers"),
    [
        pytest.param(
            (
                "VenuePlace",
                "OpenVenuePlace",
                "DeskPlace",
                "KioskPlace",
            ),
            (
                "VenuePlace",
                "OpenVenuePlace",
                "DeskPlace",
                "DeskPlace",
                "KioskPlace",
            ),
            id="a-type-per-class",
        ),
        pytest.param(
            ("VenuePlace", "DeskPlace"),
            (
                "VenuePlace",
                "VenuePlace",
                "DeskPlace",
                "DeskPlace",
                "DeskPlace",
            ),
            id="no-proxy-or-kiosk-type",
        ),
        pytest.param(
            ("VenuePlace", "KioskPlace"),
            (
                "VenuePlace",
                "VenuePlace",
                "VenuePlace",
                "VenuePlace",
                "KioskPlace",
            ),
            id="no-middle-type",
        ),
    ],
)
def test_an_abstract_position_answers_the_type_nearest_the_rows_own_class(
    *,
    mode: str,
    optimizer: bool,
    reverse: bool,
    declared: tuple[str, ...],
    answers: tuple[str, ...],
) -> None:
    """A row answers as the possible type over the nearest model, in either type order.

    The rows are a venue, its proxy, a desk, a desk with deferred columns and a kiosk.
    """
    rows: list[object] = list(_place_rows().values())
    names = declared[::-1] if reverse else declared
    types = [_place_type(name, _PLACE_MODELS[name]) for name in names]

    payload = _branch_reads(_places_schema(types, rows, optimizer=optimizer), _PLACE_READS, mode)

    assert payload == _answers(*answers), payload


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("reverse", [False, True], ids=["primary-first", "secondary-first"])
def test_a_cast_picks_between_two_types_on_one_model_and_over_the_nearest(
    *,
    mode: str,
    reverse: bool,
) -> None:
    """Two types on one model are equally near: ``strawberry.cast`` says which answers.

    A cast also answers a desk as its parent's type, which the nearest rule never does.
    """
    desk = _place_rows()["desk"]
    declared: list[tuple[str, type[Model], dict[str, object]]] = [
        ("VenuePlace", models.Venue, {}),
        ("DeskPlace", models.LendingDesk, {"primary": True}),
        ("StaffDeskPlace", models.LendingDesk, {}),
    ]
    made = {
        name: _place_type(name, model, **meta)
        for name, model, meta in (declared[::-1] if reverse else declared)
    }
    names = ("StaffDeskPlace", "DeskPlace", "VenuePlace")
    rows: list[object] = [strawberry.cast(made[name], copy.copy(desk)) for name in names]

    payload = _branch_reads(_places_schema(list(made.values()), rows), _PLACE_READS, mode)

    assert payload == _answers(*names), payload


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_a_nearer_type_that_declines_a_row_leaves_it_to_its_parents_type() -> None:
    """A nearer type's own ``is_type_of`` is asked, so one that declines hides no row."""

    def decline(_cls: type[DjangoType], _obj: object, _info: object) -> bool:
        return False

    venue_type = _place_type("VenuePlace", models.Venue)
    desk_type = make_django_type(
        "DeskPlace",
        models.LendingDesk,
        ("id", "name"),
        meta_extra={"interfaces": (relay.Node, _Place)},
        namespace_extra={"is_type_of": classmethod(decline)},
    )
    schema = _places_schema([venue_type, desk_type], [_place_rows()["desk"]])

    payload = _branch_reads(schema, _PLACE_READS, "sync")

    assert payload == _answers("VenuePlace"), payload


def _answering_schema(position: type, rows: list[object], types: list[type]) -> DjangoSchema:
    """Answer ``rows`` at one ``position``, under a schema publishing ``types``."""
    finalize_django_types()
    field = strawberry.field(resolver=lambda: rows, graphql_type=list[position])
    return DjangoSchema(
        query=strawberry.type(type("Query", (), {"places": field})),
        types=types,
        error_policy={"enabled": False},
    )


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("published", [True, False], ids=["outside-the-interface", "unpublished"])
def test_a_nearer_type_the_position_cannot_return_leaves_a_row_to_its_parents_type(
    *,
    mode: str,
    published: bool,
) -> None:
    """A registered desk type answers no desk where the position, or the schema, lacks it."""
    venue_type = _place_type("VenuePlace", models.Venue)
    desk_type = make_django_type(
        "DeskPlace",
        models.LendingDesk,
        ("id", "name"),
        meta_extra={"interfaces": (relay.Node,) if published else (relay.Node, _Place)},
    )
    types: list[type] = [venue_type, desk_type] if published else [venue_type]
    schema = _answering_schema(_Place, [_place_rows()["desk"]], types)

    payload = _branch_reads(schema, "{ places { __typename name } }", mode)

    assert (schema.get_type_by_name("DeskPlace") is not None) is published
    assert payload == {
        "data": {"places": [{"__typename": "VenuePlace", "name": "Desk"}]},
    }, payload


@strawberry.interface
class _ChosenPlace:
    """An interface that names its rows' type by Strawberry's own ``resolve_type``."""

    name: str

    @classmethod
    def resolve_type(
        cls,
        _row: object,
        _info: object,
        _interface: object,
    ) -> str:
        return "VenuePlace"


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
def test_an_interfaces_own_resolve_type_names_the_type_of_a_child_row(mode: str) -> None:
    """The type ``resolve_type`` names takes the desk, though the desk has a type there."""
    types: list[type] = [
        make_django_type(name, model, ("name",), meta_extra={"interfaces": (_ChosenPlace,)})
        for name, model in (("VenuePlace", models.Venue), ("DeskPlace", models.LendingDesk))
    ]
    schema = _answering_schema(_ChosenPlace, [_place_rows()["desk"]], types)

    payload = _branch_reads(schema, "{ places { __typename name } }", mode)

    assert payload == {
        "data": {"places": [{"__typename": "VenuePlace", "name": "Desk"}]},
    }, payload


def _fault_kiosk(root: strawberry.Parent[models.KioskFault]) -> models.SelfServeDesk:
    return root.kiosk


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("size", [1, 4])
@pytest.mark.parametrize("reverse", [False, True], ids=["parent-first", "child-first"])
def test_a_relation_published_as_an_interface_answers_the_nearest_type(
    *,
    mode: str,
    size: int,
    reverse: bool,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """``KioskFault.kiosk`` typed as an interface answers the kiosk, in one statement per table.

    A field typed as the parent's own object type still takes the kiosk as a venue.
    """
    for number in range(size):
        kiosk = models.SelfServeDesk.objects.create(name=f"Kiosk {number}", kiosk_code="K")
        models.KioskFault.objects.create(kiosk=kiosk, note=f"Fault {number}")
    names = ["VenuePlace", "DeskPlace", "KioskPlace"]
    types = {
        name: _place_type(name, _PLACE_MODELS[name])
        for name in (names[::-1] if reverse else names)
    }
    fault_type = make_django_type(
        "FaultNode",
        models.KioskFault,
        ("id", "note", "kiosk"),
        node=False,
        namespace_extra={
            "__annotations__": {"kiosk": _Place},
            "venue": strawberry.field(
                resolver=_fault_kiosk,
                graphql_type=types["VenuePlace"],
            ),
        },
    )
    finalize_django_types()
    query = type(
        "Query",
        (),
        {"__annotations__": {"faults": list[fault_type]}, "faults": DjangoListField(fault_type)},
    )
    extension = DjangoOptimizerExtension()
    schema = DjangoSchema(
        query=strawberry.type(query),
        types=list(types.values()),
        extensions=[lambda: extension],
        error_policy={"enabled": False},
    )
    recorded = record_compiled_sql()

    payload = _branch_reads(
        schema,
        "{ faults { note kiosk { __typename name } venue { __typename name } } }",
        mode,
    )

    assert order_free(payload) == order_free(
        {
            "data": {
                "faults": [
                    {
                        "note": f"Fault {number}",
                        "kiosk": {"__typename": "KioskPlace", "name": f"Kiosk {number}"},
                        "venue": {"__typename": "VenuePlace", "name": f"Kiosk {number}"},
                    }
                    for number in range(size)
                ],
            },
        },
    ), payload
    assert len(recorded) == 1, recorded


def _hides(name: str) -> dict[str, object]:
    """A ``get_queryset`` that hides the rows called ``name``."""

    def get_queryset(
        _cls: type[DjangoType],
        queryset: QuerySet[Model],
        _info: object,
    ) -> QuerySet[Model]:
        return queryset.exclude(name=name)

    return {"get_queryset": classmethod(get_queryset)}


class _HeldPlace(NamedTuple):
    """A relation to a place, and the hooked type that answers its rows beside another's."""

    owner: type[Model]
    relation: str
    place: type[models.Venue]
    answers: str
    beside: str


_HELD_PLACES = {
    "a-child-beside-its-parent": _HeldPlace(
        models.KioskFault,
        "kiosk",
        models.SelfServeDesk,
        answers="KioskPlace",
        beside="DeskPlace",
    ),
    "a-model-beside-its-proxy": _HeldPlace(
        models.RepairTicket,
        "venue",
        models.Venue,
        answers="VenuePlace",
        beside="OpenVenuePlace",
    ),
}


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("optimizer", [True, False], ids=["optimized", "unoptimized"])
@pytest.mark.parametrize("reverse", [False, True], ids=["answering-first", "answering-last"])
@pytest.mark.parametrize("held", _HELD_PLACES)
def test_a_relation_published_as_a_union_asks_the_hook_of_the_type_its_rows_answer_as(
    *,
    held: str,
    reverse: bool,
    optimizer: bool,
    mode: str,
) -> None:
    """Both types have a hook, and each hides one place; every row answers as the same type."""
    shape = _HELD_PLACES[held]
    names = (shape.answers, shape.beside)
    members = {
        name: make_django_type(
            name,
            _PLACE_MODELS[name],
            ("id", "name"),
            namespace_extra=_hides(name),
        )
        for name in (names[::-1] if reverse else names)
    }
    first, second = members.values()
    owner_type = make_django_type(
        "PlaceHolder",
        shape.owner,
        ("id", shape.relation),
        node=False,
        namespace_extra={
            "__annotations__": {
                shape.relation: Annotated[first | second | None, strawberry.union("Held")],
            },
        },
    )
    finalize_django_types()
    extension = DjangoOptimizerExtension()
    schema = DjangoSchema(
        query=strawberry.type(
            type(
                "Query",
                (),
                {
                    "__annotations__": {"holders": list[owner_type]},
                    "holders": DjangoListField(owner_type),
                },
            ),
        ),
        extensions=[lambda: extension] if optimizer else [],
        error_policy={"enabled": False},
    )
    for name in ("Open", *names):
        _ = shape.owner._default_manager.create(
            **{shape.relation: shape.place._default_manager.create(name=name)},
            **({"code": name} if shape.owner is models.RepairTicket else {}),
        )

    payload = _branch_reads(
        schema,
        f"{{ holders {{ {shape.relation} {{ __typename ... on Node {{ id }}"
        f" ... on {shape.answers} {{ name }} }} }} }}",
        mode,
    )

    assert "errors" not in payload, payload
    answered = [json_at(row, shape.relation) for row in json_list(payload, "data", "holders")]
    assert [row and (json_at(row, "__typename"), json_at(row, "name")) for row in answered] == [
        (shape.answers, "Open"),
        None,
        (shape.answers, shape.beside),
    ]


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize(
    ("optimizer", "statements"),
    [(True, 1), (False, 5)],
    ids=["optimized", "unoptimized"],
)
@pytest.mark.parametrize(
    ("loaded", "alone"),
    [("OpenVenuePlace", False), ("DeskPlace", False), ("DeskPlace", True)],
    ids=["a-proxy", "a-child", "a-child-whose-type-stands-alone"],
)
def test_a_relation_leading_back_to_a_row_serves_it_as_the_type_asked(
    record_compiled_sql: RecordCompiledSql,
    *,
    loaded: str,
    alone: bool,
    optimizer: bool,
    statements: int,
    mode: str,
) -> None:
    """A resolver's rows are a proxy's or a child's, whose own type's hook the way back skips."""
    venue_type, other_type = (
        make_django_type(
            name,
            _PLACE_MODELS[name],
            ("id", "name", "venuebadge") if name == "VenuePlace" else ("id", "name"),
            namespace_extra=_hides(name),
        )
        for name in ("VenuePlace", loaded)
    )
    held = (
        other_type | None
        if alone
        else Annotated[venue_type | other_type | None, strawberry.union("Held")]
    )
    _ = make_django_type(
        "BadgeType",
        models.VenueBadge,
        ("id", "venue"),
        node=False,
        namespace_extra={"__annotations__": {"venue": held}},
    )
    finalize_django_types()

    def venues() -> object:
        return _PLACE_MODELS[loaded]._default_manager.order_by("pk")

    extension = DjangoOptimizerExtension()
    schema = DjangoSchema(
        query=strawberry.type(
            type(
                "Query",
                (),
                {"venues": strawberry.field(resolver=venues, graphql_type=list[venue_type])},
            ),
        ),
        extensions=[lambda: extension] if optimizer else [],
        error_policy={"enabled": False},
    )
    for name in ("Open", loaded):
        venue = _PLACE_MODELS[loaded]._default_manager.create(
            name=name,
            opened_on=datetime.date(2026, 1, 1),
        )
        _ = models.VenueBadge.objects.create(code=name, venue=venue)
    recorded = record_compiled_sql()

    payload = _branch_reads(
        schema,
        "{ venues { venuebadge { venue { __typename "
        + ("name" if alone else "... on VenuePlace { name }")
        + " } } } }",
        mode,
    )

    answers = [
        None if alone else {"__typename": "VenuePlace", "name": name} for name in ("Open", loaded)
    ]
    assert payload["data"] == {"venues": [{"venuebadge": {"venue": row}} for row in answers]}
    errors = json_list(payload, "errors") if alone else []
    assert [json_at(error, "message") for error in errors] == [
        "Expected value of type 'DeskPlace' but got: <Venue instance>." for _error in errors
    ], payload
    assert len(recorded) == statements, recorded


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("optimizer", [True, False], ids=["optimized", "unoptimized"])
@pytest.mark.parametrize("shape", ["both", "list"])
def test_an_interface_declares_a_relay_types_reverse_relation_by_its_query_name(
    *,
    shape: str,
    optimizer: bool,
    mode: str,
) -> None:
    """``Meta.relation_shapes`` has the list of ``repairticket_set`` resolved, hook and all."""

    def get_queryset(
        _cls: type[DjangoType],
        queryset: QuerySet[Model],
        _info: object,
    ) -> QuerySet[Model]:
        return queryset.exclude(code="hidden")

    ticket_type = make_django_type(
        "TicketNode",
        models.RepairTicket,
        ("id", "code"),
        namespace_extra={"get_queryset": classmethod(get_queryset)},
    )
    ticketed = strawberry.interface(
        type("Ticketed", (), {"__annotations__": {"repairticket": list[ticket_type]}}),
    )
    venue_type = make_django_type(
        "VenueNode",
        models.Venue,
        ("id", "repairticket"),
        meta_extra={
            "interfaces": (relay.Node, ticketed),
            "relation_shapes": {"repairticket": shape},
        },
    )
    finalize_django_types()
    extension = DjangoOptimizerExtension()
    schema = DjangoSchema(
        query=strawberry.type(
            type(
                "Query",
                (),
                {
                    "__annotations__": {"venues": list[venue_type]},
                    "venues": DjangoListField(venue_type),
                },
            ),
        ),
        extensions=[lambda: extension] if optimizer else [],
        error_policy={"enabled": False},
    )
    venue = models.Venue.objects.create(name="Hall")
    for code in ("shown", "hidden"):
        _ = models.RepairTicket.objects.create(code=code, venue=venue)

    payload = _branch_reads(schema, "{ venues { repairticket { code } } }", mode)

    assert payload == {"data": {"venues": [{"repairticket": [{"code": "shown"}]}]}}, payload


class _LinkedDesk(NamedTuple):
    """A venue child naming its own parent link, over a second parent keyed by ``site_code``."""

    site: type[Model]
    desk: type[Model]


@pytest.fixture
def linked_desk(transactional_db: None) -> Generator[_LinkedDesk]:
    """The two-parent desk and its second parent; no fakeshop model has either shape."""
    del transactional_db

    def declare(name: str, bases: tuple[type[Model], ...], /, **columns: object) -> type[Model]:
        meta = {"app_label": "library", "managed": False, "db_table": f"live_{name.lower()}"}
        namespace = {"__module__": __name__, "Meta": type("Meta", (), meta), **columns}
        return type(name, bases, namespace)

    site = declare("LinkedSite", (Model,), site_code=db_models.AutoField(primary_key=True))
    link = db_models.OneToOneField(
        models.Venue,
        on_delete=db_models.CASCADE,
        parent_link=True,
        primary_key=True,
        related_name="+",
    )
    desk = declare("LinkedDesk", (models.Venue, site), at_venue=link)
    with model_tables(site, desk):
        yield _LinkedDesk(site, desk)


def _key_filterset(
    name: str,
    model: type[Model],
    fields: Mapping[str, object],
    **declared: object,
) -> type[FilterSet]:
    meta = type("Meta", (), {"model": model, "fields": fields})
    return type(name, (FilterSet,), {"Meta": meta, **declared})


def _key_type(
    name: str,
    model: type[Model],
    filterset: type[FilterSet] | None = None,
    *,
    fields: tuple[str, ...] = ("id", "name"),
    strategy: object = "model",
) -> type[DjangoType]:
    """A Relay type over ``model`` named ``name``, filtered by ``filterset``."""
    meta: dict[str, object] = {"globalid_strategy": strategy}
    if filterset is not None:
        meta["filterset_class"] = filterset
    return make_django_type(name, model, fields, meta_extra=meta)


def _key_schema(row: type[DjangoType], *, optimizer: bool = True) -> DjangoSchema:
    """A schema whose ``rows`` is a connection over ``row``."""
    finalize_django_types()
    annotation = _connection_type_for(row.__django_strawberry_definition__)
    namespace = {"__annotations__": {"rows": annotation}, "rows": DjangoConnectionField(row)}
    extension = DjangoOptimizerExtension()
    return DjangoSchema(
        query=strawberry.type(type("Query", (), namespace)),
        extensions=[lambda: extension] if optimizer else [],
        error_policy={"enabled": False},
    )


def _key_rows(
    schema: DjangoSchema,
    where: str,
    mode: str,
    *,
    field: str = "id",
) -> list[object]:
    """The ``field`` of each row ``where`` keeps, in key order."""
    document = f"{{ rows(filter: {where}) {{ edges {{ node {{ {field} }} }} }} }}"
    payload = _branch_reads(schema, document, mode)
    assert "errors" not in payload, payload
    edges = json_list(payload, "data", "rows", "edges")
    return [json_at(edge, "node", field.split(maxsplit=1)[0]) for edge in edges]


def _key_refusal(schema: DjangoSchema, where: str, mode: str) -> str:
    """The message a request filtering by ``where`` is refused with."""
    payload = _branch_reads(schema, f"{{ rows(filter: {where}) {{ edges {{ cursor }} }} }}", mode)
    return json_str(payload, "errors", 0, "message")


def _gid(label: str, key: object) -> str:
    return str(relay.GlobalID(f"library.{label}", str(key)))


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("optimizer", [True, False], ids=["optimized", "unoptimized"])
@pytest.mark.parametrize("size", [3, 9])
@pytest.mark.parametrize(
    ("shape", "strategy"),
    [
        ("child", "model"),
        ("child", "type"),
        ("grandchild", "model"),
        ("proxy", "model"),
        ("linked", "model"),
    ],
)
def test_a_relay_child_row_is_found_by_the_id_it_publishes(
    *,
    shape: str,
    strategy: str,
    size: int,
    optimizer: bool,
    mode: str,
    linked_desk: _LinkedDesk,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A multi-table child's inherited ``id`` is filtered by the GlobalID the row answers as ``id``.

    The child's parent link is Django's own, one of two, or declared by hand beside a second
    concrete parent. Each read is one statement over the child's own table at either size.
    """
    model: type[Model] = {
        "child": models.LendingDesk,
        "grandchild": models.SelfServeDesk,
        "proxy": _proxy_of(models.LendingDesk, "DeskProxy"),
        "linked": linked_desk.desk,
    }[shape]
    filterset = _key_filterset("KeyedDeskFilter", model, {"id": ["exact", "in", "isnull"]})
    schema = _key_schema(
        _key_type("KeyedDeskNode", model, filterset, strategy=strategy),
        optimizer=optimizer,
    )
    models.Venue.objects.create(name="Hall")
    for _ in range(size):
        model._default_manager.create(name="Desk")
    published = _key_rows(schema, "{}", mode)
    first, second, *others = published
    kept = {
        f'{{id: {{exact: "{second}"}}}}': [second],
        f'{{id: {{in: ["{second}", "{first}"]}}}}': [first, second],
        f'{{not: {{id: {{exact: "{second}"}}}}}}': [first, *others],
        "{id: {isNull: true}}": [],
        "{id: {isNull: false}}": published,
    }
    table = model._meta.db_table
    recorded = record_compiled_sql()

    assert {where: _key_rows(schema, where, mode) for where in kept} == kept
    assert len(published) == size
    assert table_reads(recorded, table, "library_venue") == {table: 5, "library_venue": 0}


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
def test_a_relay_child_id_filter_refuses_any_other_id(mode: str) -> None:
    """The raw key and the parent's GlobalID are refused; the parent link takes the parent's."""
    _ = _key_type("KeyedVenueNode", models.Venue)
    fields = {"id": ["exact", "in"], "venue_ptr": ["exact"]}
    filterset = _key_filterset("KeyedDeskFilter", models.LendingDesk, fields)
    schema = _key_schema(_key_type("KeyedDeskNode", models.LendingDesk, filterset))
    desk = saved_pk(models.LendingDesk.objects.create(name="Desk"))
    own, parents = _gid("lendingdesk", desk), _gid("venue", desk)
    mismatch = "GlobalID type mismatch: filter expects library.{} but received library.{}".format
    refused = {
        f"{{id: {{exact: {desk}}}}}": f"String cannot represent a non string value: {desk}",
        f'{{id: {{exact: "{parents}"}}}}': mismatch("lendingdesk", "venue"),
        f'{{id: {{in: ["{own}", "{parents}"]}}}}': (
            f"{mismatch('lendingdesk', 'venue')} at index 1"
        ),
        f'{{venuePtr: {{exact: "{own}"}}}}': mismatch("venue", "lendingdesk"),
    }

    assert {where: _key_refusal(schema, where, mode) for where in refused} == refused
    assert _key_rows(schema, f'{{venuePtr: {{exact: "{parents}"}}}}', mode) == [own]


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
def test_a_declared_global_id_filter_on_an_inherited_id_names_the_child_rows(
    mode: str,
) -> None:
    """``GlobalIDFilter(field_name="id")`` on a child's set takes the child's ids alone."""
    filterset = _key_filterset(
        "KeyedKioskFilter",
        models.SelfServeDesk,
        {},
        id=GlobalIDFilter(field_name="id"),
    )
    schema = _key_schema(_key_type("KeyedKioskNode", models.SelfServeDesk, filterset))
    kiosk = saved_pk(models.SelfServeDesk.objects.create(name="Kiosk"))
    own, parents = _gid("selfservedesk", kiosk), _gid("lendingdesk", kiosk)

    assert _key_rows(schema, f'{{id: {{exact: "{own}"}}}}', mode) == [own]
    assert _key_refusal(schema, f'{{id: {{exact: "{parents}"}}}}', mode) == (
        "GlobalID type mismatch: filter expects library.selfservedesk "
        "but received library.lendingdesk"
    )


def _slot_no_decoder_reads(type_cls: type, model: type[Model], root: object) -> str:
    """A callable GlobalID strategy, whose ids the package encodes and never decodes."""
    del type_cls, model, root
    return "desk"


@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize(
    ("fields", "declared"),
    [
        pytest.param({"id": ["exact"]}, {}, id="generated"),
        pytest.param({}, {"id": GlobalIDFilter(field_name="id")}, id="declared"),
    ],
)
def test_a_global_id_filter_on_an_encode_only_child_id_is_refused_at_finalize(
    fields: dict[str, object],
    declared: dict[str, object],
) -> None:
    """No request could decode the ids a ``callable`` strategy publishes, the child's included."""
    filterset = _key_filterset("KeyedDeskFilter", models.LendingDesk, fields, **declared)
    _ = _key_type("KeyedDeskNode", models.LendingDesk, filterset, strategy=_slot_no_decoder_reads)

    with pytest.raises(
        ConfigurationError,
        match=r"'id' targeting KeyedDeskNode, whose globalid strategy is 'callable'",
    ):
        finalize_django_types()


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("strategy", ["model", _slot_no_decoder_reads], ids=["model", "callable"])
def test_a_declared_column_filter_compares_the_raw_key_of_a_relay_child(
    strategy: object,
    mode: str,
) -> None:
    """A ``NumberFilter`` on the inherited ``id`` takes the raw key and orders by it."""
    filterset = _key_filterset(
        "KeyedDeskFilter",
        models.LendingDesk,
        {},
        id=NumberFilter(field_name="id"),
        after=NumberFilter(field_name="id", lookup_expr="gt"),
    )
    schema = _key_schema(
        _key_type("KeyedDeskNode", models.LendingDesk, filterset, strategy=strategy),
    )
    one = saved_pk(models.LendingDesk.objects.create(name="One"))
    _ = models.LendingDesk.objects.create(name="Two")

    assert _key_rows(schema, f"{{id: {{exact: {one}}}}}", mode, field="name") == ["One"]
    assert _key_rows(schema, f"{{after: {{gt: {one}}}}}", mode, field="name") == ["Two"]


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize(
    ("wired", "where"),
    [
        pytest.param(True, "{{kioskId: {{exact: {}}}}}", id="flat"),
        pytest.param(True, "{{kiosk: {{id: {{exact: {}}}}}}}", id="nested"),
        pytest.param(True, "{{atKiosk: {{exact: {}}}}}", id="declared"),
        pytest.param(False, "{{atKiosk: {{exact: {}}}}}", id="declared-into-an-unwired-set"),
    ],
)
def test_a_filter_across_a_relation_to_a_child_takes_the_child_id(
    *,
    wired: bool,
    where: str,
    mode: str,
) -> None:
    """``KioskFault.kiosk``'s id is the kiosk's GlobalID, never its parent desk's.

    A leaf the fault's own set declares onto the key names the kiosk's type whether or not
    a type wires the kiosk's set.
    """
    kiosk_set = _key_filterset("FaultKioskFilter", models.SelfServeDesk, {"id": ["exact"]})
    _ = _key_type("FaultKioskNode", models.SelfServeDesk, kiosk_set if wired else None)
    fault_set = _key_filterset(
        "KioskFaultFilter",
        models.KioskFault,
        {},
        kiosk=RelatedFilter(kiosk_set, field_name="kiosk"),
        at_kiosk=GlobalIDFilter(field_name="kiosk__id"),
    )
    schema = _key_schema(
        _key_type("FaultNode", models.KioskFault, fault_set, fields=("id", "note")),
    )
    models.Venue.objects.create(name="Hall")
    one, two = (models.SelfServeDesk.objects.create(name=name) for name in ("One", "Two"))
    models.KioskFault.objects.create(kiosk=one, note="on one")
    models.KioskFault.objects.create(kiosk=two, note="on two")
    own, parents = (f'"{_gid(label, two.pk)}"' for label in ("selfservedesk", "lendingdesk"))

    assert _key_rows(schema, where.format(own), mode, field="note") == ["on two"]
    assert _key_refusal(schema, where.format(parents), mode) == (
        "GlobalID type mismatch: filter expects library.selfservedesk "
        "but received library.lendingdesk"
    )


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("over_the_parent", [False, True], ids=["own-set", "set-over-the-parent"])
def test_a_second_parents_key_is_a_column_of_the_child(
    linked_desk: _LinkedDesk,
    *,
    over_the_parent: bool,
    mode: str,
) -> None:
    """``site_code`` keys the desk's second parent, not the desk, so its filter is an ``Int``.

    The set over that parent, wired to the desk, reads the desk's key as the desk's own does.
    """
    set_model = linked_desk.site if over_the_parent else linked_desk.desk
    filterset = _key_filterset("SiteCodeFilter", set_model, {"site_code": ["exact"]})
    schema = _key_schema(
        _key_type("LinkedDeskNode", linked_desk.desk, filterset, fields=("id", "site_code")),
    )
    desks = linked_desk.desk._default_manager
    own = _gid("linkeddesk", saved_pk(desks.create(name="One", site_code=90001)))
    desks.create(name="Two", site_code=90002)

    assert _key_rows(schema, "{siteCode: {exact: 90001}}", mode) == [own]
    assert _key_refusal(schema, f'{{siteCode: {{exact: "{own}"}}}}', mode) == (
        f'Int cannot represent non-integer value: "{own}"'
    )


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
def test_a_child_with_its_own_key_filters_the_inherited_id_as_a_column(
    independent_venue_child: type[models.Venue],
    mode: str,
) -> None:
    """A child keyed by ``desk_number`` publishes that key, so ``Venue.id`` is no id of its rows."""
    filterset = _key_filterset(
        "OwnKeyFilter",
        independent_venue_child,
        {"desk_number": ["exact"], "id": ["exact"]},
    )
    schema = _key_schema(
        _key_type("OwnKeyNode", independent_venue_child, filterset, fields=("name",)),
    )
    independent_venue_child._default_manager.create(name="Desk")
    venue = saved_pk(models.Venue.objects.get(name="Desk"))
    own = _gid("independentvenuechild", 101)

    assert _key_rows(schema, f'{{deskNumber: {{exact: "{own}"}}}}', mode) == [own]
    assert _key_rows(schema, f"{{id: {{exact: {venue}}}}}", mode) == [own]


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
def test_a_non_relay_child_id_filter_is_the_plain_column(mode: str) -> None:
    """A kiosk type that is no node publishes ``id: Int``, and its set's ``id`` takes that."""
    kiosk_set = _key_filterset("PlainKioskFilter", models.SelfServeDesk, {"id": ["exact", "gt"]})
    make_django_type(
        "PlainKiosk",
        models.SelfServeDesk,
        ("id", "name"),
        node=False,
        meta_extra={"filterset_class": kiosk_set},
    )
    kiosk = RelatedFilter(kiosk_set, field_name="kiosk")
    fault_set = _key_filterset("KioskFaultFilter", models.KioskFault, {}, kiosk=kiosk)
    fault = _key_type("FaultNode", models.KioskFault, fault_set, fields=("id", "note", "kiosk"))
    schema = _key_schema(fault)
    one, two = (models.SelfServeDesk.objects.create(name=name) for name in ("One", "Two"))
    models.KioskFault.objects.create(kiosk=one, note="on one")
    models.KioskFault.objects.create(kiosk=two, note="on two")
    pk = saved_pk(one)

    exact = f"{{kiosk: {{id: {{exact: {pk}}}}}}}"
    assert _key_rows(schema, exact, mode, field="kiosk { id }") == [{"id": pk}]
    assert _key_rows(schema, f"{{kioskId: {{gt: {pk}}}}}", mode, field="note") == ["on two"]


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db
def test_a_relay_child_id_publishes_the_lookups_a_global_id_answers() -> None:
    """``"__all__"`` on the inherited ``id`` expands to ``exact``, ``in`` and ``isNull`` alone."""
    filterset = _key_filterset("KeyedDeskFilter", models.LendingDesk, {"id": "__all__"})
    schema = _key_schema(_key_type("KeyedDeskNode", models.LendingDesk, filterset))
    bag = '__type(name: "KeyedDeskFilterIdFilterInputType") { inputFields { name } }'

    payload = _branch_reads(schema, f"{{ {bag} }}", "sync")

    assert payload == {
        "data": {
            "__type": {"inputFields": [{"name": "exact"}, {"name": "in"}, {"name": "isNull"}]},
        },
    }


@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize("lookup", ["gt", "range"])
def test_an_ordering_lookup_on_a_relay_child_id_is_refused_at_finalize(lookup: str) -> None:
    """A GlobalID has no order, so naming one on the inherited ``id`` fails the build."""
    filterset = _key_filterset("KeyedDeskFilter", models.LendingDesk, {"id": ["exact", lookup]})
    _ = _key_type("KeyedDeskNode", models.LendingDesk, filterset)

    with pytest.raises(
        ConfigurationError,
        match=rf"lookup '{lookup}' is not supported on the Relay node's own primary key 'id'",
    ):
        finalize_django_types()


class _KeyedByRelation(NamedTuple):
    """A Relay type whose id reads a relation by name, and a relation that reaches its rows."""

    model: type[Model]
    key: str
    mark: str
    source: type[Model]
    accessor: str
    declared: dict[str, object]


def _keyed_kiosk(key: str) -> _KeyedByRelation:
    return _KeyedByRelation(
        model=models.SelfServeDesk,
        key=key,
        mark="kiosk_code",
        source=models.LendingDesk,
        accessor="selfservedesk",
        declared={"__annotations__": {key: relay.NodeID[int]}},
    )


def _patron_attr(_cls: type[DjangoType]) -> str:
    return "patron"


def _keyed_profile(**declared: object) -> _KeyedByRelation:
    return _KeyedByRelation(
        model=models.PatronProfile,
        key="patron",
        mark="postal_code",
        source=models.Patron,
        accessor="profile",
        declared=declared,
    )


_KEYED_BY_RELATION = {
    "parent-link": _keyed_kiosk("lendingdesk_ptr"),
    "ancestor-link": _keyed_kiosk("venue_ptr"),
    "one-to-one-key": _keyed_profile(__annotations__={"patron": relay.NodeID[int]}),
    "resolve-id-attr": _keyed_profile(resolve_id_attr=classmethod(_patron_attr)),
    "foreign-key": _KeyedByRelation(
        model=models.RepairTicket,
        key="venue",
        mark="code",
        source=models.Venue,
        accessor="lead_ticket",
        declared={"__annotations__": {"venue": relay.NodeID[int]}},
    ),
}


def _seed_keyed_by_relation(model: type[Model]) -> None:
    """Rows marked ``own`` and ``other``; what ``own`` points at prints as the key of ``other``."""
    if model is models.SelfServeDesk:
        own, other = (
            models.SelfServeDesk.objects.create(name=mark, kiosk_code=mark)
            for mark in ("own", "other")
        )
        models.Venue.objects.filter(pk=own.pk).update(name=str(other.pk))
    elif model is models.PatronProfile:
        other_patron = models.Patron.objects.create(name="other")
        own_patron = models.Patron.objects.create(name=str(other_patron.pk))
        models.PatronProfile.objects.create(patron=own_patron, postal_code="own")
        models.PatronProfile.objects.create(patron=other_patron, postal_code="other")
    else:
        other_venue = models.Venue.objects.create(name="other")
        own_venue = models.Venue.objects.create(name=str(other_venue.pk))
        for venue, mark in ((own_venue, "own"), (other_venue, "other")):
            ticket = models.RepairTicket.objects.create(venue=venue, code=mark)
            models.Venue.objects.filter(pk=venue.pk).update(lead_ticket=ticket)


def _row_id_schema(
    model: type[Model],
    mark: str,
    *,
    optimizer: bool = True,
    **positions: tuple[object, object],
) -> DjangoSchema:
    """Serve ids at ``positions`` (each an annotation and its field) and take them back.

    ``node`` and ``nodes`` read by id, ``change`` and ``remove`` write ``model``.
    """

    def write(operation: str, **meta: object) -> type[DjangoMutation]:
        options: dict[str, object] = {
            "model": model,
            "operation": operation,
            "permission_classes": [],
            **meta,
        }
        return type(operation.title(), (DjangoMutation,), {"Meta": type("Meta", (), options)})

    mutation = {
        "change": DjangoMutationField(write("update", fields=(mark,))),
        "remove": DjangoMutationField(write("delete")),
    }
    finalize_django_types()
    query = {
        "node": (relay.Node | None, DjangoNodeField()),
        "nodes": (list[relay.Node | None], DjangoNodesField()),
        **positions,
    }
    annotations = {name: annotation for name, (annotation, _field) in query.items()}
    fields = {name: field for name, (_annotation, field) in query.items()}
    extension = DjangoOptimizerExtension()
    return DjangoSchema(
        query=strawberry.type(type("Query", (), {"__annotations__": annotations, **fields})),
        mutation=strawberry.type(type("Mutation", (), mutation)),
        extensions=[lambda: extension] if optimizer else [],
        error_policy={"enabled": False},
    )


def _list_of(type_cls: type[DjangoType]) -> tuple[object, object]:
    return list[type_cls], DjangoListField(type_cls)


def _page_of(type_cls: type[DjangoType]) -> tuple[object, object]:
    annotation = _connection_type_for(type_cls.__django_strawberry_definition__)
    return annotation, DjangoConnectionField(type_cls)


def _keyed_by_relation_schema(shape: _KeyedByRelation, *, optimizer: bool = True) -> DjangoSchema:
    node = make_django_type("Keyed", shape.model, (shape.mark,), namespace_extra=shape.declared)
    source = make_django_type("Source", shape.source, (shape.accessor,), node=False)
    return _row_id_schema(
        shape.model,
        shape.mark,
        optimizer=optimizer,
        rows=_list_of(node),
        page=_page_of(node),
        sources=_list_of(source),
    )


def _sent_ids(shape: _KeyedByRelation, schema: DjangoSchema, mode: str) -> dict[str, JSONObject]:
    """The id a list, a connection and a relation each send for each row, by its mark."""
    row = f"{{ id mark: {to_camel_case(shape.mark)} }}"
    below = f"{{ row: {to_camel_case(shape.accessor)} {row} }}"
    document = f"{{ rows {row} page {{ edges {{ node {row} }} }} sources {below} }}"
    payload = _branch_reads(schema, document, mode)
    assert "errors" not in payload, payload
    positions = {
        "rows": json_list(payload, "data", "rows"),
        "page": [json_at(edge, "node") for edge in json_list(payload, "data", "page", "edges")],
        "sources": [json_at(each, "row") for each in json_list(payload, "data", "sources")],
    }
    return {
        position: {json_str(each, "mark"): json_str(each, "id") for each in sent}
        for position, sent in positions.items()
    }


class _IdUse(NamedTuple):
    """A request taking a sent id: its document, its field, the row it answers, the rows left."""

    document: str
    field: str
    answered: str
    left: list[str]


_ID_USES = {
    "node": _IdUse(
        '{ node(id: "$id") { id ... on $type { mark: $mark } } }',
        "node",
        "own",
        ["other", "own"],
    ),
    "nodes": _IdUse(
        '{ nodes(ids: ["$id"]) { id ... on $type { mark: $mark } } }',
        "nodes",
        "own",
        ["other", "own"],
    ),
    "update": _IdUse(
        'mutation { change(id: "$id", data: { $mark: "written" }) '
        "{ node { id mark: $mark } errors { messages } } }",
        "change",
        "written",
        ["other", "written"],
    ),
    "delete": _IdUse(
        'mutation { remove(id: "$id") { node { id mark: $mark } errors { messages } } }',
        "remove",
        "own",
        ["other"],
    ),
}


def _used(
    schema: DjangoSchema,
    use: _IdUse,
    gid: str,
    type_name: str,
    mark: str,
    mode: str,
) -> object:
    """What ``use`` of ``gid`` answers under its field."""
    document = Template(use.document).substitute(
        id=gid,
        type=type_name,
        mark=to_camel_case(mark),
    )
    return _branch_reads(schema, document, mode)


def _use_answer(use: _IdUse, gid: str) -> JSONObject:
    row: JSONObject = {"id": gid, "mark": use.answered}
    answers: dict[str, JSONObject] = {
        "node": {"node": row},
        "nodes": {"nodes": [row]},
        "change": {"change": {"node": row, "errors": []}},
        "remove": {"remove": {"node": row, "errors": []}},
    }
    return {"data": answers[use.field]}


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("optimizer", [True, False], ids=["optimized", "unoptimized"])
@pytest.mark.parametrize("shape", _KEYED_BY_RELATION)
def test_an_id_naming_a_relation_carries_its_column_wherever_a_row_is_sent(
    shape: str,
    *,
    optimizer: bool,
    mode: str,
) -> None:
    """A relation's name and its column are one spelling, so no id carries the related ``str()``."""
    keyed = _KEYED_BY_RELATION[shape]
    _seed_keyed_by_relation(keyed.model)
    schema = _keyed_by_relation_schema(keyed, optimizer=optimizer)
    label = keyed.model._meta.model_name or ""
    ids = {
        str(read_attr(row, keyed.mark)): _gid(label, read_attr(row, f"{keyed.key}_id"))
        for row in keyed.model._default_manager.all()
    }

    assert _sent_ids(keyed, schema, mode) == {"rows": ids, "page": ids, "sources": ids}


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("used", _ID_USES)
@pytest.mark.parametrize("shape", _KEYED_BY_RELATION)
def test_an_id_naming_a_relation_reads_and_writes_its_own_row(
    shape: str,
    used: str,
    mode: str,
) -> None:
    """The row the id was sent for answers it, never the one its related object prints as."""
    keyed, use = _KEYED_BY_RELATION[shape], _ID_USES[used]
    _seed_keyed_by_relation(keyed.model)
    schema = _keyed_by_relation_schema(keyed)
    sent = f"{{ rows {{ id mark: {to_camel_case(keyed.mark)} }} }}"
    rows = json_list(_branch_reads(schema, sent, mode), "data", "rows")
    gid = {json_str(row, "mark"): json_str(row, "id") for row in rows}["own"]

    assert _used(schema, use, gid, "Keyed", keyed.mark, mode) == _use_answer(use, gid)
    stored = keyed.model._default_manager.values_list(keyed.mark, flat=True)
    assert sorted(stored) == use.left


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("shape", _KEYED_BY_RELATION)
def test_an_id_naming_a_relation_loads_no_related_row(
    shape: str,
    mode: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The column is on the row, so the ids of a list cost the list's one statement."""
    keyed = _KEYED_BY_RELATION[shape]
    _seed_keyed_by_relation(keyed.model)
    schema = _keyed_by_relation_schema(keyed)
    sql = record_compiled_sql()

    payload = _branch_reads(schema, "{ rows { id } }", mode)

    assert "errors" not in payload, payload
    assert statement_counts(sql) == {keyed.model._meta.db_table: 1}


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
def test_an_id_naming_the_parent_link_is_read_off_the_relation_that_stores_it(
    mode: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A fault stores its kiosk's key, which is that id, so ``kiosk { id }`` joins no kiosk."""
    _seed_keyed_by_relation(models.SelfServeDesk)
    kiosks = {kiosk.kiosk_code: saved_pk(kiosk) for kiosk in models.SelfServeDesk.objects.all()}
    for note, pk in kiosks.items():
        models.KioskFault.objects.create(kiosk_id=pk, note=note)
    keyed = _KEYED_BY_RELATION["parent-link"]
    _ = make_django_type("Keyed", keyed.model, (keyed.mark,), namespace_extra=keyed.declared)
    fault = make_django_type("Fault", models.KioskFault, ("note", "kiosk"), node=False)
    schema = _desks_schema(fault)
    sql = record_compiled_sql()

    payload = _branch_reads(schema, "{ desks { note kiosk { id } } }", mode)

    assert order_free(payload) == order_free(
        {
            "data": {
                "desks": [
                    {"note": note, "kiosk": {"id": _gid("selfservedesk", pk)}}
                    for note, pk in kiosks.items()
                ],
            },
        },
    )
    assert statement_counts(sql) == {"library_kioskfault": 1}
    assert tables_named(sql, "library_selfservedesk") == []


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db
def test_an_instance_of_the_type_keeps_the_id_its_attribute_holds() -> None:
    """A resolver's own ``Ticket(venue=...)`` has no column beside the value it was built with."""
    venue = models.Venue.objects.create(name="Hall")
    row = models.RepairTicket.objects.create(venue=venue, code="stored")
    ticket = make_django_type(
        "Ticket",
        models.RepairTicket,
        ("code",),
        namespace_extra={"__annotations__": {"venue": relay.NodeID[int]}},
    )

    def both() -> list[object]:
        return [row, object_result(ticket, venue=venue.pk, code="built")]

    finalize_django_types()
    field = strawberry.field(resolver=both, graphql_type=list[ticket])
    schema = DjangoSchema(
        query=strawberry.type(type("Query", (), {"tickets": field})),
        error_policy={"enabled": False},
    )

    gid = _gid("repairticket", venue.pk)
    assert _branch_reads(schema, "{ tickets { id code } }", "sync") == {
        "data": {"tickets": [{"id": gid, "code": "stored"}, {"id": gid, "code": "built"}]},
    }


class _Hit(NamedTuple):
    """A venue a search index answers: no ``Venue`` row, so it has no column."""

    pk: int
    name: str


def _accept_any(_cls: type[DjangoType], _value: object, _info: object) -> bool:
    return True


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db
def test_a_plain_object_keeps_the_id_its_attribute_holds() -> None:
    """An object a declared ``is_type_of`` accepts answers the attribute the slot names (``pk``)."""
    venue = models.Venue.objects.create(name="Hall")
    found = make_django_type(
        "Found",
        models.Venue,
        ("name",),
        namespace_extra={"is_type_of": classmethod(_accept_any)},
    )

    def both() -> list[object]:
        rows: list[object] = [venue, _Hit(pk=saved_pk(venue), name="Hit")]
        return rows

    finalize_django_types()
    field = strawberry.field(resolver=both, graphql_type=list[found])
    schema = DjangoSchema(
        query=strawberry.type(type("Query", (), {"found": field})),
        error_policy={"enabled": False},
    )

    gid = _gid("venue", venue.pk)
    assert _branch_reads(schema, "{ found { id name } }", "sync") == {
        "data": {"found": [{"id": gid, "name": "Hall"}, {"id": gid, "name": "Hit"}]},
    }


def _venue_ids_schema(child: type[models.Venue], *, optimizer: bool) -> DjangoSchema:
    """Publish ``child``'s row ``own`` as a venue: a resolver's row, and the one behind its badge.

    A plain venue ``other`` holds the number that keys the child's row.
    """
    models.Venue.objects.create(pk=_DESK_NUMBER, name="other")
    own = child._default_manager.create(desk_number=_DESK_NUMBER, name="own")
    models.VenueBadge.objects.create(code="badge", venue=own)
    venue = make_django_type("PlainVenue", models.Venue, ("name",))
    _ = make_django_type("Badge", models.VenueBadge, ("venue",), node=False)
    desk = make_django_type("Desk", child, ("venuebadge",))
    return _row_id_schema(
        models.Venue,
        "name",
        optimizer=optimizer,
        rows=(list[venue], strawberry.field(resolver=lambda: [own])),
        desks=_list_of(desk),
        page=_page_of(desk),
    )


#: A child's own key far past any ``Venue.id`` a sequence hands out.
_DESK_NUMBER = 900_001


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("optimizer", [True, False], ids=["optimized", "unoptimized"])
def test_a_child_row_sent_as_its_parent_carries_the_parents_key(
    independent_venue_child: type[models.Venue],
    *,
    optimizer: bool,
    mode: str,
) -> None:
    """Django hands back the desk itself as its badge's venue; the id is the venue's, not its own."""
    schema = _venue_ids_schema(independent_venue_child, optimizer=optimizer)
    row: JSONObject = {"id": _gid("venue", models.Venue.objects.get(name="own").pk), "name": "own"}
    badged: JSONObject = {"venuebadge": {"venue": row}}

    document = (
        "{ rows { ...Row } desks { ...Badged } page { edges { node { ...Badged } } } } "
        "fragment Badged on Desk { venuebadge { venue { ...Row } } } "
        "fragment Row on PlainVenue { id name }"
    )
    assert _branch_reads(schema, document, mode) == {
        "data": {"rows": [row], "desks": [badged], "page": {"edges": [{"node": badged}]}},
    }


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("used", _ID_USES)
def test_the_id_of_a_child_row_sent_as_its_parent_reads_and_writes_that_row(
    independent_venue_child: type[models.Venue],
    used: str,
    mode: str,
) -> None:
    """The desk's venue answers the id, never the venue whose key is the desk's own number."""
    use = _ID_USES[used]
    schema = _venue_ids_schema(independent_venue_child, optimizer=True)
    reached = _branch_reads(schema, "{ desks { venuebadge { venue { id name } } } }", mode)
    gid = json_str(reached, "data", "desks", 0, "venuebadge", "venue", "id")

    assert _used(schema, use, gid, "PlainVenue", "name", mode) == _use_answer(use, gid)
    assert sorted(models.Venue.objects.values_list("name", flat=True)) == use.left


class _ReadsTheVenue(NamedTuple):
    """What keeps a desk's ``venuePtr { id }`` from being answered by the desk's own key."""

    venue: dict[str, object] = {}
    desk: dict[str, object] = {}
    hints: dict[str, OptimizerHint] = {}


def _venue_key(_cls: type[DjangoType], root: models.Venue, *, info: object) -> str:
    assert info is not None
    return str(root.pk)


def _venue_number(root: models.Venue) -> int:
    return saved_pk(root)


def _venue_of(root: models.LendingDesk) -> models.Venue:
    return require_instance(read_attr(root, "venue_ptr"), models.Venue)


_VENUE_READERS = {
    "id-resolver": _ReadsTheVenue(
        venue={"id": strawberry.field(resolver=_venue_number)},
    ),
    "resolve-id": _ReadsTheVenue(
        venue={"resolve_id": classmethod(_venue_key)},
    ),
    "relation-resolver": _ReadsTheVenue(hints={"venue_ptr": OptimizerHint()}),
}


def _desks_schema(desk_type: type[DjangoType], *, types: Sequence[type] = ()) -> DjangoSchema:
    """List ``desk_type``'s rows as ``desks``, any unplanned read of a relation an error."""
    query = strawberry.type(
        type(
            "Query",
            (),
            {"__annotations__": {"desks": list[desk_type]}, "desks": DjangoListField(desk_type)},
        ),
    )
    finalize_django_types()
    extension = DjangoOptimizerExtension(strictness="raise")
    return DjangoSchema(
        query=query,
        types=types,
        config=strawberry_config(),
        extensions=[lambda: extension],
        error_policy={"enabled": False},
    )


@pytest.fixture(params=["parents-key", "own-key"])
def desk_note(
    request: pytest.FixtureRequest,
    independent_venue_child: type[models.Venue],
) -> Generator[type[Model]]:
    """A model whose ``kiosk`` stores a desk's key: the one it takes from its venue, or its own."""
    kiosk = {"parents-key": models.SelfServeDesk, "own-key": independent_venue_child}
    meta = {"app_label": "library", "managed": False, "db_table": "live_desk_note"}
    note = type(
        "DeskNote",
        (Model,),
        {
            "__module__": __name__,
            "Meta": type("Meta", (), meta),
            "kiosk": db_models.ForeignKey(
                kiosk[require_instance(read_attr(request, "param"), str)],
                on_delete=db_models.CASCADE,
                related_name="+",
            ),
        },
    )
    with model_tables(note):
        yield note


def _noted_desks(note: type[Model], rows: int) -> list[models.Venue]:
    """Store ``rows`` desks, each with a note, their keys past any the venues hand out."""
    desk_model = require_class(note._meta.get_field("kiosk").related_model, models.Venue)
    key = desk_model._meta.pk.attname
    desks = [
        desk_model._default_manager.create(**{key: _DESK_NUMBER + number}, name=f"desk {number}")
        for number in range(rows)
    ]
    for desk in desks:
        _ = note._default_manager.create(kiosk=desk)
    return desks


def _titled(_cls: type[DjangoType], root: models.Venue, *, info: object) -> str:
    assert info is not None
    return f"titled {root.name}"


def _venue_type(_desk: type[Model]) -> object:
    return make_django_type("PlainVenue", models.Venue, ("name",))


def _titled_venue(_desk: type[Model]) -> object:
    own = {"resolve_id": classmethod(_titled)}
    return make_django_type("PlainVenue", models.Venue, ("name",), namespace_extra=own)


def _venue_or_branch(_desk: type[Model]) -> object:
    venue = make_django_type("PlainVenue", models.Venue, ("name",))
    branch = make_django_type("PlainBranch", models.Branch, ("name",))
    return Annotated[venue | branch, strawberry.union("Place")]


def _any_node(_desk: type[Model]) -> object:
    _ = make_django_type("PlainVenue", models.Venue, ("name",))
    return relay.Node


def _titled_desk(desk: type[Model]) -> type[DjangoType]:
    return make_django_type(
        "TitledDesk",
        desk,
        ("name",),
        namespace_extra={"resolve_id": classmethod(_titled)},
        meta_extra={"primary": False},
    )


def _titled_desk_or_branch(desk: type[Model]) -> object:
    branch = make_django_type("PlainBranch", models.Branch, ("name",))
    return Annotated[_titled_desk(desk) | branch, strawberry.union("Place")]


def _venue_gid(desk: models.Venue) -> str:
    return _gid("venue", read_attr(desk, "id"))


def _titled_venue_gid(desk: models.Venue) -> str:
    return _gid("venue", f"titled {desk.name}")


def _titled_desk_gid(desk: models.Venue) -> str:
    return _gid(desk._meta.model_name or "", f"titled {desk.name}")


class _SentAs(NamedTuple):
    """What a relation to a desk is annotated as, and the id its row is then sent with."""

    annotation: Callable[[type[Model]], object]
    gid: Callable[[models.Venue], str]


_SENT_AS = {
    "parent": _SentAs(_venue_type, _venue_gid),
    "parent-resolve-id": _SentAs(_titled_venue, _titled_venue_gid),
    "union": _SentAs(_venue_or_branch, _venue_gid),
    "interface": _SentAs(_any_node, _venue_gid),
    "union-resolve-id": _SentAs(_titled_desk_or_branch, _titled_desk_gid),
}


def _notes_schema(note: type[Model], annotation: object) -> DjangoSchema:
    """List the notes as ``desks``, each ``kiosk`` published as ``annotation``."""
    note_type = make_django_type(
        "Note",
        note,
        ("kiosk",),
        node=False,
        namespace_extra={"__annotations__": {"kiosk": annotation}},
    )
    return _desks_schema(note_type, types=registry.types_for(models.Venue))


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("rows", [2, 6])
@pytest.mark.parametrize("sent", _SENT_AS)
def test_an_id_the_stored_key_does_not_hold_is_read_off_the_joined_row(
    desk_note: type[Model],
    sent: str,
    rows: int,
    mode: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A desk sent as another type than its own is joined, whole, in the notes' one statement."""
    desks = _noted_desks(desk_note, rows)
    desk_model = type(desks[0])
    _ = make_django_type("PlainDesk", desk_model, ("name",), meta_extra={"primary": True})
    schema = _notes_schema(desk_note, _SENT_AS[sent].annotation(desk_model))
    sql = record_compiled_sql()

    payload = _branch_reads(schema, "{ desks { kiosk { ... on Node { id } } } }", mode)

    assert payload == {
        "data": {"desks": [{"kiosk": {"id": _SENT_AS[sent].gid(desk)}} for desk in desks]},
    }
    assert statement_counts(sql) == {"live_desk_note": 1}


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
def test_a_union_listing_the_desks_own_type_sends_the_desks_key(
    desk_note: type[Model],
    mode: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The desk's type answers before its venue's, in one statement."""
    desks = _noted_desks(desk_note, 2)
    desk_model = type(desks[0])
    venue = make_django_type("PlainVenue", models.Venue, ("name",))
    desk = make_django_type("PlainDesk", desk_model, ("name",))
    schema = _notes_schema(desk_note, Annotated[venue | desk, strawberry.union("Place")])
    sql = record_compiled_sql()

    payload = _branch_reads(schema, "{ desks { kiosk { ... on Node { id } } } }", mode)

    label = desk_model._meta.model_name or ""
    assert payload == {
        "data": {"desks": [{"kiosk": {"id": _gid(label, desk.pk)}} for desk in desks]},
    }
    assert statement_counts(sql) == {"live_desk_note": 1}


def _accept_none(_cls: type[DjangoType], _value: object, _info: object) -> bool:
    return False


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
def test_a_desk_its_own_type_turns_away_is_sent_with_its_venues_key(
    desk_note: type[Model],
    mode: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A declared ``is_type_of`` can leave a listed desk to its venue's type, so it is joined."""
    desks = _noted_desks(desk_note, 2)
    venue = make_django_type("PlainVenue", models.Venue, ("name",))
    desk = make_django_type(
        "PlainDesk",
        type(desks[0]),
        ("name",),
        namespace_extra={"is_type_of": classmethod(_accept_none)},
    )
    schema = _notes_schema(desk_note, Annotated[venue | desk, strawberry.union("Place")])
    sql = record_compiled_sql()

    payload = _branch_reads(schema, "{ desks { kiosk { ... on Node { id } } } }", mode)

    assert payload == {
        "data": {"desks": [{"kiosk": {"id": _venue_gid(desk)}} for desk in desks]},
    }
    assert statement_counts(sql) == {"live_desk_note": 1}


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("venue_model", [models.Venue, models.OpenVenue])
def test_a_desk_its_venues_type_takes_first_is_sent_with_its_venues_key(
    desk_note: type[Model],
    venue_model: type[models.Venue],
    mode: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A venue type's declared ``is_type_of`` asks no nearer type, so the desk is joined for it."""
    desks = _noted_desks(desk_note, 2)
    venue = make_django_type(
        "PlainVenue",
        venue_model,
        ("name",),
        namespace_extra={"is_type_of": classmethod(_accept_any)},
    )
    desk = make_django_type("PlainDesk", type(desks[0]), ("name",))
    schema = _notes_schema(desk_note, Annotated[venue | desk, strawberry.union("Place")])
    sql = record_compiled_sql()

    payload = _branch_reads(schema, "{ desks { kiosk { ... on Node { id } } } }", mode)

    label = venue_model._meta.model_name or ""
    assert payload == {
        "data": {"desks": [{"kiosk": {"id": _gid(label, read_attr(d, "id"))}} for d in desks]},
    }
    assert statement_counts(sql) == {"live_desk_note": 1}


def _unmanaged(name: str, bases: tuple[type[Model], ...], **fields: object) -> type[Model]:
    """A test's own model, its table ``live_<name>`` made by ``model_tables``."""
    table = f"live_{name.lower()}"
    meta = type("Meta", (), {"app_label": "library", "managed": False, "db_table": table})
    return type(name, bases, {"__module__": __name__, "Meta": meta, **fields})


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
def test_a_child_with_no_type_of_its_own_is_sent_with_its_parents_key(
    mode: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The annotation alone says what the row is sent as, whatever type the child has."""
    licence = _unmanaged(
        "DeskLicence",
        (Model,),
        code=db_models.CharField(max_length=20, primary_key=True),
    )
    permit = _unmanaged("DeskPermit", (licence,), id=db_models.BigAutoField(primary_key=True))
    holder = _unmanaged(
        "PermitHolder",
        (Model,),
        permit=db_models.ForeignKey(permit, on_delete=db_models.CASCADE, related_name="+"),
    )
    licence_type = make_django_type("Licence", licence, ("code",))
    holder_type = make_django_type(
        "Holder",
        holder,
        ("permit",),
        node=False,
        namespace_extra={"__annotations__": {"permit": licence_type}},
    )
    codes = ["first", "second"]
    with model_tables(licence, permit, holder):
        for code in codes:
            row = permit._default_manager.create(code=code)
            _ = holder._default_manager.create(permit=row)
        schema = _desks_schema(holder_type)
        sql = record_compiled_sql()

        payload = _branch_reads(schema, "{ desks { permit { id } } }", mode)

    assert payload == {
        "data": {"desks": [{"permit": {"id": _gid("desklicence", code)}} for code in codes]},
    }
    assert statement_counts(sql) == {"live_permitholder": 1}


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
def test_a_parent_link_sent_as_a_farther_ancestor_is_loaded_in_one_batch(
    mode: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A kiosk's desk published as its venue's type is prefetched for the id, never read per row."""
    kiosks = [
        models.SelfServeDesk.objects.create(name=code, kiosk_code=code) for code in ("K1", "K2")
    ]
    venue = make_django_type("PlainVenue", models.Venue, ("name",))
    _ = make_django_type("PlainDesk", models.LendingDesk, ("name",))
    kiosk = make_django_type(
        "PlainKiosk",
        models.SelfServeDesk,
        ("lendingdesk_ptr",),
        namespace_extra={"__annotations__": {"lendingdesk_ptr": venue}},
    )
    schema = _desks_schema(kiosk)
    sql = record_compiled_sql()

    payload = _branch_reads(schema, "{ desks { lendingdeskPtr { id } } }", mode)

    assert payload == {
        "data": {"desks": [{"lendingdeskPtr": {"id": _venue_gid(each)}} for each in kiosks]},
    }
    assert statement_counts(sql) == {"library_selfservedesk": 1, "library_lendingdesk": 1}


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("rows", [2, 6])
def test_a_desk_reached_back_from_its_own_note_is_sent_with_its_venues_key(
    independent_venue_child: type[models.Venue],
    rows: int,
    mode: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The way back loads no row: the listed desk is read whole, its venue's key with it."""
    note = _unmanaged(
        "SoleNote",
        (Model,),
        kiosk=db_models.OneToOneField(
            independent_venue_child,
            on_delete=db_models.CASCADE,
            related_name="note",
        ),
    )
    venue = make_django_type("PlainVenue", models.Venue, ("name",))
    _ = make_django_type(
        "Note",
        note,
        ("kiosk",),
        node=False,
        namespace_extra={"__annotations__": {"kiosk": venue}},
    )
    desk_type = make_django_type("PlainDesk", independent_venue_child, ("name", "note"))
    with model_tables(note):
        desks = _noted_desks(note, rows)
        schema = _desks_schema(desk_type)
        sql = record_compiled_sql()

        payload = _branch_reads(schema, "{ desks { name note { kiosk { id } } } }", mode)

    assert payload == {
        "data": {
            "desks": [
                {"name": desk.name, "note": {"kiosk": {"id": _venue_gid(desk)}}} for desk in desks
            ],
        },
    }
    assert statement_counts(sql) == {"live_independent_venue_child": 1}


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
def test_a_relation_published_as_a_secondary_type_loads_what_that_type_names(
    desk_note: type[Model],
    mode: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The row is planned as the type it is sent as, so a ``resolve_id`` of its own widens nothing."""
    desk = _noted_desks(desk_note, 1)[0]
    _ = make_django_type("PlainDesk", type(desk), ("name",), meta_extra={"primary": True})
    schema = _notes_schema(desk_note, _titled_desk(type(desk)))
    sql = record_compiled_sql()

    payload = _branch_reads(schema, "{ desks { kiosk { name } } }", mode)

    assert payload == {"data": {"desks": [{"kiosk": {"name": desk.name}}]}}
    assert statement_counts(sql) == {"live_desk_note": 1}
    assert "opened_on" not in _select_list(sql[0])


def _every_row(
    _cls: type[DjangoType],
    queryset: QuerySet[models.Venue],
    _info: object,
) -> QuerySet[models.Venue]:
    return queryset.filter(name__startswith="desk")


def _plain_desk(desk: type[Model]) -> object:
    return make_django_type("PlainDesk", desk, ("name",))


def _hooked_desk(desk: type[Model]) -> object:
    own = {"get_queryset": classmethod(_every_row)}
    return make_django_type("PlainDesk", desk, ("name",), namespace_extra=own)


_DESK_TYPES = {
    "joined": (_plain_desk, {"live_desk_note": 1}),
    "prefetched": (_hooked_desk, {"live_desk_note": 1, "live_independent_venue_child": 1}),
}


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("rows", [2, 6])
@pytest.mark.parametrize("desk_type", _DESK_TYPES)
@pytest.mark.parametrize("desk_note", ["own-key"], indirect=True)
def test_a_child_sent_as_its_parent_loads_the_parents_key_with_its_row(
    desk_note: type[Model],
    desk_type: str,
    rows: int,
    mode: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The desk's own type names no column of the venue's key, joined or prefetched for its hook."""
    desks = _noted_desks(desk_note, rows)
    declare, statements = _DESK_TYPES[desk_type]
    _ = declare(type(desks[0]))
    schema = _notes_schema(desk_note, _venue_type(type(desks[0])))
    sql = record_compiled_sql()

    payload = _branch_reads(schema, "{ desks { kiosk { id name } } }", mode)

    assert payload == {
        "data": {
            "desks": [{"kiosk": {"id": _venue_gid(desk), "name": desk.name}} for desk in desks],
        },
    }
    assert statement_counts(sql) == statements


@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("used", _ID_USES)
@pytest.mark.parametrize("desk_note", ["own-key"], indirect=True)
def test_the_id_of_a_relation_to_a_child_sent_as_its_parent_reads_and_writes_that_row(
    desk_note: type[Model],
    used: str,
    mode: str,
) -> None:
    """The id names the desk's venue, never the venue whose key is the number the note stores."""
    use = _ID_USES[used]
    desk = _noted_desks(desk_note, 1)[0]
    models.Venue.objects.filter(name=desk.name).update(name="own")
    models.Venue.objects.create(pk=_DESK_NUMBER, name="other")
    _ = make_django_type("PlainDesk", type(desk), ("name",))
    note = make_django_type(
        "Note",
        desk_note,
        ("kiosk",),
        node=False,
        namespace_extra={"__annotations__": {"kiosk": _venue_type(type(desk))}},
    )
    schema = _row_id_schema(models.Venue, "name", desks=_list_of(note))
    reached = _branch_reads(schema, "{ desks { kiosk { id } } }", mode)
    gid = json_str(reached, "data", "desks", 0, "kiosk", "id")

    assert _used(schema, use, gid, "PlainVenue", "name", mode) == _use_answer(use, gid)
    assert sorted(models.Venue.objects.values_list("name", flat=True)) == use.left


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize("reader", _VENUE_READERS)
@pytest.mark.parametrize("executor", ["sync", "async"])
@pytest.mark.parametrize("desks", [2, 5])
def test_a_parent_link_whose_key_alone_is_selected_is_loaded_once(
    reader: str,
    executor: str,
    desks: int,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """Where the parent's type or a resolver reads the parent row, one statement loads them all."""
    shape = _VENUE_READERS[reader]
    venue_type = make_django_type(
        "LinkVenue",
        models.Venue,
        ("id", "name"),
        node="resolve_id" in shape.venue,
        namespace_extra=shape.venue,
    )
    own = {"venue_ptr": strawberry.field(resolver=_venue_of, graphql_type=venue_type)}
    desk_type = make_django_type(
        "LinkDesk",
        models.LendingDesk,
        ("window_count", "venue_ptr"),
        node=False,
        meta_extra={"optimizer_hints": shape.hints},
        namespace_extra=own if shape.hints else {},
    )
    schema = _desks_schema(desk_type)
    for number in range(desks):
        _ = models.LendingDesk.objects.create(name=f"desk {number}", window_count=number)
    sql = record_compiled_sql()

    document = "{ desks { windowCount venuePtr { id } } }"
    payload = _branch_reads(schema, document, executor)

    assert "errors" not in payload, payload
    assert len(json_list(payload, "data", "desks")) == desks
    assert all(json_at(row, "venuePtr", "id") for row in json_list(payload, "data", "desks"))
    assert table_reads(sql, "library_lendingdesk", "library_venue") == {
        "library_lendingdesk": 1,
        "library_venue": 1,
    }


def _drafted_ticket(root: models.Venue) -> object:
    return models.RepairTicket(code=f"draft for {root.name}")


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize("desk_model", [models.LendingDesk, models.SelfServeDesk])
@pytest.mark.parametrize("executor", ["sync", "async"])
@pytest.mark.parametrize("desks", [2, 5])
def test_the_way_back_to_a_child_row_plans_no_relation_its_parent_type_answers(
    desk_model: type[models.LendingDesk],
    executor: str,
    desks: int,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The venue behind a desk's badge is read off the desk, its ``leadTicket`` still its type's."""
    ticket_type = make_django_type("LinkTicket", models.RepairTicket, ("code",), node=False)
    drafted = strawberry.field(resolver=_drafted_ticket, graphql_type=ticket_type)
    _ = make_django_type(
        "LinkVenue",
        models.Venue,
        ("name", "lead_ticket"),
        node=False,
        namespace_extra={"lead_ticket": drafted},
    )
    _ = make_django_type("LinkBadge", models.VenueBadge, ("code", "venue"), node=False)
    desk_type = make_django_type("LinkDesk", desk_model, ("name", "venuebadge"), node=False)
    schema = _desks_schema(desk_type)
    for number in range(desks):
        desk = desk_model.objects.create(name=f"desk {number}")
        _ = models.VenueBadge.objects.create(code=f"b-{number}", venue=desk)
    sql = record_compiled_sql()

    document = "{ desks { name venuebadge { code venue { name leadTicket { code } } } } }"
    payload = _branch_reads(schema, document, executor)

    assert payload == {
        "data": {
            "desks": [
                {
                    "name": f"desk {number}",
                    "venuebadge": {
                        "code": f"b-{number}",
                        "venue": {
                            "name": f"desk {number}",
                            "leadTicket": {"code": f"draft for desk {number}"},
                        },
                    },
                }
                for number in range(desks)
            ],
        },
    }
    assert statement_counts(sql) == {desk_model._meta.db_table: 1}
    assert tables_named(sql, "library_repairticket") == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize("executor", ["sync", "async"])
@pytest.mark.parametrize("desks", [2, 5])
def test_the_way_back_to_a_child_row_loads_a_generated_relations_columns_with_the_row(
    executor: str,
    desks: int,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """Only the venue behind the badge selects the ticket's ``code``; the desk's statement loads it."""
    _ = make_django_type("LinkTicket", models.RepairTicket, ("code", "venue"), node=False)
    _ = make_django_type("LinkVenue", models.Venue, ("id", "lead_ticket"), node=False)
    _ = make_django_type("LinkBadge", models.VenueBadge, ("venue",), node=False)
    desk_type = make_django_type(
        "LinkDesk",
        models.LendingDesk,
        ("lead_ticket", "venuebadge"),
        node=False,
    )
    schema = _desks_schema(desk_type)
    keys: list[int | None] = []
    for number in range(desks):
        desk = models.LendingDesk.objects.create(name=f"desk {number}")
        _ = models.VenueBadge.objects.create(code=f"b-{number}", venue=desk)
        desk.lead_ticket = models.RepairTicket.objects.create(code=f"t-{number}", venue=desk)
        desk.save()
        keys.append(desk.pk)
    sql = record_compiled_sql()

    desk_side = "leadTicket { venue { id } }"
    document = f"{{ desks {{ {desk_side} venuebadge {{ venue {{ leadTicket {{ code }} }} }} }} }}"
    payload = _branch_reads(schema, document, executor)

    assert payload == {
        "data": {
            "desks": [
                {
                    "leadTicket": {"venue": {"id": pk}},
                    "venuebadge": {"venue": {"leadTicket": {"code": f"t-{number}"}}},
                }
                for number, pk in enumerate(keys)
            ],
        },
    }
    assert statement_counts(sql) == {"library_lendingdesk": 1}


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize("executor", ["sync", "async"])
@pytest.mark.parametrize("desks", [2, 5])
def test_a_grandchilds_inherited_parent_link_loads_the_parents_in_one_statement(
    executor: str,
    desks: int,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """``venuePtr``, which ``LendingDesk`` declares, joins no kiosk, whatever the number of kiosks."""
    _ = make_django_type("LinkTicket", models.RepairTicket, ("code",), node=False)
    _ = make_django_type("LinkVenue", models.Venue, ("name", "lead_ticket"), node=False)
    desk_type = make_django_type(
        "LinkKiosk",
        models.SelfServeDesk,
        ("kiosk_code", "venue_ptr"),
        node=False,
    )
    schema = _desks_schema(desk_type)
    for number in range(desks):
        desk = models.SelfServeDesk.objects.create(name=f"desk {number}", kiosk_code=f"k-{number}")
        desk.lead_ticket = models.RepairTicket.objects.create(code=f"t-{number}", venue=desk)
        desk.save()
    sql = record_compiled_sql()

    document = "{ desks { kioskCode venuePtr { name leadTicket { code } } } }"
    payload = _branch_reads(schema, document, executor)

    assert payload == {
        "data": {
            "desks": [
                {
                    "kioskCode": f"k-{number}",
                    "venuePtr": {"name": f"desk {number}", "leadTicket": {"code": f"t-{number}"}},
                }
                for number in range(desks)
            ],
        },
    }
    assert statement_counts(sql) == {"library_selfservedesk": 1, "library_venue": 1}
