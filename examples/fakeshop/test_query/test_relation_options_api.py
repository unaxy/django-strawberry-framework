"""A relation redeclared with ``strawberry.field(...)`` options is read by the generated resolver.

A consumer redeclares a relation to give it a description, permission classes, extensions or
another published name. With no resolver of its own the field keeps the generated one, so the
target type's ``get_queryset`` hides the same rows, the optimizer plans the same statements and
an async request reads the relation, while the declared options wrap that read.

``CirculationDesk`` carries every relation kind: a forward key (``branch``), a one-to-one in both
directions (``shelf``, ``profile``), a many-to-many (``genres``), a reverse key (``children``) and
a generic relation (``tags``). Each target type hides the rows whose text starts with ``hidden``.
The control is the same schema with every relation annotated alone: a redeclared relation answers
the control's rows from the control's own statements, on both executors, with the optimizer
(under ``strictness="raise"``) and without it, at two sizes.

A relation the consumer's own resolver answers is the consumer's: nothing beneath it is planned,
a one-to-one back to its desk included, unless ``Meta.optimizer_hints`` names it, and then the
model's primary type is what the plan reads.

A column published by an interface or by the type's own annotation, which ``Meta.fields`` leaves
out, is read in the statement that loads its row.
"""

from collections.abc import Awaitable, Callable
from typing import Annotated, NamedTuple, TypeAlias

import pytest
import strawberry
from apps.library import models
from asgiref.sync import async_to_sync
from django.db.models import Model, QuerySet
from graphql_client import (
    JSONObject,
    RecordCompiledSql,
    SchemaMount,
    json_at,
    json_list,
    response_json,
    saved_pk,
    statement_counts,
    table_reads,
    tables_named,
)
from strategy_schemas import make_django_type
from strawberry import relay
from strawberry.extensions import FieldExtension
from strawberry.permission import BasePermission
from strawberry.types import Info, get_object_definition
from typing_extensions import override

from django_strawberry_framework import (
    DjangoListField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    OptimizerHint,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.utils._narrowing import optional_annotation
from django_strawberry_framework.utils.typing import object_result

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.usefixtures("private_registry")]

_MOUNT = SchemaMount(
    __name__,
    "graphql-relation-options/",
    async_route="graphql-relation-options-async/",
)
urlpatterns = _MOUNT.urlpatterns


class _Kind(NamedTuple):
    model: type[Model]
    column: str
    many: bool


_KINDS = {
    "branch": _Kind(models.Branch, "name", many=False),
    "shelf": _Kind(models.Shelf, "code", many=False),
    "profile": _Kind(models.DeskProfile, "code", many=False),
    "genres": _Kind(models.Genre, "name", many=True),
    "children": _Kind(models.DeskShift, "name", many=True),
    "tags": _Kind(models.TaggedItem, "tag", many=True),
}
_TARGET_TABLES = [kind.model._meta.db_table for kind in _KINDS.values()]
_QUERY = "{ desks { name %s } }" % " ".join(
    f"{name} {{ {kind.column} }}" for name, kind in _KINDS.items()
)

#: The relation and the desk's key, once for each time a guard or an extension ran.
_Asked: TypeAlias = list[tuple[str, object]]
_Targets: TypeAlias = dict[str, type[DjangoType]]

_OPTIMIZER = pytest.mark.parametrize("optimizer", [True, False], ids=["optimized", "unoptimized"])
_EXECUTOR = pytest.mark.parametrize("executor", ["sync", "async"])
_DESKS = pytest.mark.parametrize("desks", [3, 9])


def _guard(asked: _Asked, *, allows: bool = True) -> type[BasePermission]:
    class Guard(BasePermission):
        message = "readers only"

        @override
        def has_permission(
            self,
            source: object,
            info: Info[object, object],
            **kwargs: object,
        ) -> bool:
            asked.append((info.field_name, getattr(source, "pk", None)))
            return allows

    return Guard


