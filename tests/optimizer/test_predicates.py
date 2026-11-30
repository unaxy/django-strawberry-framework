"""Executable ORM tests for the correlated-EXISTS predicate primitive.

Guards, evaluated-outer parity, composite-pk
correlation, ``_base_manager`` start, and ``related_rows_exist``'s link-column
correlation over multi-column links have no GraphQL envelope. Row-preserving
EXISTS SQL without ``SELECT DISTINCT`` is
``examples/fakeshop/test_query/test_library_api.py::test_genre_connection_flat_leaf_sql_shape_is_row_preserving``
and
``examples/fakeshop/test_query/test_library_api.py::test_library_loans_deep_leaf_sql_shape_is_row_preserving``.
"""

import pytest
from apps.library.models import Book, Branch, Genre, Shelf, TaggedItem
from django.db import connection
from django.db.models import CompositePrimaryKey, Exists, F, Model, Q, QuerySet, Value
from django.db.models.functions import Upper
from django.db.models.lookups import Lookup

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.optimizer.predicates import (
    _condition_names,
    correlated_inner_root,
    related_rows_exist,
    visible_value,
)
from django_strawberry_framework.utils._narrowing import list_of, read_attr
from tests._idioms import saved_pk
from tests._relation_fixtures import (
    RpCompositeChild,
    RpCompositeParent,
    relation_fixture_tables,
)

pytestmark = pytest.mark.django_db


def _compose(outer: QuerySet[Model], child_predicate: dict[str, object]) -> QuerySet[Model]:
    """Mirror the real caller shape: correlate, filter the inner, filter the outer by it."""
    return outer.filter(Exists(correlated_inner_root(outer).filter(**child_predicate)))


def _shelf() -> Shelf:
    branch = Branch.objects.create(name="Central")
    return Shelf.objects.create(code="A1", branch=branch)


@pytest.mark.parametrize(
    "condition",
    [
        pytest.param(Q(title__in=[F("label_ref"), "literal"]), id="list"),
        pytest.param(Q(title__in=(Upper(F("label_ref")),)), id="expression-in-tuple"),
    ],
)
def test_condition_reads_annotation_references_in_iterable_operands(condition: Q) -> None:
    """Django resolves expression-valued sequence members even when Q.flatten stops."""
    rows = Book.objects.alias(label_ref=Value("ordinary"))
    _sql, params = rows.filter(condition).query.sql_with_params()
    assert "ordinary" in params
    assert _condition_names(condition, rows.query) == {"label_ref"}


def test_database_alias_preserved() -> None:
    assert correlated_inner_root(Book.objects.using("nonexistent")).db == "nonexistent"


def test_evaluated_outer_parity() -> None:
    shelf = _shelf()
    matching = Book.objects.create(title="One", shelf=shelf)
    Book.objects.create(title="Two", shelf=shelf)
    matching.genres.add(Genre.objects.create(name="science fiction"))

    evaluated = Book.objects.all()
    list(evaluated)  # force _result_cache
    result_e = _compose(evaluated, {"genres__name__icontains": "scien"})
    result_f = _compose(Book.objects.all(), {"genres__name__icontains": "scien"})

    rows_e = list(result_e.order_by("pk").values_list("pk", flat=True))
    rows_f = list(result_f.order_by("pk").values_list("pk", flat=True))
    assert rows_e == rows_f == [saved_pk(matching)]


