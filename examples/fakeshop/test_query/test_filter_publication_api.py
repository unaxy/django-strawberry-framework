"""Generated filter and write inputs keep their declared shapes over HTTP, shared names included.

Alternate cycle registration orders, per-instance field edits and unordered declarations
need separate consumer classes. Each holder declares native Meta types and exercises the
public generated input or FilterSet entry point through the package view.

Generated names: two operator bags of one name whose lookups are declared in opposite
orders share one input type, and two declarations deriving one generated input name with
different fields (set/member splits, two range axes of different types, a root beside a
bag, a filter beside an order root, a model input beside a form or serializer input) each
serve a schema of their own, two mounts side by side in one process.
"""

import asyncio
from collections import OrderedDict
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Annotated, TypeVar

import pytest
import strawberry
from apps.library import models
from apps.products import services
from apps.products.models import Category
from django import forms
from django.contrib.auth import get_user_model
from django.db.models import F, Model, QuerySet
from django.http import HttpRequest
from django.test import AsyncClient, Client, override_settings
from django_filters import (
    AllValuesFilter,
    BooleanFilter,
    CharFilter,
    Filter,
    ModelChoiceFilter,
)
from django_filters import FilterSet as StockFilterSet
from graphql_client import (
    JSONObject,
    SchemaMount,
    assert_graphql_data,
    assert_graphql_success,
    graphql_payload,
    json_at,
    json_list,
    json_object,
    json_str,
    read_attr,
    response_json,
)
from strategy_schemas import make_django_type
from strawberry.scalars import JSON
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoModelFormMutation,
    DjangoMutation,
    DjangoMutationField,
    DjangoSchema,
    DjangoType,
    SerializerMutation,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.filters import (
    FilterSet,
    RangeFilter,
    RelatedFilter,
    filter_input_type,
)
from django_strawberry_framework.orders import OrderSet
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.utils._narrowing import require_instance
from tests._idioms import CATEGORY_COLUMNS, ModelSerializerBase, canonical_order, scrambled

pytestmark = pytest.mark.usefixtures("private_registry")

_M = TypeVar("_M", bound=Model)
_MOUNT = SchemaMount(
    __name__,
    "graphql-filter-publication/",
    async_route="graphql-filter-publication-async/",
)
#: The two mounts a generated-name clash is split across, one schema each.
_PAIR = {side: SchemaMount(__name__, f"graphql-clash/{side}/") for side in ("first", "second")}
urlpatterns = [*_MOUNT.urlpatterns, *_PAIR["first"].urlpatterns, *_PAIR["second"].urlpatterns]


async def _async_post(
    document: str,
    variables: Mapping[str, object] | None,
    client: AsyncClient | None = None,
) -> JSONObject:
    result = await AsyncTestClient(client=client).query(
        document,
        variables,
        assert_no_errors=False,
        url="/graphql-filter-publication-async/",
    )
    assert result.response.status_code == 200
    return response_json(result.response)


def _post(
    schema: DjangoSchema | strawberry.Schema,
    document: str,
    where: JSONObject | None = None,
    *,
    transport: str = "sync",
    clients: tuple[Client | None, AsyncClient | None] = (None, None),
) -> JSONObject:
    client, async_client = clients
    with _MOUNT.serving(schema):
        if transport == "async":
            return asyncio.run(
                _async_post(
                    document,
                    {"where": where} if where is not None else None,
                    async_client,
                ),
            )
        return graphql_payload(
            document,
            client=client,
            variables={"where": where} if where is not None else None,
            url="/graphql-filter-publication/",
        )


def _raw_schema(
    filterset: type[FilterSet],
    model: type[Model],
    label: str,
    targets: Sequence[tuple[type[Model], tuple[str, ...]]],
) -> DjangoSchema:
    output = make_django_type("PublicationOutput", model, (label,), node=False)
    types = [
        make_django_type(f"PublicationTarget{index}", target, fields, node=False)
        for index, (target, fields) in enumerate(targets)
    ]

    def resolve_rows(info: strawberry.Info[object, object], where: JSON) -> QuerySet[Model]:
        return filterset.apply_sync(where, model._default_manager.order_by(label), info)

    @strawberry.type
    class Query:
        rows: QuerySet[Model] = strawberry.field(
            resolver=resolve_rows,
            graphql_type=list[output],
        )

    finalize_django_types()
    return DjangoSchema(
        query=Query,
        types=types,
        config=strawberry_config(),
        error_policy={"enabled": False},
    )


def _rows(schema: DjangoSchema, where: JSONObject, label: str) -> JSONObject:
    return _post(
        schema,
        "query($where: JSON!) { rows(where: $where) { " + label + " } }",
        where,
    )


def _published_field(
    output: type[DjangoType],
    filterset: type[FilterSet],
    model: type[Model],
) -> object:
    argument = filter_input_type(filterset)

    def resolve(
        info: strawberry.Info[object, object],
        criteria: Annotated[
            object,
            strawberry.argument(name="filter", graphql_type=argument),
        ],
    ) -> QuerySet[Model]:
        return filterset.apply_sync(criteria, model._default_manager.all(), info)

    return strawberry.field(resolver=resolve, graphql_type=list[output])


def _ring(
    disabled: Collection[str] = (),
    fired: list[str] | None = None,
) -> dict[str, type[FilterSet]]:
    """The branch -> desk -> shelf -> branch cycle; each set named in ``disabled`` is ``flat=False``.

    The shelf set's ``check_branch_permission`` gate records into ``fired``.
    """

    class RingBranchFilter(FilterSet):
        desks = RelatedFilter(
            lambda: RingDeskFilter,
            field_name="circulation_desks",
            flat="branch" not in disabled,
        )

        class Meta:
            model = models.Branch
            fields = {"name": ["exact"], "city": ["exact"]}

    class RingDeskFilter(FilterSet):
        shelf = RelatedFilter(
            lambda: RingShelfFilter,
            field_name="shelf",
            flat="desk" not in disabled,
        )

        class Meta:
            model = models.CirculationDesk
            fields = {"name": ["exact"]}

    class RingShelfFilter(FilterSet):
        branch = RelatedFilter(
            lambda: RingBranchFilter,
            field_name="branch",
            flat="shelf" not in disabled,
        )

        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"], "topic": ["exact"]}

        def check_branch_permission(self, _request: object) -> None:
            if fired is not None:
                fired.append("branch")

    return {"branch": RingBranchFilter, "desk": RingDeskFilter, "shelf": RingShelfFilter}


def _ring_schema(first: str, disabled: Collection[str] = ()) -> DjangoSchema:
    sets = _ring(disabled)
    root_models = {"branch": models.Branch, "desk": models.CirculationDesk, "shelf": models.Shelf}
    outputs = {
        name: make_django_type(
            "Published" + name.title(),
            root_models[name],
            ("id",),
            node=False,
            meta_extra={"filterset_class": sets[name]},
        )
        for name in sorted(sets, key=lambda name: name != first)
    }
    branch, desk, shelf = outputs["branch"], outputs["desk"], outputs["shelf"]
    finalize_django_types()

    query = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {
                    "branches": list[branch],
                    "desks": list[desk],
                    "shelves": list[shelf],
                },
                "branches": _published_field(branch, sets["branch"], models.Branch),
                "desks": _published_field(desk, sets["desk"], models.CirculationDesk),
                "shelves": _published_field(shelf, sets["shelf"], models.Shelf),
            },
        ),
    )
    return DjangoSchema(query=query, config=strawberry_config())


@pytest.mark.django_db
@pytest.mark.parametrize("first", ["branch", "desk", "shelf"])
def test_a_cycle_publishes_its_complete_input_surface_in_each_type_registration_order(
    first: str,
) -> None:
    """Every root exposes the same finite cycle lap whichever model type registers first."""
    payload = _post(
        _ring_schema(first),
        """
        {
          branch: __type(name: "RingBranchFilterInputType") { inputFields { name } }
          desk: __type(name: "RingDeskFilterInputType") { inputFields { name } }
          shelf: __type(name: "RingShelfFilterInputType") { inputFields { name } }
        }
        """,
    )
    assert "errors" not in payload, payload
    data = json_object(payload["data"])
    expected = {
        "branch": {
            "name",
            "city",
            "desks",
            "desksName",
            "desksShelfCode",
            "desksShelfTopic",
            "desksShelfBranchName",
            "desksShelfBranchCity",
            "and",
            "or",
            "not",
        },
        "desk": {
            "name",
            "shelf",
            "shelfIsNull",
            "shelfCode",
            "shelfTopic",
            "shelfBranchName",
            "shelfBranchCity",
            "shelfBranchDesksName",
            "and",
            "or",
            "not",
        },
        "shelf": {
            "code",
            "topic",
            "branch",
            "branchIsNull",
            "branchName",
            "branchCity",
            "branchDesksName",
            "branchDesksShelfCode",
            "branchDesksShelfTopic",
            "and",
            "or",
            "not",
        },
    }
    assert {
        name: {json_object(field)["name"] for field in json_list(data[name], "inputFields")}
        for name in expected
    } == expected, payload


