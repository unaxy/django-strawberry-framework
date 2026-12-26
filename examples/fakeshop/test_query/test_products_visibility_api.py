"""Live GraphQL proof that generated relations enforce target visibility themselves.

Which half of the framework enforces it depends on whether the optimizer PLANNED
the relation - which is NOT the same question as whether the optimizer ran, nor
as whether it armed strictness. Unplanned - no optimizer mounted, a
consumer-populated prefetch cache, a selection the walker declined, a root handed
back as a plain list under armed ``strictness`` - and the generated resolver
applies the hook per parent. Planned, and the resolver stands down
(``django_strawberry_framework/types/resolvers.py::_optimizer_scoped_relation``)
because the plan already applied it to the child queryset, which makes the plan
the sole authority for those rows. Both halves are covered here, each against the
staff branch that must NOT be scoped. An unplanned relation on the sync view refuses
an ``async def`` target hook with the relation resolver's own recourse.

Authority over WHICH ROWS is not authority over WHICH CONNECTION: the last two
rows pin the planned child's hook to the connection the walker seeded it on, so a
hook that pins an alias of its own fails the relation closed while a hook that only
narrows still serves its scoped page. A list-returning root with the optimizer
installed still pays ``1 + N`` for a nested connection.

The last rows run synchronous hooks that read the database on the async package
view, where they run in a worker thread rather than on the event loop: the shipped
products hooks (``user.has_perm`` for every non-staff session) under each non-staff
seeded user, and a planned child hook (an ``.exists()``) that runs while a cold plan
is built, under a list root and a connection root. Each answers the sync view's
verdict.
"""

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Literal, TypeAlias

import pytest
import strawberry
from apps.library.models import Genre, MembershipCard, Patron, PatronProfile
from apps.products import schema as products_schema
from apps.products import services
from apps.products.models import Category, Item
from asgiref.sync import sync_to_async
from config import schema as config_schema
from django.contrib.auth import get_user_model
from django.db import connection
from django.db.models import Prefetch, QuerySet
from django.test import AsyncClient, Client
from django.test.utils import CaptureQueriesContext
from graphql_client import (
    JSONObject,
    SchemaMount,
    assert_graphql_success,
    captured_sql,
    completed_selects,
    graphql_payload,
    json_at,
    json_list,
    json_object,
    json_str,
    post_graphql,
    read_attr,
    response_json,
    saved_pk,
    table_reads,
)
from strategy_schemas import make_django_type
from strawberry import relay
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoListField,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.optimizer import DjangoOptimizerExtension
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils._narrowing import instance_state

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedASGIResponse

_ItemGetQueryset: TypeAlias = Callable[
    [type[DjangoType], QuerySet[Item], strawberry.Info[object, object]],
    QuerySet[Item],
]


_MOUNT = SchemaMount(__name__, "graphql/", async_route="graphql-async/")
urlpatterns = _MOUNT.urlpatterns


@pytest.mark.django_db
def test_unoptimized_relation_hides_private_child_over_http() -> None:
    services.seed_data(1)
    category = Category.objects.first()
    assert category is not None
    item = Item.objects.filter(category=category).first()
    assert item is not None
    Item.objects.filter(pk=item.pk).update(is_private=True)

    @strawberry.type
    class Query:
        def _categories(self) -> QuerySet[Category]:
            return Category.objects.filter(pk=category.pk)

        categories: QuerySet[Category] = strawberry.field(
            resolver=_categories,
            graphql_type=list[products_schema.CategoryType],
        )

    with _MOUNT.serving(strawberry.Schema(query=Query)):
        response = post_graphql(
            "{ categories { items { name } } }",
            url="/graphql/",
        )
    assert response.status_code == 200
    payload = response_json(response)
    assert payload.get("errors") is None, payload
    assert payload["data"] == {"categories": [{"items": []}]}


def _build_async_visibility_schema() -> strawberry.Schema:
    category = Category.objects.first()
    assert category is not None
    item = Item.objects.filter(category=category).first()
    assert item is not None
    Item.objects.filter(pk=item.pk).update(is_private=True)

    @strawberry.type
    class Query:
        async def _categories(self) -> list[Category]:
            return await sync_to_async(list)(
                Category.objects.filter(pk=category.pk),
            )

        categories: list[Category] = strawberry.field(
            resolver=_categories,
            graphql_type=list[products_schema.CategoryType],
        )

    return strawberry.Schema(query=Query)


async def _post_async_visibility_query() -> "_MonkeyPatchedASGIResponse":
    schema = await sync_to_async(_build_async_visibility_schema)()
    with _MOUNT.serving(schema):
        res = await AsyncTestClient().query(
            "{ categories { items { name } } }",
            assert_no_errors=False,
            url="/graphql-async/",
        )
        return res.response


@pytest.mark.django_db(transaction=True)
async def test_async_unoptimized_relation_hides_private_child_over_http() -> None:
    await sync_to_async(services.seed_data)(1)
    response = await _post_async_visibility_query()
    assert response.status_code == 200
    payload = response_json(response)
    assert payload.get("errors") is None, payload
    assert payload["data"] == {"categories": [{"items": []}]}


def _relation_root_schema() -> strawberry.Schema:
    """A no-optimizer schema whose two roots list every seeded category and item.

    With no optimizer mounted no relation is planned, so each selected relation
    is read by its generated resolver through the target type's hook.
    """

    @strawberry.type
    class Query:
        def _categories(self) -> QuerySet[Category]:
            return Category.objects.all()

        def _items(self) -> QuerySet[Item]:
            return Item.objects.all()

        categories: QuerySet[Category] = strawberry.field(
            resolver=_categories,
            graphql_type=list[products_schema.CategoryType],
        )
        items: QuerySet[Item] = strawberry.field(
            resolver=_items,
            graphql_type=list[products_schema.ItemType],
        )

    return strawberry.Schema(query=Query)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("query", "target_name"),
    [
        ("{ categories { items { name } } }", "ItemType"),
        ("{ items { category { name } } }", "CategoryType"),
    ],
    ids=["many_side", "forward_fk"],
)
def test_unplanned_relation_sync_http_rejects_an_async_get_queryset(
    monkeypatch: pytest.MonkeyPatch,
    query: str,
    target_name: str,
) -> None:
    """A relation read on the sync view refuses an async target hook with its own recourse.

    The generated relation resolver reads its target's ``get_queryset`` under
    ``schema.execute_sync()``, so the message points at ``await schema.execute()``
    or the async view, never at the Relay node defaults this read never reaches.
    """
    services.seed_data(1)

    async def _async_get_queryset(
        _cls: type[DjangoType],
        queryset: QuerySet[Category],
        _info: strawberry.Info[object, object],
        **_kwargs: object,
    ) -> QuerySet[Category]:
        return queryset

    # Read at run time: a schema reload between collection and the run rebinds the
    # module attribute to the class the registry holds.
    target_types: dict[str, type[DjangoType]] = {
        "CategoryType": products_schema.CategoryType,
        "ItemType": products_schema.ItemType,
    }
    target_type = target_types[target_name]
    monkeypatch.setattr(target_type, "get_queryset", classmethod(_async_get_queryset))
    payload = _post_visibility_query(_relation_root_schema(), query)

    assert payload["data"] is None
    assert json_str(payload, "errors", 0, "message") == (
        f"{target_name}.get_queryset returned a coroutine in a sync resolver context. "
        "A generated relation resolver reads its target type's get_queryset under "
        "schema.execute_sync(), which cannot await an async get_queryset hook; run the "
        "operation with await schema.execute() (or the async view), or redefine "
        "get_queryset as a sync method."
    )


