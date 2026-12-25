"""Live filtering contracts for optional child leaves whose absence would constrain their own form.

Rung 3: these consumer declarations give the same Issue leaf seven different absent-value
behaviors and let a parent override its form builder. A single shipped IssueFilter cannot
simultaneously carry those declarations. Each holder uses real library rows and the native
connection pipeline; its Issue type deliberately exposes both embargoed and open issues.
"""

from collections.abc import Mapping
from typing import TypeVar

import pytest
import strawberry
from apps.library import models as library_models
from django import forms
from django.db import connection
from django.db.models import Model, QuerySet
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django_filters import BooleanFilter, CharFilter, ChoiceFilter, Filter, ModelChoiceFilter
from django_filters.filterset import BaseFilterSet
from graphql_client import (
    JSONObject,
    SchemaMount,
    captured_sql,
    json_list,
    json_object,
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
from django_strawberry_framework.filters import FilterSet, RelatedFilter

pytestmark = pytest.mark.usefixtures("private_registry")
_ModelT = TypeVar("_ModelT", bound=Model)


_MOUNT = SchemaMount(__name__, "graphql-filter-absence/")
urlpatterns = _MOUNT.urlpatterns


_post = _MOUNT.payload


class _OpenIssuesCharFilter(CharFilter):
    """Consumer code which applies its own predicate even when a text value is absent."""

    @override
    def filter(self, qs: QuerySet[_ModelT], value: object) -> QuerySet[_ModelT]:
        return qs.filter(embargoed=False)


class _OpenIssuesBooleanFilter(BooleanFilter):
    """The Boolean declaration has a different cleaned empty value, and the same own predicate."""

    @override
    def filter(self, qs: QuerySet[_ModelT], value: object) -> QuerySet[_ModelT]:
        return qs.filter(embargoed=False)


class _AlwaysOpenWidget(forms.NullBooleanSelect):
    """A consumer single-key widget which reads an absent field as False."""

    @override
    def value_from_datadict(
        self,
        data: Mapping[str, object],
        files: object,
        name: str,
    ) -> bool | None:
        return False


_BEHAVIORS = (
    "checkbox",
    "disabled",
    "disabled-text",
    "consumer-filter",
    "consumer-boolean-filter",
    "null-model-choice",
    "consumer-widget",
)


def _absence_declaration(behavior: str) -> Filter:
    """Keep each consumer filter declaration identical at the native and raw argument surfaces."""
    declarations: dict[str, Filter] = {
        "checkbox": BooleanFilter(field_name="embargoed", widget=forms.CheckboxInput),
        "disabled": BooleanFilter(field_name="embargoed", disabled=True, initial=False),
        "disabled-text": CharFilter(field_name="title", disabled=True, initial="B"),
        "consumer-filter": _OpenIssuesCharFilter(field_name="title"),
        "consumer-boolean-filter": _OpenIssuesBooleanFilter(field_name="embargoed"),
        "null-choice": ChoiceFilter(field_name="title", choices=[("B", "B")], null_value=""),
        "null-model-choice": ModelChoiceFilter(
            field_name="periodical",
            queryset=library_models.Periodical.objects.all(),
            null_value=None,
        ),
        "consumer-widget": BooleanFilter(field_name="embargoed", widget=_AlwaysOpenWidget),
    }
    return declarations[behavior]


def _absence_schema(
    behavior: str,
    form_builder: str,
    *,
    flat: bool = True,
    own: Mapping[str, object] | None = None,
) -> DjangoSchema:
    """Publish one consumer declaration and choose the parent's real form-building seam.

    ``flat`` is the parent's ``issues`` declaration's; ``own`` adds the parent's own
    filters (and methods), a key an enabled copy would replace included.
    """

    class AbsenceIssueFilter(FilterSet):
        open_only = _absence_declaration(behavior)

        class Meta:
            model = library_models.Issue
            fields = {"title": ["exact"]}

    def get_form_class(self: FilterSet) -> type[forms.Form]:
        return BaseFilterSet.get_form_class(self)

    namespace: dict[str, object] = {
        "issues": RelatedFilter(AbsenceIssueFilter, field_name="issues", flat=flat),
        "Meta": type(
            "Meta",
            (),
            {"model": library_models.Periodical, "fields": {"name": ["exact"]}},
        ),
        **(own or {}),
    }
    if form_builder == "django-filter":
        namespace["get_form_class"] = get_form_class
    AbsencePeriodicalFilter = type("AbsencePeriodicalFilter", (FilterSet,), namespace)  # noqa: N806 - a class built with type()

    class AbsenceIssueType(DjangoType):
        class Meta:
            model = library_models.Issue
            fields = ("title", "embargoed")

    class AbsencePeriodicalType(DjangoType):
        class Meta:
            model = library_models.Periodical
            fields = ("name",)
            filterset_class = AbsencePeriodicalFilter
            interfaces = (relay.Node,)

    finalize_django_types()

    @strawberry.type
    class Query:
        def _periodicals(self, _info: Info) -> QuerySet[library_models.Periodical]:
            return library_models.Periodical.objects.order_by("pk")

        periodicals: DjangoConnection[AbsencePeriodicalType] = DjangoConnectionField(
            AbsencePeriodicalType,
            resolver=_periodicals,
        )

    return DjangoSchema(
        query=Query,
        types=[AbsenceIssueType],
        config=strawberry_config(),
    )


def _seed_periodicals() -> None:
    """The closed issue A and open issue B are both visible to every holder request."""
    closed = library_models.Periodical.objects.create(name="Closed Review")
    library_models.Issue.objects.create(periodical=closed, number=1, title="A", embargoed=True)
    open_ = library_models.Periodical.objects.create(name="Open Review")
    library_models.Issue.objects.create(periodical=open_, number=1, title="B", embargoed=False)


def _seed_three_parents(*, two_matching: bool = False) -> None:
    """``_seed_periodicals`` plus a childless parent; ``two_matching`` adds two issues titled C."""
    _seed_periodicals()
    library_models.Periodical.objects.create(name="Empty Review")
    if two_matching:
        double = library_models.Periodical.objects.create(name="Double Review")
        for number in (1, 2):
            library_models.Issue.objects.create(
                periodical=double,
                number=number,
                title="C",
                embargoed=True,
            )


_PERIODICALS = """
query($filter: AbsencePeriodicalFilterInputType) {
  periodicals(filter: $filter) {
    edges {
      node {
        name
      }
    }
  }
}
"""


def _connection(names: list[str]) -> JSONObject:
    return {"edges": [{"node": {"name": name}} for name in names]}


@pytest.mark.django_db
@pytest.mark.parametrize("behavior", _BEHAVIORS)
def test_a_consumer_form_cannot_apply_an_unnamed_child_default_to_the_parent_over_http(
    behavior: str,
) -> None:
    """Every supported absent-value behavior stays inert on the parent's full consumer form.

    The upstream form builder includes all flat copies, so the applicator's independent
    unnamed-copy skip must protect Closed Review from a child default which would remove it.
    """
    _seed_periodicals()
    schema = _absence_schema(behavior, "django-filter")
    result = _post(schema, _PERIODICALS, {"filter": {"name": {"exact": "Closed Review"}}})
    assert result == {"data": {"periodicals": _connection(["Closed Review"])}}, result


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("form_builder", "filter_input", "names"),
    [
        pytest.param(
            "package",
            {},
            ["Closed Review", "Open Review"],
            id="package-empty-filter",
        ),
        pytest.param(
            "django-filter",
            {},
            ["Closed Review", "Open Review"],
            id="consumer-empty-filter",
        ),
        pytest.param(
            "package",
            {"name": {"exact": "Closed Review"}},
            ["Closed Review"],
            id="package-own-leaf",
        ),
        pytest.param(
            "django-filter",
            {"issuesTitle": {"exact": "A"}},
            ["Closed Review"],
            id="consumer-flat-sibling",
        ),
        pytest.param(
            "package",
            {"or": [{"issuesTitle": {"exact": "A"}}]},
            ["Closed Review"],
            id="package-or-arm",
        ),
        pytest.param(
            "django-filter",
            {"or": [{"issuesTitle": {"exact": "A"}}]},
            ["Closed Review"],
            id="consumer-or-arm",
        ),
        pytest.param(
            "package",
            {"not": {"issuesTitle": {"exact": "B"}}},
            ["Closed Review"],
            id="package-not-arm",
        ),
        pytest.param(
            "django-filter",
            {"not": {"issuesTitle": {"exact": "B"}}},
            ["Closed Review"],
            id="consumer-not-arm",
        ),
    ],
)
def test_an_unnamed_child_copy_stays_inert_in_each_parent_input_context_over_http(
    form_builder: str,
    filter_input: JSONObject,
    names: list[str],
) -> None:
    """Empty, own, sibling and logical input construct the right unnamed-copy scope.

    Every empty case explicitly sends filter:{}, which the native sidecar applies; omitting
    the argument would bypass filtering and could not prove the form-building contract.
    """
    _seed_periodicals()
    schema = _absence_schema("checkbox", form_builder)
    result = _post(schema, _PERIODICALS, {"filter": filter_input})
    assert result == {"data": {"periodicals": _connection(names)}}, result


