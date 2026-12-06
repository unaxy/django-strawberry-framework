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
"""

import datetime
import uuid
from decimal import Decimal
from typing import NamedTuple, TypeVar

import pytest
import strawberry
from apps.scalars import models as scalars
from asgiref.sync import sync_to_async
from django.core.exceptions import FieldError
from django.db import connection, models
from django.db.models import F, Model, QuerySet, Transform
from django.db.models.expressions import Combinable
from django.db.models.lookups import Lookup
from django.forms.utils import ErrorDict
from django.http import QueryDict
from django.test.utils import CaptureQueriesContext, isolate_apps
from django_filters import Filter
from graphql_client import (
    JSONObject,
    SchemaMount,
    graphql_payload,
    json_list,
    json_str,
    response_json,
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
from django_strawberry_framework.filters import FilterInput, FilterSet, ListFilter, RelatedFilter
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.utils._narrowing import require_instance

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


def _post(schema: DjangoSchema, query: str, variables: JSONObject) -> tuple[JSONObject, int]:
    with _MOUNT.serving(schema), CaptureQueriesContext(connection) as sql:
        payload = graphql_payload(query, variables=variables, url="/graphql-list-range-bounds/")
    return payload, len(sql)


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
@pytest.mark.parametrize("negated", [False, True], ids=["flat", "not"])
def test_two_bounds_answer_the_rows_between_them(column: str, *, negated: bool) -> None:
    """Two bounds keep ``b`` .. ``d`` in one statement; ``not`` keeps the rest."""
    _seed_specimens()
    low, high, _third = _COLUMNS[column].bounds
    span: JSONObject = {"span": {"range": [low, high]}}

    payload, statements = _post(
        _schema(_COLUMNS[column]),
        _ROWS,
        {"where": {"not": span} if negated else span},
    )

    assert "errors" not in payload, payload
    assert _labels(payload) == (_OUTSIDE if negated else _BETWEEN)
    assert statements == 1


@pytest.mark.django_db
@pytest.mark.parametrize("column", sorted(_COLUMNS))
@pytest.mark.parametrize("count", [1, 3], ids=["one-member", "three-members"])
def test_a_consumer_filter_receives_its_list_regardless_of_the_range_label(
    column: str,
    count: int,
) -> None:
    """A class override applies membership to one or three values despite ``lookup_expr``."""
    _seed_specimens()
    values = list(_COLUMNS[column].bounds[:count])

    payload, statements = _post(
        _schema(_COLUMNS[column], consumer=True),
        _ROWS,
        {"where": {"span": {"range": values}}},
    )

    assert "errors" not in payload, payload
    assert _labels(payload) == (["b"] if count == 1 else ["b", "d", "e"])
    assert statements == 1


@pytest.mark.django_db
@pytest.mark.parametrize("column", sorted(_COLUMNS))
@pytest.mark.parametrize("count", [1, 3], ids=["one-bound", "three-bounds"])
def test_a_count_other_than_two_is_refused_before_any_query(column: str, count: int) -> None:
    """One or three bounds are ``FILTER_INVALID`` with ``invalid_values``; no statement runs."""
    _seed_specimens()
    values = list(_COLUMNS[column].bounds[:count])

    payload, statements = _post(
        _schema(_COLUMNS[column]),
        _ROWS,
        {"where": {"span": {"range": values}}},
    )

    _refused(payload)
    assert statements == 0


@pytest.mark.django_db
@pytest.mark.parametrize("column", sorted(_COLUMNS))
@pytest.mark.parametrize(
    ("negated", "expected"),
    [(False, []), (True, _LABELS)],
    ids=["flat", "not"],
)
def test_an_empty_list_matches_no_row(column: str, *, negated: bool, expected: list[str]) -> None:
    """``[]`` keeps the filter's empty-list meaning: no row, every row under ``not``."""
    _seed_specimens()
    span: JSONObject = {"span": {"range": []}}

    payload, statements = _post(
        _schema(_COLUMNS[column]),
        _ROWS,
        {"where": {"not": span} if negated else span},
    )

    assert "errors" not in payload, payload
    assert _labels(payload) == expected
    assert statements == (1 if negated else 0)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("column", sorted(_COLUMNS))