def _async_guard(asked: _Asked, *, allows: bool = True) -> type[BasePermission]:
    class AsyncGuard(BasePermission):
        message = "readers only"

        @override
        async def has_permission(
            self,
            source: object,
            info: Info[object, object],
            **kwargs: object,
        ) -> bool:
            asked.append((info.field_name, getattr(source, "pk", None)))
            return allows

    return AsyncGuard


def _async_extension(asked: _Asked) -> FieldExtension:
    """An extension only an async executor can run, handing on the value unchanged."""

    class AsyncPassing(FieldExtension):
        @override
        async def resolve_async(
            self,
            next_: Callable[..., Awaitable[object]],
            source: object,
            info: Info[object, object],
            **kwargs: object,
        ) -> object:
            asked.append((info.field_name, getattr(source, "pk", None)))
            return await next_(source, info, **kwargs)

    return AsyncPassing()


def _extension(asked: _Asked) -> FieldExtension:
    """An extension with a method for each executor, handing on the value unchanged."""

    class Passing(type(_async_extension(asked))):
        @override
        def resolve(
            self,
            next_: Callable[..., object],
            source: object,
            info: Info[object, object],
            **kwargs: object,
        ) -> object:
            asked.append((info.field_name, getattr(source, "pk", None)))
            return next_(source, info, **kwargs)

    return Passing()


_SPELLINGS: dict[str, Callable[[_Asked], dict[str, object]]] = {
    "described": lambda _asked: {"description": "What this desk shows."},
    "guarded": lambda asked: {"permission_classes": [_guard(asked)]},
    "extended": lambda asked: {"extensions": [_extension(asked)]},
    "async-guarded": lambda asked: {"permission_classes": [_async_guard(asked)]},
    "async-extended": lambda asked: {"extensions": [_async_extension(asked)]},
}


def _target(
    name: str,
    kind: _Kind,
    *,
    hides: str = "hidden",
    primary: bool = True,
) -> type[DjangoType]:
    """A type over ``kind`` whose ``get_queryset`` hides the rows starting with ``hides``."""

    def get_queryset(
        _cls: type[DjangoType],
        queryset: QuerySet[Model],
        _info: object,
        **_kwargs: object,
    ) -> QuerySet[Model]:
        return queryset.exclude(**{f"{kind.column}__startswith": hides})

    return make_django_type(
        name,
        kind.model,
        ("id", kind.column),
        node=False,
        meta_extra={"primary": primary},
        namespace_extra={"get_queryset": classmethod(get_queryset)},
    )


def _targets() -> _Targets:
    """Declare a hiding type for every relation, on an empty registry."""
    registry.clear()
    return {name: _target(f"{name.title()}Type", kind) for name, kind in _KINDS.items()}


def _annotations(targets: _Targets) -> dict[str, object]:
    return {
        name: list[target] if _KINDS[name].many else optional_annotation(target)
        for name, target in targets.items()
    }


def _in_key_order(_root: object, _info: object) -> QuerySet[models.CirculationDesk]:
    return models.CirculationDesk.objects.order_by("pk")


def _publish(
    annotations: dict[str, object],
    assigned: dict[str, object],
    *,
    optimizer: bool,
    interfaces: tuple[type[object], ...] = (),
    unnamed: tuple[str, ...] = (),
    hints: dict[str, OptimizerHint] | None = None,
) -> DjangoSchema:
    """Serve desks of a type with these annotations and assigned fields.

    ``Meta.fields`` names them all but the ``unnamed``.
    """
    desk_type = make_django_type(
        "DeskType",
        models.CirculationDesk,
        ("name", *(n for n in dict.fromkeys([*annotations, *assigned]) if n not in unnamed)),
        node=False,
        meta_extra={"interfaces": interfaces, "optimizer_hints": hints or {}},
        namespace_extra={"__annotations__": annotations, **assigned},
    )

    listed = DjangoListField(desk_type, resolver=_in_key_order)
    query = strawberry.type(
        type("Query", (), {"__annotations__": {"desks": list[desk_type]}, "desks": listed}),
    )
    finalize_django_types()
    extension = DjangoOptimizerExtension(strictness="raise")
    return DjangoSchema(
        query=query,
        config=strawberry_config(),
        extensions=[lambda: extension] if optimizer else [],
    )


