"""Consumer filter declarations publish inputs and apply callbacks and postponed annotations over HTTP."""

import asyncio
import copy
import datetime
import decimal
import logging
import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable, Generator
from contextlib import contextmanager

import pytest
import strawberry
from apps.kanban.factories import make_actor, make_card, make_card_item, make_card_path_link
from apps.kanban.models import Actor, Card, CardPathLink
from apps.library.models import Book, Branch, Issue, Periodical, Shelf
from apps.scalars.models import NullableScalarSpecimen, ScalarSpecimen
from django import forms
from django.db import connection
from django.db.models import F, Model, QuerySet
from django.forms import TextInput
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils.choices import CallableChoiceIterator
from django.utils.functional import SimpleLazyObject, lazy
from django_filters import (
    BaseInFilter,
    BaseRangeFilter,
    CharFilter,
    ChoiceFilter,
    DateFilter,
    DateFromToRangeFilter,
    Filter,
    ModelChoiceFilter,
    ModelMultipleChoiceFilter,
    MultipleChoiceFilter,
    NumberFilter,
    TypedChoiceFilter,
    TypedMultipleChoiceFilter,
)
from django_filters import RangeFilter as NativeRangeFilter
from django_filters.fields import ChoiceField
from graphql_client import (
    JSONObject,
    SchemaMount,
    app_tables,
    captured_sql,
    response_json,
    table_reads,
    tables_named,
)
from strawberry import relay
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.filters import (
    FilterSet,
    RangeFilter,
    RelatedFilter,
)
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.utils._narrowing import read_attr
from tests._cleaned_filter_sets import cleaned_specimen
from tests._idioms import (
    CountingFieldClassFilter,
    CountingFieldOverrideFilter,
    consumer_module,
    consumer_query,
    counted_choices,
)

pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = SchemaMount(
    __name__,
    "graphql-filter-declarations/",
    async_route="graphql-filter-declarations-async/",
)
urlpatterns = _MOUNT.urlpatterns


_post = _MOUNT.payload


_DEFERRED_CONSUMER = """
from __future__ import annotations

import strawberry
from apps.library.models import Branch
from strawberry.types import Info

from django_strawberry_framework import DjangoType
from django_strawberry_framework.filters import FilterInput, FilterSet, filter_input_type


class Pep563BranchFilter(FilterSet):
    class Meta:
        model = Branch
        fields = {"name": ["exact"]}


class Pep563BranchType(DjangoType):
    class Meta:
        model = Branch
        fields = ("id", "name")
        filterset_class = Pep563BranchFilter


@strawberry.type
class Query:
    @strawberry.field
    def by_call(
        self, info: Info, filter: filter_input_type(Pep563BranchFilter),
    ) -> list[Pep563BranchType]:
        return Pep563BranchFilter.apply_sync(filter, Branch.objects.order_by("name"), info)

    @strawberry.field
    def by_optional_call(
        self, info: Info, filter: filter_input_type(Pep563BranchFilter) | None = None,
    ) -> list[Pep563BranchType]:
        return Pep563BranchFilter.apply_sync(filter, Branch.objects.order_by("name"), info)

    @strawberry.field
    def by_subscript(
        self, info: Info, filter: FilterInput[Pep563BranchFilter] | None = None,
    ) -> list[Pep563BranchType]:
        return Pep563BranchFilter.apply_sync(filter, Branch.objects.order_by("name"), info)

    @strawberry.field
    def first(
        self, info: Info, filter: filter_input_type(Pep563BranchFilter) | None = None,
    ) -> list[Pep563BranchType]:
        return Pep563BranchFilter.apply_sync(filter, Branch.objects.order_by("name"), info)

    @strawberry.field
    def second(
        self, info: Info, filter: filter_input_type(Pep563BranchFilter) | None = None,
    ) -> list[Pep563BranchType]:
        return Pep563BranchFilter.apply_sync(filter, Branch.objects.order_by("name"), info)
"""


@contextmanager
def _deferred_schema() -> Generator[DjangoSchema]:
    """Keep the postponed annotations' real consumer module loaded through the HTTP request."""
    with consumer_module("filter_declarations_deferred_consumer", _DEFERRED_CONSUMER) as namespace:
        finalize_django_types()
        yield DjangoSchema(query=consumer_query(namespace), config=strawberry_config())


@pytest.mark.parametrize("field", ["byCall", "byOptionalCall", "bySubscript"])
@pytest.mark.django_db
def test_a_deferred_filter_annotation_applies_the_requested_predicate(field: str) -> None:
    """Each postponed helper spelling resolves its input outside the consumer's namespace."""
    Branch.objects.create(name="Alpha")
    Branch.objects.create(name="Beta")

    with _deferred_schema() as schema:
        assert _post(
            schema,
            f'{{ {field}(filter: {{name: {{exact: "Alpha"}}}}) {{ name }} }}',
        ) == {
            "data": {field: [{"name": "Alpha"}]},
        }


@pytest.mark.parametrize("field", ["byOptionalCall", "bySubscript"])
@pytest.mark.django_db
def test_an_optional_deferred_filter_annotation_accepts_omission(field: str) -> None:
    """An omitted optional postponed input leaves both otherwise matching rows visible."""
    Branch.objects.create(name="Alpha")
    Branch.objects.create(name="Beta")

    with _deferred_schema() as schema:
        assert _post(schema, f"{{ {field} {{ name }} }}") == {
            "data": {field: [{"name": "Alpha"}, {"name": "Beta"}]},
        }


@pytest.mark.django_db
def test_a_required_deferred_filter_annotation_refuses_omission() -> None:
    """The required call spelling remains non-null when its postponed annotation resolves."""
    with _deferred_schema() as schema:
        payload = _post(schema, "{ byCall { name } }")

    assert payload["data"] is None, payload
    assert payload["errors"] == [
        {
            "message": (
                "Argument 'Query.byCall(filter:)' of type 'Pep563BranchFilterInputType!' "
                "is required, but it was not provided."
            ),
            "locations": [{"line": 1, "column": 3}],
        },
    ], payload


