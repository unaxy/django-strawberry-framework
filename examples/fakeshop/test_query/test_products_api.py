"""Live GraphQL HTTP tests for products reads, mutations, permissions, optimization, and request parsing.

Mirrors ``test_library_api.py``'s harness. Exercises the products schema
wired in ``apps.products.schema`` end to end:

* optimizer SQL-shape contracts that are reachable through the real
  products GraphQL API;
* the per-field ``check_name_permission`` gate on ``CategoryFilter`` (a
  spec-027 filter permission hook) -- including that the
  gate fires for NON-``exact`` lookups (``iContains``),
  not just ``exact``, that only a ``None`` / ``True`` return allows (an allowing
  gate firing once per request), and that an ``async def`` gate is refused
  unawaited;
* own-PK Relay ``GlobalID`` filtering (``id: { in: [...] }``), since the
  products types declare ``interfaces = (relay.Node,)``;
* ``RelatedFilter`` traversal (``Item.category``) via the nested
  GlobalID input;
* flat ``EntryFilter.property`` leaves (``propertyName``,
  ``propertyCategoryName``, ``propertyCategoryDescription``) answering like
  their nested twins inside the declaration's explicit ``queryset=``, for
  anonymous and staff;
* relation keys through a declared hop (``entriesId``, ``propertyId``)
  answering ``isNull`` and GlobalID membership over the rows the viewer
  sees, a hidden related row answering like an absent one;
* a save-time Django ``ValidationError`` from ``Item.save()`` / ``delete()``
  answered by every ``Item`` write mutation (model, form, serializer) with the
  ``name``-keyed ``FieldError`` envelope and nothing written;
* a prefixed ``ModelForm`` (a class-level ``prefix``, a ``get_form_kwargs``
  ``prefix=``, a ``get_form`` that re-keys the data itself) binding every value the
  client sent and answering an explicit ``null`` on ``description`` / ``isPrivate`` /
  a required ``attachment`` as the unprefixed form does;
* an ``Item`` update (every flavor) or delete whose located row is deleted after
  authorization answered with the in-band ``conflict`` envelope and rolled back, a
  ``createItem`` on a request with no ``user`` at all denied with nothing written, as is
  a signed-out caller's write on every flavor whatever the auth backend grants,
  and a single-table update saving with ``update_fields=None``;
* a ``DoesNotExist`` escaping the write propagated while the located row is present, a
  saved row vanishing before the re-fetch answered ``conflict``, a soft-delete
  ``delete()`` returning ``None`` trusted as success, and an ``ItemType.get_queryset``
  switching aliases refused.

Form-mutation async colour uses a module-local ``/graphql-async/`` mount
(``graphql_client.py``'s posts are sync-only).

Per AGENTS.md, the catalog is seeded via ``services.seed_data`` and the auth
user via ``services.create_users`` -- never hand-rolled. Faker-generated names
vary per provider set, so assertions are data-driven: the expected rows are
derived from the seeded data (or from the equivalent ORM query) and compared
against the GraphQL result, which both pins the filter behaviour and stays
robust across Faker versions.
"""

import contextlib
import json
import string
from collections.abc import Callable, Generator
from pathlib import Path
from typing import NamedTuple

import pytest
from apps.products import models
from apps.products import schema as products_schema
from apps.products.filters import CategoryFilter
from apps.products.forms import REJECTED_ITEM_NAME
from apps.products.serializers import (
    REJECTED_RENAMED_DISPLAY_NAME,
    REJECTED_SERIALIZER_ITEM_NAME,
)
from apps.products.services import create_users, seed_cascade_split, seed_data
from asgiref.sync import sync_to_async
from config import schema as config_schema
from django.apps import apps
from django.contrib.auth.backends import BaseBackend
from django.contrib.auth.models import Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, transaction
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.backends.signals import connection_created
from django.db.models import Exists, OuterRef, QuerySet
from django.db.models.fields.files import FieldFile
from django.db.models.signals import post_save, pre_save
from django.test import AsyncClient, Client, override_settings
from django.test.utils import CaptureQueriesContext
from graphql_client import (
    CONFLICT_ERRORS,
    DeleteAfterAuthorization,
    JSONObject,
    SchemaMount,
    captured_sql,
    json_at,
    json_list,
    json_object,
    json_str,
    middleware,
    middleware_without_debug_toolbar,
    post_lock_rereads,
    response_json,
    select_tables_after_last_delete,
    statement_counts,
    statement_shapes,
    statement_shapes_after_last_delete,
    statement_table,
    table_reads,
    tables_named,
)
from graphql_client import assert_graphql_data as _assert_graphql_data
from graphql_client import assert_graphql_success as _graphql_data
from graphql_client import graphql_payload as _graphql_payload
from graphql_client import post_graphql as _post_graphql
from graphql_client import post_graphql_raw as _post_graphql_raw
from strawberry import relay
from strawberry.relay.utils import SliceMetadata
from typing_extensions import override

from django_strawberry_framework import DjangoMutation
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import AsyncTestClient, TestClient
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils.permissions import _GATE_ASYNC_RECOURSE
from tests._idioms import NULL_IS_PRIVATE_ERROR
from tests._info import unread_info

#: Settings that open the spec-048 error policy's pass-through gate for ONE live
#: request. ``settings.DEBUG`` is the gate, and on this tier it is the only
#: reachable instrument - the project schema is constructed by the app, not by the
#: test. Fakeshop's shipped settings also wire django-debug-toolbar behind
#: ``DEBUG``, so the toolbar middleware is dropped for the duration: left in, it
#: would try to inject a panel referencing the ``djdt`` routes that ``config.urls``
#: computed under the ambient ``DEBUG=False`` and fail the request for a reason
#: that has nothing to do with the row. Dropping the middleware is the deterministic
#: form of that - the toolbar's own show-gate is memoized per process, so overriding
#: its callback would not reliably take effect.
_ERROR_POLICY_PASS_THROUGH = {"DEBUG": True, "MIDDLEWARE": middleware_without_debug_toolbar()}

#: Every products table a catalog request can read, and none of them read.
_PRODUCTS_TABLES = (
    "products_category",
    "products_item",
    "products_entry",
    "products_property",
    "products_itemhold",
)
_NO_PRODUCTS_READS = dict.fromkeys(_PRODUCTS_TABLES, 0)

#: The shipped ``Category.name`` gates' denials, one per gate, so a request routed to
#: the wrong gate (a filter denied by the order gate) fails the exact match.
_FILTER_GATE_DENIAL = "You must be a staff user to filter by Category name."
_ORDER_GATE_DENIAL = "You must be a staff user to order by Category name."

#: Settings that serve requests carrying no ``request.user`` at all.
_NO_AUTHENTICATION_MIDDLEWARE = {
    "MIDDLEWARE": [entry for entry in middleware() if "AuthenticationMiddleware" not in entry],
}


def _read_all(handle: FieldFile) -> bytes:
    """Every byte of an opened stored file, joined from its chunks."""
    return b"".join(handle.chunks())


def _staff_client() -> Client:
    """Log in the seeded ``staff_1`` user (``is_staff=True``) created by ``create_users``."""
    create_users(1)
    client = Client()
    client.force_login(User.objects.get(username="staff_1"))
    return client


def _global_id(type_name: str, pk: object) -> str:
    """Mint the id the currently finalized primary type emits for this model label."""
    assert pk is not None, "a GlobalID names a saved row"
    type_cls = registry.get(apps.get_model(type_name))
    assert type_cls is not None, type_name
    return global_id_for(type_cls, pk)


def _login_with_perm(username: str, *codenames: str) -> Client:
    """Log in a seeded ``create_users(1)`` user after granting explicit products perms.

    The faithful exercise of the default ``DjangoModelPermission`` (spec-036
    Decision 15): no ``create_users`` user holds ``add`` / ``change`` /
    ``delete`` by default and ``staff_1`` is ``is_staff=True`` but NOT a superuser,
    so a permitted caller must obtain the model perm in-test. Granting the explicit
    ``Permission`` (the ``services.create_users`` ``Permission.objects.get(
    codename=..., content_type__app_label="products")`` idiom) exercises the
    codename check exactly - a superuser would pass via the superuser
    short-circuit and never test the codename path. The user is re-fetched from the
    DB after the grant so the per-request permission cache is not stale.
    """
    user = User.objects.get(username=username)
    for codename in codenames:
        perm = Permission.objects.get(codename=codename, content_type__app_label="products")
        user.user_permissions.add(perm)
    user = User.objects.get(username=user.username)  # drop the stale perm cache
    client = Client()
    client.force_login(user)
    return client


# The live mutation query strings (the wire contract the SDL renders):
# createItem(data: ItemInput!), updateItem(id: ID!, data: ItemPartialInput!),
# deleteItem(id: ID!), createCategory(data: CategoryInput!). ``id`` is the raw
# ``ID!`` GlobalID string (server-side-decoded - the DjangoNodeField precedent).
_CREATE_ITEM = (
    "mutation($d: ItemInput!) { createItem(data: $d) { "
    "node { name category { name } } errors { field messages } } }"
)
_UPDATE_ITEM = (
    "mutation($id: ID!, $d: ItemPartialInput!) { updateItem(id: $id, data: $d) { "
    "node { name } errors { field messages codes } } }"
)
_DELETE_ITEM = (
    "mutation($id: ID!) { deleteItem(id: $id) { "
    "node { id name category { name } } errors { field messages } } }"
)
_CREATE_CATEGORY = (
    "mutation($d: CategoryInput!) { createCategory(data: $d) { "
    "node { name } errors { field messages } } }"
)

# The live serializer-mutation query strings (the wire contract the SDL renders -
# verified: ``createItemViaSerializer(data: ItemSerializerInput!)``,
# ``updateItemViaSerializer(id: ID!, data: ItemSerializerPartialInput!)``). The
# generated input exposes ``categoryId`` (the ``category``
# ``PrimaryKeyRelatedField`` reverse map) + ``attachment`` (the ``FileField`` ->
# ``Upload``).
_CREATE_ITEM_VIA_SERIALIZER = (
    "mutation($d: ItemSerializerInput!) { createItemViaSerializer(data: $d) { "
    "node { name category { name } } errors { field messages } } }"
)
_UPDATE_ITEM_VIA_SERIALIZER = (
    "mutation($id: ID!, $d: ItemSerializerPartialInput!) { "
    "updateItemViaSerializer(id: $id, data: $d) { "
    "node { name } errors { field messages } } }"
)

# The renamed-field serializer mutation (spec-039 Decision-13 reverse-map matrix):
# ``RenamedRelationItemSerializer`` renames its scalar (``display_name`` ->
# ``displayName``, source ``name``) and relation (``category_pk`` -> ``categoryPk``,
# source ``category``), so the generated input exposes ``displayName`` / ``categoryPk``
# and the payload errors must key to those WIRE names.
_CREATE_ITEM_VIA_RENAMED_SERIALIZER = (
    "mutation($d: RenamedRelationItemSerializerInput!) { "
    "createItemViaRenamedSerializer(data: $d) { "
    "node { name category { name } } errors { field messages } } }"
)


@pytest.mark.django_db(transaction=True)
def test_create_item_happy_path() -> None:
    """``createItem`` with a permitted caller returns the optimizer-refetched node, no errors.

    Permitted-caller success on the codename path: ``view_item_1`` is granted
    the explicit ``products.add_item`` (NOT a superuser). The payload ``node`` is
    the optimizer re-fetch with the nested ``category { name }`` resolvable, and the
    row persists in the DB after the request.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("view_item_1", "add_item")

    data = _graphql_data(
        _CREATE_ITEM,
        client=client,
        variables={
            "d": {
                "name": "LiveWidget",
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    result = json_at(data, "createItem")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {"name": "LiveWidget", "category": {"name": category.name}}
    created = models.Item.objects.get(name="LiveWidget", category=category)
    assert created.description == ""
    assert created.is_private is False


@pytest.mark.django_db(transaction=True)
def test_create_item_private_row_is_refetched_for_its_author_but_stays_hidden_from_reads() -> None:
    """A permitted caller writing a row their own reads hide still gets it back in the payload.

    `ItemType.get_queryset` hides `is_private` rows from a non-staff viewer, and
    `view_item_1` (granted `add_item`) is exactly such a viewer. The post-write
    re-fetch is by pk WITHOUT the visibility filter, so the payload `node` carries the
    row the caller just wrote and the column really is set in the DB. The must-not is
    the same caller's `allItems` read in the same session, which does NOT list it: the
    write-time re-fetch is an exemption for the actor's own write, never a hole in the
    read-side visibility rule.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("view_item_1", "add_item")

    data = _graphql_data(
        _CREATE_ITEM,
        client=client,
        variables={
            "d": {
                "name": "PrivateLiveWidget",
                "categoryId": _global_id("products.category", category.pk),
                "isPrivate": True,
            },
        },
    )
    result = json_at(data, "createItem")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {
        "name": "PrivateLiveWidget",
        "category": {"name": category.name},
    }
    created = models.Item.objects.get(name="PrivateLiveWidget")
    assert created.is_private is True

    # The same caller's read does not see it: the re-fetch exemption is write-only.
    read = _graphql_data(
        "{ allItems { edges { node { name } } } }",
        client=client,
    )
    names = [json_at(edge, "node", "name") for edge in json_list(read, "allItems", "edges")]
    assert names, read
    assert "PrivateLiveWidget" not in names


@pytest.mark.django_db(transaction=True)
def test_update_item_non_colliding_partial_update() -> None:
    """A partial update changing only ``name`` to a fresh value persists, leaving other fields.

    The spec's non-colliding partial-update case: ``ItemPartialInput`` provides
    only ``name``; the unprovided ``description`` / ``isPrivate`` / ``categoryId``
    are left unchanged in the DB (DRF ``partial=True`` parity). Driven as
    ``staff_1`` (full visibility, so the located row is the private-flagged one)
    granted the explicit ``change_item`` codename - ``staff_1`` is ``is_staff`` but
    NOT a superuser, so the ``DjangoModelPermission`` codename check still
    runs; visibility and write-authorization stay distinct contracts.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="keep me",
        is_private=True,
        attachment="",
        name="Before",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "change_item")

    data = _graphql_data(
        _UPDATE_ITEM,
        client=client,
        variables={"id": _global_id("products.item", item.pk), "d": {"name": "After"}},
    )
    result = json_at(data, "updateItem")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {"name": "After"}
    item.refresh_from_db()
    assert item.name == "After"
    # Unprovided fields untouched.
    assert item.description == "keep me"
    assert item.is_private is True
    assert item.category_id == category.pk


@pytest.mark.django_db(transaction=True)
def test_update_item_omitting_attachment_leaves_stored_file_unchanged(tmp_path: Path) -> None:
    """A description-only ``updateItem`` leaves the stored ``attachment`` byte-identical.

    Model-flavor counterpart of the form omit row: ``UNSET`` is stripped before
    the ``setattr`` loop, so an omitted file field never reaches a re-assignment.
    """
    create_users(1)
    seed_data(1)
    item = models.Item.objects.order_by("pk").first()
    assert item is not None
    client = _login_with_perm("staff_1", "change_item")

    with override_settings(MEDIA_ROOT=str(tmp_path)):
        item.attachment.save(
            "keepme.txt",
            SimpleUploadedFile(
                "keepme.txt",
                b"bytes that must survive",
                content_type="text/plain",
            ),
            save=True,
        )
        stored_name = item.attachment.name

        data = _graphql_data(
            _UPDATE_ITEM,
            client=client,
            variables={
                "id": _global_id("products.item", item.pk),
                "d": {"description": "kept-file-update"},
            },
        )
        result = json_at(data, "updateItem")
        assert json_at(result, "errors") == []
        item.refresh_from_db()
        assert item.description == "kept-file-update"
        assert item.attachment.name == stored_name
        with item.attachment.open("rb") as handle:
            assert _read_all(handle) == b"bytes that must survive"


@pytest.mark.django_db(transaction=True)
def test_update_item_with_new_upload_replaces_attachment(tmp_path: Path) -> None:
    """A multipart ``updateItem`` providing ``attachment`` replaces the stored file through ``setattr``.

    The generic update loop carries the upload; there is no file-specific write branch.
    """
    create_users(1)
    seed_data(1)
    item = models.Item.objects.order_by("pk").first()
    assert item is not None

    user = User.objects.get(username="staff_1")
    user.user_permissions.add(
        Permission.objects.get(codename="change_item", content_type__app_label="products"),
    )
    user = User.objects.get(username=user.username)

    mutation = (
        "mutation($id: ID!, $d: ItemPartialInput!) { updateItem(id: $id, data: $d) { "
        "node { name } errors { field messages } } }"
    )
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        item.attachment.save(
            "orig.txt",
            SimpleUploadedFile("orig.txt", b"original", content_type="text/plain"),
            save=True,
        )
        client = TestClient()
        with client.login(user):
            res = client.query(
                mutation,
                variables={"id": _global_id("products.item", item.pk), "d": {"attachment": None}},
                files={
                    "d.attachment": SimpleUploadedFile(
                        "replacement.txt",
                        b"replaced bytes",
                        content_type="text/plain",
                    ),
                },
            )
        assert res.response.status_code == 200
        assert res.data is not None
        payload = json_at(res.data, "updateItem")
        assert json_at(payload, "errors") == []
        item.refresh_from_db()
        assert item.attachment.name is not None
        assert item.attachment.name.endswith("replacement.txt")
        with item.attachment.open("rb") as handle:
            assert _read_all(handle) == b"replaced bytes"


@pytest.mark.django_db(transaction=True)
def test_delete_item_happy_path() -> None:
    """``deleteItem`` returns the pre-deletion snapshot (id + relation) and removes the row.

    The delete payload selects ``node { id name category { name } }`` - the
    snapshot-before-delete shape, fully materialized (the relation populated on the
    detached instance) before ``delete()``. The id is preserved for client cache
    eviction; the row is gone from the DB after the request.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="Doomed",
        category=category,
    )
    item.refresh_from_db()
    gid = _global_id("products.item", item.pk)
    client = _login_with_perm("staff_1", "delete_item")

    data = _graphql_data(_DELETE_ITEM, client=client, variables={"id": gid})
    result = json_at(data, "deleteItem")
    assert json_at(result, "errors") == []
    assert json_at(result, "node", "name") == "Doomed"
    assert json_at(result, "node", "category") == {"name": category.name}
    # The id is preserved for cache eviction: it decodes to the
    # ORIGINAL pk even though the row is gone - the deletion runs against the
    # located instance, so Django's delete()-nulls-pk never touches this snapshot.
    assert relay.GlobalID.from_id(json_str(result, "node", "id")).node_id == str(item.pk)
    assert not models.Item.objects.filter(pk=item.pk).exists()


_CREATE_ITEM_HOLD = (
    "mutation($d: ItemHoldInput!) { createItemHold(data: $d) { "
    "node { reason } errors { field messages codes } } }"
)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "reference",
    ["item", "substitute"],
    ids=["protect", "restrict"],
)
def test_delete_item_refused_by_a_hold_returns_the_protected_envelope(reference: str) -> None:
    """``deleteItem`` on an item an ``ItemHold`` references returns the envelope; the row survives.

    ``ItemHold.item`` is ``on_delete=PROTECT`` and ``ItemHold.substitute`` is
    ``on_delete=RESTRICT``, so Django's deletion collector raises
    ``ProtectedError`` / ``RestrictedError``. Both subclass ``IntegrityError``;
    ``django_strawberry_framework/mutations/resolvers.py::_delete_or_field_errors``
    must answer with the protected-delete message, not the generic constraint
    envelope and not a top-level GraphQL error naming the referencing model.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    held = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=held.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="Held",
        category=category,
    )
    held.refresh_from_db()
    other = models.Item.objects.order_by("pk")[1]
    models.Item.objects.filter(pk=other.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="Other",
        category=category,
    )
    other.refresh_from_db()
    if reference == "item":
        models.ItemHold.objects.create(reason="reserved", item=held)
    else:
        models.ItemHold.objects.create(reason="reserved", item=other, substitute=held)
    client = _login_with_perm("staff_1", "delete_item")

    data = _graphql_data(
        _DELETE_ITEM,
        client=client,
        variables={"id": _global_id("products.item", held.pk)},
    )
    result = json_at(data, "deleteItem")
    assert json_at(result, "node") is None, result
    assert json_at(result, "errors") == [
        {
            "field": "__all__",
            "messages": ["Cannot delete: other rows reference this one and are protected."],
        },
    ]
    assert "ItemHold" not in json.dumps(data)
    assert models.Item.objects.filter(pk=held.pk).exists()


_CREATE_ITEM_HOLD_VIA_FORM = (
    "mutation($d: ItemHoldModelFormInput!) { createItemHoldViaForm(data: $d) { "
    "node { reason } errors { field messages codes } } }"
)


_CREATE_ITEM_HOLD_VIA_SERIALIZER = (
    "mutation($d: ItemHoldSerializerInput!) { createItemHoldViaSerializer(data: $d) { "
    "node { reason } errors { field messages codes } } }"
)


_ITEM_HOLD_FLAVORS = [
    pytest.param(_CREATE_ITEM_HOLD, "createItemHold", id="model"),
    pytest.param(_CREATE_ITEM_HOLD_VIA_FORM, "createItemHoldViaForm", id="modelform"),
    pytest.param(_CREATE_ITEM_HOLD_VIA_SERIALIZER, "createItemHoldViaSerializer", id="serializer"),
]
_ITEM_HOLD_NULL_ITEM_ERRORS = [
    {"field": "itemId", "messages": ["A hold needs an item."], "codes": ["null"]},
]


@pytest.mark.django_db
@pytest.mark.parametrize(("document", "root"), _ITEM_HOLD_FLAVORS)
@pytest.mark.parametrize(
    "item",
    [pytest.param({}, id="omitted"), pytest.param({"itemId": None}, id="null")],
)
def test_create_item_hold_null_item_is_a_field_error(
    document: str,
    root: str,
    item: JSONObject,
) -> None:
    """An omitted or ``null`` ``itemId`` on the ``blank=True, null=False`` FK is keyed to it.

    The column has no default, ``full_clean`` skips a ``blank=True`` empty value, and
    the database's NOT NULL ``IntegrityError`` names no field; the client learns which
    field failed, with the same field, message and code on every flavor and both
    spellings. The message is the column's own ``error_messages["null"]``
    (``django_strawberry_framework/utils/errors.py::null_field_error``), a custom one
    here. The model flavor refuses an
    explicit ``null`` at decode
    (``django_strawberry_framework/mutations/resolvers.py::_decode_single_relation_id``)
    and names an omitted one from the row its INSERT was refused on
    (``django_strawberry_framework/mutations/resolvers.py::_model_write_step``);
    the ``ModelForm``'s optional ``ModelChoiceField`` cleans either to ``None``, and the
    refused save is diagnosed by
    ``django_strawberry_framework/forms/resolvers.py::_unstorable_cleaned_fields``; the
    serializer's ``item`` (generated ``required=False``, ``allow_null`` through
    ``extra_kwargs``) validates either, and the refused save is diagnosed from the row the
    write witness saw attempted
    (``django_strawberry_framework/rest_framework/resolvers.py::_attempted_row_integrity_errors``).
    No row is written.
    """
    create_users(1)
    client = _login_with_perm("staff_1", "add_itemhold")

    data = _graphql_data(
        document,
        client=client,
        variables={"d": {"reason": "reserved", **item}},
    )
    assert json_at(data, root) == {"node": None, "errors": _ITEM_HOLD_NULL_ITEM_ERRORS}
    assert not models.ItemHold.objects.exists()


_CREATE_ITEM_WITH_CODES = (
    "mutation($d: ItemInput!) { createItem(data: $d) { "
    "node { name } errors { field messages codes } } }"
)
_CREATE_ITEM_VIA_FORM_WITH_CODES = (
    "mutation($d: ItemModelFormInput!) { createItemViaForm(data: $d) { "
    "node { name } errors { field messages codes } } }"
)
_UPDATE_ITEM_VIA_FORM_WITH_CODES = (
    "mutation($id: ID!, $d: ItemModelFormPartialInput!) { updateItemViaForm(id: $id, "
    "data: $d) { node { name } errors { field messages codes } } }"
)
_NULL_DESCRIPTION_ERROR = {
    "field": "description",
    "messages": ["This field cannot be null."],
    "codes": ["null"],
}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("document", "root"),
    [
        (_CREATE_ITEM_WITH_CODES, "createItem"),
        (_CREATE_ITEM_VIA_FORM_WITH_CODES, "createItemViaForm"),
    ],
    ids=["model", "modelform"],
)
def test_create_item_explicit_null_description_is_a_field_error(document: str, root: str) -> None:
    """An explicit ``description: null`` on the ``blank=True, null=False`` text column is refused.

    The model flavor refuses the ``null`` at decode
    (``django_strawberry_framework/mutations/resolvers.py::_explicit_null_error``). The
    ``ModelForm``'s optional ``CharField`` cleans it to ``""``, a value the column stores, so
    the save would succeed with a description the client never sent;
    ``django_strawberry_framework/forms/resolvers.py::_coerced_null_fields`` refuses it
    before the write with the same field, message and code. No row is written.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("staff_1", "add_item")

    data = _graphql_data(
        document,
        client=client,
        variables={
            "d": {
                "name": "NullDescription",
                "categoryId": _global_id("products.category", category.pk),
                "description": None,
            },
        },
    )
    result = json_at(data, root)
    assert json_at(result, "node") is None, result
    assert json_at(result, "errors") == [_NULL_DESCRIPTION_ERROR]
    assert not models.Item.objects.filter(name="NullDescription").exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("document", "root"),
    [(_UPDATE_ITEM, "updateItem"), (_UPDATE_ITEM_VIA_FORM_WITH_CODES, "updateItemViaForm")],
    ids=["model", "modelform"],
)
def test_update_item_explicit_null_description_is_a_field_error(document: str, root: str) -> None:
    """An explicit ``description: null`` update leaves the stored description unchanged.

    The update twin of ``test_create_item_explicit_null_description_is_a_field_error``:
    the ``ModelForm`` binds the client's ``null`` over the located row, its
    ``CharField`` cleans it to ``""``, and the pre-write check answers the model flavor's
    ``description`` / ``null`` error instead of clearing the column.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="stored",
        is_private=False,
        attachment="",
        name="KeepsItsDescription",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "change_item")

    data = _graphql_data(
        document,
        client=client,
        variables={"id": _global_id("products.item", item.pk), "d": {"description": None}},
    )
    result = json_at(data, root)
    assert json_at(result, "node") is None, result
    assert json_at(result, "errors") == [_NULL_DESCRIPTION_ERROR]
    item.refresh_from_db()
    assert item.description == "stored"


#: Each prefixed-form shape: the create root + input, the update root + partial input.
#: ``class-prefix`` declares ``prefix = "item"`` on the form class, ``kwargs-prefix``
#: passes ``prefix="item"`` from ``get_form_kwargs``, ``copied-kwargs-prefix`` does so
#: over ``dict(data)`` / ``dict(files)`` copies, and ``rekeyed-prefix`` is a
#: ``get_form`` that binds the data keyed ``item-<name>`` itself.
_PREFIXED_FORM_SHAPES = {
    "class-prefix": (
        ("createItemViaPrefixedForm", "PrefixedItemFlagsModelFormInput"),
        ("updateItemViaPrefixedForm", "PrefixedItemFlagsModelFormPartialInput"),
    ),
    "kwargs-prefix": (
        ("createItemViaKwargsPrefixedForm", "ItemFlagsModelFormInput"),
        ("updateItemViaKwargsPrefixedForm", "ItemFlagsModelFormPartialInput"),
    ),
    "copied-kwargs-prefix": (
        ("createItemViaCopiedKwargsPrefixedForm", "ItemFlagsModelFormInput"),
        ("updateItemViaCopiedKwargsPrefixedForm", "ItemFlagsModelFormPartialInput"),
    ),
    "rekeyed-prefix": (
        ("createItemViaRekeyedPrefixedForm", "PrefixedItemFlagsModelFormInput"),
        ("updateItemViaRekeyedPrefixedForm", "PrefixedItemFlagsModelFormPartialInput"),
    ),
}


def _create_via_prefixed_form(shape: str) -> tuple[str, str]:
    root, input_name = _PREFIXED_FORM_SHAPES[shape][0]
    document = (
        f"mutation($d: {input_name}!) {{ {root}(data: $d) {{ "
        "node { name } errors { field messages codes } } }"
    )
    return document, root


def _update_via_prefixed_form(shape: str) -> tuple[str, str]:
    root, input_name = _PREFIXED_FORM_SHAPES[shape][1]
    document = (
        f"mutation($id: ID!, $d: {input_name}!) {{ {root}(id: $id, data: $d) {{ "
        "node { name } errors { field messages codes } } }"
    )
    return document, root


@pytest.mark.django_db
@pytest.mark.parametrize("shape", list(_PREFIXED_FORM_SHAPES))
def test_create_item_via_prefixed_form_binds_every_field(shape: str) -> None:
    """A create through a prefixed form stores every value the client sent.

    The package binds the input by field name and the form reads ``item-<name>``: the
    package re-keys bare-keyed data under the form's prefix (a class-level prefix, a
    ``get_form_kwargs`` ``prefix=`` over the package's data or a copy of it), and a
    ``get_form`` that re-keys the data itself binds as it does. A form that read none of
    the values would answer ``required`` on ``name`` / ``categoryId``.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("staff_1", "add_item")
    document, root = _create_via_prefixed_form(shape)

    data = _graphql_data(
        document,
        client=client,
        variables={
            "d": {
                "name": "PrefixedCreate",
                "description": "described",
                "categoryId": _global_id("products.category", category.pk),
                "isPrivate": True,
            },
        },
    )
    result = json_at(data, root)
    assert json_at(result, "errors") == [], result
    assert json_at(result, "node") == {"name": "PrefixedCreate"}
    item = models.Item.objects.get(name="PrefixedCreate")
    assert (item.description, item.category_id, item.is_private) == (
        "described",
        category.pk,
        True,
    )


@pytest.mark.django_db
@pytest.mark.parametrize("shape", list(_PREFIXED_FORM_SHAPES))
def test_update_item_via_prefixed_form_binds_the_one_field(shape: str) -> None:
    """An update through a prefixed form writes the one field sent and keeps the rest.

    The client's ``isPrivate`` binds under the prefix beside the disabled omitted fields,
    so a form without required fields would otherwise read the missing checkbox as
    ``False`` and answer success over defaults.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="stored",
        is_private=False,
        attachment="",
        name="PrefixedUpdate",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "change_item")
    document, root = _update_via_prefixed_form(shape)

    data = _graphql_data(
        document,
        client=client,
        variables={"id": _global_id("products.item", item.pk), "d": {"isPrivate": True}},
    )
    result = json_at(data, root)
    assert json_at(result, "errors") == [], result
    assert json_at(result, "node") == {"name": "PrefixedUpdate"}
    item.refresh_from_db()
    assert (
        item.name,
        item.description,
        item.category_id,
        item.is_private,
    ) == (
        "PrefixedUpdate",
        "stored",
        category.pk,
        True,
    )


@pytest.mark.django_db
@pytest.mark.parametrize("shape", list(_PREFIXED_FORM_SHAPES))
@pytest.mark.parametrize(
    ("input_name", "error"),
    [("description", _NULL_DESCRIPTION_ERROR), ("isPrivate", NULL_IS_PRIVATE_ERROR)],
    ids=["description", "is-private"],
)
def test_create_item_via_prefixed_form_explicit_null_is_a_field_error(
    shape: str,
    input_name: str,
    error: dict[str, object],
) -> None:
    """An explicit ``null`` a prefixed form cleans to a storable value is the ``null`` error.

    The unprefixed answer (``test_create_item_explicit_null_description_is_a_field_error``)
    holds under the prefix: the pre-write check reads the bound ``None`` under
    ``item-<name>``, the key the form's widget read it from. ``description`` cleans to
    ``""`` and ``isPrivate`` to ``False``; neither is written.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("staff_1", "add_item")
    document, root = _create_via_prefixed_form(shape)

    data = _graphql_data(
        document,
        client=client,
        variables={
            "d": {
                "name": "PrefixedNull",
                "categoryId": _global_id("products.category", category.pk),
                input_name: None,
            },
        },
    )
    result = json_at(data, root)
    assert json_at(result, "node") is None, result
    assert json_at(result, "errors") == [error]
    assert not models.Item.objects.filter(name="PrefixedNull").exists()


@pytest.mark.django_db
@pytest.mark.parametrize("shape", list(_PREFIXED_FORM_SHAPES))
@pytest.mark.parametrize(
    ("input_name", "error"),
    [("description", _NULL_DESCRIPTION_ERROR), ("isPrivate", NULL_IS_PRIVATE_ERROR)],
    ids=["description", "is-private"],
)
def test_update_item_via_prefixed_form_explicit_null_is_a_field_error(
    shape: str,
    input_name: str,
    error: dict[str, object],
) -> None:
    """An explicit ``null`` update through a prefixed form leaves the stored value unchanged."""
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="stored",
        is_private=True,
        attachment="",
        name="PrefixedKeeps",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "change_item")
    document, root = _update_via_prefixed_form(shape)

    data = _graphql_data(
        document,
        client=client,
        variables={"id": _global_id("products.item", item.pk), "d": {input_name: None}},
    )
    result = json_at(data, root)
    assert json_at(result, "node") is None, result
    assert json_at(result, "errors") == [error]
    item.refresh_from_db()
    assert (item.description, item.is_private) == ("stored", True)


_REQUIRED_FILE_PREFIXED_ROOTS = {
    "class-prefix": "updateItemWithRequiredFileViaPrefixedForm",
    "rekeyed-prefix": "updateItemWithRequiredFileViaRekeyedPrefixedForm",
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("shape", list(_REQUIRED_FILE_PREFIXED_ROOTS))
@pytest.mark.parametrize(
    (
        "change",
        "node",
        "errors",
        "name",
    ),
    [
        (
            {"name": "RenameSentBesideTheNull", "attachment": None},
            None,
            [
                {
                    "field": "attachment",
                    "messages": ["This field is required."],
                    "codes": ["required"],
                },
            ],
            "RequiredFile",
        ),
        (
            {"name": "RequiredFileRenamed"},
            {"name": "RequiredFileRenamed"},
            [],
            "RequiredFileRenamed",
        ),
    ],
    ids=["explicit-null", "file-omitted"],
)
def test_update_item_with_required_file_via_prefixed_form_keeps_the_file(
    tmp_path: Path,
    shape: str,
    change: dict[str, object],
    node: JSONObject | None,
    errors: list[dict[str, object]],
    name: str,
) -> None:
    """An update through a prefixed form with a required file never clears the stored file.

    The explicit ``attachment: null`` binds Django's clear sentinel ``False`` under
    ``item-attachment``; the required ``FileField`` cleans it to the stored file, so the
    pre-write check reads it under the prefix and answers the field's ``required`` error
    with no node, and the rename sent beside the ``null`` is not written. An update omitting
    the file renames the row and keeps the file.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="RequiredFile",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "change_item")
    root = _REQUIRED_FILE_PREFIXED_ROOTS[shape]

    with override_settings(MEDIA_ROOT=str(tmp_path)):
        item.attachment.save(
            "keepme.txt",
            SimpleUploadedFile("keepme.txt", b"kept bytes", content_type="text/plain"),
            save=True,
        )
        stored_name = item.attachment.name
        data = _graphql_data(
            f"mutation($id: ID!, $d: PrefixedRequiredFileItemModelFormPartialInput!) {{ "
            f"{root}(id: $id, data: $d) {{ node {{ name }} errors {{ field messages codes }} }} }}",
            client=client,
            variables={"id": _global_id("products.item", item.pk), "d": change},
        )
        result = json_at(data, root)
        assert result == {"node": node, "errors": errors}
        item.refresh_from_db()
        assert item.name == name
        assert item.attachment.name == stored_name


_DELETE_ITEM_WITH_CONNECTION = (
    "mutation($id: ID!) { deleteItem(id: $id) { "
    "node { id name entriesConnection { edges { node { value } } } } "
    "errors { field messages } } }"
)


@pytest.mark.django_db(transaction=True)
def test_delete_item_snapshot_carries_connection_child_edges() -> None:
    """``deleteItem`` selecting ``entriesConnection`` returns its edges after the row is gone.

    The connection-child half of the delete snapshot (spec-036 Decision 8):
    the response selection must be fully materialized inside the write transaction
    BEFORE ``delete()``, connection children included, not only plain nested
    relations (``test_delete_item_happy_path`` covers the ``category { name }``
    half).

    Distinguishing by construction: ``Entry.item`` is ``on_delete=CASCADE``, so by
    the time the connection is resolved the children no longer exist in the DB. A
    snapshot that had not materialized the prefetch would resolve the connection
    against the manager and return ZERO edges, so a non-empty edge set can only
    come from the pre-delete materialization.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="DoomedWithEntries",
        category=category,
    )
    item.refresh_from_db()
    entries = list(models.Entry.objects.filter(item=item).order_by("pk")[:2])
    assert len(entries) == 2, "seed_data(1) must give the first item >=2 entries"
    entry_pks = [entry.pk for entry in entries]
    models.Entry.objects.filter(item=item).exclude(pk__in=entry_pks).delete()
    models.Entry.objects.filter(pk=entries[0].pk).update(value="live-entry-0", is_private=False)
    models.Entry.objects.filter(pk=entries[1].pk).update(value="live-entry-1", is_private=False)
    client = _login_with_perm("staff_1", "delete_item")

    data = _graphql_data(
        _DELETE_ITEM_WITH_CONNECTION,
        client=client,
        variables={"id": _global_id("products.item", item.pk)},
    )
    result = json_at(data, "deleteItem")
    assert json_at(result, "errors") == []
    assert json_at(result, "node", "name") == "DoomedWithEntries"
    assert [
        json_at(edge, "node", "value")
        for edge in json_list(result, "node", "entriesConnection", "edges")
    ] == ["live-entry-0", "live-entry-1"]
    # The row and its cascaded children are both gone: the edges above are the
    # pre-delete snapshot, not a post-delete read.
    assert not models.Item.objects.filter(pk=item.pk).exists()
    assert not models.Entry.objects.filter(pk__in=entry_pks).exists()


