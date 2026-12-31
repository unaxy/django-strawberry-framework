"""GlobalID filters accept only the target's configured emitted identifier spellings.

These native Relay types use real Meta strategies and emit identifiers over HTTP.
The JSON consumer applies its associated FilterSet; a typed GlobalID consumer uses
its bound public filter primitive to preserve Strawberry's already-decoded value.
A FilterSet built directly, with no schema, accepts the type name its two Relay owners
share, though decoding that name with no schema is ambiguous, and refuses another Relay
type's id. Whichever owner of a shared filterset a schema publishes, or both under a
converter's two names, its served ``id`` filter takes the ids that owner emits, a proxy
model's label included, and refuses another Relay type's.
A GlobalID filter into a model no type exposes compares the node id on the relation's
key, through a ``GenericRelation`` too; one on a ``GenericForeignKey`` is refused at an
unbound set's first use unless a ``method`` filters it. So is a model-choice filter on
one unless a ``method`` or a ``filter`` override of its own filters it; through a
``GenericRelation`` it keeps the tagged rows, and on a name only the type's queryset
holds (a ``FilteredRelation`` alias, a text annotation) it serves rows. So is a
column-typed filter on one, while a ``method`` or a ``filter`` override of its own
answers rows unserved. A shipped filter whose path continues past
one (``content_object__name``) filters by a ``get_queryset`` annotation of the path and,
over rows annotating none, is refused per request naming the key, while a ``method``, a
``filter`` override or a consumer ``get_filter_predicate`` over such a path answers rows
served and unserved, and the annotation's own refusal of a lookup stays Django's
``FieldError``.
A relation key whose hops re-enter its own set's table takes the id the type registered
for the relation's target mints, under its published name, whichever type the set or the
walk's target rows answer for, and so does a consumer leaf ending on the re-entry's
primary key past an undeclared hop (``shelf__books__id``), served, applied sync or async,
and on the raw form. An id only a ``get_queryset`` annotation holds compares only over
rows its type answers for, and is refused over rows another type answers for. A leaf
ending on a relation target's key past a declared hop into a set no type wires names a
row as the type registered for the target does; past a hop into a set a secondary wires,
as that secondary. A GlobalID filter whose path starts at a ``FilteredRelation`` alias
(bare, ``__id``, ``__pk``) decodes, validates and refuses as the same filter over the
relation the alias joins does, over the rows Django's join of the alias reads (its
condition applied), on every placement and driver; the build cannot see the alias, so an
encode-only target through one is refused per request. An id-only forward relation into a
type whose type-name slot a ``callable`` strategy or a ``resolve_typename`` override computes
keeps its join and answers the id the joined row answers. Under a query that join's
projection is planned from the selection, not from the id code: a column the id code (a slot,
or a consumer ``resolve_id``) reads that the projection leaves out loads once per row, an
error on the async view, unless the type's ``get_queryset`` projects it, which the package's
connection root runs and a hand-written root resolver does not. A source-side
``.only("branch__name")`` (the resolver's queryset, or the source type's ``get_queryset``)
keeps that column in the one joined statement, and a ``relay.NodeID`` on the one column the
id reads is projected on every path. A relation published as a secondary type whose id reads
the key is served from the stored key, whatever the model's primary type reads its ids from.
"""

import asyncio
import functools
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import ClassVar, NamedTuple, TypeVar

import pytest
import strawberry
from apps.library import models
from asgiref.sync import sync_to_async
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldError
from django.db import connection
from django.db.models import (
    CharField,
    F,
    FilteredRelation,
    Model,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    Value,
)
from django.db.models.functions import Cast, Concat
from django.test.utils import CaptureQueriesContext
from django_filters import (
    CharFilter,
    Filter,
    ModelChoiceFilter,
    ModelMultipleChoiceFilter,
    MultipleChoiceFilter,
    NumberFilter,
)
from graphql_client import (
    JSONObject,
    RecordCompiledSql,
    SchemaMount,
    app_tables,
    captured_sql,
    graphql_payload,
    json_at,
    json_int,
    json_list,
    json_object,
    json_str,
    response_json,
    statement_counts,
    statement_table,
    table_reads,
    tables_named,
)
from strategy_schemas import make_django_type
from strawberry import relay
from strawberry.scalars import JSON
from strawberry.schema.name_converter import NameConverter
from strawberry.types import Info
from strawberry.types.base import StrawberryList, StrawberryObjectDefinition
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnectionField,
    DjangoOptimizerExtension,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.filters import (
    FilterSet,
    GlobalIDFilter,
    GlobalIDMultipleChoiceFilter,
    RelatedFilter,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils._narrowing import (
    is_list_or_tuple,
    is_queryset,
    is_str,
    require,
    require_instance,
)
from tests._idioms import ApiPrefix, saved_pk

pytestmark = pytest.mark.usefixtures("private_registry")
_M = TypeVar("_M", bound=Model)
_URL = "/graphql-globalid-strategies/"
_ASYNC_URL = "/graphql-globalid-strategies-async/"


_MOUNT = SchemaMount(
    __name__,
    "graphql-globalid-strategies/",
    async_route="graphql-globalid-strategies-async/",
)
urlpatterns = _MOUNT.urlpatterns


def _branches() -> None:
    models.Branch.objects.create(name="Target", city="Boston")
    models.Branch.objects.create(name="Sibling", city="Boston")


def _schema(strategy: str | None) -> DjangoSchema:
    registry.clear()

    class BranchIdentityFilter(FilterSet):
        chosen = GlobalIDFilter(field_name="id")

        class Meta:
            model = models.Branch
            fields = []

    class BranchStrategyNode(DjangoType):
        class Meta:
            model = models.Branch
            fields = ("id", "name")
            if strategy is not None:
                interfaces = (relay.Node,)
                globalid_strategy = strategy
            filterset_class = BranchIdentityFilter

    @strawberry.type
    class Query:
        def _rows(
            self,
            info: Info[object, object],
            where: JSON | None = None,
        ) -> QuerySet[models.Branch]:
            rows = models.Branch.objects.order_by("pk")
            return rows if where is None else BranchIdentityFilter.apply_sync(where, rows, info)

        def _decoded(self, value: relay.GlobalID) -> QuerySet[models.Branch]:
            rows = models.Branch.objects.order_by("pk")
            filters = BranchIdentityFilter(queryset=rows)
            return filters.filters["chosen"].filter(rows, value)

        rows: QuerySet[models.Branch] = strawberry.field(
            resolver=_rows,
            graphql_type=StrawberryList(BranchStrategyNode),
        )
        decoded: QuerySet[models.Branch] = strawberry.field(
            resolver=_decoded,
            graphql_type=StrawberryList(BranchStrategyNode),
        )

    finalize_django_types()
    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )


def _post(
    schema: DjangoSchema,
    query: str,
    variables: Mapping[str, object] | None = None,
) -> JSONObject:
    with _MOUNT.serving(schema):
        return graphql_payload(query, variables=variables, url=_URL)


def _emitted_id(schema: DjangoSchema) -> str:
    payload = _post(schema, "{ rows { id name } }")
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "rows", 0, "name") == "Target"
    assert json_at(payload, "data", "rows", 1, "name") == "Sibling"
    rows = json_list(json_object(payload, "data"), "rows")
    assert len(rows) == 2, payload
    value = json_at(payload, "data", "rows", 0, "id")
    assert isinstance(value, str), payload
    return value


def _filter(schema: DjangoSchema, value: object) -> JSONObject:
    return _post(
        schema,
        "query($where: JSON!) { rows(where: $where) { name } }",
        {"where": {"chosen": value}},
    )


def _accepts(payload: JSONObject, field: str = "rows") -> None:
    assert "errors" not in payload, payload
    assert payload["data"] == {field: [{"name": "Target"}]}, payload


def _alternate_payload(emitter: str, target: str) -> JSONObject:
    """Send the id ``emitter``'s strategy mints to ``target``'s filter, after its own id."""
    _branches()
    alternate_id = _emitted_id(_schema(emitter))
    receiving_schema = _schema(target)
    own_id = _emitted_id(receiving_schema)
    _accepts(_filter(receiving_schema, own_id))
    return _filter(receiving_schema, alternate_id)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "emitter",
    [
        pytest.param("model", id="combined-accepts-model-slot"),
        pytest.param("type", id="combined-accepts-type-slot"),
    ],
)
def test_globalid_filter_strategy_accepts_only_its_emitted_spellings(emitter: str) -> None:
    """A combined type+model Relay target accepts each spelling either strategy emits.

    A single strategy's refusal of the other's spelling is
    ``test_globalid_filter_strategy_refuses_the_other_strategys_spelling``.
    """
    payload = _alternate_payload(emitter, "type+model")
    _accepts(payload)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("emitter", "target", "message"),
    [
        pytest.param(
            "type",
            "model",
            "GlobalID type mismatch: filter expects library.branch but received BranchStrategyNode",
            id="model-refuses-type-slot",
        ),
        pytest.param(
            "model",
            "type",
            "GlobalID type mismatch: filter expects BranchStrategyNode but received library.branch",
            id="type-refuses-model-slot",
        ),
    ],
)
def test_globalid_filter_strategy_refuses_the_other_strategys_spelling(
    emitter: str,
    target: str,
    message: str,
) -> None:
    """A single-strategy Relay target refuses the spelling the other strategy emits.

    The mismatch is the decoder's plain refusal, carrying no extensions code.
    """
    payload = _alternate_payload(emitter, target)
    assert payload == {
        "data": None,
        "errors": [
            {"message": message, "locations": [{"line": 1, "column": 24}], "path": ["rows"]},
        ],
    }, payload


@pytest.mark.django_db
def test_global_id_for_mints_the_type_plus_model_id_the_type_emits() -> None:
    """Under ``globalid_strategy="type+model"`` the helper mints exactly the id the type emits.

    The emitted payload slot is the model label, not the type name.
    """
    _branches()
    schema = _schema("type+model")
    emitted = _emitted_id(schema)
    node_type = registry.get(models.Branch)
    assert node_type is not None
    target = models.Branch.objects.get(name="Target")
    assert emitted == global_id_for(node_type, saved_pk(target))
    assert relay.GlobalID.from_id(emitted).type_name == "library.branch"


@pytest.mark.django_db
def test_a_bound_globalid_filter_accepts_a_typed_globalid_argument() -> None:
    """A typed emitted ID works without apply context at its associated public filter."""
    _branches()
    schema = _schema("type")
    value = _emitted_id(schema)

    payload = _post(
        schema,
        "query($value: ID!) { decoded(value: $value) { name } }",
        {"value": value},
    )

    _accepts(payload, "decoded")


def _shared_name_payload(minter: str) -> JSONObject:
    """Filter branches through a direct ``.qs`` by the ``Target`` key as ``minter`` mints it.

    ``SharedBranch`` names both Relay owners of the filterset, ``OtherShelf`` a Relay type
    over another model.
    """
    _branches()

    class SharedBranchFilter(FilterSet):
        chosen = GlobalIDFilter(field_name="id")

        class Meta:
            model = models.Branch
            fields = []

    owner, _second_owner = (
        make_django_type(
            "SharedBranch",
            models.Branch,
            ("id", "name"),
            meta_extra={
                "primary": primary,
                "globalid_strategy": "type",
                "filterset_class": SharedBranchFilter,
            },
        )
        for primary in (True, False)
    )
    other = make_django_type(
        "OtherShelf",
        models.Shelf,
        ("id",),
        meta_extra={"globalid_strategy": "type"},
    )

    @strawberry.type
    class Query:
        def _rows(self, where: JSON) -> QuerySet[models.Branch]:
            rows = models.Branch.objects.order_by("pk")
            return SharedBranchFilter(data=json_object(where), queryset=rows).qs

        rows: QuerySet[models.Branch] = strawberry.field(
            resolver=_rows,
            graphql_type=StrawberryList(owner),
        )

    finalize_django_types()
    schema = DjangoSchema(query=Query, config=strawberry_config())
    minters = {"SharedBranch": owner, "OtherShelf": other}
    target = models.Branch.objects.get(name="Target")
    return _filter(schema, global_id_for(minters[minter], saved_pk(target)))


@pytest.mark.django_db
def test_a_direct_filterset_accepts_the_type_name_its_two_relay_owners_share() -> None:
    """With no schema the slot is compared with the target's own spelling, never decoded.

    Relay owners share a filterset only under one ``graphql_type_name``
    (``types/finalizer.py::_check_set_owner_axes``), which names two registered types, so
    decoding it without a schema is ambiguous.
    """
    _accepts(_shared_name_payload("SharedBranch"))


@pytest.mark.django_db
def test_a_direct_filterset_two_relay_owners_share_refuses_another_types_id() -> None:
    """With no schema a type name other than the owners' is a mismatch, whatever row its key names."""
    payload = _shared_name_payload("OtherShelf")
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": (
                    "GlobalID type mismatch: filter expects SharedBranch but received OtherShelf"
                ),
                "locations": [{"line": 1, "column": 24}],
                "path": ["rows"],
            },
        ],
    }, payload


class _SharedOwners(NamedTuple):
    """Two Relay owners of one filterset, and a Relay type over another model."""

    filterset: type[FilterSet]
    owners: list[type[DjangoType]]
    other: type[DjangoType]


def _shared_owners(strategy: str, *, proxy: bool = False) -> _SharedOwners:
    """Declare both ``SharedBranch`` owners, the second over ``ProxyBranch`` when ``proxy``."""
    _branches()

    class SharedBranchFilter(FilterSet):
        class Meta:
            model = models.Branch
            fields = {"id": ["exact", "in"]}

    owners = [
        make_django_type(
            "SharedBranch",
            models.ProxyBranch if proxy and index else models.Branch,
            ("id", "name"),
            meta_extra={
                "primary": proxy or index == 0,
                "globalid_strategy": strategy,
                "filterset_class": SharedBranchFilter,
            },
            namespace_extra={"published_as": f"Owner{index}"},
        )
        for index in range(2)
    ]
    other = make_django_type(
        "OtherShelf",
        models.Shelf,
        ("id",),
        meta_extra={"globalid_strategy": strategy},
    )
    return _SharedOwners(SharedBranchFilter, owners, other)


def _one_owner_schema(shared: _SharedOwners, published: int) -> DjangoSchema:
    """Serve one owner through a connection, whose ``filter:`` the set generates."""

    @strawberry.type
    class Query:
        rows = DjangoConnectionField(shared.owners[published])

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


def _served_filter(schema: DjangoSchema, lookup: str, value: object) -> JSONObject:
    literal = json.dumps(value)
    return _post(
        schema,
        f"{{ rows(filter: {{id: {{{lookup}: {literal}}}}}) {{ edges {{ node {{ name }} }} }} }}",
    )


@pytest.mark.django_db
@pytest.mark.parametrize("published", [0, 1], ids=["first-owner", "second-owner"])
@pytest.mark.parametrize("proxy", [False, True], ids=["one-model", "proxy"])
@pytest.mark.parametrize("strategy", ["model", "type", "type+model"])
@pytest.mark.parametrize("lookup", ["exact", "in"])
def test_each_owner_of_a_shared_filterset_filters_by_the_id_it_emits(
    lookup: str,
    strategy: str,
    published: int,
    *,
    proxy: bool,
) -> None:
    """The set is bound to its first owner, but serves the ids of whichever owner is published."""
    schema = _one_owner_schema(_shared_owners(strategy, proxy=proxy), published)
    emitted = _post(schema, "{ rows { edges { node { id name } } } }")
    assert json_at(emitted, "data", "rows", "edges", 0, "node", "name") == "Target", emitted
    own_id = json_at(emitted, "data", "rows", "edges", 0, "node", "id")
    payload = _served_filter(schema, lookup, {"exact": own_id, "in": [own_id]}[lookup])
    assert payload == {"data": {"rows": {"edges": [{"node": {"name": "Target"}}]}}}, payload


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "strategy",
        "proxy",
        "expected",
        "received",
    ),
    [
        pytest.param("type", False, "SharedBranch", "OtherShelf", id="type"),
        pytest.param(
            "model",
            True,
            "library.branch or library.proxybranch",
            "library.shelf",
            id="proxy-model",
        ),
    ],
)
def test_a_second_owners_filter_refuses_an_id_neither_owner_emits(
    strategy: str,
    expected: str,
    received: str,
    *,
    proxy: bool,
) -> None:
    """Another Relay type's id is a mismatch naming what the owners emit."""
    shared = _shared_owners(strategy, proxy=proxy)
    schema = _one_owner_schema(shared, 1)
    target = models.Branch.objects.get(name="Target")
    payload = _served_filter(schema, "exact", global_id_for(shared.other, saved_pk(target)))
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": _mismatch(expected, received, listed=False),
                "locations": [{"line": 1, "column": 3}],
                "path": ["rows"],
            },
        ],
    }, payload


class _OwnerNames(NameConverter):
    """Publish a class carrying ``published_as`` under that name."""

    @override
    def from_object(self, object_type: StrawberryObjectDefinition) -> str:
        published = getattr(object_type.origin, "published_as", None)
        return published if is_str(published) else super().from_object(object_type)


def _both_owners_schema(shared: _SharedOwners) -> DjangoSchema:
    """Publish both owners as ``Owner0`` and ``Owner1``, each root taking the shared ``where``."""

    def _rows(info: Info[object, object], where: JSON | None = None) -> QuerySet[models.Branch]:
        rows = models.Branch.objects.order_by("pk")
        return rows if where is None else shared.filterset.apply_sync(where, rows, info)

    @strawberry.type
    class Query:
        first: QuerySet[models.Branch] = strawberry.field(
            resolver=_rows,
            graphql_type=StrawberryList(shared.owners[0]),
        )
        second: QuerySet[models.Branch] = strawberry.field(
            resolver=_rows,
            graphql_type=StrawberryList(shared.owners[1]),
        )

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config(name_converter=_OwnerNames()))


_WHERE_ON_THE_SECOND_OWNER = "query($where: JSON!) { second(where: $where) { name } }"


@pytest.mark.django_db
@pytest.mark.parametrize(("emitter", "typename"), [("first", "Owner0"), ("second", "Owner1")])
def test_a_shared_filterset_takes_each_owners_id_where_one_schema_publishes_both(
    emitter: str,
    typename: str,
) -> None:
    """Under a converter's two names either owner's id filters the second owner's rows."""
    schema = _both_owners_schema(_shared_owners("type"))
    emitted = _post(schema, f"{{ {emitter} {{ __typename id }} }}")
    assert json_at(emitted, "data", emitter, 0, "__typename") == typename, emitted
    own_id = json_at(emitted, "data", emitter, 0, "id")
    payload = _post(schema, _WHERE_ON_THE_SECOND_OWNER, {"where": {"id": own_id}})
    _accepts(payload, "second")


@pytest.mark.django_db
def test_a_shared_filtersets_mismatch_names_both_owners_one_schema_publishes() -> None:
    """Another Relay type's id is refused naming each owner as the converter publishes it."""
    shared = _shared_owners("type")
    payload = _post(
        _both_owners_schema(shared),
        _WHERE_ON_THE_SECOND_OWNER,
        {"where": {"id": global_id_for(shared.other, 1)}},
    )
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": _mismatch("Owner0 or Owner1", "OtherShelf", listed=False),
                "locations": [{"line": 1, "column": 24}],
                "path": ["second"],
            },
        ],
    }, payload


@pytest.mark.django_db
def test_default_globalid_form_field_refuses_a_json_integer_before_reading_rows(
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The default noncoercive form field preserves a malformed JSON integer for refusal."""
    _branches()
    schema = _schema("model")
    _accepts(_filter(schema, _emitted_id(schema)))
    statements = record_compiled_sql(models.Branch._meta.db_table)

    payload = _filter(schema, 42)

    assert payload["data"] is None, payload
    assert json_at(payload, "errors", 0, "extensions", "code") == "GLOBALID_INVALID", payload
    assert statements == []


@pytest.mark.django_db
def test_a_nonrelay_target_refuses_a_globalid_with_a_typed_error(
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """An associated non-Relay target refuses a real ID before it reads any branch rows."""
    _branches()
    emitting_schema = _schema("model")
    value = _emitted_id(emitting_schema)
    _accepts(_filter(emitting_schema, value))
    plain_schema = _schema(None)
    unfiltered = _post(plain_schema, "{ rows { name } }")
    assert "errors" not in unfiltered, unfiltered
    assert unfiltered["data"] == {"rows": [{"name": "Target"}, {"name": "Sibling"}]}
    statements = record_compiled_sql(models.Branch._meta.db_table)

    payload = _filter(plain_schema, value)

    assert payload["data"] is None, payload
    assert json_at(payload, "errors", 0, "extensions", "code") == "GLOBALID_UNVALIDATABLE", payload
    message = json_at(payload, "errors", 0, "message")
    assert isinstance(message, str), payload
    assert "no recorded globalid strategy" in message, payload
    assert statements == []


def _untyped_target_schema() -> DjangoSchema:
    """A Relay ``Shelf`` type filtering by a GlobalID of its ``branch``, which no type exposes."""
    registry.clear()

    class ShelfBranchFilter(FilterSet):
        branch_id = GlobalIDFilter(field_name="branch")

        class Meta:
            model = models.Shelf
            fields = []

    class UntypedBranchShelfNode(DjangoType):
        class Meta:
            model = models.Shelf
            fields = ("id", "code")
            interfaces = (relay.Node,)
            filterset_class = ShelfBranchFilter

    assert registry.get(models.Branch) is None

    @strawberry.type
    class Query:
        def _shelves(
            self,
            info: Info[object, object],
            where: JSON | None = None,
        ) -> QuerySet[models.Shelf]:
            rows = models.Shelf.objects.order_by("pk")
            return rows if where is None else ShelfBranchFilter.apply_sync(where, rows, info)

        shelves: QuerySet[models.Shelf] = strawberry.field(
            resolver=_shelves,
            graphql_type=StrawberryList(UntypedBranchShelfNode),
        )

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


def _untyped_target_payload(type_name: str, node_id: str | None) -> JSONObject:
    """Filter shelves by a ``type_name`` id naming ``node_id``, the ``Target`` branch if ``None``."""
    target = models.Branch.objects.create(name="Target", city="Boston")
    sibling = models.Branch.objects.create(name="Sibling", city="Boston")
    models.Shelf.objects.create(code="T-1", branch=target)
    models.Shelf.objects.create(code="S-1", branch=sibling)
    value = str(
        relay.GlobalID(
            type_name=type_name,
            node_id=str(target.pk) if node_id is None else node_id,
        ),
    )
    return _post(
        _untyped_target_schema(),
        "query($where: JSON!) { shelves(where: $where) { code } }",
        {"where": {"branch_id": value}},
    )


@pytest.mark.django_db
@pytest.mark.parametrize("type_name", ["library.branch", "Unregistered"])
def test_a_globalid_filter_into_a_model_no_type_exposes_compares_the_node_id_alone(
    type_name: str,
) -> None:
    """A GlobalID leaf whose relation ends on an untyped model has no type to check its name by.

    ``Shelf.branch`` leads to ``Branch``, which no ``DjangoType`` exposes, so the walk
    from the Relay owner resolves no target definition: the schema builds, any type name
    is accepted, and the node id is compared on the branch key.
    """
    payload = _untyped_target_payload(type_name, None)
    assert payload == {"data": {"shelves": [{"code": "T-1"}]}}, payload


@pytest.mark.django_db
def test_a_globalid_filter_into_a_model_no_type_exposes_refuses_what_the_key_cannot_hold() -> None:
    """A node id the untyped target's key cannot hold answers ``GLOBALID_INVALID``."""
    payload = _untyped_target_payload("library.branch", "abc")
    malformed = str(relay.GlobalID(type_name="library.branch", node_id="abc"))
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": (
                    f"Invalid GlobalID: {malformed!r} carries a node id that is not a valid "
                    "Branch key value."
                ),
                "locations": [{"line": 1, "column": 24}],
                "path": ["shelves"],
                "extensions": {"code": "GLOBALID_INVALID"},
            },
        ],
    }, payload


