"""A generic key's row is served through the hook of the type its annotation publishes it as.

``GenericForeignKey`` names no target model, so a type that selects one annotates it: with one
type, a secondary type, a union, an interface, a type over a proxy or over a multi-table parent
of the row's model. The type the schema resolves the row to answers for it: a row its
``get_queryset`` hides reads as a missing one, whatever is selected of it, and the primary type
of the row's model is asked only where the annotation names no type (``str``).

The rows are the same with the optimizer and without it, for a key no hint plans, one hinted by
name or with a ``GenericPrefetch``, and one the root resolver prefetches itself, on both executors
at two sizes. A planned key is read in one statement for each content type; a type with a hook adds
one statement for each row, which strictness leaves unreported. That statement reads the database
the rows holding the key came from, whatever the router names.

Each queryset of a ``GenericPrefetch`` a resolver makes is checked as a ``Prefetch``'s is: a
combined one serves its rows, and one ranked by a window or on another database is refused.
"""

from collections.abc import Callable, Sequence
from functools import partial
from typing import Annotated, NamedTuple, TypeAlias

import pytest
import strawberry
from apps.library import models
from asgiref.sync import async_to_sync, sync_to_async
from django.contrib.contenttypes.models import ContentType
from django.contrib.contenttypes.prefetch import GenericPrefetch
from django.db.models import Model, Prefetch, QuerySet, Value, Window
from django.db.models.functions import RowNumber
from django.test import override_settings
from graphql_client import (
    JSONObject,
    RecordCompiledSql,
    SchemaMount,
    json_at,
    json_list,
    json_object,
    response_json,
    table_reads,
)
from strategy_schemas import make_django_type
from strawberry import relay
from strawberry.relay import to_base64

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
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.utils._narrowing import optional_annotation, read_attr

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("private_registry")]

_MOUNT = SchemaMount(__name__, "graphql-generic-key/", async_route="graphql-generic-key-async/")
urlpatterns = _MOUNT.urlpatterns

_OPTIMIZER = pytest.mark.parametrize("optimizer", [True, False], ids=["optimized", "unoptimized"])
_EXECUTOR = pytest.mark.parametrize("executor", ["sync", "async"])
_ROWS = pytest.mark.parametrize("rows", [6, 12])

#: An object id no row of any model holds.
_MISSING = 2_000_000_000


def _named(
    name: str,
    model: type[Model],
    *,
    hides: str | None = "hidden",
    primary: bool = True,
    interfaces: tuple[type[object], ...] = (),
) -> type[DjangoType]:
    """A type over ``model`` whose ``get_queryset``, if any, hides the names starting with ``hides``."""

    def get_queryset(
        _cls: type[DjangoType],
        queryset: QuerySet[Model],
        _info: object,
    ) -> QuerySet[Model]:
        return queryset.exclude(name__startswith=hides)

    return make_django_type(
        name,
        model,
        ("id", "name"),
        node=False,
        meta_extra={"primary": primary, "interfaces": interfaces},
        namespace_extra={} if hides is None else {"get_queryset": classmethod(get_queryset)},
    )


def _union(first: type[DjangoType], second: type[DjangoType]) -> object:
    return Annotated[first | second, strawberry.union("Subject")]


def _interface(resolves_to: str | None = None) -> type[object]:
    """An interface with a ``name``, resolving every row to the type ``resolves_to`` if given."""

    def resolve_type(_cls: type[object], *_asked: object) -> str | None:
        return resolves_to

    namespace: dict[str, object] = {"__annotations__": {"name": str}}
    if resolves_to is not None:
        namespace["resolve_type"] = classmethod(resolve_type)
    return strawberry.interface(type("Named", (), namespace))


class _Shape(NamedTuple):
    """How a key is annotated, what its rows are, and the models its types are over."""

    annotate: Callable[[str | None], object]
    rows: tuple[type[Model], ...] = (models.Branch,)
    types: tuple[type[Model], ...] = (models.Branch,)
    selection: str = "name"


def _branch(hides: str | None) -> object:
    return _named("BranchType", models.Branch, hides=hides)


def _venue(hides: str | None) -> object:
    return _named("VenueType", models.Venue, hides=hides)


def _secondary(hides: str | None) -> object:
    _ = _named("BranchType", models.Branch, hides=None)
    return _named("SecondBranchType", models.Branch, hides=hides, primary=False)


def _branch_or_genre(hides: str | None) -> object:
    return _union(
        _named("BranchType", models.Branch, hides=hides),
        _named("GenreType", models.Genre, hides=hides),
    )


def _implemented(hides: str | None) -> object:
    named = _interface()
    for name, model in (("BranchType", models.Branch), ("GenreType", models.Genre)):
        _ = _named(name, model, hides=hides, interfaces=(named,))
    return named