@pytest.mark.django_db
def test_hook_prefetch_child_that_is_a_manager_is_refused_over_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hook whose ``Prefetch`` child is a Manager fails closed over HTTP, naming the child.

    The visibility seal refuses the child with the typed ``prefetch`` defect
    (a Manager is coerced with ``.all()``) rather than leaking a raw
    ``AttributeError`` from its own child walk.
    """
    services.seed_data(1)

    def _hook(
        _cls: type[DjangoType],
        queryset: QuerySet[Category],
        _info: strawberry.Info[object, object],
    ) -> QuerySet[Category]:
        prefetch = Prefetch("items", queryset=Item.objects.all())
        instance_state(prefetch)["queryset"] = Item.objects
        return queryset.prefetch_related(prefetch)

    monkeypatch.setattr(
        products_schema.CategoryType,
        "get_queryset",
        classmethod(_hook),
    )
    payload = _post_visibility_query(_relation_root_schema(), "{ categories { items { name } } }")

    assert payload["data"] is None
    message = json_str(payload, "errors", 0, "message")
    assert (
        "was refused: its Category prefetch 'items' queryset is Manager, not a QuerySet; "
        "pass a QuerySet (coerce a Manager with .all())" in message
    )


def _post_visibility_query(
    schema: strawberry.Schema,
    query: str,
    *,
    client: Client | None = None,
) -> JSONObject:
    """POST ``query`` against ``schema`` over live HTTP and return the JSON payload.

    ``client`` carries a logged-in session when the row's subject is which viewer
    the target hook answers for; omitting it posts anonymously.
    """
    with _MOUNT.serving(schema):
        response = post_graphql(query, client=client, url="/graphql/")
    assert response.status_code == 200
    return response_json(response)


@pytest.mark.django_db
def test_consumer_prefetch_cache_is_rescoped_with_the_optimizer_installed() -> None:
    """A cache the CONSUMER prefetched is unscoped even while the optimizer runs.

    ``prefetch_related`` on a consumer-owned root queryset never passes through
    the target type's ``get_queryset``, and an installed optimizer says nothing
    about a relation it did not plan. Trusting the request-wide presence of an
    optimizer served the private row here; the per-relation planned-key check
    re-reads it through the visibility boundary. Asserted as parity against the
    same schema with no optimizer, which is the reference behavior.
    """
    services.seed_data(1)
    category = Category.objects.first()
    assert category is not None
    item = Item.objects.filter(category=category).first()
    assert item is not None
    Item.objects.filter(pk=item.pk).update(is_private=True)

    @strawberry.type
    class Query:
        def _categories(self) -> list[Category]:
            return list(Category.objects.filter(pk=category.pk).prefetch_related("items"))

        categories: list[Category] = strawberry.field(
            resolver=_categories,
            graphql_type=list[products_schema.CategoryType],
        )

    query = "{ categories { items { name isPrivate } } }"
    optimizer = DjangoOptimizerExtension()
    optimized = _post_visibility_query(
        DjangoSchema(query=Query, extensions=[lambda: optimizer]),
        query,
    )
    unoptimized = _post_visibility_query(DjangoSchema(query=Query), query)
    assert optimized.get("errors") is None, optimized
    assert optimized["data"] == {"categories": [{"items": []}]}
    assert optimized["data"] == unoptimized["data"]


@pytest.mark.django_db
def test_forward_fk_target_visibility_holds_with_the_optimizer_installed() -> None:
    """A hidden forward-FK target stays hidden for a relation the walker never planned.

    The optimizer cannot plan a root that hands back a plain list, so the FK
    below lazy-loads unscoped. The non-null ``category`` field then fails loudly
    rather than emitting a row ``CategoryType.get_queryset`` excludes - the same
    outcome the no-optimizer schema produces.
    """
    services.seed_data(1)
    item = Item.objects.first()
    assert item is not None
    Category.objects.filter(pk=item.category_id).update(is_private=True)

    @strawberry.type
    class Query:
        def _items(self) -> list[Item]:
            return list(Item.objects.filter(pk=item.pk))

        items: list[Item] = strawberry.field(
            resolver=_items,
            graphql_type=list[products_schema.ItemType],
        )

    query = "{ items { name category { name } } }"
    optimizer = DjangoOptimizerExtension()
    # This row observes graphql-core's exact non-null diagnostic; masking has its own suite.
    optimized = _post_visibility_query(
        DjangoSchema(error_policy={"enabled": False}, query=Query, extensions=[lambda: optimizer]),
        query,
    )
    unoptimized = _post_visibility_query(
        DjangoSchema(error_policy={"enabled": False}, query=Query),
        query,
    )
    assert optimized["data"] is None
    assert [json_at(error, "message") for error in json_list(optimized, "errors")] == [
        "Cannot return null for non-nullable field ItemType.category.",
    ]
    assert optimized["errors"] == unoptimized["errors"]


def _build_async_forward_fk_schema() -> strawberry.Schema:
    """Schema whose async root calls select_related on the FK, so it loads WITHOUT a query.

    The visibility re-check needs the related object in hand, and a forward-FK
    lazy load is a ``SynchronousOnlyOperation`` inside an async execution - so a
    consumer ``select_related`` is what puts an UNSCOPED target on this path:
    the JOIN never consulted ``CategoryType.get_queryset``.
    """
    item = Item.objects.first()
    assert item is not None
    Category.objects.filter(pk=item.category_id).update(is_private=True)

    @strawberry.type
    class Query:
        async def _items(self) -> list[Item]:
            return await sync_to_async(list)(
                Item.objects.filter(pk=item.pk).select_related("category"),
            )

        items: list[Item] = strawberry.field(
            resolver=_items,
            graphql_type=list[products_schema.ItemType],
        )

    return strawberry.Schema(query=Query)


@pytest.mark.django_db(transaction=True)
async def test_async_forward_fk_target_visibility_hides_a_private_target_over_http() -> None:
    """The async single-object visibility re-check runs on a real async request.

    ``_visible_related_object`` takes its ``await``-ing branch here, and a hidden
    non-null ``category`` fails loudly rather than resolving the excluded row a
    consumer JOIN pulled in.
    """
    await sync_to_async(services.seed_data)(1)
    schema = await sync_to_async(_build_async_forward_fk_schema)()
    with _MOUNT.serving(schema):
        res = await AsyncTestClient().query(
            "{ items { name category { name } } }",
            assert_no_errors=False,
            url="/graphql-async/",
        )
        response = res.response
    assert response.status_code == 200
    payload = response_json(response)
    assert payload["data"] is None
    assert [json_at(error, "message") for error in json_list(payload, "errors")] == [
        "Cannot return null for non-nullable field ItemType.category.",
    ]


#: Forward-FK document posted against the strictness-armed holder below.
_STRICT_LOADED_FK_QUERY = "{ items { name category { name } } }"


def _strictness_armed_loaded_fk_schema(item_pk: int) -> strawberry.Schema:
    """Holder arming ``strictness="raise"`` over a root the walker cannot plan.

    Three things have to hold at once for the forward resolver's SLOW-path sync
    arm to reach the visibility re-check, and this schema is what makes them
    coincide. ``DjangoOptimizerExtension(strictness="raise")`` arms strictness on
    the execution frame before any planning runs, so the resolver leaves its
    sentinel-free fast path even though the plain-list root leaves the walker
    with nothing to plan. Nothing planned means nothing published to the
    optimizer's scoped-relation set, so the relation is NOT optimizer-scoped -
    "planned" and "scoped" are separate predicates and this is the gap between
    them. And the consumer's own ``select_related`` loads the FK, which is what
    keeps the armed N+1 guard silent: a lazy load here would be refused by
    ``strictness="raise"`` before any row was served.

    What arrives at the resolver is therefore a related object a consumer JOIN
    pulled in, which never passed through ``CategoryType.get_queryset``, on an
    execution that carries the optimizer's sentinels. The resolver owns the
    permission decision on it.
    """

    @strawberry.type
    class Query:
        def _items(self) -> list[Item]:
            return list(Item.objects.filter(pk=item_pk).select_related("category"))

        items: list[Item] = strawberry.field(
            resolver=_items,
            graphql_type=list[products_schema.ItemType],
        )

    optimizer = DjangoOptimizerExtension(strictness="raise")
    # These relation rows assert graphql-core's named non-null completion refusal.
    # A consumer masking opt-out exposes that diagnostic independently of row visibility.
    return DjangoSchema(
        error_policy={"enabled": False},
        query=Query,
        extensions=[lambda: optimizer],
    )


def _hide_the_seeded_items_category() -> tuple[int, str]:
    """Hide the seeded item's FK target; return the item's pk and the hidden name."""
    item = Item.objects.first()
    assert item is not None
    Category.objects.filter(pk=item.category_id).update(is_private=True)
    return saved_pk(item.pk), Category.objects.get(pk=item.category_id).name


@pytest.mark.django_db
def test_anonymous_is_refused_a_joined_forward_fk_target_the_hook_hides() -> None:
    """A JOINed hidden target is hidden from an anonymous viewer under armed strictness.

    Neither sibling row reaches this arm. The sync
    ``..._holds_with_the_optimizer_installed`` row mounts the DEFAULT strictness,
    so the resolver answers on its fast path; the async row mounts no optimizer at
    all and answers in the coroutine. This one is the sync slow-path arm: armed
    strictness, an unplanned relation, and an already-loaded target.

    ``ItemType.category`` is non-null, so hiding the row is a loud failure rather
    than a silent null: ``data`` is null outright, and the excluded category's
    name reaches the wire nowhere.
    """
    services.seed_data(1)
    item_pk, _hidden_name = _hide_the_seeded_items_category()

    payload = _post_visibility_query(
        _strictness_armed_loaded_fk_schema(item_pk),
        _STRICT_LOADED_FK_QUERY,
    )

    assert payload["data"] is None
    assert [json_at(error, "message") for error in json_list(payload, "errors")] == [
        "Cannot return null for non-nullable field ItemType.category.",
    ]


@pytest.mark.django_db
def test_staff_is_served_the_same_joined_forward_fk_target() -> None:
    """The control: the same row is served once the viewer is one the hook admits.

    Without it the row above would be satisfied by a resolver that hid every
    target, which is not the claim - the re-check is a permission decision, and
    ``CategoryType.get_queryset`` returns everything to staff.
    """
    services.seed_data(1)
    item_pk, hidden_name = _hide_the_seeded_items_category()
    services.create_users(1)
    client = Client()
    client.force_login(get_user_model().objects.get(username="staff_1"))

    payload = _post_visibility_query(
        _strictness_armed_loaded_fk_schema(item_pk),
        _STRICT_LOADED_FK_QUERY,
        client=client,
    )

    assert payload.get("errors") is None, payload
    assert payload["data"] == {
        "items": [
            {"name": Item.objects.get(pk=item_pk).name, "category": {"name": hidden_name}},
        ],
    }


def _strictness_armed_nullable_fk_schema() -> strawberry.Schema:
    """The same armed-but-unplanned mount over a NULLABLE forward key.

    ``ItemType.category`` is non-null, so a hidden target there is a loud
    refusal. The other wire outcome of the same decision is a field that
    collapses to ``null`` while its siblings are served, and no shipped type
    pairs a nullable forward key with a custom-visibility target - the example's
    one nullable forward key (``PatronProfile.favorite_genre``) points at
    ``GenreType``, which declares no hook, and adding one there would change
    every genre traversal in the library suite. Rung 3 holder.
    """

    def hide_marked(
        _cls: type[DjangoType],
        queryset: QuerySet[Genre],
        _info: strawberry.Info[object, object],
    ) -> QuerySet[Genre]:
        return queryset.exclude(name__startswith="HIDDEN")

    registry.clear()
    make_django_type(
        "HolderFavoriteGenreType",
        Genre,
        ("id", "name"),
        node=False,
        namespace_extra={
            "get_queryset": classmethod(hide_marked),
        },
    )
    profile_type = make_django_type(
        "HolderProfileType",
        PatronProfile,
        ("postal_code", "favorite_genre"),
        node=False,
    )
    finalize_django_types()

    @strawberry.type
    class Query:
        def _profiles(self) -> list[PatronProfile]:
            return list(
                PatronProfile.objects.select_related("favorite_genre").order_by("postal_code"),
            )

        profiles: list[PatronProfile] = strawberry.field(
            resolver=_profiles,
            graphql_type=list[profile_type],
        )

    optimizer = DjangoOptimizerExtension(strictness="raise")
    return DjangoSchema(query=Query, extensions=[lambda: optimizer])


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
def test_a_nullable_joined_forward_fk_collapses_to_null_only_for_the_hidden_target() -> None:
    """The hidden target nulls its own field; the admitted one on the next row is served.

    Same armed-but-unplanned slow path as the two rows above, over a nullable
    key, so the re-check's verdict is readable as data rather than as a
    non-null failure - and both verdicts sit in one payload, which is what
    stops "hides everything" from satisfying the claim.
    """
    hidden_genre = Genre.objects.create(name="HIDDEN-Noir")
    open_genre = Genre.objects.create(name="OPEN-Verse")
    PatronProfile.objects.create(
        patron=Patron.objects.create(name="Profile Holder A"),
        postal_code="AA-1",
        favorite_genre=hidden_genre,
    )
    PatronProfile.objects.create(
        patron=Patron.objects.create(name="Profile Holder B"),
        postal_code="BB-2",
        favorite_genre=open_genre,
    )

    payload = _post_visibility_query(
        _strictness_armed_nullable_fk_schema(),
        "{ profiles { postalCode favoriteGenre { name } } }",
    )

    assert payload.get("errors") is None, payload
    assert payload["data"] == {
        "profiles": [
            {"postalCode": "AA-1", "favoriteGenre": None},
            {"postalCode": "BB-2", "favoriteGenre": {"name": "OPEN-Verse"}},
        ],
    }


#: One nested-connection document, posted against holder schemas that differ only
#: in how many parent rows their root resolver hands back.
_NESTED_CONNECTION_QUERY = (
    "{ categories { name itemsConnection(first: 2) { edges { node { id name } } } } }"
)


def _prepare_nested_connection_witnesses() -> None:
    """Narrow caller-seeded catalog rows to public/private parents and three visible children.

    A private child sits between the first two visible children. The third
    visible child makes the requested bound observable on every public parent.
    """
    parents = list(Category.objects.order_by("pk")[:5])
    assert len(parents) == 5
    for index, parent in enumerate(parents):
        Category.objects.filter(pk=parent.pk).update(is_private=index % 2 == 1)
        children = list(Item.objects.filter(category=parent).order_by("pk"))
        assert len(children) == 4
        for child_index, child in enumerate(children):
            Item.objects.filter(pk=child.pk).update(is_private=child_index == 1)


def _expected_nested_connection_payload(parents: list[Category]) -> JSONObject:
    """Independent anonymous first-two pages, including empty private-parent partitions."""
    expected_parents: list[JSONObject] = []
    widths: list[int] = []
    for parent in parents:
        visible = Item.objects.filter(
            category=parent,
            is_private=False,
            category__is_private=False,
        ).order_by("pk")
        widths.append(visible.count())
        page: list[JSONObject] = [
            {"node": {"id": global_id_for(products_schema.ItemType, item.pk), "name": item.name}}
            for item in visible[:2]
        ]
        expected_parents.append({"name": parent.name, "itemsConnection": {"edges": page}})
    assert any(width > 2 for width in widths), widths
    assert 0 in widths, widths
    return {"data": {"categories": expected_parents}}


def _nested_connection_item_queries(parent_count: int) -> list[str]:
    """Post ``_NESTED_CONNECTION_QUERY`` at ``parent_count`` parents; return the item SQL.

    The holder schema installs NO ``DjangoOptimizerExtension``, so the nested
    connection runs off the relation manager rather than a planned window.
    """
    parents = list(Category.objects.order_by("pk")[:parent_count])
    assert len(parents) == parent_count
    parent_pks = [parent.pk for parent in parents]
    expected = _expected_nested_connection_payload(parents)

    @strawberry.type
    class Query:
        def _categories(self) -> list[Category]:
            return list(Category.objects.filter(pk__in=parent_pks).order_by("pk"))

        categories: list[Category] = strawberry.field(
            resolver=_categories,
            graphql_type=list[products_schema.CategoryType],
        )

    with CaptureQueriesContext(connection) as captured:
        payload = _post_visibility_query(DjangoSchema(query=Query), _NESTED_CONNECTION_QUERY)
    assert payload == expected
    return [
        entry["sql"]
        for entry in captured.captured_queries
        if 'FROM "products_item"' in entry["sql"]
    ]


@pytest.mark.django_db
def test_nested_connection_costs_one_query_per_parent_without_the_optimizer() -> None:
    """With no optimizer installed a nested connection costs one window query per parent.

    A relation-seeded connection is served from each parent's own relation
    manager, so the cost grows with the parent count: N parents pay N window
    queries. A schema that mounts no ``DjangoOptimizerExtension`` is a supported
    consumer configuration, and this is what it pays there - measured at two
    cardinalities so a fixed count cannot satisfy it, and so a regression toward
    per-EDGE loading (which would overshoot N) is visible.
    """
    services.seed_data(4)
    _prepare_nested_connection_witnesses()

    assert len(_nested_connection_item_queries(2)) == 2
    assert len(_nested_connection_item_queries(5)) == 5


def _nested_connection_item_queries_with_optimizer_on_a_list(
    parent_count: int,
) -> tuple[list[str], list[str]]:
    """Same document as ``_nested_connection_item_queries``, optimizer installed, list root.

    A materialized list is not a ``QuerySet``, so the installed optimizer cannot
    plan the nested window and each parent still pays its own child query.

    Returns the child SQL and the root SQL, so a caller can pin both that the
    per-parent cost is real and that the optimizer left the materialized root
    alone instead of re-deriving a queryset from it and running it again.
    """
    parents = list(Category.objects.order_by("pk")[:parent_count])
    assert len(parents) == parent_count
    parent_pks = [parent.pk for parent in parents]
    expected = _expected_nested_connection_payload(parents)

    @strawberry.type
    class Query:
        def _categories(self) -> list[Category]:
            return list(Category.objects.filter(pk__in=parent_pks).order_by("pk"))

        categories: list[Category] = strawberry.field(
            resolver=_categories,
            graphql_type=list[products_schema.CategoryType],
        )

    optimizer = DjangoOptimizerExtension()
    schema = DjangoSchema(
        query=Query,
        extensions=[lambda: optimizer],
        config=strawberry_config(),
    )
    with CaptureQueriesContext(connection) as captured:
        payload = _post_visibility_query(schema, _NESTED_CONNECTION_QUERY)
    assert payload == expected
    item_sql = [
        entry["sql"]
        for entry in captured.captured_queries
        if 'FROM "products_item"' in entry["sql"]
    ]
    root_sql = [
        entry["sql"]
        for entry in captured.captured_queries
        if 'FROM "products_category"' in entry["sql"]
        and 'FROM "products_item"' not in entry["sql"]
    ]
    return item_sql, root_sql


@pytest.mark.django_db
def test_nested_connection_still_costs_one_query_per_parent_when_the_optimizer_gets_a_list() -> (
    None
):
    """An installed optimizer does not plan a list-returning root: cost still grows with N.

    The root itself is read exactly once at both cardinalities: an optimizer that
    re-ran the materialized list would show a second category statement.
    """
    services.seed_data(4)
    _prepare_nested_connection_witnesses()

    item_sql_two, root_sql_two = _nested_connection_item_queries_with_optimizer_on_a_list(2)
    assert len(root_sql_two) == 1, root_sql_two
    assert len(item_sql_two) == 2

    item_sql_five, root_sql_five = _nested_connection_item_queries_with_optimizer_on_a_list(5)
    assert len(root_sql_five) == 1, root_sql_five
    assert len(item_sql_five) == 5


def _list_root_items_schema(strictness: str) -> strawberry.Schema:
    """Holder whose ``categories`` root hands back a materialized list, optimizer installed.

    A list gives the walker no queryset to rewrite, so the operation plans and
    records nothing; the error policy is off so a strictness refusal reads as
    its own message.
    """

    @strawberry.type
    class Query:
        def _categories(self) -> list[Category]:
            return list(Category.objects.order_by("pk"))

        categories: list[Category] = strawberry.field(
            resolver=_categories,
            graphql_type=list[products_schema.CategoryType],
        )

    optimizer = DjangoOptimizerExtension(strictness=strictness)
    return DjangoSchema(
        error_policy={"enabled": False},
        query=Query,
        extensions=[lambda: optimizer],
    )


_LIST_ROOT_ITEMS_QUERY = "{ categories { name items { name } } }"


@pytest.mark.django_db
def test_strictness_raise_flags_a_relation_under_a_list_root_the_walker_cannot_plan() -> None:
    """A root the walker cannot plan leaves every relation under it strictness-visible.

    The materialized list publishes no planned-resolver keys, so each parent's
    ``items`` read is the per-parent load the guard exists to report, not a
    relation it may treat as satisfied: ``strictness="raise"`` refuses the first
    one and no item statement runs.
    """
    services.seed_data(1)

    with completed_selects() as selects:
        payload = _post_visibility_query(_list_root_items_schema("raise"), _LIST_ROOT_ITEMS_QUERY)

    assert payload["data"] is None, payload
    assert [
        (json_at(error, "message"), json_at(error, "path"))
        for error in json_list(payload, "errors")
    ] == [("Unplanned N+1: items", ["categories", 0, "items"])]
    assert [sql for sql in selects if 'FROM "products_item"' in sql] == []


@pytest.mark.django_db
def test_strictness_off_serves_the_same_list_root_relation_per_parent() -> None:
    """The control: the same schema with ``strictness="off"`` serves every parent's items.

    The refusal above is the armed guard, not the list root failing to resolve:
    disarmed, each parent loads the items ``ItemType.get_queryset`` shows an
    anonymous viewer, one item statement per parent.
    """
    services.seed_data(1)
    parents = list(Category.objects.order_by("pk"))
    expected = {
        parent.name: sorted(
            Item.objects.filter(
                category=parent,
                is_private=False,
                category__is_private=False,
            ).values_list("name", flat=True),
        )
        for parent in parents
    }

    with CaptureQueriesContext(connection) as captured:
        payload = _post_visibility_query(_list_root_items_schema("off"), _LIST_ROOT_ITEMS_QUERY)

    assert payload.get("errors") is None, payload
    served = {
        json_str(row, "name"): sorted(json_str(item, "name") for item in json_list(row, "items"))
        for row in json_list(payload, "data", "categories")
    }
    assert served == expected
    item_sql = [q for q in captured.captured_queries if 'FROM "products_item"' in q["sql"]]
    assert len(item_sql) == len(parents), item_sql


def _list_relation_item_queries(parent_count: int) -> list[str]:
    """Post a raw-list ``items`` selection at ``parent_count`` parents; return item SQL.

    Holder installs no optimizer. The root returns a queryset so an installed
    optimizer could plan the reverse FK; this helper omits the extension so
    each parent lazy-loads.
    """
    parent_pks = list(
        Category.objects.order_by("pk").values_list("pk", flat=True)[:parent_count],
    )
    assert len(parent_pks) == parent_count

    @strawberry.type
    class Query:
        def _categories(self) -> QuerySet[Category]:
            return Category.objects.filter(pk__in=parent_pks).order_by("pk")

        categories: QuerySet[Category] = strawberry.field(
            resolver=_categories,
            graphql_type=list[products_schema.CategoryType],
        )

    with CaptureQueriesContext(connection) as captured:
        payload = _post_visibility_query(
            strawberry.Schema(query=Query),
            "{ categories { items { name } } }",
        )
    assert payload.get("errors") is None, payload
    assert len(json_list(payload, "data", "categories")) == parent_count
    return [
        entry["sql"]
        for entry in captured.captured_queries
        if 'FROM "products_item"' in entry["sql"]
    ]


@pytest.mark.django_db
def test_unoptimized_list_relation_costs_one_query_per_parent() -> None:
    """With no optimizer a many-side list selection costs one item query per parent.

    Measured at two cardinalities so a fixed count cannot satisfy it.
    """
    services.seed_data(1)

    assert len(_list_relation_item_queries(2)) == 2
    assert len(_list_relation_item_queries(5)) == 5


def _holder_patron_card_schema(
    *,
    root: Literal["queryset", "list"],
    optimizer: bool,
) -> strawberry.Schema:
    """Throwaway reverse-O2O types: card hook hides ``HIDDEN*`` barcodes.

    Shipped ``MembershipCardType`` has no ``get_queryset``; adding one there
    would change every ``patron { card }`` traversal. Rung 3 holder. ``root``
    picks what ``patrons`` hands back: an unevaluated ``QuerySet`` the optimizer
    can plan, or a materialized list it cannot.
    """
    registry.clear()

    class HolderCardType(DjangoType):
        class Meta:
            model = MembershipCard
            fields = ("id", "barcode")
            name = "HolderCardType"

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[MembershipCard],
            info: strawberry.Info,
        ) -> QuerySet[MembershipCard]:
            return queryset.exclude(barcode__startswith="HIDDEN")

    assert registry.get(MembershipCard) is HolderCardType

    class HolderPatronType(DjangoType):
        class Meta:
            model = Patron
            fields = ("id", "name", "card")
            name = "HolderPatronType"

    finalize_django_types()

    @strawberry.type
    class Query:
        def _patrons(self) -> QuerySet[Patron] | list[Patron]:
            patrons = Patron.objects.filter(name__endswith="Holder").order_by("name")
            return patrons if root == "queryset" else list(patrons)

        patrons: QuerySet[Patron] | list[Patron] = strawberry.field(
            resolver=_patrons,
            graphql_type=list[HolderPatronType],
        )

    extensions = []
    if optimizer:
        installed = DjangoOptimizerExtension()
        extensions = [lambda: installed]
    return DjangoSchema(query=Query, extensions=extensions)


def _reverse_one_to_one_card_statements(
    root: Literal["queryset", "list"],
    *,
    optimizer: bool,
) -> list[str]:
    """Serve ``patrons { card }`` over the holder; assert every cell's data, return its card SQL."""
    hidden = Patron.objects.create(name="Hidden Holder")
    MembershipCard.objects.create(patron=hidden, barcode="HIDDEN-1")
    visible = Patron.objects.create(name="Visible Holder")
    MembershipCard.objects.create(patron=visible, barcode="OPEN-1")

    query = "{ patrons { name card { barcode } } }"
    schema = _holder_patron_card_schema(root=root, optimizer=optimizer)
    with CaptureQueriesContext(connection) as captured:
        payload = _post_visibility_query(schema, query)
    assert payload.get("errors") is None, payload
    assert payload["data"] == {
        "patrons": [
            {"name": "Hidden Holder", "card": None},
            {"name": "Visible Holder", "card": {"barcode": "OPEN-1"}},
        ],
    }
    return [
        entry["sql"]
        for entry in captured.captured_queries
        if 'FROM "library_membershipcard"' in entry["sql"]
    ]


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
def test_reverse_one_to_one_custom_visibility_is_one_batched_prefetch_when_planned() -> None:
    """A planned reverse-O2O card collapses a hidden card to ``null`` from one batched prefetch.

    A ``QuerySet`` root under the optimizer is the planned cell: one batched card
    ``Prefetch`` already carrying the hook's predicate, and the resolver stands down.
    It serves the data every unplanned cell serves
    (``test_reverse_one_to_one_custom_visibility_is_rechecked_per_patron_when_unplanned``).
    """
    card_sql = _reverse_one_to_one_card_statements("queryset", optimizer=True)

    assert len(card_sql) == 1, card_sql
    assert " IN (" in card_sql[0], card_sql
    assert "HIDDEN%" in card_sql[0], card_sql