@pytest.mark.django_db
def test_repeated_deferred_helper_evaluation_keeps_each_fields_input_value() -> None:
    """Two fields share the generated input type while applying their own argument values."""
    Branch.objects.create(name="Alpha")
    Branch.objects.create(name="Beta")

    with _deferred_schema() as schema:
        assert _post(
            schema,
            """
            {
              first(filter: {name: {exact: "Alpha"}}) { name }
              second(filter: {name: {exact: "Beta"}}) { name }
            }
            """,
        ) == {"data": {"first": [{"name": "Alpha"}], "second": [{"name": "Beta"}]}}


def _code_is(queryset: QuerySet[Shelf], _name: str, value: object) -> QuerySet[Shelf]:
    return queryset.filter(code=value)


class _ClassLockHolder:
    """A service whose lock is shared by copies of its bound method."""

    lock = threading.Lock()

    def code_is(
        self,
        queryset: QuerySet[Shelf],
        name: str,
        value: object,
    ) -> QuerySet[Shelf]:
        return _code_is(queryset, name, value)


class _LoggerHolder:
    """A service containing a logger, which copies as itself."""

    def __init__(self) -> None:
        self.log = logging.getLogger(__name__)

    def code_is(
        self,
        queryset: QuerySet[Shelf],
        name: str,
        value: object,
    ) -> QuerySet[Shelf]:
        return _code_is(queryset, name, value)


class _LockedInput(TextInput):
    """Django's widget copy shares its lock instead of copying it."""

    def __init__(self) -> None:
        super().__init__()
        self.lock = threading.Lock()


def _declaration(kind: str) -> CharFilter:
    if kind == "class-lock":
        return CharFilter(field_name="code", method=_ClassLockHolder().code_is)
    if kind == "method-name":
        return CharFilter(field_name="code", method="filter_code")
    if kind == "plain-function":
        return CharFilter(field_name="code", method=_code_is)
    if kind == "logger":
        return CharFilter(field_name="code", method=_LoggerHolder().code_is)
    assert kind == "widget-lock"
    return CharFilter(field_name="code", widget=_LockedInput())


def _expansion_override_filterset() -> type[FilterSet]:
    """``ShelfFilter`` whose ``get_filters()`` adds ``code_is`` only over its expanded surface."""

    class BranchFilter(FilterSet):
        class Meta:
            model = Branch
            fields = {"name": ["exact"]}

    class ShelfFilter(FilterSet):
        branch = RelatedFilter(BranchFilter, field_name="branch")

        class Meta:
            model = Shelf
            fields = []

        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            filters = OrderedDict(super().get_filters())
            if "branch__name" in filters:
                filters["code_is"] = CharFilter(
                    field_name="code",
                    method=_ClassLockHolder().code_is,
                )
            return filters

    class BranchNode(DjangoType):
        class Meta:
            model = Branch
            fields = ("id", "name")

    del BranchNode
    assert "code_is" not in ShelfFilter.base_filters
    return ShelfFilter


def _copyable_filterset(kind: str) -> type[FilterSet]:
    if kind == "expansion-override":
        return _expansion_override_filterset()

    class ShelfFilter(FilterSet):
        code_is = _declaration(kind)

        class Meta:
            model = Shelf
            fields = []

        def filter_code(
            self,
            queryset: QuerySet[Shelf],
            name: str,
            value: object,
        ) -> QuerySet[Shelf]:
            return _code_is(queryset, name, value)

    return ShelfFilter


def _copyable_schema(kind: str) -> DjangoSchema:
    filterset_cls = _copyable_filterset(kind)

    class ShelfNode(DjangoType):
        class Meta:
            model = Shelf
            fields = ("id", "code")
            interfaces = (relay.Node,)
            filterset_class = filterset_cls

    @strawberry.type
    class Query:
        shelves: DjangoConnection[ShelfNode] = DjangoConnectionField(ShelfNode)

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


@pytest.mark.parametrize(
    "kind",
    [
        "class-lock",
        "method-name",
        "plain-function",
        "logger",
        "widget-lock",
        "expansion-override",
    ],
)
@pytest.mark.django_db
def test_a_copyable_declared_filter_answers_a_real_filtered_request(kind: str) -> None:
    """A copied callback or widget keeps the requested predicate and excludes the other shelf.

    The filter is declared on the set, or added by a ``get_filters()`` override only once
    the surface is expanded, which the build's copy audit asks on the published table.
    """
    branch = Branch.objects.create(name="Copyable declarations")
    Shelf.objects.create(branch=branch, code="a")
    Shelf.objects.create(branch=branch, code="b")

    assert _post(
        _copyable_schema(kind),
        '{ shelves(filter: {codeIs: {exact: "a"}}) { edges { node { code } } } }',
    ) == {"data": {"shelves": {"edges": [{"node": {"code": "a"}}]}}}


def _choice_schema(*, subclass_target: bool) -> DjangoSchema:
    class ShelfFilter(FilterSet):
        class Meta:
            model = Shelf
            fields = {"condition": ["exact"]}

    class SubShelfFilter(ShelfFilter):
        pass

    class LoneShelfFilter(FilterSet):
        class Meta:
            model = Shelf
            fields = {"condition": ["exact"]}

    target = SubShelfFilter if subclass_target else LoneShelfFilter

    class ViaShelfBookFilter(FilterSet):
        shelf = RelatedFilter(target, field_name="shelf")

        class Meta:
            model = Book
            fields = {"title": ["exact"]}

    class ViaShelfBookNode(DjangoType):
        class Meta:
            model = Book
            fields = ("id", "title")
            interfaces = (relay.Node,)
            filterset_class = ViaShelfBookFilter

    class PlainShelfType(DjangoType):
        class Meta:
            model = Shelf
            fields = ("id", "topic")
            filterset_class = ShelfFilter

    @strawberry.type
    class Query:
        books: DjangoConnection[ViaShelfBookNode] = DjangoConnectionField(ViaShelfBookNode)

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config(), types=[PlainShelfType])