def _schema(options: dict[str, object] | None, *, optimizer: bool) -> DjangoSchema:
    """Every relation redeclared with ``options``, or annotated alone for ``None``."""
    annotations = _annotations(_targets())
    names = [] if options is None else list(annotations)
    assigned = {name: object_result(strawberry.field, **(options or {})) for name in names}
    return _publish(annotations, assigned, optimizer=optimizer)


def _seed(desks: int) -> list[JSONObject]:
    """Store ``desks`` desks and return the rows a reader sees of them.

    The single related rows of every other desk are hidden, every third desk has no profile, and
    each desk has a hidden and an open row in every many-side relation.
    """
    shown: list[JSONObject] = []
    for index in range(desks):
        state = "hidden" if index % 2 else "open"
        branch = models.Branch.objects.create(name=f"{state} branch {index}")
        shelf = models.Shelf.objects.create(code=f"{state} shelf {index}", branch=branch)
        desk = models.CirculationDesk.objects.create(
            name=f"desk {index}",
            branch=branch,
            shelf=shelf,
        )
        if index % 3 != 2:
            _ = models.DeskProfile.objects.create(code=f"{state} profile {index}", desk=desk)
        for each in ("hidden", "open"):
            desk.genres.add(models.Genre.objects.create(name=f"{each} genre {index}"))
            _ = models.DeskShift.objects.create(name=f"{each} shift {index}", desk=desk)
            _ = models.TaggedItem.objects.create(tag=f"{each}-tag-{index}", content_object=desk)
        is_open = state == "open"
        shown.append(
            {
                "name": f"desk {index}",
                "branch": {"name": f"open branch {index}"} if is_open else None,
                "shelf": {"code": f"open shelf {index}"} if is_open else None,
                "profile": (
                    {"code": f"open profile {index}"} if is_open and index % 3 != 2 else None
                ),
                "genres": [{"name": f"open genre {index}"}],
                "children": [{"name": f"open shift {index}"}],
                "tags": [{"tag": f"open-tag-{index}"}],
            },
        )
    return shown


def _every_read(*relations: str) -> _Asked:
    """Each of ``relations`` with each stored desk, once."""
    keys = [desk.pk for desk in models.CirculationDesk.objects.all()]
    return sorted((relation, saved_pk(key)) for relation in relations for key in keys)


async def _post_async(schema: strawberry.Schema, query: str) -> JSONObject:
    with _MOUNT.serving(schema):
        result = await AsyncTestClient().query(
            query,
            assert_no_errors=False,
            url="/graphql-relation-options-async/",
        )
    assert result.response.status_code == 200
    return response_json(result.response)


def _read(
    executor: str,
    schema: DjangoSchema,
    statements: list[str],
    query: str = _QUERY,
) -> tuple[JSONObject, list[str]]:
    """POST ``query``; return the payload and, in text order, what it added to ``statements``."""
    post = async_to_sync(_post_async) if executor == "async" else _MOUNT.payload
    before = len(statements)
    payload = post(schema, query)
    return payload, sorted(statements[before:])


@pytest.mark.parametrize(
    ("spelling", "executor", "runs"),
    [
        ("described", "sync", 0),
        ("described", "async", 0),
        ("guarded", "sync", 1),
        ("guarded", "async", 1),
        ("extended", "sync", 1),
        ("extended", "async", 1),
        ("async-guarded", "async", 1),
        ("async-extended", "async", 1),
    ],
)
@_OPTIMIZER
@_DESKS
def test_a_redeclared_relation_reads_as_the_annotated_one(
    record_compiled_sql: RecordCompiledSql,
    *,
    spelling: str,
    executor: str,
    runs: int,
    optimizer: bool,
    desks: int,
) -> None:
    """Every kind answers the rows its target's hook shows, from the annotated relation's statements.

    A guard or an extension runs once for each desk and relation, whatever the relation holds.
    """
    shown = _seed(desks)
    statements = record_compiled_sql()
    asked: _Asked = []
    control = _read(executor, _schema(None, optimizer=optimizer), statements)

    redeclared = _schema(_SPELLINGS[spelling](asked), optimizer=optimizer)
    payload, sql = _read(executor, redeclared, statements)

    assert payload == {"data": {"desks": shown}}
    assert (payload, sql) == control
    assert sorted(asked) == _every_read(*_KINDS) * runs