_TWO = (models.Branch, models.Genre)
_SHAPES = {
    "one-type": _Shape(_branch),
    "secondary-type": _Shape(_secondary),
    "union": _Shape(
        _branch_or_genre,
        _TWO,
        _TWO,
        "... on BranchType { name } ... on GenreType { name }",
    ),
    "interface": _Shape(_implemented, _TWO, _TWO),
    "parent-of-the-rows-model": _Shape(
        _venue,
        rows=(models.LendingDesk,),
        types=(models.Venue,),
    ),
}

#: What plans or prefetches the key: the type's hint, and the root resolver's own lookup.
_Route: TypeAlias = Callable[
    [tuple[type[Model], ...]],
    tuple[OptimizerHint | None, Prefetch[str] | str | None],
]


#: Reads the tags of a test's own root resolver.
_Rows: TypeAlias = Callable[[], Sequence[models.TaggedItem] | QuerySet[models.TaggedItem]]


def _loads(rows: tuple[type[Model], ...]) -> Prefetch[str]:
    return GenericPrefetch("content_object", [model._default_manager.all() for model in rows])


_ROUTES: dict[str, _Route] = {
    "annotation-alone": lambda _rows: (None, None),
    "hint-by-name": lambda _rows: (OptimizerHint.prefetch_related(), None),
    "hint-of-querysets": lambda rows: (OptimizerHint.prefetch(_loads(rows)), None),
    "own-prefetch-by-name": lambda _rows: (None, "content_object"),
    "own-prefetch-of-querysets": lambda rows: (None, _loads(rows)),
}


def _schema(
    annotation: object,
    *,
    optimizer: bool,
    hint: OptimizerHint | None = None,
    prefetch: Prefetch[str] | str | None = None,
    resolver: Callable[[object, object], object] | None = None,
    alias: str | None = None,
    listed: OptimizerHint | None = None,
    read_again: Callable[..., object] | None = None,
) -> DjangoSchema:
    """Serve the tags in key order, the branches beside them, and an update of a tag.

    ``resolver`` answers the tags itself. ``alias`` is a database both lists name. ``listed``
    is the hint of a branch's tags, as ``hint`` is of a tag's key. ``read_again`` resolves the
    ``held`` names of a branch.
    """
    tag_type = make_django_type(
        "TagType",
        models.TaggedItem,
        ("id", "tag", "content_object"),
        meta_extra={} if hint is None else {"optimizer_hints": {"content_object": hint}},
        namespace_extra={"__annotations__": {"content_object": annotation}},
    )
    shelved = make_django_type(
        "TaggedBranchType",
        models.Branch,
        ("name", "tags"),
        node=False,
        meta_extra={
            "primary": False,
            "optimizer_hints": {} if listed is None else {"tags": listed},
        },
        namespace_extra=(
            {} if read_again is None else {"held": strawberry.field(resolver=read_again)}
        ),
    )

    def tags(_root: object, _info: object) -> QuerySet[models.TaggedItem]:
        rows = models.TaggedItem.objects.using(alias).order_by("pk")
        return rows if prefetch is None else rows.prefetch_related(prefetch)

    def branches(_root: object, _info: object) -> QuerySet[models.Branch]:
        return models.Branch.objects.using(alias).order_by("pk")

    class UpdateTag(DjangoMutation):
        class Meta:
            model = models.TaggedItem
            operation = "update"
            fields = ("tag",)
            permission_classes = []

    @strawberry.type
    class Mutation:
        update_tag = DjangoMutationField(UpdateTag)

    query = strawberry.type(
        type(
            "Query",
            (),
            {
                "__annotations__": {"tags": list[tag_type], "branches": list[shelved]},
                "tags": DjangoListField(tag_type, resolver=resolver or tags),
                "branches": DjangoListField(shelved, resolver=branches),
            },
        ),
    )
    finalize_django_types()
    extension = DjangoOptimizerExtension(strictness="raise")
    return DjangoSchema(
        query=query,
        mutation=Mutation,
        types=[
            model_type
            for model in (*_TWO, models.Venue)
            for model_type in registry.types_for(model)
        ],
        config=strawberry_config(),
        extensions=[lambda: extension] if optimizer else [],
        error_policy={"enabled": False},
    )


async def _post_async(schema: DjangoSchema, query: str) -> JSONObject:
    with _MOUNT.serving(schema):
        result = await AsyncTestClient().query(
            query,
            assert_no_errors=False,
            url="/graphql-generic-key-async/",
        )
    assert result.response.status_code == 200
    return response_json(result.response)


def _post(executor: str, schema: DjangoSchema, query: str) -> JSONObject:
    post = async_to_sync(_post_async) if executor == "async" else _MOUNT.payload
    return post(schema, query)


def _tag(target: Model | None, tag: str) -> models.TaggedItem:
    """Tag ``target``, or a branch that does not exist."""
    if target is not None:
        return models.TaggedItem.objects.create(tag=tag, content_object=target)
    return models.TaggedItem.objects.create(
        tag=tag,
        content_type=ContentType.objects.get_for_model(models.Branch),
        object_id=_MISSING,
    )


