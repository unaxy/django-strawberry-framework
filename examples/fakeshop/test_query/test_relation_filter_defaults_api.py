"""Consumer relation forms apply defaults, await scoped methods and refuse unresolved active hops.

Ordinary JSON arguments reach unbound FilterSet apply methods or a consumer's direct
queryset property. Native output types preserve the whole root universe independently
of relation visibility. Explicit pass-through error policy exposes configuration refusals.
A declared hop's target scope runs once per request however many nested branches,
logical arms and flat leaves walk it, at every nesting level.
"""

import asyncio
import datetime
from collections.abc import Awaitable, Mapping, Sequence
from typing import TypeVar

import pytest
import strawberry
from apps.library import models
from asgiref.sync import sync_to_async
from django import forms
from django.db.models import F, Model, QuerySet
from django.http import HttpRequest
from django_filters import BooleanFilter, CharFilter, DateFilter, Filter
from django_filters.filterset import BaseFilterSet
from graphql_client import (
    JSONObject,
    RecordCompiledSql,
    SchemaMount,
    app_tables,
    graphql_payload,
    json_at,
    json_list,
    json_object,
    response_json,
    statement_table,
    tables_named,
)
from strawberry.scalars import JSON
from typing_extensions import override

from django_strawberry_framework import (
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.filters import FilterSet, ListFilter, RangeFilter, RelatedFilter
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.utils._narrowing import read_attr, require_instance

_M = TypeVar("_M", bound=Model)
pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = SchemaMount(
    __name__,
    "graphql-relation-defaults/",
    async_route="graphql-relation-defaults-async/",
)
urlpatterns = _MOUNT.urlpatterns


async def _async_post(document: str, variables: JSONObject) -> JSONObject:
    response = await AsyncTestClient().query(
        document,
        variables,
        url="/graphql-relation-defaults-async/",
        assert_no_errors=False,
    )
    assert response.response.status_code == 200
    return response_json(response.response)


def _post(
    schema: DjangoSchema,
    where: JSONObject,
    *,
    label: str = "name",
    transport: str = "sync",
) -> JSONObject:
    document = (
        f"query($where: JSON!) {{ rows(where: $where) {{ name: {label} }} "
        f"allRows {{ name: {label} }} }}"
    )
    with _MOUNT.serving(schema):
        if transport == "async":
            return asyncio.run(_async_post(document, {"where": where}))
        return graphql_payload(
            document,
            variables={"where": where},
            url="/graphql-relation-defaults/",
        )


def _holder(
    filterset: type[FilterSet],
    *,
    model: type[Model] = models.Branch,
    label: str = "name",
    targets: Sequence[type[DjangoType]] = (),
    direct: bool = False,
    prefix: str | None = None,
    transport: str = "sync",
) -> DjangoSchema:
    filterset.get_filters()
    output = type(
        "ConsumerRoot",
        (DjangoType,),
        {"Meta": type("Meta", (), {"model": model, "fields": (label,)})},
    )

    def resolve_rows(
        root: object,
        info: strawberry.Info[object, object],
        where: JSON,
    ) -> QuerySet[Model]:
        del root
        queryset = model._default_manager.order_by(label)
        if direct:
            request = require_instance(read_attr(info.context, "request"), HttpRequest)
            return filterset(
                data=json_object(where),
                queryset=queryset,
                request=request,
                prefix=prefix,
            ).qs
        return filterset.apply_sync(where, queryset, info)

    async def resolve_async_rows(
        root: object,
        info: strawberry.Info[object, object],
        where: JSON,
    ) -> list[Model]:
        del root
        queryset = await filterset.apply_async(where, model._default_manager.order_by(label), info)
        return await sync_to_async(list)(queryset)

    def resolve_all_rows(root: object) -> QuerySet[Model]:
        del root
        return model._default_manager.order_by(label)

    async def all_async_rows(root: object) -> list[Model]:
        del root
        return await sync_to_async(list)(model._default_manager.order_by(label))

    @strawberry.type
    class Query:
        rows: QuerySet[Model] | Awaitable[list[Model]] = strawberry.field(
            resolver=resolve_async_rows if transport == "async" else resolve_rows,
            graphql_type=list[output],
        )
        all_rows: QuerySet[Model] | Awaitable[list[Model]] = strawberry.field(
            resolver=all_async_rows if transport == "async" else resolve_all_rows,
            graphql_type=list[output],
        )

    finalize_django_types()
    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=Query,
        types=targets,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
        error_policy={"enabled": False},
    )


def _world() -> None:
    alpha = models.Branch.objects.create(name="alpha")
    alpha_shelf = models.Shelf.objects.create(branch=alpha, code="match", topic="open")
    beta = models.Branch.objects.create(name="beta")
    beta_shelf = models.Shelf.objects.create(branch=beta, code="match", topic="secret")
    models.Branch.objects.create(name="gamma")
    models.Book.objects.create(title="alpha", shelf=alpha_shelf)
    models.Book.objects.create(title="beta", shelf=beta_shelf)


def _expected(
    names: Sequence[str],
    *,
    universe: Sequence[str] = ("alpha", "beta", "gamma"),
) -> JSONObject:
    return {
        "data": {
            "rows": [{"name": name} for name in names],
            "allRows": [{"name": name} for name in universe],
        },
    }


