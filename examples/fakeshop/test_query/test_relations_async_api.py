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
    json_at,
    json_list,
    json_str,
    response_json,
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


@pytest.mark.parametrize("shape", ["list", "connection"])
@pytest.mark.parametrize("target", ["plain", "sync-hook", "async-hook"])
@pytest.mark.parametrize("executor", ["sync", "async"])
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_reverse_fk_over_a_deferred_to_field_key_reads_over_http(
    executor: str,
    target: str,
    shape: str,
) -> None:
    """An unprefetched reverse FK whose ``to_field`` key the root deferred loads the key, then the rows.

    The list field and its ``<field>Connection`` sibling build the manager, which
    reloads the key, in one worker hop under async, then run the target's hook
    (``"Hidden"`` stays off the wire). The sync executor refuses an ``async def`` hook
    after the reload.
    """
    node = shape == "connection"
    branch = models.Branch.objects.create(name="Lending branch", isil="ISIL-1")
    _ = models.InterlibraryLoan.objects.create(lender=branch, title="Lent volume")
    _ = models.InterlibraryLoan.objects.create(lender=branch, title="Hidden")
    row = models.Branch.objects.defer("isil").get(pk=branch.pk)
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

    schema = DjangoSchema(query=Query, config=strawberry_config(), error_policy={"enabled": False})
    post = async_to_sync(_post_async) if executor == "async" else _MOUNT.payload
    selection = _relation_selection("loansLent", "title", node=node)
    with _completed_selects() as sql:
        payload = post(schema, f"{{ branches {{ {selection} }} }}")

    if target == "async-hook" and executor == "sync":
        reader = (
            "A connection field runs its synchronous pipeline"
            if node
            else "A generated relation resolver reads its target type's get_queryset"
        )
        refusal = (
            "OrdinaryLoanType.get_queryset returned a coroutine in a sync resolver context. "
            f"{reader} under schema.execute_sync(), which cannot await an async get_queryset "
            "hook; run the operation with await schema.execute() (or the async view), or redefine "
            "get_queryset as a sync method."
        )
        path = ["branches", 0, "loansLentConnection" if node else "loansLent"]
        assert [
            (json_at(error, "message"), json_at(error, "path"))
            for error in json_list(payload, "errors")
        ] == [(refusal, path)]
        tables: tuple[str, ...] = ("library_branch",)
    else:
        [served] = json_list(payload, "data", "branches")
        rows = _relation_rows(served, "loansLent", node=node)
        titles = sorted(json_str(loan, "title") for loan in rows)
        assert titles == (["Hidden"] if target == "plain" else []) + ["Lent volume"]
        assert payload.get("errors") is None, payload
        tables = ("library_branch", "library_interlibraryloan")
    assert len(sql) == len(tables)
    assert all(f'FROM "{t}"' in stmt for t, stmt in zip(tables, sql, strict=True))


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
    tables = ("django_content_type", "library_taggeditem")
    assert len(sql) == len(tables)
    assert all(f'FROM "{t}"' in stmt for t, stmt in zip(tables, sql, strict=True))


