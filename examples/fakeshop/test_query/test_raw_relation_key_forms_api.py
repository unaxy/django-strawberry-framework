"""Unbound raw relation forms compare target primary keys and drop uncoercible members over HTTP.

The consumer's ordinary JSON argument constructs its public FilterSet
and reads its qs property. No target DjangoType is registered, so generated
relation leaves keep their raw-key form behavior rather than Relay conversion.
"""

from functools import wraps
from typing import NamedTuple

import pytest
import strawberry
from apps.library import models
from django import forms
from django.db.models import Model, QuerySet
from django.http import HttpRequest
from django_filters import ModelChoiceFilter
from graphql_client import JSONObject, SchemaMount, graphql_payload, json_object
from strawberry import relay
from strawberry.scalars import JSON

from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.filters import FilterSet
from django_strawberry_framework.utils._narrowing import read_attr, require_instance
from tests._idioms import saved_pk

pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = SchemaMount(__name__, "graphql-raw-relation-form/")
urlpatterns = _MOUNT.urlpatterns


def _schema(filterset: type[FilterSet], model: type[Model], label: str) -> DjangoSchema:
    output = type(
        "RawRelationRoot",
        (DjangoType,),
        {"Meta": type("Meta", (), {"model": model, "fields": (label,)})},
    )

    def resolve_rows(
        root: object,
        info: strawberry.Info[object, object],
        where: JSON,
    ) -> QuerySet[Model]:
        del root
        request = require_instance(read_attr(info.context, "request"), HttpRequest)
        return filterset(
            data=json_object(where),
            queryset=model._default_manager.order_by(label),
            request=request,
        ).qs

    def resolve_all(root: object) -> QuerySet[Model]:
        del root
        return model._default_manager.order_by(label)

    @strawberry.type
    class Query:
        rows: QuerySet[Model] = strawberry.field(resolver=resolve_rows, graphql_type=list[output])
        all_rows: QuerySet[Model] = strawberry.field(
            resolver=resolve_all,
            graphql_type=list[output],
        )

    finalize_django_types()
    extension = DjangoOptimizerExtension()
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: extension],
    )


def _post(schema: DjangoSchema, where: JSONObject, label: str) -> JSONObject:
    return _MOUNT.payload(
        schema,
        f"query($where: JSON!) {{ rows(where: $where) {{ {label} }} allRows {{ {label} }} }}",
        variables={"where": where},
    )


class _WrappedInitializer(NamedTuple):
    """A shelf set over a ``wraps``-copied field initializer and the labels it was built with."""

    filters: type[FilterSet]
    selected: models.Branch
    constructions: list[str | None]


def _wrapped_initializer() -> _WrappedInitializer:
    """Shelves on ``selected`` and ``other``; a branch filter whose field supplies its rows."""
    selected = models.Branch.objects.create(name="selected")
    other = models.Branch.objects.create(name="other")
    models.Shelf.objects.create(branch=selected, code="selected")
    models.Shelf.objects.create(branch=other, code="other")
    constructions: list[str | None] = []

    class BranchChoiceField(forms.ModelChoiceField[models.Branch]):
        @wraps(forms.ModelChoiceField[models.Branch].__init__)
        def __init__(
            self,
            *,
            label: str | None,
            empty_label: str,
            required: bool,
        ) -> None:
            constructions.append(label)
            super().__init__(
                queryset=models.Branch.objects.all(),
                label=label,
                empty_label=empty_label,
                required=required,
            )

    branch_choice_filter = type(
        "BranchChoiceFilter",
        (ModelChoiceFilter,),
        {"field_class": BranchChoiceField},
    )
    assert issubclass(branch_choice_filter, ModelChoiceFilter)

    class ShelfChoices(FilterSet):
        branch = branch_choice_filter(field_name="branch")

        class Meta:
            model = models.Shelf
            fields = []

    return _WrappedInitializer(ShelfChoices, selected, constructions)


@pytest.mark.django_db
def test_a_wrapped_project_field_initializer_supplies_its_own_queryset() -> None:
    """Copied Django metadata never hides a project constructor supplying its branch rows.

    Applied raw, the field is built only when the request's value is cleaned; served on a
    connection it is
    ``test_a_wrapped_project_field_initializer_supplies_its_own_queryset_when_served``.
    """
    wrapped = _wrapped_initializer()
    schema = _schema(wrapped.filters, models.Shelf, "code")
    assert wrapped.constructions == []
    assert _post(schema, {"branch": str(saved_pk(wrapped.selected))}, "code") == {
        "data": {
            "rows": [{"code": "selected"}],
            "allRows": [{"code": "other"}, {"code": "selected"}],
        },
    }
    assert wrapped.constructions


