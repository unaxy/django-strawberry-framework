"""Live /graphql pagination error containment and ``totalCount`` gating for connections.

Covers the exception-containment invariant for the connection surface:
malformed pagination arguments (negative ``first``/``last``, over-cap ``first``,
malformed ``after``/``before`` cursors) must surface as ``GraphQLError``
entries, never as raw ``ValueError``/``TypeError`` tracebacks. Offset and
keyset connections each pin negative ``first`` and over-cap ``first``: the
keyset slicer cannot reuse ``SliceMetadata.from_arguments``. Exercised
through the live ``/graphql/`` HTTP endpoint (``django.test.Client``) so the
full Strawberry ``ConnectionExtension`` stack is involved - the
through-schema mandate for connections.

The ``Meta.connection`` opt-in is pinned here too, read off the two shipped
shapes it produces: the products connections declare no ``connection`` key, so
``totalCount`` is not a field of their generated connection type at all, while
``GenreType.Meta.connection`` opts in and its connection both declares and
resolves one. The generated non-opted connection type's inherited SDL
description is read from the same endpoint, since that description is the only
part of the bare shape a client can observe. Sidecar argument presence follows
the node type: ``allLibraryGenresConnection`` publishes ``filter:`` and
``orderBy:``; ``allLibraryIssuesConnection`` publishes ``orderBy:`` only.

The post-``OrderSet`` seal on the connection field is pinned here as well. The
connection takes the Relay window on whatever ordering returned, so a consumer
``apply_sync`` override handing back an evaluated, materialized, projected,
wrong-model, sliced, combined, awaitable or re-routed
value would otherwise
produce a silently wrong page or foreign rows. One row per defect shape
(``materialized-list`` and ``none`` share the ``type`` branch) drives
``GenreOrder.apply_sync`` on the shipped ``allLibraryGenresConnection`` and
asserts both the exact rejection and that no ``library_genre`` read happened
that the defect should have prevented; a ``super()`` pass-through override is
the positive control that the seal accepts a healthy ``OrderSet``.

Both pipelines run that seal, so the matrix is mirrored over the async one. The
sync matrix runs on the shipped ``allLibraryGenresConnection`` through
``/graphql/``, where the synchronous executor runs
``connection.py::_pipeline_sync``. The async matrix runs on a test-local
connection field this module builds over the same shipped ``GenreType`` with an
``async def`` consumer resolver, the field shape that runs
``connection.py::_pipeline_async`` on every execution (a sync-shaped field takes
it only under the asynchronous executor); it is served over a ``/graphql-async/``
mount this module owns (``graphql_client.py``'s posts are sync-only, so those rows
drive ``AsyncTestClient`` with ``django_db(transaction=True)``). The async rows mirror
the sync matrix shape for shape - evaluated, materialized-list, none,
projection, wrong-model, sliced, combined, routing-rewritten-in-place and
malformed-deferred-filter - with one substitution the pipelines force: the
sync-only ``awaitable-in-sync`` row has two async twins, ``non-awaitable`` for
a public method that never returned an awaitable and ``residual-awaitable`` for
one that awaited to a second awaitable. Each row asserts the typed rejection, that no raw exception text
reaches the payload, and - through a sentinel the override records before it
returns - that ``apply_async`` was actually entered; the pass-through control
is the same. The residual row also reads the disposal, since the refused
awaitable must be RELEASED rather than awaited: its coroutine is closed and the
sentinel its body would have appended is absent, so no second await happened.

The same async matrix is mirrored for the FILTER arm, row for row. Both public
sidecar methods answer to one post-sidecar seal, so ``GenreFilter.apply_async``
is driven over the same ``/graphql-async/`` mount with a request carrying a
real ``filter:`` argument - the argument is what makes the pipeline invoke the
method at all - through the same defect shapes, the same sentinel, the same
disposal read and the same ``super()`` pass-through control, which asserts the
filtered page. The filter step runs before ordering, the optimizer plan and the
Relay window, so an unsealed return would reach all three.

Offset cursor decoding is pinned last, under the default (``DEBUG=False``)
error policy so each row reads the exact message a client gets. A correctly
prefixed cursor naming a negative index, and every non-minted shape (bad
base64, no colon, foreign prefix, sign, padding, a trailing newline, leading
zero, underscore, a non-ASCII decimal digit alone or after an ASCII one, a
fullwidth digit ``int()`` reads, a superscript digit ``str.isdigit`` accepts
and ``int()`` raises on, a 5000-digit string, an index of ``sys.maxsize``),
answers with ``Argument '<after|before>' contains a non-existing value.`` on
every source a connection slices: list and tuple consumer resolvers, sync and
async, under a three-row ``max_page_size`` (where a wrapped negative slice
would serve 39 of 40 rows); a generator resolver; a
``QuerySet`` from an async resolver; and the shipped root
``allLibraryGenresConnection``. Under that root the planned nested
``booksConnection`` window answers every non-minted shape the same way at the
nested field's own ``errors[].path``, with no ``library_book`` statement: the
planner plans no window for a cursor the decoder refuses, nor for ``first`` with
``last`` (either order) on a nested offset ``booksConnection`` or keyset
``issuesConnection``, whose root page is the only statement. Index 0, a minted
``endCursor``, ``after: ""`` (absent) and the largest accepted index
``sys.maxsize - 1`` (an ordinary past-the-end page on the root ``QuerySet`` and
a list resolver) are the positive controls. Every accepted index past the last
row is that page under ``first: N``, ``last: 0`` or no page argument
(``first: 0`` / ``2`` / the cap, ``last: 0``, none; with or without
``before: ""``, which is no bound): the largest index, and the index whose page
would end on ``SliceMetadata``'s ``sys.maxsize`` last-only sentinel, each serve
the page ``after: 5`` serves, on the root ``QuerySet``, the list, tuple and
generator resolvers, the async list and ``QuerySet`` resolvers and a nested
per-parent ``booksConnection``; an ``after`` + ``before`` interval there pages
like ``after: 5, before: 5``; and a page bounded only by a ``sys.maxsize`` cap
(a module-owned ``/graphql-cursor-unbounded/`` mount) serves every row with or
without a cursor. Each ``first`` / ``last`` bound message (negative, over the
three-row cap) is read exactly on both colours. The test-local resolvers are
served over module-owned ``/graphql-cursor/`` and ``/graphql-cursor-async/``
mounts with no error-policy pass-through.

Only the package's own argument validation speaks to the client. An exception
from a consumer source or from row hydration is not a pagination error: it is
masked by the default error policy (the policy message plus a ``correlationId``,
the exception's text nowhere in the body) like any other unexpected exception,
on the sync and async views alike. That is pinned for a failing row hydration on
a root offset connection and on a nested connection under one (planned window
and per-parent pipeline, told apart by their ``library_book`` statement count),
for a consumer generator source raising ``KeyError`` or ``ValueError``, and for a
source whose sliced-state read fails before any slice: a project ``QuerySet``
whose ``query`` raises a project ``KeyError`` subclass and a related manager on
an id its deferred relation filter cannot use. For each source the exception's
class name is nowhere in the body either, and its original is read back from
the policy's server log.

Every pagination rejection names its argument by the name the client sent.
The project's ``Query`` is built again under a ``NameConverter`` that renames
``first`` / ``last`` / ``after`` / ``before`` (and the ``filter`` / ``orderBy``
sidecars) or swaps ``first`` and ``last``, and a negative ``first`` or
``last``, an over-cap ``first``, ``first`` with ``last`` and a malformed
``after`` or ``before`` each answer ``PAGINATION_INVALID`` under the published
name on the root and nested offset and keyset connections. That build is a
second one over the shipped types (Strawberry's ``ConnectionExtension.apply``
appends the page arguments to the shared fields on every build), so the rows
also pin that the name follows the executing schema: a renamed and a default
build over the same types each answer under their own names. The
sidecar-over-a-list and already-sliced-source refusals name the published
sidecar and page arguments on a test-local ``Query`` under the same converters.

Each test-local mount serves whichever schema the test in flight published in
its holder: the acceptance harness reloads every contributing app schema
around each test, so the local field is built inside the request helper, after
that reload, and the slot is cleared when the request ends.
"""

import base64
import importlib
import inspect
import json
import logging
import re
import sys
from collections.abc import AsyncIterator, Callable, Coroutine, Generator, Iterator, Mapping
from typing import NoReturn, TypeAlias

import pytest
import strawberry
from apps.library import models as library_models
from apps.library import schema as library_schema
from apps.library.filters_genre import GenreFilter
from apps.library.orders_genre import GenreOrder
from apps.products.services import seed_data
from asgiref.sync import sync_to_async
from config import schema as config_schema
from django.db import connection, models
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from graphql_client import (
    JSONObject,
    SchemaMount,
    assert_graphql_success,
    captured_sql,
    graphql_payload,
    json_at,
    json_list,
    json_object,
    json_str,
    middleware_without_debug_toolbar,
    response_json,
    table_reads,
    tables_named,
)
from strawberry import relay
from strawberry.schema.name_converter import HasGraphQLName, NameConverter
from typing_extensions import override

from django_strawberry_framework import DjangoConnectionField, DjangoSchema, strawberry_config
from django_strawberry_framework.error_policy import DEFAULT_ERROR_POLICY
from django_strawberry_framework.resource_policy import MAX_RESOURCE_BOUND
from django_strawberry_framework.testing import AsyncTestClient
from django_strawberry_framework.utils._queryset_private import (
    set_queryset_hints,
)

_ApplySyncOverride: TypeAlias = Callable[
    [
        type[GenreOrder],
        object,
        models.QuerySet[library_models.Genre],
        object,
    ],
    object,
]

#: An ``apply_async`` override on either sidecar: the async matrices also carry a
#: plain ``def`` (the non-awaitable rows), so the return is left as ``object``.
_OrderApplyAsyncOverride: TypeAlias = Callable[
    [
        type[GenreOrder],
        object,
        models.QuerySet[library_models.Genre],
        object,
    ],
    object,
]
_FilterApplyAsyncOverride: TypeAlias = Callable[
    [
        type[GenreFilter],
        object,
        models.QuerySet[library_models.Genre],
        object,
    ],
    object,
]

_ResidualHolder: TypeAlias = dict[str, Coroutine[object, object, None] | None]

_ERROR_POLICY_PASS_THROUGH = {"DEBUG": True, "MIDDLEWARE": middleware_without_debug_toolbar()}


@pytest.mark.django_db
def test_live_negative_first_is_graphql_error() -> None:
    """``first: -1`` via live HTTP is a GraphQLError (not a raw ValueError)."""
    seed_data(1)
    payload = graphql_payload("{ allItems(first: -1) { edges { node { id } } } }")
    assert "errors" in payload
    assert payload["data"] is None, payload
    assert any(
        "non-negative" in str(json_object(e).get("message", "")).lower()
        for e in json_list(payload, "errors")
    )
    # GraphQLError entries carry a message, never a Python traceback
    messages = [str(json_object(e).get("message", "")) for e in json_list(payload, "errors")]
    assert not any("ValueError" in message for message in messages), messages
    assert not any("Traceback" in message for message in messages), messages


@pytest.mark.django_db
def test_live_over_cap_first_is_graphql_error() -> None:
    """``first`` over the configured ``relay_max_results`` is a GraphQLError."""
    seed_data(1)
    # Default relay_max_results is 100 (strawberry default)
    payload = graphql_payload("{ allItems(first: 101) { edges { node { id } } } }")
    assert "errors" in payload
    assert payload["data"] is None, payload
    assert any(
        "cannot be higher than" in str(json_object(e).get("message", ""))
        for e in json_list(payload, "errors")
    )


@pytest.mark.django_db
def test_live_malformed_after_cursor_is_graphql_error() -> None:
    """A malformed ``after:`` cursor is a GraphQLError (not ValueError/TypeError)."""
    seed_data(1)
    payload = graphql_payload(
        '{ allItems(first: 1, after: "not-a-cursor") { edges { node { id } } } }',
    )
    assert "errors" in payload
    assert payload["data"] is None, payload
    # The error should mention cursor / pagination, not leak Python types
    assert len(json_list(payload, "errors")) >= 1
    # The envelope must not leak raw ValueError / TypeError class names
    messages = [str(json_object(e).get("message", "")) for e in json_list(payload, "errors")]
    assert not any("ValueError" in message for message in messages), messages
    assert not any("TypeError" in message for message in messages), messages


@pytest.mark.django_db
def test_live_malformed_before_cursor_is_graphql_error() -> None:
    """A malformed ``before:`` cursor is a GraphQLError."""
    seed_data(1)
    payload = graphql_payload(
        '{ allItems(last: 1, before: "bad-base64!") { edges { node { id } } } }',
    )
    assert "errors" in payload
    assert payload["data"] is None, payload
    assert len(json_list(payload, "errors")) >= 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    "field",
    ["allItems", "allLibraryGenresConnection"],
    ids=["without-total-count", "with-total-count"],
)
def test_live_first_and_last_together_is_graphql_error(field: str) -> None:
    """Both generated connection shapes reject ``first`` and ``last`` together."""
    seed_data(1)
    payload = graphql_payload(f"{{ {field}(first: 1, last: 1) {{ edges {{ node {{ id }} }} }} }}")
    assert "errors" in payload
    assert payload["data"] is None, payload
    assert any(
        "mutually exclusive" in str(json_object(e).get("message", ""))
        for e in json_list(payload, "errors")
    )


@pytest.mark.django_db
def test_live_keyset_negative_first_is_graphql_error() -> None:
    """Keyset ``first: -5`` is a GraphQLError on the declared-cursor connection too.

    ``allLibraryIssuesConnection`` resolves ``IssueType``, whose
    ``Meta.cursor_field = ("-number", "id")`` routes the page through the
    keyset path rather than the offset path the other cases exercise. The
    bound is rejected during argument validation, so the containment holds
    for both connection flavors.
    """
    seed_data(1)
    payload = graphql_payload(
        "{ allLibraryIssuesConnection(first: -5) { edges { node { id } } } }",
    )
    assert payload["data"] is None, payload
    assert [json_at(error, "message") for error in json_list(payload, "errors")] == [
        "Argument 'first' must be a non-negative integer.",
    ], payload


@pytest.mark.django_db
def test_live_keyset_over_cap_first_is_graphql_error() -> None:
    """Keyset ``first: 101`` is a GraphQLError on the declared-cursor connection too.

    Offset over-cap is pinned on ``allItems``. The keyset slicer re-spells the
    same bound because a value cursor cannot pass through ``SliceMetadata``.
    """
    payload = graphql_payload(
        "{ allLibraryIssuesConnection(first: 101) { edges { node { id } } } }",
    )
    assert payload["data"] is None, payload
    assert [json_at(error, "message") for error in json_list(payload, "errors")] == [
        "Argument 'first' cannot be higher than 100.",
    ], payload


