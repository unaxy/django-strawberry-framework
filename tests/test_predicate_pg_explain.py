"""Postgres planner regression for the row-preserving to-many filter predicates.

A flat filter leaf over a to-many path compiles to one of two shapes, both
pinned here:

- a routed leaf (``scalar_filters.ScalarSpecimenFilter``'s generated reverse-FK relation key
  ``children``, whose relation no ``RelatedFilter`` declares and whose target
  type scopes nothing, so it is not walked) is one ``EXISTS`` correlated on the
  outer primary key (``optimizer/predicates.py::correlated_inner_root``);
- a walked leaf (``library_filters.LoanFilter``'s ``book__loans__patron__email__icontains``,
  every relation of which a ``RelatedFilter`` declares) is one ``EXISTS`` per
  declared hop, each built from that hop's visible rows and correlated on the
  link columns (``optimizer/predicates.py::related_rows_exist``).

A logical arm is planned as a join, whatever its size: ``not`` as an anti-join over its
``NOT EXISTS`` (``optimizer/predicates.py::row_among``) and ``or`` as a join over its arms' one
union (``optimizer/predicates.py::row_among_any``). A subplan in its place is the shape
PostgreSQL reruns once per outer row when the arm is too large to hash.

A cascade's nullable edge, where the target's hook holds no query of its own, is an ``EXISTS``
beside its null test (``optimizer/predicates.py::link_among``), which PostgreSQL probes or
hashes: an ``IN`` there whose rows are too many to hash in ``work_mem`` is a materialized
subplan scanned per outer row.

Live HTTP pins the emitted SQL and payloads; rungs 1-3 cannot observe
``EXPLAIN (ANALYZE, BUFFERS)`` actual-row counts, which is not a GraphQL wire
shape. Each row asserts the top plan node's ACTUAL rows equal the production
result and the dedup oracle, so no outer row is multiplied.

The whole module is ``@pytest.mark.pg`` so the default SQLite suite auto-skips
it (root ``conftest.py``).
"""

import datetime
import re
import uuid
from typing import TYPE_CHECKING

import pytest
from apps.library import filters as library_filters
from apps.library.models import Book, Branch, Loan, Patron, RepairTicket, Shelf, Venue
from apps.library.schema import VenueType
from apps.scalars import filters as scalar_filters
from apps.scalars.models import ScalarSpecimen
from django.db import connection as db_connection
from django.db.models import Model, QuerySet
from django.db.models.sql.compiler import SQLCompiler
from django.http import HttpRequest
from schema_reload import reload_all_project_schemas

from django_strawberry_framework import apply_cascade_permissions
from django_strawberry_framework.utils._narrowing import (
    require_instance,
)
from django_strawberry_framework.utils.typing import object_result
from tests._idioms import first_column_texts, saved_pk

if TYPE_CHECKING:
    from django_strawberry_framework.filters import FilterSet

pytestmark = [pytest.mark.pg, pytest.mark.django_db]

_NEEDLE = "cardio"
_SPECIMEN_LEAF = "children"
_LOAN_LEAF = "book__loans__patron__email__icontains"
_LOAN_HOPS = ("book", "loans", "patron")


@pytest.fixture(autouse=True)
def _project_schema() -> None:
    """Register every fakeshop type, so each declared hop resolves its target type."""
    reload_all_project_schemas()


def _seed_library() -> None:
    """Loans over books and patrons; every fifth book is in ``repair`` (``BookType`` hides it)."""
    branch = Branch.objects.create(name="pg-explain-central")
    shelf = Shelf.objects.create(code="PGX", branch=branch)
    patrons = [
        Patron.objects.create(
            name=f"p{index}",
            email=(
                f"cardio{index}@example.com" if index % 4 == 0 else f"neuro{index}@example.com"
            ),
        )
        for index in range(12)
    ]
    books = [
        Book.objects.create(
            title=f"b{index}",
            shelf=shelf,
            circulation_status=(
                Book.CirculationStatus.REPAIR
                if index % 5 == 0
                else Book.CirculationStatus.AVAILABLE
            ),
        )
        for index in range(20)
    ]
    for book_index, book in enumerate(books):
        for offset in range(3):
            Loan.objects.create(
                book=book,
                patron=patrons[(book_index * 3 + offset) % len(patrons)],
                note=f"loan-{book_index}-{offset}",
            )