@pytest.mark.django_db(transaction=True)
def test_create_category_happy_path() -> None:
    """``createCategory`` (the >=1 Category write) creates a fresh-named row end to end.

    Exercises a second model through the pipeline. ``Category.name`` is
    ``unique=True``, so the written name takes the ``zzz_`` namespace that
    ``examples/fakeshop/apps/products/services.py::seed_cascade_split`` and its
    siblings are named under - never a Faker provider name, so no spurious
    uniqueness ``FieldError``. The row is this test's own, not a seeded one.
    """
    create_users(1)
    seed_data(1)
    client = _login_with_perm("view_category_1", "add_category")

    data = _graphql_data(
        _CREATE_CATEGORY,
        client=client,
        variables={"d": {"name": "zzz_live_cat"}},
    )
    result = json_at(data, "createCategory")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {"name": "zzz_live_cat"}
    assert models.Category.objects.filter(name="zzz_live_cat").exists()


# A lone UTF-16 surrogate code point (U+D800), carried over the wire as a JSON
# ``\ud800`` escape, is not a valid Unicode scalar value and cannot be encoded to
# UTF-8 for storage. It is rejected at input decode as a field-keyed FieldError,
# never reaching the DB-bound validate_unique/save where the backend would raise a
# raw UnicodeEncodeError (an unmapped ValueError) and leak as a top-level error.
_LONE_SURROGATE = "\ud800"


@pytest.mark.django_db(transaction=True)
def test_create_category_surrogate_in_unique_name_is_field_error_no_crash() -> None:
    """An unpaired surrogate in the unique ``name`` -> in-band ``FieldError`` on ``name``, no 500.

    The unique-field path: ``name`` is ``unique=True``, so an unstorable value would
    otherwise blow up inside ``full_clean()``'s ``validate_unique()`` DB lookup with
    a raw ``UnicodeEncodeError``. Decode rejects it first as a ``FieldError`` on
    ``name`` (the offending input field is decoded before ``description``), so the
    response is the in-band envelope, not a top-level error with ``data: null``.
    """
    create_users(1)
    client = _login_with_perm("view_category_1", "add_category")
    before = models.Category.objects.count()

    data = _graphql_data(
        _CREATE_CATEGORY,
        client=client,
        variables={"d": {"name": f"surrogate-{_LONE_SURROGATE}", "description": _LONE_SURROGATE}},
    )
    result = json_at(data, "createCategory")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["name"]
    assert models.Category.objects.count() == before


@pytest.mark.django_db(transaction=True)
def test_create_category_surrogate_in_nonunique_description_is_field_error_no_crash() -> None:
    """An unpaired surrogate in the non-unique ``description`` -> ``FieldError`` on ``description``, no 500.

    The non-unique-field path: a clean ``name`` passes ``validate_unique()``, so the
    unstorable ``description`` would otherwise blow up at ``save()``'s INSERT with a
    raw ``UnicodeEncodeError``. Decode rejects it first as a ``FieldError`` on
    ``description``; no row is written.
    """
    create_users(1)
    client = _login_with_perm("view_category_1", "add_category")
    data = _graphql_data(
        _CREATE_CATEGORY,
        client=client,
        variables={"d": {"name": "surrogate-description-only", "description": _LONE_SURROGATE}},
    )
    result = json_at(data, "createCategory")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["description"]
    assert not models.Category.objects.filter(name="surrogate-description-only").exists()


#: The error every write flavor answers for an embedded NUL: Django's own
#: ``ProhibitNullCharactersValidator`` message and code, on every backend.
_NUL_ERROR = {
    "messages": ["Null characters are not allowed."],
    "codes": ["null_characters_not_allowed"],
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("data", "error_field"),
    [
        ({"name": "nul-\x00-name", "description": "fine"}, "name"),
        ({"name": "nul-description-only", "description": "a\x00b"}, "description"),
    ],
    ids=["unique-name", "nonunique-description"],
)
def test_create_category_nul_in_text_is_field_error_nothing_written(
    data: dict[str, object],
    error_field: str,
) -> None:
    """An embedded NUL in a model-flavor create's text is a field-keyed error; no row is written.

    PostgreSQL refuses a NUL in any ``text`` value, so it would otherwise reach
    ``validate_unique()``'s lookup (the unique ``name``) or ``save()``'s INSERT
    (``description``) as a raw ``DataError`` and escape as a top-level error. The decode
    refuses it first on every backend with the error a ``ModelForm`` or serializer field
    answers for the same text.
    """
    create_users(1)
    client = _login_with_perm("view_category_1", "add_category")
    before = models.Category.objects.count()

    payload = _graphql_data(
        "mutation($d: CategoryInput!) { createCategory(data: $d) { "
        "node { name } errors { field messages codes path } } }",
        client=client,
        variables={"d": data},
    )
    assert json_at(payload, "createCategory") == {
        "node": None,
        "errors": [{"field": error_field, **_NUL_ERROR, "path": [error_field]}],
    }
    assert models.Category.objects.count() == before


