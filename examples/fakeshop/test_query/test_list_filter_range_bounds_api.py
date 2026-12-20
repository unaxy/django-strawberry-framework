"""A shipped ``ListFilter`` with ``range`` applies exactly two bounds; any other count is refused.

Django's ``Range`` reads a list's first two members, so a one-member list would raise an
``IndexError`` and a three-member one a ``TypeError`` past the form. The filter's form field
refuses both before any query runs, with django-filter's ``BaseRangeField`` message and code
(``Range query expects two values.``, ``invalid_values``), as ``FILTER_INVALID`` keyed by the
filter under the sync and the async view alike (``filters/base.py::_ElementField.validate``).
Each row declares ``span = ListFilter(field_name=<column>, lookup_expr="range")`` on a
module-local set over an integer, a date or a text column: two bounds answer the rows between
them flat and their complement under ``not``, an empty list matches no row (every row under
``not``), and raw form data (``?span=20,40``) answers the same rows, refuses one or three
bounds with the same message and code, and reads an empty ``?span=`` as no constraint. The
flat copy of a child set's ``range`` list over a value only the child type's ``get_queryset``
annotates (``parentTwiceSpan``) keeps the rule: its cleaner, built from that queryset
(``filters/sets.py::FilterSet._install_source_comparison``), refuses one or three bounds too.

The class ``FilterSet.filter_for_lookup`` routes an integer ``range`` to (``IntegerRangeFilter``),
declared in these rows, applies its two bounds as ``gte`` and ``lte``, so its set asks the field
those two lookups when it publishes: over a test-local field answering both without ``range``
it publishes and answers as Django, on the column and through a transform, and over one missing
either it is refused, naming the missing lookup (``filters/base.py::refuse_unresolvable_lookup``).
The package's ``RangeFilter`` and django-filter's are asked every lookup they read: those their
``filter`` applies and their declared one (the package's walk reads it on every request,
django-filter's input publishes it as the key). A field missing only ``range`` under the
package's integer pair publishes and answers every bound shape, one missing a lookup the filter
reads is refused naming it, never Django's raw ``FieldError``, and a relation is asked its
compared key column's, except a relation alias only a ``filter_queryset`` override adds and a
relation compared on several columns, both compared as the relation itself.
"""

import datetime
import uuid
from decimal import Decimal
from typing import NamedTuple, TypeVar

import pytest
import strawberry
from apps.library import models as library
from apps.scalars import models as scalars
from asgiref.sync import sync_to_async
from django.core.exceptions import FieldError
from django.db import connection, models
from django.db.models import F, FilteredRelation, Model, Q, QuerySet, Transform
from django.db.models.expressions import Combinable
from django.db.models.lookups import IntegerFieldExact, IsNull, Lookup
from django.forms.utils import ErrorDict
from django.http import QueryDict
from django.test.utils import CaptureQueriesContext, isolate_apps, register_lookup
from django_filters import Filter
from django_filters import RangeFilter as DjangoRangeFilter
from graphql_client import (
    JSONObject,
    SchemaMount,
    graphql_payload,
    json_list,
    json_object,
    json_str,
    response_json,
    saved_pk,
    statement_table,
    table_reads,
)
from strawberry import relay
from strawberry.scalars import JSON
from strawberry.types import Info
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.filters import (
    FilterInput,
    FilterSet,
    ListFilter,
    RangeFilter,
    RelatedFilter,
)
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.utils._narrowing import (
    is_concrete_field,
    require,
    require_instance,
)
from tests._cleaned_filter_sets import instance_lookup

pytestmark = pytest.mark.usefixtures("private_registry")
_MOUNT = SchemaMount(
    __name__,
    "graphql-list-range-bounds/",
    async_route="graphql-list-range-bounds-async/",
)
urlpatterns = _MOUNT.urlpatterns

#: Five rows, ``a`` .. ``e``, each column ordered as the labels are; two bounds keep ``b`` .. ``d``.
_LABELS = [
    "a",
    "b",
    "c",
    "d",
    "e",
]
_BETWEEN = ["b", "c", "d"]
_OUTSIDE = ["a", "e"]
#: django-filter's ``BaseRangeField`` refusal of a count other than two.
_TWO_VALUES = [{"message": "Range query expects two values.", "code": "invalid_values"}]


class _Column(NamedTuple):
    """One column the ``range`` list compares, its two bounds and a third, sent and raw."""

    field_name: str
    bounds: tuple[object, object, object]
    raw: tuple[str, str, str]


_COLUMNS: dict[str, _Column] = {
    "integer": _Column("signed_big", (20, 40, 50), ("20", "40", "50")),
    "date": _Column(
        "occurred_on",
        ("2022-01-02", "2024-01-04", "2025-01-05"),
        ("2022-01-02", "2024-01-04", "2025-01-05"),
    ),
    "text": _Column("label", ("b", "d", "e"), ("b", "d", "e")),
}


def _seed_specimens() -> None:
    """Row ``i`` holds ``10 * i`` and day ``i`` of year ``2020 + i``, labelled ``a`` .. ``e``."""
    for i, label in enumerate(_LABELS, start=1):
        scalars.ScalarSpecimen.objects.create(
            label=label,
            price=Decimal(i),
            signed_big=10 * i,
            occurred_on=datetime.date(2020 + i, 1, i),
            occurred_at=datetime.datetime(2020 + i, 1, i, 9, 30, tzinfo=datetime.timezone.utc),
            occurred_time=datetime.time(9, 30),
            external_id=uuid.uuid4(),
        )


_M = TypeVar("_M", bound=Model)