def _seed(rows: int, kinds: tuple[type[Model], ...] = (models.Branch,)) -> list[JSONObject]:
    """Tag ``rows`` targets, ``kinds`` in turn, every other round hidden; return what is served."""
    served: list[JSONObject] = []
    for index in range(rows):
        state = "hidden" if index // len(kinds) % 2 else "open"
        name = f"{state} {index}"
        _ = _tag(kinds[index % len(kinds)]._default_manager.create(name=name), f"tag {index}")
        shown = {"name": name} if state == "open" else None
        served.append({"tag": f"tag {index}", "contentObject": shown})
    return served


def _reads(sql: list[str], shape: _Shape) -> int:
    tables = {model._meta.db_table for model in (*shape.rows, *shape.types)}
    return sum(table_reads(sql, *tables).values())


@pytest.mark.parametrize("shape", _SHAPES.values(), ids=_SHAPES)
@pytest.mark.parametrize(
    ("route", "optimizer"),
    [
        *((route, True) for route in _ROUTES),
        *((route, False) for route in _ROUTES if not route.startswith("hint")),
    ],
)
@_EXECUTOR
@_ROWS
def test_the_published_types_hook_hides_a_generic_keys_row(
    record_compiled_sql: RecordCompiledSql,
    *,
    shape: _Shape,
    route: str,
    optimizer: bool,
    executor: str,
    rows: int,
) -> None:
    """Hidden rows read ``null`` on every route; a prefetched key adds one statement a row."""
    served = _seed(rows, shape.rows)
    hint, prefetch = _ROUTES[route](shape.rows)
    annotation = optional_annotation(shape.annotate("hidden"))
    schema = _schema(annotation, optimizer=optimizer, hint=hint, prefetch=prefetch)
    sql = record_compiled_sql()

    payload = _post(
        executor,
        schema,
        f"{{ tags {{ tag contentObject {{ {shape.selection} }} }} }}",
    )

    assert payload == {"data": {"tags": served}}
    prefetched = optimizer or prefetch is not None
    assert _reads(sql, shape) == (len(shape.rows) + rows if prefetched else 2 * rows)


@pytest.mark.parametrize("shape", _SHAPES.values(), ids=_SHAPES)
@_EXECUTOR
@_ROWS
def test_a_planned_generic_key_without_a_hook_is_one_statement_a_content_type(
    record_compiled_sql: RecordCompiledSql,
    *,
    shape: _Shape,
    executor: str,
    rows: int,
) -> None:
    """The annotation alone plans the key, and every row is served."""
    _ = _seed(rows, shape.rows)
    schema = _schema(shape.annotate(None), optimizer=True)
    sql = record_compiled_sql()

    payload = _post(executor, schema, f"{{ tags {{ contentObject {{ {shape.selection} }} }} }}")

    names = [
        json_object(tag, "contentObject")["name"] for tag in json_list(payload, "data", "tags")
    ]
    assert [str(name).split()[1] for name in names] == [str(index) for index in range(rows)]
    assert _reads(sql, shape) == len(shape.rows)


def _the_first_by_name() -> QuerySet[models.Branch]:
    return models.Branch.objects.annotate(rank=Window(RowNumber(), order_by="name")).filter(rank=1)


def _the_first_two_combined() -> QuerySet[models.Branch]:
    return models.Branch.objects.filter(name="a").union(models.Branch.objects.filter(name="b"))


def _read_through(
    supplied: QuerySet[models.Branch],
    *,
    optimizer: bool,
    executor: str,
) -> JSONObject:
    """Tag branches ``b`` and ``c``, not ``a``, and read the keys through ``supplied``."""
    _ = models.Branch.objects.create(name="a")
    for name in ("b", "c"):
        _ = _tag(models.Branch.objects.create(name=name), name)
    schema = _schema(
        optional_annotation(_named("BranchType", models.Branch, hides=None)),
        optimizer=optimizer,
        prefetch=GenericPrefetch("content_object", [supplied]),
    )
    return _post(executor, schema, "{ tags { contentObject { name } } }")


@_OPTIMIZER
@_EXECUTOR
def test_a_combined_queryset_of_an_own_prefetch_serves_its_rows(
    *,
    optimizer: bool,
    executor: str,
) -> None:
    """Django narrows the queryset to the keys, which it refuses after a ``union()``."""
    payload = _read_through(_the_first_two_combined(), optimizer=optimizer, executor=executor)

    assert payload == {
        "data": {"tags": [{"contentObject": {"name": "b"}}, {"contentObject": None}]},
    }