_RING_COMMON = {"and", "or", "not"}

# The published input of each ring set with one set's declaration ``flat=False``:
# the declaration's nested branch stays, and no path copies through it.
_FLAT_FALSE_RING_INPUTS = {
    "branch": {
        "branch": {"name", "city", "desks"},
        "desk": {
            "name",
            "shelf",
            "shelfIsNull",
            "shelfCode",
            "shelfTopic",
            "shelfBranchName",
            "shelfBranchCity",
        },
        "shelf": {
            "code",
            "topic",
            "branch",
            "branchIsNull",
            "branchName",
            "branchCity",
        },
    },
    "desk": {
        "branch": {
            "name",
            "city",
            "desks",
            "desksName",
        },
        "desk": {"name", "shelf", "shelfIsNull"},
        "shelf": {
            "code",
            "topic",
            "branch",
            "branchIsNull",
            "branchName",
            "branchCity",
            "branchDesksName",
        },
    },
    "shelf": {
        "branch": {
            "name",
            "city",
            "desks",
            "desksName",
            "desksShelfCode",
            "desksShelfTopic",
        },
        "desk": {
            "name",
            "shelf",
            "shelfIsNull",
            "shelfCode",
            "shelfTopic",
        },
        "shelf": {
            "code",
            "topic",
            "branch",
            "branchIsNull",
        },
    },
}


@pytest.mark.django_db
@pytest.mark.parametrize("disabled", sorted(_FLAT_FALSE_RING_INPUTS))
@pytest.mark.parametrize("first", ["branch", "desk", "shelf"])
def test_a_flat_false_ring_edge_publishes_no_copy_in_each_type_registration_order(
    first: str,
    disabled: str,
) -> None:
    """Disabling one ring declaration withdraws every flat key through it, whichever type registers first."""
    payload = _post(
        _ring_schema(first, (disabled,)),
        """
        {
          branch: __type(name: "RingBranchFilterInputType") { inputFields { name } }
          desk: __type(name: "RingDeskFilterInputType") { inputFields { name } }
          shelf: __type(name: "RingShelfFilterInputType") { inputFields { name } }
        }
        """,
    )
    assert "errors" not in payload, payload
    data = json_object(payload["data"])
    expected = {
        name: names | _RING_COMMON for name, names in _FLAT_FALSE_RING_INPUTS[disabled].items()
    }
    assert {
        name: {json_object(field)["name"] for field in json_list(data[name], "inputFields")}
        for name in expected
    } == expected, payload


def _hide_kyiv(
    _cls: type[DjangoType],
    queryset: QuerySet[models.Branch],
    _info: object,
    **_kwargs: object,
) -> QuerySet[models.Branch]:
    return queryset.exclude(city="Kyiv")


async def _hide_kyiv_async(
    _cls: type[DjangoType],
    queryset: QuerySet[models.Branch],
    _info: object,
    **_kwargs: object,
) -> QuerySet[models.Branch]:
    return queryset.exclude(city="Kyiv")


def _gated_ring_schema(
    transport: str,
    disabled: Collection[str],
    fired: list[str],
) -> DjangoSchema:
    """The ring's shelf set over a JSON argument; the branch type hides Kyiv (async-only on async)."""
    sets = _ring(disabled, fired)
    shelf_set = sets["shelf"]
    hook = _hide_kyiv_async if transport == "async" else _hide_kyiv
    branch = make_django_type(
        "GatedRingBranch",
        models.Branch,
        ("name",),
        node=False,
        namespace_extra={"get_queryset": classmethod(hook)},
    )
    desk = make_django_type("GatedRingDesk", models.CirculationDesk, ("name",), node=False)
    shelf = make_django_type("GatedRingShelf", models.Shelf, ("code",), node=False)
    finalize_django_types()

    def resolve_sync(info: strawberry.Info[object, object], where: JSON) -> QuerySet[Model]:
        return shelf_set.apply_sync(where, models.Shelf.objects.order_by("code"), info)

    async def resolve_async(info: strawberry.Info[object, object], where: JSON) -> list[Model]:
        rows = await shelf_set.apply_async(where, models.Shelf.objects.order_by("code"), info)
        return [row async for row in rows]

    resolver = resolve_async if transport == "async" else resolve_sync

    @strawberry.type
    class Query:
        rows: object = strawberry.field(resolver=resolver, graphql_type=list[shelf])

    return DjangoSchema(query=Query, types=[branch, desk], config=strawberry_config())


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("disabled", [(), ("shelf",)], ids=["enabled", "flat-false"])
@pytest.mark.parametrize(
    ("name", "codes"),
    [("North", ["N-1"]), ("East", [])],
    ids=["visible-branch", "hidden-branch"],
)
def test_a_nested_branch_across_a_flat_false_declaration_keeps_visibility_and_gates(
    name: str,
    codes: list[str],
    disabled: tuple[str, ...],
    transport: str,
) -> None:
    """A ``flat=False`` declaration's nested branch reads its target's visibility and fires its gate.

    The branch type hides the Kyiv branch (through an async-only hook on the async
    transport), so the East shelf never matches; the shelf set's
    ``check_branch_permission`` fires once, enabled or disabled.
    """
    north = models.Branch.objects.create(name="North", city="Oslo")
    east = models.Branch.objects.create(name="East", city="Kyiv")
    models.Shelf.objects.create(branch=north, code="N-1", topic="maps")
    models.Shelf.objects.create(branch=east, code="E-1", topic="art")
    fired: list[str] = []
    schema = _gated_ring_schema(transport, disabled, fired)
    payload = _post(
        schema,
        "query($where: JSON!) { rows(where: $where) { code } }",
        {"branch": {"name": name}},
        transport=transport,
    )
    assert payload == {"data": {"rows": [{"code": code} for code in codes]}}, payload
    assert fired == ["branch"]


def _cycle_override(shape: str, *, customize: bool) -> type[FilterSet]:
    resolved: dict[str, type[FilterSet]] = {}

    class CycleBranchFilter(FilterSet):
        shelves = RelatedFilter(lambda: resolved["shelf"], field_name="shelves")

        class Meta:
            model = models.Branch
            fields = {"name": ["exact"]}

    class CycleShelfFilter(FilterSet):
        branch = RelatedFilter(CycleBranchFilter, field_name="branch")

        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"]}

        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            table = OrderedDict(super().get_filters())
            if shape == "rename":
                return OrderedDict(
                    ("kode" if key == "code" else key, f) for key, f in table.items()
                )
            table["extra"] = CharFilter(field_name="topic", lookup_expr="icontains")
            return table

    shelf: type[FilterSet] = CycleShelfFilter
    if customize:

        class CustomizedCycleShelfFilter(CycleShelfFilter):
            def __init__(
                self,
                data: Mapping[str, object] | None = None,
                queryset: QuerySet[Model] | None = None,
                *,
                request: HttpRequest | None = None,
                prefix: str | None = None,
            ) -> None:
                super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)

        shelf = CustomizedCycleShelfFilter
    resolved["shelf"] = shelf
    return CycleBranchFilter


@pytest.mark.django_db
@pytest.mark.parametrize("shape", ["rename", "add-in-place"])
@pytest.mark.parametrize("customize", [False, True], ids=["expanded", "projected"])
@pytest.mark.parametrize("spelling", ["flat", "nested"])
def test_a_cyclic_override_keeps_its_renamed_or_added_filter_on_flat_and_nested_requests(
    shape: str,
    spelling: str,
    *,
    customize: bool,
) -> None:
    """A cyclic child's public override contributes its actual key on both consumer input paths."""
    first = models.Branch.objects.create(name="B1")
    second = models.Branch.objects.create(name="B2")
    models.Shelf.objects.create(branch=first, code="S1", topic="alpha")
    models.Shelf.objects.create(branch=second, code="S2", topic="beta")
    parent = _cycle_override(shape, customize=customize)
    schema = _raw_schema(parent, models.Branch, "name", [(models.Shelf, ("code",))])
    key, value = ("kode", "S1") if shape == "rename" else ("extra", "alp")
    where: JSONObject = (
        {f"shelves__{key}": value} if spelling == "flat" else {"shelves": {"some": {key: value}}}
    )
    assert _rows(schema, where, "name") == {
        "data": {"rows": [{"name": "B1"}]},
    }