class _MembershipListFilter(ListFilter):
    """Consumer code receives its list regardless of the declared lookup's spelling."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        return qs.filter(**{f"{self.field_name}__in": value})


def _schema(column: _Column, *, consumer: bool = False) -> DjangoSchema:
    meta = type("Meta", (), {"model": scalars.ScalarSpecimen, "fields": ()})
    filter_class = _MembershipListFilter if consumer else ListFilter
    span = filter_class(field_name=column.field_name, lookup_expr="range")
    served = type("SpanFilter", (FilterSet,), {"span": span, "Meta": meta})

    class SpecimenNode(DjangoType):
        class Meta:
            model = scalars.ScalarSpecimen
            fields = ("id", "label")
            interfaces = (relay.Node,)
            filterset_class = served

    @strawberry.type
    class Query:
        rows: DjangoConnection[SpecimenNode] = DjangoConnectionField(SpecimenNode)

        def _raw_rows(self, query: str) -> dict[str, object]:
            """The set's raw form data over every specimen: its rows, else its form errors."""
            del self
            filterset = served(
                data=QueryDict(query),
                queryset=scalars.ScalarSpecimen.objects.all(),
            )
            if not filterset.is_valid():
                return {"errors": require_instance(filterset.errors, ErrorDict).get_json_data()}
            rows = scalars.ScalarSpecimen.objects.filter(pk__in=filterset.qs.values("pk"))
            return {"rows": sorted(row.label for row in rows)}

        raw_rows: dict[str, object] = strawberry.field(resolver=_raw_rows, graphql_type=JSON)

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


_ROWS = "query($where: SpanFilterInputType) { rows(filter: $where) { edges { node { label } } } }"


def _post_sql(
    schema: DjangoSchema,
    query: str,
    variables: JSONObject,
) -> tuple[JSONObject, list[str]]:
    with _MOUNT.serving(schema), CaptureQueriesContext(connection) as sql:
        payload = graphql_payload(query, variables=variables, url="/graphql-list-range-bounds/")
    return payload, [entry["sql"] for entry in sql.captured_queries]


#: The one table every row here reads: the specimens, and the comparison rows over them.
_SPECIMEN_TABLE = "scalars_scalarspecimen"


def _post(schema: DjangoSchema, query: str, variables: JSONObject) -> tuple[JSONObject, int]:
    """Post ``query``; return the payload and its statements on the specimen table.

    Every statement the request ran is checked to read that table at its top level, so the
    count is the request's whole cost, table by table.
    """
    payload, statements = _post_sql(schema, query, variables)
    tables = [statement_table(sql) for sql in statements]
    assert tables == [_SPECIMEN_TABLE] * len(tables), statements
    return payload, table_reads(statements, _SPECIMEN_TABLE)[_SPECIMEN_TABLE]


def _labels(payload: JSONObject) -> list[str]:
    edges = json_list(payload, "data", "rows", "edges")
    return sorted(json_str(edge, "node", "label") for edge in edges)


def _refused(payload: JSONObject) -> None:
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": "Invalid filter input",
                "locations": [{"line": 1, "column": 38}],
                "path": ["rows"],
                "extensions": {"code": "FILTER_INVALID", "errors": {"span": _TWO_VALUES}},
            },
        ],
    }, payload


@pytest.mark.django_db
@pytest.mark.parametrize("column", sorted(_COLUMNS))
@pytest.mark.parametrize(
    ("negated", "labels"),
    [(False, _BETWEEN), (True, _OUTSIDE)],
    ids=["flat", "not"],
)
def test_two_bounds_answer_the_rows_between_them(
    column: str,
    labels: list[str],
    *,
    negated: bool,
) -> None:
    """Two bounds keep ``b`` .. ``d`` in one statement; ``not`` keeps the rest."""
    _seed_specimens()
    low, high, _third = _COLUMNS[column].bounds
    span: JSONObject = {"span": {"range": [low, high]}}

    payload, specimen_reads = _post(
        _schema(_COLUMNS[column]),
        _ROWS,
        {"where": {"not": span} if negated else span},
    )

    assert "errors" not in payload, payload
    assert _labels(payload) == labels
    assert specimen_reads == 1


@pytest.mark.django_db
@pytest.mark.parametrize("column", sorted(_COLUMNS))
@pytest.mark.parametrize(
    ("count", "labels"),
    [(1, ["b"]), (3, ["b", "d", "e"])],
    ids=["one-member", "three-members"],
)
def test_a_consumer_filter_receives_its_list_regardless_of_the_range_label(
    column: str,
    count: int,
    labels: list[str],
) -> None:
    """A class override applies membership to one or three values despite ``lookup_expr``."""
    _seed_specimens()
    values = list(_COLUMNS[column].bounds[:count])

    payload, specimen_reads = _post(
        _schema(_COLUMNS[column], consumer=True),
        _ROWS,
        {"where": {"span": {"range": values}}},
    )

    assert "errors" not in payload, payload
    assert _labels(payload) == labels
    assert specimen_reads == 1


@pytest.mark.django_db
@pytest.mark.parametrize("column", sorted(_COLUMNS))
@pytest.mark.parametrize("count", [1, 3], ids=["one-bound", "three-bounds"])
def test_a_count_other_than_two_is_refused_before_any_query(column: str, count: int) -> None:
    """One or three bounds are ``FILTER_INVALID`` with ``invalid_values``; no statement runs."""
    _seed_specimens()
    values = list(_COLUMNS[column].bounds[:count])

    payload, specimen_reads = _post(
        _schema(_COLUMNS[column]),
        _ROWS,
        {"where": {"span": {"range": values}}},
    )

    _refused(payload)
    assert specimen_reads == 0