_GlobalIDFilterClass = type[GlobalIDFilter | GlobalIDMultipleChoiceFilter]


def _tagged_object_filter(filter_class: _GlobalIDFilterClass) -> type[FilterSet]:
    """A set filtering ``TaggedItem`` rows by a GlobalID of its ``GenericForeignKey``."""

    class TaggedObjectFilter(FilterSet):
        tagged = filter_class(field_name="content_object")

        class Meta:
            model = models.TaggedItem
            fields = []

    return TaggedObjectFilter


def _tagged_item_schema(filterset: type[FilterSet], *, served: bool) -> DjangoSchema:
    """``TaggedItem`` rows, ``filterset`` served on their type or applied unbound."""
    registry.clear()

    class TaggedObjectNode(DjangoType):
        class Meta:
            model = models.TaggedItem
            fields = ("id", "tag")
            interfaces = (relay.Node,)
            if served:
                filterset_class = filterset

    @strawberry.type
    class Query:
        def _tags(
            self,
            info: Info[object, object],
            where: JSON | None = None,
        ) -> QuerySet[models.TaggedItem]:
            rows = models.TaggedItem.objects.order_by("pk")
            return rows if where is None else filterset.apply_sync(where, rows, info)

        tags: QuerySet[models.TaggedItem] = strawberry.field(
            resolver=_tags,
            graphql_type=StrawberryList(TaggedObjectNode),
        )

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


def _generic_foreign_key_refusal(filter_class: _GlobalIDFilterClass) -> str:
    return (
        f"FilterSet _tagged_object_filter.<locals>.TaggedObjectFilter: {filter_class.__name__} "
        "'tagged' has field_name 'content_object', which names TaggedItem.content_object, a "
        "GenericForeignKey: Django filters no queryset through it"
    )