@pytest.mark.parametrize(
    ("subclass_target", "unbound"),
    [(True, "SubShelfFilterConditionEnum"), (False, "LoneShelfFilterConditionEnum")],
    ids=["subclass", "unrelated"],
)
def test_an_unwired_set_names_its_own_choice_enum_over_http(
    unbound: str,
    *,
    subclass_target: bool,
) -> None:
    """An unwired subclass names its choice enum after itself, like an unrelated unwired control.

    An unbound set's enum carries the set's own class name; the subclass never
    inherits the ``PlainShelfType``-qualified name its wired base publishes.
    """
    with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"HIDE_FLAT_FILTERS": True}):
        payload = _post(
            _choice_schema(subclass_target=subclass_target),
            f'{{ unbound: __type(name: "{unbound}") {{ name }} '
            'inherited: __type(name: "PlainShelfTypeConditionEnum") { name } }',
        )
    assert payload == {
        "data": {"unbound": {"name": unbound}, "inherited": None},
    }


def _hop_choice_schema(*, branches: bool, typed: bool) -> DjangoSchema:
    """Serve cards through a set reading ``kind`` on two other models, which no type exposes."""

    class PathLinkFilter(FilterSet):
        class Meta:
            model = CardPathLink
            fields = {"kind": ["exact"]}

    class ActorFilter(FilterSet):
        class Meta:
            model = Actor
            fields = {"kind": ["exact"]}

    class BranchedCardFilter(FilterSet):
        path_links = RelatedFilter(PathLinkFilter, field_name="path_links")
        items__verified_by = RelatedFilter(ActorFilter, field_name="items__verified_by")

        class Meta:
            model = Card
            fields = {"title": ["exact"]}

    class DottedCardFilter(FilterSet):
        class Meta:
            model = Card
            fields = {"path_links__kind": ["exact"], "items__verified_by__kind": ["exact"]}

    class HopCardNode(DjangoType):
        class Meta:
            model = Card
            fields = ("title",)
            interfaces = (relay.Node,)
            filterset_class = BranchedCardFilter if branches else DottedCardFilter

    if typed:

        class HopLinkType(DjangoType):
            class Meta:
                model = CardPathLink
                fields = ("id",)

        class HopActorType(DjangoType):
            class Meta:
                model = Actor
                name = "HopVerifier"
                fields = ("id",)

        assert HopLinkType is not HopActorType

    @strawberry.type
    class Query:
        cards: DjangoConnection[HopCardNode] = DjangoConnectionField(HopCardNode)

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "branches",
        "typed",
        "link_enum",
        "actor_enum",
    ),
    [
        pytest.param(True, True, "HopLinkTypeKindEnum", "HopVerifierKindEnum", id="branches"),
        pytest.param(False, True, "HopLinkTypeKindEnum", "HopVerifierKindEnum", id="dotted"),
        pytest.param(
            False,
            False,
            "KanbanCardPathLinkKindEnum",
            "KanbanActorKindEnum",
            id="dotted-no-type",
        ),
    ],
)
def test_same_named_choice_columns_of_two_models_filter_through_one_set(
    link_enum: str,
    actor_enum: str,
    *,
    branches: bool,
    typed: bool,
) -> None:
    """A choice column on another model names its enum after that model, never the set's owner.

    Under the owner's name both flat ``kind`` leaves would mint ``HopCardNodeKindEnum`` and
    no schema would build. The registered type names it, else the app label and class name.
    """
    matched = make_card(title="matched")
    _ = make_card_path_link(card=matched, kind="changed")
    _ = make_card_item(card=matched, verified_by=make_actor("hop-agent", kind="agent"))
    person_only = make_card(title="person only")
    _ = make_card_path_link(card=person_only, kind="changed")
    _ = make_card_item(card=person_only, verified_by=make_actor("hop-human", kind="human"))
    predicted_only = make_card(title="predicted only")
    _ = make_card_path_link(card=predicted_only, kind="predicted")
    _ = make_card_item(card=predicted_only, verified_by=make_actor("hop-agent"))

    payload = _post(
        _hop_choice_schema(branches=branches, typed=typed),
        "query ($link: " + link_enum + "!, $actor: " + actor_enum + "!) {"
        " cards(filter: {pathLinksKind: {exact: $link}, itemsVerifiedByKind: {exact: $actor}})"
        " { edges { node { title } } }"
        ' owner: __type(name: "HopCardNodeKindEnum") { name } }',
        {"link": "changed", "actor": "agent"},
    )

    assert payload == {
        "data": {"cards": {"edges": [{"node": {"title": "matched"}}]}, "owner": None},
    }


def _declared_choice_schema(
    target: type[Model],
    declared: Filter,
    selected: tuple[str, ...] = ("id",),
) -> DjangoSchema:
    """Serve ``target`` rows, ``selected`` fields each, through a set whose one filter is ``pick``."""

    class ChoiceDeclarationFilter(FilterSet):
        pick = declared

        class Meta:
            model = target
            fields = []

    class ChoiceDeclarationNode(DjangoType):
        class Meta:
            model = target
            fields = selected
            interfaces = (relay.Node,)
            filterset_class = ChoiceDeclarationFilter

    @strawberry.type
    class Query:
        rows: DjangoConnection[ChoiceDeclarationNode] = DjangoConnectionField(
            ChoiceDeclarationNode,
        )

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


def _shelves() -> None:
    branch = Branch.objects.create(name="Choice declarations")
    Shelf.objects.create(branch=branch, code="g", condition="good", tier=Shelf.Tier.LOWER)
    Shelf.objects.create(branch=branch, code="w", condition="worn", tier=Shelf.Tier.MIDDLE)
    Shelf.objects.create(branch=branch, code="d", condition="damaged", tier=Shelf.Tier.UPPER)


#: The one shelf both a ``good`` condition and the ``LOWER`` tier select.
_GOOD_OR_LOWER = {"data": {"rows": {"edges": [{"node": {"code": "g"}}]}}}


def _picked(schema: DjangoSchema, member: str) -> JSONObject:
    return _post(
        schema,
        f"{{ rows(filter: {{pick: {{exact: {member}}}}}) {{ edges {{ node {{ code }} }} }} }}",
    )


def _refused_choice(value: object) -> JSONObject:
    return {
        "data": None,
        "errors": [
            {
                "message": "Invalid filter input",
                "locations": [{"line": 1, "column": 3}],
                "path": ["rows"],
                "extensions": {
                    "code": "FILTER_INVALID",
                    "errors": {
                        "pick": [
                            {
                                "message": (
                                    f"Select a valid choice. {value} is not one of the available "
                                    "choices."
                                ),
                                "code": "invalid_choice",
                            },
                        ],
                    },
                },
            },
        ],
    }