@pytest.mark.django_db
def test_a_prefixed_consumer_form_filters_its_two_hop_flat_copy() -> None:
    """The consumer's prefix applies to the named desk-to-shelf copy on the actual bound form."""
    north = models.Branch.objects.create(name="North", city="Oslo")
    south = models.Branch.objects.create(name="South", city="Rome")
    northern = models.Shelf.objects.create(branch=north, code="N-1", topic="maps")
    southern = models.Shelf.objects.create(branch=south, code="S-1", topic="law")
    models.CirculationDesk.objects.create(branch=north, shelf=northern, name="Front")
    models.CirculationDesk.objects.create(branch=south, shelf=southern, name="Back")
    branch = _ring()["branch"]

    class PrefixedBranchFilter(branch):
        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            del prefix
            super().__init__(data=data, queryset=queryset, request=request, prefix="p")

    schema = _raw_schema(
        PrefixedBranchFilter,
        models.Branch,
        "name",
        [(models.CirculationDesk, ("name",)), (models.Shelf, ("code",))],
    )
    assert _rows(schema, {"desks__shelf__code": "S-1"}, "name") == {
        "data": {"rows": [{"name": "South"}]},
    }


def _edited_issue_parent(edit: str) -> type[FilterSet]:
    class EditedIssueFilter(FilterSet):
        open_only = BooleanFilter(field_name="embargoed")
        title_required = CharFilter(field_name="title")

        class Meta:
            model = models.Issue
            fields = {"title": ["exact"]}

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)
            if edit == "required":
                self.filters["title_required"].extra["required"] = True
            else:
                self.filters["open_only"].extra["widget"] = forms.CheckboxInput

    class EditedPeriodicalFilter(FilterSet):
        issues = RelatedFilter(EditedIssueFilter, field_name="issues")

        class Meta:
            model = models.Periodical
            fields = {"name": ["exact"]}

    return EditedPeriodicalFilter


def _periodical_rows() -> None:
    closed = models.Periodical.objects.create(name="Closed Review")
    models.Issue.objects.create(periodical=closed, number=1, title="A", embargoed=True)
    open_ = models.Periodical.objects.create(name="Open Review")
    models.Issue.objects.create(periodical=open_, number=1, title="B", embargoed=False)


@pytest.mark.django_db
@pytest.mark.parametrize("edit", ["required", "checkbox"])
@pytest.mark.parametrize(
    ("named", "names"),
    [(False, ["Closed Review", "Open Review"]), (True, ["Open Review"])],
    ids=["unnamed", "named"],
)
def test_a_children_constructor_field_edit_affects_only_its_named_flat_copy(
    edit: str,
    names: list[str],
    *,
    named: bool,
) -> None:
    """Required and checkbox edits keep omitted copies inert and clean the named copy's real value."""
    _periodical_rows()
    where: JSONObject = {}
    if named:
        where = (
            {"issues__title_required": "B"} if edit == "required" else {"issues__open_only": ""}
        )
    schema = _raw_schema(
        _edited_issue_parent(edit),
        models.Periodical,
        "name",
        [(models.Issue, ("title",))],
    )
    assert _rows(schema, where, "name") == {
        "data": {"rows": [{"name": name} for name in names]},
    }


@pytest.mark.django_db
def test_a_named_child_constructor_required_field_refuses_an_empty_string() -> None:
    """A required flag authored by the child constructor reaches the actual projected form field."""
    _periodical_rows()
    schema = _raw_schema(
        _edited_issue_parent("required"),
        models.Periodical,
        "name",
        [(models.Issue, ("title",))],
    )
    payload = _rows(schema, {"issues__title_required": ""}, "name")
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": "Invalid filter input",
                "locations": [{"line": 1, "column": 24}],
                "path": ["rows"],
                "extensions": {
                    "code": "FILTER_INVALID",
                    "errors": {
                        "issues__title_required": [
                            {"message": "This field is required.", "code": "required"},
                        ],
                    },
                },
            },
        ],
    }, payload


def _shelf_filter_without_code(how: str) -> type[FilterSet]:
    """A filter set over ``Shelf`` whose constructor takes the ``code`` filter off the request."""

    class RestrictedShelfFilter(FilterSet):
        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"], "topic": ["exact"]}

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)
            if how == "deleted":
                del self.filters["code"]
            else:
                self.filters = OrderedDict(
                    (name, kept) for name, kept in self.filters.items() if name != "code"
                )

    class RestrictedBranchFilter(FilterSet):
        shelves = RelatedFilter(RestrictedShelfFilter, field_name="shelves")

        class Meta:
            model = models.Branch
            fields = {"name": ["exact"]}

    return RestrictedBranchFilter


@pytest.mark.django_db
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("how", ["deleted", "reassigned"])
@pytest.mark.parametrize(
    ("where", "key"),
    [
        ('{ shelves: { some: { code: { exact: "S-1" } } } }', "shelves__some__code"),
        ('{ not: { shelves: { some: { code: { exact: "S-1" } } } } }', "not__shelves__some__code"),
        ('{ shelvesCode: { exact: "S-1" } }', "shelves__code"),
    ],
    ids=["nested", "negated", "flat"],
)
def test_a_request_naming_a_filter_the_constructor_removed_is_refused(
    where: str,
    key: str,
    how: str,
    transport: str,
) -> None:
    """Dropped instead, it would answer the rows it was sent to leave out."""
    payload = _post(_restricted_schema(how), _branches_where(where), transport=transport)

    assert payload["data"] is None
    extensions = json_object(json_at(payload, "errors", 0, "extensions"))
    assert extensions["code"] == "FILTER_INVALID"
    assert extensions["errors"] == {
        key: [{"message": "This filter is not available.", "code": "invalid"}],
    }


@pytest.mark.django_db
@pytest.mark.parametrize(
    "where",
    ['{ shelves: { some: { topic: { exact: "Maps" } } } }', '{ shelvesTopic: { exact: "Maps" } }'],
    ids=["nested", "flat"],
)
def test_a_request_naming_another_filter_of_that_set_is_served(where: str) -> None:
    """The constructor's removal costs only the requests that name the removed filter."""
    for name, topic in (("North", "Maps"), ("South", "Fiction")):
        branch = models.Branch.objects.create(name=name)
        models.Shelf.objects.create(branch=branch, code=f"{name}-1", topic=topic)

    payload = _post(_restricted_schema("deleted"), _branches_where(where))

    assert payload == {"data": {"branches": {"edges": [{"node": {"name": "North"}}]}}}


def _branches_where(where: str) -> str:
    return f"{{ branches(filter: {where}) {{ edges {{ node {{ name }} }} }} }}"


def _restricted_schema(how: str) -> DjangoSchema:
    _ = make_django_type("RestrictedShelf", models.Shelf, ("id", "code"))
    branch_type = make_django_type(
        "RestrictedBranch",
        models.Branch,
        ("id", "name"),
        meta_extra={"filterset_class": _shelf_filter_without_code(how)},
    )
    query = _root(_connection("branches", branch_type))
    finalize_django_types()
    return DjangoSchema(query=query, config=strawberry_config(), error_policy={"enabled": False})