#: ``(id, document, message)``: one row per pagination-argument rejection the
#: package raises - an offset page size, an offset cursor, ``first`` with
#: ``last``, and a keyset (``Meta.cursor_field``) cursor.
_PAGINATION_REJECTION_ROWS = [
    (
        "offset-negative-first",
        "{ allItems(first: -1) { edges { node { id } } } }",
        "Argument 'first' must be a non-negative integer.",
    ),
    (
        "offset-malformed-cursor",
        '{ allItems(first: 1, after: "not-a-cursor") { edges { node { id } } } }',
        "Argument 'after' contains a non-existing value.",
    ),
    (
        "first-and-last",
        "{ allItems(first: 1, last: 1) { edges { node { id } } } }",
        "Connection arguments `first` and `last` are mutually exclusive; supply only one.",
    ),
    (
        "keyset-malformed-cursor",
        '{ allLibraryIssuesConnection(first: 1, after: "not-a-cursor") { edges { node { id } } } }',
        "Argument 'after' contains an invalid cursor for this connection.",
    ),
]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("document", "message"),
    [row[1:] for row in _PAGINATION_REJECTION_ROWS],
    ids=[row[0] for row in _PAGINATION_REJECTION_ROWS],
)
def test_pagination_rejection_carries_the_pagination_invalid_code(
    document: str,
    message: str,
) -> None:
    """Every pagination-argument rejection reaches a ``DEBUG=False`` client coded.

    The error policy passes a ``GraphQLError`` through untouched, so the
    message and ``extensions.code`` ``PAGINATION_INVALID`` both survive: a
    client branches on the code, never on the prose.
    """
    seed_data(1)
    payload = graphql_payload(document)
    assert payload["data"] is None, payload
    assert [
        (json_at(error, "message"), json_at(error, "extensions", "code"))
        for error in json_list(payload, "errors")
    ] == [(message, "PAGINATION_INVALID")], payload


@pytest.mark.django_db
def test_total_count_is_a_field_only_on_the_connection_that_opted_in() -> None:
    """``Meta.connection = {"total_count": True}`` is what puts ``totalCount`` in the schema.

    Both shipped shapes are read in one request each, because the claim is the
    CONTRAST: a client asking a products connection for ``totalCount`` is told
    the field does not exist (a validation error naming it, so the opt-out is
    visible in the schema rather than answered with a null), while the opted-in
    genre connection answers the unpaginated count beside a one-edge page - the
    count is of the whole set, not of the window.
    """
    seed_data(1)
    library_models.Genre.objects.create(name="Alpha")
    library_models.Genre.objects.create(name="Beta")

    not_opted = graphql_payload("{ allItems(first: 1) { totalCount } }")
    assert "errors" in not_opted, not_opted
    assert any(
        "Cannot query field 'totalCount'" in str(json_object(error).get("message", ""))
        for error in json_list(not_opted, "errors")
    ), not_opted
    assert not_opted["data"] is None, not_opted

    opted = assert_graphql_success(
        "{ allLibraryGenresConnection(first: 1) { edges { node { name } } totalCount } }",
    )
    connection = opted["allLibraryGenresConnection"]
    assert len(json_list(connection, "edges")) == 1
    assert json_at(connection, "totalCount") == 2


@pytest.mark.django_db
def test_the_non_opted_connection_type_keeps_the_inherited_sdl_description() -> None:
    """The always-concrete generated connection still describes itself to a client.

    A non-opted type gets a generated ``<TypeName>Connection`` subclass rather
    than the bare ``DjangoConnection[T]`` alias, and the description Strawberry's
    own ``Connection`` base carries has to survive that generation: it is the
    only part of the bare connection shape introspection can show, so a silent
    drop would be invisible everywhere else.
    """
    data = assert_graphql_success('{ __type(name: "ItemTypeConnection") { description } }')

    assert json_at(data, "__type", "description") == "A connection to a list of items."


_QUERY_FIELD_ARGS = """
query {
  __type(name: "Query") {
    fields {
      name
      args { name }
    }
  }
}
"""


@pytest.mark.django_db
@pytest.mark.parametrize(
    "field_name",
    ["allLibraryGenresConnection", "allLibraryIssuesConnection"],
)
def test_root_connection_arguments_follow_declared_sidecars(field_name: str) -> None:
    """``filter:`` / ``orderBy:`` are published when the node type declared those sidecars.

    ``GenreType`` and ``IssueType`` declare both. The shapes omitting a sidecar are
    ``examples/fakeshop/test_query/test_connection_fields_api.py::test_connection_field_omits_args_without_sidecars``.
    """
    data = assert_graphql_success(_QUERY_FIELD_ARGS)
    fields = {json_str(field, "name"): field for field in json_list(data, "__type", "fields")}
    assert field_name in fields, sorted(fields)
    names = {json_at(arg, "name") for arg in json_list(fields, field_name, "args")}
    assert {
        "filter",
        "orderBy",
        "first",
        "last",
        "before",
        "after",
    } <= names, names


_NESTED_CONNECTION_FIELD_ARGS = """
query {
  genre: __type(name: "GenreType") {
    fields {
      name
      args {
        name
        type {
          name
          kind
          ofType {
            name
            kind
          }
        }
      }
    }
  }
  periodical: __type(name: "PeriodicalType") {
    fields {
      name
      args {
        name
        type {
          name
          kind
          ofType {
            name
            kind
          }
        }
      }
    }
  }
  genre_conn: __type(name: "GenreTypeConnection") {
    fields {
      name
    }
  }
  book_conn: __type(name: "BookTypeConnection") {
    fields {
      name
    }
  }
}
"""


@pytest.mark.django_db
def test_nested_connection_arguments_follow_declared_sidecars() -> None:
    """Nested connection fields expose the ``filter`` and ``orderBy`` their target declares.

    Target-driven contract: ``GenreType.booksConnection`` targets ``BookType`` and
    ``PeriodicalType.issuesConnection`` targets ``IssueType``, each declaring both
    ``filterset_class`` and ``orderset_class``, so each exposes its target's
    ``filter:`` input type and ``orderBy``; the shapes omitting a sidecar are
    ``examples/fakeshop/test_query/test_connection_fields_api.py::test_connection_field_omits_args_without_sidecars``.
    Opted-in connection types carry ``totalCount``, while unopted types omit it.
    """
    data = assert_graphql_success(_NESTED_CONNECTION_FIELD_ARGS)

    genre_fields = {json_at(f, "name"): f for f in json_list(data, "genre", "fields")}
    assert "booksConnection" in genre_fields
    books_conn_args = {
        json_at(a, "name"): a for a in json_list(genre_fields, "booksConnection", "args")
    }
    assert "first" in books_conn_args
    assert "last" in books_conn_args
    assert "before" in books_conn_args
    assert "after" in books_conn_args
    assert "filter" in books_conn_args
    assert json_at(books_conn_args, "filter", "type", "name") == "BookFilterInputType"
    assert "orderBy" in books_conn_args

    periodical_fields = {json_at(f, "name"): f for f in json_list(data, "periodical", "fields")}
    assert "issuesConnection" in periodical_fields
    issues_conn_args = {
        json_at(a, "name"): a for a in json_list(periodical_fields, "issuesConnection", "args")
    }
    assert "first" in issues_conn_args
    assert "last" in issues_conn_args
    assert "before" in issues_conn_args
    assert "after" in issues_conn_args
    assert "orderBy" in issues_conn_args
    assert json_at(issues_conn_args, "filter", "type", "name") == "IssueFilterInputType"

    genre_conn_fields = {json_at(f, "name") for f in json_list(data, "genre_conn", "fields")}
    assert "totalCount" in genre_conn_fields

    book_conn_fields = {json_at(f, "name") for f in json_list(data, "book_conn", "fields")}
    assert "totalCount" not in book_conn_fields


_GENRE_ORDER_SHAPE_PREFIX = (
    "GenreOrder.apply_sync must return an unevaluated, unsliced QuerySet of Genre rows; got "
)

_GENRE_CONNECTION_ORDER_QUERY = (
    "{ allLibraryGenresConnection(orderBy: [{ name: ASC }]) { edges { node { name } } } }"
)


async def _awaitable_queryset(
    queryset: models.QuerySet[library_models.Genre],
) -> models.QuerySet[library_models.Genre]:
    return queryset


def _seed_genres(*names: str) -> None:
    """Create one ``Genre`` per name, in the order given.

    The pass-through controls all need the same unordered spread of rows so the
    served page proves an ordering rather than an insertion order; the setup
    lives here so each control body carries one case.
    """
    for name in names:
        library_models.Genre.objects.create(name=name)


async def _aseed_genres(*names: str) -> None:
    """Async colour of :func:`_seed_genres`, for the rows served over ``/graphql-async/``."""
    for name in names:
        await library_models.Genre.objects.acreate(name=name)


def _override_evaluated(
    _cls: type[GenreOrder],
    _order_input: object,
    queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> models.QuerySet[library_models.Genre]:
    list(queryset)
    return queryset


def _override_in_place_routing(
    _cls: type[GenreOrder],
    _order_input: object,
    queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> models.QuerySet[library_models.Genre]:
    set_queryset_hints(queryset, {"tenant": 2})
    return queryset


def _override_passthrough(
    cls: type[GenreOrder],
    order_input: object,
    queryset: models.QuerySet[library_models.Genre],
    info: object,
) -> models.QuerySet[library_models.Genre]:
    return super(GenreOrder, cls).apply_sync(order_input, queryset, info)


def _assert_rejection_message(
    message: str,
    message_start: str,
    substrings: tuple[str, ...],
) -> None:
    """Assert one rejection message opens with ``message_start`` and names each fragment.

    A row's claim is the whole message, not its opening: the prefix says which
    seal spoke and which defect it named, and the fragments are the operand
    detail that separates a real diagnosis from a generic rejection. The two
    are one claim about one message, so they are asserted together here rather
    than spelled out in every parametrized body.
    """
    assert message.startswith(message_start), message
    for substring in substrings:
        assert substring in message, message


def _assert_async_rejection_message(
    message: str,
    message_start: str,
    substrings: tuple[str, ...],
) -> None:
    """The async arms' rejection assertion: the typed message and nothing raw behind it.

    The async rows run under the error-policy pass-through, so a masked
    envelope cannot hide a leak: whatever the seal raised is what the reader
    gets. That makes the absence of a traceback and of the raising exception's
    own class name part of the claim - a rejection that names its defect but
    ships the interpreter's wording with it has not contained anything.
    """
    _assert_rejection_message(message, message_start, substrings)
    assert "Traceback" not in message, message
    assert not any(
        token in message for token in ("ValueError", "TypeError", "SynchronousOnlyOperation")
    ), message


#: One row per defect shape the post-``OrderSet`` seal can name on the shipped
#: connection; ``materialized-list`` and ``none`` share the ``type`` branch.
#: ``(id, override, expected message start, required substrings, genre
#: queries)``. The query count is the must-not half - a defect caught before the
#: Relay window is taken must leave ``library_genre`` untouched, and the
#: ``evaluated`` and ``materialized-list`` rows, which issue exactly one
#: statement (the override's own evaluation), prove the count is measured rather
#: than assumed.
_CONNECTION_MALFORMED_APPLY_SYNC_ROWS: tuple[
    tuple[str, _ApplySyncOverride, str, tuple[str, ...], int],
    ...,
] = (
    (
        "evaluated",
        _override_evaluated,
        _GENRE_ORDER_SHAPE_PREFIX + "evaluated defect",
        (),
        1,
    ),
    (
        "materialized-list",
        lambda _cls, _order_input, queryset, _info: list(queryset),
        _GENRE_ORDER_SHAPE_PREFIX + "type defect",
        (),
        1,
    ),
    (
        "none",
        lambda _cls, _order_input, _queryset, _info: None,
        _GENRE_ORDER_SHAPE_PREFIX + "type defect",
        (),
        0,
    ),
    (
        "projection",
        lambda _cls, _order_input, queryset, _info: queryset.values("name"),
        _GENRE_ORDER_SHAPE_PREFIX + "projection defect",
        (),
        0,
    ),
    (
        "wrong-model",
        lambda _cls, _order_input, _queryset, _info: library_models.Book.objects.all(),
        _GENRE_ORDER_SHAPE_PREFIX + "table defect",
        (),
        0,
    ),
    (
        "sliced",
        lambda _cls, _order_input, queryset, _info: queryset.order_by("name")[:1],
        _GENRE_ORDER_SHAPE_PREFIX + "sliced defect",
        (),
        0,
    ),
    (
        "combined-duplicates",
        lambda _cls, _order_input, queryset, _info: queryset.union(queryset, all=True),
        (
            "GenreOrder.apply_sync returned a combined queryset; the visibility boundary serves "
            "a combined queryset as the set of Genre primary keys it selects"
        ),
        ("union: union(all=True) keeps duplicate rows, which a primary-key set cannot",),
        0,
    ),
    (
        "awaitable-in-sync",
        lambda _cls, _order_input, queryset, _info: _awaitable_queryset(queryset),
        "GenreOrder.apply_sync returned an awaitable in a sync resolver context.",
        (),
        0,
    ),
    (
        "routing-rewritten-in-place",
        _override_in_place_routing,
        "GenreOrder.apply_sync changed database routing intent",
        ("expected db=None, hints={}", "got db=None, hints={'tenant': 2}"),
        0,
    ),
)


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "override",
        "message_start",
        "substrings",
        "genre_queries",
    ),
    [row[1:] for row in _CONNECTION_MALFORMED_APPLY_SYNC_ROWS],
    ids=[row[0] for row in _CONNECTION_MALFORMED_APPLY_SYNC_ROWS],
)
def test_connection_branches_a_malformed_apply_sync_result_names_its_own_defect(
    monkeypatch: pytest.MonkeyPatch,
    override: _ApplySyncOverride,
    message_start: str,
    substrings: tuple[str, ...],
    genre_queries: int,
) -> None:
    """Each malformed ``apply_sync`` result names its exact defect on the shipped connection.

    The connection field runs the same post-``OrderSet`` seal the list field
    runs, so every defect class has to arrive here too; unsealed, the Relay
    window would simply be taken on whatever the override returned. Every row
    runs a real ``/graphql/`` request and captures SQL, so a row that must not
    reach the database proves it did not.
    """
    library_models.Genre.objects.create(name="A")
    monkeypatch.setattr(GenreOrder, "apply_sync", classmethod(override))

    with (
        override_settings(**_ERROR_POLICY_PASS_THROUGH),
        CaptureQueriesContext(connection) as ctx,
    ):
        payload = graphql_payload(_GENRE_CONNECTION_ORDER_QUERY)

    assert payload["data"] is None
    message = json_str(payload, "errors", 0, "message")
    _assert_rejection_message(message, message_start, substrings)
    genre_sql = [q["sql"] for q in ctx.captured_queries if "library_genre" in q["sql"].lower()]
    assert len(genre_sql) == genre_queries, genre_sql