@pytest.mark.django_db
@pytest.mark.parametrize("behavior", _BEHAVIORS)
def test_an_unnamed_parent_copy_does_not_disable_the_children_own_form_default_over_http(
    behavior: str,
) -> None:
    """The flat parent copy stays inert while the same leaf still acts on its own nested form.

    The paired flat request proves A exists and is visible. The nested child's own form
    applies its absent-value behavior, which conflicts with A, so the nested branch matches
    nothing. The contrast cannot pass merely because the Issue type hides embargoed rows.
    """
    _seed_periodicals()
    schema = _absence_schema(behavior, "package")
    result = _post(
        schema,
        """
        query($flat: AbsencePeriodicalFilterInputType, $nested: AbsencePeriodicalFilterInputType) {
          flat: periodicals(filter: $flat) {
            edges {
              node {
                name
              }
            }
          }
          nested: periodicals(filter: $nested) {
            edges {
              node {
                name
              }
            }
          }
        }
        """,
        {
            "flat": {"issuesTitle": {"exact": "A"}},
            "nested": {"issues": {"some": {"title": {"exact": "A"}}}},
        },
    )
    assert result == {
        "data": {"flat": _connection(["Closed Review"]), "nested": _connection([])},
    }, result


def _raw_absence_schema(form_builder: str, behavior: str = "null-choice") -> DjangoSchema:
    """Keep the consumer's unbound set and ChoiceFilter form through an ordinary JSON argument.

    The title column has no model choices, so publishing FilterInput for this declaration is
    refused. The consumer resolver still legitimately accepts a JSON search object and calls
    the public FilterSet entry point, without inventing a choice enum or binding an owner.
    """

    class NullIssueFilter(FilterSet):
        open_only = _absence_declaration(behavior)

        class Meta:
            model = library_models.Issue
            fields = {"title": ["exact"]}

    class NullPeriodicalFilter(FilterSet):
        issues = RelatedFilter(NullIssueFilter, field_name="issues")

        class Meta:
            model = library_models.Periodical
            fields = {"name": ["exact"]}

        if form_builder == "django-filter":

            @override
            def get_form_class(self) -> type[forms.Form]:
                return BaseFilterSet.get_form_class(self)

    class NullIssueOutput(DjangoType):
        class Meta:
            model = library_models.Issue
            fields = ("title",)

    class NullPeriodicalOutput(DjangoType):
        class Meta:
            model = library_models.Periodical
            fields = ("name",)

    @strawberry.type
    class Query:
        def _periodicals(self, info: Info, where: JSON) -> QuerySet[library_models.Periodical]:
            return NullPeriodicalFilter.apply_sync(
                where,
                library_models.Periodical.objects.order_by("name"),
                info,
            )

        def _all_periodicals(self) -> QuerySet[library_models.Periodical]:
            return library_models.Periodical.objects.order_by("name")

        def _raw_issues(self, where: JSON) -> QuerySet[library_models.Issue]:
            return NullIssueFilter(
                data=json_object(where),
                queryset=library_models.Issue.objects.all(),
            ).qs

        periodicals: QuerySet[library_models.Periodical] = strawberry.field(
            resolver=_periodicals,
            graphql_type=list[NullPeriodicalOutput],
        )
        all_periodicals: QuerySet[library_models.Periodical] = strawberry.field(
            resolver=_all_periodicals,
            graphql_type=list[NullPeriodicalOutput],
        )
        raw_issues: QuerySet[library_models.Issue] = strawberry.field(
            resolver=_raw_issues,
            graphql_type=list[NullIssueOutput],
        )

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


