"""Consumer JSON arguments preserve filtering, inactive logic and malformed-value refusals.

These consumers deliberately accept ordinary JSON instead of generated FilterInput types.
Their resolvers pass request values to public FilterSet apply methods or construction/.qs. Invalid
shapes therefore reach the same supported apply seam as a consumer's assembled criteria;
they are not private-validator wrappers. Native Meta output types remain unbound to the
sets. Explicit pass-through policy lets refusal rows read the production diagnostics.
A JSON number past an integer column's range answers from the end it lies past without
being converted, and past an integer transform's range it keeps its ``FILTER_INVALID``.
A set declaring no ``Meta.model`` refuses a leaf by naming the missing model, masked
under the default error policy, while its ``RelatedFilter`` branches still apply.
A list or range criterion over a duration or integer annotation of the queryset handed to
the set, or of a branch's target type's ``get_queryset``, is cleaned and compared as the
annotation's output field under ``apply_sync`` and ``apply_async`` alike; a name past a declared
or scoped relation is the related rows' own, an annotation of their type's ``get_queryset``
included, never the handed rows' or a ``filter_queryset`` override's annotation of that name.
Complete fields and values added by consumer cleaning acquire bind-only owners after the
whole native logical domain succeeds; only missing package inner parsers prepare before cleaning.
Raw ``.qs`` keeps safe sibling filtering on the same form when native errors suppress
uncached bind-only hooks. Permission gates precede annotation parser and bind preparation;
each owner is cached.
A leaf whose path starts at a ``FilteredRelation`` alias of the queryset the set filters, handed
to it or added by its ``filter_queryset``, walks the alias as a hop over the relations it joins
and reads each relation's visibility, its condition held by Django's own join; an alias only
``filter_queryset`` adds is not awaited before an async-only hook, which raises, and one joining
no relation is refused. A condition may read the queryset's annotations, but one reading a table
the alias's own joins would rebind is refused; a to-many alias key whose ``filter`` override
reads its own path, supplied or absent, answers over the visible rows. Each logical arm asks a
leaf its input left absent over the rows the root set was built over, never the rows the root's
leaves left, under ``apply_sync`` and ``apply_async`` alike. An arm filters the rows its own
set holds, as django-filter's ``qs`` does: a constructor's restriction or annotation of its
queryset applies in the arm whose input asked for it.
A value a consumer form's ``clean`` supplies for a field its ``__init__`` removed applies as
django-filter applies it, in every logical arm and child set, its bind refusal keyed to
``__all__``; a ``RelatedFilter`` head so supplied runs as declared, as one whose field remains.
"""

import asyncio
import copy
import datetime
import logging
import os
import re
from collections.abc import Awaitable, Callable, Iterator, Mapping
from functools import partial
from typing import TYPE_CHECKING, Annotated, ClassVar, NamedTuple, NoReturn

import pytest
import strawberry
from apps.library import models
from apps.library.filters import _validate_email_must_have_at_sign
from apps.products.services import create_users
from apps.scalars import models as scalar_models
from asgiref.sync import sync_to_async
from django.apps import apps as django_apps
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import connection
from django.db import models as django_models
from django.db.models import Lookup, Model, QuerySet
from django.db.models.functions import (
    Abs,
    ExtractIsoYear,
    ExtractMonth,
    ExtractYear,
    Length,
    Upper,
)
from django.db.models.lookups import GreaterThan
from django.forms import CharField as FormCharField
from django.forms import DurationField as FormDurationField
from django.forms import Field as FormField
from django.forms import Form, TextInput, Widget
from django.forms.utils import ErrorDict
from django.http import HttpRequest, QueryDict
from django.test import AsyncClient, Client
from django.test.utils import isolate_apps, register_lookup
from django.utils.translation import gettext_lazy
from django_filters import (
    BaseInFilter,
    BaseRangeFilter,
    BooleanFilter,
    CharFilter,
    DateTimeFilter,
    DurationFilter,
    Filter,
    ModelMultipleChoiceFilter,
    MultipleChoiceFilter,
    NumberFilter,
)
from django_filters import FilterSet as NativeFilterSet
from django_filters import RangeFilter as UpstreamRangeFilter
from django_filters.filterset import BaseFilterSet
from graphql import GraphQLError
from graphql_client import (
    JSONObject,
    RecordCompiledSql,
    SchemaMount,
    app_tables,
    graphql_payload,
    json_at,
    json_object,
    response_json,
    table_reads,
    tables_named,
)
from strategy_schemas import make_django_type
from typing_extensions import override

from django_strawberry_framework import DjangoSchema, finalize_django_types, strawberry_config
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.filters import (
    ArrayFilter,
    FilterSet,
    ListFilter,
    RangeField,
    RangeFilter,
    RelatedFilter,
)
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.utils._narrowing import (
    is_list_or_tuple,
    read_attr,
    require,
    require_instance,
)
from django_strawberry_framework.utils.input_values import UNSET
from django_strawberry_framework.utils.typing import object_result
from tests._cleaned_filter_sets import cleaned_specimen
from tests._idioms import saved_pk

if TYPE_CHECKING:
    from django_strawberry_framework import DjangoType

pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = SchemaMount(
    __name__,
    "graphql-apply-arguments/",
    async_route="graphql-apply-arguments-async/",
)
urlpatterns = _MOUNT.urlpatterns

#: The tables a ``NullableScalarSpecimen`` root filtering through its ``ScalarSpecimen`` partner
#: reads: the root's, then the partner target's.
_SPECIMEN_TABLES = ("scalars_nullablescalarspecimen", "scalars_scalarspecimen")

#: Rows whose verdict holds where the backend stores a duration natively (PostgreSQL's
#: ``interval``): a member past the integer-microsecond range still binds and matches nothing.
_NATIVE_DURATIONS = pytest.mark.skipif(
    not connection.features.has_native_duration_field,
    reason="the backend stores a duration as integer microseconds",
)

#: Rows whose verdict holds where the backend stores a duration as integer microseconds
#: (SQLite): a member past that range cannot bind and is refused before any read.
_INTEGER_DURATIONS = pytest.mark.skipif(
    connection.features.has_native_duration_field,
    reason="the backend stores a duration natively",
)

#: The ``FILTER_INVALID`` entry a duration member the database cannot bind answers.
_UNBINDABLE = {"message": "Enter a value the database can represent.", "code": "invalid"}


async def _async_post(
    document: str,
    variables: Mapping[str, object],
    client: AsyncClient | None,
) -> JSONObject:
    result = await AsyncTestClient(client=client).query(
        document,
        variables,
        assert_no_errors=False,
        url="/graphql-apply-arguments-async/",
    )
    assert result.response.status_code == 200
    return response_json(result.response)


def _post(
    schema: DjangoSchema,
    where: object,
    *,
    transport: str,
    selection: str = "name",
    optional: object = UNSET,
    optional_root: bool = False,
    client: Client | AsyncClient | None = None,
) -> JSONObject:
    root = "optionalRows" if optional_root else "rows"
    extra_declaration = ", $optional: JSON" if optional_root else ""
    extra_argument = ", optional: $optional" if optional_root else ""
    document = (
        f"query($where: JSON!{extra_declaration}) {{ "
        f"{root}(where: $where{extra_argument}) {{ {selection} }} }}"
    )
    variables: JSONObject = {"where": where}
    if optional is not UNSET:
        variables["optional"] = optional
    with _MOUNT.serving(schema):
        if transport == "async":
            assert client is None or isinstance(client, AsyncClient)
            return asyncio.run(_async_post(document, variables, client))
        assert client is None or isinstance(client, Client)
        return graphql_payload(
            document,
            variables=variables,
            url="/graphql-apply-arguments/",
            client=client,
        )


def _schema(
    filterset: type[FilterSet],
    model: type[Model],
    *,
    transport: str,
    fields: tuple[str, ...] = ("name",),
    targets: tuple[type["DjangoType"], ...] = (),
    resource_policy: Mapping[str, object] | None = None,
    direct: bool = False,
    masked: bool = False,
    annotated: Callable[[QuerySet[Model]], QuerySet[Model]] | None = None,
) -> DjangoSchema:
    output = make_django_type("RawCriteriaOutput", model, fields, node=False)

    def handed() -> QuerySet[Model]:
        queryset = model._default_manager.order_by("pk")
        return queryset if annotated is None else annotated(queryset)

    def resolve_rows(
        info: strawberry.Info[object, object],
        where: strawberry.scalars.JSON,
    ) -> QuerySet[Model]:
        queryset = handed()
        if direct:
            return filterset(data=json_object(where), queryset=queryset).qs
        return filterset.apply_sync(where, queryset, info)

    async def resolve_async_rows(
        info: strawberry.Info[object, object],
        where: strawberry.scalars.JSON,
    ) -> list[Model]:
        queryset = await filterset.apply_async(where, handed(), info)
        return await sync_to_async(list)(queryset)

    def resolve_optional_rows(
        info: strawberry.Info[object, object],
        where: strawberry.scalars.JSON,
        optional: Annotated[
            object,
            strawberry.argument(graphql_type=strawberry.scalars.JSON | None),
        ] = UNSET,
    ) -> QuerySet[Model]:
        return filterset.apply_sync(
            {"or_": [where, optional]},
            model._default_manager.order_by("pk"),
            info,
        )

    async def resolve_async_optional_rows(
        info: strawberry.Info[object, object],
        where: strawberry.scalars.JSON,
        optional: Annotated[
            object,
            strawberry.argument(graphql_type=strawberry.scalars.JSON | None),
        ] = UNSET,
    ) -> list[Model]:
        queryset = await filterset.apply_async(
            {"or_": [where, optional]},
            model._default_manager.order_by("pk"),
            info,
        )
        return await sync_to_async(list)(queryset)

    @strawberry.type
    class Query:
        rows: QuerySet[Model] | Awaitable[list[Model]] = strawberry.field(
            resolver=resolve_async_rows if transport == "async" else resolve_rows,
            graphql_type=list[output],
        )
        optional_rows: QuerySet[Model] | Awaitable[list[Model]] = strawberry.field(
            resolver=resolve_async_optional_rows
            if transport == "async"
            else resolve_optional_rows,
            graphql_type=list[output],
        )

    finalize_django_types()
    return DjangoSchema(
        query=Query,
        types=targets,
        config=strawberry_config(),
        error_policy=None if masked else {"enabled": False},
        resource_policy=resource_policy,
    )


def _refusal(
    message: str,
    *,
    root: str = "rows",
    extensions: JSONObject | None = None,
) -> JSONObject:
    """The envelope ``_post`` answers when ``root`` is refused with ``message``."""
    error: JSONObject = {
        "message": message,
        "locations": [{"line": 1, "column": 24}],
        "path": [root],
    }
    if extensions is not None:
        error["extensions"] = extensions
    return {"data": None, "errors": [error]}


def _refused(
    payload: JSONObject,
    message: str,
    *,
    root: str = "rows",
    extensions: JSONObject | None = None,
) -> None:
    expected = _refusal(message, root=root, extensions=extensions)
    assert payload == expected, payload


def _filter_invalid(errors: JSONObject) -> JSONObject:
    """The ``FILTER_INVALID`` envelope ``_post`` answers for the form ``errors``."""
    return _refusal(
        "Invalid filter input",
        extensions={"code": "FILTER_INVALID", "errors": errors},
    )


def _labels(*labels: str) -> JSONObject:
    """The envelope ``_post`` answers for rows carrying ``labels``, in order."""
    return {"data": {"rows": [{"label": label} for label in labels]}}


def _generated_raw_filter() -> tuple[type[Model], type[FilterSet]]:
    """An unserved set with generated unsupported outputs and an ordinary duration column."""
    meta = type("Meta", (), {"app_label": "scalars", "managed": False})
    row = type(
        "GeneratedRawRow",
        (Model,),
        {
            "__module__": __name__,
            "name": django_models.TextField(),
            "plain": django_models.DurationField(),
            "starts_at": django_models.DateTimeField(),
            "ends_at": django_models.DateTimeField(),
            "elapsed": django_models.GeneratedField(
                expression=django_models.F("ends_at") - django_models.F("starts_at"),
                output_field=django_models.DurationField(),
                db_persist=True,
            ),
            "file": django_models.GeneratedField(
                expression=django_models.Value("file"),
                output_field=django_models.FileField(),
                db_persist=True,
            ),
            "Meta": meta,
        },
    )
    filter_meta = type("Meta", (), {"model": row, "fields": []})
    filterset = type(
        "GeneratedRawFilter",
        (FilterSet,),
        {
            "elapsed": DurationFilter(field_name="elapsed"),
            "file": CharFilter(field_name="file"),
            "null_elapsed": BooleanFilter(field_name="elapsed", lookup_expr="isnull"),
            "plain": DurationFilter(field_name="plain"),
            "Meta": filter_meta,
        },
    )
    return row, filterset


@pytest.mark.django_db
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("where", "column", "field"),
    [
        ({"elapsed": {"exact": "00:00:01"}}, "elapsed", "DurationField"),
        ({"file": {"exact": {"x": 1}}}, "file", "FileField"),
        ({"null_elapsed": {"isnull": True}}, "elapsed", "DurationField"),
    ],
    ids=["scalar", "object", "null-test"],
)
@isolate_apps("apps.scalars")
def test_unserved_generated_source_policy_refuses_json_over_http(
    where: JSONObject,
    column: str,
    field: str,
    transport: str,
) -> None:
    """An active raw JSON leaf gets its declaring FilterSet refusal before form dispatch."""
    row, filterset = _generated_raw_filter()
    schema = _schema(
        filterset,
        row,
        transport=transport,
        fields=("name",),
        annotated=lambda qs: qs.none(),
    )
    ordinary = _post(schema, {"plain": {"exact": "00:00:01"}}, transport=transport)
    assert ordinary == {"data": {"rows": []}}, ordinary
    payload = _post(schema, where, transport=transport)
    assert payload["data"] is None, payload
    message = json_at(payload, "errors", 0, "message")
    assert isinstance(message, str)
    assert message.startswith("GeneratedRawFilter: "), message
    assert f"GeneratedRawRow.{column}, a {field}" in message
    assert "Meta.exclude" not in message


@pytest.mark.django_db
@isolate_apps("apps.scalars")
def test_direct_raw_generated_filter_refuses_and_ordinary_duration_still_builds() -> None:
    """Direct ``FilterSet(data=...).qs`` applies the same generated-only policy."""
    row, filterset = _generated_raw_filter()
    schema = _schema(
        filterset,
        row,
        transport="sync",
        fields=("name",),
        direct=True,
        annotated=lambda qs: qs.none(),
    )
    ordinary = _post(schema, {"plain": "00:00:01"}, transport="sync")
    assert ordinary == {"data": {"rows": []}}, ordinary
    refused = _post(schema, {"elapsed": "00:00:01"}, transport="sync")
    assert refused["data"] is None, refused
    message = json_at(refused, "errors", 0, "message")
    assert isinstance(message, str)
    assert "GeneratedRawFilter: DurationFilter on 'elapsed'" in message
    assert "register DurationField" in message


def _branch_filter() -> type[FilterSet]:
    class CriteriaBranchFilter(FilterSet):
        class Meta:
            model = models.Branch
            fields = {"name": ["exact", "icontains"]}

    return CriteriaBranchFilter


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_consumer_dict_operator_bag_narrows_the_root_rows(transport: str) -> None:
    models.Branch.objects.create(name="alpha-match")
    models.Branch.objects.create(name="beta")
    schema = _schema(_branch_filter(), models.Branch, transport=transport)
    assert _post(schema, {"name": {"i_contains": "match"}}, transport=transport) == {
        "data": {"rows": [{"name": "alpha-match"}]},
    }


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("inactive", [None, UNSET], ids=["null", "omitted"])
def test_an_inactive_optional_or_arm_does_not_widen_its_real_sibling(
    transport: str,
    inactive: object,
) -> None:
    models.Branch.objects.create(name="alpha")
    models.Branch.objects.create(name="beta")
    schema = _schema(_branch_filter(), models.Branch, transport=transport)
    assert _post(
        schema,
        {"name": {"exact": "alpha"}},
        transport=transport,
        optional=inactive,
        optional_root=True,
    ) == {"data": {"optionalRows": [{"name": "alpha"}]}}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_present_optional_or_arm_still_contributes_its_matching_rows(transport: str) -> None:
    models.Branch.objects.create(name="alpha")
    models.Branch.objects.create(name="beta")
    schema = _schema(_branch_filter(), models.Branch, transport=transport)
    assert _post(
        schema,
        {"name": {"exact": "alpha"}},
        transport=transport,
        optional={"name": {"exact": "beta"}},
        optional_root=True,
    ) == {"data": {"optionalRows": [{"name": "alpha"}, {"name": "beta"}]}}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("depth", ["root", "and"], ids=["root", "logical-arm"])
def test_an_unknown_json_filter_key_is_refused_at_each_input_depth(
    transport: str,
    depth: str,
) -> None:
    models.Branch.objects.create(name="must not be returned")
    filterset = _branch_filter()
    value: JSONObject = {"nope": "x"}
    if depth == "and":
        value = {"and_": [value]}
    schema = _schema(filterset, models.Branch, transport=transport)
    _refused(
        _post(schema, value, transport=transport),
        f"FilterSet {filterset.__qualname__}: 'nope' is not a filter input field; "
        "it would apply nothing.",
    )


def _model_less_branch_filter() -> type[FilterSet]:
    class ChildShelfCodeFilter(FilterSet):
        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"]}

    class ModelLessBranchFilter(FilterSet):
        name = CharFilter(field_name="name")
        shelves = RelatedFilter(ChildShelfCodeFilter, field_name="shelves")

    return ModelLessBranchFilter


def _model_less_refusal(filterset: type[FilterSet]) -> str:
    """What a leaf of ``filterset``, which declares no ``Meta.model``, is refused with."""
    return (
        f"FilterSet {filterset.__qualname__}: 'name' cannot apply: the set declares no "
        "Meta.model, which every leaf filter resolves against. Declare Meta.model on the "
        "set, or apply a subclass that declares it."
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_leaf_of_an_unbound_set_declaring_no_meta_model_is_refused_by_its_missing_model(
    transport: str,
) -> None:
    """A leaf resolves against the set's ``Meta.model``, so a model-less set applies none.

    Under a pass-through error policy the wire names the missing ``Meta.model`` rather
    than calling a declared filter unknown.
    """
    models.Branch.objects.create(name="must not be returned")
    filterset = _model_less_branch_filter()
    schema = _schema(filterset, models.Branch, transport=transport)

    payload = _post(schema, {"name": "must not be returned"}, transport=transport)

    _refused(payload, _model_less_refusal(filterset))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_the_default_error_policy_masks_a_missing_meta_model_and_logs_it(
    transport: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Without ``DEBUG`` the wire holds the masked message and its correlation id, the log the refusal."""
    caplog.set_level(logging.ERROR, logger="django_strawberry_framework")
    models.Branch.objects.create(name="must not be returned")
    filterset = _model_less_branch_filter()
    schema = _schema(filterset, models.Branch, transport=transport, masked=True)

    payload = _post(schema, {"name": "must not be returned"}, transport=transport)

    correlation_id = json_at(payload, "errors", 0, "extensions", "correlationId")
    assert isinstance(correlation_id, str), payload
    _refused(
        payload,
        "An unexpected error occurred.",
        extensions={"correlationId": correlation_id},
    )
    [logged] = [
        record.exc_info
        for record in caplog.records
        if record.name == "django_strawberry_framework" and record.exc_info is not None
    ]
    assert isinstance(logged[1], ConfigurationError), logged
    assert str(logged[1]) == _model_less_refusal(filterset)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_branch_of_an_unbound_set_declaring_no_meta_model_still_narrows_the_rows(
    transport: str,
) -> None:
    """A ``RelatedFilter`` branch resolves on its child set's model, so it applies."""
    alpha = models.Branch.objects.create(name="alpha")
    models.Shelf.objects.create(code="a1", branch=alpha)
    beta = models.Branch.objects.create(name="beta")
    models.Shelf.objects.create(code="b1", branch=beta)
    schema = _schema(
        _model_less_branch_filter(),
        models.Branch,
        transport=transport,
        targets=(make_django_type("ShelfTarget", models.Shelf, ("code",), node=False),),
    )
    assert _post(
        schema,
        {"shelves": {"some": {"code": {"exact": "b1"}}}},
        transport=transport,
    ) == {
        "data": {"rows": [{"name": "beta"}]},
    }


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_branch_of_a_set_declaring_no_meta_model_takes_the_operators_alone(
    transport: str,
) -> None:
    """The set has no model to read the relation on, so a bare child input names no test."""
    models.Branch.objects.create(name="must not be returned")
    filterset = _model_less_branch_filter()
    schema = _schema(filterset, models.Branch, transport=transport)

    payload = _post(schema, {"shelves": {"code": {"exact": "b1"}}}, transport=transport)

    _refused(
        payload,
        f"FilterSet {filterset.__qualname__}: the branch 'shelves' takes {{some, none, every}}, "
        "each holding a filter input of its target, got a dict ({'code': {'exact': 'b1'}}).",
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("value", "description"),
    [("name", "str ('name')"), ([{"name": "foo"}], "list ([{'name': 'foo'}])")],
    ids=["scalar", "top-level-list"],
)
def test_a_scalar_json_filter_input_is_refused_before_any_row_is_served(
    transport: str,
    value: object,
    description: str,
) -> None:
    models.Branch.objects.create(name="must not be returned")
    filterset = _branch_filter()
    schema = _schema(filterset, models.Branch, transport=transport)
    _refused(
        _post(schema, value, transport=transport),
        f"FilterSet {filterset.__qualname__}: the filter input must be a dict or a "
        f"filter-input object, got a {description}. A non-walkable input would silently "
        "drop every predicate and skip every check_* permission gate.",
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("value", "rendered"),
    [
        ({"exact": {"k": "v"}}, "{'k': 'v'}"),
        ({"nope": "x"}, "{'nope': 'x'}"),
        ({"in": ["foo"]}, "{'in': ['foo']}"),
    ],
    ids=["dict-under-exact", "unknown-bag-key", "wire-in-is-not-python-key"],
)
def test_a_dict_under_a_scalar_lookup_is_refused_without_losing_its_field(
    transport: str,
    value: JSONObject,
    rendered: str,
) -> None:
    models.Branch.objects.create(name="must not be returned")
    filterset = _branch_filter()
    schema = _schema(filterset, models.Branch, transport=transport)
    _refused(
        _post(schema, {"name": value}, transport=transport),
        f"FilterSet {filterset.__qualname__}: filter 'name' received a dict value "
        f"({rendered}) but CharFilter consumes a single scalar form key. A dict value here "
        "would be splatted into unknown form-data keys the form silently ignores, dropping "
        "the filter. Pass the schema value shape for this filter (a scalar, a list, or a "
        "range {start, end} input on a RangeFilter primitive).",
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_dict_under_a_choice_lookup_is_refused_without_losing_its_field(transport: str) -> None:
    """A leaf whose input is no ``JSON`` value refuses an object, as a ``CharFilter`` does.

    ``condition`` is a choices column, so its ``exact`` leaf is an ``EnumChoiceFilter``,
    published as the column's enum: an object reaching it through a consumer ``JSON``
    argument is never one value to bind whole.
    """

    class CriteriaShelfFilter(FilterSet):
        class Meta:
            model = models.Shelf
            fields = {"condition": ["exact"]}

    branch = models.Branch.objects.create(name="east")
    models.Shelf.objects.create(code="must not be returned", branch=branch)
    schema = _schema(CriteriaShelfFilter, models.Shelf, transport=transport, fields=("code",))
    _refused(
        _post(schema, {"condition": {"exact": {"k": "v"}}}, transport=transport, selection="code"),
        f"FilterSet {CriteriaShelfFilter.__qualname__}: filter 'condition' received a dict value "
        "({'k': 'v'}) but EnumChoiceFilter consumes a single scalar form key. A dict value here "
        "would be splatted into unknown form-data keys the form silently ignores, dropping "
        "the filter. Pass the schema value shape for this filter (a scalar, a list, or a "
        "range {start, end} input on a RangeFilter primitive).",
    )


def _fines_sets() -> tuple[type[FilterSet], type[FilterSet]]:
    class FinesWindowFilter(FilterSet):
        fines = RangeFilter(field_name="lifetime_fines_cents", lookup_expr="range")

        class Meta:
            model = models.Patron
            fields = []

    class FinesWindowLoanFilter(FilterSet):
        patron = RelatedFilter(FinesWindowFilter, field_name="patron")

        class Meta:
            model = models.Loan
            fields = []

    return FinesWindowFilter, FinesWindowLoanFilter


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    "depth",
    ["root", "and", "patron"],
    ids=["root", "logical-arm", "related"],
)
@pytest.mark.parametrize(
    ("value", "received"),
    [
        ({"rnage": {"start": 1, "end": 5}}, "dict {'rnage': {'start': 1, 'end': 5}}"),
        ({"range": [1, 5]}, "list [1, 5]"),
        ([1, 5], "list [1, 5]"),
        ({"start": 1, "zzz": 5}, "dict {'start': 1, 'zzz': 5}"),
    ],
    ids=[
        "misspelled-lookup",
        "list-in-lookup",
        "bare-list",
        "mixed-known-unknown-axis",
    ],
)
def test_a_malformed_range_argument_is_refused_at_every_public_input_depth(
    transport: str,
    depth: str,
    value: object,
    received: str,
) -> None:
    models.Patron.objects.create(name="must not be returned", email="p@example.test")
    patron_filter, loan_filter = _fines_sets()
    target = patron_filter
    root_model: type[Model] = models.Patron
    selection = "name"
    where: JSONObject = {"fines": value}
    targets: tuple[type[DjangoType], ...] = ()
    if depth == "and":
        where = {"and_": [where]}
    elif depth == "patron":
        target = loan_filter
        root_model = models.Loan
        selection = "id"
        targets = (make_django_type("PatronTarget", models.Patron, ("name",), node=False),)
        where = {"patron": where}
    schema = _schema(target, root_model, transport=transport, fields=(selection,), targets=targets)
    _refused(
        _post(schema, where, transport=transport, selection=selection),
        "RangeFilter consumes a range input with only 'start' / 'end' axes for its 'fines' "
        f"input, but received {received}; send a mapping or input object with 'start' / 'end' "
        "(generated filter inputs reject this shape during GraphQL validation).",
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_valid_range_argument_keeps_only_the_admitted_patron(transport: str) -> None:
    models.Patron.objects.create(name="inside", email="in@example.test", lifetime_fines_cents=3)
    models.Patron.objects.create(name="outside", email="out@example.test", lifetime_fines_cents=9)
    patron_filter, _loan_filter = _fines_sets()
    schema = _schema(patron_filter, models.Patron, transport=transport)
    assert _post(
        schema,
        {"fines": {"start": 1, "end": 5}},
        transport=transport,
    ) == {"data": {"rows": [{"name": "inside"}]}}


_PAST_ANY_INTEGER = "-1e999999999999999999"


class _SignedBigCriteriaSet(FilterSet):
    class Meta:
        model = scalar_models.ScalarSpecimen
        fields = {"signed_big": ["gte", "in"], "occurred_on": ["year__gt"]}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("where", "labels"),
    [
        pytest.param(
            {"signed_big": {"gte": _PAST_ANY_INTEGER}},
            ["kept", "other"],
            id="gte-below",
        ),
        pytest.param(
            {"signed_big": {"in_": [_PAST_ANY_INTEGER, "7"]}},
            ["kept"],
            id="in-member-below",
        ),
    ],
)
def test_a_json_number_past_an_integer_column_answers_without_being_converted(
    transport: str,
    where: JSONObject,
    labels: list[str],
) -> None:
    """``-1e999999999999999999`` cleans to a decimal no ``int()`` finishes; it is read by its side."""
    cleaned_specimen("kept", kept=True)
    cleaned_specimen("other", kept=False)
    schema = _schema(
        _SignedBigCriteriaSet,
        scalar_models.ScalarSpecimen,
        transport=transport,
        fields=("label",),
    )
    assert _post(schema, where, transport=transport, selection="label") == {
        "data": {"rows": [{"label": label} for label in labels]},
    }


class _CustomizedSignedBigCriteriaSet(_SignedBigCriteriaSet):
    """A child whose ``__init__`` override projects its leaves onto a parent as owned copies."""

    parent_year_after = NumberFilter(field_name="parent__occurred_on", lookup_expr="year__gt")

    @override
    def __init__(
        self,
        data: Mapping[str, object] | None = None,
        queryset: QuerySet[Model] | None = None,
        *,
        request: HttpRequest | None = None,
        prefix: str | None = None,
    ) -> None:
        super().__init__(data, queryset, request=request, prefix=prefix)


class _PartnerSignedBigCriteriaSet(FilterSet):
    partner = RelatedFilter(_CustomizedSignedBigCriteriaSet, field_name="partner")

    class Meta:
        model = scalar_models.NullableScalarSpecimen
        fields = []


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("where", "labels"),
    [
        pytest.param(
            {"partner__signed_big": {"in_": [_PAST_ANY_INTEGER, "7"]}},
            ["with-kept"],
            id="column",
        ),
    ],
)
def test_a_json_number_past_a_projected_integer_leaf_answers_without_being_converted(
    transport: str,
    where: JSONObject,
    labels: list[str],
) -> None:
    """A projected ``partner__signed_big`` copy is held to its column's range on the child's queryset."""
    kept = cleaned_specimen("kept", kept=True)
    other = cleaned_specimen("other", kept=False)
    scalar_models.NullableScalarSpecimen.objects.create(label="with-kept", partner=kept)
    scalar_models.NullableScalarSpecimen.objects.create(label="with-other", partner=other)
    scalar_models.NullableScalarSpecimen.objects.create(label="without-partner", partner=None)
    schema = _schema(
        _PartnerSignedBigCriteriaSet,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(
            make_django_type(
                "PartnerTarget",
                scalar_models.ScalarSpecimen,
                ("label",),
                node=False,
            ),
        ),
    )
    assert _post(schema, where, transport=transport, selection="label") == {
        "data": {"rows": [{"label": label} for label in labels]},
    }


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_json_year_past_a_projected_leaves_range_is_refused_over_the_children_queryset(
    transport: str,
) -> None:
    """A projected ``year`` across the child's own ``parent`` hop is asked on the child's queryset.

    ``parent`` is no relation of the parent set's model, so the copy is held and asked
    only where its path resolves; past the transform's range it is ``FILTER_INVALID``.
    """
    scalar_models.NullableScalarSpecimen.objects.create(
        label="with-kept",
        partner=cleaned_specimen("kept", kept=True),
    )
    schema = _schema(
        _PartnerSignedBigCriteriaSet,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(
            make_django_type(
                "PartnerTarget",
                scalar_models.ScalarSpecimen,
                ("label",),
                node=False,
            ),
        ),
    )
    _refused(
        _post(
            schema,
            {"partner__parent_year_after": {"year_gt": _PAST_ANY_INTEGER}},
            transport=transport,
            selection="label",
        ),
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {
                "partner__parent_year_after": [
                    {"message": "Enter a value the database can represent.", "code": "invalid"},
                ],
            },
        },
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_json_year_past_the_transforms_range_keeps_its_refusal(transport: str) -> None:
    """A ``year`` bound past its integer range is refused as the database cannot bind it, at once."""
    cleaned_specimen("kept", kept=True)
    schema = _schema(
        _SignedBigCriteriaSet,
        scalar_models.ScalarSpecimen,
        transport=transport,
        fields=("label",),
    )
    _refused(
        _post(
            schema,
            {"occurred_on": {"year_gt": _PAST_ANY_INTEGER}},
            transport=transport,
            selection="label",
        ),
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {
                "occurred_on__year__gt": [
                    {"message": "Enter a value the database can represent.", "code": "invalid"},
                ],
            },
        },
    )


class _AnnotationCriteriaSet(FilterSet):
    lag_among = ListFilter(field_name="lag", lookup_expr="in")
    lag_span = RangeFilter(field_name="lag", lookup_expr="range")
    kids_among = ListFilter(field_name="kids", lookup_expr="in")
    kids_span = RangeFilter(field_name="kids", lookup_expr="range")

    class Meta:
        model = scalar_models.ScalarSpecimen
        fields = []


def _post_over_expression_alias(transport: str, source_kind: str, where: JSONObject) -> JSONObject:
    """Post ``where`` to a set whose ``stamp_value`` is the ``source_kind`` alias of the handed rows."""
    cleaned_specimen("kept", kept=True)

    class AliasSet(FilterSet):
        after = NumberFilter(field_name="stamp_value", lookup_expr="gte")
        at = NumberFilter(field_name="stamp_value", lookup_expr="exact")
        span = RangeFilter(field_name="stamp_value", lookup_expr="range")
        members = ListFilter(field_name="stamp_value", lookup_expr="in")
        array_members = ArrayFilter(field_name="stamp_value", lookup_expr="in")

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = []

    def with_alias(rows: QuerySet[Model]) -> QuerySet[Model]:
        expression = (
            ExtractYear("occurred_on")
            if source_kind.startswith("year")
            else ExtractIsoYear("occurred_on")
            if source_kind == "iso-alias"
            else ExtractMonth("occurred_on")
            if source_kind == "month-alias"
            else django_models.Count("children")
            if source_kind == "count-alias"
            else django_models.F("signed_big")
        )
        if source_kind == "year-annotate":
            return rows.annotate(stamp_value=expression)
        return rows.alias(stamp_value=expression)

    schema = _schema(
        AliasSet,
        scalar_models.ScalarSpecimen,
        transport=transport,
        fields=("label",),
        annotated=with_alias,
    )
    return _post(schema, where, transport=transport, selection="label")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("source_kind", "where", "labels"),
    [
        pytest.param(
            "year-alias",
            {"span": {"start": 2000, "end": 2026}},
            ["kept"],
            id="year-span",
        ),
        pytest.param(
            "year-alias",
            {"members": {"in_": [2026, 99999]}},
            ["kept"],
            id="year-members-one-past",
        ),
        pytest.param(
            "month-alias",
            {"span": {"start": 0, "end": 99999}},
            ["kept"],
            id="month-span-wide",
        ),
        pytest.param("month-alias", {"members": {"in_": [1]}}, ["kept"], id="month-members"),
        pytest.param(
            "month-alias",
            {"array_members": {"in_": [1]}},
            ["kept"],
            id="month-array-members",
        ),
        pytest.param(
            "integer-alias",
            {"members": {"in_": [999999999999999999999]}},
            [],
            id="integer-members-past-range",
        ),
        pytest.param(
            "integer-alias",
            {"span": {"start": 0, "end": 99999}},
            ["kept"],
            id="integer-span",
        ),
        pytest.param(
            "count-alias",
            {"members": {"in_": [999999999999999999999]}},
            [],
            id="count-members-past-range",
        ),
    ],
)
def test_expression_alias_bind_asks_follow_the_actual_shipped_predicate(
    transport: str,
    source_kind: str,
    where: JSONObject,
    labels: list[str],
) -> None:
    """A value the alias's actual predicate binds filters the handed rows by that alias.

    The values it cannot bind are refused in
    ``test_expression_alias_bind_asks_refuse_what_the_shipped_predicate_cannot_bind``.
    """
    payload = _post_over_expression_alias(transport, source_kind, where)

    assert payload == {"data": {"rows": [{"label": label} for label in labels]}}, payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("source_kind", "where", "invalid_field"),
    [
        pytest.param("year-annotate", {"after": {"gte": 99999}}, "after", id="year-annotate-gte"),
        pytest.param("year-alias", {"at": {"exact": 99999}}, "at", id="year-exact"),
        pytest.param(
            "year-alias",
            {"span": {"start": 2000, "end": 99999}},
            "span",
            id="year-span-end",
        ),
        pytest.param("year-alias", {"span": {"start": 99999}}, "span", id="year-span-start-only"),
        pytest.param("year-alias", {"span": {"end": 99999}}, "span", id="year-span-end-only"),
        pytest.param(
            "iso-alias",
            {"span": {"start": 2000, "end": 99999}},
            "span",
            id="iso-span-end",
        ),
        pytest.param(
            "month-alias",
            {"members": {"in_": [999999999999999999999]}},
            "members",
            id="month-members-past-range",
        ),
        pytest.param(
            "month-alias",
            {"members": {"in_": [1, 999999999999999999999]}},
            "members",
            id="month-members-one-past-range",
        ),
        pytest.param(
            "month-alias",
            {"array_members": {"in_": [999999999999999999999]}},
            "array_members",
            id="month-array-members-past-range",
        ),
        pytest.param(
            "month-alias",
            {"array_members": {"in_": [1, 999999999999999999999]}},
            "array_members",
            id="month-array-members-one-past-range",
        ),
    ],
)
def test_expression_alias_bind_asks_refuse_what_the_shipped_predicate_cannot_bind(
    transport: str,
    source_kind: str,
    where: JSONObject,
    invalid_field: str,
) -> None:
    """A value the alias's actual predicate cannot bind is ``FILTER_INVALID`` on its own key."""
    payload = _post_over_expression_alias(transport, source_kind, where)

    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {
                invalid_field: [
                    {"message": "Enter a value the database can represent.", "code": "invalid"},
                ],
            },
        },
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "source_kind",
        "query_string",
        "invalid_field",
        "ordinary_error",
        "labels",
    ),
    [
        (
            "year",
            "p-after=99999&p-label=kept&p-bad_number=abc",
            "after",
            True,
            ["kept"],
        ),
        (
            "year",
            "p-at=99999&p-label=kept",
            "at",
            False,
            ["kept"],
        ),
        (
            "year",
            "p-span_0=2000&p-span_1=99999&p-label=kept",
            "span",
            False,
            ["kept"],
        ),
        (
            "year",
            "p-span_0=99999&p-label=kept",
            "span",
            False,
            ["kept"],
        ),
        (
            "year",
            "p-span_1=99999&p-label=kept",
            "span",
            False,
            ["kept"],
        ),
        (
            "iso",
            "p-span_0=2000&p-span_1=99999&p-label=kept",
            "span",
            False,
            ["kept"],
        ),
        (
            "year",
            "p-native_span=2000,99999&p-label=kept",
            None,
            False,
            ["kept"],
        ),
        (
            "year",
            "p-members=2026,99999&p-label=kept",
            None,
            False,
            ["kept"],
        ),
        (
            "month",
            "p-span_0=0&p-span_1=99999&p-label=kept",
            None,
            False,
            ["kept"],
        ),
        (
            "month",
            "p-members=999999999999999999999&p-label=kept",
            "members",
            False,
            ["kept"],
        ),
        (
            "month",
            "p-members=1,999999999999999999999&p-label=kept",
            "members",
            False,
            ["kept"],
        ),
        (
            "month",
            "p-array_members=999999999999999999999&p-label=kept",
            "array_members",
            False,
            ["kept"],
        ),
        (
            "month",
            "p-array_members=1,999999999999999999999&p-label=kept",
            "array_members",
            False,
            ["kept"],
        ),
        (
            "month",
            "p-array_members=1&p-label=kept",
            None,
            False,
            ["kept"],
        ),
        (
            "month",
            "p-native_members=999999999999999999999&p-label=kept",
            "native_members",
            False,
            ["kept"],
        ),
        (
            "integer",
            "p-members=999999999999999999999&p-label=kept",
            None,
            False,
            [],
        ),
        (
            "count",
            "p-members=999999999999999999999&p-label=kept",
            None,
            False,
            [],
        ),
    ],
)
def test_raw_expression_alias_bind_errors_preserve_good_siblings(
    source_kind: str,
    query_string: str,
    invalid_field: str | None,
    *,
    ordinary_error: bool,
    labels: list[str],
) -> None:
    cleaned_specimen("kept", kept=True)

    class NativeNumberRange(BaseRangeFilter, NumberFilter):
        """django-filter's CSV range keeps its one native numeric predicate."""

    class NativeNumberIn(BaseInFilter, NumberFilter):
        """django-filter's CSV membership binds each numeric transform member."""

    class AliasSet(FilterSet):
        after = NumberFilter(field_name="stamp_value", lookup_expr="gte")
        at = NumberFilter(field_name="stamp_value", lookup_expr="exact")
        span = RangeFilter(field_name="stamp_value", lookup_expr="range")
        native_span = NativeNumberRange(field_name="stamp_value", lookup_expr="range")
        native_members = NativeNumberIn(field_name="stamp_value", lookup_expr="in")
        members = ListFilter(field_name="stamp_value", lookup_expr="in")
        array_members = ArrayFilter(field_name="stamp_value", lookup_expr="in")
        label = CharFilter(field_name="label")
        bad_number = NumberFilter(field_name="signed_big")

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = []

    @strawberry.type
    class Query:
        def _answer(self) -> dict[str, object]:
            rows = scalar_models.ScalarSpecimen.objects.order_by("label")
            expression = (
                ExtractYear("occurred_on")
                if source_kind == "year"
                else ExtractIsoYear("occurred_on")
                if source_kind == "iso"
                else ExtractMonth("occurred_on")
                if source_kind == "month"
                else django_models.Count("children")
                if source_kind == "count"
                else django_models.F("signed_big")
            )
            instance = AliasSet(
                data=QueryDict(query_string),
                queryset=rows.alias(stamp_value=expression),
                prefix="p",
            )
            errors = require_instance(instance.errors, ErrorDict).get_json_data()
            valid = instance.is_valid()
            return {
                "errors": errors,
                "valid": valid,
                "labels": list(instance.qs.values_list("label", flat=True)),
            }

        answer: dict[str, object] = strawberry.field(
            resolver=_answer,
            graphql_type=strawberry.scalars.JSON,
        )

    finalize_django_types()
    schema = DjangoSchema(
        query=Query,
        config=strawberry_config(),
        error_policy={"enabled": False},
    )
    with _MOUNT.serving(schema):
        payload = graphql_payload("query { answer }", url="/graphql-apply-arguments/")
    errors: JSONObject = {}
    if invalid_field is not None:
        errors[invalid_field] = [
            {"message": "Enter a value the database can represent.", "code": "invalid"},
        ]
    if ordinary_error:
        errors["bad_number"] = [{"message": "Enter a number.", "code": "invalid"}]
    assert payload == {
        "data": {
            "answer": {"errors": errors, "valid": not errors, "labels": labels},
        },
    }, payload