def _all_values_parent() -> type[FilterSet]:
    class TitlesIssueFilter(FilterSet):
        any_title = AllValuesFilter(field_name="title")

        class Meta:
            model = models.Issue
            fields = {"number": ["exact"]}

    class TitlesPeriodicalFilter(FilterSet):
        issues = RelatedFilter(TitlesIssueFilter, field_name="issues")
        title_available = CharFilter(method="filter_title_available")

        class Meta:
            model = models.Periodical
            fields = {"name": ["exact"]}

        def filter_title_available(
            self,
            queryset: QuerySet[models.Periodical],
            _name: str,
            value: str,
        ) -> QuerySet[models.Periodical]:
            field = self.filters["issues__any_title"].field
            assert isinstance(field, forms.ChoiceField)
            return (
                queryset.filter(issues__title=value)
                if field.valid_value(value)
                else queryset.none()
            )

    return TitlesPeriodicalFilter


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("title", "rows"),
    [("A", [{"name": "Review"}]), ("missing", [])],
    ids=["available", "unavailable"],
)
def test_a_consumer_can_read_choices_from_a_deferred_all_values_copy(
    title: str,
    rows: list[JSONObject],
) -> None:
    """A public filters read binds the late copy to its parent model before its real choices query."""
    review = models.Periodical.objects.create(name="Review")
    models.Issue.objects.create(periodical=review, number=1, title="B", embargoed=False)
    models.Issue.objects.create(periodical=review, number=2, title="A", embargoed=False)
    schema = _raw_schema(
        _all_values_parent(),
        models.Periodical,
        "name",
        [(models.Issue, ("title",))],
    )
    assert _rows(schema, {"title_available": title}, "name") == {
        "data": {"rows": rows},
    }


_GRAPHQL_NAMES = {
    "is_private": "isPrivate",
    "created_date": "createdDate",
    "updated_date": "updatedDate",
}
_GRAPHQL_LOOKUPS = {
    "exact": "exact",
    "icontains": "iContains",
    "istartswith": "iStartsWith",
    "iendswith": "iEndsWith",
}


def _unordered_declaration(row: str) -> tuple[dict[str, object], list[tuple[str, list[str]]]]:
    if row == "lookup-set":
        lookups = scrambled(set, tuple(_GRAPHQL_LOOKUPS))
        return {"fields": {"name": lookups, "description": ["exact"]}}, [
            ("name", canonical_order(lookups)),
            ("description", ["exact"]),
        ]
    kind = frozenset if row.endswith("frozenset") else set
    names = scrambled(kind, CATEGORY_COLUMNS)
    key = "filter_fields" if row.startswith("filter-fields") else "fields"
    meta: dict[str, object] = {key: names}
    kept = canonical_order(names)
    if row == "exclude":
        meta["exclude"] = {"updated_date"}
        kept.remove("updated_date")
    return meta, [(name, ["exact"]) for name in kept]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "row",
    [
        "fields-set",
        "fields-frozenset",
        "filter-fields-set",
        "filter-fields-frozenset",
        "exclude",
        "lookup-set",
    ],
)
def test_unordered_meta_declarations_publish_canonical_field_and_lookup_order(row: str) -> None:
    """The actual input type orders sets canonically while preserving the ordered neighbor in a dict."""
    services.seed_data(0)
    declared, expected = _unordered_declaration(row)
    filterset = type(
        "PublishedCanonicalFilter",
        (FilterSet,),
        {"Meta": type("Meta", (), {"model": Category, **declared})},
    )
    output = make_django_type(
        "CanonicalCategory",
        Category,
        ("name",),
        node=False,
        meta_extra={"filterset_class": filterset},
    )
    finalize_django_types()

    query = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"categories": list[output]},
                "categories": _published_field(output, filterset, Category),
            },
        ),
    )
    schema = DjangoSchema(query=query, config=strawberry_config())
    payload = _post(
        schema,
        """
        {
          __type(name: "PublishedCanonicalFilterInputType") {
            inputFields {
              name
              type { name ofType { name } }
            }
          }
        }
        """,
    )
    assert "errors" not in payload, payload
    fields = [json_object(field) for field in json_list(payload, "data", "__type", "inputFields")]
    actual = [field for field in fields if field["name"] not in ("and", "or", "not")]
    assert [field["name"] for field in actual] == [
        _GRAPHQL_NAMES.get(name, name) for name, _ in expected
    ], payload
    named_types = [json_object(field["type"]) for field in actual]
    type_names = [
        str(type_["name"] or json_object(type_["ofType"])["name"]) for type_ in named_types
    ]
    document = (
        "{ "
        + " ".join(
            f'field{index}: __type(name: "{name}") {{ inputFields {{ name }} }}'
            for index, name in enumerate(type_names)
        )
        + " }"
    )
    lookups = _post(schema, document)
    assert "errors" not in lookups, lookups
    assert [
        [
            json_object(field)["name"]
            for field in json_list(lookups, "data", f"field{index}", "inputFields")
        ]
        for index in range(len(expected))
    ] == [[_GRAPHQL_LOOKUPS[lookup] for lookup in lookups] for _, lookups in expected], lookups


def _connection(name: str, node: type[DjangoType]) -> dict[str, tuple[object, object]]:
    """One connection root field over ``node``, as an ``(annotation, field)`` pair."""
    return {name: (DjangoConnection[node], DjangoConnectionField(node))}


def _root(fields: Mapping[str, tuple[object, object]], name: str = "Query") -> type:
    """A Strawberry root built from ``(annotation, field)`` pairs."""
    return strawberry.type(
        type(
            name,
            (),
            {
                "__annotations__": {key: pair[0] for key, pair in fields.items()},
                **{key: pair[1] for key, pair in fields.items()},
            },
        ),
    )


@pytest.mark.django_db
@pytest.mark.parametrize("schema_class", [strawberry.Schema, DjangoSchema])
def test_two_bags_of_one_name_and_one_lookup_set_in_any_order_share_one_type(
    schema_class: type[strawberry.Schema],
) -> None:
    """Bags whose lookups match in another declaration order are one input type.

    ``BookFilter`` + ``shelf__code`` and ``BookFilterShelf`` + ``code`` both mint
    ``BookFilterShelfCodeFilterInputType`` with the same two lookups declared in
    opposite orders, so one schema serves both members through one type and a
    document filtering through each member runs.
    """
    branch = models.Branch.objects.create(name="Central", city="Boston")
    near = models.Shelf.objects.create(code="x", topic="Near", branch=branch)
    far = models.Shelf.objects.create(code="y", topic="Far", branch=branch)
    models.Book.objects.create(title="Kindred", shelf=near)
    models.Book.objects.create(title="Dune", shelf=far)

    class BookFilter(FilterSet):
        class Meta:
            model = models.Book
            fields = {"shelf__code": ["exact", "icontains"]}

    class BookFilterShelf(FilterSet):
        class Meta:
            model = models.Shelf
            fields = {"code": ["icontains", "exact"]}

    books = make_django_type(
        "BookNode",
        models.Book,
        ("id", "title"),
        meta_extra={"filterset_class": BookFilter},
    )
    shelves = make_django_type(
        "ShelfNode",
        models.Shelf,
        ("id", "code"),
        meta_extra={"filterset_class": BookFilterShelf},
    )
    finalize_django_types()
    query = _root({**_connection("books", books), **_connection("shelves", shelves)})
    schema = schema_class(query=query, config=strawberry_config())

    payload = _post(
        schema,
        """
        {
          bag: __type(name: "BookFilterShelfCodeFilterInputType") { inputFields { name } }
          books(filter: {shelfCode: {iContains: "x"}}) { edges { node { title } } }
          shelves(filter: {code: {exact: "x", iContains: "x"}}) { edges { node { code } } }
        }
        """,
    )

    assert "errors" not in payload, payload
    data = json_object(payload["data"])
    assert sorted(json_str(field, "name") for field in json_list(data, "bag", "inputFields")) == [
        "exact",
        "iContains",
    ]
    assert json_at(data, "books") == {"edges": [{"node": {"title": "Kindred"}}]}
    assert json_at(data, "shelves") == {"edges": [{"node": {"code": "x"}}]}


@dataclass
class _ClashSide:
    """One declaration's half of a generated input-name clash: its roots and a probe.

    ``query`` maps a root field name to its ``(annotation, field)`` pair;
    ``mutation`` maps a root mutation name to its field; ``operation`` is a
    document only this side's schema serves, or ``__typename`` for a side of
    writes, which a plain ``strawberry.Schema`` refuses to run.
    """

    query: dict[str, tuple[object, object]]
    mutation: dict[str, object] = field(default_factory=dict[str, object])
    operation: str = "{ __typename }"