@pytest.mark.django_db
def test_an_unserved_globalid_filter_on_a_generic_foreign_key_is_refused_at_first_use(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A set no type serves publishes its filters at its first use: the same refusal, logged.

    The request answers the masked error and the server log carries the
    ``ConfigurationError``, never a ``FieldError`` from the query.
    """
    branch = models.Branch.objects.create(name="Target", city="Boston")
    _ = models.TaggedItem.objects.create(content_object=branch, tag="t")
    schema = _tagged_item_schema(_tagged_object_filter(GlobalIDFilter), served=False)
    unfiltered = _post(schema, "{ tags { tag } }")
    assert unfiltered == {"data": {"tags": [{"tag": "t"}]}}, unfiltered
    caplog.set_level(logging.ERROR, logger="django_strawberry_framework")
    value = str(relay.GlobalID(type_name="BranchNode", node_id=str(branch.pk)))

    payload = _post(
        schema,
        "query($where: JSON!) { tags(where: $where) { tag } }",
        {"where": {"tagged": value}},
    )

    assert payload["data"] is None, payload
    assert json_at(payload, "errors", 0, "message") == "An unexpected error occurred.", payload
    records = [
        record
        for record in caplog.records
        if record.name == "django_strawberry_framework" and record.exc_info is not None
    ]
    assert len(records) == 1, caplog.records
    exc_info = records[0].exc_info
    assert exc_info is not None
    assert type(exc_info[1]) is ConfigurationError, exc_info[1]
    assert str(exc_info[1]).startswith(_generic_foreign_key_refusal(GlobalIDFilter)), exc_info[1]


def _generic_relation_schema(leaf: Filter, *, conditioned: bool = False) -> DjangoSchema:
    """A Relay ``Branch`` type filtering by ``leaf``, one of its ``tags``.

    ``Branch.tags`` is a ``GenericRelation`` (the reverse of ``TaggedItem.content_object``)
    and no type exposes ``TaggedItem``, so a GlobalID ``leaf``'s node id is compared on the
    tag's key.
    """
    registry.clear()

    class BranchTagFilter(FilterSet):
        tagged = leaf

        class Meta:
            model = models.Branch
            fields = []

    class TaggedBranchNode(DjangoType):
        class Meta:
            model = models.Branch
            fields = ("id", "name")
            interfaces = (relay.Node,)
            filterset_class = BranchTagFilter

    @strawberry.type
    class Query:
        def _branches(
            self,
            info: Info[object, object],
            where: JSON | None = None,
        ) -> QuerySet[models.Branch]:
            condition = Q(tags__tag="t") if conditioned else Q()
            rows = models.Branch.objects.alias(
                vtags=FilteredRelation("tags", condition=condition),
            ).order_by("pk")
            return rows if where is None else BranchTagFilter.apply_sync(where, rows, info)

        branches: QuerySet[models.Branch] = strawberry.field(
            resolver=_branches,
            graphql_type=StrawberryList(TaggedBranchNode),
        )

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


@pytest.mark.django_db
def test_a_wrapped_filter_owner_runs_once_while_its_native_comparison_names_related_rows() -> None:
    """The shipped fallback reads tag ids without running the consumer owner a second time."""
    target = models.Branch.objects.create(name="Target", city="Boston")
    sibling = models.Branch.objects.create(name="Sibling", city="Boston")
    tag = models.TaggedItem.objects.create(content_object=target, tag="target")
    models.TaggedItem.objects.create(content_object=sibling, tag="sibling")
    calls: list[type[Model]] = []

    class WrappedTagFilter(GlobalIDMultipleChoiceFilter):
        @override
        def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
            calls.append(qs.model)
            return super().filter(qs, value)

    functools.update_wrapper(WrappedTagFilter.filter, GlobalIDMultipleChoiceFilter.filter)

    schema = _generic_relation_schema(WrappedTagFilter(field_name="tags"))
    value = str(relay.GlobalID(type_name="library.taggeditem", node_id=str(tag.pk)))

    payload = _post(
        schema,
        "query($where: JSON!) { branches(where: $where) { name } }",
        {"where": {"tagged": [value]}},
    )

    assert payload == {"data": {"branches": [{"name": "Target"}]}}, payload
    assert calls == [models.Branch]


class _TaggedWorld(NamedTuple):
    """The generic-relation schema and the tag ids a branch filter sends through it."""

    schema: DjangoSchema
    value: str
    sibling_value: str


def _tagged_world(field_name: str, *, listed: bool, conditioned: bool) -> _TaggedWorld:
    """Tag ``Target`` and ``Sibling`` (``Sibling`` twice) and serve a leaf over ``field_name``."""
    target = models.Branch.objects.create(name="Target", city="Boston")
    sibling = models.Branch.objects.create(name="Sibling", city="Boston")
    models.TaggedItem.objects.create(content_object=sibling, tag="extra")
    tag = models.TaggedItem.objects.create(content_object=target, tag="t")
    sibling_tag = models.TaggedItem.objects.create(content_object=sibling, tag="s")
    leaf = (
        GlobalIDMultipleChoiceFilter(field_name=field_name)
        if listed
        else GlobalIDFilter(field_name=field_name)
    )
    return _TaggedWorld(
        _generic_relation_schema(leaf, conditioned=conditioned),
        str(relay.GlobalID(type_name="library.taggeditem", node_id=str(tag.pk))),
        str(relay.GlobalID(type_name="library.taggeditem", node_id=str(sibling_tag.pk))),
    )


def _tagged(world: _TaggedWorld, *values: str, listed: bool) -> JSONObject:
    """Filter branches by ``values``: a list for a multiple-choice leaf, else the one value."""
    return _post(
        world.schema,
        "query($where: JSON!) { branches(where: $where) { name } }",
        {"where": {"tagged": list(values) if listed else values[-1]}},
    )


@pytest.mark.django_db
@pytest.mark.parametrize("listed", [False, True], ids=["single", "multiple"])
@pytest.mark.parametrize(
    ("field_name", "conditioned", "sibling"),
    [
        pytest.param("tags", False, [{"name": "Sibling"}], id="tags-unconditioned"),
        pytest.param("vtags", False, [{"name": "Sibling"}], id="vtags-unconditioned"),
        pytest.param("tags", True, [{"name": "Sibling"}], id="tags-conditioned"),
        pytest.param("vtags", True, [], id="vtags-conditioned"),
    ],
)
def test_a_globalid_filter_through_a_generic_relation_compares_the_tag_key(
    field_name: str,
    sibling: list[JSONObject],
    *,
    listed: bool,
    conditioned: bool,
) -> None:
    """The reverse of a ``GenericForeignKey`` is a relation Django joins, so it stays filterable.

    A ``TaggedItem`` node id keeps the branch that tag is attached to, through the relation
    and a filtered alias alike. A conditioned alias keeps Django's own join condition, so
    the sibling's ``s`` tag matches nothing through it.
    """
    world = _tagged_world(field_name, listed=listed, conditioned=conditioned)
    payload = _tagged(world, world.value, listed=listed)
    assert payload == {"data": {"branches": [{"name": "Target"}]}}, payload
    payload = _tagged(world, world.sibling_value, listed=listed)
    assert payload == {"data": {"branches": sibling}}, payload


@pytest.mark.django_db
@pytest.mark.parametrize("field_name", ["tags", "vtags"])
@pytest.mark.parametrize("conditioned", [False, True], ids=["unconditioned", "conditioned"])
@pytest.mark.parametrize(
    ("listed", "index"),
    [pytest.param(False, "", id="single"), pytest.param(True, " at index 1", id="multiple")],
)
def test_a_globalid_filter_through_a_generic_relation_refuses_what_the_tag_key_cannot_hold(
    field_name: str,
    index: str,
    *,
    listed: bool,
    conditioned: bool,
) -> None:
    """A node id the tag's key cannot hold answers ``GLOBALID_INVALID`` naming ``TaggedItem``.

    A multiple-choice leaf names the member's index.
    """
    world = _tagged_world(field_name, listed=listed, conditioned=conditioned)
    malformed = str(relay.GlobalID(type_name="library.taggeditem", node_id="abc"))
    payload = _tagged(world, world.value, malformed, listed=listed)
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": (
                    f"Invalid GlobalID: {malformed!r} carries a node id that is not a valid "
                    f"TaggedItem key value{index}."
                ),
                "locations": [{"line": 1, "column": 24}],
                "path": ["branches"],
                "extensions": {"code": "GLOBALID_INVALID"},
            },
        ],
    }, payload


def _tagged_object_method_filter() -> type[FilterSet]:
    """A set whose GlobalID filter on the ``GenericForeignKey`` filters through a ``method``."""

    class TaggedObjectMethodFilter(FilterSet):
        tagged = GlobalIDFilter(field_name="content_object", method="by_target")

        class Meta:
            model = models.TaggedItem
            fields = []

        def by_target(
            self,
            queryset: QuerySet[models.TaggedItem],
            name: str,
            value: str,
        ) -> QuerySet[models.TaggedItem]:
            del name
            return queryset.filter(
                content_type=ContentType.objects.get_for_model(models.Branch),
                object_id=relay.GlobalID.from_id(value).node_id,
            )

    return TaggedObjectMethodFilter


@pytest.mark.django_db
@pytest.mark.parametrize("served", [True, False], ids=["served", "unserved"])
def test_a_globalid_filter_on_a_generic_foreign_key_filters_through_its_method(
    *,
    served: bool,
) -> None:
    """A ``method`` filters as it chooses, so the refusal leaves the filter to it.

    django-filter dispatches the filter to its method, never through the relation its
    ``field_name`` names: this one keeps the tags whose content type and object id the
    node id names.
    """
    target = models.Branch.objects.create(name="Target", city="Boston")
    sibling = models.Branch.objects.create(name="Sibling", city="Boston")
    _ = models.TaggedItem.objects.create(content_object=target, tag="t")
    _ = models.TaggedItem.objects.create(content_object=sibling, tag="s")
    schema = _tagged_item_schema(_tagged_object_method_filter(), served=served)
    value = str(relay.GlobalID(type_name="BranchNode", node_id=str(target.pk)))

    payload = _post(
        schema,
        "query($where: JSON!) { tags(where: $where) { tag } }",
        {"where": {"tagged": value}},
    )

    assert payload == {"data": {"tags": [{"tag": "t"}]}}, payload


def _branch_rows(_request: object = None) -> QuerySet[models.Branch]:
    """Every branch: a model-choice filter's ``queryset``, or the callable returning it."""
    return models.Branch.objects.order_by("pk")


class _ContentObjectChoiceFilter(ModelChoiceFilter):
    """A ``filter`` override keeping the tags whose content type and object id name the branch."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        if not isinstance(value, models.Branch):
            return qs
        content_type = ContentType.objects.get_for_model(models.Branch)
        return qs.filter(content_type=content_type, object_id=value.pk)


class _ContentObjectMultipleChoiceFilter(ModelMultipleChoiceFilter):
    """A ``filter`` override keeping the tags whose object id names one of the branches."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        if not is_list_or_tuple(value) or not value:
            return qs
        content_type = ContentType.objects.get_for_model(models.Branch)
        return qs.filter(
            content_type=content_type,
            object_id__in=[saved_pk(row) for row in value if isinstance(row, Model)],
        )


class _WrappedContentObjectChoiceFilter(_ContentObjectChoiceFilter):
    """Consumer code retaining the native method's module through ``wraps``."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        return super().filter(qs, value)


functools.update_wrapper(_WrappedContentObjectChoiceFilter.filter, ModelChoiceFilter.filter)


class _WrappedContentObjectMultipleChoiceFilter(_ContentObjectMultipleChoiceFilter):
    """The list-valued consumer override also keeps its behavior under ``wraps``."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        return super().filter(qs, value)


functools.update_wrapper(
    _WrappedContentObjectMultipleChoiceFilter.filter,
    ModelMultipleChoiceFilter.filter,
)


class _ContentObjectChoicePredicate(ModelMultipleChoiceFilter):
    """A wrapped consumer predicate comparing the concrete columns backing a generic key."""

    @override
    def get_filter_predicate(self, v: object) -> dict[str, object]:
        branch = require_instance(v, models.Branch)
        return {
            "content_type": ContentType.objects.get_for_model(models.Branch),
            "object_id": branch.pk,
        }

    functools.update_wrapper(get_filter_predicate, MultipleChoiceFilter.get_filter_predicate)


def _model_choice_set(model: type[Model], leaf: Filter) -> type[FilterSet]:
    """A set on ``model`` declaring ``leaf`` as ``chosen``."""
    meta = type("Meta", (), {"model": model, "fields": []})
    filterset = type("ModelChoiceGenericSet", (FilterSet,), {"chosen": leaf, "Meta": meta})
    assert issubclass(filterset, FilterSet)
    return filterset


def _served_schema(
    filterset: type[FilterSet],
    get_queryset: Callable[..., QuerySet[Model]] | None = None,
) -> DjangoSchema:
    """``filterset``'s model on a type serving it, so the schema build publishes the set.

    ``get_queryset`` is the type's hook, when given.
    """
    model = filterset._meta.model
    assert model is not None
    registry.clear()

    @strawberry.type
    class Query:
        rows = DjangoConnectionField(
            make_django_type(
                "ServedRowsNode",
                model,
                ("id",),
                meta_extra={"filterset_class": filterset},
                namespace_extra=(
                    None if get_queryset is None else {"get_queryset": classmethod(get_queryset)}
                ),
            ),
        )

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


class _GenericChoice(NamedTuple):
    """A model-choice shape on a ``GenericForeignKey`` and the words its refusal names."""

    model: type[Model]
    #: Builds the declared leaf.
    leaf: Callable[[], Filter]
    #: The refused filter's class, published name and ``field_name``.
    kind: str
    name: str
    field_name: str
    #: The ``GenericForeignKey`` the path ends on.
    relation: str


_GENERIC_CHOICES: dict[str, _GenericChoice] = {
    "model-choice": _GenericChoice(
        models.TaggedItem,
        lambda: ModelChoiceFilter(field_name="content_object", queryset=_branch_rows()),
        "ModelChoiceFilter",
        "chosen",
        "content_object",
        "TaggedItem.content_object",
    ),
    "model-multiple-choice": _GenericChoice(
        models.TaggedItem,
        lambda: ModelMultipleChoiceFilter(field_name="content_object", queryset=_branch_rows()),
        "ModelMultipleChoiceFilter",
        "chosen",
        "content_object",
        "TaggedItem.content_object",
    ),
}


def _generic_choice_refusal(shape: _GenericChoice) -> str:
    return (
        f"FilterSet ModelChoiceGenericSet: {shape.kind} "
        f"{shape.name!r} has field_name {shape.field_name!r}, which names {shape.relation}, a "
        "GenericForeignKey: Django filters no queryset through it, so no related row's "
        "identity can be compared on it. Filter through the GenericRelation that reverses it "
        "on the related model, or on the content type and object id columns it reads."
    )


@pytest.mark.django_db
@pytest.mark.parametrize("name", sorted(_GENERIC_CHOICES))
def test_an_unserved_model_choice_filter_on_a_generic_foreign_key_is_refused_at_first_use(
    caplog: pytest.LogCaptureFixture,
    name: str,
) -> None:
    """Applied unbound, the set publishes at its first use: the same refusal, logged.

    The request answers the masked error and the server log carries the
    ``ConfigurationError``, never a ``FieldError`` from the query.
    """
    shape = _GENERIC_CHOICES[name]
    branch = models.Branch.objects.create(name="Target", city="Boston")
    _ = models.TaggedItem.objects.create(content_object=branch, tag="t")
    schema = _tagged_item_schema(_model_choice_set(shape.model, shape.leaf()), served=False)
    unfiltered = _post(schema, "{ tags { tag } }")
    assert unfiltered == {"data": {"tags": [{"tag": "t"}]}}, unfiltered
    caplog.set_level(logging.ERROR, logger="django_strawberry_framework")
    value = saved_pk(branch) if name == "model-choice" else [saved_pk(branch)]

    payload = _post(
        schema,
        "query($where: JSON!) { tags(where: $where) { tag } }",
        {"where": {"chosen": value}},
    )

    assert payload["data"] is None, payload
    assert json_at(payload, "errors", 0, "message") == "An unexpected error occurred.", payload
    records = [
        record
        for record in caplog.records
        if record.name == "django_strawberry_framework" and record.exc_info is not None
    ]
    assert len(records) == 1, caplog.records
    exc_info = records[0].exc_info
    assert exc_info is not None
    assert type(exc_info[1]) is ConfigurationError, exc_info[1]
    assert str(exc_info[1]) == _generic_choice_refusal(shape), exc_info[1]


def _content_object_method_set(leaf: Filter) -> type[FilterSet]:
    """A set whose model-choice ``leaf`` on the ``GenericForeignKey`` runs ``by_branches``."""

    class ContentObjectMethodSet(FilterSet):
        chosen = leaf

        class Meta:
            model = models.TaggedItem
            fields = []

        def by_branches(
            self,
            queryset: QuerySet[models.TaggedItem],
            name: str,
            value: object,
        ) -> QuerySet[models.TaggedItem]:
            del name
            chosen = value if is_list_or_tuple(value) else [value]
            return queryset.filter(
                content_type=ContentType.objects.get_for_model(models.Branch),
                object_id__in=[saved_pk(row) for row in chosen if isinstance(row, Model)],
            )

    return ContentObjectMethodSet


def _own_filter_set(leaf: Filter) -> type[FilterSet]:
    """A set whose model-choice ``leaf`` on the ``GenericForeignKey`` runs its own ``filter``."""

    class ContentObjectOwnFilterSet(FilterSet):
        chosen = leaf

        class Meta:
            model = models.TaggedItem
            fields = []

    return ContentObjectOwnFilterSet


#: Each model-choice leaf the refusal leaves to consumer code, its set builder, and whether
#: it takes a list of branches.
_CONSUMER_GENERIC_CHOICES: dict[str, tuple[Callable[[], type[FilterSet]], bool]] = {
    "model-choice-method": (
        lambda: _content_object_method_set(
            ModelChoiceFilter(
                field_name="content_object",
                queryset=_branch_rows(),
                method="by_branches",
            ),
        ),
        False,
    ),
    "model-multiple-choice-method": (
        lambda: _content_object_method_set(
            ModelMultipleChoiceFilter(
                field_name="content_object",
                queryset=_branch_rows(),
                method="by_branches",
            ),
        ),
        True,
    ),
    "model-choice-filter-override": (
        lambda: _own_filter_set(
            _ContentObjectChoiceFilter(field_name="content_object", queryset=_branch_rows()),
        ),
        False,
    ),
    "model-multiple-choice-filter-override": (
        lambda: _own_filter_set(
            _ContentObjectMultipleChoiceFilter(
                field_name="content_object",
                queryset=_branch_rows(),
            ),
        ),
        True,
    ),
    "wrapped-model-choice-filter-override": (
        lambda: _own_filter_set(
            _WrappedContentObjectChoiceFilter(
                field_name="content_object",
                queryset=_branch_rows(),
            ),
        ),
        False,
    ),
    "wrapped-model-multiple-choice-filter-override": (
        lambda: _own_filter_set(
            _WrappedContentObjectMultipleChoiceFilter(
                field_name="content_object",
                queryset=_branch_rows(),
            ),
        ),
        True,
    ),
    "wrapped-model-multiple-choice-predicate": (
        lambda: _own_filter_set(
            _ContentObjectChoicePredicate(field_name="content_object", queryset=_branch_rows()),
        ),
        True,
    ),
}


def _node_pks(payload: JSONObject, field: str) -> list[int]:
    """The primary keys the node ids of ``payload``'s ``field`` rows name, in order."""
    assert "errors" not in payload, payload
    rows = json_list(json_object(payload, "data"), field)
    return [int(relay.GlobalID.from_id(json_str(row, "id")).node_id) for row in rows]


@pytest.mark.django_db
@pytest.mark.parametrize("served", [True, False], ids=["served", "unserved"])
@pytest.mark.parametrize("name", sorted(_CONSUMER_GENERIC_CHOICES))
def test_a_model_choice_filter_on_a_generic_foreign_key_filters_through_consumer_code(
    name: str,
    *,
    served: bool,
) -> None:
    """A consumer method, filter or predicate filters as it chooses, including under ``wraps``.

    Neither compares through the relation the ``field_name`` names: these keep the tags
    whose content type and object id name the chosen branches.
    """
    target = models.Branch.objects.create(name="Target", city="Boston")
    sibling = models.Branch.objects.create(name="Sibling", city="Boston")
    other = models.Branch.objects.create(name="Other", city="Boston")
    tags = [
        saved_pk(models.TaggedItem.objects.create(content_object=branch, tag=branch.name.lower()))
        for branch in (target, sibling, other)
    ]
    build, listed = _CONSUMER_GENERIC_CHOICES[name]
    schema = _tagged_item_schema(build(), served=served)
    chosen = [target, sibling] if listed else [target]
    value = [saved_pk(branch) for branch in chosen] if listed else saved_pk(target)

    payload = _post(
        schema,
        "query($where: JSON!) { tags(where: $where) { id } }",
        {"where": {"chosen": value}},
    )

    assert _node_pks(payload, "tags") == tags[: len(chosen)], payload


@pytest.mark.django_db
@pytest.mark.parametrize("listed", [False, True], ids=["model-choice", "model-multiple-choice"])
def test_a_model_choice_filter_through_a_generic_relation_keeps_the_tagged_rows(
    *,
    listed: bool,
) -> None:
    """The reverse of a ``GenericForeignKey`` is a relation Django joins, so it stays filterable.

    A tag chosen from ``TaggedItem``'s rows keeps the branch it is attached to.
    """
    target = models.Branch.objects.create(name="Target", city="Boston")
    sibling = models.Branch.objects.create(name="Sibling", city="Boston")
    _ = models.Branch.objects.create(name="Other", city="Boston")
    target_tag = models.TaggedItem.objects.create(content_object=target, tag="t")
    sibling_tag = models.TaggedItem.objects.create(content_object=sibling, tag="s")
    tags = models.TaggedItem.objects.order_by("pk")
    leaf = (
        ModelMultipleChoiceFilter(field_name="tags", queryset=tags)
        if listed
        else ModelChoiceFilter(field_name="tags", queryset=tags)
    )
    schema = _generic_relation_schema(leaf)
    chosen = [(target, target_tag), (sibling, sibling_tag)] if listed else [(target, target_tag)]
    value = [saved_pk(tag) for _branch, tag in chosen] if listed else saved_pk(target_tag)

    payload = _post(
        schema,
        "query($where: JSON!) { branches(where: $where) { id } }",
        {"where": {"tagged": value}},
    )

    assert _node_pks(payload, "branches") == [saved_pk(branch) for branch, _tag in chosen], payload


class _ObjectIdNumberFilter(NumberFilter):
    """A ``filter`` override keeping the tags whose object id is the number sent."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        if value is None:
            return qs
        return qs.filter(object_id=value)


def _column_generic_set(leaf: Filter) -> type[FilterSet]:
    """A ``TaggedItem`` set whose column-typed ``leaf`` names the ``GenericForeignKey``."""

    class ColumnGenericSet(FilterSet):
        tagged = leaf

        class Meta:
            model = models.TaggedItem
            fields = []

        def by_object(
            self,
            queryset: QuerySet[models.TaggedItem],
            name: str,
            value: object,
        ) -> QuerySet[models.TaggedItem]:
            del name
            return queryset.filter(object_id=value)

        def by_name(
            self,
            queryset: QuerySet[models.TaggedItem],
            name: str,
            value: object,
        ) -> QuerySet[models.TaggedItem]:
            del name
            return queryset.filter(content_object__name=value)

    return ColumnGenericSet


_COLUMN_GENERIC_SUBJECT = (
    "ColumnGenericSet: {kind} on 'content_object' reads "
    "TaggedItem.content_object, a GenericForeignKey: Django filters no queryset through it, so "
    "no input can carry its value"
)


_PAST_GENERIC_SUBJECT = (
    "ColumnGenericSet: {kind} on 'content_object__name' continues past "
    "TaggedItem.content_object, a GenericForeignKey: Django filters no queryset through it, so "
    "no input can carry its value"
)


#: Each column-typed leaf on the ``GenericForeignKey`` consumer code filters.
_CONSUMER_GENERIC_COLUMNS: dict[str, Callable[[], Filter]] = {
    "number-method": lambda: NumberFilter(field_name="content_object", method="by_object"),
    "number-filter-override": lambda: _ObjectIdNumberFilter(field_name="content_object"),
}


@pytest.mark.django_db
@pytest.mark.parametrize("name", sorted(_CONSUMER_GENERIC_COLUMNS))
def test_an_unserved_column_filter_on_a_generic_foreign_key_filters_through_consumer_code(
    name: str,
) -> None:
    """A ``method`` or a ``filter`` override filters as it chooses: unserved, it answers rows.

    Neither runs the shipped comparison through the relation its ``field_name`` names,
    so publishing the set leaves it to its own code: these keep the tags whose object id
    is the number sent.
    """
    target = models.Branch.objects.create(name="Target", city="Boston")
    sibling = models.Branch.objects.create(name="Sibling", city="Boston")
    tags = [
        saved_pk(models.TaggedItem.objects.create(content_object=branch, tag=branch.name.lower()))
        for branch in (target, sibling)
    ]
    schema = _tagged_item_schema(
        _column_generic_set(_CONSUMER_GENERIC_COLUMNS[name]()),
        served=False,
    )

    payload = _post(
        schema,
        "query($where: JSON!) { tags(where: $where) { id } }",
        {"where": {"tagged": saved_pk(sibling)}},
    )

    assert _node_pks(payload, "tags") == tags[1:], payload


#: Each column-typed leaf past the ``GenericForeignKey`` consumer code filters.
_CONSUMER_PAST_GENERIC_COLUMNS: dict[str, Callable[[], Filter]] = {
    "number-method": lambda: NumberFilter(field_name="content_object__id", method="by_object"),
    "number-filter-override": lambda: _ObjectIdNumberFilter(field_name="content_object__id"),
}


@pytest.mark.django_db
@pytest.mark.parametrize("served", [True, False], ids=["served", "unserved"])
@pytest.mark.parametrize("name", sorted(_CONSUMER_PAST_GENERIC_COLUMNS))
def test_a_column_filter_past_a_generic_foreign_key_filters_through_consumer_code(
    name: str,
    *,
    served: bool,
) -> None:
    """A ``method`` or a ``filter`` override past the key filters as it chooses: rows.

    Neither hands Django the path its ``field_name`` spells, so the set publishes it served
    or unserved, and each keeps the tags whose object id is the number sent.
    """
    target = models.Branch.objects.create(name="Target", city="Boston")
    sibling = models.Branch.objects.create(name="Sibling", city="Boston")
    tags = [
        saved_pk(models.TaggedItem.objects.create(content_object=branch, tag=branch.name.lower()))
        for branch in (target, sibling)
    ]
    schema = _tagged_item_schema(
        _column_generic_set(_CONSUMER_PAST_GENERIC_COLUMNS[name]()),
        served=served,
    )

    payload = _post(
        schema,
        "query($where: JSON!) { tags(where: $where) { id } }",
        {"where": {"tagged": saved_pk(sibling)}},
    )

    assert _node_pks(payload, "tags") == tags[1:], payload


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("field_name", "subject"),
    [("content_object", _COLUMN_GENERIC_SUBJECT), ("content_object__name", _PAST_GENERIC_SUBJECT)],
    ids=["content_object", "content_object__name"],
)
def test_an_unserved_column_filter_on_a_generic_foreign_key_is_refused_at_first_use(
    caplog: pytest.LogCaptureFixture,
    field_name: str,
    subject: str,
) -> None:
    """Applied unbound, the set's first use with a value is refused, logged.

    On the key, publishing gives the input build's refusal; past it, over rows annotating
    no name of the path, applying the value restates Django's ``FieldError``. The request
    answers the masked error and the server log carries the ``ConfigurationError``.
    """
    branch = models.Branch.objects.create(name="Target", city="Boston")
    _ = models.TaggedItem.objects.create(content_object=branch, tag="t")
    schema = _tagged_item_schema(
        _column_generic_set(CharFilter(field_name=field_name)),
        served=False,
    )
    unfiltered = _post(schema, "{ tags { tag } }")
    assert unfiltered == {"data": {"tags": [{"tag": "t"}]}}, unfiltered
    caplog.set_level(logging.ERROR, logger="django_strawberry_framework")

    payload = _post(
        schema,
        "query($where: JSON!) { tags(where: $where) { tag } }",
        {"where": {"tagged": "x"}},
    )

    assert payload["data"] is None, payload
    assert json_at(payload, "errors", 0, "message") == "An unexpected error occurred.", payload
    records = [
        record
        for record in caplog.records
        if record.name == "django_strawberry_framework" and record.exc_info is not None
    ]
    assert len(records) == 1, caplog.records
    exc_info = records[0].exc_info
    assert exc_info is not None
    assert type(exc_info[1]) is ConfigurationError, exc_info[1]
    assert str(exc_info[1]).startswith(subject.format(kind="CharFilter")), exc_info[1]


def _tags_naming_their_branch(
    _cls: type[DjangoType],
    queryset: QuerySet[Model],
    _info: object,
    **_kwargs: object,
) -> QuerySet[Model]:
    """The tags, annotating the name and key of the branch each tags under the path past it."""
    return queryset.annotate(
        content_object__name=Subquery(
            models.Branch.objects.filter(pk=OuterRef("object_id")).values("name")[:1],
        ),
        content_object__id=F("object_id"),
    )


def _branches_keying_their_tag_object(
    _cls: type[DjangoType],
    queryset: QuerySet[Model],
    _info: object,
    **_kwargs: object,
) -> QuerySet[Model]:
    """The branches, annotating the object id of their tag under the path past the key."""
    return queryset.annotate(tags__content_object__id=F("tags__object_id"))


def _branch_tags_past_generic_set() -> type[FilterSet]:
    """A ``Branch`` set past its ``GenericRelation``, then past the key it reverses."""

    class BranchTagsPastSet(FilterSet):
        tagged = NumberFilter(field_name="tags__content_object__id")

        class Meta:
            model = models.Branch
            fields = []

    return BranchTagsPastSet


def _branch_name_literal(branch: models.Branch) -> str:
    """``branch``'s name as a GraphQL string literal."""
    return json.dumps(branch.name)


def _branch_key_literal(branch: models.Branch) -> str:
    """``branch``'s key as a GraphQL integer literal."""
    return str(saved_pk(branch))


class _ServedPastGeneric(NamedTuple):
    """A served set filtering past the ``GenericForeignKey`` and how a request reads it."""

    #: Builds the set; its model's rows are the ones a request answers.
    build: Callable[[], type[FilterSet]]
    #: The type's ``get_queryset`` annotating the path.
    annotating: Callable[..., QuerySet[Model]]
    #: The value naming ``Sibling``, as a GraphQL literal.
    literal: Callable[[models.Branch], str]
    #: The words the refusal starts with over unannotated rows.
    subject: str


#: Each shipped leaf past the ``GenericForeignKey`` a served set publishes.
_SERVED_PAST_GENERIC: dict[str, _ServedPastGeneric] = {
    "char": _ServedPastGeneric(
        lambda: _column_generic_set(CharFilter(field_name="content_object__name")),
        _tags_naming_their_branch,
        _branch_name_literal,
        _PAST_GENERIC_SUBJECT.format(kind="CharFilter"),
    ),
    "number": _ServedPastGeneric(
        lambda: _column_generic_set(NumberFilter(field_name="content_object__id")),
        _tags_naming_their_branch,
        _branch_key_literal,
        (
            "ColumnGenericSet: NumberFilter on 'content_object__id' continues past "
            "TaggedItem.content_object, a GenericForeignKey: Django filters no queryset through "
            "it, so no input can carry its value"
        ),
    ),
    "past-a-generic-relation": _ServedPastGeneric(
        _branch_tags_past_generic_set,
        _branches_keying_their_tag_object,
        _branch_key_literal,
        (
            "BranchTagsPastSet: NumberFilter on 'tags__content_object__id' continues past "
            "TaggedItem.content_object, a GenericForeignKey: Django filters no queryset through "
            "it, so no input can carry its value"
        ),
    ),
}


def _served_rows(filterset: type[FilterSet], tags: list[int]) -> list[int]:
    """Every row ``filterset``'s model answers: the two tags, or the two tagged branches."""
    if filterset._meta.model is models.TaggedItem:
        return tags
    return [saved_pk(branch) for branch in models.Branch.objects.order_by("pk")]


def _tagged_branches() -> tuple[models.Branch, list[int]]:
    """``Target`` and ``Sibling``, each tagged; ``Sibling`` and the two tags' keys."""
    target = models.Branch.objects.create(name="Target", city="Boston")
    sibling = models.Branch.objects.create(name="Sibling", city="Boston")
    tags = [
        saved_pk(models.TaggedItem.objects.create(content_object=branch, tag=branch.name.lower()))
        for branch in (target, sibling)
    ]
    return sibling, tags


@pytest.mark.django_db
@pytest.mark.parametrize("name", sorted(_SERVED_PAST_GENERIC))
def test_a_served_filter_past_a_generic_foreign_key_reads_the_types_annotation(
    name: str,
) -> None:
    """A path past the key names the annotation the served type's ``get_queryset`` adds.

    Django reads the annotation before it walks a field, so the schema builds and the
    request keeps the tag whose annotated name or key is the value sent.
    """
    sibling, tags = _tagged_branches()
    served = _SERVED_PAST_GENERIC[name]
    filterset = served.build()
    schema = _served_schema(filterset, served.annotating)

    payload = _post(
        schema,
        f"{{ rows(filter: {{ tagged: {{ exact: {served.literal(sibling)} }} }}) "
        "{ edges { node { id } } } }",
    )

    edges = json_list(json_object(payload, "data", "rows"), "edges")
    found = [int(relay.GlobalID.from_id(json_str(edge, "node", "id")).node_id) for edge in edges]
    assert found == _served_rows(filterset, tags)[1:], payload


@pytest.mark.django_db
@pytest.mark.parametrize("name", sorted(_SERVED_PAST_GENERIC))
def test_a_served_filter_past_a_generic_foreign_key_over_unannotated_rows_is_refused_per_request(
    caplog: pytest.LogCaptureFixture,
    name: str,
) -> None:
    """Over rows annotating no name of the path, a request sending a value is refused.

    The schema builds and a request sending no value answers every tag; one sending a value
    answers the masked error, the server log carrying the ``ConfigurationError`` naming the
    key, restated from Django's ``FieldError``.
    """
    sibling, tags = _tagged_branches()
    served = _SERVED_PAST_GENERIC[name]
    filterset = served.build()
    schema = _served_schema(filterset)
    unfiltered = _post(schema, "{ rows(filter: {}) { edges { node { id } } } }")
    edges = json_list(json_object(unfiltered, "data", "rows"), "edges")
    found = [int(relay.GlobalID.from_id(json_str(edge, "node", "id")).node_id) for edge in edges]
    assert found == _served_rows(filterset, tags), unfiltered
    caplog.set_level(logging.ERROR, logger="django_strawberry_framework")

    payload = _post(
        schema,
        f"{{ rows(filter: {{ tagged: {{ exact: {served.literal(sibling)} }} }}) "
        "{ edges { node { id } } } }",
    )

    assert payload["data"] is None, payload
    assert json_at(payload, "errors", 0, "message") == "An unexpected error occurred.", payload
    records = [
        record
        for record in caplog.records
        if record.name == "django_strawberry_framework" and record.exc_info is not None
    ]
    assert len(records) == 1, caplog.records
    exc_info = records[0].exc_info
    assert exc_info is not None
    assert type(exc_info[1]) is ConfigurationError, exc_info[1]
    expected = f"{served.subject}; filter through the GenericRelation"
    assert str(exc_info[1]).startswith(expected), exc_info[1]
    assert str(exc_info[1]).endswith(
        ", or annotate a name of the path on the queryset the set filters (a type's "
        "get_queryset, the queryset handed to the set, or a filter_queryset override).",
    ), exc_info[1]


@pytest.mark.django_db
def test_a_served_lookup_an_annotation_past_a_generic_foreign_key_refuses_stays_djangos(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Where the type annotates the path, Django's refusal of the lookup is the one logged.

    The annotation holds the name, so the ``year`` lookup Django refuses on the annotation's
    text output is Django's ``FieldError``, never restated as the ``GenericForeignKey``.
    """
    sibling, _tags = _tagged_branches()
    del sibling
    leaf = CharFilter(field_name="content_object__name", lookup_expr="year")
    schema = _served_schema(_column_generic_set(leaf), _tags_naming_their_branch)
    caplog.set_level(logging.ERROR, logger="django_strawberry_framework")

    payload = _post(
        schema,
        '{ rows(filter: { tagged: { year: "2020" } }) { edges { node { id } } } }',
    )

    assert payload["data"] is None, payload
    records = [
        record
        for record in caplog.records
        if record.name == "django_strawberry_framework" and record.exc_info is not None
    ]
    assert len(records) == 1, caplog.records
    exc_info = records[0].exc_info
    assert exc_info is not None
    assert type(exc_info[1]) is FieldError, exc_info[1]
    assert str(exc_info[1]).startswith("Unsupported lookup 'year' for TextField"), exc_info[1]


class _TagPredicate(MultipleChoiceFilter):
    """A consumer predicate: each value keeps the tags carrying it, whatever the path."""

    @override
    def get_filter_predicate(self, v: object) -> dict[str, object]:
        return {"tag": v}

    functools.update_wrapper(get_filter_predicate, MultipleChoiceFilter.get_filter_predicate)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("field_name", "served"),
    [
        pytest.param("content_object", False, id="on-the-key-unserved"),
        pytest.param("content_object__name", True, id="past-the-key-served"),
        pytest.param("content_object__name", False, id="past-the-key-unserved"),
    ],
)
def test_a_consumer_predicate_on_or_past_a_generic_foreign_key_filters(
    field_name: str,
    *,
    served: bool,
) -> None:
    """A ``MultipleChoiceFilter`` whose ``get_filter_predicate`` is the consumer's: rows.

    The predicate, path included, is the consumer's, so its path is not judged when the set
    publishes or applies, and the set keeps the tags whose ``tag`` is the value sent.
    """
    _sibling, tags = _tagged_branches()
    leaf = _TagPredicate(field_name=field_name, choices=[("target", "t"), ("sibling", "s")])
    schema = _tagged_item_schema(_column_generic_set(leaf), served=served)

    payload = _post(
        schema,
        "query($where: JSON!) { tags(where: $where) { id } }",
        {"where": {"tagged": ["sibling"]}},
    )

    assert _node_pks(payload, "tags") == tags[1:], payload


class _BranchKeyPredicate(GlobalIDMultipleChoiceFilter):
    """A consumer predicate on the GlobalID filter: each decoded id keeps its branch's shifts."""

    @override
    def get_filter_predicate(self, v: object) -> dict[str, object]:
        return {"desk__branch": v}


def _desks_but_closed(
    _cls: type[DjangoType],
    queryset: QuerySet[Model],
    _info: object,
    **_kwargs: object,
) -> QuerySet[Model]:
    """The desks but a closed one: a hook scoping the hop a walked key crosses."""
    return queryset.exclude(name="desk-closed")


def _shift_schema(
    leaf: Filter,
    *,
    isil_node_id: bool = False,
    raw: type[FilterSet] | None = None,
) -> tuple[DjangoSchema, type[DjangoType]]:
    """Shifts served with ``leaf``, desks a hook scopes, branches as Relay nodes.

    ``rows(where:)`` answers the ``.qs`` of a set its resolver builds over the request's
    criteria: ``raw``, over the shifts or the branches as its model says, else the shift set.

    Answers the schema and the branch type, whose ids the leaf decodes: the branch's key, or
    with ``isil_node_id`` its ``isil``, a ``NodeID`` off the primary key.
    """
    registry.clear()

    class ShiftKeySet(FilterSet):
        held = leaf

        class Meta:
            model = models.DeskShift
            fields = []

    shift_type = make_django_type(
        "PredicateShiftNode",
        models.DeskShift,
        ("id", "name"),
        meta_extra={"filterset_class": ShiftKeySet},
    )

    _ = make_django_type(
        "PredicateDeskNode",
        models.CirculationDesk,
        ("id", "name"),
        namespace_extra={"get_queryset": classmethod(_desks_but_closed)},
    )
    branch_type = make_django_type(
        "PredicateBranchNode",
        models.Branch,
        ("id", "name", "isil") if isil_node_id else ("id", "name"),
        namespace_extra=(
            {"__annotations__": {"isil": relay.NodeID[str]}} if isil_node_id else None
        ),
    )
    selected = raw or ShiftKeySet
    model = selected._meta.model
    assert model is not None

    def _rows(where: JSON) -> QuerySet[Model]:
        rows = model._default_manager.order_by("pk")
        return selected(data=json_object(where), queryset=rows).qs

    @strawberry.type
    class Query:
        shifts = DjangoConnectionField(shift_type)
        rows: QuerySet[Model] = strawberry.field(
            resolver=_rows,
            graphql_type=StrawberryList(branch_type if model is models.Branch else shift_type),
        )

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config()), branch_type


def _branch_shifts() -> dict[str, int]:
    """``Target`` and ``Sibling``, each with a desk and a shift; the branches' keys by name."""
    branches: dict[str, int] = {}
    for name in ("Target", "Sibling"):
        branch = models.Branch.objects.create(name=name, city="Boston")
        branches[name] = saved_pk(branch)
        desk = models.CirculationDesk.objects.create(
            name=f"desk-{name}",
            branch=branch,
            shelf=models.Shelf.objects.create(code=name, branch=branch),
        )
        _ = models.DeskShift.objects.create(name=f"shift-{name}", desk=desk)
    return branches


#: A request filtering the shifts by ``$held``, through the served input and through a set its
#: resolver builds, and the answer keeping ``shift-Sibling`` alone.
_SIBLING_SHIFT_READS = [
    pytest.param(
        "query($held: [String!]!) { shifts(filter: {held: {exact: $held}}) "
        "{ edges { node { name } } } }",
        {"data": {"shifts": {"edges": [{"node": {"name": "shift-Sibling"}}]}}},
        id="live",
    ),
    pytest.param(
        "query($held: JSON!) { rows(where: {held: $held}) { name } }",
        {"data": {"rows": [{"name": "shift-Sibling"}]}},
        id="form",
    ),
]


@pytest.mark.django_db
@pytest.mark.parametrize(("document", "expected"), _SIBLING_SHIFT_READS)
def test_a_consumer_predicate_on_a_globalid_multiple_choice_filter_filters_its_walked_key(
    document: str,
    expected: JSONObject,
) -> None:
    """Off its ``in`` arm the GlobalID filter builds each predicate through the consumer's.

    The decoded ids reach ``get_filter_predicate``, which names the path itself, so the leaf
    runs as declared over the shifts, never rebound onto the target of the key it walks
    through the scoped desks, and a shift it keeps reaches a visible branch through a
    visible desk: the shift at the branch sent.
    """
    branches = _branch_shifts()
    schema, branch_type = _shift_schema(
        _BranchKeyPredicate(field_name="desk__branch", lookup_expr="exact"),
    )
    value = global_id_for(branch_type, branches["Sibling"])

    payload = _post(schema, document, {"held": [value]})

    assert payload == expected, payload


#: The classes declared under a recording predicate (its ``__init_subclass__`` registry).
_RECORDED_SUBCLASSES: list[type[Filter]] = []


class _RecordingKeyPredicate(GlobalIDMultipleChoiceFilter):
    """A consumer GlobalID predicate recording its subclasses and counting its own calls.

    ``calls`` is class-level state the predicate counts on the class it runs as
    (``type(self)``).
    """

    calls: ClassVar[int] = 0

    @override
    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        _RECORDED_SUBCLASSES.append(cls)

    @override
    def get_filter_predicate(self, v: object) -> dict[str, object]:
        type(self).calls += 1
        return {"desk__branch": v}


class _RecordingChoicePredicate(MultipleChoiceFilter):
    """A consumer choice predicate recording its subclasses and counting its own calls."""

    calls: ClassVar[int] = 0

    @override
    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        _RECORDED_SUBCLASSES.append(cls)

    @override
    def get_filter_predicate(self, v: object) -> dict[str, object]:
        type(self).calls += 1
        return {"desk__branch": v}


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["globalid", "choice"])
def test_a_consumer_predicate_on_a_walked_key_keeps_its_class_and_class_state(kind: str) -> None:
    """A consumer predicate on a walked key runs once a request, on its own class, creating none.

    A resolver filters by a set it builds over the request's criteria (a choice filter on a
    relation has no scalar to be served through). No subclass of the consumer's class is
    created (no ``__init_subclass__`` fires), and the consumer's predicate, run once as
    declared, counts on its own class.
    """
    branches = _branch_shifts()
    if kind == "globalid":
        recorder: type[_RecordingKeyPredicate | _RecordingChoicePredicate] = _RecordingKeyPredicate
        schema, branch_type = _shift_schema(
            _RecordingKeyPredicate(field_name="desk__branch", lookup_expr="exact"),
        )
        value = global_id_for(branch_type, branches["Sibling"])
    else:
        recorder = _RecordingChoicePredicate
        keys = [(str(pk), name) for name, pk in branches.items()]

        class RecordingChoiceSet(FilterSet):
            held = _RecordingChoicePredicate(field_name="desk__branch", choices=keys)

            class Meta:
                model = models.DeskShift
                fields = []

        schema, _branch_type = _shift_schema(
            CharFilter(field_name="name"),
            raw=RecordingChoiceSet,
        )
        value = str(branches["Sibling"])
    _RECORDED_SUBCLASSES.clear()
    recorder.calls = 0

    payload = _post(
        schema,
        "query($where: JSON!) { rows(where: $where) { name } }",
        {"where": {"held": [value]}},
    )

    assert payload == {"data": {"rows": [{"name": "shift-Sibling"}]}}
    assert _RECORDED_SUBCLASSES == []
    assert recorder.calls == 1