#: The ``Item`` update per write flavor: (field, partial input type).
_ITEM_NAME_UPDATES = {
    "model": ("updateItem", "ItemPartialInput"),
    "form": ("updateItemViaForm", "ItemModelFormPartialInput"),
    "serializer": ("updateItemViaSerializer", "ItemSerializerPartialInput"),
}


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("flavor", list(_ITEM_NAME_UPDATES))
def test_update_item_nul_in_name_is_the_same_field_error_in_every_flavor(flavor: str) -> None:
    """An embedded NUL in an update's text is one field-keyed error in every write flavor.

    The ``ModelForm`` and serializer fields refuse a NUL themselves; the model flavor
    has no such validator, so its update refuses it at decode with the identical
    envelope, and the row keeps its stored name.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="keep me",
        is_private=False,
        attachment="",
        name="Before",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "change_item")
    field, input_type = _ITEM_NAME_UPDATES[flavor]

    data = _graphql_data(
        f"mutation($id: ID!, $d: {input_type}!) {{ {field}(id: $id, data: $d) {{ "
        "node { name } errors { field messages codes path } } }",
        client=client,
        variables={"id": _global_id("products.item", item.pk), "d": {"name": "After\x00"}},
    )
    assert json_at(data, field) == {
        "node": None,
        "errors": [{"field": "name", **_NUL_ERROR, "path": ["name"]}],
    }
    item.refresh_from_db()
    assert (item.name, item.description) == ("Before", "keep me")


@pytest.mark.django_db(transaction=True)
def test_create_category_explicit_null_on_nonnullable_description_is_field_error() -> None:
    """An explicit ``null`` on the non-nullable ``description`` -> ``FieldError``, not a vague ``__all__``.

    ``Category.description`` is ``blank=True, null=False``. ``full_clean`` skips a
    blank-allowed field whose value is an empty value, and the database's NOT NULL
    ``IntegrityError`` names no field. The explicit ``null`` is rejected at decode as a
    field-keyed ``FieldError`` on ``description``, before validation and before any
    write; no row is created.
    """
    create_users(1)
    client = _login_with_perm("view_category_1", "add_category")
    before = models.Category.objects.count()

    data = _graphql_data(
        _CREATE_CATEGORY,
        client=client,
        variables={"d": {"name": "zzz_live_null_desc", "description": None}},
    )
    result = json_at(data, "createCategory")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["description"]
    assert models.Category.objects.count() == before


@pytest.mark.django_db(transaction=True)
def test_create_item_unique_constraint_envelope_uses_all_sentinel() -> None:
    """A duplicate ``(category, name)`` create returns a ``"__all__"``-keyed ``FieldError``.

    The multi-field ``unique_item_per_category`` constraint is caught by
    ``full_clean()``'s ``validate_constraints()`` BEFORE ``save()`` as a
    ``ValidationError`` mapping ``NON_FIELD_ERRORS`` -> the ``"__all__"`` sentinel
    ``node`` is null, ``errors`` carries the one entry - NOT a top-level
    GraphQL error and never an ``IntegrityError`` / 500.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    existing = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=existing.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="Dup",
        category=category,
    )
    existing.refresh_from_db()
    client = _login_with_perm("view_item_1", "add_item")

    data = _graphql_data(
        _CREATE_ITEM,
        client=client,
        variables={
            "d": {
                "name": existing.name,
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    result = json_at(data, "createItem")
    assert json_at(result, "node") is None
    assert len(json_list(result, "errors")) == 1
    assert json_at(result, "errors", 0, "field") == "__all__"
    # No second row was written.
    assert models.Item.objects.filter(name="Dup", category=category).count() == 1


@pytest.mark.django_db(transaction=True)
def test_create_item_empty_name_is_field_error_no_write() -> None:
    """An empty ``name`` on ``createItem`` is an in-band ``FieldError`` on ``name``, no row.

    ``Item.name`` is required (``blank=False``). A provided empty string reaches
    ``full_clean`` and maps to the field-keyed envelope; it is not a top-level
    coercion error (the argument is a valid ``String``) and no row is written.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("view_item_1", "add_item")
    before = models.Item.objects.count()

    data = _graphql_data(
        _CREATE_ITEM,
        client=client,
        variables={
            "d": {"name": "", "categoryId": _global_id("products.category", category.pk)},
        },
    )
    result = json_at(data, "createItem")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["name"]
    assert models.Item.objects.count() == before


@pytest.mark.django_db
def test_create_update_delete_item_argument_signatures_over_http() -> None:
    """The shipped Mutation publishes create ``data``, update ``id``+``data``, delete ``id``.

    Introspection of the composed schema is the consumer contract for the
    per-operation argument map ``DjangoMutationField`` synthesizes.
    """
    data = _graphql_data(
        """
        query {
          __type(name: "Mutation") {
            fields {
              name
              args { name type { kind name ofType { kind name ofType { name } } } }
            }
          }
        }
        """,
    )
    by_name = {
        json_at(field, "name"): json_at(field, "args")
        for field in json_list(data, "__type", "fields")
    }

    create_args = {
        json_at(arg, "name"): json_at(arg, "type") for arg in json_list(by_name, "createItem")
    }
    assert json_at(create_args, "data", "kind") == "NON_NULL"
    assert json_at(create_args, "data", "ofType", "name") == "ItemInput"
    assert set(create_args) == {"data"}

    update_args = {
        json_at(arg, "name"): json_at(arg, "type") for arg in json_list(by_name, "updateItem")
    }
    assert json_at(update_args, "id", "kind") == "NON_NULL"
    assert json_at(update_args, "id", "ofType", "name") == "ID"
    assert json_at(update_args, "data", "kind") == "NON_NULL"
    assert json_at(update_args, "data", "ofType", "name") == "ItemPartialInput"
    assert set(update_args) == {"id", "data"}

    delete_args = {
        json_at(arg, "name"): json_at(arg, "type") for arg in json_list(by_name, "deleteItem")
    }
    assert json_at(delete_args, "id", "kind") == "NON_NULL"
    assert json_at(delete_args, "id", "ofType", "name") == "ID"
    assert set(delete_args) == {"id"}


@pytest.mark.django_db(transaction=True)
def test_update_item_partial_collision_on_unique_constraint_changing_only_name() -> None:
    """A ``name``-only update colliding on ``unique_item_per_category`` -> ``"__all__"``.

    Two ``Item``s ``A`` / ``B`` under the SAME category; ``updateItem`` on ``A``
    changing only ``name`` -> ``B``. The unchanged (unprovided) ``category``
    co-participates in the composite constraint with the provided ``name``, so it is
    NOT dropped from the ``validate_unique`` / ``validate_constraints`` exclude - the
    collision is caught
    before ``save()`` as Django's ``"__all__"``-keyed ``unique_together`` error, never
    the database's generic ``constraint`` envelope. ``A``'s name is unchanged in the DB.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item_a = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item_a.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="A",
        category=category,
    )
    item_a.refresh_from_db()
    models.Item.objects.filter(
        pk=models.Item.objects.order_by("pk")[1].pk,
    ).update(description="", is_private=False, attachment="", name="B", category=category)
    client = _login_with_perm("staff_1", "change_item")

    data = _graphql_data(
        _UPDATE_ITEM,
        client=client,
        variables={"id": _global_id("products.item", item_a.pk), "d": {"name": "B"}},
    )
    result = json_at(data, "updateItem")
    assert json_at(result, "node") is None
    assert json_list(result, "errors") == [
        {
            "field": "__all__",
            "messages": ["Item with this Category and Name already exists."],
            "codes": ["unique_together"],
        },
    ]
    item_a.refresh_from_db()
    assert item_a.name == "A"


@pytest.mark.django_db(transaction=True)
def test_create_item_anonymous_is_denied_top_level_error_no_write() -> None:
    """An anonymous ``createItem`` is denied with a top-level error and no write.

    The default ``DjangoModelPermission`` denies a caller with no authenticated
    ``request.user`` (``is_authenticated == False``). The denial RAISES a top-level
    ``GraphQLError`` (in ``payload["errors"]``), NOT a field-keyed ``FieldError``
    envelope entry (spec-036 Decision 15) - and no row is written.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    before = models.Item.objects.count()

    payload = _graphql_payload(
        _CREATE_ITEM,
        variables={
            "d": {
                "name": "AnonWidget",
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    assert payload.get("errors"), payload
    # The denial RAISES on a non-null ``createItem(...): CreateItemPayload!`` field,
    # so GraphQL nulls the whole ``data`` - the authorization-failure surface, NOT a
    # ``FieldError`` envelope entry on a present payload.
    assert json_at(payload, "data") is None
    assert "Not authorized" in json_str(payload, "errors", 0, "message")
    assert models.Item.objects.count() == before
    assert not models.Item.objects.filter(name="AnonWidget").exists()


@pytest.mark.django_db(transaction=True)
def test_create_item_on_a_request_without_a_user_attribute_is_denied_no_write() -> None:
    """A request carrying no ``user`` at all (no ``AuthenticationMiddleware``) is denied, no write.

    Distinct from the anonymous case: ``DjangoModelPermission`` refuses before it
    resolves the model or asks ``has_perm``, so the answer is the plain denial an
    anonymous caller gets rather than a crash on the missing user. The ``Client``
    is built inside the override, since its handler caches the middleware chain on
    its first request.
    """
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    before = models.Item.objects.count()

    with override_settings(**_NO_AUTHENTICATION_MIDDLEWARE):
        response = _post_graphql(
            _CREATE_ITEM,
            client=Client(),
            variables={
                "d": {
                    "name": "UserlessWidget",
                    "categoryId": _global_id("products.category", category.pk),
                },
            },
        )
    payload = response_json(response)
    assert payload["data"] is None, payload
    assert [json_str(error, "message") for error in json_list(payload, "errors")] == [
        "Not authorized to create ItemType.",
    ]
    assert models.Item.objects.count() == before
    assert not models.Item.objects.filter(name="UserlessWidget").exists()


@pytest.mark.django_db(transaction=True)
def test_create_item_missing_model_perm_is_denied_no_write() -> None:
    """A caller lacking ``add_item`` is denied with a top-level error, no write.

    ``view_item_1`` holds only ``products.view_item`` (``create_users`` grants each
    ``view_*`` user only the matching ``view_*`` perm) and LACKS ``add_item``, so
    the default ``DjangoModelPermission`` denies the create - a top-level
    ``GraphQLError``, no row written. Isolates the model-perm codename denial from
    the anonymous case.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login("view_item_1")  # only products.view_item, no add_item
    before = models.Item.objects.count()

    payload = _graphql_payload(
        _CREATE_ITEM,
        client=client,
        variables={
            "d": {
                "name": "NoPermWidget",
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    assert payload.get("errors"), payload
    assert json_at(payload, "data") is None
    assert "Not authorized" in json_str(payload, "errors", 0, "message")
    assert models.Item.objects.count() == before
    assert not models.Item.objects.filter(name="NoPermWidget").exists()


@pytest.mark.django_db(transaction=True)
def test_update_item_missing_change_perm_is_denied_no_write() -> None:
    """A caller holding ``add_item`` but lacking ``change_item`` is denied ``updateItem``, no write.

    The live half of the per-operation codename matrix (spec-036 Decision 15):
    the actor is granted the explicit ``add_item`` and NOTHING else, so
    the row can only pass if ``DjangoModelPermission`` mapped ``update`` to
    ``change_item`` rather than to "any products write perm". Driven as
    ``staff_1`` (full visibility, NOT a superuser) against a row the happy-path
    ``change_item`` caller updates successfully, so the only difference from
    ``test_update_item_non_colliding_partial_update`` is the codename held. The
    denial RAISES a top-level ``GraphQLError`` and nulls ``data``; the row is
    unchanged in the DB.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="keep me",
        is_private=False,
        attachment="",
        name="KeepMyName",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "add_item")  # holds add, LACKS change

    payload = _graphql_payload(
        _UPDATE_ITEM,
        client=client,
        variables={"id": _global_id("products.item", item.pk), "d": {"name": "Renamed"}},
    )
    assert payload.get("errors"), payload
    assert json_at(payload, "data") is None
    assert "Not authorized" in json_str(payload, "errors", 0, "message")
    item.refresh_from_db()
    assert item.name == "KeepMyName"
    assert item.description == "keep me"


@pytest.mark.django_db(transaction=True)
def test_delete_item_missing_delete_perm_is_denied_no_write() -> None:
    """A caller holding ``add_item`` but lacking ``delete_item`` is denied ``deleteItem``, no write.

    The ``delete`` cell of the same per-operation matrix, distinguishing for the
    same reason: ``add_item`` is held, so a row passing would prove the codename
    mapping collapsed rather than that the caller is unprivileged in general. The
    denial is a top-level ``GraphQLError`` with ``data: null`` and the row
    survives - contrast ``test_delete_item_happy_path``, identical but for the
    ``delete_item`` grant.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="Undoomed",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "add_item")  # holds add, LACKS delete

    payload = _graphql_payload(
        _DELETE_ITEM,
        client=client,
        variables={"id": _global_id("products.item", item.pk)},
    )
    assert payload.get("errors"), payload
    assert json_at(payload, "data") is None
    assert "Not authorized" in json_str(payload, "errors", 0, "message")
    assert models.Item.objects.filter(pk=item.pk, name="Undoomed").exists()


@pytest.mark.django_db(transaction=True)
def test_create_item_login_bracket_via_test_client() -> None:
    """spec-043 scenario 4: ``TestClient.login()`` scopes write auth to the bracket.

    The write-auth-gated ``createItem`` on ONE client instance: denied anonymous
    (a top-level ``GraphQLError`` and no write - the scenario-2 errors outcome
    through ``assert_no_errors=False``), succeeds inside
    ``with client.login(user_with_perm):``, and is denied again after the block -
    the force-login/logout bracket proven live. The caller holds the explicit
    ``add_item`` codename (NOT a superuser), so the ``DjangoModelPermission``
    codename path runs, exactly as in the raw-client denial tests above.
    """
    create_users(1)
    seed_data(1)

    category = models.Category.objects.earliest("pk")
    variables = {
        "d": {"name": "BracketWidget", "categoryId": _global_id("products.category", category.pk)},
    }
    user = User.objects.get(username="view_item_1")
    user.user_permissions.add(
        Permission.objects.get(codename="add_item", content_type__app_label="products"),
    )
    user = User.objects.get(username=user.username)  # drop the stale perm cache

    client = TestClient()

    denied = client.query(_CREATE_ITEM, variables=variables, assert_no_errors=False)
    assert denied.response.status_code == 200  # GraphQL denials still ride HTTP 200
    assert denied.data is None
    assert denied.errors is not None
    assert "message" in json_object(denied.errors, 0)
    assert "Not authorized" in json_str(denied.errors, 0, "message")
    assert not models.Item.objects.filter(name="BracketWidget").exists()

    with client.login(user):
        granted = client.query(_CREATE_ITEM, variables=variables)
        assert granted.errors is None
        assert granted.data is not None
        assert json_at(granted.data, "createItem", "errors") == []
        assert json_at(granted.data, "createItem", "node", "name") == "BracketWidget"
    assert models.Item.objects.filter(name="BracketWidget", category=category).exists()

    denied_again = client.query(_CREATE_ITEM, variables=variables, assert_no_errors=False)
    assert denied_again.data is None
    assert denied_again.errors is not None
    assert "message" in json_object(denied_again.errors, 0)
    assert "Not authorized" in json_str(denied_again.errors, 0, "message")


@pytest.mark.django_db
def test_operation_name_dispatch_via_test_client() -> None:
    """A named operation selects the second operation through the test client.

    With no operation name, Strawberry selects the first operation in this
    document. The named call also checks that variables reach the selected
    operation and that the decoded result carries the raw HTTP response.
    """
    seed_data(1)
    document = """
    query CategoryNames { allCategories { edges { node { name } } } }
    query ItemNames($first: Int) { allItems(first: $first) { edges { node { name } } } }
    """
    client = TestClient()

    res = client.query(document, variables={"first": 1}, operation_name="ItemNames")
    assert res.errors is None
    assert res.response.status_code == 200
    assert res.response["Content-Type"].startswith("application/json")
    assert res.data is not None
    assert list(res.data.keys()) == ["allItems"]  # the named second op; the first never ran
    assert len(json_list(res.data, "allItems", "edges")) == 1

    unnamed = client.query(document, variables={"first": 1})
    assert unnamed.data is not None
    assert list(unnamed.data.keys()) == ["allCategories"]  # absent key -> first operation


@pytest.mark.django_db(transaction=True)
def test_visibility_scoped_update_delete_hidden_private_row_is_not_found() -> None:
    """Decision 10: a caller who holds the write perm but cannot SEE a private row gets not-found.

    ``seed_cascade_split`` gives ``item_under_private`` (a public Item under a
    PRIVATE category) and ``item_under_public``. A non-staff ``view_item_1`` user
    (granted ``change_item`` + ``delete_item``) cannot see ``item_under_private``
    (the ``ItemType.get_queryset`` cascade hides it through its private category),
    so the update / delete LOCATE misses -> a not-found ``FieldError`` on ``id``
    (indistinguishable from a genuinely-missing row, no existence leak). The write
    perm is HELD, isolating the visibility miss from an authorization denial; the
    same write succeeds for ``item_under_public``.
    """
    create_users(1)
    chain = seed_cascade_split()
    # Read from the fixture rather than spelled again: the row's name is the seed
    # helper's to choose, and the claim here is that the refused write left it alone.
    seeded_name = chain["item_under_private"].name
    private_gid = _global_id("products.item", chain["item_under_private"].pk)
    public_gid = _global_id("products.item", chain["item_under_public"].pk)
    client = _login_with_perm("view_item_1", "change_item", "delete_item")

    # Hidden private row: update -> not-found FieldError on `id`, row unchanged.
    response = _post_graphql(
        _UPDATE_ITEM,
        client=client,
        variables={"id": private_gid, "d": {"name": "Renamed"}},
    )
    payload = response_json(response)
    assert "errors" not in payload, payload
    result = json_at(payload, "data", "updateItem")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["id"]
    chain["item_under_private"].refresh_from_db()
    assert chain["item_under_private"].name == seeded_name

    # Hidden private row: delete -> not-found FieldError on `id`, row still present.
    response = _post_graphql(_DELETE_ITEM, client=client, variables={"id": private_gid})
    payload = response_json(response)
    assert "errors" not in payload, payload
    result = json_at(payload, "data", "deleteItem")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["id"]
    assert models.Item.objects.filter(pk=chain["item_under_private"].pk).exists()

    # Contrast: the SAME write succeeds for the visible public row.
    response = _post_graphql(
        _UPDATE_ITEM,
        client=client,
        variables={"id": public_gid, "d": {"name": "PublicRenamed"}},
    )
    payload = response_json(response)
    assert "errors" not in payload, payload
    result = json_at(payload, "data", "updateItem")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {"name": "PublicRenamed"}


@pytest.mark.django_db(transaction=True)
def test_update_item_anonymous_on_hidden_private_row_is_not_found_before_any_auth_signal() -> None:
    """An anonymous update of an invisible row answers not-found, never "not authorized".

    The anonymous arm of the ordering
    `test_visibility_scoped_update_delete_hidden_private_row_is_not_found` proves for
    a permitted caller: the visibility lookup runs BEFORE the authorization check, so
    a caller who would certainly be denied still gets the in-band not-found
    `FieldError` on `id` rather than a top-level denial. The denial would be an
    existence leak - it only fires once a row has been located - so the load-bearing
    half is the ABSENCE of a top-level error, and the row is unchanged.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    hidden = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=hidden.pk).update(
        description="",
        is_private=True,
        attachment="",
        name="SecretRow",
        category=category,
    )
    hidden.refresh_from_db()

    data = _graphql_data(
        _UPDATE_ITEM,
        variables={"id": _global_id("products.item", hidden.pk), "d": {"name": "Leaked"}},
    )
    result = json_at(data, "updateItem")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["id"]
    hidden.refresh_from_db()
    assert hidden.name == "SecretRow"


@pytest.mark.django_db(transaction=True)
def test_create_item_wrong_type_global_id_on_category_id_is_field_error() -> None:
    """A wrong-type ``GlobalID`` on ``categoryId`` -> ``FieldError`` on ``categoryId``.

    ``categoryId`` is fed a well-formed ``Item`` GlobalID (the wrong target model).
    The decode type-checks it against the relation's Django target (``Category``)
    and returns a ``FieldError`` keyed to the input field ``categoryId`` - never a
    cross-model pk lookup, never a raw ``DoesNotExist``, never a top-level
    ``GraphQLError``. ``node`` is null and no row is written.
    """
    create_users(1)
    seed_data(1)
    some_item = models.Item.objects.earliest("pk")
    wrong_gid = _global_id("products.item", some_item.pk)
    client = _login_with_perm("view_item_1", "add_item")
    before = models.Item.objects.count()

    data = _graphql_data(
        _CREATE_ITEM,
        client=client,
        variables={"d": {"name": "WrongTypeWidget", "categoryId": wrong_gid}},
    )
    result = json_at(data, "createItem")
    assert json_at(result, "node") is None
    assert len(json_list(result, "errors")) == 1
    assert json_at(result, "errors", 0, "field") == "categoryId"
    assert models.Item.objects.count() == before
    assert not models.Item.objects.filter(name="WrongTypeWidget").exists()


@pytest.mark.django_db(transaction=True)
def test_create_item_unresolvable_type_category_id_is_field_error() -> None:
    """A well-formed ``GlobalID`` naming an unregistered type on ``categoryId`` is in-band.

    Distinct from the wrong-model case: decode itself fails (no installed Relay
    type for ``nope.nonexistent``), and the relation mapper still returns a
    ``FieldError`` on ``categoryId`` rather than a top-level error. No row.
    """
    create_users(1)
    seed_data(1)
    client = _login_with_perm("view_item_1", "add_item")
    before = models.Item.objects.count()
    # This wire fixture deliberately names no registered type, so no real type can mint it.
    bogus = str(relay.GlobalID(type_name="nope.nonexistent", node_id="1"))

    data = _graphql_data(
        _CREATE_ITEM,
        client=client,
        variables={"d": {"name": "UnresolvableRel", "categoryId": bogus}},
    )
    result = json_at(data, "createItem")
    assert json_at(result, "node") is None
    assert json_at(result, "errors") == [
        {"field": "categoryId", "messages": ["Invalid id for relation 'categoryId'."]},
    ]
    assert models.Item.objects.count() == before
    assert not models.Item.objects.filter(name="UnresolvableRel").exists()


@pytest.mark.django_db(transaction=True)
def test_update_item_wrong_type_global_id_on_id_is_field_error() -> None:
    """A wrong-type / unresolvable ``GlobalID`` on the ``updateItem`` ``id:`` -> ``FieldError`` on ``id``.

    The top-level ``id:`` is type-checked against the mutation's target model
    (``Item``), the same identity guard the typed ``DjangoNodeField`` applies: a
    well-formed ``Category`` GlobalID (the wrong model) - or a GlobalID naming an
    unregistered type - is rejected as a ``FieldError`` on ``id`` BEFORE any
    lookup, never silently coerced to a bare pk that would target the same-pk
    ``Item``. ``node`` is null and the row is untouched (spec-036 Decision 10).
    The wrong-model envelope is the invalid-id shape, not the not-found one.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="Untouched",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "change_item")

    # A well-formed Category GlobalID whose numeric pk collides with the Item's pk
    # is the dangerous case: a bare-pk coercion would silently hit this Item.
    wrong_gid = _global_id("products.category", item.pk)
    data = _graphql_data(
        _UPDATE_ITEM,
        client=client,
        variables={"id": wrong_gid, "d": {"name": "Renamed"}},
    )
    result = json_at(data, "updateItem")
    assert json_at(result, "node") is None
    assert json_at(result, "errors") == [
        {"field": "id", "messages": ["Invalid id."], "codes": ["invalid"]},
    ]
    item.refresh_from_db()
    assert item.name == "Untouched"

    # A GlobalID naming a type that resolves to nothing is rejected the same way.
    # The unknown type is the malformed input, rather than a finalized type's emitted id.
    unresolvable_gid = str(relay.GlobalID(type_name="nope.nonexistent", node_id=str(item.pk)))
    response = _post_graphql(
        _UPDATE_ITEM,
        client=client,
        variables={"id": unresolvable_gid, "d": {"name": "Renamed"}},
    )
    result = json_at(response_json(response), "data", "updateItem")
    assert json_at(result, "node") is None
    assert json_at(result, "errors", 0, "field") == "id"
    item.refresh_from_db()
    assert item.name == "Untouched"


@pytest.mark.django_db(transaction=True)
def test_delete_item_wrong_type_global_id_on_id_is_field_error() -> None:
    """A wrong-type ``GlobalID`` on the ``deleteItem`` ``id:`` -> ``FieldError`` on ``id``, no deletion.

    The same top-level ``id:`` type-check guards ``delete``: a ``Category``
    GlobalID with a pk that collides with a real ``Item`` does not delete that
    ``Item`` - it returns a ``FieldError`` on ``id`` and the row survives (spec-036
    Decision 10).
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="Survivor",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "delete_item")

    wrong_gid = _global_id("products.category", item.pk)
    data = _graphql_data(_DELETE_ITEM, client=client, variables={"id": wrong_gid})
    result = json_at(data, "deleteItem")
    assert json_at(result, "node") is None
    assert len(json_list(result, "errors")) == 1
    assert json_at(result, "errors", 0, "field") == "id"
    assert models.Item.objects.filter(pk=item.pk).exists()


@pytest.mark.django_db(transaction=True)
def test_create_item_relation_id_for_hidden_category_is_field_error() -> None:
    """A permitted writer cannot attach a `Category` they cannot SEE.

    `seed_cascade_split` gives a PRIVATE category. A non-staff `view_item_1` user
    (granted `add_item`) cannot see it (`CategoryType.get_queryset` hides private
    categories from non-staff), so `createItem(categoryId=<private cat gid>)` is a
    `FieldError` on `categoryId` - the relation id is resolved through the target's
    visibility `get_queryset`, never silently attached via the later `full_clean`
    FK check (which uses Django's default manager). A well-formed GlobalID whose
    pk names no row is the same envelope (field + messages): existence must not
    leak. The SAME create succeeds against the visible public category, isolating
    the visibility miss from the write perm (which is held throughout).
    """
    create_users(1)
    chain = seed_cascade_split()
    client = _login_with_perm("view_item_1", "add_item")
    before = models.Item.objects.count()

    # Hidden private category: FieldError on categoryId, no write.
    data = _graphql_data(
        _CREATE_ITEM,
        client=client,
        variables={
            "d": {
                "name": "AttachHidden",
                "categoryId": _global_id("products.category", chain["private_cat"].pk),
            },
        },
    )
    result = json_at(data, "createItem")
    assert json_at(result, "node") is None
    hidden_errors = json_list(result, "errors")
    assert [json_at(e, "field") for e in hidden_errors] == ["categoryId"]
    assert models.Item.objects.count() == before
    assert not models.Item.objects.filter(name="AttachHidden").exists()

    latest_pk = models.Category.objects.latest("pk").pk
    assert latest_pk is not None
    missing_pk = latest_pk + 10_000
    missing = _post_graphql(
        _CREATE_ITEM,
        client=client,
        variables={
            "d": {
                "name": "AttachMissing",
                "categoryId": _global_id("products.category", missing_pk),
            },
        },
    )
    missing_payload = response_json(missing)
    assert "errors" not in missing_payload, missing_payload
    missing_result = json_at(missing_payload, "data", "createItem")
    assert json_at(missing_result, "node") is None
    assert json_at(missing_result, "errors") == hidden_errors
    assert not models.Item.objects.filter(name="AttachMissing").exists()

    # Visible public category: the same caller's same create succeeds.
    response = _post_graphql(
        _CREATE_ITEM,
        client=client,
        variables={
            "d": {
                "name": "AttachVisible",
                "categoryId": _global_id("products.category", chain["public_cat"].pk),
            },
        },
    )
    payload = response_json(response)
    assert "errors" not in payload, payload
    result = json_at(payload, "data", "createItem")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {
        "name": "AttachVisible",
        "category": {"name": chain["public_cat"].name},
    }


@pytest.mark.django_db(transaction=True)
def test_update_item_explicit_null_category_id_is_field_error() -> None:
    """Explicit ``categoryId: null`` is a field-keyed null error, not an IntegrityError leak.

    Live ``/graphql`` acceptance for the FK decode null guard. Create ``ItemInput``
    declares ``categoryId: ID!`` (GraphQL rejects null before the resolver), so this
    exercises the optional ``ItemPartialInput.categoryId`` on ``updateItem`` - the
    wire path that can deliver an explicit ``null`` for a ``null=False`` FK.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="HasCategory",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "change_item")

    data = _graphql_data(
        _UPDATE_ITEM,
        client=client,
        variables={"id": _global_id("products.item", item.pk), "d": {"categoryId": None}},
    )
    result = json_at(data, "updateItem")
    assert json_at(result, "node") is None
    assert json_at(result, "errors") == [
        {"field": "categoryId", "messages": ["This field cannot be null."], "codes": ["null"]},
    ]
    item.refresh_from_db()
    assert item.category_id == category.pk


@pytest.mark.django_db(transaction=True)
def test_update_item_explicit_null_scalar_name_is_field_error() -> None:
    """Explicit ``name: null`` on a non-nullable scalar field returns a field-keyed null error.

    Live ``/graphql`` acceptance for ``_explicit_null_error``. ``ItemPartialInput.name``
    is optional in the GraphQL schema, so sending ``name: null`` reaches the resolver where
    it is rejected with a ``null`` FieldError before attempting a DB write.
    """
    create_users(1)
    seed_data(1)
    item = models.Item.objects.earliest("pk")
    orig_name = item.name
    client = _login_with_perm("staff_1", "change_item")

    data = _graphql_data(
        _UPDATE_ITEM,
        client=client,
        variables={"id": _global_id("products.item", item.pk), "d": {"name": None}},
    )
    result = json_at(data, "updateItem")
    assert json_at(result, "node") is None
    assert json_at(result, "errors") == [
        {"field": "name", "messages": ["This field cannot be null."], "codes": ["null"]},
    ]
    item.refresh_from_db()
    assert item.name == orig_name


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("id_shape", ["malformed", "raw-pk"], ids=["malformed", "raw-pk"])
def test_update_item_malformed_id_is_field_error_no_coercion_crash(id_shape: str) -> None:
    """A malformed / raw-pk ``id:`` on `updateItem` -> `FieldError` on `id`, no crash.

    The ``id:`` is `ID!` and decoded server-side; a string that is not a well-formed
    GlobalID - a raw pk, or garbage - is a `FieldError` on ``id`` decided BEFORE any
    lookup, never coerced to a bare pk that an integer-pk model would raise a Django
    ``ValueError`` (top-level 500) on at ``.get(pk=...)``.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="Untouched",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "change_item")

    bad_id = "not-a-global-id" if id_shape == "malformed" else str(item.pk)
    data = _graphql_data(
        _UPDATE_ITEM,
        client=client,
        variables={"id": bad_id, "d": {"name": "Renamed"}},
    )
    result = json_at(data, "updateItem")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["id"]
    item.refresh_from_db()
    assert item.name == "Untouched"


@pytest.mark.django_db(transaction=True)
def test_create_item_malformed_category_id_is_relation_field_error() -> None:
    """A MALFORMED `categoryId` is the in-band relation `FieldError`, not a top-level error.

    Relation ids are the raw `ID` string the package decodes server-side, so a value
    that is not a GlobalID at all fails that decode inside the resolver: the payload
    carries the same `categoryId` relation error a well-formed wrong-type or hidden id
    gets, `data` is not nulled, and no row is written.
    """
    create_users(1)
    seed_data(1)
    client = _login_with_perm("view_item_1", "add_item")

    data = _graphql_data(
        _CREATE_ITEM,
        client=client,
        variables={"d": {"name": "Malformed", "categoryId": "not-a-valid-global-id"}},
    )
    assert json_at(data, "createItem") == {
        "node": None,
        "errors": [
            {"field": "categoryId", "messages": ["Invalid id for relation 'categoryId'."]},
        ],
    }
    assert not models.Item.objects.filter(name="Malformed").exists()


@pytest.mark.django_db(transaction=True)
def test_update_item_wellformed_id_uncoercible_node_id_is_not_found_no_crash() -> None:
    """A well-formed ``Item`` ``id:`` carrying an uncoercible ``node_id`` -> not-found, no 500.

    Distinct from the malformed case above: this ``id`` IS a well-formed
    ``products.item`` GlobalID, so it passes decode and the type-check - but
    its ``node_id`` (``"abc"``) is not a valid integer-pk literal. The ``id`` is
    coerced through the model's pk field and, failing, treated as not-found - a
    ``FieldError`` on ``id`` (indistinguishable from a missing row), NEVER reaching
    ``.get(pk="abc")`` where Django would raise a top-level ``ValueError`` (500) and
    leak the pk column type. Pins the ``coerce_lookup_id`` UNCOERCIBLE_PK branch
    over the live HTTP stack (the malformed test above exercises only DECODE_FAILED,
    the wrong-type test only WRONG_MODEL).
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="Untouched",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "change_item")

    bad_id = str(_global_id("products.item", "abc"))
    data = _graphql_data(
        _UPDATE_ITEM,
        client=client,
        variables={"id": bad_id, "d": {"name": "Renamed"}},
    )
    result = json_at(data, "updateItem")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["id"]
    item.refresh_from_db()
    assert item.name == "Untouched"


@pytest.mark.django_db(transaction=True)
def test_create_item_wellformed_relation_id_uncoercible_node_id_is_field_error_no_crash() -> None:
    """A well-formed ``Category`` ``categoryId`` with an uncoercible ``node_id`` -> ``FieldError``.

    The relation analogue of the case above. ``categoryId`` is typed ``GlobalID``,
    and a well-formed ``products.category`` GlobalID carrying ``node_id="abc"``
    passes both Strawberry argument coercion (it IS a valid GlobalID, unlike the
    top-level-error malformed case) and the type-check (it IS a Category id) -
    but ``"abc"`` is not a valid integer pk. It is coerced and mapped to the uniform
    relation ``FieldError`` on ``categoryId``, never reaching ``filter(pk__in=["abc"])``
    where Django would raise a top-level ``ValueError`` (500). No row is written.
    """
    create_users(1)
    seed_data(1)
    client = _login_with_perm("view_item_1", "add_item")
    before = models.Item.objects.count()

    bad_cat = str(_global_id("products.category", "abc"))
    data = _graphql_data(
        _CREATE_ITEM,
        client=client,
        variables={"d": {"name": "UncoercibleRel", "categoryId": bad_cat}},
    )
    result = json_at(data, "createItem")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["categoryId"]
    assert models.Item.objects.count() == before
    assert not models.Item.objects.filter(name="UncoercibleRel").exists()


# A syntactically-valid but absurdly large integer ``node_id``: ``to_python`` casts
# it to a Python int cleanly (no range check), so it would reach the ORM where
# SQLite's parameter binding raises a raw ``OverflowError``. The coercion holds it to
# the integer range the database stores for the pk column
# (``DatabaseOperations.integer_field_range``) -> uncoercible (not found).
_ABSURD_INTEGER_NODE_ID = "9" * 400


@pytest.mark.django_db(transaction=True)
def test_create_item_relation_id_absurd_huge_pk_is_field_error_no_overflow() -> None:
    """An out-of-range ``Category`` relation pk is a ``FieldError`` on ``categoryId``, never a 500.

    The pk never reaches an ``OverflowError``.

    A well-formed ``products.category`` GlobalID whose ``node_id`` is an absurd
    integer (``"9" * 400``) passes decode and the type-check. ``to_python``
    casts it to a Python int without range-checking; bound raw in the relation
    visibility ``filter(pk__in=[...])``, SQLite would raise a top-level
    ``OverflowError`` (500). The shared pk coercer holds the value to the integer
    range the database stores for the pk column
    (``DatabaseOperations.integer_field_range``), so the out-of-range value is
    uncoercible -> the uniform relation ``FieldError`` on ``categoryId``, no query
    issued, no row written.
    """
    create_users(1)
    seed_data(1)
    client = _login_with_perm("view_item_1", "add_item")
    before = models.Item.objects.count()

    huge_cat = str(_global_id("products.category", _ABSURD_INTEGER_NODE_ID))
    data = _graphql_data(
        _CREATE_ITEM,
        client=client,
        variables={"d": {"name": "HugePk", "categoryId": huge_cat}},
    )
    result = json_at(data, "createItem")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["categoryId"]
    assert models.Item.objects.count() == before
    assert not models.Item.objects.filter(name="HugePk").exists()


@pytest.mark.django_db(transaction=True)
def test_update_item_id_absurd_huge_pk_is_not_found_no_overflow() -> None:
    """An out-of-range top-level ``id:`` is a not-found ``FieldError`` on ``id``, like the relation path.

    The top-level ``updateItem`` ``id:`` analogue. ``.get(pk=<huge>)`` happens to
    return ``DoesNotExist`` on SQLite (not an overflow), so this path already
    behaved; the coercer change makes it decide uncoercible -> not-found at the same
    coercion step the relation path uses, BEFORE any query, so both paths handle an
    out-of-range pk identically. The item is untouched.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="Untouched",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "change_item")

    huge_id = str(_global_id("products.item", _ABSURD_INTEGER_NODE_ID))
    data = _graphql_data(
        _UPDATE_ITEM,
        client=client,
        variables={"id": huge_id, "d": {"name": "Renamed"}},
    )
    result = json_at(data, "updateItem")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["id"]
    item.refresh_from_db()
    assert item.name == "Untouched"


@pytest.mark.django_db(transaction=True)
def test_mutation_response_keeps_relation_with_bounded_query_count() -> None:
    """A mutation response selecting a relation has no N+1 and no lazy query.

    The behavioral tier of ``spec-035`` Decision 4 (a mutation plan introduces no projection): a
    ``createItem`` response selecting ``node { name category { name } }`` is wrapped
    in ``CaptureQueriesContext``. The post-write re-fetch is one optimizer-planned
    ``products_item`` queryset that keeps ``select_related`` / ``prefetch_related``
    for the ``category`` relation, so exactly ONE ``products_category`` query
    services it (no N+1) and no deferred-field lazy refetch fires (a regression
    would show as an extra ``products_item`` SELECT after the re-fetch).

    The absolute bounded count is DERIVED from a real run (BUILD.md forbids
    guessing it). A write needs an authorized caller, so the count includes the
    auth machinery; each query is annotated below (the per-query breakdown is pinned
    in the inline comment beside the count assertion). The exact
    ``only_fields`` / ``deferred_loading`` plan state is
    the package mirror's job (``tests/optimizer/test_walker.py``) - this
    live tier pins only the load-bearing behavior, NOT a column-exact SQL snapshot.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("view_item_1", "add_item")

    with CaptureQueriesContext(connection) as captured:
        data = _graphql_data(
            _CREATE_ITEM,
            client=client,
            variables={
                "d": {
                    "name": "G2Widget",
                    "categoryId": _global_id("products.category", category.pk),
                },
            },
        )
    result = json_at(data, "createItem")
    assert json_at(result, "errors") == []
    # The relation renders WITHOUT an error (planned, not a broken / lazy FK).
    assert json_at(result, "node") == {"name": "G2Widget", "category": {"name": category.name}}

    # The statements, derived from a real run (stable across runs), each pinned under its
    # table or transaction verb:
    #   BEGIN + COMMIT                                    = 2 (the DjangoSchema
    #                                                         completion-spanning
    #                                                         transaction - mutation atomicity)
    #   SAVEPOINT + RELEASE                               = 2 (the pipeline's inner
    #                                                         atomic, nested)
    #   session + auth_user + user_perms + group_perms    = 4 (authorized-caller
    #                                                         machinery)
    #   relation-id visibility decode: products_category  = 1 (the
    #                                                         categoryId is resolved
    #                                                         through CategoryType.
    #                                                         get_queryset before write)
    #   validate_constraints: category-FK + item-unique   = 2 (full_clean before save)
    #   INSERT products_item                              = 1
    #   post-write re-fetch: products_item                = 1 (optimizer-planned)
    #   the `category` relation:  products_category       = 1 (select_related/prefetch;
    #                                                         no N+1, no lazy refetch)
    # plus, where rows lock, the decode's post-lock re-read of products_category.
    sql = captured_sql(captured)
    assert statement_counts(sql) == {
        "BEGIN": 1,
        "SAVEPOINT": 1,
        "RELEASE": 1,
        "COMMIT": 1,
        "django_session": 1,
        "auth_user": 1,
        "auth_permission": 2,
        "products_item": 3,
        "products_category": 3 + post_lock_rereads(1),
    }, sql
    # The load-bearing property: the re-fetch reads the item once and the relation
    # once - a deferred-field lazy refetch or an N+1 would add EXTRA products SELECTs.
    item_selects = [
        s for s in sql if "products_item" in s.lower() and s.strip().upper().startswith("SELECT")
    ]
    category_selects = [
        s
        for s in sql
        if "products_category" in s.lower() and s.strip().upper().startswith("SELECT")
    ]
    # One re-fetch SELECT for the item, plus the validate_constraints SELECT-1.
    assert len([s for s in item_selects if "select 1" not in s.lower()]) == 1, sql
    # TWO real category SELECTs (plus the validate_constraints SELECT-1, and the
    # decode's post-lock re-read where rows lock): the relation-id visibility decode
    # and the post-write re-fetch relation - neither is an N+1 / lazy refetch.
    category_reads = [s for s in category_selects if "select 1" not in s.lower()]
    assert len(category_reads) == 2 + post_lock_rereads(1), sql


@pytest.mark.django_db
def test_emitted_globalid_is_model_anchored() -> None:
    """An emitted ``node { id }`` decodes to the Django model label, not the type name.

    Under the model-label default, ``ItemType``'s ``GlobalID``
    carries ``products.item:<pk>`` (``models.Item._meta.label_lower``), not the
    GraphQL type name ``ItemType``. Decode the API-emitted ``id`` via
    ``relay.GlobalID.from_id`` and assert the model-label payload.

    Runs as ``staff_1`` so the first item is visible regardless of its
    (``seed_data`` fixed-seed) ``is_private`` / category privacy under the
    activated cascade hooks (spec-034); the GlobalID emit/decode subject
    is orthogonal to visibility.
    """
    seed_data(1)
    client = _staff_client()
    item = models.Item.objects.earliest("id")
    data = _graphql_data(
        "query { allItems { edges { node { id name } } } }",
        client=client,
    )
    nodes = [json_at(edge, "node") for edge in json_list(data, "allItems", "edges")]
    emitted = next(node for node in nodes if json_at(node, "name") == item.name)
    parsed = relay.GlobalID.from_id(json_str(emitted, "id"))
    assert parsed.type_name == models.Item._meta.label_lower
    assert parsed.node_id == str(item.pk)


@pytest.mark.django_db
def test_globalid_filter_round_trip() -> None:
    """THE headline GlobalID workflow: feed an emitted GlobalID straight back as a filter.

    Take the model-label ``id`` the products API just emitted for one item and
    feed it back verbatim as ``filter: { id: { exact: "<that id>" } }``; the
    strategy-aware filter ([Decision 13]) accepts the model-label payload it
    emits and returns exactly that one row. Uses the API-emitted id (not a
    reconstructed one) so the test proves true emit -> filter symmetry.

    Runs as ``staff_1`` so the target item is visible for both the emit and the
    filter-round-trip under the activated cascade hooks (spec-034); the
    emit -> filter symmetry subject is orthogonal to visibility.
    """
    seed_data(1)
    client = _staff_client()
    target = models.Item.objects.earliest("id")
    data = _graphql_data(
        "query { allItems { edges { node { id name } } } }",
        client=client,
    )
    emitted_nodes = [json_at(edge, "node") for edge in json_list(data, "allItems", "edges")]
    emitted = next(node for node in emitted_nodes if json_at(node, "name") == target.name)
    emitted_id = json_str(emitted, "id")

    _assert_graphql_data(
        f'query {{ allItems(filter: {{ id: {{ exact: "{emitted_id}" }} }}) '
        "{ edges { node { id name } } } }",
        {"allItems": {"edges": [{"node": {"id": emitted_id, "name": target.name}}]}},
        client=client,
    )


@pytest.mark.django_db
def test_type_strategy_opt_out_reproduces_type_name(
    project_schema_override: Callable[[], None],
) -> None:
    """``RELAY_GLOBALID_STRATEGY = "type"`` opts back into the GraphQL-type-name payload.

    Ordering matters here: the override is applied *before*
    ``reload_all_project_app_schemas()`` finalizes the schema (the fakeshop
    fixtures reload at finalization, so a strategy override must precede the
    reload or the test silently exercises the default schema). Under the ``type``
    strategy ``ItemType``'s ``id`` reproduces the GraphQL type name ``ItemType``
    (== ``ItemType.__name__``, no ``Meta.name``), NOT the model label. The
    function-scoped override fixture re-reloads the default-strategy schema for siblings.

    Runs as ``staff_1`` so the first item is visible regardless of its
    (``seed_data`` fixed-seed) privacy under the activated cascade hooks
    (spec-034); the strategy opt-out subject is orthogonal to visibility.
    """
    seed_data(1)
    client = _staff_client()
    item = models.Item.objects.earliest("id")
    with override_settings(
        DJANGO_STRAWBERRY_FRAMEWORK={"RELAY_GLOBALID_STRATEGY": "type"},
    ):
        project_schema_override()
        data = _graphql_data(
            "query { allItems { edges { node { id name } } } }",
            client=client,
        )
        nodes = [json_at(edge, "node") for edge in json_list(data, "allItems", "edges")]
        emitted = next(node for node in nodes if json_at(node, "name") == item.name)
        parsed = relay.GlobalID.from_id(json_str(emitted, "id"))
        assert parsed.type_name == "ItemType"
        assert parsed.node_id == str(item.pk)


@pytest.mark.django_db
def test_products_optimizer_merges_duplicate_root_field_nodes_over_http() -> None:
    """Through the connection wrapper: duplicate-root-field merge holds.

    The two `allItems` connection selections still merge into one node set (each
    `node` carries both `name` and `category { name }`) issuing exactly ONE
    `allItems` slice query, and NO COUNT runs (products declare no
    `Meta.connection`). Under the activated cascade hooks (spec-034) the
    forward FK `item.category` plans no `select_related` - `CategoryType`
    defines a custom `get_queryset`, so the optimizer downgrades it to a
    `Prefetch` (the shipped `get_queryset` -> `Prefetch` rule). The
    merged shape is therefore a deterministic 2 products queries - one `allItems`
    slice + one `category` prefetch, no inter-products JOIN - and an unmerged
    shape would issue two item slices instead of one. Run anonymously (no auth
    queries pollute the count); the cascade narrows rows to the anonymously
    visible set (public items under public categories), so the expected rows are
    derived from the equivalent post-cascade ORM query (API == ORM), keeping the
    pin robust across `seed_data`'s fixed-seed Item privacy. The appended
    deterministic `ORDER BY pk` matches `.order_by("id")` (`id` IS the pk).
    """
    seed_data(1)
    expected = [
        {"node": {"name": item.name, "category": {"name": item.category.name}}}
        for item in models.Item.objects.select_related("category")
        .filter(is_private=False, category__is_private=False)
        .order_by("id")
    ]
    assert expected, (
        "fixture must be non-empty - an empty page skips the category prefetch this test counts"
    )

    with CaptureQueriesContext(connection) as captured:
        data = _graphql_data(
            """
            query {
              allItems { edges { node { name } } }
              allItems { edges { node { category { name } } } }
            }
            """,
        )

    assert data == {"allItems": {"edges": expected}}
    # One allItems slice (the merge) + one category Prefetch (the hook downgrade),
    # no COUNT, no inter-products JOIN.
    sql = captured_sql(captured)
    assert table_reads(sql, *_PRODUCTS_TABLES) == {
        **_NO_PRODUCTS_READS,
        "products_item": 1,
        "products_category": 1,
    }, [statement_table(statement) for statement in sql]
    item_slices = [q for q in captured if "products_item" in q["sql"].lower()]
    assert len(item_slices) == 1, [q["sql"] for q in captured]
    assert any("products_category" in q["sql"].lower() for q in captured)
    assert not any(
        "products_item" in q["sql"].lower()
        and "products_category" in q["sql"].lower()
        and "join" in q["sql"].lower()
        for q in captured
    )


@pytest.mark.django_db
def test_products_optimizer_prefetches_nested_reverse_fk_depth_2_over_http() -> None:
    """Three table reads serve the exact visible category/item/entry graph, with no COUNT.

    Raw relation-list order is not the claim. IDs keep every row attached to
    its independently derived parent even if equal text values occur elsewhere.
    """
    seed_data(1)
    visible_categories = models.Category.objects.filter(is_private=False)
    visible_items = models.Item.objects.filter(is_private=False, category__is_private=False)
    visible_entries = models.Entry.objects.filter(
        is_private=False,
        item__is_private=False,
        item__category__is_private=False,
        property__is_private=False,
        property__category__is_private=False,
    )
    assert 0 < visible_categories.count() < _RELAY_MAX_RESULTS
    assert visible_items.exists(), "the nested item projection needs a populated witness"
    assert visible_entries.exists(), "the depth-two entry projection needs a populated witness"
    expected: dict[str, object] = {}
    for category in visible_categories.order_by("pk"):
        expected_items: dict[str, object] = {}
        for item in visible_items.filter(category=category).order_by("pk"):
            expected_items[global_id_for(products_schema.ItemType, item.pk)] = {
                "name": item.name,
                "entries": {
                    global_id_for(products_schema.EntryType, entry.pk): entry.value
                    for entry in visible_entries.filter(item=item).order_by("pk")
                },
            }
        expected[global_id_for(products_schema.CategoryType, category.pk)] = {
            "name": category.name,
            "items": expected_items,
        }

    with CaptureQueriesContext(connection) as captured:
        data = _graphql_data(
            """
            query {
              allCategories {
                edges {
                  node {
                    id name
                    items {
                      id name
                      entries { id value }
                    }
                  }
                }
              }
            }
            """,
        )
    categories = [json_object(edge, "node") for edge in json_list(data, "allCategories", "edges")]
    items = [item for category in categories for item in json_list(category, "items")]
    entries = [entry for item in items for entry in json_list(item, "entries")]
    observed: dict[str, object] = {}
    for category in categories:
        observed_items: dict[str, object] = {}
        for item in json_list(category, "items"):
            observed_items[json_str(item, "id")] = {
                "name": json_str(item, "name"),
                "entries": {
                    json_str(entry, "id"): json_str(entry, "value")
                    for entry in json_list(item, "entries")
                },
            }
        observed[json_str(category, "id")] = {
            "name": json_str(category, "name"),
            "items": observed_items,
        }
    assert observed == expected
    # Retain cardinalities as well: duplicate IDs must not disappear into the maps.
    assert len(categories) == visible_categories.count()
    assert len(items) == visible_items.count()
    assert len(entries) == visible_entries.count()
    sql = captured_sql(captured)
    assert [statement_table(statement) for statement in sql] == [
        "products_category",
        "products_item",
        "products_entry",
    ], sql
    assert [statement for statement in sql if "COUNT(" in statement.upper()] == [], sql


# The connection caps an un-paginated default page (and any explicit ``first:``)
# at ``relay_max_results``; Strawberry rejects a ``first:`` above it outright.
# 100 is Strawberry's default ``StrawberryConfig.relay_max_results``; the fakeshop
# schema sets no override. Used by the staff full-set cascade pin (staff sees all
# rows, capped at 100) and the reverse-FK depth-2 pin's under-cap precondition.
# The forward-FK depth-2 pin below runs anonymously under the activated cascade
# (spec-034): the cascade narrows the visible entry set well under the
# cap, so that pin does not exercise the cap boundary.
_RELAY_MAX_RESULTS = 100


@pytest.mark.django_db
def test_products_optimizer_selects_nested_forward_fk_depth_2_over_http() -> None:
    """Under the activated cascade: depth-2 forward-FK plans a Prefetch chain.

    With the cascade hooks active, `ItemType` and
    `CategoryType` both define a custom `get_queryset`, so the optimizer
    downgrades each forward FK in the `item -> category` chain to a
    `Prefetch` (the shipped `get_queryset` -> `Prefetch` rule). The traversal is
    therefore a deterministic 3 products queries - one `allEntries` slice + one
    `item` prefetch + one `category` prefetch - with NO inter-products JOIN, and
    the cascade adds zero round-trips (its `__in` subqueries compile inline,
    spec-034 Decision 7). Run anonymously (no auth queries pollute the count); the cascade
    narrows the visible entries to those passing the full
    Entry -> Item -> Category / Entry -> Property -> Category chain, well under the
    `relay_max_results` cap, so the expected page is the entire visible set in pk
    order, derived from the equivalent post-cascade ORM query (API == ORM, robust
    across `seed_data`'s fixed-seed Item/Entry/Property privacy). The appended
    `ORDER BY pk` matches `.order_by("id")` (`id` IS the pk).
    """
    seed_data(1)
    visible_entries = (
        models.Entry.objects.select_related("item__category")
        .filter(
            is_private=False,
            item__is_private=False,
            item__category__is_private=False,
            property__is_private=False,
            property__category__is_private=False,
        )
        .order_by("id")
    )
    assert 0 < visible_entries.count() <= _RELAY_MAX_RESULTS, (
        "cascade-narrowed visible set must be non-empty (an empty page skips the item and "
        "category prefetches this test counts) and stay under the cap for the full-set assertion"
    )
    expected = [
        {
            "node": {
                "id": _global_id(models.Entry._meta.label_lower, entry.pk),
                "value": entry.value,
                "item": {
                    "id": _global_id(models.Item._meta.label_lower, entry.item_id),
                    "name": entry.item.name,
                    "category": {
                        "id": _global_id(
                            models.Category._meta.label_lower,
                            entry.item.category_id,
                        ),
                        "name": entry.item.category.name,
                    },
                },
            },
        }
        for entry in visible_entries
    ]

    with CaptureQueriesContext(connection) as captured:
        data = _graphql_data(
            """
            query {
              allEntries {
                edges {
                  node {
                    id
                    value
                    item {
                      id
                      name
                      category { id name }
                    }
                  }
                }
              }
            }
            """,
        )

    assert data == {"allEntries": {"edges": expected}}
    # Prefetch chain: entry slice + item prefetch + category prefetch, no COUNT.
    sql = captured_sql(captured)
    assert [statement_table(statement) for statement in sql] == [
        "products_entry",
        "products_item",
        "products_category",
    ], sql
    # The cascade composed inline (zero added round-trips) and the forward FK
    # downgraded to a Prefetch chain rather than a select_related JOIN.
    all_sql = " ".join(query["sql"] for query in captured)
    assert "IN (SELECT" in all_sql
    assert not any(
        "products_entry" in q["sql"].lower()
        and "products_item" in q["sql"].lower()
        and "join" in q["sql"].lower()
        for q in captured
    )


_NODES_ENTRIES_BY_TYPE = """
query($ids: [ID!]!) {
  nodes(ids: $ids) {
    ... on ItemType { entriesConnection { edges { node { value property { id } } } } }
    ... on PropertyType { entriesConnection { edges { node { value property { id name } } } } }
  }
}
"""


@pytest.mark.django_db
def test_products_optimizer_plans_each_type_conditioned_branch_of_nodes_over_http() -> None:
    """``nodes(ids:)`` plans an item's and a property's ``entriesConnection`` for their own selections.

    Both branches reach the response path ``nodes.entriesConnection`` and differ only
    in the object type they run on: the item branch selects ``property { id }``, the
    property branch ``property { id name }``. Each branch's planned ``Prefetch`` of
    ``property`` loads the columns its own selection reads, so the statements are the
    same whichever branch resolves first, and no property row is reloaded for the
    ``name`` the other branch's plan did not project.
    """
    create_users(1)
    seed_data(1)
    entry = models.Entry.objects.select_related("item", "property").order_by("pk").first()
    assert entry is not None
    item_id = global_id_for(products_schema.ItemType, entry.item.pk)
    property_id = global_id_for(products_schema.PropertyType, entry.property.pk)
    client = _login("staff_1")

    def _property_branch(ids: list[str]) -> tuple[set[object], list[str]]:
        with CaptureQueriesContext(connection) as captured:
            data = _graphql_data(_NODES_ENTRIES_BY_TYPE, client=client, variables={"ids": ids})
        property_branch = json_list(data, "nodes")[ids.index(property_id)]
        names = {
            json_at(edge, "node", "property", "name")
            for edge in json_list(property_branch, "entriesConnection", "edges")
        }
        property_sql = [
            query["sql"]
            for query in captured.captured_queries
            if '"products_property"' in query["sql"]
        ]
        return names, property_sql

    item_first_names, item_first_sql = _property_branch([item_id, property_id])
    property_first_names, property_first_sql = _property_branch([property_id, item_id])

    assert {"item_first": item_first_names, "property_first": property_first_names} == {
        "item_first": {entry.property.name},
        "property_first": {entry.property.name},
    }
    assert len(item_first_sql) == len(property_first_sql), (item_first_sql, property_first_sql)


@pytest.mark.django_db
def test_all_items_dangling_forward_fk_is_the_non_null_completion_error_only() -> None:
    """A dangling forward FK read live surfaces graphql-core's completion guard, nothing rawer.

    The `Category` row is removed through a raw cursor with constraint checks
    disabled, emulating the data-integrity anomaly a restore or a partial import
    leaves behind. The forward resolver's descriptor read then raises
    ``Category.DoesNotExist`` at resolve time and the containment collapses it to
    ``None``, so the only thing reaching the wire is graphql-core's own non-null
    completion message for `ItemType.category`: exactly one error, `data` nulled under
    it, and no ORM descriptor / `AttributeError` text. The row runs under
    `_ERROR_POLICY_PASS_THROUGH` because the shipped error policy replaces every
    unexpected message with its stable production one, which would make the
    distinguishing half of this claim unreadable.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.filter(category=category).first()
    assert item is not None
    client = _staff_client()

    with connection.constraint_checks_disabled():
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM products_category WHERE id = %s", [category.pk])
        try:
            with override_settings(**_ERROR_POLICY_PASS_THROUGH):
                response = _post_graphql(
                    "{ allItems { edges { node { name category { name } } } } }",
                    client=client,
                )
            assert response.status_code == 200
            payload = response_json(response)
            assert len(json_list(payload, "errors")) == 1, payload
            message = json_str(payload, "errors", 0, "message")
            assert message == "Cannot return null for non-nullable field ItemType.category."
            assert "DoesNotExist" not in message
            assert "AttributeError" not in message
            assert json_at(payload, "data") is None
        finally:
            # Remove every row whose FK now dangles off the deleted category, children
            # before parents, BEFORE constraint checks come back on so the fixture
            # teardown's ``PRAGMA foreign_key_check`` sees a consistent database.
            models.Entry.objects.filter(property__category_id=category.pk).delete()
            models.Entry.objects.filter(item__category_id=category.pk).delete()
            models.Property.objects.filter(category_id=category.pk).delete()
            models.Item.objects.filter(category_id=category.pk).delete()


@pytest.mark.django_db
def test_products_categories_filter_by_name_exact_as_staff() -> None:
    """A staff user clears ``CategoryFilter.check_name_permission`` and filters by name."""
    seed_data(1)
    category = models.Category.objects.earliest("id")
    _assert_graphql_data(
        f"query {{ allCategories(filter: {{ name: {{ exact: {json.dumps(category.name)} }} }}) "
        "{ edges { node { name } } } }",
        {"allCategories": {"edges": [{"node": {"name": category.name}}]}},
        client=_staff_client(),
    )


@pytest.mark.django_db
def test_products_categories_filter_by_name_denied_for_anonymous() -> None:
    """An anonymous user filtering by ``Category.name`` (exact) is rejected by the gate."""
    seed_data(1)
    category = models.Category.objects.earliest("id")
    response = _post_graphql(
        f"query {{ allCategories(filter: {{ name: {{ exact: {json.dumps(category.name)} }} }}) "
        "{ edges { node { name } } } }",
    )
    payload = response_json(response)
    assert "errors" in payload, payload
    assert json_at(payload, "data") is None, payload
    assert json_str(payload, "errors", 0, "message") == _FILTER_GATE_DENIAL


@pytest.mark.django_db
def test_products_categories_name_permission_fires_for_non_exact_lookup() -> None:
    """The gate fires for a NON-``exact`` lookup too (regression guard).

    The gate keys on the source field, not on the lookup-expanded form key
    (of which only ``exact``, the suffix-free key, names the field), so an
    anonymous ``name: { iContains: ... }`` filter is rejected exactly like
    the ``exact`` form.
    """
    seed_data(1)
    category = models.Category.objects.earliest("id")
    response = _post_graphql(
        f"query {{ allCategories(filter: {{ name: {{ iContains: {json.dumps(category.name[:2])} }} }}) "
        "{ edges { node { name } } } }",
    )
    payload = response_json(response)
    assert "errors" in payload, payload
    assert json_at(payload, "data") is None, payload
    assert json_str(payload, "errors", 0, "message") == _FILTER_GATE_DENIAL


@pytest.mark.django_db
def test_products_items_related_category_name_permission_fires_for_anonymous() -> None:
    """A child ``RelatedFilter`` permission gate fires through the live API."""
    seed_data(1)
    category = models.Category.objects.earliest("id")
    response = _post_graphql(
        f"query {{ allItems(filter: {{ category: {{ name: {{ exact: {json.dumps(category.name)} }} }} }}) "
        "{ edges { node { name } } } }",
    )
    payload = response_json(response)
    assert "errors" in payload, payload
    assert json_at(payload, "data") is None, payload
    assert json_str(payload, "errors", 0, "message") == _FILTER_GATE_DENIAL


@pytest.mark.django_db
def test_products_items_flat_category_name_permission_fires_for_anonymous() -> None:
    """The FLAT twin ``categoryName`` fires the same target gate as ``category: { name }``.

    ``ItemFilter`` exposes both the nested ``category`` branch and a generated
    flat traversal leaf ``categoryName`` (source path ``category__name``) that
    constrain the same column. Both must be equally gated: spelling the predicate
    flat must not bypass ``CategoryFilter.check_name_permission``. Ungated, the
    flat leaf would return rows anonymously (a silent authorization bypass); it
    is denied identically to the nested form.
    """
    seed_data(1)
    category = models.Category.objects.earliest("id")
    response = _post_graphql(
        f"query {{ allItems(filter: {{ categoryName: {{ exact: {json.dumps(category.name)} }} }}) "
        "{ edges { node { name } } } }",
    )
    payload = response_json(response)
    assert "errors" in payload, payload
    assert json_at(payload, "data") is None, payload
    assert json_str(payload, "errors", 0, "message") == _FILTER_GATE_DENIAL


@pytest.mark.django_db
def test_products_items_deep_flat_category_name_permission_fires_for_anonymous() -> None:
    """A DEEP flat twin fires the full target gate chain the nested form fires.

    ``entriesPropertyCategoryName`` (source path
    ``entries__property__category__name``) is generated by ``RelatedFilter``
    expansion across ``Item -> entries (EntryFilter) -> property (PropertyFilter)
    -> category (CategoryFilter) -> name``. The flat-leaf gating walks that
    declared chain and fires the terminal ``CategoryFilter.check_name_permission``,
    so the deep flat spelling is denied for an anonymous user exactly like
    ``entries: { some: { property: { category: { name: ... } } } }``.
    """
    seed_data(1)
    category = models.Category.objects.earliest("id")
    response = _post_graphql(
        "query { allItems(filter: { entriesPropertyCategoryName: "
        f"{{ exact: {json.dumps(category.name)} }} }}) "
        "{ edges { node { name } } } }",
    )
    payload = response_json(response)
    assert "errors" in payload, payload
    assert json_at(payload, "data") is None, payload
    assert json_str(payload, "errors", 0, "message") == _FILTER_GATE_DENIAL


def _category_name_filter(category: models.Category) -> str:
    """``allCategories`` filtered by ``name``, the field ``CategoryFilter.check_name_permission`` gates."""
    return (
        f"query {{ allCategories(filter: {{ name: {{ exact: {json.dumps(category.name)} }} }}) "
        "{ edges { node { name } } } }"
    )


def _replace_category_name_gate(
    monkeypatch: pytest.MonkeyPatch,
    gate: Callable[[CategoryFilter, object], object],
) -> None:
    """Install ``gate`` as the shipped ``CategoryFilter.check_name_permission`` for one test."""
    monkeypatch.setattr(CategoryFilter, "check_name_permission", gate)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "result",
    [
        False,
        0,
        0.0,
        "",
        [],
        "yes",
        1,
        object(),
    ],
    ids=[
        "false",
        "zero",
        "zero-float",
        "empty-str",
        "empty-list",
        "truthy-str",
        "one",
        "object",
    ],
)
def test_products_category_name_gate_denies_on_any_return_but_none_or_true(
    monkeypatch: pytest.MonkeyPatch,
    result: object,
) -> None:
    """A filter gate returning anything but ``None`` / ``True`` denies before any row is read.

    A DRF-style ``return user.is_staff`` must never read as an allow, and a truthy
    non-bool is not an explicit allow either: the read fails closed with the plain
    package denial, which carries no ``extensions``, after the gate ran once.
    """
    seed_data(1)
    category = models.Category.objects.filter(is_private=False).earliest("id")
    calls: list[object] = []

    def gate(_self: CategoryFilter, _request: object) -> object:
        calls.append(result)
        return result

    _replace_category_name_gate(monkeypatch, gate)
    with CaptureQueriesContext(connection) as captured:
        payload = response_json(_post_graphql(_category_name_filter(category)))
    assert payload["data"] is None, payload
    errors = json_list(payload, "errors")
    assert len(errors) == 1, payload
    assert json_str(errors[0], "message") == "Not authorized to use name on CategoryFilter."
    assert "extensions" not in json_object(errors[0]), payload
    assert calls == [result]
    assert not [q for q in captured.captured_queries if '"products_category"' in q["sql"]]


@pytest.mark.django_db
@pytest.mark.parametrize("result", [None, True], ids=["none", "true"])
def test_products_category_name_gate_allows_on_none_or_true(
    monkeypatch: pytest.MonkeyPatch,
    result: object,
) -> None:
    """``None`` (the raise-to-deny form's fall-through) and ``True`` both allow, and fire once.

    The viewer is anonymous, whom the shipped gate denies, so the filtered page is
    the replaced gate's allow alone. The filter names ``name`` at the top level and
    inside ``and`` and ``or``; an allowing gate is recorded for the request, so the
    later mentions skip it.
    """
    seed_data(1)
    category = models.Category.objects.filter(is_private=False).earliest("id")
    calls: list[object] = []

    def gate(_self: CategoryFilter, _request: object) -> object:
        calls.append(result)
        return result

    _replace_category_name_gate(monkeypatch, gate)
    name = json.dumps(category.name)
    _assert_graphql_data(
        f"query {{ allCategories(filter: {{ name: {{ exact: {name} }}, "
        f"and: [{{ name: {{ iContains: {name} }} }}], or: [{{ name: {{ exact: {name} }} }}] }}) "
        "{ edges { node { name } } } }",
        {"allCategories": {"edges": [{"node": {"name": category.name}}]}},
    )
    assert calls == [result]


@pytest.mark.django_db
@pytest.mark.parametrize("result", [None, True, False], ids=["none", "true", "false"])
def test_products_category_name_async_gate_is_refused_whatever_it_would_return(
    monkeypatch: pytest.MonkeyPatch,
    result: object,
) -> None:
    """An ``async def`` filter gate is refused before its result is read, allow or deny alike.

    The permission pass is synchronous, so the coroutine is closed unawaited: its body
    never runs and no awaited value can allow. Reading the refusal needs the
    pass-through policy (``SyncMisuseError`` is not a ``GraphQLError``).
    """
    seed_data(1)
    category = models.Category.objects.filter(is_private=False).earliest("id")
    ran: list[object] = []

    async def gate(_self: CategoryFilter, _request: object) -> object:
        ran.append(result)
        return result

    _replace_category_name_gate(monkeypatch, gate)
    with override_settings(**_ERROR_POLICY_PASS_THROUGH):
        payload = response_json(_post_graphql(_category_name_filter(category)))
    assert payload["data"] is None, payload
    message = (
        "CategoryFilter.check_name_permission returned a coroutine in a sync "
        f"permission-check context. {_GATE_ASYNC_RECOURSE}"
    )
    assert [json_str(error, "message") for error in json_list(payload, "errors")] == [message]
    assert ran == []


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("slot", "expected"),
    [(10**5000, "an unprintable int"), ([10**5000], "an unprintable list")],
    ids=["int", "list"],
)
def test_products_category_name_non_callable_gate_slot_is_refused_with_unprintable_value(
    monkeypatch: pytest.MonkeyPatch,
    slot: object,
    expected: str,
) -> None:
    """A non-callable gate slot holding an unprintable value refuses as ``ConfigurationError``.

    The refusal spells the offending slot; a bare ``repr`` of a >4300-digit int (direct
    or inside a builtin container) raises ``ValueError`` from CPython's digit limit, so
    the promised ``ConfigurationError`` never lands. Reading the refusal needs the
    pass-through policy (``ConfigurationError`` is not a ``GraphQLError``).
    """
    seed_data(1)
    category = models.Category.objects.filter(is_private=False).earliest("id")
    monkeypatch.setattr(CategoryFilter, "check_name_permission", slot)
    with override_settings(**_ERROR_POLICY_PASS_THROUGH):
        payload = response_json(_post_graphql(_category_name_filter(category)))
    assert payload["data"] is None, payload
    message = (
        "The CategoryFilter permission gate 'check_name_permission' must be callable; "
        f"got {expected}. Define check_<field>_permission as a method "
        "(def, not async def) or remove the attribute."
    )
    assert [json_str(error, "message") for error in json_list(payload, "errors")] == [message]


@pytest.mark.django_db
def test_products_items_flat_category_name_as_staff() -> None:
    """A staff user clears the flat-twin gate too - the gate denies, it does not over-block.

    Permission-equivalence cuts both ways: once the target gate is satisfied
    (staff), the flat ``categoryName`` filter runs and returns exactly the items
    under that category (the same rows the nested staff form would return).
    """
    seed_data(1)
    item = models.Item.objects.select_related("category").earliest("id")
    category_name = item.category.name
    expected_edges = [
        {"node": {"name": it.name, "category": {"name": it.category.name}}}
        for it in models.Item.objects.select_related("category")
        .filter(category__name=category_name)
        .order_by("pk")
    ]
    _assert_graphql_data(
        "query { allItems(filter: { categoryName: "
        f"{{ exact: {json.dumps(category_name)} }} }}) "
        "{ edges { node { name category { name } } } } }",
        {"allItems": {"edges": expected_edges}},
        client=_staff_client(),
    )


_SECRET_PROPERTY_NAME = "Secret"


def _entries_visible_to_anonymous() -> QuerySet[models.Entry]:
    """The entries ``EntryType.get_queryset`` serves anonymously: every row its cascade walks is public."""
    return models.Entry.objects.filter(
        is_private=False,
        item__is_private=False,
        item__category__is_private=False,
        property__is_private=False,
        property__category__is_private=False,
    )


def _rename_a_visible_property_to_secret() -> models.Category:
    """Rename the property of an anonymously visible entry to ``"Secret"``; return its category.

    ``EntryFilter.property`` declares ``queryset=Property.objects.exclude(name="Secret")``,
    so the renamed property falls outside that boundary for every viewer while its
    entry stays inside every viewer's ``EntryType.get_queryset``. The category keeps a
    second anonymously visible entry, so a predicate on the category still has rows
    inside the boundary to answer with.
    """
    visible = _entries_visible_to_anonymous().select_related("property__category")
    for entry in visible.order_by("pk"):
        category = entry.property.category
        if visible.filter(property__category=category).count() > 1:
            entry.property.name = _SECRET_PROPERTY_NAME
            entry.property.save(update_fields=["name"])
            return category
    pytest.fail("seed_data left no category with two anonymously visible entries")


class _EntryBoundaryRow(NamedTuple):
    """A flat leaf through ``EntryFilter.property``, its nested twin, and the ORM path both constrain."""

    flat: str
    nested: str
    path: str
    staff_only: bool


_ENTRY_BOUNDARY_ROWS: dict[str, _EntryBoundaryRow] = {
    "one-hop-meta-fields-path": _EntryBoundaryRow(
        "{{ propertyName: {{ exact: {value} }} }}",
        "{{ property: {{ name: {{ exact: {value} }} }} }}",
        "property__name",
        staff_only=False,
    ),
    "two-hop-meta-fields-path": _EntryBoundaryRow(
        "{{ propertyCategoryName: {{ exact: {value} }} }}",
        "{{ property: {{ category: {{ name: {{ exact: {value} }} }} }} }}",
        "property__category__name",
        staff_only=True,
    ),
    "two-hop-expanded-path": _EntryBoundaryRow(
        "{{ propertyCategoryDescription: {{ exact: {value} }} }}",
        "{{ property: {{ category: {{ description: {{ exact: {value} }} }} }} }}",
        "property__category__description",
        staff_only=False,
    ),
}


def _entry_boundary_value(row: _EntryBoundaryRow, category: models.Category) -> str:
    """The value a row's leaf compares: the secret property's name or its category's text."""
    return {
        "property__name": _SECRET_PROPERTY_NAME,
        "property__category__name": category.name,
        "property__category__description": category.description,
    }[row.path]


def _post_entry_boundary_leaf(template: str, value: str, *, staff: bool) -> JSONObject:
    filter_input = template.format(value=json.dumps(value))
    response = _post_graphql(
        f"query {{ allEntries(filter: {filter_input}) {{ edges {{ node {{ id }} }} }} }}",
        client=_staff_client() if staff else None,
    )
    return response_json(response)


#: Every (viewer, shape) the leaf answers for: staff on every shape, anonymous on the
#: shapes no permission gate denies it.
_ENTRY_BOUNDARY_ANSWERED = [
    pytest.param(viewer, shape, id=f"{viewer}-{shape}")
    for shape in sorted(_ENTRY_BOUNDARY_ROWS)
    for viewer in ("anonymous", "staff")
    if viewer == "staff" or not _ENTRY_BOUNDARY_ROWS[shape].staff_only
]


@pytest.mark.django_db
@pytest.mark.parametrize("spelling", ["flat", "nested"])
@pytest.mark.parametrize(("viewer", "shape"), _ENTRY_BOUNDARY_ANSWERED)
def test_products_entries_flat_property_leaf_stays_inside_the_explicit_queryset(
    viewer: str,
    shape: str,
    spelling: str,
) -> None:
    """A flat ``EntryFilter.property`` leaf cannot reach a property the explicit ``queryset=`` excludes.

    ``propertyName`` and ``property: { name }`` are two spellings of one
    ``RelatedFilter`` predicate, so both answer from the properties
    ``Property.objects.exclude(name="Secret")`` admits: the ``"Secret"`` property's
    entry, which the viewer otherwise sees, matches neither spelling for staff or
    anonymous, at one hop or two, through a ``Meta.fields`` path or one the
    ``RelatedFilter`` expansion generated. The ``Category.name`` shape answers for
    staff only; its anonymous denial is
    ``test_products_entries_category_name_leaf_is_denied_to_anonymous``.
    """
    seed_data(1)
    category = _rename_a_visible_property_to_secret()
    row = _ENTRY_BOUNDARY_ROWS[shape]
    value = _entry_boundary_value(row, category)
    staff = viewer == "staff"
    template = {"flat": row.flat, "nested": row.nested}[spelling]
    payload = _post_entry_boundary_leaf(template, value, staff=staff)

    visible = models.Entry.objects.all() if staff else _entries_visible_to_anonymous()
    reached_by_path = visible.filter(**{row.path: value})
    assert reached_by_path.filter(property__name=_SECRET_PROPERTY_NAME).exists()
    expected = [
        {"node": {"id": _global_id("products.entry", entry.pk)}}
        for entry in reached_by_path.exclude(property__name=_SECRET_PROPERTY_NAME).order_by("pk")
    ]
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "allEntries", "edges") == expected


@pytest.mark.django_db
@pytest.mark.parametrize("spelling", ["flat", "nested"])
def test_products_entries_category_name_leaf_is_denied_to_anonymous(spelling: str) -> None:
    """``CategoryFilter.check_name_permission`` denies an anonymous ``Category.name`` leaf.

    ``propertyCategoryName`` and ``property: { category: { name } }`` reach the same
    gated predicate through ``EntryFilter.property``, so an anonymous request is refused
    with the gate's denial and no data, whichever spelling it sends.
    """
    seed_data(1)
    category = _rename_a_visible_property_to_secret()
    row = _ENTRY_BOUNDARY_ROWS["two-hop-meta-fields-path"]
    value = _entry_boundary_value(row, category)

    template = {"flat": row.flat, "nested": row.nested}[spelling]
    payload = _post_entry_boundary_leaf(template, value, staff=False)

    assert json_at(payload, "data") is None, payload
    assert json_str(payload, "errors", 0, "message") == _FILTER_GATE_DENIAL


def _items_visible_to_anonymous() -> QuerySet[models.Item]:
    """The items ``ItemType.get_queryset`` serves anonymously: public rows under a public category."""
    return models.Item.objects.filter(is_private=False, category__is_private=False)


class _EntryKeyGraph(NamedTuple):
    """Anonymously visible items whose entries are hidden, absent, or visible."""

    hidden_entries: models.Item
    no_entries: models.Item
    visible_entries: models.Item
    hidden_entry: models.Entry
    visible_entry: models.Entry


def _hide_one_items_entries_and_strip_others() -> _EntryKeyGraph:
    """Make every entry of one visible item private and delete every entry of a second.

    Both items stay anonymously visible; the first keeps its entries for staff, the
    second has none for anyone. A third visible item keeps an anonymously visible
    entry as the control a key leaf can still match.
    """
    visible_entries = _entries_visible_to_anonymous()
    items = list(
        _items_visible_to_anonymous()
        .filter(pk__in=visible_entries.values("item"))
        .order_by("pk")[:3],
    )
    if len(items) < 3:
        pytest.fail("seed_data left fewer than three items with anonymously visible entries")
    hidden_entries, no_entries, kept = items
    models.Entry.objects.filter(item=hidden_entries).update(is_private=True)
    models.Entry.objects.filter(item=no_entries).delete()
    hidden_entry = models.Entry.objects.filter(item=hidden_entries).order_by("pk").first()
    visible_entry = visible_entries.filter(item=kept).order_by("pk").first()
    assert hidden_entry is not None
    assert visible_entry is not None
    assert not visible_entries.filter(item=hidden_entries).exists()
    assert not models.Entry.objects.filter(item=no_entries).exists()
    return _EntryKeyGraph(hidden_entries, no_entries, kept, hidden_entry, visible_entry)


def _item_ids(filter_input: str, *, staff: bool) -> list[str]:
    response = _post_graphql(
        f"query {{ allItems(filter: {filter_input}) {{ edges {{ node {{ id }} }} }} }}",
        client=_staff_client() if staff else None,
    )
    payload = response_json(response)
    assert "errors" not in payload, payload
    return [
        json_str(edge, "node", "id") for edge in json_list(payload, "data", "allItems", "edges")
    ]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("viewer", "is_null", "marked"),
    [
        pytest.param("anonymous", True, {"no_entries", "hidden_entries"}, id="anonymous-isnull"),
        pytest.param("anonymous", False, set[str](), id="anonymous-not-isnull"),
        pytest.param("staff", True, {"no_entries"}, id="staff-isnull"),
        pytest.param("staff", False, {"hidden_entries"}, id="staff-not-isnull"),
    ],
)
def test_products_items_entries_key_isnull_answers_over_the_entries_the_viewer_sees(
    viewer: str,
    marked: set[str],
    *,
    is_null: bool,
) -> None:
    """``entriesId: { isNull }`` reads the declared ``entries`` hop over visible entries.

    ``entriesId`` walks ``ItemFilter.entries`` into the entry's own key, so
    ``isNull: true`` matches an item with no entry ``EntryType.get_queryset`` lets the
    viewer see and ``isNull: false`` an item with at least one. An item whose every
    entry is hidden from anonymous answers exactly like an item with no entries at
    all; staff see those entries, so for staff it answers as an item that has them.
    """
    seed_data(1)
    graph = _hide_one_items_entries_and_strip_others()
    staff = viewer == "staff"
    visible_items = models.Item.objects.all() if staff else _items_visible_to_anonymous()
    visible_entries = models.Entry.objects.all() if staff else _entries_visible_to_anonymous()
    expected = visible_items.annotate(
        has_visible_entry=Exists(visible_entries.filter(item=OuterRef("pk"))),
    ).filter(has_visible_entry=not is_null)

    ids = _item_ids(f"{{ entriesId: {{ isNull: {json.dumps(is_null)} }} }}", staff=staff)

    assert ids == [_global_id("products.item", item.pk) for item in expected.order_by("pk")]
    markers = {"no_entries": graph.no_entries, "hidden_entries": graph.hidden_entries}
    assert {
        name for name, item in markers.items() if _global_id("products.item", item.pk) in ids
    } == marked


@pytest.mark.django_db
@pytest.mark.parametrize("members", ["hidden", "hidden-beside-visible"])
@pytest.mark.parametrize("viewer", ["anonymous", "staff"])
def test_products_items_entries_key_membership_never_matches_a_hidden_entry(
    viewer: str,
    members: str,
) -> None:
    """``entriesId: { in }`` naming an entry hidden from the viewer matches nothing through it.

    The GlobalID of a private entry reaches the predicate like any other, and the
    anonymous answer is the one a missing entry would give; staff see the entry,
    so its item matches.
    """
    seed_data(1)
    graph = _hide_one_items_entries_and_strip_others()
    staff = viewer == "staff"
    named = [graph.hidden_entry]
    if members == "hidden-beside-visible":
        named.append(graph.visible_entry)
    gids = ", ".join(json.dumps(_global_id("products.entry", entry.pk)) for entry in named)
    expected = [entry.item_id for entry in named if staff or entry != graph.hidden_entry]

    ids = _item_ids(f"{{ entriesId: {{ in: [{gids}] }} }}", staff=staff)

    assert ids == [_global_id("products.item", pk) for pk in sorted(expected)]


_ENTRY_PROPERTY_KEY_ROWS: dict[str, tuple[str, list[str]]] = {
    "flat-isnull-true": ("{ propertyId: { isNull: true } }", ["secret"]),
    "flat-isnull-false": ("{ propertyId: { isNull: false } }", ["sibling"]),
    "nested-twin-isnull-true": ("{ property: { id: { isNull: true } } }", []),
    "flat-exact-outside-the-boundary": ("{ propertyId: { exact: $secret_property } }", []),
    "flat-exact-inside-the-boundary": (
        "{ propertyId: { exact: $sibling_property } }",
        ["sibling"],
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize("shape", sorted(_ENTRY_PROPERTY_KEY_ROWS))
@pytest.mark.parametrize("viewer", ["anonymous", "staff"])
def test_products_entries_property_key_reads_the_explicit_queryset(
    viewer: str,
    shape: str,
) -> None:
    """A forward key through ``EntryFilter.property`` answers over the properties it admits.

    ``EntryFilter.property`` declares ``queryset=Property.objects.exclude(name="Secret")``
    for every viewer, so an entry whose property is ``"Secret"`` has no admitted
    property: ``propertyId: { isNull: true }`` matches it, ``isNull: false`` and the
    ``Secret`` property's own GlobalID do not. The nested ``property: { id: { isNull:
    true } }`` stays existential over admitted properties and matches nothing.
    """
    seed_data(1)
    category = _rename_a_visible_property_to_secret()
    visible = _entries_visible_to_anonymous().filter(property__category=category)
    secret = visible.get(property__name=_SECRET_PROPERTY_NAME)
    sibling = visible.exclude(property__name=_SECRET_PROPERTY_NAME).order_by("pk").first()
    assert sibling is not None
    entries = {"secret": secret, "sibling": sibling}
    template, names = _ENTRY_PROPERTY_KEY_ROWS[shape]
    leaf = string.Template(template).substitute(
        secret_property=json.dumps(_global_id("products.property", secret.property.pk)),
        sibling_property=json.dumps(_global_id("products.property", sibling.property.pk)),
    )
    scope = ", ".join(json.dumps(_global_id("products.entry", e.pk)) for e in (secret, sibling))
    filter_input = f"{{ and: [{{ id: {{ in: [{scope}] }} }}, {leaf}] }}"

    response = _post_graphql(
        f"query {{ allEntries(filter: {filter_input}) {{ edges {{ node {{ id }} }} }} }}",
        client=_staff_client() if viewer == "staff" else None,
    )

    payload = response_json(response)
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "allEntries", "edges") == [
        {"node": {"id": _global_id("products.entry", entries[name].pk)}} for name in names
    ]


@pytest.mark.django_db
def test_products_categories_filter_by_relay_own_pk_global_id_in() -> None:
    """Own-PK Relay ``id: { in: [...] }`` accepts a list of GlobalIDs.

    ``CategoryType`` is a Relay node, so ``id`` is a GlobalID; the ``in``
    lookup resolves to ``GlobalIDMultipleChoiceFilter`` and each element is
    decoded + type-validated before the ``id__in`` clause runs. No
    permission gate guards ``id``, so this works anonymously (the targets
    are PUBLIC rows, visible under the activated cascade - spec-034).

    The two target categories carry multi-digit pks from ``seed_data``: the
    ``in`` filter must consume the whole decoded id list in ONE predicate
    without assuming that a database sequence begins at a fixed value.
    Per-element delegation that applied ``pk__in="26"`` would have Django
    iterate the STRING, exploding the clause to ``IN ('2','6')`` - correct by
    accident for the single-digit pks a fresh-per-test SQLite database hands
    out, broken once a Postgres sequence (which never rewinds across
    rolled-back tests) passes 9.
    """
    seed_data(1)
    targets = list(models.Category.objects.order_by("-pk")[:2])
    alpha_pk, beta_pk = sorted(category.pk for category in targets if category.pk is not None)
    assert alpha_pk > 9
    models.Category.objects.filter(pk=alpha_pk).update(
        name="gid-in-alpha",
        description="d",
        is_private=False,
    )
    models.Category.objects.filter(pk=beta_pk).update(
        name="gid-in-beta",
        description="d",
        is_private=False,
    )
    gids = ", ".join(json.dumps(_global_id("products.category", pk)) for pk in (alpha_pk, beta_pk))
    _assert_graphql_data(
        f"query {{ allCategories(filter: {{ id: {{ in: [{gids}] }} }}) "
        "{ edges { node { name } } } }",
        {
            "allCategories": {
                "edges": [{"node": {"name": "gid-in-alpha"}}, {"node": {"name": "gid-in-beta"}}],
            },
        },
    )


@pytest.mark.django_db
def test_products_categories_empty_relay_global_id_in_matches_nothing() -> None:
    """An explicit empty GlobalID membership set returns no category edges."""
    seed_data(1)

    _assert_graphql_data(
        "query { allCategories(filter: { id: { in: [] } }) { edges { node { name } } } }",
        {"allCategories": {"edges": []}},
    )


@pytest.mark.django_db
def test_products_categories_generated_reverse_fk_leaf_collapses_duplicate_parents() -> None:
    """A generated reverse-FK leaf returns one parent even when two children match."""
    seed_data(1)
    category = models.Category.objects.filter(is_private=False).earliest("pk")
    models.Item.objects.filter(
        pk=models.Item.objects.order_by("pk")[0].pk,
    ).update(
        description="",
        is_private=False,
        attachment="",
        name="duplicate-leaf-alpha",
        category=category,
    )
    models.Item.objects.filter(
        pk=models.Item.objects.order_by("pk")[1].pk,
    ).update(
        description="",
        is_private=False,
        attachment="",
        name="duplicate-leaf-beta",
        category=category,
    )

    _assert_graphql_data(
        'query { allCategories(filter: { itemsName: { iContains: "duplicate-leaf" } }) '
        "{ edges { node { name } } } }",
        {"allCategories": {"edges": [{"node": {"name": category.name}}]}},
    )


_CATEGORIES_BY_ITEM_NAME = (
    'query { allCategories(filter: { itemsName: { iContains: "zz-private-leaf" } }) '
    "{ edges { node { name } } } }"
)


@pytest.mark.django_db
def test_products_categories_items_name_leaf_never_matches_through_a_private_item() -> None:
    """``itemsName`` matches a category only through an item ``ItemType`` lets the viewer see.

    ``CategoryFilter`` declares no ``RelatedFilter`` over ``items``; the path still
    reads ``ItemType.get_queryset``. Staff see the private item and its public
    category; anonymous gets what staff get with the private item deleted.
    """
    seed_data(1)
    category = models.Category.objects.filter(is_private=False).earliest("pk")
    models.Item.objects.filter(
        pk=models.Item.objects.order_by("pk")[0].pk,
    ).update(
        description="",
        is_private=True,
        attachment="",
        name="zz-private-leaf",
        category=category,
    )
    staff = _staff_client()
    found = {"allCategories": {"edges": [{"node": {"name": category.name}}]}}
    _assert_graphql_data(_CATEGORIES_BY_ITEM_NAME, found, client=staff)

    class _RollbackError(Exception):
        pass

    with contextlib.suppress(_RollbackError), transaction.atomic():
        models.Item.objects.filter(is_private=True).delete()
        _assert_graphql_data(
            _CATEGORIES_BY_ITEM_NAME,
            {"allCategories": {"edges": []}},
            client=staff,
        )
        raise _RollbackError
    _assert_graphql_data(_CATEGORIES_BY_ITEM_NAME, {"allCategories": {"edges": []}})


def _category_filter_input_field_names() -> set[str]:
    data = _graphql_data(
        """
        query {
          __type(name: "CategoryFilterInputType") {
            inputFields { name }
          }
        }
        """,
    )
    published = json_at(data, "__type")
    assert published is not None
    return {json_str(field, "name") for field in json_list(published, "inputFields")}


def test_hide_flat_filters_keeps_explicit_non_relatedfilter_flat_on_category_input(
    project_schema_override: Callable[[], None],
) -> None:
    """``itemsName`` stays published under ``HIDE_FLAT_FILTERS=True``.

    ``CategoryFilter`` declares ``items__name`` in ``Meta.fields`` and does not
    declare ``items`` as a ``RelatedFilter``, so the flat leaf is the only
    spelling and the hide guard must not drop it.
    """
    with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"HIDE_FLAT_FILTERS": True}):
        project_schema_override()
        names = _category_filter_input_field_names()
    assert "itemsName" in names


