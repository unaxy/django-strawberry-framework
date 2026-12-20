"""Real PostgreSQL array filter inputs are refused or applied through native HTTP consumers.

The shipped scalar model has scalar columns; array element preparation, subscripts and
list-valued driver parameters require real PostgreSQL ArrayField columns. A function-local
consumer model and table retain those declarations without installing a PostgreSQL-only
model in the backend-neutral example app. Ordinary JSON arguments carry raw numeric search
values; Time and DateTime list arguments retain their scalar's real aware Python values.
A nested array's members are cleaned as its innermost column, an ``in`` member held to
the column's depth. A ``Meta.filter_overrides`` route listing the four whole-array lookups
is served through the output type's ``filterset_class`` and answers each lookup over the
real columns.
"""

import datetime
import decimal
from collections.abc import Iterator, Sequence
from typing import TYPE_CHECKING, Annotated, NamedTuple

import django_filters
import pytest
import strawberry
from django import forms
from django.db import connection, models
from django.db.models import F, QuerySet
from django.http import QueryDict
from django.test.utils import isolate_apps
from django_filters import DateTimeFilter, NumberFilter, TimeFilter
from django_filters.filterset import BaseFilterSet
from graphql_client import (
    JSONObject,
    RecordCompiledSql,
    SchemaMount,
    graphql_payload,
    json_object,
)
from strawberry.scalars import JSON
from strawberry.types import Info
from typing_extensions import override

