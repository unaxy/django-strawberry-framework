"""Live GraphQL proof that generated relations lazy-load and read prefetches in async.

``django_strawberry_framework/types/resolvers.py`` grew three async arms that
lazy-load a relation through ``sync_to_async(getattr, thread_sensitive=True)``
when the row arrives unfetched inside a running event loop --
``types/resolvers.py::forward_resolver``,
``types/resolvers.py::reverse_one_to_one_resolver`` and
``types/resolvers.py::many_resolver`` (the last runs its whole manager read in one
``sync_to_async`` hop). Before those arms existed the
relation read raised ``SynchronousOnlyOperation`` and surfaced as a top-level
error, so ``errors is None`` plus an exact ``data`` match IS the regression
assertion here; weakening either half to a bare status check discards the
point of the suite.

Two constraints govern every no-visibility lazy-load case in this module, and
both are load-bearing:

* **The targets must have no custom visibility.** Each lazy-load arm here is the
  ``visibility_type is None`` one (a hooked target routes the read through
  ``_visible_related_object`` or ``_visible_many_rows`` instead), so the relation
  target type must not declare ``get_queryset``. ``LoanType``, ``PatronType`` and
  ``MembershipCardType`` qualify; ``BookType``, ``ShelfType``, ``BranchType`` and ``IssueType`` do
  not, and neither does the products app's ``CategoryType`` -- routing a case
  through any of those lands on the visibility arm instead and silently stops
  covering the intended line while still passing.
* **No optimizer.** Each lazy-load schema below is built WITHOUT
  ``DjangoOptimizerExtension`` on purpose. An installed optimizer plans the
  relation, the row arrives already fetched, ``_will_lazy_load_single`` is
  False, and the async arms never execute.

The prefetched cases invert both constraints on purpose. Their many-side rows
arrive already in Django's prefetch cache - planned by the composed schema's
optimizer, or prefetched by the consumer's own root resolver - and
``many_resolver`` must read each relation kind under the key Django stored it
under. A lookup that missed would still answer the same rows through the
manager, so the planned row counts the statements the request compiles: a
missed cache lookup re-reads through the target hook and moves that count. The
consumer row's ``strictness="raise"`` case witnesses the N+1 probe key: a probe
that misses the cache reports an unplanned N+1. The reverse side of
``VenueSponsor.venues``, declared without ``related_name``, is keyed by its
query name ``venuesponsor`` rather than its
``venuesponsor_set`` accessor. Its target ``VenueSponsorType`` and the
reverse-FK ``repairticket``'s target ``RepairTicketType`` both declare
``get_queryset``, so their unplanned consumer prefetches cross the visibility
arm.

The withdrawn-row cases target the hooked ``VenueBadgeType`` and
``VenueSponsorType`` on purpose, planned and lazy-loaded alike: the rows each
hook hides stay off the async wire through the visibility arms.

The one optimizer-installed lazy-load case arms ``strictness="raise"`` over a
list root the walker cannot plan: the N+1 probe reads only the instance cache,
so the guard names the unplanned relation before Django's sync-only gate fires.

The shipped fakeshop mount at ``examples/fakeshop/config/urls.py`` is the SYNC
view, so -- exactly as ``test_products_visibility_api.py`` does -- this module
supplies its own ``AsyncDjangoGraphQLView`` mount over the app's registered
types rather than inventing throwaway ones.

The hooked single-valued cases read a forward key and a reverse one-to-one whose local
target types hide a row, planned and unplanned, on both executors: an unplanned row is loaded and then
re-read through the hook, a planned one is served from its ``Prefetch`` with no second
read, and ``strictness="warn"`` reports the unplanned loads alone.

The strictness and deferred-key cases declare local ``DjangoType`` classes over library
models under materialized list roots the optimizer cannot plan. A reverse foreign key whose
loaded ``to_field`` key is NULL runs no query, with or without a target hook, so strictness
reports only a keyed read and a deferred key, which the manager reloads. A hooked many side
builds its manager in the same worker hop as the no-hook read, so a deferred ``to_field`` key
(plain, sync-hook and ``async def``-hook targets) and a ``GenericRelation`` on a cold
``ContentType`` cache (the manager looks up its content type) read under async as under sync.
The same rows run over Relay-node types, where the many side is a ``<field>Connection``
sibling that builds its manager in one worker hop too. The sibling probes no instance, so
strictness reports it before the manager is built, a loaded NULL key included.

A ``Manager`` handed to the package is coerced to its ``QuerySet`` in one worker hop under
async: a list or connection field's consumer ``resolver=`` return (plain ``def`` or
``async def``), an optimized root's return and a ``get_queryset`` hook's result, a
``BaseManager`` subclass outside ``Manager`` (as ``BaseManager.from_queryset`` builds) included. A deferred
branch's ``loans_lent`` manager reloads its ``isil`` key in ``all()``, whichever route left
the key unloaded (``.defer``, ``.only``, a ``Prefetch`` queryset one level up, the parent
type's ``get_queryset``), so each row reads under async as under sync, statement for statement.
An optimized root and a list field's ``resolver=`` both read that manager's loans through a
clone holding no related manager's parent: no loan reloads the ``lender_id`` a planned
``.only()`` defers, on any Django version, and a selected ``lender`` is read through its
type's ``get_queryset``, which hides it, never served from the cached branch.
"""

from collections.abc import Callable, Generator
from contextlib import contextmanager

import pytest
import strawberry
from apps.library import models
from apps.library import schema as library_schema
from asgiref.sync import async_to_sync, sync_to_async
from config import schema as config_schema
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.db.models import Model, Prefetch, QuerySet
from django.db.models.manager import BaseManager
from django.utils.functional import SimpleLazyObject
from graphql_client import (
    JSONObject,
    RecordCompiledSql,
    SchemaMount,
    app_tables,
    json_at,
    json_list,
    json_str,
    response_json,
    statement_table,
    table_reads,
    tables_named,
)
from strategy_schemas import make_django_type
from strawberry import relay
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoListField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.filters import FilterSet
from django_strawberry_framework.orders import OrderSet
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import AsyncTestClient
from tests._idioms import declare_django_type

_MOUNT = SchemaMount(__name__, "graphql/", async_route="graphql-async/")
urlpatterns = _MOUNT.urlpatterns


def _seed_loan_graph() -> models.Patron:
    """Create a patron holding two loans, plus the branch/shelf/book chain they need.

    Inline ``Model.objects.create(...)`` rather than a seed helper: the library
    acceptance app has no ``services.py``, so this is the idiom AGENTS.md
    prescribes for the library tier.
    """
    branch = models.Branch.objects.create(name="Async Branch")
    shelf = models.Shelf.objects.create(code="ASYNC-1", branch=branch)
    first = models.Book.objects.create(title="Async First", shelf=shelf)
    second = models.Book.objects.create(title="Async Second", shelf=shelf)
    patron = models.Patron.objects.create(name="Async Patron")
    models.Loan.objects.create(book=first, patron=patron, note="first-note")
    models.Loan.objects.create(book=second, patron=patron, note="second-note")
    return patron


def _seed_card_graph() -> tuple[models.Patron, models.Patron]:
    """Create one patron holding a card and one holding none.

    The absent-card row is what drives ``reverse_one_to_one_resolver``'s
    ``except reverse_does_not_exist: return None`` arm; without it the test
    would only cover the present half.
    """
    with_card = models.Patron.objects.create(name="Patron With Card")
    models.MembershipCard.objects.create(patron=with_card, barcode="CARD-ASYNC-1")
    without_card = models.Patron.objects.create(name="Patron Without Card")
    return with_card, without_card


async def _post_async(schema: strawberry.Schema, query: str) -> JSONObject:
    """POST ``query`` against ``schema`` over the live async mount, returning the payload."""
    with _MOUNT.serving(schema):
        res = await AsyncTestClient().query(query, assert_no_errors=False, url="/graphql-async/")
    assert res.response.status_code == 200
    return response_json(res.response)


@pytest.mark.django_db(transaction=True)
async def test_async_forward_fk_lazy_loads_over_http() -> None:
    """A forward FK on an unfetched row lazy-loads inside the event loop.

    ``Loan.patron`` targets ``PatronType``, which declares no ``get_queryset``,
    so ``forward_resolver`` takes its ``visibility_type is None`` async arm.
    """
    await sync_to_async(_seed_loan_graph)()

    def _build() -> strawberry.Schema:

        @strawberry.type
        class Query:
            async def _loans(self) -> list[models.Loan]:
                return await sync_to_async(list)(models.Loan.objects.order_by("note"))

            loans: list[models.Loan] = strawberry.field(
                resolver=_loans,
                graphql_type=list[library_schema.LoanType],
            )

        return strawberry.Schema(query=Query, config=strawberry_config())

    schema = await sync_to_async(_build)()
    payload = await _post_async(schema, "{ loans { note patron { name } } }")

    assert payload.get("errors") is None, payload
    assert payload["data"] == {
        "loans": [
            {"note": "first-note", "patron": {"name": "Async Patron"}},
            {"note": "second-note", "patron": {"name": "Async Patron"}},
        ],
    }