def _target(*, annotated: bool = False, asynchronous: bool = False) -> type[DjangoType]:
    def scope(
        _cls: type[DjangoType],
        queryset: QuerySet[models.Shelf],
        _info: object,
    ) -> QuerySet[models.Shelf]:
        visible = queryset.exclude(topic="secret")
        return visible.annotate(label=F("code")) if annotated else visible

    async def async_scope(
        _cls: type[DjangoType],
        queryset: QuerySet[models.Shelf],
        _info: object,
    ) -> QuerySet[models.Shelf]:
        return await sync_to_async(lambda: queryset.exclude(topic="secret"))()

    return type(
        "ShelfScope",
        (DjangoType,),
        {
            "Meta": type("Meta", (), {"model": models.Shelf, "fields": ("code", "topic")}),
            "get_queryset": classmethod(async_scope if asynchronous else scope),
        },
    )


class _DefaultCode(CharFilter):
    """A consumer filter reading the form's empty value as the code ``match``."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        return super().filter(qs, value or "match")


def _branch_filter(
    *,
    default: bool = False,
    customized: bool = False,
    reader: bool = False,
) -> type[FilterSet]:
    class ShelfChild(FilterSet):
        code_is = CharFilter(field_name="code", method="filter_code_is")
        if default:
            code_default = _DefaultCode(field_name="code")

        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"], "topic": ["exact"]}

        def filter_code_is(
            self,
            queryset: QuerySet[models.Shelf],
            _name: str,
            value: object,
        ) -> QuerySet[models.Shelf]:
            if reader:
                known = [shelf.code for shelf in models.Shelf.objects.filter(code=value)]
                return queryset.filter(code__in=known)
            return queryset.filter(code=value)

    child: type[FilterSet] = ShelfChild
    if customized:

        class OwnedShelf(ShelfChild):
            @override
            def __init__(
                self,
                data: Mapping[str, object] | None = None,
                queryset: QuerySet[Model] | None = None,
                *,
                request: HttpRequest | None = None,
                prefix: str | None = None,
            ) -> None:
                super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)

        child = OwnedShelf

    class BranchParent(FilterSet):
        shelves = RelatedFilter(child, field_name="shelves")

        class Meta:
            model = models.Branch
            fields = {"name": ["exact"]}

    return BranchParent


def _placeholder(
    *,
    projected: bool = False,
    default: bool = False,
) -> tuple[type[FilterSet], type[FilterSet]]:
    class ShelfChild(FilterSet):
        branch = RelatedFilter(None, field_name="branch", queryset=models.Branch.objects.all())
        if default:
            branch_default = _DefaultCode(field_name="branch__name")

        class Meta:
            model = models.Shelf
            fields = {"branch__name": ["exact"]}

    child: type[FilterSet] = ShelfChild
    if projected:

        class OwnedShelf(ShelfChild):
            @override
            def __init__(
                self,
                data: Mapping[str, object] | None = None,
                queryset: QuerySet[Model] | None = None,
                *,
                request: HttpRequest | None = None,
                prefix: str | None = None,
            ) -> None:
                super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)

        child = OwnedShelf

    class BranchParent(FilterSet):
        shelves = RelatedFilter(child, field_name="shelves")

        class Meta:
            model = models.Branch
            fields = {"name": ["exact"]}

    return BranchParent, child


def _forward_placeholder(
    *,
    leaf: str | None = None,
    default: str | None = None,
) -> type[FilterSet]:
    """A book set whose ``shelf`` branch is the ``None`` placeholder, plus one walked ``leaf``.

    ``model-column`` and ``listed`` compare the shelf's ``code`` column; the
    annotation leaves name ``label``, a column no ``Shelf`` row stores, so only a
    target type's ``get_queryset`` could supply it.
    """
    leaves: dict[str, Filter] = {
        "model-column": CharFilter(field_name="shelf__code"),
        "annotation": CharFilter(field_name="shelf__label"),
        "listed": ListFilter(field_name="shelf__code", lookup_expr="in"),
        "annotation-list": ListFilter(field_name="shelf__label", lookup_expr="in"),
        "annotation-range": RangeFilter(field_name="shelf__label", lookup_expr="range"),
    }

    class DefaultForm(forms.Form):
        @override
        def clean(self) -> dict[str, object] | None:
            cleaned = super().clean()
            if cleaned is not None:
                cleaned["shelf_leaf"] = cleaned.get("shelf_leaf") or default
            return cleaned

    return type(
        "BookParent",
        (FilterSet,),
        {
            "shelf": RelatedFilter(None, field_name="shelf", queryset=models.Shelf.objects.all()),
            **({} if leaf is None else {"shelf_leaf": leaves[leaf]}),
            "Meta": type(
                "Meta",
                (),
                {
                    "model": models.Book,
                    "fields": {"title": ["exact"], "shelf__code": ["exact"]},
                    **({"form": DefaultForm} if default is not None else {}),
                },
            ),
        },
    )


def _message(owner: type[FilterSet], branch: str, *, missing_type: bool = False) -> str:
    reason = (
        "no DjangoType is registered for its target model Shelf"
        if missing_type
        else "its target FilterSet could not be resolved"
    )
    return (
        f"FilterSet {owner.__qualname__}: related filter branch {branch!r} is active in the "
        f"filter input (nested, or walked by a flat leaf) but {reason}. "
        "The branch's visibility scoping runs the target type's get_queryset "
        "(spec-027 Decision 8); without a registered type it would silently return "
        "unfiltered rows. "
        "Register a DjangoType for the target model or remove the RelatedFilter."
    )


def _refused(payload: JSONObject, message: str) -> None:
    assert json_at(payload, "data") is None, payload
    errors = json_list(payload, "errors")
    assert len(errors) == 1, payload
    assert json_at(errors[0], "message") == message, payload
    assert json_at(errors[0], "path") == ["rows"], payload


@pytest.mark.django_db
@pytest.mark.parametrize("spelling", ["flat", "nested"])
def test_active_branch_requires_a_registered_target_type_over_http(spelling: str) -> None:
    """An unbound public consumer cannot silently skip the missing target scope in either spelling."""
    _world()
    filterset = _branch_filter()
    where: JSONObject = (
        {"shelves__code": "match"}
        if spelling == "flat"
        else {"shelves": {"some": {"code": "match"}}}
    )
    _refused(_post(_holder(filterset), where), _message(filterset, "shelves", missing_type=True))


@pytest.mark.django_db
@pytest.mark.parametrize("leaf", [None, "annotation"])
def test_forward_placeholder_refuses_its_supplied_raw_form_leaf_over_http(
    record_compiled_sql: RecordCompiledSql,
    leaf: str | None,
) -> None:
    """A direct consumer form cannot filter through its unresolved forward branch."""
    _world()
    filterset = _forward_placeholder(leaf=leaf)
    schema = _holder(filterset, model=models.Book, label="title", direct=True)
    sql = record_compiled_sql()
    key = "shelf__code" if leaf is None else "shelf_leaf"
    _refused(_post(schema, {key: "match"}, label="title"), _message(filterset, "shelf"))
    assert tables_named(sql, *app_tables()) == [], sql


@pytest.mark.django_db
@pytest.mark.parametrize(
    "where",
    [{"shelf_leaf": ["match"]}, {"shelf_leaf": []}],
    ids=["listed", "empty-list"],
)
def test_a_raw_form_list_leaf_through_a_forward_placeholder_refuses_when_cleaned(
    record_compiled_sql: RecordCompiledSql,
    where: JSONObject,
) -> None:
    """A list cleaned through the unresolved branch refuses its derivation before any read.

    An empty list matches no row, so it constrains as a listed value does.
    """
    _world()
    filterset = _forward_placeholder(leaf="listed")
    schema = _holder(filterset, model=models.Book, label="title", direct=True)
    sql = record_compiled_sql()
    _refused(_post(schema, where, label="title"), _message(filterset, "shelf"))
    assert tables_named(sql, *app_tables()) == [], sql


@pytest.mark.django_db
def test_an_absent_raw_form_list_leaf_through_a_forward_placeholder_is_a_no_op(
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """An absent list leaf cleans nothing through the unresolved branch: every row answers.

    The no-op reads the filtered and the unfiltered roots, one book statement each.
    """
    _world()
    filterset = _forward_placeholder(leaf="listed")
    schema = _holder(filterset, model=models.Book, label="title", direct=True)
    sql = record_compiled_sql()
    payload = _post(schema, {}, label="title")
    assert payload == _expected(["alpha", "beta"], universe=["alpha", "beta"]), payload
    assert [statement_table(statement) for statement in sql] == ["library_book"] * 2, sql
    assert tables_named(sql, "library_shelf") == [], sql


_PIPELINE_LEAVES = [
    pytest.param("model-column", "match", id="model-column"),
    pytest.param("annotation", "match", id="annotation"),
    pytest.param("annotation-list", ["match"], id="annotation-list"),
    pytest.param("annotation-range", {"start": "a", "end": "z"}, id="annotation-range"),
]

# The pipelines' universe reads beside a refused ``rows``: the sync pipeline stops at the
# refusal; the async one runs the sibling ``allRows`` beside ``rows`` and graphql-core's
# ``gather_with_cancel`` cancels it when ``rows`` refuses, so whether its worker thread
# compiled the universe read first is the event loop's scheduling.
_REFUSED_UNIVERSE_READS = [
    pytest.param("sync", {0}, id="sync"),
    pytest.param("async", {0, 1}, id="async"),
]


def _book_statements(sql: list[str]) -> tuple[list[str], list[str]]:
    """Assert every statement reads a book row; return the filtered and the universe reads."""
    assert len(_table_sql(sql, "library_book")) == len(sql), sql
    filtered = [statement for statement in sql if " WHERE " in statement]
    universe = [statement for statement in sql if " WHERE " not in statement]
    return filtered, universe


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("leaf", "value"), _PIPELINE_LEAVES)
@pytest.mark.parametrize(("transport", "universe_reads"), _REFUSED_UNIVERSE_READS)
def test_a_pipeline_leaf_through_a_forward_placeholder_refuses_when_supplied(
    record_compiled_sql: RecordCompiledSql,
    leaf: str,
    value: object,
    transport: str,
    universe_reads: set[int],
) -> None:
    """Both pipelines refuse a supplied walked leaf as the unresolved branch, reading no branch row.

    A column only a target type's ``get_queryset`` could annotate is refused the same way
    a stored column is, before any comparison is prepared from the branch's rows. An
    absent leaf is
    ``test_an_absent_pipeline_leaf_through_a_forward_placeholder_is_a_no_op``.
    """
    _world()
    filterset = _forward_placeholder(leaf=leaf)
    schema = _holder(filterset, model=models.Book, label="title", transport=transport)
    sql = record_compiled_sql()
    payload = _post(
        schema,
        {"title": "alpha", "shelf_leaf": value},
        label="title",
        transport=transport,
    )
    _refused(payload, _message(filterset, "shelf"))
    filtered, universe = _book_statements(sql)
    assert filtered == [], sql
    assert len(universe) in universe_reads, sql


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("transport", "universe_reads"), _REFUSED_UNIVERSE_READS)
def test_a_nested_input_through_a_forward_placeholder_refuses(
    record_compiled_sql: RecordCompiledSql,
    transport: str,
    universe_reads: set[int],
) -> None:
    """A nested input a consumer passes for the unresolved branch is refused, not read past."""
    _world()
    filterset = _forward_placeholder()
    schema = _holder(filterset, model=models.Book, label="title", transport=transport)
    sql = record_compiled_sql()
    payload = _post(schema, {"shelf": {"code": "match"}}, label="title", transport=transport)
    _refused(payload, _message(filterset, "shelf"))
    filtered, universe = _book_statements(sql)
    assert filtered == [], sql
    assert len(universe) in universe_reads, sql


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "leaf",
    [
        "model-column",
        "annotation",
        "annotation-list",
        "annotation-range",
    ],
)
@pytest.mark.parametrize("transport", ["sync", "async"])
def test_an_absent_pipeline_leaf_through_a_forward_placeholder_is_a_no_op(
    record_compiled_sql: RecordCompiledSql,
    leaf: str,
    transport: str,
) -> None:
    """An absent walked leaf derives nothing: one filtered root read and one universe read."""
    _world()
    filterset = _forward_placeholder(leaf=leaf)
    schema = _holder(filterset, model=models.Book, label="title", transport=transport)
    sql = record_compiled_sql()
    payload = _post(schema, {"title": "alpha"}, label="title", transport=transport)
    assert payload == _expected(["alpha"], universe=["alpha", "beta"]), payload
    filtered, universe = _book_statements(sql)
    assert (len(filtered), len(universe)) == (1, 1), sql


# (wire transport, whether the set binds as a direct consumer form) per mode.
_DEFAULT_MODES = [
    pytest.param("sync", True, id="direct"),
    pytest.param("sync", False, id="sync"),
    pytest.param("async", False, id="async"),
]

# The same modes with the universe reads beside a refused ``rows`` (``_REFUSED_UNIVERSE_READS``).
_REFUSED_DEFAULT_MODES = [
    pytest.param("sync", True, {0}, id="direct"),
    pytest.param("sync", False, {0}, id="sync"),
    pytest.param("async", False, {0, 1}, id="async"),
]


def _own_default_payload(
    record_compiled_sql: RecordCompiledSql,
    leaf: str,
    default: str,
    transport: str,
    *,
    direct: bool,
) -> tuple[JSONObject, type[FilterSet], list[str]]:
    """Post ``title: alpha`` to a set whose omitted own ``shelf`` leaf defaults to ``default``."""
    _world()
    filterset = _forward_placeholder(leaf=leaf, default=default)
    schema = _holder(
        filterset,
        model=models.Book,
        label="title",
        direct=direct,
        transport=transport,
    )
    sql = record_compiled_sql()
    payload = _post(schema, {"title": "alpha"}, label="title", transport=transport)
    return payload, filterset, sql


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("transport", "direct", "universe_reads"), _REFUSED_DEFAULT_MODES)
@pytest.mark.parametrize("leaf", ["model-column", "annotation"])
def test_an_active_own_form_default_through_a_forward_placeholder_refuses(
    record_compiled_sql: RecordCompiledSql,
    transport: str,
    leaf: str,
    universe_reads: set[int],
    *,
    direct: bool,
) -> None:
    """An omitted shipped CharFilter reads its own form's cleaned default before deriving the hop.

    A constraining default derives the unresolved branch and refuses, reading no filtered
    root. An empty default is
    ``test_an_empty_own_form_default_through_a_forward_placeholder_is_a_no_op``.
    """
    payload, filterset, sql = _own_default_payload(
        record_compiled_sql,
        leaf,
        "match",
        transport,
        direct=direct,
    )
    _refused(payload, _message(filterset, "shelf"))
    filtered, universe = _book_statements(sql)
    assert filtered == [], sql
    assert len(universe) in universe_reads, sql


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("transport", "direct"), _DEFAULT_MODES)
@pytest.mark.parametrize("leaf", ["model-column", "annotation"])
def test_an_empty_own_form_default_through_a_forward_placeholder_is_a_no_op(
    record_compiled_sql: RecordCompiledSql,
    transport: str,
    leaf: str,
    *,
    direct: bool,
) -> None:
    """An empty own default constrains nothing: one filtered root read and one universe read."""
    payload, _filterset, sql = _own_default_payload(
        record_compiled_sql,
        leaf,
        "",
        transport,
        direct=direct,
    )
    assert payload == _expected(["alpha"], universe=["alpha", "beta"]), payload
    filtered, universe = _book_statements(sql)
    assert (len(filtered), len(universe)) == (1, 1), sql


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("transport", "universe_reads"), _REFUSED_UNIVERSE_READS)
def test_native_invalid_input_precedes_an_own_form_default_through_a_forward_placeholder(
    record_compiled_sql: RecordCompiledSql,
    transport: str,
    universe_reads: set[int],
) -> None:
    """An invalid required root leaf refuses validation before probing the cleaned annotation default."""
    _world()
    base = _forward_placeholder(leaf="annotation", default="match")

    class RequiredTitle(base):
        title = CharFilter(field_name="title", required=True)

    schema = _holder(RequiredTitle, model=models.Book, label="title", transport=transport)
    sql = record_compiled_sql()
    payload = _post(schema, {}, label="title", transport=transport)
    _refused(payload, "Invalid filter input")
    assert json_at(json_list(payload, "errors")[0], "extensions") == {
        "code": "FILTER_INVALID",
        "errors": {"title": [{"message": "This field is required.", "code": "required"}]},
    }, payload
    filtered, universe = _book_statements(sql)
    assert filtered == [], sql
    assert len(universe) in universe_reads, sql


@pytest.mark.django_db
@pytest.mark.parametrize("projected", [False, True], ids=["plain-copy", "projected"])
def test_nested_placeholder_refuses_a_supplied_child_leaf_over_http(*, projected: bool) -> None:
    """Both expansion classes must refuse the same unresolved child branch."""
    _world()
    filterset, child = _placeholder(projected=projected)
    schema = _holder(filterset, targets=(_target(),))
    _refused(_post(schema, {"shelves__branch__name": "B"}), _message(child, "branch"))


@pytest.mark.django_db
@pytest.mark.parametrize("projected", [False, True], ids=["plain-copy", "projected"])
def test_raw_form_default_cannot_make_an_unresolved_child_branch_disappear(
    *,
    projected: bool,
) -> None:
    """An absent but constraining default derives the unresolved hop and refuses instead of recursing."""
    _world()
    filterset, child = _placeholder(projected=projected, default=True)
    schema = _holder(filterset, targets=(_target(),), direct=True)
    _refused(_post(schema, {}), _message(child, "branch"))


@pytest.mark.django_db
@pytest.mark.parametrize("projected", [False, True], ids=["plain-copy", "projected"])
def test_raw_form_inactive_copy_never_derives_its_unresolved_child_branch(
    *,
    projected: bool,
) -> None:
    """A direct form holds every copy but an empty no-op leaf still leaves all roots alone."""
    _world()
    filterset, _child = _placeholder(projected=projected)
    schema = _holder(filterset, targets=(_target(),), direct=True)
    payload = _post(schema, {})
    assert payload == _expected(["alpha", "beta", "gamma"]), payload


def _unresolved_branch_set(shape: str) -> tuple[type[FilterSet], tuple[type[DjangoType], ...]]:
    """A Branch set holding an unresolved ``shape`` relation, and the targets it publishes."""
    if shape == "missing-type":
        return _branch_filter(), ()
    filterset, _child = _placeholder(projected=shape == "projected-child")
    return filterset, (_target(),)


@pytest.mark.django_db
@pytest.mark.parametrize("shape", ["missing-type", "plain-child", "projected-child"])
def test_an_inactive_unresolved_relation_does_not_block_the_parents_own_leaf(shape: str) -> None:
    """A root's own scalar predicate stays usable without resolving an unrelated branch.

    The forward placeholder is
    ``test_an_inactive_forward_placeholder_does_not_block_the_parents_own_leaf``.
    """
    _world()
    filterset, targets = _unresolved_branch_set(shape)
    payload = _post(_holder(filterset, targets=targets), {"name": "alpha"})
    assert payload == _expected(["alpha"]), payload


@pytest.mark.django_db
def test_an_inactive_forward_placeholder_does_not_block_the_parents_own_leaf() -> None:
    """A Book root's own ``title`` predicate stays usable beside an unresolved forward branch."""
    _world()
    filterset = _forward_placeholder()
    schema = _holder(filterset, model=models.Book, label="title")
    payload = _post(schema, {"title": "alpha"}, label="title")
    assert payload == _expected(["alpha"], universe=["alpha", "beta"]), payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "mode",
    [
        "walked-sync",
        "walked-async",
        "walked-direct",
        "projected-direct",
    ],
)
def test_a_consumer_class_default_constrains_the_form_that_actually_owns_it(mode: str) -> None:
    """An authored own default applies when omitted; a copied child default applies on its direct form."""
    _world()
    base = _branch_filter(default=True, customized=mode == "projected-direct")
    filterset = base
    if mode.startswith("walked-"):

        class WithOwnDefault(base):
            own = _DefaultCode(field_name="shelves__code")

        filterset = WithOwnDefault
    transport = "async" if mode == "walked-async" else "sync"
    schema = _holder(
        filterset,
        targets=(_target(),),
        direct=mode.endswith("direct"),
        transport=transport,
    )
    payload = _post(schema, {}, transport=transport)
    assert payload == _expected(["alpha"]), payload