class _BranchIsilPredicate(GlobalIDMultipleChoiceFilter):
    """A consumer predicate naming the path itself: each decoded ``isil`` keeps its shifts."""

    @override
    def get_filter_predicate(self, v: object) -> dict[str, object]:
        return {"desk__branch__isil": v}


#: The paths a ``_SelfPathPredicate`` built its predicates on.
_PREDICATE_PATHS: list[str] = []


class _SelfPathPredicate(GlobalIDMultipleChoiceFilter):
    """A consumer predicate building on the path it reads from itself, recording it."""

    @override
    def get_filter_predicate(self, v: object) -> dict[str, object]:
        path = require(self.field_name, is_str)
        _PREDICATE_PATHS.append(path)
        return {f"{path}__iexact": v}


def _isil_branch_shifts() -> None:
    """``Target`` and ``Sibling`` with an ``isil``, each with a desk and a shift."""
    for name in ("Target", "Sibling"):
        branch = models.Branch.objects.create(name=name, city="Boston", isil=f"ISIL-{name}")
        desk = models.CirculationDesk.objects.create(
            name=f"desk-{name}",
            branch=branch,
            shelf=models.Shelf.objects.create(code=name, branch=branch),
        )
        _ = models.DeskShift.objects.create(name=f"shift-{name}", desk=desk)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("predicate", "paths"),
    [("named-path", []), ("self-path", ["desk__branch__isil"])],
    ids=["named-path", "self-path"],
)
@pytest.mark.parametrize(("document", "expected"), _SIBLING_SHIFT_READS)
def test_a_consumer_predicate_on_a_walked_key_into_an_off_key_node_id_filters(
    document: str,
    expected: JSONObject,
    predicate: str,
    paths: list[str],
) -> None:
    """Past a walked key whose target's ``NodeID`` is no primary key, the predicate reads.

    The GlobalID filter builds its predicates on a copy carrying the path to the target's
    id column (``desk__branch__isil``). The consumer's predicate, run once as declared,
    sees that path: the shift at the branch sent.
    """
    _PREDICATE_PATHS.clear()
    _isil_branch_shifts()
    leaf_class = _BranchIsilPredicate if predicate == "named-path" else _SelfPathPredicate
    schema, branch_type = _shift_schema(
        leaf_class(field_name="desk__branch", lookup_expr="exact"),
        isil_node_id=True,
    )
    value = global_id_for(branch_type, "ISIL-Sibling")

    payload = _post(schema, document, {"held": [value]})

    assert payload == expected, payload
    assert paths == _PREDICATE_PATHS


#: The related key each choice code means to a translating consumer leaf, filled per test.
_MEANT_KEYS: dict[str, int] = {}
#: The codes each translating consumer leaf was sent, one entry per value it translated.
_TRANSLATED: list[str] = []


def _meant(codes: object) -> list[int]:
    """The keys ``codes`` mean, each recorded as translated."""
    sent = [require(code, is_str) for code in require(codes, is_list_or_tuple)]
    _TRANSLATED.extend(sent)
    return [_MEANT_KEYS[code] for code in sent]


class _NamedPathCodePredicate(MultipleChoiceFilter):
    """A consumer predicate naming the path itself, each code translated to the key it means."""

    @override
    def get_filter_predicate(self, v: object) -> dict[str, object]:
        return {"desk__branch": _meant([v])[0]}


class _SelfPathCodePredicate(MultipleChoiceFilter):
    """A consumer predicate building on its own ``field_name``, each code translated."""

    @override
    def get_filter_predicate(self, v: object) -> dict[str, object]:
        return {require(self.field_name, is_str): _meant([v])[0]}


class _NamedPathCodeFilter(MultipleChoiceFilter):
    """A ``filter`` override naming the path itself, each code translated to the key it means."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        if not value:
            return qs
        return qs.filter(desk__branch__in=_meant(value))


class _SelfPathCodeFilter(MultipleChoiceFilter):
    """A ``filter`` override building on its own ``field_name``, each code translated."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        if not value:
            return qs
        return qs.filter(**{f"{self.field_name}__in": _meant(value)})


class _WrappedSelfPathCodeFilter(_SelfPathCodeFilter):
    """A wrapped consumer owner whose native fallback must never translate a second time."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        return super().filter(qs, value)


functools.update_wrapper(_WrappedSelfPathCodeFilter.filter, MultipleChoiceFilter.filter)


#: Each consumer leaf translating its choice codes on ``desk__branch``, by its shape.
_TRANSLATING_KEY_LEAVES: dict[str, type[MultipleChoiceFilter]] = {
    "named-path-predicate": _NamedPathCodePredicate,
    "self-path-predicate": _SelfPathCodePredicate,
    "named-path-filter": _NamedPathCodeFilter,
    "self-path-filter": _SelfPathCodeFilter,
    "wrapped-self-path-filter": _WrappedSelfPathCodeFilter,
}

#: The branches in the order each one's code names the key of the one before it.
_CODED_BRANCHES = ("Target", "Sibling", "Hidden")


def _hidden_desk(branch: models.Branch) -> models.CirculationDesk:
    """A desk of ``branch`` the scoped desk type hides (``_desks_but_closed``)."""
    return models.CirculationDesk.objects.create(
        name="desk-closed",
        branch=branch,
        shelf=models.Shelf.objects.create(code=f"closed-{branch.name}", branch=branch),
    )


def _coded_branch_shifts() -> dict[str, int]:
    """``_branch_shifts`` and ``Hidden``, whose one desk is hidden; the branches' keys by name."""
    branches = _branch_shifts()
    hidden = models.Branch.objects.create(name="Hidden", city="Boston")
    _ = models.DeskShift.objects.create(name="shift-Hidden", desk=_hidden_desk(hidden))
    branches["Hidden"] = saved_pk(hidden)
    return branches


def _mean(keys: Mapping[str, int], codes: str) -> dict[str, str]:
    """Fill ``_MEANT_KEYS`` with a code meaning each of ``keys``; answer the codes by name.

    ``other-keys`` spells each code as the key of the name before it (``Target``'s code is
    ``Hidden``'s key), so read as a key it names another row; ``no-keys`` spells it as no
    key at all.
    """
    _MEANT_KEYS.clear()
    _TRANSLATED.clear()
    names = list(keys)
    sent: dict[str, str] = {}
    for index, name in enumerate(names):
        code = str(keys[names[index - 1]]) if codes == "other-keys" else name.lower()
        _MEANT_KEYS[code] = keys[name]
        sent[name] = code
    return sent


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("meant", "kept"),
    [("Target", ["shift-Target"]), ("Sibling", ["shift-Sibling"]), ("Hidden", [])],
    ids=list(_CODED_BRANCHES),
)
@pytest.mark.parametrize("codes", ["other-keys", "no-keys"])
@pytest.mark.parametrize("leaf", sorted(_TRANSLATING_KEY_LEAVES))
def test_a_consumer_leaf_translating_its_choice_filters_its_walked_forward_key(
    leaf: str,
    codes: str,
    meant: str,
    kept: list[str],
) -> None:
    """A code means the branch the consumer's own code translates it to, through visible desks.

    On a forward key two hops deep a predicate override and a ``filter`` override alike run
    once, as declared, over the shifts, and a shift either keeps must reach a visible branch
    through a visible desk; no value is read as a key. A code spelled as another branch's
    key, or as none, keeps the shift at the branch it means, and one meaning the branch
    reached only through the hidden desk keeps nothing.
    """
    branches = _coded_branch_shifts()
    sent = _mean({name: branches[name] for name in _CODED_BRANCHES}, codes)

    class TranslatingKeySet(FilterSet):
        held = _TRANSLATING_KEY_LEAVES[leaf](
            field_name="desk__branch",
            choices=[(code, code) for code in _MEANT_KEYS],
        )

        class Meta:
            model = models.DeskShift
            fields = []

    schema, _branch_type = _shift_schema(CharFilter(field_name="name"), raw=TranslatingKeySet)

    payload = _post(
        schema,
        "query($held: JSON!) { rows(where: {held: $held}) { name } }",
        {"held": [sent[meant]]},
    )

    assert payload == {"data": {"rows": [{"name": name} for name in kept]}}, payload
    assert [sent[meant]] == _TRANSLATED


class _NamedPathDeskPredicate(MultipleChoiceFilter):
    """A consumer predicate naming its relation itself, each code translated to a desk key."""

    @override
    def get_filter_predicate(self, v: object) -> dict[str, object]:
        return {"circulation_desks": _meant([v])[0]}


#: Each consumer predicate translating its choice codes on ``circulation_desks``, by its shape.
_TRANSLATING_DESK_PREDICATES: dict[str, type[MultipleChoiceFilter]] = {
    "named-path": _NamedPathDeskPredicate,
    "self-path": _SelfPathCodePredicate,
}


def _branch_desks() -> dict[str, int]:
    """``Target`` with a desk, ``Sibling`` with a desk and a hidden one; desk keys by meaning.

    ``Hidden`` is ``Sibling``'s hidden desk.
    """
    target = models.Branch.objects.create(name="Target", city="Boston")
    sibling = models.Branch.objects.create(name="Sibling", city="Boston")
    desks: dict[str, int] = {"Hidden": saved_pk(_hidden_desk(sibling))}
    for name, branch in (("Target", target), ("Sibling", sibling)):
        desk = models.CirculationDesk.objects.create(
            name=f"desk-{name}",
            branch=branch,
            shelf=models.Shelf.objects.create(code=name, branch=branch),
        )
        desks[name] = saved_pk(desk)
    return desks


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("predicate", "meant", "kept"),
    [
        ("named-path", "Target", ["Target"]),
        ("named-path", "Sibling", ["Sibling"]),
        ("named-path", "Hidden", ["Sibling"]),
        ("self-path", "Target", ["Target"]),
        ("self-path", "Sibling", ["Sibling"]),
        ("self-path", "Hidden", []),
    ],
    ids=[
        "named-path-Target",
        "named-path-Sibling",
        "named-path-Hidden",
        "self-path-Target",
        "self-path-Sibling",
        "self-path-Hidden",
    ],
)
def test_a_consumer_predicate_translating_its_choice_filters_its_walked_to_many_key(
    predicate: str,
    meant: str,
    kept: list[str],
) -> None:
    """On a to-many key a consumer predicate runs once over the desks the request may see.

    No value names a row of the relation's target: the predicate decides which desk a code
    means, built on the leaf's ``field_name`` bound to the relation joined only to the
    visible desks, so a code spelled as another desk's key keeps the branch of the desk it
    means, and one meaning ``Sibling``'s hidden desk keeps nothing. A predicate naming its
    relation itself reads every desk, its own scoping, as a ``filter`` override's own
    Python does.
    """
    desks = _branch_desks()
    sent = _mean({name: desks[name] for name in _CODED_BRANCHES}, "other-keys")

    class TranslatingDeskSet(FilterSet):
        held = _TRANSLATING_DESK_PREDICATES[predicate](
            field_name="circulation_desks",
            choices=[(code, code) for code in _MEANT_KEYS],
        )

        class Meta:
            model = models.Branch
            fields = []

    schema, _branch_type = _shift_schema(CharFilter(field_name="name"), raw=TranslatingDeskSet)

    payload = _post(
        schema,
        "query($held: JSON!) { rows(where: {held: $held}) { name } }",
        {"held": [sent[meant]]},
    )

    assert payload == {"data": {"rows": [{"name": name} for name in kept]}}, payload
    assert [sent[meant]] == _TRANSLATED


@pytest.mark.django_db
def test_a_served_globalid_predicate_filters_under_a_lookup_django_lacks() -> None:
    """Off its ``in`` arm the consumer's predicate names the lookup: one Django lacks serves.

    Shipped code building the predicate never hands its ``lookup_expr`` (``bogus``) to
    Django, so the served set publishes it as the input key and a request sending ids under
    it answers the predicate's rows: the shift at the branch sent.
    """
    branches = _branch_shifts()
    schema, branch_type = _shift_schema(
        _BranchKeyPredicate(field_name="desk__branch", lookup_expr="bogus"),
    )
    value = global_id_for(branch_type, branches["Sibling"])

    payload = _post(
        schema,
        f"{{ shifts(filter: {{ held: {{ bogus: {json.dumps([value])} }} }}) "
        "{ edges { node { name } } } }",
    )

    assert payload == {"data": {"shifts": {"edges": [{"node": {"name": "shift-Sibling"}}]}}}, (
        payload
    )


@pytest.mark.django_db
def test_an_unserved_globalid_predicate_filters_under_a_lookup_django_lacks() -> None:
    """Applied by a set no type serves, the predicate under a lookup Django lacks answers too.

    The set publishes at its first use, in the request applying it, and the predicate it runs
    keeps the shift at the branch sent.
    """
    branches = _branch_shifts()
    _schema, branch_type = _shift_schema(CharFilter(field_name="name"))

    class UnservedKeySet(FilterSet):
        held = _BranchKeyPredicate(field_name="desk__branch", lookup_expr="bogus")

        class Meta:
            model = models.DeskShift
            fields = []

    @strawberry.type
    class Query:
        @strawberry.field
        def shifts(self, info: Info[object, object], where: JSON) -> list[str]:
            del self
            rows = UnservedKeySet.apply_sync(where, models.DeskShift.objects.order_by("pk"), info)
            return [require_instance(row, models.DeskShift).name for row in rows]

    value = global_id_for(branch_type, branches["Sibling"])

    payload = _post(
        DjangoSchema(query=Query, config=strawberry_config()),
        "query($where: JSON!) { shifts(where: $where) }",
        {"where": {"held": [value]}},
    )

    assert payload == {"data": {"shifts": ["shift-Sibling"]}}, payload