@pytest.mark.django_db(transaction=True)
async def test_async_many_side_lazy_loads_over_http() -> None:
    """An uncached reverse FK list resolves over async HTTP.

    The worker reads the ``Patron.loans`` manager and evaluates its queryset.
    """
    await sync_to_async(_seed_loan_graph)()

    def _build() -> strawberry.Schema:

        @strawberry.type
        class Query:
            async def _patrons(self) -> list[models.Patron]:
                return await sync_to_async(list)(models.Patron.objects.order_by("name"))

            patrons: list[models.Patron] = strawberry.field(
                resolver=_patrons,
                graphql_type=list[library_schema.PatronType],
            )

        return strawberry.Schema(query=Query, config=strawberry_config())

    schema = await sync_to_async(_build)()
    payload = await _post_async(schema, "{ patrons { name loans { note } } }")

    assert payload.get("errors") is None, payload
    assert payload["data"] == {
        "patrons": [
            {"name": "Async Patron", "loans": [{"note": "first-note"}, {"note": "second-note"}]},
        ],
    }


@pytest.mark.django_db(transaction=True)
async def test_async_strictness_names_an_unplanned_relation_before_the_sync_only_gate() -> None:
    """An armed guard reports the unplanned many side in the event loop, not Django's gate.

    The same ``patrons { loans }`` read as the lazy-load row above, with the
    optimizer installed under ``strictness="raise"`` over the list root it cannot
    plan. The N+1 probe reads only the instance cache, so the guard reaches the
    relation before any lazy load trips Django's ``SynchronousOnlyOperation`` and
    the client reads the actionable relation name, not an async-context error.
    """
    await sync_to_async(_seed_loan_graph)()

    def _build() -> strawberry.Schema:

        @strawberry.type
        class Query:
            async def _patrons(self) -> list[models.Patron]:
                return await sync_to_async(list)(models.Patron.objects.order_by("name"))

            patrons: list[models.Patron] = strawberry.field(
                resolver=_patrons,
                graphql_type=list[library_schema.PatronType],
            )

        optimizer = DjangoOptimizerExtension(strictness="raise")
        return DjangoSchema(
            error_policy={"enabled": False},
            query=Query,
            config=strawberry_config(),
            extensions=[lambda: optimizer],
        )

    schema = await sync_to_async(_build)()
    payload = await _post_async(schema, "{ patrons { name loans { note } } }")

    assert payload["data"] is None, payload
    assert [
        (json_at(error, "message"), json_at(error, "path"))
        for error in json_list(payload, "errors")
    ] == [("Unplanned N+1: loans", ["patrons", 0, "loans"])]


@pytest.mark.django_db(transaction=True)
async def test_async_reverse_one_to_one_lazy_loads_over_http() -> None:
    """A reverse OneToOne lazy-loads inside the event loop, present and absent alike.

    ``Patron.card`` targets ``MembershipCardType``, which declares no
    ``get_queryset``, so ``reverse_one_to_one_resolver`` takes its
    ``visibility_type is None`` async arm. The second row carries no card and
    pins the ``DoesNotExist -> None`` half of that arm.
    """
    await sync_to_async(_seed_card_graph)()

    def _build() -> strawberry.Schema:

        @strawberry.type
        class Query:
            async def _patrons(self) -> list[models.Patron]:
                return await sync_to_async(list)(models.Patron.objects.order_by("pk"))

            patrons: list[models.Patron] = strawberry.field(
                resolver=_patrons,
                graphql_type=list[library_schema.PatronType],
            )

        return strawberry.Schema(query=Query, config=strawberry_config())

    schema = await sync_to_async(_build)()
    payload = await _post_async(schema, "{ patrons { name card { barcode } } }")

    assert payload.get("errors") is None, payload
    assert payload["data"] == {
        "patrons": [
            {"name": "Patron With Card", "card": {"barcode": "CARD-ASYNC-1"}},
            {"name": "Patron Without Card", "card": None},
        ],
    }


def _seed_sponsor_graph() -> None:
    """Three venues, two sponsors over the no-``related_name`` M2M, and three tickets.

    ``VenueSponsor.venues`` declares no ``related_name``: a venue reaches its
    sponsors through the ``venuesponsor_set`` accessor while Django keys the
    prefetched rows under the query name ``venuesponsor``. ``RepairTicket.venue``
    is the reverse-FK control, whose prefetch key IS its accessor; the
    withdrawn ``VOID-`` ticket is hidden by ``RepairTicketType.get_queryset``.
    The ``Idle`` venue has neither sponsors nor tickets, so its prefetch caches
    hold empty querysets.
    """
    annex = models.Venue.objects.create(name="Annex")
    depot = models.Venue.objects.create(name="Depot")
    models.RepairTicket.objects.create(code="T-1", venue=annex)
    models.RepairTicket.objects.create(code="VOID-2", venue=annex)
    models.RepairTicket.objects.create(code="T-3", venue=depot)
    models.Venue.objects.create(name="Idle")
    acme = models.VenueSponsor.objects.create(name="Acme")
    acme.venues.add(annex, depot)
    models.VenueSponsor.objects.create(name="Globex").venues.add(annex)


_SPONSOR_GRAPH_DATA: dict[str, object] = {
    "venues": [
        {
            "name": "Annex",
            "venuesponsor": [{"name": "Acme"}, {"name": "Globex"}],
            "repairticket": [{"code": "T-1"}],
        },
        {"name": "Depot", "venuesponsor": [{"name": "Acme"}], "repairticket": [{"code": "T-3"}]},
        {"name": "Idle", "venuesponsor": [], "repairticket": []},
    ],
    "sponsors": [
        {"name": "Acme", "venues": [{"name": "Annex"}, {"name": "Depot"}]},
        {"name": "Globex", "venues": [{"name": "Annex"}]},
    ],
}


@pytest.mark.django_db(transaction=True)
async def test_async_planned_many_side_prefetches_resolve_over_http(
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """Optimizer-planned prefetches of every many-side kind resolve inside the event loop.

    The composed fakeshop schema (``DjangoOptimizerExtension`` installed) plans
    ``venuesponsor`` (reverse M2M without ``related_name``), ``venues`` (its
    forward side) and ``repairticket`` (reverse FK) as prefetches, so
    ``many_resolver`` must find each one in ``_prefetched_objects_cache`` under
    the key Django stored it under: the reverse M2M under its query name
    ``venuesponsor``, not its accessor ``venuesponsor_set``.

    A lookup that missed would still answer the same rows, because every target
    declares ``get_queryset`` and the miss re-reads them through the hook, so
    the statement count is the witness: one per root field and one per planned
    prefetch, the ``Idle`` venue's empty caches served from the cache as well.
    """
    await sync_to_async(_seed_sponsor_graph)()
    selects = record_compiled_sql()

    def _build() -> DjangoSchema:

        return config_schema.schema

    schema = await sync_to_async(_build)()
    payload = await _post_async(
        schema,
        """
        {
          venues: allLibraryVenues { name venuesponsor { name } repairticket { code } }
          sponsors: allLibraryVenueSponsors { name venues { name } }
        }
        """,
    )

    assert payload.get("errors") is None, payload
    assert payload["data"] == _SPONSOR_GRAPH_DATA
    assert table_reads(
        selects,
        "library_venue",
        "library_venuesponsor",
        "library_repairticket",
        "library_venuesponsor_venues",
    ) == {
        "library_venue": 2,
        "library_venuesponsor": 2,
        "library_repairticket": 1,
        "library_venuesponsor_venues": 0,
    }, selects


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("strictness", ["off", "raise"])
async def test_async_consumer_prefetched_many_side_resolves_over_http(strictness: str) -> None:
    """A consumer's own ``prefetch_related`` of every many-side kind resolves in the event loop.

    The root resolvers prefetch the relations themselves, so the rows reach
    ``many_resolver`` in Django's prefetch cache unplanned; the ``raise`` case
    installs the optimizer under ``strictness="raise"``, where the N+1 probe
    has to find each cache under the key Django stored it under (the reverse
    many-to-many's query name, the reverse FK's accessor) or report a relation
    that is already loaded. Every target declares ``get_queryset`` (``VenueSponsorType``
    for ``venuesponsor``, ``VenueType`` for ``venues``, ``RepairTicketType`` for
    ``repairticket``), so each unplanned cache is re-read through
    ``_visible_many_rows``, whose manager read takes one worker hop before the hook,
    and ``VOID-2`` stays hidden.
    """
    await sync_to_async(_seed_sponsor_graph)()

    def _build() -> strawberry.Schema:

        @strawberry.type
        class Query:
            async def _venues(self) -> list[models.Venue]:
                return await sync_to_async(list)(
                    models.Venue.objects.prefetch_related(
                        "venuesponsor_set",
                        "repairticket_set",
                    ).order_by("name"),
                )

            venues: list[models.Venue] = strawberry.field(
                resolver=_venues,
                graphql_type=list[library_schema.VenueType],
            )

            async def _sponsors(self) -> list[models.VenueSponsor]:
                return await sync_to_async(list)(
                    models.VenueSponsor.objects.prefetch_related("venues").order_by("name"),
                )

            sponsors: list[models.VenueSponsor] = strawberry.field(
                resolver=_sponsors,
                graphql_type=list[library_schema.VenueSponsorType],
            )

        optimizer = DjangoOptimizerExtension(strictness="raise")
        return DjangoSchema(
            query=Query,
            config=strawberry_config(),
            extensions=[lambda: optimizer] if strictness == "raise" else [],
        )

    schema = await sync_to_async(_build)()
    payload = await _post_async(
        schema,
        """
        {
          venues { name venuesponsor { name } repairticket { code } }
          sponsors { name venues { name } }
        }
        """,
    )

    assert payload.get("errors") is None, payload
    assert payload["data"] == _SPONSOR_GRAPH_DATA


def _seed_withdrawn_badge_and_sponsor() -> bool:
    """Two venues, each with a visible and a withdrawn row on the no-``related_name`` relations.

    ``VenueBadgeType`` hides the ``VOID-RAMP`` badge on ``Depot`` and
    ``VenueSponsorType`` hides ``Withdrawn Initech``, which funds both venues.
    """
    annex = models.Venue.objects.create(name="Annex")
    depot = models.Venue.objects.create(name="Depot")
    models.VenueBadge.objects.create(code="STEP-FREE", venue=annex)
    models.VenueBadge.objects.create(code="VOID-RAMP", venue=depot)
    models.VenueSponsor.objects.create(name="Acme").venues.add(annex, depot)
    models.VenueSponsor.objects.create(name="Withdrawn Initech").venues.add(annex, depot)
    return (
        models.VenueBadge.objects.filter(code="VOID-RAMP", venue=depot).exists()
        and models.VenueSponsor.objects.filter(name="Withdrawn Initech", venues=annex).exists()
    )


def _composed_schema() -> strawberry.Schema:

    return config_schema.schema


def _unoptimized_venue_schema() -> strawberry.Schema:

    @strawberry.type
    class Query:
        async def _all_library_venues(self) -> list[models.Venue]:
            return await sync_to_async(list)(models.Venue.objects.order_by("name"))

        all_library_venues: list[models.Venue] = strawberry.field(
            resolver=_all_library_venues,
            graphql_type=list[library_schema.VenueType],
        )

    return strawberry.Schema(query=Query, config=strawberry_config())


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "build",
    [_composed_schema, _unoptimized_venue_schema],
    ids=["optimizer-planned", "lazy-loaded"],
)
async def test_async_withdrawn_badges_and_sponsors_are_absent_over_http(
    build: Callable[[], strawberry.Schema],
) -> None:
    """A withdrawn badge or sponsor is absent from the async wire, never an error.

    The composed schema's optimizer plans both reverse relations as prefetches
    through the targets' hooks; without an optimizer each row lazy-loads them
    through the visibility arms instead. Either way a venue whose only badge is
    withdrawn answers ``null`` and the sponsor list drops the withdrawn sponsor.
    """
    assert await sync_to_async(_seed_withdrawn_badge_and_sponsor)()
    schema = await sync_to_async(build)()
    payload = await _post_async(
        schema,
        "{ allLibraryVenues { name venuebadge { code } venuesponsor { name } } }",
    )

    assert payload.get("errors") is None, payload
    assert "STEP-FREE" in str(payload), payload
    assert "Acme" in str(payload), payload
    assert "VOID-RAMP" not in str(payload), payload
    assert "Withdrawn" not in str(payload), payload
    assert payload["data"] == {
        "allLibraryVenues": [
            {
                "name": "Annex",
                "venuebadge": {"code": "STEP-FREE"},
                "venuesponsor": [{"name": "Acme"}],
            },
            {"name": "Depot", "venuebadge": None, "venuesponsor": [{"name": "Acme"}]},
        ],
    }