@_EXECUTOR
@_DESKS
def test_a_planned_redeclared_relation_costs_one_statement(
    record_compiled_sql: RecordCompiledSql,
    *,
    executor: str,
    desks: int,
) -> None:
    """Each target table is read once, whatever the number of desks."""
    _ = _seed(desks)
    schema = _schema({"description": "What this desk shows."}, optimizer=True)

    _payload, sql = _read(executor, schema, record_compiled_sql())

    assert table_reads(sql, *_TARGET_TABLES) == dict.fromkeys(_TARGET_TABLES, 1)


def test_a_redeclared_relation_publishes_its_description() -> None:
    """The options stay on the published field."""
    schema = _schema({"description": "What this desk shows."}, optimizer=True)

    payload = _MOUNT.payload(
        schema,
        '{ __type(name: "DeskType") { fields { name description } } }',
    )

    published = {
        json_at(field, "name"): json_at(field, "description")
        for field in json_list(payload, "data", "__type", "fields")
    }
    assert published == {"name": None, **dict.fromkeys(_KINDS, "What this desk shows.")}


def test_a_redeclared_to_many_relation_of_a_relay_type_publishes_its_list_alone() -> None:
    """``graphql_type=`` alone makes the relation the consumer's: no connection takes its place."""
    _ = _seed(2)
    registry.clear()
    genre_type = make_django_type("GenreType", models.Genre, ("id", "name"))
    kinds = object_result(
        strawberry.field,
        description="What this desk lends.",
        graphql_type=list[genre_type],
    )
    schema = _publish({}, {"genres": kinds}, optimizer=True, interfaces=(relay.Node,))

    payload = _MOUNT.payload(
        schema,
        '{ __type(name: "DeskType") { fields { name description } } desks { genres { name } } }',
    )

    published = {
        json_at(field, "name"): json_at(field, "description")
        for field in json_list(payload, "data", "__type", "fields")
    }
    assert published.keys() == {"id", "name", "genres"}
    assert published["genres"] == "What this desk lends."
    assert json_at(payload, "data", "desks") == [
        {"genres": [{"name": f"hidden genre {index}"}, {"name": f"open genre {index}"}]}
        for index in range(2)
    ]


@pytest.mark.parametrize(
    ("guard", "executor"),
    [(_guard, "sync"), (_guard, "async"), (_async_guard, "async")],
    ids=["sync", "sync-guard-async", "async-guard-async"],
)
@pytest.mark.parametrize(
    ("relation", "data"),
    [("branch", {"desks": [{"name": "desk 0", "branch": None}]}), ("genres", None)],
)
@_OPTIMIZER
def test_a_refused_reader_gets_the_guards_error(
    *,
    guard: Callable[..., type[BasePermission]],
    executor: str,
    relation: str,
    data: object,
    optimizer: bool,
) -> None:
    """A refusal answers the guard's own message at the relation's path."""
    _ = _seed(1)
    asked: _Asked = []
    schema = _schema({"permission_classes": [guard(asked, allows=False)]}, optimizer=optimizer)
    query = f"{{ desks {{ name {relation} {{ {_KINDS[relation].column} }} }} }}"

    payload, _sql = _read(executor, schema, [], query)

    assert payload["data"] == data
    assert [
        (json_at(error, "message"), json_at(error, "path"))
        for error in json_list(payload, "errors")
    ] == [("readers only", ["desks", 0, relation])]
    assert asked == _every_read(relation)