@pytest.mark.django_db
def test_connection_healthy_apply_sync_override_still_returns_ordered_edges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``super()`` pass-through override is ACCEPTED and the ordered page is served.

    The seal's positive control on the shipped connection: it rejects malformed
    results without rejecting an ``OrderSet`` that simply delegates.
    """
    _seed_genres("C", "A", "B")
    monkeypatch.setattr(GenreOrder, "apply_sync", classmethod(_override_passthrough))

    data = assert_graphql_success(_GENRE_CONNECTION_ORDER_QUERY)

    names = [
        json_at(edge, "node", "name")
        for edge in json_list(data, "allLibraryGenresConnection", "edges")
    ]
    assert names == ["A", "B", "C"]


#: The async mount, serving its schema for the request in flight, read by the
#: view at request time. A module-level one-shot cache cannot be used here: the
#: acceptance harness reloads every contributing app schema around each test
#: (``examples/fakeshop/test_query/conftest.py``,
#: ``examples/fakeshop/schema_reload.py``), so a schema built during an earlier
#: test holds type objects no longer registered. Each test therefore builds the
#: schema after that reload and serves it here for the duration of its request.
_ASYNC_MOUNT = SchemaMount(__name__, async_route="graphql-async/")


async def _async_genres_resolver(
    _root: object,
    _info: strawberry.Info[object, object],
) -> models.QuerySet[library_models.Genre]:
    """An ``async def`` consumer resolver - the shape that always runs ``_pipeline_async``."""
    return library_models.Genre.objects.all()


def _async_genre_connection_schema() -> DjangoSchema:
    """Build a schema whose genre connection runs the ASYNC pipeline.

    ``connection.py::_build_connection_resolver`` builds an ``async def`` resolver
    for a field given an ``is_async_callable`` ``resolver=``, and that resolver
    runs ``connection.py::_pipeline_async`` on every execution; this field
    supplies one over the same ``GenreType`` and therefore carries the async half
    of the seal.

    Built per request rather than cached, so the field is composed from the
    types the current reload registered.
    """
    # The composed project schema is imported first so the sidecar input
    # classes this field's argument table forward-references have
    # been materialized by ``finalize_django_types``.
    importlib.import_module("config.schema")

    @strawberry.type
    class Query:
        genres = DjangoConnectionField(library_schema.GenreType, resolver=_async_genres_resolver)

    return DjangoSchema(query=Query, config=strawberry_config())


urlpatterns = [*_ASYNC_MOUNT.urlpatterns]


async def test_offset_typename_completes_in_nested_sync_operation() -> None:
    """A sync schema can complete an offset connection inside the async HTTP executor."""

    class DualIterable(list[library_models.Genre]):
        async def __aiter__(self) -> AsyncIterator[library_models.Genre]:
            for genre in self:
                yield genre

    def resolve_genres(_root: object, _info: strawberry.Info[object, object]) -> DualIterable:
        return DualIterable()

    @strawberry.type
    class InnerQuery:
        genres = DjangoConnectionField(library_schema.GenreType, resolver=resolve_genres)

    inner_schema = DjangoSchema(query=InnerQuery, config=strawberry_config())

    @strawberry.type
    class OuterQuery:
        @strawberry.field
        def nested(self) -> str:
            result = inner_schema.execute_sync("{ genres { __typename } }")
            assert result.errors is None, result.errors
            return json_str(result.data, "genres", "__typename")

    with _ASYNC_MOUNT.serving(DjangoSchema(query=OuterQuery)):
        result = await AsyncTestClient().query(
            "{ nested }",
            assert_no_errors=False,
            url="/graphql-async/",
        )
    assert result.response.status_code == 200
    assert response_json(result.response) == {"data": {"nested": "GenreTypeConnection"}}


async def _post_async_genres(query: str) -> JSONObject:
    """POST ``query`` against the async-resolver genre connection over ``/graphql-async/``.

    ``graphql_client.py``'s posts are sync-only, so the async rows drive
    ``AsyncTestClient`` against a mount this module owns.
    The schema is built here, inside the test, so it is composed from the types
    the autouse reload just registered, and served through ``_ASYNC_MOUNT``
    for the view to read.
    """
    with _ASYNC_MOUNT.serving(_async_genre_connection_schema(), **_ERROR_POLICY_PASS_THROUGH):
        result = await AsyncTestClient().query(
            query,
            assert_no_errors=False,
            url="/graphql-async/",
        )
    assert result.response.status_code == 200
    return response_json(result.response)


_GENRE_ASYNC_CONNECTION_ORDER_QUERY = (
    "{ genres(orderBy: [{ name: ASC }]) { edges { node { name } } } }"
)


def _assert_residual_awaitable_disposed(holder: _ResidualHolder, body_ran: list[str]) -> None:
    """Assert the refused second awaitable was closed, never awaited.

    ``utils/querysets.py::_dispose_sync_awaitable`` closes a never-started
    coroutine rather than awaiting it, so the seal cannot be walked down an
    unbounded chain of awaitables. Both halves are needed: the closed state is
    what disposal leaves behind, and the absent sentinel is what says the body
    never ran.
    """
    coro = holder["coro"]
    assert coro is not None
    assert inspect.getcoroutinestate(coro) == inspect.CORO_CLOSED
    assert body_ran == []


#: Names of the overrides ``apply_async`` actually entered during one request.
#: An override that is never called cannot append to it, so an empty list after
#: a request means the request never reached the sidecar's ``apply_async``.
_ASYNC_APPLY_CALLS: list[str] = []


_GENRE_ORDER_ASYNC_SHAPE_PREFIX = (
    "GenreOrder.apply_async must return an unevaluated, unsliced QuerySet of Genre rows; got "
)


async def _override_async_evaluated(
    _cls: type[GenreOrder],
    _order_input: object,
    queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> models.QuerySet[library_models.Genre]:
    [genre async for genre in queryset]
    _ASYNC_APPLY_CALLS.append("evaluated")
    return queryset


async def _override_async_sliced(
    _cls: type[GenreOrder],
    _order_input: object,
    queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> models.QuerySet[library_models.Genre]:
    _ASYNC_APPLY_CALLS.append("sliced")
    return queryset.order_by("name")[:1]


async def _override_async_combined_duplicates(
    _cls: type[GenreOrder],
    _order_input: object,
    queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> models.QuerySet[library_models.Genre]:
    _ASYNC_APPLY_CALLS.append("combined-duplicates")
    return queryset.union(queryset, all=True)


async def _override_async_wrong_model(
    _cls: type[GenreOrder],
    _order_input: object,
    _queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> models.QuerySet[library_models.Book]:
    _ASYNC_APPLY_CALLS.append("wrong-model")
    return library_models.Book.objects.all()


async def _override_async_in_place_routing(
    _cls: type[GenreOrder],
    _order_input: object,
    queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> models.QuerySet[library_models.Genre]:
    set_queryset_hints(queryset, {"tenant": 2})
    _ASYNC_APPLY_CALLS.append("routing-rewritten-in-place")
    return queryset


async def _override_async_materialized_list(
    _cls: type[GenreOrder],
    _order_input: object,
    queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> list[library_models.Genre]:
    rows = [genre async for genre in queryset]
    _ASYNC_APPLY_CALLS.append("materialized-list")
    return rows


async def _override_async_none(
    _cls: type[GenreOrder],
    _order_input: object,
    _queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> None:
    _ASYNC_APPLY_CALLS.append("none")


async def _override_async_projection(
    _cls: type[GenreOrder],
    _order_input: object,
    queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> models.QuerySet[library_models.Genre, dict[str, object]]:
    _ASYNC_APPLY_CALLS.append("projection")
    return queryset.values("name")


def _override_async_non_awaitable(
    _cls: type[GenreOrder],
    _order_input: object,
    queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> models.QuerySet[library_models.Genre]:
    _ASYNC_APPLY_CALLS.append("non-awaitable")
    return queryset


#: The coroutine object the ORDER arm's residual-awaitable override hands back,
#: and the sentinel its body appends if anything ever advances it. The seal
#: disposes of a second awaitable instead of awaiting it, so after the request
#: the coroutine is closed and the sentinel list is still empty - a never-awaited
#: coroutine and a closed one are only distinguishable by reading that state.
_ORDER_RESIDUAL_AWAITABLE: _ResidualHolder = {"coro": None}
_ORDER_RESIDUAL_BODY_RAN: list[str] = []


async def _order_residual_inner() -> None:
    _ORDER_RESIDUAL_BODY_RAN.append("ran")


async def _override_async_residual_awaitable(
    _cls: type[GenreOrder],
    _order_input: object,
    _queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> Coroutine[object, object, None]:
    _ORDER_RESIDUAL_BODY_RAN.clear()
    coro = _order_residual_inner()
    _ORDER_RESIDUAL_AWAITABLE["coro"] = coro
    _ASYNC_APPLY_CALLS.append("residual-awaitable")
    return coro


async def _override_async_passthrough(
    cls: type[GenreOrder],
    order_input: object,
    queryset: models.QuerySet[library_models.Genre],
    info: object,
) -> models.QuerySet[library_models.Genre]:
    _ASYNC_APPLY_CALLS.append("passthrough")
    return await super(GenreOrder, cls).apply_async(order_input, queryset, info)


#: Defect rows the post-``OrderSet`` seal names on the ASYNC connection
#: pipeline: ``(id, override, expected message start, required substrings)``.
#: The sync matrix above drives ``apply_sync`` through
#: ``connection.py::_pipeline_sync`` on the shipped connection under the
#: synchronous executor; these drive ``apply_async`` through
#: ``connection.py::_pipeline_async`` on the test-local connection field whose
#: ``async def`` consumer resolver runs that pipeline. Every override
#: records itself in ``_ASYNC_APPLY_CALLS`` so each row can prove the seal it
#: names was entered rather than bypassed.
_CONNECTION_MALFORMED_APPLY_ASYNC_ROWS: tuple[
    tuple[str, _OrderApplyAsyncOverride, str, tuple[str, ...]],
    ...,
] = (
    (
        "evaluated",
        _override_async_evaluated,
        _GENRE_ORDER_ASYNC_SHAPE_PREFIX + "evaluated defect",
        (),
    ),
    (
        "materialized-list",
        _override_async_materialized_list,
        _GENRE_ORDER_ASYNC_SHAPE_PREFIX + "type defect",
        (),
    ),
    (
        "none",
        _override_async_none,
        _GENRE_ORDER_ASYNC_SHAPE_PREFIX + "type defect",
        (),
    ),
    (
        "projection",
        _override_async_projection,
        _GENRE_ORDER_ASYNC_SHAPE_PREFIX + "projection defect",
        (),
    ),
    (
        "wrong-model",
        _override_async_wrong_model,
        _GENRE_ORDER_ASYNC_SHAPE_PREFIX + "table defect",
        (),
    ),
    (
        "sliced",
        _override_async_sliced,
        _GENRE_ORDER_ASYNC_SHAPE_PREFIX + "sliced defect",
        (),
    ),
    (
        "combined-duplicates",
        _override_async_combined_duplicates,
        (
            "GenreOrder.apply_async returned a combined queryset; the visibility boundary serves "
            "a combined queryset as the set of Genre primary keys it selects"
        ),
        ("union: union(all=True) keeps duplicate rows, which a primary-key set cannot",),
    ),
    (
        "routing-rewritten-in-place",
        _override_async_in_place_routing,
        "GenreOrder.apply_async changed database routing intent",
        ("expected db=None, hints={}", "got db=None, hints={'tenant': 2}"),
    ),
    (
        "non-awaitable",
        _override_async_non_awaitable,
        "GenreOrder.apply_async returned a non-awaitable value",
        ("expected an awaitable coroutine or Future.",),
    ),
)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("override", "message_start", "substrings"),
    [row[1:] for row in _CONNECTION_MALFORMED_APPLY_ASYNC_ROWS],
    ids=[row[0] for row in _CONNECTION_MALFORMED_APPLY_ASYNC_ROWS],
)
async def test_connection_async_branches_a_malformed_apply_async_result_names_its_own_defect(
    monkeypatch: pytest.MonkeyPatch,
    override: _OrderApplyAsyncOverride,
    message_start: str,
    substrings: tuple[str, ...],
) -> None:
    """Each malformed ``apply_async`` result names its exact defect over ``/graphql-async/``.

    The async pipeline awaits the SAME post-``OrderSet`` seal the sync one
    calls, so every defect class the sync matrix pins has to arrive here too;
    unsealed, the Relay window would be taken on whatever the override handed
    back. The field carries an ``async def`` consumer resolver, which is what
    puts the request on that pipeline. Each row asserts the typed rejection,
    that the override was entered, and that no raw exception text reaches the
    payload.
    """
    await library_models.Genre.objects.acreate(name="A")
    monkeypatch.setattr(GenreOrder, "apply_async", classmethod(override))

    _ASYNC_APPLY_CALLS.clear()

    payload = await _post_async_genres(_GENRE_ASYNC_CONNECTION_ORDER_QUERY)

    assert _ASYNC_APPLY_CALLS, payload
    assert payload["data"] is None, payload
    message = json_str(payload, "errors", 0, "message")
    _assert_async_rejection_message(message, message_start, substrings)


@pytest.mark.django_db(transaction=True)
async def test_connection_async_healthy_apply_async_override_still_returns_ordered_edges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``super()`` pass-through ``apply_async`` is ACCEPTED and the ordered page is served.

    The async seal's positive control on the async-resolver connection: it
    rejects malformed results without rejecting an ``OrderSet`` that simply
    delegates, and the sentinel shows the accepted result came through
    ``apply_async``.
    """
    await _aseed_genres("C", "A", "B")
    monkeypatch.setattr(GenreOrder, "apply_async", classmethod(_override_async_passthrough))

    _ASYNC_APPLY_CALLS.clear()

    payload = await _post_async_genres(_GENRE_ASYNC_CONNECTION_ORDER_QUERY)

    assert _ASYNC_APPLY_CALLS == ["passthrough"], payload
    assert "errors" not in payload, payload
    names = [
        json_at(edge, "node", "name") for edge in json_list(payload, "data", "genres", "edges")
    ]
    assert names == ["A", "B", "C"]