@contextmanager
def _completed_selects() -> Generator[list[str]]:
    """Record every SELECT the default connection completes inside the block."""
    statements: list[str] = []

    def record(execute: Callable[..., object], sql: str, *args: object) -> object:
        result = execute(sql, *args)
        if sql.lstrip().upper().startswith("SELECT "):
            statements.append(sql)
        return result

    with connection.execute_wrapper(record):
        yield statements


def _nullable_fk_venue_schema(*, mode: str, deferred: bool, served: str) -> DjangoSchema:
    """A ``rows`` root serving one venue with no lead ticket, its key loaded or ``deferred``.

    ``served`` is ``"row"`` (the model instance) or ``"lazy-proxy"`` (the instance behind a
    Django ``SimpleLazyObject``, the shape ``request.user`` reaches ``me`` in: the proxy's own
    ``__dict__`` holds none of the row's columns); ``mode`` is the optimizer's strictness.
    """
    venue = models.Venue.objects.create(name="Empty")
    venues = models.Venue.objects.defer("lead_ticket_id") if deferred else models.Venue.objects
    loaded = venues.get(pk=venue.pk)
    row = SimpleLazyObject(lambda: loaded) if served == "lazy-proxy" else loaded

    class OrdinaryTicketType(DjangoType):
        class Meta:
            model = models.RepairTicket
            fields = ("code",)

    assert registry.get(models.RepairTicket) is OrdinaryTicketType

    class OrdinaryVenueType(DjangoType):
        class Meta:
            model = models.Venue
            fields = ("name", "lead_ticket")

    finalize_django_types()

    @strawberry.type
    class Query:
        rows: list[object] = strawberry.field(
            resolver=lambda: [row],
            graphql_type=list[OrdinaryVenueType],
        )

    optimizer = DjangoOptimizerExtension(strictness=mode)
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
        error_policy={"enabled": False},
    )


@pytest.mark.parametrize(
    (
        "mode",
        "deferred",
        "warnings",
        "venue_reads",
    ),
    [
        pytest.param("warn", False, [], 0, id="loaded-null-warn"),
        pytest.param("raise", False, [], 0, id="loaded-null-raise"),
        pytest.param("warn", True, ["Potential N+1 on lead_ticket"], 1, id="deferred-fk-warn"),
    ],
)
@pytest.mark.parametrize("served", ["row", "lazy-proxy"])
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db
def test_strictness_reports_a_nullable_fk_only_when_its_read_queries_over_http(
    *,
    mode: str,
    deferred: bool,
    warnings: list[str],
    venue_reads: int,
    served: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A loaded NULL nullable FK answers null with no query and no report; a deferred key warns.

    The loaded key reads no table under either strictness; the deferred one reads its key
    back from ``library_venue`` once and ``"warn"`` reports it. Neither reads the ticket. The
    same holds for a row served through a Django lazy proxy.
    """
    schema = _nullable_fk_venue_schema(mode=mode, deferred=deferred, served=served)
    with (
        caplog.at_level("WARNING", logger="django_strawberry_framework"),
        _completed_selects() as sql,
    ):
        payload = _MOUNT.payload(schema, "{ rows { leadTicket { code } } }")

    reported = [message for message in caplog.messages if message.startswith("Potential N+1 on ")]
    assert reported == warnings, reported
    assert payload == {"data": {"rows": [{"leadTicket": None}]}}, payload
    assert table_reads(sql, "library_venue", "library_repairticket") == {
        "library_venue": venue_reads,
        "library_repairticket": 0,
    }, sql


@pytest.mark.parametrize("served", ["row", "lazy-proxy"])
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db
def test_strictness_raise_refuses_a_deferred_nullable_fk_before_its_read_over_http(
    served: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Under ``"raise"`` a deferred nullable FK is refused at its path before any statement.

    The refusal names the relation, nothing is logged as a warning, and no statement reads
    the venue's key or the ticket; a row behind a Django lazy proxy is refused alike.
    """
    schema = _nullable_fk_venue_schema(mode="raise", deferred=True, served=served)
    with (
        caplog.at_level("WARNING", logger="django_strawberry_framework"),
        _completed_selects() as sql,
    ):
        payload = _MOUNT.payload(schema, "{ rows { leadTicket { code } } }")

    reported = [message for message in caplog.messages if message.startswith("Potential N+1 on ")]
    assert reported == [], reported
    assert [
        (json_at(error, "message"), json_at(error, "path"))
        for error in json_list(payload, "errors")
    ] == [("Unplanned N+1: lead_ticket", ["rows", 0, "leadTicket"])], payload
    assert tables_named(sql, "library_venue", "library_repairticket") == [], sql


def _local_type(
    name: str,
    model: type[Model],
    field: str,
    target: str = "plain",
    *,
    node: bool = False,
) -> type[DjangoType]:
    """Declare ``name`` over ``model`` exposing ``field``; a hooked target hides ``field="Hidden"``.

    ``target`` is ``"plain"`` (no ``get_queryset``), ``"sync-hook"`` or ``"async-hook"``
    (an ``async def get_queryset``), each hook excluding the same row. A ``node`` type
    implements ``relay.Node``, so a many side between two of them gets its
    ``<field>Connection`` sibling instead of the list field.
    """
    meta: dict[str, object] = {"model": model, "fields": ("id", field) if node else (field,)}
    if node:
        meta["interfaces"] = (relay.Node,)
    namespace: dict[str, object] = {"Meta": type("Meta", (), meta)}

    def hide(_cls: type[DjangoType], queryset: QuerySet[Model], _info: object) -> QuerySet[Model]:
        return queryset.exclude(**{field: "Hidden"})

    async def hide_async(
        cls: type[DjangoType],
        queryset: QuerySet[Model],
        info: object,
    ) -> QuerySet[Model]:
        return hide(cls, queryset, info)

    if target == "sync-hook":
        namespace["get_queryset"] = classmethod(hide)
    elif target == "async-hook":
        namespace["get_queryset"] = classmethod(hide_async)
    return declare_django_type(name, namespace)


def _seed_hooked_venues() -> None:
    """Three venues: its ticket and badge visible, both hidden, neither present."""
    for code in ("Visible", "Hidden"):
        venue = models.Venue.objects.create(name=code)
        venue.lead_ticket = models.RepairTicket.objects.create(code=code, venue=venue)
        venue.save()
        _ = models.VenueBadge.objects.create(code=code, venue=venue)
    _ = models.Venue.objects.create(name="Bare")


def _listed_venues(_root: object, _info: object) -> list[models.Venue]:
    return list(models.Venue.objects.order_by("pk"))


async def _listed_venues_async(_root: object, _info: object) -> list[models.Venue]:
    return await sync_to_async(list)(models.Venue.objects.order_by("pk"))


def _planned_venues(_root: object, _info: object) -> QuerySet[models.Venue]:
    return models.Venue.objects.order_by("pk")


def _hooked_venue_schema(strictness: str | None, resolver: Callable[..., object]) -> DjangoSchema:
    """Venues whose ``lead_ticket`` and ``venuebadge`` types each hide the ``Hidden`` code.

    The optimizer plans the queryset ``_planned_venues`` hands back and cannot plan a list;
    ``strictness=None`` installs no optimizer.
    """
    ticket_type = _local_type("HookedTicketType", models.RepairTicket, "code", "sync-hook")
    assert registry.get(models.RepairTicket) is ticket_type
    badge_type = _local_type("HookedBadgeType", models.VenueBadge, "code", "sync-hook")
    assert registry.get(models.VenueBadge) is badge_type

    class HookedVenueType(DjangoType):
        class Meta:
            model = models.Venue
            fields = ("name", "lead_ticket", "venuebadge")

    @strawberry.type
    class Query:
        venues: list[HookedVenueType] = DjangoListField(HookedVenueType, resolver=resolver)

    finalize_django_types()
    optimizer = DjangoOptimizerExtension(strictness=strictness or "off")
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[] if strictness is None else [lambda: optimizer],
        error_policy={"enabled": False},
    )