@pytest.mark.parametrize(
    ("supplied", "refusal"),
    [
        pytest.param(_the_first_by_name, "filters by a window function's value", id="windowed"),
        pytest.param(
            lambda: models.Branch.objects.using("other"),
            "is routed to alias 'other', but this resolution reads alias None",
            id="another-database",
        ),
    ],
)
@_OPTIMIZER
@_EXECUTOR
def test_a_queryset_of_an_own_prefetch_the_key_cannot_narrow_is_refused(
    *,
    supplied: Callable[[], QuerySet[models.Branch]],
    refusal: str,
    optimizer: bool,
    executor: str,
) -> None:
    """Narrowed to the tagged branches, the ranking would serve ``b``, which it leaves out.

    A queryset on another database would read one resolution over two connections.
    """
    payload = _read_through(supplied(), optimizer=optimizer, executor=executor)

    assert payload["data"] is None
    [error] = json_list(payload, "errors")
    message = json_object(error)["message"]
    assert f"TaggedItem prefetch 'content_object' queryset {refusal}" in str(message)


@_EXECUTOR
@_ROWS
def test_a_generic_key_below_a_list_is_planned(
    record_compiled_sql: RecordCompiledSql,
    *,
    executor: str,
    rows: int,
) -> None:
    """The branches, their tags and the tags' targets are one statement each."""
    _ = _seed(rows)
    names = sorted(branch.name for branch in models.Branch.objects.all())
    branch_type = _named("BranchType", models.Branch, hides=None)
    schema = _schema(branch_type, optimizer=True)
    sql = record_compiled_sql()

    payload = _post(executor, schema, "{ branches { name tags { contentObject { name } } } }")

    branches = json_list(payload, "data", "branches")
    assert sorted(branches, key=lambda branch: str(json_object(branch)["name"])) == [
        {"name": name, "tags": [{"contentObject": {"name": name}}]} for name in names
    ]
    tables = ("library_branch", "library_taggeditem")
    assert table_reads(sql, *tables) == {"library_branch": 2, "library_taggeditem": 1}


@pytest.mark.parametrize("selection", ["id", "__typename", "name"])
@pytest.mark.parametrize("node", [True, False], ids=["global-id", "plain-id"])
@pytest.mark.parametrize(
    ("nullable", "expected"),
    [
        (True, {"data": {"tags": [{"contentObject": None}]}}),
        (
            False,
            {
                "data": None,
                "errors": [
                    {
                        "message": "Cannot return null for non-nullable field TagType.contentObject.",
                        "locations": [{"line": 1, "column": 10}],
                        "path": ["tags", 0, "contentObject"],
                    },
                ],
            },
        ),
    ],
    ids=["nullable", "non-null"],
)
@_OPTIMIZER
@_EXECUTOR
def test_a_hidden_row_reads_as_a_missing_one(
    *,
    selection: str,
    node: bool,
    nullable: bool,
    expected: JSONObject,
    optimizer: bool,
    executor: str,
) -> None:
    """No selection tells them apart: ``null``, or on a non-null field the same error."""
    interfaces = (relay.Node,) if node else ()
    branch_type = _named("BranchType", models.Branch, interfaces=interfaces)
    schema = _schema(
        optional_annotation(branch_type) if nullable else branch_type,
        optimizer=optimizer,
    )
    query = f"{{ tags {{ contentObject {{ {selection} }} }} }}"
    answers: list[JSONObject] = []
    for target in (models.Branch.objects.create(name="hidden"), None):
        tag = _tag(target, "tag")
        answers.append(_post(executor, schema, query))
        _ = tag.delete()

    assert answers == [expected, expected]


def _second_of_two(first: str | None, second: str | None) -> type[DjangoType]:
    _ = _named("FirstType", models.Branch, hides=first)
    return _named("SecondType", models.Branch, hides=second, primary=False)


def _union_of_one_model() -> object:
    second = _second_of_two("hidden", "open")
    [first] = [each for each in registry.types_for(models.Branch) if each is not second]
    return _union(second, first)


def _interface_naming_its_type() -> object:
    named = _interface("SecondType")
    _ = _named("FirstType", models.Branch, interfaces=(named,))
    _ = _named("SecondType", models.Branch, hides="open", primary=False, interfaces=(named,))
    return named