@pytest.mark.django_db
@pytest.mark.parametrize("column", sorted(_COLUMNS))
@pytest.mark.parametrize(
    ("negated", "expected", "reads"),
    [(False, [], 0), (True, _LABELS, 1)],
    ids=["flat", "not"],
)
def test_an_empty_list_matches_no_row(
    column: str,
    expected: list[str],
    reads: int,
    *,
    negated: bool,
) -> None:
    """``[]`` keeps the filter's empty-list meaning: no row, every row under ``not``."""
    _seed_specimens()
    span: JSONObject = {"span": {"range": []}}

    payload, specimen_reads = _post(
        _schema(_COLUMNS[column]),
        _ROWS,
        {"where": {"not": span} if negated else span},
    )

    assert "errors" not in payload, payload
    assert _labels(payload) == expected
    assert specimen_reads == reads


async def _async_range_payload(column: str, count: int) -> JSONObject:
    """Post ``column``'s first ``count`` bounds as ``span.range`` through the async view."""
    await sync_to_async(_seed_specimens)()
    schema = _schema(_COLUMNS[column])
    values = list(_COLUMNS[column].bounds[:count])
    with _MOUNT.serving(schema):
        result = await AsyncTestClient().query(
            _ROWS,
            variables={"where": {"span": {"range": values}}},
            assert_no_errors=False,
            url="/graphql-list-range-bounds-async/",
        )
    return response_json(result.response)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("column", sorted(_COLUMNS))
async def test_the_async_view_answers_two_bounds_with_the_rows_between_them(column: str) -> None:
    """Under the async view (``apply_async``) two bounds answer ``b`` .. ``d``.

    Every other count is ``test_the_async_view_refuses_a_count_other_than_two``.
    """
    payload = await _async_range_payload(column, 2)
    assert _labels(payload) == _BETWEEN, payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("column", sorted(_COLUMNS))
@pytest.mark.parametrize("count", [1, 3], ids=["one-bound", "three-bounds"])
async def test_the_async_view_refuses_a_count_other_than_two(column: str, count: int) -> None:
    """Under the async view one or three bounds are refused as the sync view refuses them."""
    _refused(await _async_range_payload(column, count))


def _raw(schema: DjangoSchema, query: str) -> tuple[JSONObject, int]:
    """Post ``query`` as the raw form's data; return the payload and the specimen reads."""
    return _post(schema, "query($query: String!) { rawRows(query: $query) }", {"query": query})


@pytest.mark.django_db
@pytest.mark.parametrize("column", sorted(_COLUMNS))
@pytest.mark.parametrize(
    ("count", "expected", "specimen_reads"),
    [
        pytest.param(0, {"rows": _LABELS}, 1, id="empty-no-constraint"),
        pytest.param(1, {"errors": {"span": _TWO_VALUES}}, 0, id="one-bound"),
        pytest.param(2, {"rows": _BETWEEN}, 1, id="two-bounds"),
        pytest.param(3, {"errors": {"span": _TWO_VALUES}}, 0, id="three-bounds"),
    ],
)
def test_raw_form_data_reads_comma_separated_bounds(
    column: str,
    count: int,
    expected: JSONObject,
    specimen_reads: int,
) -> None:
    """``?span=low,high`` answers the rows between; one or three bounds are the form's error."""
    _seed_specimens()
    query = f"span={','.join(_COLUMNS[column].raw[:count])}"

    payload, reads = _raw(_schema(_COLUMNS[column]), query)

    assert payload == {"data": {"rawRows": expected}}, payload
    assert reads == specimen_reads


def _seed_parented() -> None:
    """Parents ``p-a`` .. ``p-e`` holding ``10 * i``, each with the child labelled ``a`` .. ``e``."""
    for i, label in enumerate(_LABELS, start=1):
        parent = scalars.ScalarSpecimen.objects.create(
            label=f"p-{label}",
            signed_big=10 * i,
            occurred_on=datetime.date(2021, 1, 1),
            occurred_at=datetime.datetime(2021, 1, 1, tzinfo=datetime.timezone.utc),
            occurred_time=datetime.time(9, 30),
            external_id=uuid.uuid4(),
        )
        scalars.ScalarSpecimen.objects.create(
            label=label,
            parent=parent,
            occurred_on=datetime.date(2021, 1, 1),
            occurred_at=datetime.datetime(2021, 1, 1, tzinfo=datetime.timezone.utc),
            occurred_time=datetime.time(9, 30),
            external_id=uuid.uuid4(),
        )


def _annotated_child_schema() -> DjangoSchema:
    """A root set reaching a child set whose ``range`` list compares an annotation only.

    ``twice`` exists only on the rows the child type's ``get_queryset`` hands over, so the
    flat copy ``parentTwiceSpan`` reads its comparison from that queryset.
    """
    child_meta = type("Meta", (), {"model": scalars.ScalarSpecimen, "fields": ()})
    child = type(
        "TwiceSpanFilter",
        (FilterSet,),
        {"twice_span": ListFilter(field_name="twice", lookup_expr="range"), "Meta": child_meta},
    )
    root_meta = type("Meta", (), {"model": scalars.ScalarSpecimen, "fields": ()})
    root = type(
        "ParentSpanFilter",
        (FilterSet,),
        {"parent": RelatedFilter(child, field_name="parent"), "Meta": root_meta},
    )

    class TwiceNode(DjangoType):
        class Meta:
            model = scalars.ScalarSpecimen
            fields = ("id", "label")
            interfaces = (relay.Node,)
            filterset_class = child
            primary = True

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[scalars.ScalarSpecimen],
            info: object,
            **kwargs: object,
        ) -> QuerySet[scalars.ScalarSpecimen]:
            del info, kwargs
            return queryset.annotate(twice=F("signed_big") * 2)

    class RootNode(DjangoType):
        class Meta:
            model = scalars.ScalarSpecimen
            fields = ("id", "label", "parent")
            interfaces = (relay.Node,)
            filterset_class = root
            name = "SpanRootNode"

    @strawberry.type
    class Query:
        rows: DjangoConnection[RootNode] = DjangoConnectionField(RootNode)
        children: DjangoConnection[TwiceNode] = DjangoConnectionField(TwiceNode)

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