from django_strawberry_framework import (
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.filters import ArrayFilter, FilterInput, FilterSet, ListFilter
from django_strawberry_framework.utils._narrowing import read_attr

if TYPE_CHECKING:
    from django.db.models.expressions import Combinable

pytestmark = [pytest.mark.pg, pytest.mark.usefixtures("private_registry")]
_UNBINDABLE = [{"message": "Enter a value the database can represent.", "code": "invalid"}]
#: Django's own error for an ``in`` member over an array column that is no list.
_INVALID_LIST = {
    "message": str(forms.MultipleChoiceField.default_error_messages["invalid_list"]),
    "code": "invalid_list",
}
#: The integer leaf's own error for a value that is no number.
_NOT_A_NUMBER = {"message": "Enter a number.", "code": "invalid"}


_MOUNT = SchemaMount(__name__, "graphql-array-search/")
urlpatterns = _MOUNT.urlpatterns


class _ArrayConsumer(NamedTuple):
    schema: DjangoSchema
    table: str


@pytest.fixture
def array_consumer() -> Iterator[_ArrayConsumer]:
    # PostgreSQL-only fixture: the module's pg mark skips before importing this optional driver.
    from django.contrib.postgres.fields import ArrayField  # noqa: PLC0415 - PostgreSQL-only optional driver

    with isolate_apps():

        class ArraySpecimen(models.Model):
            label: "models.CharField[str | int | Combinable, str]" = models.CharField(
                max_length=40,
            )
            counts: ArrayField[list[int], list[int]] = ArrayField(models.IntegerField())
            small: ArrayField[list[int], list[int]] = ArrayField(models.SmallIntegerField())
            tags: ArrayField[list[str], list[str]] = ArrayField(models.TextField())
            stamps: ArrayField[list[datetime.datetime], list[datetime.datetime]] = ArrayField(
                models.DateTimeField(),
            )
            clocks: ArrayField[list[datetime.time], list[datetime.time]] = ArrayField(
                models.TimeField(),
            )

            prices: ArrayField[list[decimal.Decimal], list[decimal.Decimal]] = ArrayField(
                models.DecimalField(max_digits=20, decimal_places=4),
            )
            grid: ArrayField[list[list[datetime.datetime]], list[list[datetime.datetime]]] = (
                ArrayField(
                    ArrayField(models.DateTimeField()),
                )
            )
            matrix: ArrayField[list[list[int]], list[list[int]]] = ArrayField(
                ArrayField(models.IntegerField()),
            )

            class Meta:
                app_label = "filter_array_http"

            @override
            def __str__(self) -> str:
                return self.label

        class ArraySearch(FilterSet):
            counts_contain = ArrayFilter(field_name="counts", lookup_expr="contains")
            counts_are = ArrayFilter(field_name="counts", lookup_expr="exact")
            counts_overlap = ArrayFilter(field_name="counts", lookup_expr="overlap")
            first_count_among = ListFilter(field_name="counts__0", lookup_expr="in")
            first_two_counts = ArrayFilter(field_name="counts__0_2", lookup_expr="exact")
            counts_after = ArrayFilter(field_name="counts", lookup_expr="gt")
            small_contain = ArrayFilter(field_name="small", lookup_expr="contains")
            small_after = ArrayFilter(field_name="small", lookup_expr="gt")
            small_count = NumberFilter(field_name="small", lookup_expr="len")
            small_count_named = NumberFilter(field_name="small__len")
            small_count_over = NumberFilter(field_name="small", lookup_expr="len__gt")
            small_wide_slice = ArrayFilter(field_name="small__0_40000", lookup_expr="exact")
            joined_contain = ArrayFilter(field_name="joined", lookup_expr="contains")
            prices_after = ArrayFilter(field_name="prices", lookup_expr="gt")
            grid_contain = ArrayFilter(field_name="grid", lookup_expr="contains")
            grid_among = ListFilter(field_name="grid", lookup_expr="in")
            matrix_contain = ArrayFilter(field_name="matrix", lookup_expr="contains")
            matrix_are = ArrayFilter(field_name="matrix", lookup_expr="exact")
            matrix_among = ListFilter(field_name="matrix", lookup_expr="in")
            counts_among = ListFilter(field_name="counts", lookup_expr="in")
            stamps_contain = ArrayFilter(field_name="stamps", lookup_expr="contains")
            stamps_are = ArrayFilter(field_name="stamps", lookup_expr="exact")
            first_stamp = DateTimeFilter(field_name="stamps__0")
            first_two_stamps = ArrayFilter(field_name="stamps__0_2", lookup_expr="exact")
            stamps_after = ArrayFilter(field_name="stamps", lookup_expr="gt")
            clocks_contain = ArrayFilter(field_name="clocks", lookup_expr="contains")
            first_clock = TimeFilter(field_name="clocks__0")
            clocks_after = ArrayFilter(field_name="clocks", lookup_expr="gt")

            class Meta:
                model = ArraySpecimen
                fields = {"tags": ["len__in"]}

        class RawArraySearch(FilterSet):
            priced = ArrayFilter(field_name="prices", lookup_expr="contains")
            priced_overlap = ArrayFilter(field_name="prices", lookup_expr="overlap")

            class Meta:
                model = ArraySpecimen
                fields = ("label",)

        class PlainRawArraySearch(django_filters.FilterSet):
            priced = ArrayFilter(field_name="prices", lookup_expr="contains")
            priced_overlap = ArrayFilter(field_name="prices", lookup_expr="overlap")

            class Meta:
                model = ArraySpecimen
                fields = ("label",)

        def raw_search(parent: str) -> type[BaseFilterSet]:
            return {"package": RawArraySearch, "django-filter": PlainRawArraySearch}[parent]

        class ArrayOverrideSearch(FilterSet):
            class Meta:
                model = ArraySpecimen
                fields = {
                    "counts": [
                        "exact",
                        "contains",
                        "contained_by",
                        "overlap",
                    ],
                }
                filter_overrides = {ArrayField: {"filter_class": ArrayFilter}}

        class ArrayOutput(DjangoType):
            class Meta:
                model = ArraySpecimen
                fields = ("label",)
                filterset_class = ArrayOverrideSearch

        joined_type: ArrayField[list[int], list[int]] = ArrayField(models.SmallIntegerField())

        def rows() -> QuerySet[ArraySpecimen]:
            return ArraySpecimen.objects.annotate(
                joined=models.Case(
                    models.When(pk__in=[2**70], then=F("small")),
                    default=F("small"),
                    output_field=joined_type,
                ),
            ).order_by("label")

        @strawberry.type
        class Query:
            def _rows(self, info: Info, where: JSON) -> QuerySet[ArraySpecimen]:
                return ArraySearch.apply_sync(where, rows(), info)

            def _stamp_rows(
                self,
                info: Info,
                leaf: str,
                values: list[datetime.datetime],
            ) -> QuerySet[ArraySpecimen]:
                value = values[0] if leaf == "first_stamp" else values
                return ArraySearch.apply_sync({leaf: value}, rows(), info)

            def _clock_rows(
                self,
                info: Info,
                leaf: str,
                values: list[datetime.time],
            ) -> QuerySet[ArraySpecimen]:
                value = values[0] if leaf == "first_clock" else values
                return ArraySearch.apply_sync({leaf: value}, rows(), info)

            def _raw_array_rows(
                self,
                parent: str,
                query: str,
                where: JSON | None = None,
            ) -> QuerySet[ArraySpecimen]:
                data = QueryDict(query) if where is None else json_object(where)
                return raw_search(parent)(data=data, queryset=rows()).qs

            def _all_rows(self) -> QuerySet[ArraySpecimen]:
                return rows()

            def _typed_rows(
                self,
                info: Info,
                where: Annotated[
                    FilterInput[ArrayOverrideSearch],
                    strawberry.argument(name="filter"),
                ],
            ) -> QuerySet[ArraySpecimen]:
                return ArrayOverrideSearch.apply_sync(where, rows(), info)

            rows: QuerySet[ArraySpecimen] = strawberry.field(
                resolver=_rows,
                graphql_type=list[ArrayOutput],
            )
            stamp_rows: QuerySet[ArraySpecimen] = strawberry.field(
                resolver=_stamp_rows,
                graphql_type=list[ArrayOutput],
            )
            clock_rows: QuerySet[ArraySpecimen] = strawberry.field(
                resolver=_clock_rows,
                graphql_type=list[ArrayOutput],
            )
            raw_array_rows: QuerySet[ArraySpecimen] = strawberry.field(
                resolver=_raw_array_rows,
                graphql_type=list[ArrayOutput],
            )
            all_rows: QuerySet[ArraySpecimen] = strawberry.field(
                resolver=_all_rows,
                graphql_type=list[ArrayOutput],
            )
            typed_rows: QuerySet[ArraySpecimen] = strawberry.field(
                resolver=_typed_rows,
                graphql_type=list[ArrayOutput],
            )

        with connection.schema_editor() as editor:
            editor.create_model(ArraySpecimen)
        try:
            ArraySpecimen.objects.create(
                label="Match",
                counts=[1, 2],
                small=[1],
                tags=["a", "b"],
                stamps=[datetime.datetime(2021, 1, 1, tzinfo=datetime.timezone.utc)],
                clocks=[datetime.time(12)],
                prices=[decimal.Decimal(1)],
                grid=[[datetime.datetime(2021, 1, 1, tzinfo=datetime.timezone.utc)]],
                matrix=[[1, 2]],
            )
            ArraySpecimen.objects.create(
                label="Other",
                counts=[5],
                small=[5],
                tags=["c"],
                stamps=[datetime.datetime(2022, 1, 1, tzinfo=datetime.timezone.utc)],
                clocks=[datetime.time(15)],
                prices=[decimal.Decimal(5)],
                grid=[[datetime.datetime(2022, 1, 1, tzinfo=datetime.timezone.utc)]],
                matrix=[[5]],
            )
            finalize_django_types()
            yield _ArrayConsumer(
                DjangoSchema(query=Query, config=strawberry_config()),
                ArraySpecimen._meta.db_table,
            )
        finally:
            with connection.schema_editor() as editor:
                editor.delete_model(ArraySpecimen)


def _post(consumer: _ArrayConsumer, document: str, variables: JSONObject) -> JSONObject:
    with _MOUNT.serving(consumer.schema):
        return graphql_payload(document, variables=variables, url="/graphql-array-search/")


def _assert_answer(payload: JSONObject, names: list[str]) -> None:
    """Assert ``rows`` answered ``names`` beside the unfiltered ``allRows``."""
    assert payload == {
        "data": {
            "rows": [{"label": name} for name in names],
            "allRows": [{"label": name} for name in ("Match", "Other")],
        },
    }, payload


def _assert_refused(
    payload: JSONObject,
    form_key: str,
    errors: Sequence[object],
    document: str,
) -> None:
    """Assert ``payload`` is the one ``FILTER_INVALID`` error refusing ``form_key``."""
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": "Invalid filter input",
                "locations": [{"line": 1, "column": document.index("rows") + 1}],
                "path": ["rows"],
                "extensions": {"code": "FILTER_INVALID", "errors": {form_key: list(errors)}},
            },
        ],
    }, payload