def _post_over_scoped_integer_expression(
    transport: str,
    source_kind: str,
    where: JSONObject,
    record_compiled_sql: RecordCompiledSql,
) -> tuple[JSONObject, list[str]]:
    """Post ``where`` past a partner hop whose type aliases ``stamp_value``; return payload and SQL.

    Asserts the target type's ``get_queryset`` ran once, on the default alias.
    """
    child = cleaned_specimen("child", kept=True)
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    class ScopedSet(FilterSet):
        after = NumberFilter(field_name="partner__stamp_value", lookup_expr="gte")
        span = RangeFilter(field_name="partner__stamp_value", lookup_expr="range")
        members = ListFilter(field_name="partner__stamp_value", lookup_expr="in")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []

    def annotated(cls: type[object], rows: QuerySet[Model], info: object) -> QuerySet[Model]:
        del cls, info
        calls.append(rows.db)
        expression = (
            ExtractYear("occurred_on")
            if source_kind == "year"
            else ExtractMonth("occurred_on")
            if source_kind == "month"
            else django_models.F("signed_big")
        )
        return rows.alias(stamp_value=expression)

    target = make_django_type(
        "ScopedIntegerExpressionTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated)},
    )
    schema = _schema(
        ScopedSet,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    recorded = record_compiled_sql()
    payload = _post(schema, where, transport=transport, selection="label")
    assert calls == ["default"]
    return payload, recorded


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("source_kind", "where", "labels"),
    [
        pytest.param(
            "year",
            {"span": {"start": 2000, "end": 2026}},
            ["of-child"],
            id="year-span",
        ),
        pytest.param("month", {"members": {"in_": [1]}}, ["of-child"], id="month-members"),
        pytest.param(
            "integer",
            {"span": {"start": 0, "end": 999999999999999999999}},
            ["of-child"],
            id="integer-span-end-past-range",
        ),
        pytest.param(
            "integer",
            {"span": {"start": 999999999999999999999, "end": 999999999999999999999}},
            [],
            id="integer-span-past-range",
        ),
    ],
)
def test_scoped_integer_expression_uses_its_actual_source_for_bind_and_range(
    transport: str,
    source_kind: str,
    where: JSONObject,
    labels: list[str],
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A value a scoped hop's aliased expression binds filters through the target type's alias.

    The values it cannot bind are refused in
    ``test_scoped_integer_expression_refuses_what_its_actual_source_cannot_bind``.
    """
    payload, _ = _post_over_scoped_integer_expression(
        transport,
        source_kind,
        where,
        record_compiled_sql,
    )

    assert payload == {"data": {"rows": [{"label": label} for label in labels]}}, payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("source_kind", "where", "invalid_field"),
    [
        pytest.param("year", {"after": {"gte": 99999}}, "after", id="year-gte"),
        pytest.param("year", {"span": {"start": 2000, "end": 99999}}, "span", id="year-span-end"),
        pytest.param("year", {"span": {"end": 99999}}, "span", id="year-span-end-only"),
        pytest.param(
            "month",
            {"members": {"in_": [999999999999999999999]}},
            "members",
            id="month-members-past-range",
        ),
    ],
)
def test_scoped_integer_expression_refuses_what_its_actual_source_cannot_bind(
    transport: str,
    source_kind: str,
    where: JSONObject,
    invalid_field: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A value a scoped hop's aliased expression cannot bind is refused before any table is read."""
    payload, recorded = _post_over_scoped_integer_expression(
        transport,
        source_kind,
        where,
        record_compiled_sql,
    )

    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {
                invalid_field: [
                    {"message": "Enter a value the database can represent.", "code": "invalid"},
                ],
            },
        },
    )
    assert tables_named(recorded, *app_tables()) == [], recorded


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "source_kind",
        "query_string",
        "invalid_field",
        "labels",
    ),
    [
        (
            "year",
            "p-after=99999&p-label=of-child",
            "after",
            ["of-child"],
        ),
        (
            "year",
            "p-span_0=2000&p-span_1=99999&p-label=of-child",
            "span",
            ["of-child"],
        ),
        (
            "year",
            "p-span_1=99999&p-label=of-child",
            "span",
            ["of-child"],
        ),
        (
            "year",
            "p-native_span=2000,99999&p-label=of-child",
            None,
            ["of-child"],
        ),
        (
            "month",
            "p-members=999999999999999999999&p-label=of-child",
            "members",
            ["of-child"],
        ),
        (
            "month",
            "p-array_members=999999999999999999999&p-label=of-child",
            "array_members",
            ["of-child"],
        ),
        (
            "month",
            "p-native_members=999999999999999999999&p-label=of-child",
            "native_members",
            ["of-child"],
        ),
        (
            "month",
            "p-members=1&p-label=of-child",
            None,
            ["of-child"],
        ),
        (
            "integer",
            "p-span_0=0&p-span_1=999999999999999999999&p-label=of-child",
            None,
            ["of-child"],
        ),
        (
            "integer",
            "p-span_0=999999999999999999999&p-span_1=999999999999999999999&p-label=of-child",
            None,
            [],
        ),
        (
            "integer",
            "p-members=999999999999999999999&p-label=of-child",
            None,
            [],
        ),
    ],
)
def test_raw_scoped_integer_expression_reuses_the_source_for_errors_and_qs(
    source_kind: str,
    query_string: str,
    invalid_field: str | None,
    labels: list[str],
) -> None:
    child = cleaned_specimen("child", kept=True)
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    class NativeNumberRange(BaseRangeFilter, NumberFilter):
        """Keep the shipped CSV range as one numeric predicate."""

    class NativeNumberIn(BaseInFilter, NumberFilter):
        """Keep the shipped CSV membership parser."""

    class ScopedSet(FilterSet):
        after = NumberFilter(field_name="partner__stamp_value", lookup_expr="gte")
        span = RangeFilter(field_name="partner__stamp_value", lookup_expr="range")
        native_span = NativeNumberRange(field_name="partner__stamp_value", lookup_expr="range")
        members = ListFilter(field_name="partner__stamp_value", lookup_expr="in")
        array_members = ArrayFilter(field_name="partner__stamp_value", lookup_expr="in")
        native_members = NativeNumberIn(field_name="partner__stamp_value", lookup_expr="in")
        label = CharFilter(field_name="label")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []

    def annotated(cls: type[object], rows: QuerySet[Model], info: object) -> QuerySet[Model]:
        del cls, info
        calls.append(rows.db)
        expression = (
            ExtractYear("occurred_on")
            if source_kind == "year"
            else ExtractMonth("occurred_on")
            if source_kind == "month"
            else django_models.F("signed_big")
        )
        return rows.alias(stamp_value=expression)

    target = make_django_type(
        "RawScopedIntegerExpressionTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated)},
    )

    @strawberry.type
    class Query:
        def _answer(self) -> dict[str, object]:
            rows = scalar_models.NullableScalarSpecimen.objects.order_by("label")
            instance = ScopedSet(data=QueryDict(query_string), queryset=rows, prefix="p")
            errors = require_instance(instance.errors, ErrorDict).get_json_data()
            valid = instance.is_valid()
            return {
                "errors": errors,
                "valid": valid,
                "labels": list(instance.qs.values_list("label", flat=True)),
            }

        answer: dict[str, object] = strawberry.field(
            resolver=_answer,
            graphql_type=strawberry.scalars.JSON,
        )

    finalize_django_types()
    schema = DjangoSchema(
        query=Query,
        types=(target,),
        config=strawberry_config(),
        error_policy={"enabled": False},
    )
    with _MOUNT.serving(schema):
        payload = graphql_payload("query { answer }", url="/graphql-apply-arguments/")
    errors: JSONObject = {}
    if invalid_field is not None:
        errors[invalid_field] = [
            {"message": "Enter a value the database can represent.", "code": "invalid"},
        ]
    assert payload == {
        "data": {
            "answer": {"errors": errors, "valid": not errors, "labels": labels},
        },
    }, payload
    assert calls == ["default"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("family", ["package-list", "native-csv"])
def test_registered_integer_transform_with_same_output_field_asks_its_member_bind(
    transport: str,
    family: str,
) -> None:
    cleaned_specimen("kept", kept=True)

    class NativeNumberIn(BaseInFilter, NumberFilter):
        """Keep django-filter's native CSV member preparation."""

    with register_lookup(django_models.BigIntegerField, Abs):

        class AbsSet(FilterSet):
            magnitude_members = (
                ListFilter(field_name="signed_big", lookup_expr="abs__in")
                if family == "package-list"
                else NativeNumberIn(field_name="signed_big", lookup_expr="abs__in")
            )

            class Meta:
                model = scalar_models.ScalarSpecimen
                fields = []

        schema = _schema(
            AbsSet,
            scalar_models.ScalarSpecimen,
            transport=transport,
            fields=("label",),
        )
        refused = _post(
            schema,
            {"magnitude_members": [999999999999999999999]},
            transport=transport,
            selection="label",
        )
        _refused(
            refused,
            "Invalid filter input",
            extensions={
                "code": "FILTER_INVALID",
                "errors": {
                    "magnitude_members": [
                        {
                            "message": "Enter a value the database can represent.",
                            "code": "invalid",
                        },
                    ],
                },
            },
        )
        accepted = _post(
            schema,
            {"magnitude_members": [7]},
            transport=transport,
            selection="label",
        )
        assert accepted == {"data": {"rows": [{"label": "kept"}]}}, accepted


def _with_annotations(rows: QuerySet[Model]) -> QuerySet[Model]:
    """The duration since the parent's stamp and the count of children, as a resolver adds them."""
    return rows.annotate(
        lag=django_models.ExpressionWrapper(
            django_models.F("occurred_at") - django_models.F("parent__occurred_at"),
            output_field=django_models.DurationField(),
        ),
        kids=django_models.Count("children"),
    )


def _post_over_queryset_annotations(transport: str, where: JSONObject) -> JSONObject:
    """Post ``where`` to ``_AnnotationCriteriaSet`` over rows the resolver annotates."""
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    schema = _schema(
        _AnnotationCriteriaSet,
        scalar_models.ScalarSpecimen,
        transport=transport,
        fields=("label",),
        annotated=_with_annotations,
    )
    return _post(schema, where, transport=transport, selection="label")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("where", "labels"),
    [
        pytest.param({"lag_among": {"in_": ["1 00:00:00"]}}, ["child"], id="duration-member"),
        pytest.param(
            {"lag_span": {"start": "12:00:00", "end": "2 00:00:00"}},
            ["child"],
            id="duration-range",
        ),
        pytest.param({"kids_among": {"in_": ["1", "1.5", str(2**63)]}}, ["kept"], id="integer"),
        pytest.param(
            {"kids_span": {"start": str(-(2**63) - 1), "end": "0"}},
            ["child"],
            id="integer-range-below-the-column",
        ),
    ],
)
def test_a_criterion_over_a_queryset_annotation_is_cleaned_as_the_annotation_compares(
    transport: str,
    where: JSONObject,
    labels: list[str],
) -> None:
    """``apply_sync`` and ``apply_async`` clean a value over an annotation as its output field.

    ``lag`` is a ``DurationField`` expression and ``kids`` a ``Count`` the resolver adds to
    the queryset it hands the set: a duration member compares as one, an integer member
    naming no row drops, and a range bound past the column widens, on either executor.
    The values it cannot clean are refused in
    ``test_a_criterion_over_a_queryset_annotation_refuses_what_the_annotation_cannot_clean``.
    """
    payload = _post_over_queryset_annotations(transport, where)

    assert payload == _labels(*labels), payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("where", "errors"),
    [
        pytest.param(
            {"lag_among": {"in_": ["abc"]}},
            {"lag_among": [{"message": "Enter a valid duration.", "code": "invalid"}]},
            id="duration-junk",
        ),
        pytest.param(
            {"lag_span": {"end": "1000000000 00:00:00"}},
            {
                "lag_span": [
                    {
                        "message": "The number of days must be between -999999999 and 999999999.",
                        "code": "overflow",
                    },
                ],
            },
            id="duration-past-timedelta",
        ),
        pytest.param(
            {"kids_span": {"start": "abc"}},
            {"kids_span": [{"message": "Enter a number.", "code": "invalid"}]},
            id="integer-junk",
        ),
    ],
)
def test_a_criterion_over_a_queryset_annotation_refuses_what_the_annotation_cannot_clean(
    transport: str,
    where: JSONObject,
    errors: JSONObject,
) -> None:
    """Junk, or a duration past ``timedelta``, over an annotation is ``FILTER_INVALID`` on its key."""
    payload = _post_over_queryset_annotations(transport, where)

    assert payload == _filter_invalid(errors), payload


class _PartnerAnnotationCriteriaSet(FilterSet):
    partner = RelatedFilter(_AnnotationCriteriaSet, field_name="partner")

    class Meta:
        model = scalar_models.NullableScalarSpecimen
        fields = []


class _DurationMembersFromScopedTarget(BaseInFilter, DurationFilter):
    """An ordinary django-filter CSV class whose own field cleans duration members."""


class _UndeclaredAnnotationCriteriaSet(FilterSet):
    lag_among = _DurationMembersFromScopedTarget(field_name="partner__lag", lookup_expr="in")

    class Meta:
        model = scalar_models.NullableScalarSpecimen
        fields = []


class _CustomizedAnnotationCriteriaSet(_AnnotationCriteriaSet):
    """A child whose per-request constructor owns its member validator."""

    constructor_calls: ClassVar[list[str]] = []
    inner_installations: ClassVar[list[str]] = []
    outer_installations: ClassVar[list[str]] = []

    def __init__(
        self,
        data: Mapping[str, object] | None = None,
        queryset: QuerySet[Model] | None = None,
        *,
        request: HttpRequest | None = None,
        prefix: str | None = None,
    ) -> None:
        super().__init__(data, queryset, request=request, prefix=prefix)
        rows = self.queryset
        assert rows is not None
        cloned = rows.all()
        self.queryset = cloned
        type(self).constructor_calls.append(cloned.db)
        field = self.filters["lag_among"].field
        element = read_attr(field, "element_field", None)
        if isinstance(element, FormField):
            element.validators.append(_reject_one_day)
            type(self).inner_installations.append(cloned.db)
        else:
            # Sync flat preparation follows permission checks, so constructor-time
            # base rows cannot yet supply the annotation's inner field.
            field.validators.append(_reject_one_day_list)
            type(self).outer_installations.append(cloned.db)


def _reject_one_day(value: object) -> None:
    """A real form validator that proves the child field owns flat cleaning."""
    if value == datetime.timedelta(days=1):
        raise ValidationError("One day is reserved.", code="reserved")


def _reject_one_day_list(value: object) -> None:
    if value == [datetime.timedelta(days=1)]:
        raise ValidationError("One day is reserved.", code="reserved")


class _CustomizedPartnerAnnotationCriteriaSet(FilterSet):
    partner = RelatedFilter(_CustomizedAnnotationCriteriaSet, field_name="partner")

    class Meta:
        model = scalar_models.NullableScalarSpecimen
        fields = []


class _AliasDurationWidget(TextInput):
    """Read a consumer's form spelling before the annotation member cleaner runs."""

    @override
    def value_from_datadict(
        self,
        data: Mapping[str, object],
        files: object,
        name: str,
    ) -> object:
        del files
        value = data.get(name)
        if value == ["one-day"]:
            return ["1 00:00:00"]
        if value == ["two-days"]:
            return ["2 00:00:00"]
        return value


class _WholeDurationField(FormField):
    """A consumer field whose complete clean owns duration member interpretation."""

    @override
    def clean(self, value: object) -> object:
        cleaned = object_result(super().clean, value)
        if cleaned == ["one-day"]:
            return [datetime.timedelta(days=1)]
        if cleaned == ["two-days"]:
            return [datetime.timedelta(days=2)]
        raise ValidationError("Use one-day or two-days.", code="whole_duration")


class _WholeDurationListFilter(ListFilter):
    field_class = _WholeDurationField


class _WholeDurationChildSet(FilterSet):
    lag_among = _WholeDurationListFilter(field_name="lag", lookup_expr="in")

    class Meta:
        model = scalar_models.ScalarSpecimen
        fields = []


class _WholeDurationParentSet(FilterSet):
    partner = RelatedFilter(_WholeDurationChildSet, field_name="partner")

    class Meta:
        model = scalar_models.NullableScalarSpecimen
        fields = []


def _post_whole_duration_member(member: str) -> JSONObject:
    """Post ``member`` to ``_WholeDurationParentSet``'s consumer field over a child annotation."""
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    target = make_django_type(
        "WholeDurationTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(_annotating_target)},
    )
    schema = _schema(
        _WholeDurationParentSet,
        scalar_models.NullableScalarSpecimen,
        transport="async",
        fields=("label",),
        targets=(target,),
    )
    return _post(
        schema,
        {"partner__lag_among": {"in_": [member]}},
        transport="async",
        selection="label",
    )


@pytest.mark.django_db(transaction=True)
def test_a_whole_consumer_field_keeps_its_clean_over_a_child_annotation() -> None:
    """A consumer field's own clean admits a member it accepts over a child annotation.

    Its refusal is ``test_a_whole_consumer_field_refuses_by_its_clean_over_a_child_annotation``.
    """
    payload = _post_whole_duration_member("one-day")

    assert payload == {"data": {"rows": [{"label": "of-child"}]}}, payload


@pytest.mark.django_db(transaction=True)
def test_a_whole_consumer_field_refuses_by_its_clean_over_a_child_annotation() -> None:
    """A consumer field's own clean refuses a member over a child annotation with its own error."""
    payload = _post_whole_duration_member("not-a-day")

    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {
                "partner__lag_among": [
                    {"message": "Use one-day or two-days.", "code": "whole_duration"},
                ],
            },
        },
    )


class _GenericOutputChildSet(FilterSet):
    opaque_among = ListFilter(field_name="opaque", lookup_expr="in")
    opaque_span = RangeFilter(field_name="opaque", lookup_expr="range")

    class Meta:
        model = scalar_models.ScalarSpecimen
        fields = []


class _GenericOutputParentSet(FilterSet):
    partner = RelatedFilter(_GenericOutputChildSet, field_name="partner")

    class Meta:
        model = scalar_models.NullableScalarSpecimen
        fields = []


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("where", "labels"),
    [
        pytest.param(
            {"partner__opaque_among": {"in_": ["kept"]}},
            ["of-child"],
            id="generic-output-list-match",
        ),
        pytest.param(
            {"partner__opaque_among": {"in_": ["missing"]}},
            [],
            id="generic-output-list-miss",
        ),
        pytest.param(
            {"partner__opaque_span": {"start": "kept", "end": "kept"}},
            ["of-child"],
            id="generic-output-range-match",
        ),
        pytest.param(
            {"partner__opaque_span": {"start": "missing", "end": "z"}},
            [],
            id="generic-output-range-miss",
        ),
    ],
)
def test_a_target_output_without_a_django_filter_comparison_field_keeps_its_outer_value(
    where: JSONObject,
    labels: list[str],
) -> None:
    child = cleaned_specimen("child", kept=True)
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)

    def generic_target(cls: type[object], rows: QuerySet[Model], info: object) -> QuerySet[Model]:
        del cls, info
        return rows.annotate(
            opaque=django_models.Value("kept", output_field=django_models.Field()),
        )

    target = make_django_type(
        "GenericOutputTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(generic_target)},
    )
    schema = _schema(
        _GenericOutputParentSet,
        scalar_models.NullableScalarSpecimen,
        transport="async",
        fields=("label",),
        targets=(target,),
    )
    payload = _post(schema, where, transport="async", selection="label")
    assert payload == {"data": {"rows": [{"label": label} for label in labels]}}, payload


def _reject_parent_one_day(value: object) -> None:
    if value == [datetime.timedelta(days=1)]:
        raise ValidationError("Parent reserved one day.", code="parent_reserved")


class _ParentEditedAnnotationCriteriaSet(_PartnerAnnotationCriteriaSet):
    """The rebound field's outer validator and widget belong to the parent copy."""

    def __init__(
        self,
        data: Mapping[str, object] | None = None,
        queryset: QuerySet[Model] | None = None,
        *,
        request: HttpRequest | None = None,
        prefix: str | None = None,
    ) -> None:
        super().__init__(data, queryset, request=request, prefix=prefix)
        field = self.filters["partner__lag_among"].field
        field.validators.append(_reject_parent_one_day)
        field.widget = _AliasDurationWidget()


def _post_parent_rebound_member(transport: str, member: str) -> JSONObject:
    """Post ``member`` to the parent-rebound ``partner__lag_among`` over a child annotation."""
    kept = cleaned_specimen("kept", kept=True)
    for days in (1, 2):
        child = cleaned_specimen(f"child-{days}", kept=True)
        child.parent = kept
        child.occurred_at = kept.occurred_at + datetime.timedelta(days=days)
        child.save(update_fields=["parent", "occurred_at"])
        scalar_models.NullableScalarSpecimen.objects.create(
            label=f"of-{['one', 'two'][days - 1]}-day{'s' if days == 2 else ''}",
            partner=child,
        )
    target = make_django_type(
        "ParentEditedAnnotationTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(_annotating_target)},
    )
    schema = _schema(
        _ParentEditedAnnotationCriteriaSet,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    return _post(
        schema,
        {"partner__lag_among": {"in_": [member]}},
        transport=transport,
        selection="label",
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_parent_rebound_field_keeps_its_widget_and_outer_validator_with_annotation_cleaning(
    transport: str,
) -> None:
    """The parent-rebound field's widget and outer validator refuse a member it reserves.

    The member its widget admits filters in
    ``test_parent_rebound_field_filters_a_member_its_widget_admits_with_annotation_cleaning``.
    """
    payload = _post_parent_rebound_member(transport, "one-day")

    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {
                "partner__lag_among": [
                    {"message": "Parent reserved one day.", "code": "parent_reserved"},
                ],
            },
        },
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_parent_rebound_field_filters_a_member_its_widget_admits_with_annotation_cleaning(
    transport: str,
) -> None:
    """A member the parent-rebound widget admits is cleaned over the child annotation and filters."""
    payload = _post_parent_rebound_member(transport, "two-days")

    assert payload == {"data": {"rows": [{"label": "of-two-days"}]}}, payload


class _ReadOmittedProjectedCriteriaSet(_AnnotationCriteriaSet):
    named = CharFilter(method="filter_named")

    def filter_named(
        self,
        queryset: QuerySet[Model],
        name: str,
        value: str,
    ) -> QuerySet[Model]:
        del name
        return queryset.filter(label=value)


class _ReadingOmittedProjectedSet(FilterSet):
    partner = RelatedFilter(_ReadOmittedProjectedCriteriaSet, field_name="partner")

    class Meta:
        model = scalar_models.NullableScalarSpecimen
        fields = {"label": ["exact"]}

    def __init__(
        self,
        data: Mapping[str, object] | None = None,
        queryset: QuerySet[Model] | None = None,
        *,
        request: HttpRequest | None = None,
        prefix: str | None = None,
    ) -> None:
        super().__init__(data, queryset, request=request, prefix=prefix)
        widget = read_attr(self.filters["partner__named"].field, "widget")
        assert isinstance(widget, Widget)
        widget.attrs["data-inspected"] = "yes"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    "where",
    [
        pytest.param({"label": {"exact": "of-child"}}, id="omitted"),
        pytest.param(
            {"label": {"exact": "of-child"}, "partner__named": None},
            id="null",
        ),
        pytest.param(
            {"label": {"exact": "of-child"}, "partner__lag_span": {"start": None, "end": None}},
            id="empty-range",
        ),
    ],
)
def test_reading_an_omitted_projected_field_does_not_derive_its_target(
    transport: str,
    where: JSONObject,
) -> None:
    child = cleaned_specimen("child", kept=True)
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    async def async_target(
        cls: type[object],
        rows: QuerySet[Model],
        info: object,
    ) -> QuerySet[Model]:
        del cls, info
        calls.append(rows.db)
        return rows

    def sync_target(cls: type[object], rows: QuerySet[Model], info: object) -> QuerySet[Model]:
        del cls, info
        calls.append(rows.db)
        return rows

    target = make_django_type(
        "UnreadProjectedTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={
            "get_queryset": classmethod(async_target if transport == "async" else sync_target),
        },
    )
    schema = _schema(
        _ReadingOmittedProjectedSet,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    assert calls == []
    assert _post(schema, where, transport=transport, selection="label") == {
        "data": {"rows": [{"label": "of-child"}]},
    }
    assert calls == []


@pytest.mark.django_db(transaction=True)
def test_reading_a_projected_field_reuses_the_active_siblings_awaited_annotation() -> None:
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    annotated_async = _async_annotating_hook(calls)

    target = make_django_type(
        "ReadThenAnnotatedTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_async)},
    )
    schema = _schema(
        _ReadingOmittedProjectedSet,
        scalar_models.NullableScalarSpecimen,
        transport="async",
        fields=("label",),
        targets=(target,),
    )
    assert calls == []
    payload = _post(
        schema,
        {"partner__lag_among": {"in_": ["1 00:00:00"]}},
        transport="async",
        selection="label",
    )
    assert payload == {"data": {"rows": [{"label": "of-child"}]}}, payload
    assert calls == ["default"]


def _annotating_target(cls: type[object], rows: QuerySet[Model], info: object) -> QuerySet[Model]:
    """A target type's ``get_queryset`` adding the annotations its branch's filters name."""
    del cls, info
    return _with_annotations(rows)


def _annotating_hook(
    log: list[str],
    entry: str | None = None,
) -> Callable[[type[object], QuerySet[Model], object], QuerySet[Model]]:
    """``_annotating_target`` logging ``entry`` to ``log`` first, the rows' alias when ``None``."""

    def hook(cls: type[object], rows: QuerySet[Model], info: object) -> QuerySet[Model]:
        log.append(rows.db if entry is None else entry)
        return _annotating_target(cls, rows, info)

    return hook


def _async_annotating_hook(
    log: list[str],
    entry: str | None = None,
) -> Callable[[type[object], QuerySet[Model], object], Awaitable[QuerySet[Model]]]:
    """The ``async def`` form of ``_annotating_hook``."""

    async def hook(cls: type[object], rows: QuerySet[Model], info: object) -> QuerySet[Model]:
        log.append(rows.db if entry is None else entry)
        return _annotating_target(cls, rows, info)

    return hook


def _recording_form(events: list[str]) -> type[Form]:
    """A filter form whose ``clean()`` logs ``"form.clean"`` to ``events`` first."""

    class RecordingForm(Form):
        @override
        def clean(self) -> dict[str, object] | None:
            events.append("form.clean")
            return super().clean()

    return RecordingForm


def _post_over_partner_annotations(transport: str, where: JSONObject) -> JSONObject:
    """Post ``where`` to ``_PartnerAnnotationCriteriaSet`` through an annotating target type."""
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-kept", partner=kept)
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    target = make_django_type(
        "AnnotatedPartnerTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(_annotating_target)},
    )
    schema = _schema(
        _PartnerAnnotationCriteriaSet,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    return _post(schema, where, transport=transport, selection="label")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("where", "labels"),
    [
        pytest.param(
            {"partner": {"lag_among": {"in_": ["1 00:00:00"]}}},
            ["of-child"],
            id="duration-member",
        ),
        pytest.param(
            {"partner__lag_among": {"in_": ["1 00:00:00"]}},
            ["of-child"],
            id="flat-duration-member",
        ),
        pytest.param(
            {"partner__lag_span": {"start": "12:00:00", "end": "2 00:00:00"}},
            ["of-child"],
            id="flat-duration-range",
        ),
        pytest.param(
            {"partner__kids_among": {"in_": ["1", "1.5", str(2**63)]}},
            ["of-kept"],
            id="flat-integer-members",
        ),
        pytest.param(
            {"partner": {"kids_span": {"start": "1", "end": str(2**63)}}},
            ["of-kept"],
            id="integer-range-past-the-column",
        ),
        pytest.param(
            {"partner__kids_span": {"start": "1", "end": str(2**63)}},
            ["of-kept"],
            id="flat-integer-range-past-the-column",
        ),
    ],
)
def test_a_branch_criterion_over_its_target_types_annotation_is_cleaned_as_it_compares(
    transport: str,
    where: JSONObject,
    labels: list[str],
) -> None:
    """A ``RelatedFilter`` branch reads the annotations its target type's ``get_queryset`` adds.

    The branch's set is handed the target type's rows, which carry ``lag`` and ``kids``, so a
    member or bound over either is cleaned and compared as the annotation's output field.
    Junk is refused in
    ``test_a_branch_criterion_over_its_target_types_annotation_refuses_what_it_cannot_clean``.
    """
    payload = _post_over_partner_annotations(transport, where)

    assert payload == _labels(*labels), payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    "where",
    [
        pytest.param({"partner": {"lag_among": {"in_": ["abc"]}}}, id="duration-junk"),
        pytest.param({"partner__lag_among": {"in_": ["abc"]}}, id="flat-duration-junk"),
    ],
)
def test_a_branch_criterion_over_its_target_types_annotation_refuses_what_it_cannot_clean(
    transport: str,
    where: JSONObject,
) -> None:
    """Junk over a branch target type's duration annotation is ``FILTER_INVALID`` on its flat key."""
    payload = _post_over_partner_annotations(transport, where)

    assert payload == _filter_invalid(
        {"partner__lag_among": [{"message": "Enter a valid duration.", "code": "invalid"}]},
    ), payload


