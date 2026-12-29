"""Native HTTP relation verdicts needing MTI-forward-M2M or composite-key parents.

The shipped Venue chain inherits a reverse M2M. Django's ancestor-prefetch
behavior requires a forward M2M on an MTI parent, so these requests use real
function-local models and temporary tables through the shared fixture builder.
A holder preserves that consumer declaration without changing the shipped Venue
contract. Both visibility-hook and identity-hook verdicts use the native view.
Under ``strictness="warn"`` / ``"raise"`` the ancestor-served list runs no query and
is not reported, unless a target hook re-reads it per parent. The ancestor's rows are
served whether the project prefetched them or the optimizer planned them.

The composite-parent request reuses the existing Rp fixture: its explicit scalar
NodeID lets the consumer publish a composite-PK parent, while the reverse
ForeignObject has two carriers and cannot use one-column window partitioning.
The shipped ShelfLabel shape has a scalar-PK parent and cannot pin that projection.
The same fixture carries the composite-key update: no fakeshop model has a composite
primary key, so a holder update over ``RpCompositeParent`` pins its generated input.
"""

import contextlib
import json
from collections.abc import Mapping

import django
import pytest
import strawberry
from asgiref.sync import sync_to_async
from django.db import connection
from django.db.models import Manager, Model, QuerySet, Window
from django.db.models.functions import RowNumber
from django.db.models.lookups import Exact
from django.test.utils import CaptureQueriesContext
from graphql_client import (
    JSONObject,
    RecordCompiledSql,
    SchemaMount,
    json_list,
    json_str,
    response_json,
)
from strategy_schemas import build_strategy_schema, make_django_type
from strawberry import relay
from strawberry.relay import NodeID
from typing_extensions import override

