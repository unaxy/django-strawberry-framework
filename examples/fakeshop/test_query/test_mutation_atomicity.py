"""Live HTTP acceptance for the mutation transaction that spans response completion.

``DjangoSchema``'s execution context holds each generated top-level mutation field's
write transaction open through value completion. A completion error rolls that
field's write back regardless of where GraphQL propagates the null.

The trigger requires a row that can be written but not serialized back. Normal
ORM writes can't produce one, so the tests corrupt the DB directly with raw
SQL: a ``created_date`` that hydrates to ``None`` on refetch or snapshot (no
exception, so nothing fails at write time) only fails at completion as
``Cannot return null for non-nullable field ...createdDate`` - by which point
the create/update/delete side effect must ROLL BACK, not stay committed. The
stored corruption is vendor-shaped (``_corrupt_created_date``); the hydrated
value, the failing field and the rollback assertion are identical on both.

The assertions encode the shipped contract (no 500, the completion error is surfaced, the
write rolled back).
The success-side contract (a serializable payload still commits, and serial
top-level mutation fields keep independent transactions) is pinned alongside, as is the
mutation root's ``__typename`` meta-field, which carries no mutation class and resolves
as a plain field, and the refusal of a generated mutation that a plain
``strawberry.Schema`` serves, or that a ``DjangoSchema`` reaches with no window open
(on a namespace type a plain root field returns, or under an execution context not
derived from ``DjangoMutationExecutionContext``).
What the transaction reads and leaves behind is pinned over the shipped schema too: a relation
target another connection hides while the write waits for its row lock is refused as a hidden
one is, and an async write is committed, whole, before the next request reads.
Async colour uses a module-local ``/graphql-async/`` mount (``graphql_client.py``'s posts
are sync-only).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING

import pytest
import strawberry
from apps.products import models
from apps.products import schema as products_schema
from apps.products.services import create_users, seed_cascade_split, seed_data
from asgiref.sync import sync_to_async
from config import schema as config_schema
from django.apps import apps
from django.contrib.auth.models import Permission, User
from django.db import connection
from django.db.backends.utils import CursorWrapper
from django.test import AsyncClient, Client, override_settings
from django.urls import path
from graphql_client import (
    JSONObject,
    RecordCompiledSql,
    SchemaMount,
    graphql_payload,
    json_at,
    json_list,
    read_attr,
    response_json,
    schema_view,
    table_reads,
)
from strawberry.schema.schema import StrawberryGraphQLCoreExecutionContext

from django_strawberry_framework import DjangoMutationField, DjangoSchema, strawberry_config
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import AsyncTestClient, TestClient
from django_strawberry_framework.testing.relay import global_id_for
from tests._idioms import hidden_while_waited_on, saved_pk

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedASGIResponse, _MonkeyPatchedWSGIResponse

_UPDATE_ITEM = """
mutation($id: ID!, $d: ItemPartialInput!) {
  updateItem(id: $id, data: $d) {
    node {
      id
      name
      category { id name createdDate updatedDate }
    }
    errors { field messages }
  }
}
"""

_DELETE_ITEM_OWN_SCALAR = """
mutation($id: ID!) {
  deleteItem(id: $id) {
    node {
      id
      name
      createdDate
    }
    errors { field messages }
  }
}
"""

_CREATE_ITEM = """
mutation($d: ItemInput!) {
  createItem(data: $d) {
    node {
      id
      name
      category { id name createdDate updatedDate }
    }
    errors { field messages }
  }
}
"""

_DELETE_ITEM = """
mutation($id: ID!) {
  deleteItem(id: $id) {
    node {
      id
      name
      category { id name createdDate updatedDate }
    }
    errors { field messages }
  }
}
"""

# Two serial top-level fields in ONE operation: the GraphQL spec executes them
# serially, and each generated field gets its OWN completion-spanning
# transaction - the first field's outcome must not couple to the second's.
_TWO_UPDATES = """
mutation($idA: ID!, $dA: ItemPartialInput!, $idB: ID!, $dB: ItemPartialInput!) {
  first: updateItem(id: $idA, data: $dA) {
    node { id name }
    errors { field messages }
  }
  second: updateItem(id: $idB, data: $dB) {
    node { id name category { createdDate } }
    errors { field messages }
  }
}
"""


def _login_with_perm(username: str, *codenames: str) -> Client:
    user = User.objects.get(username=username)
    for codename in codenames:
        permission = Permission.objects.get(codename=codename, content_type__app_label="products")
        user.user_permissions.add(permission)
    client = Client()
    client.force_login(User.objects.get(username=user.username))
    return client


def _global_id(type_name: str, pk: int) -> str:
    """Mint the id from the finalized primary type rather than an assumed strategy."""
    type_cls = registry.get(apps.get_model(type_name))
    assert type_cls is not None, type_name
    return global_id_for(type_cls, pk)


_VALID_DATE = "2026-01-02 03:04:05"


@pytest.fixture(autouse=True)
def _restore_created_date_columns(transactional_db: None) -> Iterator[None]:
    """A PostgreSQL corruption probe restores the nullability it found before it ran."""
    del transactional_db
    original_nullability: dict[str, bool] = {}
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            for table in ("products_category", "products_item"):
                columns: list[object] = connection.introspection.get_table_description(
                    cursor,
                    table,
                )
                created_column = next(
                    column for column in columns if read_attr(column, "name") == "created_date"
                )
                nullable = read_attr(created_column, "null_ok")
                assert isinstance(nullable, bool), nullable
                original_nullability[table] = nullable
    try:
        yield
    finally:
        repair_statements = {
            "products_category": (
                "UPDATE products_category SET created_date = %s WHERE created_date IS NULL"
            ),
            "products_item": (
                "UPDATE products_item SET created_date = %s WHERE created_date IS NULL"
            ),
        }
        with connection.cursor() as cursor:
            for table, was_nullable in original_nullability.items():
                if not was_nullable:
                    cursor.execute(
                        repair_statements[table],
                        (_VALID_DATE,),
                    )
                    cursor.execute(f"ALTER TABLE {table} ALTER COLUMN created_date SET NOT NULL")


def _first_column(cursor: CursorWrapper) -> object:
    """The first column of the first row the cursor's last statement returned."""
    row: tuple[object, ...] = next(iter(cursor))
    return row[0]