@pytest.mark.parametrize(
    (
        "make_filter",
        "accepted",
        "refused",
        "refused_value",
    ),
    [
        pytest.param(
            lambda: ChoiceFilter(
                field_name="condition",
                choices=[("good", "Good"), ("worn", "Worn")],
            ),
            "good",
            "damaged",
            "damaged",
            id="choice-subset-on-text-choices",
        ),
        pytest.param(
            lambda: TypedChoiceFilter(
                field_name="tier",
                choices=Shelf.Tier.choices[:2],
                coerce=int,
            ),
            "MEMBER_1",
            "MEMBER_3",
            3,
            id="typed-choice-subset-on-integer-choices",
        ),
    ],
)
@pytest.mark.django_db
def test_a_choice_declaration_sharing_a_value_with_its_column_serves_its_own_choices(
    make_filter: Callable[[], Filter],
    accepted: str,
    refused: str,
    refused_value: object,
) -> None:
    """A subset of the column's ``choices`` builds: its members filter, the others are refused.

    The input publishes the column's enum and the filter's own form field validates each value,
    so a member the declaration keeps filters the rows and one it leaves out is
    ``FILTER_INVALID`` ``invalid_choice``.
    """
    _shelves()
    schema = _declared_choice_schema(Shelf, make_filter(), ("id", "code"))

    assert _picked(schema, accepted) == _GOOD_OR_LOWER
    assert _picked(schema, refused) == _refused_choice(refused_value)


_Choices = Callable[[], list[tuple[str, str]]]


def _as_called(choices: _Choices) -> object:
    """Hand the declaration the callable itself."""
    return choices


def _as_lazy_promise(choices: _Choices) -> object:
    """Hand the declaration a ``lazy()`` promise evaluating ``choices`` on use."""
    return lazy(choices, list)()


def _as_choice_iterator(choices: _Choices) -> object:
    """Hand the declaration Django's own lazy wrapper over ``choices``."""
    return CallableChoiceIterator(choices)


class _TypedFieldChoiceFilter(ChoiceFilter):
    """A consumer ``ChoiceFilter`` whose ``field_class`` is Django's own ``TypedChoiceField``."""

    field_class: type[forms.TypedChoiceField] = forms.TypedChoiceField


def _choice(choices: object) -> Filter:
    return ChoiceFilter(field_name="condition", choices=choices)


def _typed_choice(choices: object) -> Filter:
    return TypedChoiceFilter(field_name="condition", choices=choices, coerce=str)


def _multiple_choice(choices: object) -> Filter:
    return MultipleChoiceFilter(field_name="condition", choices=choices)


def _typed_multiple_choice(choices: object) -> Filter:
    return TypedMultipleChoiceFilter(field_name="condition", choices=choices, coerce=str)


def _typed_field_choice(choices: object) -> Filter:
    return _TypedFieldChoiceFilter(field_name="condition", choices=choices)


def _typed_choices_in(choices: object) -> Filter:
    return _TypedChoicesInFilter(
        field_name="condition",
        lookup_expr="in",
        choices=choices,
        coerce=str,
    )


#: Each choice filter class, built over ``Shelf.condition`` with the ``choices`` it is handed,
#: and the operator bag a request selecting the ``good`` shelf sends it.
_DEFERRING_CLASSES = [
    pytest.param(_choice, "{exact: good}", id="choice"),
    pytest.param(_typed_choice, "{exact: good}", id="typed-choice"),
    pytest.param(_multiple_choice, "{exact: [good]}", id="multiple-choice"),
    pytest.param(_typed_multiple_choice, "{exact: [good]}", id="typed-multiple-choice"),
    pytest.param(_typed_field_choice, "{exact: good}", id="django-typed-choice-field-class"),
    pytest.param(_typed_choices_in, "{in: [good]}", id="typed-choice-csv-in"),
]


#: The ``library_shelf`` statements a request filtering by a ``QuerySet`` declared as
#: ``choices`` runs: the queryset itself, then the rows.
_QUERYSET_CHOICES_REQUEST_STATEMENTS = 2


#: The ``choices`` evaluations and ``library_shelf`` statements a consumer reading ``len()``
#: of its deferred choices runs at schema build: one per form field the build reads.
_LEN_BUILD_CALLS = 2
_LEN_BUILD_STATEMENTS = 2


def _as_counted_queryset(_choices: _Choices) -> object:
    """Hand the declaration a ``QuerySet`` of ``Shelf.condition`` pairs keeping ``good``."""
    return Shelf.objects.filter(condition="good").values_list("condition", "condition")


def _picked_by(schema: DjangoSchema, operators: str) -> JSONObject:
    return _post(
        schema,
        f"{{ rows(filter: {{pick: {operators}}}) {{ edges {{ node {{ code }} }} }} }}",
    )


@pytest.mark.parametrize(
    "wrap",
    [
        pytest.param(_as_called, id="callable"),
        pytest.param(_as_lazy_promise, id="lazy-promise"),
        pytest.param(SimpleLazyObject, id="simple-lazy-object"),
        pytest.param(_as_choice_iterator, id="choice-iterator"),
    ],
)
@pytest.mark.parametrize(("declare", "operators"), _DEFERRING_CLASSES)
@pytest.mark.django_db
def test_deferred_choices_are_evaluated_per_request_never_at_schema_build(
    declare: Callable[[object], Filter],
    operators: str,
    wrap: Callable[[_Choices], object],
) -> None:
    """A declaration's callable or lazy ``choices`` are left to the form each request builds.

    Building the schema evaluates no consumer choices and runs no query, whatever form field
    the filter's class builds: django-filter's choice fields, Django's own
    ``TypedChoiceField`` and ``TypedMultipleChoiceField`` (which normalize ``choices`` when
    they are built), a consumer ``field_class`` on one, and a CSV ``in`` over a typed choice
    form. The declaration builds whatever the choices would return; the one request's form
    evaluates them once and filters by the kept member.
    """
    _shelves()
    calls: list[None] = []
    with CaptureQueriesContext(connection) as captured:
        schema = _declared_choice_schema(
            Shelf,
            declare(wrap(counted_choices(calls))),
            ("id", "code"),
        )
    assert calls == []
    assert tables_named(captured_sql(captured), *app_tables()) == [], captured_sql(captured)

    assert _picked_by(schema, operators) == _GOOD_OR_LOWER
    assert len(calls) == 1