_NULL_CHOICE_PERIODICALS = """
query($where: JSON!) {
  periodicals(where: $where) {
    name
  }
  allPeriodicals {
    name
  }
}
"""


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("form_builder", "where", "names"),
    [
        pytest.param("package", {}, ["Closed Review", "Open Review"], id="package-empty"),
        pytest.param("django-filter", {}, ["Closed Review", "Open Review"], id="consumer-empty"),
        pytest.param(
            "django-filter",
            {"name": {"exact": "Closed Review"}},
            ["Closed Review"],
            id="consumer-own-leaf",
        ),
        pytest.param(
            "django-filter",
            {"issues__title": {"exact": "B"}},
            ["Open Review"],
            id="consumer-flat-sibling",
        ),
        pytest.param(
            "django-filter",
            {"or_": [{"issues__title": {"exact": "A"}}]},
            ["Closed Review"],
            id="consumer-or-arm",
        ),
        pytest.param(
            "django-filter",
            {"not_": {"issues__title": {"exact": "B"}}},
            ["Closed Review"],
            id="consumer-not-arm",
        ),
    ],
)
def test_an_unnamed_null_choice_copy_is_inert_in_each_parent_context_over_http(
    form_builder: str,
    where: JSONObject,
    names: list[str],
) -> None:
    """An absent title choice would constrain its own form to NULL, but no unnamed parent copy."""
    _seed_periodicals()
    schema = _raw_absence_schema(form_builder)
    result = _post(schema, _NULL_CHOICE_PERIODICALS, {"where": where})
    assert result == {
        "data": {
            "periodicals": [{"name": name} for name in names],
            "allPeriodicals": [{"name": name} for name in ("Closed Review", "Open Review")],
        },
    }, result


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("where", "names"),
    [
        pytest.param(
            {"issues__open_only": {"exact": "B"}},
            ["Open Review"],
            id="named-flat",
        ),
        pytest.param(
            {"issues": {"some": {"open_only": {"exact": "B"}}}},
            ["Open Review"],
            id="named-nested",
        ),
        pytest.param(
            {
                "issues__open_only": {"exact": "B"},
                "issues": {"some": {"open_only": {"exact": "B"}}},
            },
            ["Open Review"],
            id="named-both",
        ),
        pytest.param(
            {"issues": {"some": {"title": {"exact": "B"}}}},
            [],
            id="nested-sibling-keeps-child-default",
        ),
        pytest.param(
            {"issues__title": {"exact": "B"}},
            ["Open Review"],
            id="flat-sibling-skips-child-default",
        ),
    ],
)
def test_a_named_null_choice_copy_keeps_the_child_form_semantics_over_http(
    where: JSONObject,
    names: list[str],
) -> None:
    """A supplied choice matches B; an omitted choice acts only on the nested child's own form."""
    _seed_periodicals()
    schema = _raw_absence_schema("package")
    result = _post(schema, _NULL_CHOICE_PERIODICALS, {"where": where})
    assert result == {
        "data": {
            "periodicals": [{"name": name} for name in names],
            "allPeriodicals": [{"name": name} for name in ("Closed Review", "Open Review")],
        },
    }, result