def _update_raw(sql: str, params: tuple[str | int | None, ...]) -> int:
    """Rewrite an existing seeded row and return its unchanged key through ``RETURNING``."""
    with connection.cursor() as cursor:
        cursor.execute(sql, params)
        pk = _first_column(cursor)
    assert isinstance(pk, int), pk
    return pk


def _corrupt_created_date(table: str) -> str | None:
    """Return the value to store so ``table``'s ``created_date`` hydrates to ``None``.

    SQLite stores datetimes as text and hydrates an unparsable string to
    ``None``. Postgres type-checks the column, so the equivalent stored value is
    a real ``NULL``; ``created_date`` is declared NOT NULL, so relax that first.
    Both vendors then hand the ORM the same ``None`` and fail the same
    non-nullable ``createdDate`` at response completion.
    """
    if connection.vendor == "sqlite":
        return "not-a-date"
    with connection.cursor() as cursor:
        cursor.execute(f"ALTER TABLE {table} ALTER COLUMN created_date DROP NOT NULL")
    return None


def _post_update(
    client: Client,
    item_pk: int,
    *,
    query: str = _UPDATE_ITEM,
    name: str,
) -> _MonkeyPatchedWSGIResponse:
    res = TestClient(client=client).query(
        query,
        variables={"id": _global_id("products.item", item_pk), "d": {"name": name}},
        assert_no_errors=False,
    )
    return res.response


def _post_create(client: Client, category_pk: int) -> _MonkeyPatchedWSGIResponse:
    res = TestClient(client=client).query(
        _CREATE_ITEM,
        variables={
            "d": {
                "name": "create-post-corruption",
                "categoryId": _global_id("products.category", category_pk),
            },
        },
        assert_no_errors=False,
    )
    return res.response


def _post_delete(client: Client, item_pk: int) -> _MonkeyPatchedWSGIResponse:
    res = TestClient(client=client).query(
        _DELETE_ITEM,
        variables={"id": _global_id("products.item", item_pk)},
        assert_no_errors=False,
    )
    return res.response