@pytest.mark.parametrize(("declare", "operators"), _DEFERRING_CLASSES)
@pytest.mark.django_db
def test_queryset_choices_are_run_per_request_never_at_schema_build(
    declare: Callable[[object], Filter],
    operators: str,
) -> None:
    """A ``QuerySet`` handed as ``choices`` runs no query at build and one per request.

    The schema builds before the rows its queryset reads exist; the request's form runs it
    beside the request's own rows statement, and filters by the member it returned.
    """
    with CaptureQueriesContext(connection) as built:
        schema = _declared_choice_schema(
            Shelf,
            declare(Shelf.objects.filter(condition="good").values_list("condition", "condition")),
            ("id", "code"),
        )
    assert tables_named(captured_sql(built), *app_tables()) == [], captured_sql(built)
    _shelves()

    with CaptureQueriesContext(connection) as served:
        assert _picked_by(schema, operators) == _GOOD_OR_LOWER
    served_sql = captured_sql(served)
    assert table_reads(served_sql, "library_shelf") == {
        "library_shelf": _QUERYSET_CHOICES_REQUEST_STATEMENTS,
    }, served_sql


def _counting_field_class(choices: object) -> Filter:
    return CountingFieldClassFilter(field_name="condition", choices=choices, coerce=str)


def _counting_field_override(choices: object) -> Filter:
    return CountingFieldOverrideFilter(field_name="condition", choices=choices, coerce=str)


@pytest.mark.parametrize(
    (
        "wrap",
        "build_calls",
        "build_statements",
        "request_calls",
        "request_statements",
    ),
    [
        pytest.param(
            SimpleLazyObject,
            _LEN_BUILD_CALLS,
            0,
            1,
            1,
            id="simple-lazy-object",
        ),
        pytest.param(
            _as_counted_queryset,
            0,
            _LEN_BUILD_STATEMENTS,
            0,
            _QUERYSET_CHOICES_REQUEST_STATEMENTS,
            id="queryset",
        ),
    ],
)
@pytest.mark.parametrize(
    "declare",
    [
        pytest.param(_counting_field_class, id="field-class-init"),
        pytest.param(_counting_field_override, id="field-override"),
    ],
)
@pytest.mark.django_db
def test_consumer_code_counting_its_choices_at_build_builds_and_serves(
    declare: Callable[[object], Filter],
    wrap: Callable[[_Choices], object],
    build_calls: int,
    build_statements: int,
    request_calls: int,
    request_statements: int,
) -> None:
    """A consumer ``field_class`` or ``field`` override reading ``len()`` of its choices builds.

    Consumer code reading its own deferred ``choices`` evaluates them where it is built, the
    schema build included, as often as it would on the declared value (a
    ``SimpleLazyObject`` and a ``QuerySet`` cache what they evaluate); the request's form
    evaluates them once more and filters by the kept member.
    """
    calls: list[None] = []
    with CaptureQueriesContext(connection) as built:
        schema = _declared_choice_schema(
            Shelf,
            declare(wrap(counted_choices(calls))),
            ("id", "code"),
        )
    built_sql = captured_sql(built)
    assert (len(calls), table_reads(built_sql, "library_shelf")) == (
        build_calls,
        {"library_shelf": build_statements},
    ), built_sql
    _shelves()
    del calls[:]

    with CaptureQueriesContext(connection) as served:
        assert _picked_by(schema, "{exact: good}") == _GOOD_OR_LOWER
    served_sql = captured_sql(served)
    assert (len(calls), table_reads(served_sql, "library_shelf")) == (
        request_calls,
        {"library_shelf": request_statements},
    ), served_sql


def _csv_class(name: str, wrapper: type[Filter], member: type[Filter]) -> type[Filter]:
    """The CSV class ``wrapper`` over ``member``, as django-filter's ``filter_for_lookup`` builds one."""
    built: type[Filter] = type(name, (wrapper, member), {})
    return built


#: A CSV ``in`` whose members its form validates against its own ``choices``.
_ChoicesInFilter = _csv_class("ChoicesInFilter", BaseInFilter, ChoiceFilter)


class _AnyValueChoiceField(ChoiceField):
    """A consumer choice form whose ``valid_value`` accepts any value, its keys or not."""

    @override
    def valid_value(self, value: object) -> bool:
        return True


class _UncheckedChoiceField(ChoiceField):
    """A consumer choice form whose ``validate`` checks no value against its keys."""

    @override
    def validate(self, value: object) -> None:
        _ = value


#: A CSV ``in`` whose member form accepts any value in ``valid_value``.
_AnyValueChoicesInFilter = _csv_class(
    "AnyValueChoicesInFilter",
    BaseInFilter,
    type("AnyValueChoiceFilter", (ChoiceFilter,), {"field_class": _AnyValueChoiceField}),
)
#: A CSV ``in`` whose member form validates nothing in ``validate``.
_UncheckedChoicesInFilter = _csv_class(
    "UncheckedChoicesInFilter",
    BaseInFilter,
    type("UncheckedChoiceFilter", (ChoiceFilter,), {"field_class": _UncheckedChoiceField}),
)


class _TypedChoicesInFilter(BaseInFilter, TypedChoiceFilter):
    """A consumer CSV ``in`` whose members its form coerces after validating its own ``choices``."""


class _DatesRangeFilter(BaseRangeFilter, DateFilter):
    """A consumer CSV ``range`` whose two bounds its form cleans as dates."""


def _specimens() -> None:
    for day, label, signed_big in ((1, "", 1), (2, "alpha", 2), (3, "beta", 3)):
        _ = ScalarSpecimen.objects.create(
            label=label,
            occurred_on=datetime.date(2024, 1, day),
            occurred_at=datetime.datetime(2024, 1, day, 12, tzinfo=datetime.timezone.utc),
            occurred_time=datetime.time(day),
            external_id=uuid.UUID(int=day),
            signed_big=signed_big,
            price=decimal.Decimal(day) + decimal.Decimal("0.5"),
        )