class _NamedObjectCharFilter(CharFilter):
    """A ``filter`` override handing Django the path past the key itself."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        if value in (None, ""):
            return qs
        return qs.filter(content_object__name=value)


#: Each leaf whose own code hands Django a path past the key.
_CONSUMER_PAST_GENERIC_ERRORS: dict[str, Callable[[], Filter]] = {
    "char-method": lambda: CharFilter(field_name="content_object__name", method="by_name"),
    "char-filter-override": lambda: _NamedObjectCharFilter(field_name="content_object__name"),
}


@pytest.mark.django_db
@pytest.mark.parametrize("name", sorted(_CONSUMER_PAST_GENERIC_ERRORS))
def test_consumer_code_handing_django_a_path_past_a_generic_foreign_key_keeps_djangos_error(
    caplog: pytest.LogCaptureFixture,
    name: str,
) -> None:
    """A ``method`` or a ``filter`` override past the key raises what Django raises: unrestated.

    The query is the consumer's, so the ``FieldError`` its unannotated path raises is the one
    logged, never the package's refusal of a shipped filter.
    """
    _sibling, _tags = _tagged_branches()
    schema = _tagged_item_schema(
        _column_generic_set(_CONSUMER_PAST_GENERIC_ERRORS[name]()),
        served=False,
    )
    caplog.set_level(logging.ERROR, logger="django_strawberry_framework")

    payload = _post(
        schema,
        "query($where: JSON!) { tags(where: $where) { id } }",
        {"where": {"tagged": "Sibling"}},
    )

    assert payload["data"] is None, payload
    records = [
        record
        for record in caplog.records
        if record.name == "django_strawberry_framework" and record.exc_info is not None
    ]
    assert len(records) == 1, caplog.records
    exc_info = records[0].exc_info
    assert exc_info is not None
    assert type(exc_info[1]) is FieldError, exc_info[1]


def _annotated_desks(
    _cls: type[DjangoType],
    queryset: QuerySet[Model],
    _info: object,
    **_kwargs: object,
) -> QuerySet[Model]:
    """The desks with their branch as a ``FilteredRelation`` alias and its name as text."""
    return queryset.annotate(
        on_branch=FilteredRelation("branch"),
        branch_label=F("branch__name"),
    )


@pytest.mark.django_db
@pytest.mark.parametrize("listed", [False, True], ids=["model-choice", "model-multiple-choice"])
@pytest.mark.parametrize("field_name", ["on_branch", "branch_label"])
def test_a_model_choice_filter_on_a_name_only_the_served_queryset_holds_serves_rows(
    field_name: str,
    *,
    listed: bool,
) -> None:
    """A path the model lacks is left to the request: the type's queryset may hold it.

    A ``FilteredRelation`` alias and a text annotation of the type's ``get_queryset`` are
    no field of ``CirculationDesk``, yet the input typed from the filter's ``queryset``
    keeps the desk on the chosen branch (the text compared as the branch's ``str``).
    """
    first = models.Branch.objects.create(name="First", city="Boston")
    second = models.Branch.objects.create(name="Second", city="Boston")
    content_type = ContentType.objects.get_for_model(models.Branch)
    desks = [
        saved_pk(
            models.CirculationDesk.objects.create(
                name=f"desk-{branch.name}",
                branch=branch,
                shelf=models.Shelf.objects.create(code=branch.name, branch=branch),
                content_type=content_type,
                object_id=branch.pk,
            ),
        )
        for branch in (first, second)
    ]
    leaf = (
        ModelMultipleChoiceFilter(field_name=field_name, queryset=_branch_rows())
        if listed
        else ModelChoiceFilter(field_name=field_name, queryset=_branch_rows())
    )

    class AnnotatedDeskSet(FilterSet):
        chosen = leaf

        class Meta:
            model = models.CirculationDesk
            fields = []

    registry.clear()

    @strawberry.type
    class Query:
        desks = DjangoConnectionField(
            make_django_type(
                "AnnotatedDeskNode",
                models.CirculationDesk,
                ("id", "name"),
                meta_extra={"filterset_class": AnnotatedDeskSet},
                namespace_extra={"get_queryset": classmethod(_annotated_desks)},
            ),
        )

    finalize_django_types()
    schema = DjangoSchema(query=Query, config=strawberry_config())
    value = f"[{saved_pk(first)}]" if listed else str(saved_pk(first))

    payload = _post(
        schema,
        f"{{ desks(filter: {{ chosen: {{ exact: {value} }} }}) {{ edges {{ node {{ id }} }} }} }}",
    )

    assert "errors" not in payload, payload
    edges = json_list(json_object(payload, "data", "desks"), "edges")
    found = [int(relay.GlobalID.from_id(json_str(edge, "node", "id")).node_id) for edge in edges]
    assert found == desks[:1], payload


def _encode_by_name(type_cls: type[DjangoType], _model: type[Model], _root: Model) -> str:
    """A ``callable`` strategy: the type's class name, encode-only."""
    return type_cls.__name__


def _hiding(*pks: int) -> "classmethod[DjangoType, ..., QuerySet[Model]]":
    """Return a ``get_queryset`` hook scoping a type's rows to those outside ``pks``."""

    def get_queryset(
        _cls: type[DjangoType],
        queryset: QuerySet[Model],
        _info: object,
        **_kwargs: object,
    ) -> QuerySet[Model]:
        return queryset.exclude(pk__in=pks)

    return classmethod(get_queryset)


#: The text the keyed worlds' ``node_key`` annotation puts before a row's key.
_KEY_PREFIX = "k"


def _keyed() -> "classmethod[DjangoType, ..., QuerySet[Model]]":
    """A ``get_queryset`` hook annotating ``node_key`` (``k<pk>``), which no column holds."""

    def get_queryset(
        _cls: type[DjangoType],
        queryset: QuerySet[Model],
        _info: object,
        **_kwargs: object,
    ) -> QuerySet[Model]:
        return queryset.annotate(node_key=Concat(Value(_KEY_PREFIX), Cast("id", CharField())))

    return classmethod(get_queryset)


def _custom_typename() -> "classmethod[DjangoType, ..., str]":
    """Return a consumer ``resolve_typename``, which classifies its type ``custom``."""

    def resolve_typename(cls: type[DjangoType], _root: object, _info: object) -> str:
        return cls.__name__

    return classmethod(resolve_typename)


class _Library(NamedTuple):
    """The library rows every re-entry world reads, by name."""

    branches: dict[str, models.Branch]
    shelves: dict[str, models.Shelf]
    genres: dict[str, models.Genre]
    books: dict[str, models.Book]
    loans: dict[str, models.Loan]
    publishers: dict[str, models.Publisher]


def _library() -> _Library:
    """Two branches, three shelves, two genres, four books, three loans and three publishers.

    ``s1`` and ``s2`` stand on ``b1``, ``s3`` on ``b2``; ``s1`` and ``s2`` also list ``b2``
    as an alternate branch. ``bk1`` / ``bk2`` stand on ``s1``, ``bk3`` on ``s2``, ``bk4``
    on ``s3``; ``bk1`` / ``bk3`` are ``g1``, ``bk2`` / ``bk4`` ``g2``. ``bk1`` is lent
    twice, ``bk2`` once. ``h1`` prints a run co-published by ``h2``, ``h3`` one
    co-published by ``h1``.
    """
    branches = {name: models.Branch.objects.create(name=name) for name in ("b1", "b2")}
    shelves = {
        code: models.Shelf.objects.create(code=code, branch=branches[branch])
        for code, branch in (("s1", "b1"), ("s2", "b1"), ("s3", "b2"))
    }
    shelves["s1"].alt_branches.add(branches["b2"])
    shelves["s2"].alt_branches.add(branches["b2"])
    genres = {name: models.Genre.objects.create(name=name) for name in ("g1", "g2")}
    books: dict[str, models.Book] = {}
    for title, shelf, genre in (
        ("bk1", "s1", "g1"),
        ("bk2", "s1", "g2"),
        ("bk3", "s2", "g1"),
        ("bk4", "s3", "g2"),
    ):
        books[title] = models.Book.objects.create(title=title, shelf=shelves[shelf])
        books[title].genres.add(genres[genre])
    patrons = [models.Patron.objects.create(name=name) for name in ("p1", "p2")]
    loans = {
        name: models.Loan.objects.create(book=books[book], patron=patron)
        for name, book, patron in (
            ("l1", "bk1", patrons[0]),
            ("l2", "bk1", patrons[1]),
            ("l3", "bk2", patrons[0]),
        )
    }
    publishers = {
        name: models.Publisher.objects.create(name=name, house_code=name.upper())
        for name in ("h1", "h2", "h3")
    }
    edition = models.Edition.objects.create(isbn_13="9780000000001", publisher=publishers["h1"])
    for printer, co_publisher in (("h1", "h2"), ("h3", "h1")):
        printing = models.Printing.objects.create(edition=edition, publisher_2=publishers[printer])
        printing.co_publishers.add(publishers[co_publisher])
    return _Library(branches, shelves, genres, books, loans, publishers)


@dataclass(frozen=True)
class _Reentry:
    """A filter set wired to a type, whose GlobalID relation key a request walks hop by hop.

    ``filterset`` serves ``root`` (its rows' type) beside ``types`` under ``converter``;
    ``path`` is the leaf's input path (Python names, the last one the lookup), ``wire``
    its published spelling, ``listed`` whether the lookup takes a list and ``form_key``
    the raw form's key. ``accepted`` names a row as the type registered for the
    relation's target names it, which answers ``expected``; a re-entry world's
    ``refused`` names it another way, answered by ``refusal``.
    """

    filterset: type[FilterSet]
    root: type[DjangoType]
    types: tuple[type[DjangoType], ...]
    path: tuple[str, ...]
    wire: tuple[str, ...]
    form_key: str | None
    accepted: str
    expected: list[int]
    refused: str = ""
    refusal: str = ""
    listed: bool = True
    converter: NameConverter | None = None

    def value(self, global_id: str) -> str | list[str]:
        """The input value naming ``global_id``, a list where the lookup takes one."""
        return [global_id] if self.listed else global_id


def _gid(type_name: str, row: Model | str) -> str:
    """Encode ``row`` (or the node id itself) under ``type_name``."""
    node_id = row if isinstance(row, str) else str(saved_pk(row))
    return str(relay.GlobalID(type_name=type_name, node_id=node_id))


def _pks(*rows: Model) -> list[int]:
    return sorted(saved_pk(row) for row in rows)


def _mismatch(expected: str, received: str, *, listed: bool = True) -> str:
    """Strategy validation's refusal of a type name the target does not accept."""
    index = " at index 0" if listed else ""
    return f"GlobalID type mismatch: filter expects {expected} but received {received}{index}"


def _pair(
    model: type[Model],
    filterset: type[FilterSet],
    *,
    primary: str = "model",
    secondary: object = "type",
    hidden: tuple[int, ...] = (0,),
    hook: bool = True,
    node_id: str | None = None,
) -> tuple[type[DjangoType], type[DjangoType]]:
    """A ``primary``-strategy primary type over ``model`` and a secondary serving ``filterset``.

    ``secondary`` is the secondary's ``globalid_strategy`` (``"custom"`` overrides its
    ``resolve_typename`` instead); with ``hook`` its ``get_queryset`` hides ``hidden``.
    ``node_id`` names the column the primary's ``NodeID`` reads, its key by default.
    """
    stem = f"Reentry{model.__name__}"
    fields = ("id",) if node_id is None else ("id", node_id)
    namespace: dict[str, object] = {}
    meta: dict[str, object] = {
        "primary": False,
        "filterset_class": filterset,
        "connection": {"total_count": True},
    }
    if secondary == "custom":
        namespace["resolve_typename"] = _custom_typename()
    else:
        meta["globalid_strategy"] = secondary
    if hook:
        namespace["get_queryset"] = _hiding(*hidden)
    primary_type = make_django_type(
        f"{stem}Primary",
        model,
        fields,
        meta_extra={"primary": True, "globalid_strategy": primary},
        namespace_extra=None
        if node_id is None
        else {"__annotations__": {node_id: relay.NodeID[str]}},
    )
    secondary_type = make_django_type(
        f"{stem}Secondary",
        model,
        ("id",),
        meta_extra=meta,
        namespace_extra=namespace,
    )
    return primary_type, secondary_type


def _flat_set(model: type[Model], key: str, lookups: list[str]) -> type[FilterSet]:
    meta = type("Meta", (), {"model": model, "fields": {key: lookups}})
    return type("ReentryFilter", (FilterSet,), {"Meta": meta})


def _declared_set(model: type[Model], leaf: Filter) -> type[FilterSet]:
    meta = type("Meta", (), {"model": model, "fields": []})
    return type("ReentryFilter", (FilterSet,), {"leaf": leaf, "Meta": meta})


def _book_key(rows: _Library, shape: str) -> _Reentry:
    """``shelf__books`` / ``genres__books`` on a ``Book`` set wired to a scoping ``type`` secondary."""
    key = "genres__books" if shape == "genres" else "shelf__books"
    lookup = "in" if shape == "in" else "exact"
    if shape == "single":
        filterset = _declared_set(models.Book, GlobalIDFilter(field_name=key))
    elif shape == "multi":
        filterset = _declared_set(models.Book, GlobalIDMultipleChoiceFilter(field_name=key))
    else:
        filterset = _flat_set(models.Book, key, ["exact", "in"] if shape == "in" else [lookup])
    primary, secondary = _pair(models.Book, filterset)
    books = rows.books
    declared = shape in {"single", "multi"}
    listed = shape != "single"
    named = "leaf" if declared else key.replace("__", "_")
    return _Reentry(
        filterset,
        secondary,
        (primary,),
        (named, "in_" if shape == "in" else lookup),
        ("leaf" if declared else "genresBooks" if shape == "genres" else "shelfBooks", lookup),
        "leaf" if declared else f"{key}__in" if shape == "in" else key,
        _gid("library.book", books["bk1"]),
        _pks(books["bk1"], books["bk3"])
        if shape == "genres"
        else _pks(books["bk1"], books["bk2"]),
        _gid("ReentryBookSecondary", books["bk1"]),
        _mismatch("library.book", "ReentryBookSecondary", listed=listed),
        listed=listed,
    )


def _loan_key(rows: _Library) -> _Reentry:
    """``book__loans`` on a ``Loan`` set: a forward key, then its reverse back to ``Loan``."""
    filterset = _flat_set(models.Loan, "book__loans", ["exact"])
    primary, secondary = _pair(models.Loan, filterset)
    return _Reentry(
        filterset,
        secondary,
        (primary, make_django_type("ReentryLoanBook", models.Book, ("id",))),
        ("book_loans", "exact"),
        ("bookLoans", "exact"),
        "book__loans",
        _gid("library.loan", rows.loans["l1"]),
        _pks(rows.loans["l1"], rows.loans["l2"]),
        _gid("ReentryLoanSecondary", rows.loans["l1"]),
        _mismatch("library.loan", "ReentryLoanSecondary"),
    )


def _shelf_key(rows: _Library) -> _Reentry:
    """``alt_branches__alt_shelves`` on a ``Shelf`` set: a many-to-many and its reverse."""
    filterset = _flat_set(models.Shelf, "alt_branches__alt_shelves", ["exact"])
    primary, secondary = _pair(models.Shelf, filterset)
    shelves = rows.shelves
    return _Reentry(
        filterset,
        secondary,
        (primary, make_django_type("ReentryShelfBranch", models.Branch, ("id",))),
        ("alt_branches_alt_shelves", "exact"),
        ("altBranchesAltShelves", "exact"),
        "alt_branches__alt_shelves",
        _gid("library.shelf", shelves["s1"]),
        _pks(shelves["s1"], shelves["s2"]),
        _gid("ReentryShelfSecondary", shelves["s1"]),
        _mismatch("library.shelf", "ReentryShelfSecondary"),
    )


def _proxy_key(rows: _Library) -> _Reentry:
    """``shelves__alt_branches`` on a ``ProxyBranch`` set: the path re-enters the proxy's table."""
    filterset = _flat_set(models.ProxyBranch, "shelves__alt_branches", ["exact"])
    concrete = make_django_type(
        "ReentryBranch",
        models.Branch,
        ("id",),
        meta_extra={"globalid_strategy": "model"},
    )
    proxy = make_django_type(
        "ReentryProxyBranch",
        models.ProxyBranch,
        ("id",),
        meta_extra={
            "globalid_strategy": "model",
            "filterset_class": filterset,
            "connection": {"total_count": True},
        },
        namespace_extra={"get_queryset": _hiding(0)},
    )
    branches = rows.branches
    return _Reentry(
        filterset,
        proxy,
        (concrete, make_django_type("ReentryProxyShelf", models.Shelf, ("id",))),
        ("shelves_alt_branches", "exact"),
        ("shelvesAltBranches", "exact"),
        "shelves__alt_branches",
        _gid("library.branch", branches["b2"]),
        _pks(branches["b1"]),
        _gid("library.proxybranch", branches["b2"]),
        _mismatch("library.branch", "library.proxybranch"),
    )


def _declared_last_hop(rows: _Library) -> _Reentry:
    """``shelf__books`` walking ``shelf`` and ``books``, both declared, into the set itself.

    No type scopes the walk: the last hop's target set is the walking set, bound to the
    ``type`` secondary.
    """

    class ReentryShelfFilter(FilterSet):
        books = RelatedFilter(lambda: ReentryBookFilter, field_name="books")

        class Meta:
            model = models.Shelf
            fields = []

    class ReentryBookFilter(FilterSet):
        shelf = RelatedFilter(ReentryShelfFilter, field_name="shelf")
        leaf = GlobalIDFilter(field_name="shelf__books")

        class Meta:
            model = models.Book
            fields = []

    primary, secondary = _pair(models.Book, ReentryBookFilter, hook=False)
    books = rows.books
    return _Reentry(
        ReentryBookFilter,
        secondary,
        (primary, make_django_type("ReentryBookShelf", models.Shelf, ("id",))),
        ("leaf", "exact"),
        ("leaf", "exact"),
        "leaf",
        _gid("library.book", books["bk1"]),
        _pks(books["bk1"], books["bk2"]),
        _gid("ReentryBookSecondary", books["bk1"]),
        _mismatch("library.book", "ReentryBookSecondary", listed=False),
        listed=False,
    )


def _renamed_key(rows: _Library) -> _Reentry:
    """A ``type`` primary under a renaming converter: its published spelling, never its own."""
    filterset = _flat_set(models.Book, "shelf__books", ["exact"])
    primary, secondary = _pair(models.Book, filterset, primary="type")
    books = rows.books
    return _Reentry(
        filterset,
        secondary,
        (primary,),
        ("shelf_books", "exact"),
        ("shelfBooks", "exact"),
        None,
        _gid("ApiReentryBookPrimary", books["bk1"]),
        _pks(books["bk1"], books["bk2"]),
        _gid("ReentryBookPrimary", books["bk1"]),
        _mismatch("ApiReentryBookPrimary", "ReentryBookPrimary"),
        converter=ApiPrefix(),
    )


def _renamed_forward_key(rows: _Library) -> _Reentry:
    """``shelf__branch`` past a ``Shelf`` hop a scoping type walks, into a renamed ``type`` branch."""
    filterset = _flat_set(models.Book, "shelf__branch", ["exact"])
    branch = make_django_type(
        "ReentryBranch",
        models.Branch,
        ("id",),
        meta_extra={"globalid_strategy": "type"},
    )
    shelf = make_django_type(
        "ReentryBookShelf",
        models.Shelf,
        ("id",),
        namespace_extra={"get_queryset": _hiding(0)},
    )
    book = make_django_type(
        "ReentryBook",
        models.Book,
        ("id",),
        meta_extra={"filterset_class": filterset, "connection": {"total_count": True}},
    )
    books = rows.books
    return _Reentry(
        filterset,
        book,
        (branch, shelf),
        ("shelf_branch", "exact"),
        ("shelfBranch", "exact"),
        None,
        _gid("ApiReentryBranch", rows.branches["b1"]),
        _pks(books["bk1"], books["bk2"], books["bk3"]),
        _gid("ReentryBranch", rows.branches["b1"]),
        _mismatch("ApiReentryBranch", "ReentryBranch", listed=False),
        listed=False,
        converter=ApiPrefix(),
    )


def _off_pk_key(rows: _Library, model_name: str) -> _Reentry:
    """A ``model`` primary whose ``NodeID`` is a unique text column, not its key.

    ``printings_2__co_publishers`` on ``Publisher`` (its house code) or
    ``shelves__alt_branches`` on ``Branch`` (its name): the target rows compare that column
    on themselves.
    """
    if model_name == "publisher":
        filterset = _flat_set(models.Publisher, "printings_2__co_publishers", ["exact"])
        primary, secondary = _pair(models.Publisher, filterset, node_id="house_code")
        named, kept = rows.publishers["h2"], [rows.publishers["h1"]]
        extra = (
            make_django_type("ReentryPrinting", models.Printing, ("id",)),
            make_django_type("ReentryEdition", models.Edition, ("isbn_13",)),
        )
        path, wire, key = (
            "printings_2_co_publishers",
            "printings2CoPublishers",
            "printings_2__co_publishers",
        )
        node_id = named.house_code
    else:
        filterset = _flat_set(models.Branch, "shelves__alt_branches", ["exact"])
        primary, secondary = _pair(models.Branch, filterset, node_id="name")
        named, kept = rows.branches["b2"], [rows.branches["b1"]]
        extra = (make_django_type("ReentryBranchShelf", models.Shelf, ("id",)),)
        path, wire, key = "shelves_alt_branches", "shelvesAltBranches", "shelves__alt_branches"
        node_id = named.name
    stem = f"Reentry{type(named).__name__}"
    return _Reentry(
        filterset,
        secondary,
        (primary, *extra),
        (path, "exact"),
        (wire, "exact"),
        key,
        _gid(type(named)._meta.label_lower, node_id),
        _pks(*kept),
        _gid(f"{stem}Secondary", named),
        _mismatch(type(named)._meta.label_lower, f"{stem}Secondary"),
    )


def _encode_only_secondary(rows: _Library, strategy: str) -> _Reentry:
    """A ``callable`` or ``custom`` secondary, which mints ids no filter decodes, serves the set."""
    filterset = _flat_set(models.Book, "shelf__books", ["exact"])
    primary, secondary = _pair(
        models.Book,
        filterset,
        secondary=_encode_by_name if strategy == "callable" else "custom",
    )
    books = rows.books
    return _Reentry(
        filterset,
        secondary,
        (primary,),
        ("shelf_books", "exact"),
        ("shelfBooks", "exact"),
        "shelf__books",
        _gid("library.book", books["bk1"]),
        _pks(books["bk1"], books["bk2"]),
        _gid("ReentryBookSecondary", books["bk1"]),
        _mismatch("library.book", "ReentryBookSecondary"),
    )


def _hidden_named_row(rows: _Library) -> _Reentry:
    """The secondary's ``get_queryset`` hides the book the id names: no parent reaches it."""
    filterset = _flat_set(models.Book, "shelf__books", ["exact"])
    books = rows.books
    primary, secondary = _pair(models.Book, filterset, hidden=(saved_pk(books["bk2"]),))
    return _Reentry(
        filterset,
        secondary,
        (primary,),
        ("shelf_books", "exact"),
        ("shelfBooks", "exact"),
        "shelf__books",
        _gid("library.book", books["bk2"]),
        [],
        _gid("ReentryBookSecondary", books["bk2"]),
        _mismatch("library.book", "ReentryBookSecondary"),
    )


def _trailing_pk_leaf(
    rows: _Library,
    key: str,
    *,
    secondary: object = "type",
    exclude: bool = False,
    hop_hook: bool = False,
) -> _Reentry:
    """A consumer ``GlobalIDFilter`` on ``key``, ending on a re-entry's primary key.

    ``shelf__books__id`` / ``__pk`` or ``genres__books__id`` on a ``Book`` set wired to a
    ``secondary`` whose ``get_queryset`` scopes the walk's hops back to ``Book``; with
    ``hop_hook`` the secondary declares none and a ``Shelf`` type scopes the earlier
    hop. The id names the target row as the type registered for ``Book`` does, as the
    unscoped leaf and the bare key's do; with ``exclude`` the filter excludes the rows.
    """
    filterset = _declared_set(models.Book, GlobalIDFilter(field_name=key, exclude=exclude))
    primary, secondary_type = _pair(
        models.Book,
        filterset,
        secondary=secondary,
        hook=not hop_hook,
    )
    extra = (
        (
            make_django_type(
                "ReentryBookShelf",
                models.Shelf,
                ("id",),
                namespace_extra={"get_queryset": _hiding(0)},
            ),
        )
        if hop_hook
        else ()
    )
    books = rows.books
    named = {
        saved_pk(books[title])
        for title in (("bk1", "bk3") if key.startswith("genres") else ("bk1", "bk2"))
    }
    every = {saved_pk(book) for book in books.values()}
    return _Reentry(
        filterset,
        secondary_type,
        (primary, *extra),
        ("leaf", "exact"),
        ("leaf", "exact"),
        "leaf",
        _gid("library.book", books["bk1"]),
        sorted(every - named if exclude else named),
        _gid("ReentryBookSecondary", books["bk1"]),
        _mismatch("library.book", "ReentryBookSecondary", listed=False),
        listed=False,
    )


def _patron_trailing_pk_leaf(_rows: _Library) -> _Reentry:
    """``card__patron__id`` on a ``Patron`` set: a reverse one-to-one, then back forward."""
    patrons = {patron.name: patron for patron in models.Patron.objects.all()}
    for name, patron in patrons.items():
        models.MembershipCard.objects.create(patron=patron, barcode=name)
    filterset = _declared_set(models.Patron, GlobalIDFilter(field_name="card__patron__id"))
    primary, secondary = _pair(models.Patron, filterset)
    return _Reentry(
        filterset,
        secondary,
        (primary, make_django_type("ReentryPatronCard", models.MembershipCard, ("id",))),
        ("leaf", "exact"),
        ("leaf", "exact"),
        "leaf",
        _gid("library.patron", patrons["p1"]),
        _pks(patrons["p1"]),
        _gid("ReentryPatronSecondary", patrons["p1"]),
        _mismatch("library.patron", "ReentryPatronSecondary", listed=False),
        listed=False,
    )


def _off_pk_trailing_pk_leaf(rows: _Library) -> _Reentry:
    """``printings_2__co_publishers__id`` on ``Publisher``: its primary's id is its house code."""
    filterset = _declared_set(
        models.Publisher,
        GlobalIDFilter(field_name="printings_2__co_publishers__id"),
    )
    primary, secondary = _pair(models.Publisher, filterset, node_id="house_code")
    named = rows.publishers["h2"]
    return _Reentry(
        filterset,
        secondary,
        (
            primary,
            make_django_type("ReentryPrinting", models.Printing, ("id",)),
            make_django_type("ReentryEdition", models.Edition, ("isbn_13",)),
        ),
        ("leaf", "exact"),
        ("leaf", "exact"),
        "leaf",
        _gid("library.publisher", named.house_code),
        _pks(rows.publishers["h1"]),
        _gid("ReentryPublisherSecondary", named),
        _mismatch("library.publisher", "ReentryPublisherSecondary", listed=False),
        listed=False,
    )


_REENTRIES: dict[str, Callable[[_Library], _Reentry]] = {
    "generated-key": functools.partial(_book_key, shape="generated"),
    "declared-key": functools.partial(_book_key, shape="single"),
    "declared-multiple-key": functools.partial(_book_key, shape="multi"),
    "in-lookup": functools.partial(_book_key, shape="in"),
    "many-to-many-key": functools.partial(_book_key, shape="genres"),
    "forward-then-reverse-key": _loan_key,
    "many-to-many-then-reverse-key": _shelf_key,
    "proxy-root": _proxy_key,
    "declared-last-hop": _declared_last_hop,
    "renamed-primary": _renamed_key,
    "renamed-forward-key-past-a-scoped-hop": _renamed_forward_key,
    "off-key-node-id-publisher": functools.partial(_off_pk_key, model_name="publisher"),
    "off-key-node-id-branch": functools.partial(_off_pk_key, model_name="branch"),
    "callable-secondary": functools.partial(_encode_only_secondary, strategy="callable"),
    "custom-secondary": functools.partial(_encode_only_secondary, strategy="custom"),
    "hidden-named-row": _hidden_named_row,
    "trailing-id": functools.partial(_trailing_pk_leaf, key="shelf__books__id"),
    "trailing-pk": functools.partial(_trailing_pk_leaf, key="shelf__books__pk"),
    "many-to-many-trailing-id": functools.partial(_trailing_pk_leaf, key="genres__books__id"),
    "to-one-trailing-id": _patron_trailing_pk_leaf,
    "trailing-id-past-a-scoped-hop": functools.partial(
        _trailing_pk_leaf,
        key="shelf__books__id",
        hop_hook=True,
    ),
    "off-key-node-id-trailing-id": _off_pk_trailing_pk_leaf,
    "callable-secondary-trailing-id": functools.partial(
        _trailing_pk_leaf,
        key="shelf__books__id",
        secondary=_encode_by_name,
    ),
    "custom-secondary-trailing-id": functools.partial(
        _trailing_pk_leaf,
        key="shelf__books__id",
        secondary="custom",
    ),
    "excluded-trailing-id": functools.partial(
        _trailing_pk_leaf,
        key="shelf__books__id",
        exclude=True,
    ),
}


def _qs_pks(bound: FilterSet) -> list[int]:
    """The keys of the rows ``bound``'s ``.qs`` answers, in its order."""
    rows = require(bound.qs, is_queryset)
    return [saved_pk(require_instance(row, Model)) for row in rows]


def _reentry_schema(world: _Reentry) -> DjangoSchema:
    """Serve ``world.root`` as a filtered connection and through ``apply_sync`` / ``apply_async``.

    ``raw(where:)`` answers the keys in the ``.qs`` of a set its resolver builds over the
    request's criteria.
    """
    model = world.filterset._meta.model
    assert model is not None

    def _all_rows(_root: object, _info: object) -> QuerySet[Model]:
        return model._default_manager.order_by("pk")

    def _applied(info: Info[object, object], where: JSON) -> QuerySet[Model]:
        return world.filterset.apply_sync(where, model._default_manager.order_by("pk"), info)

    async def _applied_async(info: Info[object, object], where: JSON) -> list[Model]:
        rows = await world.filterset.apply_async(
            where,
            model._default_manager.order_by("pk"),
            info,
        )
        return await sync_to_async(list)(rows)

    def _raw(where: JSON) -> list[int]:
        rows = model._default_manager.order_by("pk")
        return _qs_pks(world.filterset(data=json_object(where), queryset=rows))

    @strawberry.type
    class Query:
        raw: list[int] = strawberry.field(resolver=_raw)
        rows = DjangoConnectionField(world.root, resolver=_all_rows)
        applied: QuerySet[Model] = strawberry.field(
            resolver=_applied,
            graphql_type=StrawberryList(world.root),
        )
        applied_async: list[Model] = strawberry.field(
            resolver=_applied_async,
            graphql_type=StrawberryList(world.root),
        )

    finalize_django_types()
    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=Query,
        types=world.types,
        config=strawberry_config()
        if world.converter is None
        else strawberry_config(name_converter=world.converter),
        extensions=[lambda: optimizer],
    )


def _nested(names: tuple[str, ...], value: str | list[str]) -> JSONObject:
    """``value`` under the input ``names``, outermost first."""
    nested: JSONObject = {names[-1]: value}
    for name in reversed(names[:-1]):
        nested = {name: nested}
    return nested


def _wire_literal(names: tuple[str, ...], value: str | list[str]) -> str:
    """``value`` under the published input ``names``, spelled as a GraphQL object literal."""
    literal = json.dumps(value)
    for name in reversed(names):
        literal = f"{{{name}: {literal}}}"
    return literal


async def _async_post(
    schema: DjangoSchema,
    query: str,
    variables: Mapping[str, object],
) -> JSONObject:
    """Post ``query`` to the async view serving ``schema`` and return the parsed payload."""
    with _MOUNT.serving(schema):
        result = await AsyncTestClient(path=_ASYNC_URL).query(
            query,
            variables,
            assert_no_errors=False,
        )
    assert result.response.status_code == 200
    return response_json(result.response)


def _reentry_answer(world: _Reentry, global_id: str, driver: str) -> list[int] | str:
    """The pks ``driver`` answers for ``global_id`` in ``world``, or its error message."""
    value = world.value(global_id)
    schema = _reentry_schema(world)
    if driver == "form":
        assert world.form_key is not None
        payload = _post(
            schema,
            "query($where: JSON!) { raw(where: $where) }",
            {"where": {world.form_key: value}},
        )
        if payload.get("errors"):
            return json_str(payload, "errors", 0, "message")
        return sorted(json_int(pk) for pk in json_list(payload, "data", "raw"))
    if driver == "live":
        query = f"{{ rows(filter: {_wire_literal(world.wire, value)}) {{ edges {{ node {{ id }} }} }} }}"
        payload = _post(schema, query)
        path: tuple[str, ...] = ("rows", "edges")
    elif driver == "apply-async":
        payload = asyncio.run(
            _async_post(
                schema,
                "query($where: JSON!) { appliedAsync(where: $where) { id } }",
                {"where": _nested(world.path, value)},
            ),
        )
        path = ("appliedAsync",)
    else:
        payload = _post(
            schema,
            "query($where: JSON!) { applied(where: $where) { id } }",
            {"where": _nested(world.path, value)},
        )
        path = ("applied",)
    if payload.get("errors"):
        return json_str(payload, "errors", 0, "message")
    rows_out = json_list(payload, "data", *path)
    node_ids = [
        json_str(row, "node", "id") if driver == "live" else json_str(row, "id")
        for row in rows_out
    ]
    return sorted(
        int(relay.GlobalID.from_id(node_id).node_id.removeprefix(_KEY_PREFIX))
        for node_id in node_ids
    )


