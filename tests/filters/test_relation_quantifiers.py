"""The inputs a ``RelatedFilter`` generates by relation: names, kinds and the build refusal.

``test_relation_quantifiers_api.py`` and ``test_relation_quantifier_sets_api.py`` own what each
operator and flag answers over HTTP, and the shapes the shipped schema refuses. This file keeps
what no request can name: a build that is refused, and the names of input types whose sets the
shipped schema does not declare.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
import strawberry
from apps.library import models
from django.db import models as django_models
from django.test import override_settings
from django.test.utils import isolate_apps
from django_filters import BooleanFilter, CharFilter, Filter
from graphql import InputObjectTypeDefinitionNode, parse, print_ast
from strawberry.schema.config import StrawberryConfig
from strawberry.schema.name_converter import HasGraphQLName, NameConverter
from strawberry.types.base import StrawberryObjectDefinition
from typing_extensions import override

from django_strawberry_framework import DjangoSchema, finalize_django_types
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.filters import FilterSet, RelatedFilter, filter_input_type
from tests._idioms import declare_django_type

pytestmark = pytest.mark.usefixtures("isolate_global_registry")

_Inputs = dict[str, dict[str, str]]


def _set(
    name: str,
    model: type[django_models.Model],
    fields: object,
    **body: object,
) -> type[FilterSet]:
    """Declare one filter set over ``model``."""
    meta = type("Meta", (), {"model": model, "fields": fields})
    return type(name, (FilterSet,), {**body, "Meta": meta})


def _type(
    name: str,
    model: type[django_models.Model],
    filterset: type[FilterSet] | None = None,
    **meta: object,
) -> None:
    """Register a type over ``model`` carrying ``filterset``."""
    body = {
        "model": model,
        "fields": ("id",),
        "filterset_class": filterset,
        **meta,
    }
    _ = declare_django_type(name, {"Meta": type("Meta", (), body)})


def _inputs(*roots: type[FilterSet], converter: NameConverter | None = None) -> _Inputs:
    """Finalize, publish each root's input as an argument, and return every input's field types."""
    finalize_django_types()

    def asking(root: type[FilterSet]) -> object:
        """A field taking ``root``'s input."""

        def row(where: object) -> int:
            del where
            return 0

        row.__annotations__ = {"where": filter_input_type(root), "return": int}
        return strawberry.field(row)

    fields = {f"rows{index}": asking(root) for index, root in enumerate(roots)}
    query = strawberry.type(type("Query", (), fields))
    config = (
        StrawberryConfig() if converter is None else StrawberryConfig(name_converter=converter)
    )
    published = parse(DjangoSchema(query=query, config=config).as_str())
    return {
        declared.name.value: {
            field.name.value: print_ast(field.type) for field in declared.fields or ()
        }
        for declared in published.definitions
        if isinstance(declared, InputObjectTypeDefinitionNode)
    }


def _shelf_and_branch(**shelf_body: object) -> tuple[type[FilterSet], type[FilterSet]]:
    """A shelf set and a branch set that declare each other, both types registered."""
    shelf_body.setdefault("home", RelatedFilter(lambda: branch, field_name="branch"))
    shelf = _set("QShelfFilter", models.Shelf, {"code": ["exact"]}, **shelf_body)
    branch = _set(
        "QBranchFilter",
        models.Branch,
        {"name": ["exact"]},
        shelves=RelatedFilter(shelf, field_name="shelves"),
    )
    _type("QShelfType", models.Shelf, shelf)
    _type("QBranchType", models.Branch, branch)
    return shelf, branch


def test_a_to_many_branch_publishes_its_operators_and_a_to_one_branch_a_flag() -> None:
    """The wrapper is named for the target set; the to-one branch keeps the set's own input."""
    _shelf, branch = _shelf_and_branch()
    published = _inputs(branch)
    assert published["QShelfFilterListRelationInputType"] == {
        "some": "QShelfFilterInputType",
        "none": "QShelfFilterInputType",
        "every": "QShelfFilterInputType",
    }
    assert published["QBranchFilterInputType"]["shelves"] == "QShelfFilterListRelationInputType"
    assert "shelvesIsNull" not in published["QBranchFilterInputType"]
    assert published["QShelfFilterInputType"]["home"] == "QBranchFilterInputType"
    assert published["QShelfFilterInputType"]["homeIsNull"] == "Boolean"


def _city_branch() -> RelatedFilter:
    return RelatedFilter(
        _set("CityFilter", models.Branch, {"city": ["exact"]}),
        field_name="alt_branches",
    )


@pytest.mark.parametrize(
    "claimant",
    [
        pytest.param(
            lambda: BooleanFilter(field_name="branch", lookup_expr="isnull"),
            id="own-filter",
        ),
        pytest.param(_city_branch, id="another-branch"),
    ],
)
def test_a_filter_published_under_the_flag_name_of_a_branch_is_refused(
    claimant: Callable[[], Filter],
) -> None:
    """The set names both claimants instead of publishing one field with two meanings."""
    _ = _shelf_and_branch(home_is_null=claimant())
    with pytest.raises(ConfigurationError) as refused:
        finalize_django_types()
    assert (
        "QShelfFilter: RelatedFilter 'home' publishes the null test 'home_is_null', and so "
        "does the filter 'home_is_null'. Rename or drop that filter: the relation's own null "
        "test answers it."
    ) in str(refused.value)