def _prepare_category(name: str, *, position: int = 0, corrupt: bool = False) -> int:
    """Rewrite a service-seeded category; ``corrupt=True`` plants an un-hydratable date.

    A corrupt date hydrates to ``None`` on refetch (no exception, nothing rolls
    back at write time) and only fails later, completing the non-nullable
    ``createdDate``. ``is_private`` is bound as a real Python ``bool`` so the
    parameter matches Postgres' ``boolean`` column as well as SQLite's.
    """
    pk = saved_pk(models.Category.objects.order_by("pk")[position])
    created_date = _corrupt_created_date("products_category") if corrupt else _VALID_DATE
    return _update_raw(
        """
        UPDATE products_category
        SET name = %s, description = %s, is_private = %s, created_date = %s, updated_date = %s
        WHERE id = %s
        RETURNING id
        """,
        (
            name,
            "service-seeded category",
            False,
            created_date,
            _VALID_DATE,
            pk,
        ),
    )


def _prepare_item(
    name: str,
    category_pk: int,
    *,
    position: int = 0,
    corrupt: bool = False,
) -> int:
    """Rewrite a service-seeded item; raw SQL is reserved for the corrupt date."""
    pk = saved_pk(models.Item.objects.order_by("pk")[position])
    created_date = _corrupt_created_date("products_item") if corrupt else _VALID_DATE
    return _update_raw(
        """
        UPDATE products_item
        SET name = %s, description = %s, category_id = %s, is_private = %s,
            created_date = %s, updated_date = %s
        WHERE id = %s
        RETURNING id
        """,
        (
            name,
            "service-seeded item",
            category_pk,
            False,
            created_date,
            _VALID_DATE,
            pk,
        ),
    )


def _stored_item_name(item_pk: int) -> str:
    with connection.cursor() as cursor:
        cursor.execute("SELECT name FROM products_item WHERE id = %s", (item_pk,))
        name = _first_column(cursor)
    assert isinstance(name, str), name
    return name


def _completion_failure(
    response: _MonkeyPatchedWSGIResponse | _MonkeyPatchedASGIResponse,
    root: str,
    *field_path: str,
) -> JSONObject:
    """Require the intended completion failure rather than any error before the write."""
    assert response.status_code == 200
    payload = response_json(response)
    errors = json_list(payload, "errors")
    assert len(errors) == 1, payload
    assert json_at(errors[0], "message") == "An unexpected error occurred.", payload
    assert json_at(errors[0], "path") == [root, "node", *field_path], payload
    assert json_at(payload, "data", root, "node") is None, payload
    return payload


@pytest.mark.django_db(transaction=True)
def test_update_does_not_commit_when_response_completion_fails() -> None:
    """An update whose response can't be serialized must roll back, not commit a partial write."""
    create_users(1)
    seed_data(2)
    client = _login_with_perm("view_item_1", "view_category", "change_item")

    # A category whose `created_date` cannot round-trip: it hydrates to None on
    # refetch (no exception), then fails the non-nullable `createdDate` at completion.
    category_pk = _prepare_category("raw-update-bad-date-category", corrupt=True)
    item_pk = _prepare_item("raw-bad-date-item", category_pk)

    response = _post_update(client, item_pk, name="post-corruption-update")

    _completion_failure(response, "updateItem", "category", "createdDate")

    # ...but the write must NOT have committed: the row keeps its original name.
    assert _stored_item_name(item_pk) == "raw-bad-date-item"


@pytest.mark.django_db(transaction=True)
def test_delete_does_not_commit_when_own_scalar_response_completion_fails() -> None:
    """A delete selecting a corrupt scalar on the deleted object ITSELF must roll back.

    Distinct from the relation-path tests: here the completion failure is on the
    target row's OWN non-nullable ``createdDate`` (the corrupt date lives on the
    ITEM, hydrating to ``None`` in the pre-delete snapshot), so the failing field
    sits directly under the payload's ``node`` slot. Delete is the only operation
    that can surface an own-column corruption at completion: create/update
    ``save()`` writes every column back, so a corrupt own column is refused at
    write time as a NOT NULL constraint envelope instead (itself rolled back).
    """
    create_users(1)
    seed_data(2)
    client = _login_with_perm("staff_1", "delete_item")
    category_pk = _prepare_category("raw-own-scalar-category")
    item_pk = _prepare_item("raw-own-scalar-item", category_pk, corrupt=True)

    res = TestClient(client=client).query(
        _DELETE_ITEM_OWN_SCALAR,
        variables={"id": _global_id("products.item", item_pk)},
        assert_no_errors=False,
    )
    response = res.response

    _completion_failure(response, "deleteItem", "createdDate")
    # The delete rolled back: the row survives.
    with connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM products_item WHERE id = %s", (item_pk,))
        assert _first_column(cursor) == 1