@pytest.mark.django_db(transaction=True)
async def test_connection_async_serves_a_combined_apply_async_result_as_its_primary_key_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ``apply_async`` returning an ordered union is served as the rows it selects, in order."""

    async def _combined(
        _cls: type[GenreOrder],
        _order_input: object,
        queryset: models.QuerySet[library_models.Genre],
        _info: object,
    ) -> models.QuerySet[library_models.Genre]:
        _ASYNC_APPLY_CALLS.append("combined")
        return queryset.filter(name="C").union(queryset.filter(name="A")).order_by("-name")

    await _aseed_genres("C", "A", "B")
    monkeypatch.setattr(GenreOrder, "apply_async", classmethod(_combined))

    _ASYNC_APPLY_CALLS.clear()

    payload = await _post_async_genres(_GENRE_ASYNC_CONNECTION_ORDER_QUERY)

    assert _ASYNC_APPLY_CALLS == ["combined"], payload
    assert "errors" not in payload, payload
    names = [
        json_at(edge, "node", "name") for edge in json_list(payload, "data", "genres", "edges")
    ]
    assert names == ["C", "A"]


_GENRE_ASYNC_CONNECTION_FILTER_QUERY = (
    '{ genres(filter: {name: {iContains: "b"}}) { edges { node { name } } } }'
)

_GENRE_FILTER_ASYNC_SHAPE_PREFIX = (
    "GenreFilter.apply_async must return an unevaluated, unsliced QuerySet of Genre rows; got "
)


async def _filter_override_async_evaluated(
    _cls: type[GenreFilter],
    _filter_input: object,
    queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> models.QuerySet[library_models.Genre]:
    [genre async for genre in queryset]
    _ASYNC_APPLY_CALLS.append("filter-evaluated")
    return queryset


async def _filter_override_async_sliced(
    _cls: type[GenreFilter],
    _filter_input: object,
    queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> models.QuerySet[library_models.Genre]:
    _ASYNC_APPLY_CALLS.append("filter-sliced")
    return queryset.order_by("name")[:1]


async def _filter_override_async_combined_duplicates(
    _cls: type[GenreFilter],
    _filter_input: object,
    queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> models.QuerySet[library_models.Genre]:
    _ASYNC_APPLY_CALLS.append("filter-combined-duplicates")
    return queryset.union(queryset, all=True)


async def _filter_override_async_wrong_model(
    _cls: type[GenreFilter],
    _filter_input: object,
    _queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> models.QuerySet[library_models.Book]:
    _ASYNC_APPLY_CALLS.append("filter-wrong-model")
    return library_models.Book.objects.all()


async def _filter_override_async_in_place_routing(
    _cls: type[GenreFilter],
    _filter_input: object,
    queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> models.QuerySet[library_models.Genre]:
    set_queryset_hints(queryset, {"tenant": 2})
    _ASYNC_APPLY_CALLS.append("filter-routing-rewritten-in-place")
    return queryset


async def _filter_override_async_materialized_list(
    _cls: type[GenreFilter],
    _filter_input: object,
    queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> list[library_models.Genre]:
    rows = [genre async for genre in queryset]
    _ASYNC_APPLY_CALLS.append("filter-materialized-list")
    return rows


async def _filter_override_async_none(
    _cls: type[GenreFilter],
    _filter_input: object,
    _queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> None:
    _ASYNC_APPLY_CALLS.append("filter-none")


async def _filter_override_async_projection(
    _cls: type[GenreFilter],
    _filter_input: object,
    queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> models.QuerySet[library_models.Genre, dict[str, object]]:
    _ASYNC_APPLY_CALLS.append("filter-projection")
    return queryset.values("name")


def _filter_override_async_non_awaitable(
    _cls: type[GenreFilter],
    _filter_input: object,
    queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> models.QuerySet[library_models.Genre]:
    _ASYNC_APPLY_CALLS.append("filter-non-awaitable")
    return queryset


#: The FILTER arm's own residual holder pair; see ``_ORDER_RESIDUAL_AWAITABLE``.
#: The arms keep separate holders so neither row can read the other's disposal.
_FILTER_RESIDUAL_AWAITABLE: _ResidualHolder = {"coro": None}
_FILTER_RESIDUAL_BODY_RAN: list[str] = []


async def _filter_residual_inner() -> None:
    _FILTER_RESIDUAL_BODY_RAN.append("ran")


async def _filter_override_async_residual_awaitable(
    _cls: type[GenreFilter],
    _filter_input: object,
    _queryset: models.QuerySet[library_models.Genre],
    _info: object,
) -> Coroutine[object, object, None]:
    _FILTER_RESIDUAL_BODY_RAN.clear()
    coro = _filter_residual_inner()
    _FILTER_RESIDUAL_AWAITABLE["coro"] = coro
    _ASYNC_APPLY_CALLS.append("filter-residual-awaitable")
    return coro


async def _filter_override_async_passthrough(
    cls: type[GenreFilter],
    filter_input: object,
    queryset: models.QuerySet[library_models.Genre],
    info: object,
) -> models.QuerySet[library_models.Genre]:
    _ASYNC_APPLY_CALLS.append("filter-passthrough")
    return await super(GenreFilter, cls).apply_async(filter_input, queryset, info)


#: Defect rows the post-sidecar seal names on the ASYNC connection pipeline for
#: the FILTER arm: ``(id, override, expected message start, required
#: substrings)``. The filter step runs before ordering, the optimizer plan and
#: the Relay window, so an unsealed return would hand every one of those a
#: widened, re-routed, sliced or already-evaluated queryset. Each request
#: carries a real ``filter:`` argument, which is what makes the pipeline invoke
#: ``GenreFilter.apply_async`` at all, and every override records itself in
#: ``_ASYNC_APPLY_CALLS`` so a row proves the seal it names was entered.
_CONNECTION_MALFORMED_FILTER_APPLY_ASYNC_ROWS: tuple[
    tuple[str, _FilterApplyAsyncOverride, str, tuple[str, ...]],
    ...,
] = (
    (
        "evaluated",
        _filter_override_async_evaluated,
        _GENRE_FILTER_ASYNC_SHAPE_PREFIX + "evaluated defect",
        (),
    ),
    (
        "materialized-list",
        _filter_override_async_materialized_list,
        _GENRE_FILTER_ASYNC_SHAPE_PREFIX + "type defect",
        (),
    ),
    (
        "none",
        _filter_override_async_none,
        _GENRE_FILTER_ASYNC_SHAPE_PREFIX + "type defect",
        (),
    ),
    (
        "projection",
        _filter_override_async_projection,
        _GENRE_FILTER_ASYNC_SHAPE_PREFIX + "projection defect",
        (),
    ),
    (
        "wrong-model",
        _filter_override_async_wrong_model,
        _GENRE_FILTER_ASYNC_SHAPE_PREFIX + "table defect",
        (),
    ),
    (
        "sliced",
        _filter_override_async_sliced,
        _GENRE_FILTER_ASYNC_SHAPE_PREFIX + "sliced defect",
        (),
    ),
    (
        "combined-duplicates",
        _filter_override_async_combined_duplicates,
        (
            "GenreFilter.apply_async returned a combined queryset; the visibility boundary serves "
            "a combined queryset as the set of Genre primary keys it selects"
        ),
        ("union: union(all=True) keeps duplicate rows, which a primary-key set cannot",),
    ),
    (
        "routing-rewritten-in-place",
        _filter_override_async_in_place_routing,
        "GenreFilter.apply_async changed database routing intent",
        ("expected db=None, hints={}", "got db=None, hints={'tenant': 2}"),
    ),
    (
        "non-awaitable",
        _filter_override_async_non_awaitable,
        "GenreFilter.apply_async returned a non-awaitable value",
        ("expected an awaitable coroutine or Future.",),
    ),
)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("override", "message_start", "substrings"),
    [row[1:] for row in _CONNECTION_MALFORMED_FILTER_APPLY_ASYNC_ROWS],
    ids=[row[0] for row in _CONNECTION_MALFORMED_FILTER_APPLY_ASYNC_ROWS],
)
async def test_connection_async_branches_a_malformed_filter_apply_async_result_names_its_defect(
    monkeypatch: pytest.MonkeyPatch,
    override: _FilterApplyAsyncOverride,
    message_start: str,
    substrings: tuple[str, ...],
) -> None:
    """Each malformed ``FilterSet.apply_async`` result names its defect over ``/graphql-async/``.

    The filter arm of the async pipeline awaits the SAME post-sidecar seal the
    ordering arm does (``utils/querysets.py::apply_sidecar_async``), so every
    defect shape that matrix pins has to arrive here too. Each row asserts the
    typed rejection, that the override was entered, and that no raw exception
    text reaches the payload.
    """
    await library_models.Genre.objects.acreate(name="B")
    monkeypatch.setattr(GenreFilter, "apply_async", classmethod(override))

    _ASYNC_APPLY_CALLS.clear()

    payload = await _post_async_genres(_GENRE_ASYNC_CONNECTION_FILTER_QUERY)

    assert _ASYNC_APPLY_CALLS, payload
    assert payload["data"] is None, payload
    message = json_str(payload, "errors", 0, "message")
    _assert_async_rejection_message(message, message_start, substrings)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    (
        "sidecar",
        "override",
        "query",
        "holder",
        "body_ran",
    ),
    [
        pytest.param(
            GenreOrder,
            _override_async_residual_awaitable,
            _GENRE_ASYNC_CONNECTION_ORDER_QUERY,
            _ORDER_RESIDUAL_AWAITABLE,
            _ORDER_RESIDUAL_BODY_RAN,
            id="order",
        ),
        pytest.param(
            GenreFilter,
            _filter_override_async_residual_awaitable,
            _GENRE_ASYNC_CONNECTION_FILTER_QUERY,
            _FILTER_RESIDUAL_AWAITABLE,
            _FILTER_RESIDUAL_BODY_RAN,
            id="filter",
        ),
    ],
)
async def test_connection_async_a_second_awaitable_from_apply_async_is_refused_and_closed(
    monkeypatch: pytest.MonkeyPatch,
    sidecar: type[GenreOrder | GenreFilter],
    override: Callable[..., object],
    query: str,
    holder: _ResidualHolder,
    body_ran: list[str],
) -> None:
    """An ``apply_async`` that awaits to another awaitable is refused, and that one is closed.

    Its body never ran, so the seal released it instead of awaiting an unbounded chain.
    """
    await library_models.Genre.objects.acreate(name="A")
    monkeypatch.setattr(sidecar, "apply_async", classmethod(override))
    _ASYNC_APPLY_CALLS.clear()

    payload = await _post_async_genres(query)

    assert _ASYNC_APPLY_CALLS, payload
    assert payload["data"] is None, payload
    _assert_async_rejection_message(
        json_str(payload, "errors", 0, "message"),
        f"{sidecar.__name__}.apply_async returned a residual awaitable value",
        ("expected a QuerySet.",),
    )
    _assert_residual_awaitable_disposed(holder, body_ran)


@pytest.mark.django_db(transaction=True)
async def test_connection_async_healthy_filter_apply_async_override_still_filters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``super()`` pass-through ``apply_async`` is ACCEPTED and the filtered page is served.

    The filter seal's positive control on the async-resolver connection: it
    rejects malformed results without rejecting a ``FilterSet`` that simply
    delegates, and the sentinel shows the served page came through
    ``apply_async``.
    """
    await _aseed_genres("Alpha", "Bravo", "Charlie")
    monkeypatch.setattr(
        GenreFilter,
        "apply_async",
        classmethod(_filter_override_async_passthrough),
    )

    _ASYNC_APPLY_CALLS.clear()

    payload = await _post_async_genres(_GENRE_ASYNC_CONNECTION_FILTER_QUERY)

    assert _ASYNC_APPLY_CALLS == ["filter-passthrough"], payload
    assert "errors" not in payload, payload
    names = [
        json_at(edge, "node", "name") for edge in json_list(payload, "data", "genres", "edges")
    ]
    assert names == ["Bravo"]


# =============================================================================
# Offset cursor decoding. ``utils/connections.py::decode_offset_cursor`` is the
# one validator of an ``after`` / ``before`` offset cursor; these rows drive it
# through every source shape a connection slices, under the default
# (``DEBUG=False``) error policy, so each rejection is asserted as the exact
# wire message a client reads.
# =============================================================================

#: The rows each cursor-decoding page is cut from: enough that a wrapped
#: negative slice is visibly wider than the ``max_page_size`` cap below.
_CURSOR_ROW_COUNT = 40

#: The cursor mounts, serving their schema for the request in flight (the same
#: per-test publication discipline as ``_ASYNC_MOUNT``).
_CURSOR_MOUNT = SchemaMount(
    __name__,
    "graphql-cursor/",
    async_route="graphql-cursor-async/",
)


def _cursor(payload: str) -> str:
    """An ``arrayconnection`` cursor carrying ``payload`` verbatim."""
    return relay.to_base64("arrayconnection", payload)


def _cursor_rows() -> list[library_models.Genre]:
    return list(library_models.Genre.objects.order_by("pk"))


def _list_genres(
    _root: object,
    _info: strawberry.Info[object, object],
) -> list[library_models.Genre]:
    return _cursor_rows()


def _tuple_genres(
    _root: object,
    _info: strawberry.Info[object, object],
) -> tuple[library_models.Genre, ...]:
    return tuple(_cursor_rows())


def _generator_genres(
    _root: object,
    _info: strawberry.Info[object, object],
) -> Generator[library_models.Genre, None, None]:
    return (genre for genre in _cursor_rows())


#: The text a consumer source or a hydrating column fails with. Shaped like what a
#: real exception carries by accident, so its absence from the body is a claim
#: about disclosure.
_SOURCE_SECRET = "internal tenant secret /srv/private/tenant-42.key"


def _failing_genres(error: Exception) -> Iterator[library_models.Genre]:
    """A consumer generator that fails on its first ``next``, the way a source lookup fails."""
    yield from ()
    raise error


def _key_error_genres(
    _root: object,
    _info: strawberry.Info[object, object],
) -> Iterator[library_models.Genre]:
    return _failing_genres(KeyError(_SOURCE_SECRET))


def _value_error_genres(
    _root: object,
    _info: strawberry.Info[object, object],
) -> Iterator[library_models.Genre]:
    return _failing_genres(ValueError(_SOURCE_SECRET))


class _TenantScopeMissingError(KeyError):
    """A project exception whose class name is itself something the client must not read."""


class _TenantScopedGenreQuerySet(models.QuerySet[library_models.Genre]):
    """A project ``QuerySet`` whose ``query`` resolves a tenant scope first, and fails to."""

    @property
    @override
    # basedpyright: the project shape under test, a ``query`` property that raises; the
    # checker rejects any property overriding a base class attribute
    def query(self) -> NoReturn:  # pyright: ignore[reportIncompatibleVariableOverride]
        raise _TenantScopeMissingError(_SOURCE_SECRET)


def _tenant_scoped_genres(
    _root: object,
    _info: strawberry.Info[object, object],
) -> _TenantScopedGenreQuerySet:
    return _TenantScopedGenreQuerySet(model=library_models.Genre)


def _unusable_id_book_genres(
    _root: object,
    _info: strawberry.Info[object, object],
) -> models.Manager[library_models.Genre]:
    # The idiom that skips reading the parent row: an unsaved instance carrying an id.
    # This one is not an integer, so the relation filter Django defers to the queryset's
    # first ``query`` read cannot be built.
    return library_models.Book(pk=_SOURCE_SECRET).genres


async def _async_list_genres(
    _root: object,
    _info: strawberry.Info[object, object],
) -> list[library_models.Genre]:
    return await sync_to_async(_cursor_rows)()


async def _async_tuple_genres(
    _root: object,
    _info: strawberry.Info[object, object],
) -> tuple[library_models.Genre, ...]:
    return tuple(await sync_to_async(_cursor_rows)())


async def _async_queryset_genres(
    _root: object,
    _info: strawberry.Info[object, object],
) -> models.QuerySet[library_models.Genre]:
    return library_models.Genre.objects.all()


def _book_ordered_genres(
    _root: object,
    _info: strawberry.Info[object, object],
) -> models.QuerySet[library_models.Genre]:
    """Genres ordered by a to-many relation: each genre repeats once per book."""
    return library_models.Genre.objects.order_by("books")


def _cursor_schema() -> DjangoSchema:
    """One consumer-resolver connection per source shape, capped at three rows a page.

    Built per request after the harness reload (see ``_ASYNC_MOUNT``). The
    ``max_page_size`` policy is the cap a wrapped negative slice would
    otherwise widen a page past. The failing sources (two generators, a project
    ``QuerySet`` whose ``query`` raises, a related manager whose deferred filter
    cannot be built) are plain ``def`` resolvers that fail before touching the
    database, so both mounts serve them.
    """
    importlib.import_module("config.schema")

    @strawberry.type
    class Query:
        list_genres = DjangoConnectionField(library_schema.GenreType, resolver=_list_genres)
        tuple_genres = DjangoConnectionField(library_schema.GenreType, resolver=_tuple_genres)
        generator_genres = DjangoConnectionField(
            library_schema.GenreType,
            resolver=_generator_genres,
        )
        async_list_genres = DjangoConnectionField(
            library_schema.GenreType,
            resolver=_async_list_genres,
        )
        async_tuple_genres = DjangoConnectionField(
            library_schema.GenreType,
            resolver=_async_tuple_genres,
        )
        async_queryset_genres = DjangoConnectionField(
            library_schema.GenreType,
            resolver=_async_queryset_genres,
        )
        book_ordered_genres = DjangoConnectionField(
            library_schema.GenreType,
            resolver=_book_ordered_genres,
        )
        key_error_genres = DjangoConnectionField(
            library_schema.GenreType,
            resolver=_key_error_genres,
        )
        value_error_genres = DjangoConnectionField(
            library_schema.GenreType,
            resolver=_value_error_genres,
        )
        tenant_scoped_genres = DjangoConnectionField(
            library_schema.GenreType,
            resolver=_tenant_scoped_genres,
        )
        unusable_id_book_genres = DjangoConnectionField(
            library_schema.GenreType,
            resolver=_unusable_id_book_genres,
        )

    return DjangoSchema(
        query=Query,
        config=strawberry_config(),
        resource_policy={"max_page_size": 3},
    )