@pytest.mark.django_db
def test_a_null_choice_default_still_constrains_the_children_own_form_over_http() -> None:
    """A direct child form keeps the ChoiceFilter NULL default while its title sibling is supplied."""
    _seed_periodicals()
    schema = _raw_absence_schema("package")
    result = _post(
        schema,
        """
        query($where: JSON!) {
          rawIssues(where: $where) {
            title
          }
          allPeriodicals {
            name
          }
        }
        """,
        {"where": {"title": "B"}},
    )
    assert result == {
        "data": {
            "rawIssues": [],
            "allPeriodicals": [{"name": name} for name in ("Closed Review", "Open Review")],
        },
    }, result


# The parents a supplied child leaf selects: the checkbox's ``True`` and the null model
# choice's ``Closed Review`` pk match the closed periodical; every other value the open one.
_NAMED_LEAF_MATCHES = [
    pytest.param("checkbox", ["Closed Review"], id="checkbox"),
    pytest.param("disabled", ["Open Review"], id="disabled"),
    pytest.param("disabled-text", ["Open Review"], id="disabled-text"),
    pytest.param("consumer-filter", ["Open Review"], id="consumer-filter"),
    pytest.param("consumer-boolean-filter", ["Open Review"], id="consumer-boolean-filter"),
    pytest.param("null-model-choice", ["Closed Review"], id="null-model-choice"),
    pytest.param("consumer-widget", ["Open Review"], id="consumer-widget"),
]