_FLAT_ROWS = (
    "query($where: ParentSpanFilterInputType) "
    "{ rows(filter: $where) { edges { node { label } } } }"
)


@pytest.mark.django_db
def test_a_flat_copy_over_a_child_annotation_answers_two_bounds() -> None:
    """The flat copy of a child's ``range`` list over its type's annotation takes two bounds.

    Two bounds answer the children whose parent's ``twice`` lies between them, in one
    specimen statement.
    """
    _seed_parented()

    payload, specimen_reads = _post(
        _annotated_child_schema(),
        _FLAT_ROWS,
        {"where": {"parentTwiceSpan": {"range": ["40", "80"]}}},
    )

    assert "errors" not in payload, payload
    assert _labels(payload) == _BETWEEN
    assert specimen_reads == 1


@pytest.mark.django_db
@pytest.mark.parametrize("count", [1, 3], ids=["one-bound", "three-bounds"])
def test_a_flat_copy_over_a_child_annotation_refuses_any_other_count(count: int) -> None:
    """One or three bounds on the flat copy are ``FILTER_INVALID`` before any query."""
    _seed_parented()
    values = ["40", "80", "100"][:count]

    payload, specimen_reads = _post(
        _annotated_child_schema(),
        _FLAT_ROWS,
        {"where": {"parentTwiceSpan": {"range": values}}},
    )

    assert payload == {
        "data": None,
        "errors": [
            {
                "message": "Invalid filter input",
                "locations": [{"line": 1, "column": 44}],
                "path": ["rows"],
                "extensions": {
                    "code": "FILTER_INVALID",
                    "errors": {"parent__twice_span": _TWO_VALUES},
                },
            },
        ],
    }, payload
    assert specimen_reads == 0


def _comparison_model(refused: frozenset[str], *, transformed: bool) -> type[models.Model]:
    """Return a model over the specimen table whose integer field refuses ``refused``.

    ``transformed`` keeps ``value`` a plain ``BigIntegerField`` carrying a ``magnitude``
    transform whose output is the refusing field; otherwise ``value`` is that field.
    """

    class ComparisonField(models.BigIntegerField[float | int | str | Combinable, int]):
        @override
        def get_lookup(self, lookup_name: str) -> type[Lookup] | None:
            return None if lookup_name in refused else super().get_lookup(lookup_name)

    class Magnitude(Transform):
        lookup_name = "magnitude"
        function = "ABS"

        def __init__(self, expression: object) -> None:
            super().__init__(expression, output_field=ComparisonField())

    column = (
        models.BigIntegerField[float | int | str | Combinable, int](db_column="signed_big")
        if transformed
        else ComparisonField(db_column="signed_big")
    )
    if transformed:
        column.register_lookup(Magnitude)

    class ComparisonRow(models.Model):
        label: models.TextField[str | Combinable, str] = models.TextField()
        value: models.BigIntegerField[float | int | str | Combinable, int] = column

        class Meta:
            app_label = "scalars"
            db_table = scalars.ScalarSpecimen._meta.db_table
            managed = False

        @override
        def __str__(self) -> str:
            return self.label

    return ComparisonRow


def _comparison_range(
    source: type[models.Model],
    field_name: str,
    lookup_expr: str,
    *,
    excluded: bool = False,
    distinct: bool = False,
) -> Filter:
    """Return the shipped class ``FilterSet.filter_for_lookup`` routes ``range`` to."""
    filter_class, options = FilterSet.filter_for_lookup(source._meta.get_field("value"), "range")
    assert filter_class is not None
    assert options == {}
    return filter_class(
        field_name=field_name,
        lookup_expr=lookup_expr,
        exclude=excluded,
        distinct=distinct,
    )


def _comparison_set(source: type[models.Model], leaf: Filter) -> type[FilterSet]:
    """Return a set over ``source`` declaring ``leaf`` as ``span``."""

    class ComparisonFilter(FilterSet):
        span = leaf

        class Meta:
            model = source
            fields = ()

    return ComparisonFilter


def _comparison_schema(selected: type[FilterSet]) -> DjangoSchema:
    """Return a schema serving ``selected`` on a connection of its model."""
    source = selected._meta.model
    assert source is not None

    class ComparisonNode(DjangoType):
        class Meta:
            model = source
            fields = ("id", "label")
            interfaces = (relay.Node,)
            filterset_class = selected

    @strawberry.type
    class Query:
        rows: DjangoConnection[ComparisonNode] = DjangoConnectionField(ComparisonNode)

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