# Appended here so the mounts sit beside the only rows that use them.
urlpatterns += _CURSOR_MOUNT.urlpatterns


def _cursor_page_query(field: str) -> str:
    return (
        "query($after: String, $before: String, $first: Int, $last: Int) {"
        f" {field}(after: $after, before: $before, first: $first, last: $last) {{"
        " edges { cursor node { name } } } }"
    )


def _post_local_sync(query: str, variables: JSONObject) -> JSONObject:
    with _CURSOR_MOUNT.serving(_cursor_schema()):
        return graphql_payload(query, variables=variables, url="/graphql-cursor/")


async def _post_local_async(query: str, variables: JSONObject) -> JSONObject:
    with _CURSOR_MOUNT.serving(await sync_to_async(_cursor_schema)()):
        result = await AsyncTestClient().query(
            query,
            variables=variables,
            assert_no_errors=False,
            url="/graphql-cursor-async/",
        )
    assert result.response.status_code == 200
    return response_json(result.response)


def _post_cursor_sync(field: str, variables: JSONObject) -> JSONObject:
    return _post_local_sync(_cursor_page_query(field), variables)


async def _post_cursor_async(field: str, variables: JSONObject) -> JSONObject:
    return await _post_local_async(_cursor_page_query(field), variables)


def _assert_cursor_rejected(payload: JSONObject, argument: str) -> None:
    assert payload["data"] is None, payload
    assert {json_at(error, "message") for error in json_list(payload, "errors")} == {
        f"Argument '{argument}' contains a non-existing value.",
    }, payload


#: ``(id, argument the cursor rides on, variables)``. ``before:-2, first:3``
#: would slice ``rows[0:-1]`` (39 of 40 rows past a three-row cap);
#: ``before:-2, last:2`` would serve the same 39 rows for a two-row ``last``;
#: ``after:-2`` decodes to start -1, which slices from the last row and mints
#: an ``arrayconnection:-1`` cursor for it.
_NEGATIVE_CURSOR_ROWS = [
    ("before-first", "before", {"before": _cursor("-2"), "first": 3}),
    ("before-last", "before", {"before": _cursor("-2"), "last": 2}),
    ("after-no-page", "after", {"after": _cursor("-2")}),
    ("after-last", "after", {"after": _cursor("-2"), "last": 2}),
]


@pytest.mark.django_db
@pytest.mark.parametrize("field", ["listGenres", "tupleGenres"])
@pytest.mark.parametrize(
    ("argument", "variables"),
    [row[1:] for row in _NEGATIVE_CURSOR_ROWS],
    ids=[row[0] for row in _NEGATIVE_CURSOR_ROWS],
)
def test_negative_offset_cursor_on_a_sequence_resolver_is_a_cursor_error(
    field: str,
    argument: str,
    variables: JSONObject,
) -> None:
    """A list or tuple consumer resolver never serves a negative cursor as a wrapped slice."""
    library_models.Genre.objects.bulk_create(
        [library_models.Genre(name=f"g{index:02d}") for index in range(_CURSOR_ROW_COUNT)],
    )

    _assert_cursor_rejected(_post_cursor_sync(field, variables), argument)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("field", ["asyncListGenres", "asyncTupleGenres"])
@pytest.mark.parametrize(
    ("argument", "variables"),
    [row[1:] for row in _NEGATIVE_CURSOR_ROWS],
    ids=[row[0] for row in _NEGATIVE_CURSOR_ROWS],
)
async def test_negative_offset_cursor_on_an_async_sequence_resolver_is_a_cursor_error(
    field: str,
    argument: str,
    variables: JSONObject,
) -> None:
    """The async colour of the sequence-resolver rows, over ``/graphql-cursor-async/``."""
    await library_models.Genre.objects.abulk_create(
        [library_models.Genre(name=f"g{index:02d}") for index in range(_CURSOR_ROW_COUNT)],
    )

    _assert_cursor_rejected(await _post_cursor_async(field, variables), argument)


@pytest.mark.django_db
def test_negative_offset_cursor_on_a_generator_resolver_is_a_cursor_error() -> None:
    """A generator source is rejected with the package message, not ``islice``'s text."""
    library_models.Genre.objects.create(name="g00")

    payload = _post_cursor_sync("generatorGenres", {"after": _cursor("-2"), "first": 2})

    _assert_cursor_rejected(payload, "after")


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("argument", ["after", "before"])
async def test_negative_offset_cursor_on_an_async_queryset_resolver_is_a_cursor_error(
    argument: str,
) -> None:
    """A ``QuerySet`` from an async resolver gets the same message as the sync path.

    ``ListConnection`` slices an async-iterable source inside the coroutine it
    returns, so the cursor is decoded before that coroutine exists; otherwise
    Django's negative-index ``ValueError`` would surface as the policy's masked
    message.
    """
    await library_models.Genre.objects.acreate(name="g00")

    payload = await _post_cursor_async("asyncQuerysetGenres", {argument: _cursor("-2")})

    _assert_cursor_rejected(payload, argument)


_ROOT_GENRE_PAGE_QUERY = (
    "query($after: String, $before: String, $first: Int, $last: Int) {"
    " allLibraryGenresConnection(after: $after, before: $before, first: $first, last: $last) {"
    " edges { cursor node { name } } totalCount"
    " pageInfo { hasNextPage hasPreviousPage endCursor } } }"
)


@pytest.mark.django_db
def test_after_minus_one_on_the_root_connection_is_a_cursor_error() -> None:
    """``after:-1`` decodes to start 0; it is still a cursor no connection minted.

    The shipped root ``allLibraryGenresConnection`` (default resolver, ``QuerySet``
    source, ``totalCount`` variant) rejects it instead of serving page one.
    """
    library_models.Genre.objects.create(name="g00")

    payload = graphql_payload(
        _ROOT_GENRE_PAGE_QUERY,
        variables={"after": _cursor("-1"), "first": 2},
    )

    _assert_cursor_rejected(payload, "after")


#: ``(id, cursor)``: every shape that is not ``arrayconnection:<canonical index>``.
_MALFORMED_CURSOR_ROWS = [
    ("not-base64", "not-base64!"),
    ("no-colon", base64.b64encode(b"arrayconnection").decode()),
    ("foreign-prefix", relay.to_base64("GenreType", "1")),
    ("letters", _cursor("abc")),
    ("empty-index", _cursor("")),
    ("plus-sign", _cursor("+1")),
    ("negative-zero", _cursor("-0")),
    ("leading-zero", _cursor("01")),
    ("leading-space", _cursor(" 1")),
    ("trailing-newline", _cursor("1\n")),
    ("underscore", _cursor("1_0")),
    ("non-ascii-digit", _cursor(chr(0x0661))),  # ARABIC-INDIC DIGIT ONE
    ("digit-then-non-ascii-digit", _cursor("1" + chr(0x0661))),
    ("fullwidth-digit", _cursor(chr(0xFF11))),  # FULLWIDTH DIGIT ONE: int() reads it as 1
    ("superscript-digit", _cursor(chr(0x00B2))),  # SUPERSCRIPT TWO: str.isdigit, not int()
    ("five-thousand-digits", _cursor("9" * 5000)),
]


@pytest.mark.django_db
@pytest.mark.parametrize("argument", ["after", "before"])
@pytest.mark.parametrize(
    "cursor",
    [row[1] for row in _MALFORMED_CURSOR_ROWS],
    ids=[row[0] for row in _MALFORMED_CURSOR_ROWS],
)
def test_malformed_offset_cursor_is_a_cursor_error(argument: str, cursor: str) -> None:
    """Only the minted form decodes; every other cursor is one message, no parser text."""
    library_models.Genre.objects.create(name="g00")

    payload = graphql_payload(_ROOT_GENRE_PAGE_QUERY, variables={argument: cursor})

    _assert_cursor_rejected(payload, argument)


#: The planned nested window: the shipped schema installs the optimizer, so a
#: ``booksConnection`` under the root connection is one windowed ``library_book``
#: prefetch whenever its cursor decodes.
_NESTED_WINDOW_CURSOR_QUERY = (
    "query($after: String, $before: String) { allLibraryGenresConnection(first: 2) {"
    " edges { node { name booksConnection(after: $after, before: $before, first: 2) {"
    " edges { cursor node { title } } } } } } }"
)


@pytest.mark.django_db
@pytest.mark.parametrize("argument", ["after", "before"])
@pytest.mark.parametrize(
    "cursor",
    [row[1] for row in _MALFORMED_CURSOR_ROWS],
    ids=[row[0] for row in _MALFORMED_CURSOR_ROWS],
)
def test_malformed_offset_cursor_on_a_planned_nested_window_is_the_nested_fields_error(
    argument: str,
    cursor: str,
) -> None:
    """A cursor the decoder refuses plans no window and is the nested field's own cursor error.

    The planner declines the window for that argument payload (spec-033's
    error shapes), so no ``library_book`` statement runs and the root
    ``library_genre`` page is the only SQL; the per-parent pipeline then raises
    the cursor error at the nested field's path, not at the root field the
    planner runs under. A cursor in the minted form pages each parent through
    the one window statement.
    """
    shelf = library_models.Shelf.objects.create(
        code="A-1",
        topic="general",
        branch=library_models.Branch.objects.create(name="Central", city="Boston"),
    )
    for name in ("g00", "g01"):
        genre = library_models.Genre.objects.create(name=name)
        for title in (f"{name} one", f"{name} two"):
            library_models.Book.objects.create(title=title, shelf=shelf).genres.add(genre)
    with CaptureQueriesContext(connection) as control_queries:
        control = assert_graphql_success(
            _NESTED_WINDOW_CURSOR_QUERY,
            variables={argument: _cursor("0" if argument == "after" else "1")},
        )
    assert [
        [
            json_at(book, "node", "title")
            for book in json_list(edge, "node", "booksConnection", "edges")
        ]
        for edge in json_list(control, "allLibraryGenresConnection", "edges")
    ] == ([["g00 two"], ["g01 two"]] if argument == "after" else [["g00 one"], ["g01 one"]])
    control_book_reads = [
        query for query in control_queries.captured_queries if '"library_book"' in query["sql"]
    ]
    assert len(control_book_reads) == 1, control_queries.captured_queries

    with CaptureQueriesContext(connection) as queries:
        payload = graphql_payload(_NESTED_WINDOW_CURSOR_QUERY, variables={argument: cursor})

    _assert_cursor_rejected(payload, argument)
    assert [json_at(error, "path") for error in json_list(payload, "errors")] == [
        [
            "allLibraryGenresConnection",
            "edges",
            0,
            "node",
            "booksConnection",
        ],
    ], payload
    statements = captured_sql(queries)
    assert table_reads(statements, "library_genre") == {"library_genre": 1}, statements
    assert tables_named(statements, "library_book", "library_book_genres") == [], statements


#: A nested connection under a root connection, one row per cursor fork: the
#: offset ``booksConnection`` (``GenreType``) and the keyset ``issuesConnection``
#: (``PeriodicalType``, ``IssueType.Meta.cursor_field``), with the root and nested fields
#: and the root and child tables.
_NESTED_PAIR_QUERIES = {
    "offset": (
        (
            "{ allLibraryGenresConnection(first: 2) { edges { node { name "
            "booksConnection(%s) { edges { node { title } } } } } } }"
        ),
        "allLibraryGenresConnection",
        "booksConnection",
        '"library_genre"',
        '"library_book"',
    ),
    "keyset": (
        (
            "{ allLibraryPeriodicalsConnection(first: 2) { edges { node { name "
            "issuesConnection(%s) { edges { node { title } } } } } } }"
        ),
        "allLibraryPeriodicalsConnection",
        "issuesConnection",
        '"library_periodical"',
        '"library_issue"',
    ),
}


@pytest.mark.django_db
@pytest.mark.parametrize("arguments", ["first: 3, last: 1", "last: 1, first: 3"])
@pytest.mark.parametrize("fork", ["offset", "keyset"])
def test_first_with_last_on_a_nested_connection_plans_no_window(fork: str, arguments: str) -> None:
    """``first`` with ``last`` on a nested connection fetches no child row, in either order.

    The pair is malformed pagination: the window derivation refuses it as the
    resolver does, so the planner plans no window and the per-parent pipeline
    raises the mutual-exclusivity error before it reads a row. The root page is
    the only SQL, so nothing is fetched beyond what the request's
    ``max_collection_cost`` charge counted for the selection. A ``first``-only
    page is the positive control: one window statement serves every parent.
    """
    shelf = library_models.Shelf.objects.create(
        code="A-1",
        topic="general",
        branch=library_models.Branch.objects.create(name="Central", city="Boston"),
    )
    for index in range(2):
        genre = library_models.Genre.objects.create(name=f"g{index}")
        periodical = library_models.Periodical.objects.create(name=f"p{index}")
        for number in range(3):
            book = library_models.Book.objects.create(title=f"g{index}-{number}", shelf=shelf)
            book.genres.add(genre)
            library_models.Issue.objects.create(
                periodical=periodical,
                number=number,
                title=f"p{index}-{number}",
            )
    query, root_field, field, root_table, child_table = _NESTED_PAIR_QUERIES[fork]
    with CaptureQueriesContext(connection) as control_queries:
        assert_graphql_success(query % "first: 3")
    control_reads = [
        entry["sql"] for entry in control_queries.captured_queries if child_table in entry["sql"]
    ]
    assert len(control_reads) == 1, control_queries.captured_queries
    assert "_dst_row_number" in control_reads[0]

    with CaptureQueriesContext(connection) as queries:
        payload = graphql_payload(query % arguments)

    assert payload == {
        "data": None,
        "errors": [
            {
                "message": (
                    "Connection arguments `first` and `last` are mutually exclusive; "
                    "supply only one."
                ),
                "locations": [{"line": 1, "column": query.index(field) + 1}],
                "path": [
                    root_field,
                    "edges",
                    0,
                    "node",
                    field,
                ],
                "extensions": {"code": "PAGINATION_INVALID"},
            },
        ],
    }, payload
    statements = [entry["sql"] for entry in queries.captured_queries]
    assert len([sql for sql in statements if f"FROM {root_table}" in sql]) == 1, statements
    assert [sql for sql in statements if child_table in sql] == [], statements


def _root_genre_payload(variables: JSONObject) -> JSONObject:
    return graphql_payload(_ROOT_GENRE_PAGE_QUERY, variables=variables)


def _list_genre_payload(variables: JSONObject) -> JSONObject:
    return _post_cursor_sync("listGenres", variables)


#: The two source shapes the index bound is read on: a ``QuerySet`` (SQL
#: ``OFFSET``) behind the shipped root connection and a list consumer resolver
#: (Python slicing).
_BOUND_SOURCES: dict[str, Callable[[JSONObject], JSONObject]] = {
    "root-queryset": _root_genre_payload,
    "list-resolver": _list_genre_payload,
}