#: A generated transform chain's form key -> the ``(head, lookup attr)`` its value is sent
#: under: ``tags__len__in`` is the ``len_in`` lookup of the ``tags`` head.
_CHAIN_LOOKUPS = {"tags__len__in": ("tags", "len_in")}


_ROWS_DOCUMENT = "query($where: JSON!) { rows(where: $where) { label } allRows { label } }"
_NOT_A_NUMBER_ERRORS: list[JSONObject] = [{"message": "Enter a number.", "code": "invalid"}]


def _numeric_payload(consumer: _ArrayConsumer, form_key: str, value: object) -> JSONObject:
    """Send ``value`` to ``form_key``, a chained lookup's leaf under its chain's key."""
    chain = _CHAIN_LOOKUPS.get(form_key)
    where = {form_key: value} if chain is None else {chain[0]: {chain[1]: value}}
    return _post(consumer, _ROWS_DOCUMENT, {"where": where})


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("form_key", "value", "names"),
    [
        pytest.param(
            "prices_after",
            ["-1e-16383"],
            ["Match", "Other"],
            id="decimal-list-parameter-format-edge",
        ),
        pytest.param("counts_contain", ["1"], ["Match"], id="contains-member"),
        pytest.param("counts_are", ["1", "2"], ["Match"], id="exact-array"),
        pytest.param("counts_overlap", ["2"], ["Match"], id="overlap-member"),
        pytest.param("first_count_among", ["1"], ["Match"], id="index-member"),
        pytest.param("first_two_counts", ["1", "2"], ["Match"], id="slice-members"),
        pytest.param("counts_after", ["2"], ["Other"], id="list-parameter-order"),
        pytest.param("counts_contain", ["1", str(2**31 - 1)], [], id="contains-max-int32"),
        pytest.param(
            "counts_after",
            [str(-(2**31))],
            ["Match", "Other"],
            id="list-parameter-min-int32",
        ),
        pytest.param("small_contain", [str(2**15 - 1)], [], id="contains-max-int16"),
        pytest.param("small_count", 2**15, [], id="length-not-small-element"),
        pytest.param("small_count_named", 2**15, [], id="named-length-not-small-element"),
        pytest.param("small_count_over", 2**15, [], id="length-comparison-not-small-element"),
        pytest.param("small_wide_slice", ["1"], ["Match"], id="slice-bound-not-small-element"),
        pytest.param(
            "joined_contain",
            ["1"],
            ["Match"],
            id="annotation-constant-not-small-element",
        ),
        pytest.param("tags__len__in", ["2"], ["Match"], id="text-array-length"),
    ],
)
def test_numeric_array_members_check_the_real_binding_type_and_keep_non_element_parameters(
    array_consumer: _ArrayConsumer,
    form_key: str,
    value: object,
    names: list[str],
) -> None:
    """Real array members in the backend's integer range bind; len, slice bounds and annotations keep theirs.

    A member past the range is
    ``test_numeric_array_members_past_the_real_binding_type_are_refused_before_sql``.
    """
    _assert_answer(_numeric_payload(array_consumer, form_key, value), names)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("form_key", "value", "errors"),
    [
        pytest.param(
            "prices_after",
            ["-1e-16384"],
            _UNBINDABLE,
            id="decimal-list-parameter-past-format",
        ),
        pytest.param(
            "prices_after",
            ["NaN"],
            _NOT_A_NUMBER_ERRORS,
            id="decimal-element-form-refusal",
        ),
        pytest.param("counts_contain", ["1", str(2**63)], _UNBINDABLE, id="contains-past-int64"),
        pytest.param("counts_are", ["1", str(2**63)], _UNBINDABLE, id="exact-past-int64"),
        pytest.param(
            "counts_overlap",
            [str(-(2**63) - 1)],
            _UNBINDABLE,
            id="overlap-before-int64",
        ),
        pytest.param("first_count_among", ["1", str(2**63)], _UNBINDABLE, id="index-past-int64"),
        pytest.param("first_two_counts", ["1", str(2**63)], _UNBINDABLE, id="slice-past-int64"),
        pytest.param("counts_after", [str(2**63)], _UNBINDABLE, id="list-parameter-past-int64"),
        pytest.param("counts_contain", ["1", str(2**31)], _UNBINDABLE, id="contains-past-int32"),
        pytest.param(
            "counts_after",
            [str(-(2**31) - 1)],
            _UNBINDABLE,
            id="list-parameter-before-int32",
        ),
        pytest.param("small_contain", ["1", str(2**15)], _UNBINDABLE, id="contains-past-int16"),
        pytest.param(
            "small_after",
            [str(-(2**15) - 1)],
            _UNBINDABLE,
            id="list-parameter-before-int16",
        ),
        pytest.param(
            "tags__len__in",
            [str(2**70)],
            _UNBINDABLE,
            id="text-array-length-past-int64",
        ),
    ],
)
def test_numeric_array_members_past_the_real_binding_type_are_refused_before_sql(
    array_consumer: _ArrayConsumer,
    form_key: str,
    value: object,
    errors: Sequence[object],
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A real array member past the backend's integer range, or the decimal format, is refused.

    A decimal element no number spells is its form field's own error; every refusal is
    keyed to the form field (a chained lookup's full path) before any statement.
    """
    statements = record_compiled_sql(array_consumer.table)
    payload = _numeric_payload(array_consumer, form_key, value)
    _assert_refused(payload, form_key, errors, _ROWS_DOCUMENT)
    assert statements == [], statements


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("form_key", "value", "names"),
    [
        pytest.param("matrix_contain", [[1, 2]], ["Match"], id="nested-members"),
        pytest.param("matrix_contain", [["1"]], ["Match"], id="nested-text-member"),
        pytest.param("matrix_are", [[1, 2]], ["Match"], id="nested-exact"),
        pytest.param("matrix_contain", [1], ["Match"], id="nested-flat-list-of-leaves"),
        pytest.param("matrix_contain", [[[1]]], ["Match"], id="nested-deeper-than-the-column"),
        pytest.param("matrix_among", [[[1, 2]]], ["Match"], id="nested-in"),
        pytest.param("counts_among", [[1, 2]], ["Match"], id="flat-in"),
        pytest.param(
            "grid_among",
            [[["2021-01-01T00:00:00Z"]]],
            ["Match"],
            id="nested-datetime-in-valid-leaf",
        ),
    ],
)
def test_nested_array_members_are_cleaned_as_the_innermost_column(
    array_consumer: _ArrayConsumer,
    form_key: str,
    value: object,
    names: list[str],
) -> None:
    """A nested array's members are cleaned and asked as its innermost column.

    A JSON ``where`` reaches a nested column the GraphQL input refuses at build. A flat
    list of leaves or a deeper nest compares as PostgreSQL's dimension-blind containment
    reads it, and each member of an ``in`` over an array column, flat or nested, is one
    whole array value held to the column's depth. Refusals are
    ``test_nested_array_members_the_innermost_column_cannot_hold_are_refused``.
    """
    _assert_answer(_post(array_consumer, _ROWS_DOCUMENT, {"where": {form_key: value}}), names)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("form_key", "value", "errors"),
    [
        pytest.param("matrix_contain", [["1", str(2**63)]], _UNBINDABLE, id="nested-past-int64"),
        pytest.param("matrix_contain", [["1", str(2**31)]], _UNBINDABLE, id="nested-past-int32"),
        pytest.param(
            "matrix_contain",
            [["abc"]],
            [{"message": "Enter a number.", "code": "invalid"}],
            id="nested-not-a-number",
        ),
        pytest.param("matrix_among", [1], [_INVALID_LIST], id="nested-in-scalar-member"),
        pytest.param("counts_among", [1], [_INVALID_LIST], id="flat-in-scalar-member"),
        pytest.param("matrix_among", [None], [_INVALID_LIST], id="nested-in-none-member"),
        pytest.param("matrix_among", [[[1, [2]]]], [_NOT_A_NUMBER], id="nested-in-ragged-member"),
        pytest.param("matrix_among", [[[[1]]]], [_NOT_A_NUMBER], id="nested-in-member-too-deep"),
        pytest.param(
            "matrix_among",
            [[[1], 2]],
            [_INVALID_LIST],
            id="nested-in-row-beside-a-leaf",
        ),
        pytest.param("matrix_among", [[1]], [_INVALID_LIST], id="nested-in-member-too-shallow"),
        pytest.param("counts_among", [[1], None], [_INVALID_LIST], id="flat-in-none-member"),
        pytest.param(
            "grid_among",
            [[[["2021-01-01T00:00:00Z"]]]],
            [{"message": "Enter a valid date/time.", "code": "invalid"}],
            id="nested-datetime-in-list-leaf",
        ),
        pytest.param(
            "grid_among",
            [[[{"value": "2021-01-01T00:00:00Z"}]]],
            [{"message": "Enter a valid date/time.", "code": "invalid"}],
            id="nested-datetime-in-object-leaf",
        ),
        pytest.param(
            "grid_among",
            [[["2021-01-01T00:00:00Z", ["2022-01-01T00:00:00Z"]]]],
            [{"message": "Enter a valid date/time.", "code": "invalid"}],
            id="nested-datetime-in-ragged-leaf",
        ),
        pytest.param(
            "grid_contain",
            [["nope"]],
            [{"message": "Enter a valid date/time.", "code": "invalid"}],
            id="nested-datetime-not-a-datetime",
        ),
        pytest.param(
            "grid_contain",
            ["2021-01-01T00:00:00+16:00"],
            _UNBINDABLE,
            id="nested-datetime-text-offset",
        ),
    ],
)
def test_nested_array_members_the_innermost_column_cannot_hold_are_refused(
    array_consumer: _ArrayConsumer,
    form_key: str,
    value: object,
    errors: Sequence[object],
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A nested member the innermost column cannot hold is refused before any statement.

    A member the leaf cannot hold is the leaf form field's error and one past an integer
    leaf's range is unbindable. Of an ``in`` member, one that is no list, ``None``
    included, and a leaf beside a row or a member shallower than the column, is
    ``invalid_list``; a ragged member or one deeper than the column is the integer leaf's
    to clean, its ``invalid`` error.
    """
    statements = record_compiled_sql(array_consumer.table)
    payload = _post(array_consumer, _ROWS_DOCUMENT, {"where": {form_key: value}})
    _assert_refused(payload, form_key, errors, _ROWS_DOCUMENT)
    assert statements == [], statements


def _temporal_document(surface: str) -> str:
    """``surface``'s rows by a ``leaf`` and a list of its own scalar, beside ``allRows``."""
    scalar = "Time" if surface == "clockRows" else "DateTime"
    return (
        f"query($leaf: String!, $values: [{scalar}!]!) {{ "
        f"rows: {surface}(leaf: $leaf, values: $values) {{ label }} allRows {{ label }} }}"
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "surface",
        "leaf",
        "values",
        "names",
    ),
    [
        pytest.param(
            "stampRows",
            "grid_contain",
            ["2021-01-01T00:00:00Z"],
            ["Match"],
            id="nested-datetime-contains",
        ),
        pytest.param(
            "clockRows",
            "clocks_after",
            ["12:00:00+00:00", "12:00:00"],
            ["Other"],
            id="time-list-dumper-aware-naive",
        ),
        pytest.param(
            "stampRows",
            "stamps_contain",
            ["2021-01-01T00:00:00Z"],
            ["Match"],
            id="datetime-contains",
        ),
        pytest.param(
            "stampRows",
            "stamps_are",
            ["2021-01-01T00:00:00Z"],
            ["Match"],
            id="datetime-exact",
        ),
        pytest.param(
            "stampRows",
            "first_stamp",
            ["2021-01-01T00:00:00Z"],
            ["Match"],
            id="datetime-index",
        ),
        pytest.param(
            "stampRows",
            "first_two_stamps",
            ["2021-01-01T00:00:00Z"],
            ["Match"],
            id="datetime-slice",
        ),
        pytest.param(
            "stampRows",
            "stamps_after",
            ["2021-01-01T00:00:00Z"],
            ["Other"],
            id="datetime-list-parameter",
        ),
        pytest.param("clockRows", "clocks_contain", ["12:00:00"], ["Match"], id="time-contains"),
        pytest.param("clockRows", "first_clock", ["12:00:00"], ["Match"], id="time-index"),
        pytest.param(
            "clockRows",
            "clocks_after",
            ["12:00:00"],
            ["Other"],
            id="time-list-parameter",
        ),
    ],
)
def test_temporal_arrays_check_each_scalar_and_the_real_psycopg_list_parameter(
    array_consumer: _ArrayConsumer,
    surface: str,
    leaf: str,
    values: list[str],
    names: list[str],
) -> None:
    """Time and DateTime scalar arrays the real driver prepares filter their rows.

    A value its preparation refuses is
    ``test_temporal_arrays_the_real_psycopg_preparation_refuses_are_refused_before_sql``.
    """
    payload = _post(array_consumer, _temporal_document(surface), {"leaf": leaf, "values": values})
    _assert_answer(payload, names)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("surface", "leaf", "values"),
    [
        pytest.param(
            "stampRows",
            "grid_contain",
            ["2021-01-01T00:00:00+16:00"],
            id="nested-datetime-offset",
        ),
        pytest.param(
            "clockRows",
            "clocks_contain",
            ["12:00:00+00:00:01.500000"],
            id="time-contains-fractional-offset",
        ),
        pytest.param(
            "clockRows",
            "first_clock",
            ["12:00:00+00:00:01.500000"],
            id="time-index-fractional-offset",
        ),
        pytest.param(
            "clockRows",
            "clocks_after",
            ["12:00:00+00:00:01.500000"],
            id="time-list-parameter-fractional-offset",
        ),
        pytest.param(
            "stampRows",
            "stamps_contain",
            ["2021-01-01T00:00:00+16:00"],
            id="datetime-contains-offset",
        ),
        pytest.param(
            "stampRows",
            "stamps_are",
            ["2021-01-01T00:00:00+16:00"],
            id="datetime-exact-offset",
        ),
        pytest.param(
            "stampRows",
            "first_stamp",
            ["2021-01-01T00:00:00+16:00"],
            id="datetime-index-offset",
        ),
        pytest.param(
            "stampRows",
            "first_two_stamps",
            ["2021-01-01T00:00:00+16:00"],
            id="datetime-slice-offset",
        ),
        pytest.param(
            "stampRows",
            "stamps_after",
            ["2021-01-01T00:00:00+16:00"],
            id="datetime-list-parameter-offset",
        ),
        pytest.param("clockRows", "clocks_contain", ["12:00:00+16:00"], id="time-contains-offset"),
        pytest.param("clockRows", "first_clock", ["12:00:00+16:00"], id="time-index-offset"),
        pytest.param(
            "clockRows",
            "clocks_after",
            ["12:00:00+16:00"],
            id="time-list-parameter-offset",
        ),
        pytest.param(
            "clockRows",
            "clocks_after",
            ["12:00:00", "12:00:00+01:00"],
            id="time-list-dumper-naive-aware",
        ),
    ],
)
def test_temporal_arrays_the_real_psycopg_preparation_refuses_are_refused_before_sql(
    array_consumer: _ArrayConsumer,
    surface: str,
    leaf: str,
    values: list[str],
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """Time and DateTime scalar arrays reach the real driver preparation, before any row fetch.

    An offset of 16 hours, a fractional-second offset, or a list parameter the driver's list
    dumper cannot prepare as one type is unbindable, keyed to the leaf.
    """
    document = _temporal_document(surface)
    statements = record_compiled_sql(array_consumer.table)
    payload = _post(array_consumer, document, {"leaf": leaf, "values": values})
    _assert_refused(payload, leaf, _UNBINDABLE, document)
    assert statements == [], statements


def _server_bound_payload(
    consumer: _ArrayConsumer,
    monkeypatch: pytest.MonkeyPatch,
    document: str,
    variables: JSONObject,
) -> JSONObject:
    """Post ``document`` over a connection reopened with ``server_side_binding``."""
    options = json_object(read_attr(connection, "settings_dict"), "OPTIONS")
    # Django selects cursor_factory when it opens the connection. Reconnect under the actual
    # option instead of changing only the validator's view of an already-open client cursor.
    connection.close()
    with monkeypatch.context() as configured:
        configured.setitem(options, "server_side_binding", value=True)
        try:
            return _post(consumer, document, variables)
        finally:
            # Restore the default connection policy before the model fixture drops its table.
            connection.close()


def _scalar_document(surface: str, scalar: str) -> str:
    return (
        f"query($leaf: String!, $values: [{scalar}!]!) {{ "
        f"rows: {surface}(leaf: $leaf, values: $values) {{ label }} allRows {{ label }} }}"
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "surface",
        "leaf",
        "scalar",
        "values",
        "names",
    ),
    [
        pytest.param(
            "stampRows",
            "stamps_contain",
            "DateTime",
            ["2021-01-01T00:00:00+16:00"],
            [],
            id="datetime-offset-is-an-instant",
        ),
        pytest.param(
            "stampRows",
            "stamps_are",
            "DateTime",
            ["2021-01-01T00:00:00+16:00"],
            [],
            id="datetime-exact-offset",
        ),
        pytest.param(
            "stampRows",
            "first_stamp",
            "DateTime",
            ["2021-01-01T00:00:00+16:00"],
            [],
            id="datetime-index-offset",
        ),
        pytest.param(
            "stampRows",
            "first_two_stamps",
            "DateTime",
            ["2021-01-01T00:00:00+16:00"],
            [],
            id="datetime-slice-offset",
        ),
        pytest.param(
            "stampRows",
            "grid_contain",
            "DateTime",
            ["2021-01-01T00:00:00+16:00"],
            [],
            id="nested-datetime-offset",
        ),
        pytest.param(
            "clockRows",
            "clocks_contain",
            "Time",
            ["12:00:00+00:00:01.500000"],
            ["Match"],
            id="time-offset-travels-as-whole-seconds",
        ),
        pytest.param(
            "clockRows",
            "first_clock",
            "Time",
            ["12:00:00+00:00:01.500000"],
            [],
            id="time-index-offset",
        ),
        pytest.param(
            "clockRows",
            "clocks_after",
            "Time",
            ["12:00:00+00:00", "12:00:00"],
            ["Other"],
            id="mixed-list-dumper-aware-naive",
        ),
        pytest.param(
            "clockRows",
            "clocks_after",
            "Time",
            ["12:00:00"],
            ["Other"],
            id="list-dumper-naive",
        ),
    ],
)
def test_server_bound_array_parameters_follow_the_actual_driver_protocol(
    array_consumer: _ArrayConsumer,
    surface: str,
    leaf: str,
    scalar: str,
    values: list[str],
    names: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scalar binary parameters are distinct from text-bound list elements under actual server cursors.

    A list element the server-bound protocol cannot carry is
    ``test_server_bound_array_parameters_the_driver_cannot_carry_are_refused``.
    """
    payload = _server_bound_payload(
        array_consumer,
        monkeypatch,
        _scalar_document(surface, scalar),
        {"leaf": leaf, "values": values},
    )
    _assert_answer(payload, names)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "surface",
        "leaf",
        "scalar",
        "values",
    ),
    [
        pytest.param(
            "stampRows",
            "stamps_after",
            "DateTime",
            ["2021-01-01T00:00:00+16:00"],
            id="datetime-list-parameter-stays-text",
        ),
        pytest.param(
            "clockRows",
            "clocks_after",
            "Time",
            ["12:00:00+00:00:01.500000"],
            id="time-list-parameter-stays-text",
        ),
        pytest.param(
            "clockRows",
            "clocks_after",
            "Time",
            ["12:00:00", "12:00:00+01:00"],
            id="mixed-list-dumper-naive-aware",
        ),
    ],
)
def test_server_bound_array_parameters_the_driver_cannot_carry_are_refused(
    array_consumer: _ArrayConsumer,
    surface: str,
    leaf: str,
    scalar: str,
    values: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Under actual server cursors a text-bound list element the driver cannot carry is refused."""
    document = _scalar_document(surface, scalar)
    payload = _server_bound_payload(
        array_consumer,
        monkeypatch,
        document,
        {"leaf": leaf, "values": values},
    )
    _assert_refused(payload, leaf, _UNBINDABLE, document)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("parent", ["package", "django-filter"])
@pytest.mark.parametrize(
    ("query", "where", "names"),
    [
        pytest.param("priced=1,1", None, ["Match"], id="raw-members"),
        pytest.param("priced=5", None, ["Other"], id="raw-other-member"),
        pytest.param("priced=1,5", None, [], id="raw-both-members-required"),
        pytest.param("priced=", None, ["Match", "Other"], id="raw-empty-is-omission"),
        pytest.param("", None, ["Match", "Other"], id="absent-is-omission"),
        pytest.param("", {"priced": []}, ["Match", "Other"], id="explicit-empty-contains"),
        pytest.param("priced_overlap=", None, ["Match", "Other"], id="raw-empty-overlap-omitted"),
        pytest.param("", {"priced_overlap": []}, [], id="explicit-empty-overlap-restricts"),
        pytest.param("priced=1,NaN", None, ["Match", "Other"], id="invalid-form-does-not-apply"),
    ],
)
def test_raw_array_forms_keep_upstream_csv_and_explicit_empty_membership(
    array_consumer: _ArrayConsumer,
    parent: str,
    query: str,
    where: JSONObject | None,
    names: list[str],
) -> None:
    """Raw CSV filters real numeric arrays; omission and invalid forms preserve upstream rows."""
    payload = _post(
        array_consumer,
        "query($parent: String!, $query: String!, $where: JSON) { "
        "rows: rawArrayRows(parent: $parent, query: $query, where: $where) { label } "
        "allRows { label } }",
        {"parent": parent, "query": query, "where": where},
    )
    _assert_answer(payload, names)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("lookup", "value", "names"),
    [
        pytest.param("exact", "[1, 2]", ["Match"], id="exact"),
        pytest.param("contains", "[1]", ["Match"], id="contains"),
        pytest.param("containedBy", "[1, 2, 3]", ["Match"], id="contained-by"),
        pytest.param("overlap", "[5, 9]", ["Other"], id="overlap"),
    ],
)
def test_an_array_filter_override_listing_the_whole_array_lookups_answers_each(
    array_consumer: _ArrayConsumer,
    lookup: str,
    value: str,
    names: list[str],
) -> None:
    """``Meta.filter_overrides`` with the four whole-array lookups listed builds and answers rows.

    The override's ``ArrayFilter`` types each lookup ``[Int!]`` from the column's elements;
    a per-field ``"__all__"`` there would be refused at build, so the set lists them.
    """
    payload = _post(
        array_consumer,
        f"{{ rows: typedRows(filter: {{ counts: {{ {lookup}: {value} }} }}) {{ label }} "
        "allRows { label } }",
        {},
    )
    _assert_answer(payload, names)