@pytest.mark.parametrize(
    (
        "annotate",
        "selection",
        "open_row",
        "hidden_row",
    ),
    [
        pytest.param(
            partial(_second_of_two, "hidden", None),
            "{ __typename name }",
            {"__typename": "SecondType", "name": "open"},
            {"__typename": "SecondType", "name": "hidden"},
            id="secondary-without-a-hook",
        ),
        pytest.param(
            _union_of_one_model,
            "{ __typename ... on SecondType { name } }",
            None,
            {"__typename": "SecondType", "name": "hidden"},
            id="first-member-of-a-union",
        ),
        pytest.param(
            _interface_naming_its_type,
            "{ __typename name }",
            None,
            {"__typename": "SecondType", "name": "hidden"},
            id="type-an-interface-names",
        ),
        pytest.param(
            lambda: (_named("BranchType", models.Branch), str)[1],
            "",
            "open",
            None,
            id="no-type",
        ),
        pytest.param(
            lambda: _named("ProxyType", models.ProxyBranch),
            "{ __typename name }",
            {"__typename": "ProxyType", "name": "open"},
            None,
            id="type-over-a-proxy",
        ),
        pytest.param(
            lambda: _named("ProxyType", models.ProxyBranch, hides=None),
            "{ __typename name }",
            {"__typename": "ProxyType", "name": "open"},
            {"__typename": "ProxyType", "name": "hidden"},
            id="type-over-a-proxy-without-a-hook",
        ),
    ],
)
@_OPTIMIZER
@_EXECUTOR
def test_the_type_that_answers_is_the_one_the_row_is_published_as(
    *,
    annotate: Callable[[], object],
    selection: str,
    open_row: object,
    hidden_row: object,
    optimizer: bool,
    executor: str,
) -> None:
    """Another type of the row's model is not asked, unless the annotation names none."""
    schema = _schema(optional_annotation(annotate()), optimizer=optimizer)
    for name in ("open", "hidden"):
        _ = _tag(models.Branch.objects.create(name=name), name)

    payload = _post(executor, schema, f"{{ tags {{ contentObject {selection} }} }}")

    assert payload == {
        "data": {"tags": [{"contentObject": open_row}, {"contentObject": hidden_row}]},
    }


def _interface_awaiting_its_type(hides: str | None) -> type[object]:
    """An interface whose own ``async def resolve_type`` names a branch's secondary type."""

    async def resolve_type(_cls: type[object], *_asked: object) -> str:
        return "SecondType"

    namespace = {"__annotations__": {"name": str}, "resolve_type": classmethod(resolve_type)}
    named = strawberry.interface(type("Named", (), namespace))
    _ = _named("FirstType", models.Branch, interfaces=(named,))
    _ = _named("SecondType", models.Branch, hides=hides, primary=False, interfaces=(named,))
    return named


@pytest.mark.parametrize("hides", ["open", None], ids=["hook", "no-hook"])
@_OPTIMIZER
def test_an_interfaces_async_resolve_type_names_the_type_that_answers(
    *,
    hides: str | None,
    optimizer: bool,
) -> None:
    """It is awaited, and the hook asked is that of the type it names."""
    schema = _schema(optional_annotation(_interface_awaiting_its_type(hides)), optimizer=optimizer)
    for name in ("open", "hidden"):
        _ = _tag(models.Branch.objects.create(name=name), name)

    payload = _post("async", schema, "{ tags { contentObject { __typename name } } }")

    served = [{"__typename": "SecondType", "name": name} for name in ("open", "hidden")]
    expected = [None if row["name"] == hides else row for row in served]
    assert payload == {"data": {"tags": [{"contentObject": row} for row in expected]}}


def test_an_interfaces_async_resolve_type_is_refused_on_the_sync_executor() -> None:
    """The error names the interface and what to change; no coroutine is left unawaited."""
    schema = _schema(optional_annotation(_interface_awaiting_its_type(None)), optimizer=True)
    _ = _tag(models.Branch.objects.create(name="open"), "tag")

    payload = _post("sync", schema, "{ tags { contentObject { name } } }")

    assert payload["data"] == {"tags": [{"contentObject": None}]}
    [error] = json_list(payload, "errors")
    assert json_object(error)["message"] == (
        "Named.resolve_type returned a coroutine in a sync GenericForeignKey context. Await "
        "schema.execute(...), or make it a plain method."
    )


@pytest.mark.parametrize("shape", ["one-type", "union", "interface"])
@_OPTIMIZER
@_EXECUTOR
def test_a_row_the_annotation_does_not_name_is_an_error_of_its_own(
    *,
    shape: str,
    optimizer: bool,
    executor: str,
) -> None:
    """No type publishes a venue here, so its field is refused and the other rows are served."""
    served = _seed(2)
    _ = _tag(models.Venue.objects.create(name="open venue"), "venue")
    annotation = optional_annotation(_SHAPES[shape].annotate("hidden"))
    schema = _schema(annotation, optimizer=optimizer)

    payload = _post(
        executor,
        schema,
        f"{{ tags {{ tag contentObject {{ {_SHAPES[shape].selection} }} }} }}",
    )

    assert payload["data"] == {"tags": [*served, {"tag": "venue", "contentObject": None}]}
    [error] = json_list(payload, "errors")
    assert json_object(error)["path"] == ["tags", 2, "contentObject"]