def _with_own_lag(rows: QuerySet[Model]) -> QuerySet[Model]:
    """Handed rows annotating their own ``lag``, the name the partner's type annotates."""
    return rows.annotate(
        lag=django_models.ExpressionWrapper(
            django_models.F("occurred_at") - django_models.F("occurred_at"),
            output_field=django_models.DurationField(),
        ),
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("filterset", "where"),
    [
        pytest.param(
            _UndeclaredAnnotationCriteriaSet,
            {"lag_among": {"in_": ["1 00:00:00"]}},
            id="undeclared",
        ),
        pytest.param(
            _PartnerAnnotationCriteriaSet,
            {"partner__lag_among": {"in_": ["1 00:00:00"]}},
            id="flat-copy",
        ),
        pytest.param(
            _PartnerAnnotationCriteriaSet,
            {"partner": {"lag_among": {"in_": ["1 00:00:00"]}}},
            id="nested-twin",
        ),
    ],
)
def test_a_name_past_a_hop_is_the_hop_rows_annotation_when_the_handed_rows_annotate_it_too(
    transport: str,
    filterset: type[FilterSet],
    where: JSONObject,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """``partner__lag`` reads the partner type's ``lag``, never the handed rows' own ``lag``.

    The handed ``NullableScalarSpecimen`` rows annotate a ``lag`` of their own; a name past
    the ``partner`` hop is a name of the rows that hop reaches, so the undeclared leaf and the
    flat copy of the declared child answer the nested twin's rows, in one statement.
    """
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-kept", partner=kept)
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    target = make_django_type(
        "OwnLagPartnerTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(_annotating_target)},
    )
    schema = _schema(
        filterset,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
        annotated=_with_own_lag,
    )
    recorded = record_compiled_sql()
    payload = _post(schema, where, transport=transport, selection="label")
    assert payload == {"data": {"rows": [{"label": "of-child"}]}}, payload
    assert table_reads(recorded, *_SPECIMEN_TABLES) == {
        "scalars_nullablescalarspecimen": 1,
        "scalars_scalarspecimen": 0,
    }, recorded


def _doubling_target(cls: type[object], rows: QuerySet[Model], info: object) -> QuerySet[Model]:
    """A parent type's ``get_queryset`` annotating ``twice``, double the parent's integer."""
    del cls, info
    return rows.annotate(twice=django_models.F("signed_big") * 2)


def _tripling(rows: QuerySet[Model]) -> QuerySet[Model]:
    """Handed rows annotating a ``twice`` of their own, triple their own integer."""
    return rows.annotate(twice=django_models.F("signed_big") * 3)


class _ParentTwiceSet(FilterSet):
    twice_at = NumberFilter(field_name="parent__twice")
    twice_below = NumberFilter(field_name="parent__twice", lookup_expr="lt")
    twice_among = ListFilter(field_name="parent__twice", lookup_expr="in")

    class Meta:
        model = scalar_models.ScalarSpecimen
        fields = []


class _LateParentTwiceSet(_ParentTwiceSet):
    """``_ParentTwiceSet`` whose own ``filter_queryset`` annotates the rows' ``twice``."""

    @override
    def filter_queryset(self, queryset: QuerySet[Model]) -> QuerySet[Model]:
        return super().filter_queryset(_tripling(queryset))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("late", [False, True], ids=["handed", "filter-queryset"])
@pytest.mark.parametrize(
    ("where", "labels"),
    [
        pytest.param({"twice_at": {"exact": 14}}, ["kept-child"], id="number"),
        pytest.param({"twice_among": {"in_": ["14", "21"]}}, ["kept-child"], id="members"),
        pytest.param(
            {"twice_below": {"lt": str(2**63)}},
            ["kept-child", "gone-child"],
            id="past-range",
        ),
    ],
)
def test_a_self_relation_hop_reads_its_types_annotation_beside_the_rows_own(
    transport: str,
    where: JSONObject,
    labels: list[str],
    record_compiled_sql: RecordCompiledSql,
    *,
    late: bool,
) -> None:
    """``parent__twice`` over a self relation reads the parent type's ``twice``.

    The specimen type's ``get_queryset`` doubles ``signed_big`` as ``twice``; the rows the set
    filters triple it under the same name, handed or added by the set's ``filter_queryset``.
    The parent's ``twice`` answers (``14`` for the kept parent, never the child's own ``21``),
    a bound past any integer is held past the column's range, and one statement runs.
    """
    kept = cleaned_specimen("kept", kept=True)
    gone = cleaned_specimen("gone", kept=False)
    for label, parent in (("kept-child", kept), ("gone-child", gone)):
        child = cleaned_specimen(label, kept=True)
        child.parent = parent
        child.save(update_fields=["parent"])
    target = make_django_type(
        "DoublingSpecimenTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        meta_extra={"primary": True},
        namespace_extra={"get_queryset": classmethod(_doubling_target)},
    )
    schema = _schema(
        _LateParentTwiceSet if late else _ParentTwiceSet,
        scalar_models.ScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
        annotated=None if late else _tripling,
    )
    recorded = record_compiled_sql()
    payload = _post(schema, where, transport=transport, selection="label")
    assert payload == {"data": {"rows": [{"label": label} for label in labels]}}, payload
    assert table_reads(recorded, *_SPECIMEN_TABLES) == {
        "scalars_nullablescalarspecimen": 0,
        "scalars_scalarspecimen": 1,
    }, recorded


def _keyed_target(cls: type[object], rows: QuerySet[Model], info: object) -> QuerySet[Model]:
    """A parent type's ``get_queryset`` naming its key ``a``."""
    del cls, info
    return rows.annotate(a=django_models.F("pk"))


class _ParentKeySet(FilterSet):
    a_among = ListFilter(field_name="parent__a", lookup_expr="in")

    class Meta:
        model = scalar_models.ScalarSpecimen
        fields = []


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_member_past_a_hop_is_cleaned_as_the_hop_column_not_the_rows_own_column(
    transport: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """``parent__a`` cleans a member as the parent type's ``a``, an integer key.

    The rows the set filters name their text ``label`` ``a``: a text member would clean as
    that column and match nothing, but past the hop ``a`` is the parent's key, so ``"abc"`` is
    ``FILTER_INVALID`` before any statement.
    """
    parent = cleaned_specimen("parent", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = parent
    child.save(update_fields=["parent"])
    target = make_django_type(
        "KeyedSpecimenTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        meta_extra={"primary": True},
        namespace_extra={"get_queryset": classmethod(_keyed_target)},
    )
    schema = _schema(
        _ParentKeySet,
        scalar_models.ScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
        annotated=lambda rows: rows.annotate(a=django_models.F("label")),
    )
    recorded = record_compiled_sql()
    _refused(
        _post(schema, {"a_among": {"in_": ["abc"]}}, transport=transport, selection="label"),
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {"a_among": [{"message": "Enter a number.", "code": "invalid"}]},
        },
    )
    assert tables_named(recorded, *app_tables()) == [], recorded
    accepted = _post(
        schema,
        {"a_among": {"in_": [str(saved_pk(parent))]}},
        transport=transport,
        selection="label",
    )
    assert accepted == {"data": {"rows": [{"label": "child"}]}}, accepted


def _flat_leaf(branch: str, name: str, value: JSONObject) -> JSONObject:
    return {f"{branch}__{name}": value}


def _nested_leaf(branch: str, name: str, value: JSONObject) -> JSONObject:
    return {branch: {name: value}}


def _to_many_leaf(branch: str, name: str, value: JSONObject) -> JSONObject:
    return {branch: {"some": {name: value}}}


def _logical_leaf(branch: str, name: str, value: JSONObject) -> JSONObject:
    return {"or_": [{f"{branch}__{name}": value}]}


#: The three spellings a criterion through a branch takes, each with what its ``FILTER_INVALID``
#: key carries ahead of ``<branch>__<name>``.
_BRANCH_SPELLINGS = [
    pytest.param(_flat_leaf, "", id="flat"),
    pytest.param(_nested_leaf, "", id="nested"),
    pytest.param(_logical_leaf, "or_0__", id="logical"),
]

#: The same three spellings where no refusal key is read.
_BRANCH_WHERE_SPELLINGS = [
    pytest.param(_flat_leaf, id="flat"),
    pytest.param(_nested_leaf, id="nested"),
    pytest.param(_logical_leaf, id="logical"),
]

_HUGE_DURATION = "999999999 00:00:00"


def _child_annotation_bind_ask(
    filterset: type[FilterSet],
    where: JSONObject,
    transport: str,
    record_compiled_sql: RecordCompiledSql,
) -> tuple[JSONObject, list[str]]:
    """Post ``where`` through ``filterset`` over a partner whose type annotates its rows.

    Returns the payload and every statement compiled for the post.
    """
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    target = make_django_type(
        "OverflowAnnotatedPartnerTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(_annotating_target)},
    )
    schema = _schema(
        filterset,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    _CustomizedAnnotationCriteriaSet.constructor_calls.clear()
    _CustomizedAnnotationCriteriaSet.inner_installations.clear()
    _CustomizedAnnotationCriteriaSet.outer_installations.clear()
    recorded = record_compiled_sql()
    payload = _post(schema, where, transport=transport, selection="label")
    return payload, recorded


@_NATIVE_DURATIONS
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("spell", _BRANCH_WHERE_SPELLINGS)
@pytest.mark.parametrize(
    (
        "filterset",
        "name",
        "value",
        "expected",
    ),
    [
        pytest.param(
            _PartnerAnnotationCriteriaSet,
            "lag_among",
            {"in_": ["1 00:00:00", _HUGE_DURATION]},
            _labels("of-child"),
            id="plain-member",
        ),
        pytest.param(
            _PartnerAnnotationCriteriaSet,
            "lag_span",
            {"start": "1 00:00:00", "end": _HUGE_DURATION},
            _labels("of-child"),
            id="plain-range",
        ),
        pytest.param(
            _CustomizedPartnerAnnotationCriteriaSet,
            "lag_among",
            {"in_": [_HUGE_DURATION]},
            _labels(),
            id="projected-consumer-member",
        ),
        pytest.param(
            _CustomizedPartnerAnnotationCriteriaSet,
            "lag_span",
            {"start": "1 00:00:00", "end": _HUGE_DURATION},
            _labels("of-child"),
            id="projected-consumer-range",
        ),
    ],
)
def test_child_annotation_bind_ask_reads_the_actual_terminal_rows_where_durations_bind(
    transport: str,
    spell: Callable[[str, str, JSONObject], JSONObject],
    filterset: type[FilterSet],
    name: str,
    value: JSONObject,
    expected: JSONObject,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A huge member binds natively, so the terminal rows the partner annotates answer it."""
    payload, _ = _child_annotation_bind_ask(
        filterset,
        spell("partner", name, value),
        transport,
        record_compiled_sql,
    )

    assert payload == expected, payload


@_INTEGER_DURATIONS
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(("spell", "key_prefix"), _BRANCH_SPELLINGS)
@pytest.mark.parametrize(
    ("name", "value"),
    [
        pytest.param("lag_among", {"in_": ["1 00:00:00", _HUGE_DURATION]}, id="member"),
        pytest.param("lag_span", {"start": "1 00:00:00", "end": _HUGE_DURATION}, id="range"),
    ],
)
def test_child_annotation_bind_ask_refuses_an_unbindable_member_before_any_read(
    transport: str,
    spell: Callable[[str, str, JSONObject], JSONObject],
    key_prefix: str,
    name: str,
    value: JSONObject,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A member past the integer-microsecond range is ``FILTER_INVALID`` before any row read."""
    payload, recorded = _child_annotation_bind_ask(
        _PartnerAnnotationCriteriaSet,
        spell("partner", name, value),
        transport,
        record_compiled_sql,
    )

    assert payload == _filter_invalid({f"{key_prefix}partner__{name}": [_UNBINDABLE]}), payload
    assert tables_named(recorded, *app_tables()) == [], recorded


@_INTEGER_DURATIONS
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    (
        "spell",
        "key_prefix",
        "inner",
        "outer",
    ),
    [
        pytest.param(_flat_leaf, "", [], ["default"], id="flat"),
        pytest.param(_nested_leaf, "", ["default"], [], id="nested"),
        pytest.param(_logical_leaf, "or_0__", [], ["default"], id="logical"),
    ],
)
@pytest.mark.parametrize(
    ("name", "value"),
    [
        pytest.param("lag_among", {"in_": [_HUGE_DURATION]}, id="member"),
        pytest.param("lag_span", {"start": "1 00:00:00", "end": _HUGE_DURATION}, id="range"),
    ],
)
def test_projected_consumer_child_annotation_refuses_an_unbindable_member_from_one_set(
    transport: str,
    spell: Callable[[str, str, JSONObject], JSONObject],
    key_prefix: str,
    inner: list[str],
    outer: list[str],
    name: str,
    value: JSONObject,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The projected consumer child set is built once and installs its context where it reads.

    A nested branch installs it inside the child's own set; a flat or logical copy installs it
    around the parent's, and neither reads a row before the unbindable member is refused.
    """
    payload, recorded = _child_annotation_bind_ask(
        _CustomizedPartnerAnnotationCriteriaSet,
        spell("partner", name, value),
        transport,
        record_compiled_sql,
    )

    assert payload == _filter_invalid({f"{key_prefix}partner__{name}": [_UNBINDABLE]}), payload
    assert tables_named(recorded, *app_tables()) == [], recorded
    assert _CustomizedAnnotationCriteriaSet.constructor_calls == ["default"]
    assert _CustomizedAnnotationCriteriaSet.inner_installations == inner
    assert _CustomizedAnnotationCriteriaSet.outer_installations == outer


def _undeclared_scoped_target_bind_ask(
    member: str,
    transport: str,
    record_compiled_sql: RecordCompiledSql,
) -> tuple[JSONObject, list[str], list[str]]:
    """Post ``lag_among: {in_: [member]}`` over a scoped target annotating in its hook.

    Returns the payload, every statement compiled for the post and the hook's calls.
    """
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    annotated_once = _annotating_hook(calls)

    target = make_django_type(
        "UndeclaredAnnotatedPartnerTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_once)},
    )
    schema = _schema(
        _UndeclaredAnnotationCriteriaSet,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    recorded = record_compiled_sql()
    payload = _post(
        schema,
        {"lag_among": {"in_": [member]}},
        transport=transport,
        selection="label",
    )
    return payload, recorded, calls


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_undeclared_scoped_target_annotation_refuses_a_malformed_member_before_its_hook(
    transport: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A member that is no duration is refused before the target's hook or any read runs."""
    payload, recorded, calls = _undeclared_scoped_target_bind_ask(
        "not-a-duration",
        transport,
        record_compiled_sql,
    )

    assert payload == _filter_invalid(
        {"lag_among": [{"message": "Enter a valid duration.", "code": "invalid"}]},
    ), payload
    assert tables_named(recorded, *app_tables()) == [], recorded
    assert calls == []


@_NATIVE_DURATIONS
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_undeclared_scoped_target_annotation_uses_its_visible_query_where_durations_bind(
    transport: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A huge member binds natively after the hook answers the visible query, matching nothing."""
    payload, _, calls = _undeclared_scoped_target_bind_ask(
        _HUGE_DURATION,
        transport,
        record_compiled_sql,
    )

    assert payload == _labels(), payload
    assert calls == ["default"]


@_INTEGER_DURATIONS
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_undeclared_scoped_target_annotation_uses_its_visible_query_to_refuse_the_bind(
    transport: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The hook's visible query asks the bind, and the unbindable member is refused unread."""
    payload, recorded, calls = _undeclared_scoped_target_bind_ask(
        _HUGE_DURATION,
        transport,
        record_compiled_sql,
    )

    assert payload == _filter_invalid({"lag_among": [_UNBINDABLE]}), payload
    assert tables_named(recorded, *app_tables()) == [], recorded
    assert calls == ["default"]


def _post_undeclared_annotation_member(member: str, *, deny: bool) -> tuple[JSONObject, list[str]]:
    """Post ``member`` to an undeclared annotation behind a recording form; return payload and events."""
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    events: list[str] = []

    class OrderedSet(_UndeclaredAnnotationCriteriaSet):
        class Meta(_UndeclaredAnnotationCriteriaSet.Meta):
            form = _recording_form(events)

        def check_lag_among_permission(self, request: object) -> None:
            del request
            events.append("gate")
            if deny:
                raise GraphQLError("denied-undeclared-annotation")

    annotated_target = _annotating_hook(events, "hook")

    target = make_django_type(
        "OrderedUndeclaredAnnotationTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_target)},
    )
    schema = _schema(
        OrderedSet,
        scalar_models.NullableScalarSpecimen,
        transport="sync",
        fields=("label",),
        targets=(target,),
    )
    payload = _post(
        schema,
        {"lag_among": {"in_": [member]}},
        transport="sync",
        selection="label",
    )
    return payload, events


@pytest.mark.django_db(transaction=True)
def test_complete_undeclared_annotation_owner_runs_after_consumer_form() -> None:
    """A valid member runs the gate, then the consumer form's clean, then the annotation owner once.

    Siblings: ``test_complete_undeclared_annotation_owner_never_runs_behind_a_denied_gate`` and
    ``test_complete_undeclared_annotation_owner_never_runs_behind_a_form_error``.
    """
    payload, events = _post_undeclared_annotation_member("1 00:00:00", deny=False)

    assert payload == {"data": {"rows": [{"label": "of-child"}]}}, payload
    assert events == ["gate", "form.clean", "hook"]


@pytest.mark.django_db(transaction=True)
def test_complete_undeclared_annotation_owner_never_runs_behind_a_denied_gate() -> None:
    """A denied permission gate refuses before the form cleans or the annotation owner runs."""
    payload, events = _post_undeclared_annotation_member("1 00:00:00", deny=True)

    _refused(payload, "denied-undeclared-annotation")
    assert events == ["gate"]


@pytest.mark.django_db(transaction=True)
def test_complete_undeclared_annotation_owner_never_runs_behind_a_form_error() -> None:
    """An invalid member is the form's ``FILTER_INVALID`` after the gate, before the owner runs."""
    payload, events = _post_undeclared_annotation_member("not-a-duration", deny=False)

    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {
                "lag_among": [{"message": "Enter a valid duration.", "code": "invalid"}],
            },
        },
    )
    assert events == ["gate", "form.clean"]


@pytest.mark.django_db(transaction=True)
def test_undeclared_complete_invalid_member_wins_async_only_owner() -> None:
    child = cleaned_specimen("child", kept=True)
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    async_target = _async_annotating_hook(calls)

    target = make_django_type(
        "UndeclaredAsyncOnlyAnnotationTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(async_target)},
    )
    schema = _schema(
        _UndeclaredAnnotationCriteriaSet,
        scalar_models.NullableScalarSpecimen,
        transport="sync",
        fields=("label",),
        targets=(target,),
    )
    payload = _post(
        schema,
        {"lag_among": {"in_": ["not-a-duration"]}},
        transport="sync",
        selection="label",
    )
    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {"lag_among": [{"message": "Enter a valid duration.", "code": "invalid"}]},
        },
    )
    assert calls == []


@pytest.mark.django_db(transaction=True)
def test_unrelated_form_error_precedes_uncached_complete_async_owner() -> None:
    child = cleaned_specimen("child", kept=True)
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    class Criteria(_UndeclaredAnnotationCriteriaSet):
        bad_number = NumberFilter(field_name="signed_big")

    annotated_target = _async_annotating_hook(calls)

    target = make_django_type(
        "UnrelatedErrorBeforeCompleteOwnerTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_target)},
    )
    schema = _schema(
        Criteria,
        scalar_models.NullableScalarSpecimen,
        transport="sync",
        fields=("label",),
        targets=(target,),
    )
    payload = _post(
        schema,
        {"lag_among": {"in_": ["1 00:00:00"]}, "bad_number": "abc"},
        transport="sync",
        selection="label",
    )
    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {"bad_number": [{"message": "Enter a number.", "code": "invalid"}]},
        },
    )
    assert calls == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("operator", ["or_", "and_"])
@pytest.mark.parametrize(
    ("arms", "index"),
    [
        pytest.param(
            [{"lag_among": {"in_": ["1 00:00:00"]}}, {"bad_number": "abc"}],
            1,
            id="valid-first",
        ),
        pytest.param(
            [{"bad_number": "abc"}, {"lag_among": {"in_": ["1 00:00:00"]}}],
            0,
            id="invalid-first",
        ),
    ],
)
def test_logical_native_error_precedes_complete_annotation_owner_in_both_arm_orders(
    transport: str,
    operator: str,
    arms: list[JSONObject],
    index: int,
) -> None:
    child = cleaned_specimen("child", kept=True)
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    class Criteria(_UndeclaredAnnotationCriteriaSet):
        bad_number = NumberFilter(field_name="signed_big")

    annotated_target = _annotating_hook(calls)

    target = make_django_type(
        "LogicalNativeErrorBeforeCompleteOwnerTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_target)},
    )
    schema = _schema(
        Criteria,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    payload = _post(
        schema,
        {operator: arms},
        transport=transport,
        selection="label",
    )
    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {
                f"{operator}{index}__bad_number": [
                    {"message": "Enter a number.", "code": "invalid"},
                ],
            },
        },
    )
    assert calls == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("bad", "key"),
    [
        pytest.param({"bad_number": "abc"}, "or_0__bad_number", id="shallow"),
        pytest.param(
            {"not_": {"and_": [{"bad_number": "abc"}]}},
            "or_0__not__and_0__bad_number",
            id="deep",
        ),
    ],
)
def test_root_clean_created_annotation_waits_for_later_logical_native_error(
    transport: str,
    bad: JSONObject,
    key: str,
) -> None:
    child = cleaned_specimen("child", kept=True)
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    class DefaultsForm(Form):
        @override
        def clean(self) -> dict[str, object] | None:
            cleaned = super().clean()
            if self.cleaned_data.get("label") == "of-child":
                self.cleaned_data["lag_among"] = [datetime.timedelta(days=1)]
            return cleaned

    class Criteria(_UndeclaredAnnotationCriteriaSet):
        bad_number = NumberFilter(field_name="signed_big")
        label = CharFilter(field_name="label")

        class Meta(_UndeclaredAnnotationCriteriaSet.Meta):
            form = DefaultsForm

    annotated = _annotating_hook(calls)

    target = make_django_type(
        "RootDefaultWaitsForLogicalNativeErrorTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated)},
    )
    schema = _schema(
        Criteria,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    payload = _post(
        schema,
        {"label": {"exact": "of-child"}, "or_": [bad]},
        transport=transport,
        selection="label",
    )
    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {key: [{"message": "Enter a number.", "code": "invalid"}]},
        },
    )
    assert calls == []


@pytest.mark.django_db(transaction=True)
def test_valid_complete_value_reports_sync_misuse_after_actual_form_clean() -> None:
    child = cleaned_specimen("child", kept=True)
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    events: list[str] = []

    class Criteria(_UndeclaredAnnotationCriteriaSet):
        class Meta(_UndeclaredAnnotationCriteriaSet.Meta):
            form = _recording_form(events)

    annotated_target = _async_annotating_hook(events, "hook")

    target = make_django_type(
        "ValidCompleteAsyncOnlyTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_target)},
    )
    schema = _schema(
        Criteria,
        scalar_models.NullableScalarSpecimen,
        transport="sync",
        fields=("label",),
        targets=(target,),
    )
    payload = _post(
        schema,
        {"lag_among": {"in_": ["1 00:00:00"]}},
        transport="sync",
        selection="label",
    )
    assert payload["data"] is None, payload
    message = json_at(payload, "errors", 0, "message")
    assert isinstance(message, str)
    assert "FilterSet.apply_async" in message
    assert events == ["form.clean"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "query",
        "errors",
        "valid",
        "labels",
        "preclean_calls",
        "disabled_initial",
    ),
    [
        pytest.param(
            "p-lag_among=999999999+00%3A00%3A00&p-label=of-child",
            {"lag_among": [_UNBINDABLE]},
            False,
            ["of-child"],
            ["default"],
            False,
            id="huge-member-refused-keeps-valid-sibling",
            marks=_INTEGER_DURATIONS,
        ),
        pytest.param(
            "p-lag_among=999999999+00%3A00%3A00&p-label=of-child",
            {},
            True,
            [],
            ["default"],
            False,
            id="huge-member-binds-natively",
            marks=_NATIVE_DURATIONS,
        ),
        pytest.param(
            "p-lag_among=1+00%3A00%3A00&p-label=of-child",
            {},
            True,
            ["of-child"],
            ["default"],
            False,
            id="valid-member",
        ),
        pytest.param(
            "p-lag_list=999999999+00%3A00%3A00&p-label=of-child",
            {"lag_list": [_UNBINDABLE]},
            False,
            ["of-child"],
            ["default"],
            False,
            id="huge-package-list-refused-keeps-valid-sibling",
            marks=_INTEGER_DURATIONS,
        ),
        pytest.param(
            "p-lag_list=999999999+00%3A00%3A00&p-label=of-child",
            {},
            True,
            [],
            ["default"],
            False,
            id="huge-package-list-binds-natively",
            marks=_NATIVE_DURATIONS,
        ),
        pytest.param(
            "p-lag_list=1+00%3A00%3A00&p-label=of-child",
            {},
            True,
            ["of-child"],
            ["default"],
            False,
            id="valid-package-list-uses-actual-duration-cleaner",
        ),
        pytest.param(
            "p-lag_span_0=999999999+00%3A00%3A00&p-lag_span_1=999999999+00%3A00%3A00&p-label=of-child",
            {"lag_span": [_UNBINDABLE]},
            False,
            ["of-child"],
            ["default"],
            False,
            id="huge-range-refused-keeps-valid-sibling",
            marks=_INTEGER_DURATIONS,
        ),
        pytest.param(
            "p-lag_span_0=999999999+00%3A00%3A00&p-lag_span_1=999999999+00%3A00%3A00&p-label=of-child",
            {},
            True,
            [],
            ["default"],
            False,
            id="huge-range-binds-natively",
            marks=_NATIVE_DURATIONS,
        ),
        pytest.param(
            "p-lag_span_0=1+00%3A00%3A00&p-lag_span_1=1+00%3A00%3A00&p-label=of-child",
            {},
            True,
            ["of-child"],
            ["default"],
            False,
            id="valid-range-uses-actual-duration-cleaner",
        ),
        pytest.param(
            "p-label=other",
            {},
            True,
            ["other"],
            [],
            False,
            id="inactive-annotation",
        ),
        pytest.param(
            "p-lag_among=&p-label=other",
            {},
            True,
            ["other"],
            [],
            False,
            id="empty-raw-member",
        ),
        pytest.param(
            "__null__",
            {},
            True,
            ["other"],
            [],
            False,
            id="raw-null-member",
        ),
        pytest.param(
            "__unbound__",
            {},
            False,
            ["of-child", "other"],
            [],
            False,
            id="unbound",
        ),
        pytest.param(
            "p-lag_among_csv=999999999+00%3A00%3A00&p-label=of-child",
            {"lag_among": [_UNBINDABLE]},
            False,
            ["of-child"],
            ["default"],
            False,
            id="actual-alternate-widget-key-huge-refused-keeps-valid-sibling",
            marks=_INTEGER_DURATIONS,
        ),
        pytest.param(
            "p-lag_among_csv=999999999+00%3A00%3A00&p-label=of-child",
            {},
            True,
            [],
            ["default"],
            False,
            id="actual-alternate-widget-key-huge-binds-natively",
            marks=_NATIVE_DURATIONS,
        ),
        pytest.param(
            "p-lag_among_csv=1+00%3A00%3A00&p-label=of-child",
            {},
            True,
            ["of-child"],
            ["default"],
            False,
            id="actual-alternate-widget-key-valid",
        ),
        pytest.param(
            "p-lag_among_csv=&p-label=other",
            {},
            True,
            ["other"],
            [],
            False,
            id="actual-alternate-widget-key-empty",
        ),
        pytest.param(
            "__custom_absent__",
            {},
            True,
            ["other"],
            [],
            False,
            id="actual-alternate-widget-key-absent",
        ),
        pytest.param(
            "p-label=of-child",
            {"lag_among": [_UNBINDABLE]},
            False,
            ["of-child"],
            ["default"],
            True,
            id="disabled-initial-annotation-refused-keeps-valid-sibling",
            marks=_INTEGER_DURATIONS,
        ),
        pytest.param(
            "p-label=of-child",
            {},
            True,
            [],
            ["default"],
            True,
            id="disabled-initial-annotation-binds-natively",
            marks=_NATIVE_DURATIONS,
        ),
    ],
)
def test_raw_scoped_annotation_form_asks_before_bare_qs(
    query: str,
    errors: dict[str, object],
    labels: list[str],
    preclean_calls: list[str],
    *,
    valid: bool,
    disabled_initial: bool,
) -> None:
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    scalar_models.NullableScalarSpecimen.objects.create(label="other")
    calls: list[str] = []
    custom_widget = "lag_among_csv" in query or query == "__custom_absent__"

    class PostedDurationInput(TextInput):
        @override
        def value_from_datadict(
            self,
            data: Mapping[str, object],
            files: object,
            name: str,
        ) -> object:
            return object_result(super().value_from_datadict, data, files, f"{name}_csv")

    class RawForm(Form):
        def __init__(
            self,
            data: dict[str, object] | QueryDict | None = None,
            *,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, prefix=prefix)
            if disabled_initial:
                field = self.fields["lag_among"]
                field.disabled = True
                field.initial = [datetime.timedelta(days=999999999)]

    class RawSet(FilterSet):
        lag_among = (
            _DurationMembersFromScopedTarget(
                field_name="partner__lag",
                lookup_expr="in",
                widget=PostedDurationInput,
            )
            if custom_widget
            else _DurationMembersFromScopedTarget(field_name="partner__lag", lookup_expr="in")
        )
        lag_list = ListFilter(field_name="partner__lag", lookup_expr="in")
        lag_span = RangeFilter(field_name="partner__lag", lookup_expr="range")
        label = CharFilter(field_name="label")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []
            form = RawForm

    annotated_once = _annotating_hook(calls)

    target = make_django_type(
        "RawScopedAnnotationTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_once)},
    )

    @strawberry.type
    class Query:
        def _answer(self, query: str) -> dict[str, object]:
            data: dict[str, object] | QueryDict | None
            if query == "__unbound__":
                data = None
            elif query == "__null__":
                data = {"p-lag_among": None, "p-label": "other"}
            elif query == "__custom_absent__":
                data = QueryDict("p-label=other")
            else:
                data = QueryDict(query)
            instance = RawSet(
                data=data,
                queryset=scalar_models.NullableScalarSpecimen.objects.order_by("label"),
                prefix="p",
            )
            errors = require_instance(instance.errors, ErrorDict).get_json_data()
            valid = instance.is_valid()
            preclean_calls = list(calls)
            return {
                "errors": errors,
                "valid": valid,
                "preclean_calls": preclean_calls,
                "labels": list(instance.qs.values_list("label", flat=True)),
            }

        answer: dict[str, object] = strawberry.field(
            resolver=_answer,
            graphql_type=strawberry.scalars.JSON,
        )

    finalize_django_types()
    schema = DjangoSchema(
        query=Query,
        types=(target,),
        config=strawberry_config(),
        error_policy={"enabled": False},
    )
    with _MOUNT.serving(schema):
        payload = graphql_payload(
            "query($query: String!) { answer(query: $query) }",
            variables={"query": query},
            url="/graphql-apply-arguments/",
        )
    assert payload == {
        "data": {
            "answer": {
                "errors": errors,
                "valid": valid,
                "preclean_calls": preclean_calls,
                "labels": labels,
            },
        },
    }, payload
    assert calls == preclean_calls


_BAD_NUMBER = {"bad_number": [{"message": "Enter a number.", "code": "invalid"}]}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "cached_owner",
        "errors",
        "labels",
        "owner_calls",
    ),
    [
        pytest.param(False, _BAD_NUMBER, ["of-child"], [], id="uncached"),
        pytest.param(
            True,
            {**_BAD_NUMBER, "lag_among": [_UNBINDABLE]},
            ["of-child"],
            ["default"],
            id="parser-sibling-cached-refused",
            marks=_INTEGER_DURATIONS,
        ),
        pytest.param(
            True,
            _BAD_NUMBER,
            [],
            ["default"],
            id="parser-sibling-cached-binds-natively",
            marks=_NATIVE_DURATIONS,
        ),
    ],
)
def test_raw_invalid_form_skips_only_uncached_bind_source_and_keeps_partial_qs(
    record_compiled_sql: RecordCompiledSql,
    errors: JSONObject,
    labels: list[str],
    owner_calls: list[str],
    *,
    cached_owner: bool,
) -> None:
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    class RawSet(FilterSet):
        lag_among = _DurationMembersFromScopedTarget(field_name="partner__lag", lookup_expr="in")
        lag_list = ListFilter(field_name="partner__lag", lookup_expr="in")
        bad_number = NumberFilter(field_name="signed_big")
        label = CharFilter(field_name="label")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []

    annotated = _annotating_hook(calls)

    target = make_django_type(
        "RawInvalidPostcleanTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated)},
    )
    recorded = record_compiled_sql()

    @strawberry.type
    class Query:
        def _answer(self) -> dict[str, object]:
            sibling = "&p-lag_list=1+00%3A00%3A00" if cached_owner else ""
            data = QueryDict(
                f"p-lag_among=999999999+00%3A00%3A00{sibling}&p-bad_number=abc&p-label=of-child",
            )
            instance = RawSet(
                data=data,
                queryset=scalar_models.NullableScalarSpecimen.objects.order_by("label"),
                prefix="p",
            )
            errors = require_instance(instance.errors, ErrorDict).get_json_data()
            valid = instance.is_valid()
            before_qs = list(calls)
            before_sql = tables_named(recorded, *app_tables())
            return {
                "errors": errors,
                "valid": valid,
                "before_qs": before_qs,
                "before_sql": before_sql,
                "labels": list(instance.qs.values_list("label", flat=True)),
                "after_qs": list(calls),
            }

        answer: dict[str, object] = strawberry.field(
            resolver=_answer,
            graphql_type=strawberry.scalars.JSON,
        )

    finalize_django_types()
    schema = DjangoSchema(
        query=Query,
        types=(target,),
        config=strawberry_config(),
        error_policy={"enabled": False},
    )
    with _MOUNT.serving(schema):
        payload = graphql_payload("query { answer }", url="/graphql-apply-arguments/")
    assert payload == {
        "data": {
            "answer": {
                "errors": errors,
                "valid": False,
                "before_qs": owner_calls,
                "before_sql": [],
                "labels": labels,
                "after_qs": owner_calls,
            },
        },
    }, payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "expected",
    [
        pytest.param(
            _filter_invalid({"lag_among": [_UNBINDABLE]}),
            id="refused",
            marks=_INTEGER_DURATIONS,
        ),
        pytest.param(_labels(), id="binds-natively", marks=_NATIVE_DURATIONS),
    ],
)
def test_complete_disabled_initial_binds_after_form_clean(expected: JSONObject) -> None:
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    events: list[str] = []

    class InitialForm(Form):
        def __init__(
            self,
            data: dict[str, object] | QueryDict | None = None,
            *,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, prefix=prefix)
            field = self.fields["lag_among"]
            field.disabled = True
            field.initial = [datetime.timedelta(days=999999999)]

        @override
        def clean(self) -> dict[str, object] | None:
            events.append("form.clean")
            return super().clean()

    class InitialSet(FilterSet):
        lag_among = _DurationMembersFromScopedTarget(field_name="partner__lag", lookup_expr="in")
        label = CharFilter(field_name="label")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []
            form = InitialForm

        def check_label_permission(self, request: object) -> None:
            del request
            events.append("gate")

    annotated_once = _annotating_hook(events, "hook")

    target = make_django_type(
        "InitialAnnotationTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_once)},
    )
    schema = _schema(
        InitialSet,
        scalar_models.NullableScalarSpecimen,
        transport="sync",
        fields=("label",),
        targets=(target,),
    )
    payload = _post(
        schema,
        {"label": {"exact": "of-child"}},
        transport="sync",
        selection="label",
    )
    assert payload == expected, payload
    assert events == ["gate", "form.clean", "hook"]


#: The order a disabled initial's annotation owner runs in when its form cleans first.
_OWNER_AFTER_CLEAN = ["gate", "form.clean", "hook"]

#: The order when the package's own list or range field prepares the owner before cleaning.
_OWNER_BEFORE_CLEAN = ["gate", "hook", "form.clean"]


