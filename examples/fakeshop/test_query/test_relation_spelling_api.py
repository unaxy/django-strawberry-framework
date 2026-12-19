"""Live HTTP optimizer execution over a reverse one-to-one whose query name and accessor differ.

``SpParent.card`` (``tests/optimizer/_spelling_models.py``) is reached on an
instance and by ``prefetch_related`` as ``card`` and by ``select_related`` and
``only()`` as ``cards``, the name the generated GraphQL field carries. The plan
holds each ledger in the spelling Django reads it in, so a consumer
``Prefetch("card", queryset=...)`` owns the planned ``cards`` JOIN, a consumer
``select_related("cards")`` yields to a planned ``Prefetch("card")``, and a
prefetch or connection window planned beneath the ``cards`` JOIN is looked up
through ``card``.
``SpParent.badge`` names both the same and is the control. Each row compares the
optimized wire with the optimizer-off wire and pins both query counts; the
schemas are served through a holder HTTP mount because fakeshop carries no such relation.
"""

from collections.abc import Callable, Iterator, Mapping

import pytest
import strawberry
from asgiref.sync import sync_to_async
from django.db import connection
from django.db.models import Prefetch, QuerySet
from graphql_client import (
    RecordCompiledSql,
    SchemaMount,
    assert_graphql_success,
    json_object,
    response_json,
    table_reads,
)
from strategy_schemas import make_django_type

from django_strawberry_framework import (
    DjangoListField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import AsyncTestClient
from tests.optimizer._spelling_models import (
    SpBadge,
    SpCard,
    SpGenre,
    SpParent,
    spelling_fixture_tables,
)

pytestmark = [
    pytest.mark.usefixtures("private_registry", "spelling_tables"),
    pytest.mark.django_db(transaction=True),
]


_MOUNT = SchemaMount(__name__, "graphql-spelling/", async_route="graphql-spelling-async/")
#: The prefix every spelling model's table shares: the statements a request records.
_SPELLING_PREFIX = "products_sp"
#: Every spelling table a request can read, through table included.
_SPELLING_TABLES = (
    SpParent._meta.db_table,
    SpCard._meta.db_table,
    SpBadge._meta.db_table,
    SpGenre._meta.db_table,
    SpCard.genres.through._meta.db_table,
)
#: The reads of a request, per spelling table.
_Reads = dict[str, int]


def _reads(**tables: int) -> _Reads:
    """Statements per spelling table: ``tables`` by model name, every other spelling table 0."""
    reads = dict.fromkeys(_SPELLING_TABLES, 0)
    for name, count in tables.items():
        reads[f"products_{name}"] = count
    return reads


#: The root query and one statement on the cards, nothing else.
_PARENT_AND_CARD = _reads(spparent=1, spcard=1)
urlpatterns = _MOUNT.urlpatterns

#: A ``get_queryset`` hook body, bound as a classmethod on the type it narrows.
_Hook = Callable[..., object]


@pytest.fixture
def spelling_tables() -> Iterator[None]:
    """Materialize and seed the split-name fixture tables for one row."""
    with spelling_fixture_tables(connection):
        yield


def _hooks(hook: _Hook | None) -> Mapping[str, object] | None:
    return {"get_queryset": classmethod(hook)} if hook is not None else None


def _schema(
    *,
    optimizer: bool,
    parent_hook: _Hook | None = None,
    card_hook: _Hook | None = None,
) -> DjangoSchema:
    registry.clear()
    make_django_type("SpGenreType", SpGenre, ("id", "name"))
    make_django_type(
        "SpCardType",
        SpCard,
        ("id", "name", "genres"),
        meta_extra={"relation_shapes": {"genres": "both"}},
        namespace_extra=_hooks(card_hook),
    )
    make_django_type("SpBadgeType", SpBadge, ("id", "name"), node=False)
    parent_type = make_django_type(
        "SpParentType",
        SpParent,
        (
            "id",
            "code",
            "cards",
            "badge",
        ),
        node=False,
        namespace_extra=_hooks(parent_hook),
    )
    finalize_django_types()
    query_cls = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"parents": list[parent_type]},
                "parents": DjangoListField(parent_type),
            },
        ),
    )
    extensions = []
    if optimizer:
        extension = DjangoOptimizerExtension(strictness="raise")
        extensions = [lambda: extension]
    return DjangoSchema(query=query_cls, config=strawberry_config(), extensions=extensions)


