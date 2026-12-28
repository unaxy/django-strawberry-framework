"""Live GraphQL HTTP tests for a mutation's payload under a primary/replica router.

``test_write_payload_routing_api.py`` owns the holder schema and shows which reads of a payload
the router is asked to place. Here ``default`` is written and ``shard_b`` is the replica Django's
documentation routes every read to. The replica's shelves, books and genres have the primary's
keys and other names, so a relation read from the wrong database attaches without an error and
only the answer tells.
"""

import os

import pytest

if os.environ.get("FAKESHOP_SHARDED") != "1":
    pytest.skip(
        "requires FAKESHOP_SHARDED=1 (the sharded DATABASES layout)",
        allow_module_level=True,
    )

from dataclasses import dataclass

import strawberry
from apps.library.models import Book, Genre, Shelf
from django.contrib.auth.models import Group, User
from django.db import connections
from django.db.models import Model, Prefetch, QuerySet
from django.db.models.signals import post_save
from django.test.utils import CaptureQueriesContext
from graphql_client import (
    JSONObject,
    app_tables,
    captured_sql,
    json_list,
    json_object,
    json_str,
    table_reads,
    tables_named,
)
from strategy_schemas import make_django_type
from test_prefetch_routing_api import seed_shelves, topics
from test_write_payload_routing_api import (
    MOUNT,
    PLANNED,
    WRITES,
    Case,
    payload_schema,
    post,
    write,
)

