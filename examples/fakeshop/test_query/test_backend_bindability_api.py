"""Real-backend numeric format and timezone-setting filter boundaries over HTTP.

Fifteen numeric cases use shipped ScalarSpecimen filters. Two need a legitimate
consumer annotation with an unbounded Decimal output field, so a native holder
publishes its NumberFilter. Decimal strings preserve exponents and written
fractional zeros through the actual scalar/form pipeline. Accepted comparisons
ask the executing backend through Django's ORM; notably SQLite and PostgreSQL
do not give the same equality answer for a tiny but valid PostgreSQL numeric.
Generated DateTime inputs receive timestamp values through their published scalar.
The accepted comparisons use the database connection handling the actual request.
"""

import datetime
import uuid
from collections.abc import Sequence
from decimal import Decimal
from importlib import import_module
from typing import Annotated, NamedTuple

import pytest
import strawberry
from apps.scalars import models
from django.db import connection
from django.db import models as django_models
from django.test import override_settings
from django.utils import timezone
from django_filters import NumberFilter
from graphql import GraphQLInputObjectType, get_named_type
from graphql_client import (
    JSONObject,
    RecordCompiledSql,
    SchemaMount,
    graphql_payload,
    json_object,
)

from django_strawberry_framework import (
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.filters import FilterInput, FilterSet
from django_strawberry_framework.utils._narrowing import read_attr, require_instance
from django_strawberry_framework.utils.typing import (
    graphql_fields,
    graphql_type_of,
)
from tests._idioms import published_where, saved_pk

_UNBINDABLE = [{"message": "Enter a value the database can represent.", "code": "invalid"}]


_MOUNT = SchemaMount(__name__, "graphql-bindability/")
urlpatterns = _MOUNT.urlpatterns


def _shipped_schema() -> DjangoSchema:
    return require_instance(read_attr(import_module("config.schema"), "schema"), DjangoSchema)


def _input(schema: DjangoSchema, root: str) -> GraphQLInputObjectType:
    query = schema._schema.query_type
    assert query is not None
    named = get_named_type(graphql_type_of(graphql_fields(query)[root].args["filter"]))
    assert isinstance(named, GraphQLInputObjectType)
    return named


def _where(
    schema: DjangoSchema,
    root: str,
    python_path: Sequence[str],
    value: object,
) -> JSONObject:
    """Read the input's definitions and NameConverter, including actual range-bound names."""
    return published_where(schema, python_path, value, input_type=_input(schema, root))


def _document(schema: DjangoSchema, root: str) -> str:
    return (
        f"query($where: {_input(schema, root).name}!) {{ {root}(filter: $where) {{ id label }} }}"
    )


def _post(schema: DjangoSchema, root: str, where: JSONObject) -> JSONObject:
    document = _document(schema, root)
    if root == "allScalarSpecimens":
        with override_settings(ROOT_URLCONF="config.urls"):
            return graphql_payload(document, variables={"where": where})
    with _MOUNT.serving(schema):
        return graphql_payload(
            document,
            variables={"where": where},
            url="/graphql-bindability/",
        )


def _expected(root: str, rows: Sequence[models.ScalarSpecimen]) -> JSONObject:
    return {"data": {root: [{"id": saved_pk(row), "label": row.label} for row in rows]}}


def _assert_unbindable(
    payload: JSONObject,
    schema: DjangoSchema,
    root: str,
    form_key: str,
) -> None:
    """Assert ``payload`` is the one unbindable ``FILTER_INVALID`` error ``_post`` answers."""
    column = _document(schema, root).index(f" {root}(") + 2
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": "Invalid filter input",
                "locations": [{"line": 1, "column": column}],
                "path": [root],
                "extensions": {"code": "FILTER_INVALID", "errors": {form_key: _UNBINDABLE}},
            },
        ],
    }, payload


def _specimen(
    label: str,
    *,
    price: str = "1",
    stamp: datetime.datetime | None = None,
) -> models.ScalarSpecimen:
    if stamp is None:
        stamp = datetime.datetime(2021, 6, 15, 9, 30, tzinfo=datetime.timezone.utc)
    return models.ScalarSpecimen.objects.create(
        label=label,
        price=Decimal(price),
        occurred_on=datetime.date(2021, 6, 15),
        occurred_at=stamp,
        occurred_time=datetime.time(9, 30),
        external_id=uuid.UUID(int=1),
    )


def _prices() -> list[models.ScalarSpecimen]:
    return [_specimen("zero", price="0"), _specimen("one", price="1"), _specimen("two", price="2")]


class _NumericCase(NamedTuple):
    """One representable Decimal input, its independent Django predicate and exact refusal key."""

    path: tuple[str, str]
    values: tuple[str, ...]
    mode: str
    orm_lookup: str
    form_key: str
    refused_on_pg: bool