def _seed_specimens() -> list[int]:
    """Parent specimens with four children each; return the pks of every fourth child."""
    moment = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
    needle: list[int] = []
    for parent_index in range(10):
        parent = None
        for offset in range(5):
            specimen = ScalarSpecimen.objects.create(
                label=f"pg-explain-{parent_index}-{offset}",
                occurred_on=moment.date(),
                occurred_at=moment,
                occurred_time=moment.time(),
                external_id=uuid.UUID(int=0),
                parent=parent,
            )
            if parent is None:
                parent = specimen
            elif (parent_index + offset) % 4 == 0:
                needle.append(saved_pk(specimen))
    return needle


def _production_qs(
    filterset_cls: type["FilterSet"],
    leaf: str,
    root: QuerySet[Model],
    value: object = _NEEDLE,
) -> QuerySet[Model]:
    """Return the compiled ``.qs`` of a real fakeshop filter set for ``{leaf: value}``."""
    filterset_cls.get_filters()  # publish the expansion snapshot (as apply_* does).
    return filterset_cls(
        data={leaf: value},
        queryset=root.order_by("id"),
        request=HttpRequest(),
    ).qs


def _referenced_tables(qs: QuerySet[Model]) -> set[str]:
    """The tables the outer statement reads: aliases the SQL references.

    A join Django set up and then trimmed (resolving an ``OuterRef`` on a
    foreign-key column) stays in ``alias_map`` with no reference and is never
    emitted, so ``alias_map`` alone over-reports.
    """
    query = qs.query
    return {
        query.alias_map[alias].table_name for alias, refs in query.alias_refcount.items() if refs
    }


def _top_actual_rows(qs: QuerySet[Model]) -> tuple[str, int]:
    """Run ``EXPLAIN (ANALYZE, BUFFERS)`` on ``qs``'s exact statement; return the plan and top rows."""
    compiler = require_instance(object_result(qs.query.get_compiler, using=qs.db), SQLCompiler)
    compiled_sql, compiled_params = compiler.as_sql()
    with db_connection.cursor() as cursor:
        cursor.execute("EXPLAIN (ANALYZE, BUFFERS) " + compiled_sql, compiled_params)
        plan = "\n".join(first_column_texts(cursor))
    top_rows = re.search(r"actual time=[\d.]+\.\.[\d.]+ rows=(\d+)", plan)
    assert top_rows is not None
    return plan, int(top_rows.group(1))


def _assert_no_outer_fan_out(
    qs: QuerySet[Model],
    production_and_oracle: tuple[list[object], list[object]],
    *,
    table: str,
    correlation: str,
    exists: int,
) -> None:
    """``qs`` reads only ``table`` through ``exists`` correlated ``EXISTS``; EXPLAIN rows match.

    The top plan node's ACTUAL row count equals both the production result count
    and the dedup oracle, and neither the statement nor the plan carries ``DISTINCT``.
    """
    production_pks, oracle_pks = production_and_oracle
    sql = str(qs.query)
    assert qs.query.distinct is False
    assert sql.upper().count("EXISTS") == exists
    assert "DISTINCT" not in sql.upper()
    assert _referenced_tables(qs) == {table}
    assert correlation in sql
    assert production_pks == oracle_pks
    assert production_pks  # the seed guarantees matches, so the proof is non-vacuous.

    plan, top_actual_rows = _top_actual_rows(qs)
    assert "DISTINCT" not in plan.upper()
    assert top_actual_rows == len(production_pks)