def _lag_initial_refused(message: str, code: str = "invalid") -> JSONObject:
    return _filter_invalid({"lag_initial": [{"message": message, "code": code}]})


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    (
        "family",
        "member",
        "expected",
        "events_expected",
    ),
    [
        pytest.param(
            "native",
            "1 00:00:00",
            _labels("of-child"),
            _OWNER_AFTER_CLEAN,
            id="native-valid",
        ),
        pytest.param(
            "native",
            "999999999 00:00:00",
            _filter_invalid({"lag_initial": [_UNBINDABLE]}),
            _OWNER_AFTER_CLEAN,
            id="native-huge-refused",
            marks=_INTEGER_DURATIONS,
        ),
        pytest.param(
            "native",
            "999999999 00:00:00",
            _labels(),
            _OWNER_AFTER_CLEAN,
            id="native-huge-binds-natively",
            marks=_NATIVE_DURATIONS,
        ),
        pytest.param(
            "list",
            "1 00:00:00",
            _labels("of-child"),
            _OWNER_BEFORE_CLEAN,
            id="package-list-valid-string",
        ),
        pytest.param(
            "list",
            "junk",
            _lag_initial_refused("Enter a valid duration."),
            _OWNER_BEFORE_CLEAN,
            id="package-list-malformed",
        ),
        pytest.param(
            "list",
            "999999999 00:00:00",
            _filter_invalid({"lag_initial": [_UNBINDABLE]}),
            _OWNER_BEFORE_CLEAN,
            id="package-list-huge-refused",
            marks=_INTEGER_DURATIONS,
        ),
        pytest.param(
            "list",
            "999999999 00:00:00",
            _labels(),
            _OWNER_BEFORE_CLEAN,
            id="package-list-huge-binds-natively",
            marks=_NATIVE_DURATIONS,
        ),
        pytest.param(
            "range",
            "1 00:00:00",
            _labels("of-child"),
            _OWNER_BEFORE_CLEAN,
            id="package-range-valid-string",
        ),
        pytest.param(
            "range",
            "junk",
            _lag_initial_refused("Enter a valid duration."),
            _OWNER_BEFORE_CLEAN,
            id="package-range-malformed",
        ),
        pytest.param(
            "range",
            "999999999 00:00:00",
            _filter_invalid({"lag_initial": [_UNBINDABLE]}),
            _OWNER_BEFORE_CLEAN,
            id="package-range-huge-refused",
            marks=_INTEGER_DURATIONS,
        ),
        pytest.param(
            "range",
            "999999999 00:00:00",
            _labels(),
            _OWNER_BEFORE_CLEAN,
            id="package-range-huge-binds-natively",
            marks=_NATIVE_DURATIONS,
        ),
        pytest.param(
            "list-policy",
            "1 00:00:00",
            _lag_initial_refused("One day is reserved.", "reserved"),
            _OWNER_BEFORE_CLEAN,
            id="declaring-list-policy",
        ),
        pytest.param(
            "range-policy",
            "1 00:00:00",
            _lag_initial_refused("One day is reserved.", "reserved"),
            _OWNER_BEFORE_CLEAN,
            id="declaring-range-policy",
        ),
        pytest.param(
            "native-denied",
            "1 00:00:00",
            _refusal("denied-initial"),
            ["gate"],
            id="denied-zero-hook",
        ),
    ],
)
def test_disabled_initial_uses_actual_owner_and_cleaner_on_both_colors(
    transport: str,
    family: str,
    member: str,
    expected: JSONObject,
    events_expected: list[str],
) -> None:
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    events: list[str] = []
    is_range = family.startswith("range")
    is_native = family.startswith("native")
    policy = family.endswith("policy")
    denied = family.endswith("denied")

    class InitialForm(Form):
        def __init__(
            self,
            data: dict[str, object] | QueryDict | None = None,
            *,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, prefix=prefix)
            field = self.fields["lag_initial"]
            field.disabled = True
            value: object = (
                datetime.timedelta(days=1 if member == "1 00:00:00" else 999999999)
                if is_native
                else member
            )
            field.initial = [value, value] if is_range else [value]

        @override
        def clean(self) -> dict[str, object] | None:
            events.append("form.clean")
            return super().clean()

    class PolicyDurationFilter(DurationFilter):
        @property
        @override
        def field(self) -> FormField:
            field = super().field
            if policy and _reject_one_day not in field.validators:
                field.validators.append(_reject_one_day)
            return field

    class InitialSet(FilterSet):
        lag_initial = (
            _DurationMembersFromScopedTarget(field_name="partner__lag", lookup_expr="in")
            if is_native
            else RangeFilter(field_name="partner__lag", lookup_expr="range")
            if is_range
            else ListFilter(field_name="partner__lag", lookup_expr="in")
        )
        label = CharFilter(field_name="label")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []
            form = InitialForm
            filter_overrides = {
                django_models.DurationField: {"filter_class": PolicyDurationFilter},
            }

        def check_label_permission(self, request: object) -> None:
            del request
            events.append("gate")
            if denied:
                raise GraphQLError("denied-initial")

    annotated_sync = _annotating_hook(events, "hook")
    annotated_async = _async_annotating_hook(events, "hook")

    target = make_django_type(
        "BothColorInitialAnnotationTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={
            "get_queryset": classmethod(
                annotated_async if transport == "async" else annotated_sync,
            ),
        },
    )
    schema = _schema(
        InitialSet,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    payload = _post(
        schema,
        {"label": {"exact": "of-child"}},
        transport=transport,
        selection="label",
    )
    assert payload == expected, payload
    assert events == events_expected


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("family", ["list", "range"])
@pytest.mark.parametrize(
    (
        "scenario",
        "member",
        "expected",
        "preinspect",
    ),
    [
        pytest.param("valid", "1 00:00:00", _labels("of-child"), False, id="valid"),
        pytest.param("valid", "1 00:00:00", _labels("of-child"), True, id="valid-preinspected"),
        pytest.param(
            "malformed",
            "junk",
            _lag_initial_refused("Enter a valid duration."),
            False,
            id="malformed",
        ),
        pytest.param(
            "huge",
            "999999999 00:00:00",
            _filter_invalid({"lag_initial": [_UNBINDABLE]}),
            False,
            id="huge-refused",
            marks=_INTEGER_DURATIONS,
        ),
        pytest.param(
            "huge",
            "999999999 00:00:00",
            _labels(),
            False,
            id="huge-binds-natively",
            marks=_NATIVE_DURATIONS,
        ),
        pytest.param(
            "policy",
            "1 00:00:00",
            _lag_initial_refused("One day is reserved.", "reserved"),
            False,
            id="policy",
        ),
        pytest.param(
            "owned",
            "1 00:00:00",
            _lag_initial_refused("One day is reserved.", "reserved"),
            True,
            id="owned-preinspected",
        ),
    ],
)
def test_cached_declared_child_enriches_own_disabled_initial_field(
    transport: str,
    family: str,
    scenario: str,
    member: str,
    expected: JSONObject,
    *,
    preinspect: bool,
) -> None:
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    events: list[str] = []

    class InitialForm(Form):
        def __init__(
            self,
            data: dict[str, object] | QueryDict | None = None,
            *,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, prefix=prefix)
            field = self.fields["lag_initial"]
            field.disabled = True
            field.initial = [member, member] if family == "range" else [member]

        @override
        def clean(self) -> dict[str, object] | None:
            events.append("form.clean")
            return super().clean()

    class PolicyDurationFilter(DurationFilter):
        @property
        @override
        def field(self) -> FormField:
            field = super().field
            if scenario == "policy" and _reject_one_day not in field.validators:
                field.validators.append(_reject_one_day)
            return field

    inner_cleaner = (
        FormDurationField(validators=[_reject_one_day]) if scenario == "owned" else None
    )

    class RootSet(FilterSet):
        partner = RelatedFilter(_AnnotationCriteriaSet, field_name="partner")
        lag_initial = (
            RangeFilter(field_name="partner__lag", lookup_expr="range", bound_field=inner_cleaner)
            if family == "range"
            else ListFilter(
                field_name="partner__lag",
                lookup_expr="in",
                element_field=inner_cleaner,
            )
        )

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []
            form = InitialForm
            filter_overrides = {
                django_models.DurationField: {"filter_class": PolicyDurationFilter},
            }

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data, queryset, request=request, prefix=prefix)
            if preinspect:
                _ = self.form

    annotated_sync = _annotating_hook(events, "hook")
    annotated_async = _async_annotating_hook(events, "hook")

    target = make_django_type(
        "CachedDeclaredInitialTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={
            "get_queryset": classmethod(
                annotated_async if transport == "async" else annotated_sync,
            ),
        },
    )
    schema = _schema(
        RootSet,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    payload = _post(
        schema,
        {"partner__kids_among": {"in_": [0]}},
        transport=transport,
        selection="label",
    )
    assert payload == expected, payload
    assert events == ["hook", "form.clean"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("family", ["list", "range"])
@pytest.mark.parametrize(
    ("member", "answer"),
    [
        pytest.param(
            "1 00:00:00",
            {"errors": {}, "valid": True, "labels": ["of-child"]},
            id="one-day",
        ),
        pytest.param(
            "999999999 00:00:00",
            {"errors": {"lag_initial": [_UNBINDABLE]}, "valid": False, "labels": ["of-child"]},
            id="huge-refused",
            marks=_INTEGER_DURATIONS,
        ),
        pytest.param(
            "999999999 00:00:00",
            {"errors": {}, "valid": True, "labels": []},
            id="huge-binds-natively",
            marks=_NATIVE_DURATIONS,
        ),
    ],
)
def test_raw_cached_declared_sibling_enriches_own_initial_before_clean(
    family: str,
    member: str,
    answer: JSONObject,
) -> None:
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    class InitialForm(Form):
        def __init__(
            self,
            data: dict[str, object] | QueryDict | None = None,
            *,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, prefix=prefix)
            field = self.fields["lag_initial"]
            field.disabled = True
            field.initial = [member, member] if family == "range" else [member]
            self.order_fields(["partner__kids_among", "lag_initial"])

    class RawSet(FilterSet):
        partner = RelatedFilter(_AnnotationCriteriaSet, field_name="partner")
        lag_initial = (
            RangeFilter(field_name="partner__lag", lookup_expr="range")
            if family == "range"
            else ListFilter(field_name="partner__lag", lookup_expr="in")
        )

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []
            form = InitialForm

    def annotated_target(
        cls: type[object],
        rows: QuerySet[Model],
        info: object,
    ) -> QuerySet[Model]:
        del cls, info
        calls.append("hook")
        return _with_annotations(rows)

    target = make_django_type(
        "RawCachedDeclaredInitialTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_target)},
    )

    @strawberry.type
    class Query:
        def _answer(self) -> dict[str, object]:
            instance = RawSet(
                data=QueryDict("p-partner__kids_among=0"),
                queryset=scalar_models.NullableScalarSpecimen.objects.order_by("label"),
                prefix="p",
            )
            errors = require_instance(instance.errors, ErrorDict).get_json_data()
            valid = instance.is_valid()
            return {
                "errors": errors,
                "valid": valid,
                "labels": list(instance.qs.values_list("label", flat=True)),
            }

        answer: dict[str, object] = strawberry.field(
            resolver=_answer,
            graphql_type=strawberry.scalars.JSON,
        )

    finalize_django_types()
    schema = DjangoSchema(
        query=Query,
        types=(target,),
        config=strawberry_config(),
        error_policy={"enabled": False},
    )
    with _MOUNT.serving(schema):
        payload = graphql_payload("query { answer }", url="/graphql-apply-arguments/")
    assert payload == {"data": {"answer": answer}}, payload
    assert calls == ["hook"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("changed", "where", "events_expected"),
    [
        pytest.param(False, {}, [], id="unchanged"),
        pytest.param(True, {"label": {"exact": "of-child"}}, ["form.clean", "hook"], id="changed"),
    ],
)
def test_unchanged_empty_permitted_initial_skips_its_annotation_owner(
    transport: str,
    where: JSONObject,
    events_expected: list[str],
    *,
    changed: bool,
) -> None:
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    events: list[str] = []

    class EmptyInitialForm(Form):
        def __init__(
            self,
            data: dict[str, object] | QueryDict | None = None,
            *,
            prefix: str | None = None,
        ) -> None:
            super().__init__(
                data=data,
                prefix=prefix,
                empty_permitted=True,
                use_required_attribute=False,
            )
            field = self.fields["lag_initial"]
            field.disabled = True
            field.initial = [datetime.timedelta(days=1)]

        @override
        def clean(self) -> dict[str, object] | None:
            events.append("form.clean")
            return super().clean()

    class InitialSet(FilterSet):
        lag_initial = _DurationMembersFromScopedTarget(field_name="partner__lag", lookup_expr="in")
        label = CharFilter(field_name="label")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []
            form = EmptyInitialForm

    annotated_async = _async_annotating_hook(events, "hook")
    annotated_sync = _annotating_hook(events, "hook")

    target = make_django_type(
        "EmptyPermittedInitialTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={
            "get_queryset": classmethod(
                annotated_async if transport == "async" or not changed else annotated_sync,
            ),
        },
    )
    schema = _schema(
        InitialSet,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    payload = _post(schema, where, transport=transport, selection="label")
    assert payload == {"data": {"rows": [{"label": "of-child"}]}}, payload
    assert events == events_expected


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("added", "events_expected"),
    [
        pytest.param(False, ["post.super"], id="False"),
        pytest.param(True, ["post.super", "hook"], id="True"),
    ],
)
def test_unchanged_form_post_super_active_value_joins_postclean_bind_phase(
    transport: str,
    events_expected: list[str],
    *,
    added: bool,
) -> None:
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    events: list[str] = []

    class PostSuperForm(Form):
        def __init__(
            self,
            data: dict[str, object] | QueryDict | None = None,
            *,
            prefix: str | None = None,
        ) -> None:
            super().__init__(
                data=data,
                prefix=prefix,
                empty_permitted=True,
                use_required_attribute=False,
            )

        @override
        def clean(self) -> dict[str, object] | None:
            events.append("form.clean")
            return super().clean()

        @override
        def full_clean(self) -> None:
            super().full_clean()
            events.append("post.super")
            if added:
                self.cleaned_data["lag_among"] = [datetime.timedelta(days=1)]

    class Criteria(_UndeclaredAnnotationCriteriaSet):
        class Meta(_UndeclaredAnnotationCriteriaSet.Meta):
            form = PostSuperForm

    annotated_sync = _annotating_hook(events, "hook")
    annotated_async = _async_annotating_hook(events, "hook")

    target = make_django_type(
        "UnchangedPostSuperAddedAnnotationTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={
            "get_queryset": classmethod(
                annotated_async if transport == "async" else annotated_sync,
            ),
        },
    )
    schema = _schema(
        Criteria,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    payload = _post(schema, {}, transport=transport, selection="label")
    assert payload == {"data": {"rows": [{"label": "of-child"}]}}, payload
    assert events == events_expected


@pytest.mark.django_db(transaction=True)
def test_async_logical_arm_awaits_its_own_disabled_initial_on_the_same_form() -> None:
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    events: list[str] = []

    class InitialForm(Form):
        def __init__(
            self,
            data: dict[str, object] | QueryDict | None = None,
            *,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, prefix=prefix)
            if "label" in self.data:
                field = self.fields["lag_initial"]
                field.disabled = True
                field.initial = ["1 00:00:00"]

        @override
        def clean(self) -> dict[str, object] | None:
            events.append("form.clean")
            return super().clean()

    class InitialSet(FilterSet):
        lag_initial = ListFilter(field_name="partner__lag", lookup_expr="in")
        label = CharFilter(field_name="label")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []
            form = InitialForm

        def check_label_permission(self, request: object) -> None:
            del request
            events.append("gate")

    annotated_target = _async_annotating_hook(events, "hook")

    target = make_django_type(
        "LogicalInitialAnnotationTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_target)},
    )
    schema = _schema(
        InitialSet,
        scalar_models.NullableScalarSpecimen,
        transport="async",
        fields=("label",),
        targets=(target,),
    )
    payload = _post(
        schema,
        {"or_": [{"label": {"exact": "of-child"}}]},
        transport="async",
        selection="label",
    )
    assert payload == {"data": {"rows": [{"label": "of-child"}]}}, payload
    assert events == [
        "gate",
        "form.clean",
        "hook",
        "form.clean",
    ]


@pytest.mark.django_db(transaction=True)
def test_async_nested_child_awaits_its_disabled_initial_before_clean() -> None:
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    events: list[str] = []

    class InitialForm(Form):
        def __init__(
            self,
            data: dict[str, object] | QueryDict | None = None,
            *,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, prefix=prefix)
            field = self.fields["lag_initial"]
            field.disabled = True
            field.initial = ["1 00:00:00"]

        @override
        def clean(self) -> dict[str, object] | None:
            events.append("form.clean")
            return super().clean()

    class ChildSet(FilterSet):
        lag_initial = ListFilter(field_name="partner__lag", lookup_expr="in")
        label = CharFilter(field_name="label")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []
            form = InitialForm

        def check_label_permission(self, request: object) -> None:
            del request
            events.append("gate")

    class OuterSet(FilterSet):
        siblings = RelatedFilter(ChildSet, field_name="partner__nullable_partners")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []

    annotated_target = _async_annotating_hook(events, "hook")

    target = make_django_type(
        "NestedInitialAnnotationTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_target)},
    )
    schema = _schema(
        OuterSet,
        scalar_models.NullableScalarSpecimen,
        transport="async",
        fields=("label",),
        targets=(target,),
    )
    payload = _post(
        schema,
        {"siblings": {"some": {"label": {"exact": "of-child"}}}},
        transport="async",
        selection="label",
    )
    assert payload == {"data": {"rows": [{"label": "of-child"}]}}, payload
    assert events == ["gate", "hook", "form.clean"]


def _projected_child_bind_ask(
    transport: str,
    where: JSONObject,
    record_compiled_sql: RecordCompiledSql,
    *,
    projected: bool,
) -> tuple[JSONObject, list[str], list[str], list[str]]:
    """Post ``where`` through a ``siblings`` branch whose child set names an undeclared annotation.

    Returns the payload, every statement compiled for the post, the target hook's calls and the
    projected child set's constructor calls.
    """
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    class ChildSet(FilterSet):
        lag_among = _DurationMembersFromScopedTarget(field_name="partner__lag", lookup_expr="in")
        lag_list = ListFilter(field_name="partner__lag", lookup_expr="in")
        lag_span = RangeFilter(field_name="partner__lag", lookup_expr="range")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []

    class ProjectedChildSet(ChildSet):
        constructor_calls: ClassVar[list[str]] = []

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data, queryset, request=request, prefix=prefix)
            rows = self.queryset
            assert rows is not None
            self.queryset = rows.filter(label="of-child")
            type(self).constructor_calls.append(rows.db)

    class OuterSet(FilterSet):
        siblings = RelatedFilter(
            ProjectedChildSet if projected else ChildSet,
            field_name="partner__nullable_partners",
        )

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []

    annotated_once = _annotating_hook(calls)

    target = make_django_type(
        "ProjectedUndeclaredAnnotationTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_once)},
    )
    schema = _schema(
        OuterSet,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    recorded = record_compiled_sql()
    payload = _post(schema, where, transport=transport, selection="label")
    return payload, recorded, calls, ProjectedChildSet.constructor_calls


#: The three spellings of a criterion through the to-many ``siblings`` branch, each with the path
#: its ``FILTER_INVALID`` key carries ahead of ``__<name>``.
_SIBLING_SPELLINGS = [
    pytest.param(_flat_leaf, "siblings", id="flat"),
    pytest.param(_to_many_leaf, "siblings__some", id="nested"),
    pytest.param(_logical_leaf, "or_0__siblings", id="logical"),
]

#: The same three spellings where no refusal key is read.
_SIBLING_WHERE_SPELLINGS = [
    pytest.param(_flat_leaf, id="flat"),
    pytest.param(_to_many_leaf, id="nested"),
    pytest.param(_logical_leaf, id="logical"),
]

#: Whether the ``siblings`` child set projects its rows in its constructor, with the constructor
#: calls that answers: none for the plain set, one on the default alias for the projected one.
_SIBLING_CHILD_SETS = [
    pytest.param(False, [], id="plain"),
    pytest.param(True, ["default"], id="constructor-projected"),
]


#: The member, package list and range criteria over ``partner__lag`` whose bounds are one day.
_ONE_DAY_SIBLING_LOOKUPS = [
    pytest.param("lag_among", {"in_": ["1 00:00:00", "1 00:00:00"]}, id="member"),
    pytest.param("lag_list", {"in_": ["1 00:00:00", "1 00:00:00"]}, id="package-list"),
    pytest.param("lag_span", {"start": "1 00:00:00", "end": "1 00:00:00"}, id="range"),
]

#: The same criteria with a bound past the integer-microsecond range.
_HUGE_SIBLING_LOOKUPS = [
    pytest.param("lag_among", {"in_": ["1 00:00:00", _HUGE_DURATION]}, id="member"),
    pytest.param("lag_list", {"in_": ["1 00:00:00", _HUGE_DURATION]}, id="package-list"),
    pytest.param("lag_span", {"start": "1 00:00:00", "end": _HUGE_DURATION}, id="range"),
]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("spell", _SIBLING_WHERE_SPELLINGS)
@pytest.mark.parametrize(("projected", "constructed"), _SIBLING_CHILD_SETS)
@pytest.mark.parametrize(("name", "value"), _ONE_DAY_SIBLING_LOOKUPS)
def test_projected_child_to_undeclared_annotation_asks_final_source(
    transport: str,
    spell: Callable[[str, str, JSONObject], JSONObject],
    constructed: list[str],
    name: str,
    value: JSONObject,
    record_compiled_sql: RecordCompiledSql,
    *,
    projected: bool,
) -> None:
    """A one-day member is asked over the final source the child set projects, once."""
    payload, _, calls, constructor_calls = _projected_child_bind_ask(
        transport,
        spell("siblings", name, value),
        record_compiled_sql,
        projected=projected,
    )

    assert payload == _labels("of-child"), payload
    assert calls == ["default"]
    assert constructor_calls == constructed


@_NATIVE_DURATIONS
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("spell", _SIBLING_WHERE_SPELLINGS)
@pytest.mark.parametrize(("projected", "constructed"), _SIBLING_CHILD_SETS)
@pytest.mark.parametrize(("name", "value"), _HUGE_SIBLING_LOOKUPS)
def test_projected_child_to_undeclared_annotation_binds_a_huge_member_natively(
    transport: str,
    spell: Callable[[str, str, JSONObject], JSONObject],
    constructed: list[str],
    name: str,
    value: JSONObject,
    record_compiled_sql: RecordCompiledSql,
    *,
    projected: bool,
) -> None:
    """A huge member binds natively over the final source, so the one-day row still answers."""
    payload, _, calls, constructor_calls = _projected_child_bind_ask(
        transport,
        spell("siblings", name, value),
        record_compiled_sql,
        projected=projected,
    )

    assert payload == _labels("of-child"), payload
    assert calls == ["default"]
    assert constructor_calls == constructed


@_INTEGER_DURATIONS
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(("spell", "key_path"), _SIBLING_SPELLINGS)
@pytest.mark.parametrize(("projected", "constructed"), _SIBLING_CHILD_SETS)
@pytest.mark.parametrize(("name", "value"), _HUGE_SIBLING_LOOKUPS)
def test_projected_child_to_undeclared_annotation_refuses_a_huge_member_before_any_read(
    transport: str,
    spell: Callable[[str, str, JSONObject], JSONObject],
    key_path: str,
    constructed: list[str],
    name: str,
    value: JSONObject,
    record_compiled_sql: RecordCompiledSql,
    *,
    projected: bool,
) -> None:
    """The final source asks the bind, and the unbindable member is refused before any read."""
    payload, recorded, calls, constructor_calls = _projected_child_bind_ask(
        transport,
        spell("siblings", name, value),
        record_compiled_sql,
        projected=projected,
    )

    assert payload == _filter_invalid({f"{key_path}__{name}": [_UNBINDABLE]}), payload
    assert tables_named(recorded, *app_tables()) == [], recorded
    assert calls == ["default"]
    assert constructor_calls == constructed


def _post_declaring_child_policy_member(member: str) -> JSONObject:
    """Post ``member`` as the start of a child set's duration range over an undeclared annotation."""
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=2)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)

    class PolicyDurationFilter(DurationFilter):
        @property
        @override
        def field(self) -> FormField:
            field = super().field
            if _reject_one_day not in field.validators:
                field.validators.append(_reject_one_day)
            return field

    class ChildSet(FilterSet):
        lag_span = RangeFilter(field_name="partner__lag", lookup_expr="range")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []
            filter_overrides = {
                django_models.DurationField: {"filter_class": PolicyDurationFilter},
            }

    class OuterSet(FilterSet):
        siblings = RelatedFilter(ChildSet, field_name="partner__nullable_partners")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []

    target = make_django_type(
        "PolicyUndeclaredAnnotationTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(_annotating_target)},
    )
    schema = _schema(
        OuterSet,
        scalar_models.NullableScalarSpecimen,
        transport="sync",
        fields=("label",),
        targets=(target,),
    )
    return _post(
        schema,
        {"siblings__lag_span": {"start": member, "end": "2 00:00:00"}},
        transport="sync",
        selection="label",
    )


@pytest.mark.django_db(transaction=True)
def test_undeclared_annotation_comparison_uses_declaring_child_filter_policy() -> None:
    """The declaring child set's ``filter_overrides`` validator refuses a member over an annotation.

    The member it admits filters in
    ``test_undeclared_annotation_comparison_filters_what_the_declaring_child_policy_admits``.
    """
    payload = _post_declaring_child_policy_member("1 00:00:00")

    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {
                "siblings__lag_span": [
                    {"message": "One day is reserved.", "code": "reserved"},
                ],
            },
        },
    )


@pytest.mark.django_db(transaction=True)
def test_undeclared_annotation_comparison_filters_what_the_declaring_child_policy_admits() -> None:
    """A member the declaring child set's policy admits compares over the annotation and filters."""
    payload = _post_declaring_child_policy_member("2 00:00:00")

    assert payload == {"data": {"rows": [{"label": "of-child"}]}}, payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_projected_flat_child_keeps_its_constructor_validator_on_target_annotations(
    transport: str,
) -> None:
    """The child instance owns a flat member's validator and its annotated cleaner."""
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    target = make_django_type(
        "CustomizedAnnotatedPartnerTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(_annotating_target)},
    )
    schema = _schema(
        _CustomizedPartnerAnnotationCriteriaSet,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    _CustomizedAnnotationCriteriaSet.inner_installations.clear()
    _CustomizedAnnotationCriteriaSet.outer_installations.clear()
    payload = _post(
        schema,
        {"partner__lag_among": {"in_": ["1 00:00:00"]}},
        transport=transport,
        selection="label",
    )
    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {
                "partner__lag_among": [{"message": "One day is reserved.", "code": "reserved"}],
            },
        },
    )
    assert _CustomizedAnnotationCriteriaSet.inner_installations == []
    assert _CustomizedAnnotationCriteriaSet.outer_installations == ["default"]


def _post_through_cloned_child_queryset(where: JSONObject) -> tuple[JSONObject, list[str]]:
    """Post ``where`` through the customized partner set; return the payload and hook calls.

    Clears ``_CustomizedAnnotationCriteriaSet``'s recorders before the request.
    """
    kept = cleaned_specimen("kept", kept=True)
    for days in (1, 2):
        child = cleaned_specimen(f"child-{days}", kept=True)
        child.parent = kept
        child.occurred_at = kept.occurred_at + datetime.timedelta(days=days)
        child.save(update_fields=["parent", "occurred_at"])
        scalar_models.NullableScalarSpecimen.objects.create(
            label=f"of-{'one' if days == 1 else 'two'}",
            partner=child,
        )
    calls: list[str] = []

    annotated_once = _async_annotating_hook(calls)

    target = make_django_type(
        "ClonedAnnotatedPartnerTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_once)},
    )
    schema = _schema(
        _CustomizedPartnerAnnotationCriteriaSet,
        scalar_models.NullableScalarSpecimen,
        transport="async",
        fields=("label",),
        targets=(target,),
    )
    _CustomizedAnnotationCriteriaSet.constructor_calls.clear()
    _CustomizedAnnotationCriteriaSet.inner_installations.clear()
    _CustomizedAnnotationCriteriaSet.outer_installations.clear()
    return _post(schema, where, transport="async", selection="label"), calls


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("where", "inner", "outer"),
    [
        pytest.param(
            {"partner__lag_among": {"in_": ["1 00:00:00"]}},
            [],
            ["default"],
            id="flat-reserved",
        ),
        pytest.param(
            {"partner": {"lag_among": {"in_": ["1 00:00:00"]}}},
            ["default"],
            [],
            id="nested-reserved",
        ),
    ],
)
def test_child_queryset_clone_keeps_its_inner_validator_and_one_installed_context(
    where: JSONObject,
    inner: list[str],
    outer: list[str],
) -> None:
    """The cloned child set's inner validator refuses a reserved member under one installed context.

    The members it admits filter in
    ``test_child_queryset_clone_filters_an_admitted_member_under_one_installed_context``.
    """
    payload, calls = _post_through_cloned_child_queryset(where)

    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {
                "partner__lag_among": [
                    {"message": "One day is reserved.", "code": "reserved"},
                ],
            },
        },
    )
    assert calls == ["default"]
    assert _CustomizedAnnotationCriteriaSet.constructor_calls == ["default"]
    assert _CustomizedAnnotationCriteriaSet.inner_installations == inner
    assert _CustomizedAnnotationCriteriaSet.outer_installations == outer


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("where", "inner", "outer"),
    [
        pytest.param(
            {"partner__lag_among": {"in_": ["2 00:00:00"]}},
            [],
            ["default"],
            id="flat-allowed",
        ),
        pytest.param(
            {"partner": {"lag_among": {"in_": ["2 00:00:00"]}}},
            ["default"],
            [],
            id="nested-allowed",
        ),
        pytest.param(
            {"partner__lag_among": {"in_": ["2 00:00:00"]}, "partner__kids_among": {"in_": ["0"]}},
            [],
            ["default"],
            id="two-fields-one-child",
        ),
        pytest.param(
            {"or_": [{"partner__lag_among": {"in_": ["2 00:00:00"]}}]},
            [],
            ["default"],
            id="logical-arm",
        ),
    ],
)
def test_child_queryset_clone_filters_an_admitted_member_under_one_installed_context(
    where: JSONObject,
    inner: list[str],
    outer: list[str],
) -> None:
    """A member the cloned child set admits filters, its context installed once, where it runs."""
    payload, calls = _post_through_cloned_child_queryset(where)

    assert payload == {"data": {"rows": [{"label": "of-two"}]}}, payload
    assert calls == ["default"]
    assert _CustomizedAnnotationCriteriaSet.constructor_calls == ["default"]
    assert _CustomizedAnnotationCriteriaSet.inner_installations == inner
    assert _CustomizedAnnotationCriteriaSet.outer_installations == outer


class _FlatOrderChildSet(FilterSet):
    class Meta:
        model = scalar_models.ScalarSpecimen
        fields = {"label": ["exact"]}


def _flat_order_parent_set(*, deny: bool) -> type[FilterSet]:
    class FlatOrderParentSet(FilterSet):
        partner = RelatedFilter(_FlatOrderChildSet, field_name="partner")
        own_number = NumberFilter(field_name="signed_big")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []

        def check_partner_permission(self, request: object) -> None:
            del request
            if deny:
                raise GraphQLError("denied-flat-partner")

    return FlatOrderParentSet


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("where", "denied", "error_key"),
    [
        pytest.param(
            {"partner__label": {"exact": "child"}},
            True,
            None,
            id="denied-before-flat-hook",
        ),
        pytest.param(
            {"own_number": "abc", "partner__label": {"exact": "child"}},
            False,
            "own_number",
            id="form-error-before-flat-hook",
        ),
        pytest.param(
            {"or_": [{"own_number": "abc", "partner__label": {"exact": "child"}}]},
            False,
            "or_0__own_number",
            id="logical-form-error-before-flat-hook",
        ),
    ],
)
def test_sync_flat_permission_and_ordinary_form_errors_precede_async_only_target(
    where: JSONObject,
    error_key: str | None,
    *,
    denied: bool,
) -> None:
    child = cleaned_specimen("child", kept=True)
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    async def async_only_target(
        cls: type[object],
        rows: QuerySet[Model],
        info: object,
    ) -> QuerySet[Model]:
        del cls, info
        calls.append(rows.db)
        return rows

    target = make_django_type(
        "FlatOrderAsyncTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(async_only_target)},
    )
    schema = _schema(
        _flat_order_parent_set(deny=denied),
        scalar_models.NullableScalarSpecimen,
        transport="sync",
        fields=("label",),
        targets=(target,),
    )
    assert calls == []
    payload = _post(schema, where, transport="sync", selection="label")
    if error_key is None:
        _refused(payload, "denied-flat-partner")
    else:
        _refused(
            payload,
            "Invalid filter input",
            extensions={
                "code": "FILTER_INVALID",
                "errors": {
                    error_key: [{"message": "Enter a number.", "code": "invalid"}],
                },
            },
        )
    assert calls == []


def _post_ordered_flat_annotation_member(
    member: str,
    *,
    deny: bool,
) -> tuple[JSONObject, list[str]]:
    """Post ``member`` to a gated, parent-rebound flat annotation; return payload and events."""
    kept = cleaned_specimen("kept", kept=True)
    for days in (1, 2):
        child = cleaned_specimen(f"child-{days}", kept=True)
        child.parent = kept
        child.occurred_at = kept.occurred_at + datetime.timedelta(days=days)
        child.save(update_fields=["parent", "occurred_at"])
        scalar_models.NullableScalarSpecimen.objects.create(
            label=f"of-{'one-day' if days == 1 else 'two-days'}",
            partner=child,
        )
    events: list[str] = []

    class OrderedAnnotationSet(FilterSet):
        partner = RelatedFilter(_AnnotationCriteriaSet, field_name="partner")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []
            form = _recording_form(events)

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data, queryset, request=request, prefix=prefix)
            field = self.form.fields["partner__lag_among"]
            field.widget = _AliasDurationWidget()
            field.validators.append(_reject_parent_one_day)

        def check_partner_permission(self, request: object) -> None:
            del request
            events.append("gate")
            if deny:
                raise GraphQLError("denied-annotation-partner")

    annotated_target = _annotating_hook(events, "hook")

    target = make_django_type(
        "OrderedAnnotationTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_target)},
    )
    schema = _schema(
        OrderedAnnotationSet,
        scalar_models.NullableScalarSpecimen,
        transport="sync",
        fields=("label",),
        targets=(target,),
    )
    payload = _post(
        schema,
        {"partner__lag_among": {"in_": [member]}},
        transport="sync",
        selection="label",
    )
    return payload, events


@pytest.mark.django_db(transaction=True)
def test_sync_flat_annotation_runs_after_gate_and_before_the_actual_form_clean() -> None:
    """A valid flat annotation member runs the gate, the annotation hook, then the form clean.

    Siblings: ``test_sync_flat_annotation_never_runs_behind_a_denied_gate`` and
    ``test_sync_flat_annotation_is_refused_by_the_form_owned_validator_after_its_hook``.
    """
    payload, events = _post_ordered_flat_annotation_member("two-days", deny=False)

    assert payload == {"data": {"rows": [{"label": "of-two-days"}]}}, payload
    assert events == ["gate", "hook", "form.clean"]


@pytest.mark.django_db(transaction=True)
def test_sync_flat_annotation_never_runs_behind_a_denied_gate() -> None:
    """A denied branch gate refuses before the annotation hook or the form clean runs."""
    payload, events = _post_ordered_flat_annotation_member("two-days", deny=True)

    _refused(payload, "denied-annotation-partner")
    assert events == ["gate"]


@pytest.mark.django_db(transaction=True)
def test_sync_flat_annotation_is_refused_by_the_form_owned_validator_after_its_hook() -> None:
    """The form-owned parent validator refuses a reserved member once the hook and clean ran."""
    payload, events = _post_ordered_flat_annotation_member("one-day", deny=False)

    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {
                "partner__lag_among": [
                    {"message": "Parent reserved one day.", "code": "parent_reserved"},
                ],
            },
        },
    )
    assert events == ["gate", "hook", "form.clean"]


@pytest.mark.django_db(transaction=True)
def test_sync_invalid_annotation_input_reaches_async_hook_before_form_errors() -> None:
    child = cleaned_specimen("child", kept=True)
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    annotated_async = _async_annotating_hook(calls)

    target = make_django_type(
        "InvalidSyncAnnotationTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_async)},
    )
    schema = _schema(
        _PartnerAnnotationCriteriaSet,
        scalar_models.NullableScalarSpecimen,
        transport="sync",
        fields=("label",),
        targets=(target,),
    )
    payload = _post(
        schema,
        {"partner__lag_among": {"in_": ["not-a-duration"]}},
        transport="sync",
        selection="label",
    )
    assert payload["data"] is None, payload
    message = json_at(payload, "errors", 0, "message")
    assert isinstance(message, str)
    assert "FilterSet.apply_async" in message
    assert "FILTER_INVALID" not in str(payload)
    assert calls == []


@pytest.mark.django_db(transaction=True)
def test_whole_consumer_invalid_value_precedes_unresolved_annotation_owner() -> None:
    child = cleaned_specimen("child", kept=True)
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    class RuntimeWholeChildSet(_AnnotationCriteriaSet):
        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data, queryset, request=request, prefix=prefix)
            self.filters["lag_among"].field_class = _WholeDurationField

    class RuntimeWholeParentSet(FilterSet):
        partner = RelatedFilter(RuntimeWholeChildSet, field_name="partner")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []

    annotated_async = _async_annotating_hook(calls)

    target = make_django_type(
        "WholeFieldAsyncTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_async)},
    )
    schema = _schema(
        RuntimeWholeParentSet,
        scalar_models.NullableScalarSpecimen,
        transport="sync",
        fields=("label",),
        targets=(target,),
    )
    payload = _post(
        schema,
        {"partner__lag_among": {"in_": ["not-a-day"]}},
        transport="sync",
        selection="label",
    )
    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {
                "partner__lag_among": [
                    {"message": "Use one-day or two-days.", "code": "whole_duration"},
                ],
            },
        },
    )
    assert calls == []


def _clean_created_complete_annotation(
    transport: str,
    insertion: str,
    scenario: str,
    where: JSONObject,
    record_compiled_sql: RecordCompiledSql,
) -> tuple[JSONObject, list[str], list[str]]:
    """Post ``where`` through a set whose form adds ``lag_among`` at ``insertion``.

    Returns the payload, every statement compiled for the post and the logged events.
    """
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    scalar_models.NullableScalarSpecimen.objects.create(label="other")
    events: list[str] = []

    class DefaultsForm(Form):
        def add_default(self) -> None:
            if scenario == "removed":
                self.cleaned_data.pop("lag_among", None)
                return
            if self.cleaned_data.get("label") == "of-child":
                days = 999999999 if scenario == "huge" else 1
                self.cleaned_data["lag_among"] = [datetime.timedelta(days=days)]

        @override
        def clean(self) -> dict[str, object] | None:
            events.append("form.clean")
            cleaned = super().clean()
            if insertion == "clean":
                self.add_default()
            return cleaned

        @override
        def full_clean(self) -> None:
            super().full_clean()
            if insertion == "post-super":
                events.append("post.super")
                self.add_default()

    class DefaultsSet(FilterSet):
        lag_among = _DurationMembersFromScopedTarget(field_name="partner__lag", lookup_expr="in")
        label = CharFilter(field_name="label")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []
            form = DefaultsForm

        def check_label_permission(self, request: object) -> None:
            del request
            events.append("gate")

    annotated_sync = _annotating_hook(events, "hook")
    annotated_async = _async_annotating_hook(events, "hook")

    target = make_django_type(
        "CleanCreatedAnnotationTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={
            "get_queryset": classmethod(
                annotated_async if transport == "async" else annotated_sync,
            ),
        },
    )
    schema = _schema(
        DefaultsSet,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    recorded = record_compiled_sql()
    payload = _post(
        schema,
        where,
        transport=transport,
        selection="label",
    )
    return payload, recorded, events


#: Where the consumer form adds its value, with the events that insertion logs itself.
_DEFAULT_INSERTIONS = [
    pytest.param("clean", [], id="clean"),
    pytest.param("post-super", ["post.super"], id="post-super"),
]

_OF_CHILD: JSONObject = {"label": {"exact": "of-child"}}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(("insertion", "insertion_events"), _DEFAULT_INSERTIONS)
@pytest.mark.parametrize(
    (
        "scenario",
        "where",
        "expected",
        "owner_events",
    ),
    [
        pytest.param("valid", _OF_CHILD, _labels("of-child"), ["hook"], id="valid"),
        pytest.param(
            "huge",
            _OF_CHILD,
            _labels(),
            ["hook"],
            id="huge-binds-natively",
            marks=_NATIVE_DURATIONS,
        ),
        pytest.param(
            "inactive",
            {"label": {"exact": "other"}},
            _labels("other"),
            [],
            id="inactive",
        ),
        pytest.param(
            "removed",
            {**_OF_CHILD, "lag_among": {"in_": ["1 00:00:00"]}},
            _labels("of-child"),
            [],
            id="removed",
        ),
        pytest.param(
            "repaired",
            {**_OF_CHILD, "lag_among": {"in_": ["2 00:00:00"]}},
            _labels("of-child"),
            ["hook"],
            id="repaired",
        ),
    ],
)
def test_clean_created_complete_annotation_binds_after_the_whole_actual_form(
    transport: str,
    insertion: str,
    insertion_events: list[str],
    scenario: str,
    where: JSONObject,
    expected: JSONObject,
    owner_events: list[str],
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A value the form adds acquires its annotation owner only after the whole form cleans."""
    payload, _, events = _clean_created_complete_annotation(
        transport,
        insertion,
        scenario,
        where,
        record_compiled_sql,
    )

    assert payload == expected, payload
    assert events == [
        "gate",
        "form.clean",
        *insertion_events,
        *owner_events,
    ]


@_INTEGER_DURATIONS
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(("insertion", "insertion_events"), _DEFAULT_INSERTIONS)
def test_clean_created_complete_annotation_refuses_an_unbindable_added_member_unread(
    transport: str,
    insertion: str,
    insertion_events: list[str],
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A huge member the form adds is refused after its owner prepares, before any row read."""
    payload, recorded, events = _clean_created_complete_annotation(
        transport,
        insertion,
        "huge",
        _OF_CHILD,
        record_compiled_sql,
    )

    assert payload == _filter_invalid({"lag_among": [_UNBINDABLE]}), payload
    assert tables_named(recorded, *app_tables()) == [], recorded
    assert events == [
        "gate",
        "form.clean",
        *insertion_events,
        "hook",
    ]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("insertion", "insertion_events"), _DEFAULT_INSERTIONS)
@pytest.mark.parametrize(
    (
        "scenario",
        "errors",
        "labels",
        "owner_events",
    ),
    [
        pytest.param("valid", {}, ["of-child"], ["hook"], id="valid"),
        pytest.param(
            "huge",
            {"lag_among": [_UNBINDABLE]},
            ["of-child"],
            ["hook"],
            id="huge-refused",
            marks=_INTEGER_DURATIONS,
        ),
        pytest.param(
            "huge",
            {},
            [],
            ["hook"],
            id="huge-binds-natively",
            marks=_NATIVE_DURATIONS,
        ),
        pytest.param("inactive", {}, ["other"], [], id="inactive"),
    ],
)
def test_raw_clean_created_complete_annotation_uses_one_form_and_source(
    insertion: str,
    insertion_events: list[str],
    scenario: str,
    errors: JSONObject,
    labels: list[str],
    owner_events: list[str],
    record_compiled_sql: RecordCompiledSql,
) -> None:
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    scalar_models.NullableScalarSpecimen.objects.create(label="other")
    events: list[str] = []

    class DefaultsForm(Form):
        def add_default(self) -> None:
            if self.cleaned_data.get("label") == "of-child":
                days = 999999999 if scenario == "huge" else 1
                self.cleaned_data["lag_among"] = [datetime.timedelta(days=days)]

        @override
        def clean(self) -> dict[str, object] | None:
            events.append("form.clean")
            cleaned = super().clean()
            if insertion == "clean":
                self.add_default()
            return cleaned

        @override
        def full_clean(self) -> None:
            super().full_clean()
            if insertion == "post-super":
                events.append("post.super")
                self.add_default()

    class RawSet(FilterSet):
        lag_among = _DurationMembersFromScopedTarget(field_name="partner__lag", lookup_expr="in")
        label = CharFilter(field_name="label")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []
            form = DefaultsForm

    annotated = _annotating_hook(events, "hook")

    target = make_django_type(
        "RawCleanCreatedAnnotationTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated)},
    )
    recorded = record_compiled_sql()

    @strawberry.type
    class Query:
        def _answer(self) -> dict[str, object]:
            label = "other" if scenario == "inactive" else "of-child"
            instance = RawSet(
                data=QueryDict(f"p-label={label}"),
                queryset=scalar_models.NullableScalarSpecimen.objects.order_by("label"),
                prefix="p",
            )
            errors = require_instance(instance.errors, ErrorDict).get_json_data()
            valid = instance.is_valid()
            before_qs = list(events)
            before_sql = tables_named(recorded, *app_tables())
            return {
                "errors": errors,
                "valid": valid,
                "before_qs": before_qs,
                "before_sql": before_sql,
                "labels": list(instance.qs.values_list("label", flat=True)),
                "after_qs": list(events),
            }

        answer: dict[str, object] = strawberry.field(
            resolver=_answer,
            graphql_type=strawberry.scalars.JSON,
        )

    finalize_django_types()
    schema = DjangoSchema(
        query=Query,
        types=(target,),
        config=strawberry_config(),
        error_policy={"enabled": False},
    )
    with _MOUNT.serving(schema):
        payload = graphql_payload("query { answer }", url="/graphql-apply-arguments/")
    expected_events = ["form.clean", *insertion_events, *owner_events]
    assert payload == {
        "data": {
            "answer": {
                "errors": errors,
                "valid": errors == {},
                "before_qs": expected_events,
                "before_sql": [],
                "labels": labels,
                "after_qs": expected_events,
            },
        },
    }, payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("added", "expected_events"),
    [
        pytest.param(False, ["post.super"], id="False"),
        pytest.param(True, ["post.super", "hook"], id="True"),
    ],
)
def test_raw_unchanged_form_post_super_value_is_bound_on_the_same_instance(
    expected_events: list[str],
    *,
    added: bool,
) -> None:
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    events: list[str] = []

    class PostSuperForm(Form):
        def __init__(
            self,
            data: dict[str, object] | QueryDict | None = None,
            *,
            prefix: str | None = None,
        ) -> None:
            super().__init__(
                data=data,
                prefix=prefix,
                empty_permitted=True,
                use_required_attribute=False,
            )

        @override
        def clean(self) -> dict[str, object] | None:
            events.append("form.clean")
            return super().clean()

        @override
        def full_clean(self) -> None:
            super().full_clean()
            events.append("post.super")
            if added:
                self.cleaned_data["lag_among"] = [datetime.timedelta(days=1)]

    class RawSet(_UndeclaredAnnotationCriteriaSet):
        class Meta(_UndeclaredAnnotationCriteriaSet.Meta):
            form = PostSuperForm

    annotated = _annotating_hook(events, "hook")

    target = make_django_type(
        "RawUnchangedPostSuperAnnotationTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated)},
    )

    @strawberry.type
    class Query:
        def _answer(self) -> dict[str, object]:
            instance = RawSet(
                data=QueryDict(""),
                queryset=scalar_models.NullableScalarSpecimen.objects.order_by("label"),
            )
            form = instance.form
            return {
                "errors": require_instance(instance.errors, ErrorDict).get_json_data(),
                "valid": instance.is_valid(),
                "same_form": instance.form is form,
                "before_qs": list(events),
                "labels": list(instance.qs.values_list("label", flat=True)),
                "after_qs": list(events),
            }

        answer: dict[str, object] = strawberry.field(
            resolver=_answer,
            graphql_type=strawberry.scalars.JSON,
        )

    finalize_django_types()
    schema = DjangoSchema(
        query=Query,
        types=(target,),
        config=strawberry_config(),
        error_policy={"enabled": False},
    )
    with _MOUNT.serving(schema):
        payload = graphql_payload("query { answer }", url="/graphql-apply-arguments/")
    assert payload == {
        "data": {
            "answer": {
                "errors": {},
                "valid": True,
                "same_form": True,
                "before_qs": expected_events,
                "labels": ["of-child"],
                "after_qs": expected_events,
            },
        },
    }, payload


@pytest.mark.django_db(transaction=True)
def test_raw_logical_domain_error_suppresses_new_bind_owner_and_keeps_safe_sibling() -> None:
    child = cleaned_specimen("child", kept=True)
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    class RawSet(_UndeclaredAnnotationCriteriaSet):
        bad_number = NumberFilter(field_name="signed_big")
        label = CharFilter(field_name="label")

    annotated = _annotating_hook(calls)

    target = make_django_type(
        "RawLogicalErrorSuppressesBindOwnerTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated)},
    )

    @strawberry.type
    class Query:
        def _answer(self) -> dict[str, object]:
            instance = RawSet(
                data={
                    "label": "of-child",
                    "bad_number": "abc",
                    "or_": [{"lag_among": {"in_": ["1 00:00:00"]}}],
                },
                queryset=scalar_models.NullableScalarSpecimen.objects.order_by("label"),
            )
            return {
                "errors": require_instance(instance.errors, ErrorDict).get_json_data(),
                "valid": instance.is_valid(),
                "before_qs": list(calls),
                "labels": list(instance.qs.values_list("label", flat=True)),
                "after_qs": list(calls),
            }

        answer: dict[str, object] = strawberry.field(
            resolver=_answer,
            graphql_type=strawberry.scalars.JSON,
        )

    finalize_django_types()
    schema = DjangoSchema(
        query=Query,
        types=(target,),
        config=strawberry_config(),
        error_policy={"enabled": False},
    )
    with _MOUNT.serving(schema):
        payload = graphql_payload("query { answer }", url="/graphql-apply-arguments/")
    assert payload == {
        "data": {
            "answer": {
                "errors": {"bad_number": [{"message": "Enter a number.", "code": "invalid"}]},
                "valid": False,
                "before_qs": [],
                "labels": ["of-child"],
                "after_qs": [],
            },
        },
    }, payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("operator", ["or_", "and_"])