@pytest.mark.django_db
def test_a_pipeline_request_does_not_run_an_unnamed_child_class_default() -> None:
    """The child's default cannot impose existence on a parent request that never names its copy."""
    _world()
    payload = _post(_holder(_branch_filter(default=True), targets=(_target(),)), {})
    assert payload == _expected(["alpha", "beta", "gamma"]), payload


@pytest.mark.django_db
def test_an_omitted_authored_default_reads_the_targets_runtime_annotation() -> None:
    """A column annotated only by the target hook constrains after that hook supplies it."""
    _world()
    base = _branch_filter()

    class AnnotatedDefault(base):
        own = _DefaultCode(field_name="shelves__label")

    payload = _post(_holder(AnnotatedDefault, targets=(_target(annotated=True),)), {})
    assert payload == _expected(["alpha"]), payload


@pytest.mark.django_db
def test_a_consumer_upstream_filter_loop_preserves_projected_target_visibility() -> None:
    """Calling django-filter's own loop still runs the projected child on its visible rows."""
    _world()
    base = _branch_filter()

    class UpstreamLoop(base):
        @override
        def filter_queryset(self, queryset: QuerySet[_M]) -> QuerySet[_M]:
            return BaseFilterSet.filter_queryset(self, queryset)

    payload = _post(
        _holder(UpstreamLoop, targets=(_target(),), direct=True),
        {"shelves__code_is": "match"},
    )
    assert payload == _expected(["alpha"]), payload