#: The worlds whose answer reads the executing schema's published names, which a set its
#: resolver builds itself is never handed.
_SCHEMA_NAMED = {"renamed-primary", "renamed-forward-key-past-a-scoped-hop"}
_REENTRY_ROWS = [
    pytest.param(name, driver, id=f"{name}-{driver}")
    for name in _REENTRIES
    for driver in ("live", "apply-sync", "form")
    if driver != "form" or name not in _SCHEMA_NAMED
]


@pytest.mark.django_db
@pytest.mark.parametrize(("name", "driver"), _REENTRY_ROWS)
def test_a_reentry_key_serves_the_id_its_relation_target_type_mints(
    name: str,
    driver: str,
) -> None:
    """A GlobalID relation key whose hops re-enter its set's table names a row as its relation's type.

    Whichever type the walk's target rows answer for (a secondary the set is bound to,
    scoping the walk or not, a proxy root's type), the key's id is the one the type
    registered for the relation's target mints, under the name the executing schema
    published for it and in its ``NodeID`` column, as an unscoped key's is: it answers
    the exact rows reaching the row it names over the visible target rows. A leaf
    ending on the re-entry's primary key (``shelf__books__id``, ``__pk``) names it so
    too, an encode-only secondary's set included, and excludes those rows under
    ``exclude=True``.
    """
    world = _REENTRIES[name](_library())

    assert _reentry_answer(world, world.accepted, driver) == world.expected


@pytest.mark.django_db
@pytest.mark.parametrize(("name", "driver"), _REENTRY_ROWS)
def test_a_reentry_key_refuses_an_id_its_relation_target_type_does_not_mint(
    name: str,
    driver: str,
) -> None:
    """The id the set's own type mints, or an unpublished spelling, is a type mismatch."""
    world = _REENTRIES[name](_library())

    assert _reentry_answer(world, world.refused, driver) == world.refusal


_ASYNC_ROWS = ["trailing-id", "many-to-many-trailing-id"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("name", _ASYNC_ROWS)
def test_a_reentry_leaf_applied_async_serves_the_id_its_relation_target_type_mints(
    name: str,
) -> None:
    """``apply_async`` names the re-entry's row as the type registered for its relation does."""
    world = _REENTRIES[name](_library())

    assert _reentry_answer(world, world.accepted, "apply-async") == world.expected


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("name", _ASYNC_ROWS)
def test_a_reentry_leaf_applied_async_refuses_the_id_its_set_type_mints(name: str) -> None:
    """``apply_async`` refuses the id the secondary the set is bound to mints."""
    world = _REENTRIES[name](_library())

    assert _reentry_answer(world, world.refused, "apply-async") == world.refusal


class _OverridingGlobalIDFilter(GlobalIDFilter):
    """A consumer ``filter`` override that answers as the package's GlobalID filter does."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        return super().filter(qs, value)


#: Each keyed shape's walking model and leaf path: a ``*-key`` shape spells the relation
#: key, the others a leaf ending on ``Book``'s key (``__id``, or ``__pk`` for a ``*-pk``
#: shape).
_KEYED_PATHS: dict[str, tuple[type[Model], str]] = {
    "foreign-reverse-foreign-key": (models.Book, "shelf__books__id"),
    "foreign-many-to-many": (models.Book, "genres__books__id"),
    "foreign-reverse-foreign-key-key": (models.Book, "shelf__books"),
    "foreign-many-to-many-key": (models.Book, "genres__books"),
    "foreign-declared-hop-key": (models.Shelf, "books"),
    "foreign-declared-last-hop-key": (models.Book, "shelf__books"),
    "owned-reentry": (models.Book, "shelf__books__id"),
    "owned-relation": (models.Shelf, "books__id"),
    "owned-reentry-key": (models.Book, "shelf__books"),
    "owned-relation-key": (models.Shelf, "books"),
    "owned-forward-key": (models.Loan, "book"),
    "owned-unbound-hop-key": (models.Shelf, "books"),
    "owned-unbound-forward-hop-key": (models.Loan, "book"),
    "owned-unbound-hop": (models.Shelf, "books__id"),
    "owned-unbound-hop-pk": (models.Shelf, "books__pk"),
    "owned-unbound-forward-hop": (models.Loan, "book__id"),
    "owned-unbound-forward-hop-pk": (models.Loan, "book__pk"),
    "override-relation-key": (models.Shelf, "books"),
    "override-forward-key": (models.Loan, "book"),
}


def _keyed_set(shape: str) -> tuple[type[FilterSet], tuple[type[DjangoType], ...]]:
    """The walking set of a keyed ``shape``, and the types its declared hops read.

    A ``*-hop*`` shape declares its relation as a ``RelatedFilter`` hop into a ``Book``
    set that no type wires, or (``foreign-*``) that a scoping ``type`` secondary wires; a
    leaf ending on ``Book``'s key walks that hop. The declared last hop walks a declared
    ``shelf`` hop, then its ``books`` hop back into the walking set.
    """
    model, key = _KEYED_PATHS[shape]
    leaf_filter = (_OverridingGlobalIDFilter if shape.startswith("override-") else GlobalIDFilter)(
        field_name=key,
    )
    if shape == "foreign-declared-last-hop-key":

        class KeyedShelfFilter(FilterSet):
            books = RelatedFilter(lambda: KeyedBookFilter, field_name="books")

            class Meta:
                model = models.Shelf
                fields = []

        class KeyedBookFilter(FilterSet):
            shelf = RelatedFilter(KeyedShelfFilter, field_name="shelf")
            leaf = leaf_filter

            class Meta:
                model = models.Book
                fields = []

        return KeyedBookFilter, (make_django_type("ReentryKeyedShelf", models.Shelf, ("id",)),)
    if "-hop" not in shape:
        return _declared_set(model, leaf_filter), ()
    child = type(
        "KeyedHopBookFilter",
        (FilterSet,),
        {"Meta": type("Meta", (), {"model": models.Book, "fields": []})},
    )
    hop_types = (
        (
            make_django_type(
                "ReentryKeyedHopBook",
                models.Book,
                ("id",),
                meta_extra={
                    "primary": False,
                    "globalid_strategy": "type",
                    "filterset_class": child,
                },
                namespace_extra={"get_queryset": _hiding(0)},
            ),
        )
        if shape.startswith("foreign-")
        else ()
    )
    filterset = type(
        "ReentryFilter",
        (FilterSet,),
        {
            "hop": RelatedFilter(child, field_name=key.removesuffix("__id").removesuffix("__pk")),
            "leaf": leaf_filter,
            "Meta": type("Meta", (), {"model": model, "fields": []}),
        },
    )
    return filterset, hop_types


def _keyed_leaf(rows: _Library, shape: str) -> _Reentry:
    """A GlobalID leaf or relation key into ``Book``, whose primary's ``NodeID`` is ``node_key``.

    ``node_key`` is an annotation the primary's ``get_queryset`` adds, so only rows the
    primary answers for carry it. ``foreign-*`` shapes walk ``shelf__books`` or
    ``genres__books`` (the key, or its leaf ending on ``__id``) on a ``Book`` set wired to
    a scoping ``type`` secondary, whose rows lack it, the declared last hop back into
    that set, or ``books`` on a ``Shelf`` set through a declared hop into a set another
    secondary wires. ``owned-reentry*`` walks ``shelf__books`` on a ``Book`` set wired to
    the primary itself, ``owned-relation*`` ``books`` on a ``Shelf`` set and
    ``owned-forward-key`` ``book`` on a ``Loan`` set, all over rows the primary answers
    for, as do the ``owned-unbound-*`` keys and leaves through a declared hop into a set no
    type wires. An ``override-*`` key's class overrides ``filter``. ``refused`` names
    ``bk1``'s handle as a ``library.shelf`` id.
    """
    model, _key = _KEYED_PATHS[shape]
    filterset, hop_types = _keyed_set(shape)
    wired = {"filterset_class": filterset, "connection": {"total_count": True}}
    reentry = shape.startswith("owned-reentry")
    primary = make_django_type(
        "ReentryKeyedBook",
        models.Book,
        ("id",),
        meta_extra={"primary": True, "globalid_strategy": "model", **(wired if reentry else {})},
        namespace_extra={
            "__annotations__": {"node_key": relay.NodeID[str]},
            "get_queryset": _keyed(),
        },
    )
    if reentry:
        root, types = primary, hop_types
    elif model is models.Book:
        root = make_django_type(
            "ReentryKeyedSecondary",
            models.Book,
            ("id",),
            meta_extra={"primary": False, "globalid_strategy": "type", **wired},
            namespace_extra={"get_queryset": _hiding(0)},
        )
        types = (primary, *hop_types)
    else:
        root = make_django_type(f"ReentryKeyed{model.__name__}", model, ("id",), meta_extra=wired)
        types = (primary, *hop_types)
    books = rows.books
    # A ``foreign-*`` or ``override-*`` shape answers no rows: the id is refused.
    expected = (
        []
        if shape.startswith(("foreign-", "override-"))
        else _pks(books["bk1"], books["bk2"])
        if reentry
        else _pks(rows.loans["l1"], rows.loans["l2"])
        if model is models.Loan
        else _pks(rows.shelves["s1"])
    )
    handle = f"{_KEY_PREFIX}{saved_pk(books['bk1'])}"
    return _Reentry(
        filterset,
        root,
        types,
        ("leaf", "exact"),
        ("leaf", "exact"),
        "leaf",
        _gid("library.book", handle),
        expected,
        _gid("library.shelf", handle),
        _mismatch("library.book", "library.shelf", listed=False),
        listed=False,
    )


#: The coded refusal of ``node_key`` over rows its type does not answer for.
_KEYED_REFUSAL = (
    "GlobalID filter target ReentryKeyedBook carries its id in 'node_key', which no "
    "model column holds, so a filter across a relation cannot compare it."
)
_REFUSED_KEYED = [
    *(shape for shape in _KEYED_PATHS if shape.startswith("foreign-")),
    "override-relation-key",
    "override-forward-key",
]


#: The tables a keyed request can read: ``Book`` and every model a keyed path walks.
_KEYED_TABLES = (
    models.Book._meta.db_table,
    models.Shelf._meta.db_table,
    models.Genre._meta.db_table,
    models.Loan._meta.db_table,
)


def _keyed_answer(
    world: _Reentry,
    global_id: str,
    driver: str,
) -> tuple[list[int] | str, list[str]]:
    """``_reentry_answer`` and the statements the request ran."""
    with CaptureQueriesContext(connection) as captured:
        answer = _reentry_answer(world, global_id, driver)
    return answer, captured_sql(captured)


def _one_root_statement(world: _Reentry) -> dict[str, int]:
    """One statement on the walking set's own table, none on another keyed table."""
    model = world.filterset._meta.model
    assert model is not None
    return dict.fromkeys(_KEYED_TABLES, 0) | {model._meta.db_table: 1}


@pytest.mark.django_db
@pytest.mark.parametrize("driver", ["live", "apply-sync", "form"])
@pytest.mark.parametrize("shape", _REFUSED_KEYED)
def test_a_reentry_leaf_refuses_an_id_an_annotation_holds_over_rows_another_type_scopes(
    shape: str,
    driver: str,
) -> None:
    """The primary's ``node_key`` is not on rows a secondary answers for: a coded refusal.

    The leaf ending on the key and the bare key refuse it alike, through undeclared or
    declared hops, before any statement runs, never comparing it on the walk's rows. A
    key whose class overrides ``filter`` runs as declared across the relation, on the
    walking set's own rows, which the primary's hook never touched, and refuses it too.
    """
    world = _keyed_leaf(_library(), shape)

    answer, sql = _keyed_answer(world, world.accepted, driver)
    assert answer == _KEYED_REFUSAL, answer
    assert tables_named(sql, *app_tables()) == [], sql


@pytest.mark.django_db
@pytest.mark.parametrize("shape", ["foreign-reverse-foreign-key-key", "override-relation-key"])
def test_an_annotation_id_refused_over_another_types_rows_is_coded_unvalidatable(
    shape: str,
) -> None:
    """The refusal of ``node_key`` carries ``GLOBALID_UNVALIDATABLE`` on the wire."""
    world = _keyed_leaf(_library(), shape)
    literal = _wire_literal(world.wire, world.value(world.accepted))

    payload = _post(
        _reentry_schema(world),
        f"{{ rows(filter: {literal}) {{ edges {{ node {{ id }} }} }} }}",
    )

    assert json_str(payload, "errors", 0, "message") == _KEYED_REFUSAL
    assert json_at(payload, "errors", 0, "extensions", "code") == "GLOBALID_UNVALIDATABLE"


#: ``applied`` serves the model's own rows, which lack the ``node_key`` the keyed primary's
#: ``id`` reads, so the set wired to that primary answers live and on the raw form.
_OWNED_KEYED_ROWS = [
    pytest.param(shape, driver, id=f"{shape}-{driver}")
    for shape in _KEYED_PATHS
    if shape.startswith("owned-")
    for driver in ("live", "apply-sync", "form")
    if not shape.startswith("owned-reentry") or driver != "apply-sync"
]


@pytest.mark.django_db
@pytest.mark.parametrize(("shape", "driver"), _OWNED_KEYED_ROWS)
def test_a_leaf_compares_an_id_an_annotation_holds_over_rows_its_type_scopes(
    shape: str,
    driver: str,
) -> None:
    """Over rows the primary answers for, its ``node_key`` annotation is compared there.

    The relation key compares it as its leaf ending on the key does, forward or to-many,
    through undeclared hops or a declared hop into a set no type wires (where the leaf,
    ``__id`` or ``__pk``, names a row of the type registered for ``Book``, as the key
    does, never the unwired set's own scalar key), in one statement.
    """
    world = _keyed_leaf(_library(), shape)

    answer, sql = _keyed_answer(world, world.accepted, driver)
    assert answer == world.expected, answer
    assert table_reads(sql, *_KEYED_TABLES) == _one_root_statement(world), sql


@pytest.mark.django_db
@pytest.mark.parametrize(("shape", "driver"), _OWNED_KEYED_ROWS)
def test_a_leaf_over_rows_an_annotation_id_type_scopes_refuses_another_types_id(
    shape: str,
    driver: str,
) -> None:
    """An id of another type is a type mismatch, on the key as on its leaf ending on the key."""
    world = _keyed_leaf(_library(), shape)

    answer, sql = _keyed_answer(world, world.refused, driver)
    assert answer == world.refusal, answer
    assert tables_named(sql, *app_tables()) == [], sql


_ASYNC_KEYED = ["owned-relation-key", "owned-unbound-hop", "foreign-reverse-foreign-key-key"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("shape", [shape for shape in _ASYNC_KEYED if shape.startswith("owned-")])
def test_a_relation_key_applied_async_compares_an_annotation_id_only_over_its_types_rows(
    shape: str,
) -> None:
    """``apply_async`` compares ``node_key`` over the primary's rows.

    So does a leaf ending on ``Book``'s key past a declared hop into a set no type wires.
    Elsewhere it is ``test_a_relation_key_applied_async_refuses_an_annotation_id_off_its_types_rows``.
    """
    rows = _library()
    world = _keyed_leaf(rows, shape)

    assert _reentry_answer(world, world.accepted, "apply-async") == _pks(rows.shelves["s1"])


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "shape",
    [shape for shape in _ASYNC_KEYED if not shape.startswith("owned-")],
)
def test_a_relation_key_applied_async_refuses_an_annotation_id_off_its_types_rows(
    shape: str,
) -> None:
    """``apply_async`` refuses ``node_key`` across a relation off the primary's rows."""
    rows = _library()
    world = _keyed_leaf(rows, shape)

    payload = asyncio.run(
        _async_post(
            _reentry_schema(world),
            "query($where: JSON!) { appliedAsync(where: $where) { id } }",
            {"where": _nested(world.path, world.value(world.accepted))},
        ),
    )
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": _KEYED_REFUSAL,
                "locations": [{"line": 1, "column": 24}],
                "path": ["appliedAsync"],
                "extensions": {"code": "GLOBALID_UNVALIDATABLE"},
            },
        ],
    }, payload


def _secondary_hop_leaf(rows: _Library, shape: str) -> _Reentry:
    """A leaf ending on ``Book``'s key past a declared hop into a set a ``type`` secondary wires.

    ``books__id`` on a ``Shelf`` set (``reverse-foreign-key``) or ``book__id`` on a ``Loan``
    set (``forward``) walks its declared hop into ``SecondaryHopBookFilter``, which the
    secondary ``SecondaryHopBook`` wires beside the primary ``SecondaryHopBookPrimary``:
    the leaf decodes against the secondary that set is bound to, while the relation's key
    validates against the primary, so the secondary's id names ``bk1`` and the primary's
    is a type mismatch.
    """
    model, key = (
        (models.Shelf, "books__id")
        if shape == "reverse-foreign-key"
        else (models.Loan, "book__id")
    )
    child = type(
        "SecondaryHopBookFilter",
        (FilterSet,),
        {"Meta": type("Meta", (), {"model": models.Book, "fields": []})},
    )
    filterset = type(
        "ReentryFilter",
        (FilterSet,),
        {
            "hop": RelatedFilter(child, field_name=key.removesuffix("__id")),
            "leaf": GlobalIDFilter(field_name=key),
            "Meta": type("Meta", (), {"model": model, "fields": []}),
        },
    )
    primary = make_django_type(
        "SecondaryHopBookPrimary",
        models.Book,
        ("id",),
        meta_extra={"primary": True, "globalid_strategy": "type"},
    )
    secondary = make_django_type(
        "SecondaryHopBook",
        models.Book,
        ("id",),
        meta_extra={"primary": False, "globalid_strategy": "type", "filterset_class": child},
    )
    root = make_django_type(
        f"SecondaryHop{model.__name__}",
        model,
        ("id",),
        meta_extra={"filterset_class": filterset, "connection": {"total_count": True}},
    )
    book = rows.books["bk1"]
    return _Reentry(
        filterset,
        root,
        (primary, secondary),
        ("leaf", "exact"),
        ("leaf", "exact"),
        "leaf",
        _gid("SecondaryHopBook", book),
        _pks(rows.loans["l1"], rows.loans["l2"])
        if model is models.Loan
        else _pks(rows.shelves["s1"]),
        _gid("SecondaryHopBookPrimary", book),
        _mismatch("SecondaryHopBook", "SecondaryHopBookPrimary", listed=False),
        listed=False,
    )


@pytest.mark.django_db
@pytest.mark.parametrize("driver", ["live", "apply-sync", "form"])
@pytest.mark.parametrize("shape", ["reverse-foreign-key", "forward"])
def test_a_leaf_past_a_hop_into_a_secondary_wired_set_decodes_against_that_secondary(
    shape: str,
    driver: str,
) -> None:
    """The secondary the hop's set is bound to names the leaf's row; the primary's id is refused.

    Only a hop into a set no type wires reads the leaf as the type registered for the
    relation's target.
    """
    world = _secondary_hop_leaf(_library(), shape)

    assert _reentry_answer(world, world.accepted, driver) == world.expected
    assert _reentry_answer(world, world.refused, driver) == world.refusal


def _untyped_walk(rows: _Library, shape: str) -> _Reentry:
    """A to-many GlobalID key walking a declared hop into a model no type exposes.

    ``shelves__books`` on ``Branch`` past its declared ``shelves`` (no ``Book`` type), or
    ``books__loans`` on ``Genre`` past its declared ``books`` (no ``Loan`` type): no type
    names the key's rows, so any type name is accepted and the node id compared alone.
    """
    if shape == "reverse-foreign-key":
        root_model, hop_model, hop, key = models.Branch, models.Shelf, "shelves", "shelves__books"
        named, expected = rows.books["bk1"], _pks(rows.branches["b1"])
    else:
        root_model, hop_model, hop, key = models.Genre, models.Book, "books", "books__loans"
        named, expected = rows.loans["l1"], _pks(rows.genres["g1"])
    hop_set = type(
        "UntypedHopFilter",
        (FilterSet,),
        {"Meta": type("Meta", (), {"model": hop_model, "fields": []})},
    )
    filterset = type(
        "UntypedWalkFilter",
        (FilterSet,),
        {
            hop: RelatedFilter(hop_set, field_name=hop),
            "leaf": GlobalIDFilter(field_name=key),
            "Meta": type("Meta", (), {"model": root_model, "fields": []}),
        },
    )
    root = make_django_type(
        "UntypedWalkRoot",
        root_model,
        ("id",),
        meta_extra={"filterset_class": filterset, "connection": {"total_count": True}},
    )
    return _Reentry(
        filterset,
        root,
        (make_django_type("UntypedWalkHop", hop_model, ("id",)),),
        ("leaf", "exact"),
        ("leaf", "exact"),
        "leaf",
        _gid("Unregistered", named),
        expected,
        listed=False,
    )


@pytest.mark.django_db
@pytest.mark.parametrize("driver", ["live", "apply-sync", "form"])
@pytest.mark.parametrize("shape", ["reverse-foreign-key", "forward-then-reverse"])
def test_a_walked_to_many_key_into_a_model_no_type_exposes_compares_the_node_id_alone(
    shape: str,
    driver: str,
) -> None:
    """No type answers for the key's target, so neither of its decodes checks a type name."""
    world = _untyped_walk(_library(), shape)

    assert _reentry_answer(world, world.accepted, driver) == world.expected


class _AliasShape(NamedTuple):
    """A ``FilteredRelation`` alias of the rows a GlobalID filter runs over, and its relation.

    ``alias`` joins ``relation`` (its twin, the same Python path over the model's own
    relations) from ``model``'s rows into ``target``'s; ``add`` adds it to a queryset.
    ``own`` and ``hidden`` name the target rows a request sends by ``_library`` name.
    """

    model: type[Model]
    relation: str
    alias: str
    target: type[Model]
    add: Callable[[QuerySet[Model]], QuerySet[Model]]
    own: str
    hidden: str


def _vshelf(rows: QuerySet[Model]) -> QuerySet[Model]:
    return rows.alias(vshelf=FilteredRelation("shelf"))


def _vbooks(rows: QuerySet[Model]) -> QuerySet[Model]:
    return rows.alias(vbooks=FilteredRelation("books"))


def _vgenres(rows: QuerySet[Model]) -> QuerySet[Model]:
    return rows.alias(vgenres=FilteredRelation("genres"))


def _vbranch(rows: QuerySet[Model]) -> QuerySet[Model]:
    return rows.alias(vshelf=FilteredRelation("shelf"), vbranch=FilteredRelation("vshelf__branch"))


def _vshelf_past_s1(rows: QuerySet[Model]) -> QuerySet[Model]:
    return rows.alias(vshelf=FilteredRelation("shelf", condition=~Q(shelf__code="s1")))


def _vbooks_past_bk1(rows: QuerySet[Model]) -> QuerySet[Model]:
    return rows.alias(vbooks=FilteredRelation("books", condition=~Q(books__title="bk1")))


def _vgenres_past_first_genre(rows: QuerySet[Model]) -> QuerySet[Model]:
    return rows.alias(vgenres=FilteredRelation("genres", condition=~Q(genres__name="g1")))


def _vbranch_past_s1(rows: QuerySet[Model]) -> QuerySet[Model]:
    return rows.alias(
        vshelf=FilteredRelation("shelf", condition=~Q(shelf__code="s1")),
        vbranch=FilteredRelation("vshelf__branch"),
    )