_NEGATIVE_HUGE = "-1e1000000"
_TINY = "1e-1000000"
_PAST_FRACTION = "1e-16384"
_EDGE_FRACTION = "1e-16383"
_NUMERIC_CASES = {
    "exact-negative-huge": _NumericCase(
        ("price", "exact"),
        (_NEGATIVE_HUGE,),
        "scalar",
        "price",
        "price",
        refused_on_pg=True,
    ),
    "exact-tiny": _NumericCase(
        ("price", "exact"),
        (_TINY,),
        "scalar",
        "price",
        "price",
        refused_on_pg=True,
    ),
    "exact-16384-fraction-digits": _NumericCase(
        ("price", "exact"),
        (_PAST_FRACTION,),
        "scalar",
        "price",
        "price",
        refused_on_pg=True,
    ),
    "exact-16384-trailing-zeros": _NumericCase(
        ("price", "exact"),
        ("1." + "0" * 16384,),
        "scalar",
        "price",
        "price",
        refused_on_pg=True,
    ),
    "gt-tiny": _NumericCase(
        ("price", "gt"),
        (_TINY,),
        "scalar",
        "price__gt",
        "price__gt",
        refused_on_pg=True,
    ),
    "lt-negative-huge": _NumericCase(
        ("price", "lt"),
        (_NEGATIVE_HUGE,),
        "scalar",
        "price__lt",
        "price__lt",
        refused_on_pg=True,
    ),
    "in-member": _NumericCase(
        ("price", "in_"),
        ("1", _PAST_FRACTION),
        "list",
        "price__in",
        "price__in",
        refused_on_pg=True,
    ),
    "range-start": _NumericCase(
        ("price", "range"),
        (_NEGATIVE_HUGE, "1"),
        "list",
        "price__range",
        "price__range",
        refused_on_pg=True,
    ),
    "declared-list": _NumericCase(
        ("price_among", "in_"),
        ("1", _TINY),
        "list",
        "price__in",
        "price_among",
        refused_on_pg=True,
    ),
    "declared-range-bound": _NumericCase(
        ("price_span", "range"),
        ("1", _PAST_FRACTION),
        "span",
        "price__range",
        "price_span",
        refused_on_pg=True,
    ),
    "unbounded-column": _NumericCase(
        ("loose_price", "exact"),
        (_PAST_FRACTION,),
        "scalar",
        "loose_price",
        "loose_price",
        refused_on_pg=True,
    ),
    "exact-16383-fraction-digits": _NumericCase(
        ("price", "exact"),
        (_EDGE_FRACTION,),
        "scalar",
        "price",
        "price",
        refused_on_pg=False,
    ),
    "in-edge": _NumericCase(
        ("price", "in_"),
        ("1", "-" + _EDGE_FRACTION),
        "list",
        "price__in",
        "price__in",
        refused_on_pg=False,
    ),
    "declared-range-edges": _NumericCase(
        ("price_span", "range"),
        ("-" + _EDGE_FRACTION, "1e50"),
        "span",
        "price__range",
        "price_span",
        refused_on_pg=False,
    ),
    "unbounded-edge": _NumericCase(
        ("loose_price", "exact"),
        (_EDGE_FRACTION,),
        "scalar",
        "loose_price",
        "loose_price",
        refused_on_pg=False,
    ),
    "exact-zero-huge-exponent": _NumericCase(
        ("price", "exact"),
        ("0e1000000",),
        "scalar",
        "price",
        "price",
        refused_on_pg=False,
    ),
    "in-zero-past-fraction": _NumericCase(
        ("price", "in_"),
        ("1", "0e-16384"),
        "list",
        "price__in",
        "price__in",
        refused_on_pg=True,
    ),
}
_SHIPPED_NUMERIC = [name for name, case in _NUMERIC_CASES.items() if case.path[0] != "loose_price"]
_ANNOTATED_NUMERIC = ["unbounded-column", "unbounded-edge"]


def _numeric_where(schema: DjangoSchema, root: str, case: _NumericCase) -> JSONObject:
    if case.mode == "span":
        result = _where(schema, root, (*case.path, "start"), case.values[0])
        # Both bounds inhabit the same published range object.
        end = _where(schema, root, (*case.path, "end"), case.values[1])
        first = next(iter(result))
        inner = json_object(result, first)
        other = json_object(end, first)
        range_name = next(iter(inner))
        json_object(inner, range_name).update(json_object(other, range_name))
        return result
    value: object = list(case.values) if case.mode == "list" else case.values[0]
    return _where(schema, root, case.path, value)


def _raw_numeric_answer(
    queryset: django_models.QuerySet[models.ScalarSpecimen],
    case: _NumericCase,
) -> list[models.ScalarSpecimen]:
    """Ask Django and this real backend for the accepted comparison, without a package FilterSet."""
    values = tuple(Decimal(value) for value in case.values)
    operand: object = values[0] if case.mode == "scalar" else values
    return list(queryset.filter(**{case.orm_lookup: operand}).order_by("pk"))