@pytest.mark.django_db
@pytest.mark.parametrize("argument", ["after", "before"])
@pytest.mark.parametrize("source", list(_BOUND_SOURCES))
def test_offset_cursor_index_sys_maxsize_is_a_cursor_error(source: str, argument: str) -> None:
    """``sys.maxsize`` is past the largest index a row can have, so it is no cursor.

    ``SliceMetadata`` reserves ``sys.maxsize`` as its unbounded-end sentinel and
    ``after`` adds one, so on a ``QuerySet`` this index would ask SQLite for an
    ``OFFSET`` past 64 bits.
    """
    library_models.Genre.objects.create(name="Alpha")

    payload = _BOUND_SOURCES[source]({argument: _cursor(str(sys.maxsize)), "first": 2})

    _assert_cursor_rejected(payload, argument)


@pytest.mark.django_db
@pytest.mark.parametrize("source", list(_BOUND_SOURCES))
def test_offset_cursor_index_below_sys_maxsize_is_an_ordinary_cursor(source: str) -> None:
    """The largest accepted index pages like any cursor past the last row.

    ``after: sys.maxsize - 1`` is an empty past-the-end page and
    ``before: sys.maxsize - 1`` bounds nothing, so it serves the first page.
    """
    for name in ("Alpha", "Bravo", "Charlie"):
        library_models.Genre.objects.create(name=name)
    largest = _cursor(str(sys.maxsize - 1))

    past_end = _BOUND_SOURCES[source]({"after": largest, "first": 2})
    before_end = _BOUND_SOURCES[source]({"before": largest, "first": 2})

    assert "errors" not in past_end, past_end
    assert "errors" not in before_end, before_end
    (past_end_page,) = json_object(past_end, "data").values()
    (before_end_page,) = json_object(before_end, "data").values()
    assert json_at(past_end_page, "edges") == []
    assert [json_at(edge, "node", "name") for edge in json_list(before_end_page, "edges")] == [
        "Alpha",
        "Bravo",
    ]


#: ``(id, variables, rows the engine is handed)`` for a page under a ``cap``-row
#: bound: ``last: 0`` is the ``first: 0`` page and no page argument is the
#: ``first: <cap>`` page, so each row's page size is what decides which cursor
#: ends its page on ``SliceMetadata``'s ``sys.maxsize`` sentinel.
_PAST_END_PAGE_ROWS: list[tuple[str, Callable[[int], JSONObject], Callable[[int], int]]] = [
    ("first-0", lambda _cap: {"first": 0}, lambda _cap: 0),
    ("first-2", lambda _cap: {"first": 2}, lambda _cap: 2),
    ("first-cap", lambda cap: {"first": cap}, lambda cap: cap),
    ("last-0", lambda _cap: {"last": 0}, lambda _cap: 0),
    ("no-page", lambda _cap: {}, lambda cap: cap),
]

#: ``(id, cursor index for a page of ``size`` rows)``: the largest accepted index,
#: and the index whose page ends exactly on ``sys.maxsize``.
_PAST_END_CURSORS: dict[str, Callable[[int], int]] = {
    "largest-index": lambda _size: sys.maxsize - 1,
    "page-ends-on-sentinel": lambda size: sys.maxsize - 1 - size,
}

_PAST_END_PAGE_INFO = {
    "hasNextPage": False,
    "hasPreviousPage": True,
    "startCursor": None,
    "endCursor": None,
}

_PAGE_INFO_QUERY = (
    "query($after: String, $before: String, $first: Int, $last: Int) {"
    " %s(after: $after, before: $before, first: $first, last: $last) {"
    " edges { cursor } pageInfo { hasNextPage hasPreviousPage startCursor endCursor } } }"
)

#: The sources a past-the-end page is read on, each with the cap its page is bounded by:
#: the shipped root ``QuerySet`` (the default ``max_page_size``) and the cursor mounts'
#: list, tuple and generator resolvers (three rows).
_PAST_END_SOURCES: dict[str, tuple[int, Callable[[JSONObject], JSONObject]]] = {
    "root-queryset": (
        100,
        lambda v: graphql_payload(_PAGE_INFO_QUERY % "allLibraryGenresConnection", variables=v),
    ),
    "list-resolver": (3, lambda v: _post_local_sync(_PAGE_INFO_QUERY % "listGenres", v)),
    "tuple-resolver": (3, lambda v: _post_local_sync(_PAGE_INFO_QUERY % "tupleGenres", v)),
    "generator-resolver": (3, lambda v: _post_local_sync(_PAGE_INFO_QUERY % "generatorGenres", v)),
}


def _page_of(payload: JSONObject) -> JSONObject:
    assert "errors" not in payload, payload
    (page,) = json_object(payload, "data").values()
    return json_object(page)


@pytest.mark.django_db
@pytest.mark.parametrize("before", [None, ""], ids=["no-before", "empty-before"])
@pytest.mark.parametrize("cursor", list(_PAST_END_CURSORS))
@pytest.mark.parametrize(
    ("variables", "size"),
    [row[1:] for row in _PAST_END_PAGE_ROWS],
    ids=[row[0] for row in _PAST_END_PAGE_ROWS],
)
@pytest.mark.parametrize("source", list(_PAST_END_SOURCES))
def test_offset_cursor_near_sys_maxsize_serves_the_past_the_end_page(
    source: str,
    variables: Callable[[int], JSONObject],
    size: Callable[[int], int],
    cursor: str,
    before: str | None,
) -> None:
    """Each index past the last row is the empty page under ``first``, ``last: 0`` or none.

    The cursor whose page would end on ``sys.maxsize`` (``SliceMetadata``'s
    last-only sentinel) and the largest accepted index (whose overfetch passes
    the bound ``itertools.islice`` accepts) are both the page an ordinary
    past-the-end cursor serves, in the one ``library_genre`` statement every
    source runs (the root ``QuerySet``'s slice, each resolver's list read). A
    ``before: ""`` is no bound, as in the engine, so it pages the same.
    """
    for name in ("Alpha", "Bravo", "Charlie"):
        library_models.Genre.objects.create(name=name)
    cap, post = _PAST_END_SOURCES[source]
    index = _PAST_END_CURSORS[cursor](size(cap))
    page = {**variables(cap), **({} if before is None else {"before": before})}

    with CaptureQueriesContext(connection) as ordinary_queries:
        ordinary = _page_of(post({"after": _cursor("5"), **page}))
    with CaptureQueriesContext(connection) as past_end_queries:
        past_end = _page_of(post({"after": _cursor(str(index)), **page}))

    assert past_end["edges"] == []
    assert past_end["pageInfo"] == _PAST_END_PAGE_INFO
    assert past_end == ordinary
    past_end_sql = captured_sql(past_end_queries)
    ordinary_sql = captured_sql(ordinary_queries)
    assert table_reads(past_end_sql, "library_genre") == {"library_genre": 1}, past_end_sql
    assert table_reads(ordinary_sql, "library_genre") == {"library_genre": 1}, ordinary_sql


@pytest.mark.django_db
@pytest.mark.parametrize("source", list(_PAST_END_SOURCES))
def test_offset_cursor_interval_near_sys_maxsize_pages_like_any_interval(source: str) -> None:
    """An ``after`` + ``before`` interval near ``sys.maxsize`` slices from the client's own start.

    ``after: sys.maxsize - 1, before: sys.maxsize - 1`` is the same empty
    interval as ``after: 5, before: 5``, with the same ``pageInfo``.
    """
    for name in ("Alpha", "Bravo", "Charlie"):
        library_models.Genre.objects.create(name=name)
    _cap, post = _PAST_END_SOURCES[source]
    largest = _cursor(str(sys.maxsize - 1))
    ordinary = _cursor("5")

    near_end = _page_of(post({"after": largest, "before": largest, "first": 2}))

    assert near_end["edges"] == []
    assert near_end == _page_of(post({"after": ordinary, "before": ordinary, "first": 2}))


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("cursor", list(_PAST_END_CURSORS))
@pytest.mark.parametrize(
    ("variables", "size"),
    [row[1:] for row in _PAST_END_PAGE_ROWS],
    ids=[row[0] for row in _PAST_END_PAGE_ROWS],
)
@pytest.mark.parametrize("field", ["asyncListGenres", "asyncQuerysetGenres"])
async def test_async_offset_cursor_near_sys_maxsize_serves_the_past_the_end_page(
    field: str,
    variables: Callable[[int], JSONObject],
    size: Callable[[int], int],
    cursor: str,
) -> None:
    """The async colour of the past-the-end rows, over ``/graphql-cursor-async/``.

    The page is read without a statement count: the async resolvers query on an
    executor thread whose connection ``CaptureQueriesContext`` cannot see.
    """
    for name in ("Alpha", "Bravo", "Charlie"):
        await library_models.Genre.objects.acreate(name=name)
    index = _PAST_END_CURSORS[cursor](size(3))
    query = _PAGE_INFO_QUERY % field

    ordinary = _page_of(await _post_local_async(query, {"after": _cursor("5"), **variables(3)}))
    past_end = _page_of(
        await _post_local_async(query, {"after": _cursor(str(index)), **variables(3)}),
    )

    assert past_end["edges"] == []
    assert past_end["pageInfo"] == _PAST_END_PAGE_INFO
    assert past_end == ordinary


_NESTED_PAST_END_QUERY = (
    "query($after: String, $first: Int, $last: Int) { listGenres { edges { node { name"
    " booksConnection(after: $after, first: $first, last: $last) {"
    " edges { cursor } pageInfo { hasNextPage hasPreviousPage startCursor endCursor } } } } } }"
)


@pytest.mark.django_db
@pytest.mark.parametrize("cursor", list(_PAST_END_CURSORS))
@pytest.mark.parametrize(
    ("variables", "size"),
    [row[1:] for row in _PAST_END_PAGE_ROWS],
    ids=[row[0] for row in _PAST_END_PAGE_ROWS],
)
def test_nested_per_parent_offset_cursor_near_sys_maxsize_serves_the_past_the_end_page(
    variables: Callable[[int], JSONObject],
    size: Callable[[int], int],
    cursor: str,
) -> None:
    """A nested connection under a list resolver pages each parent per parent, past the end too.

    The parents come from a consumer list, so no window is planned and each
    ``booksConnection`` slices its own related manager (one ``library_book``
    statement per parent).
    """
    branch = library_models.Branch.objects.create(name="Central", city="Boston")
    shelf = library_models.Shelf.objects.create(code="A-1", topic="Fiction", branch=branch)
    for name in ("Alpha", "Bravo"):
        genre = library_models.Genre.objects.create(name=name)
        for title in (f"{name} one", f"{name} two"):
            library_models.Book.objects.create(title=title, shelf=shelf).genres.add(genre)
    index = _PAST_END_CURSORS[cursor](size(3))

    with CaptureQueriesContext(connection) as queries:
        payload = _post_local_sync(
            _NESTED_PAST_END_QUERY,
            {"after": _cursor(str(index)), **variables(3)},
        )

    edges = json_list(_page_of(payload), "edges")
    assert [json_at(edge, "node") for edge in edges] == [
        {"name": name, "booksConnection": {"edges": [], "pageInfo": _PAST_END_PAGE_INFO}}
        for name in ("Alpha", "Bravo")
    ]
    statements = captured_sql(queries)
    assert table_reads(statements, "library_genre", "library_book") == {
        "library_genre": 1,
        "library_book": 2,
    }, statements


#: The unbounded-cap mount, serving its schema for the request in flight.
_UNBOUNDED_MOUNT = SchemaMount(__name__, "graphql-cursor-unbounded/")


def _unbounded_cap_schema() -> DjangoSchema:
    """A root ``QuerySet`` and a generator resolver whose page bound is the largest a policy takes.

    ``relay_max_results`` and ``max_page_size`` both at ``MAX_RESOURCE_BOUND``
    (``sys.maxsize``), so a page with no page argument is ``first: sys.maxsize``
    and ends on ``SliceMetadata``'s sentinel with no cursor at all.
    """
    importlib.import_module("config.schema")

    @strawberry.type
    class Query:
        genres = DjangoConnectionField(library_schema.GenreType)
        generator_genres = DjangoConnectionField(
            library_schema.GenreType,
            resolver=_generator_genres,
        )

    return DjangoSchema(
        query=Query,
        config=strawberry_config(relay_max_results=MAX_RESOURCE_BOUND),
        resource_policy={
            "max_page_size": MAX_RESOURCE_BOUND,
            "max_collection_cost": MAX_RESOURCE_BOUND,
        },
    )


urlpatterns += _UNBOUNDED_MOUNT.urlpatterns


@pytest.mark.django_db
@pytest.mark.parametrize("after", [None, "0"], ids=["no-cursor", "after-first-row"])
@pytest.mark.parametrize("field", ["genres", "generatorGenres"])
def test_page_bound_of_sys_maxsize_serves_every_row(field: str, after: str | None) -> None:
    """A page bounded only by ``sys.maxsize`` serves every remaining row and ends there.

    With no page argument the page is ``first: sys.maxsize``: from the first
    row its end is the engine's last-only sentinel, and from the second its
    overfetch passes the bound ``itertools.islice`` and a 64-bit SQL ``LIMIT``
    accept. Either source reads the rows in one ``library_genre`` statement.
    """
    for name in ("Alpha", "Bravo", "Charlie"):
        library_models.Genre.objects.create(name=name)
    with (
        _UNBOUNDED_MOUNT.serving(_unbounded_cap_schema()),
        CaptureQueriesContext(connection) as queries,
    ):
        payload = graphql_payload(
            _PAGE_INFO_QUERY.replace("cursor }", "cursor node { name } }") % field,
            variables={"after": None if after is None else _cursor(after)},
            url="/graphql-cursor-unbounded/",
        )

    start = 0 if after is None else 1
    cursors = [_cursor(str(index)) for index in range(start, 3)]
    assert _page_of(payload) == {
        "edges": [
            {"cursor": cursor, "node": {"name": name}}
            for cursor, name in zip(cursors, ["Alpha", "Bravo", "Charlie"][start:], strict=True)
        ],
        "pageInfo": {
            "hasNextPage": False,
            "hasPreviousPage": after is not None,
            "startCursor": cursors[0],
            "endCursor": cursors[-1],
        },
    }
    statements = captured_sql(queries)
    assert table_reads(statements, "library_genre") == {"library_genre": 1}, statements


#: ``(id, variables, indexes the page serves, hasPreviousPage)`` over three genres: a page
#: asking ``last`` with no ``before``. ``hasPreviousPage`` answers whether ``last`` trimmed
#: a row past ``after``, so a page serving the whole remainder says ``False``.
_LAST_PAGE_ROWS: list[tuple[str, JSONObject, list[int], bool]] = [
    (
        "last",
        {"last": 2},
        [1, 2],
        True,
    ),
    (
        "last-whole-set",
        {"last": 3},
        [0, 1, 2],
        False,
    ),
    (
        "after-trimmed",
        {"after": _cursor("0"), "last": 1},
        [2],
        True,
    ),
    (
        "after-remainder",
        {"after": _cursor("0"), "last": 2},
        [1, 2],
        False,
    ),
    (
        "after-over-remainder",
        {"after": _cursor("1"), "last": 3},
        [2],
        False,
    ),
    (
        "after-last-row",
        {"after": _cursor("2"), "last": 2},
        [],
        False,
    ),
    (
        "after-past-end",
        {"after": _cursor("9"), "last": 2},
        [],
        False,
    ),
    (
        "empty-before",
        {"before": "", "last": 2},
        [1, 2],
        True,
    ),
]

