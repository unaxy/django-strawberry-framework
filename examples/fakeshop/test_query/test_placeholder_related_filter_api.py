"""A bare ``RelatedFilter(None)`` placeholder on an unserved set refuses its queries by name.

A set a type serves refuses one when types are finalized; a set only a resolver applies
is first read by the request. The placeholder's head is an own filter whose form field every
filtered request builds. With no target and no ``queryset=`` the head derives no rows: the
refusal is the package's named ``ConfigurationError`` (exposed here under a pass-through
error policy), never upstream's raw missing-``queryset`` ``TypeError``. The same placeholder
carrying ``queryset=`` answers the query.
"""

from __future__ import annotations

import pytest
import strawberry
from apps.library import models
from django.db.models import QuerySet
from graphql_client import (
    JSONObject,
    SchemaMount,
    graphql_payload,
    json_at,
    json_list,
)
from strawberry.scalars import JSON

from django_strawberry_framework import (
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.filters import FilterSet, RelatedFilter

pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = SchemaMount(__name__, "graphql-placeholder-related/")
urlpatterns = _MOUNT.urlpatterns

_REFUSAL = (
    "_filterset.<locals>.ShelfPlaceholder: "
    "RelatedFilter 'branch' has no target FilterSet and no queryset=, so its "
    "form field has no rows to look a value up in and every form build would fail. "
    "Bind a target FilterSet (RelatedFilter(SomeFilterSet)), pass queryset=, or "
    "redeclare the placeholder in the subclass that binds it."
)


def _filterset(*, with_queryset: bool) -> type[FilterSet]:
    class ShelfPlaceholder(FilterSet):
        branch = RelatedFilter(
            None,
            field_name="branch",
            queryset=models.Branch.objects.all() if with_queryset else None,
        )

        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"]}

    return ShelfPlaceholder


def _schema(filterset: type[FilterSet]) -> DjangoSchema:
    filterset.get_filters()
    output = type(
        "ConsumerRoot",
        (DjangoType,),
        {"Meta": type("Meta", (), {"model": models.Shelf, "fields": ("code",)})},
    )

    def resolve_rows(
        root: object,
        info: strawberry.Info[object, object],
        where: JSON,
    ) -> QuerySet[models.Shelf]:
        del root
        return filterset.apply_sync(where, models.Shelf._default_manager.order_by("code"), info)

    @strawberry.type
    class Query:
        rows: QuerySet[models.Shelf] = strawberry.field(
            resolver=resolve_rows,
            graphql_type=list[output],
        )

    finalize_django_types()
    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
        error_policy={"enabled": False},
    )


def _post(schema: DjangoSchema, where: JSONObject) -> JSONObject:
    document = "query($where: JSON!) { rows(where: $where) { code } }"
    with _MOUNT.serving(schema):
        return graphql_payload(
            document,
            variables={"where": where},
            url="/graphql-placeholder-related/",
        )


def _world() -> None:
    branch = models.Branch.objects.create(name="alpha")
    models.Shelf.objects.create(branch=branch, code="match", topic="open")


@pytest.mark.django_db
def test_a_bare_placeholder_refuses_a_filtered_query_over_http() -> None:
    """A filtered query on a bare-placeholder set refuses by name, branch skipped in schema."""
    _world()
    payload = _post(_schema(_filterset(with_queryset=False)), {"code": "match"})
    assert json_at(payload, "data") is None, payload
    errors = json_list(payload, "errors")
    assert len(errors) == 1, payload
    assert json_at(errors[0], "message") == _REFUSAL, payload
    assert json_at(errors[0], "path") == ["rows"], payload


@pytest.mark.django_db
def test_a_queryset_placeholder_answers_a_filtered_query_over_http() -> None:
    """The same placeholder carrying ``queryset=`` builds its head field and answers."""
    _world()
    payload = _post(_schema(_filterset(with_queryset=True)), {"code": "match"})
    assert json_at(payload, "data") == {"rows": [{"code": "match"}]}, payload