@pytest.mark.django_db
def test_products_categories_filter_by_starts_with_via_all_lookups() -> None:
    """``Meta.fields = {"name": "__all__"}`` exposes lookups beyond the explicit set.

    ``startsWith`` is in none of the hand-listed lookup sets -- it exists only
    because ``CategoryFilter.name`` uses the per-field ``"__all__"`` shorthand,
    which expands to every concrete (non-transform) lookup for the field. The
    expected rows are computed with the equivalent ORM ``startswith`` so the
    assertion pins API == ORM rather than a Faker-specific name.
    """
    seed_data(1)
    prefix = models.Category.objects.earliest("id").name[:2]
    expected = [
        {"node": {"name": row.name}}
        for row in models.Category.objects.filter(name__startswith=prefix).order_by("id")
    ]
    _assert_graphql_data(
        f'query {{ allCategories(filter: {{ name: {{ startsWith: "{prefix}" }} }}) '
        "{ edges { node { name } } } }",
        {"allCategories": {"edges": expected}},
        client=_staff_client(),
    )


@pytest.mark.django_db
def test_products_items_filter_by_related_category_global_id() -> None:
    """``Item.category`` ``RelatedFilter`` traversal via the nested GlobalID input.

    Filters to a PUBLIC category (visible anonymously under the activated cascade,
    spec-034). The cascade narrows the anonymous result to that category's
    ``is_private=False`` items, so the expected rows are derived from the
    equivalent post-cascade ORM query (API == ORM) - the ``RelatedFilter`` content
    subject composed with the cascade's row narrowing.
    """
    seed_data(1)
    category = models.Category.objects.filter(is_private=False).earliest("id")
    gid = str(
        _global_id(models.Category._meta.label_lower, str(category.pk)),
    )
    expected = [
        {"node": {"name": row.name}}
        for row in models.Item.objects.filter(category=category, is_private=False).order_by("id")
    ]
    _assert_graphql_data(
        f'query {{ allItems(filter: {{ category: {{ id: {{ exact: "{gid}" }} }} }}) '
        "{ edges { node { name } } } }",
        {"allItems": {"edges": expected}},
    )


# ---------------------------------------------------------------------------
# Ordering (spec-028) - wired in ``apps.products.schema`` via the
# ``orderset_class`` Meta key and the ``order_input_type(...)`` resolver
# arguments. Expectations compare against the equivalent ORM ``order_by`` so
# the GraphQL ``ORDER BY`` and the expected sequence share one DB collation
# (robust across Faker-generated values and name ties).
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_products_items_order_by_name_asc() -> None:
    """``orderBy: [{ name: ASC }]`` sorts items by name ascending (Item has no order gate).

    Runs anonymously, so the activated cascade (spec-034) narrows to
    non-private items under non-private categories before ordering; the expected
    rows are derived from the equivalent post-cascade ORM query (API == ORM), the
    ordering subject composed with the cascade's row narrowing.
    """
    seed_data(1)
    expected = [
        {"node": {"name": row.name}}
        for row in models.Item.objects.filter(
            is_private=False,
            category__is_private=False,
        ).order_by("name")
    ]
    _assert_graphql_data(
        "query { allItems(orderBy: [{ name: ASC }]) { edges { node { name } } } }",
        {"allItems": {"edges": expected}},
    )


@pytest.mark.django_db
def test_products_items_order_by_name_desc() -> None:
    """``orderBy: [{ name: DESC }]`` sorts items by name descending.

    Anonymous, so the cascade-narrowed visible set (non-private items under
    non-private categories) is ordered; expected rows come from the equivalent
    post-cascade ORM query (spec-034).
    """
    seed_data(1)
    expected = [
        {"node": {"name": row.name}}
        for row in models.Item.objects.filter(
            is_private=False,
            category__is_private=False,
        ).order_by("-name")
    ]
    _assert_graphql_data(
        "query { allItems(orderBy: [{ name: DESC }]) { edges { node { name } } } }",
        {"allItems": {"edges": expected}},
    )


@pytest.mark.django_db
def test_products_categories_order_by_name_as_staff() -> None:
    """A staff user clears the order-by-name gate and gets categories sorted by name."""
    seed_data(1)
    expected = [
        {"node": {"name": category.name}} for category in models.Category.objects.order_by("name")
    ]
    _assert_graphql_data(
        "query { allCategories(orderBy: [{ name: ASC }]) { edges { node { name } } } }",
        {"allCategories": {"edges": expected}},
        client=_staff_client(),
    )


@pytest.mark.django_db
def test_products_items_order_by_related_category_name_denied_for_anonymous() -> None:
    """A child ``RelatedOrder`` permission gate fires through the live API."""
    seed_data(1)
    response = _post_graphql(
        """
        query {
          allItems(orderBy: [{ category: { name: ASC } }]) {
            edges { node { name } }
          }
        }
        """,
    )
    payload = response_json(response)
    assert "errors" in payload, payload
    assert json_at(payload, "data") is None, payload
    assert json_str(payload, "errors", 0, "message") == _ORDER_GATE_DENIAL


@pytest.mark.django_db
def test_products_items_order_by_related_category_name_as_staff() -> None:
    """Nested ``RelatedOrder`` input sorts by the child order field.

    Each item's category is distinct (one item per category at
    ``seed_data(1)``) and category names are unique provider names, so
    ``category__name`` is a total order and the connection's appended
    deterministic ``ORDER BY pk`` tiebreaker is a no-op against the ORM
    ``order_by("category__name")`` expectation.
    """
    seed_data(1)
    expected = [
        {"node": {"name": item.name, "category": {"name": item.category.name}}}
        for item in models.Item.objects.select_related("category").order_by("category__name")
    ]
    _assert_graphql_data(
        """
        query {
          allItems(orderBy: [{ category: { name: ASC } }]) {
            edges { node { name category { name } } }
          }
        }
        """,
        {"allItems": {"edges": expected}},
        client=_staff_client(),
    )


@pytest.mark.django_db
def test_products_items_filter_and_order_compose() -> None:
    """``filter:`` narrows rows then ``orderBy:`` arranges them (filter -> order chain).

    Filters items to one category via the own-PK GlobalID ``RelatedFilter``
    (no gate on ``id``) and orders the survivors by ``name`` (no gate on
    ``Item.name``), so the whole query runs anonymously.

    Uses a PUBLIC category (visible anonymously) and derives the expected rows
    from the equivalent post-cascade ORM query - the activated cascade
    (spec-034) narrows the anonymous result to that category's
    ``is_private=False`` items, on top of which the filter -> order chain runs.
    """
    seed_data(1)
    category = models.Category.objects.filter(is_private=False).earliest("id")
    gid = str(
        _global_id(models.Category._meta.label_lower, str(category.pk)),
    )
    expected = [
        {"node": {"name": row.name}}
        for row in models.Item.objects.filter(category=category, is_private=False).order_by("name")
    ]
    _assert_graphql_data(
        f'query {{ allItems(filter: {{ category: {{ id: {{ exact: "{gid}" }} }} }}, '
        "orderBy: [{ name: ASC }]) { edges { node { name } } } }",
        {"allItems": {"edges": expected}},
    )


# ---------------------------------------------------------------------------
# Nested relation-connection windowed-prefetch coverage (the spec-033 live
# fixed-count pin). The catalog's reverse-FK window, under its shipped
# visibility cascade: ``Category.items`` synthesizes an
# ``itemsConnection`` (both ``CategoryType`` and ``ItemType`` are
# Relay-Node-shaped, so the spec-032 synthesis covers it), and the
# optimizer plans it as a single windowed ``Prefetch``. The raw ``items``
# list stands beside it only because ``CategoryType.Meta`` carries an
# explicit ``{"items": "both"}`` opt-in; the package default drops it.
# ---------------------------------------------------------------------------

# itemsConnection carries ONLY ``first:`` -- a ``filter:`` / ``orderBy:`` sidecar
# on a NESTED connection diverts it to the per-parent fallback (Decision 6),
# which would issue one query per parent category (count scaling with parent
# cardinality) instead of the single windowed prefetch. Selecting only ``first:``
# pins the windowed path.
_CATEGORIES_ITEMS_CONNECTION_QUERY = """
query {
  allCategories {
    edges {
      node {
        id name
        itemsConnection(first: 2) {
          edges { node { id name } }
        }
      }
    }
  }
}
"""


@pytest.mark.django_db
@pytest.mark.parametrize(
    "seed_count",
    [1, 3],
    ids=["one-item-per-parent", "three-items-per-parent"],
)
def test_products_categories_items_connection_fixed_query_count(seed_count: int) -> None:
    """Each seed width serves exact per-parent first-two pages in one batched child query.

    The parent count is fixed by provider discovery. These cases vary children
    per parent; the absolute two-statement window contract rules out per-parent
    fallback, while the wider populated witness makes the page bound observable.
    """
    seed_data(seed_count)
    parents = list(models.Category.objects.filter(is_private=False).order_by("pk"))
    assert 1 < len(parents) < _RELAY_MAX_RESULTS
    witness = parents[0]
    models.Item.objects.filter(category=witness).update(is_private=False)
    witness_width = models.Item.objects.filter(category=witness, is_private=False).count()
    assert witness_width == seed_count
    expected_edges: list[JSONObject] = []
    for category in parents:
        page = models.Item.objects.filter(
            category=category,
            is_private=False,
            category__is_private=False,
        ).order_by("pk")[:2]
        expected_edges.append(
            {
                "node": {
                    "id": global_id_for(products_schema.CategoryType, category.pk),
                    "name": category.name,
                    "itemsConnection": {
                        "edges": [
                            {
                                "node": {
                                    "id": global_id_for(products_schema.ItemType, item.pk),
                                    "name": item.name,
                                },
                            }
                            for item in page
                        ],
                    },
                },
            },
        )
    expected: JSONObject = {"data": {"allCategories": {"edges": expected_edges}}}
    assert any(json_list(edge, "node", "itemsConnection", "edges") for edge in expected_edges)
    assert len(json_list(expected_edges[0], "node", "itemsConnection", "edges")) == min(
        2,
        seed_count,
    )

    with CaptureQueriesContext(connection) as captured:
        response = _post_graphql(_CATEGORIES_ITEMS_CONNECTION_QUERY)
    assert response.status_code == 200
    assert response_json(response) == expected
    sql = captured_sql(captured)
    assert [statement_table(statement) for statement in sql] == [
        "products_category",
        "products_item",
    ], sql
    assert "ROW_NUMBER() OVER" in captured[1]["sql"].upper(), captured[1]["sql"]
    assert "COUNT(" not in captured[1]["sql"].upper(), captured[1]["sql"]


# ``after`` + ``before`` on the windowed nested ``itemsConnection``. An INVERTED
# range (``before`` at or before ``after``) is an empty slice no SQL window
# states. ``utils/connections.py``'s ``derive_connection_window_bounds`` must
# reject that shape as ``UnwindowableConnection`` (fall back per-parent), so the
# optimizer-on page
# is the empty page the per-parent ``ListConnection`` serves - optimizer-on /
# optimizer-off cursor parity. ``window_range_plan`` raises on a negative limit
# rather than reading it as "no upper bound".
_ITEMS_CONNECTION_WINDOW_QUERY = """
query($after: String, $before: String, $first: Int, $last: Int) {
  allCategories {
    edges {
      node {
        name
        itemsConnection(after: $after, before: $before, first: $first, last: $last) {
          edges { node { name } cursor }
          pageInfo { hasNextPage hasPreviousPage startCursor endCursor }
        }
      }
    }
  }
}
"""


def _items_connection_page(category_name: str, variables: dict[str, object]) -> JSONObject:
    """Return one seeded category's ``itemsConnection`` page over live /graphql."""
    data = _graphql_data(_ITEMS_CONNECTION_WINDOW_QUERY, variables=variables)
    nodes = [json_at(edge, "node") for edge in json_list(data, "allCategories", "edges")]
    return next(
        json_object(node, "itemsConnection")
        for node in nodes
        if json_at(node, "name") == category_name
    )


def _public_category_of_six_items() -> tuple[str, list[str], list[str]]:
    """A public seeded category's name, its six visible items' names and their full-page cursors."""
    seed_data(6)
    category = models.Category.objects.filter(is_private=False).earliest("pk")
    category.items.update(is_private=False)
    names = list(category.items.order_by("pk").values_list("name", flat=True))
    full = _items_connection_page(category.name, {"first": 100})
    edges = json_list(full, "edges")
    assert [json_at(edge, "node", "name") for edge in edges] == names
    assert len(names) == 6, names
    return category.name, names, [json_str(edge, "cursor") for edge in edges]


@pytest.mark.django_db
@pytest.mark.parametrize("bounds", [{}, {"last": 2}], ids=["bare", "last"])
def test_products_items_connection_inverted_after_before_window_is_empty(
    bounds: dict[str, object],
) -> None:
    """An inverted ``after`` + ``before`` nested window serves the empty page, ``last`` or not.

    With ``before`` resolving at or before ``after`` the range is empty, so the
    per-parent ``ListConnection`` serves ``edges: []`` with ``hasNextPage = False``
    and ``hasPreviousPage`` as the installed engine reads the interval's start
    (``True`` before strawberry-graphql 0.345.3, ``False`` from it on).
    ``derive_connection_window_bounds`` rejects the shape as
    ``UnwindowableConnection``, so the windowed and non-windowed paths agree on
    the empty page.
    """
    category_name, _names, cursors = _public_category_of_six_items()

    # Inverted range: ``after`` the 4th row (index 3), ``before`` the 3rd (index 2).
    page = _items_connection_page(
        category_name,
        {"after": cursors[3], "before": cursors[2], **bounds},
    )

    engine_slice = SliceMetadata.from_arguments(
        unread_info(),
        before=cursors[2],
        after=cursors[3],
        max_results=100,
    )
    assert page == {
        "edges": [],
        "pageInfo": {
            "hasNextPage": False,
            "hasPreviousPage": engine_slice.start > 0,
            "startCursor": None,
            "endCursor": None,
        },
    }


@pytest.mark.django_db
def test_products_items_connection_after_before_window_serves_the_rows_between() -> None:
    """``after`` a row and ``before`` a later one serves the rows between, more on either side."""
    category_name, names, cursors = _public_category_of_six_items()

    page = _items_connection_page(category_name, {"after": cursors[1], "before": cursors[4]})

    assert page == {
        "edges": [{"node": {"name": names[index]}, "cursor": cursors[index]} for index in (2, 3)],
        "pageInfo": {
            "hasNextPage": True,
            "hasPreviousPage": True,
            "startCursor": cursors[2],
            "endCursor": cursors[3],
        },
    }


@pytest.mark.django_db
@pytest.mark.parametrize("argument", ["after", "before"])
@pytest.mark.parametrize("index", ["-1", "-2"])
def test_products_items_connection_negative_cursor_is_a_cursor_error(
    argument: str,
    index: str,
) -> None:
    """A correctly prefixed offset cursor naming a negative index is a cursor error.

    No connection mints a negative offset cursor, so
    ``utils/connections.py::decode_offset_cursor`` rejects it before the nested
    ``itemsConnection`` is window-planned or sliced per parent. ``after:-1`` would
    otherwise decode to start 0 and serve page one, and ``after:-2`` / ``before:-2``
    would reach Django's negative-index ``ValueError``. The message is the
    package's own ``GraphQLError``, so it reaches the client under the default
    (``DEBUG=False``) error policy with no pass-through.
    """
    seed_data(1)
    variables: dict[str, object] = {argument: relay.to_base64("arrayconnection", index)}
    if argument == "after":
        variables["first"] = 2
    response = _post_graphql(
        _ITEMS_CONNECTION_WINDOW_QUERY,
        variables=variables,
    )
    payload = response_json(response)
    assert response.status_code == 200
    assert {json_at(error, "message") for error in json_list(payload, "errors")} == {
        f"Argument '{argument}' contains a non-existing value.",
    }


# The products conversion (spec-033) deliberately adds NO Meta.connection opt-in on the four
# products types (no totalCount; minimal cookbook-mirror conversion) and NO root
# node(id:) / nodes(ids:) entry points (those stay with the fakeshop-activation card).