_LAST_PAGE_NAMES = ["Alpha", "Bravo", "Charlie"]


def _last_page(indexes: list[int], *, has_previous: bool) -> JSONObject:
    """Return the page serving ``indexes`` of ``_LAST_PAGE_NAMES``."""
    return {
        "edges": [
            {"cursor": _cursor(str(index)), "node": {"name": _LAST_PAGE_NAMES[index]}}
            for index in indexes
        ],
        "pageInfo": {
            "hasNextPage": False,
            "hasPreviousPage": has_previous,
            "endCursor": _cursor(str(indexes[-1])) if indexes else None,
        },
    }


@pytest.mark.django_db
@pytest.mark.parametrize("selects_count", [False, True], ids=["page", "page-and-total"])
@pytest.mark.parametrize(
    ("variables", "indexes", "has_previous"),
    [row[1:] for row in _LAST_PAGE_ROWS],
    ids=[row[0] for row in _LAST_PAGE_ROWS],
)
def test_last_page_without_before_reads_only_its_rows(
    *,
    variables: JSONObject,
    indexes: list[int],
    has_previous: bool,
    selects_count: bool,
) -> None:
    """``last`` with no ``before`` costs one ``COUNT`` and at most one ``LIMIT``ed read.

    ``totalCount`` reuses the page's count. A cursor past the count is checked against a
    second one, over the ordered rows. The engine alone would read every row past
    ``after`` to keep the final ones.
    """
    for name in _LAST_PAGE_NAMES:
        library_models.Genre.objects.create(name=name)
    query = _ROOT_GENRE_PAGE_QUERY
    expected = _last_page(indexes, has_previous=has_previous)
    if selects_count:
        expected["totalCount"] = len(_LAST_PAGE_NAMES)
    else:
        query = query.replace(" totalCount", "")

    with CaptureQueriesContext(connection) as queries:
        payload = graphql_payload(query, variables=variables)

    assert payload == {"data": {"allLibraryGenresConnection": expected}}, payload
    counts = [sql for sql in captured_sql(queries) if "COUNT(" in sql]
    reads = [sql for sql in captured_sql(queries) if "COUNT(" not in sql]
    past_count = variables.get("after") == _cursor("9")
    assert table_reads(counts, "library_genre") == {"library_genre": 1 + past_count}, counts
    assert len(reads) <= 1, reads
    assert all(" LIMIT " in sql for sql in reads), reads


@pytest.mark.django_db
def test_last_page_over_an_empty_set_is_empty() -> None:
    """An empty source counts zero and serves the empty page."""
    payload = graphql_payload(_ROOT_GENRE_PAGE_QUERY, variables={"last": 2})

    assert payload == {
        "data": {
            "allLibraryGenresConnection": {**_last_page([], has_previous=False), "totalCount": 0},
        },
    }, payload


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("field", ["asyncListGenres", "asyncQuerysetGenres"])
@pytest.mark.parametrize(
    ("variables", "indexes", "has_previous"),
    [row[1:] for row in _LAST_PAGE_ROWS],
    ids=[row[0] for row in _LAST_PAGE_ROWS],
)
async def test_async_last_page_without_before_matches_a_list_source(
    *,
    field: str,
    variables: JSONObject,
    indexes: list[int],
    has_previous: bool,
) -> None:
    """A counted ``QuerySet`` page answers what the engine's own slice of a list answers."""
    for name in _LAST_PAGE_NAMES:
        await library_models.Genre.objects.acreate(name=name)

    payload = await _post_local_async(
        _ROOT_GENRE_PAGE_QUERY.replace("allLibraryGenresConnection", field).replace(
            " totalCount",
            "",
        ),
        variables,
    )

    assert payload == {
        "data": {field: _last_page(indexes, has_previous=has_previous)},
    }, payload


#: ``(id, variables, indexes the page serves, hasPreviousPage)`` over ``_REPEATED_GENRES``.
#: ``after-third`` starts past the two genres ``count()`` answers.
_REPEATED_LAST_PAGE_ROWS: list[tuple[str, JSONObject, list[int], bool]] = [
    (
        "last",
        {"last": 2},
        [2, 3],
        True,
    ),
    (
        "after-first",
        {"after": _cursor("0"), "last": 3},
        [1, 2, 3],
        False,
    ),
    (
        "after-third",
        {"after": _cursor("2"), "last": 2},
        [3],
        False,
    ),
]

#: The genre of each book in creation order: the rows ``_book_ordered_genres`` serves.
_REPEATED_GENRES = [
    "Alpha",
    "Bravo",
    "Alpha",
    "Alpha",
]


def _seed_repeated_genres() -> None:
    """Two genres over four books, so an order by ``books`` returns four rows."""
    shelf = library_models.Shelf.objects.create(
        code="A-1",
        topic="Fiction",
        branch=library_models.Branch.objects.create(name="Central", city="Boston"),
    )
    genres = {name: library_models.Genre.objects.create(name=name) for name in ("Alpha", "Bravo")}
    for index, name in enumerate(_REPEATED_GENRES):
        book = library_models.Book.objects.create(title=f"Book {index}", shelf=shelf)
        book.genres.add(genres[name])


def _repeated_page(indexes: list[int], *, has_previous: bool) -> JSONObject:
    """The response serving ``indexes`` of the four rows, counting the two genres."""
    page = {
        "edges": [
            {"cursor": _cursor(str(index)), "node": {"name": _REPEATED_GENRES[index]}}
            for index in indexes
        ],
        "totalCount": 2,
        "pageInfo": {
            "hasNextPage": False,
            "hasPreviousPage": has_previous,
            "endCursor": _cursor("3"),
        },
    }
    return {"data": {"bookOrderedGenres": page}}


_REPEATED_PAGE_QUERY = _ROOT_GENRE_PAGE_QUERY.replace(
    "allLibraryGenresConnection",
    "bookOrderedGenres",
)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("variables", "indexes", "has_previous"),
    [row[1:] for row in _REPEATED_LAST_PAGE_ROWS],
    ids=[row[0] for row in _REPEATED_LAST_PAGE_ROWS],
)
def test_last_page_under_a_row_repeating_order_ends_at_the_last_row(
    *,
    variables: JSONObject,
    indexes: list[int],
    has_previous: bool,
) -> None:
    """``count()`` misses the rows a to-many order repeats; the page still ends at the last one."""
    _seed_repeated_genres()

    with CaptureQueriesContext(connection) as queries:
        payload = _post_local_sync(_REPEATED_PAGE_QUERY, variables)

    assert payload == _repeated_page(indexes, has_previous=has_previous), payload
    reads = [sql for sql in captured_sql(queries) if "COUNT(" not in sql]
    assert all(" LIMIT " in sql for sql in reads), reads


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("variables", "indexes", "has_previous"),
    [row[1:] for row in _REPEATED_LAST_PAGE_ROWS],
    ids=[row[0] for row in _REPEATED_LAST_PAGE_ROWS],
)
async def test_async_last_page_under_a_row_repeating_order_ends_at_the_last_row(
    *,
    variables: JSONObject,
    indexes: list[int],
    has_previous: bool,
) -> None:
    """The async colour of the row-repeating pages, over ``/graphql-cursor-async/``."""
    await sync_to_async(_seed_repeated_genres)()

    payload = await _post_local_async(_REPEATED_PAGE_QUERY, variables)

    assert payload == _repeated_page(indexes, has_previous=has_previous), payload


_MINTED_PAGE_QUERY = (
    "query($after: String, $first: Int) {"
    " %s(after: $after, first: $first) {"
    " edges { cursor node { name } } pageInfo { hasPreviousPage endCursor } } }"
)

#: The source shapes a minted cursor pages: the shipped root ``QuerySet`` (SQL
#: ``OFFSET``) and the cursor mounts' list and tuple resolvers (Python slicing).
_MINTED_SOURCES: dict[str, Callable[[JSONObject], JSONObject]] = {
    "root-queryset": lambda v: graphql_payload(
        _MINTED_PAGE_QUERY % "allLibraryGenresConnection",
        variables=v,
    ),
    "list-resolver": lambda v: _post_local_sync(_MINTED_PAGE_QUERY % "listGenres", v),
    "tuple-resolver": lambda v: _post_local_sync(_MINTED_PAGE_QUERY % "tupleGenres", v),
}


@pytest.mark.django_db
@pytest.mark.parametrize("source", list(_MINTED_SOURCES))
def test_minted_offset_cursors_still_page(source: str) -> None:
    """The positive controls on each source shape: index 0, a minted cursor, an empty cursor.

    ``arrayconnection:0`` is canonical and pages past the first row; the
    ``endCursor`` the first page mints opens the second page; ``after: ""`` is
    absent (the engine's truthiness), so it serves page one.
    """
    for name in (
        "Alpha",
        "Bravo",
        "Charlie",
        "Delta",
    ):
        library_models.Genre.objects.create(name=name)

    post = _MINTED_SOURCES[source]
    first_page = _page_of(post({"first": 2}))
    after_zero = _page_of(post({"after": _cursor("0"), "first": 2}))
    second_page = _page_of(
        post({"after": json_at(first_page, "pageInfo", "endCursor"), "first": 2}),
    )
    empty_after = _page_of(post({"after": "", "first": 2}))

    names = [json_at(edge, "node", "name") for edge in json_list(first_page, "edges")]
    assert names == ["Alpha", "Bravo"]
    assert [json_at(edge, "node", "name") for edge in json_list(after_zero, "edges")] == [
        "Bravo",
        "Charlie",
    ]
    assert json_at(after_zero, "pageInfo", "hasPreviousPage") is True
    assert [json_at(edge, "node", "name") for edge in json_list(second_page, "edges")] == [
        "Charlie",
        "Delta",
    ]
    assert json_at(second_page, "edges", 0, "cursor") == _cursor("2")
    assert empty_after == first_page


#: ``(id, variables, message)``: one row per ``first`` / ``last`` bound message,
#: under the mounts' three-row ``max_page_size``.
_PAGE_BOUND_ROWS = [
    ("first-negative", {"first": -1}, "Argument 'first' must be a non-negative integer."),
    ("first-over-cap", {"first": 4}, "Argument 'first' cannot be higher than 3."),
    ("last-negative", {"last": -1}, "Argument 'last' must be a non-negative integer."),
    ("last-over-cap", {"last": 4}, "Argument 'last' cannot be higher than 3."),
]


def _assert_rejected_with(payload: JSONObject, message: str) -> None:
    assert payload["data"] is None, payload
    assert [json_at(error, "message") for error in json_list(payload, "errors")] == [message], (
        payload
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("variables", "message"),
    [row[1:] for row in _PAGE_BOUND_ROWS],
    ids=[row[0] for row in _PAGE_BOUND_ROWS],
)
def test_offset_page_bound_is_the_exact_pagination_message(
    variables: JSONObject,
    message: str,
) -> None:
    """Each page-size rejection reaches a ``DEBUG=False`` client as its own exact message."""
    library_models.Genre.objects.create(name="g00")

    _assert_rejected_with(_post_cursor_sync("listGenres", variables), message)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("variables", "message"),
    [row[1:] for row in _PAGE_BOUND_ROWS],
    ids=[row[0] for row in _PAGE_BOUND_ROWS],
)
async def test_async_offset_page_bound_is_the_exact_pagination_message(
    variables: JSONObject,
    message: str,
) -> None:
    """The async colour of the page-size rows, over ``/graphql-cursor-async/``."""
    await library_models.Genre.objects.acreate(name="g00")

    _assert_rejected_with(await _post_cursor_async("asyncListGenres", variables), message)


# =============================================================================
# Source and hydration failures are masked, never pagination messages. Only the
# package's own argument validation constructs a client-facing pagination
# error; an exception a consumer source or a hydrating row raises inside the
# slicer travels as itself, and the default (``DEBUG=False``) error policy
# masks it.
# =============================================================================

#: 32 lowercase hex characters and nothing else - the pinned correlation id shape.
_CORRELATION_ID = re.compile(r"\A[0-9a-f]{32}\Z")


def _assert_masked(payload: JSONObject) -> None:
    """The policy's masked shape on every error, with the exception's text nowhere in the body.

    One error per failing parent: a nullable nested connection fails once per
    parent, a non-null one once for the whole list, so the count is not the claim.
    """
    assert payload["errors"], payload
    for error in json_list(payload, "errors"):
        assert json_at(error, "message") == DEFAULT_ERROR_POLICY.message, error
        correlation_id = json_str(
            error,
            "extensions",
            DEFAULT_ERROR_POLICY.correlation_extension_key,
        )
        assert _CORRELATION_ID.fullmatch(correlation_id), error
    body = json.dumps(payload)
    assert _SOURCE_SECRET not in body, body
    assert "tenant-42" not in body, body


def _fail_hydrating(
    monkeypatch: pytest.MonkeyPatch,
    model: type[models.Model],
    field_name: str,
) -> None:
    """Make every fetched row of ``model`` fail to hydrate ``field_name`` while ``monkeypatch`` holds.

    A field-level ``from_db_value`` is the converter Django runs on each fetched
    value of that column, on every database vendor, so the failure is raised
    while the slicer iterates rows - exactly where a corrupt stored value fails -
    without writing anything un-hydratable to the database.
    """

    def from_db_value(_value: object, _expression: object, _connection: object) -> object:
        raise ValueError(_SOURCE_SECRET)

    monkeypatch.setattr(
        model._meta.get_field(field_name),
        "from_db_value",
        from_db_value,
        raising=False,
    )


def _assert_served(payload: JSONObject, *values: str) -> None:
    """The unpatched control: the same request serves its rows, so the path is live."""
    assert "errors" not in payload, payload
    body = json.dumps(payload["data"])
    for value in values:
        assert json.dumps(value) in body, payload


#: ``(genre, book)`` pairs the nested rows read: TWO parents, so a planned window
#: (one ``library_book`` statement for both) and the per-parent pipeline (one per
#: parent) are told apart by statement count.
_NESTED_ROWS = (("g00", "Dune"), ("g01", "Emma"))


def _shelve_nested_rows() -> None:
    branch = library_models.Branch.objects.create(name="Central", city="Boston")
    shelf = library_models.Shelf.objects.create(code="A-1", topic="general", branch=branch)
    for genre_name, title in _NESTED_ROWS:
        book = library_models.Book.objects.create(title=title, shelf=shelf)
        book.genres.add(library_models.Genre.objects.create(name=genre_name))


_ROOT_HYDRATION_QUERY = "{ allLibraryGenresConnection(first: 2) { edges { node { name } } } }"


@pytest.mark.django_db
def test_a_root_row_that_fails_to_hydrate_is_masked() -> None:
    """A row failing to hydrate on the shipped root connection is masked over ``/graphql/``.

    The failure is raised inside Strawberry's ``ListConnection`` slicer; it is
    the row's exception, not the client's argument, so the client reads the
    policy message rather than the converter's text.
    """
    library_models.Genre.objects.create(name="g00")
    _assert_served(graphql_payload(_ROOT_HYDRATION_QUERY), "g00")
    with pytest.MonkeyPatch.context() as monkeypatch:
        _fail_hydrating(monkeypatch, library_models.Genre, "name")
        payload = graphql_payload(_ROOT_HYDRATION_QUERY)

    _assert_masked(payload)