def _post_hooked_venues(
    post: Callable[[strawberry.Schema, str], JSONObject],
    schema: DjangoSchema,
    field: str,
    caplog: pytest.LogCaptureFixture,
) -> tuple[JSONObject, list[str]]:
    """Read ``field`` of every venue through ``post``: the payload and the N+1 warnings."""
    with caplog.at_level("WARNING", logger="django_strawberry_framework"):
        payload = post(schema, f"{{ venues {{ name {field} {{ code }} }} }}")
    return payload, [message for message in caplog.messages if message.startswith("Potential N+1")]


def _hooked_venues_data(field: str) -> JSONObject:
    """``field`` of the seeded venues: the hidden row is ``null``, as the absent one is."""
    return {
        "data": {
            "venues": [
                {"name": "Visible", field: {"code": "Visible"}},
                {"name": "Hidden", field: None},
                {"name": "Bare", field: None},
            ],
        },
    }


#: How each executor posts, and its list root the optimizer cannot plan.
_UNPLANNED_EXECUTORS = [
    pytest.param(_MOUNT.payload, _listed_venues, id="sync"),
    pytest.param(async_to_sync(_post_async), _listed_venues_async, id="async"),
]


@pytest.mark.parametrize(
    ("field", "table", "reads"),
    [
        # Two present rows, each a load and a re-check; the loaded NULL key queries nothing.
        pytest.param("leadTicket", "library_repairticket", 4, id="forward-fk"),
        # The same, and the load that learns the third venue has no badge.
        pytest.param("venuebadge", "library_venuebadge", 5, id="reverse-one-to-one"),
    ],
)
@pytest.mark.parametrize("strictness", [None, "off", "warn"], ids=["unoptimized", "off", "warn"])
@pytest.mark.parametrize(("post", "resolver"), _UNPLANNED_EXECUTORS)
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_unplanned_single_relation_is_loaded_then_rechecked_through_its_hook_over_http(
    post: Callable[[strawberry.Schema, str], JSONObject],
    resolver: Callable[..., object],
    field: str,
    table: str,
    reads: int,
    strictness: str | None,
    record_compiled_sql: RecordCompiledSql,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """With no plan, a row loads and is re-read through its target's hook.

    The async executor loads it off the event loop, at the same reads. ``"warn"`` changes
    neither the rows nor the reads.
    """
    _seed_hooked_venues()
    schema = _hooked_venue_schema(strictness, resolver)
    recorded = record_compiled_sql()

    payload, _warnings = _post_hooked_venues(post, schema, field, caplog)

    assert payload == _hooked_venues_data(field)
    assert table_reads(recorded, table) == {table: reads}, recorded


@pytest.mark.parametrize(
    ("field", "warnings"),
    [
        pytest.param("leadTicket", ["Potential N+1 on lead_ticket"] * 2, id="forward-fk"),
        pytest.param("venuebadge", ["Potential N+1 on venuebadge"] * 3, id="reverse-one-to-one"),
    ],
)
@pytest.mark.parametrize(("post", "resolver"), _UNPLANNED_EXECUTORS)
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_strictness_warn_reports_each_unplanned_single_relation_load_over_http(
    post: Callable[[strawberry.Schema, str], JSONObject],
    resolver: Callable[..., object],
    field: str,
    warnings: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``"warn"`` names the relation once per load that queries and still serves the rows."""
    _seed_hooked_venues()

    payload, reported = _post_hooked_venues(
        post,
        _hooked_venue_schema("warn", resolver),
        field,
        caplog,
    )

    assert payload == _hooked_venues_data(field)
    assert reported == warnings


@pytest.mark.parametrize(
    ("field", "table"),
    [
        pytest.param("leadTicket", "library_repairticket", id="forward-fk"),
        pytest.param("venuebadge", "library_venuebadge", id="reverse-one-to-one"),
    ],
)
@pytest.mark.parametrize("strictness", ["off", "warn"])
@pytest.mark.parametrize(
    "post",
    [
        pytest.param(_MOUNT.payload, id="sync"),
        pytest.param(async_to_sync(_post_async), id="async"),
    ],
)
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_planned_single_relation_is_served_from_its_hooked_prefetch_over_http(
    post: Callable[[strawberry.Schema, str], JSONObject],
    field: str,
    table: str,
    strictness: str,
    record_compiled_sql: RecordCompiledSql,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A planned relation is one statement through the hook, never re-read and never reported."""
    _seed_hooked_venues()
    schema = _hooked_venue_schema(strictness, _planned_venues)
    recorded = record_compiled_sql()

    payload, warnings = _post_hooked_venues(post, schema, field, caplog)

    assert payload == _hooked_venues_data(field)
    assert table_reads(recorded, table) == {table: 1}, recorded
    assert warnings == []


def _relation_selection(field: str, leaf: str, *, node: bool) -> str:
    """Select ``leaf`` on ``field``'s rows through the list field or its ``<field>Connection``."""
    return (
        f"{field}Connection {{ edges {{ node {{ {leaf} }} }} }}"
        if node
        else f"{field} {{ {leaf} }}"
    )


def _relation_rows(served: object, field: str, *, node: bool) -> list[object]:
    """The rows ``served`` answered for ``_relation_selection(field, ..., node=node)``."""
    if not node:
        return json_list(served, field)
    return [json_at(edge, "node") for edge in json_list(served, f"{field}Connection", "edges")]


def _deferred_key_lending_schema(row: models.Branch, target: str, *, node: bool) -> DjangoSchema:
    """Serve ``row`` through a ``branches`` root whose loans' type is ``target``-hooked."""
    loan_type = _local_type(
        "OrdinaryLoanType",
        models.InterlibraryLoan,
        "title",
        target,
        node=node,
    )
    assert registry.get(models.InterlibraryLoan) is loan_type
    branch_type = _local_type("OrdinaryBranchType", models.Branch, "loans_lent", node=node)
    finalize_django_types()

    @strawberry.type
    class Query:
        branches: list[models.Branch] = strawberry.field(
            resolver=lambda: [row],
            graphql_type=list[branch_type],
        )

    return DjangoSchema(query=Query, config=strawberry_config(), error_policy={"enabled": False})


@pytest.mark.parametrize("shape", ["list", "connection"])
@pytest.mark.parametrize(
    ("executor", "target", "titles"),
    [
        pytest.param("sync", "plain", ["Hidden", "Lent volume"], id="sync-plain"),
        pytest.param("sync", "sync-hook", ["Lent volume"], id="sync-sync-hook"),
        pytest.param("async", "plain", ["Hidden", "Lent volume"], id="async-plain"),
        pytest.param("async", "sync-hook", ["Lent volume"], id="async-sync-hook"),
        pytest.param("async", "async-hook", ["Lent volume"], id="async-async-hook"),
    ],
)
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_reverse_fk_over_a_deferred_to_field_key_reads_over_http(
    executor: str,
    target: str,
    titles: list[str],
    shape: str,
) -> None:
    """An unprefetched reverse FK whose ``to_field`` key the root deferred loads the key, then the rows.

    The list field and its ``<field>Connection`` sibling build the manager, which
    reloads the key, in one worker hop under async, then run the target's hook
    (``"Hidden"`` stays off the wire): one ``library_branch`` read, then the loans.
    """
    branch = models.Branch.objects.create(name="Lending branch", isil="ISIL-1")
    _ = models.InterlibraryLoan.objects.create(lender=branch, title="Lent volume")
    _ = models.InterlibraryLoan.objects.create(lender=branch, title="Hidden")
    row = models.Branch.objects.defer("isil").get(pk=branch.pk)
    node = shape == "connection"
    schema = _deferred_key_lending_schema(row, target, node=node)
    post = async_to_sync(_post_async) if executor == "async" else _MOUNT.payload
    selection = _relation_selection("loansLent", "title", node=node)
    with _completed_selects() as sql:
        payload = post(schema, f"{{ branches {{ {selection} }} }}")

    assert payload.get("errors") is None, payload
    [served] = json_list(payload, "data", "branches")
    rows = _relation_rows(served, "loansLent", node=node)
    assert sorted(json_str(loan, "title") for loan in rows) == titles
    assert [statement_table(statement) for statement in sql] == [
        "library_branch",
        "library_interlibraryloan",
    ], sql


@pytest.mark.parametrize(
    ("shape", "reader", "field"),
    [
        pytest.param(
            "list",
            "A generated relation resolver reads its target type's get_queryset",
            "loansLent",
            id="list",
        ),
        pytest.param(
            "connection",
            "A connection field runs its synchronous pipeline",
            "loansLentConnection",
            id="connection",
        ),
    ],
)
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_the_sync_executor_refuses_an_async_hook_after_a_deferred_to_field_key_reloads(
    shape: str,
    reader: str,
    field: str,
) -> None:
    """The sync executor reloads the deferred key, then refuses the target's ``async def`` hook.

    The refusal is at the relation's path and no loan is read.
    """
    branch = models.Branch.objects.create(name="Lending branch", isil="ISIL-1")
    _ = models.InterlibraryLoan.objects.create(lender=branch, title="Lent volume")
    _ = models.InterlibraryLoan.objects.create(lender=branch, title="Hidden")
    row = models.Branch.objects.defer("isil").get(pk=branch.pk)
    node = shape == "connection"
    schema = _deferred_key_lending_schema(row, "async-hook", node=node)
    selection = _relation_selection("loansLent", "title", node=node)
    with _completed_selects() as sql:
        payload = _MOUNT.payload(schema, f"{{ branches {{ {selection} }} }}")

    assert payload == {
        "data": None,
        "errors": [
            {
                "message": (
                    "OrdinaryLoanType.get_queryset returned a coroutine in a sync resolver "
                    f"context. {reader} under schema.execute_sync(), which cannot await an "
                    "async get_queryset hook; run the operation with await schema.execute() "
                    "(or the async view), or redefine get_queryset as a sync method."
                ),
                "locations": [{"line": 1, "column": 14}],
                "path": ["branches", 0, field],
            },
        ],
    }
    assert [statement_table(statement) for statement in sql] == ["library_branch"], sql


@pytest.mark.parametrize("shape", ["list", "connection"])
@pytest.mark.parametrize(
    ("executor", "target"),
    [("sync", "sync-hook"), ("async", "sync-hook"), ("async", "async-hook")],
)
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_hooked_generic_relation_on_a_cold_content_type_cache_reads_over_http(
    executor: str,
    target: str,
    shape: str,
) -> None:
    """A hooked ``GenericRelation`` read looks up its content type, then the visible tags.

    Building a ``GenericRelation`` manager reads ``ContentType.objects.get_for_model``,
    which queries on a cold cache, so under async the list field and its
    ``<field>Connection`` sibling run it in the worker hop before the hook. The cache is
    cleared right before the request so the row is order-independent.
    """
    node = shape == "connection"
    branch = models.Branch.objects.create(name="Tagged branch")
    branch_type = ContentType.objects.get_for_model(models.Branch)
    for tag in ("kept", "Hidden"):
        _ = models.TaggedItem.objects.create(
            tag=tag,
            content_type=branch_type,
            object_id=branch.pk,
        )
    _ = _local_type("OrdinaryTagType", models.TaggedItem, "tag", target, node=node)
    tagged_type = _local_type("TaggedBranchType", models.Branch, "tags", node=node)
    finalize_django_types()

    @strawberry.type
    class Query:
        branches: list[models.Branch] = strawberry.field(
            resolver=lambda: [branch],
            graphql_type=list[tagged_type],
        )

    schema = DjangoSchema(query=Query, config=strawberry_config(), error_policy={"enabled": False})
    post = async_to_sync(_post_async) if executor == "async" else _MOUNT.payload
    selection = _relation_selection("tags", "tag", node=node)
    ContentType.objects.clear_cache()
    with _completed_selects() as sql:
        payload = post(schema, f"{{ branches {{ {selection} }} }}")

    assert payload.get("errors") is None, payload
    [served] = json_list(payload, "data", "branches")
    assert [json_str(tag, "tag") for tag in _relation_rows(served, "tags", node=node)] == ["kept"]
    assert [statement_table(statement) for statement in sql] == [
        "django_content_type",
        "library_taggeditem",
    ], sql


def _strict_lending_schema(row: models.Branch, *, mode: str, hook: bool) -> DjangoSchema:
    """Serve ``row``'s ``loansLent`` list unplanned under ``mode``; a ``hook`` hides ``"Hidden"``."""

    class OrdinaryLoanType(DjangoType):
        class Meta:
            model = models.InterlibraryLoan
            fields = ("title",)

        if hook:

            @classmethod
            @override
            def get_queryset(
                cls,
                queryset: QuerySet[models.InterlibraryLoan],
                info: object,
            ) -> QuerySet[models.InterlibraryLoan]:
                return queryset.exclude(title="Hidden")

    assert registry.get(models.InterlibraryLoan) is OrdinaryLoanType

    class OrdinaryBranchType(DjangoType):
        class Meta:
            model = models.Branch
            fields = ("loans_lent",)

    finalize_django_types()

    @strawberry.type
    class Query:
        branches: list[models.Branch] = strawberry.field(
            resolver=lambda: [row],
            graphql_type=list[OrdinaryBranchType],
        )

    optimizer = DjangoOptimizerExtension(strictness=mode)
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
        error_policy={"enabled": False},
    )


_REPORTED = ["Potential N+1 on loans_lent"]


@pytest.mark.parametrize(
    (
        "mode",
        "key",
        "shape",
        "target",
        "warnings",
        "titles",
        "branch_reads",
        "loan_reads",
    ),
    [
        pytest.param(
            "warn",
            "loaded",
            "null-key",
            "plain",
            [],
            [],
            0,
            0,
            id="warn-loaded-null-plain",
        ),
        pytest.param(
            "warn",
            "loaded",
            "null-key",
            "hook",
            [],
            [],
            0,
            0,
            id="warn-loaded-null-hook",
        ),
        pytest.param(
            "warn",
            "loaded",
            "keyed",
            "plain",
            _REPORTED,
            ["Hidden", "Lent"],
            0,
            1,
            id="warn-loaded-keyed-plain",
        ),
        pytest.param(
            "warn",
            "loaded",
            "keyed",
            "hook",
            _REPORTED,
            ["Lent"],
            0,
            1,
            id="warn-loaded-keyed-hook",
        ),
        pytest.param(
            "warn",
            "deferred",
            "null-key",
            "plain",
            _REPORTED,
            [],
            1,
            0,
            id="warn-deferred-null-plain",
        ),
        pytest.param(
            "warn",
            "deferred",
            "null-key",
            "hook",
            _REPORTED,
            [],
            1,
            0,
            id="warn-deferred-null-hook",
        ),
        pytest.param(
            "warn",
            "deferred",
            "keyed",
            "plain",
            _REPORTED,
            ["Hidden", "Lent"],
            1,
            1,
            id="warn-deferred-keyed-plain",
        ),
        pytest.param(
            "warn",
            "deferred",
            "keyed",
            "hook",
            _REPORTED,
            ["Lent"],
            1,
            1,
            id="warn-deferred-keyed-hook",
        ),
        pytest.param(
            "raise",
            "loaded",
            "null-key",
            "plain",
            [],
            [],
            0,
            0,
            id="raise-loaded-null-plain",
        ),
        pytest.param(
            "raise",
            "loaded",
            "null-key",
            "hook",
            [],
            [],
            0,
            0,
            id="raise-loaded-null-hook",
        ),
    ],
)
@pytest.mark.parametrize("executor", ["sync", "async"])
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_strictness_reports_a_reverse_fk_only_when_its_read_queries_over_http(
    *,
    executor: str,
    mode: str,
    key: str,
    shape: str,
    target: str,
    warnings: list[str],
    titles: list[str],
    branch_reads: int,
    loan_reads: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A reverse FK whose loaded ``to_field`` key is NULL answers ``[]`` with no query and no report.

    Django's related manager answers ``none()`` for a NULL key, so the read runs no
    statement, through the target's ``get_queryset`` too, under either strictness. Under
    ``"warn"`` a keyed branch's unprefetched read queries and is reported, and so is a
    deferred key, which the manager reloads with a query of its own.
    """
    keyed = shape == "keyed"
    branch = models.Branch.objects.create(name="Lending branch", isil="ISIL-1" if keyed else None)
    _ = models.InterlibraryLoan.objects.create(lender=branch if keyed else None, title="Lent")
    _ = models.InterlibraryLoan.objects.create(lender=branch if keyed else None, title="Hidden")
    branches = models.Branch.objects.defer("isil") if key == "deferred" else models.Branch.objects
    row = branches.get(pk=branch.pk)
    schema = _strict_lending_schema(row, mode=mode, hook=target == "hook")
    post = async_to_sync(_post_async) if executor == "async" else _MOUNT.payload
    with (
        caplog.at_level("WARNING", logger="django_strawberry_framework"),
        _completed_selects() as sql,
    ):
        payload = post(schema, "{ branches { loansLent { title } } }")

    reported = [message for message in caplog.messages if message.startswith("Potential N+1 on ")]
    assert reported == warnings, reported
    assert payload.get("errors") is None, payload
    [served] = json_list(payload, "data", "branches")
    assert sorted(json_str(loan, "title") for loan in json_list(served, "loansLent")) == titles
    # The deferred key's reload, then the loans read when the key is set.
    assert table_reads(sql, "library_branch", "library_interlibraryloan") == {
        "library_branch": branch_reads,
        "library_interlibraryloan": loan_reads,
    }, sql


@pytest.mark.parametrize(
    ("key", "shape"),
    [("loaded", "keyed"), ("deferred", "null-key"), ("deferred", "keyed")],
    ids=["loaded-keyed", "deferred-null", "deferred-keyed"],
)
@pytest.mark.parametrize("target", ["plain", "hook"])
@pytest.mark.parametrize("executor", ["sync", "async"])
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_strictness_raise_refuses_a_reverse_fk_read_that_would_query_over_http(
    executor: str,
    target: str,
    key: str,
    shape: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Under ``"raise"`` a keyed or deferred reverse FK is refused at its path before any read.

    The refusal comes before the deferred key's reload too: no statement names the branch
    or loan table, and nothing is logged as a warning.
    """
    keyed = shape == "keyed"
    branch = models.Branch.objects.create(name="Lending branch", isil="ISIL-1" if keyed else None)
    _ = models.InterlibraryLoan.objects.create(lender=branch if keyed else None, title="Lent")
    _ = models.InterlibraryLoan.objects.create(lender=branch if keyed else None, title="Hidden")
    branches = models.Branch.objects.defer("isil") if key == "deferred" else models.Branch.objects
    row = branches.get(pk=branch.pk)
    schema = _strict_lending_schema(row, mode="raise", hook=target == "hook")
    post = async_to_sync(_post_async) if executor == "async" else _MOUNT.payload
    with (
        caplog.at_level("WARNING", logger="django_strawberry_framework"),
        _completed_selects() as sql,
    ):
        payload = post(schema, "{ branches { loansLent { title } } }")

    reported = [message for message in caplog.messages if message.startswith("Potential N+1 on ")]
    assert reported == [], reported
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": "Unplanned N+1: loans_lent",
                "locations": [{"line": 1, "column": 14}],
                "path": ["branches", 0, "loansLent"],
            },
        ],
    }
    assert tables_named(sql, "library_branch", "library_interlibraryloan") == [], sql