@pytest.mark.django_db
@pytest.mark.parametrize(("behavior", "names"), _NAMED_LEAF_MATCHES)
@pytest.mark.parametrize("spelling", ["flat", "nested", "both"])
def test_a_named_child_default_leaf_matches_the_same_rows_in_each_spelling_over_http(
    behavior: str,
    names: list[str],
    spelling: str,
) -> None:
    """The original unbound declaration acts once supplied flat, nested, or in both positions."""
    _seed_periodicals()
    schema = _raw_absence_schema("package", behavior)
    values: dict[str, object] = {
        "checkbox": True,
        "disabled": True,
        "disabled-text": "A",
        "consumer-filter": "A",
        "consumer-boolean-filter": True,
        "null-model-choice": library_models.Periodical.objects.get(name="Closed Review").pk,
        "consumer-widget": True,
    }
    where: JSONObject = {}
    bag = {"exact": values[behavior]}
    if spelling in ("flat", "both"):
        where["issues__open_only"] = bag
    if spelling in ("nested", "both"):
        where["issues"] = {"some": {"open_only": bag}}
    result = _post(schema, _NULL_CHOICE_PERIODICALS, {"where": where})
    assert result == {
        "data": {
            "periodicals": [{"name": name} for name in names],
            "allPeriodicals": [{"name": name} for name in ("Closed Review", "Open Review")],
        },
    }, result


# The flat and nested sibling spellings of ``issues.title == "B"``.
_SIBLING_WHERE: dict[str, JSONObject] = {
    "flat": {"issues__title": {"exact": "B"}},
    "nested": {"issues": {"some": {"title": {"exact": "B"}}}},
}

# The null model choice's ``Closed Review`` default narrows a nested sibling, read on the
# children's own form, to no parent; a flat sibling skips that copy, and every other
# behavior's default leaves issue ``B`` matching in both spellings.
_SIBLING_FORM_MATCHES = [
    pytest.param(spelling, behavior, names, id=f"{spelling}-{behavior}")
    for spelling, null_choice_names in (("flat", ["Open Review"]), ("nested", []))
    for behavior, names in (
        ("checkbox", ["Open Review"]),
        ("disabled", ["Open Review"]),
        ("disabled-text", ["Open Review"]),
        ("consumer-filter", ["Open Review"]),
        ("consumer-boolean-filter", ["Open Review"]),
        ("null-model-choice", null_choice_names),
        ("consumer-widget", ["Open Review"]),
    )
]