def _run_sync(
    query: str,
    record_compiled_sql: RecordCompiledSql,
    *,
    optimizer: bool,
    parent_hook: _Hook | None = None,
    card_hook: _Hook | None = None,
) -> tuple[object, _Reads]:
    schema = _schema(optimizer=optimizer, parent_hook=parent_hook, card_hook=card_hook)
    with _MOUNT.serving(schema):
        recorded = record_compiled_sql(_SPELLING_PREFIX)
        data = assert_graphql_success(query, url="/graphql-spelling/")
    return data, table_reads(recorded, *_SPELLING_TABLES)


async def _run_async(
    query: str,
    record_compiled_sql: RecordCompiledSql,
    *,
    optimizer: bool,
    parent_hook: _Hook | None = None,
    card_hook: _Hook | None = None,
) -> tuple[object, _Reads]:
    schema = await sync_to_async(_schema)(
        optimizer=optimizer,
        parent_hook=parent_hook,
        card_hook=card_hook,
    )
    with _MOUNT.serving(schema):
        recorded = record_compiled_sql(_SPELLING_PREFIX)
        result = await AsyncTestClient(path="/graphql-spelling-async/").query(query)
    assert result.response.status_code == 200
    return json_object(response_json(result.response), "data"), table_reads(
        recorded,
        *_SPELLING_TABLES,
    )


def _prefetch_card_without_b(
    _cls: type[DjangoType],
    queryset: QuerySet[SpParent],
    _info: object,
    **_kwargs: object,
) -> QuerySet[SpParent]:
    """The parent hook: ``Prefetch("card")`` over every card but ``CARD-B``."""
    return queryset.prefetch_related(
        Prefetch("card", queryset=SpCard.objects.exclude(name="CARD-B")),
    )


def _prefetch_badge_without_b(
    _cls: type[DjangoType],
    queryset: QuerySet[SpParent],
    _info: object,
    **_kwargs: object,
) -> QuerySet[SpParent]:
    """The control hook: ``Prefetch("badge")`` over every badge but ``BADGE-B``."""
    return queryset.prefetch_related(
        Prefetch("badge", queryset=SpBadge.objects.exclude(name="BADGE-B")),
    )


def _join_cards(
    _cls: type[DjangoType],
    queryset: QuerySet[SpParent],
    _info: object,
    **_kwargs: object,
) -> QuerySet[SpParent]:
    """The parent hook: the consumer's own ``select_related`` JOIN, in query-name spelling."""
    return queryset.select_related("cards")


def _cards_without_b(
    _cls: type[DjangoType],
    queryset: QuerySet[SpCard],
    _info: object,
    **_kwargs: object,
) -> QuerySet[SpCard]:
    """The card type's hook: ``CARD-B`` is not visible."""
    return queryset.exclude(name="CARD-B")


_CARDS_QUERY = "{ parents { code cards { name } } }"
_CARDS_WITHOUT_B = {
    "parents": [
        {"code": "P-A", "cards": {"name": "CARD-A"}},
        {"code": "P-B", "cards": None},
        {"code": "P-C", "cards": None},
    ],
}