@pytest.mark.django_db
def test_a_wrapped_project_field_initializer_supplies_its_own_queryset_when_served() -> None:
    """A typed connection serving the set builds the field only when a request filters."""
    wrapped = _wrapped_initializer()

    class ChoiceShelf(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("id", "code")
            interfaces = (relay.Node,)
            filterset_class = wrapped.filters

    @strawberry.type
    class Query:
        rows: DjangoConnection[ChoiceShelf] = DjangoConnectionField(ChoiceShelf)

    finalize_django_types()
    schema = DjangoSchema(query=Query, config=strawberry_config())
    assert wrapped.constructions == []
    with _MOUNT.serving(schema):
        payload = graphql_payload(
            f"{{ rows(filter: {{branch: {{exact: {saved_pk(wrapped.selected)}}}}}) "
            "{ edges { node { code } } } }",
            url="/graphql-raw-relation-form/",
        )
    assert payload == {"data": {"rows": {"edges": [{"node": {"code": "selected"}}]}}}
    assert wrapped.constructions


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("many", "names"),
    [(False, ["ALPHA"]), (True, ["ALPHA", "BETA"])],
    ids=["exact", "membership"],
)
def test_generated_raw_to_field_relation_form_uses_the_targets_primary_key(
    names: list[str],
    *,
    many: bool,
) -> None:
    """A stored name equal to another genre's key never aliases that genre's identity."""
    alpha = models.Genre.objects.create(name="ALPHA")
    beta = models.Genre.objects.create(name="BETA")
    gamma = models.Genre.objects.create(name="GAMMA")
    decoy = models.Genre.objects.create(name=str(saved_pk(alpha)))
    for name, genre in (
        ("ALPHA", alpha),
        ("BETA", beta),
        ("GAMMA", gamma),
        ("DECOY", decoy),
    ):
        patron = models.Patron.objects.create(name=name, email=f"{name}@example.test")
        models.PatronProfile.objects.create(patron=patron, postal_code=name, favorite_genre=genre)

    class ProfileFilter(FilterSet):
        class Meta:
            model = models.PatronProfile
            fields = {"favorite_genre": ["exact", "in"]}

    where: JSONObject = (
        {"favorite_genre__in": [saved_pk(alpha), saved_pk(beta)]}
        if many
        else {"favorite_genre": saved_pk(alpha)}
    )
    payload = _post(
        _schema(ProfileFilter, models.PatronProfile, "postal_code"),
        where,
        "postalCode",
    )
    assert payload == {
        "data": {
            "rows": [{"postalCode": name} for name in names],
            "allRows": [
                {"postalCode": name}
                for name in (
                    "ALPHA",
                    "BETA",
                    "DECOY",
                    "GAMMA",
                )
            ],
        },
    }, payload


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("kind", "rows"),
    [("exact", []), ("bad-membership", []), ("mixed-membership", [{"title": "Kept"}])],
    ids=["exact", "bad-membership", "mixed-membership"],
)
def test_generated_raw_relation_form_drops_only_members_the_target_column_cannot_hold(
    kind: str,
    rows: list[JSONObject],
) -> None:
    """Bad keys identify no target while a valid member beside one still selects its own root."""
    branch = models.Branch.objects.create(name="raw form")
    shelf = models.Shelf.objects.create(branch=branch, code="selected")
    other = models.Shelf.objects.create(branch=branch, code="other")
    models.Book.objects.create(shelf=shelf, title="Kept")
    models.Book.objects.create(shelf=other, title="Other")

    class BookShelfFilter(FilterSet):
        class Meta:
            model = models.Book
            fields = {"shelf": ["exact", "in"]}

    where: JSONObject = {"shelf": "not-a-pk"}
    if kind != "exact":
        where = {
            "shelf__in": ["not-a-pk", saved_pk(shelf)]
            if kind == "mixed-membership"
            else ["not-a-pk"],
        }
    payload = _post(_schema(BookShelfFilter, models.Book, "title"), where, "title")
    assert payload == {
        "data": {"rows": rows, "allRows": [{"title": "Kept"}, {"title": "Other"}]},
    }, payload