def _strict_lending_connection_schema(
    row: models.Branch,
    *,
    mode: str,
    target: str,
) -> DjangoSchema:
    """Serve ``row``'s ``loansLentConnection`` unplanned under ``mode`` over a ``target`` loan type."""
    _ = _local_type("OrdinaryLoanType", models.InterlibraryLoan, "title", target, node=True)
    branch_type = _local_type("OrdinaryBranchType", models.Branch, "loans_lent", node=True)
    finalize_django_types()

    @strawberry.type
    class Query:
        branches: list[models.Branch] = strawberry.field(
            resolver=lambda: [row],
            graphql_type=list[branch_type],
        )

    optimizer = DjangoOptimizerExtension(strictness=mode)
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
        error_policy={"enabled": False},
    )


_UNPLANNED_CONNECTION = "loans_lent (not window-planned; resolving per-parent)"


@pytest.mark.parametrize(
    (
        "key",
        "target",
        "titles",
        "statements",
    ),
    [
        pytest.param("loaded-null", "plain", [], [], id="loaded-null-plain"),
        pytest.param("loaded-null", "sync-hook", [], [], id="loaded-null-hook"),
        pytest.param(
            "deferred",
            "plain",
            ["Hidden", "Lent"],
            ["library_branch", "library_interlibraryloan"],
            id="deferred-plain",
        ),
        pytest.param(
            "deferred",
            "sync-hook",
            ["Lent"],
            ["library_branch", "library_interlibraryloan"],
            id="deferred-hook",
        ),
    ],
)
@pytest.mark.parametrize("executor", ["sync", "async"])
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_strictness_reports_a_reverse_fk_connection_before_it_builds_the_manager_over_http(
    executor: str,
    key: str,
    target: str,
    titles: list[str],
    statements: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unplanned ``<field>Connection`` is reported under ``"warn"`` before its manager is built.

    The connection's per-parent read probes no instance, so a loaded NULL ``to_field``
    key is reported as a deferred one is. The report goes first: the deferred key then
    reloads and the rows are read; a NULL key's ``none()`` reads nothing.
    """
    deferred = key == "deferred"
    branch = models.Branch.objects.create(
        name="Lending branch",
        isil="ISIL-1" if deferred else None,
    )
    _ = models.InterlibraryLoan.objects.create(lender=branch if deferred else None, title="Lent")
    _ = models.InterlibraryLoan.objects.create(lender=branch if deferred else None, title="Hidden")
    branches = models.Branch.objects.defer("isil") if deferred else models.Branch.objects
    row = branches.get(pk=branch.pk)
    schema = _strict_lending_connection_schema(row, mode="warn", target=target)
    post = async_to_sync(_post_async) if executor == "async" else _MOUNT.payload
    selection = _relation_selection("loansLent", "title", node=True)
    with (
        caplog.at_level("WARNING", logger="django_strawberry_framework"),
        _completed_selects() as sql,
    ):
        payload = post(schema, f"{{ branches {{ {selection} }} }}")

    reported = [message for message in caplog.messages if message.startswith("Potential N+1 on ")]
    assert reported == [f"Potential N+1 on {_UNPLANNED_CONNECTION}"], reported
    assert payload.get("errors") is None, payload
    [served] = json_list(payload, "data", "branches")
    served_titles = [
        json_str(loan, "title") for loan in _relation_rows(served, "loansLent", node=True)
    ]
    assert sorted(served_titles) == titles
    assert [statement_table(statement) for statement in sql] == statements, sql


@pytest.mark.parametrize("key", ["loaded-null", "deferred"])
@pytest.mark.parametrize("target", ["plain", "sync-hook"])
@pytest.mark.parametrize("executor", ["sync", "async"])
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_strictness_raise_refuses_a_reverse_fk_connection_before_it_builds_the_manager_over_http(
    executor: str,
    target: str,
    key: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Under ``"raise"`` an unplanned ``<field>Connection`` is refused before any statement.

    The report goes before the manager is built, so a loaded NULL key is refused as a
    deferred one is, the deferred key's reload never runs, and nothing is logged.
    """
    deferred = key == "deferred"
    branch = models.Branch.objects.create(
        name="Lending branch",
        isil="ISIL-1" if deferred else None,
    )
    _ = models.InterlibraryLoan.objects.create(lender=branch if deferred else None, title="Lent")
    _ = models.InterlibraryLoan.objects.create(lender=branch if deferred else None, title="Hidden")
    branches = models.Branch.objects.defer("isil") if deferred else models.Branch.objects
    row = branches.get(pk=branch.pk)
    schema = _strict_lending_connection_schema(row, mode="raise", target=target)
    post = async_to_sync(_post_async) if executor == "async" else _MOUNT.payload
    selection = _relation_selection("loansLent", "title", node=True)
    with (
        caplog.at_level("WARNING", logger="django_strawberry_framework"),
        _completed_selects() as sql,
    ):
        payload = post(schema, f"{{ branches {{ {selection} }} }}")

    reported = [message for message in caplog.messages if message.startswith("Potential N+1 on ")]
    assert reported == [], reported
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": f"Unplanned N+1: {_UNPLANNED_CONNECTION}",
                "locations": [{"line": 1, "column": 14}],
                "path": ["branches", 0, "loansLentConnection"],
            },
        ],
    }
    assert tables_named(sql, *app_tables("library")) == [], sql