from django_strawberry_framework import (
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    OptimizerHint,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.auth import register_mutation
from tests._idioms import PingQuery

# Every test declares fresh ``DjangoType`` classes over the library models.
pytestmark = [
    pytest.mark.usefixtures("private_registry"),
    pytest.mark.django_db(transaction=True, databases=["default", "shard_b"]),
]


@dataclass
class PrimaryReplica:
    """Django's documented primary/replica router: write ``default``, read ``shard_b``.

    ``follows_parent`` reads a relation beside the row it starts from instead (the ``instance``
    hint). ``elsewhere`` is a model written, and so kept, on ``shard_b`` alone, and ``at_home``
    one read where it is written.
    """

    follows_parent: bool = False
    elsewhere: type[Model] | None = None
    at_home: type[Model] | None = None

    def db_for_read(self, model: type[Model], **hints: object) -> str:
        if model is self.at_home:
            return "default"
        instance = hints.get("instance")
        beside = instance._state.db if isinstance(instance, Model) else None
        return beside if self.follows_parent and beside else "shard_b"

    def db_for_write(self, model: type[Model], **_hints: object) -> str:
        return "shard_b" if model is self.elsewhere else "default"

    def allow_relation(self, _first: Model, _second: Model, **_hints: object) -> bool:
        return True


def seed_both(shelves: int = 2) -> None:
    """Seed ``held`` rows on the primary and ``stale`` ones, with the same keys, on the replica."""
    seed_shelves("held", shelves)
    seed_shelves("stale", shelves, alias="shard_b")


def written(answer: JSONObject) -> JSONObject:
    """Return the row the write answered with."""
    assert "errors" not in answer, answer
    return json_object(answer, "data", "write", "node")


@pytest.mark.parametrize("follows_parent", [False, True], ids=["ignores-parent", "follows-parent"])
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("case", PLANNED)
def test_a_planned_relation_of_a_payload_is_read_from_the_written_database(
    case: Case,
    mode: str,
    *,
    follows_parent: bool,
) -> None:
    """The payload shows the written row's own relations, whatever the router says of reads."""
    seed_both()

    with MOUNT.serving(payload_schema(case), DATABASE_ROUTERS=[PrimaryReplica(follows_parent)]):
        answer = post(write("model", case.selection), mode)

    assert topics(written(answer)) == {"held"}


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("flavor", WRITES)
def test_every_write_flavor_reads_its_payload_from_the_written_database(
    flavor: str,
    mode: str,
) -> None:
    """The three write flavors and a delete, which lands."""
    seed_both()
    selection = "topic books { title genres { name } }"

    with MOUNT.serving(payload_schema(Case(selection)), DATABASE_ROUTERS=[PrimaryReplica()]):
        answer = post(write(flavor, selection), mode)

    assert topics(written(answer)) == {"held"}
    assert Shelf.objects.using("default").filter(pk=1).exists() is (flavor != "delete")
    assert Shelf.objects.using("shard_b").filter(pk=1).exists()


def _joins_the_group(instance: User, using: str, **_signal: object) -> None:
    instance.groups.db_manager(using).add(1)


@pytest.mark.parametrize("mode", ["sync", "async"])
def test_register_reads_its_payload_from_the_written_database(mode: str) -> None:
    """The new user's group is one the replica, which lacks the user, holds under another name.

    The router reads users where they are written: Django checks that a username is unique with
    a read of its own, which the pipeline refuses on a replica.
    """
    for alias, name in (("default", "held"), ("shard_b", "stale")):
        _ = Group.objects.using(alias).create(pk=1, name=name)
    _ = make_django_type("GroupNode", Group, ("id", "name"), node=False)
    _ = make_django_type("UserNode", User, ("id", "username", "groups"))

    @strawberry.type
    class Mutation:
        register = register_mutation()

    finalize_django_types()
    optimizer = DjangoOptimizerExtension()
    schema = DjangoSchema(
        query=PingQuery,
        mutation=Mutation,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
        error_policy={"enabled": False},
    )
    account = 'username: "amy", email: "amy@example.com", password: "S0me-long-pass-phrase-9"'

    post_save.connect(_joins_the_group, sender=User)
    try:
        with MOUNT.serving(schema, DATABASE_ROUTERS=[PrimaryReplica(at_home=User)]):
            answer = post(
                f"mutation {{ write: register(data: {{{account}}}) "
                "{ node { groups { name } } } }",
                mode,
            )
    finally:
        _ = post_save.disconnect(_joins_the_group, sender=User)

    assert topics(written(answer)) == {"held"}


@pytest.mark.parametrize("shelves", [2, 5])
def test_a_payload_costs_the_same_statements_for_any_number_of_rows(shelves: int) -> None:
    """The primary finds, writes and reads the row, then loads each level at once.

    The replica runs nothing. The row's branch is joined, so it costs no statement.
    """
    seed_both(shelves)
    selection = "branch { shelves { books { title genres { name } } } }"

    with (
        MOUNT.serving(payload_schema(Case(selection)), DATABASE_ROUTERS=[PrimaryReplica()]),
        CaptureQueriesContext(connections["default"]) as primary,
        CaptureQueriesContext(connections["shard_b"]) as replica,
    ):
        answer = post(write("model", selection), "sync")

    assert len(json_list(written(answer), "branch", "shelves")) == shelves
    assert topics(written(answer)) == {"held"}
    assert tables_named(captured_sql(replica), *app_tables("library")) == []
    assert table_reads(
        captured_sql(primary),
        "library_branch",
        "library_shelf",
        "library_book",
        "library_genre",
    ) == {
        "library_branch": 0,
        "library_shelf": 4,
        "library_book": 1,
        "library_genre": 1,
    }


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize(
    ("follows_parent", "served"),
    [(False, "stale"), (True, "held")],
    ids=["ignores-parent", "follows-parent"],
)
@pytest.mark.parametrize(
    ("selection", "optimizer"),
    [
        ("booksConnection(orderBy: [{title: ASC}]) { edges { node { title } } }", True),
        ("books { title }", False),
    ],
    ids=["ordered-connection", "no-optimizer"],
)
def test_a_payload_read_nothing_planned_follows_the_router(
    selection: str,
    served: str,
    mode: str,
    *,
    optimizer: bool,
    follows_parent: bool,
) -> None:
    """It runs while the response completes, where Django asks the router with the parent row."""
    seed_both()

    with MOUNT.serving(
        payload_schema(Case(selection), optimizer=optimizer),
        DATABASE_ROUTERS=[PrimaryReplica(follows_parent)],
    ):
        answer = post(write("model", selection), mode)

    assert topics(written(answer)) == {served}


@pytest.mark.parametrize("follows_parent", [False, True], ids=["ignores-parent", "follows-parent"])
@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("hooked", [False, True], ids=["no-hook", "hook"])
def test_an_ordered_page_reads_the_database_its_relations_list_was_read_from(
    mode: str,
    *,
    hooked: bool,
    follows_parent: bool,
) -> None:
    """One answer never shows the written rows in the list and the replica's in the page."""
    seed_both()
    page = "booksConnection(orderBy: [{title: ASC}]) { edges { node { title } } }"
    selection = f"books {{ title }} {page}"
    hooks = {"BookNode": classmethod(_hides_nothing)} if hooked else None

    with MOUNT.serving(
        payload_schema(Case(selection), hooks=hooks),
        DATABASE_ROUTERS=[PrimaryReplica(follows_parent)],
    ):
        answer = post(write("model", selection), mode)

    assert topics(written(answer)) == {"held"}


def test_a_generic_key_planned_by_name_is_read_beside_the_written_row() -> None:
    """Django's prefetch would ask the router alone, which names the replica.

    The key is then no part of the plan: the desk's own resolver loads it.
    """
    seed_both()
    case = Case("circulationDesk { contentObject }", held=OptimizerHint.prefetch_related())

    with MOUNT.serving(
        payload_schema(case),
        DATABASE_ROUTERS=[PrimaryReplica(follows_parent=True)],
    ):
        answer = post(write("model", case.selection), "sync")

    assert topics(written(answer)) == {"held"}


def test_a_query_reads_the_database_the_router_names() -> None:
    """The same selection outside a write is read from the replica alone."""
    seed_both()
    selection = "books { title genres { name } }"

    with (
        MOUNT.serving(payload_schema(Case(selection)), DATABASE_ROUTERS=[PrimaryReplica()]),
        CaptureQueriesContext(connections["default"]) as primary,
    ):
        answer = post(f"{{ shelves {{ {selection} }} }}", "sync")

    assert topics(json_object(answer, "data")) == {"stale"}
    assert tables_named(captured_sql(primary), *app_tables("library")) == []


def _hides_nothing(
    _cls: type[DjangoType],
    queryset: QuerySet[Book],
    _info: object,
) -> QuerySet[Book]:
    return queryset.exclude(title="hidden")


def _moves_to_the_replica(
    _cls: type[DjangoType],
    queryset: QuerySet[Genre],
    _info: object,
) -> QuerySet[Genre]:
    return queryset.using("shard_b")


def _adds_genres_by_name(
    _cls: type[DjangoType],
    queryset: QuerySet[Book],
    _info: object,
) -> QuerySet[Book]:
    return queryset.prefetch_related("genres")


def _adds_genres_by_queryset(
    _cls: type[DjangoType],
    queryset: QuerySet[Book],
    _info: object,
) -> QuerySet[Book]:
    return queryset.prefetch_related(Prefetch("genres", Genre.objects.all(), to_attr="listed"))


def test_a_queryset_a_hook_prefetches_is_read_from_the_written_database() -> None:
    """A ``Prefetch`` a ``get_queryset`` adds to a planned relation is part of the payload read."""
    seed_both()
    schema = payload_schema(
        Case("books { title }"),
        hooks={"BookNode": classmethod(_adds_genres_by_queryset)},
    )

    with (
        MOUNT.serving(schema, DATABASE_ROUTERS=[PrimaryReplica()]),
        CaptureQueriesContext(connections["default"]) as primary,
    ):
        answer = post(write("model", "books { title }"), "sync")

    assert topics(written(answer)) == {"held"}
    assert table_reads(captured_sql(primary), "library_genre") == {"library_genre": 1}


_REFUSED_STATEMENT = "UpdateShelf: a SQL statement was issued on database alias 'shard_b'"


@pytest.mark.parametrize(
    (
        "case",
        "hooks",
        "router",
        "refusal",
    ),
    [
        pytest.param(
            Case("books { genres { name } }"),
            {"GenreNode": classmethod(_moves_to_the_replica)},
            PrimaryReplica(),
            "GenreNode.get_queryset returned a queryset routed to alias 'shard_b'",
            id="hook-names-the-replica",
        ),
        pytest.param(
            Case(
                "books { genres { name } }",
                hint=Prefetch("genres", Genre.objects.using("shard_b")),
            ),
            {},
            PrimaryReplica(),
            _REFUSED_STATEMENT,
            id="hint-names-the-replica",
        ),
        pytest.param(
            Case("books { genres { name } }"),
            {},
            PrimaryReplica(elsewhere=Genre),
            _REFUSED_STATEMENT,
            id="target-written-elsewhere",
        ),
        pytest.param(
            Case("books { title }"),
            {"BookNode": classmethod(_adds_genres_by_name)},
            PrimaryReplica(),
            _REFUSED_STATEMENT,
            id="hook-prefetches-by-name",
        ),
        pytest.param(
            Case(
                "books { genres { name } }",
                hint=Prefetch("genres__books", Book.objects.all()),
            ),
            {},
            PrimaryReplica(),
            _REFUSED_STATEMENT,
            id="hint-passes-a-relation-by-name",
        ),
    ],
)
def test_a_payload_read_placed_on_another_database_is_refused_with_the_write(
    case: Case,
    hooks: dict[str, object],
    router: PrimaryReplica,
    refusal: str,
) -> None:
    """A queryset that names its own database keeps it, and the write's one-database rule holds."""
    seed_both()
    renamed = write("model", case.selection).replace('topic: "held"', 'topic: "lost"')

    with MOUNT.serving(payload_schema(case, hooks=hooks), DATABASE_ROUTERS=[router]):
        answer = post(renamed, "sync")

    assert answer["data"] is None
    assert json_str(answer, "errors", 0, "message").startswith(refusal)
    assert Shelf.objects.using("default").get(pk=1).topic == "held"