def _comparison_unserved_schema(selected: type[FilterSet]) -> DjangoSchema:
    """Return a schema applying ``selected`` in a resolver that lists the labels it keeps."""
    source = selected._meta.model
    assert source is not None

    class ComparisonOutput(DjangoType):
        class Meta:
            model = source
            fields = ("id", "label")
            filterset_class = selected

    _ = ComparisonOutput

    def resolve_rows(info: Info[object, object], where: object) -> list[str]:
        return _comparison_labels(
            selected.apply_sync(where, source._default_manager.all(), info),
        )

    resolve_rows.__annotations__["where"] = FilterInput[selected]

    @strawberry.type
    class Query:
        rows: list[str] = strawberry.field(resolver=resolve_rows)

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


def _comparison_path(location: str, final: str) -> tuple[str, str, str]:
    """Return the ``field_name``, ``lookup_expr`` and wire key spelling ``final`` at ``location``."""
    if location == "field-transform":
        return "value__magnitude", final, final
    if location == "lookup-transform":
        return "value", "magnitude__" + final, "magnitude" + final.title()
    return "value", final, final


# The field class a refusal names for each location: the ``value`` column itself, or the
# ``BigIntegerField`` its ``magnitude`` transform outputs.
_COMPARED_FIELD_CLASS = {
    "column": "ComparisonField",
    "field-transform": "BigIntegerField",
    "lookup-transform": "BigIntegerField",
}


def _comparison_labels(queryset: QuerySet[models.Model]) -> list[str]:
    """Return the labels ``queryset`` keeps, in label order."""
    return [str(row) for row in queryset.order_by("label")]


@pytest.mark.django_db
@pytest.mark.parametrize("location", ["column", "field-transform", "lookup-transform"])
@pytest.mark.parametrize("final", ["range", "exact"])
@pytest.mark.parametrize(
    ("excluded", "expected"),
    [(False, _BETWEEN), (True, _OUTSIDE)],
    ids=["included", "excluded"],
)
@isolate_apps("apps.scalars")
def test_integer_range_publishes_its_actual_pair_without_a_range_lookup(
    location: str,
    final: str,
    expected: list[str],
    *,
    excluded: bool,
) -> None:
    """A field answering ``gte`` and ``lte`` without ``range`` publishes and answers as Django.

    ``IntegerRangeFilter.filter`` applies the pair, never the declared final lookup, so the
    set publishes and two bounds keep ``b`` .. ``d`` (the rest under ``exclude``) in one
    statement, on the column, a ``field_name`` transform and a ``lookup_expr`` transform.
    """
    _seed_specimens()
    source = _comparison_model(frozenset({"range"}), transformed=location != "column")
    field_name, lookup_expr, wire_lookup = _comparison_path(location, final)
    compared = "value__magnitude" if location != "column" else "value"
    native = source._default_manager.filter(
        **{compared + "__gte": 20, compared + "__lte": 40},
    )
    assert _comparison_labels(native) == _BETWEEN
    selected = _comparison_set(
        source,
        _comparison_range(
            source,
            field_name,
            lookup_expr,
            excluded=excluded,
            distinct=True,
        ),
    )
    transformed = location != "column"
    payload, specimen_reads = _post(
        _comparison_unserved_schema(selected) if transformed else _comparison_schema(selected),
        "query($where: ComparisonFilterInputType!) { rows(where: $where) }"
        if transformed
        else (
            "query($where: ComparisonFilterInputType) { rows(filter: $where) "
            "{ edges { node { label } } } }"
        ),
        {"where": {"span": {wire_lookup: [20, 40]}}},
    )
    assert "errors" not in payload, payload
    labels = json_list(payload, "data", "rows") if transformed else _labels(payload)
    assert labels == expected
    assert specimen_reads == 1


@pytest.mark.django_db
@pytest.mark.parametrize("location", ["column", "field-transform", "lookup-transform"])
@pytest.mark.parametrize("missing", ["gte", "lte"])
@isolate_apps("apps.scalars")
def test_integer_range_refuses_either_missing_actual_bound_at_first_construction(
    location: str,
    missing: str,
) -> None:
    """A field answering ``range`` but not ``gte`` (or ``lte``) is refused when its set publishes.

    The filter would apply the missing lookup on every request; the refusal names it at an
    unserved set's first construction, in the request building the set, before any
    specimen statement.
    """
    _seed_specimens()
    source = _comparison_model(frozenset({missing}), transformed=location != "column")
    field_name, lookup_expr, _wire_lookup = _comparison_path(location, "range")
    compared = "value__magnitude" if location != "column" else "value"
    assert (
        _comparison_labels(
            source._default_manager.filter(**{compared + "__range": [20, 40]}),
        )
        == _BETWEEN
    )
    with pytest.raises(FieldError, match=missing):
        source._default_manager.filter(**{compared + "__gte": 20, compared + "__lte": 40})
    selected = _comparison_set(
        source,
        _comparison_range(source, field_name, lookup_expr),
    )

    @strawberry.type
    class Query:
        @strawberry.field
        def publication(self) -> str:
            del self
            try:
                selected(data={"span": "20,40"}, queryset=source._default_manager.all())
            except ConfigurationError as error:
                return str(error)
            return "published"

    finalize_django_types()
    payload, specimen_reads = _post(
        DjangoSchema(query=Query, config=strawberry_config()),
        "{ publication }",
        {},
    )
    assert "errors" not in payload, payload
    message = json_str(payload, "data", "publication")
    assert specimen_reads == 0
    column = _COMPARED_FIELD_CLASS[location]
    assert message == (
        "FilterSet _comparison_set.<locals>.ComparisonFilter: IntegerRangeFilter 'span' has "
        f"field_name {field_name!r} and lookup_expr {lookup_expr!r}, but Django resolves no "
        f"transform or lookup {missing!r} on ComparisonRow.value ({column}), so every request "
        "naming the filter would be refused. Spell the transforms and lookup the field "
        "registers (a column's lookups belong in lookup_expr, not field_name), register a "
        "project lookup at startup (Field.register_lookup in AppConfig.ready), or read the "
        "value in `method=`."
    )