@pytest.mark.parametrize(
    (
        "declared",
        "lookup",
        "value",
        "labels",
    ),
    [
        pytest.param(
            lambda: _ChoicesInFilter(
                field_name="occurred_on",
                lookup_expr="in",
                choices=[("2024-01-02", "Second"), ("2024-01-03", "Third")],
            ),
            "in",
            '["2024-01-02"]',
            ["alpha"],
            id="date-keys-in-on-a-date",
        ),
        pytest.param(
            lambda: _DatesRangeFilter(field_name="occurred_on", lookup_expr="range"),
            "range",
            '["2024-01-02", "2024-01-03"]',
            ["alpha", "beta"],
            id="dates-range-on-a-date",
        ),
        pytest.param(
            lambda: _ChoicesInFilter(
                field_name="label",
                lookup_expr="in",
                choices=[("", "Blank")],
            ),
            "in",
            '[""]',
            [""],
            id="blank-key-in-on-text",
        ),
        pytest.param(
            lambda: _ChoicesInFilter(field_name="label", lookup_expr="in"),
            "in",
            '[""]',
            [""],
            id="no-choices-in-on-text",
        ),
        pytest.param(
            lambda: _TypedChoicesInFilter(
                field_name="signed_big",
                lookup_expr="in",
                choices=[(1, "One"), (2, "Two")],
                coerce=int,
            ),
            "in",
            "[2]",
            ["alpha"],
            id="integer-keys-in-on-a-big-integer",
        ),
        pytest.param(
            lambda: _TypedChoicesInFilter(
                field_name="price",
                lookup_expr="in",
                choices=[("all", "All"), ("1.5", "One and a half")],
                coerce=decimal.Decimal,
            ),
            "in",
            '["1.5"]',
            [""],
            id="decimal-coerce-keys-in-on-a-decimal",
        ),
        pytest.param(
            lambda: _AnyValueChoicesInFilter(
                field_name="occurred_on",
                lookup_expr="in",
                choices=[("x", "X")],
            ),
            "in",
            '["2024-01-02"]',
            ["alpha"],
            id="consumer-valid-value-off-its-keys-on-a-date",
        ),
        pytest.param(
            lambda: _UncheckedChoicesInFilter(
                field_name="occurred_on",
                lookup_expr="in",
                choices=[("x", "X")],
            ),
            "in",
            '["2024-01-03"]',
            ["beta"],
            id="consumer-validate-off-its-keys-on-a-date",
        ),
    ],
)
@pytest.mark.django_db
def test_a_csv_declaration_some_value_of_its_column_answers_serves_it(
    declared: Callable[[], Filter],
    lookup: str,
    value: str,
    labels: list[str],
) -> None:
    """A CSV leaf one value of its column answers builds and filters by the value sent.

    A choice form's keys spelling the column's values (dates, the blank text its own or
    django-filter's empty choice declares, integers its ``coerce=int`` reads, the decimal
    its ``coerce=Decimal`` reads beside a key it cannot parse) and a
    ``BaseRangeFilter`` over a ``DateFilter`` each answer, so the schema builds and the request
    selects exactly the rows the value names. A choice form whose ``validate`` or
    ``valid_value`` is the consumer's accepts values off its keys, so it is asked the column's
    samples instead, and serves the date sent though no key spells it.
    """
    _specimens()
    schema = _declared_choice_schema(ScalarSpecimen, declared(), ("id", "label"))

    assert _post(
        schema,
        f"{{ rows(filter: {{pick: {{{lookup}: {value}}}}}) {{ edges {{ node {{ label }} }} }} }}",
    ) == {"data": {"rows": {"edges": [{"node": {"label": label}} for label in labels]}}}


def test_same_named_ranges_with_different_axis_scalars_publish_their_own_ranges() -> None:
    """A decimal column and a text annotation each take their own axis's range input."""

    class ScalarPriceFilter(FilterSet):
        price = RangeFilter(field_name="price")

        class Meta:
            model = ScalarSpecimen
            fields = []

    class TextPriceFilter(FilterSet):
        price = RangeFilter(field_name="price")

        class Meta:
            model = Branch
            fields = []

    class ScalarRangeNode(DjangoType):
        class Meta:
            model = ScalarSpecimen
            fields = ("id", "label")
            interfaces = (relay.Node,)
            filterset_class = ScalarPriceFilter

    class TextRangeNode(DjangoType):
        class Meta:
            model = Branch
            fields = ("id", "name")
            interfaces = (relay.Node,)
            filterset_class = TextPriceFilter

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[Branch],
            info: object,
            **kwargs: object,
        ) -> QuerySet[Branch]:
            return queryset.annotate(price=F("name"))

    @strawberry.type
    class Query:
        specimens: DjangoConnection[ScalarRangeNode] = DjangoConnectionField(ScalarRangeNode)
        branches: DjangoConnection[TextRangeNode] = DjangoConnectionField(TextRangeNode)

    finalize_django_types()
    schema = DjangoSchema(query=Query, config=strawberry_config())
    assert _post(
        schema,
        '{ decimal: __type(name: "ScalarPriceFilterPriceFilterInputType") '
        "{ inputFields { type { name inputFields { name type { kind name } } } } } "
        'text: __type(name: "TextPriceFilterPriceFilterInputType") '
        "{ inputFields { type { name inputFields { name type { kind name } } } } } }",
    ) == {
        "data": {
            "decimal": {
                "inputFields": [
                    {
                        "type": {
                            "name": "DecimalRangeInput",
                            "inputFields": [
                                {"name": "start", "type": {"kind": "SCALAR", "name": "Decimal"}},
                                {"name": "end", "type": {"kind": "SCALAR", "name": "Decimal"}},
                            ],
                        },
                    },
                ],
            },
            "text": {
                "inputFields": [
                    {
                        "type": {
                            "name": "StrRangeInput",
                            "inputFields": [
                                {"name": "start", "type": {"kind": "SCALAR", "name": "String"}},
                                {"name": "end", "type": {"kind": "SCALAR", "name": "String"}},
                            ],
                        },
                    },
                ],
            },
        },
    }


