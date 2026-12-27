"""Live HTTP acceptance for the authorization barrier's disarm failure handling.

A divergent read/write router that keeps the auth machinery off the write alias
arms a database-enforced read-only barrier transaction per non-pinned auth
alias for the permission check, then disarms each alias as the phase ends
(`utils/write_transaction.py::authorization_phase`). On SQLite the disarm
restores the connection-level ``PRAGMA query_only`` flag the arming set, and
that flag outlives the barrier transaction on the thread-local connection.

When one alias's disarm fails (its connection is lost as the phase ends), the
remaining aliases must still be disarmed: skipping them would leave their
connections read-only, poisoning later work on the same thread. The failure
itself still fails the mutation closed, located at its field.

Two extra in-memory aliases are registered at module import so pytest-django
creates test databases for them; the router below splits the auth models the
phase resolves (`utils/permissions.py::resolve_auth_aliases`) across them,
while every other model keeps Django's default routing.

Only SQLite has a disarm that can fail: PostgreSQL's read-only mode ends with the
barrier transaction, so its disarm runs no statement. Elsewhere the test is skipped
and the aliases are not registered.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
import strawberry
from apps.products import models as product_models
from apps.products.services import seed_data
from django.db import DatabaseError, connection, connections, models
from django.test import Client
from graphql_client import SchemaMount, json_at, json_list, json_str, response_json
from strawberry import relay

from django_strawberry_framework import (
    DjangoMutation,
    DjangoMutationField,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing import TestClient
from django_strawberry_framework.utils._narrowing import call_method, list_of
from tests._idioms import AllowAll, PingQuery

if connection.vendor == "sqlite":
    for _alias in ("s3_barrier_a", "s3_barrier_b"):
        _extra = dict(connections.databases["default"])
        _extra["NAME"] = ":memory:"
        connections.databases[_alias] = _extra

_MOUNT = SchemaMount(__name__, "graphql-s3/")
urlpatterns = _MOUNT.urlpatterns

_CREATE_CATEGORY = (
    "mutation($d: CategoryInput!){ write0(data:$d){ node{ id name } errors{ field messages } } }"
)

_AUTH_READ_ALIASES = {
    "auth.user": "s3_barrier_a",
    "auth.permission": "s3_barrier_b",
    "auth.group": "s3_barrier_b",
    "contenttypes.contenttype": "s3_barrier_b",
    "sessions.session": "s3_barrier_b",
}


class _AuthSplitRouter:
    """Route the auth machinery's reads to the two barrier aliases, nothing else."""

    def db_for_read(self, model: type[models.Model], **hints: object) -> str | None:
        del hints
        return _AUTH_READ_ALIASES.get(model._meta.label_lower)

    def db_for_write(self, model: type[models.Model], **hints: object) -> str | None:
        del model, hints
        return None


def _schema() -> DjangoSchema:
    """A Category create whose permission classes arm the two-alias barrier."""
    registry.clear()
    type(
        "CategoryT",
        (DjangoType, relay.Node),
        {
            "Meta": type(
                "Meta",
                (),
                {"model": product_models.Category, "fields": ("id", "name"), "primary": True},
            ),
        },
    )
    create_category = type(
        "CreateCategory",
        (DjangoMutation,),
        {
            "Meta": type(
                "Meta",
                (),
                {
                    "model": product_models.Category,
                    "operation": "create",
                    "permission_classes": [AllowAll],
                },
            ),
        },
    )

    @strawberry.type
    class Mutation:
        write0 = DjangoMutationField(create_category)

    finalize_django_types()
    return DjangoSchema(query=PingQuery, mutation=Mutation, error_policy={"enabled": False})


def _pragma(alias: str) -> int:
    with connections[alias].cursor() as cur:
        cur.execute("PRAGMA query_only")
        row = call_method(cur, "fetchone")
        return 1 if row and bool(list_of(row)[0]) else 0


def _fail_first_disarm(execute: Callable[..., object], sql: str, *args: object) -> object:
    if sql.strip().upper().startswith("PRAGMA QUERY_ONLY = OFF"):
        raise DatabaseError("simulated disarm failure (connection lost at disarm)")
    return execute(sql, *args)


@pytest.mark.skipif(
    connection.vendor != "sqlite",
    reason="only SQLite's barrier runs a statement to disarm",
)
@pytest.mark.django_db(
    transaction=True,
    databases=["default", "s3_barrier_a", "s3_barrier_b"],
)
def test_a_failing_barrier_disarm_still_disarms_the_other_auth_alias() -> None:
    """One alias's lost disarm fails the mutation but cannot skip the other's restore."""
    seed_data(1)
    schema = _schema()
    router = _AuthSplitRouter()
    client = Client()

    # Control: with no failure injected the barrier arms and restores both aliases.
    with _MOUNT.serving(schema, DATABASE_ROUTERS=[router]):
        created = TestClient(client=client).query(
            _CREATE_CATEGORY,
            variables={"d": {"name": "s3-control-cat"}},
            url="/graphql-s3/",
        )
    assert json_at(response_json(created.response), "data", "write0", "errors") == []
    assert _pragma("s3_barrier_a") == 0
    assert _pragma("s3_barrier_b") == 0

    # Armed: the first alias the phase disarms loses its connection at disarm.
    # The phase iterates its frozenset of auth aliases, so the test derives the
    # same first alias the same way.
    order = [a for a in frozenset(_AUTH_READ_ALIASES.values()) if a != "default"]
    first, second = order[0], order[1]
    with (
        connections[first].execute_wrapper(_fail_first_disarm),
        _MOUNT.serving(schema, DATABASE_ROUTERS=[router]),
    ):
        failed = TestClient(client=client).query(
            _CREATE_CATEGORY,
            variables={"d": {"name": "s3-disarm-cat"}},
            assert_no_errors=False,
            url="/graphql-s3/",
        )

    payload = response_json(failed.response)
    assert payload["data"] is None, payload
    (error,) = json_list(payload, "errors")
    assert json_at(error, "path") == ["write0"], payload
    assert "simulated disarm failure" in json_str(error, "message"), payload
    # The second alias was disarmed despite the first one's failure...
    assert _pragma(second) == 0
    # ...and the write never committed.
    assert not product_models.Category.objects.filter(name="s3-disarm-cat").exists()
    # The simulated loss is over: restore the first alias by hand so the test
    # database teardown can flush it (its own disarm is the injected failure).
    with connections[first].cursor() as cur:
        cur.execute("PRAGMA query_only = OFF")