@pytest.mark.django_db(transaction=True)
def test_create_does_not_commit_when_response_completion_fails() -> None:
    """A create whose response can't be serialized must roll back, not leave a row."""
    create_users(1)
    seed_data(2)
    client = _login_with_perm("view_item_1", "add_item")
    category_pk = _prepare_category("raw-create-bad-date-category", corrupt=True)

    response = _post_create(client, category_pk)

    _completion_failure(response, "createItem", "category", "createdDate")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT COUNT(*) FROM products_item WHERE name = %s",
            ("create-post-corruption",),
        )
        created_count = _first_column(cursor)
    assert created_count == 0


@pytest.mark.django_db(transaction=True)
def test_delete_does_not_commit_when_response_completion_fails() -> None:
    """A delete whose response can't be serialized must roll back, not remove the row."""
    create_users(1)
    seed_data(2)
    client = _login_with_perm("staff_1", "delete_item")
    category_pk = _prepare_category("raw-delete-bad-date-category", corrupt=True)
    item_pk = _prepare_item("raw-delete-bad-date-item", category_pk)

    response = _post_delete(client, item_pk)

    _completion_failure(response, "deleteItem", "category", "createdDate")
    with connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM products_item WHERE id = %s", (item_pk,))
        remaining_count = _first_column(cursor)
    assert remaining_count == 1


@pytest.mark.django_db(transaction=True)
def test_successful_update_still_commits_through_the_completion_spanning_transaction() -> None:
    """The completion-spanning transaction COMMITS a cleanly-serializable write.

    The rollback contract's other half: extending the transaction through
    completion must not turn every mutation read-only. A normal update over
    healthy rows completes, returns the success payload, and persists.
    """
    create_users(1)
    seed_data(2)
    client = _login_with_perm("view_item_1", "view_category", "change_item")
    category_pk = _prepare_category("healthy-commit-category")
    item_pk = _prepare_item("healthy-commit-item", category_pk)

    response = _post_update(client, item_pk, name="committed-update")

    payload = response_json(response)
    assert response.status_code == 200
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "updateItem", "errors") == []
    assert _stored_item_name(item_pk) == "committed-update"


@pytest.mark.django_db(transaction=True)
def test_serial_top_level_mutations_keep_independent_transactions() -> None:
    """Two serial top-level mutation fields keep independent transactions.

    The second's completion failure rolls back ONLY the second's write - the first
    field's already-committed transaction survives.
    """
    create_users(1)
    seed_data(2)
    client = _login_with_perm("view_item_1", "view_category", "change_item")
    healthy_category_pk = _prepare_category("serial-healthy-category")
    corrupt_category_pk = _prepare_category("serial-corrupt-category", position=1, corrupt=True)
    first_pk = _prepare_item("serial-first-item", healthy_category_pk)
    second_pk = _prepare_item("serial-second-item", corrupt_category_pk, position=1)

    res = TestClient(client=client).query(
        _TWO_UPDATES,
        variables={
            "idA": _global_id("products.item", first_pk),
            "dA": {"name": "serial-first-updated"},
            "idB": _global_id("products.item", second_pk),
            "dB": {"name": "serial-second-updated"},
        },
        assert_no_errors=False,
    )

    payload = _completion_failure(res.response, "second", "category", "createdDate")
    # The second field's completion failed (its category createdDate is corrupt);
    # the non-nullable error null-bubbles to the nearest nullable ancestor - the
    # payload's `node` slot - and surfaces as a top-level error...
    # ...and only ITS write rolled back; the first field committed independently.
    assert json_at(payload, "data", "first", "node", "name") == "serial-first-updated"
    assert _stored_item_name(first_pk) == "serial-first-updated"
    assert _stored_item_name(second_pk) == "serial-second-item"


@pytest.mark.django_db
def test_mutation_root_typename_meta_field_resolves() -> None:
    """``mutation { __typename }`` resolves the root meta-field, which names no mutation class."""
    res = TestClient(client=Client()).query("mutation { __typename }", assert_no_errors=False)

    assert res.response.status_code == 200
    assert response_json(res.response) == {"data": {"__typename": "Mutation"}}