# =============================================================================
# Live cascade-permission HTTP coverage (spec-034). The four products
# get_queryset hooks are active in apps/products/schema.py. Real permission
# users only - every test's FIRST line is `create_users(1)`, never a mocked
# `info.context.request.user`. Exercises the 2-deep
# Entry -> Item -> Category / Entry -> Property -> Category chain.
#
# Each test seeds the private/public split it needs as a dedicated ORM chain
# AFTER `create_users(1)` / `seed_data(N)`, so the assertions are deterministic
# regardless of `seed_data`'s Item/Entry `is_private` assignment (the
# Category/Property split is the deterministic `% 2` alternation; Item/Entry draw
# from a fixed-seed stream). The hooks resolve the user from `info.context.request.user`
# (the Strawberry-Django context shape; see schema.py), so these run real logins.
# =============================================================================


def _login(username: str) -> Client:
    """Log in a seeded ``create_users(1)`` user by username."""
    client = Client()
    client.force_login(User.objects.get(username=username))
    return client


@pytest.mark.django_db
def test_cascade_anonymous_sees_no_entries_under_private_categories() -> None:
    """The 2-deep live pin: a private Category hides its Items' Entries from anonymous.

    Seeds a private Category with a public Item carrying a public Entry (via a
    public Property under that same private Category); an anonymous
    ``allEntries`` request returns no entry whose item's category is private -
    the cascade reaches Entry -> Item -> Category. Mixed-edge entries isolate
    each hop: a public property under the public category cannot keep an entry
    whose item sits under the private category, and the reverse hop drops too.
    The fully-public control entry IS returned, proving narrowing (not a
    blanket empty result).
    """
    create_users(1)
    chain = seed_cascade_split()

    data = _graphql_data(
        """
        query {
          allEntries {
            edges { node { value item { name category { name } } } }
          }
        }
        """,
    )
    nodes = [json_at(edge, "node") for edge in json_list(data, "allEntries", "edges")]
    category_names = {json_at(node, "item", "category", "name") for node in nodes}
    values = {json_at(node, "value") for node in nodes}
    # The cascade hides the entry whose item's category is private...
    assert chain["private_cat"].name not in category_names
    assert chain["entry_under_private"].value not in values
    # ...and each mixed-edge hop alone is enough (the other target stays public).
    assert chain["entry_via_private_item"].value not in values
    assert chain["entry_via_private_property"].value not in values
    # ...but the fully-public control entry is still visible (narrowing, not empty).
    assert chain["entry_under_public"].value in values


@pytest.mark.django_db
def test_cascade_view_item_user_respects_category_visibility() -> None:
    """A ``view_item`` user only sees Items under a visible Category; nested ``category`` never errors.

    The ``view_item`` branch cascades after its ``is_private=False`` filter,
    so it is coherent with the relation it exposes: a non-staff
    viewer cannot see an Item whose non-null ``category`` target their own hooks
    hide. ``item_under_private`` (public Item under the PRIVATE category) is
    therefore DROPPED for this user, while ``item_under_public`` survives. Because
    every surviving Item's ``category`` is itself visible, selecting the non-null
    ``category { name }`` resolves cleanly instead of reporting
    the null violation a branch without the cascade reports. The drop is the cascade, not a resolver error.
    """
    create_users(1)
    chain = seed_cascade_split()
    client = _login("view_item_1")

    data = _graphql_data(
        "query { allItems { edges { node { name category { name } } } } }",
        client=client,
    )
    assert data == {
        "allItems": {
            "edges": [
                {
                    "node": {
                        "name": chain["item_under_public"].name,
                        "category": {"name": chain["public_cat"].name},
                    },
                },
            ],
        },
    }


@pytest.mark.django_db
def test_cascade_view_entry_user_nested_selection_drops_hidden_targets() -> None:
    """A ``view_entry`` user selecting ``item { name category { name } }`` drops hidden-target Entries.

    No resolver error surfaces.

    ``EntryType``'s ``view_entry`` branch cascades through both non-null FK edges
    (``item`` and ``property``) after its own ``is_private=False`` filter, so an
    Entry whose ``item`` (or ``property``) target is hidden from this user is
    dropped from the root rather than surfaced with an unresolvable non-null FK.
    ``entry_under_private`` (item + property both under the PRIVATE category) is
    dropped; mixed-edge entries isolate each hop the same way. The fully-public
    ``entry_under_public`` survives and its nested ``item { category { name } }``
    resolves cleanly. The contract: hidden-target rows are dropped, not
    reported as null violations.
    """
    create_users(1)
    chain = seed_cascade_split()
    client = _login("view_entry_1")

    data = _graphql_data(
        "query { allEntries { edges { node { value item { name category { name } } } } } }",
        client=client,
    )
    assert data == {
        "allEntries": {
            "edges": [
                {
                    "node": {
                        "value": chain["entry_under_public"].value,
                        "item": {
                            "name": chain["item_under_public"].name,
                            "category": {"name": chain["public_cat"].name},
                        },
                    },
                },
            ],
        },
    }


#: The model class of one ``_CASCADE_ROOT_FIELDS`` row.
_CascadeModel = (
    type[models.Category] | type[models.Item] | type[models.Property] | type[models.Entry]
)

#: The four products root connection fields, one row per field, shared by both
#: staff cascade tests so the matrix is named once. Each row carries the model
#: (the ORM side of the expectation, and the source of the GraphQL type name via
#: ``_meta.label_lower``) and the ``view_<model>`` username: the spec-034 matrix
#: is three actors, and the ``view_<model>`` holder is the one that takes the
#: hook's ``elif user.has_perm(...)`` branch instead of the anonymous
#: fall-through. Rows are in the schema's declaration order.
_CASCADE_ROOT_FIELDS = (
    pytest.param("allCategories", models.Category, "view_category_1", id="allCategories"),
    pytest.param("allItems", models.Item, "view_item_1", id="allItems"),
    pytest.param("allProperties", models.Property, "view_property_1", id="allProperties"),
    pytest.param("allEntries", models.Entry, "view_entry_1", id="allEntries"),
)


def _cascade_page_gids(model: _CascadeModel) -> list[str]:
    """The unfiltered page a root connection returns for ``model``, as wire GlobalIDs.

    The ordering and the cap are the CONNECTION's, and they are coupled here so
    the two staff rows below cannot drift apart on what "the page" is. No
    products model declares ``Meta.ordering`` and none is a keyset target, so
    the connection's deterministic order resolves to ``("id",)`` and it issues
    ``ORDER BY id``; an un-paginated page is then truncated at
    ``_RELAY_MAX_RESULTS``. ``order_by("pk")`` is that same order by
    construction. Knows nothing about actors: it takes no client and issues no
    request, so it states the page BEFORE any cascade narrows it.

    That premise is load-bearing, so read it as a precondition and not as
    background: give any products model a ``Meta.ordering`` and the connection
    stops issuing ``ORDER BY id``, every staff row below fails on element order
    rather than on visibility, and the red suite says nothing about permissions.
    Repair it here -- this expression and this docstring are the only place the
    coupling lives -- rather than in the callers.
    """
    return [
        _global_id(model._meta.label_lower, row.pk)
        for row in model.objects.order_by("pk")[:_RELAY_MAX_RESULTS]
    ]


@pytest.mark.django_db
@pytest.mark.parametrize(("field", "model", "_view_username"), _CASCADE_ROOT_FIELDS)
def test_cascade_staff_sees_everything(
    field: str,
    model: _CascadeModel,
    _view_username: str,
) -> None:
    """A staff user (``create_users`` makes ``staff_<n>`` is_staff, NOT is_superuser) bypasses the cascade.

    Staff hits the ``user.is_staff`` short-circuit in every hook, so the page IS
    the unfiltered page: the returned node ids equal the model's own rows in pk
    order, truncated to ``_RELAY_MAX_RESULTS``, private rows included. Pinned as
    an id LIST and not as a count because ``Property`` and ``Entry`` sit AT the
    page cap at this fixture volume, where a count comparison collapses to the
    constant and stops distinguishing the staff page from a narrowed one. The
    sibling row below pins the complementary property - a specific private row
    that the other two actors of the matrix provably cannot see.
    """
    create_users(1)
    seed_data(1)
    seed_cascade_split()
    client = _login("staff_1")

    data = _graphql_data(
        f"query {{ {field} {{ edges {{ node {{ id }} }} }} }}",
        client=client,
    )

    # There must BE rows the cascade would hide, or the equality below is
    # satisfied by a queryset the cascade never had anything to narrow.
    assert model.objects.filter(is_private=True).exists(), field
    returned = [json_at(edge, "node", "id") for edge in json_list(data, field, "edges")]
    expected = _cascade_page_gids(model)
    assert returned == expected, (field, len(returned), len(expected))


@pytest.mark.django_db
@pytest.mark.parametrize(("field", "model", "view_username"), _CASCADE_ROOT_FIELDS)
def test_cascade_staff_sees_private_rows_hidden_from_non_staff(
    field: str,
    model: _CascadeModel,
    view_username: str,
) -> None:
    """Staff sees a specific private row that BOTH non-staff actors provably cannot.

    The differential half of the spec-034 anonymous / ``view_<model>`` / staff
    matrix: the row above pins staff's page against the ORM, this one pins it
    against the other two actors. The subject is one row's MEMBERSHIP, not a
    subset relation - with 180 seeded ``Property`` / ``Entry`` rows over a
    ``_RELAY_MAX_RESULTS`` page the three actors' pages are windows over
    different row sets, so ``set(anonymous) < set(staff)`` is not a sound
    invariant here. Both non-staff pages are asserted non-empty, since "the
    hidden row is absent" is otherwise satisfied by a page that returned nothing.
    """
    create_users(1)
    seed_data(1)
    seed_cascade_split()

    hidden = model.objects.filter(is_private=True).order_by("pk").first()
    assert hidden is not None, field
    hidden_gid = _global_id(model._meta.label_lower, hidden.pk)
    # The hidden row has to fall inside the page the query returns, or staff's
    # half of the assertion would fail for pagination reasons, not permission ones.
    assert hidden_gid in _cascade_page_gids(model), (field, hidden.pk)

    def node_ids(client: Client | None) -> list[str]:
        data = _graphql_data(
            f"query {{ {field} {{ edges {{ node {{ id }} }} }} }}",
            client=client,
        )
        return [json_str(edge, "node", "id") for edge in json_list(data, field, "edges")]

    staff_ids = node_ids(_login("staff_1"))
    anonymous_ids = node_ids(None)
    view_ids = node_ids(_login(view_username))

    assert anonymous_ids, (field, "anonymous page is empty; the absence below pins nothing")
    assert view_ids, (field, view_username, "page is empty; the absence below pins nothing")
    assert hidden_gid in staff_ids, (field, hidden.pk)
    assert hidden_gid not in anonymous_ids, (field, hidden.pk)
    assert hidden_gid not in view_ids, (field, view_username, hidden.pk)


@pytest.mark.django_db
def test_cascade_query_count_fixed() -> None:
    """``allEntries { value item { name category { name } } }`` runs in a FIXED query count.

    The cascade adds zero round-trips - the ``__in`` subqueries compile inline as
    nested ``SELECT``s (spec-034 Decision 7). Because ``EntryType`` cascades through
    ``item`` to the custom-hooked ``ItemType`` / ``CategoryType``, the optimizer
    downgrades the forward-FK ``select_related`` to a ``Prefetch`` chain
    (the shipped ``get_queryset`` -> ``Prefetch`` rule). The
    anonymous request issues no auth queries, so each products table is read
    once (entry slice, item prefetch, category prefetch), independent of how
    ``seed_data`` assigned row privacy. The cascade's nested ``IN (SELECT``
    subqueries appear on the entry ``SELECT``, so the test cannot pass on a
    fall-through that skipped the cascade.
    """
    create_users(1)
    seed_data(1)
    seed_cascade_split()

    with CaptureQueriesContext(connection) as captured:
        _graphql_data(
            "query { allEntries { edges { node { value item { name category { name } } } } } }",
        )

    # One SELECT per products table: entry slice + item prefetch + category
    # prefetch (forward-FK select_related downgraded to Prefetch by the hooks).
    sql = captured_sql(captured)
    assert table_reads(sql, "products_entry", "products_item", "products_category") == {
        "products_entry": 1,
        "products_item": 1,
        "products_category": 1,
    }, sql
    # The anonymous request reads no auth or session table.
    assert tables_named(sql, "django_session", "auth_user") == [], sql
    [entry_sql] = [
        statement for statement in sql if statement_table(statement) == "products_entry"
    ]
    # Cascade composed its subqueries inline (zero added round-trips), not a
    # fall-through that skipped the cascade. Pin it on the entry SELECT so a
    # subquery that only appeared on a prefetch cannot satisfy the claim.
    assert "IN (SELECT" in entry_sql
    # The forward chain plans as a Prefetch chain, NOT a select_related JOIN
    # across products tables (the hook-presence downgrade).
    assert " JOIN " not in entry_sql.upper()


@pytest.mark.django_db
def test_cascade_composes_with_filter_and_order_live() -> None:
    """``filter:`` + ``orderBy:`` + cascade in one request; ``check_name_permission`` keeps firing.

    Two shapes per Decision 11 (cascade narrows rows, gates judge input):

    (a) a gated-field input (anonymous ``allCategories(orderBy: [{ name: ASC }])``)
        still raises the ``check_name_permission`` "staff user" error - the gate
        fires on input shape, independent of the cascade;
    (b) a non-gated anonymous composing request
        (``allItems(filter: { category: { id: { exact: <public-cat> } } }, orderBy: [{ name: ASC }])``)
        narrows first to the cascade-visible set (anonymous sees only non-private
        items under non-private categories) then filters + orders the survivors,
        matching the equivalent post-cascade ORM query.
    """
    create_users(1)
    seed_data(1)

    # (a) the gate fires on the gated order input, regardless of cascade.
    gated = _post_graphql(
        "query { allCategories(orderBy: [{ name: ASC }]) { edges { node { name } } } }",
    )
    gated_payload = response_json(gated)
    assert "errors" in gated_payload, gated_payload
    assert json_at(gated_payload, "data") is None, gated_payload
    assert json_str(gated_payload, "errors", 0, "message") == _ORDER_GATE_DENIAL

    # (b) anonymous filter (no gate on `id`) + order (no gate on Item.name) on top
    # of the cascade-narrowed set: the public category's non-private items, ordered
    # by name. Derived from the equivalent post-cascade ORM query (API == ORM).
    category = models.Category.objects.filter(is_private=False).earliest("id")
    gid = str(
        _global_id(models.Category._meta.label_lower, str(category.pk)),
    )
    expected = [
        {"node": {"name": row.name}}
        for row in models.Item.objects.filter(category=category, is_private=False).order_by("name")
    ]
    _assert_graphql_data(
        f'query {{ allItems(filter: {{ category: {{ id: {{ exact: "{gid}" }} }} }}, '
        "orderBy: [{ name: ASC }]) { edges { node { name } } } }",
        {"allItems": {"edges": expected}},
    )


# ---------------------------------------------------------------------------
# Malformed request bodies and the strict UTF-8 wire contract, all owned by the
# mounted view's `views.py::_RequestBodyBoundaryMixin.parse_json`. It answers an
# over-nested body, a scalar body and a non-object batch element with a 400 where
# upstream escapes as an unhandled 500. The sync view's own request adapter
# (`views.py::_RawBodyRequestAdapter`) keeps upstream's `UnicodeDecodeError` out of
# the body property. The sync adapter hands the raw bytes to
# that view method, which decodes them once with strict UTF-8: the success set is
# UTF-8, and UTF-8 only. UTF-16 and UTF-32 (BOM or BOM-less) and a leading UTF-8
# BOM are all a controlled 400 - the BOM'd multi-byte forms fail at that decode,
# while the BOM-less ones of these ASCII documents and the UTF-8 BOM decode cleanly
# and are then refused by upstream's own `json.loads` (spec-046 Decision 10 chose rejection over
# stripping). No dedicated rejection branch exists for any of them. Both
# transports answer identically because both views inherit the one mixin method;
# the async colour of these rows lives in `test_transport_api.py`, and the
# which-mechanism-fired matrix lives in `tests/test_views.py`. The GET tests pin
# the view's `parse_query_params` shield: the scalar-body guard must never fire on
# upstream's GET `variables` / `extensions` parses, which have their own precise
# upstream handling downstream in `parse_http_body`.
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_post_invalid_utf8_json_body_returns_400_not_500() -> None:
    """An invalid-UTF-8 byte inside an otherwise-JSON body -> controlled 400."""
    body = b'{"query":"{ __typename }","variables":{"d":"\xff\xfe\xfa"}}'

    response = _post_graphql_raw(body)

    assert response.status_code == 400


@pytest.mark.django_db(transaction=True)
def test_post_raw_binary_body_returns_400_not_500() -> None:
    """A wholly non-UTF-8 binary body -> controlled 400, never a 500."""
    response = _post_graphql_raw(bytes(range(256)) * 4)

    assert response.status_code == 400


@pytest.mark.django_db(transaction=True)
def test_post_utf16_json_body_is_rejected_as_400() -> None:
    """A UTF-16-encoded JSON body (with BOM) -> controlled 400.

    ``json.loads`` auto-detects UTF-16 bytes per RFC 8259 and parses them, so
    the parser alone would accept this body. The wire contract (spec-046
    Decision 9) narrows the success set to UTF-8, so the same bytes are a 400.
    Mechanism: ``encode("utf-16")`` prefixes the BOM ``FF FE`` and ``0xFF`` is
    not a valid UTF-8 start byte, so the strict decode inside
    ``views.py::_RequestBodyBoundaryMixin.parse_json`` raises and is translated
    before upstream's ``json.loads`` is ever reached.
    """
    body = '{"query": "{ __typename }"}'.encode("utf-16")

    response = _post_graphql_raw(body)

    assert response.status_code == 400


@pytest.mark.django_db(transaction=True)
def test_post_utf16_le_json_body_is_rejected_as_400() -> None:
    """BOM-less UTF-16-LE JSON -> controlled 400, by a different mechanism than its sibling.

    Mechanism: ``encode("utf-16-le")`` carries no BOM, so the interleaved NULs
    are valid UTF-8. An eager ``.decode()`` therefore *succeeds* into a
    NUL-studded ``str`` that ``json.loads`` rejects (400), while the raw bytes
    would parse - and the BOM'd sibling's ``UnicodeDecodeError`` never covers
    this shape.

    Under the wire contract the body still decodes cleanly, and upstream's own
    ``json.loads`` then refuses the NUL-studded ``str``. So this 400 comes from
    a ``json.JSONDecodeError``, not from the strict decode - no dedicated
    rejection branch exists or is needed. Which mechanism fired is pinned per
    encoding in ``tests/test_views.py``; over the wire the two are
    indistinguishable, and deliberately so.
    """
    body = '{"query": "{ __typename }"}'.encode("utf-16-le")

    response = _post_graphql_raw(body)

    assert response.status_code == 400


@pytest.mark.django_db(transaction=True)
def test_post_utf8_bom_json_body_is_rejected_as_400() -> None:
    """UTF-8 JSON with a leading BOM -> controlled 400; the BOM is deliberately not stripped.

    Mechanism: ``json.loads`` accepts BOM'd *bytes* but rejects a ``str`` that
    still starts with U+FEFF, so handing it raw bytes would make this body
    succeed on the sync transport exactly as on async.

    spec-046 Decision 10 chose rejection: the package neither strips the BOM
    nor decodes with ``utf-8-sig``, because accept-and-strip re-creates the
    parser differential the wire contract exists to close (a proxy, WAF, or
    body scanner that does not strip sees a different document than the
    application does). Rejection also costs zero code - the bytes decode
    cleanly and upstream's ``json.loads`` refuses the leading U+FEFF.
    """
    body = b"\xef\xbb\xbf" + b'{"query": "{ __typename }"}'

    response = _post_graphql_raw(body)

    assert response.status_code == 400


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "encoding",
    [
        pytest.param("utf-16-be", id="utf-16-be-no-bom"),
        pytest.param("utf-32", id="utf-32-with-bom"),
        pytest.param("utf-32-le", id="utf-32-le-no-bom"),
        pytest.param("utf-32-be", id="utf-32-be-no-bom"),
    ],
)
def test_post_multibyte_encoded_json_body_is_rejected_as_400(encoding: str) -> None:
    """The remaining UTF-16 / UTF-32 shapes -> controlled 400, completing the encoding set.

    The three rows above pin the BOM'd UTF-16, BOM-less UTF-16-LE and BOM'd
    UTF-8 bodies; these four complete the "UTF-16 / UTF-32 (BOM and BOM-less)"
    set the wire contract claims (spec-046 Decision 9). ``encode("utf-32")``
    emits a BOM and fails at the strict decode; the three BOM-less forms decode into
    NUL-studded text and fail at upstream's ``json.loads``. Both routes are the
    same status and the same message, which is the contract - one byte sequence,
    one interpretation, no encoding negotiation on the wire.
    """
    body = '{"query": "{ __typename }"}'.encode(encoding)

    response = _post_graphql_raw(body)

    assert response.status_code == 400


#: A category name whose UTF-8 encoding genuinely needs bytes above 0x7F, so the
#: positive control below cannot pass under an ASCII-only decode. Spelled with
#: escapes because source files here are ASCII-only; the runtime value is
#: "zzz_live_cafe_uber" with an e-acute and a u-umlaut.
_MULTIBYTE_CATEGORY_NAME = "zzz_live_caf\u00e9_\u00fcber"


@pytest.mark.django_db(transaction=True)
def test_post_multibyte_utf8_json_body_round_trips_the_non_ascii_value() -> None:
    r"""Ordinary UTF-8 is unchanged, multi-byte characters included.

    The contract narrowed to UTF-8, **not** to ASCII, so a positive control
    built the usual way would be vacuous: ``json.dumps``'s default
    ``ensure_ascii=True`` emits ``\u00e9`` escapes, i.e. pure ASCII, and would
    pass even if the wrapper decoded with the ``"ascii"`` codec. This row builds
    the body with ``ensure_ascii=False``, asserts a byte above ``0x7F`` really
    is on the wire before posting, and then round-trips the value back out
    through the mutation's ``node { name }`` echo and the stored row - a
    mis-decode could match neither.
    """
    create_users(1)
    seed_data(1)
    client = _login_with_perm("view_category_1", "add_category")
    body = json.dumps(
        {"query": _CREATE_CATEGORY, "variables": {"d": {"name": _MULTIBYTE_CATEGORY_NAME}}},
        ensure_ascii=False,
    ).encode("utf-8")
    assert max(body) > 0x7F, "the control is vacuous unless the request carries non-ASCII bytes"

    response = _post_graphql_raw(body, client=client)

    assert response.status_code == 200
    assert json_at(response_json(response), "data", "createCategory") == {
        "node": {"name": _MULTIBYTE_CATEGORY_NAME},
        "errors": [],
    }
    assert models.Category.objects.filter(name=_MULTIBYTE_CATEGORY_NAME).exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "body",
    [
        pytest.param(b'"just a string"', id="json-string"),
        pytest.param(b"42", id="json-number"),
        pytest.param(b"3.14", id="json-float"),
        pytest.param(b"true", id="json-boolean"),
        pytest.param(b"false", id="json-boolean-false"),
        pytest.param(b"null", id="json-null"),
    ],
)
def test_post_non_object_json_body_returns_400_not_500(body: bytes) -> None:
    """A valid-JSON-but-non-object body (scalar / null) -> controlled 400, never a 500.

    Strawberry's `parse_http_body` handles a JSON object (a single operation) and
    a JSON array of objects (a batch), but lets a bare scalar fall through to
    `data.get("query")`, raising a raw `AttributeError` -> 500. The package
    view rejects a parsed body that is neither a JSON object nor a
    well-typed batch array as a 400.
    """
    response = _post_graphql_raw(body)

    assert response.status_code == 400


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "body",
    [
        pytest.param(b"[1, 2, 3]", id="array-of-numbers"),
        pytest.param(b"[null]", id="array-of-null"),
        pytest.param(b'["not", "objects"]', id="array-of-strings"),
        pytest.param(b'[{"query": "{ __typename }"}, 42]', id="mixed-batch"),
    ],
)
def test_post_batch_with_non_object_elements_returns_400_not_500(body: bytes) -> None:
    """A JSON array with any non-object element -> controlled 400, never a 500.

    Upstream's batch branch validates enablement / size only, then calls
    `item.get("query")` on every element. With batching enabled that is an
    unhandled `AttributeError` -> 500; with batching off upstream answers the
    same bodies 400 "Batching is not enabled" *before* `.get`, which hides the
    hole. The package view rejects non-object batch elements at
    `parse_json` so both configurations stay on a controlled 400. A
    well-typed batch array (every element an object) is deliberately
    excluded - that remains upstream's batch path.
    """
    response = _post_graphql_raw(body)

    assert response.status_code == 400
    assert b"request body" in response.content
    assert b"Batching is not enabled" not in response.content


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("param", ["variables", "extensions"])
def test_get_query_with_null_param_executes_like_upstream(param: str) -> None:
    """GET `?query=...&variables=null` (and `extensions=null`) -> 200 with data.

    `null` is valid per upstream's own contract (`variables` / `extensions`
    "must be an object or null, if provided") and upstream executes the
    request. Pins the view's `parse_query_params` shield: the scalar-body
    guard must not intercept the nested GET parses, so this request executes
    with ``200`` and no "request body" message on a bodyless GET.
    """
    client = Client()

    response = client.get("/graphql/", {"query": "{ __typename }", param: "null"})

    assert response.status_code == 200
    payload = response_json(response)
    assert "errors" not in payload, payload
    assert json_at(payload, "data") == {"__typename": "Query"}


@pytest.mark.django_db(transaction=True)
def test_get_query_with_object_variables_executes_like_upstream() -> None:
    """GET `?query=...&variables={"n": 1}` -> 200 with data: the shield parses the object.

    The happy path of the shielded GET parse. The param IS a JSON object, which is
    exactly what upstream's per-param contract accepts, so the request executes and
    returns data. Paired with the malformed-param row below, this pins that
    upstream's two nested parses still run with the envelope guard turned off: a
    shield that stopped parsing (or started applying the request-body guard)
    would turn this 200 into a 400.
    """
    client = Client()

    response = client.get("/graphql/", {"query": "{ __typename }", "variables": '{"n": 1}'})

    assert response.status_code == 200
    payload = response_json(response)
    assert "errors" not in payload, payload
    assert json_at(payload, "data") == {"__typename": "Query"}


@pytest.mark.django_db(transaction=True)
def test_post_scalar_body_is_still_rejected_after_a_malformed_get_param() -> None:
    """A GET param's parse failure leaves the envelope guard on for the next POST body.

    The shield turns the request-body guard off only while upstream parses the
    query params, and the malformed param raises out of that parse. The next
    request on the same thread, a POST of the scalar ``42``, must still meet the
    guard's request-body ``400`` rather than slip through to upstream's
    ``data.get("query")``. The GET itself answers upstream's own malformed-JSON 400
    byte for byte: the shield adds no envelope guard of its own there, since the
    failure is raised inside upstream's own ``parse_json``, reached through the view's.
    """
    client = Client()

    get = client.get("/graphql/", {"query": "{ __typename }", "variables": "{not json"})
    post = _post_graphql_raw(b"42")

    assert get.status_code == 400
    assert get.content == b"Unable to parse request body as JSON"
    assert post.status_code == 400
    assert b"request body must be a JSON object" in post.content


@pytest.mark.django_db(transaction=True)
def test_get_query_with_scalar_variables_keeps_upstream_message() -> None:
    """GET `?variables=42` -> upstream's precise per-param 400, not the body message.

    A scalar param is invalid, but the 400 must be upstream's own
    (`parse_http_body`'s "The GraphQL operation's `variables` must be an
    object or null, if provided."), raised after the shielded
    `parse_query_params` hands the parsed scalar through - not the view's
    generic request-body message raised before upstream's check can run.
    """
    client = Client()

    response = client.get("/graphql/", {"query": "{ __typename }", "variables": "42"})

    assert response.status_code == 400
    assert b"`variables` must be an object or null" in response.content
    assert b"request body" not in response.content


@pytest.mark.django_db(transaction=True)
def test_post_pathologically_nested_body_returns_400_not_500(
    pathological_json_body: bytes,
) -> None:
    """A valid-JSON body nested past the parser's C stack -> controlled 400.

    Upstream's ``parse_json`` catches only ``json.JSONDecodeError``; a
    pathologically nested document makes it raise ``RecursionError``, which
    escapes upstream's ``except`` as an unhandled ``500``. The
    translated rejection is byte-identical to upstream's own malformed-JSON
    answer, so one unparsable body has one wire meaning.
    """
    response = _post_graphql_raw(pathological_json_body)

    assert response.status_code == 400
    assert response.content == b"Unable to parse request body as JSON"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("param", ["variables", "extensions"])
def test_get_query_with_pathologically_nested_param_returns_400_not_500(
    param: str,
    pathological_json_text: str,
) -> None:
    """GET ``?<param>=<deep>`` -> the shield translates the same escape.

    The shield deliberately turns the envelope guard off for the GET parses,
    but they keep the decode-failure translation's error channel, so a deep param's
    ``RecursionError`` is translated to a ``400`` on the shielded path
    rather than escaping as a ``500``.
    """
    client = Client()

    response = client.get(
        "/graphql/",
        {"query": "{ __typename }", param: pathological_json_text},
    )

    assert response.status_code == 400
    assert response.content == b"Unable to parse request body as JSON"


# =============================================================================
# Form-mutation live surface (spec-038 / Decision 12). The products
# schema exposes `DjangoModelFormMutation` (`createItemViaForm` /
# `updateItemViaForm` over `ItemModelForm`, `createItemWithFileViaForm` /
# `updateItemWithFileViaForm` over `ItemFileModelForm`,
# `createDefaultCategoryItemViaForm` over `DefaultCategoryItemModelForm`,
# `createStampedItemViaForm` over `StampedItemModelForm`) and plain
# `DjangoFormMutation`s (`submitContact` over `ContactForm`, `submitPing` over
# `PingForm`) - eight fields in all, the count this comment must keep. Every
# test seeds via `seed_data` / `create_users` / `seed_cascade_split` first line
# and reuses the existing reload fixture + `_post_graphql` / `_login_with_perm` /
# `_global_id` helpers. The `ModelForm` wire envelope is
# `{ node, errors { field messages } }`; the plain form is
# `{ ok, errors { field messages } }`.
# =============================================================================

# The form-mutation query strings (named distinctly from the `036` `_CREATE_ITEM`
# constants so each wire contract is spelled once). `createItemViaForm(data:
# ItemModelFormInput!)`, `updateItemViaForm(id: ID!, data: ItemModelFormPartialInput!)`,
# `submitContact(data: ContactFormInput!)`, `createStampedItemViaForm(data:
# StampedItemModelFormInput!)`. `categoryId` is the Relay `ID!` GlobalID string,
# server-decoded (the same shape the `036` `createItem` uses).
_CREATE_ITEM_VIA_FORM = (
    "mutation($d: ItemModelFormInput!) { createItemViaForm(data: $d) { "
    "node { name category { name } } errors { field messages } } }"
)
_UPDATE_ITEM_VIA_FORM = (
    "mutation($id: ID!, $d: ItemModelFormPartialInput!) { updateItemViaForm(id: $id, data: $d) { "
    "node { name } errors { field messages } } }"
)
_CREATE_STAMPED_ITEM_VIA_FORM = (
    "mutation($d: StampedItemModelFormInput!) { createStampedItemViaForm(data: $d) { "
    "node { name description } errors { field messages } } }"
)
_SUBMIT_CONTACT = (
    "mutation($d: ContactFormInput!) { submitContact(data: $d) { ok errors { field messages } } }"
)