@pytest.mark.django_db(transaction=True)
def test_composite_pk_correlation_executes_on_composite_fixture() -> None:
    """Composite pks share the single ``pk=OuterRef("pk")`` correlation, proven on a real table.

    The proof executes against a real composite-primary-key table.

    The ``RpCompositeParent`` fixture (``CompositePrimaryKey("tenant_id",
    "code")``) supplies the DB-backed composite table the fakeshop apps lack, so
    the correlation executes here. Django compiles the sole
    ``pk=OuterRef("pk")`` correlation to a tuple comparison over both member
    columns: the structural pin below shows the lhs is a ``ColPairs`` over the
    composite pk's member fields, and the execution below shows a parent with two
    matching children returned exactly once (no fan-out), a childless parent
    excluded, and ``EXISTS`` in the compiled SQL.
    """
    # Structural pin: the correlation is the single pk=OuterRef("pk") term, whose
    # composite lhs targets exactly the primary key's member fields (a tuple
    # comparison), keeping the single-implementation claim.
    inner_root = correlated_inner_root(RpCompositeParent.objects.all())
    (child,) = inner_root.query.where.children
    assert isinstance(child, Lookup)
    assert child.lookup_name == "exact"
    composite_pk = RpCompositeParent._meta.pk
    assert isinstance(composite_pk, CompositePrimaryKey)
    assert tuple(list_of(read_attr(read_attr(child, "lhs"), "targets"))) == tuple(
        composite_pk.fields,
    )
    rhs = read_attr(child, "rhs")
    assert read_attr(rhs, "name") == "pk"
    assert "OuterRef" in type(rhs).__name__

    with relation_fixture_tables(connection):
        matched = RpCompositeParent.objects.create(tenant_id=1, code="MATCH", label="m")
        RpCompositeChild.objects.create(parent=matched, name="hit one")
        RpCompositeChild.objects.create(parent=matched, name="hit two")
        empty = RpCompositeParent.objects.create(tenant_id=1, code="EMPTY", label="e")

        outer = RpCompositeParent.objects.all()
        inner = correlated_inner_root(outer).filter(children__name__icontains="hit")
        result = outer.filter(Exists(inner))

        codes = list(result.order_by("tenant_id", "code").values_list("code", flat=True))
        # Only the parent with matching children, and the multi-child parent
        # appears exactly once (no fan-out duplicate).
        assert codes == ["MATCH"]
        assert result.count() == 1
        assert empty.code not in codes
        assert "EXISTS" in str(result.query).upper()


def test_base_manager_start_does_not_leak_outer_filters() -> None:
    inner = correlated_inner_root(Book.objects.filter(title="x"))
    # Only the OuterRef correlation is present; the outer's filters never leak in.
    assert len(inner.query.where.children) == 1


@pytest.mark.django_db(transaction=True)
def test_related_rows_exist_correlates_both_directions_of_a_multi_column_link() -> None:
    """A two-column ``ForeignObject`` correlates on both column pairs, forward and reverse.

    Each parent matches only through its own children: a child sharing one of
    the two key columns with another parent never reaches it.
    """
    with relation_fixture_tables(connection):
        left = RpCompositeParent.objects.create(tenant_id=1, code="LEFT", label="l")
        right = RpCompositeParent.objects.create(tenant_id=2, code="LEFT", label="r")
        lonely = RpCompositeParent.objects.create(tenant_id=1, code="LONELY", label="x")
        RpCompositeChild.objects.create(parent=left, name="kept")
        RpCompositeChild.objects.create(parent=right, name="other")

        kept = RpCompositeChild.objects.filter(name="kept")
        parents = RpCompositeParent.objects.filter(
            related_rows_exist(RpCompositeParent, "children", kept, using="default"),
        )
        assert list(parents.values_list("label", flat=True)) == ["l"]
        none_kept = RpCompositeParent.objects.filter(
            ~related_rows_exist(RpCompositeParent, "children", kept, using="default"),
        )
        assert set(none_kept.values_list("label", flat=True)) == {"r", "x"}
        assert lonely.label == "x"
        children = RpCompositeChild.objects.filter(
            related_rows_exist(
                RpCompositeChild,
                "parent",
                RpCompositeParent.objects.filter(label="r"),
                using="default",
            ),
        )
        assert list(children.values_list("name", flat=True)) == ["other"]


def test_related_rows_exist_rejects_a_segment_without_link_columns() -> None:
    """A ``GenericForeignKey`` names no link columns, so nothing could correlate it: it raises."""
    with pytest.raises(ConfigurationError, match="segment 'content_object' is not a relation"):
        related_rows_exist(TaggedItem, "content_object", Branch.objects.all(), using="default")


def test_visible_value_needs_a_test_to_guard_the_value() -> None:
    """``visible_value`` nests one ``CASE`` per test; an empty sequence guards nothing."""
    with pytest.raises(ValueError, match="not enough values to unpack"):
        visible_value("name", [])