@pytest.mark.parametrize(
    ("invalid_first", "index"),
    [pytest.param(False, 1, id="False"), pytest.param(True, 0, id="True")],
)
def test_raw_logical_child_error_wins_complete_owner_in_both_arm_orders(
    operator: str,
    index: int,
    *,
    invalid_first: bool,
) -> None:
    child = cleaned_specimen("child", kept=True)
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    class RawSet(_UndeclaredAnnotationCriteriaSet):
        bad_number = NumberFilter(field_name="signed_big")

    annotated = _annotating_hook(calls)

    target = make_django_type(
        "RawLogicalChildErrorBeforeBindOwnerTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated)},
    )

    @strawberry.type
    class Query:
        def _answer(self) -> dict[str, object]:
            bad = {"bad_number": "abc"}
            lag = {"lag_among": {"in_": ["1 00:00:00"]}}
            instance = RawSet(
                data={operator: [bad, lag] if invalid_first else [lag, bad]},
                queryset=scalar_models.NullableScalarSpecimen.objects.order_by("pk"),
            )
            root_errors = require_instance(instance.errors, ErrorDict).get_json_data()
            root_valid = instance.is_valid()
            try:
                _ = instance.qs
            except GraphQLError as error:
                return {
                    "root_errors": root_errors,
                    "root_valid": root_valid,
                    "error": str(error),
                    "extensions": error.extensions,
                    "calls": list(calls),
                }
            raise AssertionError("The logical child must report its native form error")

        answer: dict[str, object] = strawberry.field(
            resolver=_answer,
            graphql_type=strawberry.scalars.JSON,
        )

    finalize_django_types()
    schema = DjangoSchema(
        query=Query,
        types=(target,),
        config=strawberry_config(),
        error_policy={"enabled": False},
    )
    with _MOUNT.serving(schema):
        payload = graphql_payload("query { answer }", url="/graphql-apply-arguments/")
    assert payload == {
        "data": {
            "answer": {
                "root_errors": {},
                "root_valid": True,
                "error": "Invalid filter input",
                "extensions": {
                    "code": "FILTER_INVALID",
                    "errors": {
                        f"{operator}{index}__bad_number": [
                            {"message": "Enter a number.", "code": "invalid"},
                        ],
                    },
                },
                "calls": [],
            },
        },
    }, payload


@pytest.mark.django_db(transaction=True)
def test_whole_consumer_field_on_resolved_flat_column_cleans_before_async_target() -> None:
    child = cleaned_specimen("child", kept=True)
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    class WholeResolvedSet(FilterSet):
        occurred_among = _WholeDurationListFilter(
            field_name="partner__occurred_at",
            lookup_expr="in",
        )

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []

    target_async = _async_annotating_hook(calls)

    target = make_django_type(
        "WholeResolvedAsyncTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(target_async)},
    )
    schema = _schema(
        WholeResolvedSet,
        scalar_models.NullableScalarSpecimen,
        transport="sync",
        fields=("label",),
        targets=(target,),
    )
    _refused(
        _post(
            schema,
            {"occurred_among": {"in_": ["not-a-day"]}},
            transport="sync",
            selection="label",
        ),
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {
                "occurred_among": [
                    {"message": "Use one-day or two-days.", "code": "whole_duration"},
                ],
            },
        },
    )
    assert calls == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "leaf",
    ["stamp_year_path", "stamp_year_lookup", "stamp_alias_year"],
)
def test_sync_flat_annotation_transform_spelling_uses_the_hook_output_field(leaf: str) -> None:
    child = cleaned_specimen("child", kept=True)
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    class StampChildSet(FilterSet):
        stamp_year_path = RangeFilter(field_name="stamp__year", lookup_expr="range")
        stamp_year_lookup = RangeFilter(field_name="stamp", lookup_expr="year__range")
        stamp_alias_year = RangeFilter(field_name="stamp__at", lookup_expr="year__range")

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = []

    class StampParentSet(FilterSet):
        partner = RelatedFilter(StampChildSet, field_name="partner")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []

    def annotated_target(
        cls: type[object],
        rows: QuerySet[Model],
        info: object,
    ) -> QuerySet[Model]:
        del cls, info
        calls.append(rows.db)
        return rows.annotate(
            **{
                ("stamp__at" if leaf == "stamp_alias_year" else "stamp"): django_models.F(
                    "occurred_at",
                ),
            },
        )

    target = make_django_type(
        "StampYearTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_target)},
    )
    schema = _schema(
        StampParentSet,
        scalar_models.NullableScalarSpecimen,
        transport="sync",
        fields=("label",),
        targets=(target,),
    )
    payload = _post(
        schema,
        {f"partner__{leaf}": {"start": str(child.occurred_at.year)}},
        transport="sync",
        selection="label",
    )
    assert payload == {"data": {"rows": [{"label": "of-child"}]}}, payload
    assert calls == ["default"]


def _post_preinspected_projected_member(
    member: str,
    constructor_label: str,
) -> tuple[JSONObject, list[str], list[str]]:
    """Post ``member`` through a preinspected projected child; return payload and both recorders."""
    kept = cleaned_specimen("kept", kept=True)
    for days in (1, 2):
        child = cleaned_specimen(f"child-{days}", kept=True)
        child.parent = kept
        child.occurred_at = kept.occurred_at + datetime.timedelta(days=days)
        child.save(update_fields=["parent", "occurred_at"])
        scalar_models.NullableScalarSpecimen.objects.create(
            label=f"of-child-{days}",
            partner=child,
        )
    calls: list[str] = []

    class PreinspectedChild(_AnnotationCriteriaSet):
        constructor_calls: ClassVar[list[str]] = []

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data, queryset, request=request, prefix=prefix)
            rows = self.queryset
            assert rows is not None
            self.queryset = (
                rows.all()
                .annotate(constructor_label=django_models.F("label"))
                .filter(
                    constructor_label=constructor_label,
                )
            )
            type(self).constructor_calls.append(rows.db)
            self.filters["lag_among"].field.validators.append(_reject_parent_one_day)

    class PreinspectingParent(FilterSet):
        partner = RelatedFilter(PreinspectedChild, field_name="partner")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data, queryset, request=request, prefix=prefix)
            _ = self.filters["partner__lag_among"].field

    annotated_target = _annotating_hook(calls)

    target = make_django_type(
        "PreinspectedAnnotationTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_target)},
    )
    schema = _schema(
        PreinspectingParent,
        scalar_models.NullableScalarSpecimen,
        transport="sync",
        fields=("label",),
        targets=(target,),
    )
    payload = _post(
        schema,
        {"partner__lag_among": {"in_": [member]}},
        transport="sync",
        selection="label",
    )
    return payload, calls, PreinspectedChild.constructor_calls


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("member", "constructor_label", "labels"),
    [
        pytest.param("2 00:00:00", "child-1", [], id="constructor-excludes"),
        pytest.param("2 00:00:00", "child-2", ["of-child-2"], id="constructor-allows"),
    ],
)
def test_preinspected_projected_child_is_promoted_without_losing_constructor_validator(
    member: str,
    constructor_label: str,
    labels: list[str],
) -> None:
    """A promoted preinspected child keeps the rows its constructor scoped, its hook run once.

    The owned validator's refusal is
    ``test_preinspected_projected_child_keeps_its_owned_validator_once_promoted``.
    """
    payload, calls, constructor_calls = _post_preinspected_projected_member(
        member,
        constructor_label,
    )

    assert payload == {"data": {"rows": [{"label": label} for label in labels]}}, payload
    assert calls == ["default"]
    assert constructor_calls == ["default"]


@pytest.mark.django_db(transaction=True)
def test_preinspected_projected_child_keeps_its_owned_validator_once_promoted() -> None:
    """A promoted preinspected child still refuses a reserved member by its owned validator."""
    payload, calls, constructor_calls = _post_preinspected_projected_member(
        "1 00:00:00",
        "child-1",
    )

    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {
                "partner__lag_among": [
                    {"message": "Parent reserved one day.", "code": "parent_reserved"},
                ],
            },
        },
    )
    assert calls == ["default"]
    assert constructor_calls == ["default"]


def _projected_method_timing_schema(
    family: str,
    hook: str,
) -> tuple[DjangoSchema, list[str], list[object]]:
    """Build a parent whose projected child method records its value; return schema and recorders.

    ``hook`` names the target type's ``get_queryset``: ``sync`` and ``async`` record ``hook``
    as an annotating owner, ``async-only`` is an async hook a sync request may not await.
    """
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    events: list[str] = []
    received: list[object] = []
    filter_class = ListFilter if family == "list" else RangeFilter
    lookup = "in" if family == "list" else "range"

    class MethodChild(FilterSet):
        lag_sent = filter_class(field_name="lag", lookup_expr=lookup, method="filter_lag_sent")
        lag_among = ListFilter(field_name="lag", lookup_expr="in")

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = []

        def filter_lag_sent(
            self,
            queryset: QuerySet[Model],
            name: str,
            value: object,
        ) -> QuerySet[Model]:
            del name
            received.append(value)
            events.append("method")
            return queryset.filter(label="child")

    class MethodParent(FilterSet):
        partner = RelatedFilter(MethodChild, field_name="partner")
        own_number = NumberFilter(field_name="signed_big")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []
            form = _recording_form(events)

    async def async_only_target(
        cls: type[object],
        rows: QuerySet[Model],
        info: object,
    ) -> QuerySet[Model]:
        del cls, info
        events.append("hook")
        return rows

    hooks = {
        "sync": _annotating_hook(events, "hook"),
        "async": _async_annotating_hook(events, "hook"),
        "async-only": async_only_target,
    }
    target = make_django_type(
        "MethodTimingTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(hooks[hook])},
    )
    schema = _schema(
        MethodParent,
        scalar_models.NullableScalarSpecimen,
        transport="async" if hook == "async" else "sync",
        fields=("label",),
        targets=(target,),
    )
    return schema, events, received


#: Each projected method family: the criterion sent and the value the method receives.
_METHOD_FAMILIES = pytest.mark.parametrize(
    ("family", "criterion", "value"),
    [
        pytest.param("list", {"in_": ["sent"]}, ["sent"], id="list"),
        pytest.param("range", {"start": "sent", "end": "sent"}, ["sent", "sent"], id="range"),
    ],
)


@pytest.mark.django_db(transaction=True)
@_METHOD_FAMILIES
@pytest.mark.parametrize(
    (
        "hook",
        "transport",
        "sibling",
        "events_expected",
    ),
    [
        pytest.param("sync", "sync", {}, ["form.clean", "hook", "method"], id="valid"),
        pytest.param("async", "async", {}, ["hook", "form.clean", "method"], id="async-valid"),
        pytest.param(
            "sync",
            "sync",
            {"partner__lag_among": {"in_": ["1 00:00:00"]}},
            ["hook", "form.clean", "method"],
            id="sibling-valid",
        ),
    ],
)
def test_projected_method_values_keep_ordinary_sync_flat_hook_timing(
    family: str,
    criterion: JSONObject,
    value: list[str],
    hook: str,
    transport: str,
    sibling: JSONObject,
    events_expected: list[str],
) -> None:
    """A projected method receives its cleaned value after the flat hook timing its owner keeps.

    A native error beside it is
    ``test_projected_method_values_never_run_behind_a_native_error_on_the_same_form``.
    """
    schema, events, received = _projected_method_timing_schema(family, hook)

    payload = _post(
        schema,
        {"partner__lag_sent": criterion, **sibling},
        transport=transport,
        selection="label",
    )

    assert payload == {"data": {"rows": [{"label": "of-child"}]}}, payload
    assert events == events_expected
    assert received == [value]


@pytest.mark.django_db(transaction=True)
@_METHOD_FAMILIES
@pytest.mark.parametrize(
    ("logical", "key", "events_expected"),
    [
        pytest.param(False, "own_number", ["form.clean"], id="direct"),
        pytest.param(True, "or_0__own_number", ["form.clean", "form.clean"], id="logical"),
    ],
)
def test_projected_method_values_never_run_behind_a_native_error_on_the_same_form(
    family: str,
    criterion: JSONObject,
    value: list[str],
    key: str,
    events_expected: list[str],
    *,
    logical: bool,
) -> None:
    """A native error beside a projected method refuses before the hook or the method runs."""
    del value
    schema, events, received = _projected_method_timing_schema(family, "async-only")
    where: JSONObject = {"partner__lag_sent": criterion, "own_number": "abc"}

    payload = _post(
        schema,
        {"or_": [where]} if logical else where,
        transport="sync",
        selection="label",
    )

    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {key: [{"message": "Enter a number.", "code": "invalid"}]},
        },
    )
    assert events == events_expected
    assert received == []


def _post_materialized_range_bound(
    owner: str,
    transport: str,
    days: int,
) -> tuple[JSONObject, list[str]]:
    """Post a ``days`` range through a parent whose ``owner`` materializes the bound field."""
    kept = cleaned_specimen("kept", kept=True)
    for child_days in (1, 2):
        child = cleaned_specimen(f"child-{child_days}", kept=True)
        child.parent = kept
        child.occurred_at = kept.occurred_at + datetime.timedelta(days=child_days)
        child.save(update_fields=["parent", "occurred_at"])
        scalar_models.NullableScalarSpecimen.objects.create(
            label=f"of-{'one' if child_days == 1 else 'two'}-days",
            partner=child,
        )
    events: list[str] = []

    class MaterializedRangeParent(FilterSet):
        partner = RelatedFilter(_AnnotationCriteriaSet, field_name="partner")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []
            form = _recording_form(events)

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data, queryset, request=request, prefix=prefix)
            if owner == "filter":
                field = self.filters["partner__lag_span"].field
                assert isinstance(field, RangeField)
                field.bound_field = FormDurationField()
            else:
                field = self.form.fields["partner__lag_span"]
                assert isinstance(field, RangeField)
                field.bound_field = FormDurationField()
            assert isinstance(field, RangeField)
            bound = field.bound_field
            assert isinstance(bound, FormField)
            bound.validators.append(_reject_one_day)
            _ = self.form

    annotated_sync = _annotating_hook(events, "hook")
    annotated_async = _async_annotating_hook(events, "hook")

    target = make_django_type(
        "MaterializedRangeTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={
            "get_queryset": classmethod(
                annotated_async if transport == "async" else annotated_sync,
            ),
        },
    )
    schema = _schema(
        MaterializedRangeParent,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    bound = f"{days} 00:00:00"
    payload = _post(
        schema,
        {"partner__lag_span": {"start": bound, "end": bound}},
        transport=transport,
        selection="label",
    )
    return payload, events


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("owner", ["form", "filter"])
@pytest.mark.parametrize("transport", ["async", "sync"])
def test_filter_or_materialized_form_keeps_its_owned_range_bound_validator(
    owner: str,
    transport: str,
) -> None:
    """A bound validator the filter or the materialized form owns refuses a reserved range.

    The range it admits filters in
    ``test_filter_or_materialized_form_filters_a_range_its_owned_bound_validator_admits``.
    """
    payload, events = _post_materialized_range_bound(owner, transport, 1)

    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {
                "partner__lag_span": [
                    {"message": "One day is reserved.", "code": "reserved"},
                ],
            },
        },
    )
    assert events == ["form.clean"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("owner", ["form", "filter"])
@pytest.mark.parametrize("transport", ["async", "sync"])
def test_filter_or_materialized_form_filters_a_range_its_owned_bound_validator_admits(
    owner: str,
    transport: str,
) -> None:
    """A range the owned bound validator admits is cleaned, then filters through the hook."""
    payload, events = _post_materialized_range_bound(owner, transport, 2)

    assert payload == {"data": {"rows": [{"label": "of-two-days"}]}}, payload
    assert events == ["form.clean", "hook"]


def _post_owned_inner_range(
    member: str,
    sibling: JSONObject,
) -> tuple[JSONObject, list[str], list[str]]:
    """Post a ``member`` range, plus ``sibling``, through a child owning its bound validator."""
    kept = cleaned_specimen("kept", kept=True)
    for days in (1, 2):
        child = cleaned_specimen(f"child-{days}", kept=True)
        child.parent = kept
        child.occurred_at = kept.occurred_at + datetime.timedelta(days=days)
        child.save(update_fields=["parent", "occurred_at"])
        scalar_models.NullableScalarSpecimen.objects.create(
            label=f"of-{'one' if days == 1 else 'two'}",
            partner=child,
        )
    events: list[str] = []

    class OwnedChild(_AnnotationCriteriaSet):
        constructor_calls: ClassVar[list[str]] = []

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data, queryset, request=request, prefix=prefix)
            rows = self.queryset
            assert rows is not None
            type(self).constructor_calls.append(rows.db)
            field = self.filters["lag_span"].field
            assert isinstance(field, RangeField)
            field.bound_field = FormDurationField(validators=[_reject_one_day])

    class OwnedParent(FilterSet):
        partner = RelatedFilter(OwnedChild, field_name="partner")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []
            form = _recording_form(events)

    annotated_target = _annotating_hook(events, "hook")

    target = make_django_type(
        "OwnedChildPromotionTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_target)},
    )
    schema = _schema(
        OwnedParent,
        scalar_models.NullableScalarSpecimen,
        transport="sync",
        fields=("label",),
        targets=(target,),
    )
    where: JSONObject = {"partner__lag_span": {"start": member, "end": member}, **sibling}
    payload = _post(schema, where, transport="sync", selection="label")
    return payload, events, OwnedChild.constructor_calls


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("sibling", "events_expected"),
    [
        pytest.param(
            {"partner__kids_among": {"in_": ["0"]}},
            ["hook", "form.clean"],
            id="owned-inner-survives-promotion",
        ),
        pytest.param({}, ["form.clean"], id="owned-inner-keeps-necessary-owner"),
    ],
)
def test_projected_child_inner_range_validator_survives_sibling_promotion(
    sibling: JSONObject,
    events_expected: list[str],
) -> None:
    """A child's owned inner range validator refuses a reserved range, promoted by a sibling or not.

    The admitted range is
    ``test_projected_child_inner_range_validator_admits_its_range_beside_a_promoting_sibling``.
    """
    payload, events, constructor_calls = _post_owned_inner_range("1 00:00:00", sibling)

    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {
                "partner__lag_span": [
                    {"message": "One day is reserved.", "code": "reserved"},
                ],
            },
        },
    )
    assert constructor_calls == ["default"]
    assert events == events_expected


@pytest.mark.django_db(transaction=True)
def test_projected_child_inner_range_validator_admits_its_range_beside_a_promoting_sibling() -> (
    None
):
    """A range the owned inner validator admits filters beside a sibling that promotes the child."""
    payload, events, constructor_calls = _post_owned_inner_range(
        "2 00:00:00",
        {"partner__kids_among": {"in_": ["0"]}},
    )

    assert payload == {"data": {"rows": [{"label": "of-two"}]}}, payload
    assert constructor_calls == ["default"]
    assert events == ["hook", "form.clean"]


def _post_multihop_flat_annotation_member(member: str) -> tuple[JSONObject, list[str]]:
    """Post ``member`` to a flat annotation two hops away; return payload and hook events."""
    branch = models.Branch.objects.create(name="West")
    shelf = models.Shelf.objects.create(branch=branch, code="west")
    models.Book.objects.create(shelf=shelf, title="matching-book")
    events: list[str] = []

    class BranchCriteria(FilterSet):
        name_lengths = ListFilter(field_name="name_len", lookup_expr="in")

        class Meta:
            model = models.Branch
            fields = []

    class ShelfCriteria(FilterSet):
        branch = RelatedFilter(BranchCriteria, field_name="branch")

        class Meta:
            model = models.Shelf
            fields = []

    class BookCriteria(FilterSet):
        shelf = RelatedFilter(ShelfCriteria, field_name="shelf")
        branch_name_lengths = ListFilter(field_name="shelf__branch__name_len", lookup_expr="in")

        class Meta:
            model = models.Book
            fields = []
            form = _recording_form(events)

    def shelf_hook(cls: type[object], rows: QuerySet[Model], info: object) -> QuerySet[Model]:
        del cls, info
        events.append("shelf-hook")
        return rows

    def branch_hook(cls: type[object], rows: QuerySet[Model], info: object) -> QuerySet[Model]:
        del cls, info
        events.append("branch-hook")
        return rows.annotate(name_len=Length("name"))

    shelf_type = make_django_type(
        "OwnedAnnotationShelf",
        models.Shelf,
        ("code",),
        node=False,
        namespace_extra={"get_queryset": classmethod(shelf_hook)},
    )
    branch_type = make_django_type(
        "OwnedAnnotationBranch",
        models.Branch,
        ("name",),
        node=False,
        namespace_extra={"get_queryset": classmethod(branch_hook)},
    )
    schema = _schema(
        BookCriteria,
        models.Book,
        transport="sync",
        fields=("title",),
        targets=(shelf_type, branch_type),
    )
    payload = _post(
        schema,
        {"branch_name_lengths": {"in_": [member]}},
        transport="sync",
        selection="title",
    )
    return payload, events


@pytest.mark.django_db(transaction=True)
def test_multihop_flat_annotation_prepares_only_its_owning_hop() -> None:
    """A valid member prepares the owning hop, then the earlier hop runs at application.

    The invalid member is
    ``test_multihop_flat_annotation_prepares_its_owning_hop_before_an_invalid_form``.
    """
    payload, events = _post_multihop_flat_annotation_member("4")

    assert payload == {"data": {"rows": [{"title": "matching-book"}]}}, payload
    assert events == ["branch-hook", "form.clean", "shelf-hook"]


@pytest.mark.django_db(transaction=True)
def test_multihop_flat_annotation_prepares_its_owning_hop_before_an_invalid_form() -> None:
    """An invalid member prepares only the owning hop before the form refuses it."""
    payload, events = _post_multihop_flat_annotation_member("junk")

    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {
                "branch_name_lengths": [
                    {"message": "Enter a number.", "code": "invalid"},
                ],
            },
        },
    )
    assert events == ["branch-hook", "form.clean"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_flat_nested_and_logical_annotation_leaves_share_one_target_hook(
    transport: str,
) -> None:
    """One declared hop supplies every active spelling's annotated form field."""
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    annotated_once = _annotating_hook(calls)

    target = make_django_type(
        "OnceAnnotatedPartnerTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_once)},
    )
    schema = _schema(
        _PartnerAnnotationCriteriaSet,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    assert calls == []
    payload = _post(
        schema,
        {
            "or_": [
                {
                    "partner": {"lag_among": {"in_": ["1 00:00:00"]}},
                    "partner__kids_among": {"in_": ["0"]},
                },
                {"partner__lag_span": {"start": "1 00:00:00"}},
            ],
        },
        transport=transport,
        selection="label",
    )
    assert payload == {"data": {"rows": [{"label": "of-child"}]}}, payload
    assert calls == ["default"]


@pytest.mark.django_db(transaction=True)
def test_a_flat_annotation_field_awaits_its_async_only_target_hook() -> None:
    """Flat form cleaning uses the target rows awaited by the async apply path."""
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    calls: list[str] = []

    annotated_async = _async_annotating_hook(calls)

    target = make_django_type(
        "AsyncAnnotatedPartnerTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(annotated_async)},
    )
    schema = _schema(
        _PartnerAnnotationCriteriaSet,
        scalar_models.NullableScalarSpecimen,
        transport="async",
        fields=("label",),
        targets=(target,),
    )
    assert calls == []
    payload = _post(
        schema,
        {"partner__lag_among": {"in_": ["1 00:00:00"]}},
        transport="async",
        selection="label",
    )
    assert payload == {"data": {"rows": [{"label": "of-child"}]}}, payload
    assert calls == ["default"]


class _ReadingFiltersSet(FilterSet):
    """A consumer constructor that materializes the filters it inspects."""

    def __init__(
        self,
        data: Mapping[str, object] | None = None,
        queryset: QuerySet[Model] | None = None,
        *,
        request: HttpRequest | None = None,
        prefix: str | None = None,
    ) -> None:
        super().__init__(data, queryset, request=request, prefix=prefix)
        assert self.filters


def _expanded_set(base: type[FilterSet]) -> type[FilterSet]:

    class FinesEmailPatronFilter(base):
        fines = RangeFilter(field_name="lifetime_fines_cents", lookup_expr="range")
        emails = ListFilter(field_name="email", lookup_expr="in")
        picks = MultipleChoiceFilter(field_name="email", choices=[("a@x.test", "a@x.test")])
        name = CharFilter(field_name="name")

        class Meta:
            model = models.Patron
            fields = []

    class FinesEmailLoanFilter(FilterSet):
        patron = RelatedFilter(FinesEmailPatronFilter, field_name="patron")

        class Meta:
            model = models.Loan
            fields = []

    return FinesEmailLoanFilter


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("settled", [False, True], ids=["plain-child", "child-init"])
@pytest.mark.parametrize(
    ("value", "message"),
    [
        (
            {"patron__fines": [1, 5]},
            (
                "RangeFilter consumes a range input with only 'start' / 'end' axes for its "
                "'patron__fines' input, but received list [1, 5]; send a mapping or input object "
                "with 'start' / 'end' (generated filter inputs reject this shape during GraphQL validation)."
            ),
        ),
        (
            {"patron__emails": "abc"},
            (
                "ListFilter consumes a list of values for its 'patron__email' input, but received a "
                "non-list container (str 'abc') for the list input; send a list (generated "
                "filter inputs deliver a list after GraphQL coercion)."
            ),
        ),
        (
            {"patron__picks": "abc"},
            (
                "MultipleChoiceFilter consumes a list of values for its 'patron__email' input, but "
                "received a non-list container (str 'abc') for the multiple-choice list; send a list "
                "(generated filter inputs deliver a list after GraphQL coercion)."
            ),
        ),
        (
            {"patron__name": {"exact": {"k": "v"}}},
            (
                "FilterSet {owner}: filter 'patron__name' received a dict value ({{'k': 'v'}}) but "
                "CharFilter consumes a single scalar form key. A dict value here would be splatted "
                "into unknown form-data keys the form silently ignores, dropping the filter. Pass "
                "the schema value shape for this filter (a scalar, a list, or a range {{start, end}} "
                "input on a RangeFilter primitive)."
            ),
        ),
    ],
    ids=[
        "range",
        "list",
        "multiple-choice",
        "dict",
    ],
)
def test_an_expanded_malformed_argument_names_the_consumers_original_filter_class(
    transport: str,
    *,
    settled: bool,
    value: JSONObject,
    message: str,
) -> None:
    target = _expanded_set(_ReadingFiltersSet if settled else FilterSet)
    patron_type = make_django_type("ExpandedPatronTarget", models.Patron, ("name",), node=False)
    schema = _schema(
        target,
        models.Loan,
        transport=transport,
        fields=("id",),
        targets=(patron_type,),
    )
    expected = message.format(owner=target.__qualname__)
    _refused(_post(schema, value, transport=transport, selection="id"), expected)


def _post_nested_criteria(transport: str, cap: int, nesting: int) -> tuple[JSONObject, str]:
    """Post ``nesting`` ``and_`` levels to a set capped at ``cap``; return payload and set name."""
    models.Branch.objects.create(name="match")
    models.Branch.objects.create(name="decoy")

    class BudgetedBranchFilter(FilterSet):
        _MAX_LOGIC_DEPTH = cap

        class Meta:
            model = models.Branch
            fields = {"name": ["exact"]}

    criteria: JSONObject = {"name": "match"}
    for _ in range(nesting):
        criteria = {"and_": [criteria]}
    schema = _schema(
        BudgetedBranchFilter,
        models.Branch,
        transport=transport,
        resource_policy={"max_value_depth": 64},
    )
    return _post(schema, criteria, transport=transport), BudgetedBranchFilter.__qualname__


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("cap", "nesting"),
    [(8, 8), (32, 12)],
    ids=["default-boundary", "raised-consumer-budget"],
)
def test_the_consumer_depth_budget_applies_to_json_criteria_before_rows_are_served(
    transport: str,
    cap: int,
    nesting: int,
) -> None:
    """JSON criteria nested within the consumer's ``_MAX_LOGIC_DEPTH`` filter the rows.

    Past it: ``test_the_consumer_depth_budget_refuses_json_criteria_nested_past_it``.
    """
    payload, _ = _post_nested_criteria(transport, cap, nesting)

    assert payload == {"data": {"rows": [{"name": "match"}]}}, payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_the_consumer_depth_budget_refuses_json_criteria_nested_past_it(transport: str) -> None:
    """JSON criteria nested past the default ``_MAX_LOGIC_DEPTH`` are refused before any row."""
    payload, owner = _post_nested_criteria(transport, 8, 12)

    _refused(
        payload,
        f"FilterSet {owner}: logical-branch nesting exceeded "
        "_MAX_LOGIC_DEPTH=8. Flatten the filter input or split into multiple queries.",
    )


class _RefusingSqlLookup(Lookup[object]):
    """An installed consumer lookup whose own SQL compiler raises a TypeError."""

    lookup_name = "refuses_sql"

    @override
    def as_sql(self, compiler: object, connection: object) -> NoReturn:
        raise TypeError("consumer lookup")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_consumer_lookup_compiler_type_error_keeps_its_own_verdict(transport: str) -> None:
    with register_lookup(django_models.DateTimeField, _RefusingSqlLookup):

        class RefusingSqlFilter(FilterSet):
            stamped = DateTimeFilter(field_name="occurred_at", lookup_expr="refuses_sql")

            class Meta:
                model = scalar_models.ScalarSpecimen
                fields = []

        schema = _schema(
            RefusingSqlFilter,
            scalar_models.ScalarSpecimen,
            transport=transport,
            fields=("label",),
        )
        assert _post(schema, {}, transport=transport, selection="label") == {"data": {"rows": []}}
        _refused(
            _post(
                schema,
                {
                    "stamped": datetime.datetime(
                        2021,
                        1,
                        1,
                        tzinfo=datetime.timezone.utc,
                    ).isoformat(),
                },
                transport=transport,
                selection="label",
            ),
            "consumer lookup",
        )


def _gate_first_set() -> type[FilterSet]:
    class GateFirstFilter(FilterSet):
        email_must_have_at_sign = CharFilter(field_name="email", method="filter_email")

        class Meta:
            model = models.Patron
            fields = {"name": ["exact"]}

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data, queryset, request=request, prefix=prefix)
            email_filter = self.filters["email_must_have_at_sign"]
            email_filter.field.validators.append(_validate_email_must_have_at_sign)

        def filter_email(
            self,
            queryset: QuerySet[models.Patron],
            _name: str,
            value: str,
        ) -> QuerySet[models.Patron]:
            return queryset.filter(email=value)

        def check_name_permission(self, request: object) -> None:
            user = read_attr(request, "user", None)
            if not user or not read_attr(user, "is_staff", None):
                raise GraphQLError("gate-first-nope")

    return GateFirstFilter


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("viewer", "expected"),
    [
        pytest.param("anonymous", _refusal("gate-first-nope"), id="anonymous"),
        pytest.param(
            "staff",
            _filter_invalid(
                {"email_must_have_at_sign": [{"message": "missing @", "code": "missing_at_sign"}]},
            ),
            id="staff",
        ),
    ],
)
def test_permission_verdict_precedes_form_validation_for_the_same_invalid_input(
    transport: str,
    viewer: str,
    expected: JSONObject,
) -> None:
    create_users(1)
    models.Patron.objects.create(name="P", email="p@x.io")
    client = AsyncClient() if transport == "async" else Client()
    if viewer == "staff":
        client.force_login(User.objects.get(username="staff_1"))
    schema = _schema(_gate_first_set(), models.Patron, transport=transport)
    payload = _post(
        schema,
        {"name": {"exact": "P"}, "email_must_have_at_sign": "no-at-sign"},
        transport=transport,
        client=client,
    )
    assert payload == expected, payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("operator", "value", "detail"),
    [
        (
            "or_",
            {"name": {"exact": "x"}},
            (
                "logical branch 'or' takes a list of filter inputs, got a dict. Wrap the "
                "clauses as 'or: [{...}]'."
            ),
        ),
        (
            "not_",
            [{"name": {"exact": "x"}}],
            (
                "logical branch 'not' takes a single filter input, got a list. Wrap the "
                "clause as 'not: {...}', not a list."
            ),
        ),
        (
            "not_",
            "name",
            (
                "logical branch 'not' takes filter inputs, got a str ('name'). Each clause "
                "must be a dict or filter-input object, not a scalar."
            ),
        ),
        (
            "or_",
            ["name"],
            (
                "logical branch 'or' takes filter inputs, got a str ('name'). Each clause "
                "must be a dict or filter-input object, not a scalar."
            ),
        ),
        (
            "and_",
            [42],
            (
                "logical branch 'and' takes filter inputs, got a int (42). Each clause must "
                "be a dict or filter-input object, not a scalar."
            ),
        ),
    ],
    ids=[
        "or-container",
        "not-container",
        "not-element",
        "or-element",
        "and-element",
    ],
)
def test_malformed_json_logical_criteria_refuse_the_container_or_element_that_was_sent(
    transport: str,
    operator: str,
    value: object,
    detail: str,
) -> None:
    models.Branch.objects.create(name="must not be returned")
    filterset = _branch_filter()
    schema = _schema(filterset, models.Branch, transport=transport)
    _refused(
        _post(schema, {operator: value}, transport=transport),
        f"FilterSet {filterset.__qualname__}: {detail}",
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("value", "detail"),
    [
        (
            "match",
            (
                "filter input field 'name' has no exact lookup to take a bare value (lookups:"
                " ['i_contains', 'i_starts_with']); pass an operator bag."
            ),
        ),
        (
            {"gt": "match"},
            (
                "filter input field 'name' has no 'gt' lookup (lookups: ['i_contains', "
                "'i_starts_with']); it would apply nothing."
            ),
        ),
    ],
    ids=["no-bare-exact", "no-requested-lookup"],
)
def test_an_explicit_pattern_only_head_refuses_an_unpublished_lookup(
    transport: str,
    value: object,
    detail: str,
) -> None:
    models.Branch.objects.create(name="alpha-match")
    models.Branch.objects.create(name="other")

    class PatternBranchFilter(FilterSet):
        class Meta:
            model = models.Branch
            fields = {"name": ["icontains", "istartswith"]}

    schema = _schema(PatternBranchFilter, models.Branch, transport=transport)
    assert _post(schema, {"name": {"i_contains": "match"}}, transport=transport) == {
        "data": {"rows": [{"name": "alpha-match"}]},
    }
    _refused(
        _post(schema, {"name": value}, transport=transport),
        f"FilterSet {PatternBranchFilter.__qualname__}: {detail}",
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_nested_logic_and_real_related_hops_share_the_same_depth_budget(transport: str) -> None:
    from apps.kanban import filters as kanban_filters  # noqa: PLC0415 - reloaded declarations
    from apps.kanban import models as kanban_models  # noqa: PLC0415 - reloaded declarations

    filterset = kanban_filters.CardFilter
    criteria: JSONObject = {"number": {"exact": 21}}
    for _ in range(filterset._MAX_LOGIC_DEPTH + 2):
        criteria = {"or_": [{"dependencies": {"some": criteria}}]}
    schema = _schema(
        filterset,
        kanban_models.Card,
        transport=transport,
        fields=("number",),
        resource_policy={"max_value_depth": 64},
    )
    assert _post(schema, {}, transport=transport, selection="number") == {
        "data": {
            "rows": [
                {"number": card.number} for card in kanban_models.Card.objects.order_by("pk")
            ],
        },
    }
    _refused(
        _post(schema, criteria, transport=transport, selection="number"),
        f"FilterSet {filterset.__qualname__}: logical-branch nesting exceeded "
        f"_MAX_LOGIC_DEPTH={filterset._MAX_LOGIC_DEPTH}. Flatten the filter input or split "
        "into multiple queries.",
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("criteria", "detail"),
    [
        (
            {"or": {"name": {"exact": "match"}}},
            (
                "logical branch 'or' takes a list of filter inputs, got a dict. Wrap the "
                "clauses as 'or: [{...}]'."
            ),
        ),
        (
            {"not": "name"},
            (
                "logical branch 'not' takes filter inputs, got a str ('name'). Each clause "
                "must be a dict or filter-input object, not a scalar."
            ),
        ),
        (
            {"or": ["name"]},
            (
                "logical branch 'or' takes filter inputs, got a str ('name'). Each clause "
                "must be a dict or filter-input object, not a scalar."
            ),
        ),
        (
            {"and": [42]},
            (
                "logical branch 'and' takes filter inputs, got a int (42). Each clause must "
                "be a dict or filter-input object, not a scalar."
            ),
        ),
    ],
    ids=[
        "container",
        "not-element",
        "or-element",
        "and-element",
    ],
)
def test_a_directly_constructed_set_refuses_malformed_logic_over_http(
    criteria: JSONObject,
    detail: str,
) -> None:
    """The public constructor/.qs path validates a raw logical tree before returning rows."""
    models.Branch.objects.create(name="match")
    models.Branch.objects.create(name="decoy")
    filterset = _branch_filter()
    schema = _schema(filterset, models.Branch, transport="sync", direct=True)
    assert _post(schema, {"name": "match"}, transport="sync") == {
        "data": {"rows": [{"name": "match"}]},
    }
    _refused(
        _post(schema, criteria, transport="sync"),
        f"FilterSet {filterset.__qualname__}: {detail}",
    )


def _post_required_upstream_range(value: JSONObject) -> JSONObject:
    """Post ``value`` to an upstream ``RangeFilter`` declared ``required=True``."""
    models.Patron.objects.create(name="inside", email="in@example.test", lifetime_fines_cents=3)
    models.Patron.objects.create(name="outside", email="out@example.test", lifetime_fines_cents=9)

    class RequiredRangeFilter(FilterSet):
        fines = UpstreamRangeFilter(field_name="lifetime_fines_cents", required=True)

        class Meta:
            model = models.Patron
            fields = []

    return _post(
        _schema(RequiredRangeFilter, models.Patron, transport="sync"),
        {"fines": value},
        transport="sync",
    )


@pytest.mark.django_db
def test_a_required_upstream_range_reads_the_keys_its_real_widget_requires() -> None:
    """Upstream ``RangeField`` accepts both supplied bounds of a required range.

    An absent bound is refused in
    ``test_a_required_upstream_range_refuses_a_bound_its_real_widget_requires``.
    """
    payload = _post_required_upstream_range({"start": 1, "end": 5})

    assert payload == {"data": {"rows": [{"name": "inside"}]}}, payload


@pytest.mark.django_db
@pytest.mark.parametrize("value", [{"end": 5}, {}], ids=["end-only", "no-bound"])
def test_a_required_upstream_range_refuses_a_bound_its_real_widget_requires(
    value: JSONObject,
) -> None:
    """Upstream ``RangeField`` refuses a required range missing a bound its widget requires."""
    payload = _post_required_upstream_range(value)

    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {"fines": [{"message": "This field is required.", "code": "required"}]},
        },
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_declared_head_refuses_an_extra_lookup_after_an_active_valid_lookup(
    transport: str,
) -> None:
    """A consumer-declared head cannot quietly drop its second, unpublished lookup."""
    models.Branch.objects.create(name="alpha-match")
    models.Branch.objects.create(name="other")

    class DeclaredBranchFilter(FilterSet):
        custom = CharFilter(field_name="name", lookup_expr="icontains")

        class Meta:
            model = models.Branch
            fields = {"name": ["exact"]}

    schema = _schema(DeclaredBranchFilter, models.Branch, transport=transport)
    assert _post(schema, {"custom": {"i_contains": "match"}}, transport=transport) == {
        "data": {"rows": [{"name": "alpha-match"}]},
    }
    _refused(
        _post(
            schema,
            {"custom": {"i_contains": "match", "starts_with": "m"}},
            transport=transport,
        ),
        f"FilterSet {DeclaredBranchFilter.__qualname__}: filter input field 'custom' has no "
        "'starts_with' lookup (lookups: ['i_contains']); it would apply nothing.",
    )


