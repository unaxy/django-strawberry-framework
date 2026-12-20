"""Ordinary JSON arguments reach the public filter primitives directly.

These consumers call public Filter.filter directly, with no form or normalizer between
the argument and the primitive, and no generated FilterInput shaping the value, so a
container the primitive refuses reaches it as sent.
"""

from collections.abc import Callable
from typing import NamedTuple

import pytest
import strawberry
from apps.library import models
from django.db.models import Model, QuerySet
from django.http import HttpRequest
from django_filters import BaseInFilter, CharFilter
from django_filters.filters import Filter
from graphql_client import JSONObject, RecordCompiledSql, json_at, json_list
from strategy_schemas import make_django_type
from strawberry.scalars import JSON
from test_declared_key_primitives_api import _answer, _schema
from test_raw_filter_forms_api import _post

from django_strawberry_framework import DjangoSchema, finalize_django_types, strawberry_config
from django_strawberry_framework.filters import FilterSet, ListFilter
from django_strawberry_framework.filters.base import (
    GlobalIDMultipleChoiceFilter,
    IntegerInFilter,
    IntegerRangeFilter,
    RelationPkFilter,
    membership_in_filter_class,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing.relay import global_id_for
from tests._idioms import saved_pk

pytestmark = pytest.mark.usefixtures("private_registry")


class _TextInFilter(BaseInFilter, CharFilter):
    """Original upstream class composed through the public membership adapter."""


class _MembershipFamily(NamedTuple):
    """One public membership primitive, the column it filters and its scalar refusal."""

    source: type[Model]
    leaf: Filter
    field_name: str
    selection: str
    expected: list[str]
    universe: list[str]
    message: str
    code: str
    bound: bool = True
    node: bool = False


_SHELF_CODES = (["26"], ["2", "26", "6"])
_PATRON_NAMES = (["twenty-six"], ["six", "twenty-six", "two"])
_MEMBERSHIP_FAMILIES = {
    "list": _MembershipFamily(
        models.Shelf,
        ListFilter(lookup_expr="in"),
        "code",
        "code",
        *_SHELF_CODES,
        "Invalid filter value: expected a list.",
        "FILTER_INVALID",
    ),
    "membership": _MembershipFamily(
        models.Shelf,
        membership_in_filter_class(_TextInFilter)(lookup_expr="in"),
        "code",
        "code",
        *_SHELF_CODES,
        "Invalid filter value: expected a list.",
        "FILTER_INVALID",
    ),
    "integer": _MembershipFamily(
        models.Patron,
        IntegerInFilter(lookup_expr="in"),
        "lifetime_fines_cents",
        "name",
        *_PATRON_NAMES,
        "Invalid filter value: expected a list of integers.",
        "FILTER_INVALID",
    ),
    "unbound-integer": _MembershipFamily(
        models.Patron,
        IntegerInFilter(lookup_expr="in"),
        "lifetime_fines_cents",
        "name",
        *_PATRON_NAMES,
        "Invalid filter value: expected a list of integers.",
        "FILTER_INVALID",
        bound=False,
    ),
    "global-id": _MembershipFamily(
        models.Shelf,
        GlobalIDMultipleChoiceFilter(lookup_expr="in"),
        "pk",
        "code",
        *_SHELF_CODES,
        "Invalid GlobalID list: expected a list of GlobalIDs.",
        "GLOBALID_INVALID",
        node=True,
    ),
}


def _membership_schema(family: _MembershipFamily) -> DjangoSchema:
    """Seed shelves ``2``, ``6``, ``26`` and patrons fined alike; serve ``family``'s primitive."""
    branch = models.Branch.objects.create(name="Primitive shapes")
    for code in ("2", "6", "26"):
        models.Shelf.objects.create(branch=branch, code=code)
    for name, fines in (("two", 2), ("six", 6), ("twenty-six", 26)):
        models.Patron.objects.create(
            name=name,
            email=f"{name}@example.test",
            lifetime_fines_cents=fines,
        )
    return _schema(
        family.source,
        family.leaf,
        family.field_name,
        family.selection,
        bound=family.bound,
        node=family.node,
    )


def _shelf_26_global_id(schema: DjangoSchema) -> list[object]:
    output = registry.get(models.Shelf)
    assert output is not None
    return [global_id_for(output, saved_pk(models.Shelf.objects.get(code="26")), schema=schema)]


# The list each family admits: its own spelling of shelf ``26`` / the patron fined 26.
_ADMITTED: dict[str, Callable[[DjangoSchema], list[object]]] = {
    "list": lambda _served: ["26"],
    "membership": lambda _served: ["26"],
    "integer": lambda _served: [26],
    "unbound-integer": lambda _served: [26],
    "global-id": _shelf_26_global_id,
}


@pytest.mark.django_db
@pytest.mark.parametrize("family", list(_MEMBERSHIP_FAMILIES))
def test_direct_public_membership_primitives_admit_a_json_list(family: str) -> None:
    """A JSON list is one membership predicate: the primitive keeps the member it names."""
    selected = _MEMBERSHIP_FAMILIES[family]
    schema = _membership_schema(selected)
    _answer(
        schema,
        _ADMITTED[family](schema),
        selected.selection,
        selected.expected,
        selected.universe,
    )


@pytest.mark.django_db
@pytest.mark.parametrize("value", [42, "26"], ids=["number", "string"])
@pytest.mark.parametrize("family", list(_MEMBERSHIP_FAMILIES))
def test_direct_public_membership_primitives_refuse_scalar_containers(
    family: str,
    value: object,
) -> None:
    """A scalar is the primitive's coded refusal.

    A string is never char-wise membership and an integer never leaks an iteration error.
    """
    selected = _MEMBERSHIP_FAMILIES[family]
    schema = _membership_schema(selected)
    query = f"query($values: JSON) {{ matches(values: $values) {{ {selected.selection} }} }}"
    payload = _post(schema, query, {"values": value})
    expected_error: JSONObject = {
        "message": selected.message,
        "locations": [{"line": 1, "column": query.index("matches") + 1}],
        "path": ["matches"],
        "extensions": {"code": selected.code},
    }
    assert payload == {"data": None, "errors": [expected_error]}, payload


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("value", "names"),
    [
        pytest.param(None, ["A", "B", "C"], id="omitted"),
        pytest.param("", ["A", "B", "C"], id="empty-string"),
        pytest.param([1], ["A", "B", "C"], id="short-list"),
        pytest.param([1, 2, 3], ["A", "B", "C"], id="long-list"),
        pytest.param(123, ["A", "B", "C"], id="number"),
        pytest.param("invalid", ["A", "B", "C"], id="string"),
        pytest.param([2, 6], ["A", "B"], id="admitted-two-bounds"),
    ],
)
def test_a_direct_integer_range_primitive_keeps_upstreams_non_pair_skip(
    value: object,
    names: list[str],
) -> None:
    """Malformed direct inputs retain the primitive's no-bound result, while a real pair constrains."""
    for name, fines in (("A", 2), ("B", 6), ("C", 26)):
        models.Patron.objects.create(
            name=name,
            email=f"{name}@example.test",
            lifetime_fines_cents=fines,
        )
    _answer(
        _schema(
            models.Patron,
            IntegerRangeFilter(lookup_expr="range"),
            "lifetime_fines_cents",
            "name",
            bound=False,
        ),
        value,
        "name",
        names,
        ["A", "B", "C"],
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("primitive", "path"),
    [
        pytest.param(IntegerInFilter(lookup_expr="in"), "id", id="integer-membership"),
        pytest.param(RelationPkFilter(), "shelf", id="relation-key"),
    ],
)
def test_a_consumer_rebinding_a_primitive_without_a_field_path_is_refused(
    primitive: Filter,
    path: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A per-request constructor clearing the bound path gets a named configuration refusal."""
    branch = models.Branch.objects.create(name="rebound path")
    shelf = models.Shelf.objects.create(branch=branch, code="selected")
    other = models.Shelf.objects.create(branch=branch, code="other")
    selected = models.Book.objects.create(shelf=shelf, title="Selected")
    models.Book.objects.create(shelf=other, title="Other")
    primitive.field_name = path

    class ReboundBookFilter(FilterSet):
        chosen = primitive

        class Meta:
            model = models.Book
            fields = ()

        def __init__(
            self,
            data: dict[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
            clear_path: bool = False,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)
            if clear_path:
                self.filters["chosen"].field_name = None

    output = make_django_type("ReboundBookOutput", models.Book, ("title",))

    @strawberry.type
    class Query:
        def _matches(self, values: JSON, *, clear_path: bool = False) -> QuerySet[models.Book]:
            rows = models.Book.objects.order_by("title")
            selected_filter = ReboundBookFilter(queryset=rows, clear_path=clear_path)
            return selected_filter.filters["chosen"].filter(rows, values)

        matches: QuerySet[models.Book] = strawberry.field(
            resolver=_matches,
            graphql_type=list[output],
        )

    finalize_django_types()
    schema = DjangoSchema(
        query=Query,
        config=strawberry_config(),
        error_policy={"enabled": False},
    )
    query = (
        "query($values: JSON!, $clear: Boolean!) { "
        "matches(values: $values, clearPath: $clear) { title } }"
    )
    value: object = [saved_pk(selected)] if path == "id" else saved_pk(shelf)
    accepted = _post(schema, query, {"values": value, "clear": False})
    assert accepted == {"data": {"matches": [{"title": "Selected"}]}}, accepted
    statements = record_compiled_sql(models.Book._meta.db_table)

    payload = _post(schema, query, {"values": value, "clear": True})

    assert payload["data"] is None, payload
    assert len(json_list(payload, "errors")) == 1, payload
    assert json_at(payload, "errors", 0, "path") == ["matches"], payload
    assert json_at(payload, "errors", 0, "message") == (
        f"{type(primitive).__name__} has no field_name; a filter bound to a "
        "FilterSet must name the model field path it filters."
    ), payload
    assert statements == []