@pytest.mark.parametrize(
    ("guard", "executor"),
    [(_guard, "sync"), (_guard, "async"), (_async_guard, "async")],
    ids=["sync", "sync-guard-async", "async-guard-async"],
)
@pytest.mark.parametrize("relation", ["branch", "genres"])
def test_a_refused_reader_costs_no_read_of_the_target(
    record_compiled_sql: RecordCompiledSql,
    *,
    guard: Callable[..., type[BasePermission]],
    executor: str,
    relation: str,
) -> None:
    """The guard is asked before the relation is read, so an unplanned one is never read."""
    _ = _seed(3)
    schema = _schema({"permission_classes": [guard([], allows=False)]}, optimizer=False)
    query = f"{{ desks {{ {relation} {{ {_KINDS[relation].column} }} }} }}"

    _payload, sql = _read(executor, schema, record_compiled_sql(), query)

    assert statement_counts(sql) == {"library_circulationdesk": 1}
    assert tables_named(sql, _KINDS[relation].model._meta.db_table) == []


@_DESKS
def test_an_async_guard_inherited_from_an_interface_wraps_the_generated_read(desks: int) -> None:
    """The type's own field declares a description; the interface's field has the guard.

    Strawberry copies the interface's guard onto the type's field from 0.342 on, and an older
    release publishes the field without it. The guard runs for each one published.
    """
    shown = _seed(desks)
    asked: _Asked = []
    annotations = _annotations(_targets())
    guarded = {
        name: object_result(strawberry.field, permission_classes=[_async_guard(asked)])
        for name in annotations
    }
    guarded_desk = strawberry.interface(
        type("GuardedDesk", (), {"__annotations__": dict(annotations), **guarded}),
    )
    described = {name: object_result(strawberry.field, description="Shown.") for name in _KINDS}
    schema = _publish(annotations, described, optimizer=False, interfaces=(guarded_desk,))

    payload, _sql = _read("async", schema, [])

    assert payload == {"data": {"desks": shown}}
    desk_type = registry.get(models.CirculationDesk)
    field = get_object_definition(desk_type, strict=True).get_field("branch")
    assert field is not None
    assert sorted(asked) == _every_read(*_KINDS) * len(field.permission_classes)


@_OPTIMIZER
def test_a_relation_typed_by_its_field_is_published_under_its_name(*, optimizer: bool) -> None:
    """``graphql_type=`` types the relation with no annotation; its target's hook still hides."""
    _ = _seed(3)
    types = _annotations(_targets())
    assigned = {
        "branch": object_result(
            strawberry.field,
            name="home",
            graphql_type=types["branch"],
        ),
        "genres": object_result(
            strawberry.field,
            name="kinds",
            graphql_type=types["genres"],
        ),
    }
    schema = _publish({}, assigned, optimizer=optimizer)

    payload = _MOUNT.payload(schema, "{ desks { home { name } kinds { name } } }")

    assert payload == {
        "data": {
            "desks": [
                {"home": {"name": "open branch 0"}, "kinds": [{"name": "open genre 0"}]},
                {"home": None, "kinds": [{"name": "open genre 1"}]},
                {"home": {"name": "open branch 2"}, "kinds": [{"name": "open genre 2"}]},
            ],
        },
    }


@_DESKS
def test_a_key_only_selection_of_a_redeclared_relation_reads_no_target(
    record_compiled_sql: RecordCompiledSql,
    desks: int,
) -> None:
    """A target with no hook answers its key from the desk's own column."""
    _ = _seed(desks)
    registry.clear()
    branch_type = make_django_type("BranchType", models.Branch, ("id", "name"), node=False)
    described = object_result(strawberry.field, description="Where the desk stands.")
    schema = _publish({"branch": branch_type}, {"branch": described}, optimizer=True)

    payload, sql = _read("sync", schema, record_compiled_sql(), "{ desks { branch { id } } }")

    stored = models.CirculationDesk.objects.order_by("pk")
    assert payload == {
        "data": {"desks": [{"branch": {"id": saved_pk(desk.branch.pk)}} for desk in stored]},
    }
    assert statement_counts(sql) == {"library_circulationdesk": 1}