_LENT_TITLES = ["Lent volume", "Second volume"]


class _LoanTitleFilter(FilterSet):
    class Meta:
        model = models.InterlibraryLoan
        fields = {"title": ["exact"]}


class _LoanTitleOrder(OrderSet):
    class Meta:
        model = models.InterlibraryLoan
        fields = ("title",)


def _seed_lending_branch() -> models.Branch:
    """Create a branch keyed by its ``isil`` lending the two ``_LENT_TITLES`` loans."""
    branch = models.Branch.objects.create(name="Lending branch", isil="ISIL-1")
    for title in _LENT_TITLES:
        _ = models.InterlibraryLoan.objects.create(lender=branch, title=title)
    return branch


def _loans_lent_resolver(kind: str) -> Callable[..., object]:
    """A consumer ``resolver=`` returning its branch's ``loans_lent`` manager, ``def`` or ``async def``."""

    def loans_lent(root: models.Branch, _info: object) -> object:
        return root.loans_lent

    async def loans_lent_async(root: models.Branch, _info: object) -> object:
        return root.loans_lent

    return loans_lent_async if kind == "async-def" else loans_lent


def _lending_schema(
    branch: models.Branch,
    route: str,
    lent: object,
    annotation: object,
) -> tuple[DjangoSchema, str]:
    """Serve ``branch`` with ``lent`` on its type, its ``isil`` key unloaded by ``route``.

    Returns the schema and the document prefix reaching one branch's fields, ``"rows"`` or,
    for the ``Prefetch`` route, ``"rows { branch"`` (the caller closes its braces).
    """
    namespace: dict[str, object] = {"__annotations__": {"lent": annotation}, "lent": lent}
    if route == "type-hook":

        def defer_key(
            _cls: type[DjangoType],
            queryset: QuerySet[Model],
            _info: object,
        ) -> QuerySet[Model]:
            return queryset.defer("isil")

        namespace["get_queryset"] = classmethod(defer_key)
    branch_type = make_django_type(
        "LendingBranchType",
        models.Branch,
        ("name",),
        node=False,
        namespace_extra=namespace,
    )
    shelf_type = make_django_type("LendingShelfType", models.Shelf, ("code", "branch"), node=False)
    finalize_django_types()
    if route == "type-hook":
        query = strawberry.type(
            type(
                "Query",
                (),
                {
                    "__annotations__": {"rows": list[branch_type]},
                    "rows": DjangoListField(branch_type),
                },
            ),
        )
    elif route == "prefetch":
        _ = models.Shelf.objects.create(code="LEND-1", branch=branch)
        shelves = list(
            models.Shelf.objects.prefetch_related(
                Prefetch("branch", queryset=models.Branch.objects.only("name")),
            ),
        )

        @strawberry.type
        class ShelfQuery:
            rows: list[models.Shelf] = strawberry.field(
                resolver=lambda: shelves,
                graphql_type=list[shelf_type],
            )

        query = ShelfQuery
    else:
        branches = models.Branch.objects
        row = (branches.defer("isil") if route == "defer" else branches.only("name")).get(
            pk=branch.pk,
        )

        @strawberry.type
        class BranchQuery:
            rows: list[models.Branch] = strawberry.field(
                resolver=lambda: [row],
                graphql_type=list[branch_type],
            )

        query = BranchQuery
    schema = DjangoSchema(query=query, config=strawberry_config(), error_policy={"enabled": False})
    return schema, "rows { branch" if route == "prefetch" else "rows"