_ALIAS_SHAPES: dict[str, _AliasShape] = {
    "forward": _AliasShape(
        models.Book,
        "shelf",
        "vshelf",
        models.Shelf,
        _vshelf,
        "s1",
        "s2",
    ),
    "reverse": _AliasShape(
        models.Shelf,
        "books",
        "vbooks",
        models.Book,
        _vbooks,
        "bk1",
        "bk3",
    ),
    "many-to-many": _AliasShape(
        models.Book,
        "genres",
        "vgenres",
        models.Genre,
        _vgenres,
        "g1",
        "g2",
    ),
    "alias-over-alias": _AliasShape(
        models.Book,
        "shelf__branch",
        "vbranch",
        models.Branch,
        _vbranch,
        "b1",
        "b2",
    ),
}


def _named_row(rows: _Library, name: str) -> Model:
    """The ``_library`` row named ``name``, whichever table holds it."""
    tables: tuple[Mapping[str, Model], ...] = (
        rows.branches,
        rows.shelves,
        rows.genres,
        rows.books,
    )
    return next(table[name] for table in tables if name in table)


def _joined_pks(shape: _AliasShape, target: Model) -> list[int]:
    """The rows of ``shape.model`` whose ``relation`` reaches ``target``, as Django joins it."""
    joined = shape.model._default_manager.filter(**{shape.relation: saved_pk(target)})
    return sorted({saved_pk(row) for row in joined})


def _gid_leaf(field_name: str, *, listed: bool) -> Filter:
    """A ``GlobalIDFilter`` over ``field_name``, or its multiple-choice ``in`` sibling."""
    if listed:
        return GlobalIDMultipleChoiceFilter(field_name=field_name, lookup_expr="in")
    return GlobalIDFilter(field_name=field_name)


def _aliasing(
    add: Callable[[QuerySet[Model]], QuerySet[Model]],
) -> "classmethod[DjangoType, ..., QuerySet[Model]]":
    """A ``get_queryset`` hook adding ``add``'s ``FilteredRelation`` alias to the type's rows."""

    def get_queryset(
        _cls: type[DjangoType],
        queryset: QuerySet[Model],
        _info: object,
        **_kwargs: object,
    ) -> QuerySet[Model]:
        return add(queryset)

    return classmethod(get_queryset)


def _alias_target(
    model: type[Model],
    strategy: object = "model",
    *,
    hidden: Model | None = None,
    node: bool = True,
    namespace: Mapping[str, object] | None = None,
    fields: tuple[str, ...] = ("id",),
) -> type[DjangoType]:
    """``AliasTarget``, the primary over ``model`` the alias and its twin decode against.

    ``strategy`` is its ``globalid_strategy`` (``None`` for none); with ``hidden`` its
    ``get_queryset`` hides that row.
    """
    meta: dict[str, object] = {"primary": True}
    if strategy is not None:
        meta["globalid_strategy"] = strategy
    extra: dict[str, object] = dict(namespace or {})
    if hidden is not None:
        extra["get_queryset"] = _hiding(saved_pk(hidden))
    return make_django_type(
        "AliasTarget",
        model,
        fields,
        node=node,
        meta_extra=meta,
        namespace_extra=extra,
    )


#: Where a world's alias is added: on the queryset handed to the set, by the rows type's
#: ``get_queryset``, or by the set's own ``filter_queryset`` override.
_HANDED = "handed"
_TYPE_HOOK = "get_queryset"
_FILTER_QUERYSET = "filter_queryset"


@dataclass(frozen=True)
class _AliasWorld:
    """A schema answering every driver through one set, its alias added where ``placement`` says.

    With ``served`` the rows type serves the set as a filtered connection.
    """

    schema: DjangoSchema
    filterset: type[FilterSet]
    served: bool


def _alias_world(
    shape: _AliasShape,
    leaves: Mapping[str, Callable[[], Filter]],
    target_types: Callable[[], tuple[type[DjangoType], ...]],
    *,
    placement: str = _HANDED,
    served: bool = True,
    methods: Mapping[str, object] | None = None,
) -> _AliasWorld:
    """Serve a set declaring ``leaves`` (and ``methods``) over ``shape``'s rows beside ``target_types``.

    The rows type ``AliasRows`` mints ``model`` ids for ``shape.model``; ``applied`` /
    ``appliedAsync`` hand the set its rows through that type's ``get_queryset``, as a
    resolver reading the type's rows does, and ``raw`` answers the keys in the ``.qs`` of a
    set its resolver builds over the same rows and the request's criteria.
    """
    registry.clear()
    namespace: dict[str, object] = {name: leaf() for name, leaf in leaves.items()}
    namespace.update(methods or {})
    namespace["Meta"] = type("Meta", (), {"model": shape.model, "fields": []})
    if placement == _FILTER_QUERYSET:

        def filter_queryset(self: FilterSet, queryset: QuerySet[Model]) -> QuerySet[Model]:
            return FilterSet.filter_queryset(self, shape.add(queryset))

        namespace["filter_queryset"] = filter_queryset
    filterset = type("AliasFilter", (FilterSet,), namespace)
    types = target_types()
    meta: dict[str, object] = {"primary": True, "globalid_strategy": "model"}
    if served:
        meta.update(filterset_class=filterset, connection={"total_count": True})
    root = make_django_type(
        "AliasRows",
        shape.model,
        ("id",),
        meta_extra=meta,
        namespace_extra={"get_queryset": _aliasing(shape.add)}
        if placement == _TYPE_HOOK
        else None,
    )

    def handed() -> QuerySet[Model]:
        rows = shape.model._default_manager.order_by("pk")
        return shape.add(rows) if placement == _HANDED else rows

    def typed_rows(info: object) -> QuerySet[Model]:
        typed: QuerySet[Model] = root.get_queryset(handed(), info)
        return typed

    def _all_rows(_root: object, _info: object) -> QuerySet[Model]:
        return handed()

    def _applied(info: Info[object, object], where: JSON) -> QuerySet[Model]:
        return filterset.apply_sync(where, typed_rows(info), info)

    async def _applied_async(info: Info[object, object], where: JSON) -> list[Model]:
        rows = await filterset.apply_async(where, typed_rows(info), info)
        return await sync_to_async(list)(rows)

    def _raw(info: Info[object, object], where: JSON) -> list[int]:
        return _qs_pks(filterset(data=json_object(where), queryset=typed_rows(info)))

    applied_type = StrawberryList(root)
    if served:

        @strawberry.type
        class ServedQuery:
            raw: list[int] = strawberry.field(resolver=_raw)
            rows = DjangoConnectionField(root, resolver=_all_rows)
            applied: QuerySet[Model] = strawberry.field(
                resolver=_applied,
                graphql_type=applied_type,
            )
            applied_async: list[Model] = strawberry.field(
                resolver=_applied_async,
                graphql_type=applied_type,
            )

        query: type[object] = ServedQuery
    else:

        @strawberry.type
        class UnservedQuery:
            raw: list[int] = strawberry.field(resolver=_raw)
            applied: QuerySet[Model] = strawberry.field(
                resolver=_applied,
                graphql_type=applied_type,
            )
            applied_async: list[Model] = strawberry.field(
                resolver=_applied_async,
                graphql_type=applied_type,
            )

        query = UnservedQuery
    finalize_django_types()
    optimizer = DjangoOptimizerExtension()
    schema = DjangoSchema(query=query, types=types, extensions=[lambda: optimizer])
    return _AliasWorld(schema, filterset, served)


class _Said(NamedTuple):
    """What one request answers: the rows' keys or an error's message, its code, its statements.

    ``statements`` names each library statement's own table, in the order they ran.
    """

    answer: list[int] | str
    code: object
    statements: tuple[str, ...]


def _tables_since(recorded: list[str], before: int) -> tuple[str, ...]:
    """Each statement's own table, of those ``recorded`` gained past its first ``before``."""
    return tuple(statement_table(sql) for sql in recorded[before:])


def _one_on(shape: "_AliasShape") -> tuple[str, ...]:
    """The statements of a request reading ``shape``'s rows once: one on its model's table."""
    return (shape.model._meta.db_table,)


#: Every driver a served world answers through; an unserved world has no connection.
_ALIAS_DRIVERS = (
    "live",
    "apply-sync",
    "apply-async",
    "form",
)


def _alias_said(
    world: _AliasWorld,
    leaf: str,
    value: str | list[str] | None,
    driver: str,
    recorded: list[str],
) -> _Said:
    """What ``driver`` answers for ``value`` sent to ``world``'s ``leaf``.

    A list value (or ``None`` for a listed leaf) is sent to the ``in`` lookup, any other
    to ``exact``; ``recorded`` is the statement recorder the statements are read from.
    """
    listed = isinstance(world.filterset.base_filters[leaf], GlobalIDMultipleChoiceFilter)
    lookup = "in" if listed else "exact"
    before = len(recorded)
    if driver == "live":
        literal = _wire_literal((leaf, lookup), value) if value is not None else None
        literal = literal or f"{{{leaf}: {{{lookup}: null}}}}"
        payload = _post(
            world.schema,
            f"{{ rows(filter: {literal}) {{ edges {{ node {{ id }} }} }} }}",
        )
        path: tuple[str, ...] = ("rows", "edges")
    elif driver == "form":
        payload = _post(
            world.schema,
            "query($where: JSON!) { raw(where: $where) }",
            {"where": {leaf: value}},
        )
        path = ("raw",)
    else:
        where: JSONObject = {leaf: {"in_" if listed else lookup: value}}
        field = "appliedAsync" if driver == "apply-async" else "applied"
        document = f"query($where: JSON!) {{ {field}(where: $where) {{ id }} }}"
        payload = (
            asyncio.run(_async_post(world.schema, document, {"where": where}))
            if driver == "apply-async"
            else _post(world.schema, document, {"where": where})
        )
        path = (field,)
    statements = _tables_since(recorded, before)
    if payload.get("errors"):
        extensions = json_object(payload, "errors", 0).get("extensions")
        return _Said(
            json_str(payload, "errors", 0, "message"),
            json_object(extensions).get("code") if extensions is not None else None,
            statements,
        )
    if driver == "form":
        pks = [json_int(pk) for pk in json_list(payload, "data", *path)]
        return _Said(sorted(pks), None, statements)
    node_ids = [
        json_str(row, "node", "id") if driver == "live" else json_str(row, "id")
        for row in json_list(payload, "data", *path)
    ]
    return _Said(
        sorted(int(relay.GlobalID.from_id(node_id).node_id) for node_id in node_ids),
        None,
        statements,
    )


class _AliasValue(NamedTuple):
    """A value sent to the alias and to its twin, and what both answer for it.

    ``twin_statements``, when given, is the twin's own statements where its route runs
    different statements to the same answer.
    """

    name: str
    value: str | list[str] | None
    expected: _Said
    twin_statements: tuple[str, ...] | None = None


def _sent(type_name: str, row: Model | str, *, listed: bool) -> str | list[str]:
    """``row`` encoded under ``type_name``, in a list where the leaf takes one."""
    global_id = _gid(type_name, row)
    return [global_id] if listed else global_id


def _every_pk(shape: _AliasShape) -> list[int]:
    return sorted(saved_pk(row) for row in shape.model._default_manager.all())


def _assert_alias_answers_as_its_twin(
    world: _AliasWorld,
    values: list[_AliasValue],
    recorded: list[str],
) -> None:
    """Each value answers ``expected`` through the alias leaf and its twin, on every driver.

    Each leaf's answers are one map keyed ``(value, driver)``, so a failure reports every
    cell at once; the twin answers ``expected`` too, at its own statements where given.
    """
    drivers = _ALIAS_DRIVERS if world.served else _ALIAS_DRIVERS[1:]
    cells = [(value, driver) for value in values for driver in drivers]
    said = {
        (value.name, driver): _alias_said(world, "alias", value.value, driver, recorded)
        for value, driver in cells
    }
    twin = {
        (value.name, driver): _alias_said(world, "twin", value.value, driver, recorded)
        for value, driver in cells
    }
    assert said == {(value.name, driver): value.expected for value, driver in cells}, said
    assert twin == {
        (value.name, driver): value.expected
        if value.twin_statements is None
        else value.expected._replace(statements=value.twin_statements)
        for value, driver in cells
    }, twin


def _twin_leaves(
    shape: _AliasShape,
    suffix: str,
    *,
    listed: bool,
) -> dict[str, Callable[[], Filter]]:
    """``alias`` over the alias spelled with ``suffix`` and ``twin`` over its relation."""
    return {
        "alias": functools.partial(_gid_leaf, f"{shape.alias}{suffix}", listed=listed),
        "twin": functools.partial(_gid_leaf, f"{shape.relation}{suffix}", listed=listed),
    }