@pytest.mark.parametrize(
    ("root", "optimizer"),
    [
        pytest.param("queryset", False, id="queryset-unoptimized"),
        pytest.param("list", False, id="list-unoptimized"),
        pytest.param("list", True, id="list-optimized"),
    ],
)
@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
def test_reverse_one_to_one_custom_visibility_is_rechecked_per_patron_when_unplanned(
    root: Literal["queryset", "list"],
    *,
    optimizer: bool,
) -> None:
    """An unplanned reverse-O2O card collapses a hidden card to ``null`` by a per-patron re-check.

    Without the optimizer, or under a list root it cannot plan, nothing is planned,
    so each patron pays exactly two card statements, the descriptor load and the
    hook's re-check: four at two patrons, and a third statement per patron fails the
    row. The data equals the planned cell's.
    """
    card_sql = _reverse_one_to_one_card_statements(root, optimizer=optimizer)

    assert len(card_sql) == 4, card_sql


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
@pytest.mark.usefixtures("private_registry")
async def test_async_reverse_one_to_one_custom_visibility_over_http() -> None:
    """Async reverse-O2O re-checks the card hook and nulls a hidden barcode."""
    await sync_to_async(Patron.objects.create)(name="Hidden Patron")
    hidden = await sync_to_async(Patron.objects.get)(name="Hidden Patron")
    await sync_to_async(MembershipCard.objects.create)(patron=hidden, barcode="HIDDEN-99")
    await sync_to_async(Patron.objects.create)(name="Visible Patron")
    visible = await sync_to_async(Patron.objects.get)(name="Visible Patron")
    await sync_to_async(MembershipCard.objects.create)(patron=visible, barcode="OPEN-99")

    registry.clear()

    class HolderCardType(DjangoType):
        class Meta:
            model = MembershipCard
            fields = ("id", "barcode")
            name = "AsyncHolderCardType"

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[MembershipCard],
            info: strawberry.Info,
        ) -> QuerySet[MembershipCard]:
            return queryset.exclude(barcode__startswith="HIDDEN")

    assert registry.get(MembershipCard) is HolderCardType

    class HolderPatronType(DjangoType):
        class Meta:
            model = Patron
            fields = ("id", "name", "card")
            name = "AsyncHolderPatronType"

    await sync_to_async(finalize_django_types)()

    @strawberry.type
    class Query:
        async def _patrons(self) -> list[Patron]:
            return await sync_to_async(list)(
                Patron.objects.filter(pk__in=[hidden.pk, visible.pk]).order_by("pk"),
            )

        patrons: list[Patron] = strawberry.field(
            resolver=_patrons,
            graphql_type=list[HolderPatronType],
        )

    schema = strawberry.Schema(query=Query)
    with _MOUNT.serving(schema):
        res = await AsyncTestClient().query(
            "{ patrons { name card { barcode } } }",
            assert_no_errors=False,
            url="/graphql-async/",
        )
        response = res.response
    assert response.status_code == 200
    payload = response_json(response)
    assert payload.get("errors") is None, payload
    assert payload["data"] == {
        "patrons": [
            {"name": "Hidden Patron", "card": None},
            {"name": "Visible Patron", "card": {"barcode": "OPEN-99"}},
        ],
    }


