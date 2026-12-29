"""An id-only forward relation over a key the database does not enforce answers as its join does.

A ``db_constraint=False`` foreign key or one-to-one key can store a value no target row
holds. ``{ loose { id } }`` over such a key keeps the join FK-id elision skips, so a stored
value naming no row answers ``null``, as ``{ loose { id name } }`` and the unoptimized schema
answer, and a value naming a row answers that row's id; a plain or a Relay target, sync and
async. An id-only selection over an enforced key still elides to one statement with no join.
A cascade over such a key drops the row whose stored value names no target row, as it drops one
on a hidden target.
"""

from __future__ import annotations

import asyncio

import pytest
import strawberry
from django.db import connection
from django.db import models as db_models
from django.db.models import QuerySet
from django.test.utils import CaptureQueriesContext
from graphql_client import (
    JSONObject,
    RecordCompiledSql,
    SchemaMount,
    graphql_payload,
    order_free,
    response_json,
)
from strategy_schemas import make_django_type
from strawberry.types.base import StrawberryList
from typing_extensions import override

from django_strawberry_framework import (
    DjangoListField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    aapply_cascade_permissions,
    apply_cascade_permissions,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.testing.relay import global_id_for
from tests._idioms import model_tables

pytestmark = [pytest.mark.usefixtures("private_registry"), pytest.mark.django_db(transaction=True)]

_MOUNT = SchemaMount(__name__, "graphql-unenforced/", async_route="graphql-unenforced-async/")
urlpatterns = _MOUNT.urlpatterns

#: A stored key no target row holds.
MISSING = 999


class LooseKeyTarget(db_models.Model):
    """The row every key of ``LooseKeyHolder`` points at."""

    # Typed here: django-stubs types ``Model.pk`` as ``Any``. ``None`` until the row is saved.
    pk: int | None

    name: db_models.TextField[str, str] = db_models.TextField()

    class Meta:
        app_label = "library"
        managed = False
        db_table = "loose_key_target"

    @override
    def __str__(self) -> str:
        return self.name


class LooseKeyHolder(db_models.Model):
    """A row keyed onto ``LooseKeyTarget`` by unenforced and enforced keys."""

    name: db_models.TextField[str, str] = db_models.TextField()
    loose: db_models.ForeignKey[LooseKeyTarget | None, LooseKeyTarget | None] = (
        db_models.ForeignKey(
            LooseKeyTarget,
            null=True,
            on_delete=db_models.DO_NOTHING,
            db_constraint=False,
            related_name="+",
        )
    )
    loose_one: db_models.OneToOneField[
        LooseKeyTarget | None,
        LooseKeyTarget | None,
    ] = db_models.OneToOneField(
        LooseKeyTarget,
        null=True,
        on_delete=db_models.DO_NOTHING,
        db_constraint=False,
        related_name="+",
    )
    enforced: db_models.ForeignKey[LooseKeyTarget | None, LooseKeyTarget | None] = (
        db_models.ForeignKey(
            LooseKeyTarget,
            null=True,
            on_delete=db_models.DO_NOTHING,
            related_name="+",
        )
    )

    class Meta:
        app_label = "library"
        managed = False
        db_table = "loose_key_holder"

    @override
    def __str__(self) -> str:
        return self.name


def _schemas(*, node: bool) -> tuple[DjangoSchema, DjangoSchema, type[DjangoType]]:
    """The optimized and unoptimized schemas over the holders, and the target type."""
    target_type = make_django_type("LooseKeyTargetType", LooseKeyTarget, ("id", "name"), node=node)
    holder_type = make_django_type(
        "LooseKeyHolderType",
        LooseKeyHolder,
        (
            "id",
            "name",
            "loose",
            "loose_one",
            "enforced",
        ),
        node=False,
    )

    @strawberry.type
    class Query:
        def _holders(self) -> QuerySet[LooseKeyHolder]:
            return LooseKeyHolder.objects.order_by("pk")

        holders: QuerySet[LooseKeyHolder] = strawberry.field(
            resolver=_holders,
            graphql_type=StrawberryList(holder_type),
        )

    finalize_django_types()
    optimizer = DjangoOptimizerExtension()
    optimized = DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )
    return optimized, DjangoSchema(query=Query, config=strawberry_config()), target_type


def _seed() -> LooseKeyTarget:
    """One holder whose keys name the target row, one whose loose keys name no row."""
    target = LooseKeyTarget.objects.create(name="target")
    _ = LooseKeyHolder.objects.create(name="kept", loose=target, loose_one=target, enforced=target)
    _ = LooseKeyHolder.objects.create(name="dangling", loose_id=MISSING, loose_one_id=MISSING)
    return target


def _post(schema: DjangoSchema, query: str) -> tuple[JSONObject, list[str]]:
    """The sync view's payload for ``query`` and the SQL it ran."""
    with _MOUNT.serving(schema), CaptureQueriesContext(connection) as captured:
        payload = graphql_payload(query, url="/graphql-unenforced/")
    return payload, [statement["sql"] for statement in captured.captured_queries]


def _reads(statements: list[str], table: str) -> list[str]:
    """The statements whose ``FROM`` is ``table``."""
    return [sql for sql in statements if f'FROM "{table}"' in sql]