@pytest.mark.parametrize(
    ("declares_branch", "expected"),
    [(False, ["name", "borrowedCode"]), (True, ["name", "shelves"])],
    ids=["borrowed", "expanded"],
)
def test_flat_filter_hiding_uses_the_set_that_actually_declares_the_branch(
    expected: list[str],
    *,
    declares_branch: bool,
) -> None:
    """A borrowed leaf stays available unless its receiving set declares the branch it expands."""

    class ChildShelfFilter(FilterSet):
        class Meta:
            model = Shelf
            fields = {"code": ["exact"]}

    class SourceBranchFilter(FilterSet):
        shelves = RelatedFilter(ChildShelfFilter, field_name="shelves")

        class Meta:
            model = Branch
            fields = []

    class BorrowingBranchFilter(FilterSet):
        if declares_branch:
            shelves = RelatedFilter(ChildShelfFilter, field_name="shelves")

        class Meta:
            model = Branch
            fields = {"name": ["exact"]}

        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            filters = OrderedDict(super().get_filters())
            filters["borrowed_code"] = copy.deepcopy(
                SourceBranchFilter.get_filters()["shelves__code"],
            )
            return filters

    class BorrowingShelfNode(DjangoType):
        class Meta:
            model = Shelf
            fields = ("code",)

    class BorrowingBranchNode(DjangoType):
        class Meta:
            model = Branch
            fields = ("id", "name")
            interfaces = (relay.Node,)
            filterset_class = BorrowingBranchFilter

    @strawberry.type
    class Query:
        branches: DjangoConnection[BorrowingBranchNode] = DjangoConnectionField(
            BorrowingBranchNode,
        )

    with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"HIDE_FLAT_FILTERS": True}):
        finalize_django_types()
        schema = DjangoSchema(
            query=Query,
            config=strawberry_config(),
            types=[BorrowingShelfNode],
        )
        payload = _post(
            schema,
            '{ __type(name: "BorrowingBranchFilterInputType") { inputFields { name } } }',
        )
    assert payload == {
        "data": {
            "__type": {
                "inputFields": [
                    {"name": name}
                    for name in [
                        *expected,
                        "and",
                        "or",
                        "not",
                    ]
                ],
            },
        },
    }


# The default converter names ``field_2`` and ``field2`` (``price_2`` / ``price2``) alike,
# so a schema serving both is built under ``auto_camel_case=False``, which names them apart.
_SNAKE_NAMING_CASES = frozenset({"digit-bags", "digit-ranges"})


def _naming_schema(case: str) -> DjangoSchema:
    snake = case in _SNAKE_NAMING_CASES
    if case == "digit-bags":
        declarations = {
            "field_2": CharFilter(field_name="name", lookup_expr="exact"),
            "field2": CharFilter(field_name="name", lookup_expr="icontains"),
        }
    elif case == "edge-bags":
        declarations = {
            "price": CharFilter(field_name="name", lookup_expr="exact"),
            "price_": RangeFilter(field_name="city"),
        }
    else:
        assert case == "digit-ranges"
        declarations = {
            "price_2": RangeFilter(field_name="price_2"),
            "price2": RangeFilter(field_name="price2"),
        }
    naming_filter = type(
        "NamingFilter",
        (FilterSet,),
        {"Meta": type("Meta", (), {"model": Branch, "fields": []}), **declarations},
    )

    class NamingNode(DjangoType):
        class Meta:
            model = Branch
            fields = ("id", "name")
            interfaces = (relay.Node,)
            filterset_class = naming_filter

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[Branch],
            info: object,
            **kwargs: object,
        ) -> QuerySet[Branch]:
            return queryset.annotate(price2=F("city"), price_2=F("name"))

    @strawberry.type
    class Query:
        branches: DjangoConnection[NamingNode] = DjangoConnectionField(NamingNode)

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config(auto_camel_case=not snake))


@pytest.mark.parametrize(
    (
        "case",
        "first",
        "second",
        "first_fields",
        "second_fields",
    ),
    [
        pytest.param(
            "digit-bags",
            "NamingFilterField_2FilterInputType",
            "NamingFilterField2FilterInputType",
            [{"name": "exact", "type": {"kind": "SCALAR", "name": "String"}}],
            [{"name": "i_contains", "type": {"kind": "SCALAR", "name": "String"}}],
            id="digit-bags",
        ),
        pytest.param(
            "edge-bags",
            "NamingFilterPriceFilterInputType",
            "NamingFilterPrice_FilterInputType",
            [{"name": "exact", "type": {"kind": "SCALAR", "name": "String"}}],
            [
                {"name": "exact", "type": {"kind": "INPUT_OBJECT", "name": "StrRangeInput"}},
            ],
            id="edge-bags",
        ),
    ],
)
def test_filter_input_names_preserve_digit_and_underscore_boundaries_over_http(
    case: str,
    first: str,
    second: str,
    first_fields: list[JSONObject],
    second_fields: list[JSONObject],
) -> None:
    """Both generated inputs survive with the declared names and their independent field shapes.

    The type names come from ``pascal_case``, which keeps an underscore before a digit;
    the digit cases are served under ``auto_camel_case=False`` (``_SNAKE_NAMING_CASES``).
    """
    schema = _naming_schema(case)
    assert _post(
        schema,
        f'{{ first: __type(name: "{first}") {{ name inputFields {{ name type {{ kind name }} }} }} '
        f'second: __type(name: "{second}") {{ name inputFields {{ name type {{ kind name }} }} }} }}',
    ) == {
        "data": {
            "first": {"name": first, "inputFields": first_fields},
            "second": {"name": second, "inputFields": second_fields},
        },
    }