@_EXECUTOR
@_OPTIMIZER
def test_a_relation_with_a_resolver_of_its_own_is_the_consumers(
    record_compiled_sql: RecordCompiledSql,
    *,
    executor: str,
    optimizer: bool,
) -> None:
    """The consumer's value is served as it is: the hook never sees it and no target is read."""
    _ = _seed(3)
    targets = _targets()

    def own_branch(root: models.CirculationDesk) -> object:
        return models.Branch(name=f"hidden branch of {root.name}")

    own = object_result(strawberry.field, resolver=own_branch, description="The consumer's own.")
    schema = _publish(
        {"branch": optional_annotation(targets["branch"])},
        {"branch": own},
        optimizer=optimizer,
    )

    payload, sql = _read(
        executor,
        schema,
        record_compiled_sql(),
        "{ desks { name branch { name } } }",
    )

    assert payload == {
        "data": {
            "desks": [
                {"name": "desk 0", "branch": {"name": "hidden branch of desk 0"}},
                {"name": "desk 1", "branch": {"name": "hidden branch of desk 1"}},
                {"name": "desk 2", "branch": {"name": "hidden branch of desk 2"}},
            ],
        },
    }
    assert statement_counts(sql) == {"library_circulationdesk": 1}


def _own_profile(root: models.CirculationDesk) -> object:
    return root.profile


def _answered_profile_schema(hints: dict[str, OptimizerHint], **answered: object) -> DjangoSchema:
    """Desks whose own resolver answers ``profile``, which leads back to its desk."""
    registry.clear()
    profile_type = make_django_type(
        "DeskProfileType",
        models.DeskProfile,
        ("code", "desk"),
        node=False,
    )
    return _publish(
        {"profile": optional_annotation(profile_type), "object_id": int | None},
        {"profile": object_result(strawberry.field, resolver=_own_profile), **answered},
        optimizer=True,
        hints=hints,
    )


_WAY_BACK = "{ desks { name profile { code desk { objectId } } } }"