def _post(
    executor: str,
    schema: DjangoSchema,
    prefix: str,
    selection: str,
) -> JSONObject:
    """POST ``selection`` under ``prefix`` on the ``executor`` view, closing every brace."""
    post = async_to_sync(_post_async) if executor == "async" else _MOUNT.payload
    return post(schema, f"{{ {prefix} {{ {selection} }}{' }' * prefix.count('{')} }}")


def _lent_rows(payload: JSONObject, prefix: str, *, connection_field: bool) -> list[str]:
    """The ``title`` of every row ``lent`` answered, in wire order."""
    served = json_at(payload, "data", "rows", 0, *(("branch",) if "branch" in prefix else ()))
    rows = (
        [json_at(edge, "node") for edge in json_list(served, "lent", "edges")]
        if connection_field
        else json_list(served, "lent")
    )
    return [json_str(row, "title") for row in rows]


# Every field x resolver kind x route on the async view, and every field x route under sync:
# an ``async def`` resolver runs only on the async view, so the sync rows are the ``def`` ones.
_CONSUMER_MANAGER_ROUTES = (
    "defer",
    "only",
    "prefetch",
    "type-hook",
)
#: The statements each route reads: the key's reload, then the loans, after the branch
#: root when the parent type's ``get_queryset`` deferred the key.
_CONSUMER_MANAGER_STATEMENTS = {
    "defer": ["library_branch", "library_interlibraryloan"],
    "only": ["library_branch", "library_interlibraryloan"],
    "prefetch": ["library_branch", "library_interlibraryloan"],
    "type-hook": ["library_branch", "library_branch", "library_interlibraryloan"],
}
_CONSUMER_MANAGER_CASES = [
    pytest.param(
        field,
        kind,
        route,
        executor,
        _CONSUMER_MANAGER_STATEMENTS[route],
        id=f"{field}-{kind}-{route}-{executor}",
    )
    for executor, kinds in (("async", ("def", "async-def")), ("sync", ("def",)))
    for field in ("list", "connection")
    for kind in kinds
    for route in _CONSUMER_MANAGER_ROUTES
]


@pytest.mark.parametrize(
    (
        "field",
        "kind",
        "route",
        "executor",
        "statements",
    ),
    _CONSUMER_MANAGER_CASES,
)
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_consumer_resolver_returning_a_related_manager_over_a_deferred_key_reads_over_http(
    field: str,
    kind: str,
    route: str,
    executor: str,
    statements: list[str],
) -> None:
    """A consumer ``resolver=`` returning a deferred branch's ``loans_lent`` reads its loans.

    The manager's ``all()`` reloads the ``isil`` key, then the loans are read: two
    statements, three where the parent type's ``get_queryset`` deferred the key (the root
    reads the branches first). Under async the coercion runs in a worker hop.
    """
    branch = _seed_lending_branch()
    connection_field = field == "connection"
    loan_type = make_django_type(
        "OrdinaryLoanType",
        models.InterlibraryLoan,
        ("id", "title") if connection_field else ("title",),
        node=connection_field,
    )
    resolver = _loans_lent_resolver(kind)
    lent, annotation = (
        (DjangoConnectionField(loan_type, resolver=resolver), DjangoConnection[loan_type])
        if connection_field
        else (DjangoListField(loan_type, resolver=resolver), list[loan_type])
    )
    schema, prefix = _lending_schema(branch, route, lent, annotation)
    selection = "lent { edges { node { title } } }" if connection_field else "lent { title }"
    with _completed_selects() as sql:
        payload = _post(executor, schema, prefix, selection)

    assert payload.get("errors") is None, payload
    assert sorted(_lent_rows(payload, prefix, connection_field=connection_field)) == _LENT_TITLES
    assert [statement_table(statement) for statement in sql] == statements, sql


def _lent_page(*titles: str) -> JSONObject:
    """The ``lent`` connection page serving ``titles`` in order."""
    return {"edges": [{"node": {"title": title}} for title in titles]}


@pytest.mark.parametrize(
    (
        "arguments",
        "selection",
        "answer",
        "loan_reads",
    ),
    [
        pytest.param(
            '(filter: { title: { exact: "Lent volume" } })',
            "",
            _lent_page("Lent volume"),
            1,
            id="filter",
        ),
        pytest.param(
            "(orderBy: [{ title: DESC }])",
            "",
            _lent_page("Second volume", "Lent volume"),
            1,
            id="orderBy",
        ),
        pytest.param(
            "",
            " totalCount",
            {**_lent_page("Lent volume", "Second volume"), "totalCount": 2},
            2,
            id="totalCount",
        ),
    ],
)
@pytest.mark.parametrize("executor", ["sync", "async"])
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_connection_sidecars_over_a_consumer_related_manager_read_over_http(
    executor: str,
    arguments: str,
    selection: str,
    answer: JSONObject,
    loan_reads: int,
) -> None:
    """``filter:``, ``orderBy:`` and ``totalCount`` run over a deferred branch's ``loans_lent``.

    The coerced manager's queryset takes the sidecars after the key's reload;
    ``totalCount`` adds its count statement.
    """
    branch = _seed_lending_branch()
    loan_type = make_django_type(
        "OrdinaryLoanType",
        models.InterlibraryLoan,
        ("id", "title"),
        meta_extra={
            "filterset_class": _LoanTitleFilter,
            "orderset_class": _LoanTitleOrder,
            "connection": {"total_count": True},
        },
    )
    lent = DjangoConnectionField(loan_type, resolver=_loans_lent_resolver("def"))
    schema, prefix = _lending_schema(branch, "defer", lent, DjangoConnection[loan_type])
    with _completed_selects() as sql:
        payload = _post(
            executor,
            schema,
            prefix,
            f"lent{arguments} {{ edges {{ node {{ title }} }}{selection} }}",
        )

    assert payload == {"data": {"rows": [{"lent": answer}]}}, payload
    assert [statement_table(statement) for statement in sql] == [
        "library_branch",
        *["library_interlibraryloan"] * loan_reads,
    ], sql


def _lent_loan_type(branch: models.Branch, *, hidden_lender: bool) -> type[DjangoType]:
    """Declare ``OrdinaryLoanType``, its ``lender`` (when selected) hidden by its type's hook.

    ``HiddenBranchType.get_queryset`` excludes ``branch``, so a ``lender`` read through the
    hook answers ``null``, and a ``lender`` served from a cached parent answers the branch.
    """

    def hide_branch(
        _cls: type[DjangoType],
        queryset: QuerySet[Model],
        _info: object,
    ) -> QuerySet[Model]:
        return queryset.exclude(pk=branch.pk)

    _ = make_django_type(
        "HiddenBranchType",
        models.Branch,
        ("name",),
        node=False,
        namespace_extra={"get_queryset": classmethod(hide_branch)},
    )
    loan_type = make_django_type(
        "OrdinaryLoanType",
        models.InterlibraryLoan,
        ("title", "lender") if hidden_lender else ("title",),
        node=False,
    )
    finalize_django_types()
    return loan_type


def _root_loans_lent_resolver(branch: models.Branch, kind: str) -> Callable[..., object]:
    """A root resolver returning a deferred-key copy of ``branch``'s ``loans_lent`` manager."""
    row = models.Branch.objects.defer("isil").get(pk=branch.pk)

    def loans(root: object, info: strawberry.Info[object, object]) -> object:
        del root, info
        return row.loans_lent

    async def loans_async(root: object, info: strawberry.Info[object, object]) -> object:
        del root, info
        return row.loans_lent

    return loans_async if kind == "async-def" else loans