@pytest.mark.django_db(transaction=True)
async def test_an_async_root_row_that_fails_to_hydrate_is_masked() -> None:
    """The async colour: a ``QuerySet`` from an async resolver, iterated in the slicer's coroutine."""
    await library_models.Genre.objects.acreate(name="g00")
    query = "{ asyncQuerysetGenres(first: 2) { edges { node { name } } } }"
    _assert_served(await _post_local_async(query, {}), "g00")
    with pytest.MonkeyPatch.context() as monkeypatch:
        _fail_hydrating(monkeypatch, library_models.Genre, "name")
        payload = await _post_local_async(query, {})

    _assert_masked(payload)


#: The nested selection the hydration rows read: the BOOK's title is the column
#: that fails, so the root rows hydrate.
_NESTED_SELECTION = (
    "edges { node { name booksConnection(first: 2) { edges { node { title } } } } }"
)


def _nested_on_shipped_root() -> JSONObject:
    # The shipped schema installs the optimizer, so the nested connection is a
    # planned window prefetched while the root slicer iterates its rows.
    return graphql_payload(f"{{ allLibraryGenresConnection(first: 2) {{ {_NESTED_SELECTION} }} }}")


def _nested_on_list_resolver() -> JSONObject:
    # No optimizer on the local mount, and the list resolver has already
    # materialized the genres: the nested connection runs the per-parent
    # pipeline and its own slicer hydrates the books.
    return _post_local_sync(f"{{ listGenres(first: 2) {{ {_NESTED_SELECTION} }} }}", {})


#: ``source -> (request, library_book statements its unpatched control issues)``.
#: One statement is the planned window serving both parents; two is the
#: per-parent pipeline fetching each parent's page, so each row proves which
#: path its failure was raised on.
_NESTED_SOURCES: dict[str, tuple[Callable[[], JSONObject], int]] = {
    "planned-window": (_nested_on_shipped_root, 1),
    "per-parent": (_nested_on_list_resolver, 2),
}


@pytest.mark.django_db
@pytest.mark.parametrize("source", list(_NESTED_SOURCES))
def test_a_nested_connection_row_that_fails_to_hydrate_is_masked(source: str) -> None:
    """A nested connection's row failing to hydrate under an offset root is masked."""
    _shelve_nested_rows()
    request, book_statements = _NESTED_SOURCES[source]
    with CaptureQueriesContext(connection) as captured:
        control = request()
    _assert_served(control, "g00", "Dune", "g01", "Emma")
    statements = captured_sql(captured)
    assert table_reads(statements, "library_book") == {"library_book": book_statements}, statements
    with pytest.MonkeyPatch.context() as monkeypatch:
        _fail_hydrating(monkeypatch, library_models.Book, "title")
        payload = request()

    _assert_masked(payload)


@pytest.mark.django_db(transaction=True)
async def test_an_async_nested_connection_row_that_fails_to_hydrate_is_masked() -> None:
    """The async colour of the nested row, under a ``QuerySet`` from an async resolver."""
    await sync_to_async(_shelve_nested_rows)()
    query = f"{{ asyncQuerysetGenres(first: 2) {{ {_NESTED_SELECTION} }} }}"
    _assert_served(await _post_local_async(query, {}), "g00", "Dune", "g01", "Emma")
    with pytest.MonkeyPatch.context() as monkeypatch:
        _fail_hydrating(monkeypatch, library_models.Book, "title")
        payload = await _post_local_async(query, {})

    _assert_masked(payload)


#: ``field -> the exception its source raises``, matched in the server log by exact
#: type and ``args``: two generators failing on their first ``next``, a project
#: ``QuerySet`` whose ``query`` raises, and a related manager whose deferred relation
#: filter Django cannot build from the id (its own ``ValueError`` names the id).
_FAILING_SOURCES: dict[str, Exception] = {
    "keyErrorGenres": KeyError(_SOURCE_SECRET),
    "valueErrorGenres": ValueError(_SOURCE_SECRET),
    "tenantScopedGenres": _TenantScopeMissingError(_SOURCE_SECRET),
    "unusableIdBookGenres": ValueError(
        f"Field 'id' expected a number but got {_SOURCE_SECRET!r}.",
    ),
}

_PACKAGE_LOGGER = "django_strawberry_framework"


def _assert_source_failure_masked(
    payload: JSONObject,
    caplog: pytest.LogCaptureFixture,
    field: str,
) -> None:
    """Masked on the wire, the exception's class name absent, its original in the server log.

    The policy logs the ORIGINAL exception under the correlation id it handed
    the client, so the log record is what proves the mask covered the source's
    failure and not some other error on the same path.
    """
    expected = _FAILING_SOURCES[field]
    _assert_masked(payload)
    assert type(expected).__name__ not in json.dumps(payload), payload
    records = [
        record
        for record in caplog.records
        if record.name == _PACKAGE_LOGGER and record.levelno == logging.ERROR
    ]
    assert len(records) == 1, caplog.records
    assert records[0].exc_info is not None, records[0]
    original = records[0].exc_info[1]
    assert isinstance(original, type(expected)), original
    assert type(original) is type(expected), original
    assert original.args == expected.args, original


@pytest.mark.django_db
@pytest.mark.parametrize("field", list(_FAILING_SOURCES))
def test_a_consumer_source_that_raises_is_masked(
    caplog: pytest.LogCaptureFixture,
    field: str,
) -> None:
    """A consumer source raising while the connection reads or slices it is masked.

    Nothing between the resolver's return and the client catches the
    exception: neither the sliced-state read (where a project ``query`` runs and
    a related manager's deferred filter is built) nor the slicer. The
    consumer's exception is not a statement for the client, so it reaches the
    policy as itself rather than as a ``GraphQLError`` carrying its text or its
    class name.
    """
    caplog.set_level(logging.ERROR, logger=_PACKAGE_LOGGER)

    _assert_source_failure_masked(_post_cursor_sync(field, {"first": 2}), caplog, field)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("field", list(_FAILING_SOURCES))
async def test_an_async_view_consumer_source_that_raises_is_masked(
    caplog: pytest.LogCaptureFixture,
    field: str,
) -> None:
    """The same failing sources over ``/graphql-cursor-async/``."""
    caplog.set_level(logging.ERROR, logger=_PACKAGE_LOGGER)

    payload = await _post_cursor_async(field, {"first": 2})
    _assert_source_failure_masked(payload, caplog, field)


class _RenamePageArguments(NameConverter):
    """Publishes every name Strawberry spells as a key of ``wire`` under its value."""

    def __init__(self, wire: Mapping[str, str]) -> None:
        super().__init__()
        self.wire: Mapping[str, str] = wire

    @override
    def get_graphql_name(self, obj: HasGraphQLName) -> str:
        name = super().get_graphql_name(obj)
        return self.wire.get(name, name)


#: Each converter's wire spelling of the Relay page arguments and the two sidecars:
#: every name renamed, and ``first`` / ``last`` swapped.
_PUBLISHED_PAGE_NAMES: dict[str, dict[str, str]] = {
    "renamed": {
        "first": "take",
        "last": "tail",
        "after": "since",
        "before": "until",
        "filter": "where",
        "orderBy": "sort",
    },
    "swapped": {"first": "last", "last": "first"},
}

#: ``surface -> document template``; ``{args}`` takes the page arguments.
_PAGE_NAME_SURFACES: dict[str, str] = {
    "root-offset": "{{ allLibraryGenresConnection({args}) {{ edges {{ node {{ name }} }} }} }}",
    "nested-offset": (
        "{{ allLibraryGenres {{ booksConnection({args}) {{ edges {{ node {{ title }} }} }} }} }}"
    ),
    "root-keyset": "{{ allLibraryIssuesConnection({args}) {{ edges {{ node {{ id }} }} }} }}",
    "nested-keyset": (
        "{{ allLibraryPeriodicalsConnection {{ edges {{ node {{"
        " issuesConnection({args}) {{ edges {{ node {{ id }} }} }} }} }} }} }}"
    ),
}

#: ``(case, arguments by Python name, message template)``. ``{first}`` and the other
#: placeholders take the published names; ``{cursor}`` the surface's cursor wording.
_PAGE_NAME_CASES: list[tuple[str, str, str]] = [
    ("first-negative", "first: -1", "Argument '{first}' must be a non-negative integer."),
    ("last-negative", "last: -1", "Argument '{last}' must be a non-negative integer."),
    ("first-over-cap", "first: 101", "Argument '{first}' cannot be higher than 100."),
    (
        "first-and-last",
        "first: 1, last: 1",
        "Connection arguments `{first}` and `{last}` are mutually exclusive; supply only one.",
    ),
    ("bad-after", 'after: "not-a-cursor"', "Argument '{after}' contains {cursor}."),
    ("bad-before", 'before: "not-a-cursor"', "Argument '{before}' contains {cursor}."),
]

#: The Relay page arguments in the order the sliced-source refusal names them.
_SLICED_MESSAGE_ORDER = (
    "first",
    "last",
    "before",
    "after",
)
_SIDECARS = ("filter", "orderBy")

_CURSOR_WORDING = {
    "offset": "a non-existing value",
    "keyset": "an invalid cursor for this connection",
}


def _published(converter: str, name: str) -> str:
    """The wire name ``converter`` publishes for the default-converter ``name``."""
    return _PUBLISHED_PAGE_NAMES.get(converter, {}).get(name, name)


def _spelled(converter: str, arguments: str) -> str:
    """``arguments`` (keyed by default-converter names) respelled in ``converter``'s names."""
    return re.sub(
        r"\b(first|last|after|before|filter|orderBy):",
        lambda match: f"{_published(converter, match.group(1))}:",
        arguments,
    )


def _project_schema_under(converter: str) -> DjangoSchema:
    """The project's ``Query`` built again, under ``converter``'s wire names."""
    return DjangoSchema(
        query=config_schema.Query,
        config=strawberry_config(
            name_converter=_RenamePageArguments(_PUBLISHED_PAGE_NAMES.get(converter, {})),
        ),
    )


_post_schema = _CURSOR_MOUNT.payload


def _coded_errors(payload: JSONObject) -> list[tuple[object, object]]:
    return [
        (json_at(error, "message"), json_at(error, "extensions", "code"))
        for error in json_list(payload, "errors")
    ]


def _seed_page_name_parents() -> None:
    """One parent for each nested surface, so each nested connection resolves once."""
    library_models.Genre.objects.create(name="Parent Genre")
    library_models.Periodical.objects.create(name="Parent Journal")


@pytest.mark.django_db
@pytest.mark.parametrize("converter", list(_PUBLISHED_PAGE_NAMES))
@pytest.mark.parametrize("surface", list(_PAGE_NAME_SURFACES))
@pytest.mark.parametrize(
    ("arguments", "template"),
    [case[1:] for case in _PAGE_NAME_CASES],
    ids=[case[0] for case in _PAGE_NAME_CASES],
)
def test_pagination_errors_name_the_arguments_the_schema_published(
    converter: str,
    surface: str,
    arguments: str,
    template: str,
) -> None:
    """A pagination rejection names the page argument by the name the client sent.

    The project's ``Query`` is built again under a ``NameConverter`` that renames
    ``first`` / ``last`` / ``after`` / ``before`` or swaps ``first`` and ``last``,
    so the schema this test posts to is a second build over the shipped types
    (Strawberry's ``ConnectionExtension.apply`` appends the page arguments to the
    shared fields on every build). Root and nested, offset and keyset: each
    rejection keeps ``PAGINATION_INVALID`` and names the published argument.
    """
    _seed_page_name_parents()
    names = {name: _published(converter, name) for name in _SLICED_MESSAGE_ORDER}
    cursor = _CURSOR_WORDING["keyset" if "keyset" in surface else "offset"]
    expected = template.format(cursor=cursor, **names)
    document = _PAGE_NAME_SURFACES[surface].format(args=_spelled(converter, arguments))

    payload = _post_schema(_project_schema_under(converter), document)

    assert _coded_errors(payload) == [(expected, "PAGINATION_INVALID")], payload


@pytest.mark.django_db
def test_pagination_errors_follow_the_executing_schema_after_another_build() -> None:
    """Two builds over the same types each name the page argument they published.

    The renamed schema is built first and a default-converter schema second, so
    the shared connection fields carry both builds' page arguments. Each
    schema's rejection is still the coded pagination error, under its own name.
    """
    renamed = _project_schema_under("renamed")
    default = _project_schema_under("default")
    surface = _PAGE_NAME_SURFACES["root-offset"]

    renamed_payload = _post_schema(renamed, surface.format(args="take: -1"))
    default_payload = _post_schema(default, surface.format(args="first: -1"))

    assert _coded_errors(renamed_payload) == [
        ("Argument 'take' must be a non-negative integer.", "PAGINATION_INVALID"),
    ], renamed_payload
    assert _coded_errors(default_payload) == [
        ("Argument 'first' must be a non-negative integer.", "PAGINATION_INVALID"),
    ], default_payload


def _sliced_genres(
    _root: object,
    _info: strawberry.Info[object, object],
) -> models.QuerySet[library_models.Genre]:
    return library_models.Genre.objects.order_by("pk")[:5]


def _resolver_contract_schema(converter: str) -> DjangoSchema:
    """A list-source and a sliced-source connection over ``GenreType``, under ``converter``."""
    importlib.import_module("config.schema")

    @strawberry.type
    class Query:
        list_genres = DjangoConnectionField(library_schema.GenreType, resolver=_list_genres)
        sliced_genres = DjangoConnectionField(library_schema.GenreType, resolver=_sliced_genres)

    return DjangoSchema(
        query=Query,
        config=strawberry_config(
            name_converter=_RenamePageArguments(_PUBLISHED_PAGE_NAMES.get(converter, {})),
        ),
    )


@pytest.mark.django_db
@pytest.mark.parametrize("converter", ["default", *_PUBLISHED_PAGE_NAMES])
def test_resolver_contract_refusals_name_the_arguments_the_schema_published(
    converter: str,
) -> None:
    """The sidecar-over-a-list and sliced-source refusals name the published arguments."""
    schema = _resolver_contract_schema(converter)
    names = {name: _published(converter, name) for name in (*_SLICED_MESSAGE_ORDER, *_SIDECARS)}

    sidecar = _post_schema(
        schema,
        "{ listGenres("
        + _spelled(converter, 'filter: {name: {iContains: "b"}}')
        + ") { edges { node { name } } } }",
    )
    sliced = _post_schema(
        schema,
        "{ slicedGenres(" + _spelled(converter, "first: 1") + ") { edges { node { name } } } }",
    )

    sidecar_names = f"`{names['filter']}:` / `{names['orderBy']}:`"
    sidecar_message = (
        f"{sidecar_names} was supplied to a connection whose resolver returned a non-queryset "
        "iterable; these arguments narrow a QuerySet and cannot apply to a plain iterable. "
        f"Return a QuerySet (or a Manager) from the connection resolver, or omit {sidecar_names}."
    )
    assert [json_at(error, "message") for error in json_list(sidecar, "errors")] == [
        sidecar_message,
    ], sidecar
    page_names = " / ".join(f"`{names[name]}`" for name in _SLICED_MESSAGE_ORDER)
    sliced_message = (
        "A connection resolver returned an already-sliced QuerySet (e.g. `qs[:10]`). A "
        "connection field manages its own ordering and cursor pagination, and Django forbids "
        "reordering or re-slicing a sliced query, so an already-sliced source cannot be "
        "paginated. Return an unsliced QuerySet (or a Manager) and let the connection's "
        f"{page_names} arguments paginate it."
    )
    assert [json_at(error, "message") for error in json_list(sliced, "errors")] == [
        sliced_message,
    ], sliced