def _set_member_split() -> tuple[_ClashSide, _ClashSide]:
    """``BookFilter`` + ``set_code`` and ``BookFilterSet`` + ``code`` spell one bag name."""

    class BookFilter(FilterSet):
        set_code = CharFilter(field_name="name")

        class Meta:
            model = models.Branch
            fields = []

    class BookFilterSet(FilterSet):
        code = RangeFilter(field_name="topic")

        class Meta:
            model = models.Shelf
            fields = []

    branches = make_django_type(
        "BranchNode",
        models.Branch,
        ("id", "name"),
        meta_extra={"filterset_class": BookFilter},
    )
    shelves = make_django_type(
        "ShelfNode",
        models.Shelf,
        ("id", "code"),
        meta_extra={"filterset_class": BookFilterSet},
    )
    return (
        _ClashSide(
            _connection("branches", branches),
            operation='{ branches(filter: {setCode: {exact: "x"}}) { edges { node { id } } } }',
        ),
        _ClashSide(
            _connection("shelves", shelves),
            operation=(
                '{ shelves(filter: {code: {exact: {start: "a", end: "b"}}}) '
                "{ edges { node { id } } } }"
            ),
        ),
    )


def _range_split() -> tuple[_ClashSide, _ClashSide]:
    """``BookFilter`` + ``set_code`` and ``BookFilterSet`` + ``code`` bags embed two ranges.

    One bag takes ``IntRangeInput`` and the other ``StrRangeInput``, so the two bags under
    one name differ in shape.
    """

    class BookFilter(FilterSet):
        set_code = RangeFilter(field_name="id")

        class Meta:
            model = models.Branch
            fields = []

    class BookFilterSet(FilterSet):
        code = RangeFilter(field_name="code")

        class Meta:
            model = models.Shelf
            fields = []

    branches = make_django_type(
        "BranchNode",
        models.Branch,
        ("id", "name"),
        meta_extra={"filterset_class": BookFilter},
    )
    shelves = make_django_type(
        "ShelfNode",
        models.Shelf,
        ("id", "code"),
        meta_extra={"filterset_class": BookFilterSet},
    )
    return (
        _ClashSide(_connection("branches", branches)),
        _ClashSide(_connection("shelves", shelves)),
    )


def _root_and_bag() -> tuple[_ClashSide, _ClashSide]:
    """FilterSet ``BookFilterSetFilter``'s root and ``BookFilter.set``'s bag share a name."""

    class BookFilter(FilterSet):
        set = CharFilter(field_name="name")

        class Meta:
            model = models.Branch
            fields = []

    class BookFilterSetFilter(FilterSet):
        code = CharFilter(field_name="code")

        class Meta:
            model = models.Shelf
            fields = []

    branches = make_django_type(
        "BranchNode",
        models.Branch,
        ("id", "name"),
        meta_extra={"filterset_class": BookFilter},
    )
    shelves = make_django_type(
        "ShelfNode",
        models.Shelf,
        ("id", "code"),
        meta_extra={"filterset_class": BookFilterSetFilter},
    )
    return (
        _ClashSide(
            _connection("branches", branches),
            operation='{ branches(filter: {set: {exact: "x"}}) { edges { node { id } } } }',
        ),
        _ClashSide(
            _connection("shelves", shelves),
            operation='{ shelves(filter: {code: {exact: "x"}}) { edges { node { id } } } }',
        ),
    )


def _filter_and_order_root() -> tuple[_ClashSide, _ClashSide]:
    """A FilterSet and an OrderSet both named ``Foo`` both mint ``FooInputType``."""

    class Foo(FilterSet):
        name = CharFilter(field_name="name")

        class Meta:
            model = models.Branch
            fields = []

    # The order side's class is declared under the very name the filter side's holds.
    foo_order = type(
        "Foo",
        (OrderSet,),
        {
            "__module__": Foo.__module__,
            "__qualname__": Foo.__qualname__,
            "Meta": type("Meta", (), {"model": models.Shelf, "fields": ["code"]}),
        },
    )
    branches = make_django_type(
        "BranchNode",
        models.Branch,
        ("id", "name"),
        meta_extra={"filterset_class": Foo},
    )
    shelves = make_django_type(
        "ShelfNode",
        models.Shelf,
        ("id", "code"),
        meta_extra={"orderset_class": foo_order},
    )
    return (
        _ClashSide(
            _connection("branches", branches),
            operation='{ branches(filter: {name: {exact: "x"}}) { edges { node { id } } } }',
        ),
        _ClashSide(
            _connection("shelves", shelves),
            operation="{ shelves(orderBy: {code: ASC}) { edges { node { id } } } }",
        ),
    )


def _model_input_mutation() -> dict[str, object]:
    """A ``DjangoMutation`` creating a ``Shelf`` from ``code`` and ``topic``."""

    class CreateShelfFromCodeAndTopic(DjangoMutation):
        class Meta:
            model = models.Shelf
            operation = "create"
            fields = ("code", "topic")
            permission_classes = []

    return {"create_shelf": DjangoMutationField(CreateShelfFromCodeAndTopic)}


def _write_roots() -> dict[str, tuple[object, object]]:
    """Declare the primary types the write flavors resolve, and a query root over them."""
    shelves = make_django_type("ShelfNode", models.Shelf, ("id", "code", "topic"))
    make_django_type("BranchNode", models.Branch, ("id", "name", "city"))
    return _connection("shelves", shelves)


def _model_and_form_input() -> tuple[_ClashSide, _ClashSide]:
    """A model input narrowed to ``(code, topic)`` and a ``ModelForm`` named ``ShelfCodeTopic``."""
    query = _write_roots()

    class ShelfCodeTopic(forms.ModelForm[models.Branch]):
        class Meta:
            model = models.Branch
            fields = ("name", "city")

    class CreateBranchViaForm(DjangoModelFormMutation):
        class Meta:
            form_class = ShelfCodeTopic
            operation = "create"
            permission_classes = []

    return (
        _ClashSide(query, _model_input_mutation()),
        _ClashSide(query, {"create_branch": DjangoMutationField(CreateBranchViaForm)}),
    )


def _model_and_serializer_input() -> tuple[_ClashSide, _ClashSide]:
    """A model input narrowed to ``(code, topic)`` and a serializer named ``ShelfCodeTopic``."""
    query = _write_roots()

    class ShelfCodeTopic(ModelSerializerBase[models.Branch]):
        class Meta:
            model = models.Branch
            fields = ("name", "city")

    class CreateBranchViaSerializer(SerializerMutation):
        class Meta:
            serializer_class = ShelfCodeTopic
            operation = "create"
            permission_classes = []

    return (
        _ClashSide(query, _model_input_mutation()),
        _ClashSide(query, {"create_branch": DjangoMutationField(CreateBranchViaSerializer)}),
    )


def _clash_schema(side: _ClashSide, schema_class: type[strawberry.Schema]) -> strawberry.Schema:
    """A schema serving ``side`` alone, with a mutation root when the side declares one."""
    mutation = (
        strawberry.type(type("Mutation", (), dict(side.mutation))) if side.mutation else None
    )
    return schema_class(query=_root(side.query), mutation=mutation, config=strawberry_config())


def _type_shape(side: str, name: str) -> JSONObject:
    """Introspect ``name``'s input fields on one clash mount."""
    with override_settings(ROOT_URLCONF=__name__):
        data = assert_graphql_success(
            '{ __type(name: "%s") { inputFields { name type { kind name ofType { name } } } } }'
            % name,
            url=f"/graphql-clash/{side}/",
        )
    return json_object(data, "__type")


@pytest.fixture
def range_clash_mounts(
    schema_class: type[strawberry.Schema],
    private_registry: None,
) -> Iterator[None]:
    """Serve both colliding operator bags in separate schemas in the same process."""
    del private_registry
    first, second = _range_split()
    finalize_django_types()
    with (
        _PAIR["first"].serving(_clash_schema(first, schema_class)),
        _PAIR["second"].serving(_clash_schema(second, schema_class)),
    ):
        yield


def _assert_range_clash_axis(side: str, axis: str) -> None:
    """The shared bag name resolves to the exact range input on this mount."""
    shape = _type_shape(side, "BookFilterSetCodeFilterInputType")
    assert shape == {
        "inputFields": [
            {"name": "exact", "type": {"kind": "INPUT_OBJECT", "name": axis, "ofType": None}},
        ],
    }, shape