@pytest.mark.parametrize(
    (
        "hidden_lender",
        "document",
        "answer",
        "statements",
    ),
    [
        pytest.param(
            False,
            "{ lent { title } }",
            [{"title": title} for title in _LENT_TITLES],
            ["library_branch", "library_interlibraryloan"],
            id="unselected",
        ),
        pytest.param(
            True,
            "{ lent { title lender { name } } }",
            [{"title": title, "lender": None} for title in _LENT_TITLES],
            ["library_branch", "library_interlibraryloan", "library_branch"],
            id="hidden",
        ),
    ],
)
@pytest.mark.parametrize(
    ("kind", "executor"),
    [("def", "sync"), ("def", "async"), ("async-def", "async")],
)
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_optimized_root_returning_a_related_manager_over_a_deferred_key_reads_over_http(
    *,
    kind: str,
    executor: str,
    hidden_lender: bool,
    document: str,
    answer: list[JSONObject],
    statements: list[str],
) -> None:
    """A plain root returning a deferred branch's ``loans_lent`` is optimized and read.

    ``DjangoOptimizerExtension`` coerces the root ``Manager`` (in a worker hop under
    async), plans the queryset, and the key's reload and the loans are the two statements
    on every Django version: the root's rows carry no related manager's parent, so no row
    reads the ``lender_id`` the planned ``.only()`` defers. Selected, ``lender`` is read
    through its type's ``get_queryset``, which hides the branch, in one more statement.
    """
    branch = _seed_lending_branch()
    loan_type = _lent_loan_type(branch, hidden_lender=hidden_lender)
    lent = strawberry.field(resolver=_root_loans_lent_resolver(branch, kind))
    query = strawberry.type(
        type("Query", (), {"__annotations__": {"lent": list[loan_type]}, "lent": lent}),
    )

    optimizer = DjangoOptimizerExtension()
    schema = DjangoSchema(
        query=query,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
        error_policy={"enabled": False},
    )
    post = async_to_sync(_post_async) if executor == "async" else _MOUNT.payload
    with _completed_selects() as sql:
        payload = post(schema, document)

    assert payload == {"data": {"lent": answer}}
    assert [statement_table(statement) for statement in sql] == statements, sql


@pytest.mark.parametrize(
    ("optimizer", "lender_reads"),
    [pytest.param("off", 2 * len(_LENT_TITLES), id="off"), pytest.param("on", 1, id="on")],
)
@pytest.mark.parametrize(
    ("kind", "executor"),
    [("def", "sync"), ("def", "async"), ("async-def", "async")],
)
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_list_field_resolver_returning_a_related_manager_reads_its_parent_through_the_hook(
    kind: str,
    executor: str,
    optimizer: str,
    lender_reads: int,
) -> None:
    """A root ``DjangoListField`` ``resolver=`` over ``loans_lent`` reads ``lender`` via its hook.

    The seal clones the coerced manager's queryset with no related manager's parent, so no
    loan carries the branch: after the key's reload and the loans, ``lender`` is read
    through ``HiddenBranchType.get_queryset``, which hides it, in one planned statement, or
    without the optimizer in a lazy load and a hook read per loan.
    """
    branch = _seed_lending_branch()
    loan_type = _lent_loan_type(branch, hidden_lender=True)
    lent = DjangoListField(loan_type, resolver=_root_loans_lent_resolver(branch, kind))
    query = strawberry.type(
        type("Query", (), {"__annotations__": {"lent": list[loan_type]}, "lent": lent}),
    )
    optimizer_extension = DjangoOptimizerExtension()
    schema = DjangoSchema(
        query=query,
        config=strawberry_config(),
        extensions=[lambda: optimizer_extension] if optimizer == "on" else [],
        error_policy={"enabled": False},
    )
    post = async_to_sync(_post_async) if executor == "async" else _MOUNT.payload
    with _completed_selects() as sql:
        payload = post(schema, "{ lent { title lender { name } } }")

    assert payload == {"data": {"lent": [{"title": t, "lender": None} for t in _LENT_TITLES]}}
    assert [statement_table(statement) for statement in sql] == [
        "library_branch",
        "library_interlibraryloan",
        *["library_branch"] * lender_reads,
    ], sql


class _ReadingLoanManager(BaseManager[models.InterlibraryLoan]):
    """A project manager subclassing ``BaseManager``, so no ``Manager`` instance.

    ``BaseManager.from_queryset`` builds such a class. Its ``get_queryset`` reads the
    database, as a project manager's may, so ``all()`` raises on the event loop.
    """

    @override
    def get_queryset(self) -> QuerySet[models.InterlibraryLoan]:
        _ = models.Branch.objects.exists()
        return models.InterlibraryLoan.objects.order_by("pk")


def _reading_loan_manager() -> _ReadingLoanManager:
    """An ``InterlibraryLoan`` manager of ``_ReadingLoanManager``'s class, unrouted."""
    manager = _ReadingLoanManager()
    manager.model = models.InterlibraryLoan
    return manager


@pytest.mark.parametrize(
    ("surface", "answer"),
    [
        pytest.param("list", [{"title": "Lent volume"}], id="list"),
        pytest.param("connection", _lent_page("Lent volume"), id="connection"),
        pytest.param(
            "root",
            [{"title": "Lent volume"}, {"title": "Second volume"}],
            id="root",
        ),
        pytest.param(
            "hook",
            [{"title": "Second volume"}, {"title": "Lent volume"}],
            id="hook",
        ),
    ],
)
@pytest.mark.parametrize("executor", ["sync", "async"])
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_a_manager_outside_manager_is_coerced_where_a_manager_is_over_http(
    surface: str,
    answer: JSONObject | list[JSONObject],
    executor: str,
) -> None:
    """A manager subclassing ``BaseManager`` outside ``Manager`` is a manager source on every route.

    A list or connection ``resolver=`` return, an optimized root's return and a
    ``get_queryset`` result are coerced to the manager's queryset (in a worker hop under
    async, where its ``get_queryset`` reads the database): the list and connection read
    their loans through the type's hook, which hides ``Second volume``. Every route but the
    root field orders the coerced queryset by ``orderBy: [{ title: DESC }]``; the root field
    takes no arguments, so its rows keep the manager's own ``pk`` order.
    """
    _ = _seed_lending_branch()

    def hide_second(_cls: type[DjangoType], queryset: QuerySet[Model], _info: object) -> object:
        if surface == "hook":
            return _reading_loan_manager()
        return queryset.exclude(title=_LENT_TITLES[1])

    loan_type = make_django_type(
        "ManagedLoanType",
        models.InterlibraryLoan,
        ("id", "title"),
        node=surface == "connection",
        meta_extra={"orderset_class": _LoanTitleOrder},
        namespace_extra={"get_queryset": classmethod(hide_second)},
    )
    finalize_django_types()

    def reading_manager(root: object, info: strawberry.Info[object, object]) -> object:
        del root, info
        return _reading_loan_manager()

    field: object = (
        DjangoConnectionField(loan_type, resolver=reading_manager)
        if surface == "connection"
        else strawberry.field(resolver=reading_manager)
        if surface == "root"
        else DjangoListField(loan_type, resolver=None if surface == "hook" else reading_manager)
    )
    annotation = DjangoConnection[loan_type] if surface == "connection" else list[loan_type]
    query = strawberry.type(
        type("Query", (), {"__annotations__": {"lent": annotation}, "lent": field}),
    )
    optimizer = DjangoOptimizerExtension()
    schema = DjangoSchema(
        query=query,
        config=strawberry_config(),
        extensions=[lambda: optimizer] if surface == "root" else [],
        error_policy={"enabled": False},
    )
    post = async_to_sync(_post_async) if executor == "async" else _MOUNT.payload
    selection = "edges { node { title } }" if surface == "connection" else "title"
    arguments = "" if surface == "root" else "(orderBy: [{ title: DESC }])"
    payload = post(schema, f"{{ lent{arguments} {{ {selection} }} }}")

    assert payload == {"data": {"lent": answer}}, payload


@pytest.mark.parametrize(
    ("hook", "executor"),
    [("sync", "sync"), ("sync", "async"), ("async-def", "async")],
)
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_get_queryset_returning_a_related_manager_over_a_deferred_key_reads_over_http(
    hook: str,
    executor: str,
) -> None:
    """A ``get_queryset`` returning a deferred branch's ``loans_lent`` serves those loans.

    The hook fetches the branch, the sealed result's coercion reloads its key (in a worker
    hop under async), then the loans are read: three statements.
    """
    branch = _seed_lending_branch()

    def lender_loans(_cls: type[DjangoType], _queryset: QuerySet[Model], _info: object) -> object:
        return models.Branch.objects.defer("isil").get(pk=branch.pk).loans_lent

    async def lender_loans_async(
        _cls: type[DjangoType],
        _queryset: QuerySet[Model],
        _info: object,
    ) -> object:
        return (await models.Branch.objects.defer("isil").aget(pk=branch.pk)).loans_lent

    loan_type = make_django_type(
        "LenderLoanType",
        models.InterlibraryLoan,
        ("title",),
        node=False,
        namespace_extra={
            "get_queryset": classmethod(
                lender_loans_async if hook == "async-def" else lender_loans,
            ),
        },
    )
    finalize_django_types()
    query = strawberry.type(
        type(
            "Query",
            (),
            {"__annotations__": {"lent": list[loan_type]}, "lent": DjangoListField(loan_type)},
        ),
    )
    schema = DjangoSchema(query=query, config=strawberry_config(), error_policy={"enabled": False})
    post = async_to_sync(_post_async) if executor == "async" else _MOUNT.payload
    with _completed_selects() as sql:
        payload = post(schema, "{ lent { title } }")

    assert payload == {"data": {"lent": [{"title": title} for title in _LENT_TITLES]}}
    assert [statement_table(statement) for statement in sql] == [
        "library_branch",
        "library_branch",
        "library_interlibraryloan",
    ], sql