@pytest.mark.parametrize("state", ["open", "hidden"])
@_OPTIMIZER
@_EXECUTOR
def test_an_update_answers_with_its_generic_key(
    *,
    state: str,
    optimizer: bool,
    executor: str,
) -> None:
    """The write is stored, and its payload asks the target's hook as a query does."""
    tag = _tag(models.Branch.objects.create(name=state), "before")
    branch_type = _named("BranchType", models.Branch)
    schema = _schema(optional_annotation(branch_type), optimizer=optimizer)
    node_id = to_base64("library.taggeditem", str(tag.pk))

    payload = _post(
        executor,
        schema,
        f'mutation {{ updateTag(id: "{node_id}", data: {{ tag: "after" }})'
        " { node { tag contentObject { name } } errors { messages } } }",
    )

    shown = {"name": "open"} if state == "open" else None
    node = {"tag": "after", "contentObject": shown}
    assert payload == {"data": {"updateTag": {"node": node, "errors": []}}}
    tag.refresh_from_db()
    assert tag.tag == "after"


def _two_types(*, named: type[object] | None = None) -> tuple[type[DjangoType], type[DjangoType]]:
    """The primary type over a branch, which hides ``hidden`` rows, and one that hides none."""
    interfaces = () if named is None else (named,)
    return (
        _named("FirstType", models.Branch, interfaces=interfaces),
        _named(
            "SecondType",
            models.Branch,
            hides="nothing",
            primary=False,
            interfaces=interfaces,
        ),
    )


def _picked_by_annotation() -> tuple[object, _Rows]:
    """An interface that reads the type off an annotation the resolver's own prefetch adds."""

    def resolve_type(_cls: type[object], row: object, *_asked: object) -> str:
        return "SecondType" if read_attr(row, "second", False) else "FirstType"

    namespace = {"__annotations__": {"name": str}, "resolve_type": classmethod(resolve_type)}
    named = strawberry.interface(type("Named", (), namespace))
    _ = _two_types(named=named)
    marked = models.Branch.objects.annotate(second=Value(value=True))
    return named, lambda: models.TaggedItem.objects.order_by("pk").prefetch_related(
        GenericPrefetch("content_object", [marked]),
    )


def _picked_by_cast() -> tuple[object, _Rows]:
    """A union whose resolver casts each row to its second member."""
    first, second = _two_types()

    def rows() -> list[models.TaggedItem]:
        tags = list(models.TaggedItem.objects.order_by("pk").prefetch_related("content_object"))
        for tag in tags:
            _ = strawberry.cast(second, tag.content_object)
        return tags

    return _union(first, second), rows


@pytest.mark.parametrize("picked", [_picked_by_annotation, _picked_by_cast])
@_OPTIMIZER
@_EXECUTOR
def test_the_row_stays_the_type_the_hook_was_asked_of(
    picked: Callable[[], tuple[object, _Rows]],
    executor: str,
    *,
    optimizer: bool,
) -> None:
    """The row the hook admits is a fresh one, and publishes as what the prefetched one was.

    Picked again without the cast or the annotation, it would be the first type, which hides it.
    """
    annotation, rows = picked()

    def read(_root: object, _info: object) -> object:
        return rows()

    async def read_async(_root: object, _info: object) -> object:
        return await sync_to_async(rows)()

    schema = _schema(
        optional_annotation(annotation),
        optimizer=optimizer,
        resolver=read_async if executor == "async" else read,
    )
    for name in ("open", "hidden"):
        _ = _tag(models.Branch.objects.create(name=name), name)

    payload = _post(
        executor,
        schema,
        "{ tags { contentObject { __typename ... on SecondType { name } } } }",
    )

    assert payload == {
        "data": {
            "tags": [
                {"contentObject": {"__typename": "SecondType", "name": "open"}},
                {"contentObject": {"__typename": "SecondType", "name": "hidden"}},
            ],
        },
    }


def _shelf_count(branch: models.Branch) -> int:
    return branch.shelves.count()


@pytest.mark.parametrize("picked", [_picked_by_annotation, _picked_by_cast])
@_OPTIMIZER
@_EXECUTOR
def test_a_row_that_measures_itself_is_not_asked_whether_it_is_true(
    picked: Callable[[], tuple[object, _Rows]],
    executor: str,
    monkeypatch: pytest.MonkeyPatch,
    record_compiled_sql: RecordCompiledSql,
    *,
    optimizer: bool,
) -> None:
    """A branch as long as it has shelves is false while it has none, and says so by a query."""
    monkeypatch.setattr(models.Branch, "__len__", _shelf_count, raising=False)
    annotation, rows = picked()

    def read(_root: object, _info: object) -> object:
        return rows()

    async def read_async(_root: object, _info: object) -> object:
        return await sync_to_async(rows)()

    schema = _schema(
        optional_annotation(annotation),
        optimizer=optimizer,
        resolver=read_async if executor == "async" else read,
    )
    _ = _tag(models.Branch.objects.create(name="hidden"), "tag")
    counts = record_compiled_sql("library_shelf")

    payload = _post(executor, schema, "{ tags { contentObject { __typename } } }")

    assert payload == {"data": {"tags": [{"contentObject": {"__typename": "SecondType"}}]}}
    assert counts == []