@pytest.mark.django_db
@pytest.mark.usefixtures("range_clash_mounts")
@pytest.mark.parametrize(
    "schema_class",
    [strawberry.Schema, DjangoSchema],
    ids=["strawberry", "django"],
)
def test_split_range_bag_filters_branch_rows_by_its_integer_axis() -> None:
    """The first schema exposes the Int range and selects only the branch in that span."""
    branch = models.Branch.objects.create(name="Central", city="Boston")
    models.Branch.objects.create(name="North", city="Boston")
    _assert_range_clash_axis("first", "IntRangeInput")

    assert_graphql_data(
        "query ($key: Int!) { branches(filter: {setCode: {exact: {start: $key, end: $key}}}) "
        "{ edges { node { name } } } }",
        {"branches": {"edges": [{"node": {"name": "Central"}}]}},
        url="/graphql-clash/first/",
        variables={"key": branch.pk},
    )


@pytest.mark.django_db
@pytest.mark.usefixtures("range_clash_mounts")
@pytest.mark.parametrize(
    "schema_class",
    [strawberry.Schema, DjangoSchema],
    ids=["strawberry", "django"],
)
def test_split_range_bag_filters_shelf_rows_by_its_string_axis() -> None:
    """The second schema exposes the String range and selects only the shelf in that span."""
    branch = models.Branch.objects.create(name="Central", city="Boston")
    models.Shelf.objects.create(branch=branch, code="A-1")
    models.Shelf.objects.create(branch=branch, code="Z-1")
    _assert_range_clash_axis("second", "StrRangeInput")

    assert_graphql_data(
        '{ shelves(filter: {code: {exact: {start: "A", end: "B"}}}) { edges { node { code } } } }',
        {"shelves": {"edges": [{"node": {"code": "A-1"}}]}},
        url="/graphql-clash/second/",
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("build", "name"),
    [
        pytest.param(
            _set_member_split,
            "BookFilterSetCodeFilterInputType",
            id="set-member-split",
        ),
        pytest.param(_root_and_bag, "BookFilterSetFilterInputType", id="root-and-bag"),
        pytest.param(_filter_and_order_root, "FooInputType", id="filter-and-order-root"),
        pytest.param(_model_and_form_input, "ShelfCodeTopicInput", id="model-and-form-input"),
        pytest.param(
            _model_and_serializer_input,
            "ShelfCodeTopicInput",
            id="model-and-serializer-input",
        ),
    ],
)
@pytest.mark.parametrize("schema_class", [strawberry.Schema, DjangoSchema])
def test_a_generated_name_clash_split_across_two_schemas_builds_and_executes(
    build: Callable[[], tuple[_ClashSide, _ClashSide]],
    name: str,
    schema_class: type[strawberry.Schema],
) -> None:
    """Two generated inputs of one name and different fields each serve a schema of their own.

    The clash is per schema: one process builds each declaration into its own
    schema, mounted side by side, and each mount publishes its own declaration's
    fields under the shared name and answers its own operation.
    """
    first, second = build()
    finalize_django_types()
    _PAIR["first"].schema = _clash_schema(first, schema_class)
    _PAIR["second"].schema = _clash_schema(second, schema_class)
    try:
        shapes = [_type_shape(side, name) for side in ("first", "second")]
        assert all(shapes), shapes
        assert shapes[0] != shapes[1], shapes
        with override_settings(ROOT_URLCONF=__name__):
            assert_graphql_success(first.operation, url="/graphql-clash/first/")
            assert_graphql_success(second.operation, url="/graphql-clash/second/")
    finally:
        _PAIR["first"].schema = None
        _PAIR["second"].schema = None


def _is_staff(request: HttpRequest | None) -> bool:
    return request is not None and read_attr(request.user, "is_staff") is True


def _edited_schema(
    edit: Callable[[FilterSet], object],
    *,
    on: str,
    branch_attrs: Mapping[str, object] | None = None,
) -> DjangoSchema:
    """Serve shelves whose own filter set, or their branch's (``on``), runs ``edit`` when built."""

    class _Edited(FilterSet):
        def for_staff(
            self,
            queryset: QuerySet[Model],
            _name: str,
            value: str,
        ) -> QuerySet[Model]:
            """The branches of a city, for staff alone."""
            return queryset.filter(city=value) if _is_staff(self.request) else queryset.none()

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)
            if type(self).__name__ == on:
                _ = edit(self)

    class EditedBranchFilter(_Edited):
        class Meta:
            model = models.Branch
            fields = {"name": ["exact"]}

    class EditedBookFilter(_Edited):
        class Meta:
            model = models.Book
            fields = {"title": ["exact"]}

    class EditedShelfFilter(_Edited):
        branch = RelatedFilter(EditedBranchFilter, field_name="branch")
        books = RelatedFilter(EditedBookFilter, field_name="books")

        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"]}

    _ = make_django_type(
        "EditedBranch",
        models.Branch,
        ("id", "name"),
        namespace_extra=branch_attrs,
    )
    _ = make_django_type("EditedBook", models.Book, ("id", "title"))
    shelf_type = make_django_type(
        "EditedShelf",
        models.Shelf,
        ("id", "code"),
        meta_extra={"filterset_class": EditedShelfFilter},
    )
    query = _root(_connection("shelves", shelf_type))
    finalize_django_types()
    return DjangoSchema(query=query, config=strawberry_config(), error_policy={"enabled": False})


def _drop_relations(own: FilterSet) -> None:
    del own.filters["branch"], own.filters["books"]


def _shelves_where(where: str, variables: str = "") -> str:
    return f"query{variables} {{ shelves(filter: {where}) {{ edges {{ node {{ code }} }} }} }}"


def _shelf_codes(payload: JSONObject) -> list[str]:
    edges = json_list(payload, "data", "shelves", "edges")
    return [json_str(edge, "node", "code") for edge in edges]


@pytest.mark.django_db
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("where", "key"),
    [
        ('{ branch: { name: { exact: "North" } } }', "branch"),
        ('{ not: { branch: { name: { exact: "North" } } } }', "not__branch"),
        ("{ branchIsNull: false }", "branch"),
        ("{ branch: { name: { exact: null } }, branchIsNull: false }", "branch"),
        ("{ books: { some: {} } }", "books"),
        ("{ books: { none: { title: { exact: null } } } }", "books"),
    ],
    ids=[
        "branch",
        "negated",
        "null-test",
        "null-test-beside-no-test",
        "some",
        "none",
    ],
)
def test_a_request_testing_a_related_filter_the_constructor_removed_is_refused(
    where: str,
    key: str,
    transport: str,
) -> None:
    """The removed declaration answers no branch, no null test and no quantifier."""
    schema = _edited_schema(_drop_relations, on="EditedShelfFilter")

    payload = _post(schema, _shelves_where(where), transport=transport)

    assert payload["data"] is None
    extensions = json_object(json_at(payload, "errors", 0, "extensions"))
    assert extensions == {
        "code": "FILTER_INVALID",
        "errors": {key: [{"message": "This filter is not available.", "code": "invalid"}]},
    }


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("beside", "variables"),
    [
        ("", ""),
        (", branch: {}", ""),
        (", branch: { name: {} }", ""),
        (", branch: { name: { exact: null } }", ""),
        (", branch: { name: { exact: $name } }", "($name: String)"),
        (", not: { branch: { name: { exact: null } } }", ""),
        (", books: {}", ""),
    ],
    ids=[
        "another-filter",
        "empty-branch",
        "empty-bag",
        "null-lookup",
        "unset-variable",
        "negated-null-lookup",
        "empty-wrapper",
    ],
)
def test_a_request_not_testing_the_removed_related_filter_is_served(
    beside: str,
    variables: str,
    transport: str,
) -> None:
    """A branch whose child constrains nothing is no test, so it is no request for the filter."""
    _seed_two_shelves()
    schema = _edited_schema(_drop_relations, on="EditedShelfFilter")
    where = f'{{ code: {{ exact: "North-1" }}{beside} }}'

    payload = _post(schema, _shelves_where(where, variables), transport=transport)

    assert payload == {"data": {"shelves": {"edges": [{"node": {"code": "North-1"}}]}}}


def _seed_two_shelves() -> None:
    for name in ("North", "South"):
        branch = models.Branch.objects.create(name=name, city=f"{name} City")
        _ = models.Shelf.objects.create(branch=branch, code=f"{name}-1")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    "where",
    ['{ branch: { name: { exact: "North City" } } }', '{ branchName: { exact: "North City" } }'],
    ids=["nested", "flat"],
)
def test_a_filter_the_constructor_swaps_in_answers_both_spellings(
    where: str,
    transport: str,
) -> None:
    """Django-filter binds the filters it built itself, so the one put in their place has no parent."""
    _seed_two_shelves()
    schema = _edited_schema(
        lambda own: own.filters.update(name=CharFilter(field_name="city")),
        on="EditedBranchFilter",
    )

    payload = _post(schema, _shelves_where(where), transport=transport)

    assert payload == {"data": {"shelves": {"edges": [{"node": {"code": "North-1"}}]}}}