_MOUNT = SchemaMount(__name__, async_route="graphql-async/")


#: Serve fakeshop's composed ``Query`` / ``Mutation`` through a plain ``strawberry.Schema``.
_plain_schema_graphql_view = schema_view(
    lambda: strawberry.Schema(
        query=config_schema.Query,
        mutation=config_schema.Mutation,
        config=strawberry_config(),
    ),
)


@strawberry.type(name="ItemWrites")
class _ItemWrites:
    """A namespace type holding fakeshop's generated ``updateItem`` off the root ``Mutation``."""

    update_item = DjangoMutationField(products_schema.UpdateItem)


@strawberry.type(name="Mutation")
class _NamespacedMutation:
    """A root ``Mutation`` reaching ``updateItem`` only through its ``items`` namespace."""

    @strawberry.field
    def items(self) -> _ItemWrites:
        return _ItemWrites()


#: A ``DjangoSchema`` serving ``updateItem`` on the namespace type. Masking is off so the
#: refusal travels as raised, as it does from the plain schema, which installs no policy.
_namespaced_graphql_view = schema_view(
    lambda: DjangoSchema(
        query=config_schema.Query,
        mutation=_NamespacedMutation,
        config=strawberry_config(),
        error_policy={"enabled": False},
    ),
)


#: A ``DjangoSchema`` over fakeshop's ``Mutation`` with Strawberry's own execution context,
#: which no generated-mutation window derives from.
_stock_context_graphql_view = schema_view(
    lambda: DjangoSchema(
        query=config_schema.Query,
        mutation=config_schema.Mutation,
        config=strawberry_config(),
        execution_context_class=StrawberryGraphQLCoreExecutionContext,
        error_policy={"enabled": False},
    ),
)


urlpatterns = [
    *_MOUNT.urlpatterns,
    path("graphql-plain/", _plain_schema_graphql_view),
    path("graphql-namespaced/", _namespaced_graphql_view),
    path("graphql-stock-context/", _stock_context_graphql_view),
]

_NAMESPACED_UPDATE_ITEM = """
mutation($id: ID!, $d: ItemPartialInput!) {
  items {
    updateItem(id: $id, data: $d) {
      node { id name }
      errors { field messages }
    }
  }
}
"""

#: The refusal ``open_write_pipeline`` raises when no generated-mutation window is open.
_NO_WINDOW_REFUSAL = (
    "UpdateItem refuses to write: no generated-mutation transaction is open. "
    "django_strawberry_framework.DjangoSchema opens one for each generated mutation field of "
    "the schema's root Mutation type, through DjangoMutationExecutionContext (or a subclass "
    "passed as execution_context_class=), and holds it open through GraphQL response "
    "completion so a completion failure rolls the write back. Expose the mutation with "
    "DjangoMutationField on the Mutation type of a DjangoSchema(query=..., mutation=...)."
)


def _assert_refused_before_writing(
    client: Client,
    route: str,
    document: str,
    item_pk: int,
    name: str,
) -> None:
    """Post a permitted ``updateItem`` to ``route``: the refusal, and the row keeps ``name``."""
    variables = {"id": _global_id("products.item", item_pk), "d": {"name": "written"}}

    with override_settings(ROOT_URLCONF=__name__):
        res = TestClient(client=client).query(
            document,
            variables=variables,
            assert_no_errors=False,
            url=route,
        )

    payload = response_json(res.response)
    assert payload["data"] is None, payload
    assert [json_at(error, "message") for error in json_list(payload, "errors")] == [
        _NO_WINDOW_REFUSAL,
    ], payload
    assert _stored_item_name(item_pk) == name

    # The remedy the refusal names: the root Mutation field of the shipped DjangoSchema writes.
    remedied = TestClient(client=client).query(_UPDATE_ITEM, variables=variables)
    assert json_at(response_json(remedied.response), "data", "updateItem", "errors") == []
    assert _stored_item_name(item_pk) == "written"