@pytest.mark.django_db
@pytest.mark.parametrize(("spelling", "behavior", "names"), _SIBLING_FORM_MATCHES)
def test_a_child_default_belongs_to_the_form_on_which_the_sibling_is_read_over_http(
    spelling: str,
    behavior: str,
    names: list[str],
) -> None:
    """A nested sibling retains the children's own default; a flat sibling skips that copy.

    The child-root twin is
    ``test_a_child_root_sibling_keeps_the_children_own_default_over_http``.
    """
    _seed_periodicals()
    schema = _raw_absence_schema("package", behavior)
    result = _post(schema, _NULL_CHOICE_PERIODICALS, {"where": _SIBLING_WHERE[spelling]})
    assert result == {
        "data": {
            "periodicals": [{"name": name} for name in names],
            "allPeriodicals": [{"name": name} for name in ("Closed Review", "Open Review")],
        },
    }, result


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("behavior", "titles"),
    [
        pytest.param("checkbox", [{"title": "B"}], id="checkbox"),
        pytest.param("disabled", [{"title": "B"}], id="disabled"),
        pytest.param("disabled-text", [{"title": "B"}], id="disabled-text"),
        pytest.param("consumer-filter", [{"title": "B"}], id="consumer-filter"),
        pytest.param("consumer-boolean-filter", [{"title": "B"}], id="consumer-boolean-filter"),
        pytest.param("null-model-choice", [], id="null-model-choice"),
        pytest.param("consumer-widget", [{"title": "B"}], id="consumer-widget"),
    ],
)
def test_a_child_root_sibling_keeps_the_children_own_default_over_http(
    behavior: str,
    titles: list[JSONObject],
) -> None:
    """A child-root read runs the children's own form, so its own default still constrains it.

    Only the null model choice's default excludes issue ``B``; the flat and nested
    spellings are ``test_a_child_default_belongs_to_the_form_on_which_the_sibling_is_read_over_http``.
    """
    _seed_periodicals()
    schema = _raw_absence_schema("package", behavior)
    result = _post(
        schema,
        """
        query($where: JSON!) {
          rawIssues(where: $where) {
            title
          }
          allPeriodicals {
            name
          }
        }
        """,
        {"where": {"title": "B"}},
    )
    assert result == {
        "data": {
            "rawIssues": titles,
            "allPeriodicals": [{"name": name} for name in ("Closed Review", "Open Review")],
        },
    }, result


def _exclude_titled(
    _filterset: FilterSet,
    queryset: QuerySet[library_models.Periodical],
    _name: str,
    value: object,
) -> QuerySet[library_models.Periodical]:
    """An own ``method=`` selecting the parents holding no issue titled ``value``."""
    return queryset.exclude(issues__title=value)


# The parent's own filter on a key the enabled ``issues`` copy would replace.
_RESTORED_OWN: dict[str, Mapping[str, object]] = {
    "ordinary": {"issues__title": CharFilter(field_name="issues__title")},
    "checkbox": {
        "issues__open_only": BooleanFilter(
            field_name="issues__embargoed",
            widget=forms.CheckboxInput,
        ),
    },
    "disabled-initial": {
        "issues__open_only": BooleanFilter(
            field_name="issues__embargoed",
            disabled=True,
            initial=False,
        ),
    },
    "method": {
        "issues__title": CharFilter(field_name="issues__title", method="exclude_titled"),
        "exclude_titled": _exclude_titled,
    },
    "exclude": {"issues__title": CharFilter(field_name="issues__title", exclude=True)},
    "iexact": {"issues__title": CharFilter(field_name="issues__title", lookup_expr="iexact")},
}


