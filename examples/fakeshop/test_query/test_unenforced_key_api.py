"""An id-only forward relation over a key the database does not enforce answers as its join does.

A ``db_constraint=False`` foreign key or one-to-one key can store a value no target row
holds. ``{ loose { id } }`` over such a key keeps the join FK-id elision skips, so a stored
value naming no row answers ``null``, as ``{ loose { id name } }`` and the unoptimized schema
answer, and a value naming a row answers that row's id; a plain or a Relay target, sync and
async. An id-only selection over an enforced key still elides to one statement with no join.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest
import strawberry
from django.db import connection
from django.db import models as db_models
from django.db.models import QuerySet
from django.test.utils import CaptureQueriesContext
from graphql_client import JSONObject, SchemaMount, graphql_payload, response_json
from strategy_schemas import make_django_type
from strawberry.types.base import StrawberryList
from typing_extensions import override

from django_strawberry_framework import (
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.testing.relay import global_id_for
from tests._idioms import model_tables

if TYPE_CHECKING:
    from django.db.models.expressions import Combinable

pytestmark = [pytest.mark.usefixtures("private_registry"), pytest.mark.django_db(transaction=True)]

_MOUNT = SchemaMount(__name__, "graphql-unenforced/", async_route="graphql-unenforced-async/")
urlpatterns = _MOUNT.urlpatterns

#: A stored key no target row holds.
MISSING = 999


class LooseKeyTarget(db_models.Model):
    """The row every key of ``LooseKeyHolder`` points at."""

    # Typed here: django-stubs types ``Model.pk`` as ``Any``. ``None`` until the row is saved.
    pk: int | None

    name: db_models.TextField[str | Combinable, str] = db_models.TextField()

    class Meta:
        app_label = "library"
        managed = False
        db_table = "loose_key_target"

    @override
    def __str__(self) -> str:
        return self.name


class LooseKeyHolder(db_models.Model):
    """A row keyed onto ``LooseKeyTarget`` by unenforced and enforced keys."""

    name: db_models.TextField[str | Combinable, str] = db_models.TextField()
    loose: db_models.ForeignKey[LooseKeyTarget | Combinable | None, LooseKeyTarget | None] = (
        db_models.ForeignKey(
            LooseKeyTarget,
            null=True,
            on_delete=db_models.DO_NOTHING,
            db_constraint=False,
            related_name="+",
        )
    )
    loose_one: db_models.OneToOneField[
        LooseKeyTarget | Combinable | None,
        LooseKeyTarget | None,
    ] = db_models.OneToOneField(
        LooseKeyTarget,
        null=True,
        on_delete=db_models.DO_NOTHING,
        db_constraint=False,
        related_name="+",
    )
    enforced: db_models.ForeignKey[LooseKeyTarget | Combinable | None, LooseKeyTarget | None] = (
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