class _ReadsElsewhere:
    """A router whose reads go to a database that does not exist, unless they follow a row."""

    def db_for_read(self, _model: type[Model], **hints: object) -> str | None:
        row = hints.get("instance")
        return row._state.db if isinstance(row, Model) else "elsewhere"


@pytest.mark.parametrize("hinted", [False, True], ids=["annotation-alone", "hint-by-name"])
@pytest.mark.parametrize(
    ("document", "root"),
    [
        ("{ rows: tags { contentObject { name } } }", models.TaggedItem),
        ("{ rows: branches { tags { contentObject { name } } } }", models.Branch),
    ],
    ids=["root", "nested"],
)
@_EXECUTOR
def test_a_generic_key_is_read_on_the_database_of_its_row(
    executor: str,
    document: str,
    root: type[Model],
    record_compiled_sql: RecordCompiledSql,
    *,
    hinted: bool,
) -> None:
    """Prefetched by name, Django reads it from the one the router names, whatever holds the key.

    The key stays planned: one statement loads it, and the type's hook adds one a row.
    """
    schema = _schema(
        optional_annotation(_branch("hidden")),
        optimizer=True,
        hint=OptimizerHint.prefetch_related() if hinted else None,
        alias="default",
    )
    _ = _seed(4)
    sql = record_compiled_sql("library_branch")

    with override_settings(DATABASE_ROUTERS=[_ReadsElsewhere()]):
        payload = _post(executor, schema, document)

    assert "errors" not in payload, payload
    rows = json_list(payload, "data", "rows")
    held = rows if root is models.TaggedItem else [json_at(row, "tags", 0) for row in rows]
    assert held == [
        {"contentObject": {"name": "open 0"}},
        {"contentObject": None},
        {"contentObject": {"name": "open 2"}},
        {"contentObject": None},
    ]
    assert table_reads(sql, "library_branch") == {
        "library_branch": 5 if root is models.TaggedItem else 6,
    }