def _assert_no_specimen_sql(sqls: Sequence[str]) -> None:
    assert not [sql for sql in sqls if '"scalars_scalarspecimen"' in sql], sqls


def _numeric_control(schema: DjangoSchema, root: str) -> None:
    """Seed the three prices and check the in-range control selects the ``1`` row."""
    _zero, one, _two = _prices()
    control_path = ("loose_price", "exact") if root == "rows" else ("price", "exact")
    assert _post(schema, root, _where(schema, root, control_path, "1")) == _expected(root, [one])


def _assert_numeric_accepted(
    schema: DjangoSchema,
    root: str,
    case: _NumericCase,
    queryset: django_models.QuerySet[models.ScalarSpecimen],
) -> None:
    """The backend binds ``case``: its rows are the ones Django's own queryset answers."""
    _numeric_control(schema, root)
    expected = _raw_numeric_answer(queryset, case)
    assert _post(schema, root, _numeric_where(schema, root, case)) == _expected(root, expected)


def _assert_numeric_refused(
    schema: DjangoSchema,
    root: str,
    case: _NumericCase,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The backend cannot bind ``case``: refused under its form key before any specimen SQL."""
    _numeric_control(schema, root)
    sqls = record_compiled_sql()
    payload = _post(schema, root, _numeric_where(schema, root, case))
    _assert_unbindable(payload, schema, root, case.form_key)
    _assert_no_specimen_sql(sqls)


_ON_POSTGRESQL = pytest.mark.skipif(
    connection.vendor != "postgresql",
    reason="the verdict PostgreSQL's numeric format gives",
)
_OFF_POSTGRESQL = pytest.mark.skipif(
    connection.vendor == "postgresql",
    reason="the verdict a backend without PostgreSQL's numeric format gives",
)


def _accepted_numeric(names: list[str]) -> list[object]:
    """``names`` as parameters, each refused on PostgreSQL run only off it."""
    return [
        pytest.param(name, marks=[_OFF_POSTGRESQL] if _NUMERIC_CASES[name].refused_on_pg else [])
        for name in names
    ]


@pytest.mark.django_db
@pytest.mark.parametrize("case", _accepted_numeric(_SHIPPED_NUMERIC))
def test_shipped_decimal_filter_families_use_the_executing_backends_numeric_format(
    case: str,
) -> None:
    """Published scalar/list/range inputs preserve numeric spellings until real backend preparation.

    A value the backend binds answers the rows Django's own queryset does; PostgreSQL's
    refusals are ``test_shipped_decimal_filter_families_refuse_what_postgresql_cannot_format``.
    """
    _assert_numeric_accepted(
        _shipped_schema(),
        "allScalarSpecimens",
        _NUMERIC_CASES[case],
        models.ScalarSpecimen.objects.all(),
    )


@pytest.mark.django_db
@_ON_POSTGRESQL
@pytest.mark.parametrize(
    "case",
    [name for name in _SHIPPED_NUMERIC if _NUMERIC_CASES[name].refused_on_pg],
)
def test_shipped_decimal_filter_families_refuse_what_postgresql_cannot_format(
    case: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A value past PostgreSQL's numeric format is refused under its form key before SQL."""
    _assert_numeric_refused(
        _shipped_schema(),
        "allScalarSpecimens",
        _NUMERIC_CASES[case],
        record_compiled_sql,
    )


def _priced() -> django_models.QuerySet[models.ScalarSpecimen]:
    """Specimens with ``loose_price``, an unbounded ``Decimal`` annotation of ``price``."""
    return models.ScalarSpecimen.objects.annotate(
        loose_price=django_models.ExpressionWrapper(
            django_models.F("price"),
            output_field=django_models.DecimalField(max_digits=None, decimal_places=None),
        ),
    ).order_by("pk")


def _annotated_price_schema() -> DjangoSchema:
    """A consumer ``rows`` field filtering ``_priced()`` by its ``loose_price`` annotation."""

    class AnnotatedPriceFilter(FilterSet):
        loose_price = NumberFilter(field_name="loose_price")

        class Meta:
            model = models.ScalarSpecimen
            fields = []

    class AnnotatedPriceSpecimen(DjangoType):
        class Meta:
            model = models.ScalarSpecimen
            fields = ("id", "label")
            filterset_class = AnnotatedPriceFilter

    @strawberry.type
    class Query:
        def _rows(
            self,
            info: strawberry.Info[object, object],
            where: Annotated[
                FilterInput[AnnotatedPriceFilter] | None,
                strawberry.argument(name="filter"),
            ] = None,
        ) -> django_models.QuerySet[models.ScalarSpecimen]:
            queryset = _priced()
            return (
                queryset
                if where is None
                else AnnotatedPriceFilter.apply_sync(where, queryset, info)
            )

        rows: django_models.QuerySet[models.ScalarSpecimen] = strawberry.field(
            resolver=_rows,
            graphql_type=list[AnnotatedPriceSpecimen],
        )

    finalize_django_types()
    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize("case", _accepted_numeric(_ANNOTATED_NUMERIC))
def test_unbounded_decimal_annotation_has_the_same_backend_format_guard(case: str) -> None:
    """A real annotation keeps its unbounded Decimal output while the filter checks the bound value.

    A value the backend binds answers Django's own rows; PostgreSQL's refusal is
    ``test_unbounded_decimal_annotation_refuses_what_postgresql_cannot_format``.
    """
    _assert_numeric_accepted(_annotated_price_schema(), "rows", _NUMERIC_CASES[case], _priced())


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
@_ON_POSTGRESQL
@pytest.mark.parametrize(
    "case",
    [name for name in _ANNOTATED_NUMERIC if _NUMERIC_CASES[name].refused_on_pg],
)
def test_unbounded_decimal_annotation_refuses_what_postgresql_cannot_format(
    case: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The annotation's filter refuses a value past PostgreSQL's numeric format before SQL."""
    _assert_numeric_refused(
        _annotated_price_schema(),
        "rows",
        _NUMERIC_CASES[case],
        record_compiled_sql,
    )


class _ZoneCase(NamedTuple):
    """One time-zone setting, its stored stamps, a matching control and the value it sends."""

    zone: str
    use_tz: bool
    stamp: str
    other_stamp: str
    control: str
    value: str
    #: The rows (``one``, ``other``) PostgreSQL answers ``value`` with.
    postgresql_labels: tuple[str, ...]


_ZONE_CASES = {
    "tokyo-naive-year-one": _ZoneCase(
        zone="Asia/Tokyo",
        use_tz=True,
        stamp="2021-06-15T09:30:00+00:00",
        other_stamp="2021-06-16T09:30:00+00:00",
        control="2021-06-15T18:30:00",
        value="0001-01-01T00:00:00",
        postgresql_labels=(),
    ),
    "aware-without-tz": _ZoneCase(
        zone="UTC",
        use_tz=False,
        stamp="2021-06-15T09:30:00",
        other_stamp="2021-06-16T09:30:00",
        control="2021-06-15T09:30:00",
        value="2021-06-15T09:30:00+00:00",
        postgresql_labels=("one",),
    ),
}


def _zone_payload(
    case: _ZoneCase,
    record_compiled_sql: RecordCompiledSql,
) -> tuple[JSONObject, list[str], DjangoSchema, dict[str, models.ScalarSpecimen]]:
    """Seed two stamps under ``case``'s settings, check its control, post its value."""
    schema = _shipped_schema()
    root = "allScalarSpecimens"
    with override_settings(TIME_ZONE=case.zone, USE_TZ=case.use_tz), timezone.override(case.zone):
        one = _specimen("one", stamp=datetime.datetime.fromisoformat(case.stamp))
        other = _specimen("other", stamp=datetime.datetime.fromisoformat(case.other_stamp))
        assert _post(
            schema,
            root,
            _where(schema, root, ("occurred_at", "exact"), case.control),
        ) == _expected(root, [one])
        sqls = record_compiled_sql()
        payload = _post(schema, root, _where(schema, root, ("occurred_at", "exact"), case.value))
    return payload, sqls, schema, {"one": one, "other": other}


@pytest.mark.django_db
@_OFF_POSTGRESQL
@pytest.mark.parametrize("case", _ZONE_CASES)
def test_shipped_datetime_bindability_reads_the_actual_timezone_settings(
    case: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The same real occurredAt input honors Tokyo's naive projection and USE_TZ=False aware refusal.

    SQLite refuses each value before specimen SQL; PostgreSQL's answers are
    ``test_shipped_datetime_values_bind_on_postgresql_under_the_same_settings``.
    """
    payload, sqls, schema, _rows = _zone_payload(_ZONE_CASES[case], record_compiled_sql)
    _assert_unbindable(payload, schema, "allScalarSpecimens", "occurred_at")
    _assert_no_specimen_sql(sqls)


@pytest.mark.django_db
@_ON_POSTGRESQL
@pytest.mark.parametrize("case", _ZONE_CASES)
def test_shipped_datetime_values_bind_on_postgresql_under_the_same_settings(
    case: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """PostgreSQL binds both values: year one in Tokyo matches no row, the aware stamp its row."""
    selected = _ZONE_CASES[case]
    payload, _sqls, _schema, rows = _zone_payload(selected, record_compiled_sql)
    kept = [rows[label] for label in selected.postgresql_labels]
    assert payload == _expected("allScalarSpecimens", kept), payload