def _post_declaration(schema: DjangoSchema, document: str, transport: str) -> JSONObject:
    """Send a declaration's request through its selected GraphQL view."""
    if transport == "sync":
        return _post(schema, document)

    async def send() -> JSONObject:
        result = await AsyncTestClient(path="/graphql-filter-declarations-async/").query(document)
        return response_json(result.response)

    with _MOUNT.serving(schema):
        return asyncio.run(send())


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_an_isnull_named_filter_override_receives_its_forms_number(transport: str) -> None:
    """The lookup name labels the input, while the override owns the predicate."""
    _ = NullableScalarSpecimen.objects.create(label="Five", signed_big=5)
    _ = NullableScalarSpecimen.objects.create(label="Unset")
    received: list[object] = []

    class ByNumber(NumberFilter):
        @override
        def filter(self, qs: QuerySet[Model], value: object) -> QuerySet[Model]:
            if value is None:
                return qs
            received.append(value)
            return qs.filter(signed_big=value)

    class Criteria(FilterSet):
        numeric_test = ByNumber(field_name="signed_big", lookup_expr="isnull")

        class Meta:
            model = NullableScalarSpecimen
            fields = {"signed_big": ["isnull"]}

    class SpecimenNode(DjangoType):
        class Meta:
            model = NullableScalarSpecimen
            fields = ("id", "label")
            interfaces = (relay.Node,)
            filterset_class = Criteria

    @strawberry.type
    class Query:
        rows: DjangoConnection[SpecimenNode] = DjangoConnectionField(SpecimenNode)

    finalize_django_types()
    schema = DjangoSchema(query=Query, config=strawberry_config())
    document = """
    {
      numeric: rows(filter: { numericTest: { isNull: "5" } }) {
        edges { node { label } }
      }
      isMissing: rows(filter: { signedBig: { isNull: true } }) {
        edges { node { label } }
      }
      isPresent: rows(filter: { signedBig: { isNull: false } }) {
        edges { node { label } }
      }
    }
    """
    assert _post_declaration(schema, document, transport) == {
        "data": {
            "numeric": {"edges": [{"node": {"label": "Five"}}]},
            "isMissing": {"edges": [{"node": {"label": "Unset"}}]},
            "isPresent": {"edges": [{"node": {"label": "Five"}}]},
        },
    }
    assert received == [decimal.Decimal(5)]
    assert isinstance(received[0], decimal.Decimal)


def _callback_range_schema(probe: Filter) -> DjangoSchema:
    class IssueFilter(FilterSet):
        span = probe

        class Meta:
            model = Issue
            fields = []

        def apply_day(
            self,
            rows: QuerySet[Issue],
            _name: str,
            value: slice,
        ) -> QuerySet[Issue]:
            start = read_attr(value, "start")
            number = start.day if isinstance(start, datetime.datetime) else start
            return rows.filter(number=number)

    class IssueNode(DjangoType):
        class Meta:
            model = Issue
            fields = ("id", "title")
            interfaces = (relay.Node,)
            filterset_class = IssueFilter

    @strawberry.type
    class Query:
        rows: DjangoConnection[IssueNode] = DjangoConnectionField(IssueNode)

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("column_backed", [True, False])
def test_a_callback_range_accepts_bounds_its_form_can_clean(
    transport: str,
    *,
    column_backed: bool,
) -> None:
    """Numeric bounds work with a numeric column and text dates with a name the method owns."""
    series = Periodical.objects.create(name="Days")
    _ = Issue.objects.create(periodical=series, number=1, title="One")
    _ = Issue.objects.create(periodical=series, number=2, title="Two")
    probe = (
        NativeRangeFilter(field_name="number", method="apply_day")
        if column_backed
        else DateFromToRangeFilter(field_name="calendar_day", method="apply_day")
    )
    bound = "2" if column_backed else '"2026-12-02"'
    document = (
        "{ rows(filter: { span: { exact: { start: "
        + bound
        + " } } }) { edges { node { title } } } }"
    )

    assert _post_declaration(_callback_range_schema(probe), document, transport) == {
        "data": {"rows": {"edges": [{"node": {"title": "Two"}}]}},
    }


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_an_integer_model_choice_keeps_its_configured_form_null_option(transport: str) -> None:
    """The same select option travels as Int in GraphQL and text in a raw form."""
    parent = cleaned_specimen("Parent", kept=True)
    zero = cleaned_specimen("Zero key", kept=False)
    _ = ScalarSpecimen.objects.filter(pk=zero.pk).update(id=0)
    _ = NullableScalarSpecimen.objects.create(label="Unset")
    _ = NullableScalarSpecimen.objects.create(label="Linked", partner=parent)
    _ = NullableScalarSpecimen.objects.create(
        label="Zero",
        partner=ScalarSpecimen.objects.get(pk=0),
    )

    class Criteria(FilterSet):
        single = ModelChoiceFilter(
            field_name="partner",
            queryset=ScalarSpecimen.objects.all(),
            null_label="No partner",
            null_value="0",
        )
        multiple = ModelMultipleChoiceFilter(
            field_name="partner",
            queryset=ScalarSpecimen.objects.all(),
            null_label="No partner",
            null_value="0",
        )
        ordinary = ModelChoiceFilter(
            field_name="partner",
            queryset=ScalarSpecimen.objects.all(),
            null_label=None,
            null_value="0",
        )

        class Meta:
            model = NullableScalarSpecimen
            fields = []

    class SpecimenNode(DjangoType):
        class Meta:
            model = NullableScalarSpecimen
            fields = ("id", "label")
            interfaces = (relay.Node,)
            filterset_class = Criteria

    @strawberry.type
    class Query:
        rows: DjangoConnection[SpecimenNode] = DjangoConnectionField(SpecimenNode)

    finalize_django_types()
    schema = DjangoSchema(query=Query, config=strawberry_config())
    document = f"""
    {{
      empty: rows(filter: {{ single: {{ exact: 0 }} }}) {{ edges {{ node {{ label }} }} }}
      mixed: rows(filter: {{ multiple: {{ exact: [0, {parent.pk}] }} }}) {{
        edges {{ node {{ label }} }}
      }}
      realKey: rows(filter: {{ ordinary: {{ exact: 0 }} }}) {{ edges {{ node {{ label }} }} }}
    }}
    """
    payload = _post_declaration(schema, document, transport)
    assert payload == {
        "data": {
            "empty": {"edges": [{"node": {"label": "Unset"}}]},
            "mixed": {"edges": [{"node": {"label": "Unset"}}, {"node": {"label": "Linked"}}]},
            "realKey": {"edges": [{"node": {"label": "Zero"}}]},
        },
    }, payload