#: A range's bounds and the labels each shape keeps: two bounds, a start alone, an end alone.
_RANGE_SHAPES: dict[str, tuple[JSONObject, dict[str, str], list[str]]] = {
    "two-bounds": ({"start": 20, "end": 40}, {"0": "20", "1": "40"}, _BETWEEN),
    "start": (
        {"start": 20},
        {"0": "20"},
        [
            "b",
            "c",
            "d",
            "e",
        ],
    ),
    "end": (
        {"end": 40},
        {"1": "40"},
        [
            "a",
            "b",
            "c",
            "d",
        ],
    ),
}


def _declared_range(kind: str, field_name: str, lookup_expr: str) -> Filter:
    """Return the package's ``RangeFilter`` or django-filter's, as declared."""
    filter_class = RangeFilter if kind == "package" else DjangoRangeFilter
    return filter_class(field_name=field_name, lookup_expr=lookup_expr)


def _raw_keys(kind: str, bounds: dict[str, str]) -> dict[str, str]:
    """Return ``span``'s raw form keys: ``span_0`` / ``span_1``, django-filter's ``_min`` / ``_max``."""
    suffixes = {"0": "0", "1": "1"} if kind == "package" else {"0": "min", "1": "max"}
    return {f"span_{suffixes[index]}": bound for index, bound in bounds.items()}


def _unserved_answer(selected: type[FilterSet], data: dict[str, str]) -> JSONObject:
    """Construct ``selected`` (no type serves it) on ``data`` over HTTP: its labels or refusal."""
    source = selected._meta.model
    assert source is not None

    def _answer(self: object) -> JSONObject:
        del self
        try:
            filterset = selected(data=data, queryset=source._default_manager.all())
        except ConfigurationError as error:
            return {"refused": str(error)}
        return {"rows": _comparison_labels(filterset.qs)}

    @strawberry.type
    class Query:
        answer: JSONObject = strawberry.field(resolver=_answer, graphql_type=JSON)

    finalize_django_types()
    payload, _specimen_reads = _post(
        DjangoSchema(query=Query, config=strawberry_config()),
        "{ answer }",
        {},
    )
    assert "errors" not in payload, payload
    return json_object(payload, "data", "answer")


@pytest.mark.django_db
@pytest.mark.parametrize("shape", sorted(_RANGE_SHAPES))
@isolate_apps("apps.scalars")
def test_range_filter_over_an_integer_column_publishes_without_a_range_lookup(shape: str) -> None:
    """The package's ``RangeFilter`` over an integer column is never asked ``range``.

    Its ``filter`` applies two bounds as ``gte`` + ``lte`` and a lone one as ``gte`` /
    ``lte`` there, so over a field answering both without ``range`` its served set publishes
    and every bound shape answers as Django, in one specimen statement.
    """
    _seed_specimens()
    source = _comparison_model(frozenset({"range"}), transformed=False)
    bounds, _raw, expected = _RANGE_SHAPES[shape]
    selected = _comparison_set(source, _declared_range("package", "value", "exact"))
    payload, specimen_reads = _post(
        _comparison_schema(selected),
        "query($where: ComparisonFilterInputType) { rows(filter: $where) "
        "{ edges { node { label } } } }",
        {"where": {"span": {"exact": bounds}}},
    )
    assert "errors" not in payload, payload
    assert _labels(payload) == expected
    assert specimen_reads == 1


@pytest.mark.django_db
@pytest.mark.parametrize("shape", sorted(_RANGE_SHAPES))
@isolate_apps("apps.scalars")
def test_an_unserved_range_filter_over_an_integer_column_answers_without_a_range_lookup(
    shape: str,
) -> None:
    """An unserved set holding that ``RangeFilter`` publishes at its first construction.

    Constructed on raw form bounds (``span_0`` / ``span_1``) under a consumer's call, the
    set no type serves answers every bound shape as Django.
    """
    _seed_specimens()
    source = _comparison_model(frozenset({"range"}), transformed=False)
    _bounds, raw, expected = _RANGE_SHAPES[shape]
    selected = _comparison_set(source, _declared_range("package", "value", "exact"))
    assert _unserved_answer(selected, _raw_keys("package", raw)) == {"rows": expected}


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "kind",
        "refused",
        "location",
        "final",
    ),
    [
        pytest.param("package", "gte", "column", "exact", id="package-without-gte"),
        pytest.param("package", "lte", "column", "range", id="package-without-lte"),
        pytest.param(
            "package",
            "range",
            "lookup-transform",
            "exact",
            id="package-transform-output-without-range",
        ),
        pytest.param("package", "range", "column", "range", id="package-without-declared-range"),
        pytest.param("package", "exact", "column", "exact", id="package-without-declared-exact"),
        pytest.param(
            "django-filter",
            "range",
            "column",
            "exact",
            id="django-filter-without-range",
        ),
        pytest.param(
            "django-filter",
            "exact",
            "column",
            "exact",
            id="django-filter-without-declared-exact",
        ),
        pytest.param(
            "django-filter",
            "range",
            "lookup-transform",
            "range",
            id="django-filter-transform-output-without-declared-range",
        ),
    ],
)
@isolate_apps("apps.scalars")
def test_range_filter_missing_a_lookup_it_reads_is_refused_at_first_construction(
    kind: str,
    refused: str,
    location: str,
    final: str,
) -> None:
    """A range filter over a field missing a lookup it reads is refused when its set publishes.

    The refusal names the lookup, never Django's raw ``FieldError``, at an unserved set's
    first construction, in the request building the set. A lookup it reads is one its
    ``filter`` applies (``gte``, ``lte``, and ``range`` where two bounds compare as a range,
    a transform's output included) or its declared one: the package's ``RangeFilter`` walks
    it on every request to keep the transforms ahead of it, and django-filter's publishes it
    as the input key and types the bounds through it.
    """
    _seed_specimens()
    transformed = location != "column"
    source = _comparison_model(frozenset({refused}), transformed=transformed)
    field_name, lookup_expr, _wire_lookup = _comparison_path(location, final)
    compared = "value__magnitude" if transformed else "value"
    with pytest.raises(FieldError, match=refused):
        _ = list(source._default_manager.filter(**{f"{compared}__{refused}": [20, 40]}))
    selected = _comparison_set(source, _declared_range(kind, field_name, lookup_expr))
    message = json_str(_unserved_answer(selected, {}), "refused")
    column = _COMPARED_FIELD_CLASS[location]
    assert message == (
        "FilterSet _comparison_set.<locals>.ComparisonFilter: RangeFilter 'span' has "
        f"field_name {field_name!r} and lookup_expr {lookup_expr!r}, but Django resolves no "
        f"transform or lookup {refused!r} on ComparisonRow.value ({column}), so every request "
        "naming the filter would be refused. Spell the transforms and lookup the field "
        "registers (a column's lookups belong in lookup_expr, not field_name), register a "
        "project lookup at startup (Field.register_lookup in AppConfig.ready), or read the "
        "value in `method=`."
    )