@pytest.mark.django_db(transaction=True)
def test_plain_strawberry_schema_refuses_generated_mutations_before_writing() -> None:
    """A generated mutation served by a plain ``strawberry.Schema`` fails loudly, writing nothing.

    Only ``DjangoSchema``'s execution context holds the write transaction open through
    response completion, so the write pipeline refuses to run under any other schema
    (``django_strawberry_framework/utils/write_transaction.py::open_write_pipeline``):
    the permitted ``updateItem`` is a top-level error naming the fix, and the row keeps
    its name. A plain schema installs no error policy, so the message travels as raised.
    """
    create_users(1)
    seed_data(1)
    client = _login_with_perm("view_item_1", "view_category", "change_item")
    category_pk = _prepare_category("plain-schema-category")
    item_pk = _prepare_item("plain-schema-item", category_pk)

    _assert_refused_before_writing(
        client,
        "/graphql-plain/",
        _UPDATE_ITEM,
        item_pk,
        "plain-schema-item",
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("route", "document"),
    [
        pytest.param("/graphql-namespaced/", _NAMESPACED_UPDATE_ITEM, id="namespace-type"),
        pytest.param("/graphql-stock-context/", _UPDATE_ITEM, id="stock-execution-context"),
    ],
)
def test_a_django_schema_with_no_generated_mutation_window_refuses_before_writing(
    route: str,
    document: str,
) -> None:
    """A ``DjangoSchema`` that opens no window for a generated mutation refuses it, naming why.

    The window is opened by ``DjangoMutationExecutionContext`` for a generated field of the
    root ``Mutation`` type, so ``updateItem`` on a namespace type a plain root field
    returns, or under an execution context not derived from it, reaches the pipeline
    with none open. The refusal names
    that requirement, a generated field of a ``DjangoSchema``'s root ``Mutation`` type
    under ``DjangoMutationExecutionContext`` or a subclass, and the row keeps its name.
    """
    create_users(1)
    seed_data(1)
    client = _login_with_perm("view_item_1", "view_category", "change_item")
    label = route.strip("/")
    category_pk = _prepare_category(f"{label}-category")
    item_pk = _prepare_item(f"{label}-item", category_pk)

    _assert_refused_before_writing(client, route, document, item_pk, f"{label}-item")


@pytest.mark.pg
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("create", "input_type"),
    [
        pytest.param("createItem", "ItemInput", id="model"),
        pytest.param("createItemViaForm", "ItemModelFormInput", id="form"),
        pytest.param("createItemViaSerializer", "ItemSerializerInput", id="serializer"),
    ],
)
def test_a_category_hidden_while_its_lock_waited_is_refused_as_a_hidden_one(
    create: str,
    input_type: str,
) -> None:
    """A create re-reads its category's visibility once it holds the category's row lock.

    Another connection holds the row as the request names it, and commits ``is_private`` once
    the request waits on that lock. The locked read still returns the row, its visibility
    subquery keeping the snapshot from before the wait; the read after it does not. The answer
    is byte for byte the one the same request gets once the category is hidden outright.
    """
    create_users(1)
    category = seed_cascade_split()["public_cat"]
    client = _login_with_perm("view_item_1", "add_item")
    variables = {
        "d": {
            "name": "linked-mid-lock",
            "categoryId": _global_id("products.category", saved_pk(category)),
        },
    }
    document = (
        f"mutation($d: {input_type}!) {{ {create}(data: $d) {{ "
        "node { name } errors { field path messages codes } } }"
    )

    with hidden_while_waited_on(models.Category, saved_pk(category)):
        hidden_mid_lock = graphql_payload(document, client=client, variables=variables)
    hidden_outright = graphql_payload(document, client=client, variables=variables)

    error = {
        "field": "categoryId",
        "path": ["categoryId"],
        "messages": ["Invalid id for relation 'categoryId'."],
        "codes": ["invalid"],
    }
    assert hidden_mid_lock == {"data": {create: {"node": None, "errors": [error]}}}
    assert hidden_outright == hidden_mid_lock
    assert not models.Item.objects.filter(name="linked-mid-lock").exists()


async def _post_async(
    query: str,
    *,
    variables: Mapping[str, object] | None = None,
    client: AsyncClient | None = None,
) -> _MonkeyPatchedASGIResponse:
    """POST ``query`` against the shipped schema over ``/graphql-async/``."""
    with _MOUNT.serving(config_schema.schema):
        result = await AsyncTestClient(client=client).query(
            query,
            variables=variables,
            assert_no_errors=False,
            url="/graphql-async/",
        )
    return result.response