from django_strawberry_framework import (
    DjangoListField,
    DjangoMutation,
    DjangoMutationField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    OptimizerHint,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.testing import AsyncTestClient
from tests._idioms import PingQuery
from tests._mti_relations import (
    create_mti_tag_tables,
    declare_mti_tag_models,
    drop_mti_tag_tables,
    mti_tag_schema,
    seed_mti_tags,
)
from tests._relation_fixtures import RpCompositeChild, RpCompositeParent, relation_fixture_tables

pytestmark = pytest.mark.usefixtures("private_registry")


_MOUNT = SchemaMount(
    __name__,
    "graphql-mti-composite/",
    async_route="graphql-mti-composite-async/",
)
urlpatterns = _MOUNT.urlpatterns


_post = _MOUNT.payload


async def _post_async(
    schema: DjangoSchema,
    document: str,
    variables: Mapping[str, object] | None = None,
) -> JSONObject:
    with _MOUNT.serving(schema):
        result = await AsyncTestClient().query(
            document,
            variables=variables,
            assert_no_errors=False,
            url="/graphql-mti-composite-async/",
        )
    assert result.response.status_code == 200
    return response_json(result.response)


def _selects_from(statements: list[str], table: str) -> list[str]:
    """Match the statement's first FROM, excluding JOIN/subquery mentions of a table."""
    return [
        sql
        for sql in statements
        if " FROM " in sql and sql.split(" FROM ", 1)[1].startswith(f'"{table}"')
    ]


def _expected_shops(first_shop_tags: list[str]) -> JSONObject:
    return {
        "data": {
            "shops": [
                {"name": "One", "tags": [{"name": name} for name in first_shop_tags]},
                {"name": "Two", "tags": [{"name": "Beta"}]},
            ],
        },
    }


def _assert_mti_cost(statements: list[str], *, tag_reads: int) -> None:
    assert len(_selects_from(statements, "resolvers_mti_place")) == 1, statements
    assert len(_selects_from(statements, "resolvers_mti_shop")) == 2, statements
    assert len(_selects_from(statements, "resolvers_mti_tag")) == tag_reads, statements
    assert all("COUNT(" not in sql.upper() for sql in statements), statements


_MTI_TAGS_QUERY = "{ shops { name tags { name } } }"


_DJANGO_REUSES_ANCESTOR_PREFETCH = django.VERSION >= (6, 0)
_ANCESTOR_PREFETCH_ONLY = pytest.mark.skipif(
    not _DJANGO_REUSES_ANCESTOR_PREFETCH,
    reason="Django below 6.0 queries a child's M2M instead of reusing its ancestor prefetch",
)


@pytest.mark.parametrize(
    ("hide_prefix", "first_shop_tags", "tag_reads"),
    [
        pytest.param(
            None,
            ["Alpha", "Beta", "Hidden"],
            1,
            id="no-visibility-hook-ancestor-reused",
            marks=pytest.mark.skipif(
                not _DJANGO_REUSES_ANCESTOR_PREFETCH,
                reason="Django below 6.0 queries a child's M2M instead of its ancestor prefetch",
            ),
        ),
        pytest.param(
            None,
            ["Alpha", "Beta", "Hidden"],
            3,
            id="no-visibility-hook-queried-again",
            marks=pytest.mark.skipif(
                _DJANGO_REUSES_ANCESTOR_PREFETCH,
                reason="Django 6.0 and later reuse the ancestor prefetch",
            ),
        ),
        pytest.param("Hidden", ["Alpha", "Beta"], 3, id="unplanned-visibility-reread"),
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_async_forward_m2m_reads_an_mti_ancestor_prefetch_over_http(
    hide_prefix: str | None,
    first_shop_tags: list[str],
    tag_reads: int,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """An ancestor-served list remains async-safe, and a hook rechecks only its hidden rows.

    The identity-hook control serves Hidden; the hiding hook must remove it
    while retaining Alpha/Beta and the second parent's Beta. Below Django 6.0
    the upstream manager does not reuse an ancestor's cache, but wire data and
    hook visibility still hold; the table-specific cost reflects that tier.
    """
    tag_model, place_model, shop_model = declare_mti_tag_models()
    models_in_order = (tag_model, place_model, shop_model)
    await sync_to_async(create_mti_tag_tables)(*models_in_order)
    try:
        await sync_to_async(seed_mti_tags)(tag_model, shop_model)
        schema = await sync_to_async(mti_tag_schema)(
            tag_model,
            place_model,
            shop_model,
            hide_prefix=hide_prefix,
            run_async=True,
        )
        statements = record_compiled_sql()

        payload = await _post_async(schema, _MTI_TAGS_QUERY)

        assert payload == _expected_shops(first_shop_tags)
        _assert_mti_cost(statements, tag_reads=tag_reads)
    finally:
        await sync_to_async(drop_mti_tag_tables)(*models_in_order)


@_ANCESTOR_PREFETCH_ONLY
@pytest.mark.django_db(transaction=True)
def test_sync_forward_m2m_reuses_the_mti_ancestor_prefetch_over_http() -> None:
    """Both shops serve exact ordered tags with one shared tag read and no per-child requery."""
    tag_model, place_model, shop_model = declare_mti_tag_models()
    models_in_order = (tag_model, place_model, shop_model)
    create_mti_tag_tables(*models_in_order)
    try:
        seed_mti_tags(tag_model, shop_model)
        schema = mti_tag_schema(tag_model, place_model, shop_model, run_async=False)

        with CaptureQueriesContext(connection) as captured:
            payload = _post(schema, _MTI_TAGS_QUERY)

        assert payload == _expected_shops(["Alpha", "Beta", "Hidden"])
        _assert_mti_cost([entry["sql"] for entry in captured], tag_reads=1)
    finally:
        drop_mti_tag_tables(*models_in_order)


@_ANCESTOR_PREFETCH_ONLY
@pytest.mark.django_db(transaction=True)
def test_the_tags_an_mti_ancestor_prefetched_through_a_windowed_manager_are_served_over_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A window filter in the tags' default manager refuses no rows a prefetch already loaded."""

    class FirstTag(Manager[Model]):
        @override
        def get_queryset(self) -> QuerySet[Model]:
            return super().get_queryset().filter(Exact(Window(RowNumber(), order_by="name"), 1))

    tag_model, place_model, shop_model = declare_mti_tag_models()
    models_in_order = (tag_model, place_model, shop_model)
    create_mti_tag_tables(*models_in_order)
    try:
        manager = FirstTag()
        manager.model = tag_model
        manager.name = "_default_manager"
        monkeypatch.setitem(vars(tag_model._meta), "default_manager", manager)
        seed_mti_tags(tag_model, shop_model)
        schema = mti_tag_schema(tag_model, place_model, shop_model, run_async=False)

        payload = _post(schema, _MTI_TAGS_QUERY)

        shops: list[JSONObject] = [
            {"name": "One", "tags": [{"name": "Alpha"}]},
            {"name": "Two", "tags": []},
        ]
        assert payload == {"data": {"shops": shops}}
    finally:
        drop_mti_tag_tables(*models_in_order)


@_ANCESTOR_PREFETCH_ONLY
@pytest.mark.django_db(transaction=True)
def test_a_list_reads_the_tags_the_optimizer_loaded_for_its_mti_ancestor_over_http() -> None:
    """A shop's tags, which its type leaves unplanned, are the ones planned for the place above."""
    tag_model, place_model, shop_model = declare_mti_tag_models()
    models_in_order = (tag_model, place_model, shop_model)
    create_mti_tag_tables(*models_in_order)
    try:
        seed_mti_tags(tag_model, shop_model)

        _ = make_django_type("MtiTagType", tag_model, ("id", "name"), node=False)
        _ = make_django_type(
            "MtiShopType",
            shop_model,
            ("id", "tags"),
            node=False,
            meta_extra={"optimizer_hints": {"tags": OptimizerHint.SKIP}},
        )
        place_type = make_django_type(
            "MtiPlaceType",
            place_model,
            ("id", "tags", "mtishop"),
            node=False,
        )

        def places(_root: object, _info: object) -> QuerySet[Model]:
            return place_model.objects.order_by("name")

        annotations = {"places": list[place_type]}
        roots = {
            "__annotations__": annotations,
            "places": DjangoListField(place_type, resolver=places),
        }
        query = strawberry.type(type("Query", (), roots))
        finalize_django_types()
        schema = build_strategy_schema(query, "windowed", schema_class=DjangoSchema)

        with CaptureQueriesContext(connection) as captured:
            payload = _post(schema, "{ places { tags { name } mtishop { tags { name } } } }")

        one: list[JSONObject] = [{"name": "Alpha"}, {"name": "Beta"}, {"name": "Hidden"}]
        two: list[JSONObject] = [{"name": "Beta"}]
        assert payload == {
            "data": {
                "places": [
                    {"tags": one, "mtishop": {"tags": one}},
                    {"tags": two, "mtishop": {"tags": two}},
                ],
            },
        }
        statements = [entry["sql"] for entry in captured]
        assert len(_selects_from(statements, "resolvers_mti_tag")) == 1, statements
    finally:
        drop_mti_tag_tables(*models_in_order)


@_ANCESTOR_PREFETCH_ONLY
@pytest.mark.parametrize(
    (
        "mode",
        "hide_prefix",
        "warnings",
        "first_shop_tags",
        "tag_reads",
    ),
    [
        pytest.param("warn", None, [], ["Alpha", "Beta", "Hidden"], 1, id="warn-no-hook"),
        pytest.param("raise", None, [], ["Alpha", "Beta", "Hidden"], 1, id="raise-no-hook"),
        pytest.param(
            "warn",
            "Hidden",
            ["Potential N+1 on tags"] * 2,
            ["Alpha", "Beta"],
            3,
            id="warn-hook",
        ),
    ],
)
@pytest.mark.django_db(transaction=True)
def test_strictness_reports_an_mti_ancestor_served_m2m_only_when_its_read_queries_over_http(
    mode: str,
    hide_prefix: str | None,
    warnings: list[str],
    first_shop_tags: list[str],
    tag_reads: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unplanned M2M the ancestor's prefetch serves is reported only when its read queries.

    Without a target hook the served rows run no query and nothing is reported under
    ``"warn"`` or ``"raise"``. A ``get_queryset`` hook re-reads each parent's tags
    through the boundary, one query per parent, and under ``"warn"`` each is reported
    while the hook's rows are served.
    """
    tag_model, place_model, shop_model = declare_mti_tag_models()
    models_in_order = (tag_model, place_model, shop_model)
    create_mti_tag_tables(*models_in_order)
    try:
        seed_mti_tags(tag_model, shop_model)
        schema = mti_tag_schema(
            tag_model,
            place_model,
            shop_model,
            hide_prefix=hide_prefix,
            strictness=mode,
            run_async=False,
        )

        with (
            caplog.at_level("WARNING", logger="django_strawberry_framework"),
            CaptureQueriesContext(connection) as captured,
        ):
            payload = _post(schema, _MTI_TAGS_QUERY)

        assert [m for m in caplog.messages if m.startswith("Potential N+1 on ")] == warnings
        assert payload == _expected_shops(first_shop_tags)
        _assert_mti_cost([entry["sql"] for entry in captured], tag_reads=tag_reads)
    finally:
        drop_mti_tag_tables(*models_in_order)


@_ANCESTOR_PREFETCH_ONLY
@pytest.mark.django_db(transaction=True)
def test_strictness_raise_refuses_an_mti_ancestor_served_m2m_a_target_hook_re_reads_over_http(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Under ``"raise"`` a hook's per-parent re-read of an ancestor-served M2M is refused.

    The ``get_queryset`` hook re-reads the first shop's tags through the boundary, so the
    optimizer raises at that field: the default error policy masks the ``OptimizerError``
    to its policy message at ``shops[0].tags``, the whole response ``data`` is null and no
    warning is logged.
    """
    tag_model, place_model, shop_model = declare_mti_tag_models()
    models_in_order = (tag_model, place_model, shop_model)
    create_mti_tag_tables(*models_in_order)
    try:
        seed_mti_tags(tag_model, shop_model)
        schema = mti_tag_schema(
            tag_model,
            place_model,
            shop_model,
            hide_prefix="Hidden",
            strictness="raise",
            run_async=False,
        )

        with caplog.at_level("WARNING", logger="django_strawberry_framework"):
            payload = _post(schema, _MTI_TAGS_QUERY)

        assert [m for m in caplog.messages if m.startswith("Potential N+1 on ")] == []
        correlation_id = json_str(payload, "errors", 0, "extensions", "correlationId")
        assert payload == {
            "data": None,
            "errors": [
                {
                    "message": "An unexpected error occurred.",
                    "locations": [{"line": 1, "column": 16}],
                    "path": ["shops", 0, "tags"],
                    "extensions": {"correlationId": correlation_id},
                },
            ],
        }
    finally:
        drop_mti_tag_tables(*models_in_order)


def _composite_parent_schema() -> DjangoSchema:
    class RpChildNode(DjangoType):
        class Meta:
            model = RpCompositeChild
            fields = ("name",)
            interfaces = (relay.Node,)

    class RpParentNode(DjangoType):
        code: NodeID[str]

        class Meta:
            model = RpCompositeParent
            fields = ("label", "code", "children")
            interfaces = (relay.Node,)

    @strawberry.type
    class Query:
        def _rp_parents(self) -> QuerySet[RpCompositeParent]:
            return RpCompositeParent.objects.order_by("tenant_id", "code")

        rp_parents: QuerySet[RpCompositeParent] = strawberry.field(
            resolver=_rp_parents,
            graphql_type=list[RpParentNode],
        )

    finalize_django_types()
    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=Query,
        types=[RpChildNode],
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )


@pytest.mark.django_db(transaction=True)
def test_composite_parent_reverse_connection_falls_back_per_parent_over_http() -> None:
    """Two-carrier parent links retain exact first-two partitions using two child reads.

    Crossed carrier rows are deliberate unmatched ForeignObject probes: dropping
    either carrier could leak one into a served page. A third admitted A child
    proves first:2, and the separate B parent proves per-parent attachment.
    """
    with relation_fixture_tables(connection):
        RpCompositeParent.objects.create(tenant_id=1, code="A", label="PA")
        RpCompositeParent.objects.create(tenant_id=2, code="B", label="PB")
        RpCompositeChild.objects.create(parent_tenant_id=1, parent_code="B", name="cross-code")
        RpCompositeChild.objects.create(parent_tenant_id=2, parent_code="A", name="cross-tenant")
        for name in ("a-one", "a-two", "a-three"):
            RpCompositeChild.objects.create(parent_tenant_id=1, parent_code="A", name=name)
        RpCompositeChild.objects.create(parent_tenant_id=2, parent_code="B", name="b-one")
        schema = _composite_parent_schema()

        with CaptureQueriesContext(connection) as captured:
            payload = _post(
                schema,
                "{ rpParents { label childrenConnection(first: 2) { "
                "edges { node { name } } pageInfo { hasNextPage } } } }",
            )

        assert payload == {
            "data": {
                "rpParents": [
                    {
                        "label": "PA",
                        "childrenConnection": {
                            "edges": [{"node": {"name": "a-one"}}, {"node": {"name": "a-two"}}],
                            "pageInfo": {"hasNextPage": True},
                        },
                    },
                    {
                        "label": "PB",
                        "childrenConnection": {
                            "edges": [{"node": {"name": "b-one"}}],
                            "pageInfo": {"hasNextPage": False},
                        },
                    },
                ],
            },
        }
        statements = [entry["sql"] for entry in captured]
        parent_sql = _selects_from(statements, "products_rpcompositeparent")
        child_sql = _selects_from(statements, "products_rpcompositechild")
        assert len(parent_sql) == 1, statements
        # Each child read: no window, no count, the page-plus-one limit, both carriers
        # in its WHERE.
        assert [
            (
                "ROW_NUMBER" in sql.upper(),
                "COUNT(" in sql.upper(),
                "LIMIT 3" in sql.upper(),
                '"parent_tenant_id"' in sql.split(" WHERE ", 1)[1],
                '"parent_code"' in sql.split(" WHERE ", 1)[1],
            )
            for sql in child_sql
        ] == [
            (
                False,
                False,
                True,
                True,
                True,
            ),
        ] * 2, child_sql


_COMPOSITE_UPDATE = (
    "mutation($id: ID!, $d: RpCompositeParentPartialInput!){ updateComposite(id: $id, "
    "data: $d){ errors{ field messages codes } } }"
)


def _composite_write_schema() -> DjangoSchema:
    """Mount create and update over the existing composite-key test model."""

    class RpParentRow(DjangoType):
        class Meta:
            model = RpCompositeParent
            fields = ("tenant_id", "code", "label")

    class CreateComposite(DjangoMutation):
        class Meta:
            model = RpCompositeParent
            operation = "create"
            permission_classes = []

    class UpdateComposite(DjangoMutation):
        class Meta:
            model = RpCompositeParent
            operation = "update"
            permission_classes = []

    @strawberry.type
    class Mutation:
        create_composite = DjangoMutationField(CreateComposite)
        update_composite = DjangoMutationField(UpdateComposite)

    del RpParentRow
    finalize_django_types()
    return DjangoSchema(query=PingQuery, mutation=Mutation, config=strawberry_config())


def _composite_update_variables(member: str | None) -> dict[str, object]:
    """Variables relabelling row ``(1, "X")``, re-keying it onto row ``(2, "Y")`` via ``member``."""
    data: dict[str, object] = {"label": "NEW"}
    if member is not None:
        data[member] = {"tenantId": 2, "code": "Y"}[member]
    return {"id": json.dumps([1, "X"]), "d": data}


def _assert_composite_member_refusal(payload: JSONObject, member: str) -> None:
    """Pin the one validation error a composite update naming key ``member`` answers."""
    assert payload["data"] is None, payload
    (error,) = json_list(payload, "errors")
    assert json_str(error, "message").startswith(
        "Variable '$d' has invalid value: Expected value of type "
        f"'RpCompositeParentPartialInput' not to include unknown field '{member}'",
    ), payload


def _composite_rows() -> list[tuple[int, str, str]]:
    return sorted(RpCompositeParent.objects.values_list("tenant_id", "code", "label"))


@pytest.mark.django_db(transaction=True)
def test_composite_key_create_reports_django_duplicate_before_insert_over_http() -> None:
    """Distinct key pairs save and a duplicate reports Django's pre-save validation code."""
    schema = _composite_write_schema()
    document = (
        "mutation($d: RpCompositeParentInput!) {"
        " createComposite(data: $d) { result { label } errors { field codes } } }"
    )
    with relation_fixture_tables(connection):
        written = [
            _post(schema, document, {"d": {"tenantId": 1, "code": code, "label": label}})
            for code, label in (("X", "first"), ("Y", "second"))
        ]
        assert written == [
            {"data": {"createComposite": {"result": {"label": label}, "errors": []}}}
            for label in ("first", "second")
        ]

        with CaptureQueriesContext(connection) as captured:
            duplicate = _post(
                schema,
                document,
                {"d": {"tenantId": 1, "code": "X", "label": "duplicate"}},
            )

        assert duplicate == {
            "data": {
                "createComposite": {
                    "result": None,
                    "errors": [{"field": "__all__", "codes": ["unique_together"]}],
                },
            },
        }
        assert not any(
            query["sql"].startswith('INSERT INTO "products_rpcompositeparent"')
            for query in captured.captured_queries
        )
        assert _composite_rows() == [(1, "X", "first"), (1, "Y", "second")]


_COMPOSITE_MEMBERS = pytest.mark.parametrize("member", ["tenantId", "code"])


@pytest.mark.django_db(transaction=True)
@_COMPOSITE_MEMBERS
def test_composite_key_update_input_offers_no_key_member_over_http(member: str) -> None:
    """An update over a ``CompositePrimaryKey`` model takes its non-key columns and no key member.

    The key's member columns carry ``primary_key=False``, yet a write to one re-keys the
    located row, so the generated update input publishes ``label`` alone: a document naming
    a member fails validation with both rows untouched, and the same update without it
    writes the located row only.
    """
    schema = _composite_write_schema()
    with relation_fixture_tables(connection):
        RpCompositeParent.objects.create(tenant_id=1, code="X", label="OLD")
        RpCompositeParent.objects.create(tenant_id=2, code="Y", label="OTHER")

        described = _post(
            schema,
            '{ __type(name: "RpCompositeParentPartialInput") { inputFields { name } } }',
        )
        assert described == {
            "data": {"__type": {"inputFields": [{"name": "label"}]}},
        }

        refused = _post(schema, _COMPOSITE_UPDATE, _composite_update_variables(member))
        _assert_composite_member_refusal(refused, member)
        assert _composite_rows() == [(1, "X", "OLD"), (2, "Y", "OTHER")]

        written = _post(schema, _COMPOSITE_UPDATE, _composite_update_variables(None))
        assert written == {"data": {"updateComposite": {"errors": []}}}
        assert _composite_rows() == [(1, "X", "NEW"), (2, "Y", "OTHER")]


@pytest.mark.django_db(transaction=True)
@_COMPOSITE_MEMBERS
async def test_async_composite_key_update_input_offers_no_key_member_over_http(
    member: str,
) -> None:
    """The async view serves the same composite update input: no key member, one row written."""
    schema = await sync_to_async(_composite_write_schema)()
    tables = contextlib.ExitStack()
    await sync_to_async(tables.enter_context, thread_sensitive=True)(
        relation_fixture_tables(connection),
    )
    try:
        await RpCompositeParent.objects.acreate(tenant_id=1, code="X", label="OLD")
        await RpCompositeParent.objects.acreate(tenant_id=2, code="Y", label="OTHER")

        refused = await _post_async(schema, _COMPOSITE_UPDATE, _composite_update_variables(member))
        _assert_composite_member_refusal(refused, member)
        assert await sync_to_async(_composite_rows)() == [(1, "X", "OLD"), (2, "Y", "OTHER")]

        written = await _post_async(schema, _COMPOSITE_UPDATE, _composite_update_variables(None))
        assert written == {"data": {"updateComposite": {"errors": []}}}
        assert await sync_to_async(_composite_rows)() == [(1, "X", "NEW"), (2, "Y", "OTHER")]
    finally:
        await sync_to_async(tables.close, thread_sensitive=True)()
