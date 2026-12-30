"""Live GraphQL HTTP tests for a mutation's payload under a primary/replica router.

``test_write_payload_routing_api.py`` owns the holder schema and shows which reads of a payload
the router is asked to place. Here ``default`` is written and ``shard_b`` is the replica Django's
documentation routes every read to. The replica's shelves, books and genres have the primary's
keys and other names, so a relation read from the wrong database attaches without an error and
only the answer tells. A query's generic key is asked the same of, over a router that moves too.
"""

import os

import pytest

if os.environ.get("FAKESHOP_SHARDED") != "1":
    pytest.skip(
        "requires FAKESHOP_SHARDED=1 (the sharded DATABASES layout)",
        allow_module_level=True,
    )

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from itertools import cycle

import strawberry
from apps.library.models import Book, Branch, CirculationDesk, Genre, Shelf, TaggedItem
from django.contrib.auth.models import Group, User
from django.contrib.contenttypes.models import ContentType
from django.contrib.contenttypes.prefetch import GenericPrefetch
from django.db import connections
from django.db.models import Model, Prefetch, QuerySet
from django.db.models.signals import post_save
from django.test.utils import CaptureQueriesContext
from graphql_client import (
    JSONObject,
    RecordCompiledSql,
    app_tables,
    captured_sql,
    json_at,
    json_list,
    json_object,
    json_str,
    table_reads,
    tables_named,
)
from strategy_schemas import make_django_type
from test_prefetch_routing_api import seed_shelves, topics
from test_write_payload_routing_api import (
    LISTS_BESIDE_PAGES,
    MOUNT,
    PLANNED,
    WRITES,
    Case,
    payload_schema,
    post,
    write,
)