def test_the_way_back_from_a_relation_the_consumer_answers_is_not_planned(
    record_compiled_sql: RecordCompiledSql,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The desk's statement loads no column only its own way back selects, and strictness says so."""
    _ = _seed(2)
    schema = _answered_profile_schema({})

    payload, sql = _read("sync", schema, record_compiled_sql(), _WAY_BACK)

    assert payload["data"] == {
        "desks": [{"name": f"desk {index}", "profile": None} for index in range(2)],
    }
    assert [json_at(error, "path") for error in json_list(payload, "errors")] == [
        [
            "desks",
            index,
            "profile",
            "desk",
        ]
        for index in range(2)
    ]
    assert "Unplanned N+1: desk (its row deferred a selected column)" in caplog.text
    (desks,) = tables_named(sql, "library_circulationdesk")
    assert '"object_id"' not in desks


def _name_length(root: models.CirculationDesk) -> int:
    return len(root.name)


def test_a_deferred_column_the_consumer_answers_is_no_unplanned_read(
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The desk behind ``profile`` has no ``object_id`` loaded, and the resolver reads none."""
    _ = _seed(2)
    own = object_result(strawberry.field, resolver=_name_length)
    schema = _answered_profile_schema({}, object_id=own)

    payload, sql = _read("sync", schema, record_compiled_sql(), _WAY_BACK)

    assert payload == {
        "data": {
            "desks": [
                {
                    "name": f"desk {index}",
                    "profile": {
                        "code": f"{'hidden' if index else 'open'} profile {index}",
                        "desk": {"objectId": 6},
                    },
                }
                for index in range(2)
            ],
        },
    }
    assert not any('"object_id"' in text for text in tables_named(sql, "library_circulationdesk"))


@pytest.mark.parametrize(
    ("hint", "statements"),
    [
        (OptimizerHint(), {"library_circulationdesk": 1}),
        (OptimizerHint.select_related(), {"library_circulationdesk": 1}),
        (
            OptimizerHint.prefetch_related(),
            {"library_circulationdesk": 1, "library_deskprofile": 1},
        ),
    ],
    ids=["empty", "select", "prefetch"],
)
@_EXECUTOR
@_DESKS
def test_a_hinted_relation_the_consumer_answers_loads_the_row_it_leads_back_to(
    record_compiled_sql: RecordCompiledSql,
    *,
    hint: OptimizerHint,
    statements: dict[str, int],
    executor: str,
    desks: int,
) -> None:
    """A resolver may answer another desk's profile, so the desk behind it is joined for itself."""
    _ = _seed(desks)
    for desk in models.CirculationDesk.objects.filter(profile=None):
        _ = models.DeskProfile.objects.create(code=f"late profile {desk.pk}", desk=desk)
    _ = models.CirculationDesk.objects.update(object_id=7)
    schema = _answered_profile_schema({"profile": hint})

    payload, sql = _read(executor, schema, record_compiled_sql(), _WAY_BACK)

    stored = models.DeskProfile.objects.order_by("desk").select_related("desk")
    assert payload == {
        "data": {
            "desks": [
                {
                    "name": profile.desk.name,
                    "profile": {"code": profile.code, "desk": {"objectId": 7}},
                }
                for profile in stored
            ],
        },
    }
    assert statement_counts(sql) == statements
    assert sum(text.count('JOIN "library_circulationdesk"') for text in sql) == 1


def _branch_types() -> tuple[type[DjangoType], type[DjangoType]]:
    """The primary branch type, showing every row, and a secondary one hiding the open rows."""
    registry.clear()
    branch_type = make_django_type(
        "BranchType",
        models.Branch,
        ("id", "name"),
        node=False,
        meta_extra={"primary": True},
    )
    closed_type = _target("ClosedBranchType", _KINDS["branch"], hides="open", primary=False)
    return branch_type, closed_type


def _own_branch(root: models.CirculationDesk) -> object:
    return root.branch


@pytest.mark.parametrize(
    ("hint", "statements"),
    [
        (OptimizerHint(), {"library_circulationdesk": 1}),
        (OptimizerHint.prefetch_related(), {"library_circulationdesk": 1, "library_branch": 1}),
    ],
    ids=["empty", "prefetch"],
)
@_EXECUTOR
def test_a_hinted_relation_answered_as_a_secondary_type_is_planned_as_the_primary(
    record_compiled_sql: RecordCompiledSql,
    *,
    hint: OptimizerHint,
    statements: dict[str, int],
    executor: str,
) -> None:
    """The resolver finds the rows the primary type shows: the secondary's hook never runs."""
    _ = _seed(3)
    _primary, closed_type = _branch_types()
    own = object_result(
        strawberry.field,
        resolver=_own_branch,
        graphql_type=optional_annotation(closed_type),
    )
    schema = _publish({}, {"branch": own}, optimizer=True, hints={"branch": hint})

    payload, sql = _read(
        executor,
        schema,
        record_compiled_sql(),
        "{ desks { branch { __typename name } } }",
    )

    names = ["open branch 0", "hidden branch 1", "open branch 2"]
    assert payload == {
        "data": {
            "desks": [
                {"branch": {"__typename": "ClosedBranchType", "name": name}} for name in names
            ],
        },
    }
    assert statement_counts(sql) == statements


@_EXECUTOR
@_OPTIMIZER
def test_a_relation_the_consumer_answers_may_be_a_union_with_a_hooked_member(
    *,
    executor: str,
    optimizer: bool,
) -> None:
    """No generated read skips the member's ``get_queryset``, so the type finalizes and answers."""
    _ = _seed(2)
    branch_type, closed_type = _branch_types()

    def own_branch(root: models.CirculationDesk) -> object:
        return strawberry.cast(closed_type, models.Branch(name=f"branch of {root.name}"))

    either = Annotated[branch_type | closed_type, strawberry.union("AnyBranch")]
    schema = _publish(
        {"branch": optional_annotation(either)},
        {"branch": object_result(strawberry.field, resolver=own_branch)},
        optimizer=optimizer,
    )

    payload, _sql = _read(
        executor,
        schema,
        [],
        "{ desks { name branch { __typename ... on ClosedBranchType { name } } } }",
    )

    assert payload == {
        "data": {
            "desks": [
                {
                    "name": f"desk {index}",
                    "branch": {
                        "__typename": "ClosedBranchType",
                        "name": f"branch of desk {index}",
                    },
                }
                for index in range(2)
            ],
        },
    }


@pytest.mark.parametrize("typed_by", ["annotation", "field"])
@_OPTIMIZER
def test_a_redeclared_relation_follows_the_secondary_type_it_names(
    *,
    typed_by: str,
    optimizer: bool,
) -> None:
    """The type the relation is given decides which rows show, not the model's primary type."""
    _ = _seed(3)
    _ = _targets()
    closed_type = _target("ClosedBranchType", _KINDS["branch"], hides="open", primary=False)
    shown = optional_annotation(closed_type)
    typed: dict[str, object] = {"graphql_type": shown} if typed_by == "field" else {}
    schema = _publish(
        {} if typed else {"branch": shown},
        {"branch": object_result(strawberry.field, description="A closed branch.", **typed)},
        optimizer=optimizer,
    )

    payload = _MOUNT.payload(schema, "{ desks { branch { name } } }")

    assert payload == {
        "data": {
            "desks": [{"branch": None}, {"branch": {"name": "hidden branch 1"}}, {"branch": None}],
        },
    }


def _schema_naming_no_column(asked: _Asked, *, optimizer: bool) -> DjangoSchema:
    """Publish two columns ``Meta.fields`` leaves out: an interface's, guarded, and a key's own."""
    registry.clear()
    guarded = object_result(strawberry.field, permission_classes=[_guard(asked)])
    numbered = strawberry.interface(
        type(
            "Numbered",
            (),
            {"__annotations__": {"object_id": int | None}, "object_id": guarded},
        ),
    )
    profile_type = make_django_type(
        "DeskProfileType",
        models.DeskProfile,
        ("code", "desk"),
        node=False,
    )
    return _publish(
        {"branch_id": int, "profile": optional_annotation(profile_type)},
        {},
        optimizer=optimizer,
        interfaces=(numbered,),
        unnamed=("branch_id",),
    )


def _stored_columns() -> list[JSONObject]:
    """Number every desk and return the two columns of each."""
    _ = models.CirculationDesk.objects.update(object_id=7)
    stored = models.CirculationDesk.objects.order_by("pk").select_related("branch")
    return [{"objectId": 7, "branchId": saved_pk(desk.branch.pk)} for desk in stored]


@_EXECUTOR
@_OPTIMIZER
@_DESKS
def test_a_column_meta_fields_leaves_out_is_read_with_its_row(
    record_compiled_sql: RecordCompiledSql,
    *,
    executor: str,
    optimizer: bool,
    desks: int,
) -> None:
    """Beside a column it names, each costs no statement, and the guard runs once a row."""
    _ = _seed(desks)
    shown = _stored_columns()
    asked: _Asked = []
    schema = _schema_naming_no_column(asked, optimizer=optimizer)

    payload, sql = _read(
        executor,
        schema,
        record_compiled_sql(),
        "{ desks { name objectId branchId } }",
    )

    assert payload == {
        "data": {
            "desks": [{"name": f"desk {index}", **row} for index, row in enumerate(shown)],
        },
    }
    assert statement_counts(sql) == {"library_circulationdesk": 1}
    assert sorted(asked) == _every_read("objectId")


@_EXECUTOR
def test_a_left_out_column_only_the_way_back_selects_is_read_with_its_row(
    record_compiled_sql: RecordCompiledSql,
    executor: str,
) -> None:
    """Behind the desk's one-to-one and back, the columns are the desk's own, in one statement."""
    _ = _seed(2)
    shown = _stored_columns()
    schema = _schema_naming_no_column([], optimizer=True)

    payload, sql = _read(
        executor,
        schema,
        record_compiled_sql(),
        "{ desks { name profile { desk { objectId branchId } } } }",
    )

    assert payload == {
        "data": {
            "desks": [
                {"name": f"desk {index}", "profile": {"desk": row}}
                for index, row in enumerate(shown)
            ],
        },
    }
    assert statement_counts(sql) == {"library_circulationdesk": 1}