@pytest.mark.parametrize("count", [1, 2, 3])
async def test_the_async_view_answers_two_bounds_and_refuses_any_other_count(
    column: str,
    count: int,
) -> None:
    """Under the async view (``apply_async``) the same two bounds answer and other counts refuse."""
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
    payload = response_json(result.response)

    if count == 2:
        assert _labels(payload) == _BETWEEN, payload
    else:
        _refused(payload)


def _raw(schema: DjangoSchema, query: str) -> tuple[JSONObject, int]:
    return _post(schema, "query($query: String!) { rawRows(query: $query) }", {"query": query})


@pytest.mark.django_db
@pytest.mark.parametrize("column", sorted(_COLUMNS))
@pytest.mark.parametrize(
    ("count", "expected", "statements"),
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
    statements: int,
) -> None:
    """``?span=low,high`` answers the rows between; one or three bounds are the form's error."""
    _seed_specimens()
    query = f"span={','.join(_COLUMNS[column].raw[:count])}"

    payload, ran = _raw(_schema(_COLUMNS[column]), query)

    assert payload == {"data": {"rawRows": expected}}, payload
    assert ran == statements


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
@pytest.mark.parametrize("count", [1, 2, 3])
def test_a_flat_copy_over_a_child_annotation_takes_exactly_two_bounds(count: int) -> None:
    """The flat copy of a child's ``range`` list over its type's annotation keeps the rule.

    Two bounds answer the children whose parent's ``twice`` lies between them; one or three
    are ``FILTER_INVALID`` with ``invalid_values`` before any query.
    """
    _seed_parented()
    values = ["40", "80", "100"][:count]

    payload, statements = _post(
        _annotated_child_schema(),
        _FLAT_ROWS,
        {"where": {"parentTwiceSpan": {"range": values}}},
    )

    if count == 2:
        assert "errors" not in payload, payload
        assert _labels(payload) == _BETWEEN
        assert statements == 1
    else:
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
        assert statements == 0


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


def _comparison_labels(queryset: QuerySet[models.Model]) -> list[str]:
    """Return the labels ``queryset`` keeps, in label order."""
    return [str(row) for row in queryset.order_by("label")]


@pytest.mark.django_db
@pytest.mark.parametrize("location", ["column", "field-transform", "lookup-transform"])
@pytest.mark.parametrize("final", ["range", "exact"])
@pytest.mark.parametrize("excluded", [False, True], ids=["included", "excluded"])
@isolate_apps("apps.scalars")
def test_integer_range_publishes_its_actual_pair_without_a_range_lookup(
    location: str,
    final: str,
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
    payload, statements = _post(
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
    assert labels == (_OUTSIDE if excluded else _BETWEEN)
    assert statements == 1


@pytest.mark.django_db
@pytest.mark.parametrize("location", ["column", "field-transform", "lookup-transform"])
@pytest.mark.parametrize("missing", ["gte", "lte"])
@pytest.mark.parametrize("served", [False, True], ids=["unserved", "served"])
@isolate_apps("apps.scalars")
def test_integer_range_refuses_either_missing_actual_bound_at_publication(
    location: str,
    missing: str,
    *,
    served: bool,
) -> None:
    """A field answering ``range`` but not ``gte`` (or ``lte``) is refused when its set publishes.

    The filter would apply the missing lookup on every request; the refusal names it, when
    the schema serving the set builds and at an unserved set's first construction.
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
    if served:
        # A refused schema cannot serve a request: this is its startup boundary.
        with pytest.raises(ConfigurationError) as error:
            _comparison_schema(selected)
        message = str(error.value)
    else:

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
        payload, statements = _post(
            DjangoSchema(query=Query, config=strawberry_config()),
            "{ publication }",
            {},
        )
        assert "errors" not in payload, payload
        message = json_str(payload, "data", "publication")
        assert statements == 0
    column = "BigIntegerField" if location != "column" else "ComparisonField"
    assert message == (
        "FilterSet _comparison_set.<locals>.ComparisonFilter: IntegerRangeFilter 'span' has "
        f"field_name {field_name!r} and lookup_expr {lookup_expr!r}, but Django resolves no "
        f"transform or lookup {missing!r} on ComparisonRow.value ({column}), so every request "
        "naming the filter would be refused. Spell the transforms and lookup the field "
        "registers (a column's lookups belong in lookup_expr, not field_name), register a "
        "project lookup at startup (Field.register_lookup in AppConfig.ready), or read the "
        "value in `method=`."
    )