def _post_to_plain_cached_consumer_form(
    transport: str,
    criteria: JSONObject,
) -> tuple[JSONObject, list[Form], list[Form]]:
    """Post ``criteria`` to a set caching its consumer form; return payload, forms built, cleans."""
    cleaned_specimen("kept", kept=True)
    models.Branch.objects.create(name="choice")
    forms_built: list[Form] = []
    cleans: list[Form] = []

    class ConsumerForm(Form):
        @override
        def full_clean(self) -> None:
            cleans.append(self)
            super().full_clean()

    class Criteria(FilterSet):
        pick = ModelMultipleChoiceFilter(
            field_name="label",
            queryset=models.Branch.objects.all(),
            to_field_name="name",
        )

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = {"occurred_on": ["year__gt"], "signed_big": ["exact"]}
            form = ConsumerForm

        @property
        @override
        def form(self) -> Form:
            if not hasattr(self, "_consumer_form"):
                self._consumer_form = self.get_form_class()(self.data, prefix=self.form_prefix)
                forms_built.append(self._consumer_form)
            return self._consumer_form

    schema = _schema(
        Criteria,
        scalar_models.ScalarSpecimen,
        transport=transport,
        fields=("label",),
    )
    payload = _post(schema, criteria, transport=transport, selection="label")
    assert all(any(form is owned for owned in forms_built) for form in cleans)
    return payload, forms_built, cleans


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_plain_cached_consumer_form_uses_the_complete_apply_protocol(transport: str) -> None:
    """A cached consumer form filters valid criteria, each built form cleaned once.

    Its refusals are
    ``test_plain_cached_consumer_form_refuses_through_the_complete_apply_protocol``.
    """
    payload, forms_built, cleans = _post_to_plain_cached_consumer_form(
        transport,
        {"occurred_on": {"year_gt": "2000"}, "or_": [{"signed_big": "7"}]},
    )

    assert payload == {"data": {"rows": [{"label": "kept"}]}}, payload
    assert len(forms_built) == 2
    assert len(cleans) == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    (
        "criteria",
        "key",
        "message",
        "built",
        "cleaned",
    ),
    [
        pytest.param(
            {"occurred_on": {"year_gt": "99999"}},
            "occurred_on__year__gt",
            "Enter a value the database can represent.",
            1,
            1,
            id="year",
        ),
        pytest.param(
            {"pick": ["\ud800"]},
            "pick",
            "Text contains invalid Unicode (unpaired surrogate code points).",
            1,
            0,
            id="text",
        ),
        pytest.param(
            {"or_": [{"signed_big": "abc"}]},
            "or_0__signed_big",
            "Enter a number.",
            2,
            2,
            id="arm",
        ),
    ],
)
def test_plain_cached_consumer_form_refuses_through_the_complete_apply_protocol(
    transport: str,
    criteria: JSONObject,
    key: str,
    message: str,
    built: int,
    cleaned: int,
) -> None:
    """A cached consumer form's refusal is ``FILTER_INVALID`` on its key, forms built and cleaned."""
    payload, forms_built, cleans = _post_to_plain_cached_consumer_form(transport, criteria)

    assert payload == _filter_invalid({key: [{"message": message, "code": "invalid"}]}), payload
    assert len(forms_built) == built
    assert len(cleans) == cleaned