@pytest.mark.django_db
def test_relay_id_only_connection_page_costs_one_query_and_emits_decodable_ids() -> None:
    """An id-only connection page reads the table once and every id decodes to its row.

    ``{ allCategories(first: 5) { edges { node { id } } } }`` selects nothing but
    the Relay ``id``, so the optimizer's projection must still carry the concrete
    pk column: if it did not, each edge would pay a lazy pk fetch and the single
    ``products_category`` query would become one per row. Staff is the viewer so
    ``CategoryType.get_queryset`` narrows nothing and the page is the raw table
    order. Each emitted id is checked against the one the package's own helper
    mints for that row, and decoded back to its ``products.category`` payload.
    """
    services.create_users(1)
    services.seed_data(1)

    client = Client()
    client.force_login(get_user_model().objects.get(username="staff_1"))
    expected_rows = list(Category.objects.order_by("pk")[:5])
    assert len(expected_rows) == 5

    with CaptureQueriesContext(connection) as captured:
        data = assert_graphql_success(
            "{ allCategories(first: 5) { edges { node { id } } } }",
            client=client,
        )

    emitted = [json_str(edge, "node", "id") for edge in json_list(data, "allCategories", "edges")]
    assert emitted == [
        global_id_for(products_schema.CategoryType, row.pk) for row in expected_rows
    ]
    decoded = [relay.GlobalID.from_id(node_id) for node_id in emitted]
    assert [global_id.type_name for global_id in decoded] == ["products.category"] * 5
    assert [global_id.node_id for global_id in decoded] == [str(row.pk) for row in expected_rows]
    category_queries = [
        entry["sql"] for entry in captured.captured_queries if "products_category" in entry["sql"]
    ]
    assert len(category_queries) == 1, category_queries