# (id, own filter, filter input, parents matched while the enabled copy holds the own key,
# parents matched once ``flat=False`` gives the key back to the own filter).
_RESTORED_OWN_CASES: list[tuple[str, str, JSONObject, list[str], list[str]]] = [
    (
        "ordinary",
        "ordinary",
        {"issuesTitle": {"exact": "A"}},
        ["Closed Review"],
        ["Closed Review"],
    ),
    (
        "checkbox-omitted",
        "checkbox",
        {},
        ["Closed Review", "Open Review", "Empty Review"],
        ["Open Review"],
    ),
    (
        "checkbox-true",
        "checkbox",
        {"issuesOpenOnly": {"exact": True}},
        ["Closed Review"],
        ["Closed Review"],
    ),
    (
        "disabled-initial-omitted",
        "disabled-initial",
        {},
        ["Closed Review", "Open Review", "Empty Review"],
        ["Open Review"],
    ),
    (
        "method",
        "method",
        {"issuesTitle": {"exact": "A"}},
        ["Closed Review"],
        ["Open Review", "Empty Review"],
    ),
    (
        "exclude",
        "exclude",
        {"issuesTitle": {"exact": "A"}},
        ["Closed Review"],
        ["Open Review", "Empty Review"],
    ),
]


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "own",
        "filter_input",
        "flat",
        "names",
    ),
    [
        *(
            pytest.param(own, filter_input, True, copied, id=f"True-{case}")
            for case, own, filter_input, copied, _restored in _RESTORED_OWN_CASES
        ),
        *(
            pytest.param(own, filter_input, False, restored, id=f"False-{case}")
            for case, own, filter_input, _copied, restored in _RESTORED_OWN_CASES
        ),
    ],
)
def test_a_flat_false_declaration_restores_the_parents_own_key_over_http(
    own: str,
    filter_input: JSONObject,
    names: list[str],
    *,
    flat: bool,
) -> None:
    """An enabled copy holds the own key; ``flat=False`` gives it back to the own filter, whole.

    The checkbox's omitted ``False``, a disabled field's ``initial``, an own
    ``method=`` and ``exclude`` act only once the declaration copies nothing; a
    supplied checkbox value and an ordinary own filter match alike under both
    flags.
    """
    _seed_three_parents()
    schema = _absence_schema("checkbox", "package", flat=flat, own=_RESTORED_OWN[own])
    result = _post(schema, _PERIODICALS, {"filter": filter_input})
    assert result == {"data": {"periodicals": _connection(names)}}, result


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("flat", "filter_input", "names"),
    [
        (True, {"issuesTitle": {"exact": "a"}}, []),
        (True, {"issuesTitle": {"exact": "A"}}, ["Closed Review"]),
        (False, {"issuesTitle": {"iExact": "a"}}, ["Closed Review"]),
    ],
)
def test_a_restored_own_key_keeps_its_lookup_expr_over_http(
    filter_input: JSONObject,
    names: list[str],
    *,
    flat: bool,
) -> None:
    """The copy publishes the child's ``exact``; the restored own key its own ``iexact``."""
    _seed_three_parents()
    schema = _absence_schema("checkbox", "package", flat=flat, own=_RESTORED_OWN["iexact"])
    result = _post(schema, _PERIODICALS, {"filter": filter_input})
    assert result == {"data": {"periodicals": _connection(names)}}, result


@pytest.mark.django_db
@pytest.mark.parametrize("flat", [True, False])
def test_a_restored_ordinary_own_key_keeps_membership_multiplicity_and_one_statement_over_http(
    *,
    flat: bool,
) -> None:
    """One parent through two matching issues is returned once, in one SQL statement, either flag."""
    _seed_three_parents(two_matching=True)
    schema = _absence_schema("checkbox", "package", flat=flat, own=_RESTORED_OWN["ordinary"])
    with CaptureQueriesContext(connection) as queries:
        result = _post(schema, _PERIODICALS, {"filter": {"issuesTitle": {"exact": "C"}}})
    assert result == {"data": {"periodicals": _connection(["Double Review"])}}, result
    statements = captured_sql(queries)
    assert table_reads(statements, "library_periodical", "library_issue") == {
        "library_periodical": 1,
        "library_issue": 0,
    }, statements


@pytest.mark.django_db
@pytest.mark.parametrize(("flat", "published"), [(True, False), (False, True)])
def test_hide_flat_filters_hides_the_copy_and_shows_the_restored_own_key_over_http(
    *,
    flat: bool,
    published: bool,
) -> None:
    """Under ``HIDE_FLAT_FILTERS`` the copy's key is hidden; the restored own key is shown."""
    _seed_three_parents()
    with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"HIDE_FLAT_FILTERS": True}):
        schema = _absence_schema("checkbox", "package", flat=flat, own=_RESTORED_OWN["ordinary"])
    result = _post(
        schema,
        """
        query {
          __type(name: "AbsencePeriodicalFilterInputType") {
            inputFields {
              name
            }
          }
        }
        """,
        {},
    )
    fields = json_list(result, "data", "__type", "inputFields")
    names = {json_object(field)["name"] for field in fields}
    assert ("issuesTitle" in names) is published
    assert "issuesOpenOnly" not in names