def test_explain_analyze_buffers_shows_no_outer_fan_out_for_a_routed_leaf() -> None:
    """EXPLAIN(ANALYZE, BUFFERS) executes a routed leaf's query with no outer multiplication.

    One ``EXISTS`` correlated on the outer primary key; the oracle is the leaf
    invoked directly on the outer queryset, then deduplicated.
    """
    value = _seed_specimens()
    qs = _production_qs(
        scalar_filters.ScalarSpecimenFilter,
        _SPECIMEN_LEAF,
        ScalarSpecimen.objects.all(),
        value,
    )
    leaf = scalar_filters.ScalarSpecimenFilter.get_filters()[_SPECIMEN_LEAF]

    production_pks = list(qs.values_list("pk", flat=True))
    oracle_pks = sorted(
        leaf.filter(ScalarSpecimen.objects.all(), value).distinct().values_list("pk", flat=True),
    )

    _assert_no_outer_fan_out(
        qs,
        (production_pks, oracle_pks),
        table=ScalarSpecimen._meta.db_table,
        correlation='= ("scalars_scalarspecimen"."id")',
        exists=1,
    )


def test_explain_analyze_buffers_shows_no_outer_fan_out_for_a_walked_leaf() -> None:
    """EXPLAIN(ANALYZE, BUFFERS) executes a walked leaf's query with no outer multiplication.

    One ``EXISTS`` per declared hop, correlated on the link columns; the oracle
    is the same lookup over the loans an anonymous viewer sees
    (``BookType.get_queryset`` hides ``repair`` books; ``LoanType`` and
    ``PatronType`` hide nothing), so the walked result also differs from the
    raw-relation answer by the matches behind a hidden book.
    """
    _seed_library()
    qs = _production_qs(library_filters.LoanFilter, _LOAN_LEAF, Loan.objects.all())
    leaf = library_filters.LoanFilter.get_filters()[_LOAN_LEAF]
    raw = set(leaf.filter(Loan.objects.all(), _NEEDLE).values_list("pk", flat=True))
    assert len(raw) > qs.count()

    production_pks = list(qs.values_list("pk", flat=True))
    oracle_root = Loan.objects.exclude(book__circulation_status=Book.CirculationStatus.REPAIR)
    oracle_pks = sorted(
        leaf.filter(oracle_root, _NEEDLE).distinct().values_list("pk", flat=True),
    )

    _assert_no_outer_fan_out(
        qs,
        (production_pks, oracle_pks),
        table=Loan._meta.db_table,
        correlation='= ("library_loan"."book_id")',
        exists=len(_LOAN_HOPS),
    )


@pytest.mark.parametrize(
    ("operator", "arms", "titles"),
    [
        ("not", {"title": {"i_contains": "b1"}}, {"b0", *(f"b{index}" for index in range(2, 10))}),
        (
            "or",
            [{"title": {"i_contains": "b1"}}, {"title": {"exact": "b2"}}],
            {"b1", "b2", *(f"b{index}" for index in range(10, 20))},
        ),
    ],
    ids=["not", "or"],
)
def test_explain_plans_a_logical_arm_as_a_join(
    operator: str,
    arms: object,
    titles: set[str],
) -> None:
    """The arm joins the outer rows once: no subplan, and an anti-join for ``not``."""
    _seed_library()
    qs = _production_qs(library_filters.BookFilter, operator, Book.objects.all(), arms)
    assert {book.title for book in Book.objects.filter(pk__in=qs.values("pk"))} == titles

    plan, top_actual_rows = _top_actual_rows(qs)
    assert "SubPlan" not in plan, plan
    assert ("Anti Join" in plan) is (operator == "not"), plan
    assert top_actual_rows == len(titles)


def test_explain_never_rescans_a_cascades_nullable_edge_too_large_to_hash() -> None:
    """The visible targets outgrow ``work_mem``, and no plan node holds them for a rescan."""
    size = 6000
    yard = Venue.objects.create(name="yard")
    tickets = RepairTicket.objects.bulk_create(
        RepairTicket(code=f"{'VOID-' if index % 100 == 0 else 'T-'}{index}", venue=yard)
        for index in range(size)
    )
    Venue.objects.bulk_create(Venue(name="led", lead_ticket=ticket) for ticket in tickets)
    with db_connection.cursor() as cursor:
        cursor.execute("ANALYZE library_venue, library_repairticket")
        cursor.execute("SET LOCAL work_mem = '64kB'")
    qs = apply_cascade_permissions(VenueType, Venue.objects.all(), None)

    plan, top_actual_rows = _top_actual_rows(qs)

    assert "SubPlan" in plan, plan
    assert "Materialize" not in plan, plan
    assert top_actual_rows == size - size // 100 + 1