@pytest.mark.django_db
def test_an_arm_built_again_over_its_own_rows_serves_a_branch_testing_nothing() -> None:
    """A constructor replacing the queryset has each arm's set built over the rows it filters."""
    _seed_two_shelves()

    def edit(own: FilterSet) -> None:
        _drop_relations(own)
        own.queryset = models.Shelf.objects.filter(code__startswith="North")

    schema = _edited_schema(edit, on="EditedShelfFilter")
    payload = _post(schema, _shelves_where("{ or: [{ branch: { name: { exact: null } } }] }"))

    assert payload == {"data": {"shelves": {"edges": [{"node": {"code": "North-1"}}]}}}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_a_class_level_flat_copy_the_constructor_puts_back_runs_in_its_branch_set(
    transport: str,
) -> None:
    """The class's own filter serves every request; the set binds a copy of it, never the filter."""
    _seed_two_shelves()

    def put_back(own: FilterSet) -> None:
        own.filters["branch__name"] = type(own).base_filters["branch__name"]

    schema = _edited_schema(put_back, on="EditedShelfFilter")
    answers = [
        _shelf_codes(
            _post(
                schema,
                _shelves_where(f'{{ branchName: {{ exact: "{name}" }} }}'),
                transport=transport,
            ),
        )
        for name in ("North", "South")
    ]

    assert answers == [["North-1"], ["South-1"]]


class _SelfBoundFilter(CharFilter):
    """A filter whose ``__init__`` stores its own method as the ``filter`` it runs."""

    def __init__(self) -> None:
        super().__init__(field_name="city")
        self.filter = self._for_staff

    def _for_staff(self, qs: QuerySet[Model], value: str) -> QuerySet[Model]:
        owner = require_instance(read_attr(self, "parent"), FilterSet)
        rows = qs.filter(city=value) if _is_staff(owner.request) else qs.none()
        return rows if value else qs


class _MethodKeepingFilter(CharFilter):
    """A filter whose ``__init__`` keeps its own methods in its ``extra`` and in a table."""

    def __init__(self) -> None:
        super().__init__(field_name="city", validators=[self._check])
        self._runs_by_path = {"city": self._named}

    def _check(self, _value: str) -> None:
        if not _is_staff(require_instance(read_attr(self, "parent"), FilterSet).request):
            raise forms.ValidationError("For staff.")

    def _named(self, qs: QuerySet[_M], value: str) -> QuerySet[_M]:
        owner = require_instance(read_attr(self, "parent"), FilterSet)
        return qs.filter(city=value) if _is_staff(owner.request) else qs.none()

    @override
    def filter(self, qs: QuerySet[_M], value: str) -> QuerySet[_M]:
        return self._runs_by_path["city"](qs, value) if value else qs


def _staff_branches(request: HttpRequest | None) -> QuerySet[models.Branch]:
    rows = models.Branch.objects.all()
    return rows if _is_staff(request) else rows.none()


def _the_branch(
    queryset: QuerySet[models.Branch],
    _name: str,
    branch: models.Branch,
) -> QuerySet[models.Branch]:
    return queryset.filter(pk=branch.pk)


#: The filters a constructor may install, each answering staff alone.
_STAFF_FILTERS: dict[str, Callable[[], Filter]] = {
    "kept-methods": _MethodKeepingFilter,
    "method": lambda: CharFilter(field_name="city", method="for_staff"),
    "self-bound": _SelfBoundFilter,
    "queryset": lambda: ModelChoiceFilter(
        field_name="city",
        method=_the_branch,
        to_field_name="city",
        queryset=_staff_branches,
    ),
}


def _viewer_clients() -> tuple[tuple[Client, AsyncClient], tuple[Client, AsyncClient]]:
    """A staff member's clients, then an anonymous viewer's."""
    staff = get_user_model().objects.get(username="staff_1")
    signed_in = Client(), AsyncClient()
    for client in signed_in:
        client.force_login(staff)
    return signed_in, (Client(), AsyncClient())


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize("once", [True, False], ids=["made-once", "made-per-request"])
@pytest.mark.parametrize("kind", sorted(_STAFF_FILTERS))
@pytest.mark.parametrize(
    "where",
    [
        '{ branch: { name: { exact: "North City" } } }',
        '{ branchName: { exact: "North City" } }',
        '{ or: [{ branchName: { exact: "North City" } }] }',
    ],
    ids=["nested", "flat", "arm"],
)
def test_a_filter_every_request_installs_runs_as_each_requests_actor(
    where: str,
    kind: str,
    transport: str,
    *,
    once: bool,
) -> None:
    """The set runs a copy of the filter its constructor installs, so no request writes on it."""
    services.create_users(1)
    _seed_two_shelves()
    make = _STAFF_FILTERS[kind]
    held = make()

    def install(own: FilterSet) -> None:
        own.filters["name"] = held if once else make()

    schema = _edited_schema(install, on="EditedBranchFilter")
    staff, anonymous = (
        _post(schema, _shelves_where(where), transport=transport, clients=clients)
        for clients in _viewer_clients()
    )

    assert _shelf_codes(staff) == ["North-1"]
    refused = "errors" in anonymous
    assert refused is (kind in {"kept-methods", "queryset"})
    assert refused or _shelf_codes(anonymous) == []


def _remove_the_name(filters: dict[str, Filter]) -> None:
    del filters["name"]


def _swap_the_name(filters: dict[str, Filter]) -> None:
    filters["name"] = CharFilter(field_name="city")


def _install_a_city(own: FilterSet) -> None:
    own.filters["city"] = CharFilter(field_name="city")


def _merge_a_city(own: FilterSet) -> None:
    own.filters |= {"city": CharFilter(field_name="city")}


def _change_for_the_public(
    install: Callable[[FilterSet], None],
    change: Callable[[dict[str, Filter]], None],
) -> Callable[[FilterSet], None]:
    """Edit ``self.filters`` by another name, after an install and a read of the form."""

    def edit(own: FilterSet) -> None:
        filters = own.filters
        install(own)
        own.form.fields["name"].help_text = "edited"
        if not _is_staff(own.request):
            change(filters)

    return edit


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("install", "change", "public"),
    [
        (_install_a_city, _remove_the_name, None),
        (_merge_a_city, _remove_the_name, None),
        (_install_a_city, _swap_the_name, {"shelves": {"edges": []}}),
    ],
    ids=["removed", "removed-after-a-merge", "swapped"],
)
@pytest.mark.parametrize(
    "where",
    [
        '{ branch: { name: { exact: "North" } } }',
        '{ branchName: { exact: "North" } }',
        '{ or: [{ branchName: { exact: "North" } }] }',
    ],
    ids=["nested", "flat", "arm"],
)
def test_a_constructor_edits_its_filters_by_another_name_after_reading_the_form(
    where: str,
    install: Callable[[FilterSet], None],
    change: Callable[[dict[str, Filter]], None],
    public: JSONObject | None,
    transport: str,
) -> None:
    """Copying an installed filter leaves the set the table its constructor is editing."""
    services.create_users(1)
    _seed_two_shelves()
    schema = _edited_schema(_change_for_the_public(install, change), on="EditedBranchFilter")

    staff, anonymous = (
        _post(schema, _shelves_where(where), transport=transport, clients=clients)
        for clients in _viewer_clients()
    )

    assert _shelf_codes(staff) == ["North-1"]
    assert anonymous["data"] == public


def _shelved_books_schema(edit: Callable[[FilterSet], object]) -> DjangoSchema:
    """Serve books by shelf, whose set runs ``edit`` when built; the branch ``secret`` is hidden."""

    class PlacedShelfFilter(FilterSet):
        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"], "branch": ["exact", "in"]}

        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)
            _ = edit(self)

    class ShelvedBookFilter(FilterSet):
        shelf = RelatedFilter(PlacedShelfFilter, field_name="shelf")

        class Meta:
            model = models.Book
            fields = {"title": ["exact"]}

    def visible(
        _cls: type[DjangoType],
        queryset: QuerySet[models.Branch],
        _info: object,
    ) -> QuerySet[models.Branch]:
        return queryset.exclude(name="secret")

    _ = make_django_type(
        "PlacedBranch",
        models.Branch,
        ("id", "name"),
        node=False,
        namespace_extra={"get_queryset": classmethod(visible)},
    )
    _ = make_django_type("PlacedShelf", models.Shelf, ("id", "code"))
    book_type = make_django_type(
        "ShelvedBook",
        models.Book,
        ("id", "title"),
        meta_extra={"filterset_class": ShelvedBookFilter},
    )
    query = _root(_connection("books", book_type))
    finalize_django_types()
    return DjangoSchema(query=query, config=strawberry_config(), error_policy={"enabled": False})