@pytest.mark.django_db
def test_relay_id_and_name_selection_is_clean_under_strictness_raise_over_http() -> None:
    """Selecting ``id`` and ``name`` on shipped ``CategoryType`` does not lazy-load under ``raise``.

    Holder mount with ``DjangoOptimizerExtension(strictness="raise")``. The root
    returns a queryset so the walker plans the page; if Relay ``id`` failed to
    project the loaded pk, ``strictness="raise"`` would refuse the unplanned
    fetch. Payload names are derived from the ORM, not memorized.
    """
    services.seed_data(1)

    @strawberry.type
    class Query:
        def _categories(self) -> QuerySet[Category]:
            return Category.objects.order_by("pk")

        categories: QuerySet[Category] = strawberry.field(
            resolver=_categories,
            graphql_type=list[products_schema.CategoryType],
        )

    optimizer = DjangoOptimizerExtension(strictness="raise")
    payload = _post_visibility_query(
        DjangoSchema(
            query=Query,
            extensions=[lambda: optimizer],
            config=strawberry_config(),
        ),
        "{ categories { id name } }",
    )
    assert payload.get("errors") is None, payload
    expected = list(Category.objects.order_by("pk").values_list("name", flat=True))
    assert [json_at(row, "name") for row in json_list(payload, "data", "categories")] == expected
    decoded = [
        relay.GlobalID.from_id(json_str(row, "id"))
        for row in json_list(payload, "data", "categories")
    ]
    assert [int(g.node_id) for g in decoded] == list(
        Category.objects.order_by("pk").values_list("pk", flat=True),
    )
    assert all(g.type_name == Category._meta.label_lower for g in decoded)