@pytest.mark.django_db
def test_a_django_filter_range_declaring_a_misspelled_lookup_is_refused_at_first_construction() -> (
    None
):
    """django-filter's ``RangeFilter`` declaring a lookup no field registers is refused naming it.

    Its input publishes the declared ``lookup_expr`` as the key and types the bounds through
    it, so ``excat`` past ``occurred_on__year`` is refused at an unserved set's first
    construction, in the request building the set.
    """
    _seed_specimens()
    meta = type("Meta", (), {"model": scalars.ScalarSpecimen, "fields": ()})
    span = DjangoRangeFilter(field_name="occurred_on__year", lookup_expr="excat")
    selected = type("ComparisonFilter", (FilterSet,), {"span": span, "Meta": meta})
    message = json_str(_unserved_answer(selected, {}), "refused")
    assert message == (
        "FilterSet ComparisonFilter: RangeFilter 'span' has field_name 'occurred_on__year' and "
        "lookup_expr 'excat', but Django resolves no transform or lookup 'excat' on "
        "ScalarSpecimen.occurred_on (DateField), so every request naming the filter would be refused. "
        "Spell the transforms and lookup the "
        "field registers (a column's lookups belong in lookup_expr, not field_name), register a "
        "project lookup at startup (Field.register_lookup in AppConfig.ready), or read the value "
        "in `method=`."
    )