def _post_through_consumer_range_parser(
    transport: str,
    start: str,
    owner: str,
) -> tuple[JSONObject, list[str]]:
    """Post a ``start`` bound to a consumer ``RangeField`` parser over a hooked target.

    ``owner`` names the target's hook: ``sync`` or ``async`` annotating owner.
    """
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    events: list[str] = []

    class CompleteRangeField(RangeField):
        @override
        def to_python(self, value: object) -> object:
            events.append("parser")
            if value in self.empty_values:
                return None
            values = require(value, is_list_or_tuple)
            return [
                None if bound is None else FormDurationField().clean(bound) for bound in values
            ]

    class CompleteRangeFilter(RangeFilter):
        field_class = CompleteRangeField

    class Criteria(FilterSet):
        lag = CompleteRangeFilter(field_name="partner__lag", lookup_expr="range")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []

    async_owner = _async_annotating_hook(events, "hook")
    sync_owner = _annotating_hook(events, "hook")

    target = make_django_type(
        "CompleteRangeParserOwner",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={
            "get_queryset": classmethod(
                async_owner if owner == "async" else sync_owner,
            ),
        },
    )
    schema = _schema(
        Criteria,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    payload = _post(
        schema,
        {"lag": {"start": start}},
        transport=transport,
        selection="label",
    )
    return payload, events


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("transport", "owner"),
    [("sync", "sync"), ("async", "async")],
    ids=["sync", "async"],
)
def test_consumer_range_parser_owns_native_validation_before_annotation_hook(
    transport: str,
    owner: str,
) -> None:
    """A consumer range parser cleans a valid bound before the annotation hook runs.

    The invalid bound is
    ``test_consumer_range_parser_refuses_an_invalid_bound_before_any_annotation_hook``.
    """
    payload, events = _post_through_consumer_range_parser(transport, "1 00:00:00", owner)

    assert payload == {"data": {"rows": [{"label": "of-child"}]}}, payload
    assert events == ["parser", "hook"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_consumer_range_parser_refuses_an_invalid_bound_before_any_annotation_hook(
    transport: str,
) -> None:
    """An invalid bound is the consumer parser's ``FILTER_INVALID``; an async-only hook never runs."""
    payload, events = _post_through_consumer_range_parser(transport, "not-a-duration", "async")

    assert payload == _filter_invalid(
        {"lag": [{"message": "Enter a valid duration.", "code": "invalid"}]},
    ), payload
    assert events == ["parser"]


def _inactive_missing_parser_schema(transport: str, empty: str) -> tuple[DjangoSchema, list[str]]:
    """Build a set whose ``lag`` leaf is left ``empty``; return the schema and owner calls."""
    scalar_models.NullableScalarSpecimen.objects.create(label="kept")
    calls: list[str] = []

    class EmptyForm(Form):
        def __init__(
            self,
            data: dict[str, object] | QueryDict | None = None,
            *,
            prefix: str | None = None,
        ) -> None:
            super().__init__(
                data=data,
                prefix=prefix,
                empty_permitted=empty == "unchanged",
                use_required_attribute=False,
            )
            if empty == "disabled":
                self.fields["lag"].disabled = True
                self.fields["lag"].initial = []

    class Criteria(FilterSet):
        lag = ListFilter(field_name="partner__lag", lookup_expr="in")
        amount = NumberFilter(field_name="signed_big", lookup_expr="gt")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []
            form = EmptyForm

    owner = _async_annotating_hook(calls)

    target = make_django_type(
        "InactiveMissingParserOwner",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(owner)},
    )
    schema = _schema(
        Criteria,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    return schema, calls


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_inactive_missing_inner_parser_never_acquires_annotation_owner(transport: str) -> None:
    """An unchanged empty-permitted form serves every row without acquiring the annotation owner.

    The empty leaves beside an invalid sibling are
    ``test_inactive_missing_inner_parser_never_acquires_annotation_owner_behind_an_error``.
    """
    schema, calls = _inactive_missing_parser_schema(transport, "unchanged")

    payload = _post(schema, {}, transport=transport, selection="label")

    assert payload == {"data": {"rows": [{"label": "kept"}]}}, payload
    assert calls == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("empty", ["list", "disabled"])
def test_inactive_missing_inner_parser_never_acquires_annotation_owner_behind_an_error(
    transport: str,
    empty: str,
) -> None:
    """An empty or disabled ``lag`` leaf beside an invalid sibling never acquires the owner."""
    schema, calls = _inactive_missing_parser_schema(transport, empty)

    payload = _post(
        schema,
        {"lag": {"in_": []}, "amount": {"gt": "1e51"}},
        transport=transport,
        selection="label",
    )

    assert payload == _filter_invalid(
        {
            "amount": [
                {
                    "message": "Ensure this value is less than or equal to 1e+50.",
                    "code": "max_value",
                },
            ],
        },
    ), payload
    assert calls == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_invalid_root_stops_logical_construction_before_missing_parser_owner(
    transport: str,
) -> None:
    scalar_models.NullableScalarSpecimen.objects.create(label="kept")
    constructed: list[FilterSet] = []
    calls: list[str] = []

    class Criteria(FilterSet):
        lag = ListFilter(field_name="partner__lag", lookup_expr="in")
        amount = NumberFilter(field_name="signed_big", lookup_expr="gt")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data, queryset, request=request, prefix=prefix)
            constructed.append(self)

    owner = _async_annotating_hook(calls)

    target = make_django_type(
        "InvalidRootParserOwner",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(owner)},
    )
    schema = _schema(
        Criteria,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    payload = _post(
        schema,
        {"amount": {"gt": "1e51"}, "or_": [{"lag": {"in_": ["1 00:00:00"]}}]},
        transport=transport,
        selection="label",
    )
    assert json_at(payload, "errors", 0, "extensions", "code") == "FILTER_INVALID", payload
    assert len(constructed) == 1
    assert calls == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("mode", "labels", "events_expected"),
    [
        pytest.param("repair", ["of-child"], ["inner", "outer", "hook"], id="repair"),
        pytest.param("pop", ["of-child", "unrelated"], ["inner", "outer"], id="pop"),
        pytest.param("pop-async", ["of-child", "unrelated"], ["inner", "outer"], id="pop-async"),
    ],
)
def test_raw_reused_generated_form_binds_only_after_outer_full_clean(
    mode: str,
    labels: list[str],
    events_expected: list[str],
) -> None:
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    scalar_models.NullableScalarSpecimen.objects.create(label="unrelated")
    events: list[str] = []

    class InnerForm(Form):
        def __init__(
            self,
            data: dict[str, object] | QueryDict | None = None,
            *,
            prefix: str | None = None,
        ) -> None:
            super().__init__(
                data=data,
                prefix=prefix,
                empty_permitted=True,
                use_required_attribute=False,
            )

        @override
        def full_clean(self) -> None:
            super().full_clean()
            events.append("inner")
            self.cleaned_data["lag_among"] = [datetime.timedelta(days=999999999)]

    class Source(_UndeclaredAnnotationCriteriaSet):
        class Meta(_UndeclaredAnnotationCriteriaSet.Meta):
            form = InnerForm

    generated = type(
        Source(data={}, queryset=scalar_models.NullableScalarSpecimen.objects.all()).form,
    )

    class OuterForm(generated):
        @override
        def full_clean(self) -> None:
            super().full_clean()
            events.append("outer")
            if mode == "repair":
                self.cleaned_data["lag_among"] = [datetime.timedelta(days=1)]
            else:
                self.cleaned_data.pop("lag_among", None)

    class Criteria(_UndeclaredAnnotationCriteriaSet):
        class Meta(_UndeclaredAnnotationCriteriaSet.Meta):
            form = OuterForm

    owner = _annotating_hook(events, "hook")
    async_owner = _async_annotating_hook(events, "hook")

    target = make_django_type(
        "ReusedOuterFormOwner",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={
            "get_queryset": classmethod(async_owner if mode == "pop-async" else owner),
        },
    )
    schema = _schema(
        Criteria,
        scalar_models.NullableScalarSpecimen,
        transport="sync",
        fields=("label",),
        targets=(target,),
        direct=True,
    )
    payload = _post(schema, {}, transport="sync", selection="label")
    assert payload == {"data": {"rows": [{"label": label} for label in labels]}}, payload
    assert events == events_expected


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("always", "labels", "calls_expected"),
    [
        pytest.param(False, ["of-child", "unrelated"], [], id="False"),
        pytest.param(True, ["of-child"], ["default"], id="True"),
    ],
)
def test_absent_disabled_multiple_choice_initial_obeys_native_noop_before_owner(
    transport: str,
    labels: list[str],
    calls_expected: list[str],
    *,
    always: bool,
) -> None:
    child = cleaned_specimen("child", kept=True)
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    scalar_models.NullableScalarSpecimen.objects.create(label="unrelated")
    calls: list[str] = []

    class InitialForm(Form):
        def __init__(
            self,
            data: dict[str, object] | QueryDict | None = None,
            *,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, prefix=prefix)
            self.fields["kids"].disabled = True
            self.fields["kids"].initial = ["0", "1"]

    class ChoicesFilter(MultipleChoiceFilter):
        always_filter = always

    class Criteria(FilterSet):
        kids = ChoicesFilter(
            field_name="partner__kids",
            choices=[("0", "None"), ("1", "One")],
            required=True,
        )

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []
            form = InitialForm

    owner = _annotating_hook(calls)
    async_owner = _async_annotating_hook(calls)

    target = make_django_type(
        "AbsentMultipleChoiceOwner",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={
            "get_queryset": classmethod(
                async_owner if transport == "async" or not always else owner,
            ),
        },
    )
    schema = _schema(
        Criteria,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    payload = _post(schema, {}, transport=transport, selection="label")
    assert payload == {"data": {"rows": [{"label": label} for label in labels]}}, payload
    assert calls == calls_expected


@pytest.mark.skipif(
    os.environ.get("FAKESHOP_SHARDED") != "1",
    reason="requires FAKESHOP_SHARDED=1",
)
@pytest.mark.django_db(transaction=True, databases=["default", "shard_b"])
@pytest.mark.parametrize("family", ["complete", "missing-parser"])
def test_async_annotation_readiness_uses_constructor_selected_shard(family: str) -> None:
    branch = models.Branch.objects.using("shard_b").create(name="remote")
    models.Shelf.objects.using("shard_b").create(branch=branch, code="remote")
    models.Shelf.objects.create(branch=models.Branch.objects.create(name="local"), code="local")
    calls: list[str] = []

    class Criteria(FilterSet):
        rank = (
            NumberFilter(field_name="branch__rank")
            if family == "complete"
            else ListFilter(field_name="branch__rank", lookup_expr="in")
        )

        class Meta:
            model = models.Shelf
            fields = []

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data, queryset, request=request, prefix=prefix)
            assert self.queryset is not None
            self.queryset = self.queryset.using("shard_b")

    async def owner(cls: type[object], rows: QuerySet[Model], info: object) -> QuerySet[Model]:
        del cls, info
        calls.append(rows.db)
        return rows.annotate(
            rank=django_models.Value(1, output_field=django_models.IntegerField()),
        )

    target = make_django_type(
        "ConstructorShardAnnotationOwner",
        models.Branch,
        ("name",),
        node=False,
        namespace_extra={"get_queryset": classmethod(owner)},
    )
    schema = _schema(
        Criteria,
        models.Shelf,
        transport="async",
        fields=("code",),
        targets=(target,),
    )
    where: JSONObject = {"rank": "1" if family == "complete" else {"in_": ["1"]}}

    async def bounded_request() -> JSONObject:
        return await asyncio.wait_for(
            _async_post(
                "query($where: JSON!) { rows(where: $where) { code } }",
                {"where": where},
                None,
            ),
            timeout=60,
        )

    with _MOUNT.serving(schema):
        payload = asyncio.run(bounded_request())
    assert payload == {"data": {"rows": [{"code": "remote"}]}}, payload
    assert calls == ["shard_b"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_consumer_form_validation_policy_keeps_accepted_root_logical_arms(transport: str) -> None:
    cleaned_specimen("kept", kept=True)
    cleaned_specimen("other", kept=False)

    class AcceptingForm(Form):
        @override
        def is_valid(self) -> bool:
            return True

    class Criteria(FilterSet):
        label = CharFilter(field_name="label")
        bad = NumberFilter(field_name="signed_big")

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = []
            form = AcceptingForm

    schema = _schema(
        Criteria,
        scalar_models.ScalarSpecimen,
        transport=transport,
        fields=("label",),
    )
    payload = _post(
        schema,
        {"bad": "abc", "or_": [{"label": "kept"}]},
        transport=transport,
        selection="label",
    )
    assert payload == {"data": {"rows": [{"label": "kept"}]}}, payload


@pytest.mark.django_db(transaction=True)
def test_raw_native_root_error_preserves_safe_logical_sibling_filters() -> None:
    cleaned_specimen("kept", kept=True)
    cleaned_specimen("other", kept=False)

    class Criteria(FilterSet):
        label = CharFilter(field_name="label")
        bad = NumberFilter(field_name="signed_big")

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = []

    schema = _schema(
        Criteria,
        scalar_models.ScalarSpecimen,
        transport="sync",
        fields=("label",),
        direct=True,
    )
    payload = _post(
        schema,
        {"bad": "abc", "or_": [{"label": "kept"}]},
        transport="sync",
        selection="label",
    )
    assert payload == {"data": {"rows": [{"label": "kept"}]}}, payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("family", ["list", "range"])
def test_plain_cached_consumer_form_receives_its_missing_annotation_parser(
    transport: str,
    family: str,
) -> None:
    branch = models.Branch.objects.create(name="branch")
    models.Shelf.objects.create(branch=branch, code="kept")
    events: list[str] = []

    class ConsumerForm(Form):
        @override
        def full_clean(self) -> None:
            events.append("clean")
            super().full_clean()

    class Criteria(FilterSet):
        rank = (
            ListFilter(field_name="branch__rank", lookup_expr="in")
            if family == "list"
            else RangeFilter(field_name="branch__rank", lookup_expr="range")
        )

        class Meta:
            model = models.Shelf
            fields = []
            form = ConsumerForm

        @property
        @override
        def form(self) -> Form:
            if not hasattr(self, "_consumer_form"):
                self._consumer_form = self.get_form_class()(self.data, prefix=self.form_prefix)
            return self._consumer_form

    def owner(cls: type[object], rows: QuerySet[Model], info: object) -> QuerySet[Model]:
        del cls, info
        events.append("hook")
        return rows.annotate(
            rank=django_models.Value(1, output_field=django_models.IntegerField()),
        )

    async def async_owner(
        cls: type[object],
        rows: QuerySet[Model],
        info: object,
    ) -> QuerySet[Model]:
        return owner(cls, rows, info)

    target = make_django_type(
        "PlainFormMissingParserOwner",
        models.Branch,
        ("name",),
        node=False,
        namespace_extra={
            "get_queryset": classmethod(async_owner if transport == "async" else owner),
        },
    )
    schema = _schema(
        Criteria,
        models.Shelf,
        transport=transport,
        fields=("code",),
        targets=(target,),
    )
    value: JSONObject = {"in_": ["1"]} if family == "list" else {"start": "1", "end": "1"}
    payload = _post(schema, {"rank": value}, transport=transport, selection="code")
    assert payload == {"data": {"rows": [{"code": "kept"}]}}, payload
    assert events == ["hook", "clean"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("logical", "events_expected"),
    [
        pytest.param(False, ["clean", "hook"], id="False"),
        pytest.param(True, ["clean", "clean", "hook"], id="True"),
    ],
)
def test_accepted_native_field_error_keeps_active_annotation_binding(
    transport: str,
    events_expected: list[str],
    *,
    logical: bool,
) -> None:
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    scalar_models.NullableScalarSpecimen.objects.create(label="unrelated")
    events: list[str] = []

    class AcceptingForm(Form):
        @override
        def full_clean(self) -> None:
            events.append("clean")
            super().full_clean()

        @override
        def is_valid(self) -> bool:
            return set(self.errors).issubset({"bad"})

    class Criteria(_UndeclaredAnnotationCriteriaSet):
        bad = NumberFilter(field_name="signed_big")

        class Meta(_UndeclaredAnnotationCriteriaSet.Meta):
            form = AcceptingForm

    owner = _annotating_hook(events, "hook")

    async def async_owner(
        cls: type[object],
        rows: QuerySet[Model],
        info: object,
    ) -> QuerySet[Model]:
        return owner(cls, rows, info)

    target = make_django_type(
        "AcceptedNativeErrorAnnotationOwner",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={
            "get_queryset": classmethod(async_owner if transport == "async" else owner),
        },
    )
    schema = _schema(
        Criteria,
        scalar_models.NullableScalarSpecimen,
        transport=transport,
        fields=("label",),
        targets=(target,),
    )
    leaf: JSONObject = {"lag_among": {"in_": ["1 00:00:00"]}}
    where: JSONObject = {"bad": "abc", "or_": [leaf]} if logical else {"bad": "abc", **leaf}
    payload = _post(schema, where, transport=transport, selection="label")
    assert payload == {"data": {"rows": [{"label": "of-child"}]}}, payload
    assert events == events_expected


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_supplied_empty_resolved_flat_leaf_keeps_ordinary_owner_acquisition(
    transport: str,
) -> None:
    models.Branch.objects.create(name="empty")
    calls: list[str] = []

    class Criteria(FilterSet):
        code = CharFilter(field_name="shelves__code")

        class Meta:
            model = models.Branch
            fields = []

    def owner(cls: type[object], rows: QuerySet[Model], info: object) -> QuerySet[Model]:
        del cls, info
        calls.append(rows.db)
        return rows.exclude(topic="hidden")

    async def async_owner(
        cls: type[object],
        rows: QuerySet[Model],
        info: object,
    ) -> QuerySet[Model]:
        return owner(cls, rows, info)

    target = make_django_type(
        "OrdinaryEmptyFlatOwner",
        models.Shelf,
        ("code",),
        node=False,
        namespace_extra={
            "get_queryset": classmethod(async_owner if transport == "async" else owner),
        },
    )
    schema = _schema(Criteria, models.Branch, transport=transport, targets=(target,))
    payload = _post(schema, {"code": ""}, transport=transport)
    assert payload == {"data": {"rows": [{"name": "empty"}]}}, payload
    assert calls == ["default"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("scenario", "rows"),
    [
        pytest.param("key-null", [{"name": "empty"}], id="key-null"),
        pytest.param("key-membership", [], id="key-membership"),
        pytest.param("exclude", [{"name": "empty"}], id="exclude"),
        pytest.param("logical", [{"name": "empty"}], id="logical"),
    ],
)
def test_async_resolved_relation_leaf_awaits_its_actual_terminal_owner(
    scenario: str,
    rows: list[JSONObject],
) -> None:
    models.Genre.objects.create(name="empty")
    calls: list[str] = []

    class Child(FilterSet):
        class Meta:
            model = models.Book
            fields = {"title": ["exact"]}

    class Criteria(FilterSet):
        visible_books = RelatedFilter(Child, field_name="books")
        without_title = CharFilter(field_name="books__title", exclude=True)

        class Meta:
            model = models.Genre
            fields = {"books": ["exact", "isnull"]}

    async def owner(cls: type[object], rows: QuerySet[Model], info: object) -> QuerySet[Model]:
        del cls, info
        calls.append(rows.db)
        return rows.exclude(circulation_status="repair")

    target = make_django_type(
        "ResolvedRelatedTerminalOwner",
        models.Book,
        ("title",),
        node=False,
        namespace_extra={"get_queryset": classmethod(owner)},
    )
    schema = _schema(Criteria, models.Genre, transport="async", targets=(target,))
    scenarios: dict[str, JSONObject] = {
        "key-null": {"books": {"is_null": True}},
        "key-membership": {"books": {"exact": [0]}},
        "exclude": {"without_title": "x"},
        "logical": {"not_": {"books": {"is_null": False}}},
    }
    payload = _post(schema, scenarios[scenario], transport="async")
    assert payload == {"data": {"rows": rows}}, payload
    assert calls == ["default"]


def _alias_hook(hide: Mapping[str, object], *, awaited: bool = False) -> object:
    """A ``get_queryset`` hiding the rows ``hide`` matches from every viewer but staff."""

    def visible(queryset: QuerySet[Model], info: object) -> QuerySet[Model]:
        user = read_attr(read_attr(read_attr(info, "context"), "request"), "user", None)
        return queryset if read_attr(user, "is_staff", None) is True else queryset.exclude(**hide)

    def get_queryset(
        cls: type[object],
        queryset: QuerySet[Model],
        info: object,
    ) -> QuerySet[Model]:
        del cls
        return visible(queryset, info)

    async def aget_queryset(
        cls: type[object],
        queryset: QuerySet[Model],
        info: object,
    ) -> QuerySet[Model]:
        del cls
        return visible(queryset, info)

    return classmethod(aget_queryset if awaited else get_queryset)


def _alias_targets(*, awaited_shelf: bool = False) -> tuple["type[DjangoType]", ...]:
    """Types hiding a secret shelf, a restricted branch, a book in repair and a hidden genre."""
    return tuple(
        make_django_type(
            name,
            model,
            (column,),
            node=False,
            meta_extra={"primary": True},
            namespace_extra={
                "get_queryset": _alias_hook(hide, awaited=awaited_shelf and model is models.Shelf),
            },
        )
        for name, model, column, hide in (
            (
                "AliasShelfTarget",
                models.Shelf,
                "code",
                {"topic": "secret"},
            ),
            (
                "AliasBranchTarget",
                models.Branch,
                "name",
                {"city": "restricted"},
            ),
            (
                "AliasBookTarget",
                models.Book,
                "title",
                {"circulation_status": "repair"},
            ),
            (
                "AliasGenreTarget",
                models.Genre,
                "name",
                {"name": "hidden"},
            ),
            (
                "AliasFaultTarget",
                models.KioskFault,
                "note",
                {"kiosk__kiosk_code": "hidden"},
            ),
            (
                "AliasTicketTarget",
                models.RepairTicket,
                "code",
                {"code": "hidden"},
            ),
        )
    )


def _alias_world() -> dict[str, int]:
    """Shelves ``A-1`` (open), ``B-2`` (secret, tier 3), ``C-3`` (restricted branch) and a book on each.

    ``bk3`` is in repair; ``bk1`` is in the open genre, ``bk2`` in the hidden one, ``bk3`` in
    both. Each book's ``subtitle`` names a shelf topic: ``bk1`` and ``bk2`` their own shelf's.
    ``A-1`` and ``B-2`` each hold a circulation desk, a model no type here exposes, and one
    patron borrows each book (``loan-bk1``, ...).
    """
    open_branch = models.Branch.objects.create(name="b-open", city="x")
    restricted = models.Branch.objects.create(name="b-restr", city="restricted")
    shelves = {
        code: models.Shelf.objects.create(branch=branch, code=code, topic=topic, tier=tier)
        for code, branch, topic, tier in (
            (
                "A-1",
                open_branch,
                "open",
                1,
            ),
            (
                "B-2",
                open_branch,
                "secret",
                3,
            ),
            (
                "C-3",
                restricted,
                "open",
                2,
            ),
        )
    }
    for code in ("A-1", "B-2"):
        models.CirculationDesk.objects.create(
            name=f"desk-{code}",
            branch=open_branch,
            shelf=shelves[code],
        )
    open_genre = models.Genre.objects.create(name="open")
    hidden_genre = models.Genre.objects.create(name="hidden")
    books = {
        title: models.Book.objects.create(
            shelf=shelves[code],
            title=title,
            subtitle=subtitle,
            circulation_status=status,
        )
        for title, code, subtitle, status in (
            (
                "bk1",
                "A-1",
                "open",
                "available",
            ),
            (
                "bk2",
                "B-2",
                "secret",
                "available",
            ),
            (
                "bk3",
                "C-3",
                "x",
                "repair",
            ),
        )
    }
    patron = models.Patron.objects.create(name="reader")
    for title in ("bk1", "bk2", "bk3"):
        models.Loan.objects.create(book=books[title], patron=patron, note=f"loan-{title}")
    for name, windows in (("kiosk-0", 0), ("kiosk-1", 1)):
        kiosk = models.SelfServeDesk.objects.create(name=name, window_count=windows)
        models.KioskFault.objects.create(kiosk=kiosk, note="jam")
    unopened = models.Venue.objects.create(name="unopened")
    models.RepairTicket.objects.create(code="T-1", venue=unopened)
    books["bk1"].genres.set([open_genre])
    books["bk2"].genres.set([hidden_genre])
    books["bk3"].genres.set([open_genre, hidden_genre])
    return {
        **{code: saved_pk(shelf) for code, shelf in shelves.items()},
        **{title: saved_pk(book) for title, book in books.items()},
    }


class _OverridingAliasKey(ListFilter):
    """A list filter overriding ``filter``, so a to-many key runs it as declared."""

    @override
    def filter(self, qs: QuerySet[Model], value: object) -> QuerySet[Model]:
        return super().filter(qs, value)


class _JoinedAliasKey(ListFilter):
    """A list filter overriding ``filter`` to keep the rows its path joins, whatever its value."""

    @override
    def filter(self, qs: QuerySet[Model], value: object) -> QuerySet[Model]:
        del value
        return qs.filter(**{f"{self.field_name}__isnull": False}).distinct()


def _aliased(
    **relations: django_models.FilteredRelation,
) -> Callable[[QuerySet[Model]], QuerySet[Model]]:
    """Return a queryset hook adding a copy of each of ``relations`` as an alias, in order.

    Django's ``Query.add_filtered_relation`` rewrites the instance it is handed, so each
    queryset gets its own.
    """

    def alias(rows: QuerySet[Model]) -> QuerySet[Model]:
        return rows.alias(
            **{name: copy.deepcopy(relation) for name, relation in relations.items()},
        )

    return alias


def _shelf_reading(
    condition: django_models.Q,
    **annotations: django_models.Expression | django_models.F | django_models.Subquery,
) -> Callable[[QuerySet[Model]], QuerySet[Model]]:
    """Return a hook annotating ``annotations``, then aliasing ``vshelf`` under ``condition``.

    A ``vs0`` alias of the shelf is added first, so an annotation may read it.
    """

    def alias(rows: QuerySet[Model]) -> QuerySet[Model]:
        return (
            rows.alias(vs0=django_models.FilteredRelation("shelf"))
            .annotate(**copy.deepcopy(annotations))
            .alias(vshelf=django_models.FilteredRelation("shelf", condition=condition))
        )

    return alias


def _book_branch_reading_its_shelf(rows: QuerySet[Model]) -> QuerySet[Model]:
    """Alias each book's shelf's branch under a condition reading its shelf's topic."""
    return rows.annotate(want=django_models.F("shelf__topic")).alias(
        vb=django_models.FilteredRelation(
            "shelf__branch",
            condition=~django_models.Q(shelf__branch__city=django_models.F("want")),
        ),
    )


def _book_branch_reading_its_shelf_through_a_subquery(rows: QuerySet[Model]) -> QuerySet[Model]:
    """Alias each book's shelf's branch under a condition reading a subquery over its shelf."""
    topic = models.Shelf.objects.filter(code=django_models.OuterRef("shelf__code"))
    return rows.annotate(want=django_models.Subquery(topic.values("topic")[:1])).alias(
        vb=django_models.FilteredRelation(
            "shelf__branch",
            condition=~django_models.Q(shelf__branch__city=django_models.F("want")),
        ),
    )


def _loan_branch_reading_its_shelf(rows: QuerySet[Model]) -> QuerySet[Model]:
    """Alias each loan's book's shelf's branch under a condition reading the shelf's topic."""
    return rows.annotate(want=django_models.F("book__shelf__topic")).alias(
        vb=django_models.FilteredRelation(
            "book__shelf__branch",
            condition=~django_models.Q(book__shelf__branch__city=django_models.F("want")),
        ),
    )


def _books_sharing_a_genre(rows: QuerySet[Model]) -> QuerySet[Model]:
    """Alias each book's genres where its shelf is open, then their books.

    The first condition reads the shelf through an annotation. The second leaves out books
    subtitled with the shelf's topic, which it reads by path.
    """
    other = ~django_models.Q(vg__books__subtitle=django_models.F("shelf__topic"))
    return (
        rows.annotate(want=django_models.F("shelf__topic"))
        .alias(vg=django_models.FilteredRelation("genres", condition=django_models.Q(want="open")))
        .alias(ve=django_models.FilteredRelation("vg__books", condition=other))
    )


def _loans_sharing_a_patron(rows: QuerySet[Model]) -> QuerySet[Model]:
    """Alias each loan's patron where ``vs`` is an open shelf, then that patron's loans.

    ``vs`` is the loan's shelf where its tier passes one, by a condition reading the patron too.
    """
    tier = django_models.Q(
        book__shelf__tier__gt=django_models.F("patron__lifetime_fines_cents") + 1,
    )
    other = ~django_models.Q(vp__loans__note=django_models.F("vs__code"))
    return (
        rows.alias(vs=django_models.FilteredRelation("book__shelf", condition=tier))
        .annotate(want=django_models.F("vs__topic"))
        .alias(vp=django_models.FilteredRelation("patron", condition=django_models.Q(want="open")))
        .alias(ve=django_models.FilteredRelation("vp__loans", condition=other))
    )


def _faults_of_a_staffed_desk(rows: QuerySet[Model]) -> QuerySet[Model]:
    """Alias each kiosk's faults under a condition reading its window count, a parent's column."""
    return rows.annotate(want=django_models.F("window_count")).alias(
        vf=django_models.FilteredRelation("faults", condition=django_models.Q(want__gte=1)),
    )


def _every_venue_and_its_tickets(_rows: QuerySet[Model]) -> QuerySet[Model]:
    """Alias each venue's tickets over every venue, those the default manager leaves out too."""
    return models.OpenVenue._base_manager.order_by("pk").alias(
        vt=django_models.FilteredRelation("repairticket", condition=~django_models.Q(name="")),
    )


def _bk2_on(shelf: django_models.OuterRef) -> QuerySet[models.Book]:
    """The book ``bk2`` where it sits on the shelf ``shelf`` names."""
    return models.Book.objects.filter(title="bk2", shelf_id=shelf)


def _two_queries_out(name: str) -> django_models.Exists:
    """Whether ``bk2`` sits on the shelf the queryset two levels out reads as ``name``.

    The query between them joins no table of its own.
    """
    shelf = django_models.OuterRef(django_models.OuterRef(name))
    return django_models.Exists(
        models.Shelf.objects.filter(django_models.Exists(_bk2_on(shelf))),
    )


def _genre_shelf_where(
    condition: Callable[[], django_models.Exists],
) -> Callable[[QuerySet[Model]], QuerySet[Model]]:
    """Return a hook annotating each genre's book's shelf, then aliasing it under ``condition``."""

    def alias(rows: QuerySet[Model]) -> QuerySet[Model]:
        return rows.annotate(want=django_models.F("books__shelf_id")).alias(
            vb=django_models.FilteredRelation(
                "books__shelf",
                condition=django_models.Q(condition()),
            ),
        )

    return alias


def _first_genre() -> django_models.Subquery:
    return django_models.Subquery(
        models.Genre.objects.filter(books=django_models.OuterRef("pk"))
        .order_by("name")
        .values("name")[:1],
    )


def _in_genre(name: str) -> django_models.Exists:
    """Whether the outer book has the genre ``name``."""
    return django_models.Exists(
        models.Genre.objects.filter(books=django_models.OuterRef("pk"), name=name),
    )


def _shelf(condition: django_models.Q | None = None) -> django_models.FilteredRelation:
    if condition is None:
        return django_models.FilteredRelation("shelf")
    return django_models.FilteredRelation("shelf", condition=condition)


_TIER_TWO = django_models.Q(shelf__tier__gte=2)
_OWN_TOPIC = django_models.Q(shelf__topic=django_models.F("subtitle"))


class _InRows(NamedTuple):
    """An ``in`` value naming world rows by label, read as their keys."""

    labels: tuple[str, ...]


class _AliasCase(NamedTuple):
    """A leaf over an alias, its JSON value, and the rows each viewer reads."""

    model: type[Model]
    alias: Callable[[QuerySet[Model]], QuerySet[Model]]
    leaf: Callable[[], Filter]
    value: object
    anonymous: list[str]
    staff: list[str]


_ALIAS_CASES: dict[str, _AliasCase] = {
    "forward-column": _AliasCase(
        models.Book,
        _aliased(vshelf=_shelf()),
        partial(CharFilter, field_name="vshelf__code"),
        "B-2",
        [],
        ["bk2"],
    ),
    "forward-key": _AliasCase(
        models.Book,
        _aliased(vshelf=_shelf()),
        partial(ListFilter, field_name="vshelf", lookup_expr="in"),
        _InRows(("B-2",)),
        [],
        ["bk2"],
    ),
    "reverse-column": _AliasCase(
        models.Shelf,
        _aliased(vbooks=django_models.FilteredRelation("books")),
        partial(CharFilter, field_name="vbooks__title"),
        "bk3",
        [],
        ["C-3"],
    ),
    "reverse-key": _AliasCase(
        models.Shelf,
        _aliased(vbooks=django_models.FilteredRelation("books")),
        partial(ListFilter, field_name="vbooks", lookup_expr="in"),
        _InRows(("bk3",)),
        [],
        ["C-3"],
    ),
    "many-to-many-column": _AliasCase(
        models.Book,
        _aliased(vgenres=django_models.FilteredRelation("genres")),
        partial(CharFilter, field_name="vgenres__name"),
        "hidden",
        [],
        ["bk2", "bk3"],
    ),
    "past-the-alias": _AliasCase(
        models.Book,
        _aliased(vshelf=_shelf()),
        partial(CharFilter, field_name="vshelf__branch__name"),
        "b-restr",
        [],
        ["bk3"],
    ),
    "alias-of-two-relations": _AliasCase(
        models.Book,
        _aliased(vbranch=django_models.FilteredRelation("shelf__branch")),
        partial(CharFilter, field_name="vbranch__name"),
        "b-open",
        ["bk1"],
        ["bk1", "bk2"],
    ),
    "alias-into-a-model-no-type-exposes": _AliasCase(
        models.Book,
        _aliased(vdesk=django_models.FilteredRelation("shelf__circulation_desk")),
        partial(CharFilter, field_name="vdesk__name"),
        "desk-B-2",
        [],
        ["bk2"],
    ),
    "alias-over-an-alias": _AliasCase(
        models.Book,
        _aliased(
            vshelf=_shelf(_TIER_TWO),
            vbranch=django_models.FilteredRelation("vshelf__branch"),
        ),
        partial(CharFilter, field_name="vbranch__name"),
        "b-open",
        [],
        ["bk2"],
    ),
    "alias-joining-a-table-an-earlier-condition-reads": _AliasCase(
        models.Book,
        _books_sharing_a_genre,
        partial(CharFilter, field_name="ve__title"),
        "bk3",
        [],
        ["bk1", "bk3"],
    ),
    "alias-joining-an-alias-an-earlier-condition-reads": _AliasCase(
        models.Loan,
        _loans_sharing_a_patron,
        partial(CharFilter, field_name="ve__book__title"),
        "bk1",
        ["loan-bk3"],
        ["loan-bk3"],
    ),
    "condition-reading-the-row": _AliasCase(
        models.Book,
        _aliased(vshelf=_shelf(_OWN_TOPIC)),
        partial(CharFilter, field_name="vshelf__code"),
        "B-2",
        [],
        ["bk2"],
    ),
    "condition-reading-a-value-annotation": _AliasCase(
        models.Book,
        _shelf_reading(
            django_models.Q(shelf__code=django_models.F("want")),
            want=django_models.Value("B-2"),
        ),
        partial(CharFilter, field_name="vshelf__code"),
        "B-2",
        [],
        ["bk2"],
    ),
    "condition-list-reading-a-value-annotation": _AliasCase(
        models.Book,
        _shelf_reading(
            django_models.Q(shelf__code__in=[django_models.F("want")]),
            want=django_models.Value("B-2"),
        ),
        partial(CharFilter, field_name="vshelf__code"),
        "B-2",
        [],
        ["bk2"],
    ),
    "condition-tuple-reading-an-expression-on-an-annotation": _AliasCase(
        models.Book,
        _shelf_reading(
            django_models.Q(shelf__code__in=(Upper(django_models.F("want")),)),
            want=django_models.Value("b-2"),
        ),
        partial(CharFilter, field_name="vshelf__code"),
        "B-2",
        [],
        ["bk2"],
    ),
    "condition-lookup-reading-a-value-annotation": _AliasCase(
        models.Book,
        _shelf_reading(
            django_models.Q(django_models.Q(want__exact="reference")),
            want=django_models.Value("reference"),
        ),
        partial(CharFilter, field_name="vshelf__code"),
        "B-2",
        [],
        ["bk2"],
    ),
    "condition-reading-an-exact-annotation-name": _AliasCase(
        models.Book,
        _shelf_reading(
            django_models.Q(shelf__code=django_models.F("want__code")),
            want=django_models.Value("reference"),
            want__code=django_models.F("shelf__code"),
        ),
        partial(CharFilter, field_name="vshelf__code"),
        "B-2",
        [],
        ["bk2"],
    ),
    "condition-reading-a-joined-annotation": _AliasCase(
        models.Book,
        _shelf_reading(
            django_models.Q(shelf__code=django_models.F("want")),
            want=django_models.F("shelf__code"),
        ),
        partial(CharFilter, field_name="vshelf__code"),
        "B-2",
        [],
        ["bk2"],
    ),
    "condition-reading-a-to-many-annotation": _AliasCase(
        models.Book,
        _shelf_reading(
            ~django_models.Q(shelf__topic=django_models.F("want")),
            want=django_models.F("genres__name"),
        ),
        partial(CharFilter, field_name="vshelf__code"),
        "B-2",
        [],
        ["bk2"],
    ),
    "condition-reading-a-subquery-annotation": _AliasCase(
        models.Book,
        _shelf_reading(
            ~django_models.Q(shelf__topic=django_models.F("want")),
            want=_first_genre(),
        ),
        partial(CharFilter, field_name="vshelf__code"),
        "B-2",
        [],
        ["bk2"],
    ),
    "condition-matching-a-correlated-subquery-annotation": _AliasCase(
        models.Book,
        _shelf_reading(
            django_models.Q(shelf__topic=django_models.F("want")),
            want=_first_genre(),
        ),
        partial(CharFilter, field_name="vshelf__code", exclude=True),
        "B-2",
        ["bk1"],
        ["bk1"],
    ),
    "condition-matching-a-subquery-inside-an-annotations-condition": _AliasCase(
        models.Book,
        _shelf_reading(
            django_models.Q(shelf__topic=django_models.F("want")),
            want=django_models.Case(
                django_models.When(
                    django_models.Q(_in_genre("open"), title__gt=""),
                    then=django_models.Value("open"),
                ),
                default=django_models.Value("none"),
            ),
        ),
        partial(CharFilter, field_name="vshelf__code", exclude=True),
        "B-2",
        ["bk1", "bk3"],
        ["bk1", "bk3"],
    ),
    "condition-reading-an-inherited-column-annotation": _AliasCase(
        models.SelfServeDesk,
        _faults_of_a_staffed_desk,
        partial(CharFilter, field_name="vf__note"),
        "jam",
        ["kiosk-1"],
        ["kiosk-1"],
    ),
    "rows-the-default-manager-leaves-out": _AliasCase(
        models.OpenVenue,
        _every_venue_and_its_tickets,
        partial(CharFilter, field_name="vt__code"),
        "T-1",
        ["unopened"],
        ["unopened"],
    ),
    "condition-reading-an-annotation-over-another-alias": _AliasCase(
        models.Book,
        _shelf_reading(
            django_models.Q(shelf__code=django_models.F("want")),
            want=django_models.F("vs0__code"),
        ),
        partial(CharFilter, field_name="vshelf__code"),
        "B-2",
        [],
        ["bk2"],
    ),
    "forward-chain-reading-a-joined-annotation": _AliasCase(
        models.Book,
        _book_branch_reading_its_shelf,
        partial(CharFilter, field_name="vb__name"),
        "b-open",
        ["bk1"],
        ["bk1", "bk2"],
    ),
    "forward-chain-reading-a-subquery-annotation": _AliasCase(
        models.Book,
        _book_branch_reading_its_shelf_through_a_subquery,
        partial(CharFilter, field_name="vb__name"),
        "b-open",
        ["bk1"],
        ["bk1", "bk2"],
    ),
    "two-step-forward-chain-reading-a-joined-annotation": _AliasCase(
        models.Loan,
        _loan_branch_reading_its_shelf,
        partial(CharFilter, field_name="vb__name"),
        "b-open",
        ["loan-bk1"],
        ["loan-bk1", "loan-bk2"],
    ),
    "null-alias": _AliasCase(
        models.Book,
        _aliased(vshelf=_shelf(_OWN_TOPIC)),
        partial(BooleanFilter, field_name="vshelf", lookup_expr="isnull"),
        value=True,
        anonymous=["bk2"],
        staff=[],
    ),
    "non-null-alias": _AliasCase(
        models.Book,
        _aliased(vshelf=_shelf(_OWN_TOPIC)),
        partial(BooleanFilter, field_name="vshelf", lookup_expr="isnull"),
        value=False,
        anonymous=["bk1"],
        staff=["bk1", "bk2"],
    ),
    "excluded-column": _AliasCase(
        models.Book,
        _aliased(vshelf=_shelf()),
        partial(CharFilter, field_name="vshelf__code", exclude=True),
        "B-2",
        ["bk1", "bk2", "bk3"],
        ["bk1", "bk3"],
    ),
    "excluded-key": _AliasCase(
        models.Book,
        _aliased(vshelf=_shelf()),
        partial(ListFilter, field_name="vshelf", lookup_expr="in", exclude=True),
        _InRows(("B-2",)),
        ["bk1", "bk2", "bk3"],
        ["bk1", "bk3"],
    ),
    "excluded-key-past-a-condition": _AliasCase(
        models.Book,
        _aliased(vshelf=_shelf(_TIER_TWO)),
        partial(ListFilter, field_name="vshelf", lookup_expr="in", exclude=True),
        _InRows(("B-2",)),
        ["bk2", "bk3"],
        ["bk3"],
    ),
    "excluded-null-value-and-key-past-a-condition": _AliasCase(
        models.Book,
        _aliased(vshelf=_shelf(_TIER_TWO)),
        partial(
            MultipleChoiceFilter,
            field_name="vshelf__code",
            choices=[("B-2", "B-2")],
            null_label="NONE",
            exclude=True,
        ),
        {"exact": ["null", "B-2"]},
        ["bk3"],
        ["bk3"],
    ),
    "overriding-to-many-key": _AliasCase(
        models.Shelf,
        _aliased(vbooks=django_models.FilteredRelation("books")),
        partial(_OverridingAliasKey, field_name="vbooks", lookup_expr="in"),
        _InRows(("bk3",)),
        [],
        ["C-3"],
    ),
    "overriding-to-many-key-past-a-condition": _AliasCase(
        models.Shelf,
        _aliased(
            vbooks=django_models.FilteredRelation(
                "books",
                condition=django_models.Q(books__title="bk1"),
            ),
        ),
        partial(_OverridingAliasKey, field_name="vbooks", lookup_expr="in"),
        _InRows(("bk2",)),
        [],
        [],
    ),
    "overriding-to-many-key-naming-no-row": _AliasCase(
        models.Shelf,
        _aliased(
            vbooks=django_models.FilteredRelation(
                "books",
                condition=django_models.Q(books__title="bk1"),
            ),
        ),
        partial(_OverridingAliasKey, field_name="vbooks", lookup_expr="in"),
        {"in_": [999999]},
        [],
        [],
    ),
    "overriding-to-many-key-reading-its-path": _AliasCase(
        models.Shelf,
        _aliased(
            vbooks=django_models.FilteredRelation(
                "books",
                condition=django_models.Q(books__title="bk1"),
            ),
        ),
        partial(_JoinedAliasKey, field_name="vbooks", lookup_expr="in"),
        {"in_": []},
        ["A-1"],
        ["A-1"],
    ),
    "overriding-to-many-key-reading-its-path-to-a-hidden-row": _AliasCase(
        models.Shelf,
        _aliased(
            vbooks=django_models.FilteredRelation(
                "books",
                condition=django_models.Q(books__title="bk3"),
            ),
        ),
        partial(_JoinedAliasKey, field_name="vbooks", lookup_expr="in"),
        {"in_": []},
        [],
        ["C-3"],
    ),
    "overriding-many-to-many-key-reading-its-path": _AliasCase(
        models.Genre,
        _aliased(
            vbooks=django_models.FilteredRelation(
                "books",
                condition=django_models.Q(books__title__in=["bk2", "bk3"]),
            ),
        ),
        partial(_JoinedAliasKey, field_name="vbooks", lookup_expr="in"),
        {"in_": []},
        ["hidden"],
        ["open", "hidden"],
    ),
    "to-many-path-read-two-queries-out": _AliasCase(
        models.Genre,
        _genre_shelf_where(partial(_two_queries_out, "books__shelf_id")),
        partial(CharFilter, field_name="vb__code"),
        "B-2",
        [],
        ["hidden", "hidden"],
    ),
}


def _alias_value(value: object, world: Mapping[str, int]) -> object:
    if isinstance(value, _InRows):
        return {"in_": [world[label] for label in value.labels]}
    return value


def _alias_set(case: _AliasCase, *, placed_by_set: bool) -> type[FilterSet]:
    """A set declaring ``case``'s leaf; with ``placed_by_set`` its ``filter_queryset`` adds the alias."""
    meta = type("Meta", (), {"model": case.model, "fields": []})
    namespace: dict[str, object] = {"leaf": case.leaf(), "Meta": meta}
    if placed_by_set:

        def filter_queryset(self: FilterSet, queryset: QuerySet[Model]) -> QuerySet[Model]:
            return FilterSet.filter_queryset(self, case.alias(queryset))

        namespace["filter_queryset"] = filter_queryset
    return type("AliasCriteria", (FilterSet,), namespace)


def _reads_a_later_join(sql: str) -> bool:
    """Whether a ``FROM`` of ``sql`` reads a table alias before it joins it, which PostgreSQL refuses."""
    return any(
        re.search(rf'\b{join[1]}"?\."', clause[: join.start()])
        for clause in sql.split(" FROM ")
        for join in re.finditer(r'JOIN "\w+" "?(\w+)"? ON ', clause)
    )


def _alias_client(transport: str, viewer: str) -> Client | AsyncClient:
    client = AsyncClient() if transport == "async" else Client()
    if viewer == "staff":
        client.force_login(User.objects.get(username="staff_1"))
    return client


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("viewer", ["anonymous", "staff"])
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("placement", ["handed-queryset", "filter-queryset"])
@pytest.mark.parametrize("case", sorted(_ALIAS_CASES))
def test_a_flat_path_starting_at_a_filtered_relation_alias_reads_each_relations_visibility(
    case: str,
    placement: str,
    transport: str,
    viewer: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A leaf over a ``FilteredRelation`` alias answers as Django does over the rows each type shows.

    The alias walks as a hop over the relations it joins, forward, reverse, many-to-many, past
    the alias, over two relations and over another alias, its condition (an ``F()`` reading the
    book included) holding through Django's own join: the anonymous viewer never matches through
    a secret shelf, a restricted branch, a book in repair or a hidden genre, and reads an alias
    whose joined shelf is hidden as ``NULL``, while Django's ``INNER`` join of a non-null forward
    key drops a book whose shelf the condition leaves out under ``isNull`` and ``exclude`` alike.
    Staff read Django's literal rows. The alias is on the queryset handed to the set or added by
    the set's ``filter_queryset``, under ``apply_sync`` and ``apply_async``, in one statement
    that joins a table before a condition reads it.
    """
    create_users(1)
    selected = _ALIAS_CASES[case]
    world = _alias_world()
    columns: dict[type[Model], str] = {
        models.Book: "title",
        models.Shelf: "code",
        models.Loan: "note",
    }
    column = columns.get(selected.model, "name")
    schema = _schema(
        _alias_set(selected, placed_by_set=placement == "filter-queryset"),
        selected.model,
        transport=transport,
        fields=(column,),
        targets=_alias_targets(),
        annotated=selected.alias if placement == "handed-queryset" else None,
    )
    client = _alias_client(transport, viewer)
    recorded = record_compiled_sql()
    payload = _post(
        schema,
        {"leaf": _alias_value(selected.value, world)},
        transport=transport,
        selection=column,
        client=client,
    )
    expected = {"anonymous": selected.anonymous, "staff": selected.staff}[viewer]
    assert payload == {"data": {"rows": [{column: row} for row in expected]}}, payload
    library_tables = [
        model._meta.db_table
        for model in django_apps.get_app_config("library").get_models(include_auto_created=True)
    ]
    reads = dict.fromkeys(library_tables, 0) | {selected.model._meta.db_table: 1}
    assert table_reads(recorded, *library_tables) == reads, recorded
    assert not [sql for sql in recorded if _reads_a_later_join(sql)], recorded


def _post_alias_leaf_past_an_async_only_hook(case: str, placement: str) -> JSONObject:
    """Post the ``case`` alias leaf through ``apply_async`` past an async-only shelf hook."""
    create_users(1)
    selected = _ALIAS_CASES[case]
    _alias_world()
    schema = _schema(
        _alias_set(selected, placed_by_set=placement == "filter-queryset"),
        models.Book,
        transport="async",
        fields=("title",),
        targets=_alias_targets(awaited_shelf=True),
        annotated=selected.alias if placement == "handed-queryset" else None,
    )
    return _post(schema, {"leaf": selected.value}, transport="async", selection="title")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("case", "rows"),
    [("forward-column", []), ("alias-of-two-relations", ["bk1"])],
    ids=["forward-column", "alias-of-two-relations"],
)
def test_an_alias_only_filter_queryset_adds_is_not_awaited_before_an_async_only_hook(
    case: str,
    rows: list[str],
) -> None:
    """``apply_async`` awaits an async-only target hook for an alias on the queryset it is handed.

    The shelf hook is async-only, for the shelf the alias joins and for the shelf an alias of
    two relations passes through. An alias the set's ``filter_queryset`` adds exists only once
    the set filters, after every hook the handed queryset names was awaited, so the async-only
    shelf hook it reaches raises ``SyncMisuseError`` rather than reading the shelf unscoped
    (``test_an_alias_only_filter_queryset_adds_refuses_an_async_only_hook_it_reaches``).
    """
    payload = _post_alias_leaf_past_an_async_only_hook(case, "handed-queryset")

    assert payload == {"data": {"rows": [{"title": title} for title in rows]}}, payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("case", ["forward-column", "alias-of-two-relations"])
def test_an_alias_only_filter_queryset_adds_refuses_an_async_only_hook_it_reaches(
    case: str,
) -> None:
    """An alias only ``filter_queryset`` adds reaches the async-only shelf hook unawaited and refuses."""
    payload = _post_alias_leaf_past_an_async_only_hook(case, "filter-queryset")

    _refused(
        payload,
        (
            "AliasShelfTarget.get_queryset returned a coroutine in a sync resolver context. "
            "A related filter reads its target type's get_queryset; await "
            "FilterSet.apply_async from an async resolver (a connection field does under "
            "await schema.execute() or the async view) instead, or redefine get_queryset "
            "as a sync method."
        ),
    )


@pytest.mark.django_db
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_filtered_relation_alias_joining_no_relation_is_refused_when_a_leaf_walks_it(
    transport: str,
) -> None:
    """An alias whose ``relation_name`` names a column, which Django accepts, scopes no hop.

    A leaf starting at it is refused naming the alias and the path it joins, rather than
    compiled over rows no type was asked about.
    """
    create_users(1)
    _alias_world()
    selected = _AliasCase(
        models.Book,
        _aliased(vtitle=django_models.FilteredRelation("title")),
        partial(CharFilter, field_name="vtitle"),
        "bk1",
        [],
        [],
    )
    schema = _schema(
        _alias_set(selected, placed_by_set=False),
        models.Book,
        transport=transport,
        fields=("title",),
        targets=_alias_targets(),
        annotated=selected.alias,
    )
    _refused(
        _post(schema, {"leaf": "bk1"}, transport=transport, selection="title"),
        (
            "FilteredRelation alias 'vtitle' joins 'title', which is not a path of relations "
            "of Book a filter can scope."
        ),
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("viewer", ["anonymous", "staff"])
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("placement", ["handed-queryset", "filter-queryset"])
def test_an_absent_alias_key_whose_filter_reads_its_path_answers_over_the_visible_rows(
    placement: str,
    transport: str,
    viewer: str,
) -> None:
    """A to-many alias key overriding ``filter`` acts though the request names no key.

    Its override keeps the shelves its path joins, whatever its value, so asked whether it
    constrains it does, over the set's own rows too (where an alias ``filter_queryset`` adds
    is not yet joined), and it answers over the alias's books its type lets the viewer see.
    """
    create_users(1)
    selected = _ALIAS_CASES["overriding-to-many-key-reading-its-path-to-a-hidden-row"]
    _alias_world()
    schema = _schema(
        _alias_set(selected, placed_by_set=placement == "filter-queryset"),
        models.Shelf,
        transport=transport,
        fields=("code",),
        targets=_alias_targets(),
        annotated=selected.alias if placement == "handed-queryset" else None,
    )
    payload = _post(
        schema,
        {},
        transport=transport,
        selection="code",
        client=_alias_client(transport, viewer),
    )
    expected = {"anonymous": selected.anonymous, "staff": selected.staff}[viewer]
    assert payload == {"data": {"rows": [{"code": row} for row in expected]}}, payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("composed", "root_rerun"),
    [
        pytest.param(True, [], id="arms-composed"),
        pytest.param(False, [""], id="override-skips-arms"),
    ],
)
def test_each_logical_arm_asks_its_absent_leaf_over_the_rows_the_root_set_was_built_over(
    transport: str,
    root_rerun: list[str],
    *,
    composed: bool,
) -> None:
    """An arm asks a leaf its input left absent over the handed rows, never the rows left so far.

    The consumer ``Meta.form`` cleans the absent ``home`` key to ``alpha``'s key wherever
    ``topic`` is sent, so each ``or`` arm holds a value the root never answered for, and
    ``home``, reading its rows' state, constrains only rows something already filtered. Each
    arm asks it before the rows are read, over the rows the root set was built over, where it
    constrains nothing, never over the rows ``code`` left: both shelves answer, ``home`` runs
    once per set and no ``BranchTarget`` visibility runs, on both executors. A
    ``filter_queryset`` override running only django-filter's own loop composes no arm, yet
    each arm was asked all the same, and the loop then runs the root's ``home`` once more.
    """
    hook_calls: list[str] = []
    filter_calls: list[object] = []
    alpha = models.Branch.objects.create(name="alpha")
    models.Shelf.objects.create(branch=alpha, code="match", topic="open")
    beta = models.Branch.objects.create(name="beta")
    models.Shelf.objects.create(branch=beta, code="match", topic="secret")

    class TopicDefaultsHome(Form):
        @override
        def clean(self) -> dict[str, object]:
            cleaned: dict[str, object] = self.cleaned_data
            if not cleaned.get("home") and cleaned.get("topic"):
                cleaned["home"] = str(alpha.pk)
            return cleaned

    class FilteredRowsHome(CharFilter):
        @override
        def filter(self, qs: QuerySet[Model], value: object) -> QuerySet[Model]:
            filter_calls.append(value)
            if value and not qs.query.has_filters():
                return qs
            return super().filter(qs, value)

    class BranchOnly(FilterSet):
        class Meta:
            model = models.Branch
            fields = {"name": ["exact"]}

    class ShelfCriteria(FilterSet):
        branch = RelatedFilter(BranchOnly, field_name="branch")
        code = CharFilter(field_name="code")
        home = FilteredRowsHome(field_name="branch")

        class Meta:
            model = models.Shelf
            fields = {"topic": ["exact"]}
            form = TopicDefaultsHome

    class ArmlessShelfCriteria(ShelfCriteria):
        @override
        def filter_queryset(self, queryset: QuerySet[Model]) -> QuerySet[Model]:
            return BaseFilterSet.filter_queryset(self, queryset)

    def visible(_cls: type[object], rows: QuerySet[Model], _info: object) -> QuerySet[Model]:
        hook_calls.append("branch")
        return rows

    async def async_visible(
        _cls: type[object],
        rows: QuerySet[Model],
        _info: object,
    ) -> QuerySet[Model]:
        hook_calls.append("branch")
        return rows

    target = make_django_type(
        "BranchTarget",
        models.Branch,
        ("name",),
        node=False,
        namespace_extra={
            "get_queryset": classmethod(async_visible if transport == "async" else visible),
        },
    )
    schema = _schema(
        ShelfCriteria if composed else ArmlessShelfCriteria,
        models.Shelf,
        transport=transport,
        fields=("topic",),
        targets=(target,),
    )
    payload = _post(
        schema,
        {"code": "match", "or_": [{"topic": "secret"}, {"topic": "open"}]},
        transport=transport,
        selection="topic",
    )
    assert payload == {"data": {"rows": [{"topic": "open"}, {"topic": "secret"}]}}, payload
    assert hook_calls == []
    assert filter_calls == [
        "",
        str(alpha.pk),
        str(alpha.pk),
        *root_rerun,
    ]


def _genre_shelf_reading_its_book(rows: QuerySet[Model]) -> QuerySet[Model]:
    """Alias each genre's books' shelf under a condition reading a book column annotation."""
    return rows.annotate(want=django_models.F("books__title")).alias(
        vb=django_models.FilteredRelation(
            "books__shelf",
            condition=django_models.Q(books__shelf__code=django_models.F("want")),
        ),
    )


def _genre_shelf_reading_a_subquery_annotation(rows: QuerySet[Model]) -> QuerySet[Model]:
    """Alias each genre's books' shelf under a condition reading a subquery over the book."""
    shelf = models.Shelf.objects.filter(pk=django_models.OuterRef("books__shelf_id"))
    return rows.annotate(want=django_models.Subquery(shelf.values("pk")[:1])).alias(
        vb=django_models.FilteredRelation(
            "books__shelf",
            condition=django_models.Q(books__shelf__pk=django_models.F("want")),
        ),
    )


def _genre_shelf_reading_an_annotations_condition(rows: QuerySet[Model]) -> QuerySet[Model]:
    """Alias each genre's books' shelf under a condition reading a test of the book's title."""
    wanted = django_models.When(books__title="bk2", then=django_models.Value("B-2"))
    return rows.annotate(want=django_models.Case(wanted, default=django_models.Value(""))).alias(
        vb=django_models.FilteredRelation(
            "books__shelf",
            condition=django_models.Q(books__shelf__code=django_models.F("want")),
        ),
    )


def _genre_shelf_reading_an_annotation_in_a_subquery(rows: QuerySet[Model]) -> QuerySet[Model]:
    """Alias each genre's books' shelf under a condition whose subquery reads a book annotation."""
    shelf = models.Shelf.objects.filter(pk=django_models.OuterRef("want"))
    return rows.annotate(want=django_models.F("books__shelf_id")).alias(
        vb=django_models.FilteredRelation(
            "books__shelf",
            condition=django_models.Q(
                books__shelf__pk=django_models.Subquery(shelf.values("pk")[:1]),
            ),
        ),
    )


def _genre_shelf_reading_a_lookup_annotation(rows: QuerySet[Model]) -> QuerySet[Model]:
    """Alias the shelf with a nested lookup reading the book's annotation."""
    return rows.annotate(want__title=django_models.F("books__title")).alias(
        vb=django_models.FilteredRelation(
            "books__shelf",
            condition=django_models.Q(django_models.Q(want__title__exact="reference")),
        ),
    )


def _genre_shelf_reading_an_exact_annotation(rows: QuerySet[Model]) -> QuerySet[Model]:
    """Read an exact annotation name before a shorter annotation's transform path."""
    return rows.annotate(
        want=django_models.Value("reference"),
        want__title=django_models.F("books__title"),
    ).alias(
        vb=django_models.FilteredRelation(
            "books__shelf",
            condition=django_models.Q(books__shelf__code=django_models.F("want__title")),
        ),
    )


def _branch_books_reading_their_shelf(rows: QuerySet[Model]) -> QuerySet[Model]:
    """Alias each branch's shelves, then their books under a condition reading the shelf alias."""
    return (
        rows.alias(vs=django_models.FilteredRelation("shelves"))
        .annotate(want=django_models.F("vs__code"))
        .alias(
            vbk=django_models.FilteredRelation(
                "vs__books",
                condition=django_models.Q(vs__books__subtitle=django_models.F("want")),
            ),
        )
    )


def _book_genres_reading_a_numbered_join(rows: QuerySet[Model]) -> QuerySet[Model]:
    """Alias the genres of a book's shelf-mates under a condition reading a shelf-mate's title."""
    return rows.annotate(want=django_models.F("shelf__books__title")).alias(
        vg=django_models.FilteredRelation(
            "shelf__books__genres",
            condition=django_models.Q(shelf__books__genres__name=django_models.F("want")),
        ),
    )


def _shelf_neighbours_reading_their_branch(rows: QuerySet[Model]) -> QuerySet[Model]:
    """Alias the shelves of each shelf's other branches under a condition reading its branch."""
    return rows.annotate(want=django_models.F("branch__name")).alias(
        va=django_models.FilteredRelation(
            "alt_branches__shelves",
            condition=django_models.Q(alt_branches__shelves__topic=django_models.F("want")),
        ),
    )


def _tableless_subquery() -> django_models.Exists:
    """Whether the annotation names a shelf, asked in a subquery that joins no table of its own."""
    return django_models.Exists(
        models.Shelf.objects.filter(GreaterThan(django_models.OuterRef("want"), 0)),
    )


def _second_union_arm() -> django_models.Exists:
    """Whether ``bk2`` sits on the annotated shelf, asked in the second arm of a union."""
    return django_models.Exists(
        models.Book.objects.filter(title="none").union(
            _bk2_on(django_models.OuterRef("want")),
        ),
    )


def _genre_shelf_the_rows_filter_first(rows: QuerySet[Model]) -> QuerySet[Model]:
    """Filter the rows over the alias themselves, so Django resolves its condition first."""
    alias = _genre_shelf_where(partial(_two_queries_out, "want"))
    return alias(rows).filter(vb__code="B-2")


_SHELF_REBOUND = (
    "FilteredRelation alias 'vb' reads annotation 'want', which reads 'library_book'; a "
    "filter over the alias joins 'library_book' again to reach 'books__shelf', which "
    "would rebind the annotation to that join, so no filter can scope the alias."
)


class _ReboundCase(NamedTuple):
    """An alias whose condition reads an annotation the filter's own joins would rebind."""

    model: type[Model]
    alias: Callable[[QuerySet[Model]], QuerySet[Model]]
    leaf: str
    column: str
    message: str


_REBOUND_CASES: dict[str, _ReboundCase] = {
    "a-table-the-relations-cross": _ReboundCase(
        models.Genre,
        _genre_shelf_reading_its_book,
        "vb__code",
        "name",
        _SHELF_REBOUND,
    ),
    "a-subquery-annotation": _ReboundCase(
        models.Genre,
        _genre_shelf_reading_a_subquery_annotation,
        "vb__code",
        "name",
        _SHELF_REBOUND,
    ),
    "an-annotations-own-condition": _ReboundCase(
        models.Genre,
        _genre_shelf_reading_an_annotations_condition,
        "vb__code",
        "name",
        _SHELF_REBOUND,
    ),
    "an-annotation-a-condition-subquery-reads": _ReboundCase(
        models.Genre,
        _genre_shelf_reading_an_annotation_in_a_subquery,
        "vb__code",
        "name",
        _SHELF_REBOUND,
    ),
    "an-annotation-read-two-queries-out": _ReboundCase(
        models.Genre,
        _genre_shelf_where(partial(_two_queries_out, "want")),
        "vb__code",
        "name",
        _SHELF_REBOUND,
    ),
    "an-annotation-a-tableless-subquery-reads": _ReboundCase(
        models.Genre,
        _genre_shelf_where(_tableless_subquery),
        "vb__code",
        "name",
        _SHELF_REBOUND,
    ),
    "an-annotation-a-second-union-arm-reads": _ReboundCase(
        models.Genre,
        _genre_shelf_where(_second_union_arm),
        "vb__code",
        "name",
        _SHELF_REBOUND,
    ),
    "a-condition-the-rows-resolved-first": _ReboundCase(
        models.Genre,
        _genre_shelf_the_rows_filter_first,
        "vb__code",
        "name",
        _SHELF_REBOUND,
    ),
    "a-nested-lookup-key": _ReboundCase(
        models.Genre,
        _genre_shelf_reading_a_lookup_annotation,
        "vb__code",
        "name",
        (
            "FilteredRelation alias 'vb' reads annotation 'want__title', which reads "
            "'library_book'; a filter over the alias joins 'library_book' again to reach "
            "'books__shelf', which would rebind the annotation to that join, so no filter "
            "can scope the alias."
        ),
    ),
    "an-exact-annotation-name": _ReboundCase(
        models.Genre,
        _genre_shelf_reading_an_exact_annotation,
        "vb__code",
        "name",
        (
            "FilteredRelation alias 'vb' reads annotation 'want__title', which reads "
            "'library_book'; a filter over the alias joins 'library_book' again to reach "
            "'books__shelf', which would rebind the annotation to that join, so no filter "
            "can scope the alias."
        ),
    ),
    "the-alias-it-starts-at": _ReboundCase(
        models.Branch,
        _branch_books_reading_their_shelf,
        "vbk__title",
        "name",
        (
            "FilteredRelation alias 'vbk' reads annotation 'want', which reads 'vs'; a filter "
            "over the alias joins 'vs' again to reach 'vs__books', which would rebind the "
            "annotation to that join, so no filter can scope the alias."
        ),
    ),
    "a-table-another-relation-joins": _ReboundCase(
        models.Shelf,
        _shelf_neighbours_reading_their_branch,
        "va__code",
        "code",
        (
            "FilteredRelation alias 'va' reads annotation 'want', which reads 'library_branch'; "
            "a filter over the alias joins 'library_branch' again to reach "
            "'alt_branches__shelves', which would rebind the annotation to that join, so no "
            "filter can scope the alias."
        ),
    ),
    "a-numbered-join": _ReboundCase(
        models.Book,
        _book_genres_reading_a_numbered_join,
        "vg__name",
        "title",
        (
            "FilteredRelation alias 'vg' reads annotation 'want', which reads 'T3'; a filter "
            "over the alias joins 'T3' again to reach 'shelf__books__genres', which would "
            "rebind the annotation to that join, so no filter can scope the alias."
        ),
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("case", sorted(_REBOUND_CASES))
def test_an_alias_condition_reading_an_annotation_its_joins_would_rebind_is_refused(
    case: str,
    transport: str,
) -> None:
    """An alias whose condition reads an annotation over a table alias its filter joins again.

    Django renames the filter's own joins when it nests them, the annotation's included, so
    the annotation would read the filter's row of that table: the leaf is refused naming the
    alias, the annotation and the table alias, never answered over another row's value.
    Django itself registers and compiles the nested-lookup-key and exact-annotation-name
    conditions, so their refusal, like every other case's, is the package's own message.
    """
    create_users(1)
    _alias_world()
    selected = _REBOUND_CASES[case]
    schema = _schema(
        _alias_set(
            _AliasCase(
                selected.model,
                selected.alias,
                partial(CharFilter, field_name=selected.leaf),
                "bk2",
                [],
                [],
            ),
            placed_by_set=False,
        ),
        selected.model,
        transport=transport,
        fields=(selected.column,),
        targets=_alias_targets(),
        annotated=selected.alias,
    )
    _refused(
        _post(schema, {"leaf": "bk2"}, transport=transport, selection=selected.column),
        selected.message,
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_leaf_leaves_its_aliass_condition_for_the_rows_to_read(transport: str) -> None:
    """A set reading an alias after a leaf over it keeps the rows Django keeps without the leaf.

    The condition reads the joined shelf two queries out. Each genre is read once per book, with
    that book's shelf, so a condition left bound to the leaf's own join would drop the row
    whose annotated book is not ``bk2``.
    """
    create_users(1)
    _alias_world()
    alias = _genre_shelf_where(partial(_two_queries_out, "books__shelf_id"))

    class ReadAgain(FilterSet):
        leaf = CharFilter(field_name="vb__code")

        class Meta:
            model = models.Genre
            fields = []

        @override
        def filter_queryset(self, queryset: QuerySet[Model]) -> QuerySet[Model]:
            return super().filter_queryset(queryset).filter(vb__code="B-2")

    payload = _post(
        _schema(
            ReadAgain,
            models.Genre,
            transport=transport,
            targets=_alias_targets(),
            annotated=alias,
        ),
        {"leaf": "B-2"},
        transport=transport,
        selection="name",
        client=_alias_client(transport, "staff"),
    )
    django_rows = alias(models.Genre.objects.order_by("pk")).filter(vb__code="B-2")
    assert list(django_rows.values_list("name", flat=True)) == ["hidden", "hidden"]
    assert payload == {"data": {"rows": [{"name": "hidden"}, {"name": "hidden"}]}}, payload


@pytest.fixture
def branch_abs_lookup() -> Iterator[None]:
    """Register Django's native transform on the key for this test's schema lifetime only."""
    with register_lookup(django_models.BigIntegerField, Abs):
        yield


def _branch_names_as_abs(rows: QuerySet[Model]) -> QuerySet[Model]:
    """An ordinary text annotation named like a transform registered on the branch key."""
    return rows.annotate(abs=django_models.F("name"))


def _branch_abs_target(cls: type[object], rows: QuerySet[Model], info: object) -> QuerySet[Model]:
    del cls, info
    return _branch_names_as_abs(rows)


def _branch_abs_criteria() -> tuple[type[FilterSet], type[FilterSet]]:
    """Own and expanded leaves comparing the same text annotation on each shelf's branch."""

    class BranchCriteria(FilterSet):
        keys = ListFilter(field_name="id__abs", lookup_expr="in")
        names = ListFilter(field_name="abs", lookup_expr="in")

        class Meta:
            model = models.Branch
            fields = []

    class ShelfCriteria(FilterSet):
        names = ListFilter(field_name="branch__abs", lookup_expr="in")
        native_names = ListFilter(field_name="branch__name", lookup_expr="in")
        lengths = ListFilter(field_name="code_length__abs", lookup_expr="in")
        branch = RelatedFilter(BranchCriteria, field_name="branch")

        class Meta:
            model = models.Shelf
            fields = []

    return BranchCriteria, ShelfCriteria


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("branch_abs_lookup")
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    "spelling",
    [
        "own-flat",
        "child-flat",
        "child-nested",
        "native-field",
        "generated-transform",
        "scalar-transform",
        "own-annotation",
    ],
)
def test_a_last_hop_annotation_is_not_guessed_from_the_related_keys_transform(
    spelling: str,
    transport: str,
) -> None:
    """A flat and nested leaf read the same target annotation, while native transforms still work."""
    north = models.Branch.objects.create(name="north")
    south = models.Branch.objects.create(name="southern")
    for branch in (north, south):
        models.Shelf.objects.create(branch=branch, code=branch.name)
    branch_criteria, shelf_criteria = _branch_abs_criteria()
    if spelling in {"scalar-transform", "own-annotation"}:
        schema = _schema(
            branch_criteria,
            models.Branch,
            transport=transport,
            annotated=_branch_names_as_abs,
        )
        where = (
            {"keys": {"in_": [str(north.pk)]}}
            if spelling == "scalar-transform"
            else {"names": {"in_": ["north"]}}
        )
        selection = "name"
    else:
        selection = "code"
        branch_type = make_django_type(
            "BranchAbsAnnotationTarget",
            models.Branch,
            ("name",),
            node=False,
            namespace_extra={"get_queryset": classmethod(_branch_abs_target)},
        )
        schema = _schema(
            shelf_criteria,
            models.Shelf,
            transport=transport,
            fields=(selection,),
            targets=(branch_type,),
        )
        value: JSONObject = {"in_": ["north"]}
        where = (
            {"branch": {"names": value}}
            if spelling == "child-nested"
            else {"branch__names": value}
            if spelling == "child-flat"
            else {"lengths": {"in_": ["5"]}}
            if spelling == "generated-transform"
            else {"native_names" if spelling == "native-field" else "names": value}
        )
    assert _post(schema, where, transport=transport, selection=selection) == {
        "data": {"rows": [{selection: "north"}]},
    }


@pytest.mark.django_db
@pytest.mark.usefixtures("branch_abs_lookup")
@pytest.mark.parametrize("child", [False, True], ids=["own-flat", "child-flat"])
def test_raw_last_hop_annotation_members_use_the_target_form_field(*, child: bool) -> None:
    """Raw `.qs` filters text members rather than rejecting them as the related key's integers."""
    for name in ("north", "south"):
        branch = models.Branch.objects.create(name=name)
        models.Shelf.objects.create(branch=branch, code=name)
    _branch_criteria, shelf_criteria = _branch_abs_criteria()
    branch_type = make_django_type(
        "RawBranchAbsAnnotationTarget",
        models.Branch,
        ("name",),
        node=False,
        namespace_extra={"get_queryset": classmethod(_branch_abs_target)},
    )
    schema = _schema(
        shelf_criteria,
        models.Shelf,
        transport="sync",
        fields=("code",),
        targets=(branch_type,),
        direct=True,
    )
    assert _post(
        schema,
        {"branch__names" if child else "names": ["north"]},
        transport="sync",
        selection="code",
    ) == {"data": {"rows": [{"code": "north"}]}}


class _CleanCreatedYear(NamedTuple):
    """One request over a form whose ``clean`` derives ``year`` from ``label`` after removing it."""

    payload: JSONObject
    form: Form
    cleans: list[Form]
    native_pks: Callable[[], list[int]]
    kept_pk: int


def _post_clean_created_year(
    transport: str,
    insertion: str,
    label: str,
    *,
    plain: bool,
) -> _CleanCreatedYear:
    """Post ``label`` to a set whose form derives the removed ``year`` field at ``insertion``.

    Asserts the native django-filter set derives the same ``year`` without the field and that
    the request built exactly one form, cleaned once, still lacking ``year``.
    """
    kept = cleaned_specimen(label, kept=True)
    older = cleaned_specimen(f"{label}-old", kept=False)
    older.occurred_on = datetime.date(2020, 1, 2)
    older.save(update_fields=["occurred_on"])
    cleaned_specimen("other", kept=True)
    forms_built: list[Form] = []
    cleans: list[Form] = []

    class DerivedForm(Form):
        cleaned_data: dict[str, object]

        def __init__(
            self,
            data: dict[str, object] | QueryDict | None = None,
            *,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, prefix=prefix)
            self.fields.pop("year")
            forms_built.append(self)

        def derive(self) -> None:
            if self.cleaned_data.get("label"):
                self.cleaned_data["year"] = int(require_instance(self.cleaned_data["label"], str))

        @override
        def clean(self) -> dict[str, object] | None:
            cleaned = super().clean()
            if insertion == "clean":
                self.derive()
            return cleaned

        @override
        def full_clean(self) -> None:
            cleans.append(self)
            super().full_clean()
            if insertion == "post-super":
                self.derive()

    class NativeCriteria(NativeFilterSet):
        year = NumberFilter(field_name="occurred_on", lookup_expr="year__gte")
        label = CharFilter(field_name="label", lookup_expr="startswith")

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = []
            form = DerivedForm

    native = NativeCriteria(data={"label": label})
    assert native.is_valid(), native.errors
    assert native.form.cleaned_data["year"] == int(label)
    assert "year" not in native.form.fields
    forms_built.clear()
    cleans.clear()

    class Criteria(FilterSet):
        year = NumberFilter(field_name="occurred_on", lookup_expr="year__gte")
        label = CharFilter(field_name="label", lookup_expr="startswith")

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = []
            form = DerivedForm

    class PlainCriteria(Criteria):
        @property
        @override
        def form(self) -> Form:
            if not hasattr(self, "_consumer_form"):
                self._consumer_form = self.get_form_class()(self.data, prefix=self.form_prefix)
            return self._consumer_form

    schema = _schema(
        PlainCriteria if plain else Criteria,
        scalar_models.ScalarSpecimen,
        transport=transport,
        direct=transport == "raw",
        fields=("label",),
    )
    payload = _post(
        schema,
        {"label": label},
        transport="sync" if transport == "raw" else transport,
        selection="label",
    )
    assert len(forms_built) == 1
    form = forms_built[0]
    assert "year" not in form.fields
    return _CleanCreatedYear(
        payload,
        form,
        cleans,
        lambda: list(native.qs.values_list("pk", flat=True)),
        saved_pk(kept),
    )


#: Every executor and form shape a clean-created ``year`` is applied through.
_CLEAN_CREATED_YEAR_ROUTES = pytest.mark.parametrize(
    ("transport", "plain"),
    [
        ("raw", False),
        ("sync", False),
        ("async", False),
        ("sync", True),
        ("async", True),
    ],
)


@pytest.mark.django_db(transaction=True)
@_CLEAN_CREATED_YEAR_ROUTES
@pytest.mark.parametrize("insertion", ["clean", "post-super"])
def test_clean_created_year_without_form_field_keeps_native_filter_and_error_policy(
    transport: str,
    insertion: str,
    *,
    plain: bool,
) -> None:
    """A ``year`` the form's clean derives with no form field filters as django-filter's does.

    Its unbindable value is
    ``test_clean_created_year_without_form_field_refuses_a_value_the_database_cannot_bind`` and,
    on raw ``.qs``,
    ``test_clean_created_year_without_form_field_raw_qs_skips_a_value_the_database_cannot_bind``.
    """
    result = _post_clean_created_year(transport, insertion, "2026", plain=plain)

    assert result.native_pks() == [result.kept_pk]
    assert result.payload == {"data": {"rows": [{"label": "2026"}]}}, result.payload
    assert result.cleans == [result.form]
    assert result.form.errors.get_json_data() == {}
    assert result.form.cleaned_data["year"] == 2026
    assert result.form.is_valid() is True


#: The form error an unbindable clean-created ``year`` leaves on ``__all__``.
_UNBINDABLE_YEAR: JSONObject = {
    "__all__": [{"message": "Enter a value the database can represent.", "code": "invalid"}],
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("transport", "plain"),
    [
        ("sync", False),
        ("async", False),
        ("sync", True),
        ("async", True),
    ],
)
@pytest.mark.parametrize("insertion", ["clean", "post-super"])
def test_clean_created_year_without_form_field_refuses_a_value_the_database_cannot_bind(
    transport: str,
    insertion: str,
    *,
    plain: bool,
) -> None:
    """An unbindable clean-created ``year`` is ``FILTER_INVALID`` keyed ``__all__``."""
    result = _post_clean_created_year(transport, insertion, "10000", plain=plain)

    assert result.payload == _filter_invalid(_UNBINDABLE_YEAR), result.payload
    assert result.cleans == [result.form]
    assert result.form.errors.get_json_data() == _UNBINDABLE_YEAR
    assert "year" not in result.form.cleaned_data
    assert result.form.is_valid() is False


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("insertion", ["clean", "post-super"])
def test_clean_created_year_without_form_field_raw_qs_skips_a_value_the_database_cannot_bind(
    insertion: str,
) -> None:
    """Raw ``.qs`` drops an unbindable clean-created ``year`` and filters by the rest, as native."""
    result = _post_clean_created_year("raw", insertion, "10000", plain=False)

    assert result.payload == {
        "data": {"rows": [{"label": "10000"}, {"label": "10000-old"}]},
    }, result.payload
    assert result.cleans == [result.form]
    assert result.form.errors.get_json_data() == _UNBINDABLE_YEAR
    assert "year" not in result.form.cleaned_data
    assert result.form.is_valid() is False


class _PostcleanWorld(NamedTuple):
    """A clean-created ``lag`` value whose form field the consumer form removed."""

    kept: models.Branch
    derived: list[datetime.timedelta]
    form: type[Form]
    criterion: Callable[[], Filter]
    events: list[str]
    forms_built: list[Form]


def _postclean_world(insertion: str, scenario: str) -> _PostcleanWorld:
    """Seed shelves on a ``kept`` and an ``other`` branch; build the form and the criterion.

    The form drops its ``lag`` field and adds the derived value at ``insertion``; a
    ``native-invalid`` scenario adds an ordinary ``code`` error, a ``noop`` one declares the
    criterion as a choice filter that filters nothing, and ``huge`` derives a value past the
    integer-microsecond range.
    """
    branch = models.Branch.objects.create(name="kept")
    other = models.Branch.objects.create(name="other")
    models.Shelf.objects.create(branch=branch, code="pick")
    models.Shelf.objects.create(branch=other, code="pick")
    models.Shelf.objects.create(branch=branch, code="other")
    events: list[str] = []
    forms_built: list[Form] = []
    days = 999999999 if scenario == "huge" else 1
    derived = [datetime.timedelta(days=days)]

    class DerivedForm(Form):
        def __init__(
            self,
            data: dict[str, object] | QueryDict | None = None,
            *,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, prefix=prefix)
            self.fields.pop("lag")
            forms_built.append(self)

        @override
        def clean(self) -> dict[str, object] | None:
            events.append("clean")
            cleaned = super().clean()
            if insertion == "clean":
                self.cleaned_data["lag"] = derived
            if scenario == "native-invalid":
                self.add_error("code", ValidationError("ordinary refusal", code="ordinary"))
            return cleaned

        @override
        def full_clean(self) -> None:
            super().full_clean()
            events.append("post.super")
            if insertion == "post-super":
                self.cleaned_data["lag"] = derived

    class DurationMembers(BaseInFilter, DurationFilter):
        pass

    def criterion() -> Filter:
        if scenario == "noop":
            return _NoopDurationChoices(
                field_name="branch__lag",
                choices=[(derived[0], "one day")],
                required=True,
            )
        return DurationMembers(field_name="branch__lag", lookup_expr="in")

    return _PostcleanWorld(branch, derived, DerivedForm, criterion, events, forms_built)


class _NoopDurationChoices(MultipleChoiceFilter):
    always_filter = False


_INSERTIONS = ["clean", "post-super"]


def _post_native_postclean(insertion: str, scenario: str) -> JSONObject:
    """Post ``code: "pick"`` over the world to django-filter's own set, ``lag`` annotated."""
    world = _postclean_world(insertion, scenario)

    class NativeCriteria(NativeFilterSet):
        lag = world.criterion()
        code = CharFilter(field_name="code")

        class Meta:
            model = models.Shelf
            fields = []
            form = world.form

    annotated = models.Shelf.objects.order_by("pk").annotate(
        branch__lag=django_models.Case(
            django_models.When(
                branch=world.kept,
                then=django_models.Value(datetime.timedelta(days=1)),
            ),
            default=django_models.Value(datetime.timedelta(days=2)),
            output_field=django_models.DurationField(),
        ),
    )
    branch_type = make_django_type("NativeBranch", models.Branch, ("name",), node=False)
    shelf_type = make_django_type("NativeShelf", models.Shelf, ("code", "branch"), node=False)

    def resolve_rows(where: strawberry.scalars.JSON) -> QuerySet[Model]:
        return NativeCriteria(data=json_object(where), queryset=annotated).qs

    @strawberry.type
    class Query:
        rows: QuerySet[Model] = strawberry.field(
            resolver=resolve_rows,
            graphql_type=list[shelf_type],
        )

    finalize_django_types()
    schema = DjangoSchema(
        query=Query,
        types=(branch_type,),
        config=strawberry_config(),
        error_policy={"enabled": False},
    )
    return _post(schema, {"code": "pick"}, transport="sync", selection="code branch { name }")


@pytest.mark.django_db
@pytest.mark.parametrize("insertion", _INSERTIONS)
@pytest.mark.parametrize(
    ("scenario", "rows"),
    [
        pytest.param("valid", [("pick", "kept")], id="valid"),
        pytest.param("native-invalid", [("pick", "kept"), ("other", "kept")], id="native-invalid"),
        pytest.param("noop", [("pick", "kept"), ("pick", "other")], id="noop"),
        pytest.param("huge", [], id="huge-binds-natively", marks=_NATIVE_DURATIONS),
    ],
)
def test_django_filter_applies_a_clean_created_value_without_its_form_field(
    insertion: str,
    scenario: str,
    rows: list[tuple[str, str]],
) -> None:
    """django-filter filters by the value a consumer's clean creates for a dropped field.

    The oracle the package's post-clean owner is held to. Another field's error drops that
    field alone, and an ``always_filter = False`` choice filter reads its one created choice
    as a no-op.
    """
    assert _post_native_postclean(insertion, scenario) == {
        "data": {"rows": [{"code": code, "branch": {"name": name}} for code, name in rows]},
    }


@pytest.mark.django_db
@pytest.mark.parametrize("insertion", _INSERTIONS)
@_INTEGER_DURATIONS
def test_django_filter_hands_the_database_a_clean_created_value_it_cannot_bind(
    insertion: str,
) -> None:
    """django-filter validates no created value: the database driver refuses the member."""
    payload = _post_native_postclean(insertion, "huge")
    _refused(payload, "Python int too large to convert to SQLite INTEGER")


#: The set's colour (``raw`` a ``FilterSet(data=...)`` built in the resolver) and whether its
#: ``form`` property is a consumer's own cached build.
_POSTCLEAN_SURFACES = [
    pytest.param("raw", False, id="raw"),
    pytest.param("sync", False, id="sync"),
    pytest.param("async", False, id="async"),
    pytest.param("sync", True, id="sync-consumer-form"),
    pytest.param("async", True, id="async-consumer-form"),
]

#: The served surfaces alone: those that answer a form error as ``FILTER_INVALID``.
_SERVED_POSTCLEAN_SURFACES = _POSTCLEAN_SURFACES[1:]

#: What ``cleaned_data.get("lag", ...)`` answers once a bind error drops the value.
_NO_LAG = "<absent>"


def _postclean_owner(
    transport: str,
    insertion: str,
    scenario: str,
    record_compiled_sql: RecordCompiledSql,
    *,
    plain: bool,
) -> tuple[JSONObject, list[str], _PostcleanWorld]:
    """Post ``code: "pick"`` over the world, the branch type's hook annotating ``lag``.

    Returns the payload, every statement compiled from the hook's set-up on and the world.
    """
    world = _postclean_world(insertion, scenario)
    recorded = record_compiled_sql()

    class Criteria(FilterSet):
        lag = world.criterion()
        code = CharFilter(field_name="code")

        class Meta:
            model = models.Shelf
            fields = []
            form = world.form

    class PlainCriteria(Criteria):
        @property
        @override
        def form(self) -> Form:
            if not hasattr(self, "_consumer_form"):
                self._consumer_form = self.get_form_class()(self.data, prefix=self.form_prefix)
            return self._consumer_form

    def owner(cls: type[object], rows: QuerySet[Model], info: object) -> QuerySet[Model]:
        del cls, info
        assert tables_named(recorded, *app_tables()) == [], recorded
        world.events.append("hook")
        return rows.annotate(
            lag=django_models.Case(
                django_models.When(
                    pk=world.kept.pk,
                    then=django_models.Value(datetime.timedelta(days=1)),
                ),
                default=django_models.Value(datetime.timedelta(days=2)),
                output_field=django_models.DurationField(),
            ),
        )

    async def async_owner(
        cls: type[object],
        rows: QuerySet[Model],
        info: object,
    ) -> QuerySet[Model]:
        return owner(cls, rows, info)

    target = make_django_type(
        "RemovedFieldAnnotationOwner",
        models.Branch,
        ("name",),
        node=False,
        namespace_extra={
            "get_queryset": classmethod(async_owner if transport == "async" else owner),
        },
    )
    schema = _schema(
        PlainCriteria if plain else Criteria,
        models.Shelf,
        transport=transport,
        direct=transport == "raw",
        fields=("code",),
        targets=(target,),
    )
    where: JSONObject = {"code": "pick"}
    if scenario == "noop":
        # A removed field has no widget reader, even when wire data still names it.
        where["lag"] = ["not read"] if transport == "raw" else {"exact": ["not read"]}
    payload = _post(
        schema,
        where,
        transport="sync" if transport == "raw" else transport,
        selection="code",
    )
    return payload, recorded, world


def _codes(*codes: str) -> JSONObject:
    return {"data": {"rows": [{"code": code} for code in codes]}}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("transport", "plain"), _POSTCLEAN_SURFACES)
@pytest.mark.parametrize("insertion", _INSERTIONS)
@pytest.mark.parametrize(
    (
        "scenario",
        "expected",
        "days",
        "owner_events",
    ),
    [
        pytest.param("valid", _codes("pick"), 1, ["hook"], id="valid"),
        pytest.param(
            "huge",
            _codes(),
            999999999,
            ["hook"],
            id="huge-binds-natively",
            marks=_NATIVE_DURATIONS,
        ),
        pytest.param("noop", _codes("pick", "pick"), 1, [], id="noop"),
    ],
)
def test_clean_created_annotation_without_form_field_uses_one_postclean_owner(
    transport: str,
    insertion: str,
    scenario: str,
    expected: JSONObject,
    days: int,
    owner_events: list[str],
    record_compiled_sql: RecordCompiledSql,
    *,
    plain: bool,
) -> None:
    """One form, cleaned once, hands its created value to one owner after ``full_clean``.

    The shelf rows are read in one statement after the hook; a no-op choice filter never asks
    the owner.
    """
    payload, recorded, world = _postclean_owner(
        transport,
        insertion,
        scenario,
        record_compiled_sql,
        plain=plain,
    )

    assert payload == expected, payload
    assert table_reads(recorded, "library_shelf", "library_branch") == {
        "library_shelf": 1,
        "library_branch": 0,
    }, recorded
    assert len(world.forms_built) == 1
    form = world.forms_built[0]
    assert "lag" not in form.fields
    assert form.errors.get_json_data() == {}
    assert form.cleaned_data["lag"] == [datetime.timedelta(days=days)]
    assert world.events == ["clean", "post.super", *owner_events]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("insertion", _INSERTIONS)
@pytest.mark.parametrize(
    (
        "scenario",
        "expected",
        "errors",
        "lag",
        "owner_events",
    ),
    [
        pytest.param(
            "huge",
            _codes("pick", "pick"),
            {"__all__": [_UNBINDABLE]},
            _NO_LAG,
            ["hook"],
            id="huge-refused",
            marks=_INTEGER_DURATIONS,
        ),
        pytest.param(
            "native-invalid",
            _codes("pick", "pick", "other"),
            {"code": [{"message": "ordinary refusal", "code": "ordinary"}]},
            [datetime.timedelta(days=1)],
            [],
            id="native-invalid",
        ),
    ],
)
def test_a_raw_postclean_form_error_omits_the_created_leaf_and_keeps_safe_siblings(
    insertion: str,
    scenario: str,
    expected: JSONObject,
    errors: JSONObject,
    lag: object,
    owner_events: list[str],
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """Under a form error a raw ``.qs`` drops the leaf ``clean`` created and keeps ``code``.

    A created value the database cannot bind is the error. An ordinary error on ``code``
    leaves the created value unasked, its hook unrun, so neither leaf narrows the rows.
    """
    payload, recorded, world = _postclean_owner(
        "raw",
        insertion,
        scenario,
        record_compiled_sql,
        plain=False,
    )

    assert payload == expected, payload
    assert table_reads(recorded, "library_shelf", "library_branch") == {
        "library_shelf": 1,
        "library_branch": 0,
    }, recorded
    assert len(world.forms_built) == 1
    form = world.forms_built[0]
    assert "lag" not in form.fields
    assert form.errors.get_json_data() == errors
    assert form.cleaned_data.get("lag", _NO_LAG) == lag
    assert world.events == ["clean", "post.super", *owner_events]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("transport", "plain"), _SERVED_POSTCLEAN_SURFACES)
@pytest.mark.parametrize("insertion", _INSERTIONS)
@pytest.mark.parametrize(
    (
        "scenario",
        "errors",
        "lag",
        "owner_events",
    ),
    [
        pytest.param(
            "huge",
            {"__all__": [_UNBINDABLE]},
            _NO_LAG,
            ["hook"],
            id="huge-refused",
            marks=_INTEGER_DURATIONS,
        ),
        pytest.param(
            "native-invalid",
            {"code": [{"message": "ordinary refusal", "code": "ordinary"}]},
            [datetime.timedelta(days=1)],
            [],
            id="native-invalid",
        ),
    ],
)
def test_a_served_postclean_form_error_is_refused_before_any_read(
    transport: str,
    insertion: str,
    scenario: str,
    errors: JSONObject,
    lag: object,
    owner_events: list[str],
    record_compiled_sql: RecordCompiledSql,
    *,
    plain: bool,
) -> None:
    """A served set answers its one form's error as ``FILTER_INVALID`` and reads no table."""
    payload, recorded, world = _postclean_owner(
        transport,
        insertion,
        scenario,
        record_compiled_sql,
        plain=plain,
    )

    assert payload == _filter_invalid(errors), payload
    assert tables_named(recorded, *app_tables()) == [], recorded
    assert len(world.forms_built) == 1
    form = world.forms_built[0]
    assert "lag" not in form.fields
    assert form.errors.get_json_data() == errors
    assert form.cleaned_data.get("lag", _NO_LAG) == lag
    assert world.events == ["clean", "post.super", *owner_events]


def _derived_key_form(
    key: str,
    source: str,
    derive: Callable[[str], object],
    *,
    remove: bool,
) -> type[Form]:
    """A consumer form whose ``clean`` derives ``key`` from ``source``; ``remove`` drops its field."""

    class DerivedForm(Form):
        cleaned_data: dict[str, object]

        def __init__(
            self,
            data: dict[str, object] | QueryDict | None = None,
            *,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, prefix=prefix)
            if remove:
                del self.fields[key]

        @override
        def clean(self) -> dict[str, object] | None:
            cleaned = super().clean()
            if self.cleaned_data.get(source):
                self.cleaned_data[key] = derive(require_instance(self.cleaned_data[source], str))
            return cleaned

    return DerivedForm


def _clean_created_specimen_schema(transport: str, *, derived: str) -> DjangoSchema:
    """Build a specimen set whose form derives ``derived`` from ``label`` in ``clean``.

    A derived ``year`` replaces the removed ``year`` field; ``bogus`` names no filter.
    """
    cleaned_specimen("2026", kept=True)
    older = cleaned_specimen("2026-old", kept=False)
    older.occurred_on = datetime.date(2020, 1, 2)
    older.save(update_fields=["occurred_on"])
    cleaned_specimen("other", kept=True)

    class Criteria(FilterSet):
        year = NumberFilter(field_name="occurred_on", lookup_expr="year__gte")
        label = CharFilter(field_name="label", lookup_expr="startswith")

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = []
            form = _derived_key_form(derived, "label", int, remove=derived == "year")

    return _schema(
        Criteria,
        scalar_models.ScalarSpecimen,
        transport=transport,
        fields=("label",),
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("where", "labels"),
    [
        pytest.param({"and_": [{"label": "2026"}]}, ["2026"], id="and_"),
        pytest.param({"or_": [{"label": "2026"}]}, ["2026"], id="or_"),
        pytest.param({"not_": {"label": "2026"}}, ["2026-old", "other"], id="not_"),
    ],
)
def test_clean_created_value_without_form_field_applies_wherever_the_form_binds(
    where: JSONObject,
    labels: list[str],
    transport: str,
) -> None:
    """A value ``clean`` supplies for a field ``__init__`` removed applies as django-filter applies it.

    Each logical arm binds the consumer form again and applies the derived value with its
    filter, as ``BaseFilterSet.filter_queryset`` applies every ``cleaned_data`` key. A
    ``RelatedFilter`` child set binds its own
    (``test_clean_created_value_without_form_field_applies_in_the_child_set_that_binds_it``);
    a derived key naming no filter raises the ``KeyError`` that loop raises
    (``test_clean_created_value_naming_no_filter_raises_the_key_error_the_native_loop_raises``).
    """
    schema = _clean_created_specimen_schema(transport, derived="year")

    payload = _post(schema, where, transport=transport, selection="label")

    assert payload == {"data": {"rows": [{"label": label} for label in labels]}}, payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_clean_created_value_without_form_field_applies_in_the_child_set_that_binds_it(
    transport: str,
) -> None:
    """A ``RelatedFilter`` child set's form derives a removed field's value and its filter applies it."""
    kept = models.Branch.objects.create(name="x", city="x")
    other = models.Branch.objects.create(name="y", city="x")
    models.Shelf.objects.create(branch=kept, code="kept")
    models.Shelf.objects.create(branch=other, code="other")

    class Child(FilterSet):
        name = CharFilter()
        city = CharFilter()

        class Meta:
            model = models.Branch
            fields = []
            form = _derived_key_form("name", "city", str, remove=True)

    class Parent(FilterSet):
        branch = RelatedFilter(Child)

        class Meta:
            model = models.Shelf
            fields = []

    target = make_django_type(
        "RemovedFieldChildTarget",
        models.Branch,
        ("name",),
        node=False,
        meta_extra={"filterset_class": Child},
    )
    schema = _schema(
        Parent,
        models.Shelf,
        transport=transport,
        fields=("code",),
        targets=(target,),
    )

    payload = _post(schema, {"branch": {"city": "x"}}, transport=transport, selection="code")

    assert payload == {"data": {"rows": [{"code": "kept"}]}}, payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_clean_created_value_naming_no_filter_raises_the_key_error_the_native_loop_raises(
    transport: str,
) -> None:
    """A key ``clean`` derives that names no filter raises ``KeyError``, as ``filter_queryset`` does."""
    schema = _clean_created_specimen_schema(transport, derived="bogus")

    payload = _post(schema, {"label": "2026"}, transport=transport, selection="label")

    _refused(payload, "'bogus'")


class _ProjectFields(dict[str, FormField]):
    """A project's own mapping type for a form's ``fields``."""


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["raw", "sync", "async"])
@pytest.mark.parametrize(
    ("shape", "where", "labels"),
    [
        pytest.param(
            "removed-silent",
            {"label": "2026", "year": 2020},
            ["2026", "2026-old"],
            id="removed-silent-sent",
        ),
        pytest.param(
            "removed-silent",
            {"label": "2026"},
            ["2026", "2026-old"],
            id="removed-silent-unsent",
        ),
        pytest.param("replaced", {"year": "2026"}, ["2026", "other"], id="replaced"),
        pytest.param(
            "clean-deletes-key",
            {"label": "2026", "year": 2026},
            ["2026", "2026-old"],
            id="clean-deletes-key",
        ),
        pytest.param("get-form-class", {"label": "2026"}, ["2026"], id="get-form-class"),
        pytest.param("project-fields", {"label": "2026"}, ["2026"], id="project-fields"),
    ],
)
def test_a_consumer_form_editing_its_fields_answers_as_django_filter(
    shape: str,
    where: JSONObject,
    labels: list[str],
    transport: str,
) -> None:
    """A consumer form that removes, replaces or rebinds its fields filters as django-filter does.

    A field ``__init__`` removed is never read from the data while ``clean`` leaves its name
    unset; a replacing field cleans the name its own way; a key ``clean`` deletes applies
    nothing; a removed field whose value ``clean`` supplies applies that value, whether the
    form comes from ``get_form_class`` or keeps a project mapping as ``fields`` beside a lazy
    label.
    """
    cleaned_specimen("2026", kept=True)
    older = cleaned_specimen("2026-old", kept=False)
    older.occurred_on = datetime.date(2020, 1, 2)
    older.save(update_fields=["occurred_on"])
    cleaned_specimen("other", kept=True)

    class EditingForm(Form):
        cleaned_data: dict[str, object]

        def __init__(
            self,
            data: dict[str, object] | QueryDict | None = None,
            *,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, prefix=prefix)
            if shape == "project-fields":
                self.fields = _ProjectFields(self.fields)
                self.fields["label"].label = gettext_lazy("Label")
            if shape == "replaced":
                self.fields["year"] = FormCharField(required=False)
            elif shape != "clean-deletes-key":
                del self.fields["year"]

        @override
        def clean(self) -> dict[str, object] | None:
            cleaned = super().clean()
            if shape == "clean-deletes-key":
                del self.cleaned_data["year"]
            elif shape in {"get-form-class", "project-fields"}:
                self.cleaned_data["year"] = int(require_instance(self.cleaned_data["label"], str))
            return cleaned

    form_class = Form if shape == "get-form-class" else EditingForm

    def edited(generated: type[Form]) -> type[Form]:
        if shape != "get-form-class":
            return generated
        return type(generated.__name__, (EditingForm, generated), {})

    class NativeCriteria(NativeFilterSet):
        year = NumberFilter(field_name="occurred_on", lookup_expr="year__gte")
        label = CharFilter(field_name="label", lookup_expr="startswith")

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = []
            form = form_class

        @override
        def get_form_class(self) -> type[Form]:
            return edited(super().get_form_class())

    class Criteria(FilterSet):
        year = NumberFilter(field_name="occurred_on", lookup_expr="year__gte")
        label = CharFilter(field_name="label", lookup_expr="startswith")

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = []
            form = form_class

        @override
        def get_form_class(self) -> type[Form]:
            return edited(super().get_form_class())

    native = NativeCriteria(data=dict(where))
    assert sorted(native.qs.values_list("label", flat=True)) == labels
    schema = _schema(
        Criteria,
        scalar_models.ScalarSpecimen,
        transport=transport,
        direct=transport == "raw",
        fields=("label",),
    )
    payload = _post(
        schema,
        where,
        transport="sync" if transport == "raw" else transport,
        selection="label",
    )
    assert payload == {"data": {"rows": [{"label": label} for label in labels]}}, payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["raw", "sync", "async"])