@pytest.mark.django_db
def test_cascading_target_hook_blocks_fk_id_elision_over_http() -> None:
    """A cascading target hook costs a second query rather than eliding the FK read.

    An id-only forward-FK selection would normally round-trip the source row's FK
    column with no relation read at all. ``ItemType``'s target here is
    ``CategoryType``, whose ``get_queryset`` cascades, and a target hook must run
    over real rows - so the elision is off and the relation is fetched by a
    separate query instead. The root item read therefore carries no join to
    ``products_category``, and the category read is a second query.
    """
    services.seed_data(1)

    with CaptureQueriesContext(connection) as captured:
        data = assert_graphql_success(
            "{ allItems { edges { node { category { id } } } } }",
        )

    edges = json_list(data, "allItems", "edges")
    assert edges, data
    assert all(json_at(edge, "node", "category", "id") for edge in edges)
    item_queries = [
        entry["sql"] for entry in captured.captured_queries if "products_item" in entry["sql"]
    ]
    assert len(item_queries) == 1, item_queries
    # No elision, but no join either: the target hook's rows arrive on their own
    # query, so the count is 2 and never 1 + one-per-row.
    assert " JOIN " not in item_queries[0].upper()
    statements = captured_sql(captured)
    assert table_reads(statements, "products_item", "products_category") == {
        "products_item": 1,
        "products_category": 1,
    }, statements


#: The two vocabularies one PLANNED nested relation is selected through. Both ride
#: the shipped ``allCategories`` root, which the composed schema optimizes, so the
#: walker plans the relation and records its resolver key - and the generated
#: relation resolver stands down over rows it trusts the plan to have scoped
#: (``django_strawberry_framework/types/resolvers.py::_optimizer_scoped_relation``).
_PLANNED_LIST_QUERY = "{ allCategories(first: 3) { edges { node { name items { name } } } } }"
_PLANNED_CONNECTION_QUERY = (
    "{ allCategories(first: 3) { edges { node { name "
    "itemsConnection(first: 5) { edges { node { name } } } } } } }"
)


def _hide_one_parents_items() -> tuple[str, list[str]]:
    """Pin three public parents, hide every item under ONE of them by name.

    Arranges privacy over rows the test has already seeded; returns
    ``(hidden_parent, hidden_names)``. Seeded privacy is arbitrary, so all three
    parents and their items are pinned public first and the hidden rows are the
    only ones this helper hides.
    """
    parent_pks: list[int] = list(
        Category.objects.order_by("pk").values_list("pk", flat=True)[:3],
    )
    assert len(parent_pks) == 3
    Category.objects.filter(pk__in=parent_pks).update(is_private=False)
    Item.objects.filter(category_id__in=parent_pks).update(is_private=False)
    hidden_parent = Category.objects.get(pk=parent_pks[0]).name
    hidden_names = sorted(
        Item.objects.filter(category_id=parent_pks[0]).values_list("name", flat=True),
    )
    assert hidden_names, "the hidden parent must own items for their absence to mean anything"
    Item.objects.filter(category_id=parent_pks[0]).update(is_private=True)
    return hidden_parent, hidden_names


def _expected_item_names(*, include_private: bool) -> dict[str, list[str]]:
    """Derive the expected page per parent from the ORM (products rows are Faker-seeded)."""
    rows = Item.objects.all() if include_private else Item.objects.filter(is_private=False)
    parents = Category.objects.order_by("pk")[:3]
    return {
        parent.name: sorted(rows.filter(category_id=parent.pk).values_list("name", flat=True))
        for parent in parents
    }