@pytest.mark.parametrize("executor", ["sync", "async"])
@pytest.mark.parametrize("mode", ["warn", "raise"])
@pytest.mark.parametrize("key", ["loaded", "deferred"])
@pytest.mark.parametrize("shape", ["null-key", "keyed"])
@pytest.mark.parametrize("target", ["plain", "hook"])
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_strictness_reports_a_reverse_fk_only_when_its_read_queries_over_http(
    executor: str,
    mode: str,
    key: str,
    shape: str,
    target: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A reverse FK whose loaded ``to_field`` key is NULL answers ``[]`` with no query and no report.

    Django's related manager answers ``none()`` for a NULL key, so the read runs no
    statement, through the target's ``get_queryset`` too. A keyed branch's unprefetched
    read queries and is reported, and so is a deferred key, which the manager reloads
    with a query of its own (reported before it runs, so ``"raise"`` runs none).
    """
    hook = target == "hook"
    deferred = key == "deferred"
    keyed = shape == "keyed"
    branch = models.Branch.objects.create(name="Lending branch", isil="ISIL-1" if keyed else None)
    _ = models.InterlibraryLoan.objects.create(lender=branch if keyed else None, title="Lent")
    _ = models.InterlibraryLoan.objects.create(lender=branch if keyed else None, title="Hidden")
    branches = models.Branch.objects.defer("isil") if deferred else models.Branch.objects
    row = branches.get(pk=branch.pk)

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
    schema = DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
        error_policy={"enabled": False},
    )
    post = async_to_sync(_post_async) if executor == "async" else _MOUNT.payload
    with (
        caplog.at_level("WARNING", logger="django_strawberry_framework"),
        _completed_selects() as sql,
    ):
        payload = post(schema, "{ branches { loansLent { title } } }")

    reported = keyed or deferred
    warnings = [message for message in caplog.messages if message.startswith("Potential N+1 on ")]
    assert warnings == (["Potential N+1 on loans_lent"] if reported and mode == "warn" else [])
    if reported and mode == "raise":
        assert [
            (json_at(error, "message"), json_at(error, "path"))
            for error in json_list(payload, "errors")
        ] == [("Unplanned N+1: loans_lent", ["branches", 0, "loansLent"])]
        assert tables_named(sql, "library_branch", "library_interlibraryloan") == [], sql
        return
    assert payload.get("errors") is None, payload
    [served] = json_list(payload, "data", "branches")
    titles = sorted(json_str(loan, "title") for loan in json_list(served, "loansLent"))
    assert titles == (([] if hook else ["Hidden"]) + ["Lent"] if keyed else [])
    # The deferred key's reload, then the loans read when the key is set.
    assert table_reads(sql, "library_branch", "library_interlibraryloan") == {
        "library_branch": int(deferred),
        "library_interlibraryloan": int(keyed),
    }, sql


@pytest.mark.parametrize("executor", ["sync", "async"])
@pytest.mark.parametrize("mode", ["warn", "raise"])
@pytest.mark.parametrize("key", ["loaded-null", "deferred"])
@pytest.mark.parametrize("target", ["plain", "hook"])
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_strictness_reports_a_reverse_fk_connection_before_it_builds_the_manager_over_http(
    executor: str,
    mode: str,
    key: str,
    target: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unplanned ``<field>Connection`` is reported before its manager is built.

    The connection's per-parent read probes no instance, so a loaded NULL ``to_field``
    key is reported as a deferred one is. The report goes first: ``"raise"`` refuses with
    no query (the deferred key's reload included), ``"warn"`` logs, then the deferred key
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
    hook = "sync-hook" if target == "hook" else "plain"
    _ = _local_type("OrdinaryLoanType", models.InterlibraryLoan, "title", hook, node=True)
    branch_type = _local_type("OrdinaryBranchType", models.Branch, "loans_lent", node=True)
    finalize_django_types()

    @strawberry.type
    class Query:
        branches: list[models.Branch] = strawberry.field(
            resolver=lambda: [row],
            graphql_type=list[branch_type],
        )

    optimizer = DjangoOptimizerExtension(strictness=mode)
    schema = DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
        error_policy={"enabled": False},
    )
    post = async_to_sync(_post_async) if executor == "async" else _MOUNT.payload
    selection = _relation_selection("loansLent", "title", node=True)
    with (
        caplog.at_level("WARNING", logger="django_strawberry_framework"),
        _completed_selects() as sql,
    ):
        payload = post(schema, f"{{ branches {{ {selection} }} }}")

    flagged = "loans_lent (not window-planned; resolving per-parent)"
    warnings = [message for message in caplog.messages if message.startswith("Potential N+1 on ")]
    assert warnings == ([f"Potential N+1 on {flagged}"] if mode == "warn" else [])
    if mode == "raise":
        assert [
            (json_at(error, "message"), json_at(error, "path"))
            for error in json_list(payload, "errors")
        ] == [(f"Unplanned N+1: {flagged}", ["branches", 0, "loansLentConnection"])]
        assert not sql
        return
    assert payload.get("errors") is None, payload
    [served] = json_list(payload, "data", "branches")
    titles = sorted(
        json_str(loan, "title") for loan in _relation_rows(served, "loansLent", node=True)
    )
    assert titles == ((["Hidden"] if hook == "plain" else []) + ["Lent"] if deferred else [])
    tables = ("library_branch", "library_interlibraryloan") if deferred else ()
    assert len(sql) == len(tables)
    assert all(f'FROM "{t}"' in stmt for t, stmt in zip(tables, sql, strict=True))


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
_CONSUMER_MANAGER_CASES = [
    pytest.param(field, kind, route, executor, id=f"{field}-{kind}-{route}-{executor}")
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
    tables = (*(("library_branch",) if route == "type-hook" else ()), "library_branch")
    tables = (*tables, "library_interlibraryloan")
    assert len(sql) == len(tables)
    assert all(f'FROM "{t}"' in stmt for t, stmt in zip(tables, sql, strict=True))


@pytest.mark.parametrize(
    (
        "arguments",
        "selection",
        "titles",
        "total",
    ),
    [
        pytest.param('(filter: { title: { exact: "Lent volume" } })', "", ["Lent volume"], None),
        pytest.param("(orderBy: [{ title: DESC }])", "", ["Second volume", "Lent volume"], None),
        pytest.param("", " totalCount", ["Lent volume", "Second volume"], 2),
    ],
    ids=["filter", "orderBy", "totalCount"],
)
@pytest.mark.parametrize("executor", ["sync", "async"])
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_connection_sidecars_over_a_consumer_related_manager_read_over_http(
    executor: str,
    arguments: str,
    selection: str,
    titles: list[str],
    total: int | None,
) -> None:
    """``filter:``, ``orderBy:`` and ``totalCount`` run over a deferred branch's ``loans_lent``.

    The coerced manager's queryset takes the sidecars; ``totalCount`` adds its count.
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

    assert payload.get("errors") is None, payload
    assert _lent_rows(payload, prefix, connection_field=True) == titles
    if total is not None:
        assert json_at(payload, "data", "rows", 0, "lent", "totalCount") == total
    tables = ("library_branch", *["library_interlibraryloan"] * (2 if total else 1))
    assert len(sql) == len(tables)
    assert all(f'FROM "{t}"' in stmt for t, stmt in zip(tables, sql, strict=True))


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


@pytest.mark.parametrize("lender", ["unselected", "hidden"])
@pytest.mark.parametrize(
    ("kind", "executor"),
    [("def", "sync"), ("def", "async"), ("async-def", "async")],
)
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_optimized_root_returning_a_related_manager_over_a_deferred_key_reads_over_http(
    kind: str,
    executor: str,
    lender: str,
) -> None:
    """A plain root returning a deferred branch's ``loans_lent`` is optimized and read.

    ``DjangoOptimizerExtension`` coerces the root ``Manager`` (in a worker hop under
    async), plans the queryset, and the key's reload and the loans are the two statements
    on every Django version: the root's rows carry no related manager's parent, so no row
    reads the ``lender_id`` the planned ``.only()`` defers. Selected, ``lender`` is read
    through its type's ``get_queryset``, which hides the branch, in one more statement.
    """
    branch = _seed_lending_branch()
    hidden = lender == "hidden"
    loan_type = _lent_loan_type(branch, hidden_lender=hidden)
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
        payload = post(
            schema,
            "{ lent { title lender { name } } }" if hidden else "{ lent { title } }",
        )

    rows = [
        {"title": title, "lender": None} if hidden else {"title": title} for title in _LENT_TITLES
    ]
    assert payload == {"data": {"lent": rows}}
    tables = (
        "library_branch",
        "library_interlibraryloan",
        *(["library_branch"] if hidden else []),
    )
    assert len(sql) == len(tables)
    assert all(f'FROM "{t}"' in stmt for t, stmt in zip(tables, sql, strict=True))


@pytest.mark.parametrize("optimizer", ["off", "on"])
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
    lenders = 1 if optimizer == "on" else 2 * len(_LENT_TITLES)
    tables = ("library_branch", "library_interlibraryloan", *["library_branch"] * lenders)
    assert len(sql) == len(tables)
    assert all(f'FROM "{t}"' in stmt for t, stmt in zip(tables, sql, strict=True))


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
    ("surface", "titles"),
    [
        pytest.param("list", ["Lent volume"], id="list"),
        pytest.param("connection", ["Lent volume"], id="connection"),
        pytest.param("root", ["Lent volume", "Second volume"], id="root"),
        pytest.param("hook", ["Second volume", "Lent volume"], id="hook"),
    ],
)
@pytest.mark.parametrize("executor", ["sync", "async"])
@pytest.mark.usefixtures("private_registry")
@pytest.mark.django_db(transaction=True)
def test_a_manager_outside_manager_is_coerced_where_a_manager_is_over_http(
    surface: str,
    titles: list[str],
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

    def lent(root: object, info: strawberry.Info[object, object]) -> object:
        del root, info
        return _reading_loan_manager()

    field: object = (
        DjangoConnectionField(loan_type, resolver=lent)
        if surface == "connection"
        else strawberry.field(resolver=lent)
        if surface == "root"
        else DjangoListField(loan_type, resolver=None if surface == "hook" else lent)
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

    rows: list[JSONObject] = [{"title": title} for title in titles]
    lent_answer: JSONObject | list[JSONObject] = (
        {"edges": [{"node": row} for row in rows]} if surface == "connection" else rows
    )
    assert payload == {"data": {"lent": lent_answer}}, payload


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
    tables = ("library_branch", "library_branch", "library_interlibraryloan")
    assert len(sql) == len(tables)
    assert all(f'FROM "{t}"' in stmt for t, stmt in zip(tables, sql, strict=True))