async def _async_client_with_perm(username: str, *codenames: str) -> AsyncClient:
    def _login() -> Client:
        return _login_with_perm(username, *codenames)

    await sync_to_async(_login)()
    user = await sync_to_async(User.objects.get)(username=username)
    client = AsyncClient()
    await sync_to_async(client.force_login)(user)
    return client


@pytest.mark.django_db(transaction=True)
async def test_update_does_not_commit_when_response_completion_fails_over_graphql_async() -> None:
    """Async ``updateItem`` whose response can't be serialized must roll back."""
    await sync_to_async(create_users)(1)
    await sync_to_async(seed_data)(2)
    client = await _async_client_with_perm("view_item_1", "view_category", "change_item")

    def _seed() -> int:
        category_pk = _prepare_category("async-raw-update-bad-date-category", corrupt=True)
        return _prepare_item("async-raw-bad-date-item", category_pk)

    item_pk = await sync_to_async(_seed)()
    response = await _post_async(
        _UPDATE_ITEM,
        client=client,
        variables={
            "id": _global_id("products.item", item_pk),
            "d": {"name": "async-post-corruption-update"},
        },
    )

    _completion_failure(response, "updateItem", "category", "createdDate")
    stored = await sync_to_async(_stored_item_name)(item_pk)
    assert stored == "async-raw-bad-date-item"


@pytest.mark.django_db(transaction=True)
async def test_successful_update_still_commits_over_graphql_async() -> None:
    """A serializable async ``updateItem`` still commits through completion."""
    await sync_to_async(create_users)(1)
    await sync_to_async(seed_data)(2)
    client = await _async_client_with_perm("view_item_1", "view_category", "change_item")

    def _seed() -> int:
        category_pk = _prepare_category("async-healthy-commit-category")
        return _prepare_item("async-healthy-commit-item", category_pk)

    item_pk = await sync_to_async(_seed)()
    response = await _post_async(
        _UPDATE_ITEM,
        client=client,
        variables={
            "id": _global_id("products.item", item_pk),
            "d": {"name": "async-committed-update"},
        },
    )

    payload = response_json(response)
    assert response.status_code == 200
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "updateItem", "errors") == []
    stored = await sync_to_async(_stored_item_name)(item_pk)
    assert stored == "async-committed-update"


@pytest.mark.django_db(transaction=True)
async def test_a_read_after_an_async_create_runs_its_own_plan_and_answers_the_written_row(
    record_compiled_sql: RecordCompiledSql,
) -> None:
    """An async write leaves the next request over the served schema nothing but its row.

    One client reads its items, creates one, and reads again: the second read runs the first
    one's statements, one for the items and one for their visible categories, and answers the
    same rows with the created one, its category resolved, added.
    """
    await sync_to_async(create_users)(1)
    category = (await sync_to_async(seed_cascade_split)())["public_cat"]
    client = await _async_client_with_perm("view_item_1", "add_item")
    read = "{ allItems(orderBy: [{ name: ASC }]) { edges { node { name category { name } } } } }"
    recorded = record_compiled_sql("products_")

    before = response_json(await _post_async(read, client=client))
    read_statements = list(recorded)
    created = response_json(
        await _post_async(
            "mutation($d: ItemInput!) { createItem(data: $d) { node { name category { name } } "
            "errors { field messages } } }",
            client=client,
            variables={
                "d": {
                    "name": "zzz_written_async",
                    "categoryId": _global_id("products.category", saved_pk(category)),
                },
            },
        ),
    )
    recorded.clear()
    after = response_json(await _post_async(read, client=client))

    def rows(*names: str) -> JSONObject:
        nodes = [{"name": name, "category": {"name": category.name}} for name in names]
        return {"data": {"allItems": {"edges": [{"node": node} for node in nodes]}}}

    assert before == rows("zzz_item_under_public")
    node = {"name": "zzz_written_async", "category": {"name": category.name}}
    assert created == {"data": {"createItem": {"node": node, "errors": []}}}
    assert after == rows("zzz_item_under_public", "zzz_written_async")
    assert table_reads(read_statements, "products_item", "products_category") == {
        "products_item": 1,
        "products_category": 1,
    }, read_statements
    assert recorded == read_statements