@pytest.mark.django_db
def test_a_consumer_form_prefix_reads_the_projected_leaf_under_its_prefixed_key(
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The real prefixed form reads the key its method projection was given over JSON."""
    _world()
    schema = _holder(_branch_filter(reader=True), targets=(_target(),), direct=True, prefix="p")
    sql = record_compiled_sql()
    payload = _post(schema, {"p-shelves__code_is": "match"})
    assert payload == _expected(["alpha"]), payload
    assert len(_table_sql(sql, "library_shelf")) == 1, sql
    assert len(_table_sql(sql, "library_branch")) == 2, sql


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "case",
    [
        "flat",
        "flat-or",
        "method",
        "method-and-or",
    ],
)
def test_async_flat_scalar_and_projected_method_filters_await_their_target_hook(case: str) -> None:
    """An async-only target scope hides the otherwise matching second parent on each path."""
    _world()
    where: JSONObject
    if case == "flat":
        where = {"shelves__code": "match"}
    elif case == "flat-or":
        where = {"or_": [{"shelves__code": "match"}]}
    elif case == "method":
        where = {"shelves__code_is": "match"}
    else:
        where = {"and_": [{"or_": [{"shelves__code_is": "match"}]}]}
    schema = _holder(_branch_filter(), targets=(_target(asynchronous=True),), transport="async")
    payload = _post(schema, where, transport="async")
    assert payload == _expected(["alpha"]), payload


def _table_sql(statements: Sequence[str], table: str) -> list[str]:
    return [
        statement
        for statement in statements
        if statement.lstrip().startswith("SELECT ")
        and " FROM " in statement
        and statement.split(" FROM ", 1)[1].startswith(f'"{table}"')
    ]


@pytest.mark.django_db
@pytest.mark.parametrize("spelling", ["flat", "nested"])
def test_a_projected_method_reading_the_database_costs_one_lookup_in_either_spelling(
    spelling: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The method's real Shelf lookup runs once, beside one filtered and one unfiltered root query."""
    _world()
    target = type(
        "PlainShelf",
        (DjangoType,),
        {"Meta": type("Meta", (), {"model": models.Shelf, "fields": ("code",)})},
    )
    schema = _holder(_branch_filter(reader=True), targets=(target,))
    where: JSONObject = (
        {"shelves__code_is": "match"}
        if spelling == "flat"
        else {"shelves": {"some": {"code_is": "match"}}}
    )
    sql = record_compiled_sql()
    payload = _post(schema, where)
    assert payload == _expected(["alpha", "beta"]), payload
    assert len(_table_sql(sql, "library_shelf")) == 1, sql
    assert len(_table_sql(sql, "library_branch")) == 2, sql


def _counted_target(
    model: type[Model],
    runs: list[str],
    *,
    asynchronous: bool,
) -> type[DjangoType]:
    """A target type whose scope records its run and reads the database once (a ``Genre`` probe)."""
    label = model.__name__

    def scope(_cls: type[DjangoType], queryset: QuerySet[Model], _info: object) -> QuerySet[Model]:
        runs.append(label)
        _ = models.Genre.objects.exists()
        return queryset.exclude(topic="secret") if model is models.Shelf else queryset

    async def async_scope(
        _cls: type[DjangoType],
        queryset: QuerySet[Model],
        _info: object,
    ) -> QuerySet[Model]:
        runs.append(label)
        _ = await models.Genre.objects.aexists()
        return queryset.exclude(topic="secret") if model is models.Shelf else queryset

    return type(
        f"Counted{label}",
        (DjangoType,),
        {
            "Meta": type("Meta", (), {"model": model, "fields": ("id",)}),
            "get_queryset": classmethod(async_scope if asynchronous else scope),
        },
    )


def _book_filter() -> type[FilterSet]:
    class BranchLeaf(FilterSet):
        class Meta:
            model = models.Branch
            fields = {"name": ["exact"]}

    class ShelfHop(FilterSet):
        branch = RelatedFilter(BranchLeaf, field_name="branch")

        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"]}

    class BookRoot(FilterSet):
        shelf = RelatedFilter(ShelfHop, field_name="shelf")

        class Meta:
            model = models.Book
            fields = {"title": ["exact"]}

    return BookRoot


_SHARED_HOP_SHAPES: dict[str, tuple[JSONObject, tuple[str, ...]]] = {
    "branch-and-flat": (
        {"shelves": {"some": {"code": "match"}}, "shelves__code": "match"},
        ("Shelf",),
    ),
    "branch-and-projected": (
        {"shelves": {"some": {"code": "match"}}, "shelves__code_is": "match"},
        ("Shelf",),
    ),
    "branch-in-each-arm": (
        {
            "shelves": {"some": {"code": "match"}},
            "or_": [{"shelves": {"some": {"code": "match"}}}, {"shelves__code": "match"}],
            "and_": [{"not_": {"shelves": {"some": {"topic": "closed"}}}}],
        },
        ("Shelf",),
    ),
    "two-level-branch-and-flat": (
        {"shelf": {"branch": {"name": "alpha"}}, "shelf__branch__name": "alpha"},
        ("Shelf", "Branch"),
    ),
    "two-level-walked-and-flat": (
        {"shelf": {"branch__name": "alpha"}, "shelf__branch__name": "alpha"},
        ("Shelf", "Branch"),
    ),
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("transport", ["sync", "async", "async-only"])
@pytest.mark.parametrize("shape", list(_SHARED_HOP_SHAPES))
def test_one_declared_hop_runs_its_target_scope_once_however_many_branches_and_leaves_walk_it(
    shape: str,
    transport: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """Nested branches, logical arms and flat leaves walking one declaration share its target scope.

    Each declared hop's target ``get_queryset`` runs once per request at every
    nesting level, and its one database read is the request's only ``Genre``
    statement per hop, on ``apply_sync`` and on ``apply_async`` with a sync or
    an ``async def`` hook.
    """
    _world()
    where, expected_runs = _SHARED_HOP_SHAPES[shape]
    runs: list[str] = []
    asynchronous = transport == "async-only"
    books = shape.startswith("two-level")
    targets = (
        _counted_target(models.Shelf, runs, asynchronous=asynchronous),
        *((_counted_target(models.Branch, runs, asynchronous=asynchronous),) if books else ()),
    )
    wire = "sync" if transport == "sync" else "async"
    schema = (
        _holder(_book_filter(), model=models.Book, label="title", targets=targets, transport=wire)
        if books
        else _holder(_branch_filter(), targets=targets, transport=wire)
    )
    sql = record_compiled_sql()
    payload = _post(schema, where, label="title" if books else "name", transport=wire)
    universe = ("alpha", "beta") if books else ("alpha", "beta", "gamma")
    assert payload == _expected(["alpha"], universe=universe), payload
    assert runs == list(expected_runs)
    assert len(_table_sql(sql, "library_genre")) == len(expected_runs), sql


def _full_consumer_form_payload(*, direct: bool) -> JSONObject:
    """Post ``{}`` to a set whose ``get_form_class`` is upstream's, over a required child copy."""
    _world()

    class RequiredShelf(FilterSet):
        code_required = CharFilter(field_name="code", required=True)

        class Meta:
            model = models.Shelf
            fields = {"topic": ["exact"]}

    class FullConsumerForm(FilterSet):
        shelves = RelatedFilter(RequiredShelf, field_name="shelves")

        class Meta:
            model = models.Branch
            fields = {"name": ["exact"]}

        @override
        def get_form_class(self) -> type[forms.Form]:
            return BaseFilterSet.get_form_class(self)

    return _post(_holder(FullConsumerForm, targets=(_target(),), direct=direct), {})


@pytest.mark.django_db
def test_a_full_consumer_form_keeps_its_required_copy_validation_contract() -> None:
    """Apply refuses the required unnamed field the full consumer form holds.

    A direct queryset keeps upstream's invalid-form rows
    (``test_a_full_consumer_form_queryset_keeps_upstreams_rows_for_an_invalid_form``).
    """
    payload = _full_consumer_form_payload(direct=False)
    assert json_at(payload, "data") is None, payload
    errors = json_list(payload, "errors")
    assert len(errors) == 1, payload
    assert json_at(errors[0], "message") == "Invalid filter input", payload
    assert json_at(errors[0], "path") == ["rows"], payload
    assert json_at(errors[0], "extensions") == {
        "code": "FILTER_INVALID",
        "errors": {
            "shelves__code_required": [
                {"message": "This field is required.", "code": "required"},
            ],
        },
    }, payload


@pytest.mark.django_db
def test_a_full_consumer_form_queryset_keeps_upstreams_rows_for_an_invalid_form() -> None:
    """A direct ``.qs`` over the same invalid form answers every row, as django-filter does."""
    payload = _full_consumer_form_payload(direct=True)
    assert payload == _expected(["alpha", "beta", "gamma"]), payload


@pytest.mark.django_db
def test_a_consumer_meta_form_reads_the_named_copy_without_binding_its_required_sibling() -> None:
    """A real form clean method consumes the named child value while the absent required copy stays absent."""
    _world()

    class ReadingForm(forms.Form):
        @override
        def clean(self) -> dict[str, object]:
            cleaned: dict[str, object] = self.cleaned_data
            if cleaned.get("shelves__code") != "MATCH" or "shelves__code_required" in cleaned:
                raise forms.ValidationError(
                    "The copied fields were not scoped to the supplied key.",
                )
            cleaned["shelves__code"] = "match"
            return cleaned

    class ShelfChild(FilterSet):
        code_required = CharFilter(field_name="code", required=True)

        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"]}

    class OwnForm(FilterSet):
        shelves = RelatedFilter(ShelfChild, field_name="shelves")

        class Meta:
            model = models.Branch
            fields = {"name": ["exact"]}
            form = ReadingForm

    payload = _post(_holder(OwnForm, targets=(_target(),)), {"shelves__code": "MATCH"})
    assert payload == _expected(["alpha"]), payload


def _desk_world() -> None:
    _world()
    for branch in models.Branch.objects.exclude(name="gamma"):
        models.CirculationDesk.objects.create(
            branch=branch,
            shelf=branch.shelves.get(),
            name=branch.name,
        )


@pytest.mark.django_db
@pytest.mark.parametrize("direct", [False, True], ids=["pipeline", "direct-form"])
@pytest.mark.parametrize(
    ("edit", "names"),
    [(False, []), (True, ["alpha"])],
    ids=["unchanged", "instance-edit"],
)
def test_a_consumer_constructor_edits_the_same_deferred_copy_the_request_runs(
    names: list[str],
    *,
    direct: bool,
    edit: bool,
) -> None:
    """An instance's iexact edit survives settlement; the unchanged sibling stays case sensitive."""
    _desk_world()

    class RingBranch(FilterSet):
        desks = RelatedFilter(lambda: RingDesk, field_name="circulation_desks")

        class Meta:
            model = models.Branch
            fields = {"name": ["exact"]}

    class RingDesk(FilterSet):
        shelf = RelatedFilter(lambda: RingShelf, field_name="shelf")

        class Meta:
            model = models.CirculationDesk
            fields = {"name": ["exact"]}

    class RingShelf(FilterSet):
        branch = RelatedFilter(RingBranch, field_name="branch")

        class Meta:
            model = models.Shelf
            fields = {"code": ["exact"]}

    class ConsumerConstructor(RingBranch):
        @override
        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)
            if edit:
                self.filters["desks__shelf__code"].lookup_expr = "iexact"

    desk = type(
        "PlainDesk",
        (DjangoType,),
        {"Meta": type("Meta", (), {"model": models.CirculationDesk, "fields": ("name",)})},
    )
    schema = _holder(ConsumerConstructor, targets=(_target(), desk), direct=direct)
    payload = _post(schema, {"desks__shelf__code": "MATCH"})
    assert payload == _expected(names), payload


@pytest.mark.django_db
@pytest.mark.parametrize("direct", [False, True], ids=["pipeline", "direct-form"])
def test_a_child_date_split_onto_its_select_keys_by_a_constructor_stays_supplied(
    *,
    direct: bool,
) -> None:
    """A ``SelectDateWidget`` reads its year, month and day keys, so they name the flat copy.

    The constructor moves the supplied child date onto the keys the widget reads, which
    Django cleans to the same date, so the copy filters to the one ticket whose venue
    opened then.
    """
    openings = (
        ("t-a", datetime.date(2024, 1, 1)),
        ("t-b", datetime.date(2024, 2, 2)),
        ("t-c", None),
    )
    for code, opened in openings:
        venue = models.Venue.objects.create(name=code, opened_on=opened)
        models.RepairTicket.objects.create(code=code, venue=venue)

    class VenueFilter(FilterSet):
        opened = DateFilter(field_name="opened_on", widget=forms.SelectDateWidget)

        class Meta:
            model = models.Venue
            fields = []

    class TicketFilter(FilterSet):
        venue = RelatedFilter(VenueFilter, field_name="venue")

        class Meta:
            model = models.RepairTicket
            fields = []

        @override
        def __init__(
            self,
            data: Mapping[str, object] | None = None,
            queryset: QuerySet[Model] | None = None,
            *,
            request: HttpRequest | None = None,
            prefix: str | None = None,
        ) -> None:
            if data is not None and "venue__opened" in data:
                split = dict(data)
                day = datetime.date.fromisoformat(str(split.pop("venue__opened")))
                split["venue__opened_year"] = str(day.year)
                split["venue__opened_month"] = str(day.month)
                split["venue__opened_day"] = str(day.day)
                data = split
            super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)

    venue = type(
        "PlainVenue",
        (DjangoType,),
        {"Meta": type("Meta", (), {"model": models.Venue, "fields": ("name",)})},
    )
    schema = _holder(
        TicketFilter,
        model=models.RepairTicket,
        label="code",
        targets=(venue,),
        direct=direct,
    )
    payload = _post(schema, {"venue__opened": "2024-01-01"}, label="code")
    assert payload == _expected(["t-a"], universe=("t-a", "t-b", "t-c")), payload


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["field-empty-value", "checkbox-false"])
def test_an_omitted_parent_owned_walked_leaf_uses_its_actual_upstream_form_default(
    kind: str,
) -> None:
    """An own form default constrains visible shelves while the independent root field keeps all rows."""
    _world()
    base = _branch_filter()
    declaration = (
        CharFilter(field_name="shelves__code", empty_value="match")
        if kind == "field-empty-value"
        else BooleanFilter(
            field_name="shelves__topic",
            lookup_expr="isnull",
            widget=forms.CheckboxInput,
        )
    )
    parent = type("BranchOwnDefault", (base,), {"own": declaration})
    payload = _post(_holder(parent, targets=(_target(),)), {})
    assert payload == _expected(["alpha"]), payload