@pytest.mark.django_db
@pytest.mark.parametrize("shape", sorted(_RANGE_SHAPES))
def test_range_filter_over_a_relation_compares_its_key_column(shape: str) -> None:
    """The package's ``RangeFilter`` over a relation is asked its key column's lookups.

    Its ``filter`` compares the column the relation's values are compared on (the target's
    primary key), so the set publishes and raw form bounds answer the children whose
    parent's key lies between them, as ``parent__pk`` does. GraphQL types no range over a
    relation, so only an unserved set holds one.
    """
    _seed_parented()
    keys = [
        saved_pk(row.pk)
        for row in scalars.ScalarSpecimen.objects.filter(parent__isnull=True).order_by("label")
    ]
    _bounds, raw, expected = _RANGE_SHAPES[shape]
    # ``20`` and ``40`` name the second and fourth parent.
    data = {
        key: str(keys[int(bound) // 10 - 1]) for key, bound in _raw_keys("package", raw).items()
    }
    native = {"span_0": "parent__pk__gte", "span_1": "parent__pk__lte"}
    assert (
        _comparison_labels(
            scalars.ScalarSpecimen.objects.filter(
                **{native[key]: int(bound) for key, bound in data.items()},
            ),
        )
        == expected
    )
    meta = type("Meta", (), {"model": scalars.ScalarSpecimen, "fields": ()})
    selected = type(
        "ParentKeyRangeFilter",
        (FilterSet,),
        {"span": RangeFilter(field_name="parent"), "Meta": meta},
    )
    assert _unserved_answer(selected, data) == {"rows": expected}


def _override_aliased_parent_set() -> type[FilterSet]:
    """A set whose ``filter_queryset`` override aliases ``parent`` as ``par`` for its leaves."""
    meta = type("Meta", (), {"model": scalars.ScalarSpecimen, "fields": ()})

    def filter_queryset(
        self: FilterSet,
        queryset: QuerySet[scalars.ScalarSpecimen],
    ) -> QuerySet[scalars.ScalarSpecimen]:
        aliased = queryset.annotate(
            par=FilteredRelation("parent", condition=Q(parent__signed_big__gte=0)),
        )
        return FilterSet.filter_queryset(self, aliased)

    return type(
        "OverrideAliasRangeFilter",
        (FilterSet,),
        {"span": RangeFilter(field_name="par"), "Meta": meta, "filter_queryset": filter_queryset},
    )


def _override_aliased_range(shape: str) -> FilterSet:
    """Bind ``shape``'s raw bounds, as parent keys, to the override-aliased ``par`` range set."""
    _seed_parented()
    keys = [
        saved_pk(row.pk)
        for row in scalars.ScalarSpecimen.objects.filter(parent__isnull=True).order_by("label")
    ]
    _bounds, raw, _expected = _RANGE_SHAPES[shape]
    data = {
        key: str(keys[int(bound) // 10 - 1]) for key, bound in _raw_keys("package", raw).items()
    }
    return _override_aliased_parent_set()(
        data=data,
        queryset=scalars.ScalarSpecimen.objects.all(),
    )


@pytest.mark.django_db
@pytest.mark.parametrize("shape", ["end", "start"])
def test_range_filter_over_an_override_aliased_relation_compares_the_relation(shape: str) -> None:
    """A relation alias only a ``filter_queryset`` override adds is compared as the relation.

    The package's ``RangeFilter`` reads no such alias when deciding whether a relation's key
    column is compared (``filters/base.py::_compared_value_column``): a lone bound compares
    the relation itself. Two bounds are
    ``test_range_filter_over_an_override_aliased_relation_refuses_two_bounds_as_a_relation_range``.
    """
    filterset = _override_aliased_range(shape)
    assert _comparison_labels(filterset.qs) == _RANGE_SHAPES[shape][2]


@pytest.mark.django_db
def test_range_filter_over_an_override_aliased_relation_refuses_two_bounds_as_a_relation_range() -> (
    None
):
    """Two bounds ask the aliased relation itself for ``range``, which Django registers on none.

    This is the documented limit of a path only that override holds.
    """
    filterset = _override_aliased_range("two-bounds")
    with pytest.raises(FieldError, match="Unsupported lookup 'range'"):
        _ = list(filterset.qs)


@pytest.mark.django_db
def test_range_filter_over_a_multi_column_relation_is_refused_at_publication() -> None:
    """A relation compared on more than one column has no one column a bound compares.

    The package's ``RangeFilter`` over ``ShelfLabel.shelf`` (a ``ForeignObject`` over a
    branch and a code) applies ``range`` to the relation itself, which Django registers on no
    relation, so the set is refused at its first construction, naming ``range``.
    """
    meta = type("Meta", (), {"model": library.ShelfLabel, "fields": ()})
    selected = type(
        "ShelfLabelRangeFilter",
        (FilterSet,),
        {"span": RangeFilter(field_name="shelf"), "Meta": meta},
    )
    assert json_str(_unserved_answer(selected, {}), "refused") == (
        "FilterSet ShelfLabelRangeFilter: RangeFilter 'span' has field_name 'shelf' and "
        "lookup_expr 'exact', but Django resolves no transform or lookup 'range' on "
        "ShelfLabel.shelf (ForeignObject), so every request naming the filter would be refused. "
        "Spell the transforms and lookup the "
        "field registers (a column's lookups belong in lookup_expr, not field_name), register a "
        "project lookup at startup (Field.register_lookup in AppConfig.ready), or read the value "
        "in `method=`."
    )


@pytest.mark.django_db
@pytest.mark.parametrize("on_instance", [False, True], ids=["class", "instance"])
def test_a_later_served_set_uses_the_replacement_lookup_over_http(
    *,
    on_instance: bool,
) -> None:
    """Replacing a null test with an exact lookup must publish an integer for the next set."""
    _seed_specimens()
    field = require(scalars.ScalarSpecimen._meta.get_field("signed_big"), is_concrete_field)
    registration = (
        instance_lookup(field, IsNull, "restorable")
        if on_instance
        else register_lookup(models.BigIntegerField, IsNull, lookup_name="restorable")
    )
    with registration:

        class FirstRegistrationFilter(FilterSet):
            class Meta:
                model = scalars.ScalarSpecimen
                fields = {"signed_big": ["restorable"]}

        bound = FirstRegistrationFilter(
            data={"signed_big__restorable": "true"},
            queryset=scalars.ScalarSpecimen.objects.all(),
        )
        assert bound.is_valid(), bound.errors
        assert not bound.qs.exists()
        if on_instance:
            _ = field.register_instance_lookup(IntegerFieldExact, "restorable")
        else:
            _ = models.BigIntegerField.register_lookup(IntegerFieldExact, "restorable")
        native = scalars.ScalarSpecimen.objects.filter(
            signed_big__restorable=30,
        ).query.where.children[0]
        assert type(native) is IntegerFieldExact

        class LaterRegistrationFilter(FirstRegistrationFilter):
            pass

        class RegistrationNode(DjangoType):
            class Meta:
                model = scalars.ScalarSpecimen
                fields = ("id", "label")
                interfaces = (relay.Node,)
                filterset_class = LaterRegistrationFilter

        @strawberry.type
        class Query:
            rows: DjangoConnection[RegistrationNode] = DjangoConnectionField(RegistrationNode)

        finalize_django_types()
        schema = DjangoSchema(query=Query, config=strawberry_config())
        payload, statements = _post_sql(
            schema,
            "query($where: LaterRegistrationFilterInputType) { "
            "rows(filter: $where) { edges { node { label } } } }",
            {"where": {"signedBig": {"restorable": 30}}},
        )
        assert "errors" not in payload, payload
        assert _labels(payload) == ["c"]
        specimen_reads = [sql for sql in statements if f'FROM "{_SPECIMEN_TABLE}"' in sql]
        assert len(specimen_reads) == 1, statements