def _shelve(
    title: str,
    code: str,
    branch: str,
    city: str = "open",
) -> models.Book:
    """A book on a shelf of its own, in a branch of its own."""
    home = models.Branch.objects.create(name=branch, city=city)
    shelf = models.Shelf.objects.create(branch=home, code=code)
    return models.Book.objects.create(shelf=shelf, title=title)


def _books_titled(payload: JSONObject) -> list[str]:
    edges = json_list(payload, "data", "books", "edges")
    return [json_str(edge, "node", "title") for edge in edges]


def _books_or_refusal(payload: JSONObject) -> list[str] | str:
    """The titles a request got, or the message it was refused with."""
    if "errors" in payload:
        return json_str(payload, "errors", 0, "message")
    return _books_titled(payload)


#: Made once, at import: the filter staff's sets answer ``code`` by, then the public's.
_CODE_FILTERS = {path: CharFilter(field_name=path) for path in ("code", "branch__city")}


def _install_the_code(own: FilterSet, path: str) -> None:
    own.filters["code"] = _CODE_FILTERS[path]


def _move_the_code(own: FilterSet, path: str) -> None:
    own.filters["code"].field_name = path


def _swap_the_code_after_a_form_read(own: FilterSet, path: str) -> None:
    filters = own.filters
    own.filters["topic"] = CharFilter(field_name="topic")
    own.form.fields["code"].help_text = "edited"
    filters["code"] = _CODE_FILTERS[path]


def _delete_the_code_for_the_public(own: FilterSet, path: str) -> None:
    if path != "code":
        del own.filters["code"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("edit", "public"),
    [
        (_install_the_code, ["by branch"]),
        (_move_the_code, ["by branch"]),
        (_swap_the_code_after_a_form_read, ["by branch"]),
        (_delete_the_code_for_the_public, "Invalid filter input"),
    ],
    ids=[
        "installed",
        "moved",
        "swapped",
        "deleted",
    ],
)
@pytest.mark.parametrize(
    "where",
    [
        '{ shelf: { code: { exact: "x" } } }',
        '{ shelfCode: { exact: "x" } }',
        '{ shelf: { or: [{ code: { exact: "x" } }] } }',
        '{ or: [{ shelfCode: { exact: "x" } }] }',
    ],
    ids=[
        "nested",
        "flat",
        "arm-within",
        "arm",
    ],
)
def test_each_request_reads_the_path_its_own_constructor_gave_a_filter(
    where: str,
    edit: Callable[[FilterSet, str], None],
    public: list[str] | str,
    transport: str,
) -> None:
    """One name reads the shelf for staff and the visible branch for the public, in any turn."""
    services.create_users(1)
    _ = _shelve("by code", "x", "a")
    _ = _shelve("by branch", "y", "b", city="x")
    _ = _shelve("by the secret branch", "z", "secret", city="x")

    schema = _shelved_books_schema(
        lambda own: edit(own, "code" if _is_staff(own.request) else "branch__city"),
    )
    clients = _viewer_clients()
    document = f"{{ books(filter: {where}) {{ edges {{ node {{ title }} }} }} }}"
    answers = [
        _post(schema, document, transport=transport, clients=clients[turn])
        for turn in (
            0,
            1,
            0,
            1,
        )
    ]

    assert [_books_or_refusal(answer) for answer in answers] == [["by code"], public] * 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async"])
@pytest.mark.parametrize(
    ("where", "path"),
    [
        ("{ shelf: { branch: %s } }", "branch__pk"),
        ("{ shelf: { branch: %s } }", "home"),
        ("{ shelfBranch: %s }", "branch__pk"),
        ("{ or: [{ shelfBranch: %s }] }", "branch__id"),
    ],
    ids=[
        "nested",
        "nested-annotation",
        "flat",
        "arm",
    ],
)
@pytest.mark.parametrize("bag", ["{ exact: %d }", "{ in: [%d] }"], ids=["exact", "in"])
def test_a_generated_relation_key_compares_the_column_the_constructor_moves_it_to(
    bag: str,
    where: str,
    path: str,
    transport: str,
) -> None:
    """A key moved off its relation, onto a column or an annotation, compares that column."""

    def move(own: FilterSet) -> None:
        own.queryset = require_instance(own.queryset, QuerySet).annotate(home=F("branch_id"))
        for name in ("branch", "branch__in"):
            own.filters[name].field_name = path

    kept = _shelve("kept", "x", "a")
    _ = _shelve("other", "y", "b")
    schema = _shelved_books_schema(move)
    asked = where % (bag % kept.shelf.branch_id)
    document = f"{{ books(filter: {asked}) {{ edges {{ node {{ title }} }} }} }}"

    assert _books_titled(_post(schema, document, transport=transport)) == ["kept"]


@pytest.mark.django_db(transaction=True)
def test_overlapping_requests_run_one_installed_filter_each_as_its_own_actor() -> None:
    """Each request builds its set, then waits in the visibility hook until the other has too."""
    services.create_users(1)
    _seed_two_shelves()
    held = CharFilter(field_name="city", method="for_staff")
    waiting: list[asyncio.Event] = []

    async def meet(
        _cls: type[DjangoType],
        queryset: QuerySet[models.Branch],
        _info: object,
    ) -> QuerySet[models.Branch]:
        waiting.append(asyncio.Event())
        if len(waiting) == 2:
            for event in waiting:
                event.set()
        _ = await asyncio.wait_for(waiting[-1].wait(), 10)
        return queryset

    schema = _edited_schema(
        lambda own: own.filters.update(name=held),
        on="EditedBranchFilter",
        branch_attrs={"get_queryset": classmethod(meet)},
    )
    document = _shelves_where('{ branchName: { exact: "North City" } }')
    clients = [client for _sync, client in _viewer_clients()]

    async def both() -> list[JSONObject]:
        return await asyncio.gather(*(_async_post(document, None, client) for client in clients))

    with _MOUNT.serving(schema):
        payloads = asyncio.run(both())

    assert [_shelf_codes(payload) for payload in payloads] == [["North-1"], []]


@pytest.mark.django_db
@pytest.mark.parametrize("installs", [False, True], ids=["reads-the-form", "installs-a-filter"])
def test_a_django_filter_base_editing_the_set_as_it_is_built_is_served(*, installs: bool) -> None:
    """A plain django-filter base after ``FilterSet`` runs inside the set's own construction."""
    services.create_users(1)
    _seed_two_shelves()
    held = CharFilter(field_name="code", method="for_staff")

    class PlainBase(StockFilterSet):
        def __init__(
            self,
            data: dict[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)
            if installs:
                self.filters["code"] = held
            self.form.fields["code"].help_text = "edited"

        def for_staff(
            self,
            queryset: QuerySet[_M],
            name: str,
            value: str,
        ) -> QuerySet[_M]:
            return queryset.filter(**{name: value}) if _is_staff(self.request) else queryset.none()

    based = type(
        "BasedShelfFilter",
        (FilterSet, PlainBase),
        {"Meta": type("Meta", (), {"model": models.Shelf, "fields": {"code": ["exact"]}})},
    )
    shelf_type = make_django_type(
        "BasedShelf",
        models.Shelf,
        ("id", "code"),
        meta_extra={"filterset_class": based},
    )
    query = _root(_connection("shelves", shelf_type))
    finalize_django_types()
    schema = DjangoSchema(
        query=query,
        config=strawberry_config(),
        error_policy={"enabled": False},
    )
    staff, anonymous = (
        _post(schema, _shelves_where('{ code: { exact: "North-1" } }'), clients=clients)
        for clients in _viewer_clients()
    )

    assert _shelf_codes(staff) == ["North-1"]
    assert _shelf_codes(anonymous) == ([] if installs else ["North-1"])