#: Each leaf spelling: the bare alias, or its target's key past it.
_ALIAS_FORMS = {"bare": "", "id": "__id", "pk": "__pk"}
_ALIAS_WORLDS = [
    *(
        pytest.param(
            shape,
            form,
            scoped,
            listed,
            id=f"{shape}-{form}-{'scoped' if scoped else 'unscoped'}-"
            f"{'multiple' if listed else 'single'}",
        )
        for shape in _ALIAS_SHAPES
        for form in ("bare", "id")
        for scoped in (True, False)
        for listed in (False, True)
    ),
    pytest.param("forward", "pk", False, False, id="forward-pk-unscoped-single"),
    pytest.param("reverse", "pk", False, False, id="reverse-pk-unscoped-single"),
]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "shape_name",
        "form",
        "scoped",
        "listed",
    ),
    _ALIAS_WORLDS,
)
def test_a_global_id_filter_over_a_filtered_relation_alias_answers_as_over_its_relation(
    shape_name: str,
    form: str,
    *,
    scoped: bool,
    listed: bool,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A GlobalID filter starting at an alias decodes against its relation's target type.

    ``vshelf`` (forward), ``vbooks`` (reverse), ``vgenres`` (many-to-many) and ``vbranch``
    (over the ``vshelf`` alias), bare or past to the target's key, answer what the same
    filter over the relation answers, on the connection, ``apply_sync``, ``apply_async``
    and the raw form: the target's own id its rows, a hidden target row's none where its
    type scopes them, an id of another type or the other spelling of the target's own a
    type mismatch before any statement, ``null`` every row and ``[]`` none.
    """
    rows = _library()
    shape = _ALIAS_SHAPES[shape_name]
    strategy = "type" if listed else "model"
    hidden = _named_row(rows, shape.hidden)
    world = _alias_world(
        shape,
        _twin_leaves(shape, _ALIAS_FORMS[form], listed=listed),
        lambda: (_alias_target(shape.target, strategy, hidden=hidden if scoped else None),),
    )
    label = shape.target._meta.label_lower
    accepted, other = ("AliasTarget", label) if strategy == "type" else (label, "AliasTarget")
    wrong = shape.model._meta.label_lower
    own = _named_row(rows, shape.own)
    values = [
        _AliasValue(
            "own",
            _sent(accepted, own, listed=listed),
            _Said(_joined_pks(shape, own), None, _one_on(shape)),
        ),
        _AliasValue(
            "wrong-type",
            _sent(wrong, own, listed=listed),
            _Said(_mismatch(accepted, wrong, listed=listed), None, ()),
        ),
        _AliasValue(
            "other-spelling",
            _sent(other, own, listed=listed),
            _Said(_mismatch(accepted, other, listed=listed), None, ()),
        ),
        _AliasValue("null", None, _Said(_every_pk(shape), None, _one_on(shape))),
    ]
    if scoped:
        values.append(
            _AliasValue(
                "hidden",
                _sent(accepted, hidden, listed=listed),
                _Said([], None, _one_on(shape)),
            ),
        )
    if listed:
        # ``[]`` matches no row: a hop the target type scopes is read first, unless the
        # leaf folds into one forward join; ``shelf__branch`` walks its unscoped ``shelf``
        # hop where ``vbranch`` joins both relations as one alias.
        walks = scoped and (form != "bare" or shape_name in {"reverse", "many-to-many"})
        values.append(
            _AliasValue(
                "empty",
                [],
                _Said([], None, _one_on(shape) if walks else ()),
                _one_on(shape)
                if scoped and form == "bare" and shape_name == "alias-over-alias"
                else None,
            ),
        )

    _assert_alias_answers_as_its_twin(world, values, record_compiled_sql("library_"))


def _alias_answers(
    world: _AliasWorld,
    leaf: str,
    values: Mapping[str, str | list[str]],
    recorded: list[str],
) -> dict[tuple[str, str], _Said]:
    """Every answer ``world``'s ``leaf`` gives each of ``values`` on each of its drivers."""
    drivers = _ALIAS_DRIVERS if world.served else _ALIAS_DRIVERS[1:]
    return {
        (name, driver): _alias_said(world, leaf, value, driver, recorded)
        for name, value in values.items()
        for driver in drivers
    }


_ENCODE_ONLY_WORLDS = [
    pytest.param(shape, form, target, id=f"{shape}-{form}-{target}")
    for shape in ("forward", "reverse")
    for form in ("bare", "id")
    for target in ("callable", "non-relay")
]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("shape_name", "form", "target"), _ENCODE_ONLY_WORLDS)
def test_an_encode_only_or_non_relay_target_through_a_filtered_relation_alias_is_refused_per_request(
    shape_name: str,
    form: str,
    target: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The schema build cannot see the alias: a request refuses its target as the twin's.

    A wired set over the relation itself is refused per request for a non-Relay target; the
    alias builds, and every well-formed id answers ``GLOBALID_UNVALIDATABLE`` before any
    statement, as the twin does (applied unserved, for a ``callable`` target).
    """
    rows = _library()
    shape = _ALIAS_SHAPES[shape_name]
    listed = shape_name == "reverse"
    suffix = _ALIAS_FORMS[form]

    def targets() -> tuple[type[DjangoType], ...]:
        if target == "callable":
            return (_alias_target(shape.target, _encode_by_name),)
        return (_alias_target(shape.target, None, node=False),)

    def leaf(field_name: str) -> dict[str, Callable[[], Filter]]:
        return {"leaf": functools.partial(_gid_leaf, field_name, listed=listed)}

    own = _named_row(rows, shape.own)
    values = {
        name: _sent(type_name, own, listed=listed)
        for name, type_name in (
            ("type-name", "AliasTarget"),
            ("model-label", shape.target._meta.label_lower),
            ("wrong-type", shape.model._meta.label_lower),
        )
    }
    recorded = record_compiled_sql("library_")
    twin = _alias_answers(
        _alias_world(
            shape,
            leaf(f"{shape.relation}{suffix}"),
            targets,
            served=target != "callable",
        ),
        "leaf",
        values,
        recorded,
    )
    said = _alias_answers(
        _alias_world(shape, leaf(f"{shape.alias}{suffix}"), targets),
        "leaf",
        values,
        recorded,
    )

    assert said == {key: twin.get(key, twin[key[0], "apply-sync"]) for key in said}
    assert {
        key: (answer.code, answer.statements) for key, answer in said.items()
    } == dict.fromkeys(said, ("GLOBALID_UNVALIDATABLE", ()))


def _junk_key_refusal(target: type[Model], *, typed: bool) -> tuple[str, str]:
    """A ``target`` id whose node id no key of ``target`` holds, and its coded refusal.

    The refusal names the primary key where a type exposes ``target``, its key otherwise.
    """
    junk = _gid(target._meta.label_lower, "abc")
    key = "primary-key" if typed else "key"
    return junk, (
        f"Invalid GlobalID: {junk!r} carries a node id that is not a valid "
        f"{target.__name__} {key} value."
    )


_PLACED_WORLDS = [
    *(
        pytest.param("forward", placement, form, id=f"forward-{placement}-{form}")
        for placement in (_HANDED, _TYPE_HOOK, _FILTER_QUERYSET)
        for form in ("bare", "id")
    ),
]
_UNTYPED_PLACED_WORLDS = [
    *_PLACED_WORLDS,
    *(
        pytest.param(shape, _FILTER_QUERYSET, form, id=f"{shape}-{_FILTER_QUERYSET}-{form}")
        for shape in ("reverse", "many-to-many")
        for form in ("bare", "id")
    ),
]


class _PlacedWorld(NamedTuple):
    """A world adding the alias at one placement, and the rows its values name."""

    world: _AliasWorld
    shape: _AliasShape
    own: Model


def _placed_world(
    shape_name: str,
    placement: str,
    form: str,
    *,
    typed: bool,
) -> _PlacedWorld:
    """The alias added at ``placement``, its target exposed by a type when ``typed``."""
    rows = _library()
    shape = _ALIAS_SHAPES[shape_name]
    own = _named_row(rows, shape.own)
    hidden = _named_row(rows, shape.hidden)
    world = _alias_world(
        shape,
        _twin_leaves(shape, _ALIAS_FORMS[form], listed=False),
        lambda: (_alias_target(shape.target, hidden=hidden),) if typed else (),
        placement=placement,
    )
    return _PlacedWorld(world, shape, own)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("shape_name", "placement", "form"), _PLACED_WORLDS)
def test_a_global_id_over_an_alias_answers_as_over_its_relation_in_every_placement(
    shape_name: str,
    placement: str,
    form: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """Wherever the alias is added, its key is coerced over the queryset the filter runs on.

    The queryset handed to the set, the rows type's ``get_queryset`` or the set's own
    ``filter_queryset`` override adds ``vshelf``: a node id the target's primary key
    cannot hold is ``GLOBALID_INVALID`` before any statement, as over the relation, and an
    id of another type a type mismatch, a type exposing the target. Where none does, the
    rows are
    ``test_a_global_id_over_an_alias_into_an_untyped_target_compares_the_node_id_alone``.
    """
    placed = _placed_world(shape_name, placement, form, typed=True)
    junk, refusal = _junk_key_refusal(placed.shape.target, typed=True)
    label, wrong = placed.shape.target._meta.label_lower, placed.shape.model._meta.label_lower
    values = [
        _AliasValue("junk-key", junk, _Said(refusal, "GLOBALID_INVALID", ())),
        _AliasValue(
            "wrong-type",
            _gid(wrong, placed.own),
            _Said(_mismatch(label, wrong, listed=False), None, ()),
        ),
    ]

    _assert_alias_answers_as_its_twin(placed.world, values, record_compiled_sql("library_"))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("shape_name", "placement", "form"), _UNTYPED_PLACED_WORLDS)
def test_a_global_id_over_an_alias_into_an_untyped_target_compares_the_node_id_alone(
    shape_name: str,
    placement: str,
    form: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """Where no type exposes the alias's target, the node id alone is compared, in every placement.

    The queryset handed to the set, the rows type's ``get_queryset`` or the set's own
    ``filter_queryset`` override adds ``vshelf`` (``vbooks`` and ``vgenres`` under the
    override): a node id the target's key cannot hold is ``GLOBALID_INVALID`` before any
    statement, as over the relation, and an id of another type keeps the rows its node id
    names.
    """
    placed = _placed_world(shape_name, placement, form, typed=False)
    junk, refusal = _junk_key_refusal(placed.shape.target, typed=False)
    wrong = placed.shape.model._meta.label_lower
    values = [
        _AliasValue("junk-key", junk, _Said(refusal, "GLOBALID_INVALID", ())),
        _AliasValue(
            "wrong-type",
            _gid(wrong, placed.own),
            _Said(_joined_pks(placed.shape, placed.own), None, _one_on(placed.shape)),
        ),
    ]

    _assert_alias_answers_as_its_twin(placed.world, values, record_compiled_sql("library_"))


_ANNOTATED_WORLDS = [
    pytest.param(shape, listed, id=f"{shape}-{'multiple' if listed else 'single'}")
    for shape in _ALIAS_SHAPES
    for listed in (False, True)
]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("shape_name", "listed"), _ANNOTATED_WORLDS)
def test_an_annotation_held_id_through_a_filtered_relation_alias_compares_on_the_visible_target_rows(
    shape_name: str,
    *,
    listed: bool,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """An id only the target type's ``get_queryset`` annotation holds is compared on its rows.

    The bare alias names a row by its ``node_key`` (``k<pk>``) as its relation does: the
    target's own id answers its rows in one statement, an id of another type is a type
    mismatch before any, and ``[]`` reads the visible target rows once and answers none.
    """
    rows = _library()
    shape = _ALIAS_SHAPES[shape_name]
    world = _alias_world(
        shape,
        _twin_leaves(shape, "", listed=listed),
        lambda: (
            _alias_target(
                shape.target,
                namespace={
                    "__annotations__": {"node_key": relay.NodeID[str]},
                    "get_queryset": _keyed(),
                },
            ),
        ),
    )
    own = _named_row(rows, shape.own)
    handle = f"{_KEY_PREFIX}{saved_pk(own)}"
    label, wrong = shape.target._meta.label_lower, shape.model._meta.label_lower
    values = [
        _AliasValue(
            "own",
            _sent(label, handle, listed=listed),
            _Said(_joined_pks(shape, own), None, _one_on(shape)),
        ),
        _AliasValue(
            "wrong-type",
            _sent(wrong, handle, listed=listed),
            _Said(_mismatch(label, wrong, listed=listed), None, ()),
        ),
    ]
    if listed:
        values.append(_AliasValue("empty", [], _Said([], None, _one_on(shape))))

    _assert_alias_answers_as_its_twin(world, values, record_compiled_sql("library_"))


#: Aliases whose condition leaves out the row a request names (``s1`` for ``vshelf``,
#: ``bk1`` for ``vbooks``, ``g1`` for ``vgenres``; ``vbranch`` reaches ``b1`` only through
#: ``vshelf``), beside the column the target's ``NodeID`` reads. A to-many alias's target
#: type scopes its rows, so the request walks it to the target rows.
_CONDITIONED_SHAPES: dict[str, tuple[_AliasShape, str]] = {
    "forward": (_ALIAS_SHAPES["forward"]._replace(add=_vshelf_past_s1), "code"),
    "reverse": (_ALIAS_SHAPES["reverse"]._replace(add=_vbooks_past_bk1), "title"),
    "many-to-many": (
        _ALIAS_SHAPES["many-to-many"]._replace(add=_vgenres_past_first_genre),
        "name",
    ),
    "alias-over-alias": (_ALIAS_SHAPES["alias-over-alias"]._replace(add=_vbranch_past_s1), "name"),
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("driver", _ALIAS_DRIVERS)
@pytest.mark.parametrize("form", ["bare", "id", "pk"])
@pytest.mark.parametrize("shape_name", sorted(_CONDITIONED_SHAPES))
def test_a_global_id_over_a_conditioned_alias_compares_its_id_column_through_the_alias(
    shape_name: str,
    form: str,
    driver: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A ``NodeID`` column is compared past the alias, under the alias's own condition.

    ``vshelf`` joins no shelf ``s1``: the id naming ``s1`` (or ``b1``, reached through
    ``s1`` and ``s2``, ``bk1`` through ``vbooks``, ``g1`` through ``vgenres``) answers
    what Django's own ``vshelf__code`` / ``vbranch__name`` / ``vbooks__title`` /
    ``vgenres__name`` answers, never the relation's rows the condition leaves out, bare
    or past the key, a to-many alias walked to its scoped target rows included.
    """
    rows = _library()
    shape, column = _CONDITIONED_SHAPES[shape_name]
    to_many = shape_name in {"reverse", "many-to-many"}
    world = _alias_world(
        shape,
        _twin_leaves(shape, _ALIAS_FORMS[form], listed=False),
        lambda: (
            _alias_target(
                shape.target,
                hidden=_named_row(rows, shape.hidden) if to_many else None,
                namespace={"__annotations__": {column: relay.NodeID[str]}},
                fields=("id", column),
            ),
        ),
    )
    recorded = record_compiled_sql("library_")
    # ``_library`` names each row by the column its target's ``NodeID`` reads.
    node_id = shape.own
    every = shape.model._default_manager.all()
    expected = sorted(
        saved_pk(row) for row in shape.add(every).filter(**{f"{shape.alias}__{column}": node_id})
    )
    over_relation = sorted(
        saved_pk(row) for row in every.filter(**{f"{shape.relation}__{column}": node_id})
    )
    assert expected != over_relation
    value = _gid(shape.target._meta.label_lower, node_id)

    said = _alias_said(world, "alias", value, driver, recorded)
    assert said == (expected, None, _one_on(shape)), said
    twin = _alias_said(world, "twin", value, driver, recorded)
    assert twin == (over_relation, None, _one_on(shape)), twin


class _NodeIdGlobalIDFilter(GlobalIDFilter):
    """A consumer ``filter`` override comparing the node id it decodes itself."""

    @override
    def filter(self, qs: QuerySet[_M], value: object) -> QuerySet[_M]:
        if value is None:
            return qs
        return qs.filter(**{str(self.field_name): _node_id_of(value)})


def _node_id_of(value: object) -> str:
    """The node id a GlobalID value names, decoded by consumer code."""
    global_id = value if isinstance(value, relay.GlobalID) else relay.GlobalID.from_id(str(value))
    return global_id.node_id


def _by_node(
    _set: FilterSet,
    queryset: QuerySet[Model],
    name: str,
    value: object,
) -> QuerySet[Model]:
    """A consumer ``method``: the node id the GlobalID names, compared on ``name``."""
    return queryset.filter(**{name: _node_id_of(value)})


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("decoder", ["method", "filter-override"])
@pytest.mark.parametrize("shape_name", ["forward", "reverse"])
def test_a_consumer_decoder_over_a_filtered_relation_alias_reads_its_own_value(
    shape_name: str,
    decoder: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A ``method`` or a ``filter`` override decodes the value itself, over the alias as not.

    Neither checks a type name: an id of another type naming the target's key answers
    the rows reaching that row, as over the relation, in one statement.
    """
    rows = _library()
    shape = _ALIAS_SHAPES[shape_name]

    def leaf(field_name: str) -> Callable[[], Filter]:
        if decoder == "method":
            return functools.partial(GlobalIDFilter, field_name=field_name, method="by_node")
        return functools.partial(_NodeIdGlobalIDFilter, field_name=field_name)

    world = _alias_world(
        shape,
        {"alias": leaf(shape.alias), "twin": leaf(shape.relation)},
        lambda: (_alias_target(shape.target, hidden=_named_row(rows, shape.hidden)),),
        methods={"by_node": _by_node},
    )
    own = _named_row(rows, shape.own)
    values = [
        _AliasValue(
            name,
            _gid(type_name, own),
            _Said(_joined_pks(shape, own), None, _one_on(shape)),
        )
        for name, type_name in (
            ("own", shape.target._meta.label_lower),
            ("wrong-type", shape.model._meta.label_lower),
        )
    ]

    _assert_alias_answers_as_its_twin(world, values, record_compiled_sql("library_"))


def _branch_slot_from_name(_type_cls: object, _model: object, root: models.Branch) -> str:
    """A ``callable`` encoder whose type-name slot reads a non-key column of the row."""
    return f"branch_{root.name}"


def _named_branch_typename(_cls: type[DjangoType], root: models.Branch, _info: object) -> str:
    """A consumer ``resolve_typename`` (strategy ``custom``) reading a non-key column."""
    return f"branch_{root.name}"


def _branch_id_from_name(_cls: type[DjangoType], root: models.Branch, *, info: object) -> str:
    """A consumer ``resolve_id`` reading a non-key column."""
    del info
    return f"branch_{root.name}"


def _branch_rows_with_name(
    _cls: type[DjangoType],
    queryset: QuerySet[models.Branch],
    _info: object,
) -> QuerySet[models.Branch]:
    """A ``get_queryset`` hook projecting ``name``, the column the branch id code reads."""
    return queryset.only("name")


def _shelf_rows_with_branch_name(
    _cls: type[DjangoType],
    queryset: QuerySet[models.Shelf],
    _info: object,
) -> QuerySet[models.Shelf]:
    """A source-side ``get_queryset`` hook projecting ``branch__name`` across the relation."""
    return queryset.only("branch__name")


class _PrimaryBranch(NamedTuple):
    """The primary branch type a relation published as a secondary one is not sent as."""

    fields: tuple[str, ...] = ("id", "name")
    node: bool = True
    namespace: Mapping[str, object] = {}


_PRIMARY_BRANCHES = {
    "primary-resolve-id": _PrimaryBranch(
        namespace={"resolve_id": classmethod(_branch_id_from_name)},
    ),
    "primary-resolve-id-key-left-out": _PrimaryBranch(
        fields=("name",),
        namespace={"resolve_id": classmethod(_branch_id_from_name)},
    ),
    "primary-node-id": _PrimaryBranch(
        namespace={"__annotations__": {"name": relay.NodeID[str]}},
    ),
    "primary-no-relay": _PrimaryBranch(fields=("name",), node=False),
}


def _shelf_branch_schema(shape: str, *, optimized: bool, lever: str = "") -> DjangoSchema:
    """Shelves whose ``branch`` targets a Relay type the ``shape`` strategy names.

    ``resolve-id`` gives the branch type a consumer ``resolve_id`` instead of a strategy,
    ``node-id`` a ``relay.NodeID`` on ``name``. A shape of ``_PRIMARY_BRANCHES`` leaves it
    plain, a secondary beside that primary branch type. ``lever`` names the projection carrying
    ``name``: ``target-hook`` a branch-type ``get_queryset`` projecting it, ``source-hook``
    a shelf-type ``get_queryset`` projecting ``branch__name``, ``resolver`` the ``shelves``
    resolver's queryset projecting ``branch__name``. ``shelves`` and ``branches`` are
    hand-written list roots; ``shelfConnection`` and ``branchConnection`` are the
    package's connection roots, which run each type's ``get_queryset``.
    """
    registry.clear()
    meta: dict[str, object] = {}
    namespace: dict[str, object] = {}
    shelf_namespace: dict[str, object] = {}
    if lever == "target-hook":
        namespace["get_queryset"] = classmethod(_branch_rows_with_name)
    if lever == "source-hook":
        shelf_namespace["get_queryset"] = classmethod(_shelf_rows_with_branch_name)
    if shape == "custom":
        namespace["resolve_typename"] = classmethod(_named_branch_typename)
    elif shape == "resolve-id":
        namespace["resolve_id"] = classmethod(_branch_id_from_name)
    elif shape == "node-id":
        namespace["__annotations__"] = {"name": relay.NodeID[str]}
    elif shape in _PRIMARY_BRANCHES:
        primary = _PRIMARY_BRANCHES[shape]
        meta.update(primary=False, globalid_strategy="type")
        _ = make_django_type(
            "PrimaryBranch",
            models.Branch,
            primary.fields,
            node=primary.node,
            meta_extra={"primary": True},
            namespace_extra=primary.namespace,
        )
    else:
        meta["globalid_strategy"] = _branch_slot_from_name if shape == "callable" else shape
    branch_type = make_django_type(
        "SlotBranchNode",
        models.Branch,
        ("id", "name"),
        meta_extra=meta,
        namespace_extra=namespace,
    )
    if shape in _PRIMARY_BRANCHES:
        shelf_namespace["__annotations__"] = {"branch": branch_type}
    shelf_type = make_django_type(
        "SlotShelf",
        models.Shelf,
        ("id", "branch"),
        namespace_extra=shelf_namespace,
    )

    @strawberry.type
    class Query:
        def _shelves(self) -> QuerySet[models.Shelf]:
            rows = models.Shelf.objects.order_by("pk")
            return rows.only("branch__name") if lever == "resolver" else rows

        def _branches(self) -> QuerySet[models.Branch]:
            return models.Branch.objects.order_by("pk")

        shelves: QuerySet[models.Shelf] = strawberry.field(
            resolver=_shelves,
            graphql_type=StrawberryList(shelf_type),
        )
        branches: QuerySet[models.Branch] = strawberry.field(
            resolver=_branches,
            graphql_type=StrawberryList(branch_type),
        )
        shelf_connection = DjangoConnectionField(shelf_type)
        branch_connection = DjangoConnectionField(branch_type)

    finalize_django_types()
    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: optimizer] if optimized else [],
    )


def _a_shelf_per_branch() -> None:
    """Seed the two ``_branches`` and one shelf on each."""
    _branches()
    for branch in models.Branch.objects.order_by("pk"):
        models.Shelf.objects.create(code=f"{branch.name}-1", branch=branch)


def _branch_ids(schema: DjangoSchema, selection: str) -> tuple[list[str], list[str]]:
    """The ``shelves { branch { id } }`` ids and the SQL the request ran."""
    with CaptureQueriesContext(connection) as captured:
        payload = _post(schema, f"{{ shelves {{ branch {{ {selection} }} }} }}")
    assert "errors" not in payload, payload
    shelves = json_list(json_object(payload, "data"), "shelves")
    ids = [json_str(row, "branch", "id") for row in shelves]
    return ids, [query["sql"] for query in captured.captured_queries]


def _id_only_branch_ids(shape: str) -> tuple[list[str], list[str]]:
    """Seed a shelf per branch; return the id-only ``branch { id }`` ids and their SQL.

    The ids are first checked against ``branch { id name }`` and the unoptimized schema.
    """
    _a_shelf_per_branch()
    optimized = _shelf_branch_schema(shape, optimized=True)
    id_only, statements = _branch_ids(optimized, "id")
    joined, _ = _branch_ids(optimized, "id name")
    unoptimized, _ = _branch_ids(_shelf_branch_schema(shape, optimized=False), "id")
    assert id_only == joined == unoptimized
    return id_only, statements


@pytest.mark.django_db
@pytest.mark.parametrize("shape", ["callable", "custom"])
def test_an_id_only_relation_answers_the_id_the_joined_row_answers(shape: str) -> None:
    """A type-name slot consumer code computes keeps the join an id-only selection would elide.

    A ``callable`` ``Meta.globalid_strategy`` and a ``resolve_typename`` override read the
    branch ``name``, which the key-only row FK-id elision builds does not carry, so
    ``branch { id }`` joins ``library_branch`` into the one shelf statement and answers the
    id ``branch { id name }`` and the unoptimized schema answer.
    """
    id_only, sql = _id_only_branch_ids(shape)

    slots = [relay.GlobalID.from_id(value).type_name for value in id_only]
    assert slots == ["branch_Target", "branch_Sibling"]
    assert table_reads(sql, "library_shelf") == {"library_shelf": 1}, sql
    [shelf_sql] = [statement for statement in sql if statement_table(statement) == "library_shelf"]
    assert '"library_branch"' in shelf_sql, sql


@pytest.mark.django_db
def test_the_model_strategy_elides_an_id_only_relation_in_one_statement() -> None:
    """The ``model`` strategy reads no branch column, so ``branch { id }`` is FK-id elided.

    One shelf statement answers the id ``branch { id name }`` and the unoptimized schema
    answer, and no statement names ``library_branch``.
    """
    id_only, sql = _id_only_branch_ids("model")

    slots = [relay.GlobalID.from_id(value).type_name for value in id_only]
    assert slots == ["library.branch", "library.branch"]
    assert table_reads(sql, "library_shelf") == {"library_shelf": 1}, sql
    assert tables_named(sql, "library_branch") == [], sql


@pytest.mark.django_db
@pytest.mark.parametrize("primary", _PRIMARY_BRANCHES)
def test_an_id_only_relation_sent_as_a_secondary_type_asks_that_type(primary: str) -> None:
    """The secondary type's id reads the branch key, so the primary's id decides nothing.

    One shelf statement answers ``branch { id }`` with the ids ``branch { id name }`` and the
    unoptimized schema answer, and no statement names ``library_branch``.
    """
    id_only, sql = _id_only_branch_ids(primary)

    sent = [relay.GlobalID.from_id(value) for value in id_only]
    assert [(gid.type_name, gid.node_id) for gid in sent] == [
        ("SlotBranchNode", str(branch.pk)) for branch in models.Branch.objects.order_by("pk")
    ]
    assert table_reads(sql, "library_shelf") == {"library_shelf": 1}, sql
    assert tables_named(sql, "library_branch") == [], sql


class _BothViews(NamedTuple):
    """One document's payload and recorded ``library_`` statements on each view."""

    sync: JSONObject
    sync_sql: list[str]
    async_: JSONObject
    async_sql: list[str]


def _on_both_views(schema: DjangoSchema, document: str, recorded: list[str]) -> _BothViews:
    """Post ``document`` to the sync, then the async view, splitting what ``recorded`` saw."""
    del recorded[:]
    sync = _post(schema, document)
    sync_sql = list(recorded)
    del recorded[:]
    async_ = asyncio.run(_async_post(schema, document, {}))
    return _BothViews(sync, sync_sql, async_, list(recorded))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("shape", ["callable", "custom", "resolve-id"])
def test_a_column_id_code_reads_loads_per_row_unless_a_hook_projection_names_it(
    shape: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The projection is planned from the selection, never from the columns id code reads.

    The branch id code reads ``name``, which ``branch { id }`` does not select: the join an
    id-only relation keeps is projected to the key, so each branch loads ``name`` on first read,
    one statement per shelf, and on the async view the first such load inside the event loop
    fails the request. A ``get_queryset`` on the branch type projecting ``name`` is widened to
    the selection and serves the branches by one ``Prefetch`` in place of the join, so both
    views load ``name`` in one branch statement and answer the unoptimized schema's ids.
    """
    _a_shelf_per_branch()
    document = "{ shelves { branch { id } } }"
    expected = _post(_shelf_branch_schema(shape, optimized=False), document)
    recorded = record_compiled_sql("library_")

    plain = _on_both_views(_shelf_branch_schema(shape, optimized=True), document, recorded)
    projected = _on_both_views(
        _shelf_branch_schema(shape, optimized=True, lever="target-hook"),
        document,
        recorded,
    )

    assert "errors" not in expected, expected
    assert plain.sync == expected
    assert statement_counts(plain.sync_sql) == {
        "library_shelf": 1,
        "library_branch": 2,
    }, plain.sync_sql
    assert plain.async_["data"] is None, plain.async_
    assert json_list(plain.async_, "errors"), plain.async_
    assert statement_counts(plain.async_sql) == {
        "library_shelf": 1,
        "library_branch": 1,
    }, plain.async_sql
    assert projected.sync == projected.async_ == expected
    assert statement_counts(projected.sync_sql) == {
        "library_shelf": 1,
        "library_branch": 1,
    }, projected.sync_sql
    assert statement_counts(projected.async_sql) == {
        "library_shelf": 1,
        "library_branch": 1,
    }, projected.async_sql
    [shelf_sql] = [sql for sql in projected.sync_sql if statement_table(sql) == "library_shelf"]
    [branch_sql] = [sql for sql in projected.sync_sql if statement_table(sql) == "library_branch"]
    assert '"library_branch"' not in shelf_sql, projected.sync_sql
    assert '"library_branch"."name"' in branch_sql, projected.sync_sql


_SOURCE_PROJECTIONS = [
    pytest.param("resolver", "{ shelves { branch { id } } }", id="resolver-list-root"),
    pytest.param(
        "source-hook",
        "{ shelfConnection { edges { node { branch { id } } } } }",
        id="source-hook-connection-root",
    ),
]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("lever", "document"), _SOURCE_PROJECTIONS)
@pytest.mark.parametrize("shape", ["callable", "custom", "resolve-id"])
def test_a_source_projection_naming_the_id_column_keeps_the_join_in_one_statement(
    shape: str,
    lever: str,
    document: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A source-side ``.only("branch__name")`` carries the column id code reads in the join.

    The resolver's queryset (a hand-written root) or the shelf type's ``get_queryset`` (a
    connection root) projects ``branch__name``, which the optimizer widens to the selection,
    so the kept join loads ``name`` with the shelf row: one shelf statement, no
    ``library_branch`` statement of its own, on both views, each answering the
    unoptimized schema's ids.
    """
    _a_shelf_per_branch()
    expected = _post(_shelf_branch_schema(shape, optimized=False), document)
    schema = _shelf_branch_schema(shape, optimized=True, lever=lever)

    views = _on_both_views(schema, document, record_compiled_sql("library_"))

    assert "errors" not in expected, expected
    assert views.sync == views.async_ == expected
    assert statement_counts(views.sync_sql) == {"library_shelf": 1}, views.sync_sql
    assert statement_counts(views.async_sql) == {"library_shelf": 1}, views.async_sql
    assert '"library_branch"."name"' in views.sync_sql[0], views.sync_sql
    assert '"library_branch"."name"' in views.async_sql[0], views.async_sql


_NODE_ID_SHAPES = [
    pytest.param("{ shelves { branch { id } } }", "library_shelf", id="forward-join"),
    pytest.param("{ branches { id } }", "library_branch", id="list-root"),
    pytest.param(
        "{ branchConnection { edges { node { id } } } }",
        "library_branch",
        id="connection-root",
    ),
]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("document", "table"), _NODE_ID_SHAPES)
def test_a_node_id_on_the_one_column_the_id_reads_is_projected_on_every_path(
    document: str,
    table: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """A ``relay.NodeID`` on ``name`` puts the column the id reads into the projection.

    No consumer code computes the id, so the walker projects the ``NodeID`` column on the
    joined row, the hand-written list root and the connection root alike: one statement
    carrying ``name`` on both views, each answering the unoptimized schema's ids.
    """
    _a_shelf_per_branch()
    expected = _post(_shelf_branch_schema("node-id", optimized=False), document)
    schema = _shelf_branch_schema("node-id", optimized=True)

    views = _on_both_views(schema, document, record_compiled_sql("library_"))

    assert "errors" not in expected, expected
    assert views.sync == views.async_ == expected
    assert statement_counts(views.sync_sql) == {table: 1}, views.sync_sql
    assert statement_counts(views.async_sql) == {table: 1}, views.async_sql
    assert '"library_branch"."name"' in views.sync_sql[0], views.sync_sql
    assert '"library_branch"."name"' in views.async_sql[0], views.async_sql


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("shape", ["callable", "custom", "resolve-id"])
def test_a_target_hook_projection_reaches_the_connection_root_but_not_a_hand_written_root(
    shape: str,
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """The branch type's ``get_queryset`` projecting ``name`` runs only where the package reads.

    ``branchConnection`` runs the hook, so one branch statement carries ``name`` on both
    views. The hand-written ``branches`` resolver never calls it: the page is projected to
    the key, each branch loads ``name`` on first read (one statement per branch on the sync
    view), and the async view's first such load fails the request.
    """
    _branches()
    connection_document = "{ branchConnection { edges { node { id } } } }"
    list_document = "{ branches { id } }"
    plain = _shelf_branch_schema(shape, optimized=False)
    expected_page = _post(plain, connection_document)
    expected_list = _post(plain, list_document)
    schema = _shelf_branch_schema(shape, optimized=True, lever="target-hook")
    recorded = record_compiled_sql("library_")

    page = _on_both_views(schema, connection_document, recorded)
    listed = _on_both_views(schema, list_document, recorded)

    assert "errors" not in expected_page, expected_page
    assert page.sync == page.async_ == expected_page
    assert statement_counts(page.sync_sql) == {"library_branch": 1}, page.sync_sql
    assert statement_counts(page.async_sql) == {"library_branch": 1}, page.async_sql
    assert '"library_branch"."name"' in page.sync_sql[0], page.sync_sql
    assert '"library_branch"."name"' in page.async_sql[0], page.async_sql
    assert "errors" not in expected_list, expected_list
    assert listed.sync == expected_list
    assert statement_counts(listed.sync_sql) == {"library_branch": 3}, listed.sync_sql
    assert '"library_branch"."name"' not in listed.sync_sql[0], listed.sync_sql
    assert listed.async_["data"] is None, listed.async_
    assert json_list(listed.async_, "errors"), listed.async_
    assert statement_counts(listed.async_sql) == {"library_branch": 2}, listed.async_sql