from django_strawberry_framework import (
    DjangoListField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    OptimizerHint,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.auth import register_mutation
from django_strawberry_framework.utils._narrowing import read_attr, require
from django_strawberry_framework.utils.querysets import is_manager
from tests._idioms import PingQuery, instances_of, is_object_dict, is_object_list, saved_pk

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


@dataclass
class AnyReplica:
    """Django's documented router over two replicas: each read asks again, and may move.

    The documentation picks one at random; these take turns, so no two asks in a row agree.
    """

    replicas: "cycle[str]" = field(default_factory=lambda: cycle(["default", "shard_b"]))

    def db_for_read(self, _model: type[Model], **_hints: object) -> str:
        return next(self.replicas)


class BranchesReplica:
    """A router that places a relation by the row it starts from: a branch's is on ``shard_b``."""

    def db_for_read(self, _model: type[Model], **hints: object) -> str:
        return "shard_b" if isinstance(hints.get("instance"), Branch) else "default"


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
@pytest.mark.parametrize("relation", LISTS_BESIDE_PAGES)
@pytest.mark.parametrize("empty", [False, True], ids=["rows", "no-rows"])
def test_an_ordered_page_reads_the_database_its_relations_list_was_read_from(
    mode: str,
    relation: str,
    *,
    empty: bool,
    hooked: bool,
    follows_parent: bool,
) -> None:
    """One answer never shows the written rows in the list and the replica's in the page.

    A list the write left empty has no row to tell its database by.
    """
    seed_both()
    if empty:
        _ = Book.objects.using("default").all().delete()
        _ = TaggedItem.objects.using("default").all().delete()
    selection = LISTS_BESIDE_PAGES[relation]
    hide_nothing = classmethod(_hides_nothing)
    hooks = {"BookNode": hide_nothing, "TagNode": hide_nothing} if hooked else None

    with MOUNT.serving(
        payload_schema(Case(selection), hooks=hooks),
        DATABASE_ROUTERS=[PrimaryReplica(follows_parent)],
    ):
        answer = post(write("model", selection), mode)

    row = written(answer)
    if relation == "generic":
        row = json_object(row, "branch")
    listed, page = row.values()
    assert len(json_list(page, "edges")) == len(json_list(listed))
    assert topics([listed, page]) == (set() if empty else {"held"})


@pytest.mark.parametrize("follows_parent", [False, True], ids=["ignores-parent", "follows-parent"])
@pytest.mark.parametrize("mode", ["sync", "async"])
def test_a_generic_key_planned_by_name_is_read_beside_the_written_row(
    mode: str,
    *,
    follows_parent: bool,
) -> None:
    """Django's prefetch would ask the router alone, which names the replica."""
    seed_both()
    case = Case("circulationDesk { contentObject }", held=OptimizerHint.prefetch_related())

    with MOUNT.serving(payload_schema(case), DATABASE_ROUTERS=[PrimaryReplica(follows_parent)]):
        answer = post(write("model", case.selection), mode)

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


_DESK = "{ name contentObject }"

_BY_ANY_ROUTER = pytest.mark.parametrize(
    "router",
    [
        AnyReplica,
        BranchesReplica,
        PrimaryReplica,
        partial(PrimaryReplica, follows_parent=True),
    ],
    ids=[
        "any-replica",
        "by-the-parents-model",
        "ignores-parent",
        "follows-parent",
    ],
)


@pytest.mark.parametrize("mode", ["sync", "async"])
@pytest.mark.parametrize("shelves", [1, 5])
@_BY_ANY_ROUTER
@pytest.mark.parametrize("alias", [None, "default"], ids=["router-places-the-root", "root-named"])
@pytest.mark.parametrize(
    "selection",
    [
        f"circulationDesk {_DESK}",
        f"branch {{ shelves {{ circulationDesk {_DESK} }} }}",
        f"branch {{ circulationDesksConnection(first: 1) {{ edges {{ node {_DESK} }} }} }}",
    ],
    ids=["root", "nested-list", "nested-page"],
)
def test_a_generic_key_is_one_statement_beside_its_rows_wherever_the_router_reads(
    selection: str,
    alias: str | None,
    router: Callable[[], object],
    shelves: int,
    mode: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The branch a desk holds has the topic of the desk, whichever database either came from."""
    seed_both(shelves)
    case = Case(selection, held=OptimizerHint.prefetch_related())
    statements = record_compiled_sql("library_branch")

    with MOUNT.serving(payload_schema(case, alias=alias), DATABASE_ROUTERS=[router()]):
        answer = post(f"{{ shelves {{ {selection} }} }}", mode)

    assert "errors" not in answer, answer
    desks = _desks(answer["data"])
    assert len(desks) >= shelves
    assert {len(topics(desk)) for desk in desks} == {1}
    assert table_reads(statements, "library_branch") == {"library_branch": 1}


def _desks(value: object) -> list[object]:
    """Return every desk ``value`` holds, at any depth."""
    if is_object_dict(value):
        return [value] if "contentObject" in value else _desks([*value.values()])
    return [desk for each in value for desk in _desks(each)] if is_object_list(value) else []


def _hides_nothing(
    _cls: type[DjangoType],
    queryset: QuerySet[Model],
    _info: object,
) -> QuerySet[Model]:
    return queryset.exclude(pk=0)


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


@pytest.fixture
def one_numbering() -> None:
    """Give the replica the content types of the primary, as a real one has.

    Each flush numbers those of a database anew, and Django reads a key again whose type differs.
    """
    replica = ContentType.objects.using("shard_b")
    _ = replica.all().delete()
    _ = replica.bulk_create([*ContentType.objects.using("default")])
    ContentType.objects.clear_cache()


def _schema_listing(name: str, node: type[DjangoType], model: type[Model]) -> strawberry.Schema:
    """Serve the rows of ``model`` on the primary, in key order, as the list ``name``."""

    def rows(_root: object, _info: object) -> QuerySet[Model]:
        return model._default_manager.using("default").order_by("pk")

    listed = {"__annotations__": {name: list[node]}, name: DjangoListField(node, resolver=rows)}
    query = strawberry.type(type("Query", (), listed))
    finalize_django_types()
    extension = DjangoOptimizerExtension()
    return DjangoSchema(
        query=query,
        config=strawberry_config(),
        extensions=[lambda: extension],
    )


class _SecondOnTheReplica:
    """Every read is on the primary but those that start from the second genre or shelf."""

    def db_for_read(self, _model: type[Model], **hints: object) -> str:
        instance = hints.get("instance")
        moved = isinstance(instance, (Genre, Shelf)) and instance.pk == 2
        return "shard_b" if moved else "default"


def _held_names(root: Book) -> list[str]:
    names: list[str] = []
    for genre in root.genres.filter(name__startswith="genre").iterator(chunk_size=1):
        desks = require(read_attr(genre, "circulation_desks"), is_manager)
        for desk in instances_of(CirculationDesk, desks.all()):
            held = desk.content_object
            assert held is None or isinstance(held, Branch)
            names.append(f"{desk.name} holds {held and held.name}")
        assert len(instances_of(CirculationDesk, desks.all().prefetch_related(None))) == 1
    return names


_HELD_SHELVES = "content_object__shelves"


@pytest.mark.usefixtures("one_numbering")
@pytest.mark.parametrize("filled", [("shard_b",), ("default", "shard_b")], ids=["empty", "held"])
@pytest.mark.parametrize(
    "lookup",
    [
        Prefetch(
            "circulation_desks",
            CirculationDesk.objects.prefetch_related(_HELD_SHELVES),
        ),
        f"circulation_desks__{_HELD_SHELVES}",
    ],
    ids=["on-the-list", "through-the-list"],
)
def test_a_read_of_a_list_leaves_no_rows_for_the_next_one(
    lookup: Prefetch[str] | str,
    filled: tuple[str, ...],
) -> None:
    """Nothing asks for the last name of a lookup whose keys are empty, so its rows are still noted.

    Nor does anything where the project reads the list again without its prefetches.
    """
    for alias in ("default", "shard_b"):
        branch = Branch.objects.using(alias).create(pk=1, name=f"{alias} branch")
        shelves = [
            Shelf.objects.using(alias).create(pk=number, code=str(number), branch=branch)
            for number in (1, 2)
        ]
        book = Book.objects.using(alias).create(pk=1, title="held", shelf=shelves[0])
        for number, shelf in enumerate(shelves, start=1):
            genre = Genre.objects.using(alias).create(pk=number, name=f"genre {number}")
            book.genres.add(genre)
            desk = CirculationDesk(
                pk=number,
                name=f"{alias} desk {number}",
                branch=branch,
                shelf=shelf,
            )
            if alias in filled:
                desk.content_object = branch
            desk.save(using=alias)
            desk.genres.add(genre)
    genres = Genre.objects.prefetch_related(lookup)
    _ = make_django_type("GenreNode", Genre, ("name",))
    book_type = make_django_type(
        "BookNode",
        Book,
        ("title", "genres"),
        meta_extra={
            "relation_shapes": {"genres": "list"},
            "optimizer_hints": {"genres": OptimizerHint.prefetch(Prefetch("genres", genres))},
        },
        namespace_extra={"held": strawberry.field(resolver=_held_names)},
    )

    schema = _schema_listing("books", book_type, Book)

    with MOUNT.serving(schema, DATABASE_ROUTERS=[_SecondOnTheReplica()]):
        answer = post("{ books { title genres { name } held } }", "sync")

    assert "errors" not in answer, answer
    assert [book["held"] for book in map(json_object, json_list(answer, "data", "books"))] == [
        [
            f"default desk 1 holds {'default branch' if 'default' in filled else None}",
            "shard_b desk 2 holds shard_b branch",
        ],
    ]


def _held_beside_its_copy(root: Genre) -> list[str]:
    desks = require(read_attr(root, "circulation_desks"), is_manager).all().order_by("pk")
    names: list[str] = []
    for desk in desks.iterator(chunk_size=1):
        copy = desks.prefetch_related(None).using("shard_b").get(pk=saved_pk(desk))
        assert isinstance(desk, CirculationDesk)
        assert isinstance(copy, CirculationDesk)
        held = desk.content_object
        assert isinstance(held, Branch)
        names.append(f"{desk.name} holds {held.name}, copied as {copy.name}")
    return names


@pytest.mark.usefixtures("one_numbering")
def test_a_list_read_in_chunks_keeps_its_database_beside_a_read_of_its_copies() -> None:
    """The copy of each row is read off a clone of the list, without the lookups of the list."""
    for alias in ("default", "shard_b"):
        branch = Branch.objects.using(alias).create(pk=1, name=f"{alias} branch")
        genre = Genre.objects.using(alias).create(pk=1, name="held")
        for number in (1, 2):
            shelf = Shelf.objects.using(alias).create(pk=number, code=str(number), branch=branch)
            desk = CirculationDesk(
                pk=number,
                name=f"{alias} desk {number}",
                branch=branch,
                shelf=shelf,
            )
            desk.content_object = branch
            desk.save(using=alias)
            desk.genres.add(genre)
    listed = CirculationDesk.objects.prefetch_related("content_object")
    _ = make_django_type("DeskNode", CirculationDesk, ("name",))
    genre_type = make_django_type(
        "GenreNode",
        Genre,
        ("name", "circulation_desks"),
        meta_extra={
            "relation_shapes": {"circulation_desks": "list"},
            "optimizer_hints": {
                "circulation_desks": OptimizerHint.prefetch(Prefetch("circulation_desks", listed)),
            },
        },
        namespace_extra={"held": strawberry.field(resolver=_held_beside_its_copy)},
    )

    schema = _schema_listing("genres", genre_type, Genre)

    with MOUNT.serving(schema):
        answer = post("{ genres { circulationDesks { name } held } }", "sync")

    assert "errors" not in answer, answer
    assert [genre["held"] for genre in map(json_object, json_list(answer, "data", "genres"))] == [
        [
            f"default desk {number} holds default branch, copied as shard_b desk {number}"
            for number in (1, 2)
        ],
    ]


def _topics_beside(root: Shelf) -> list[str]:
    """Return the topics of each desk of the branch and of the branch it holds, off its own desk."""
    desk = read_attr(root, "circulation_desk")
    assert isinstance(desk, CirculationDesk)
    beside = require(read_attr(desk.shelf.branch, "circulation_desks"), is_manager)
    rows = instances_of(CirculationDesk, beside.all())
    named = [(row, read_attr(row, "content_object")) for row in rows]
    return [
        " ".join(sorted({str(read_attr(each, "name")).split()[0] for each in pair}))
        for pair in named
    ]


@pytest.mark.usefixtures("one_numbering")
@_BY_ANY_ROUTER
def test_a_generic_key_reached_back_through_a_one_to_one_is_read_beside_its_row(
    router: Callable[[], object],
) -> None:
    """Django reads the desk of a shelf with its lookups on, then asks each of them again."""
    seed_both()
    desks = CirculationDesk.objects.prefetch_related(
        "shelf__branch__circulation_desks__content_object",
    )
    _ = make_django_type("DeskNode", CirculationDesk, ("name",))
    shelf_type = make_django_type(
        "ShelfNode",
        Shelf,
        ("topic", "circulation_desk"),
        meta_extra={
            "optimizer_hints": {
                "circulation_desk": OptimizerHint.prefetch(Prefetch("circulation_desk", desks)),
            },
        },
        namespace_extra={"beside": strawberry.field(resolver=_topics_beside)},
    )
    schema = _schema_listing("shelves", shelf_type, Shelf)

    with MOUNT.serving(schema, DATABASE_ROUTERS=[router()]):
        answer = post("{ shelves { circulationDesk { name } beside } }", "sync")

    assert "errors" not in answer, answer
    beside = [shelf["beside"] for shelf in map(json_object, json_list(answer, "data", "shelves"))]
    assert beside in ([["held"] * 2] * 2, [["stale"] * 2] * 2)


def _held_by_each(root: Branch) -> list[str]:
    names: list[str] = []
    for shelf in root.shelves.filter(pk__gt=0).iterator(chunk_size=1):
        desk = shelf.circulation_desk
        held = read_attr(desk, "target", None) or desk.content_object
        names.append(f"{desk.name} holds {read_attr(held, 'name')}")
        desk.refresh_from_db()
    return names


@pytest.mark.usefixtures("one_numbering")
@pytest.mark.parametrize("to_attr", ["target", None])
def test_each_chunk_of_a_list_reads_its_keys_beside_the_rows_of_that_chunk(
    to_attr: str | None,
) -> None:
    """A row the loop has loaded anew holds its key no longer, as if Django had yet to read it."""
    seed_both()
    shelves = Shelf.objects.order_by("pk").prefetch_related(
        Prefetch("circulation_desk__content_object", to_attr=to_attr),
    )
    _ = make_django_type("ShelfNode", Shelf, ("topic",))
    branch_type = make_django_type(
        "BranchNode",
        Branch,
        ("name", "shelves"),
        meta_extra={
            "relation_shapes": {"shelves": "list"},
            "optimizer_hints": {"shelves": OptimizerHint.prefetch(Prefetch("shelves", shelves))},
        },
        namespace_extra={"held": strawberry.field(resolver=_held_by_each)},
    )
    schema = _schema_listing("branches", branch_type, Branch)

    with MOUNT.serving(schema, DATABASE_ROUTERS=[_SecondOnTheReplica()]):
        answer = post("{ branches { shelves { topic } held } }", "sync")

    assert "errors" not in answer, answer
    assert json_at(answer, "data", "branches", 0, "held") == [
        "held desk 1 holds held branch",
        "stale desk 2 holds stale branch",
    ]


class _TagsReplica:
    """Tags are read on the replica, and every other model on the primary."""

    def db_for_read(self, model: type[Model], **_hints: object) -> str:
        return "shard_b" if model is TaggedItem else "default"


def _held_twice(root: Genre) -> list[str]:
    desks = instances_of(
        CirculationDesk,
        require(read_attr(root, "circulation_desks"), is_manager).all(),
    )
    held = [read_attr(desk.content_object, "content_object") for desk in desks]
    return [str(read_attr(row, "name")) for row in held]


@pytest.mark.usefixtures("one_numbering")
@pytest.mark.parametrize(
    ("desks", "holds"),
    [
        (CirculationDesk.objects.all(), Genre),
        (CirculationDesk.objects.prefetch_related("content_object"), Branch),
    ],
    ids=["another-type-on-each-database", "one-key-loaded-before"],
)
def test_a_key_of_rows_of_two_databases_is_read_beside_the_row_of_its_type(
    desks: QuerySet[CirculationDesk],
    holds: type[Genre | Branch],
) -> None:
    """A desk holds a desk or a tag, and each of those holds a row by a key of the same name."""
    for alias in ("default", "shard_b"):
        branch = Branch.objects.using(alias).create(pk=1, name=f"{alias} branch")
        genre = Genre.objects.using(alias).create(pk=1, name=f"{alias} genre")
        tag = TaggedItem.objects.using(alias).create(pk=1, tag="held", content_object=branch)
        inner = CirculationDesk(pk=3, name="inner", branch=branch)
        inner.content_object = branch if holds is Branch else genre
        for number, desk in enumerate(
            (
                inner,
                CirculationDesk(pk=1, name="desk", branch=branch, content_object=inner),
                CirculationDesk(pk=2, name="tag", branch=branch, content_object=tag),
            ),
            start=1,
        ):
            desk.shelf = Shelf.objects.using(alias).create(
                pk=number,
                code=desk.name,
                branch=branch,
            )
            desk.save(using=alias)
            desk.genres.set([] if desk is inner else [genre])
    listed = CirculationDesk.objects.order_by("pk").prefetch_related(
        GenericPrefetch("content_object", [desks, TaggedItem.objects.all()]),
        "content_object__content_object",
    )
    _ = make_django_type("DeskNode", CirculationDesk, ("name",))
    hint = OptimizerHint.prefetch(Prefetch("circulation_desks", listed))
    genre_type = make_django_type(
        "GenreNode",
        Genre,
        ("name", "circulation_desks"),
        meta_extra={
            "relation_shapes": {"circulation_desks": "list"},
            "optimizer_hints": {"circulation_desks": hint},
        },
        namespace_extra={"held": strawberry.field(resolver=_held_twice)},
    )
    schema = _schema_listing("genres", genre_type, Genre)

    with MOUNT.serving(schema, DATABASE_ROUTERS=[_TagsReplica()]):
        answer = post("{ genres { circulationDesks { name } held } }", "sync")

    assert "errors" not in answer, answer
    assert json_at(answer, "data", "genres", 0, "held") == [
        f"default {holds.__name__.lower()}",
        "shard_b branch",
    ]