def _naming(statements: list[str], table: str) -> list[str]:
    """The statements that read ``table`` anywhere, as their ``FROM`` or a join."""
    return [sql for sql in statements if f'"{table}"' in sql]


async def _post_async(schema: DjangoSchema, query: str) -> JSONObject:
    """The async view's payload for ``query``."""
    with _MOUNT.serving(schema):
        result = await AsyncTestClient(path="/graphql-unenforced-async/").query(
            query,
            assert_no_errors=False,
        )
    return response_json(result.response)


@pytest.mark.parametrize("target_kind", ["plain", "relay"])
@pytest.mark.parametrize("relation", ["loose", "looseOne"])
def test_an_id_only_relation_over_an_unenforced_key_answers_as_its_join(
    relation: str,
    target_kind: str,
) -> None:
    """A stored key naming no row answers ``null``; one naming a row answers its id."""
    with model_tables(LooseKeyTarget, LooseKeyHolder):
        target = _seed()
        node = target_kind == "relay"
        optimized, unoptimized, target_type = _schemas(node=node)
        id_only = f"{{ holders {{ name {relation} {{ id }} }} }}"
        kept_id = global_id_for(target_type, target.pk) if node else target.pk
        expected = {
            "data": {
                "holders": [
                    {"name": "kept", relation: {"id": kept_id}},
                    {"name": "dangling", relation: None},
                ],
            },
        }

        payload, statements = _post(optimized, id_only)
        joined, _ = _post(optimized, f"{{ holders {{ name {relation} {{ id name }} }} }}")
        plain, _ = _post(unoptimized, id_only)
        served_async = asyncio.run(_post_async(optimized, id_only))

        assert payload == expected
        assert plain == expected
        assert served_async == expected
        assert joined == {
            "data": {
                "holders": [
                    {"name": "kept", relation: {"id": kept_id, "name": "target"}},
                    {"name": "dangling", relation: None},
                ],
            },
        }
        holder_reads = _reads(statements, "loose_key_holder")
        assert len(holder_reads) == 1, statements
        assert _naming(statements, "loose_key_target") == holder_reads, statements


def test_an_id_only_relation_over_an_enforced_key_is_read_off_the_source_row() -> None:
    """The enforced key's id is the stored value: one statement, no join."""
    with model_tables(LooseKeyTarget, LooseKeyHolder):
        target = _seed()
        optimized, _, _ = _schemas(node=False)

        payload, statements = _post(optimized, "{ holders { name enforced { id } } }")

        assert payload == {
            "data": {
                "holders": [
                    {"name": "kept", "enforced": {"id": target.pk}},
                    {"name": "dangling", "enforced": None},
                ],
            },
        }
        holder_reads = _reads(statements, "loose_key_holder")
        assert len(holder_reads) == 1, statements
        assert "JOIN" not in holder_reads[0].upper(), statements
        assert _naming(statements, "loose_key_target") == [], statements


def _answer(schema: DjangoSchema, query: str, mode: str) -> JSONObject:
    """The sync or async view's payload for ``query``."""
    if mode == "async":
        return asyncio.run(_post_async(schema, query))
    return _post(schema, query)[0]


def _hide_the_hidden(
    _cls: type[DjangoType],
    queryset: QuerySet[db_models.Model],
    _info: object,
) -> QuerySet[db_models.Model]:
    return queryset.exclude(name="hidden")


@pytest.mark.parametrize("relation", ["loose", "loose_one"])
@pytest.mark.parametrize("mode", ["sync", "async"])
def test_a_cascade_over_a_nullable_unenforced_key_drops_a_key_naming_no_row(
    relation: str,
    mode: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """Rows on a visible target and rows on none stay; a hidden and a missing target drop theirs."""

    def cascade(
        cls: type[DjangoType],
        queryset: QuerySet[db_models.Model],
        info: object,
    ) -> object:
        run = aapply_cascade_permissions if mode == "async" else apply_cascade_permissions
        return run(cls, queryset, info, fields=[relation])

    with model_tables(LooseKeyTarget, LooseKeyHolder):
        _ = _seed()
        hidden = LooseKeyTarget.objects.create(name="hidden")
        _ = LooseKeyHolder.objects.create(name="on hidden", loose=hidden, loose_one=hidden)
        _ = LooseKeyHolder.objects.create(name="unlinked")
        _ = make_django_type(
            "CascadeTargetType",
            LooseKeyTarget,
            ("id",),
            node=False,
            namespace_extra={"get_queryset": classmethod(_hide_the_hidden)},
        )
        holder_type = make_django_type(
            "CascadeHolderType",
            LooseKeyHolder,
            ("id", "name"),
            node=False,
            namespace_extra={"get_queryset": classmethod(cascade)},
        )
        finalize_django_types()
        query = strawberry.type(
            type(
                "Query",
                (),
                {
                    "__annotations__": {"holders": list[holder_type]},
                    "holders": DjangoListField(holder_type),
                },
            ),
        )
        schema = DjangoSchema(query=query, config=strawberry_config())
        document = "{ holders { name } }"

        recorded = record_compiled_sql()

        payload = _answer(schema, document, mode)

        assert order_free(payload) == {
            "data": {"holders": [{"name": "kept"}, {"name": "unlinked"}]},
        }
        assert len(recorded) == 1, recorded