@_EXECUTOR
def test_every_kind_of_row_in_a_list_is_read_on_the_database_of_the_list(
    executor: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two content types under one key, one of a model whose default manager hides its rows."""
    manager = models.VisibleBranchManager()
    vars(manager)["model"] = models.Branch
    monkeypatch.setitem(vars(models.Branch._meta), "default_manager", manager)
    schema = _schema(
        optional_annotation(_branch_or_genre(None)),
        optimizer=True,
        alias="default",
    )
    _ = _seed(6, _TWO)

    with override_settings(DATABASE_ROUTERS=[_ReadsElsewhere()]):
        payload = _post(
            executor,
            schema,
            "{ tags { contentObject { ... on BranchType { name } ... on GenreType { name } } } }",
        )

    names = [
        "open 0",
        "open 1",
        "hidden 2",
        "hidden 3",
        "open 4",
        "open 5",
    ]
    assert payload == {"data": {"tags": [{"contentObject": {"name": name}} for name in names]}}


@_OPTIMIZER
def test_a_tag_under_the_content_type_of_a_proxy_is_served_beside_one_of_its_model(
    *,
    optimizer: bool,
) -> None:
    """Django takes one queryset for a content type, and reads a proxy's as the model's."""
    schema = _schema(optional_annotation(_branch(None)), optimizer=optimizer)
    branch = models.Branch.objects.create(name="Central")
    _ = _tag(branch, "model")
    _ = models.TaggedItem.objects.create(
        tag="proxy",
        content_type=ContentType.objects.get_for_model(
            models.VisibleBranch,
            for_concrete_model=False,
        ),
        object_id=branch.pk,
    )

    payload = _post("sync", schema, "{ tags { contentObject { name } } }")

    assert payload == {"data": {"tags": [{"contentObject": {"name": "Central"}}] * 2}}


def _held(root: models.Branch) -> list[str]:
    tags = root.tags.filter(tag__startswith="tag")
    return [str(read_attr(tag.content_object, "name")) for tag in tags.iterator(chunk_size=1)]


async def _held_async(root: models.Branch) -> list[str]:
    tags = root.tags.filter(tag__startswith="tag")
    return [
        str(read_attr(tag.content_object, "name")) async for tag in tags.aiterator(chunk_size=1)
    ]


@_EXECUTOR
def test_a_planned_list_read_again_in_chunks_keeps_its_keys_on_the_database_of_its_rows(
    executor: str,
) -> None:
    """Django runs the lookups once a chunk, and the branches of an async request take turns."""
    schema = _schema(
        optional_annotation(_branch(None)),
        optimizer=True,
        alias="default",
        read_again=_held_async if executor == "async" else _held,
    )
    _ = _seed(4)
    branches = [*models.Branch.objects.order_by("pk")]
    _ = [_tag(branch, f"tag again {number}") for branch in branches for number in range(2)]

    with override_settings(DATABASE_ROUTERS=[_ReadsElsewhere()]):
        payload = _post(
            executor,
            schema,
            "{ branches { name tags { contentObject { name } } held } }",
        )

    assert payload == {
        "data": {
            "branches": [
                {
                    "name": branch.name,
                    "tags": [{"contentObject": {"name": branch.name}}] * 3,
                    "held": [branch.name] * 3,
                }
                for branch in branches
            ],
        },
    }


def _targets(root: models.Branch) -> list[str]:
    return [str(read_attr(read_attr(tag, "target"), "name")) for tag in root.tags.all()]


@_EXECUTOR
@pytest.mark.parametrize("named_first", [False, True])
def test_two_lookups_by_name_on_one_list_each_load_the_key(
    executor: str,
    *,
    named_first: bool,
) -> None:
    """One lands on its ``to_attr``, the other on the key, both on the database of the tags."""
    lookups = [Prefetch("content_object", to_attr="target"), "content_object"]
    tags = models.TaggedItem.objects.prefetch_related(*lookups[:: -1 if named_first else 1])
    schema = _schema(
        optional_annotation(_branch(None)),
        optimizer=True,
        listed=OptimizerHint.prefetch(Prefetch("tags", tags)),
        alias="default",
        read_again=_targets,
    )
    _ = _seed(2)

    with override_settings(DATABASE_ROUTERS=[_ReadsElsewhere()]):
        payload = _post(executor, schema, "{ branches { name tags { tag } held } }")

    assert payload == {
        "data": {
            "branches": [
                {"name": branch.name, "tags": [{"tag": tag.tag}], "held": [branch.name]}
                for tag, branch in zip(
                    models.TaggedItem.objects.order_by("pk"),
                    models.Branch.objects.order_by("pk"),
                    strict=True,
                )
            ],
        },
    }


#: Lookups below a branch's tags that reach a second key through the rows of the first.
_BELOW_TAGS: dict[str, tuple[Prefetch[str] | str, ...]] = {
    "goes-on-through-the-key": ("content_object__shelves",),
    "passes-two-keys": ("content_object__tags__content_object",),
    "starts-at-a-to-attr": (
        GenericPrefetch(
            "content_object",
            [models.Branch.objects.using("default")],
            to_attr="target",
        ),
        Prefetch("target__tags", models.TaggedItem.objects.using("default"), to_attr="labels"),
        "target__labels__content_object",
    ),
    "names-a-to-attr": (Prefetch("content_object", to_attr="target"),),
}


@pytest.mark.parametrize(
    ("below", "reads"),
    [
        pytest.param("goes-on-through-the-key", {"library_branch": 2, "library_shelf": 1}),
        pytest.param("passes-two-keys", {"library_branch": 3, "library_taggeditem": 2}),
        pytest.param("starts-at-a-to-attr", {"library_branch": 3, "library_taggeditem": 2}),
        pytest.param("names-a-to-attr", {"library_branch": 2, "library_taggeditem": 1}),
    ],
)
@_EXECUTOR
@_ROWS
def test_a_generic_key_anywhere_in_a_hinted_path_is_read_on_the_database_of_its_row(
    executor: str,
    below: str,
    reads: dict[str, int],
    rows: int,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The router names a database that does not exist, so a read of it fails the request."""
    tags = models.TaggedItem.objects.prefetch_related(*_BELOW_TAGS[below])
    schema = _schema(
        optional_annotation(_branch(None)),
        optimizer=True,
        listed=OptimizerHint.prefetch(Prefetch("tags", tags)),
        alias="default",
    )
    _ = _seed(rows)
    sql = record_compiled_sql()

    with override_settings(DATABASE_ROUTERS=[_ReadsElsewhere()]):
        payload = _post(executor, schema, "{ branches { tags { tag } } }")

    assert payload == {
        "data": {"branches": [{"tags": [{"tag": f"tag {index}"}]} for index in range(rows)]},
    }
    assert table_reads(sql, *reads) == reads


def test_a_generic_prefetch_reads_the_database_its_querysets_name(
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The hint that names its rows' database keeps the key one statement for all of them."""
    hint = GenericPrefetch("content_object", [models.Branch.objects.using("default")])
    schema = _schema(
        optional_annotation(_branch(None)),
        optimizer=True,
        hint=OptimizerHint.prefetch(hint),
        alias="default",
    )
    served = _seed(6)

    sql = record_compiled_sql()

    with override_settings(DATABASE_ROUTERS=[_ReadsElsewhere()]):
        payload = _post("sync", schema, "{ tags { tag contentObject { name } } }")

    names = [f"{'hidden' if index % 2 else 'open'} {index}" for index in range(6)]
    assert json_list(payload, "data", "tags") == [
        {**row, "contentObject": {"name": name}} for row, name in zip(served, names, strict=True)
    ]
    assert _reads(sql, _SHAPES["one-type"]) == 1