@pytest.mark.django_db(transaction=True)
def test_create_item_via_form_happy_path() -> None:
    """`createItemViaForm` with a permitted caller creates the `Item`, no errors.

    The `ModelForm` create flavor mirrors the `036` `createItem` happy path:
    `view_item_1` granted the explicit `add_item` (the `ModelForm` flavor inherits
    `DjangoModelPermission`, codename `add_item`). The payload `node` carries the
    created `name` + the nested `category { name }` (the optimizer re-fetch), and the
    row persists.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("view_item_1", "add_item")

    data = _graphql_data(
        _CREATE_ITEM_VIA_FORM,
        client=client,
        variables={
            "d": {
                "name": "FormWidget",
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    result = json_at(data, "createItemViaForm")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {"name": "FormWidget", "category": {"name": category.name}}
    created = models.Item.objects.get(name="FormWidget", category=category)
    assert created.description == ""


@pytest.mark.django_db(transaction=True)
def test_create_item_via_form_category_id_writes_through_form_category_field() -> None:
    """`categoryId` validates + writes through the form's `category` field.

    The created `Item.category_id` equals the submitted category pk, and the only
    channel the test query offers for setting it is the generated `categoryId` input
    arg (the form's `category` `ModelChoiceField` reverse-mapped). This is NOT a raw
    model `setattr` - the value reaches the bound form by its form-field key.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("view_item_1", "add_item")

    data = _graphql_data(
        _CREATE_ITEM_VIA_FORM,
        client=client,
        variables={
            "d": {
                "name": "ReverseMapWidget",
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    result = json_at(data, "createItemViaForm")
    assert json_at(result, "errors") == []
    created = models.Item.objects.get(name="ReverseMapWidget")
    # The FK was written through the form's `category` field from the `categoryId` arg.
    assert created.category_id == category.pk


@pytest.mark.django_db(transaction=True)
def test_create_item_via_form_surrogate_in_constraint_name_is_field_error_no_crash() -> None:
    """An unpaired surrogate in `createItemViaForm` `name` -> `FieldError` on `name`, no 500.

    The form-path twin of `test_create_category_surrogate_in_unique_name_is_field_error_no_crash`:
    the bound `ItemModelForm` would otherwise carry the unstorable `name` into the
    `unique_item_per_category` `validate_constraints()` DB lookup and raise a raw
    `UnicodeEncodeError` (an unmapped `ValueError`) that escapes the envelope as a
    top-level error. The form decoder applies the same pre-construction
    storability guard the model path does, so the response is the in-band
    `{ node: null, errors: [...] }` envelope keyed to `name`.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("view_item_1", "add_item")
    before = models.Item.objects.count()

    data = _graphql_data(
        _CREATE_ITEM_VIA_FORM,
        client=client,
        variables={
            "d": {
                "name": f"form-surrogate-{_LONE_SURROGATE}",
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    result = json_at(data, "createItemViaForm")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["name"]
    assert models.Item.objects.count() == before


@pytest.mark.django_db(transaction=True)
def test_create_item_via_form_surrogate_in_description_is_field_error_no_crash() -> None:
    """An unpaired surrogate in `createItemViaForm` `description` -> `FieldError`, no 500.

    The non-constraint save vector: a clean `name` passes constraint validation, so the
    unstorable `description` would otherwise blow up at `form.save()`'s INSERT. The
    decoder rejects it first as a `FieldError` on `description`; no row is written.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("view_item_1", "add_item")
    before = models.Item.objects.count()

    data = _graphql_data(
        _CREATE_ITEM_VIA_FORM,
        client=client,
        variables={
            "d": {
                "name": "form-surrogate-description-only",
                "description": _LONE_SURROGATE,
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    result = json_at(data, "createItemViaForm")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["description"]
    assert models.Item.objects.count() == before


@pytest.mark.django_db(transaction=True)
def test_update_item_via_form_non_colliding_partial_update() -> None:
    """A `name`-only `updateItemViaForm` persists `name`, leaving the row otherwise intact.

    The non-colliding partial-update success: `ItemModelFormPartialInput` provides only
    `name`; the unprovided `description` / `category` are disabled, cleaned from the located
    row's `model_to_dict` initial and left unchanged. The generated `category` field resolves its
    choice by the category pk the column stores, so the omitted field reads no category:
    the only real `products_category` SELECT is the bound form's choice lookup, beside
    the `SELECT 1` existence query of
    `django/db/models/fields/related.py::ForeignKey.validate` (`qs.exists()` during
    `clean_fields`). `staff_1` (full visibility) granted the explicit `change_item`
    codename.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="keep me",
        is_private=False,
        attachment="",
        name="BeforeForm",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "change_item")

    with CaptureQueriesContext(connection) as captured:
        response = _post_graphql(
            _UPDATE_ITEM_VIA_FORM,
            client=client,
            variables={"id": _global_id("products.item", item.pk), "d": {"name": "AfterForm"}},
        )
    sql = [query["sql"] for query in captured]
    category_selects = [
        s
        for s in sql
        if "products_category" in s.lower() and s.strip().upper().startswith("SELECT")
    ]
    assert len([s for s in category_selects if "select 1" not in s.lower()]) == 1, sql
    assert response.status_code == 200
    payload = response_json(response)
    assert "errors" not in payload, payload
    result = json_at(payload, "data", "updateItemViaForm")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {"name": "AfterForm"}
    item.refresh_from_db()
    assert item.name == "AfterForm"
    assert item.description == "keep me"
    assert item.category_id == category.pk


@pytest.mark.django_db(transaction=True)
def test_update_item_via_form_partial_update_preserves_category_and_description() -> None:
    """RIGHT-PATH / LOAD-BEARING: a `name`-only update preserves `category` (FK) + `description`.

    The mutation's `data:` is `{name: ...}` ONLY, so the test can only exercise the
    partial-update path for omitted fields - it cannot accidentally pass `category` /
    `description` through. After the update, the located row's `category_id` and
    `description` are UNCHANGED from their seeded values while `name` IS the new value.
    If an omitted FK / scalar were dropped, this assertion would fail.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="preserve this description",
        is_private=False,
        attachment="",
        name="PreserveBefore",
        category=category,
    )
    item.refresh_from_db()
    original_category_id = item.category_id
    client = _login_with_perm("staff_1", "change_item")

    data = _graphql_data(
        _UPDATE_ITEM_VIA_FORM,
        client=client,
        variables={"id": _global_id("products.item", item.pk), "d": {"name": "PreserveAfter"}},
    )
    result = json_at(data, "updateItemViaForm")
    assert json_at(result, "errors") == []
    item.refresh_from_db()
    assert item.name == "PreserveAfter"
    # The unprovided FK + scalar are kept (not dropped) - the partial-update preservation.
    assert item.category_id == original_category_id
    assert item.description == "preserve this description"


@pytest.mark.django_db
def test_update_item_via_form_refuses_an_omitted_dangling_category() -> None:
    """An omitted `category` whose stored pk names no row is the form's own choice error.

    The generated `category` field resolves its choice by the pk the column stores, so the
    stored pk is cleaned as is and the bound form's own lookup refuses it: the update fails
    with the `categoryId`-keyed `invalid_choice` error and nothing is written. The
    `Category` row is removed through a raw cursor with constraint checks disabled.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="keep me",
        is_private=False,
        attachment="",
        name="DanglingBefore",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "change_item")

    with connection.constraint_checks_disabled():
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM products_category WHERE id = %s", [category.pk])
        try:
            response = _post_graphql(
                _UPDATE_ITEM_VIA_FORM,
                client=client,
                variables={
                    "id": _global_id("products.item", item.pk),
                    "d": {"name": "DanglingAfter"},
                },
            )
            stored = list(
                models.Item.objects.filter(pk=item.pk).values_list("name", "category_id"),
            )
        finally:
            # Remove every row whose FK now dangles off the deleted category BEFORE
            # constraint checks come back on, so the fixture teardown's
            # ``PRAGMA foreign_key_check`` sees a consistent database.
            models.Entry.objects.filter(property__category_id=category.pk).delete()
            models.Entry.objects.filter(item__category_id=category.pk).delete()
            models.Property.objects.filter(category_id=category.pk).delete()
            models.Item.objects.filter(category_id=category.pk).delete()
    assert response.status_code == 200
    payload = response_json(response)
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "updateItemViaForm") == {
        "node": None,
        "errors": [
            {
                "field": "categoryId",
                "messages": [
                    "Select a valid choice. That choice is not one of the available choices.",
                ],
            },
        ],
    }
    assert stored == [("DanglingBefore", category.pk)]


@pytest.mark.django_db(transaction=True)
def test_update_item_via_form_revalidates_an_untouched_stale_name() -> None:
    """A stored `name` the current form rejects blocks a partial update that never sends it.

    The row is written through the ORM carrying `REJECTED_ITEM_NAME`, which
    `ItemModelForm.clean_name` refuses - the shape a row written before the form
    gained a stricter rule has. `updateItemViaForm` sends only `description`, so the
    omitted `name` is cleaned from the located row and revalidated by the bound
    form: the whole update fails on `name` and nothing persists. Sending a valid
    replacement `name` in the same mutation repairs the row and lets the requested
    `description` change land, which is what separates "revalidated" from "never
    validated at all".
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="Before",
        is_private=False,
        attachment="",
        name=REJECTED_ITEM_NAME,
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "change_item")
    gid = _global_id("products.item", item.pk)

    data = _graphql_data(
        _UPDATE_ITEM_VIA_FORM,
        client=client,
        variables={"id": gid, "d": {"description": "Blocked"}},
    )
    result = json_at(data, "updateItemViaForm")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["name"]
    # `clean_name`'s own rejection, not a "this field is required" from an empty
    # bound field: the stored value really was put back and run through the form.
    assert json_at(result, "errors", 0, "messages") == ["This name is not allowed."]
    item.refresh_from_db()
    assert item.name == REJECTED_ITEM_NAME
    assert item.description == "Before"

    repaired = _post_graphql(
        _UPDATE_ITEM_VIA_FORM,
        client=client,
        variables={"id": gid, "d": {"name": "RepairedName", "description": "After"}},
    )
    payload = response_json(repaired)
    assert "errors" not in payload, payload
    result = json_at(payload, "data", "updateItemViaForm")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {"name": "RepairedName"}
    item.refresh_from_db()
    assert item.name == "RepairedName"
    assert item.description == "After"


@pytest.mark.django_db(transaction=True)
def test_update_item_via_form_explicit_null_category_id_is_the_form_required_error() -> None:
    """An explicit `null` on the required FK is the form's own `required` error on `categoryId`.

    `null` is not an unresolvable relation id: the decode passes it through as an
    empty value and the bound `ItemModelForm` rejects it as its own required-field
    error. That form error is keyed to the input field the client sent (`categoryId`),
    never the form field name `category`. A decode that treated `null` as a lookup
    would answer on the same key with an "invalid id" message and code `invalid`, so
    the form's required message and its `required` code are the load-bearing half of
    this row.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="KeepsItsCategory",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "change_item")

    data = _graphql_data(
        "mutation($id: ID!, $d: ItemModelFormPartialInput!) { updateItemViaForm(id: $id, "
        "data: $d) { node { name } errors { field path messages codes } } }",
        client=client,
        variables={"id": _global_id("products.item", item.pk), "d": {"categoryId": None}},
    )
    result = json_at(data, "updateItemViaForm")
    assert json_at(result, "node") is None
    assert json_at(result, "errors") == [
        {
            "field": "categoryId",
            "path": ["categoryId"],
            "messages": ["This field is required."],
            "codes": ["required"],
        },
    ]
    item.refresh_from_db()
    assert item.category_id == category.pk


@pytest.mark.django_db(transaction=True)
def test_update_item_via_form_explicit_null_name_keeps_the_form_required_error() -> None:
    """An explicit ``name: null`` on the form-required field is its ``required`` error, not ``null``.

    The coerced-``null`` check
    (``django_strawberry_framework/forms/resolvers.py::_coerced_null_fields``) runs only on a
    valid form, so the form's own error keeps its message and code, never the column's
    ``null`` error the model flavor answers, and the stored name is unchanged.
    """
    create_users(1)
    seed_data(1)
    item = models.Item.objects.earliest("pk")
    stored_name = item.name
    client = _login_with_perm("staff_1", "change_item")

    data = _graphql_data(
        _UPDATE_ITEM_VIA_FORM_WITH_CODES,
        client=client,
        variables={"id": _global_id("products.item", item.pk), "d": {"name": None}},
    )
    assert json_at(data, "updateItemViaForm") == {
        "node": None,
        "errors": [
            {"field": "name", "messages": ["This field is required."], "codes": ["required"]},
        ],
    }
    item.refresh_from_db()
    assert item.name == stored_name


@pytest.mark.django_db(transaction=True)
def test_update_item_via_form_partial_collision_fires_unique_constraint_on_name_change() -> None:
    """RIGHT-PATH / LOAD-BEARING: a `name`-only collision fires `unique_item_per_category`.

    Two `Item`s `A` / `B` under one category; `updateItemViaForm(A, {name: "B"})`. The
    mutation's `data:` carries ONLY `name`, so the unchanged `category` co-participates
    in the composite constraint at its stored value (the right-path
    proof - if the omitted `category` were dropped, the constraint could not fire). The
    form's `_post_clean` -> `validate_constraints()` catches it as a `NON_FIELD_ERRORS`
    entry mapped to the `"__all__"` sentinel; `node` is null, exactly one `errors` entry,
    and `A`'s name is unchanged.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item_a = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item_a.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="FormA",
        category=category,
    )
    item_a.refresh_from_db()
    models.Item.objects.filter(
        pk=models.Item.objects.order_by("pk")[1].pk,
    ).update(description="", is_private=False, attachment="", name="FormB", category=category)
    client = _login_with_perm("staff_1", "change_item")

    data = _graphql_data(
        _UPDATE_ITEM_VIA_FORM,
        client=client,
        variables={"id": _global_id("products.item", item_a.pk), "d": {"name": "FormB"}},
    )
    result = json_at(data, "updateItemViaForm")
    assert json_at(result, "node") is None
    assert len(json_list(result, "errors")) == 1
    assert json_at(result, "errors", 0, "field") == "__all__"
    item_a.refresh_from_db()
    assert item_a.name == "FormA"


@pytest.mark.django_db(transaction=True)
def test_create_item_via_form_clean_field_error_is_field_keyed() -> None:
    """A `clean_<field>` error -> `FieldError` keyed to the FORM field (`name`), no top-level error.

    `ItemModelForm.clean_name` rejects `REJECTED_ITEM_NAME`. The failure surfaces in
    `form.errors["name"]`, mapped to a `FieldError` whose `field` is the form field name
    `name`. `node` is null, `messages` non-empty, no top-level GraphQL error, no write.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("view_item_1", "add_item")
    before = models.Item.objects.count()

    data = _graphql_data(
        _CREATE_ITEM_VIA_FORM,
        client=client,
        variables={
            "d": {
                "name": REJECTED_ITEM_NAME,
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    result = json_at(data, "createItemViaForm")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["name"]
    assert json_at(result, "errors", 0, "messages")
    assert models.Item.objects.count() == before


@pytest.mark.django_db(transaction=True)
def test_create_item_via_form_omitted_required_name_is_a_coercion_error_no_write() -> None:
    """Omitting a required generated form field is refused at coercion, before the resolver.

    `ItemModelForm`'s `name` is required, so `ItemModelFormInput.name` is non-null and
    carries no class default: leaving it out of the variables is a GraphQL coercion
    failure naming `name`, `data` is null, and the resolver never runs - proven by the
    absence of any new row. A generated input that silently defaulted the field to
    `None` would instead deliver it to the form and answer with the in-band envelope.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("view_item_1", "add_item")
    before = models.Item.objects.count()

    payload = _graphql_payload(
        _CREATE_ITEM_VIA_FORM,
        client=client,
        variables={"d": {"categoryId": _global_id("products.category", category.pk)}},
    )
    assert payload.get("errors"), payload
    assert "name" in json_str(payload, "errors", 0, "message")
    assert payload.get("data") is None
    assert models.Item.objects.count() == before


@pytest.mark.django_db(transaction=True)
def test_create_item_via_form_unique_constraint_envelope_uses_all_sentinel() -> None:
    """A duplicate `(category, name)` `createItemViaForm` -> a `"__all__"`-keyed `FieldError`.

    The model's `unique_item_per_category` constraint surfaces through the `ModelForm`'s
    `_post_clean` -> `validate_constraints()` as a `NON_FIELD_ERRORS` entry mapped to the
    `"__all__"` sentinel - identical to the `036` model-driven path
    (`test_products_api.py::test_create_item_unique_constraint_envelope_uses_all_sentinel`).
    `node` is null, exactly one `errors` entry, no second row written.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    existing = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=existing.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="FormDup",
        category=category,
    )
    existing.refresh_from_db()
    client = _login_with_perm("view_item_1", "add_item")

    data = _graphql_data(
        _CREATE_ITEM_VIA_FORM,
        client=client,
        variables={
            "d": {
                "name": existing.name,
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    result = json_at(data, "createItemViaForm")
    assert json_at(result, "node") is None
    assert len(json_list(result, "errors")) == 1
    assert json_at(result, "errors", 0, "field") == "__all__"
    assert models.Item.objects.filter(name="FormDup", category=category).count() == 1


@pytest.mark.django_db(transaction=True)
def test_create_item_via_form_anonymous_is_denied_top_level_error_no_write() -> None:
    """An anonymous `createItemViaForm` -> top-level error, `data` null, no write.

    The `ModelForm` flavor inherits the `DjangoModelPermission` default, which denies a
    caller with no authenticated user. The denial RAISES a top-level `GraphQLError` on
    the non-null payload field (so GraphQL nulls `data`), NOT a `FieldError` envelope
    entry - identical to the `036` anonymous denial
    (`test_products_api.py::test_create_item_anonymous_is_denied_top_level_error_no_write`).
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    before = models.Item.objects.count()

    payload = _graphql_payload(
        _CREATE_ITEM_VIA_FORM,
        variables={
            "d": {
                "name": "AnonFormWidget",
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    assert payload.get("errors"), payload
    assert json_at(payload, "data") is None
    assert "Not authorized" in json_str(payload, "errors", 0, "message")
    assert models.Item.objects.count() == before
    assert not models.Item.objects.filter(name="AnonFormWidget").exists()


@pytest.mark.django_db(transaction=True)
def test_create_item_via_form_missing_model_perm_is_denied_no_write() -> None:
    """A caller holding only `view_item` (lacks `add_item`) -> top-level denial, no write.

    `view_item_1` holds only `products.view_item` and LACKS `add_item`, so the inherited
    `DjangoModelPermission` denies the create - a top-level `GraphQLError`, no row written
    (mirrors `test_products_api.py::test_create_item_missing_model_perm_is_denied_no_write`).
    Isolates the model-perm codename denial from the anonymous case.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login("view_item_1")  # only products.view_item, no add_item
    before = models.Item.objects.count()

    payload = _graphql_payload(
        _CREATE_ITEM_VIA_FORM,
        client=client,
        variables={
            "d": {
                "name": "NoPermFormWidget",
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    assert payload.get("errors"), payload
    assert json_at(payload, "data") is None
    assert "Not authorized" in json_str(payload, "errors", 0, "message")
    assert models.Item.objects.count() == before
    assert not models.Item.objects.filter(name="NoPermFormWidget").exists()


@pytest.mark.django_db(transaction=True)
def test_update_item_via_form_visibility_scoped_hidden_private_row_is_not_found() -> None:
    """A caller who holds `change_item` but cannot SEE a private `Item` gets not-found.

    `seed_cascade_split` gives `item_under_private` (a public Item under a PRIVATE
    category) and `item_under_public`. A non-staff `view_item_1` user granted
    `change_item` cannot see `item_under_private` (the `ItemType.get_queryset` cascade
    hides it), so the `updateItemViaForm` LOCATE misses -> a not-found `FieldError` on
    `id`, row unchanged; the same update succeeds for `item_under_public`. The write perm
    is HELD, isolating the visibility miss from an authorization denial (mirrors
    `test_products_api.py::test_visibility_scoped_update_delete_hidden_private_row_is_not_found`).
    """
    create_users(1)
    chain = seed_cascade_split()
    # Read from the fixture rather than spelled again: the row's name is the seed
    # helper's to choose, and the claim here is that the refused write left it alone.
    seeded_name = chain["item_under_private"].name
    private_gid = _global_id("products.item", chain["item_under_private"].pk)
    public_gid = _global_id("products.item", chain["item_under_public"].pk)
    client = _login_with_perm("view_item_1", "change_item")

    response = _post_graphql(
        _UPDATE_ITEM_VIA_FORM,
        client=client,
        variables={"id": private_gid, "d": {"name": "RenamedHidden"}},
    )
    payload = response_json(response)
    assert "errors" not in payload, payload
    result = json_at(payload, "data", "updateItemViaForm")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["id"]
    chain["item_under_private"].refresh_from_db()
    assert chain["item_under_private"].name == seeded_name

    # Contrast: the SAME update succeeds for the visible public row.
    response = _post_graphql(
        _UPDATE_ITEM_VIA_FORM,
        client=client,
        variables={"id": public_gid, "d": {"name": "RenamedPublicForm"}},
    )
    payload = response_json(response)
    assert "errors" not in payload, payload
    result = json_at(payload, "data", "updateItemViaForm")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {"name": "RenamedPublicForm"}


@pytest.mark.django_db(transaction=True)
def test_create_item_via_form_relation_id_for_hidden_category_is_field_error() -> None:
    """RIGHT-PATH / LOAD-BEARING: a permitted writer cannot attach a `Category` they cannot SEE.

    `seed_cascade_split` gives a PRIVATE category. A non-staff `view_item_1` user granted
    `add_item` cannot see it, so `createItemViaForm(categoryId=<private cat gid>)` is a
    field-keyed `FieldError` on `categoryId` - the relation id is resolved through the
    target's visibility `get_queryset` (the form decode), NOT delegated to the form's
    default `Category.objects.all()` queryset (which would have accepted it). The SAME
    caller's create against the VISIBLE public category SUCCEEDS - the contrast proving
    the decode visibility query, not the form queryset, is the guard. The submitted
    GlobalID is well-formed-but-hidden, so the test can only exercise the
    visibility-decode path, not a parse-failure path. The headline slice invariant,
    mirroring
    `test_products_api.py::test_create_item_relation_id_for_hidden_category_is_field_error`.
    """
    create_users(1)
    chain = seed_cascade_split()
    client = _login_with_perm("view_item_1", "add_item")
    before = models.Item.objects.count()

    # Hidden private category: FieldError on categoryId, no write.
    data = _graphql_data(
        _CREATE_ITEM_VIA_FORM,
        client=client,
        variables={
            "d": {
                "name": "AttachHiddenForm",
                "categoryId": _global_id("products.category", chain["private_cat"].pk),
            },
        },
    )
    result = json_at(data, "createItemViaForm")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["categoryId"]
    assert models.Item.objects.count() == before
    assert not models.Item.objects.filter(name="AttachHiddenForm").exists()

    # Visible public category: the same caller's same create succeeds.
    response = _post_graphql(
        _CREATE_ITEM_VIA_FORM,
        client=client,
        variables={
            "d": {
                "name": "AttachVisibleForm",
                "categoryId": _global_id("products.category", chain["public_cat"].pk),
            },
        },
    )
    payload = response_json(response)
    assert "errors" not in payload, payload
    result = json_at(payload, "data", "createItemViaForm")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {
        "name": "AttachVisibleForm",
        "category": {"name": chain["public_cat"].name},
    }


@pytest.mark.django_db(transaction=True)
def test_create_item_via_form_authorize_before_decode_anonymous_gets_auth_denial() -> None:
    """An unauthorized caller submitting a HIDDEN `categoryId` gets the AUTH denial, not the relation error.

    The form flavor's half of the security ordering (the serializer flavor's half is
    `test_create_item_via_serializer_authorize_before_decode_unpermitted_gets_auth_denial`):
    write-auth runs BEFORE the visibility-scoped relation decode, so an anonymous
    caller cannot probe a private `Category`'s existence by id. The answer is the
    top-level authorization error with `data` nulled, with NO in-band `categoryId`
    `FieldError` - the permitted-caller contrast
    (`test_create_item_via_form_relation_id_for_hidden_category_is_field_error`) is
    what makes that distinction observable - and no row is written.
    """
    create_users(1)
    chain = seed_cascade_split()
    before = models.Item.objects.count()

    payload = _graphql_payload(
        _CREATE_ITEM_VIA_FORM,
        variables={
            "d": {
                "name": "AnonProbeForm",
                "categoryId": _global_id("products.category", chain["private_cat"].pk),
            },
        },
    )
    assert payload.get("errors"), payload
    assert json_at(payload, "data") is None
    assert "Not authorized" in json_str(payload, "errors", 0, "message")
    # No in-band relation FieldError leaked alongside the denial.
    assert all(
        "categoryId" not in json_str(error, "message") for error in json_list(payload, "errors")
    )
    assert models.Item.objects.count() == before
    assert not models.Item.objects.filter(name="AnonProbeForm").exists()


@pytest.mark.django_db(transaction=True)
def test_create_item_with_file_via_form_multipart_upload_over_http(tmp_path: Path) -> None:
    """A raw `django.test.Client` multipart upload to a form-backed `Upload` field.

    Mirrors `test_uploads_api.py::test_multipart_create_uploads_real_files_over_http`'s
    transport: under `override_settings(MEDIA_ROOT=tmp_path)`, a permitted caller
    (force-login + `add_item`) POSTs the GraphQL-multipart `{operations, map, "0":
    SimpleUploadedFile(...)}` body, with `map` pointing `"0"` at
    `variables.d.attachment` and `variables.d.attachment` set to `None`.
    **Load-bearing:** `errors == []`, the row exists with the file attached
    (`attachment.name` endswith `doc.txt`), proving the resolver split routed the
    `Upload` into the form's `files=` (NOT `data=`) and the form validated + wrote it. A
    plain-text `FileField` (no Pillow / no image-dimension assertions).
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")

    user = User.objects.get(username="view_item_1")
    user.user_permissions.add(
        Permission.objects.get(codename="add_item", content_type__app_label="products"),
    )
    user = User.objects.get(username=user.username)  # drop the stale perm cache

    mutation = (
        "mutation($d: ItemFileModelFormInput!) { createItemWithFileViaForm(data: $d) { "
        "node { name } errors { field messages } } }"
    )
    operations = {
        "query": mutation,
        "variables": {
            "d": {
                "name": "UploadedFormWidget",
                "categoryId": _global_id("products.category", category.pk),
                "attachment": None,
            },
        },
    }
    file_map = {"0": ["variables.d.attachment"]}

    with override_settings(MEDIA_ROOT=str(tmp_path)):
        client = Client()
        client.force_login(user)
        # raw-envelope exemption: the hand-built GraphQL-multipart {operations, map,
        # "0"} envelope with an arbitrary file label - the wire shape TestClient's
        # path-keyed files= builder never emits. The files= upload path is covered
        # live in test_uploads_api.py; keeping this raw pins the arbitrary-label envelope.
        response = client.post(
            "/graphql/",
            data={
                "operations": json.dumps(operations),
                "map": json.dumps(file_map),
                "0": SimpleUploadedFile(
                    "doc.txt",
                    b"form upload bytes",
                    content_type="text/plain",
                ),
            },
        )
        assert response.status_code == 200
        body = response_json(response)
        assert "errors" not in body, body
        result = json_at(body, "data", "createItemWithFileViaForm")
        assert json_at(result, "errors") == []
        assert json_at(result, "node") == {"name": "UploadedFormWidget"}

        # The row landed with the file routed into `files=` (the data=/files= split).
        created = models.Item.objects.get(name="UploadedFormWidget")
        assert created.attachment.name is not None
        assert created.attachment.name.endswith("doc.txt")
        # Read + close the handle so the suite's `-W error` does not catch a leaked
        # file finalizer (the FieldFile leaves the underlying file open after read()).
        with created.attachment.open("rb") as handle:
            assert _read_all(handle) == b"form upload bytes"


@pytest.mark.django_db(transaction=True)
def test_update_item_with_file_via_form_omitting_the_file_preserves_it(tmp_path: Path) -> None:
    """A `name`-only `updateItemWithFileViaForm` leaves the stored file byte-identical.

    The preserve half of the file contract, over real HTTP. The row is created with a
    multipart upload, then updated with `name` alone: the update binds
    NO key for `attachment` and never disables a file field, so the bound `ItemFileModelForm(instance=...)`
    resolves it from `initial` - never re-supplied from the stored relative path and
    never cleared. **Load-bearing:** the new `name` landed, and the stored
    `attachment.name` plus its bytes are unchanged.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("view_item_1", "add_item", "change_item")

    create_mutation = (
        "mutation($d: ItemFileModelFormInput!) { createItemWithFileViaForm(data: $d) { "
        "node { id name } errors { field messages } } }"
    )
    variables = {
        "d": {
            "name": "PreservedFormWidget",
            "categoryId": _global_id("products.category", category.pk),
            "attachment": None,
        },
    }

    with override_settings(MEDIA_ROOT=str(tmp_path)):
        # The create leg is a multipart upload through the client's path-keyed files=;
        # the update leg below is an ordinary JSON POST.
        upload = TestClient(client=client).query(
            create_mutation,
            variables,
            files={
                "d.attachment": SimpleUploadedFile(
                    "keepme.txt",
                    b"bytes that must survive",
                    content_type="text/plain",
                ),
            },
            assert_no_errors=False,
        )
        response = upload.response
        assert response.status_code == 200
        created_payload = response_json(response)
        assert "errors" not in created_payload, created_payload
        created_result = json_at(created_payload, "data", "createItemWithFileViaForm")
        assert json_at(created_result, "errors") == []
        created = models.Item.objects.get(name="PreservedFormWidget")
        stored_name = created.attachment.name
        assert stored_name is not None
        assert stored_name.endswith("keepme.txt")

        data = _graphql_data(
            "mutation($id: ID!, $d: ItemFileModelFormPartialInput!) { "
            "updateItemWithFileViaForm(id: $id, data: $d) { "
            "node { name } errors { field messages } } }",
            client=client,
            variables={
                "id": json_at(created_result, "node", "id"),
                "d": {"name": "PreservedFormWidgetRenamed"},
            },
        )
        result = json_at(data, "updateItemWithFileViaForm")
        assert json_at(result, "errors") == []
        assert json_at(result, "node") == {"name": "PreservedFormWidgetRenamed"}

        created.refresh_from_db()
        assert created.name == "PreservedFormWidgetRenamed"
        assert created.attachment.name == stored_name
        # Read + close the handle so the suite's `-W error` does not catch a leaked
        # file finalizer (the FieldFile leaves the underlying file open after read()).
        with created.attachment.open("rb") as handle:
            assert _read_all(handle) == b"bytes that must survive"


@pytest.mark.django_db(transaction=True)
def test_update_item_with_file_via_form_explicit_null_clears_the_file(tmp_path: Path) -> None:
    """An explicit `attachment: null` on `updateItemWithFileViaForm` clears the stored file.

    The clear half of the file contract, over real HTTP. `null` is not an omission: the
    resolver binds it through `files=` as Django's clear sentinel `False`, the optional
    `FileField` cleans it to `False`, and the model field stores the empty name, as a
    checked `ClearableFileInput` clear box would. Omitting the field keeps the file (the
    test above).
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="ClearedFormWidget",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("view_item_1", "change_item")

    with override_settings(MEDIA_ROOT=str(tmp_path)):
        item.attachment.save(
            "clearme.txt",
            SimpleUploadedFile("clearme.txt", b"bytes to clear", content_type="text/plain"),
            save=True,
        )
        data = _graphql_data(
            "mutation($id: ID!, $d: ItemFileModelFormPartialInput!) { "
            "updateItemWithFileViaForm(id: $id, data: $d) { "
            "node { name } errors { field messages } } }",
            client=client,
            variables={"id": _global_id("products.item", item.pk), "d": {"attachment": None}},
        )
        result = json_at(data, "updateItemWithFileViaForm")
        assert json_at(result, "errors") == []
        assert json_at(result, "node") == {"name": item.name}

        item.refresh_from_db()
        assert not item.attachment
        assert item.attachment.name == ""


_CREATE_DEFAULT_CATEGORY_ITEM_VIA_FORM = (
    "mutation($d: DefaultCategoryItemModelFormInput!) { "
    "createDefaultCategoryItemViaForm(data: $d) { "
    "node { name } errors { field path messages codes } } }"
)


@pytest.mark.django_db(transaction=True)
def test_create_default_category_item_via_form_injects_the_default_category() -> None:
    """`get_form_kwargs` is what supplies `category`, and the created row's FK proves it.

    The positive leg of the write-time pair. `DefaultCategoryItemModelFormInput` carries
    only `name` - `category` is narrowed out of `Meta.fields` - so a created row whose
    `category_id` is the app's default category can only have been given that FK by
    `CreateDefaultCategoryItemViaForm.get_form_kwargs`. **Load-bearing:** without this
    row the pair does not distinguish its driver, because `Item.category` is non-nullable
    and `DefaultCategoryItemModelForm.__init__`'s `if category is not None:` guard is
    silent - a broken injection still passes `form.is_valid()` and still raises an
    `IntegrityError` at `save()` (NOT NULL instead of unique), which
    `save_or_field_errors` maps to the same `"__all__"` envelope the negative row below
    asserts. The equality is a real selection rather than the only possibility: another
    `Category` with a different pk exists, and `get_form_kwargs` picks the lowest the
    caller sees.
    """
    create_users(1)
    seed_data(1)
    default_category = models.Category.objects.earliest("pk")
    assert models.Category.objects.exclude(pk=default_category.pk).exists()
    client = _login_with_perm("view_item_1", "add_item")

    data = _graphql_data(
        _CREATE_DEFAULT_CATEGORY_ITEM_VIA_FORM,
        client=client,
        variables={"d": {"name": "RaceFormFresh"}},
    )
    result = json_at(data, "createDefaultCategoryItemViaForm")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {"name": "RaceFormFresh"}

    created = models.Item.objects.get(name="RaceFormFresh")
    assert created.category_id == default_category.pk


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("username", "visible"),
    [
        pytest.param("view_item_1", {"is_private": False}, id="public-only"),
        pytest.param("staff_1", {}, id="staff"),
    ],
)
def test_create_default_category_item_via_form_defaults_to_a_category_the_caller_sees(
    username: str,
    visible: dict[str, bool],
) -> None:
    """The default category is the lowest-pk one `CategoryType.get_queryset` shows the caller.

    The lowest-pk category is private, so a non-staff writer's item lands in the lowest
    public one, while a staff writer, who sees private rows, still gets the lowest of all.
    """
    create_users(1)
    seed_data(1)
    lowest = models.Category.objects.earliest("pk")
    models.Category.objects.filter(pk=lowest.pk).update(is_private=True)
    client = _login_with_perm(username, "add_item")

    data = _graphql_data(
        _CREATE_DEFAULT_CATEGORY_ITEM_VIA_FORM,
        client=client,
        variables={"d": {"name": "DefaultCategoryWidget"}},
    )
    result = json_at(data, "createDefaultCategoryItemViaForm")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {"name": "DefaultCategoryWidget"}

    created = models.Item.objects.get(name="DefaultCategoryWidget")
    assert created.category_id == models.Category.objects.filter(**visible).earliest("pk").pk


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("private_rows_exist", [True, False])
def test_create_default_category_item_via_form_without_a_visible_category_writes_nothing(
    *,
    private_rows_exist: bool,
) -> None:
    """With no category the caller sees, the create is refused and no item is written.

    Categories that are all private answer exactly as an empty table does, so the refusal
    does not tell the caller that private categories exist.
    """
    create_users(1)
    seed_data(1)
    if private_rows_exist:
        models.Category.objects.update(is_private=True)
    else:
        models.Category.objects.all().delete()
    client = _login_with_perm("view_item_1", "add_item")

    data = _graphql_data(
        _CREATE_DEFAULT_CATEGORY_ITEM_VIA_FORM,
        client=client,
        variables={"d": {"name": "HomelessWidget"}},
    )
    result = json_at(data, "createDefaultCategoryItemViaForm")
    assert json_at(result, "node") is None
    assert json_at(result, "errors") == [
        {
            "field": "__all__",
            "path": [],
            "messages": ["A database constraint was violated."],
            "codes": ["constraint"],
        },
    ]
    assert not models.Item.objects.filter(name="HomelessWidget").exists()


@pytest.mark.django_db(transaction=True)
def test_create_default_category_item_via_form_write_time_integrity_error_uses_envelope() -> None:
    """A post-validation `form.save()` `IntegrityError` returns the envelope, not a top-level error.

    `DefaultCategoryItemModelForm` narrows `category` out of `Meta.fields`, so Django's
    `_get_validation_exclusions` drops it and `_post_clean`'s `validate_constraints()`
    never checks `unique_item_per_category`; the mutation's `get_form_kwargs` injects the
    default category. A duplicate `name` under that category therefore passes
    `form.is_valid()` and fails only at the INSERT - the real write-time race, driven with
    no mock. **Load-bearing:** the collision is the save-time mapper's own
    `"A database constraint was violated."` on the `"__all__"` sentinel and NOT a
    field-level error, which is what separates this row from the validation-time
    `validate_constraints` row above. It is the negative leg of a pair: the positive row
    above pins that the injected FK is what makes the row saveable at all, so a broken
    `get_form_kwargs` cannot leave both rows green.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    existing = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=existing.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="RaceFormDup",
        category=category,
    )
    existing.refresh_from_db()
    client = _login_with_perm("view_item_1", "add_item")

    data = _graphql_data(
        _CREATE_DEFAULT_CATEGORY_ITEM_VIA_FORM,
        client=client,
        variables={"d": {"name": existing.name}},
    )
    result = json_at(data, "createDefaultCategoryItemViaForm")
    assert json_at(result, "node") is None
    assert len(json_list(result, "errors")) == 1
    # The whole save-time envelope, over the wire: the `"__all__"` sentinel sits in
    # `field` while `path` stays EMPTY (a model-wide error names no field position),
    # the wording proves the row passed validation and failed at the write rather
    # than being caught by `validate_constraints`, and `codes` is the machine-readable
    # `"constraint"` a client branches on.
    assert json_at(result, "errors", 0) == {
        "field": "__all__",
        "path": [],
        "messages": ["A database constraint was violated."],
        "codes": ["constraint"],
    }
    assert models.Item.objects.filter(name="RaceFormDup", category=category).count() == 1


@pytest.mark.django_db(transaction=True)
def test_create_stamped_item_via_form_get_form_kwargs_injects_user() -> None:
    """A `get_form_kwargs` override injecting `user` drives a kwarg-requiring form.

    `StampedItemModelForm.__init__` REQUIRES a `user` kwarg and its `clean()` requires
    `user.is_authenticated`; `CreateStampedItemViaForm.get_form_kwargs` injects
    `user=info.context.request.user`. The create succeeds for a logged-in caller, and the
    injected user stamps the created row's `description` (`stamped by <username>`) - the
    user-stamped side effect pins that the user actually reached the form. The bind
    succeeded despite the required-kwarg `__init__`, proving schema-time `base_fields`
    discovery never instantiated the form.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("view_item_1", "add_item")

    data = _graphql_data(
        _CREATE_STAMPED_ITEM_VIA_FORM,
        client=client,
        variables={
            "d": {
                "name": "StampedWidget",
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    result = json_at(data, "createStampedItemViaForm")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {
        "name": "StampedWidget",
        "description": "stamped by view_item_1",
    }
    created = models.Item.objects.get(name="StampedWidget")
    assert created.description == "stamped by view_item_1"


@pytest.mark.django_db(transaction=True)
def test_submit_contact_plain_form_success_shape() -> None:
    """`submitContact` with valid data -> `ok: true`, empty `errors` (the plain-form success).

    The model-less `DjangoFormMutation` flavor: an explicit empty `permission_classes = []`
    opens the success path to any caller. Valid `ContactForm` data validates (no write - the
    form is model-less), so
    the payload is `{ ok: true, errors: [] }`.
    """
    create_users(1)

    data = _graphql_data(
        _SUBMIT_CONTACT,
        variables={"d": {"subject": "Hello there", "email": "user@example.com"}},
    )
    result = json_at(data, "submitContact")
    assert json_at(result, "ok") is True
    assert json_at(result, "errors") == []


@pytest.mark.django_db(transaction=True)
def test_submit_contact_plain_form_validation_failure_shape() -> None:
    """`submitContact` with data failing `clean_subject` -> `ok: false`, field-keyed `errors`.

    A blank-after-strip `subject` trips `ContactForm.clean_subject`, so `form.is_valid()`
    fails. The payload is `{ ok: false }` with a field-keyed `errors` entry on the form
    field `subject` (`messages` non-empty). No top-level GraphQL error.
    """
    create_users(1)

    data = _graphql_data(
        _SUBMIT_CONTACT,
        variables={"d": {"subject": "   ", "email": "user@example.com"}},
    )
    result = json_at(data, "submitContact")
    assert json_at(result, "ok") is False
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["subject"]
    assert json_at(result, "errors", 0, "messages")


@pytest.mark.django_db
def test_submit_ping_plain_form_denied_by_default_top_level_error() -> None:
    """A plain ``DjangoFormMutation`` with NO ``permission_classes`` denies every caller live.

    The model-less ``SubmitPing`` does not opt into the explicit ``[]`` allow-any posture
    (unlike ``submitContact``), so a model-less form falls to the ``DenyAll`` deny-by-default
    posture: the live call is rejected with a top-level authorization ``GraphQLError``
    (data nulled), never reaching the form - the deny default earned over real HTTP.
    """
    payload = _graphql_payload(
        "mutation($d: PingFormInput!){ submitPing(data: $d) { ok errors { field } } }",
        variables={"d": {"message": "hi"}},
    )
    assert payload.get("errors"), payload  # top-level authorization error
    assert json_at(payload, "data") is None
    assert "Not authorized" in json_str(payload, "errors", 0, "message")
    assert "SubmitPing" in json_str(payload, "errors", 0, "message")


@pytest.mark.django_db(transaction=True)
def test_create_item_via_form_wrong_type_global_id_on_category_id_is_field_error() -> None:
    """A well-formed ``Item`` GlobalID on form ``categoryId`` is a field-keyed error, no write.

    The form decoder type-checks the relation against ``Category``; a wrong-model
    id never becomes a cross-model pk lookup or a top-level GraphQL error.
    """
    create_users(1)
    seed_data(1)
    some_item = models.Item.objects.earliest("pk")
    wrong_gid = _global_id("products.item", some_item.pk)
    client = _login_with_perm("view_item_1", "add_item")
    before = models.Item.objects.count()

    data = _graphql_data(
        _CREATE_ITEM_VIA_FORM,
        client=client,
        variables={"d": {"name": "WrongTypeFormWidget", "categoryId": wrong_gid}},
    )
    result = json_at(data, "createItemViaForm")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["categoryId"]
    assert models.Item.objects.count() == before
    assert not models.Item.objects.filter(name="WrongTypeFormWidget").exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "bad_id",
    ["not-a-global-id", "raw-pk"],
    ids=["not-a-global-id", "raw-pk"],
)
def test_update_item_via_form_malformed_id_is_field_error_no_coercion_crash(bad_id: str) -> None:
    """A malformed / raw-pk ``id:`` on ``updateItemViaForm`` is a ``FieldError`` on ``id``.

    Decided before locate, never coerced to a bare pk that would 500 at ``.get``.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="FormUntouched",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "change_item")

    lookup_id = str(item.pk) if bad_id == "raw-pk" else bad_id
    data = _graphql_data(
        _UPDATE_ITEM_VIA_FORM,
        client=client,
        variables={"id": lookup_id, "d": {"name": "RenamedForm"}},
    )
    result = json_at(data, "updateItemViaForm")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["id"]
    item.refresh_from_db()
    assert item.name == "FormUntouched"


_MOUNT = SchemaMount(__name__, async_route="graphql-async/")
urlpatterns = _MOUNT.urlpatterns


async def _post_async_shipped(
    query: str,
    *,
    variables: JSONObject | None = None,
    client: AsyncClient | None = None,
) -> JSONObject:
    """POST ``query`` against the shipped schema over ``/graphql-async/``."""
    with _MOUNT.serving(config_schema.schema):
        result = await AsyncTestClient(client=client).query(
            query,
            variables=variables,
            assert_no_errors=False,
            url="/graphql-async/",
        )
    assert result.response.status_code == 200
    return response_json(result.response)


def _user_and_category() -> tuple[User, models.Category]:
    user = User.objects.get(username="view_item_1")
    perm = Permission.objects.get(codename="add_item", content_type__app_label="products")
    user.user_permissions.add(perm)
    user = User.objects.get(username=user.username)
    return user, models.Category.objects.earliest("pk")


@pytest.mark.django_db(transaction=True)
async def test_create_item_over_graphql_async() -> None:
    """``createItem`` over ``/graphql-async/`` writes the row through the async view."""
    await sync_to_async(create_users)(1)
    await sync_to_async(seed_data)(1)

    user, category = await sync_to_async(_user_and_category)()
    client = AsyncClient()
    await sync_to_async(client.force_login)(user)

    payload = await _post_async_shipped(
        _CREATE_ITEM,
        client=client,
        variables={
            "d": {
                "name": "AsyncModelWidget",
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    assert "errors" not in payload, payload
    result = json_at(payload, "data", "createItem")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {
        "name": "AsyncModelWidget",
        "category": {"name": category.name},
    }
    created = await models.Item.objects.aget(name="AsyncModelWidget")
    assert created.category_id == category.pk


@pytest.mark.django_db(transaction=True)
async def test_create_item_via_form_over_graphql_async() -> None:
    """``createItemViaForm`` over ``/graphql-async/`` writes the row through one sync boundary."""
    await sync_to_async(create_users)(1)
    await sync_to_async(seed_data)(1)

    user, category = await sync_to_async(_user_and_category)()
    client = AsyncClient()
    await sync_to_async(client.force_login)(user)

    payload = await _post_async_shipped(
        _CREATE_ITEM_VIA_FORM,
        client=client,
        variables={
            "d": {
                "name": "AsyncFormWidget",
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    assert "errors" not in payload, payload
    result = json_at(payload, "data", "createItemViaForm")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {
        "name": "AsyncFormWidget",
        "category": {"name": category.name},
    }
    created = await models.Item.objects.aget(name="AsyncFormWidget")
    assert created.category_id == category.pk


class EveryCallerBackend(BaseBackend):
    """An authentication backend that grants every permission to every caller, signed in or not.

    Named by path in ``AUTHENTICATION_BACKENDS``.
    """

    @override
    def has_perm(
        self,
        user_obj: object,
        perm: str,
        obj: object = None,
    ) -> bool:
        del user_obj, perm, obj
        return True


_EVERY_CALLER_BACKEND = {"AUTHENTICATION_BACKENDS": [f"{__name__}.EveryCallerBackend"]}

_ITEM_CREATE_FLAVORS = [
    pytest.param(_CREATE_ITEM, "createItem", id="model"),
    pytest.param(_CREATE_ITEM_VIA_FORM, "createItemViaForm", id="modelform"),
    pytest.param(_CREATE_ITEM_VIA_SERIALIZER, "createItemViaSerializer", id="serializer"),
]


def _signed_out_create_variables() -> JSONObject:
    """Seed the catalog and name a new item in its first category."""
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    return {
        "d": {
            "name": "SignedOutWidget",
            "categoryId": _global_id("products.category", category.pk),
        },
    }


def _assert_not_authorized(payload: JSONObject, root: str, action: str) -> None:
    """The whole answer is the one top-level write-authorization denial of ``root``."""
    assert payload["data"] is None, payload
    assert [
        (json_at(error, "message"), json_at(error, "path"))
        for error in json_list(payload, "errors")
    ] == [(f"Not authorized to {action} ItemType.", [root])], payload


@pytest.mark.django_db
@pytest.mark.parametrize(("document", "root"), _ITEM_CREATE_FLAVORS)
def test_signed_out_create_is_denied_whatever_the_backend_grants(document: str, root: str) -> None:
    """The default write permission asks for a signed-in user before it asks the backends."""
    variables = _signed_out_create_variables()
    with override_settings(**_EVERY_CALLER_BACKEND):
        payload = _graphql_payload(document, variables=variables)
    _assert_not_authorized(payload, root, "create")
    assert not models.Item.objects.filter(name="SignedOutWidget").exists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("document", "root"), _ITEM_CREATE_FLAVORS)
async def test_signed_out_create_over_graphql_async_is_denied_whatever_the_backend_grants(
    document: str,
    root: str,
) -> None:
    """The async view runs the same check on the lazy request user, inside its sync boundary."""
    variables = await sync_to_async(_signed_out_create_variables)()
    with override_settings(**_EVERY_CALLER_BACKEND):
        payload = await _post_async_shipped(document, variables=variables)
    _assert_not_authorized(payload, root, "create")
    assert not await models.Item.objects.filter(name="SignedOutWidget").aexists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "document",
        "root",
        "action",
        "data",
    ),
    [
        pytest.param(_UPDATE_ITEM, "updateItem", "update", {"d": {"name": "New"}}, id="update"),
        pytest.param(
            _UPDATE_ITEM_VIA_FORM,
            "updateItemViaForm",
            "update",
            {"d": {"name": "New"}},
            id="update-modelform",
        ),
        pytest.param(
            _UPDATE_ITEM_VIA_SERIALIZER,
            "updateItemViaSerializer",
            "update",
            {"d": {"name": "New"}},
            id="update-serializer",
        ),
        pytest.param(_DELETE_ITEM, "deleteItem", "delete", {}, id="delete"),
    ],
)
def test_signed_out_write_to_a_visible_row_is_denied_whatever_the_backend_grants(
    document: str,
    root: str,
    action: str,
    data: JSONObject,
) -> None:
    """``update`` and ``delete`` ask for a signed-in user too; the located row is unchanged."""
    create_users(1)
    seed_data(1)
    item = models.Item.objects.earliest("pk")
    models.Item.objects.filter(pk=item.pk).update(name="Kept", is_private=False)
    variables = {"id": _global_id("products.item", item.pk), **data}
    with override_settings(**_EVERY_CALLER_BACKEND):
        payload = _graphql_payload(document, variables=variables)
    _assert_not_authorized(payload, root, action)
    assert models.Item.objects.get(pk=item.pk).name == "Kept"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(("document", "root"), _ITEM_HOLD_FLAVORS)
async def test_create_item_hold_omitted_item_is_a_field_error_over_graphql_async(
    document: str,
    root: str,
) -> None:
    """An omitted ``itemId`` over ``/graphql-async/`` is the ``itemId`` ``null`` error, no row.

    The async view runs the same sync write pipeline behind one ``sync_to_async``
    boundary, so the refused INSERT is diagnosed from the in-memory row on every flavor
    exactly as over ``/graphql/``.
    """
    await sync_to_async(create_users)(1)

    def _user() -> User:
        user = User.objects.get(username="staff_1")
        perm = Permission.objects.get(codename="add_itemhold", content_type__app_label="products")
        user.user_permissions.add(perm)
        return User.objects.get(username=user.username)

    client = AsyncClient()
    await sync_to_async(client.force_login)(await sync_to_async(_user)())

    payload = await _post_async_shipped(document, client=client, variables={"d": {"reason": "x"}})
    assert "errors" not in payload, payload
    assert json_at(payload, "data", root) == {"node": None, "errors": _ITEM_HOLD_NULL_ITEM_ERRORS}
    assert not await models.ItemHold.objects.aexists()


@pytest.mark.django_db(transaction=True)
async def test_create_item_via_serializer_over_graphql_async() -> None:
    """``createItemViaSerializer`` over ``/graphql-async/`` writes the row through one sync boundary."""
    await sync_to_async(create_users)(1)
    await sync_to_async(seed_data)(1)

    user, category = await sync_to_async(_user_and_category)()
    client = AsyncClient()
    await sync_to_async(client.force_login)(user)

    payload = await _post_async_shipped(
        _CREATE_ITEM_VIA_SERIALIZER,
        client=client,
        variables={
            "d": {
                "name": "AsyncSerializerWidget",
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    assert "errors" not in payload, payload
    result = json_at(payload, "data", "createItemViaSerializer")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {
        "name": "AsyncSerializerWidget",
        "category": {"name": category.name},
    }
    created = await models.Item.objects.aget(name="AsyncSerializerWidget")
    assert created.category_id == category.pk


@pytest.mark.django_db(transaction=True)
async def test_submit_contact_plain_form_over_graphql_async() -> None:
    """``submitContact`` over ``/graphql-async/`` returns the plain-form success envelope."""
    await sync_to_async(create_users)(1)
    payload = await _post_async_shipped(
        _SUBMIT_CONTACT,
        variables={"d": {"subject": "Async hello", "email": "async@example.com"}},
    )
    assert "errors" not in payload, payload
    result = json_at(payload, "data", "submitContact")
    assert json_at(result, "ok") is True
    assert json_at(result, "errors") == []


# ===========================================================================
# Save-time Django ``ValidationError`` -> ``FieldError`` envelope
# ===========================================================================
# ``Item.save()`` / ``Item.delete()`` refuse ``SAVE_REJECTED_ITEM_NAME`` with a
# ``ValidationError({"name": ...})`` raised from INSIDE the write, after every
# validation phase passed. Every ``Item`` write flavor must answer with the payload
# envelope keyed to the GraphQL input ``name`` (never a masked top-level error),
# with the write rolled back.


class _SaveRejectedRow(NamedTuple):
    """One ``Item`` write mutation the save-time rule refuses, with its exact statements.

    ``reads`` are its products-table statements; ``savepoints`` the savepoints it opens,
    each rolled back and released.
    """

    query: str
    codename: str
    operation: str
    reads: dict[str, int]
    savepoints: int


def _save_rejected_query(field: str, signature: str, arguments: str) -> str:
    return (
        f"mutation({signature}) {{ {field}({arguments}) {{ "
        "node { name } errors { field messages codes path } } }"
    )


_SAVE_REJECTED_ROWS: dict[str, _SaveRejectedRow] = {
    "createItem": _SaveRejectedRow(
        _save_rejected_query("createItem", "$d: ItemInput!", "data: $d"),
        "add_item",
        "create",
        {"products_category": 2, "products_item": 1},
        1,
    ),
    "updateItem": _SaveRejectedRow(
        _save_rejected_query(
            "updateItem",
            "$id: ID!, $d: ItemPartialInput!",
            "id: $id, data: $d",
        ),
        "change_item",
        "update",
        {"products_item": 3},
        2,
    ),
    "deleteItem": _SaveRejectedRow(
        _save_rejected_query("deleteItem", "$id: ID!", "id: $id"),
        "delete_item",
        "delete",
        {"products_item": 3},
        1,
    ),
    "createItemViaForm": _SaveRejectedRow(
        _save_rejected_query("createItemViaForm", "$d: ItemModelFormInput!", "data: $d"),
        "add_item",
        "create",
        {"products_category": 3, "products_item": 1},
        1,
    ),
    "updateItemViaForm": _SaveRejectedRow(
        _save_rejected_query(
            "updateItemViaForm",
            "$id: ID!, $d: ItemModelFormPartialInput!",
            "id: $id, data: $d",
        ),
        "change_item",
        "update",
        {"products_category": 2, "products_item": 3},
        2,
    ),
    "createItemViaSerializer": _SaveRejectedRow(
        _save_rejected_query(
            "createItemViaSerializer",
            "$d: ItemSerializerInput!",
            "data: $d",
        ),
        "add_item",
        "create",
        {"products_category": 2, "products_item": 1},
        2,
    ),
    "updateItemViaSerializer": _SaveRejectedRow(
        _save_rejected_query(
            "updateItemViaSerializer",
            "$id: ID!, $d: ItemSerializerPartialInput!",
            "id: $id, data: $d",
        ),
        "change_item",
        "update",
        {"products_category": 1, "products_item": 3},
        2,
    ),
}


def _save_rejected_statements(row: _SaveRejectedRow, *, sync: bool) -> dict[str, int]:
    """Return every statement a refused write runs, per table and per transaction verb.

    Each write locks one row it finds (a create's category, an update's or a delete's
    located item), so where rows lock that table adds the row's post-lock re-read. The
    permission check reads ``auth_permission`` twice (the user's and the groups'), and
    each savepoint the write opens is rolled back and released. On the sync view the
    request also reads its session and user and its transaction's ``BEGIN`` / ``COMMIT``
    are logged; the async rows' recorder sees neither (module ``_record_new_connection_sql``).
    """
    locked = "products_category" if row.operation == "create" else "products_item"
    reads = dict(row.reads)
    reads[locked] += post_lock_rereads(1)
    frame = dict.fromkeys(("SAVEPOINT", "ROLLBACK", "RELEASE"), row.savepoints)
    request = (
        {
            "BEGIN": 1,
            "COMMIT": 1,
            "django_session": 1,
            "auth_user": 1,
        }
        if sync
        else {}
    )
    return {
        **reads,
        "auth_permission": 2,
        **frame,
        **request,
    }


#: The envelope every flavor returns for the save-time rule: keyed to the GraphQL
#: input ``name``, carrying the rule's own message and code.
_SAVE_REJECTED_ERRORS = [
    {
        "field": "name",
        "messages": [models.SAVE_REJECTED_ITEM_MESSAGE],
        "codes": [models.SAVE_REJECTED_ITEM_CODE],
        "path": ["name"],
    },
]


def _save_rejected_variables(operation: str, item: models.Item) -> JSONObject:
    """Build the variables that drive ``operation`` into the save-time rule.

    A create writes a new sentinel-named item into ``item``'s category, an update
    renames ``item`` to the sentinel, and a delete targets ``item`` (which the caller
    has already renamed to the sentinel through ``.update()``, so no ``save()`` ran).
    """
    item_id = _global_id("products.item", item.pk)
    if operation == "create":
        return {
            "d": {
                "name": models.SAVE_REJECTED_ITEM_NAME,
                "categoryId": _global_id("products.category", item.category_id),
            },
        }
    if operation == "update":
        return {"id": item_id, "d": {"name": models.SAVE_REJECTED_ITEM_NAME}}
    return {"id": item_id}


def _save_rejected_target(operation: str) -> models.Item:
    """Return the seeded item the row writes against; a delete row renames it first."""
    item = models.Item.objects.earliest("pk")
    if operation == "delete":
        _ = models.Item.objects.filter(pk=item.pk).update(name=models.SAVE_REJECTED_ITEM_NAME)
        item.refresh_from_db()
    return item


def _assert_save_rejected_rolled_back(operation: str, item: models.Item, before: str) -> None:
    """Assert the refused write left the catalog as it was: nothing created, renamed or deleted."""
    item.refresh_from_db()
    assert item.name == before
    expected = 1 if operation == "delete" else 0
    assert models.Item.objects.filter(name=models.SAVE_REJECTED_ITEM_NAME).count() == expected


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mutation", sorted(_SAVE_REJECTED_ROWS))
def test_item_save_time_validation_error_returns_the_name_keyed_envelope(mutation: str) -> None:
    """A ``ValidationError`` from ``Item.save()`` / ``delete()`` is the ``name``-keyed envelope.

    The rule fires inside the write window of every ``Item`` write flavor: the model
    flavor's ``save()`` / forced update ``save()`` / ``delete()``, the ``ModelForm``'s
    save (an update's a forced update too, in its own savepoint), and the serializer's
    ``serializer.save()``. Each answers with
    ``node: null`` and one ``FieldError`` on ``name`` carrying the rule's message and
    code (no top-level error, no masked policy message), the write rolled back, and
    the exact statements, table by table, of a request whose write was refused: an update
    or delete counts the existence probe of its located row the refusal runs (the row is
    still there, so the refusal stands). Each write locks one row it finds (the located item,
    or a create's category), so where rows lock it adds that row's post-lock re-read.
    """
    seed_data(1)
    create_users(1)
    row = _SAVE_REJECTED_ROWS[mutation]
    item = _save_rejected_target(row.operation)
    before = item.name
    client = _login_with_perm("staff_1", row.codename)

    with CaptureQueriesContext(connection) as captured:
        data = _graphql_data(
            row.query,
            client=client,
            variables=_save_rejected_variables(row.operation, item),
        )
    result = json_at(data, mutation)
    assert result == {"node": None, "errors": _SAVE_REJECTED_ERRORS}
    sql = captured_sql(captured)
    assert statement_counts(sql) == _save_rejected_statements(row, sync=True), sql
    _assert_save_rejected_rolled_back(row.operation, item, before)


#: The flavors the async rows drive. Each runs its sync row's statements but the async
#: middleware's session and user reads, which run on a connection opened before the
#: request, and the closing ``COMMIT``, which Django logs from ``connection.commit()``
#: outside every execute wrapper; neither reaches the recorder.
_ASYNC_SAVE_REJECTED_MUTATIONS = (
    "createItem",
    "updateItem",
    "deleteItem",
    "createItemViaForm",
    "createItemViaSerializer",
)
_REQUEST_QUERY_RECORDER_UID = "test_products_api.request_query_recorder"


@contextlib.contextmanager
def _record_new_connection_sql() -> Generator[list[str], None, None]:
    """Record every statement run on a database connection opened inside the block.

    ``CaptureQueriesContext`` watches the test thread's connection, while the ASGI
    handler runs a request's sync work on a thread of its own, which opens its own
    connection. Each connection opened inside the block gets an execute wrapper
    appending to one shared list, so the request's statements are counted on
    whichever thread runs them.
    """
    recorded: list[str] = []

    def _wrapper(
        execute: Callable[..., object],
        sql: str,
        params: object,
        many: object,
        context: object,
    ) -> object:
        recorded.append(sql)
        return execute(sql, params, many, context)

    def _instrument(connection: BaseDatabaseWrapper, **_kwargs: object) -> None:
        connection.execute_wrappers.append(_wrapper)

    connection_created.connect(_instrument, weak=False, dispatch_uid=_REQUEST_QUERY_RECORDER_UID)
    try:
        yield recorded
    finally:
        _ = connection_created.disconnect(dispatch_uid=_REQUEST_QUERY_RECORDER_UID)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mutation", _ASYNC_SAVE_REJECTED_MUTATIONS)
async def test_item_save_time_validation_error_returns_the_envelope_over_graphql_async(
    mutation: str,
) -> None:
    """The async color: each flavor family maps the save-time rule over ``/graphql-async/``.

    The async view runs the same sync write pipeline behind one ``sync_to_async``
    boundary, so the model flavor's create / update / delete and the ``ModelForm`` and
    serializer creates answer with the same ``name``-keyed envelope, write nothing,
    and run the statements of the refused sync write but its session and user reads (an
    update or delete probing its located row once, and each write's post-lock re-read of
    the row it locked where rows lock).
    """
    await sync_to_async(seed_data)(1)
    await sync_to_async(create_users)(1)
    row = _SAVE_REJECTED_ROWS[mutation]

    def _user_and_item() -> tuple[User, models.Item]:
        user = User.objects.get(username="staff_1")
        perm = Permission.objects.get(codename=row.codename, content_type__app_label="products")
        user.user_permissions.add(perm)
        return User.objects.get(username=user.username), _save_rejected_target(row.operation)

    user, item = await sync_to_async(_user_and_item)()
    before = item.name
    client = AsyncClient()
    await sync_to_async(client.force_login)(user)

    with _record_new_connection_sql() as recorded:
        payload = await _post_async_shipped(
            row.query,
            client=client,
            variables=_save_rejected_variables(row.operation, item),
        )
    assert "errors" not in payload, payload
    assert json_at(payload, "data", mutation) == {"node": None, "errors": _SAVE_REJECTED_ERRORS}
    # Only SQLite's ``BEGIN`` reaches the recorder (psycopg opens the transaction
    # implicitly), so it is left out.
    statements = [sql for sql in recorded if sql != "BEGIN"]
    assert statement_counts(statements) == _save_rejected_statements(row, sync=False), statements
    await sync_to_async(_assert_save_rejected_rolled_back)(row.operation, item, before)


# ===========================================================================
# Serializer-mutation live surface (spec-039 / Decision 13)
# ===========================================================================
# Every consumer-reachable resolver branch is earned HERE over real `/graphql/`
# (the README "Live-first, both verdicts");
# `tests/rest_framework/test_resolvers.py` holds ONLY the genuinely-unreachable
# residue. Each test's first line is `create_users(N)` / `seed_data(N)`
# (AGENTS.md). The serializer wire envelope is
# `{ node { ... } errors { field messages } }` (the same `<Name>Payload` shape
# the model + form flavors return); the request-context proof is the
# serializer's object `validate()` reading `self.context["request"].user` - NOT
# a HiddenField.


@pytest.mark.django_db(transaction=True)
def test_create_item_via_serializer_happy_path() -> None:
    """`createItemViaSerializer` writes through the serializer and returns the optimizer node.

    A permitted caller (`add_item`) creates an `Item`; the payload `node` is the
    optimizer re-fetch with `category { name }` resolvable, and the row persists.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("view_item_1", "add_item")

    data = _graphql_data(
        _CREATE_ITEM_VIA_SERIALIZER,
        client=client,
        variables={
            "d": {
                "name": "SerializerWidget",
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    result = json_at(data, "createItemViaSerializer")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {
        "name": "SerializerWidget",
        "category": {"name": category.name},
    }
    created = models.Item.objects.get(name="SerializerWidget", category=category)
    assert created.description == ""


@pytest.mark.django_db(transaction=True)
def test_update_item_via_serializer_happy_path() -> None:
    """`updateItemViaSerializer` changing only `name` persists via DRF `partial=True`."""
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="SerBefore",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "change_item")

    data = _graphql_data(
        _UPDATE_ITEM_VIA_SERIALIZER,
        client=client,
        variables={"id": _global_id("products.item", item.pk), "d": {"name": "SerAfter"}},
    )
    result = json_at(data, "updateItemViaSerializer")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {"name": "SerAfter"}
    item.refresh_from_db()
    assert item.name == "SerAfter"


@pytest.mark.django_db(transaction=True)
def test_create_item_via_serializer_category_id_reverse_map_writes() -> None:
    """`categoryId` (GlobalID) resolves through the serializer's `category` field and writes.

    Locks the reverse map: the wire `categoryId` decodes to the serializer's
    `category` `PrimaryKeyRelatedField`, and the item is written under the resolved
    category (the FK reads the visibility-resolved pk).
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.latest("pk")
    client = _login_with_perm("view_item_1", "add_item")

    data = _graphql_data(
        _CREATE_ITEM_VIA_SERIALIZER,
        client=client,
        variables={
            "d": {
                "name": "SerReverseMapWidget",
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    result = json_at(data, "createItemViaSerializer")
    assert json_at(result, "errors") == []
    created = models.Item.objects.get(name="SerReverseMapWidget")
    assert created.category_id == category.pk


@pytest.mark.django_db(transaction=True)
def test_create_item_via_serializer_validate_field_error_is_field_keyed() -> None:
    """A `name` failing `validate_name` is a `FieldError(field="name")`, `node: null`, no top-level error."""
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("view_item_1", "add_item")

    data = _graphql_data(
        _CREATE_ITEM_VIA_SERIALIZER,
        client=client,
        variables={
            "d": {
                "name": REJECTED_SERIALIZER_ITEM_NAME,
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    result = json_at(data, "createItemViaSerializer")
    assert json_at(result, "node") is None
    assert json_at(result, "errors") == [
        {"field": "name", "messages": ["This serializer name is not allowed."]},
    ]
    assert not models.Item.objects.filter(name=REJECTED_SERIALIZER_ITEM_NAME).exists()


@pytest.mark.django_db(transaction=True)
def test_create_item_via_serializer_unencodable_scalar_is_field_error_no_crash() -> None:
    """A lone-surrogate serializer scalar is rejected in-band before database validation."""
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("view_item_1", "add_item")
    before = models.Item.objects.count()

    data = _graphql_data(
        _CREATE_ITEM_VIA_SERIALIZER,
        client=client,
        variables={
            "d": {
                "name": f"serializer-surrogate-{_LONE_SURROGATE}",
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    result = json_at(data, "createItemViaSerializer")
    assert json_at(result, "node") is None
    assert [json_at(error, "field") for error in json_list(result, "errors")] == ["name"]
    assert models.Item.objects.count() == before


@pytest.mark.django_db(transaction=True)
def test_create_item_via_serializer_object_validate_all_sentinel_and_request_context() -> None:
    """A `name` equal to the username trips the object `validate()` -> `"__all__"` (request-context proof).

    The serializer's object `validate()` reads `self.context["request"].user` and
    rejects a `name == user.username`. This proves BOTH the `"__all__"` cross-field
    envelope AND that the framework-injected `context["request"]` lands (the
    request-context proof is a `validate()` branch, not a HiddenField). Driven as a
    user whose username is a legal `Item.name`.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("view_item_1", "add_item")

    data = _graphql_data(
        _CREATE_ITEM_VIA_SERIALIZER,
        client=client,
        variables={
            "d": {
                "name": "view_item_1",  # equals the authenticated username
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    result = json_at(data, "createItemViaSerializer")
    assert json_at(result, "node") is None
    assert json_at(result, "errors") == [
        {"field": "__all__", "messages": ["Item name must not equal the requesting username."]},
    ]
    # The injected request context reached the validator (no row written).
    assert not models.Item.objects.filter(name="view_item_1").exists()


@pytest.mark.django_db(transaction=True)
def test_create_item_via_serializer_object_validate_honours_a_reconfigured_non_field_key() -> None:
    """A reconfigured DRF `NON_FIELD_ERRORS_KEY` still lands the object `validate()` error on `"__all__"`.

    DRF reloads `api_settings` on `setting_changed` and keys the whole-object bucket by the
    live `NON_FIELD_ERRORS_KEY`; the flattener reads the same live key, so the bucket keyed
    `errors` under the override is the whole-object error, never a field named `errors`. The
    first request runs under the default key, so the serializer write path is already loaded
    when the key changes.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("view_item_1", "add_item")
    variables = {
        "d": {
            "name": "view_item_1",  # equals the authenticated username
            "categoryId": _global_id("products.category", category.pk),
        },
    }
    expected = [
        {"field": "__all__", "messages": ["Item name must not equal the requesting username."]},
    ]

    def _errors() -> object:
        data = _graphql_data(_CREATE_ITEM_VIA_SERIALIZER, client=client, variables=variables)
        result = json_at(data, "createItemViaSerializer")
        assert json_at(result, "node") is None
        return json_at(result, "errors")

    assert _errors() == expected
    with override_settings(REST_FRAMEWORK={"NON_FIELD_ERRORS_KEY": "errors"}):
        assert _errors() == expected
    assert not models.Item.objects.filter(name="view_item_1").exists()


@pytest.mark.django_db(transaction=True)
def test_create_item_via_serializer_unique_together_error_uses_all_sentinel() -> None:
    """The `unique_item_per_category` `UniqueTogetherValidator` surfaces under `"__all__"`.

    DRF's `UniqueTogetherValidator` raises its error under the `non_field_errors`
    bucket (DRF's model-wide bucket, not keyed to either constituent field), which
    the recursive flattener normalizes to the package's `"__all__"` sentinel at the
    top level - byte-identical to the model / form flavors' multi-field-constraint
    envelope. (The relation-error-keys-to-`categoryId` reverse-map proof is the
    hidden-category relation-decode test below, where DRF DOES key to the field.)
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    models.Item.objects.filter(
        pk=models.Item.objects.order_by("pk")[0].pk,
    ).update(description="", is_private=False, attachment="", name="SerDup", category=category)
    client = _login_with_perm("view_item_1", "add_item")

    data = _graphql_data(
        _CREATE_ITEM_VIA_SERIALIZER,
        client=client,
        variables={
            "d": {"name": "SerDup", "categoryId": _global_id("products.category", category.pk)},
        },
    )
    result = json_at(data, "createItemViaSerializer")
    assert json_at(result, "node") is None
    fields = {json_at(err, "field") for err in json_list(result, "errors")}
    assert fields == {"__all__"}, json_at(result, "errors")


@pytest.mark.django_db(transaction=True)
def test_update_item_via_serializer_partial_update_preserves_other_fields() -> None:
    """A `name`-only `updateItemViaSerializer` preserves `description` / `category` via `partial=True`."""
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    item = models.Item.objects.order_by("pk")[0]
    models.Item.objects.filter(pk=item.pk).update(
        description="keep this",
        is_private=False,
        attachment="",
        name="SerPreserveBefore",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "change_item")

    data = _graphql_data(
        _UPDATE_ITEM_VIA_SERIALIZER,
        client=client,
        variables={"id": _global_id("products.item", item.pk), "d": {"name": "SerPreserveAfter"}},
    )
    result = json_at(data, "updateItemViaSerializer")
    assert json_at(result, "errors") == []
    item.refresh_from_db()
    assert item.name == "SerPreserveAfter"
    assert item.description == "keep this"
    assert item.category_id == category.pk


@pytest.mark.django_db(transaction=True)
def test_update_item_via_serializer_partial_unique_together_fires_on_name_only_change() -> None:
    """Changing only `name` to a value already taken under the unchanged `category` -> `"__all__"`.

    DRF's `UniqueTogetherValidator` backfills the unchanged `category` from
    `serializer.instance` under `partial=True`, so a one-field `name` change that
    collides surfaces under `"__all__"` (the partial-update unique-together fire,
    tied to the verified DRF floor >=3.17.0).
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    models.Item.objects.filter(
        pk=models.Item.objects.order_by("pk")[0].pk,
    ).update(
        description="",
        is_private=False,
        attachment="",
        name="SerTakenName",
        category=category,
    )
    item = models.Item.objects.order_by("pk")[1]
    models.Item.objects.filter(pk=item.pk).update(
        description="",
        is_private=False,
        attachment="",
        name="SerOriginal",
        category=category,
    )
    item.refresh_from_db()
    client = _login_with_perm("staff_1", "change_item")

    data = _graphql_data(
        _UPDATE_ITEM_VIA_SERIALIZER,
        client=client,
        variables={"id": _global_id("products.item", item.pk), "d": {"name": "SerTakenName"}},
    )
    result = json_at(data, "updateItemViaSerializer")
    assert json_at(result, "node") is None
    # DRF backfills the unchanged `category` from `serializer.instance` under
    # `partial=True` and surfaces the unique-together violation under `"__all__"`.
    fields = {json_at(err, "field") for err in json_list(result, "errors")}
    assert fields == {"__all__"}, json_at(result, "errors")
    item.refresh_from_db()
    assert item.name == "SerOriginal"  # unchanged - the write rolled back


@pytest.mark.django_db(transaction=True)
def test_update_item_via_serializer_visibility_scoped_hidden_row_is_not_found() -> None:
    """A caller who cannot see a private `Item` gets not-found (`FieldError(field="id")`)."""
    create_users(1)
    chain = seed_cascade_split()
    private_gid = _global_id("products.item", chain["item_under_private"].pk)
    public_gid = _global_id("products.item", chain["item_under_public"].pk)
    client = _login_with_perm("view_item_1", "change_item")

    # The hidden (private-category) row is not located through CategoryType /
    # ItemType.get_queryset -> not-found, indistinguishable from missing.
    data = _graphql_data(
        _UPDATE_ITEM_VIA_SERIALIZER,
        client=client,
        variables={"id": private_gid, "d": {"name": "SerHiddenAttempt"}},
    )
    result = json_at(data, "updateItemViaSerializer")
    assert json_at(result, "node") is None
    assert json_at(result, "errors") == [{"field": "id", "messages": ["No matching row found."]}]

    # A visible (public) row updates normally for the same caller.
    response = _post_graphql(
        _UPDATE_ITEM_VIA_SERIALIZER,
        client=client,
        variables={"id": public_gid, "d": {"name": "SerVisibleUpdated"}},
    )
    payload = response_json(response)
    assert json_at(payload, "data", "updateItemViaSerializer", "errors") == []


@pytest.mark.django_db(transaction=True)
def test_create_item_via_serializer_anonymous_is_denied_top_level_error_no_write() -> None:
    """An anonymous caller is denied with a top-level `GraphQLError`, no row written."""
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")

    payload = _graphql_payload(
        _CREATE_ITEM_VIA_SERIALIZER,
        variables={
            "d": {
                "name": "SerAnonWidget",
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    assert payload.get("errors"), payload
    # The denial RAISES on the non-null payload field, so GraphQL nulls the whole
    # `data` - the authorization-failure surface, not a present-payload FieldError.
    assert json_at(payload, "data") is None
    assert "Not authorized" in json_str(payload, "errors", 0, "message")
    assert not models.Item.objects.filter(name="SerAnonWidget").exists()


@pytest.mark.django_db(transaction=True)
def test_create_item_via_serializer_missing_model_perm_is_denied_no_write() -> None:
    """A logged-in caller missing `add_item` is denied; a permitted caller succeeds."""
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")

    # `view_item_1` holds only `view_item`, not `add_item`.
    denied_client = Client()
    denied_client.force_login(User.objects.get(username="view_item_1"))
    response = _post_graphql(
        _CREATE_ITEM_VIA_SERIALIZER,
        client=denied_client,
        variables={
            "d": {
                "name": "SerNoPermWidget",
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    payload = response_json(response)
    assert payload.get("errors"), payload
    assert json_at(payload, "data") is None
    assert not models.Item.objects.filter(name="SerNoPermWidget").exists()

    # A permitted caller succeeds (the codename path).
    permitted = _login_with_perm("view_item_1", "add_item")
    response = _post_graphql(
        _CREATE_ITEM_VIA_SERIALIZER,
        client=permitted,
        variables={
            "d": {
                "name": "SerPermittedWidget",
                "categoryId": _global_id("products.category", category.pk),
            },
        },
    )
    payload = response_json(response)
    assert json_at(payload, "data", "createItemViaSerializer", "errors") == []


@pytest.mark.django_db(transaction=True)
def test_create_item_via_serializer_hidden_category_id_is_field_keyed_relation_error() -> None:
    """A permitted writer submitting a HIDDEN `Category` GlobalID -> `FieldError(field="categoryId")`."""
    create_users(1)
    chain = seed_cascade_split()
    client = _login_with_perm("view_item_1", "add_item")

    # The private category is hidden to `view_item_1` through CategoryType.get_queryset.
    data = _graphql_data(
        _CREATE_ITEM_VIA_SERIALIZER,
        client=client,
        variables={
            "d": {
                "name": "SerHiddenCatWidget",
                "categoryId": _global_id("products.category", chain["private_cat"].pk),
            },
        },
    )
    result = json_at(data, "createItemViaSerializer")
    assert json_at(result, "node") is None
    assert json_at(result, "errors") == [
        {"field": "categoryId", "messages": ["Invalid id for relation 'categoryId'."]},
    ]
    assert not models.Item.objects.filter(name="SerHiddenCatWidget").exists()

    # The public category resolves and writes for the same caller.
    response = _post_graphql(
        _CREATE_ITEM_VIA_SERIALIZER,
        client=client,
        variables={
            "d": {
                "name": "SerVisibleCatWidget",
                "categoryId": _global_id("products.category", chain["public_cat"].pk),
            },
        },
    )
    payload = response_json(response)
    assert json_at(payload, "data", "createItemViaSerializer", "errors") == []


@pytest.mark.django_db(transaction=True)
def test_create_item_via_serializer_authorize_before_decode_unpermitted_gets_auth_denial() -> None:
    """An UNpermitted writer submitting the hidden `categoryId` gets the AUTH denial, NOT the relation error.

    The security-ordering proof: authorize runs BEFORE the relation decode, so an
    unauthorized caller submitting a hidden `Category` GlobalID cannot probe its
    visibility - they get the top-level authorization `GraphQLError` (no in-band
    relation `FieldError`). Contrast the permitted-caller case above, which DOES
    see the relation `FieldError`.
    """
    create_users(1)
    chain = seed_cascade_split()

    # `view_item_1` is logged in but lacks `add_item` (no write authorization).
    denied_client = Client()
    denied_client.force_login(User.objects.get(username="view_item_1"))
    payload = _graphql_payload(
        _CREATE_ITEM_VIA_SERIALIZER,
        client=denied_client,
        variables={
            "d": {
                "name": "SerOrderingWidget",
                "categoryId": _global_id("products.category", chain["private_cat"].pk),
            },
        },
    )
    # The AUTH denial (top-level, nulling the whole `data`), NOT the in-band
    # relation FieldError - the security-ordering proof.
    assert payload.get("errors"), payload
    assert json_at(payload, "data") is None
    assert "Not authorized" in json_str(payload, "errors", 0, "message")


@pytest.mark.django_db(transaction=True)
def test_create_item_via_serializer_multipart_upload_to_attachment(tmp_path: Path) -> None:
    """A real multipart `/graphql/` request routes an `Upload` into the serializer's `data`.

    Mirrors `test_create_item_with_file_via_form_multipart_upload_over_http`'s
    transport (the `MediaSpecimen`/`operations`/`map`/`SimpleUploadedFile`
    precedent), but for the serializer flavor: the `Upload` lands in the
    serializer's `data` (NOT a `files=` split), and the row is created with the
    attachment.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")

    user = User.objects.get(username="view_item_1")
    user.user_permissions.add(
        Permission.objects.get(codename="add_item", content_type__app_label="products"),
    )
    user = User.objects.get(username=user.username)  # drop the stale perm cache

    mutation = (
        "mutation($d: ItemSerializerInput!) { createItemViaSerializer(data: $d) { "
        "node { name } errors { field messages } } }"
    )
    operations = {
        "query": mutation,
        "variables": {
            "d": {
                "name": "SerUploadedWidget",
                "categoryId": _global_id("products.category", category.pk),
                "attachment": None,
            },
        },
    }
    file_map = {"0": ["variables.d.attachment"]}

    with override_settings(MEDIA_ROOT=str(tmp_path)):
        client = Client()
        client.force_login(user)
        # raw-envelope exemption: the hand-built GraphQL-multipart {operations, map,
        # "0"} envelope with an arbitrary file label - the wire shape TestClient's
        # path-keyed files= builder never emits. The files= upload path is covered
        # live in test_uploads_api.py; keeping this raw pins the arbitrary-label envelope.
        response = client.post(
            "/graphql/",
            data={
                "operations": json.dumps(operations),
                "map": json.dumps(file_map),
                "0": SimpleUploadedFile(
                    "serdoc.txt",
                    b"serializer upload bytes",
                    content_type="text/plain",
                ),
            },
        )
        assert response.status_code == 200
        body = response_json(response)
        assert "errors" not in body, body
        result = json_at(body, "data", "createItemViaSerializer")
        assert json_at(result, "errors") == []
        assert json_at(result, "node") == {"name": "SerUploadedWidget"}

        created = models.Item.objects.get(name="SerUploadedWidget")
        assert created.attachment.name is not None
        assert created.attachment.name.endswith("serdoc.txt")
        with created.attachment.open("rb") as handle:
            assert _read_all(handle) == b"serializer upload bytes"


@pytest.mark.django_db(transaction=True)
def test_serializer_mutation_response_keeps_relation_with_bounded_query_count() -> None:
    """Serializer flavor of `spec-035` Decision 4: the re-fetch keeps the relation, no `.only()`.

    A `createItemViaSerializer` selecting `node { name category { name } }` is
    wrapped in `CaptureQueriesContext`. The post-write re-fetch is one
    optimizer-planned `products_item` queryset keeping `select_related` /
    `prefetch_related` for `category`, so the relation renders with no N+1 and no
    deferred-field lazy refetch. The absolute count is DERIVED from a real run
    (BUILD.md forbids guessing); the serializer count differs from the model flavor
    (no `full_clean` - DRF's `is_valid()` runs the unique validator instead), so it
    is derived + annotated below.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("view_item_1", "add_item")

    with CaptureQueriesContext(connection) as captured:
        data = _graphql_data(
            _CREATE_ITEM_VIA_SERIALIZER,
            client=client,
            variables={
                "d": {
                    "name": "SerG2Widget",
                    "categoryId": _global_id("products.category", category.pk),
                },
            },
        )
    result = json_at(data, "createItemViaSerializer")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {"name": "SerG2Widget", "category": {"name": category.name}}

    # The statements, DERIVED from a real run (BUILD.md forbids guessing them; each is
    # pinned under its table or transaction verb;
    # the serializer flavor differs from the model flavor by composition - no
    # `full_clean`, instead DRF's `is_valid()` runs the FK re-fetch + the unique
    # validator - plus the serializer save's savepoint). Per-query breakdown:
    #   BEGIN + COMMIT                                       = 2 (the DjangoSchema
    #                                                            completion-spanning
    #                                                            transaction - mutation atomicity)
    #   SAVEPOINT + RELEASE                                  = 2 (the pipeline's inner
    #                                                            atomic, nested)
    #   session + auth_user + user_perms + group_perms       = 4 (authorized-caller
    #                                                            machinery)
    #   relation-id visibility decode: products_category     = 1 (the resolver
    #                                                            resolves categoryId
    #                                                            through CategoryType.
    #                                                            get_queryset before write)
    #   is_valid(): PrimaryKeyRelatedField FK re-fetch       = 1 (products_category -
    #                                                            DRF validates the pk)
    #   is_valid(): UniqueTogetherValidator                  = 1 (SELECT 1 EXISTS on
    #                                                            products_item)
    #   save SAVEPOINT + RELEASE                             = 2 (the
    #                                                            savepoint around
    #                                                            serializer save,
    #                                                            rolled back before a
    #                                                            failure converts to
    #                                                            the FieldError envelope)
    #   INSERT products_item                                 = 1
    #   post-write re-fetch: products_item                   = 1 (optimizer-planned)
    #   the `category` relation: products_category           = 1 (select_related /
    #                                                            prefetch; no N+1, no
    #                                                            lazy refetch)
    # plus, where rows lock, the decode's post-lock re-read of products_category.
    sql = captured_sql(captured)
    assert statement_counts(sql) == {
        "BEGIN": 1,
        "SAVEPOINT": 2,
        "RELEASE": 2,
        "COMMIT": 1,
        "django_session": 1,
        "auth_user": 1,
        "auth_permission": 2,
        "products_item": 3,
        "products_category": 3 + post_lock_rereads(1),
    }, sql
    # The load-bearing property (NOT a column-exact snapshot - that is the package
    # mirror's job): the re-fetch reads the item once (the `SELECT 1` EXISTS is the
    # unique validator, not a row read) and the relation through select_related /
    # prefetch. A deferred-field lazy refetch or an N+1 would add EXTRA products
    # SELECTs.
    item_selects = [
        s for s in sql if "products_item" in s.lower() and s.strip().upper().startswith("SELECT")
    ]
    category_selects = [
        s
        for s in sql
        if "products_category" in s.lower() and s.strip().upper().startswith("SELECT")
    ]
    # ONE real products_item SELECT (the `SELECT 1` unique EXISTS excluded): the
    # optimizer-planned re-fetch; no deferred-field lazy refetch fires.
    assert len([s for s in item_selects if "select 1" not in s.lower()]) == 1, sql
    # THREE real category SELECTs: the relation-id visibility decode, DRF's FK
    # validation re-fetch in is_valid(), and the post-write re-fetch relation -
    # none an N+1 / lazy refetch - plus the decode's post-lock re-read where rows lock.
    category_reads = [s for s in category_selects if "select 1" not in s.lower()]
    assert len(category_reads) == 3 + post_lock_rereads(1), sql
    # The post-write re-fetch is the one real `products_item` SELECT.
    refetch_select = [s for s in item_selects if "select 1" not in s.lower()][-1]
    # No `.only(...)` projection (a mutation plan introduces none): the operation
    # selects `node { name category { name } }`, so a deferred-column projection would
    # name at most id / name / category_id. The re-fetch names every column OUTSIDE
    # that set, which is what proves the row reads back whole - and it reads the
    # already-captured SQL rather than issuing a fresh query. The plan-object half of
    # this contract lives at
    # `tests/rest_framework/test_resolvers.py::test_serializer_refetch_introduces_no_projection`.
    undeferred = (
        "description",
        "attachment",
        "is_private",
        "created_date",
        "updated_date",
    )
    assert all(f'"products_item"."{column}"' in refetch_select for column in undeferred), (
        refetch_select
    )


# ---------------------------------------------------------------------------
# Renamed-field reverse map (spec-039 Decision-13): a renamed scalar +
# a renamed relation, errors keyed to the GraphQL WIRE name through the envelope.
# ---------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_create_item_via_renamed_serializer_happy_path() -> None:
    """A renamed scalar (`displayName`->`name`) + relation (`categoryPk`->`category`) write through.

    Proves the generated input exposes the RENAMED wire names and the source-renamed
    fields write through to the backing columns: `displayName` -> `name`, `categoryPk`
    -> `category`.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("view_item_1", "add_item")

    data = _graphql_data(
        _CREATE_ITEM_VIA_RENAMED_SERIALIZER,
        client=client,
        variables={
            "d": {
                "displayName": "RenamedWidget",
                "categoryPk": _global_id("products.category", category.pk),
            },
        },
    )
    result = json_at(data, "createItemViaRenamedSerializer")
    assert json_at(result, "errors") == []
    assert json_at(result, "node") == {
        "name": "RenamedWidget",
        "category": {"name": category.name},
    }
    assert models.Item.objects.filter(name="RenamedWidget", category=category).exists()


@pytest.mark.django_db(transaction=True)
def test_renamed_serializer_relation_error_keys_to_graphql_wire_name() -> None:
    """A wrong-type id on the RENAMED `categoryPk` -> `FieldError` keyed to `categoryPk`.

    `categoryPk` (serializer field `category_pk`, source `category`) is fed a wrong-type
    `Item` GlobalID. The relation decode type-checks against the target `Category` and
    returns a `FieldError` keyed to the GraphQL WIRE name `categoryPk` - NOT the
    serializer field `category_pk` nor the model column `category`. `node` is null and
    no row is written.
    """
    create_users(1)
    seed_data(1)
    some_item = models.Item.objects.earliest("pk")
    wrong_gid = _global_id("products.item", some_item.pk)  # an Item gid; a Category is expected
    client = _login_with_perm("view_item_1", "add_item")
    before = models.Item.objects.count()

    data = _graphql_data(
        _CREATE_ITEM_VIA_RENAMED_SERIALIZER,
        client=client,
        variables={"d": {"displayName": "BadRelRenamed", "categoryPk": wrong_gid}},
    )
    result = json_at(data, "createItemViaRenamedSerializer")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["categoryPk"]
    assert models.Item.objects.count() == before


@pytest.mark.django_db(transaction=True)
def test_renamed_serializer_scalar_validation_error_keys_to_graphql_wire_name() -> None:
    """A `validate_display_name` rejection on the RENAMED `displayName` -> error keyed to `displayName`.

    A `validate_<field>` error DRF keys to the serializer field `display_name` must
    surface under the GraphQL WIRE name `displayName` (the recursive flattener re-keys
    the root segment through the reverse map) - NOT `display_name` nor the model column
    `name`. `node` is null and no row is written.
    """
    create_users(1)
    seed_data(1)
    category = models.Category.objects.earliest("pk")
    client = _login_with_perm("view_item_1", "add_item")

    data = _graphql_data(
        _CREATE_ITEM_VIA_RENAMED_SERIALIZER,
        client=client,
        variables={
            "d": {
                "displayName": REJECTED_RENAMED_DISPLAY_NAME,
                "categoryPk": _global_id("products.category", category.pk),
            },
        },
    )
    result = json_at(data, "createItemViaRenamedSerializer")
    assert json_at(result, "node") is None
    assert [json_at(e, "field") for e in json_list(result, "errors")] == ["displayName"]
    assert "not allowed" in json_str(result, "errors", 0, "messages", 0)
    assert not models.Item.objects.filter(name=REJECTED_RENAMED_DISPLAY_NAME).exists()


@pytest.mark.django_db
def test_category_type_items_are_both_and_properties_are_connection_only() -> None:
    """``CategoryType`` ships both relation shapes on one type over ``/graphql/``.

    ``items`` is the explicit ``relation_shapes = "both"`` opt-in (list sibling
    beside ``itemsConnection``). ``properties`` declares nothing, so the default
    ``"connection"`` shape publishes ``propertiesConnection`` and drops the raw
    list - selecting ``properties { id }`` is a validation error because the
    field is absent from the SDL, not because it is merely unbounded.
    """
    data = _graphql_data(
        '{ __type(name: "CategoryType") { fields { name } } }',
    )
    published = json_at(data, "__type")
    assert published is not None
    names = {json_at(field, "name") for field in json_list(published, "fields")}
    assert "items" in names
    assert "itemsConnection" in names
    assert "propertiesConnection" in names
    assert "properties" not in names


@pytest.mark.django_db
def test_category_properties_list_is_not_selectable_over_http() -> None:
    """The connection-only default leaves no ``properties`` field to select on the shipped endpoint."""
    payload = _graphql_payload(
        "{ allCategories(first: 1) { edges { node { properties { id } } } } }",
    )
    assert json_at(payload, "data") is None, payload
    assert any(
        "Cannot query field 'properties'" in json_str(error, "message")
        for error in json_list(payload, "errors")
    ), payload


# ===========================================================================
# An update's located row deleted after authorization -> ``conflict``
# ===========================================================================
# ``delete_after_authorization`` (``conftest.py``) deletes the located ``Item`` once the
# mutation's own authorization ran, the stand-in for a concurrent transaction committing a
# delete between the locate and the write under ``Meta.select_for_update = False`` (or a
# backend without ``FOR UPDATE``). Every flavor answers with the in-band ``conflict``
# envelope on ``id`` and rolls the transaction back, the stand-in delete with it.

_UPDATE_ITEM_INPUTS = {
    "updateItem": "ItemPartialInput",
    "updateItemViaForm": "ItemModelFormPartialInput",
    "updateItemViaSerializer": "ItemSerializerPartialInput",
}

#: The write a forced update of a deleted ``Item`` runs: the zero-row ``UPDATE`` inside its
#: own savepoint, rolled back; the absence probe; the pipeline's rollback and releases.
_FORCED_UPDATE_CONFLICT = [
    "SAVEPOINT",
    'UPDATE "products_item"',
    "ROLLBACK",
    "RELEASE",
    'SELECT "products_item"',
    "ROLLBACK",
    "RELEASE",
    "RELEASE",
]


def _item_update_mutation(mutation: str) -> type[DjangoMutation]:
    """The mutation class the rebuilt schema serves, read off its module at test time."""
    return {
        "updateItem": products_schema.UpdateItem,
        "updateItemViaForm": products_schema.UpdateItemViaForm,
        "updateItemViaSerializer": products_schema.UpdateItemViaSerializer,
    }[mutation]


def _update_item_query(mutation: str) -> str:
    return (
        f"mutation($id: ID!, $d: {_UPDATE_ITEM_INPUTS[mutation]}!) {{ "
        f"{mutation}(id: $id, data: $d) {{ node {{ name }} errors {{ field messages codes }} }} }}"
    )


def _stored_item(item_pk: int | None) -> tuple[list[tuple[str, str, int]], int]:
    """The item's stored columns and the count of its cascaded ``Entry`` rows."""
    return (
        list(
            models.Item._base_manager.filter(pk=item_pk).values_list(
                "name",
                "description",
                "category_id",
            ),
        ),
        models.Entry._base_manager.filter(item_id=item_pk).count(),
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("mutation", "writes"),
    [
        pytest.param(
            "updateItem",
            ['SELECT "products_item"', *_FORCED_UPDATE_CONFLICT],
            id="updateItem",
        ),
        pytest.param(
            "updateItemViaForm",
            [
                'SELECT "products_category"',
                'SELECT "products_category"',
                'SELECT "products_item"',
                *_FORCED_UPDATE_CONFLICT,
            ],
            id="updateItemViaForm",
        ),
        pytest.param(
            "updateItemViaSerializer",
            [
                'SELECT "products_category"',
                'SELECT "products_item"',
                "SAVEPOINT",
                'UPDATE "products_item"',
                'INSERT "products_item"',
                "RELEASE",
                "ROLLBACK",
                "RELEASE",
                "RELEASE",
            ],
            id="updateItemViaSerializer",
        ),
    ],
)
def test_update_of_an_item_deleted_after_authorization_is_conflict_over_http(
    mutation: str,
    writes: list[str],
    delete_after_authorization: DeleteAfterAuthorization,
) -> None:
    """An ``Item`` update whose located row is deleted after authorization is ``conflict``.

    The model and ``ModelForm`` flavors UPDATE inside their own savepoint and never INSERT:
    the zero-row UPDATE rolls the savepoint back and the absence probe reads the row gone.
    The serializer flavor's DRF save keeps Django's update-else-insert, so the row is
    re-INSERTed and the write witness's ``created=True`` under the authorized pk answers
    ``conflict``. Every flavor rolls the transaction back: the row and its cascaded entries
    are stored as before the request.
    """
    seed_data(1)
    create_users(1)
    item = models.Item.objects.earliest("pk")
    before = _stored_item(item.pk)
    assert before[1] > 0
    client = _login_with_perm("staff_1", "change_item")
    delete_after_authorization(
        _item_update_mutation(mutation),
        lambda: models.Item._base_manager.filter(pk=item.pk).delete(),
    )

    with CaptureQueriesContext(connection) as captured:
        response = _post_graphql(
            _update_item_query(mutation),
            client=client,
            variables={"id": _global_id("products.item", item.pk), "d": {"name": "Renamed"}},
        )

    payload = response_json(response)
    assert "errors" not in payload, payload
    assert json_at(payload, "data", mutation) == {"node": None, "errors": CONFLICT_ERRORS}
    assert (
        statement_shapes_after_last_delete(
            [query["sql"] for query in captured.captured_queries],
        )
        == writes
    )
    assert _stored_item(item.pk) == before


@pytest.mark.django_db
def test_delete_of_an_item_deleted_after_authorization_is_conflict_over_http(
    delete_after_authorization: DeleteAfterAuthorization,
) -> None:
    """An ``Item`` delete whose located row is deleted after authorization is ``conflict``.

    Django's ``delete()`` reports zero rows lost for the target model, so a success
    payload would claim a deletion that did not happen; the in-band ``conflict``
    envelope rolls the transaction back and the row and its cascaded entries are
    stored as before the request.
    """
    seed_data(1)
    create_users(1)
    item = models.Item.objects.earliest("pk")
    before = _stored_item(item.pk)
    assert before[1] > 0
    client = _login_with_perm("staff_1", "delete_item")
    delete_after_authorization(
        products_schema.DeleteItem,
        lambda: models.Item._base_manager.filter(pk=item.pk).delete(),
    )

    response = _post_graphql(
        "mutation($id: ID!) { deleteItem(id: $id) { node { name } errors { field messages codes } } }",
        client=client,
        variables={"id": _global_id("products.item", item.pk)},
    )

    payload = response_json(response)
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "deleteItem") == {"node": None, "errors": CONFLICT_ERRORS}
    assert _stored_item(item.pk) == before


# A step failure on a located row is checked against the row before it is answered: the
# ``Category`` delete below cascades to the ``Item`` being updated, so an error from the
# decode or validation that ran after it (the form re-reading the omitted category's stored
# key, the relation lookup of the named category, DRF's ``UniqueTogetherValidator`` reading
# the vanished row's category) describes a row that no longer exists, and every flavor
# answers ``conflict`` instead. The model flavor never field-validates an omitted category,
# so its omitting update reaches the write, whose zero-row ``UPDATE`` answers ``conflict``.
# A category deleted while the item survives keeps its own answer.

#: Every ``Item`` update mutation -> its partial input type.
_ITEM_UPDATE_RACE_INPUTS = {
    **_UPDATE_ITEM_INPUTS,
    "updateItemWithFileViaForm": "ItemFileModelFormPartialInput",
}


def _item_race_mutation(mutation: str) -> type[DjangoMutation]:
    """The ``Item`` update class the rebuilt schema serves, read off its module at test time."""
    return {
        "updateItem": products_schema.UpdateItem,
        "updateItemViaForm": products_schema.UpdateItemViaForm,
        "updateItemViaSerializer": products_schema.UpdateItemViaSerializer,
        "updateItemWithFileViaForm": products_schema.UpdateItemWithFileViaForm,
    }[mutation]


def _item_race_categories() -> tuple[models.Item, models.Category, models.Category]:
    """The earliest seeded item, its category, and another seeded category."""
    item = models.Item.objects.earliest("pk")
    other = models.Category.objects.exclude(pk=item.category_id).earliest("pk")
    return item, item.category, other


def _item_race_input(shape: str, category: models.Category, other: models.Category) -> JSONObject:
    """A rename omitting ``categoryId``, naming the item's own category, or naming ``other``."""
    named = {"names": category, "names-other": other}.get(shape)
    if named is None:
        return {"name": "Renamed"}
    return {"name": "Renamed", "categoryId": _global_id("products.category", named.pk)}


def _post_item_race(
    mutation: str,
    item: models.Item,
    data: JSONObject,
) -> tuple[JSONObject, list[str]]:
    """Post one ``Item`` update as a ``change_item`` user; answer its payload + captured SQL."""
    client = _login_with_perm("staff_1", "change_item")
    query = (
        f"mutation($id: ID!, $d: {_ITEM_UPDATE_RACE_INPUTS[mutation]}!) {{ "
        f"{mutation}(id: $id, data: $d) {{ node {{ name }} errors {{ field messages codes }} }} }}"
    )
    with CaptureQueriesContext(connection) as captured:
        response = _post_graphql(
            query,
            client=client,
            variables={"id": _global_id("products.item", item.pk), "d": data},
        )
    payload = response_json(response)
    assert "errors" not in payload, payload
    return (
        json_object(payload, "data", mutation),
        [query["sql"] for query in captured.captured_queries],
    )


#: The pipeline's tail after a step failure: its rollback and releases.
_ITEM_REFUSED_TAIL = ["ROLLBACK", "RELEASE", "RELEASE"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("mutation", "shape", "category_reads"),
    [
        pytest.param("updateItem", "names", 1, id="updateItem-names"),
        pytest.param("updateItemViaForm", "omit", 1, id="updateItemViaForm-omit"),
        pytest.param("updateItemViaForm", "names", 1, id="updateItemViaForm-names"),
        pytest.param("updateItemWithFileViaForm", "omit", 1, id="updateItemWithFileViaForm-omit"),
        pytest.param(
            "updateItemWithFileViaForm",
            "names",
            1,
            id="updateItemWithFileViaForm-names",
        ),
        pytest.param("updateItemViaSerializer", "omit", 1, id="updateItemViaSerializer-omit"),
        pytest.param("updateItemViaSerializer", "names", 1, id="updateItemViaSerializer-names"),
        pytest.param(
            "updateItemViaSerializer",
            "names-other",
            # The named other category still exists: its decode adds a post-lock re-read.
            3 + post_lock_rereads(1),
            id="updateItemViaSerializer-names-other",
        ),
    ],
)
def test_item_update_whose_category_delete_cascaded_to_the_row_is_conflict_over_http(
    mutation: str,
    shape: str,
    category_reads: int,
    delete_after_authorization: DeleteAfterAuthorization,
) -> None:
    """An ``Item`` update whose row a category delete cascaded away is ``conflict``.

    The stand-in deletes the item's category after authorization, and the ``CASCADE`` takes
    the item with it. Every flavor's decode or validation then fails on a category it reads
    (the omitted stored key, the named category, or, for the serializer, DRF's
    ``UniqueTogetherValidator`` reading the row's category: a ``DoesNotExist``). The
    pipeline probes the located row, finds it gone, and answers ``conflict`` on ``id``
    instead of the field error or the masked exception. The transaction rolls back: the
    item, its entries and its category are stored as before.
    """
    seed_data(1)
    create_users(1)
    item, category, other = _item_race_categories()
    before = (_stored_item(item.pk), models.Category.objects.filter(pk=category.pk).count())
    delete_after_authorization(
        _item_race_mutation(mutation),
        lambda: models.Category._base_manager.filter(pk=category.pk).delete(),
    )

    result, sql = _post_item_race(mutation, item, _item_race_input(shape, category, other))

    assert result == {"node": None, "errors": CONFLICT_ERRORS}
    assert statement_shapes_after_last_delete(sql) == [
        *['SELECT "products_category"'] * category_reads,
        'SELECT "products_item"',
        *_ITEM_REFUSED_TAIL,
    ]
    assert select_tables_after_last_delete(sql) == [
        *['"products_category"'] * category_reads,
        '"products_item"',
    ]
    assert (_stored_item(item.pk), models.Category.objects.filter(pk=category.pk).count()) == (
        before
    )


@pytest.mark.django_db
def test_item_update_leaving_out_a_category_whose_delete_cascaded_to_the_row_is_conflict_over_http(
    delete_after_authorization: DeleteAfterAuthorization,
) -> None:
    """A model-flavor update leaving out ``category`` reaches the write and answers ``conflict``.

    The stand-in deletes the item's category after authorization, and the ``CASCADE`` takes
    the item with it. The input leaves ``category`` out, so ``clean_fields`` never looks the
    deleted category up; ``unique_item_per_category``, which the provided ``name`` joins,
    runs against the loaded row (the first ``products_item`` read), the ``UPDATE`` finds no
    row, and the probe (the last read) answers ``conflict`` on ``id``. The transaction rolls
    back: the item, its entries and its category are stored as before.
    """
    seed_data(1)
    create_users(1)
    item, category, other = _item_race_categories()
    before = (_stored_item(item.pk), models.Category.objects.filter(pk=category.pk).count())
    delete_after_authorization(
        _item_race_mutation("updateItem"),
        lambda: models.Category._base_manager.filter(pk=category.pk).delete(),
    )

    result, sql = _post_item_race("updateItem", item, _item_race_input("omit", category, other))

    assert result == {"node": None, "errors": CONFLICT_ERRORS}
    assert statement_shapes_after_last_delete(sql) == [
        'SELECT "products_item"',
        "SAVEPOINT",
        'UPDATE "products_item"',
        "ROLLBACK",
        "RELEASE",
        'SELECT "products_item"',
        *_ITEM_REFUSED_TAIL,
    ]
    assert select_tables_after_last_delete(sql) == ['"products_item"', '"products_item"']
    assert (_stored_item(item.pk), models.Category.objects.filter(pk=category.pk).count()) == (
        before
    )


@pytest.mark.django_db
@pytest.mark.parametrize("mutation", sorted(_ITEM_UPDATE_RACE_INPUTS))
def test_item_update_naming_a_category_deleted_after_authorization_keeps_invalid_over_http(
    mutation: str,
    delete_after_authorization: DeleteAfterAuthorization,
) -> None:
    """A named category deleted while the item survives keeps the relation's ``invalid``.

    The stand-in deletes only the category the input names, not the item's own: the
    relation lookup refuses the id, the probe finds the located row still present, and the
    field error stands, a true answer about the input. Nothing is written.
    """
    seed_data(1)
    create_users(1)
    item, category, other = _item_race_categories()
    before = _stored_item(item.pk)
    delete_after_authorization(
        _item_race_mutation(mutation),
        lambda: models.Category._base_manager.filter(pk=other.pk).delete(),
    )

    result, sql = _post_item_race(mutation, item, _item_race_input("names-other", category, other))

    assert result == {
        "node": None,
        "errors": [
            {
                "field": "categoryId",
                "messages": ["Invalid id for relation 'categoryId'."],
                "codes": ["invalid"],
            },
        ],
    }
    assert statement_shapes_after_last_delete(sql) == [
        'SELECT "products_category"',
        'SELECT "products_item"',
        *_ITEM_REFUSED_TAIL,
    ]
    assert select_tables_after_last_delete(sql) == ['"products_category"', '"products_item"']
    assert _stored_item(item.pk) == before


@pytest.mark.django_db
@pytest.mark.parametrize("mutation", sorted(_UPDATE_ITEM_INPUTS))
def test_item_update_saves_without_update_fields_over_http(mutation: str) -> None:
    """A single-table ``Item`` update saves with ``update_fields=None`` in every flavor.

    Only a multi-table row names its columns in ``update_fields``; an ``Item``'s
    ``pre_save`` receiver sees exactly a plain save of an existing row, and the request
    runs one ``UPDATE`` of the item's table and no ``INSERT``.
    """
    seed_data(1)
    create_users(1)
    item = models.Item.objects.earliest("pk")
    client = _login_with_perm("staff_1", "change_item")
    seen: list[object] = []

    def _record(sender: object, **kwargs: object) -> None:
        del sender
        seen.append(kwargs["update_fields"])

    pre_save.connect(_record, sender=models.Item, weak=False)
    try:
        with CaptureQueriesContext(connection) as captured:
            response = _post_graphql(
                _update_item_query(mutation),
                client=client,
                variables={"id": _global_id("products.item", item.pk), "d": {"name": "Renamed"}},
            )
    finally:
        _ = pre_save.disconnect(_record, sender=models.Item)

    payload = response_json(response)
    assert "errors" not in payload, payload
    assert json_at(payload, "data", mutation) == {"node": {"name": "Renamed"}, "errors": []}
    assert seen == [None]
    shapes = statement_shapes([query["sql"] for query in captured.captured_queries])
    assert [shape for shape in shapes if shape.startswith(("UPDATE", "INSERT"))] == [
        'UPDATE "products_item"',
    ]


def _select_tables(sqls: list[str]) -> list[str]:
    """The quoted table each ``SELECT`` in ``sqls`` reads first, in statement order."""
    return [sql.split(" FROM ", 1)[1].split()[0] for sql in sqls if sql.startswith("SELECT")]


@contextlib.contextmanager
def _item_save_reads_a_missing_category() -> Generator[None, None, None]:
    """Make every ``Item`` save inside the block look up a category no row carries.

    The ``pre_save`` receiver's ``Category.objects.get`` raises ``Category.DoesNotExist``
    from inside the write, the trusted-code ``DoesNotExist`` a lookup in a receiver,
    ``save()`` override or ``clean()`` raises.
    """

    def _lookup(**_kwargs: object) -> None:
        _ = models.Category.objects.get(name="no category carries this name")

    pre_save.connect(_lookup, sender=models.Item, weak=False, dispatch_uid="missing-category")
    try:
        yield
    finally:
        _ = pre_save.disconnect(sender=models.Item, dispatch_uid="missing-category")


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("operation", "probe"),
    [("create", []), ("update", ['"products_item"'])],
    ids=["create", "update"],
)
def test_does_not_exist_from_the_write_propagates_while_the_row_is_present_over_http(
    operation: str,
    probe: list[str],
) -> None:
    """A ``DoesNotExist`` escaping the write propagates unless the located row is gone.

    The ``pre_save`` receiver's lookup raises ``Category.DoesNotExist`` inside the write.
    An update probes its located row after the exception (the last read), finds it present
    and re-raises: the error is about the trusted code, not a vanished row, and it reaches
    the GraphQL boundary as itself, never the ``conflict`` envelope. A create has no
    located row and re-raises without a probe. Nothing is written either way.
    """
    create_users(1)
    seed_data(1)
    item = models.Item.objects.earliest("pk")
    before = _stored_item(item.pk)
    if operation == "create":
        client = _login_with_perm("staff_1", "add_item")
        document, root = _CREATE_ITEM, "createItem"
        variables: JSONObject = {
            "d": {"name": "New", "categoryId": _global_id("products.category", item.category_id)},
        }
    else:
        client = _login_with_perm("staff_1", "change_item")
        document, root = _UPDATE_ITEM, "updateItem"
        variables = {"id": _global_id("products.item", item.pk), "d": {"name": "Renamed"}}

    with (
        override_settings(**_ERROR_POLICY_PASS_THROUGH),
        _item_save_reads_a_missing_category(),
        CaptureQueriesContext(connection) as captured,
    ):
        response = _post_graphql(document, client=client, variables=variables)

    payload = response_json(response)
    assert payload["data"] is None, payload
    assert [
        (json_at(error, "message"), json_at(error, "path"))
        for error in json_list(payload, "errors")
    ] == [("Category matching query does not exist.", [root])], payload
    tables = _select_tables([query["sql"] for query in captured.captured_queries])
    # The receiver's lookup is the last category read; only the update's probe follows it.
    lookup = max(index for index, table in enumerate(tables) if table == '"products_category"')
    assert tables[lookup + 1 :] == probe
    assert _stored_item(item.pk) == before
    assert not models.Item.objects.filter(name="New").exists()


@pytest.mark.django_db
def test_update_whose_saved_row_vanishes_before_the_refetch_is_conflict_over_http() -> None:
    """A write whose post-write re-fetch finds no row answers ``conflict`` and rolls back.

    A ``post_save`` receiver deletes the row the update just saved, so the optimizer's
    re-fetch by pk finds nothing: the payload is the in-band ``conflict`` envelope on
    ``id``, and the transaction rolls back, the rename and the receiver's delete with it.
    """
    create_users(1)
    seed_data(1)
    item = models.Item.objects.earliest("pk")
    before = _stored_item(item.pk)
    assert before[1] > 0
    client = _login_with_perm("staff_1", "change_item")

    def _delete_saved(instance: models.Item, **_kwargs: object) -> None:
        _ = models.Item._base_manager.filter(pk=instance.pk).delete()

    post_save.connect(_delete_saved, sender=models.Item, weak=False, dispatch_uid="refetch-gone")
    try:
        response = _post_graphql(
            _update_item_query("updateItem"),
            client=client,
            variables={"id": _global_id("products.item", item.pk), "d": {"name": "Renamed"}},
        )
    finally:
        _ = post_save.disconnect(sender=models.Item, dispatch_uid="refetch-gone")

    payload = response_json(response)
    assert "errors" not in payload, payload
    assert json_at(payload, "data", "updateItem") == {"node": None, "errors": CONFLICT_ERRORS}
    assert _stored_item(item.pk) == before


@pytest.mark.django_db
def test_soft_delete_override_returning_none_deletes_through_the_mutation_over_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``deleteItem`` over a soft-delete ``delete()`` returning ``None`` succeeds.

    The override flags the row private and saves it instead of deleting it, the shape a
    soft-delete mixin takes. It reports no count, so the delete answers no ``conflict``:
    the payload carries the pre-delete snapshot with empty ``errors`` and no top-level
    error, and the flag is committed while the row stays.
    """
    create_users(1)
    seed_data(1)
    item = models.Item.objects.filter(is_private=False).earliest("pk")
    client = _login_with_perm("staff_1", "delete_item")

    def _soft_delete(self: models.Item, using: str | None = None, **_kwargs: object) -> None:
        self.is_private = True
        self.save(using=using)

    monkeypatch.setattr(models.Item, "delete", _soft_delete)
    response = _post_graphql(
        "mutation($id: ID!) { deleteItem(id: $id) { node { name } errors { field codes } } }",
        client=client,
        variables={"id": _global_id("products.item", item.pk)},
    )

    payload = response_json(response)
    assert payload == {"data": {"deleteItem": {"node": {"name": item.name}, "errors": []}}}
    assert list(
        models.Item._base_manager.filter(pk=item.pk).values_list("is_private", flat=True),
    ) == [
        True,
    ]


@pytest.mark.django_db
def test_soft_delete_of_an_item_deleted_after_authorization_is_conflict_over_http(
    monkeypatch: pytest.MonkeyPatch,
    delete_after_authorization: DeleteAfterAuthorization,
) -> None:
    """A soft-delete ``deleteItem`` whose row is deleted after authorization is ``conflict``.

    The ``delete()`` override reports no count, so only the snapshot re-fetch can tell
    the located row is gone (``django_strawberry_framework/mutations/resolvers.py::
    _delete_write_step``): the payload carries the ``conflict`` envelope with a null
    ``node``, the override never runs (its ``save()`` would re-``INSERT`` the vanished
    row), and the transaction rolls back with the row and its cascaded entries stored
    as before. ``test_soft_delete_override_returning_none_deletes_through_the_mutation_over_http``
    is the present-row control, answered as a success.
    """
    create_users(1)
    seed_data(1)
    item = models.Item.objects.earliest("pk")
    before = _stored_item(item.pk)
    assert before[1] > 0
    client = _login_with_perm("staff_1", "delete_item")
    soft_deleted: list[int | None] = []

    def _soft_delete(self: models.Item, using: str | None = None, **_kwargs: object) -> None:
        soft_deleted.append(self.pk)
        self.is_private = True
        self.save(using=using)

    monkeypatch.setattr(models.Item, "delete", _soft_delete)
    delete_after_authorization(
        products_schema.DeleteItem,
        lambda: models.Item._base_manager.filter(pk=item.pk).delete(),
    )

    response = _post_graphql(
        "mutation($id: ID!) { deleteItem(id: $id) { node { name } errors { field messages codes } } }",
        client=client,
        variables={"id": _global_id("products.item", item.pk)},
    )

    payload = response_json(response)
    assert payload == {"data": {"deleteItem": {"node": None, "errors": CONFLICT_ERRORS}}}
    assert soft_deleted == []
    assert _stored_item(item.pk) == before


@pytest.mark.django_db
def test_visibility_hook_switching_aliases_fails_closed_over_http(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ``ItemType.get_queryset`` re-routing to another alias is a loud refusal, not a write.

    The write pipeline pins its locate to the write alias, so a visibility hook that calls
    ``.using(...)`` on another alias fails the locate closed
    (``django_strawberry_framework/utils/querysets.py::apply_type_visibility_sync``): a
    top-level ``ConfigurationError`` naming both aliases, and the row is not renamed.
    """
    create_users(1)
    seed_data(1)
    item = models.Item.objects.earliest("pk")
    client = _login_with_perm("staff_1", "change_item")

    def _reroute(
        _cls: type[object],
        queryset: QuerySet[models.Item],
        _info: object,
    ) -> QuerySet[models.Item]:
        return queryset.using("some_other_alias")

    monkeypatch.setattr(products_schema.ItemType, "get_queryset", classmethod(_reroute))
    with override_settings(**_ERROR_POLICY_PASS_THROUGH):
        response = _post_graphql(
            _UPDATE_ITEM,
            client=client,
            variables={"id": _global_id("products.item", item.pk), "d": {"name": "CrossAlias"}},
        )

    payload = response_json(response)
    assert payload["data"] is None, payload
    assert [json_at(error, "message") for error in json_list(payload, "errors")] == [
        (
            "ItemType.get_queryset returned a queryset routed to alias 'some_other_alias', but "
            "this resolution is pinned to alias 'default'; a visibility hook cannot re-route a "
            "pinned resolution. Remove the .using(...) call."
        ),
    ], payload
    assert models.Item.objects.get(pk=item.pk).name == item.name