def test_consumer_prefetch_by_accessor_owns_the_query_name_join(
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A consumer ``Prefetch("card", queryset=...)`` owns the rows the plan would JOIN as ``cards``.

    The planned ``select_related("cards")`` is withdrawn with its resolver key, so
    the consumer's queryset is the one source of the relation's rows and
    ``CARD-B`` stays hidden: the root query and the consumer's prefetch, as
    without the optimizer.
    """
    expected = _run_sync(
        _CARDS_QUERY,
        record_compiled_sql,
        optimizer=False,
        parent_hook=_prefetch_card_without_b,
    )
    assert expected == (_CARDS_WITHOUT_B, _PARENT_AND_CARD)
    optimized = _run_sync(
        _CARDS_QUERY,
        record_compiled_sql,
        optimizer=True,
        parent_hook=_prefetch_card_without_b,
    )
    assert optimized == expected


async def test_consumer_prefetch_by_accessor_owns_the_query_name_join_async(
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The async color of the accessor-spelled ownership row: same rows, same two queries."""
    expected = await _run_async(
        _CARDS_QUERY,
        record_compiled_sql,
        optimizer=False,
        parent_hook=_prefetch_card_without_b,
    )
    assert expected == (_CARDS_WITHOUT_B, _PARENT_AND_CARD)
    optimized = await _run_async(
        _CARDS_QUERY,
        record_compiled_sql,
        optimizer=True,
        parent_hook=_prefetch_card_without_b,
    )
    assert optimized == expected


def test_consumer_prefetch_owns_the_join_when_both_names_coincide(
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The control: ``Prefetch("badge", queryset=...)`` owns the planned ``badge`` JOIN."""
    query = "{ parents { code badge { name } } }"
    expected = _run_sync(
        query,
        record_compiled_sql,
        optimizer=False,
        parent_hook=_prefetch_badge_without_b,
    )
    assert expected == (
        {
            "parents": [
                {"code": "P-A", "badge": {"name": "BADGE-A"}},
                {"code": "P-B", "badge": None},
                {"code": "P-C", "badge": None},
            ],
        },
        _reads(spparent=1, spbadge=1),
    )
    optimized = _run_sync(
        query,
        record_compiled_sql,
        optimizer=True,
        parent_hook=_prefetch_badge_without_b,
    )
    assert optimized == expected


def test_consumer_join_by_query_name_yields_to_the_hooked_prefetch(
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A consumer ``select_related("cards")`` is released for the planned ``Prefetch("card")``.

    The card type's hook hides ``CARD-B`` and downgrades the relation to a
    ``Prefetch`` through it; the consumer's JOIN on the same relation would
    cache every card first and serve the hidden one. Released, the prefetch is
    the one source: the root query and one prefetch, where the unoptimized
    resolver reads each joined card back through the hook once per parent.
    """
    expected = _run_sync(
        _CARDS_QUERY,
        record_compiled_sql,
        optimizer=False,
        parent_hook=_join_cards,
        card_hook=_cards_without_b,
    )
    assert expected[0] == _CARDS_WITHOUT_B
    optimized = _run_sync(
        _CARDS_QUERY,
        record_compiled_sql,
        optimizer=True,
        parent_hook=_join_cards,
        card_hook=_cards_without_b,
    )
    assert optimized == (_CARDS_WITHOUT_B, _PARENT_AND_CARD)
    assert expected[1] == _reads(spparent=1, spcard=2)


async def test_consumer_join_by_query_name_yields_to_the_hooked_prefetch_async(
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The async color of the released consumer JOIN: same rows, one prefetch."""
    expected = await _run_async(
        _CARDS_QUERY,
        record_compiled_sql,
        optimizer=False,
        parent_hook=_join_cards,
        card_hook=_cards_without_b,
    )
    assert expected[0] == _CARDS_WITHOUT_B
    optimized = await _run_async(
        _CARDS_QUERY,
        record_compiled_sql,
        optimizer=True,
        parent_hook=_join_cards,
        card_hook=_cards_without_b,
    )
    assert optimized == (_CARDS_WITHOUT_B, _PARENT_AND_CARD)
    assert expected[1] == _reads(spparent=1, spcard=2)


def test_prefetch_beneath_the_query_name_join_is_looked_up_through_the_accessor(
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """``genres`` beneath the ``cards`` JOIN is prefetched as ``card__genres``.

    One query JOINs each parent's card and one prefetches every card's genres;
    the lookup Django refuses (``cards__genres``) is never planned.
    """
    query = "{ parents { code cards { name genres { name } } } }"
    expected = _run_sync(query, record_compiled_sql, optimizer=False)
    assert expected[0] == {
        "parents": [
            {
                "code": "P-A",
                "cards": {"name": "CARD-A", "genres": [{"name": "g1"}, {"name": "g2"}]},
            },
            {"code": "P-B", "cards": {"name": "CARD-B", "genres": [{"name": "g1"}]}},
            {"code": "P-C", "cards": None},
        ],
    }
    optimized = _run_sync(query, record_compiled_sql, optimizer=True)
    assert optimized == (expected[0], _reads(spparent=1, spgenre=1))


def test_window_beneath_the_query_name_join_is_looked_up_through_the_accessor(
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A ``genresConnection`` window beneath the ``cards`` JOIN attaches through ``card__genres``.

    One query JOINs each parent's card and one windows every card's genres, where
    the unoptimized schema pages each card's genres on its own.
    """
    query = "{ parents { code cards { genresConnection(first: 1) { edges { node { name } } } } } }"
    expected = _run_sync(query, record_compiled_sql, optimizer=False)
    first_genre = {"genresConnection": {"edges": [{"node": {"name": "g1"}}]}}
    assert expected[0] == {
        "parents": [
            {"code": "P-A", "cards": first_genre},
            {"code": "P-B", "cards": first_genre},
            {"code": "P-C", "cards": None},
        ],
    }
    optimized = _run_sync(query, record_compiled_sql, optimizer=True)
    assert optimized == (expected[0], _reads(spparent=1, spgenre=1))
    assert expected[1]["products_spgenre"] > optimized[1]["products_spgenre"]