@pytest.mark.parametrize("remove", [False, True])
def test_a_head_value_clean_supplies_runs_as_declared_whether_or_not_its_field_remains(
    transport: str,
    record_compiled_sql: RecordCompiledSql,
    *,
    remove: bool,
) -> None:
    """A ``RelatedFilter`` head ``clean`` supplies is absent with or without its form field.

    The request names no head, so the head runs as declared and reads no visibility: the same
    rows and the same one statement whether ``__init__`` removed the head's field or kept it,
    though the target type's ``get_queryset`` hides the branch the value names.
    """
    hidden = models.Branch.objects.create(name="hidden")
    shown = models.Branch.objects.create(name="shown")
    models.Shelf.objects.create(branch=hidden, code="pick-hidden")
    models.Shelf.objects.create(branch=shown, code="pick-shown")
    hooks: list[str] = []

    class Child(FilterSet):
        name = CharFilter()

        class Meta:
            model = models.Branch
            fields = []

    class Parent(FilterSet):
        branch = RelatedFilter(Child)
        code = CharFilter(field_name="code", lookup_expr="startswith")

        class Meta:
            model = models.Shelf
            fields = []
            form = _derived_key_form("branch", "code", lambda _: hidden, remove=remove)

    def hide(cls: type[object], rows: QuerySet[Model], info: object) -> QuerySet[Model]:
        del cls, info
        hooks.append("hook")
        return rows.exclude(name="hidden")

    target = make_django_type(
        "CleanedHeadTarget",
        models.Branch,
        ("name",),
        node=False,
        namespace_extra={"get_queryset": classmethod(hide)},
    )
    schema = _schema(
        Parent,
        models.Shelf,
        transport=transport,
        direct=transport == "raw",
        fields=("code",),
        targets=(target,),
    )
    recorded = record_compiled_sql()
    payload = _post(
        schema,
        {"code": "pick"},
        transport="sync" if transport == "raw" else transport,
        selection="code",
    )
    assert payload == {"data": {"rows": [{"code": "pick-hidden"}]}}, payload
    assert table_reads(recorded, "library_shelf", "library_branch") == {
        "library_shelf": 1,
        "library_branch": 0,
    }, recorded
    assert hooks == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async", "direct"])
def test_logical_sibling_staging_reads_each_form_a_fixed_number_of_times(transport: str) -> None:
    cleaned_specimen("kept", kept=True)
    reads: list[int] = []

    class Criteria(FilterSet):
        label = CharFilter(field_name="label")

        class Meta:
            model = scalar_models.ScalarSpecimen
            fields = []

        @property
        @override
        def form(self) -> Form:
            reads.append(1)
            return super().form

    direct = transport == "direct"
    schema = _schema(
        Criteria,
        scalar_models.ScalarSpecimen,
        transport="sync" if direct else transport,
        fields=("label",),
        direct=direct,
    )
    counts: list[int] = []
    payloads: list[JSONObject] = []
    for arms in (2, 4, 6):
        reads.clear()
        payloads.append(
            _post(
                schema,
                {"or" if direct else "or_": [{"label": "kept"}] * arms},
                transport="sync" if direct else transport,
                selection="label",
            ),
        )
        counts.append(len(reads))
    assert payloads == [{"data": {"rows": [{"label": "kept"}]}}] * 3, payloads
    assert 0 < counts[1] - counts[0] == counts[2] - counts[1], counts


_LAG = {"lag": {"in_": ["1 00:00:00"]}}
_BAD = {"amount": {"gt": "1e51"}}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("arms", "owner_calls"),
    [
        pytest.param([{**_BAD, "or_": [{"or_": [_LAG, {}]}]}], ["default"], id="first-grandchild"),
        pytest.param([{**_BAD, "or_": [{"or_": [{}, _LAG]}]}], [], id="second-grandchild"),
        pytest.param([_BAD, {"or_": [_LAG, {}]}], [], id="after-an-invalid-sibling"),
    ],
)
def test_a_raw_logical_domain_suppresses_new_owners_once_an_earlier_arm_has_finished(
    arms: list[JSONObject],
    owner_calls: list[str],
) -> None:
    """A raw set's arm skips its missing-parser owner once an arm before it finished invalid.

    A raw domain holds no verdict before its forms are asked: an arm built under an invalid
    ancestor still acquires its owner until an arm of its own parent has finished building.
    Every arrangement answers the first arm's ``amount`` refusal alone.
    """
    scalar_models.NullableScalarSpecimen.objects.create(label="kept")
    calls: list[str] = []

    class Criteria(FilterSet):
        lag = ListFilter(field_name="partner__lag", lookup_expr="in")
        amount = NumberFilter(field_name="signed_big", lookup_expr="gt")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []

    target = make_django_type(
        "RawLogicalDomainParserOwner",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(_annotating_hook(calls))},
    )
    schema = _schema(
        Criteria,
        scalar_models.NullableScalarSpecimen,
        transport="sync",
        fields=("label",),
        targets=(target,),
        direct=True,
    )
    payload = _post(schema, {"or": arms}, transport="sync", selection="label")
    assert calls == owner_calls, payload
    _refused(
        payload,
        "Invalid filter input",
        extensions={
            "code": "FILTER_INVALID",
            "errors": {
                "or_0__amount": [
                    {
                        "message": "Ensure this value is less than or equal to 1e+50.",
                        "code": "max_value",
                    },
                ],
            },
        },
    )


_INVALID_SIBLING_ANSWER: JSONObject = {
    "data": None,
    "errors": [
        {
            "message": "Invalid filter input",
            "locations": [{"line": 1, "column": 24}],
            "path": ["rows"],
            "extensions": {
                "code": "FILTER_INVALID",
                "errors": {
                    "or_2__amount": [
                        {
                            "message": "Ensure this value is less than or equal to 1e+50.",
                            "code": "max_value",
                        },
                    ],
                },
            },
        },
    ],
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("rebuilt", [False, True], ids=["reused", "rebuilt"])
@pytest.mark.parametrize(
    ("where", "answer"),
    [
        pytest.param(
            {"label": "of-child", "or": [{"label": "of-child"}, {"label": "other"}, _BAD]},
            _INVALID_SIBLING_ANSWER,
            id="invalid-sibling",
        ),
        pytest.param(
            {"amount": "1e51", "lag_initial": "1 00:00:00", "or": [{"label": "of-child"}]},
            {"data": {"rows": [{"label": "of-child"}]}},
            id="invalid-root",
        ),
    ],
)
def test_a_raw_arm_rebuilt_under_a_native_error_cleans_its_disabled_initial(
    *,
    rebuilt: bool,
    where: JSONObject,
    answer: JSONObject,
) -> None:
    """A raw arm a consumer ``__init__`` rebuilds cleans a disabled initial as the annotation.

    A native error, the root's or a later sibling's, suppresses new bind-only owners on every
    arm. The arm the ``.qs`` read builds again over its constrained rows, because its
    ``__init__`` replaced the queryset handed to it, still cleans the disabled initial list
    as the cached owner's duration annotation, as the reused arm does: the invalid sibling
    answers its ``FILTER_INVALID``, an invalid root applies only the leaves that cleaned, and
    the owner's hook runs once.
    """
    kept = cleaned_specimen("kept", kept=True)
    child = cleaned_specimen("child", kept=True)
    child.parent = kept
    child.occurred_at = kept.occurred_at + datetime.timedelta(days=1)
    child.save(update_fields=["parent", "occurred_at"])
    scalar_models.NullableScalarSpecimen.objects.create(label="of-child", partner=child)
    scalar_models.NullableScalarSpecimen.objects.create(label="other", partner=kept)
    calls: list[str] = []

    class InitialForm(Form):
        def __init__(
            self,
            data: dict[str, object] | QueryDict | None = None,
            *,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, prefix=prefix)
            if "label" in self.data:
                field = self.fields["lag_initial"]
                field.disabled = True
                field.initial = ["1 00:00:00"]

    class Criteria(FilterSet):
        lag_initial = ListFilter(field_name="partner__lag", lookup_expr="in")
        label = CharFilter(field_name="label")
        amount = NumberFilter(field_name="signed_big", lookup_expr="gt")

        class Meta:
            model = scalar_models.NullableScalarSpecimen
            fields = []
            form = InitialForm

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data, queryset, request=request, prefix=prefix)
            if rebuilt:
                self.queryset = self.queryset.all()

    target = make_django_type(
        "RebuiltArmDisabledInitialTarget",
        scalar_models.ScalarSpecimen,
        ("label",),
        node=False,
        namespace_extra={"get_queryset": classmethod(_annotating_hook(calls))},
    )
    schema = _schema(
        Criteria,
        scalar_models.NullableScalarSpecimen,
        transport="sync",
        fields=("label",),
        targets=(target,),
        direct=True,
    )
    payload = _post(schema, where, transport="sync", selection="label")
    assert payload == answer, payload
    assert calls == ["default"]


class _CodeOpensShelves(FilterSet):
    """A set whose ``__init__`` keeps the open shelves wherever its own input holds ``code``.

    ``letters`` reads an annotation the ``__init__`` adds wherever its own input holds it.
    """

    code = CharFilter()
    letters = NumberFilter(field_name="code_letters")

    class Meta:
        model = models.Shelf
        fields = []

    def __init__(
        self,
        data: Mapping[str, object] | None = None,
        queryset: QuerySet[Model] | None = None,
        *,
        request: HttpRequest | None = None,
        prefix: str | None = None,
    ) -> None:
        super().__init__(data, queryset, request=request, prefix=prefix)
        if "code" in self.data:
            self.queryset = self.queryset.filter(topic="open")
        if "letters" in self.data:
            self.queryset = self.queryset.annotate(code_letters=Length("code"))


def _post_shelves(where: JSONObject, transport: str) -> JSONObject:
    for number, (code, topic) in enumerate(
        [("pick", "open"), ("pick", "shut"), ("other", "shut")],
    ):
        branch = models.Branch.objects.create(name=f"branch {number}")
        models.Shelf.objects.create(branch=branch, code=code, topic=topic)
    schema = _schema(
        _CodeOpensShelves,
        models.Shelf,
        transport=transport,
        fields=("code", "topic"),
    )
    return _post(schema, where, transport=transport, selection="code topic")


def _shelves(*rows: tuple[str, str]) -> JSONObject:
    return {"data": {"rows": [{"code": code, "topic": topic} for code, topic in rows]}}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("where", "rows"),
    [
        pytest.param({"and_": [{"code": "pick"}]}, [("pick", "open")], id="and"),
        pytest.param({"or_": [{"code": "pick"}]}, [("pick", "open")], id="or"),
        pytest.param(
            {"not_": {"code": "pick"}},
            [("pick", "shut"), ("other", "shut")],
            id="not",
        ),
        pytest.param({"or_": [{"and_": [{"code": "pick"}]}]}, [("pick", "open")], id="nested"),
        pytest.param({"not_": {"not_": {"code": "pick"}}}, [("pick", "open")], id="nested-not"),
    ],
)
def test_a_logical_arm_filters_the_rows_its_constructor_kept(
    transport: str,
    where: JSONObject,
    rows: list[tuple[str, str]],
) -> None:
    payload = _post_shelves(where, transport)
    assert payload == _shelves(*rows), payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("where", "rows"),
    [
        pytest.param({"and_": [{"letters": 5}]}, [("other", "shut")], id="and"),
        pytest.param({"or_": [{"letters": 5}]}, [("other", "shut")], id="or"),
        pytest.param({"not_": {"letters": 5}}, [("pick", "open"), ("pick", "shut")], id="not"),
    ],
)
def test_a_logical_arm_reads_the_annotation_its_constructor_added(
    transport: str,
    where: JSONObject,
    rows: list[tuple[str, str]],
) -> None:
    payload = _post_shelves(where, transport)
    assert payload == _shelves(*rows), payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("where", "rows"),
    [
        pytest.param(
            {"not_": {"code": ""}},
            [("pick", "open"), ("pick", "shut"), ("other", "shut")],
            id="not",
        ),
        pytest.param({"or_": [{"code": ""}, {"letters": 5}]}, [("other", "shut")], id="or"),
    ],
)
def test_an_arm_whose_filters_skip_is_the_identity_whatever_its_constructor_kept(
    transport: str,
    where: JSONObject,
    rows: list[tuple[str, str]],
) -> None:
    payload = _post_shelves(where, transport)
    assert payload == _shelves(*rows), payload