def _planned_item_names(
    query: str,
    *,
    reader: Callable[[JSONObject], list[str]],
    client: Client | None = None,
) -> dict[str, list[str]]:
    """POST ``query``, assert the relation was PLANNED, return ``{parent: sorted names}``.

    ONE ``products_item`` query for the whole page is what "planned" means here: a
    relation the walker declined costs one read per parent, and its rows are then
    scoped by the resolver rather than by the plan - the opposite of what these
    rows measure. The root connection field plans its own page too: its one
    category statement selects the read columns, never the unselected
    ``description``.

    Pages come back sorted rather than carrying an ``orderBy:``. A generated
    relation promises WHICH rows, not their order, so sorting is what makes the
    payload comparison exact without pinning an order the field never offered.
    """
    with CaptureQueriesContext(connection) as captured:
        data = assert_graphql_success(query, client=client)
    item_queries = [
        entry["sql"]
        for entry in captured.captured_queries
        if 'FROM "products_item"' in entry["sql"]
    ]
    assert len(item_queries) == 1, item_queries
    root_queries = [
        entry["sql"]
        for entry in captured.captured_queries
        if 'FROM "products_category"' in entry["sql"] and entry["sql"] not in item_queries
    ]
    assert len(root_queries) == 1, root_queries
    assert '"products_category"."name"' in root_queries[0], root_queries
    assert '"products_category"."description"' not in root_queries[0], root_queries
    return {
        json_str(edge, "node", "name"): sorted(reader(json_object(edge, "node")))
        for edge in json_list(data, "allCategories", "edges")
    }


def _list_page(node: JSONObject) -> list[str]:
    return [json_str(row, "name") for row in json_list(node, "items")]


def _connection_page(node: JSONObject) -> list[str]:
    return [json_str(edge, "node", "name") for edge in json_list(node, "itemsConnection", "edges")]


@pytest.mark.django_db
def test_anonymous_planned_list_relation_omits_the_targets_private_rows() -> None:
    """A planned ``items`` prefetch carries the target's visibility scope into its own query.

    The plan is the only thing scoping a planned relation: its resolver stands
    down, so ``ItemType.get_queryset`` runs exactly once, inside the plan, over the
    child queryset the walker built - and the walker decides whether to run it at
    all from the definition it resolved the relation through. A planner that
    answered that question from a second read and got ``False`` would build the
    child from the unscoped default manager and serve these rows.
    """
    services.seed_data(2)
    hidden_parent, hidden_names = _hide_one_parents_items()

    pages = _planned_item_names(_PLANNED_LIST_QUERY, reader=_list_page)

    assert pages == _expected_item_names(include_private=False)
    assert pages[hidden_parent] == []
    assert not set(hidden_names) & {name for page in pages.values() for name in page}


@pytest.mark.django_db
def test_staff_planned_list_relation_keeps_every_row() -> None:
    """The same planned prefetch returns the hidden rows once the viewer is staff.

    The scoping above is the hook's anonymous branch, not the plan refusing to
    fetch: the page is still one planned query and it carries every row.
    """
    services.seed_data(2)
    hidden_parent, hidden_names = _hide_one_parents_items()
    services.create_users(1)
    client = Client()
    client.force_login(get_user_model().objects.get(username="staff_1"))

    pages = _planned_item_names(_PLANNED_LIST_QUERY, reader=_list_page, client=client)

    assert pages == _expected_item_names(include_private=True)
    assert pages[hidden_parent] == hidden_names


@pytest.mark.django_db
def test_anonymous_planned_relation_connection_window_omits_the_targets_private_rows() -> None:
    """The same proof over the connection vocabulary, whose page is one partitioned window.

    ``itemsConnection`` is a synthesized relation connection: every parent's page
    comes out of a single window over the child queryset the plan built, so the
    rows it partitions and the rows the hook scoped are one population, derived
    through one captured child definition.
    """
    services.seed_data(2)
    hidden_parent, hidden_names = _hide_one_parents_items()

    pages = _planned_item_names(_PLANNED_CONNECTION_QUERY, reader=_connection_page)

    assert pages == _expected_item_names(include_private=False)
    assert pages[hidden_parent] == []
    assert not set(hidden_names) & {name for page in pages.values() for name in page}


@pytest.mark.django_db
def test_staff_planned_relation_connection_window_keeps_every_row() -> None:
    """The window partitions over every row once the viewer is staff, still in one query."""
    services.seed_data(2)
    hidden_parent, hidden_names = _hide_one_parents_items()
    services.create_users(1)
    client = Client()
    client.force_login(get_user_model().objects.get(username="staff_1"))

    pages = _planned_item_names(_PLANNED_CONNECTION_QUERY, reader=_connection_page, client=client)

    assert pages == _expected_item_names(include_private=True)
    assert pages[hidden_parent] == hidden_names


def _child_routing_schema(
    child_hook: _ItemGetQueryset,
    *,
    expose_routing_error: bool = False,
) -> strawberry.Schema:
    """A live ``categories { items }`` schema whose CHILD type carries ``child_hook``.

    The root hands back a queryset under a mounted optimizer, so the walker plans
    ``items`` as a ``Prefetch`` and builds that child itself
    (``django_strawberry_framework/optimizer/walker.py::_build_child_queryset``).
    ``child_hook`` is then the only consumer code running inside the child's seal.
    """
    registry.clear()
    make_django_type(
        "RoutingItemType",
        Item,
        ("id", "name"),
        node=False,
        namespace_extra={"get_queryset": classmethod(child_hook)},
    )
    category_type = make_django_type(
        "RoutingCategoryType",
        Category,
        ("id", "name", "items"),
        node=False,
    )
    finalize_django_types()

    @strawberry.type
    class RoutingQuery:
        def _categories(self) -> QuerySet[Category]:
            return Category.objects.all()

        categories: QuerySet[Category] = strawberry.field(
            resolver=_categories,
            graphql_type=list[category_type],
        )

    optimizer = DjangoOptimizerExtension()
    # The routed-child refusal opts out only to name the internal ConfigurationError.
    return DjangoSchema(
        error_policy={"enabled": False} if expose_routing_error else None,
        query=RoutingQuery,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )


_CHILD_ROUTING_QUERY = "{ categories { name items { name } } }"


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
def test_planned_prefetch_child_may_not_pin_its_own_connection() -> None:
    """A child ``get_queryset`` calling ``.using(...)`` fails the planned relation closed.

    The walker seeds the prefetch child unrouted and never holds the parent the
    child will be attached to, so the child's effective alias is ``None`` and ANY
    explicit alias - the connection the request is already on included - is a
    divergence rather than a match. Refusing it is what keeps one resolution's
    parent rows and related rows on one connection; a second database is only
    what makes the consequence visible, not what makes the hook's alias explicit.
    """
    services.seed_data(1)

    payload = _post_visibility_query(
        _child_routing_schema(
            lambda _cls, queryset, _info: queryset.using("default"),
            expose_routing_error=True,
        ),
        _CHILD_ROUTING_QUERY,
    )

    assert payload["data"] is None
    assert len(json_list(payload, "errors")) == 1, payload
    message = json_str(payload, "errors", 0, "message")
    assert "RoutingItemType.get_queryset" in message
    assert "routed to alias 'default'" in message


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
def test_planned_prefetch_child_still_serves_rows_when_the_hook_only_narrows() -> None:
    """The control: an unrouted hook still scopes the planned child and serves its rows."""
    services.seed_data(1)
    Item.objects.update(is_private=False)
    hidden = Item.objects.order_by("pk").first()
    assert hidden is not None
    Item.objects.filter(pk=hidden.pk).update(is_private=True, name="hidden-from-planned-child")

    payload = _post_visibility_query(
        _child_routing_schema(lambda _cls, queryset, _info: queryset.filter(is_private=False)),
        _CHILD_ROUTING_QUERY,
    )

    assert payload.get("errors") is None, payload
    served = sorted(
        json_str(row, "name")
        for page in json_list(payload, "data", "categories")
        for row in json_list(page, "items")
    )
    assert served == sorted(
        Item.objects.filter(is_private=False).values_list("name", flat=True),
    )
    assert "hidden-from-planned-child" not in served


# ---------------------------------------------------------------------------
# Synchronous hooks that read the database, on the async package view. A sync
# ``get_queryset`` and a plan build that runs one each run in a worker thread, so
# a hook reading the database (``user.has_perm``, an ``.exists()``) serves the
# verdict the sync view serves instead of Django's ``SynchronousOnlyOperation``.
# ---------------------------------------------------------------------------