@pytest.mark.parametrize(
    ("beside", "child"),
    [
        pytest.param("beside", "is_null", id="its-own-copy"),
        pytest.param("home_is", "null", id="another-branches-copy"),
    ],
)
def test_a_hidden_flat_copy_named_like_a_flag_is_no_claimant(beside: str, child: str) -> None:
    """A copy ``HIDE_FLAT_FILTERS`` leaves unpublished holds no name the flag could take."""
    branch = _set(
        "HBranchFilter",
        models.Branch,
        {"name": ["exact"]},
        **{child: CharFilter(field_name="name")},
    )
    shelf = _set(
        "HShelfFilter",
        models.Shelf,
        {"code": ["exact"]},
        home=RelatedFilter(branch, field_name="branch"),
        **{beside: RelatedFilter(branch, field_name="alt_branches")},
    )
    _type("HBranchType", models.Branch)
    _type("HShelfType", models.Shelf, shelf)
    with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"HIDE_FLAT_FILTERS": True}):
        published = _inputs(shelf)
    assert published["HShelfFilterInputType"]["homeIsNull"] == "Boolean"


def test_two_sets_on_one_model_publish_a_wrapper_each() -> None:
    """The wrapper follows the target set, so two branches onto one set share one wrapper."""
    by_code = _set("CodeFilter", models.Shelf, {"code": ["exact"]})
    by_topic = _set("TopicFilter", models.Shelf, {"topic": ["exact"]})
    branch = _set(
        "TwoSetsFilter",
        models.Branch,
        {"name": ["exact"]},
        coded=RelatedFilter(by_code, field_name="shelves"),
        alternates=RelatedFilter(by_code, field_name="alt_shelves"),
        topical=RelatedFilter(by_topic, field_name="circulation_desks__shelf"),
    )
    _type("TwoSetsShelfType", models.Shelf)
    _type("TwoSetsBranchType", models.Branch, branch)
    published = _inputs(branch)
    fields = published["TwoSetsFilterInputType"]
    assert [fields[name] for name in ("coded", "alternates", "topical")] == [
        "CodeFilterListRelationInputType",
        "CodeFilterListRelationInputType",
        "TopicFilterListRelationInputType",
    ]
    assert published["CodeFilterListRelationInputType"]["some"] == "CodeFilterInputType"
    assert published["TopicFilterListRelationInputType"]["some"] == "TopicFilterInputType"


def test_a_filter_named_list_relation_keeps_its_own_bag_beside_the_wrapper() -> None:
    """The bag a field stem names and the wrapper a set's name makes are two types."""
    _shelf, branch = _shelf_and_branch(list_relation=CharFilter(field_name="code"))
    published = _inputs(branch)
    bag = published["QShelfFilterInputType"]["listRelation"]
    assert bag != "QShelfFilterListRelationInputType"
    assert published[bag] == {"exact": "String"}
    assert list(published["QShelfFilterListRelationInputType"]) == ["some", "none", "every"]


class _Shouting(NameConverter):
    """A project's converter renaming every input type and every field."""

    @override
    def from_input_object(self, input_type: StrawberryObjectDefinition) -> str:
        return "Api" + super().from_input_object(input_type)

    @override
    def get_graphql_name(self, obj: HasGraphQLName) -> str:
        return "x_" + super().get_graphql_name(obj)


def test_a_projects_name_converter_names_the_wrapper_its_operators_and_the_flag() -> None:
    """The generated fields carry Python names only, so the converter spells the wire ones."""
    _shelf, branch = _shelf_and_branch()
    published = _inputs(branch, converter=_Shouting())
    assert list(published["ApiQShelfFilterListRelationInputType"]) == [
        "x_some",
        "x_none",
        "x_every",
    ]
    assert published["ApiQShelfFilterInputType"]["x_homeIsNull"] == "Boolean"


@isolate_apps("apps.scalars")
def test_a_reverse_key_declared_unique_takes_the_operators() -> None:
    """The output field over it is a list, so its filter counts rows as any list's does."""

    class Owner(django_models.Model):
        class Meta:
            app_label = "scalars"

    class Badge(django_models.Model):
        owner = django_models.ForeignKey(
            Owner,
            on_delete=django_models.CASCADE,
            unique=True,
            related_name="badges",
        )

        class Meta:
            app_label = "scalars"

    badge = _set("BadgeFilter", Badge, {"id": ["exact"]})
    owner = _set(
        "OwnerFilter",
        Owner,
        {"id": ["exact"]},
        badges=RelatedFilter(badge, field_name="badges"),
    )
    _type("BadgeType", Badge)
    _type("OwnerType", Owner, owner)
    published = _inputs(owner)
    assert published["OwnerFilterInputType"]["badges"] == "BadgeFilterListRelationInputType"
    assert "badgesIsNull" not in published["OwnerFilterInputType"]