def _shipped_document(shape: str) -> str:
    """The shipped-schema document for ``shape``, its Relay ids minted from the seeded rows."""
    if shape == "allCategories":
        return "{ allCategories { edges { node { name } } } }"
    if shape == "allItems":
        return "{ allItems { edges { node { name category { name } } } } }"
    categories = list(Category.objects.order_by("pk"))
    ids = [global_id_for(products_schema.CategoryType, row.pk) for row in categories]
    if shape == "node":
        hidden = next(row for row in categories if row.is_private)
        node_id = global_id_for(products_schema.CategoryType, hidden.pk)
        return f'{{ node(id: "{node_id}") {{ ... on CategoryType {{ name }} }} }}'
    assert shape == "nodes"
    return f"{{ nodes(ids: {json.dumps(ids)}) {{ ... on CategoryType {{ name }} }} }}"


def _sync_shipped_payload(document: str, username: str) -> JSONObject:
    """The actual shipped sync response, checked against a transport-independent oracle."""
    client = Client()
    client.force_login(get_user_model().objects.get(username=username))
    return graphql_payload(document, client=client)


def _expected_shipped_payload(shape: str) -> JSONObject:
    """The shipped non-staff policy, derived from model privacy rather than either view."""
    categories = list(Category.objects.order_by("pk"))
    public_categories = [category for category in categories if not category.is_private]
    assert public_categories
    assert len(public_categories) < len(categories) < 100
    if shape == "allCategories":
        edges: list[JSONObject] = [{"node": {"name": row.name}} for row in public_categories]
        return {"data": {"allCategories": {"edges": edges}}}
    if shape == "allItems":
        visible_items = list(
            Item.objects.filter(is_private=False, category__is_private=False)
            .select_related("category")
            .order_by("pk"),
        )
        assert 0 < len(visible_items) < 100
        assert len(visible_items) < Item.objects.count()
        item_edges: list[JSONObject] = [
            {"node": {"name": item.name, "category": {"name": item.category.name}}}
            for item in visible_items
        ]
        return {"data": {"allItems": {"edges": item_edges}}}
    if shape == "node":
        return {"data": {"node": None}}
    assert shape == "nodes"
    nodes: list[JSONObject | None] = [
        None if category.is_private else {"name": category.name} for category in categories
    ]
    return {"data": {"nodes": nodes}}


async def _async_payload(
    schema: strawberry.Schema,
    document: str,
    *,
    client: AsyncClient | None = None,
) -> JSONObject:
    """POST ``document`` against ``schema`` on the async package view at ``/graphql-async/``."""
    with _MOUNT.serving(schema):
        res = await AsyncTestClient(client=client).query(
            document,
            assert_no_errors=False,
            url="/graphql-async/",
        )
    assert res.response.status_code == 200
    return response_json(res.response)


@pytest.mark.parametrize(
    "shape",
    [
        "allCategories",
        "allItems",
        "node",
        "nodes",
    ],
)
@pytest.mark.parametrize(
    "username",
    [
        "regular_1",
        "view_category_1",
        "view_item_1",
        "view_property_1",
        "view_entry_1",
    ],
)
@pytest.mark.django_db(transaction=True)
async def test_async_view_serves_the_shipped_permission_hooks_the_sync_verdict(
    username: str,
    shape: str,
) -> None:
    """A shipped hook calling ``user.has_perm`` answers on the async view as on the sync one.

    Every shipped products hook asks a non-staff session ``has_perm``, which loads
    the permission cache from the database. The async view runs that sync hook in a
    worker thread, so each non-staff seeded user gets the sync view's rows - the
    hidden category's ``node`` stays ``null`` and ``nodes`` nulls only the private
    rows - rather than a masked ``SynchronousOnlyOperation``. Both views must
    independently match the ORM-derived public rows, so shared empty/leaking
    results cannot satisfy the parity claim.
    """
    await sync_to_async(services.seed_data)(1)
    await sync_to_async(services.create_users)(1)
    document = await sync_to_async(_shipped_document)(shape)
    expected = await sync_to_async(_expected_shipped_payload)(shape)
    user = await get_user_model().objects.aget(username=username)
    assert read_attr(user, "is_staff") is False
    sync_payload = await sync_to_async(_sync_shipped_payload)(document, username)
    assert sync_payload == expected
    client = AsyncClient()
    await client.aforce_login(user)

    payload = await _async_payload(config_schema.schema, document, client=client)

    assert payload == expected


def _public_items_when_any_is_private(
    _cls: type[DjangoType],
    queryset: QuerySet[Item],
    _info: strawberry.Info[object, object],
) -> QuerySet[Item]:
    """A child hook that reads the database (``.exists()``) before it narrows."""
    if Item.objects.filter(is_private=True).exists():
        return queryset.filter(is_private=False)
    return queryset


def _cold_planned_child_schema() -> strawberry.Schema:
    """Two optimized roots over a default-hooked type whose planned child hook reads the DB.

    The root type keeps the identity ``get_queryset``, so the only consumer code a
    request runs is the child's hook, and it runs while the walker BUILDS the plan
    (``django_strawberry_framework/optimizer/walker.py::_build_child_queryset``). The
    hook's ``.exists()`` makes the plan uncacheable, so every request builds it cold:
    ``categories`` through the list root's middleware plan, ``categoriesConnection``
    through the connection pipeline's own plan step.
    """
    registry.clear()
    make_django_type(
        "ColdChildItemType",
        Item,
        ("id", "name"),
        node=False,
        namespace_extra={"get_queryset": classmethod(_public_items_when_any_is_private)},
    )

    class ColdRootCategoryType(DjangoType):
        class Meta:
            model = Category
            fields = ("id", "name", "items")
            interfaces = (relay.Node,)

    finalize_django_types()

    @strawberry.type
    class Query:
        categories: list[ColdRootCategoryType] = DjangoListField(ColdRootCategoryType)
        categories_connection: DjangoConnection[ColdRootCategoryType] = DjangoConnectionField(
            ColdRootCategoryType,
        )

    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        extensions=[lambda: optimizer],
    )


def _cold_served_names(payload: JSONObject, root: str) -> list[str]:
    """Every child item name ``payload`` serves under ``root``, sorted."""
    data = json_object(payload, "data")
    parents = (
        json_list(data, root)
        if root == "categories"
        else [json_object(edge, "node") for edge in json_list(data, root, "edges")]
    )
    return sorted(
        json_str(row, "name") for parent in parents for row in json_list(parent, "items")
    )


@pytest.mark.parametrize(
    "root",
    [
        pytest.param("categories", id="list-root-middleware-plan"),
        pytest.param("categoriesConnection", id="connection-pipeline-plan"),
    ],
)
@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("private_registry")
async def test_async_view_builds_a_cold_plan_whose_child_hook_reads_the_database(
    root: str,
) -> None:
    """A planned child's DB-reading hook runs while the plan is built, off the event loop.

    The verdict equals the sync view's on the same schema: the hook hides the private
    items, every public one is served, and no error is masked.
    """
    await sync_to_async(services.seed_data)(1)
    schema = await sync_to_async(_cold_planned_child_schema)()
    selection = "name items { name }"
    document = (
        f"{{ categories {{ {selection} }} }}"
        if root == "categories"
        else f"{{ categoriesConnection {{ edges {{ node {{ {selection} }} }} }} }}"
    )
    expected = await sync_to_async(_post_visibility_query)(schema, document)
    assert "errors" not in expected, expected
    public_names = await sync_to_async(
        lambda: sorted(Item.objects.filter(is_private=False).values_list("name", flat=True)),
    )()
    assert _cold_served_names(expected, root) == public_names

    payload = await _async_payload(schema, document)

    assert payload == expected
