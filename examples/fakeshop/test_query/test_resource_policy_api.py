"""Live ``/graphql/`` execution-resource-policy acceptance tests.

Every bound in ``ResourcePolicy`` is a promise about what a real request over the
wire can spend, so the boundaries are pinned where a real request can reach them:
against mounts of the package's own Django GraphQL views, over Django's test
clients, with the rejection read out of the JSON envelope.

The scaffolding is cached schema factories, so a worker builds each probe schema
once. A mount narrows the bounds its rows are about and leaves every other bound
at its package default - a single tightened-everything schema would let a token
bound silently absorb a row written about node ids.

Row groups, in the order a request meets them:

- the document text bounds (tokens, name length, structural depth) - charged
  before the parse;
- the expanded-document bounds (selections, aliases, collection cost) - charged
  before validation, with fragment / alias / directive evasion rows, and the
  named-operation filter (post-parse shape bounds charge only the operation
  ``operationName`` selects; the token bound on the same two-operation
  document is the request-level counterpart);
- the value bounds (node ids, membership items, relation ids, nested rows,
  container width, value depth, input nodes, scalar bytes, uploads) - charged
  over a TINY document carrying a LARGE variable payload, which is the shape
  document limits cannot see, including the two shapes only a real request
  builds: one variable spliced into two fields (the same Python object twice)
  and a nested value whose depth no bracket in the document reflects; an input
  object given for a list argument is charged the one-item list GraphQL coerces
  it to, as an input node and a level of value depth, through nested list types
  on a module-local field;
- every value validation converts that no field argument of the selected
  operation carries - directive arguments at every location a directive
  rides, each directive's value charged when one node carries two, variable
  defaults that are unused, shadowed by a supplied variable, or read only by a
  directive or an unknown field, argument values nothing types, and literals
  in an operation the request did not select or a fragment no spread reaches;
- an input object repeating a field name, charged on the package-default
  ``/graphql/`` mount for every occurrence the request spelled - in a field or
  directive argument, a fragment expanded at every spread, and a variable
  default whether or not a use site substitutes it - while one within every
  bound reaches validation's own diagnostic;
- the raw-pk relation id sets - the write inputs whose relation ids render as
  raw pks rather than ``GlobalID``s (``[Int!]`` on the wire), charged against
  the relation bounds through their bind specs rather than the id scalar's
  name, with the GlobalID twins and the aggregate kept honest beside them;
- introspection, charged like any other document shape rather than exempted;
- the collection bounds the fields enforce (raw-list rows, connection page size,
  and the list sibling that cannot bypass the connection cap), together with
  what a bounded many-side relation COSTS when its rows arrive already fetched:
  the fakeshop ``Loan`` model's override-free ``LoanQuerySet.as_manager()``
  declaration, under a prefetching plan, must answer its payload
  in the absolute two-query budget (one parent query plus one prefetch), and a
  manager routing it through ``using(<TextChoices / StrEnum member>)`` is served
  on the resolver and the prefetch-cache seams alike;
- the cooperative deadline, one row per seam that hands work to the database,
  the generated nested relation resolvers included (single-valued and many-side,
  sync and async), with an optimizer-mounted twin proving the single-valued check
  sits at the resolver head rather than on the lazy-load path alone, and the
  session-auth fields (``login``, ``logout``, ``me``) and Strawberry's own
  ``relay.node()`` fields on both transports, then the operations of one batched
  request, each held to its own deadline, and rows read in a thread the
  operation's context was not copied to;
- the ``max_list_rows`` an extension ENTRY declared,
  which the schema reads once and bounds the request with while the entry itself
  never reaches the chain, alongside the boundary the value budget sits on -
  the raw argument the request carried, charged before a custom scalar converts
  it, whichever of the three places a request can carry one it came from, and
  in an unselected operation or a shadowed variable default too - the
  largest configurable bound executing as a real ``LIMIT``, and an inner schema
  run on the request's context restoring the outer
  policy, deadline and budget (``/rp-nested/``, sync and async), and a later
  hook's setup failing after a consumer resource entry armed leaving no
  budget armed and the outer budget standing (``/rp-setup-failure/`` mounts);
- a request context refusing the write of every published key with ``ValueError``
  (as a ``pydantic`` model refuses an undeclared field), plain and frozen, served
  under its armed budget (``/rp-declared-context/`` and its frozen twin), and a
  dict-backed delegating context whose absent keys surface as ``KeyError``
  (``/rp-delegating-context/``), served under its armed budget too; and
- the cross-cutting proofs: zero ORM work after a rejection, and one typed error
  code shared by the sync and async transports.

``tests/test_resource_policy.py`` calls the mechanics directly:
policy construction and validation, the settings/constructor precedence
ladder, the narrowing rule, and the walker's degenerate inputs.
"""

from __future__ import annotations

import asyncio
import dataclasses
import enum
import json
import pathlib
import threading
import warnings
from collections.abc import Callable, Coroutine, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from functools import _lru_cache_wrapper, cache, partial, wraps
from typing import TYPE_CHECKING, ClassVar, NewType, TypeAlias

import pytest
import strawberry
from apps.library import models as library_models
from apps.library import schema as library_schema
from apps.products import models as products_models
from apps.products import schema as products_schema
from apps.products.services import TEST_USER_PASSWORD, create_users, seed_data
from apps.scalars import models as scalar_models
from asgiref.sync import sync_to_async
from config import schema as config_schema
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.db.models import Manager, Model, QuerySet, TextChoices
from django.db.models.signals import post_init
from django.http import HttpRequest, HttpResponse, HttpResponseBase
from django.test import AsyncClient, Client, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import include, path
from graphql import GraphQLScalarType, get_named_type
from graphql_client import (
    JSONObject,
    app_tables,
    async_schema_view,
    captured_sql,
    error_extension,
    graphql_payload,
    json_at,
    json_int,
    json_list,
    json_loads,
    json_object,
    json_str,
    order_free,
    response_json,
    schema_view,
    statement_table,
    table_reads,
    tables_named,
)
from strawberry import relay
from strawberry.extensions import ValidationCache
from strawberry.extensions.base_extension import SchemaExtension
from strawberry.extensions.validation_cache import _get_validate_cache
from strawberry.file_uploads import Upload
from strawberry.file_uploads.scalars import UploadDefinition
from strawberry.schema.name_converter import HasGraphQLName, NameConverter
from strawberry.types.scalar import ScalarDefinition
from typing_extensions import override

import django_strawberry_framework.resource_policy as resource_policy_module
from django_strawberry_framework import (
    DEFAULT_RESOURCE_POLICY,
    RESOURCE_LIMIT_ERROR_CODE,
    DjangoListField,
    DjangoOptimizerExtension,
    DjangoSchema,
    strawberry_config,
)
from django_strawberry_framework.extensions.resource_policy import (
    DjangoResourcePolicyExtension,
)
from django_strawberry_framework.resource_policy import (
    DST_RESOURCE_DEADLINE,
    MAX_RESOURCE_BOUND,
    ResourcePolicy,
    _active_budget,
    bounded_rows,
    policy_from_info,
)
from django_strawberry_framework.testing import AsyncTestClient, Response, TestClient
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils._narrowing import read_attr, require_instance
from django_strawberry_framework.utils.context import get_context_value
from django_strawberry_framework.utils.typing import graphql_fields, graphql_type_of, object_result
from django_strawberry_framework.views import DjangoGraphQLView

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedASGIResponse


pytestmark = pytest.mark.urls(__name__)


@cache
def _probe_schema(overrides: tuple[tuple[str, int], ...]) -> DjangoSchema:
    """Build (once per worker) a schema over fakeshop's types with a narrowed policy.

    The optimizer is deliberately NOT installed on these probe schemas: the
    subject is the budget, and leaving the optimizer out keeps the query counts a
    rejection row asserts about attributable to the rejection alone.
    """
    return DjangoSchema(
        query=config_schema.Query,
        mutation=config_schema.Mutation,
        config=strawberry_config(),
        resource_policy=dict(overrides),
    )


class _RenameRelayWireNames(NameConverter):
    """Publishes four Relay names under other wire names.

    The budget reads three of them: ``edges`` (the list a connection is not charged for),
    ``first`` (the page size) and ``ids`` (the node-refetch list). Each is renamed
    wherever Strawberry declares it, and so is ``node``.
    """

    _RENAMED: ClassVar[Mapping[str, str]] = {
        "edges": "rows",
        "node": "entry",
        "first": "take",
        "ids": "keys",
    }

    @override
    def get_graphql_name(self, obj: HasGraphQLName) -> str:
        name = super().get_graphql_name(obj)
        return self._RENAMED.get(name, name)


@cache
def _renamed_probe_schema(overrides: tuple[tuple[str, int], ...]) -> DjangoSchema:
    """The ``_probe_schema`` twin whose Relay wire names ``_RenameRelayWireNames`` rewrites."""
    return DjangoSchema(
        query=config_schema.Query,
        mutation=config_schema.Mutation,
        config=strawberry_config(name_converter=_RenameRelayWireNames()),
        resource_policy=dict(overrides),
    )


def _renamed_probe_view(**overrides: int) -> Callable[..., HttpResponseBase]:
    """Mount the package view over a renamed probe schema narrowing exactly ``overrides``."""
    frozen = tuple(sorted(overrides.items()))
    return schema_view(lambda: _renamed_probe_schema(frozen))


@cache
def _optimized_probe_schema(overrides: tuple[tuple[str, float], ...]) -> DjangoSchema:
    """The ``_probe_schema`` twin with the optimizer installed.

    Under a plan a single-valued relation arrives already fetched (joined, or
    prefetched where the target declares ``get_queryset``), so its resolver never
    lazy-loads. A deadline row on this mount is therefore what tells a check at
    the resolver head apart from one on the lazy-load path alone. The optimizer
    is a singleton behind a factory, the one spelling the repo permits.
    """
    optimizer = DjangoOptimizerExtension()
    return DjangoSchema(
        query=config_schema.Query,
        mutation=config_schema.Mutation,
        config=strawberry_config(),
        resource_policy=dict(overrides),
        extensions=[lambda: optimizer],
    )


def _optimized_probe_view(**overrides: float) -> Callable[..., HttpResponseBase]:
    """Mount the package view over the optimizer-mounted probe twin."""
    frozen = tuple(sorted(overrides.items()))
    return schema_view(lambda: _optimized_probe_schema(frozen))


def _probe_view(**overrides: float) -> Callable[..., HttpResponseBase]:
    """Mount the package view over a probe schema narrowing exactly ``overrides``."""
    frozen = tuple(sorted(overrides.items()))
    return schema_view(lambda: _probe_schema(frozen))


def _probe_upload_view(**overrides: int) -> Callable[..., HttpResponseBase]:
    """The upload twin: same probe schema, with upstream's multipart handling on."""
    frozen = tuple(sorted(overrides.items()))
    return schema_view(lambda: _probe_schema(frozen), multipart_uploads_enabled=True)


def _uploaded_file(value: object) -> object:
    """Hand the multipart view's file object to the resolver unchanged, as ``Upload`` does."""
    return value


def _file_scalar(*, prebuilt: bool) -> ScalarDefinition:
    """Strawberry's ``UploadDefinition`` published as ``File`` instead of ``Upload``.

    ``prebuilt`` hands Strawberry a ready ``GraphQLScalarType`` as the
    definition's ``implementation``, the other route a rebinding can take.
    """
    if not prebuilt:
        return dataclasses.replace(UploadDefinition, name="File")
    return dataclasses.replace(
        UploadDefinition,
        name="File",
        implementation=GraphQLScalarType("File", parse_value=_uploaded_file),
    )


@cache
def _rebound_upload_schema(*, prebuilt: bool) -> DjangoSchema:
    """The upload probe schema whose ``Upload`` type ``extra_scalar_map`` / ``scalar_overrides`` rebind."""
    if prebuilt:
        return DjangoSchema(
            query=config_schema.Query,
            mutation=config_schema.Mutation,
            config=strawberry_config(),
            scalar_overrides={Upload: _file_scalar(prebuilt=True)},
            resource_policy={"max_upload_file_bytes": MAX_UPLOAD_FILE_BYTES},
        )
    return DjangoSchema(
        query=config_schema.Query,
        mutation=config_schema.Mutation,
        config=strawberry_config(extra_scalar_map={Upload: _file_scalar(prebuilt=False)}),
        resource_policy={"max_upload_file_bytes": MAX_UPLOAD_FILE_BYTES},
    )


def _rebound_upload_view(*, prebuilt: bool) -> Callable[..., HttpResponseBase]:
    """Mount the multipart-enabled package view over ``_rebound_upload_schema``."""
    return schema_view(
        lambda: _rebound_upload_schema(prebuilt=prebuilt),
        multipart_uploads_enabled=True,
    )


def _probe_async_view(
    **overrides: float,
) -> Callable[..., Coroutine[object, object, HttpResponseBase]]:
    """The async twin of ``_probe_view``, so parity is proven on a real event loop."""
    frozen = tuple(sorted(overrides.items()))
    return async_schema_view(lambda: _probe_schema(frozen))


#: The bound the hostile-relation mounts narrow to. One row makes the ceiling and
#: the seeded relation impossible to confuse: every assertion below is "one, not
#: four", never "fewer than seeded".
HOSTILE_RELATION_ROWS = 1


@cache
def _hostile_relation_schema(patron_type: type) -> DjangoSchema:
    """A ``DjangoListField`` schema over a type whose many-side target has no hook.

    ``PatronType`` and ``LoanType`` both leave ``get_queryset`` at the default, so
    the generated ``loans`` resolver takes the no-custom-visibility branch - the
    one path to the raw-list bound that no visibility hook stands in front of.
    No shipped root pairs a ``DjangoListField`` with such a target, so the root
    is declared here rather than borrowed.

    The type is an ARGUMENT, and the cache is keyed on it, because these suites
    reload every app schema module per module: a root captured at import time
    would hold the generation before that reload and mix two type graphs into
    one schema.
    """
    # Built with ``type(...)`` and a REAL annotation object: this module runs
    # under ``from __future__ import annotations``, so a written annotation would
    # be the string ``"list[patron_type]"`` and would resolve against the module
    # globals, where the local type argument does not exist.
    query_cls = strawberry.type(
        type(
            "_HostileRelationQuery",
            (),
            {
                "__annotations__": {"patrons": list[patron_type]},
                "__doc__": "A raw-list root over a type whose many-side target has no hook.",
                "patrons": DjangoListField(patron_type),
            },
        ),
    )
    return DjangoSchema(
        query=query_cls,
        config=strawberry_config(),
        resource_policy=ResourcePolicy(max_list_rows=HOSTILE_RELATION_ROWS),
    )


#: Mount the package view over the hostile-relation probe schema.
_hostile_relation_view = schema_view(lambda: _hostile_relation_schema(library_schema.PatronType))
#: The async twin, so the bound is proven on a real event loop too.
_hostile_relation_async_view = async_schema_view(
    lambda: _hostile_relation_schema(library_schema.PatronType),
)


async def _cards_by_hand() -> list[library_models.MembershipCard]:
    """A hand-written async root: rows fetched by the consumer, relations left unloaded."""
    return await sync_to_async(list)(library_models.MembershipCard.objects.order_by("id"))


async def _patrons_by_hand() -> list[library_models.Patron]:
    """The reverse-OneToOne twin of ``_cards_by_hand``."""
    return await sync_to_async(list)(library_models.Patron.objects.order_by("id"))


@cache
def _async_relation_deadline_schema(card_type: type, patron_type: type) -> DjangoSchema:
    """Async hand-written roots under a passed deadline, over the library O2O pair.

    The roots are application code, which the deadline does not reach unless it
    opts in, so the first seam a request meets is the generated relation resolver
    below them: ``MembershipCard.patron`` (forward OneToOne) and ``Patron.card``
    (reverse OneToOne). Neither target declares ``get_queryset`` and no optimizer
    is installed, so each hop is an unloaded descriptor the resolver would
    otherwise hand to ``sync_to_async``.

    The types are ARGUMENTS and the cache is keyed on them, for the reason
    ``_hostile_relation_schema`` gives.
    """
    query_cls = strawberry.type(
        type(
            "_AsyncRelationDeadlineQuery",
            (),
            {
                "__doc__": "Async hand-written roots over the library OneToOne pair.",
                "cards": strawberry.field(resolver=_cards_by_hand, graphql_type=list[card_type]),
                "patrons": strawberry.field(
                    resolver=_patrons_by_hand,
                    graphql_type=list[patron_type],
                ),
            },
        ),
    )
    return DjangoSchema(
        query=query_cls,
        config=strawberry_config(),
        resource_policy=ResourcePolicy(execution_deadline_seconds=DEADLINE_SECONDS),
    )


#: Mount the async-root relation deadline schema over the async view.
_async_relation_deadline_view = async_schema_view(
    lambda: _async_relation_deadline_schema(
        library_schema.MembershipCardType,
        library_schema.PatronType,
    ),
)


def _native_node_query() -> type:
    """A fresh query class with Strawberry's own ``relay.node()`` fields, single and list.

    Fresh per schema: Strawberry installs each field's node resolver once, while
    the field is converted.
    """
    return strawberry.type(
        type(
            "_NativeNodeQuery",
            (),
            {
                "__doc__": "Strawberry's native Relay node fields, single and list.",
                "__annotations__": {"node": relay.Node, "nodes": list[relay.Node]},
                "node": relay.node(),
                "nodes": relay.node(),
            },
        ),
    )


@cache
def _native_node_schema(node_type: type, deadline: float | None) -> DjangoSchema:
    """Strawberry's own ``relay.node()`` fields, single and list, over one Relay type.

    No package refetch field sits in front of them, so the first seam a request
    meets is the ``resolve_nodes`` default the package installs on every Relay
    ``DjangoType`` (a single id reaches it through Strawberry's own
    ``Node.resolve_node``). ``deadline`` ``None`` is the unarmed twin.

    The type is an ARGUMENT and the cache is keyed on it, for the reason
    ``_hostile_relation_schema`` gives.
    """
    return DjangoSchema(
        query=_native_node_query(),
        types=[node_type],
        config=strawberry_config(),
        resource_policy=ResourcePolicy(execution_deadline_seconds=deadline),
    )


@cache
def _legacy_global_id_nodes_schema() -> DjangoSchema:
    """The native node fields under ``relay_use_legacy_global_id``: ``nodes(ids: [GlobalID!]!)``."""
    return DjangoSchema(
        query=_native_node_query(),
        types=[products_schema.CategoryType],
        config=strawberry_config(relay_use_legacy_global_id=True),
        resource_policy=_VALUE_BOUNDS,
    )


#: Mount ``_legacy_global_id_nodes_schema`` over the sync view.
_legacy_global_id_nodes_view = schema_view(_legacy_global_id_nodes_schema)


def _native_node_view(deadline: float | None) -> Callable[..., HttpResponseBase]:
    """Mount the native-node schema over the sync view."""
    return schema_view(lambda: _native_node_schema(products_schema.CategoryType, deadline))


def _native_node_async_view(
    deadline: float | None,
) -> Callable[..., Coroutine[object, object, HttpResponseBase]]:
    """Mount the native-node schema over the async view."""
    return async_schema_view(lambda: _native_node_schema(products_schema.CategoryType, deadline))


#: The deadline of the mounts whose clock a test holds, in the seconds that clock counts.
HELD_DEADLINE_SECONDS = 10


class _HeldClock:
    """A clock only the resolvers below move, and the points batched operations wait for."""

    now: ClassVar[float] = 0.0
    points: ClassVar[dict[str, asyncio.Event]] = {}

    @classmethod
    def monotonic(cls) -> float:
        """Return the held time, in place of ``time.monotonic``."""
        return cls.now

    @classmethod
    def point(cls, name: str) -> asyncio.Event:
        """Return the event ``name`` is reached by, the same one for everyone who asks."""
        return cls.points.setdefault(name, asyncio.Event())


class _OperationEnd(SchemaExtension):
    """Mark the point an operation ends at, once the package has ended its budget.

    A consumer entry is ahead of the package's own, so its teardown runs after it.
    """

    @override
    def on_operation(self) -> Iterator[None]:
        yield
        _HeldClock.point(f"{self.execution_context.operation_name} ended").set()


@strawberry.type
class _HeldRead:
    """The deadline an operation was published, and the rows it read."""

    deadline: float
    rows: list[int]


@strawberry.type
class _HeldClockQuery:
    """Bounded lists read at a time the request names."""

    @strawberry.field
    async def held_rows(
        self,
        info: strawberry.Info[object, object],
        name: str,
        starts_at: float,
        after: str,
        reads_at: float,
    ) -> _HeldRead:
        """Set the clock to ``starts_at``, wait for ``after``, then read rows at ``reads_at``."""
        published = get_context_value(info.context, DST_RESOURCE_DEADLINE)
        _HeldClock.now = starts_at
        _HeldClock.point(f"{name} started").set()
        await asyncio.wait_for(_HeldClock.point(after).wait(), timeout=10)
        _HeldClock.now = reads_at
        return _HeldRead(
            deadline=require_instance(published, float),
            rows=list(bounded_rows([1, 2], info)),
        )

    @strawberry.field
    def pooled_rows(self, info: strawberry.Info, reads_at: float) -> list[int]:
        """Read rows at ``reads_at`` in a plain thread pool, which copies no context."""
        _HeldClock.now = reads_at
        with ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(lambda: list(bounded_rows([1, 2], info))).result()


@cache
def _held_clock_schema() -> DjangoSchema:
    return DjangoSchema(
        query=_HeldClockQuery,
        config=strawberry_config(batching_config={"max_operations": 3}),
        resource_policy={"execution_deadline_seconds": HELD_DEADLINE_SECONDS},
        extensions=[_OperationEnd],
    )


#: The bound the carry mounts narrow to. Wide enough that no row in this group is
#: truncated: the subject is what the relation COSTS, so a ceiling clipping it
#: would make every payload comparison agree for the wrong reason.
CARRY_RELATION_ROWS = 10

#: The per-table statements one prefetched ``patrons { loans }`` request costs -
#: the parent query plus one prefetch. The fakeshop ``Loan`` model declares its
#: override-free project queryset through ``as_manager()``, so this is measured directly
#: against the public project shape rather than a test-only manager mount.
CARRY_RELATION_READS = {"library_patron": 1, "library_loan": 1}


@cache
def _carry_relation_schema(patron_type: type) -> DjangoSchema:
    """A real ``LoanQuerySet.as_manager()`` relation under a prefetching plan.

    ``_hostile_relation_schema`` installs no optimizer, so it plans no prefetch
    and its relation branch never reaches the warm-cache path this group is
    about.

    The optimizer is a singleton behind a factory, the one spelling the repo
    permits. The type is an ARGUMENT and the cache is keyed on it, for the reason
    ``_hostile_relation_schema`` gives.
    """
    optimizer = DjangoOptimizerExtension()
    query_cls = strawberry.type(
        type(
            "_CarryRelationQuery",
            (),
            {
                "__annotations__": {"patrons": list[patron_type]},
                "__doc__": "A raw-list root whose many-side target is planned as a prefetch.",
                "patrons": DjangoListField(patron_type),
            },
        ),
    )
    return DjangoSchema(
        query=query_cls,
        config=strawberry_config(),
        resource_policy=ResourcePolicy(max_list_rows=CARRY_RELATION_ROWS),
        extensions=[lambda: optimizer],
    )


#: Mount the public project-manager relation over the synchronous view.
_carry_relation_view = schema_view(lambda: _carry_relation_schema(library_schema.PatronType))
#: The async twin, so the relation is proven on a real event loop too.
_carry_relation_async_view = async_schema_view(
    lambda: _carry_relation_schema(library_schema.PatronType),
)


MAX_TOKENS = 40
MAX_DEPTH = 6
MAX_NAME_BYTES = 16
MAX_SELECTIONS = 12
MAX_ALIASES = 3
MAX_COST = 5_000
MAX_LIST_ROWS = 3
MAX_PAGE_SIZE = 5
MAX_NESTED_ROWS = 2
MAX_NODE_IDS = 3
MAX_MEMBERSHIP = 4
MAX_RELATION_IDS = 2
MAX_RELATION_IDS_TOTAL = 3
MAX_CONTAINER_WIDTH = 6
MAX_VALUE_DEPTH = 4
MAX_INPUT_NODES = 20
MAX_SCALAR_BYTES = 32
MAX_UPLOAD_COUNT = 1
MAX_UPLOAD_FILE_BYTES = 64
MAX_UPLOAD_TOTAL_BYTES = 96

#: A deadline small enough that it has always passed by the time a resolver
#: runs, which is what makes the cooperative seams assertable without a sleep.
DEADLINE_SECONDS = 0.000_001

_VALUE_BOUNDS = {
    "max_node_ids": MAX_NODE_IDS,
    "max_membership_items": MAX_MEMBERSHIP,
    "max_relation_ids_per_mutation": MAX_RELATION_IDS,
    "max_relation_ids_total": MAX_RELATION_IDS_TOTAL,
    "max_container_width": MAX_CONTAINER_WIDTH,
    "max_input_nodes": MAX_INPUT_NODES,
    "max_scalar_bytes": MAX_SCALAR_BYTES,
}


# Every argument value the custom scalar below was asked to parse, in order. The
# value budget charges the RAW argument the request carried, which is before any
# custom scalar converts it, so this is what says whether a given request was
# admitted as far as conversion at all.
_scalar_parses: list[object] = []


def _record_parse(value: object) -> object:
    """Parse a scalar argument by recording it and handing it back unchanged."""
    _scalar_parses.append(value)
    return value


#: A custom scalar that accepts whatever shape the request carried.
#:
#: An argument typed by one of these is how a raw JSON container reaches the
#: value budget without a declared input object shaping it first, and its parser
#: is the observable marker for the boundary the budget sits on.
OpaqueValue = NewType("OpaqueValue", object)


def _serialize_opaque(value: object) -> object:
    """Serialize an opaque value as itself."""
    return value


_OPAQUE_SCALAR = strawberry.scalar(
    name="OpaqueValue",
    serialize=_serialize_opaque,
    parse_value=_record_parse,
)

#: The ``take`` argument's default: an ``OpaqueValue`` holding nothing.
_NO_OPAQUE_VALUE = OpaqueValue(None)


@strawberry.type
class _AuthorityQuery:
    """A bounded list and an opaque scalar argument."""

    @strawberry.field
    def rows(self, info: strawberry.Info) -> list[str]:
        return list(bounded_rows(["a", "b", "c"], info, None))

    @strawberry.field
    def manager_rows(self, info: strawberry.Info) -> list[str]:
        return [category.name for category in bounded_rows(products_models.Category.objects, info)]

    @strawberry.field
    def take(self, payload: OpaqueValue = _NO_OPAQUE_VALUE) -> str:
        return str(payload)


@cache
def _authority_schema() -> DjangoSchema:
    return DjangoSchema(
        query=_AuthorityQuery,
        config=strawberry_config(extra_scalar_map={OpaqueValue: _OPAQUE_SCALAR}),
        resource_policy={"max_list_rows": 1, "max_container_width": MAX_CONTAINER_WIDTH},
    )


_authority_view = schema_view(_authority_schema)


@strawberry.input(name="PairInput")
class _PairInput:
    """One input-object item of a nested list argument."""

    a: str | None = None


@strawberry.type
class _NestedPairsQuery:
    """A field whose argument nests a list of input objects inside a list."""

    @strawberry.field
    def nested_pairs(
        self,
        p: list[list[_PairInput | None] | None] | None = None,
    ) -> list[list[str]]:
        return [[item.a or "" for item in row or [] if item] for row in p or []]


@cache
def _nested_pairs_schema(depth: int) -> DjangoSchema:
    """The ``_NestedPairsQuery`` schema narrowing ``max_value_depth`` to ``depth``."""
    return DjangoSchema(
        query=_NestedPairsQuery,
        config=strawberry_config(),
        resource_policy={"max_value_depth": depth},
    )


#: The ``max_input_nodes`` and ``max_value_depth`` bounds the coerced-object rows read a
#: value's exact charge between: admitted at its charge, refused one below it.
_COERCED_NODE_BOUNDS = (
    4,
    5,
    6,
    9,
    10,
)
_COERCED_DEPTH_BOUNDS = (2, 3, 4)


@cache
def _entry_rows_schema() -> DjangoSchema:
    """Schema whose narrow bound is declared by an ENTRY rather than by ``resource_policy=``."""
    return DjangoSchema(
        query=_AuthorityQuery,
        config=strawberry_config(extra_scalar_map={OpaqueValue: _OPAQUE_SCALAR}),
        extensions=[DjangoResourcePolicyExtension(policy=ResourcePolicy(max_list_rows=1))],
    )


_entry_rows_view = schema_view(_entry_rows_schema)


#: Every extension this mount's factory has built, one per operation it served.
_FACTORY_BUILDS: list[SchemaExtension] = []


class _CountedExtension(SchemaExtension):
    """A consumer extension the mount's factory builds fresh for every operation."""


def _narrow_extension_factory() -> _CountedExtension:
    """A fresh extension per operation, the way a consumer's own factory builds one."""
    built = _CountedExtension()
    _FACTORY_BUILDS.append(built)
    return built


@strawberry.type
class _FactoryQuery:
    """A factory entry's per-operation construction, beside a bounded list."""

    @strawberry.field
    def rows(self, info: strawberry.Info) -> list[str]:
        return list(bounded_rows(["a", "b", "c"], info, None))

    @strawberry.field
    def builds(self) -> int:
        """How many extensions this mount's factory has built so far."""
        return len(_FACTORY_BUILDS)


@cache
def _factory_schema() -> DjangoSchema:
    return DjangoSchema(
        query=_FactoryQuery,
        resource_policy=ResourcePolicy(max_list_rows=1),
        extensions=[_narrow_extension_factory],
    )


_factory_view = schema_view(_factory_schema)


@strawberry.type
class _WitnessQuery:
    """A bounded list on a schema that records whether execution ever began."""

    @strawberry.field
    def rows(self, info: strawberry.Info) -> list[str]:
        return list(bounded_rows(["a", "b", "c"], info, None))


class _ExecutionWitness(SchemaExtension):
    """Record that the executing stage was entered, from outside the guard under test.

    A refusal asserted from inside the extension that issues it cannot tell
    "nothing ran" from "something ran and was stopped on its way out". This
    entry sits ahead of the package's own in the chain, so its hook runs first
    and its record is the operation's own answer to whether execution began.
    """

    entered: list[str] = []

    @override
    def on_execute(self) -> Iterator[None]:
        """Record the query executing began for, as a generator hook like the package's."""
        _ExecutionWitness.entered.append(self.execution_context.query or "")
        yield


class _CacheNeighbour(SchemaExtension):
    """A consumer entry with no behavior, so the cache has a position to take."""


@cache
def _witness_schema(order: str) -> DjangoSchema:
    """One witnessed schema per position the validation cache takes among the consumer entries.

    The package's own enforcing entry is behind every consumer entry whatever
    the consumer wrote, so what varies here is where the cache sits relative to
    the witness, and the verdict must not.
    """
    if order == "cache-first":
        return DjangoSchema(
            query=_WitnessQuery,
            resource_policy={"max_aliases": CACHE_ALIASES},
            extensions=[ValidationCache, _ExecutionWitness],
        )
    return DjangoSchema(
        query=_WitnessQuery,
        resource_policy={"max_aliases": CACHE_ALIASES},
        extensions=[_ExecutionWitness, ValidationCache],
    )


def _witness_view(order: str) -> Callable[..., HttpResponseBase]:
    return schema_view(lambda: _witness_schema(order))


def _witness_async_view(order: str) -> Callable[..., Coroutine[object, object, HttpResponseBase]]:
    return async_schema_view(lambda: _witness_schema(order))


#: The aliases one operation may carry on the validation-cache mounts. Small
#: enough that an ordinary two-alias document is over it, which is what gives the
#: composition matrix a rejecting row that involves no custom scalar at all.
CACHE_ALIASES = 1


@cache
def _cache_schema(order: str) -> DjangoSchema:
    """One schema per position a validation cache can take among the consumer entries.

    ``ValidationCache`` is an ordinary supported extension that runs the
    validation pass itself and assigns the result over the operation's
    pre-execution errors. Where it sits among the consumer's own entries is the
    consumer's choice, and both choices are configurations this package accepts,
    so both are mounted; the package's enforcing entry is behind all of them
    either way.
    """
    policy = ResourcePolicy(
        max_aliases=CACHE_ALIASES,
        max_container_width=MAX_CONTAINER_WIDTH,
    )
    config = strawberry_config(extra_scalar_map={OpaqueValue: _OPAQUE_SCALAR})
    if order == "none":
        return DjangoSchema(query=_AuthorityQuery, config=config, resource_policy=policy)
    if order == "cache-first":
        return DjangoSchema(
            query=_AuthorityQuery,
            config=config,
            resource_policy=policy,
            extensions=[ValidationCache, _CacheNeighbour],
        )
    return DjangoSchema(
        query=_AuthorityQuery,
        config=config,
        resource_policy=policy,
        extensions=[_CacheNeighbour, ValidationCache],
    )


def _cache_view(order: str) -> Callable[..., HttpResponseBase]:
    return schema_view(lambda: _cache_schema(order))


def _cache_async_view(order: str) -> Callable[..., Coroutine[object, object, HttpResponseBase]]:
    return async_schema_view(lambda: _cache_schema(order))


#: Aliases one operation may carry on the shared-entry mounts. An ordinary
#: two-alias document is over it, so the oversized and benign documents differ in
#: nothing but the alias the bound is about.
ENTRY_ALIASES = 1

#: The four spellings Strawberry accepts for a consumer extension entry, and what
#: each one resolves to per operation. Two of them resolve to the SAME object
#: every time - an instance is passed through unchanged and a factory returning a
#: singleton returns it again - which is what makes the shared-entry rows
#: different in kind from their fresh controls rather than a repetition of them.
ENTRY_SPELLINGS = (
    "class",
    "fresh-factory",
    "instance",
    "singleton-factory",
)


class _OverlapCoordinator(SchemaExtension):
    """Hold the oversized operation open until a second operation has run.

    Parks in the PARSING hook's setup half, the window a shared entry is exposed
    in: every entry's parsing hook sets up before the document is parsed, and the
    enforcing entry charges it in its teardown - so an operation held here is one
    whose charge has not happened yet while another request assigns its own
    context over a shared entry.

    It changes nothing. No policy, no execution context, no extension list and no
    result is touched, and the pause is bounded by an event rather than by a
    sleep, so the row measures the boundary rather than a scheduling guess.
    """

    parked = threading.Event()
    released = threading.Event()
    armed = False

    @override
    def on_parse(self) -> Iterator[None]:
        """Park the oversized document, once, while the overlap row is armed."""
        if _OverlapCoordinator.armed and "a: rows" in (self.execution_context.query or ""):
            _OverlapCoordinator.parked.set()
            assert _OverlapCoordinator.released.wait(timeout=10), (
                "overlap coordinator was never released"
            )
        yield


class _SharedEntryExtension(SchemaExtension):
    """A consumer extension, so two of the four spellings share ONE object per mount."""


@cache
def _entry_extension(_spelling: str) -> _SharedEntryExtension:
    """The ONE extension object a shared-entry mount hands every operation per spelling.

    The spelling is the ``functools.cache`` key and is never read.
    """
    return _SharedEntryExtension()


def _entry_entry(
    spelling: str,
) -> type[SchemaExtension] | SchemaExtension | Callable[[], SchemaExtension]:
    """The ``extensions=[...]`` entry that spells ``spelling``."""
    if spelling == "class":
        return _SharedEntryExtension
    if spelling == "fresh-factory":
        return partial(_SharedEntryExtension)
    if spelling == "instance":
        return _entry_extension(spelling)
    return lambda: _entry_extension(spelling)


@cache
def _entry_schema(spelling: str) -> DjangoSchema:
    """One schema per entry spelling, built once so the mount is the same object.

    Every mount is bounded by the same ``resource_policy=``, because the
    extension that spends it is the schema's own either way; what the spelling
    decides is whether the CONSUMER entry beside it is a new object per
    operation or one object every operation shares. Every mount therefore
    refuses the same document for the same reason, which is what makes the four
    rows comparable.

    Strawberry's deprecation warning for the instance spelling is suppressed here
    rather than at each row: the mount is built inside a request, where a raised
    warning would be a response rather than a test outcome.
    """
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        return DjangoSchema(
            query=_WitnessQuery,
            resource_policy={"max_aliases": ENTRY_ALIASES},
            extensions=[_ExecutionWitness, _OverlapCoordinator, _entry_entry(spelling)],
        )


def _entry_view(spelling: str) -> Callable[..., HttpResponseBase]:
    """Mount the synchronous package view over one entry spelling."""
    return schema_view(lambda: _entry_schema(spelling))


def _entry_async_view(spelling: str) -> Callable[..., Coroutine[object, object, HttpResponseBase]]:
    """Mount the asynchronous package view over one entry spelling."""
    return async_schema_view(lambda: _entry_schema(spelling))


#: Where each entry spelling is mounted, per view color.
ENTRY_MOUNTS = {
    (spelling, color): f"/rp-entry-{spelling}-{color}/"
    for spelling in ENTRY_SPELLINGS
    for color in ("sync", "async")
}


#: Every shared-entry row, with the node id its spelling and color read as.
ENTRY_ROWS = list(ENTRY_MOUNTS)
ENTRY_IDS = [f"{spelling}-{color}" for spelling, color in ENTRY_ROWS]


@strawberry.type
class _NestedInnerQuery:
    """The inner schema's surface: one field and nothing bounded."""

    @strawberry.field
    def ping(self) -> str:
        return "pong"


@strawberry.type
class _NestedInnerAsyncQuery:
    """The inner schema's surface for the awaited nested execution."""

    @strawberry.field
    async def ping(self) -> str:
        return "pong"


def _nested_report(
    info: strawberry.Info[object, object],
    before: ResourcePolicy,
    context_before: dict[str, object],
    errors: object,
) -> str:
    """The outer policy around an inner execution, a later collection's rows, an untouched context.

    The last field says whether the request context holds exactly what it held
    before the inner run.
    """
    after = policy_from_info(info)
    rows = bounded_rows(list(range(10)), info)
    assert isinstance(rows, list)
    context_after: dict[str, object] = dict(vars(info.context))
    return (
        f"{before.max_list_rows}:{after.max_list_rows}:{len(rows)}:"
        f"{before.execution_deadline_seconds}:{after.execution_deadline_seconds}:{errors}:"
        f"{context_after == context_before}"
    )


@strawberry.type
class _NestedQuery:
    """A resolver that runs a whole inner ``DjangoSchema`` on the request's own context."""

    @strawberry.field
    def nested(self, info: strawberry.Info[object, object]) -> str:
        before = policy_from_info(info)
        context_before: dict[str, object] = dict(vars(info.context))
        inner = DjangoSchema(query=_NestedInnerQuery).execute_sync(
            "{ ping }",
            context_value=info.context,
        )
        return _nested_report(info, before, context_before, inner.errors)

    @strawberry.field
    async def nested_async(self, info: strawberry.Info[object, object]) -> str:
        before = policy_from_info(info)
        context_before: dict[str, object] = dict(vars(info.context))
        inner = await DjangoSchema(query=_NestedInnerAsyncQuery).execute(
            "{ ping }",
            context_value=info.context,
        )
        return _nested_report(info, before, context_before, inner.errors)


class _ConsumerResourceEntry(DjangoResourcePolicyExtension):
    """A consumer-listed resource entry: a subclass travels into the chain beside the schema's own."""


def _fail_setup() -> Iterator[None]:
    """Fail the operation setup outright: raises before producing anything."""
    raise RuntimeError("setup boom")


class _SetupFailure(SchemaExtension):
    """An extension whose operation setup fails, after the entries ahead of it entered."""

    @override
    def on_operation(self) -> Iterator[None]:
        yield from _fail_setup()


@cache
def _setup_failure_inner_schema() -> DjangoSchema:
    """An inner schema whose consumer resource entry arms, then a later hook's setup fails."""
    return DjangoSchema(
        query=_NestedInnerQuery,
        extensions=[_ConsumerResourceEntry, _SetupFailure],
        resource_policy=ResourcePolicy(max_list_rows=999),
    )


@cache
def _setup_failure_inner_async_schema() -> DjangoSchema:
    """The async twin of the setup-failing inner schema."""
    return DjangoSchema(
        query=_NestedInnerAsyncQuery,
        extensions=[_ConsumerResourceEntry, _SetupFailure],
        resource_policy=ResourcePolicy(max_list_rows=999),
    )


@strawberry.type
class _SetupFailureNestedQuery:
    """An outer resolver running an inner schema whose later hook setup fails."""

    @strawberry.field
    def nested_setup_failure(self, info: strawberry.Info[object, object]) -> str:
        before = policy_from_info(info)
        context_before: dict[str, object] = dict(vars(info.context))
        inner = _setup_failure_inner_schema().execute_sync(
            "{ ping }",
            context_value=info.context,
        )
        after = policy_from_info(info)
        context_after: dict[str, object] = dict(vars(info.context))
        return (
            f"{before.max_list_rows}:{after.max_list_rows}:{len(inner.errors or [])}:"
            f"{context_after == context_before}"
        )

    @strawberry.field
    async def nested_setup_failure_async(self, info: strawberry.Info[object, object]) -> str:
        before = policy_from_info(info)
        context_before: dict[str, object] = dict(vars(info.context))
        inner = await _setup_failure_inner_async_schema().execute(
            "{ ping }",
            context_value=info.context,
        )
        after = policy_from_info(info)
        context_after: dict[str, object] = dict(vars(info.context))
        return (
            f"{before.max_list_rows}:{after.max_list_rows}:{len(inner.errors or [])}:"
            f"{context_after == context_before}"
        )


#: The outer policy the nested mounts run under: one list row and a one-minute
#: deadline, both different from the package defaults the inner schema resolves.
NESTED_POLICY = ResourcePolicy(max_list_rows=1, execution_deadline_seconds=60)


@cache
def _nested_schema() -> DjangoSchema:
    return DjangoSchema(query=_NestedQuery, resource_policy=NESTED_POLICY)


_nested_view = schema_view(_nested_schema)
_nested_async_view = async_schema_view(_nested_schema)


@cache
def _setup_failure_schema() -> DjangoSchema:
    """The mount whose own operation setup fails after its consumer resource entry armed."""
    return _setup_failure_inner_schema()


@cache
def _setup_failure_nested_schema() -> DjangoSchema:
    return DjangoSchema(query=_SetupFailureNestedQuery, resource_policy=NESTED_POLICY)


_setup_failure_view = schema_view(_setup_failure_schema)
_setup_failure_nested_view = schema_view(_setup_failure_nested_schema)
_setup_failure_nested_async_view = async_schema_view(_setup_failure_nested_schema)


class _DeclaredFieldsContext:
    """A request context refusing attribute writes with ``ValueError``, as a ``pydantic`` model does.

    Every write after construction raises ``ValueError`` (the class a ``pydantic``
    model refuses an undeclared field with); a frozen one refuses every delete with
    ``ValueError`` too. It has no item access at all.
    """

    def __init__(
        self,
        request: HttpRequest,
        response: HttpResponse,
        *,
        frozen: bool,
    ) -> None:
        object.__setattr__(self, "request", request)
        object.__setattr__(self, "response", response)
        object.__setattr__(self, "frozen", frozen)

    @override
    def __setattr__(self, name: str, value: object) -> None:
        raise ValueError(f'"{type(self).__name__}" object has no field "{name}"')

    @override
    def __delattr__(self, name: str) -> None:
        if read_attr(self, "frozen") is True:
            raise ValueError(f'"{type(self).__name__}" is frozen')
        object.__delattr__(self, name)


class _DelegatingContext:
    """A dict-backed request context forwarding attribute access to its store.

    Every attribute read, write and delete after construction forwards to
    an internal dict, so an absent key surfaces as the mapping's
    ``KeyError``: the shape a hand-rolled consumer context class has.
    """

    _data: dict[str, object]

    def __init__(self, request: HttpRequest, response: HttpResponse) -> None:
        object.__setattr__(self, "request", request)
        object.__setattr__(self, "response", response)
        object.__setattr__(self, "_data", {})

    def __getattr__(self, name: str) -> object:
        if name.startswith("__"):
            raise AttributeError(name)
        return self._data[name]

    @override
    def __setattr__(self, name: str, value: object) -> None:
        self._data[name] = value

    @override
    def __delattr__(self, name: str) -> None:
        del self._data[name]


def _declared_fields_view(*, frozen: bool) -> Callable[..., HttpResponseBase]:
    """Mount the optimizer-mounted token probe behind a ``_DeclaredFieldsContext`` context."""

    class _View(DjangoGraphQLView[_DeclaredFieldsContext, None]):
        @override
        def get_context(
            self,
            request: HttpRequest,
            response: HttpResponse,
        ) -> _DeclaredFieldsContext:
            return _DeclaredFieldsContext(request, response, frozen=frozen)

    @wraps(_View.as_view())
    def view(request: HttpRequest, *args: object, **kwargs: object) -> HttpResponseBase:
        schema = _optimized_probe_schema((("max_document_tokens", MAX_TOKENS),))
        return _View.as_view(schema=schema)(request, *args, **kwargs)

    return view


def _delegating_view() -> Callable[..., HttpResponseBase]:
    """Mount the optimizer-mounted token probe behind a ``_DelegatingContext`` context."""

    class _View(DjangoGraphQLView[_DelegatingContext, None]):
        @override
        def get_context(self, request: HttpRequest, response: HttpResponse) -> _DelegatingContext:
            return _DelegatingContext(request, response)

    @wraps(_View.as_view())
    def view(request: HttpRequest, *args: object, **kwargs: object) -> HttpResponseBase:
        schema = _optimized_probe_schema((("max_document_tokens", MAX_TOKENS),))
        return _View.as_view(schema=schema)(request, *args, **kwargs)

    return view


urlpatterns = [
    path("", include("config.urls")),
    path("rp-nested/", _nested_view),
    path("rp-nested-async/", _nested_async_view),
    path("rp-setup-failure/", _setup_failure_view),
    path("rp-setup-failure-nested/", _setup_failure_nested_view),
    path("rp-setup-failure-nested-async/", _setup_failure_nested_async_view),
    path("rp-authority/", _authority_view),
    path("rp-declared-context/", _declared_fields_view(frozen=False)),
    path("rp-declared-context-frozen/", _declared_fields_view(frozen=True)),
    path("rp-delegating-context/", _delegating_view()),
    # Mounted from ``ENTRY_MOUNTS`` rather than spelled out, so the mounts and the
    # parametrized rows cannot disagree about which spellings exist.
    *(
        path(mount.lstrip("/"), (_entry_view if color == "sync" else _entry_async_view)(spelling))
        for (spelling, color), mount in ENTRY_MOUNTS.items()
    ),
    path("rp-entry-rows/", _entry_rows_view),
    path("rp-factory-entry/", _factory_view),
    path("rp-witness-cache-first/", _witness_view("cache-first")),
    path("rp-witness-cache-last/", _witness_view("cache-last")),
    path("rp-witness-cache-last-async/", _witness_async_view("cache-last")),
    path("rp-cache-none/", _cache_view("none")),
    path("rp-cache-first/", _cache_view("cache-first")),
    path("rp-cache-last/", _cache_view("cache-last")),
    path("rp-cache-first-async/", _cache_async_view("cache-first")),
    path("rp-cache-last-async/", _cache_async_view("cache-last")),
    path(
        "rp-max-bound/",
        _probe_view(
            max_list_rows=MAX_RESOURCE_BOUND,
            max_collection_cost=MAX_RESOURCE_BOUND,
        ),
    ),
    path("rp-tokens/", _probe_view(max_document_tokens=MAX_TOKENS)),
    path("rp-depth/", _probe_view(max_depth=MAX_DEPTH)),
    path("rp-names/", _probe_view(max_name_bytes=MAX_NAME_BYTES)),
    path(
        "rp-shape/",
        _probe_view(max_selections=MAX_SELECTIONS, max_aliases=MAX_ALIASES),
    ),
    path("rp-cost/", _probe_view(max_collection_cost=MAX_COST)),
    path("rp-cost-renamed/", _renamed_probe_view(max_collection_cost=MAX_COST)),
    path("rp-nested-rows/", _probe_view(max_nested_rows=MAX_NESTED_ROWS)),
    path("rp-values/", _probe_view(**_VALUE_BOUNDS)),
    path("rp-values-renamed/", _renamed_probe_view(**_VALUE_BOUNDS)),
    path("rp-values-legacy-global-id/", _legacy_global_id_nodes_view),
    path("rp-value-depth/", _probe_view(max_value_depth=MAX_VALUE_DEPTH)),
    *(
        path(f"rp-input-nodes-{bound}/", _probe_view(max_input_nodes=bound))
        for bound in _COERCED_NODE_BOUNDS
    ),
    *(
        path(f"rp-value-depth-{bound}/", _probe_view(max_value_depth=bound))
        for bound in _COERCED_DEPTH_BOUNDS
    ),
    *(
        path(f"rp-nested-pairs-{bound}/", schema_view(partial(_nested_pairs_schema, bound)))
        for bound in _COERCED_DEPTH_BOUNDS
    ),
    path("rp-deadline/", _probe_view(execution_deadline_seconds=DEADLINE_SECONDS)),
    path("rp-deadline-unarmed/", _probe_view()),
    path(
        "rp-deadline-optimized/",
        _optimized_probe_view(execution_deadline_seconds=DEADLINE_SECONDS),
    ),
    path("rp-deadline-relation-async/", _async_relation_deadline_view),
    path("rp-deadline-async/", _probe_async_view(execution_deadline_seconds=DEADLINE_SECONDS)),
    path("rp-deadline-native-node/", _native_node_view(DEADLINE_SECONDS)),
    path("rp-deadline-native-node-unarmed/", _native_node_view(None)),
    path("rp-deadline-native-node-async/", _native_node_async_view(DEADLINE_SECONDS)),
    path("rp-deadline-held/", schema_view(_held_clock_schema)),
    path("rp-deadline-held-async/", async_schema_view(_held_clock_schema)),
    path("rp-deadline-late/", _probe_view(execution_deadline_seconds=HELD_DEADLINE_SECONDS)),
    path(
        "rp-deadline-late-async/",
        _probe_async_view(execution_deadline_seconds=HELD_DEADLINE_SECONDS),
    ),
    path("rp-values-async/", _probe_async_view(**_VALUE_BOUNDS)),
    path("rp-hostile-relation/", _hostile_relation_view),
    path("rp-hostile-relation-async/", _hostile_relation_async_view),
    path("rp-carry-relation/", _carry_relation_view),
    path("rp-carry-relation-async/", _carry_relation_async_view),
    path(
        "rp-rows/",
        _probe_view(max_list_rows=MAX_LIST_ROWS, max_page_size=MAX_PAGE_SIZE),
    ),
    path(
        "rp-list-cost/",
        _probe_view(
            max_list_rows=MAX_LIST_ROWS,
            max_collection_cost=MAX_LIST_ROWS - 1,
        ),
    ),
    path("rp-uploads-rebound/", _rebound_upload_view(prebuilt=False)),
    path("rp-uploads-prebuilt/", _rebound_upload_view(prebuilt=True)),
    path("rp-uploads-count/", _probe_upload_view(max_upload_count=1)),
    path("rp-uploads-file/", _probe_upload_view(max_upload_file_bytes=MAX_UPLOAD_FILE_BYTES)),
    path("rp-uploads-total/", _probe_upload_view(max_upload_total_bytes=MAX_UPLOAD_TOTAL_BYTES)),
    path(
        "rp-uploads/",
        _probe_upload_view(
            max_upload_count=MAX_UPLOAD_COUNT,
            max_upload_file_bytes=MAX_UPLOAD_FILE_BYTES,
            max_upload_total_bytes=MAX_UPLOAD_TOTAL_BYTES,
        ),
    ),
]


def _post(
    mount: str,
    query: str,
    variables: Mapping[str, object] | None = None,
    *,
    client: Client | None = None,
) -> JSONObject:
    """POST one GraphQL document to a probe mount and return the parsed envelope."""
    return graphql_payload(
        query,
        client=client,
        variables=variables,
        url=mount,
    )


def _post_async(
    mount: str,
    query: str,
    variables: Mapping[str, object] | None = None,
) -> JSONObject:
    """POST one GraphQL document through ``AsyncTestClient`` and return the parsed envelope."""
    response = _await_response(
        AsyncTestClient().query(
            query,
            variables=variables,
            assert_no_errors=False,
            url=mount,
        ),
    )
    assert response.response.status_code == 200, response.response.content
    return response_json(response.response)


def _rejection(payload: JSONObject) -> JSONObject:
    """Return the single resource rejection in ``payload``, asserting its shape.

    Every row funnels through here, so "the request was rejected" always means
    the SAME thing: no data, exactly one error, and the one typed code. A row
    that merely asserted "errors is non-empty" would pass on a validation error
    or a resolver crash.
    """
    assert payload["data"] is None, payload
    errors = json_list(payload, "errors")
    assert len(errors) == 1, errors
    extensions = json_object(errors, 0, "extensions")
    assert extensions["code"] == RESOURCE_LIMIT_ERROR_CODE, extensions
    return extensions


def _refusal_envelope(
    bound: str,
    detail: str,
    *,
    charged: int,
    limit: int,
) -> JSONObject:
    """The whole envelope of one resource refusal: no data and one error naming the bound."""
    return {
        "data": None,
        "errors": [
            {
                "message": (
                    f"Request exceeds the {bound} resource bound: {detail} "
                    f"({charged} charged, {limit} allowed)."
                ),
                "extensions": {
                    "code": RESOURCE_LIMIT_ERROR_CODE,
                    "bound": bound,
                    "limit": limit,
                    "charged": charged,
                },
            },
        ],
    }


def _no_rejection(payload: JSONObject) -> None:
    """Assert ``payload`` carries no resource rejection (it may carry other errors).

    The under/at-boundary half of each pair. It deliberately does NOT demand a
    fully successful response: several at-boundary rows drive write surfaces that
    answer with a permission or validation error, and a row about a resource
    bound must not silently start asserting the auth contract instead.
    """
    for error in json_list(payload.get("errors") or []):
        assert error_extension(error, "code") != RESOURCE_LIMIT_ERROR_CODE, payload


# ---------------------------------------------------------------------------
# Document text bounds: charged before the parse
# ---------------------------------------------------------------------------


def test_document_under_the_token_bound_executes() -> None:
    payload = _post("/rp-tokens/", "{ __typename }")
    _no_rejection(payload)
    assert json_at(payload, "data", "__typename") == "Query"


def test_document_over_the_token_bound_is_rejected() -> None:
    """Tokens are charged on the raw text, so the document never reaches the parser."""
    fields = " ".join(f"a{index}: __typename" for index in range(MAX_TOKENS))
    extensions = _rejection(_post("/rp-tokens/", "{ %s }" % fields))
    assert extensions["bound"] == "max_document_tokens"
    assert extensions["limit"] == MAX_TOKENS
    assert extensions["charged"] == MAX_TOKENS + 1


def _post_named(mount: str, query: str, operation_name: str) -> JSONObject:
    """POST a document with an ``operationName`` and return the decoded payload."""
    res = TestClient().query(
        query,
        assert_no_errors=False,
        operation_name=operation_name,
        url=mount,
    )
    assert res.response.status_code == 200
    return response_json(res.response)


#: One persisted document carrying a small operation and an oversized one. The
#: small operation alone is comfortably under ``MAX_TOKENS``.
_TWO_OPERATIONS = "query Small { __typename }\nquery Big { %s }" % " ".join(
    f"a{index}: __typename" for index in range(MAX_TOKENS)
)


def test_the_token_bound_is_charged_over_the_whole_request_document() -> None:
    """``max_document_tokens`` bounds the parse, and the parse reads every operation.

    Naming one operation does not make the rest of the document free: it is
    lexed, it is parsed, and nothing has identified the selected operation until
    that parse has finished. The bound a deployment configures here is a ceiling
    on a request, not on an operation.
    """
    extensions = _rejection(_post_named("/rp-tokens/", _TWO_OPERATIONS, "Small"))
    assert extensions["bound"] == "max_document_tokens"


def test_the_named_operation_alone_is_under_the_same_token_bound() -> None:
    """The control: the document, minus the operation it did not name, executes."""
    payload = _post_named("/rp-tokens/", "query Small { __typename }", "Small")
    assert payload["data"] == {"__typename": "Query"}


def test_a_malformed_document_keeps_the_parsers_own_syntax_diagnostic() -> None:
    """A document the lexer cannot finish comes back as a syntax error, not a resource rejection.

    The scan meets a malformed document before graphql-core's parser does, and leaves the
    answer to it. The row below is the other half: tokens already charged still count.
    """
    payload = _post("/rp-tokens/", "{ foo(bar: 'single quotes') }")

    _no_rejection(payload)
    assert payload["data"] is None, payload
    assert len(json_list(payload, "errors")) == 1, payload
    assert "Syntax Error" in json_str(payload, "errors", 0, "message"), payload


def test_a_malformed_document_over_the_token_bound_is_rejected_on_size() -> None:
    """Tokens are charged as they are lexed, so size fires before the lexer reaches the garbage."""
    fields = " ".join(f"a{index}: __typename" for index in range(MAX_TOKENS))

    extensions = _rejection(_post("/rp-tokens/", "{ %s 'garbage' }" % fields))

    assert extensions["bound"] == "max_document_tokens"
    assert extensions["limit"] == MAX_TOKENS


def test_document_over_the_depth_bound_is_rejected() -> None:
    """Structural nesting is charged before the parse, so deep documents cannot recurse it."""
    query = "{ " * (MAX_DEPTH + 1) + "__typename" + " }" * (MAX_DEPTH + 1)
    extensions = _rejection(_post("/rp-depth/", query))
    assert extensions["bound"] == "max_depth"
    assert extensions["charged"] == MAX_DEPTH + 1


def test_depth_counts_argument_and_input_object_nesting() -> None:
    """Argument and input-object brackets count toward depth, as the bound documents.

    The scan runs before the parse, where nothing distinguishes an argument list
    from a selection set. Pinning it here means the pre-parse bound's shape is a
    contract rather than an implementation detail a later reader might "fix".
    """
    query = (
        "{ allLibraryGenres(filter: { and: [ { and: [ { and: "
        '[ { name: { exact: "x" } } ] } ] } ] }) { name } }'
    )
    extensions = _rejection(_post("/rp-depth/", query))
    assert extensions["bound"] == "max_depth"


#: Two operations spreading one fragment that reads a variable neither defines:
#: validation reports the undefined variable once per operation, each report
#: carrying the variable's name.
_UNDEFINED_VARIABLE_IN_A_SHARED_FRAGMENT = (
    "query A { ...F } query B { ...F } fragment F on Query { __type(name: $%s) { name } }"
)


def test_a_name_at_the_name_bound_reaches_validation_once_per_operation() -> None:
    """At the bound the document is parsed, and every operation's report echoes the name."""
    name = "v" * MAX_NAME_BYTES
    payload = _post("/rp-names/", _UNDEFINED_VARIABLE_IN_A_SHARED_FRAGMENT % name)
    _no_rejection(payload)
    errors = json_list(payload, "errors")
    assert len(errors) == 2, errors
    assert all(f"${name}'" in json_str(error, "message") for error in errors), errors


def test_a_name_over_the_name_bound_is_rejected_before_the_parse() -> None:
    """Names are measured on the raw text, so validation never copies an oversized one."""
    name = "v" * (MAX_NAME_BYTES + 1)
    extensions = _rejection(_post("/rp-names/", _UNDEFINED_VARIABLE_IN_A_SHARED_FRAGMENT % name))
    assert extensions["bound"] == "max_name_bytes"
    assert extensions["limit"] == MAX_NAME_BYTES
    assert extensions["charged"] == MAX_NAME_BYTES + 1


# ---------------------------------------------------------------------------
# Expanded-document bounds: fragments, aliases, directives, collection cost
# ---------------------------------------------------------------------------


def _genre_spreads(spreads: int) -> str:
    """``allLibraryGenres`` selecting ``spreads`` copies of a two-field fragment."""
    return "{ allLibraryGenres { %s } } fragment F on GenreType { name id }" % " ".join(
        ["...F"] * spreads,
    )


@pytest.mark.django_db
def test_fragment_spreads_under_the_selection_bound_execute() -> None:
    """Five spreads of a two-field fragment expand to eleven selections and execute.

    One more spread is refused by ``test_selections_are_charged_after_fragment_expansion``.
    """
    payload = _post("/rp-shape/", _genre_spreads(5))
    assert "errors" not in payload, payload
    assert payload["data"] == {"allLibraryGenres": []}


@pytest.mark.django_db
def test_selections_are_charged_after_fragment_expansion() -> None:
    """Every unaliased fragment spread charges its fields independently of alias limits."""
    payload = _post("/rp-shape/", _genre_spreads(6))
    assert payload == _refusal_envelope(
        "max_selections",
        "the document selects more fields after fragment expansion than the policy allows",
        charged=MAX_SELECTIONS + 1,
        limit=MAX_SELECTIONS,
    ), payload


def _doubling_fragments(depth: int, leaf: str) -> str:
    """Chain fragments that double, so ``F0`` reaches ``leaf`` ``2 ** depth`` times.

    ``F0`` spreads ``F1`` twice, ``F1`` spreads ``F2`` twice, and so on.
    """
    chain = [
        f"fragment F{index} on Query {{ ...F{index + 1} ...F{index + 1} }}"
        for index in range(depth)
    ]
    return " ".join([*chain, f"fragment F{depth} on Query {{ {leaf} }}"])


@pytest.mark.parametrize(
    "leaf",
    ["...Missing", "...F0", "... { ...Missing }"],
    ids=["unknown-fragment", "fragment-cycle", "inline-fragment"],
)
def test_a_fragment_chain_selecting_no_field_is_charged_per_fragment_entered(leaf: str) -> None:
    """A fragment that selects no field still costs a walk step at every spread.

    Each ``F{n}`` doubles the spreads below it, so with no field to charge the
    walk would take ``2 ** depth`` steps for a document a few hundred bytes
    long. Every spread and inline fragment entered is charged against
    ``max_selections`` on its own count.
    """
    query = "{ ...F0 } " + _doubling_fragments(5, leaf)
    extensions = _rejection(_post("/rp-shape/", query))
    assert extensions["bound"] == "max_selections"
    assert extensions["charged"] == MAX_SELECTIONS + 1


def _skipped_typenames(count: int) -> str:
    """``count`` unaliased ``__typename`` selections, each skipped."""
    return "{ %s }" % " ".join(["__typename @skip(if: true)"] * count)


def test_skipped_selections_at_the_selection_bound_execute() -> None:
    """``MAX_SELECTIONS`` skipped unaliased fields spend no alias count and execute.

    One more is refused by ``test_a_directive_does_not_hide_a_selection_from_accounting``.
    """
    payload = _post("/rp-shape/", _skipped_typenames(MAX_SELECTIONS))
    assert "errors" not in payload, payload
    assert payload["data"] == {}


def test_a_directive_does_not_hide_a_selection_from_accounting() -> None:
    """Skipped unaliased fields still charge selection count without spending alias count."""
    payload = _post("/rp-shape/", _skipped_typenames(MAX_SELECTIONS + 1))
    assert payload == _refusal_envelope(
        "max_selections",
        "the document selects more fields after fragment expansion than the policy allows",
        charged=MAX_SELECTIONS + 1,
        limit=MAX_SELECTIONS,
    ), payload


def test_the_same_field_under_many_aliases_is_charged_once_per_alias() -> None:
    aliased = " ".join(f"a{index}: __typename" for index in range(MAX_ALIASES + 1))
    extensions = _rejection(_post("/rp-shape/", "{ %s }" % aliased))
    assert extensions["bound"] == "max_aliases"
    assert extensions["charged"] == MAX_ALIASES + 1


#: Two operations, one small and one over a post-parse bound. Naming ``Small``
#: is what proves the walk filters by ``operationName``: the pre-parse token
#: pair on ``/rp-tokens/`` is the counterpart that does not filter.
_SHAPE_ALIAS_FIELDS = " ".join(f"a{index}: __typename" for index in range(MAX_ALIASES + 1))
_SHAPE_SPREAD_FIELDS = " ".join("...F" for _ in range(MAX_SELECTIONS + 1))
_SHAPE_NAMED_ALIAS_DOCUMENT = (
    f"query Small {{ __typename }}\nquery Big {{ {_SHAPE_ALIAS_FIELDS} }}"
)
_SHAPE_NAMED_SPREAD_DOCUMENT = (
    f"query Small {{ __typename }}\nquery Big {{ {_SHAPE_SPREAD_FIELDS} }}"
    "\nfragment F on Query { __typename }"
)
#: Anonymous leading operation so Strawberry does not infer ``operationName`` from
#: a first named operation (``query Small`` would execute ``Small`` and skip
#: ``Big``). That is the wire shape that leaves the walk's operation filter unset.
_SHAPE_ANON_ALIAS_DOCUMENT = f"{{ __typename }}\nquery Big {{ {_SHAPE_ALIAS_FIELDS} }}"
_SHAPE_ANON_SPREAD_DOCUMENT = (
    f"{{ __typename }}\nquery Big {{ {_SHAPE_SPREAD_FIELDS} }}"
    "\nfragment F on Query { __typename }"
)
_SHAPE_OVERSIZE_CASES = [
    pytest.param(
        _SHAPE_NAMED_ALIAS_DOCUMENT,
        "max_aliases",
        MAX_ALIASES + 1,
        id="oversized-aliases",
    ),
    pytest.param(
        _SHAPE_NAMED_SPREAD_DOCUMENT,
        "max_selections",
        MAX_SELECTIONS + 1,
        id="oversized-fragment-spreads",
    ),
]
_SHAPE_ANON_OVERSIZE_CASES = [
    pytest.param(
        _SHAPE_ANON_ALIAS_DOCUMENT,
        "max_aliases",
        MAX_ALIASES + 1,
        id="oversized-aliases",
    ),
    pytest.param(
        _SHAPE_ANON_SPREAD_DOCUMENT,
        "max_selections",
        MAX_SELECTIONS + 1,
        id="oversized-fragment-spreads",
    ),
]


@pytest.mark.parametrize(
    "document",
    [_SHAPE_NAMED_ALIAS_DOCUMENT, _SHAPE_NAMED_SPREAD_DOCUMENT],
    ids=["oversized-aliases", "oversized-fragment-spreads"],
)
def test_naming_the_small_operation_does_not_charge_the_oversized_sibling(document: str) -> None:
    """Post-parse bounds charge only the operation ``operationName`` names.

    ``Big`` is over the alias or selection ceiling; ``Small`` is not. Naming
    ``Small`` therefore executes, which is what fails if the walk still charged
    every operation in the document. The token-bound pair on ``/rp-tokens/`` is
    the other half: the parse still reads the whole request.
    """
    payload = _post_named("/rp-shape/", document, "Small")
    _no_rejection(payload)
    assert payload["data"] == {"__typename": "Query"}


@pytest.mark.parametrize(
    ("document", "bound", "charged"),
    _SHAPE_OVERSIZE_CASES,
)
def test_naming_the_oversized_operation_rejects_on_its_own_shape(
    document: str,
    bound: str,
    charged: int,
) -> None:
    """The must-not: naming the oversized sibling still charges it."""
    extensions = _rejection(_post_named("/rp-shape/", document, "Big"))
    assert extensions["bound"] == bound
    assert extensions["charged"] == charged


@pytest.mark.parametrize(
    ("document", "bound", "charged"),
    _SHAPE_ANON_OVERSIZE_CASES,
)
def test_an_unnamed_multi_operation_document_is_charged_in_full(
    document: str,
    bound: str,
    charged: int,
) -> None:
    """With no ``operationName`` and an anonymous first operation, every operation is charged.

    Were the first one named, Strawberry would take its name for the request's and only
    that operation would be charged for shape. GraphQL refuses this document for lacking a
    name, but the budget runs first: ``Big`` is over a post-parse ceiling, so the typed
    resource rejection is what the client sees.
    """
    payload = _post("/rp-shape/", document)
    extensions = _rejection(payload)
    assert extensions["code"] == RESOURCE_LIMIT_ERROR_CODE
    assert extensions["bound"] == bound
    assert extensions["charged"] == charged
    errors = json_list(payload, "errors")
    assert all("Must provide operation name" not in json_str(err, "message") for err in errors)


def test_nested_collections_are_charged_multiplicatively() -> None:
    """Two nested full pages cost their product, which is what the cost bound sees."""
    query = """
    {
      allCategories {
        edges { node { itemsConnection { edges { node { name } } } } }
      }
    }
    """
    extensions = _rejection(_post("/rp-cost/", query))
    assert extensions["bound"] == "max_collection_cost"
    assert json_int(extensions, "charged") > MAX_COST


@pytest.mark.parametrize(
    "document",
    [
        "{ nodes(ids: []) { ... on GenreType { booksConnection { edges { cursor } } } } }",
        """{ nodes(ids: []) { ...Books } }
        fragment Books on GenreType { booksConnection { edges { cursor } } }""",
    ],
    ids=["inline", "spread"],
)
def test_a_collection_behind_a_type_condition_is_charged(document: str) -> None:
    """A fragment's fields are looked up on the type it names; the interface has none of them."""
    extensions = _rejection(_post("/rp-cost/", document))
    assert extensions["bound"] == "max_collection_cost"
    # ``nodes(ids:)`` is charged its own bound, ``max_node_ids``, not ``max_list_rows``.
    assert extensions["charged"] == 200 + 200 * 100


@pytest.mark.parametrize("page", ["null", "1000"])
def test_a_page_size_that_narrows_nothing_is_charged_the_ceiling(page: str) -> None:
    """A null page and one over the ceiling both cost a full page."""
    query = (
        "{ allCategories(first: %s) { edges { node { itemsConnection { edges { cursor } } } } } }"
    )
    extensions = _rejection(_post("/rp-cost/", query % page))
    assert extensions["bound"] == "max_collection_cost"
    assert extensions["charged"] == 100 + 100 * 100


def test_relation_ids_in_a_fragment_no_spread_reaches_are_relation_ids() -> None:
    """A fragment on the mutation root is walked as a write, whatever operation is sent."""
    document = (
        "{ __typename } fragment F on Mutation { createBookViaCustomInput(data: "
        '{ title: "t", subtitle: "s", shelfId: 1, genres: ["1", "2", "3"] }) { node { title } } }'
    )
    extensions = _rejection(_post("/rp-values/", document))
    assert extensions["bound"] == "max_relation_ids_per_mutation"


def test_an_operation_kind_the_schema_does_not_define_is_left_to_validation() -> None:
    """Fakeshop has no subscription root: the walk charges no shape and validation answers."""
    payload = _post("/rp-shape/", "subscription { a: x b: x c: x d: x }")
    _no_rejection(payload)
    assert payload["data"] is None, payload
    assert json_list(payload, "errors"), payload


def test_an_introspection_document_is_charged_like_any_other() -> None:
    """Introspection is a document shape, not an exemption.

    ``__schema`` opens a subtree over every type, field and argument in the schema, and
    its nested ``types { fields { ... } }`` lists charge multiplicatively like any other
    nested collection.
    """
    extensions = _rejection(_post("/rp-cost/", "{ __schema { types { fields { name } } } }"))
    assert extensions["bound"] == "max_collection_cost"
    assert json_int(extensions, "charged") > MAX_COST


@pytest.mark.django_db
def test_an_explicit_small_page_narrows_the_collection_cost() -> None:
    """A two-by-two ordered page executes under the collection budget with decisive row witnesses."""
    seed_data(3)
    create_users(1)
    client = Client()
    client.force_login(get_user_model().objects.get(username="staff_1"))
    categories = list(products_models.Category.objects.order_by("name")[:2])
    pages: list[tuple[str, list[str]]] = []
    for category in categories:
        products_models.Category.objects.filter(pk=category.pk).update(is_private=False)
        products_models.Item.objects.filter(category=category).update(is_private=False)
        items = products_models.Item.objects.filter(category=category).order_by("name", "pk")
        pages.append((category.name, [item.name for item in items]))
    assert [category for category, names in pages if len(names) <= 2] == [], pages
    expected: list[JSONObject] = [
        {
            "node": {
                "name": category,
                "itemsConnection": {"edges": [{"node": {"name": name}} for name in names[:2]]},
            },
        }
        for category, names in pages
    ]
    payload = _post(
        "/rp-cost/",
        (
            "{ allCategories(first: 2, orderBy: [{name: ASC}]) { edges { node { "
            "name itemsConnection(first: 2, orderBy: [{name: ASC}]) { edges { node "
            "{ name } } } } } } }"
        ),
        client=client,
    )
    assert "errors" not in payload, payload
    assert payload["data"] == {"allCategories": {"edges": expected}}


@pytest.mark.django_db
def test_a_page_size_the_name_converter_renamed_narrows_the_collection_cost() -> None:
    """``first:`` and ``edges`` are recognized under the wire names a converter gave them.

    The schema publishes ``edges`` / ``node`` / ``first`` as ``rows`` / ``entry`` /
    ``take``. The budget tells a connection by its class and reads ``edges`` and ``first``
    by the Python names Strawberry declared them under, so ``take: 2`` narrows both pages
    and the ``rows`` list under each connection is not charged as a second collection,
    exactly as on the default-named twin above. The two-by-two ordered page resolves to
    the two categories and the first two items of each that ``take: 2`` asked for.
    """
    seed_data(3)
    create_users(1)
    client = Client()
    client.force_login(get_user_model().objects.get(username="staff_1"))
    categories = list(products_models.Category.objects.order_by("name")[:2])
    pages: list[tuple[str, list[str]]] = []
    for category in categories:
        products_models.Category.objects.filter(pk=category.pk).update(is_private=False)
        products_models.Item.objects.filter(category=category).update(is_private=False)
        items = products_models.Item.objects.filter(category=category).order_by("name", "pk")
        pages.append((category.name, [item.name for item in items]))
    assert [category for category, names in pages if len(names) <= 2] == [], pages
    expected: list[JSONObject] = [
        {
            "entry": {
                "name": category,
                "itemsConnection": {"rows": [{"entry": {"name": name}} for name in names[:2]]},
            },
        }
        for category, names in pages
    ]
    payload = _post(
        "/rp-cost-renamed/",
        (
            "{ allCategories(take: 2, orderBy: [{name: ASC}]) { rows { entry { name"
            " itemsConnection(take: 2, orderBy: [{name: ASC}]) { rows { entry { "
            "name } } } } } } }"
        ),
        client=client,
    )
    assert "errors" not in payload, payload
    assert payload["data"] == {"allCategories": {"rows": expected}}


def test_a_page_argument_other_than_first_or_last_does_not_narrow_the_collection_cost() -> None:
    """``after:`` names no page size, so both nested connections still charge full pages."""
    query = """
    {
      allCategories(after: null) {
        edges { node { itemsConnection(after: null) { edges { node { name } } } } }
      }
    }
    """
    extensions = _rejection(_post("/rp-cost/", query))
    assert extensions["bound"] == "max_collection_cost"
    assert json_int(extensions, "charged") > MAX_COST


# ---------------------------------------------------------------------------
# Value bounds: a tiny document carrying a large variable payload
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_a_nested_row_list_over_the_bound_is_rejected() -> None:
    """A list of input objects is a nested row set, charged on ``max_nested_rows``.

    The ``and`` combinator is a list of filter input objects, the shape nested
    serializer rows have on a write. Three branches against a bound of two must
    reject on ``max_nested_rows`` specifically: a row that only widened
    ``max_container_width`` or ``max_input_nodes`` would let the bound silently
    stop applying to the nested-row shape.
    """
    branches = ", ".join('{ name: { exact: "x" } }' for _ in range(MAX_NESTED_ROWS + 1))
    query = "{ allLibraryGenres(filter: { and: [%s] }) { name } }" % branches
    extensions = _rejection(_post("/rp-nested-rows/", query))
    assert extensions["bound"] == "max_nested_rows"
    assert extensions["charged"] == MAX_NESTED_ROWS + 1


@pytest.mark.django_db
def test_a_single_logic_object_keeps_nested_row_accounting() -> None:
    """An object coerced to one outer branch still charges its inner row list."""
    branches = ", ".join('{ name: { exact: "x" } }' for _ in range(MAX_NESTED_ROWS + 1))
    query = "{ allLibraryGenres(filter: { and: { or: [%s] } }) { name } }" % branches
    extensions = _rejection(_post("/rp-nested-rows/", query))
    assert extensions["bound"] == "max_nested_rows"
    assert extensions["charged"] == MAX_NESTED_ROWS + 1


@pytest.mark.django_db
def test_a_nested_row_list_at_the_bound_is_not_rejected() -> None:
    branches = ", ".join('{ name: { exact: "x" } }' for _ in range(MAX_NESTED_ROWS))
    query = "{ allLibraryGenres(filter: { and: [%s] }) { name } }" % branches
    payload = _post("/rp-nested-rows/", query)
    assert "errors" not in payload, payload
    assert payload["data"] == {"allLibraryGenres": []}


@pytest.mark.django_db
def test_a_nested_row_list_rides_in_through_one_variable() -> None:
    """The tiny-document / large-variable shape, on the nested-rows bound.

    ``$f`` carries the whole row list in a variable, so no document bracket
    reflects its width - the same tiny-document/large-payload shape the other
    value bounds are charged from, here answered from the declared input type
    of ``and`` rather than from any bracket in the text.
    """
    rows = [{"name": {"exact": "x"}}] * (MAX_NESTED_ROWS + 1)
    extensions = _rejection(
        _post(
            "/rp-nested-rows/",
            "query R($f: [GenreFilterInputType!]) { "
            "allLibraryGenres(filter: { and: $f }) { name } }",
            {"f": rows},
        ),
    )
    assert extensions["bound"] == "max_nested_rows"
    assert extensions["charged"] == MAX_NESTED_ROWS + 1


_NODES = "query N($ids: [ID!]!) { nodes(ids: $ids) { __typename } }"
_GENRE_IN = "query G($ids: [String!]) { allLibraryGenres(filter: { id: { in: $ids } }) { name } }"
_GENRE_FILTER = "query G($f: GenreFilterInputType) { allLibraryGenres(filter: $f) { name } }"


@pytest.mark.django_db
def test_node_refetch_ids_at_the_bound_are_not_rejected() -> None:
    genre = library_models.Genre.objects.create(name="BudgetGenre")
    gid = global_id_for(library_schema.GenreType, genre.pk)
    payload = _post("/rp-values/", _NODES, {"ids": [gid] * MAX_NODE_IDS})
    assert "errors" not in payload, payload
    assert payload["data"] == {"nodes": [{"__typename": "GenreType"}] * MAX_NODE_IDS}


@pytest.mark.django_db
def test_node_refetch_ids_over_the_bound_are_rejected_before_any_id_is_decoded() -> None:
    """A tiny document with a large variable payload, charged by spec-047 Decision 4.

    The rejection is charged from the variable list, so no GlobalID is decoded
    and no queryset is built; the query-count assertion is the evidence, since a
    decoded id would have driven at least one lookup.
    """
    seed_data(1)
    with CaptureQueriesContext(connection) as captured:
        payload = _post("/rp-values/", _NODES, {"ids": ["x"] * (MAX_NODE_IDS + 1)})
    extensions = _rejection(payload)
    assert extensions["bound"] == "max_node_ids"
    assert extensions["charged"] == MAX_NODE_IDS + 1
    sql = captured_sql(captured)
    assert tables_named(sql, *app_tables()) == [], sql


@pytest.mark.django_db
def test_node_refetch_ids_the_name_converter_renamed_are_charged_as_node_ids() -> None:
    """A ``nodes`` id list published as ``keys:`` is still the node-refetch family.

    The budget reads the argument by the Python name ``ids``, so one id over
    ``max_node_ids`` (and still within ``max_membership_items``) rejects on the
    node-id bound rather than passing as a membership list.
    """
    seed_data(1)
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            "/rp-values-renamed/",
            "query N($ids: [ID!]!) { nodes(keys: $ids) { __typename } }",
            {"ids": ["x"] * (MAX_NODE_IDS + 1)},
        )
    extensions = _rejection(payload)
    assert extensions["bound"] == "max_node_ids"
    assert extensions["charged"] == MAX_NODE_IDS + 1
    sql = captured_sql(captured)
    assert tables_named(sql, *app_tables()) == [], sql


@pytest.mark.django_db
def test_a_variable_default_feeding_a_renamed_ids_argument_is_charged_as_node_ids() -> None:
    """A default charged at its definition takes the family of the argument it fills.

    The supplied ``$v`` shadows its default, so validation still parses the
    default at the definition. ``$v`` feeds ``nodes(keys:)``, the argument
    Strawberry declared ``ids``, so the default is a node-refetch list over
    ``max_node_ids`` (and within ``max_membership_items``) whatever the client
    named the variable.
    """
    seed_data(1)
    default = ", ".join('"x"' for _ in range(MAX_NODE_IDS + 1))
    payload = _post(
        "/rp-values-renamed/",
        "query N($v: [ID!]! = [%s]) { nodes(keys: $v) { __typename } }" % default,
        {"v": []},
    )
    extensions = _rejection(payload)
    assert extensions["bound"] == "max_node_ids"
    assert extensions["charged"] == MAX_NODE_IDS + 1


@pytest.mark.django_db
def test_legacy_global_id_node_refetch_ids_are_charged_as_node_ids() -> None:
    """``relay_use_legacy_global_id`` publishes the id scalar as ``GlobalID``, still a node id.

    The budget identifies the node-id scalar by the schema's binding of
    Strawberry's ``ID`` / ``GlobalID``, never by the name ``ID``, so a list one
    over ``max_node_ids`` (and within ``max_membership_items``) rejects on the
    node-id bound.
    """
    seed_data(1)
    payload = _post(
        "/rp-values-legacy-global-id/",
        "query N($ids: [GlobalID!]!) { nodes(ids: $ids) { __typename } }",
        {"ids": ["x"] * (MAX_NODE_IDS + 1)},
    )
    extensions = _rejection(payload)
    assert extensions["bound"] == "max_node_ids"
    assert extensions["charged"] == MAX_NODE_IDS + 1


@pytest.mark.django_db
def test_an_unselected_operations_default_feeding_ids_through_a_fragment_is_node_ids() -> None:
    """The argument a default fills is found through the fragments its operation spreads.

    ``Other`` is not selected, so validation still parses its default at the
    definition, and ``$v`` reaches ``nodes(ids:)`` only inside ``F``. The default
    is therefore a node-refetch list, one over ``max_node_ids`` (and within
    ``max_membership_items``). A repeated spread and one naming no fragment
    change nothing.
    """
    seed_data(1)
    default = ", ".join('"x"' for _ in range(MAX_NODE_IDS + 1))
    document = (
        "query Picked { __typename } "
        "query Other($v: [ID!]! = [%s]) { ...F ...F ...Missing } "
        "fragment F on Query { nodes(ids: $v) { __typename } }" % default
    )
    extensions = _rejection(_post_named("/rp-values/", document, "Picked"))
    assert extensions["bound"] == "max_node_ids"
    assert extensions["charged"] == MAX_NODE_IDS + 1


@pytest.mark.django_db
def test_duplicate_node_ids_are_charged_positionally() -> None:
    """Duplicates cost what they cost: the framework reassembles every position.

    The database may collapse an ``IN`` predicate, but ``DjangoNodesField``
    preserves duplicates positionally, so charging the deduplicated width would
    charge for work the request does not do.
    """
    extensions = _rejection(_post("/rp-values/", _NODES, {"ids": ["same"] * (MAX_NODE_IDS + 1)}))
    assert extensions["charged"] == MAX_NODE_IDS + 1


@pytest.mark.django_db
def test_an_empty_id_list_is_not_rejected() -> None:
    payload = _post("/rp-values/", _NODES, {"ids": []})
    assert "errors" not in payload, payload
    assert payload["data"] == {"nodes": []}


@pytest.mark.django_db
def test_membership_list_over_the_bound_is_rejected() -> None:
    extensions = _rejection(_post("/rp-values/", _GENRE_IN, {"ids": ["1"] * (MAX_MEMBERSHIP + 1)}))
    assert extensions["bound"] == "max_membership_items"


@pytest.mark.django_db
def test_a_single_logic_object_keeps_membership_accounting() -> None:
    """An object coerced to one logic branch still charges its membership list."""
    genre = library_models.Genre.objects.create(name="SingleObjectMembership")
    gid = global_id_for(library_schema.GenreType, genre.pk)
    members = ", ".join(json.dumps(gid) for _ in range(MAX_MEMBERSHIP + 1))
    query = "{ allLibraryGenres(filter: { and: { id: { in: [%s] } } }) { name } }" % members
    extensions = _rejection(_post("/rp-values/", query))
    assert extensions["bound"] == "max_membership_items"
    assert extensions["charged"] == MAX_MEMBERSHIP + 1


@pytest.mark.django_db
def test_membership_list_at_the_bound_is_not_rejected() -> None:
    genre = library_models.Genre.objects.create(name="BudgetGenre")
    library_models.Genre.objects.create(name="Nonmatch")
    gid = global_id_for(library_schema.GenreType, genre.pk)
    payload = _post("/rp-values/", _GENRE_IN, {"ids": [gid] * MAX_MEMBERSHIP})
    assert "errors" not in payload, payload
    assert payload["data"] == {"allLibraryGenres": [{"name": "BudgetGenre"}]}


def _membership_default_query(gid: str, width: int) -> str:
    """A real membership default whose only varying property is its positional width."""
    default = json.dumps([gid] * width)
    return (
        "query MyQuery($ids: [String!] = "
        + default
        + ") { allLibraryGenres(filter: {id: {in: $ids}}) {name} }"
    )


def _post_omitting_the_membership_default(width: int) -> JSONObject:
    """Post ``_membership_default_query`` at ``width`` with its variable omitted."""
    genre = library_models.Genre.objects.create(name="DefaultGenre")
    library_models.Genre.objects.create(name="Nonmatch")
    gid = global_id_for(library_schema.GenreType, genre.pk)
    return _post("/rp-values/", _membership_default_query(gid, width), {})


@pytest.mark.django_db
def test_an_omitted_variable_default_at_the_membership_bound_returns_the_matching_row() -> None:
    """Omission substitutes the real default, and at the bound it filters to its one genre.

    One member wider is refused by
    ``test_variable_default_value_in_operation_header_is_rejected_when_omitted``.
    """
    payload = _post_omitting_the_membership_default(MAX_MEMBERSHIP)
    assert "errors" not in payload, payload
    assert payload["data"] == {"allLibraryGenres": [{"name": "DefaultGenre"}]}


@pytest.mark.django_db
def test_variable_default_value_in_operation_header_is_rejected_when_omitted() -> None:
    """Omission charges the real default against ``max_membership_items``."""
    payload = _post_omitting_the_membership_default(MAX_MEMBERSHIP + 1)
    assert payload == _refusal_envelope(
        "max_membership_items",
        "a membership list carries more items than the policy allows",
        charged=MAX_MEMBERSHIP + 1,
        limit=MAX_MEMBERSHIP,
    ), payload


def _post_overriding_the_membership_default(width: int) -> JSONObject:
    """Post a ``width``-member list over a default exactly at the membership bound."""
    genre = library_models.Genre.objects.create(name="RuntimeGenre")
    default = library_models.Genre.objects.create(name="DefaultGenre")
    gid = global_id_for(library_schema.GenreType, genre.pk)
    default_gid = global_id_for(library_schema.GenreType, default.pk)
    return _post(
        "/rp-values/",
        _membership_default_query(default_gid, MAX_MEMBERSHIP),
        {"ids": [gid] * width},
    )


@pytest.mark.django_db
def test_a_supplied_variable_under_the_membership_bound_replaces_its_default() -> None:
    """A supplied two-member list is the one the filter reads, not the default it replaced.

    A supplied list over the bound is refused by
    ``test_variable_default_value_in_operation_header_ignored_when_overridden``.
    """
    payload = _post_overriding_the_membership_default(2)
    assert "errors" not in payload, payload
    assert payload["data"] == {"allLibraryGenres": [{"name": "RuntimeGenre"}]}


@pytest.mark.django_db
def test_variable_default_value_in_operation_header_ignored_when_overridden() -> None:
    """The supplied list, not the default it replaced, is charged at the use site."""
    payload = _post_overriding_the_membership_default(MAX_MEMBERSHIP + 1)
    assert payload == _refusal_envelope(
        "max_membership_items",
        "a membership list carries more items than the policy allows",
        charged=MAX_MEMBERSHIP + 1,
        limit=MAX_MEMBERSHIP,
    ), payload


@pytest.mark.django_db
def test_a_wide_filter_tree_is_charged_by_container_width() -> None:
    """An ``and``/``or`` tree's WIDTH is bounded, not only its depth."""
    branches = ", ".join('{ name: { exact: "x" } }' for _ in range(MAX_CONTAINER_WIDTH + 1))
    query = "{ allLibraryGenres(filter: { and: [%s] }) { name } }" % branches
    extensions = _rejection(_post("/rp-values/", query))
    assert extensions["bound"] == "max_container_width"


@pytest.mark.django_db
def test_relation_ids_in_one_mutation_are_bounded() -> None:
    mutation = (
        "mutation B($d: BookInput!) { createBookViaCustomInput(data: $d) "
        "{ node { title } errors { field messages } } }"
    )
    variables = {
        "d": {
            "title": "t",
            "subtitle": "s",
            "shelfId": 1,
            "genres": ["1"] * (MAX_RELATION_IDS + 1),
        },
    }
    extensions = _rejection(_post("/rp-values/", mutation, variables))
    assert extensions["bound"] == "max_relation_ids_per_mutation"


@pytest.mark.django_db
def test_a_default_the_client_overrides_is_not_the_mutation_fields_relation_ids() -> None:
    """The field carries the ids it was sent; the default they replace is counted on its own.

    Two ids fill the per-field bound, and the third is the default's: over that bound only
    if it were the field's, and inside the request's aggregate.
    """
    payload = _post(
        "/rp-values/",
        'mutation B($g: [ID!] = ["9"]) { createBookViaCustomInput(data: '
        '{ title: "t", subtitle: "s", shelfId: 1, genres: $g }) '
        "{ node { title } errors { field messages } } }",
        {"g": ["1", "2"]},
    )
    _no_rejection(payload)


@pytest.mark.django_db
def test_relation_ids_across_several_mutation_fields_are_bounded_in_aggregate() -> None:
    """Two writes that each pass the per-field bound can still exceed the request's.

    Serial mutation fields are one request's worth of work, so the aggregate
    bound is the one that sees a batch assembled out of individually-legal
    writes.
    """
    mutation = """
    mutation B($a: BookInput!, $b: BookInput!) {
      first: createBookViaCustomInput(data: $a) { node { title } }
      second: createBookViaCustomInput(data: $b) { node { title } }
    }
    """
    payload = {
        "title": "t",
        "subtitle": "s",
        "shelfId": 1,
        "genres": ["1", "2"],
    }
    extensions = _rejection(
        _post("/rp-values/", mutation, {"a": payload, "b": dict(payload)}),
    )
    assert extensions["bound"] == "max_relation_ids_total"
    assert extensions["charged"] == 4


@pytest.mark.django_db
def test_one_variable_spliced_into_two_mutation_fields_is_charged_twice() -> None:
    """One variable read by two mutation fields is charged at both.

    ``$g`` is ONE Python list object, and splicing it into two mutation fields resolves to
    that same object both times. Two fields of two ids apiece are 4 against an aggregate
    of 3; charged once per container they would be 2, and pass.
    """
    mutation = """
    mutation B($g: [ID!]!) {
      first: createBookViaCustomInput(
        data: { title: "t", subtitle: "s", shelfId: 1, genres: $g }
      ) { node { title } }
      second: createBookViaCustomInput(
        data: { title: "u", subtitle: "s", shelfId: 1, genres: $g }
      ) { node { title } }
    }
    """
    extensions = _rejection(_post("/rp-values/", mutation, {"g": ["1", "2"]}))
    assert extensions["bound"] == "max_relation_ids_total"
    assert extensions["charged"] == 4


# ---------------------------------------------------------------------------
# Raw-pk relation id sets: the write input's own bind record, not the scalar name
# ---------------------------------------------------------------------------


#: A ``Shelf`` write carries raw-pk relation lists on every flavor (the related
#: ``BranchType`` primary is non-Relay, so the ids render ``[Int!]``), while the
#: ``Book`` writes are the GlobalID twins (``[ID!]``). A name-keyed rule charges
#: the ``[ID!]`` twins and passes every raw-pk list as a membership list; the
#: bind specs - the same records the request-time decode walks - are what
#: classify both spellings alike.
_RAW_PK_SHELF_MODEL = (
    "mutation S($d: ShelfAlt_ubranchesBranchCodeConditionInput!) { createShelf(data: $d) "
    "{ result { code } errors { field messages } } }"
)
_RAW_PK_SHELF_FORM = (
    "mutation S($d: ShelfRelationsFormInput!) { createShelfViaForm(data: $d) "
    "{ result { code } errors { field messages } } }"
)
_RAW_PK_SHELF_SERIALIZER = (
    "mutation S($d: AltBranchesShelfSerializerInput!) { "
    "createShelfViaAltBranchesSerializer(data: $d) "
    "{ result { code } errors { field messages } } }"
)
_GLOBAL_ID_SERIALIZER_UPDATE = (
    "mutation U($id: ID!, $d: BookGenresSerializerPartialInput!) { "
    "updateBookGenresViaSerializer(id: $id, data: $d) "
    "{ node { title } errors { field messages } } }"
)


def _data_input_type(field: str) -> str:
    """Return the generated input type name of a mutation field's ``data`` argument.

    Serializer hook-derived input names carry a descriptor digest, so the nested
    row's input type is read off the probe schema instead of being hard-coded.
    """
    mutation_type = _probe_schema(())._schema.mutation_type
    assert mutation_type is not None
    named_type = get_named_type(graphql_type_of(graphql_fields(mutation_type)[field].args["data"]))
    assert named_type is not None
    return named_type.name


@pytest.mark.django_db
def test_a_raw_pk_model_relation_list_over_the_bound_is_rejected() -> None:
    """A raw-pk relation list charges the relation bound, like its GlobalID twin.

    ``createShelf``'s ``altBranches`` renders ``[Int!]``, a type that says nothing of a
    relation. The bind spec the owning mutation stashed is what classifies the list:
    width 3 against a per-mutation bound of 2.
    """
    variables = {"d": {"code": "RP-Model", "altBranches": [1, 1, 1]}}
    extensions = _rejection(_post("/rp-values/", _RAW_PK_SHELF_MODEL, variables))
    assert extensions["bound"] == "max_relation_ids_per_mutation"
    assert extensions["charged"] == MAX_RELATION_IDS + 1


@pytest.mark.django_db
def test_a_raw_pk_form_relation_list_over_the_bound_is_rejected() -> None:
    """The FORM flavor's raw-pk M2M charges the relation bound like its model twin."""
    extensions = _rejection(
        _post(
            "/rp-values/",
            _RAW_PK_SHELF_FORM,
            {"d": {"code": "RP-F", "altBranches": [1, 1, 1]}},
        ),
    )
    assert extensions["bound"] == "max_relation_ids_per_mutation"
    assert extensions["charged"] == MAX_RELATION_IDS + 1


@pytest.mark.django_db
def test_a_raw_pk_serializer_relation_list_over_the_bound_is_rejected() -> None:
    """The SERIALIZER flavor's raw-pk M2M charges the relation bound like its twins."""
    extensions = _rejection(
        _post(
            "/rp-values/",
            _RAW_PK_SHELF_SERIALIZER,
            {"d": {"code": "RP-2", "altBranches": [1, 1, 1]}},
        ),
    )
    assert extensions["bound"] == "max_relation_ids_per_mutation"
    assert extensions["charged"] == MAX_RELATION_IDS + 1


@pytest.mark.django_db
def test_a_nested_serializer_row_relation_list_is_charged_against_the_field() -> None:
    """A raw-pk relation list inside a NESTED row charges its enclosing field.

    ``createBranchWithNestedShelves`` carries ``shelves: [<row>!]``, and each row
    exposes a raw-pk ``altBranches`` list. The nested rows' own bind specs (the
    ``nested_specs`` records on the enclosing field's spec) classify the nested
    list, so a hostile client cannot park relation ids a level deep where the
    scalar name - absent here - would never see them.
    """
    input_type = _data_input_type("createBranchWithNestedShelves")
    mutation = (
        "mutation N($d: " + input_type + "!) { createBranchWithNestedShelves(data: $d) "
        "{ result { id } errors { field messages } } }"
    )
    variables = {
        "d": {"name": "RP-Nested", "shelves": [{"code": "RP-N1", "altBranches": [1, 1, 1]}]},
    }
    extensions = _rejection(_post("/rp-values/", mutation, variables))
    assert extensions["bound"] == "max_relation_ids_per_mutation"
    assert extensions["charged"] == MAX_RELATION_IDS + 1


@pytest.mark.django_db
def test_a_global_id_relation_list_still_charges_the_relation_bound() -> None:
    """A generated write's ``GlobalID`` relation list charges the same bound as a raw-pk one.

    The serializer UPDATE shape's relation list renders ``[ID!]``, which its bind spec and
    its type classify alike.
    """
    extensions = _rejection(
        _post(
            "/rp-values/",
            _GLOBAL_ID_SERIALIZER_UPDATE,
            {"id": "Qm9vazox", "d": {"genres": ["1", "2", "3"]}},
        ),
    )
    assert extensions["bound"] == "max_relation_ids_per_mutation"
    assert extensions["charged"] == MAX_RELATION_IDS + 1


@pytest.mark.django_db
def test_raw_pk_relation_lists_at_the_bound_execute() -> None:
    """The bound is a ceiling over legal writes, not a wall in front of them.

    Two visible branches at a per-field bound of two run the whole decode +
    write path: the bound charges the shape, and a legal width still writes.
    """
    home = library_models.Branch.objects.create(name="RPHome", city="open")
    alt1 = library_models.Branch.objects.create(name="RPAlt1", city="open")
    alt2 = library_models.Branch.objects.create(name="RPAlt2", city="open")
    payload = _post(
        "/rp-values/",
        _RAW_PK_SHELF_MODEL,
        {"d": {"code": "RP-OK", "branchId": home.pk, "altBranches": [alt1.pk, alt2.pk]}},
    )
    _no_rejection(payload)
    assert json_at(payload, "data", "createShelf", "result", "code") == "RP-OK"
    shelf = library_models.Shelf.objects.get(code="RP-OK")
    assert set(shelf.alt_branches.values_list("pk", flat=True)) == {alt1.pk, alt2.pk}


@pytest.mark.django_db
def test_raw_pk_relation_ids_across_fields_accumulate_in_the_aggregate() -> None:
    """Two raw-pk writes that each pass the per-field bound exhaust the request's total.

    The aggregate is the bound that sees a batch assembled out of
    individually-legal writes, whatever flavor each write rides. Two model
    fields of two raw-pk ids apiece are 4 against an aggregate of 3 - and the
    per-field counter reset between them is what proves the aggregate is a
    separate budget, not the per-field one misfiring.
    """
    mutation = """
    mutation S(
      $a: ShelfAlt_ubranchesBranchCodeConditionInput!
      $b: ShelfAlt_ubranchesBranchCodeConditionInput!
    ) {
      first: createShelf(data: $a) { result { code } }
      second: createShelf(data: $b) { result { code } }
    }
    """
    variables = {
        "a": {"code": "RP-A", "altBranches": [1, 2]},
        "b": {"code": "RP-2", "altBranches": [1, 2]},
    }
    extensions = _rejection(_post("/rp-values/", mutation, variables))
    assert extensions["bound"] == "max_relation_ids_total"
    assert extensions["charged"] == 4


@pytest.mark.django_db
def test_single_nested_row_objects_accumulate_relation_ids_in_aggregate() -> None:
    """Two single-object writes charge every nested relation id to the request total."""
    alt1 = library_models.Branch.objects.create(name="RPAggregateAlt1", city="open")
    alt2 = library_models.Branch.objects.create(name="RPAggregateAlt2", city="open")
    input_type = _data_input_type("createBranchWithNestedShelves")
    mutation = (
        "mutation B($a: " + input_type + "!, $b: " + input_type + "!) { "
        "first: createBranchWithNestedShelves(data: $a) { result { name } } "
        "second: createBranchWithNestedShelves(data: $b) { result { name } } }"
    )
    variables = {
        "a": {
            "name": "RP-AggregateSingleA",
            "shelves": {"code": "RP-AggregateShelfA", "altBranches": [alt1.pk, alt2.pk]},
        },
        "b": {
            "name": "RP-AggregateSingleB",
            "shelves": {"code": "RP-AggregateShelfB", "altBranches": [alt1.pk, alt2.pk]},
        },
    }
    extensions = _rejection(_post("/rp-values/", mutation, variables))
    assert extensions["bound"] == "max_relation_ids_total"
    assert extensions["charged"] == MAX_RELATION_IDS_TOTAL + 1
    assert not library_models.Branch.objects.filter(name__startswith="RP-AggregateSingle").exists()


@pytest.mark.django_db
def test_a_global_id_relation_and_a_raw_pk_relation_share_one_aggregate() -> None:
    """One aggregate budget, two spellings of the same write.

    The request batches a raw-pk model write (2 ids) with a GlobalID serializer
    update (2 ids): both charge ``max_relation_ids_total``, so a batch assembled
    from differently-typed relation lists cannot spend more than one budget.
    """
    mutation = """
    mutation M(
      $s: ShelfAlt_ubranchesBranchCodeConditionInput!
      $d: BookGenresSerializerPartialInput!
      $id: ID!
    ) {
      shelf: createShelf(data: $s) { result { code } }
      book: updateBookGenresViaSerializer(id: $id, data: $d) { node { title } }
    }
    """
    variables = {
        "s": {"code": "RP-3", "altBranches": [1, 2]},
        "id": "Qm9vazox",
        "d": {"genres": ["1", "2"]},
    }
    extensions = _rejection(_post("/rp-values/", mutation, variables))
    assert extensions["bound"] == "max_relation_ids_total"
    assert extensions["charged"] == 4


@pytest.mark.django_db
def test_a_nested_row_relation_list_at_the_bound_is_not_rejected() -> None:
    """A legal nested relation writes its actual target and returns a clean envelope."""
    alt = library_models.Branch.objects.create(name="RPAlt", city="open")
    input_type = _data_input_type("createBranchWithNestedShelves")
    mutation = (
        "mutation N($d: "
        + input_type
        + "!) { createBranchWithNestedShelves(data: $d) { result { name } errors { field messages } } }"
    )
    variables = {
        "d": {"name": "RP-NestedOK", "shelves": [{"code": "RP-N2", "altBranches": [alt.pk]}]},
    }
    payload = _post("/rp-values/", mutation, variables)
    assert "errors" not in payload, payload
    assert payload["data"] == {
        "createBranchWithNestedShelves": {"result": {"name": "RP-NestedOK"}, "errors": []},
    }
    shelf = library_models.Shelf.objects.get(code="RP-N2", branch__name="RP-NestedOK")
    assert list(shelf.alt_branches.values_list("pk", flat=True)) == [alt.pk]


@pytest.mark.django_db
def test_a_single_nested_row_object_keeps_relation_accounting() -> None:
    """A variable object coerced to one nested row still charges its relation list."""
    input_type = _data_input_type("createBranchWithNestedShelves")
    mutation = (
        "mutation N($d: " + input_type + "!) { createBranchWithNestedShelves(data: $d) "
        "{ result { id } errors { field messages } } }"
    )
    variables = {
        "d": {
            "name": "RP-SingleObject",
            "shelves": {"code": "RP-SingleShelf", "altBranches": [1, 1, 1]},
        },
    }
    extensions = _rejection(_post("/rp-values/", mutation, variables))
    assert extensions["bound"] == "max_relation_ids_per_mutation"
    assert extensions["charged"] == MAX_RELATION_IDS + 1


@pytest.mark.django_db
def test_a_single_nested_row_object_with_valid_relation_ids_is_bounded() -> None:
    """Three valid relation ids in one nested object meet the per-mutation refusal."""
    alt1 = library_models.Branch.objects.create(name="RPValidAlt1", city="open")
    alt2 = library_models.Branch.objects.create(name="RPValidAlt2", city="open")
    alt3 = library_models.Branch.objects.create(name="RPValidAlt3", city="open")
    input_type = _data_input_type("createBranchWithNestedShelves")
    mutation = (
        "mutation N($d: " + input_type + "!) { createBranchWithNestedShelves(data: $d) "
        "{ result { name } errors { field messages } } }"
    )
    variables = {
        "d": {
            "name": "RP-SingleValid",
            "shelves": {"code": "RP-SingleValidShelf", "altBranches": [alt1.pk, alt2.pk, alt3.pk]},
        },
    }
    extensions = _rejection(_post("/rp-values/", mutation, variables))
    assert extensions["bound"] == "max_relation_ids_per_mutation"
    assert extensions["charged"] == MAX_RELATION_IDS + 1
    assert not library_models.Branch.objects.filter(name="RP-SingleValid").exists()
    assert not library_models.Shelf.objects.filter(code="RP-SingleValidShelf").exists()


@pytest.mark.django_db
def test_an_inline_single_nested_row_object_keeps_relation_accounting() -> None:
    """An inline object coerced to one nested row still charges its relation list."""
    mutation = (
        'mutation { createBranchWithNestedShelves(data: { name: "RP-InlineObject", '
        'shelves: { code: "RP-InlineShelf", altBranches: [1, 1, 1] } }) '
        "{ result { id } errors { field messages } } }"
    )
    extensions = _rejection(_post("/rp-values/", mutation))
    assert extensions["bound"] == "max_relation_ids_per_mutation"
    assert extensions["charged"] == MAX_RELATION_IDS + 1


@pytest.mark.django_db
def test_a_single_nested_row_object_at_the_bound_executes() -> None:
    """A single object is valid as one nested row and writes its declared relation."""
    alt = library_models.Branch.objects.create(name="RPSingleAlt", city="open")
    input_type = _data_input_type("createBranchWithNestedShelves")
    mutation = (
        "mutation N($d: " + input_type + "!) { createBranchWithNestedShelves(data: $d) "
        "{ result { name } errors { field messages } } }"
    )
    variables = {
        "d": {
            "name": "RP-SingleObjectOK",
            "shelves": {"code": "RP-SingleShelfOK", "altBranches": [alt.pk]},
        },
    }
    payload = _post("/rp-values/", mutation, variables)
    assert "errors" not in payload, payload
    assert payload["data"] == {
        "createBranchWithNestedShelves": {"result": {"name": "RP-SingleObjectOK"}, "errors": []},
    }
    shelf = library_models.Shelf.objects.get(
        code="RP-SingleShelfOK",
        branch__name="RP-SingleObjectOK",
    )
    assert list(shelf.alt_branches.values_list("pk", flat=True)) == [alt.pk]


@pytest.mark.django_db
def test_a_single_relation_inside_a_generated_mutation_input_stays_single() -> None:
    """One FK is not a relation list; a legal generated mutation persists that exact target."""
    branch = library_models.Branch.objects.create(name="RPSingle", city="open")
    mutation = (
        "mutation S($d: ShelfAlt_ubranchesBranchCodeConditionInput!) { "
        "createShelf(data: $d) { result { code } errors { field messages } } }"
    )
    payload = _post("/rp-values/", mutation, {"d": {"code": "RP-OK", "branchId": branch.pk}})
    assert "errors" not in payload, payload
    assert payload["data"] == {"createShelf": {"result": {"code": "RP-OK"}, "errors": []}}
    assert library_models.Shelf.objects.get(code="RP-OK").branch_id == branch.pk


@pytest.mark.django_db
def test_a_deeply_nested_variable_value_is_bounded_by_value_depth() -> None:
    """The bound the pre-parse depth scan structurally cannot supply.

    ``max_depth`` counts brackets in the document TEXT; this document nests two
    deep however deep its variable is. Without a value-depth bound a payload
    hundreds of levels deep passes every document bound and every total, because
    each level is one node wide.
    """
    payload = {"and": [{"and": [{"name": {"exact": "x"}}]}]}
    extensions = _rejection(
        _post("/rp-value-depth/", _GENRE_FILTER, {"f": payload}),
    )
    assert extensions["bound"] == "max_value_depth"
    assert extensions["limit"] == MAX_VALUE_DEPTH


@pytest.mark.django_db
def test_an_empty_container_ending_the_chain_is_a_level_of_value_depth() -> None:
    """A list or input object is a level of the chain whether or not it holds anything.

    The first payload ends in an empty input object at the fifth level, one past
    the bound; the second ends in an empty list at the fourth, inside it.
    """
    over: dict[str, object] = {"and": [{"and": [{}]}]}
    extensions = _rejection(_post("/rp-value-depth/", _GENRE_FILTER, {"f": over}))
    assert extensions["bound"] == "max_value_depth"
    assert extensions["charged"] == MAX_VALUE_DEPTH + 1
    at_bound: dict[str, object] = {"and": [{"and": []}]}
    within = _post("/rp-value-depth/", _GENRE_FILTER, {"f": at_bound})
    assert "errors" not in within, within


@pytest.mark.django_db
def test_a_shallow_variable_value_is_not_rejected_on_value_depth() -> None:
    payload = _post("/rp-value-depth/", _GENRE_FILTER, {"f": {"name": {"exact": "x"}}})
    assert "errors" not in payload, payload
    assert payload["data"] == {"allLibraryGenres": []}


@pytest.mark.django_db
def test_a_scalar_larger_than_the_byte_bound_is_rejected() -> None:
    mutation = (
        "mutation S($d: ShelfSerializerInput!) { createShelfViaSerializer(data: $d) "
        "{ result { code } errors { field messages } } }"
    )
    variables = {"d": {"code": "c" * (MAX_SCALAR_BYTES + 1), "branchId": 1}}
    extensions = _rejection(_post("/rp-values/", mutation, variables))
    assert extensions["bound"] == "max_scalar_bytes"
    assert extensions["charged"] == MAX_SCALAR_BYTES + 1


def test_an_inline_string_argument_is_bounded_by_scalar_bytes() -> None:
    """A string literal in the document is charged the same bound as a variable string."""
    name = "Q" * (MAX_SCALAR_BYTES + 1)
    extensions = _rejection(
        _post("/rp-values/", '{ __type(name: "%s") { name } }' % name),
    )
    assert extensions["bound"] == "max_scalar_bytes"
    assert extensions["charged"] == MAX_SCALAR_BYTES + 1


@pytest.mark.django_db
def test_total_input_nodes_are_bounded_across_one_filter() -> None:
    """A filter whose every container is within its width can still exhaust the node budget."""
    branches = ", ".join(
        '{ name: { exact: "x" }, id: { exact: "1" } }' for _ in range(MAX_CONTAINER_WIDTH)
    )
    query = "{ allLibraryGenres(filter: { or: [%s] }) { name } }" % branches
    extensions = _rejection(_post("/rp-values/", query))
    assert extensions["bound"] == "max_input_nodes"


def _charged_exactly(
    mount: str,
    bound: str,
    charge: int,
    query: str,
    variables: Mapping[str, object] | None = None,
) -> JSONObject:
    """Assert ``query`` is refused on ``bound`` one below ``charge`` and admitted at it.

    ``mount`` is formatted with the bound each request runs under. The refusal names the
    bound and charges ``charge``; the admitted envelope is returned for the row to read.
    """
    extensions = _rejection(_post(mount % (charge - 1), query, variables))
    assert extensions["bound"] == bound
    assert extensions["charged"] == charge
    admitted = _post(mount % charge, query, variables)
    _no_rejection(admitted)
    return admitted


#: A filter whose ``and`` list is given one input object, which GraphQL coerces to a
#: one-item list: five input nodes (the filter, the list, its item, ``name``, ``"x"``) and
#: four levels of value depth.
_COERCED_AND = {"and": {"name": {"exact": "x"}}}
_COERCED_AND_LITERAL = '{and: {name: {exact: "x"}}}'


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("query", "variables"),
    [
        (_GENRE_FILTER, {"f": _COERCED_AND}),
        (
            "query G($f: GenreFilterInputType = %s) { allLibraryGenres(filter: $f) { name } }"
            % _COERCED_AND_LITERAL,
            None,
        ),
        ("{ allLibraryGenres(filter: %s) { name } }" % _COERCED_AND_LITERAL, None),
        (
            "query G($x: String) { allLibraryGenres(filter: {and: {name: {exact: $x}}}) { name } }",
            {"x": "x"},
        ),
    ],
    ids=[
        "variable",
        "variable-default",
        "inline-literal",
        "spliced-variable",
    ],
)
def test_an_object_coerced_to_a_list_is_charged_the_list_as_an_input_node(
    query: str,
    variables: Mapping[str, object] | None,
) -> None:
    """An input object given for a list argument charges the one-item list it is coerced to.

    Whichever place the request carries it from, the value costs what the explicit
    one-item list costs, one node more than the object alone.
    """
    library_models.Genre.objects.create(name="Fantasy")
    admitted = _charged_exactly("/rp-input-nodes-%d/", "max_input_nodes", 5, query, variables)
    assert admitted == {"data": {"allLibraryGenres": []}}


@pytest.mark.django_db
def test_an_object_coerced_to_a_list_keeps_every_repeated_literal_field() -> None:
    """Wrapping a coerced literal object charges each field it repeats before validation."""
    query = '{ allLibraryGenres(filter: {and: {name: {exact: "a" exact: "b"}}}) { name } }'
    admitted = _charged_exactly("/rp-input-nodes-%d/", "max_input_nodes", 6, query)
    assert admitted["data"] is None, admitted
    messages = [json_str(error, "message") for error in json_list(admitted, "errors")]
    assert messages == ["There can be only one input field named 'exact'."]


@pytest.mark.django_db
def test_an_object_coerced_to_a_list_is_charged_at_every_reference() -> None:
    """One variable object coerced at two use sites charges two coerced value trees."""
    query = (
        "query G($f: GenreFilterInputType) { a: allLibraryGenres(filter: $f) { name } "
        "b: allLibraryGenres(filter: $f) { name } }"
    )
    admitted = _charged_exactly(
        "/rp-input-nodes-%d/",
        "max_input_nodes",
        10,
        query,
        {"f": _COERCED_AND},
    )
    assert admitted == {"data": {"a": [], "b": []}}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("value", "depth"),
    [(_COERCED_AND, 4), ({"and": {}}, 3)],
    ids=["filled-item", "empty-item"],
)
def test_an_object_coerced_to_a_list_is_charged_the_list_as_a_depth_level(
    value: dict[str, object],
    depth: int,
) -> None:
    """The coerced one-item list is a level of value depth between the field and its object.

    An empty object item is a level of its own below that list.
    """
    admitted = _charged_exactly(
        "/rp-value-depth-%d/",
        "max_value_depth",
        depth,
        _GENRE_FILTER,
        {"f": value},
    )
    assert admitted == {"data": {"allLibraryGenres": []}}


def test_an_object_coerced_through_nested_list_types_charges_every_list_level() -> None:
    """An object given for a list of lists is coerced to two lists, each a level of depth."""
    admitted = _charged_exactly(
        "/rp-nested-pairs-%d/",
        "max_value_depth",
        3,
        "query P($p: [[PairInput]]) { nestedPairs(p: $p) }",
        {"p": {"a": "x"}},
    )
    assert admitted == {"data": {"nestedPairs": [["x"]]}}


# ---------------------------------------------------------------------------
# Every value validation converts: directives, defaults, unreached definitions
# ---------------------------------------------------------------------------


#: One string literal a byte over ``MAX_SCALAR_BYTES``, parked in each row below
#: at a position the selected operation's field arguments never read.
_OVER_BYTES = "x" * (MAX_SCALAR_BYTES + 1)


def _assert_over_bytes(payload: JSONObject) -> None:
    """Assert ``payload`` is the scalar-byte rejection of exactly ``_OVER_BYTES``."""
    extensions = _rejection(payload)
    assert extensions["bound"] == "max_scalar_bytes"
    assert extensions["charged"] == MAX_SCALAR_BYTES + 1


def _assert_over_nodes(payload: JSONObject) -> None:
    """Assert ``payload`` is the input-node rejection one node past ``MAX_INPUT_NODES``."""
    extensions = _rejection(payload)
    assert extensions["bound"] == "max_input_nodes"
    assert extensions["charged"] == MAX_INPUT_NODES + 1


def _included_fields(count: int) -> str:
    """``count`` aliased ``__typename`` selections, each carrying one ``@include`` value."""
    return " ".join(f"f{index}: __typename @include(if: true)" for index in range(count))


def test_field_directive_values_at_the_node_bound_are_admitted() -> None:
    payload = _post("/rp-values/", "{ %s }" % _included_fields(MAX_INPUT_NODES))
    _no_rejection(payload)
    assert payload["data"] == {f"f{index}": "Query" for index in range(MAX_INPUT_NODES)}


def test_field_directive_values_are_charged_as_input_nodes() -> None:
    """Each ``@include(if: true)`` on a field is one input node, charged per field."""
    _assert_over_nodes(_post("/rp-values/", "{ %s }" % _included_fields(MAX_INPUT_NODES + 1)))


def test_inline_fragment_directive_values_are_charged_as_input_nodes() -> None:
    fragments = " ".join(
        "... @include(if: true) { __typename }" for _ in range(MAX_INPUT_NODES + 1)
    )
    _assert_over_nodes(_post("/rp-values/", "{ %s }" % fragments))


def test_spread_directive_values_are_charged_at_every_spread() -> None:
    spreads = " ".join("...F @include(if: true)" for _ in range(MAX_INPUT_NODES + 1))
    query = "{ %s } fragment F on Query { __typename }" % spreads
    _assert_over_nodes(_post("/rp-values/", query))


def test_fragment_definition_directive_values_are_charged_per_expansion() -> None:
    """The definition's own directive is converted again for every spread that expands it."""
    spreads = " ".join("...F" for _ in range(MAX_INPUT_NODES + 1))
    query = "{ %s } fragment F on Query @include(if: true) { __typename }" % spreads
    _assert_over_nodes(_post("/rp-values/", query))


#: The input nodes one expansion of ``_mixed_directive_spreads``'s fragment charges.
_MIXED_DIRECTIVE_VALUES = 2

#: The most expansions of that fragment ``MAX_INPUT_NODES`` admits.
_MIXED_DIRECTIVE_SPREADS = MAX_INPUT_NODES // _MIXED_DIRECTIVE_VALUES


def _mixed_directive_spreads(count: int) -> str:
    """``count`` spreads of a fragment whose argument-less directives surround two values.

    ``@deprecated`` is a directive the schema declares and ``@nope`` one it does not;
    neither carries an argument, on the definition or on its field. The
    definition's ``@include(if: true)`` and ``@skip(if: false)`` are the two input
    nodes each expansion charges, one per directive that carries an argument.
    """
    spreads = " ".join("...F" for _ in range(count))
    definition = "fragment F on Query @deprecated @include(if: true) @nope @skip(if: false)"
    return "{ %s } %s { __typename @deprecated @nope }" % (spreads, definition)


def test_argument_less_directives_charge_nothing_however_often_their_fragment_expands() -> None:
    """The most expansions the node bound admits charge exactly the directive values.

    A directive with no argument carries no value for validation to convert,
    so it charges no bound at any expansion; what rejects the misplaced and
    unknown directives is validation, in its own words.
    """
    assert _MIXED_DIRECTIVE_SPREADS * _MIXED_DIRECTIVE_VALUES == MAX_INPUT_NODES
    payload = _post("/rp-values/", _mixed_directive_spreads(_MIXED_DIRECTIVE_SPREADS))
    _no_rejection(payload)
    assert any(
        "'@nope'" in json_str(error, "message") for error in json_list(payload, "errors")
    ), payload


def test_every_directive_value_among_argument_less_directives_is_charged_per_expansion() -> None:
    """Both directive values on the definition are charged at every expansion.

    One expansion past the admitted count is one node past ``MAX_INPUT_NODES``
    only when each expansion charges the ``@include`` and the ``@skip`` value.
    """
    payload = _post("/rp-values/", _mixed_directive_spreads(_MIXED_DIRECTIVE_SPREADS + 1))
    _assert_over_nodes(payload)


#: The node kinds ``_two_directive_values`` builds a document of.
_TWO_DIRECTIVE_VALUE_SHAPES = ["field", "spread"]


def _two_directive_values(shape: str, count: int) -> str:
    """``count`` fields or spreads, each carrying two directives with one value apiece."""
    directives = "@include(if: true) @skip(if: false)"
    if shape == "field":
        return "{ %s }" % " ".join(f"f{index}: __typename {directives}" for index in range(count))
    spreads = " ".join(f"...F {directives}" for _ in range(count))
    return "{ %s } fragment F on Query { __typename }" % spreads


@pytest.mark.parametrize(
    ("shape", "data"),
    [
        pytest.param(
            "field",
            {f"f{index}": "Query" for index in range(MAX_INPUT_NODES // 2)},
            id="field",
        ),
        pytest.param("spread", {"__typename": "Query"}, id="spread"),
    ],
)
def test_two_directive_values_on_one_node_at_the_node_bound_are_admitted(
    shape: str,
    data: JSONObject,
) -> None:
    payload = _post("/rp-values/", _two_directive_values(shape, MAX_INPUT_NODES // 2))
    assert "errors" not in payload, payload
    assert payload["data"] == data


@pytest.mark.parametrize("shape", _TWO_DIRECTIVE_VALUE_SHAPES)
def test_every_directive_value_on_one_node_is_charged(shape: str) -> None:
    """The ``@include`` and the ``@skip`` value on one node are two input nodes."""
    _assert_over_nodes(
        _post("/rp-values/", _two_directive_values(shape, MAX_INPUT_NODES // 2 + 1)),
    )


def test_a_fragment_spread_only_from_an_unselected_operation_is_charged_once() -> None:
    """Validation parses a fragment's literals once, however many spreads reach it.

    ``Big`` reaches ``F5``'s ``@include`` value ``2 ** 5`` times, past
    ``MAX_INPUT_NODES``. Only the selected operation's walk expands fragments,
    so ``F5`` is charged once as a root of its own and ``Small`` executes. A
    walk that expanded ``Big`` would spend ``2 ** depth`` steps on an operation
    nobody runs.
    """
    query = "query Small { __typename } query Big { ...F0 } " + _doubling_fragments(
        5,
        "__typename @include(if: true)",
    )
    payload = _post_named("/rp-values/", query, "Small")
    _no_rejection(payload)
    assert payload["data"] == {"__typename": "Query"}


def test_a_fragment_spread_below_an_unknown_field_is_charged_once() -> None:
    """Below a field the parent does not have, the walk charges values and expands nothing."""
    query = "{ __typename nope { ...F0 } } " + _doubling_fragments(
        5,
        "__typename @include(if: true)",
    )
    payload = _post("/rp-values/", query)
    _no_rejection(payload)
    assert "nope" in json_str(payload, "errors", 0, "message")


def test_an_unknown_field_subtree_in_a_fragment_is_walked_once_however_often_it_expands() -> None:
    """Validation parses the literals below an unknown field once per field node.

    ``F`` is spread three times; the ten arguments under ``nope`` are ten input
    nodes once and thirty if the subtree were walked per expansion, past
    ``MAX_INPUT_NODES``. A subtree walked per expansion is the
    ``max_selections`` x document-size product the walk exists to bound.
    """
    arguments = " ".join(f"a{index}(x: 1)" for index in range(10))
    query = "{ ...F ...F ...F } fragment F on Query { nope { %s } }" % arguments
    payload = _post("/rp-values/", query)
    _no_rejection(payload)
    assert "nope" in json_str(payload, "errors", 0, "message")


def test_a_directive_value_on_a_spread_of_an_unknown_fragment_is_charged() -> None:
    query = '{ __typename ...Missing @deprecated(reason: "%s") }' % _OVER_BYTES
    _assert_over_bytes(_post("/rp-values/", query))


def test_a_directive_value_on_a_spread_closing_a_fragment_cycle_is_charged() -> None:
    query = (
        '{ ...A } fragment A on Query { __typename ...A @deprecated(reason: "%s") }' % _OVER_BYTES
    )
    _assert_over_bytes(_post("/rp-values/", query))


def test_an_operation_directive_value_is_charged() -> None:
    query = 'query Q @deprecated(reason: "%s") { __typename }' % _OVER_BYTES
    _assert_over_bytes(_post("/rp-values/", query))


def test_a_variable_definition_directive_value_is_charged() -> None:
    query = (
        'query Q($v: Boolean! @deprecated(reason: "%s")) { __typename @include(if: $v) }'
        % _OVER_BYTES
    )
    _assert_over_bytes(_post("/rp-values/", query, {"v": True}))


def test_a_variable_default_read_only_by_a_directive_is_charged() -> None:
    query = 'query Q($v: String = "%s") { __typename @deprecated(reason: $v) }' % _OVER_BYTES
    _assert_over_bytes(_post("/rp-values/", query))


def test_an_unused_variable_default_is_charged() -> None:
    query = 'query Q($v: String = "%s") { __typename }' % _OVER_BYTES
    _assert_over_bytes(_post("/rp-values/", query))


def test_a_variable_default_referenced_only_from_an_unknown_field_is_charged() -> None:
    query = 'query Q($v: String = "%s") { __typename nosuch(b: $v) }' % _OVER_BYTES
    _assert_over_bytes(_post("/rp-values/", query))


def test_a_variable_default_shadowed_by_a_supplied_variable_is_still_charged() -> None:
    """Validation parses the default whether or not the request supplies the variable."""
    query = 'query Q($v: String = "%s") { __type(name: $v) { name } }' % _OVER_BYTES
    _assert_over_bytes(_post("/rp-values/", query, {"v": "Query"}))


def test_an_unknown_argument_value_is_charged_untyped() -> None:
    """Nothing types ``nope``, so no family classifies it; its bytes are still charged."""
    query = '{ __type(name: "Query", nope: "%s") { name } }' % _OVER_BYTES
    _assert_over_bytes(_post("/rp-values/", query))


def test_a_value_of_an_unknown_directive_is_charged_untyped() -> None:
    query = '{ __typename @nope(x: "%s") }' % _OVER_BYTES
    _assert_over_bytes(_post("/rp-values/", query))


def test_an_unknown_argument_of_a_known_directive_is_charged_untyped() -> None:
    query = '{ __typename @include(if: true, nope: "%s") }' % _OVER_BYTES
    _assert_over_bytes(_post("/rp-values/", query))


def test_a_directive_value_on_a_type_system_definition_at_the_byte_bound_is_admitted() -> None:
    """At the bound the budget admits it, and rejecting the definition is validation's job."""
    query = '{ __typename } scalar S @specifiedBy(url: "%s")' % ("x" * MAX_SCALAR_BYTES)
    payload = _post("/rp-values/", query)
    assert payload["data"] is None
    assert [json_str(error, "message") for error in json_list(payload, "errors")] == [
        "The 'S' definition is not executable.",
    ]


def test_a_directive_value_on_a_type_system_definition_is_charged() -> None:
    """Validation types a known directive's arguments in any definition it visits."""
    query = '{ __typename } scalar S @specifiedBy(url: "%s")' % _OVER_BYTES
    _assert_over_bytes(_post("/rp-values/", query))


def test_the_last_over_bound_directive_on_a_type_system_definition_is_reported() -> None:
    """A definition's directives are charged last first, so the later breach is the one reported."""
    longer = _OVER_BYTES + "y"
    query = '{ __typename } scalar S @specifiedBy(url: "%s") @specifiedBy(url: "%s")' % (
        _OVER_BYTES,
        longer,
    )
    extensions = _rejection(_post("/rp-values/", query))
    assert extensions["bound"] == "max_scalar_bytes"
    assert extensions["charged"] == len(longer)


def test_a_literal_in_an_operation_the_request_did_not_select_is_charged() -> None:
    """Validation walks every definition in the document, not only the selected one."""
    query = 'query A { __typename } query B { __type(name: "%s") { name } }' % _OVER_BYTES
    _assert_over_bytes(_post_named("/rp-values/", query, "A"))


def test_a_literal_in_a_fragment_no_spread_reaches_is_charged() -> None:
    query = '{ __typename } fragment U on Query { __type(name: "%s") { name } }' % _OVER_BYTES
    _assert_over_bytes(_post("/rp-values/", query))


def test_a_literal_in_a_duplicate_fragment_definition_is_charged() -> None:
    """The spread expands the last ``F``; validation still parses the first one's literals."""
    query = (
        '{ ...F } fragment F on Query { __type(name: "%s") { name } } '
        "fragment F on Query { __typename }" % _OVER_BYTES
    )
    _assert_over_bytes(_post("/rp-values/", query))


def test_an_unselected_mutation_is_classified_by_its_write_bind_specs() -> None:
    """A raw-pk relation list in an unselected write still charges the relation bound.

    ``altBranches`` is ``[Int!]`` on the wire, so only ``createShelf``'s bind
    specs say it is a relation list rather than a membership list.
    """
    query = (
        "query A { __typename } mutation B { createShelf(data: "
        '{ code: "c", branchId: 1, altBranches: [1, 1, 1] }) { result { code } } }'
    )
    extensions = _rejection(_post_named("/rp-values/", query, "A"))
    assert extensions["bound"] == "max_relation_ids_per_mutation"
    assert extensions["charged"] == MAX_RELATION_IDS + 1


def _genre_or_filter(branches: int, *, extra: str = "") -> str:
    """A genre filter literal: one ``or`` list of ``branches`` single-name rows.

    It is ``2 + 3 * branches`` input nodes (the object, the list, and per row
    the row, its ``name`` object and one leaf), plus one per ``extra`` leaf
    added to the first row's ``name`` object.
    """
    rows = ['{ name: { exact: "x"%s } }' % extra] + ['{ name: { exact: "x" } }'] * (branches - 1)
    return "{ or: [%s] }" % ", ".join(rows)


_SUBSTITUTED_DEFAULT = (
    "query Q($f: GenreFilterInputType = %s) { allLibraryGenres(filter: $f) { name } }"
)


@pytest.mark.django_db
def test_a_default_substituted_at_its_use_is_charged_once_at_the_node_bound() -> None:
    """Six rows are exactly ``MAX_INPUT_NODES`` nodes, charged at the use site alone."""
    payload = _post("/rp-values/", _SUBSTITUTED_DEFAULT % _genre_or_filter(6))
    assert "errors" not in payload, payload
    assert payload["data"] == {"allLibraryGenres": []}


def test_a_default_substituted_at_its_use_one_node_over_the_bound_is_rejected() -> None:
    query = _SUBSTITUTED_DEFAULT % _genre_or_filter(6, extra=', iContains: "x"')
    _assert_over_nodes(_post("/rp-values/", query))


@pytest.mark.django_db
def test_defaults_substituted_inside_a_list_literal_are_charged_once_at_the_node_bound() -> None:
    """A default read from inside a list literal is charged at that use, not again.

    Six three-node row defaults spliced into one ``or`` list are ``2 + 6 * 3``
    nodes, exactly ``MAX_INPUT_NODES``.
    """
    names = "abcdef"
    definitions = ", ".join(
        '$%s: GenreFilterInputType = { name: { exact: "x" } }' % name for name in names
    )
    reads = ", ".join("$%s" % name for name in names)
    query = "query Q(%s) { allLibraryGenres(filter: { or: [%s] }) { name } }" % (
        definitions,
        reads,
    )
    payload = _post("/rp-values/", query)
    assert "errors" not in payload, payload
    assert payload["data"] == {"allLibraryGenres": []}


def test_an_unselected_operation_repeating_a_charged_argument_is_charged_again() -> None:
    """Two byte-identical arguments are two values; each one's nodes are charged."""
    argument = "filter: %s" % _genre_or_filter(3)
    query = (
        "query A { allLibraryGenres(%s) { name } } "
        "query B { allLibraryGenres(%s) { name } }" % (argument, argument)
    )
    _assert_over_nodes(_post_named("/rp-values/", query, "A"))


def test_an_upload_variable_in_an_unselected_mutation_is_admitted() -> None:
    """A variable reference there carries no value, so it is not an unmeasurable file."""
    query = (
        "query A { __typename } mutation M($a: Upload!, $i: Upload!) { createMediaSpecimen("
        'data: { label: "l", attachment: $a, image: $i }) { result { label } } }'
    )
    payload = _post_named("/rp-uploads/", query, "A")
    _no_rejection(payload)
    assert payload["data"] == {"__typename": "Query"}


@pytest.mark.django_db
def test_an_optional_upload_variable_the_request_leaves_out_is_no_file() -> None:
    """A variable absent from ``variables`` holds nothing, so no upload bound reads it.

    GraphQL drops the field it fills, and the write keeps the stored file.
    """
    create_users(1)
    user = User.objects.get(username="staff_1")
    user.user_permissions.add(
        Permission.objects.get(content_type__app_label="scalars", codename="change_mediaspecimen"),
    )
    client = TestClient()
    specimen = scalar_models.MediaSpecimen.objects.create(
        label="old",
        attachment="old.bin",
        image="existing.png",
    )
    with client.login(user):
        result = client.query(
            "mutation U($id: ID!, $file: Upload) { updateMediaSpecimen(id: $id, "
            'data: { label: "new", attachment: $file }) '
            "{ result { label attachment { name } } errors { field messages } } }",
            variables={"id": str(specimen.pk)},
            url="/rp-uploads/",
        )
    assert result.data == {
        "updateMediaSpecimen": {
            "result": {"label": "new", "attachment": {"name": "old.bin"}},
            "errors": [],
        },
    }


# ---------------------------------------------------------------------------
# A repeated input-object field name: charged as the request spelled it
# ---------------------------------------------------------------------------


#: The package-default bounds a repeated field name would otherwise escape.
_DEFAULT_INPUT_NODES = DEFAULT_RESOURCE_POLICY.max_input_nodes
_DEFAULT_CONTAINER_WIDTH = DEFAULT_RESOURCE_POLICY.max_container_width

#: The list width one repeated-name fragment value carries: one input object, its
#: list, the list's items and the repeated leaf make one expansion exactly
#: ``_DEFAULT_CONTAINER_WIDTH`` input nodes.
_SHADOWED_LIST_WIDTH = _DEFAULT_CONTAINER_WIDTH - 3

#: The expansions of that fragment ``_DEFAULT_INPUT_NODES`` admits.
_SHADOWED_SPREADS = _DEFAULT_INPUT_NODES // _DEFAULT_CONTAINER_WIDTH


def _shadowing_spreads(count: int) -> str:
    """``count`` spreads of a fragment whose argument repeats ``k`` over a wide list.

    A conversion keyed by field name keeps the last ``k`` and drops the list, so
    only the literal as spelled carries the list's nodes into the budget.
    """
    items = ", ".join(["1"] * _SHADOWED_LIST_WIDTH)
    spreads = " ".join(["...F"] * count)
    return "{ %s } fragment F on Query { __typename(a: {k: [%s] k: 1}) }" % (spreads, items)


def _repeated_fields(count: int, field: str = "k: 1") -> str:
    """``count`` copies of one input-object field, the same name every time."""
    return "{%s}" % " ".join([field] * count)


#: One field past the package-default width bound.
_OVER_WIDTH = _DEFAULT_CONTAINER_WIDTH + 1


@pytest.mark.parametrize(
    ("query", "bound", "charged"),
    [
        (_shadowing_spreads(_SHADOWED_SPREADS + 1), "max_input_nodes", _DEFAULT_INPUT_NODES + 1),
        (
            "{ __typename(a: %s) }" % _repeated_fields(_OVER_WIDTH),
            "max_container_width",
            _OVER_WIDTH,
        ),
        (
            "{ allLibraryGenres(orderBy: %s) { name } }"
            % _repeated_fields(_OVER_WIDTH, "id: null"),
            "max_container_width",
            _OVER_WIDTH,
        ),
        (
            "{ __typename @include(if: %s) }" % _repeated_fields(_OVER_WIDTH),
            "max_container_width",
            _OVER_WIDTH,
        ),
        (
            "query Q($v: Int = %s) { __typename }" % _repeated_fields(_OVER_WIDTH),
            "max_container_width",
            _OVER_WIDTH,
        ),
        (
            "query Q($f: GenreFilterInputType = %s) { allLibraryGenres(filter: $f) { name } }"
            % _repeated_fields(_OVER_WIDTH, "id: null"),
            "max_container_width",
            _OVER_WIDTH,
        ),
    ],
    ids=[
        "spread-fragment",
        "untyped-argument",
        "typed-order",
        "directive-argument",
        "unused-default",
        "used-default",
    ],
)
def test_a_repeated_input_field_name_is_charged_at_every_occurrence(
    query: str,
    bound: str,
    charged: int,
) -> None:
    """Every occurrence of a repeated field is a subtree validation walks, so each is charged.

    The rows sit at the package default policy: each is a document whose
    last-occurrence-wins conversion fits every bound, and whose literal, as the
    request spelled it, does not. A variable default is charged as its own
    literal too, where nothing reads it and at the use site that substitutes it.
    """
    extensions = _rejection(_post("/graphql/", query))
    assert extensions["bound"] == bound
    assert extensions["charged"] == charged


@pytest.mark.parametrize(
    "query",
    [
        _shadowing_spreads(_SHADOWED_SPREADS),
        '{ allLibraryGenres(filter: {name: {exact: "x"} name: {exact: "y"}}) { name } }',
    ],
    ids=["spread-fragment-at-bound", "typed-filter"],
)
def test_a_repeated_input_field_name_within_budget_reaches_validation(query: str) -> None:
    """The budget never refuses a repetition as such; validation names it in its own words."""
    payload = _post("/graphql/", query)
    _no_rejection(payload)
    messages = [json_str(error, "message") for error in json_list(payload, "errors")]
    assert any("There can be only one input field named" in message for message in messages)


# ---------------------------------------------------------------------------
# Uploads: the received bytes the transport body cap does not count
# ---------------------------------------------------------------------------


_SPECIMEN = (
    "mutation M($d: MediaSpecimenInput!) { createMediaSpecimen(data: $d) "
    "{ result { label } errors { field messages } } }"
)


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "mount",
        "sizes",
        "bound",
        "charged",
    ),
    [
        pytest.param("/rp-uploads-count/", (1, 1), "max_upload_count", 2, id="count"),
        pytest.param(
            "/rp-uploads-file/",
            (MAX_UPLOAD_FILE_BYTES + 1, 1),
            "max_upload_file_bytes",
            MAX_UPLOAD_FILE_BYTES + 1,
            id="per-file",
        ),
        pytest.param(
            "/rp-uploads-total/",
            (MAX_UPLOAD_FILE_BYTES, MAX_UPLOAD_TOTAL_BYTES - MAX_UPLOAD_FILE_BYTES + 1),
            "max_upload_total_bytes",
            MAX_UPLOAD_TOTAL_BYTES + 1,
            id="aggregate",
        ),
    ],
)
def test_an_oversized_upload_is_rejected_by_the_policy_not_by_the_body_cap(
    mount: str,
    sizes: tuple[int, int],
    bound: str,
    charged: int,
) -> None:
    """An upload whose declared length the body cap admits is bounded by the policy.

    ``MAX_REQUEST_BODY_BYTES`` checks only the length a multipart POST declares -
    reading the body would defeat Django's streaming upload handlers - which is
    why per-file and aggregate upload bytes are the resource policy's job.
    """
    res = TestClient().query(
        _SPECIMEN,
        variables={"d": {"label": "l", "attachment": None, "image": None}},
        files={
            "d.attachment": SimpleUploadedFile("attachment.bin", b"z" * sizes[0]),
            "d.image": SimpleUploadedFile("image.bin", b"z" * sizes[1]),
        },
        assert_no_errors=False,
        url=mount,
    )
    assert res.response.status_code == 200, res.response.content
    extensions = _rejection(response_json(res.response))
    assert extensions["bound"] == bound
    assert extensions["charged"] == charged


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("path", "payload"),
    [("d.payload", None), ("d.payload.file", {"file": None})],
    ids=["the-value", "a-member"],
)
def test_an_oversized_file_is_rejected_whatever_types_its_position(
    path: str,
    payload: object,
) -> None:
    """The upload bounds know a file by what it is, not by the scalar it is sent as."""
    res = TestClient().query(
        "mutation M($id: ID!, $d: ScalarSpecimenPartialInput!) { "
        "updateScalarSpecimen(id: $id, data: $d) { errors { field } } }",
        variables={"id": "1", "d": {"payload": payload}},
        files={path: SimpleUploadedFile("data.bin", b"z" * (MAX_UPLOAD_FILE_BYTES + 1))},
        assert_no_errors=False,
        url="/rp-uploads-file/",
    )
    assert res.response.status_code == 200, res.response.content
    extensions = _rejection(response_json(res.response))
    assert extensions["bound"] == "max_upload_file_bytes"
    assert extensions["charged"] == MAX_UPLOAD_FILE_BYTES + 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("mount", "size"),
    [
        pytest.param("/rp-uploads-count/", 1, id="count-at-bound"),
        pytest.param("/rp-uploads-file/", MAX_UPLOAD_FILE_BYTES, id="file-at-bound"),
        pytest.param("/rp-uploads-total/", MAX_UPLOAD_TOTAL_BYTES, id="aggregate-at-bound"),
    ],
)
def test_an_upload_at_each_isolated_bound_reaches_the_write(
    mount: str,
    size: int,
    tmp_path: pathlib.Path,
) -> None:
    """Each exact upload ceiling admits a real authorized partial update and preserves its bytes."""
    create_users(1)
    user = User.objects.get(username="staff_1")
    user.user_permissions.add(
        Permission.objects.get(content_type__app_label="scalars", codename="change_mediaspecimen"),
    )
    client = TestClient()
    specimen = scalar_models.MediaSpecimen.objects.create(
        label="at-upload-bound",
        attachment="old.bin",
        image="existing.png",
    )
    mutation = (
        "mutation U($id: ID!, $d: MediaSpecimenPartialInput!) { "
        "updateMediaSpecimen(id: $id, data: $d) { result { label attachment { "
        "size } } errors { field messages } } }"
    )
    with override_settings(MEDIA_ROOT=str(tmp_path)), client.login(user):
        result = client.query(
            mutation,
            variables={"id": str(specimen.pk), "d": {"attachment": None}},
            files={"d.attachment": SimpleUploadedFile("bounded.bin", b"z" * size)},
            url=mount,
        )
        assert result.response.status_code == 200
        assert result.data == {
            "updateMediaSpecimen": {
                "result": {"label": "at-upload-bound", "attachment": {"size": size}},
                "errors": [],
            },
        }
        specimen.refresh_from_db()
        with specimen.attachment.open("rb") as saved:
            read = read_attr(saved, "read")
            assert callable(read)
            assert object_result(read) == b"z" * size


@pytest.mark.django_db
@pytest.mark.parametrize("mount", ["/rp-uploads-rebound/", "/rp-uploads-prebuilt/"])
def test_an_oversized_upload_under_a_rebound_upload_scalar_is_rejected(mount: str) -> None:
    """The file scalar is the one the schema binds ``Upload`` to, whatever it is published as.

    Both mounts publish the ``Upload`` Python type as ``File``: one through
    ``strawberry_config(extra_scalar_map=...)``, one through ``scalar_overrides`` with a prebuilt
    ``GraphQLScalarType``. The budget identifies the scalar through the schema's
    own binding, so an oversized file is still charged against
    ``max_upload_file_bytes`` rather than passing as an opaque scalar.
    """
    res = TestClient().query(
        _SPECIMEN,
        variables={"d": {"label": "l", "attachment": None, "image": None}},
        files={"d.attachment": SimpleUploadedFile("attachment.bin", b"z" * 200)},
        assert_no_errors=False,
        url=mount,
    )
    assert res.response.status_code == 200, res.response.content
    extensions = _rejection(response_json(res.response))
    assert extensions["bound"] == "max_upload_file_bytes"
    assert extensions["charged"] == 200


# ---------------------------------------------------------------------------
# Collection bounds the fields enforce
# ---------------------------------------------------------------------------


def _post_branch_list(mount: str, arguments: str) -> JSONObject:
    """Post the name-ordered branch list with ``arguments`` to ``mount`` as the seeded staff user."""
    client = Client()
    client.force_login(get_user_model().objects.get(username="staff_1"))
    return _post(
        mount,
        "{ allLibraryBranchesViaListField(orderBy: [{name: ASC}], %s) { name } }" % arguments,
        client=client,
    )


@pytest.mark.django_db
def test_list_argument_smaller_limit_serializes_the_subset() -> None:
    """Serialization honors a client ``limit`` under the policy maximum.

    The cost of the same document is charged at the policy maximum, as
    ``test_list_argument_smaller_limit_charges_the_full_collection_cost`` shows.
    """
    create_users(1)
    _seed_five_branches()
    payload = _post_branch_list("/rp-rows/", "limit: 2")
    assert "errors" not in payload, payload
    assert payload["data"] == {
        "allLibraryBranchesViaListField": [{"name": "B0"}, {"name": "B1"}],
    }


@pytest.mark.django_db
def test_list_argument_smaller_limit_charges_the_full_collection_cost() -> None:
    """Static cost charges the policy maximum whatever smaller ``limit`` the client asked for."""
    create_users(1)
    _seed_five_branches()
    payload = _post_branch_list("/rp-list-cost/", "limit: 2")
    assert payload == _refusal_envelope(
        "max_collection_cost",
        "the document's collections would fetch more rows in aggregate than the policy allows",
        charged=MAX_LIST_ROWS,
        limit=MAX_LIST_ROWS - 1,
    ), payload


def _seed_five_branches() -> list[library_models.Branch]:
    """Seed five same-city branches - more rows than the narrowed policy ceiling.

    The count is what makes an at-ceiling page a real window rather than the whole
    table, so a page of ``MAX_LIST_ROWS`` proves the bound and not the row count.
    """
    return [
        library_models.Branch.objects.create(name=f"B{index}", city="Boston") for index in range(5)
    ]


@pytest.mark.django_db
def test_list_argument_limit_at_the_narrowed_policy_ceiling_returns_its_window() -> None:
    """``limit`` at the request policy's ``max_list_rows`` answers the exact ordered window.

    One past it is refused by
    ``test_list_argument_limit_over_the_narrowed_policy_ceiling_is_refused``.
    """
    create_users(1)
    _seed_five_branches()
    payload = _post_branch_list("/rp-rows/", f"limit: {MAX_LIST_ROWS}")
    assert "errors" not in payload, payload
    assert payload["data"] == {
        "allLibraryBranchesViaListField": [{"name": "B0"}, {"name": "B1"}, {"name": "B2"}],
    }


@pytest.mark.django_db
def test_list_argument_limit_over_the_narrowed_policy_ceiling_is_refused() -> None:
    """``limit`` one past the request policy's ``max_list_rows`` is the typed argument refusal."""
    create_users(1)
    _seed_five_branches()
    payload = _post_branch_list("/rp-rows/", f"limit: {MAX_LIST_ROWS + 1}")
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": (
                    "Invalid argument 'limit' on allLibraryBranchesViaListField: value "
                    f"{MAX_LIST_ROWS + 1} exceeds the maximum allowed ceiling of {MAX_LIST_ROWS}."
                ),
                "locations": [{"line": 1, "column": 3}],
                "path": ["allLibraryBranchesViaListField"],
                "extensions": {
                    "code": "LIST_ARGUMENT_INVALID",
                    "reason": "over_ceiling",
                    "argument": "limit",
                    "value": MAX_LIST_ROWS + 1,
                    "ceiling": MAX_LIST_ROWS,
                },
            },
        ],
    }, payload


@pytest.mark.django_db
def test_list_argument_offset_at_the_narrowed_policy_ceiling_returns_its_window() -> None:
    """``offset`` at the request policy's ``max_list_rows`` answers the exact ordered window.

    One past it is refused by
    ``test_list_argument_offset_over_the_narrowed_policy_ceiling_is_refused``.
    """
    create_users(1)
    _seed_five_branches()
    payload = _post_branch_list("/rp-rows/", f"offset: {MAX_LIST_ROWS}")
    assert "errors" not in payload, payload
    assert payload["data"] == {
        "allLibraryBranchesViaListField": [{"name": "B3"}, {"name": "B4"}],
    }


@pytest.mark.django_db
def test_list_argument_offset_over_the_narrowed_policy_ceiling_is_refused() -> None:
    """``offset`` one past the request policy's ``max_list_rows`` is the typed argument refusal."""
    create_users(1)
    _seed_five_branches()
    payload = _post_branch_list("/rp-rows/", f"offset: {MAX_LIST_ROWS + 1}")
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": (
                    "Invalid argument 'offset' on allLibraryBranchesViaListField: value "
                    f"{MAX_LIST_ROWS + 1} exceeds the maximum allowed ceiling of {MAX_LIST_ROWS}."
                ),
                "locations": [{"line": 1, "column": 3}],
                "path": ["allLibraryBranchesViaListField"],
                "extensions": {
                    "code": "LIST_ARGUMENT_INVALID",
                    "reason": "over_ceiling",
                    "argument": "offset",
                    "value": MAX_LIST_ROWS + 1,
                    "ceiling": MAX_LIST_ROWS,
                },
            },
        ],
    }, payload


@pytest.mark.django_db
def test_a_negative_list_limit_is_refused_without_reading_its_source() -> None:
    """A negative ``limit`` is the typed refusal, and the overfull source is never read."""
    _seed_five_branches()
    with CaptureQueriesContext(connection) as captured:
        payload = _post("/rp-rows/", "{ allLibraryBranchesViaListField(limit: -1) { name } }")
    sql = captured_sql(captured)
    assert tables_named(sql, *app_tables()) == [], sql
    assert payload["data"] is None, payload
    assert len(json_list(payload, "errors")) == 1
    err = json_object(payload, "errors", 0)
    assert err["path"] == ["allLibraryBranchesViaListField"]
    assert json_at(err, "extensions", "code") == "LIST_ARGUMENT_INVALID"
    assert json_at(err, "extensions", "reason") == "negative"
    assert json_at(err, "extensions", "argument") == "limit"
    assert json_at(err, "extensions", "value") == -1


@pytest.mark.django_db
def test_a_zero_list_limit_answers_no_rows_without_reading_its_source() -> None:
    """A legal zero-row ``limit`` answers an empty list and never reads the overfull source."""
    _seed_five_branches()
    with CaptureQueriesContext(connection) as captured:
        payload = _post("/rp-rows/", "{ allLibraryBranchesViaListField(limit: 0) { name } }")
    sql = captured_sql(captured)
    assert tables_named(sql, *app_tables()) == [], sql
    assert "errors" not in payload, payload
    assert payload["data"] == {"allLibraryBranchesViaListField": []}


@pytest.mark.django_db
def test_a_raw_root_list_stops_at_the_configured_maximum() -> None:
    """The configured collection bound serves real ordered branch rows in one bounded statement."""
    create_users(1)
    client = Client()
    client.force_login(get_user_model().objects.get(username="staff_1"))
    _seed_five_branches()
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            "/rp-rows/",
            "{ allLibraryBranchesViaListField(orderBy: [{name: ASC}]) { name } }",
            client=client,
        )
    assert "errors" not in payload, payload
    assert payload["data"] == {
        "allLibraryBranchesViaListField": [{"name": f"B{i}"} for i in range(3)],
    }
    statements = [
        q["sql"] for q in captured.captured_queries if 'FROM "library_branch"' in q["sql"]
    ]
    assert len(statements) == 1, statements
    assert "LIMIT 3" in statements[0].upper(), statements


@pytest.mark.django_db
def test_the_list_sibling_cannot_bypass_the_connection_page_cap() -> None:
    """Each of two overfull parents returns its own capped raw list; that list promises no order."""
    seed_data(MAX_LIST_ROWS + 1)
    create_users(1)
    client = Client()
    client.force_login(get_user_model().objects.get(username="staff_1"))
    categories = list(products_models.Category.objects.order_by("name")[:2])
    names_by_category: dict[str, set[str]] = {}
    for category in categories:
        items = list(products_models.Item.objects.filter(category=category).order_by("pk"))
        names: set[str] = set()
        for index, item in enumerate(items):
            name = f"RP-{category.pk}-{index}"
            products_models.Item.objects.filter(pk=item.pk).update(name=name, is_private=False)
            names.add(name)
        names_by_category[category.name] = names
    assert [
        category for category, names in names_by_category.items() if len(names) <= MAX_LIST_ROWS
    ] == [], names_by_category
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            "/rp-rows/",
            "{ allCategories(first: 2, orderBy: [{name: ASC}]) { edges { node { name items { name } } } } }",
            client=client,
        )
    assert "errors" not in payload, payload
    edges = json_list(payload, "data", "allCategories", "edges")
    assert [json_str(edge, "node", "name") for edge in edges] == [
        category.name for category in categories
    ]
    returned = {
        json_str(edge, "node", "name"): [
            json_str(row, "name") for row in json_list(edge, "node", "items")
        ]
        for edge in edges
    }
    assert {
        category: (len(names), len(set(names)), set(names) - names_by_category[category])
        for category, names in returned.items()
    } == {category.name: (MAX_LIST_ROWS, MAX_LIST_ROWS, set()) for category in categories}, (
        returned
    )
    item_queries = [
        query["sql"]
        for query in captured.captured_queries
        if 'FROM "products_item"' in query["sql"]
    ]
    assert len(item_queries) == 2, item_queries
    assert all("LIMIT 3" in sql.upper() for sql in item_queries), item_queries


@pytest.mark.django_db
def test_a_connection_page_larger_than_the_policy_is_refused() -> None:
    """The policy is a ceiling over ``relay_max_results``, never a replacement for it.

    The refusal is the package's own ``PaginationArgumentError``, carrying the
    wording of Strawberry's ``relay_max_results`` check with the effective cap in
    it, so the bound in that wording is exactly what this row reads to prove the
    ceiling was lowered. It is a deliberate ``GraphQLError``, so it reaches the
    client through the default (``DEBUG=False``) error policy unmasked.
    """
    seed_data(1)
    payload = _post(
        "/rp-rows/",
        "{ allCategories(first: %d) { edges { node { name } } } }" % (MAX_PAGE_SIZE + 1),
    )
    assert payload["data"] is None
    assert "cannot be higher than %d" % MAX_PAGE_SIZE in json_str(payload, "errors", 0, "message")


@pytest.mark.django_db
def test_the_connection_only_default_leaves_no_raw_list_sibling() -> None:
    """``CategoryType.properties`` declares nothing, so the SDL carries no list form.

    The live half of the ``DEFAULT_RELATION_SHAPE`` flip: the raw sibling is
    absent from the schema, not merely bounded, so there is nothing to select.
    """
    payload = _post(
        "/rp-rows/",
        "{ allCategories(first: 1) { edges { node { properties { id } } } } }",
    )
    assert payload["data"] is None
    assert "Cannot query field 'properties'" in json_str(payload, "errors", 0, "message")


# ---------------------------------------------------------------------------
# The cooperative deadline, at every seam that hands work to the database
# ---------------------------------------------------------------------------


def _deadline_rejection(payload: JSONObject) -> JSONObject:
    """Return the deadline rejection in ``payload``, asserting it is the only error.

    Separate from ``_rejection`` because a deadline fires from inside a resolver
    rather than before execution, so the envelope is graphql-core's own
    resolver-error shape: the typed error rides in ``errors`` and nulls its own
    field where that is nullable, else the nearest nullable one above it, up to
    ``data`` itself.
    """
    errors = json_list(payload, "errors")
    assert len(errors) == 1, errors
    extensions = json_object(errors, 0, "extensions")
    assert extensions["code"] == RESOURCE_LIMIT_ERROR_CODE, extensions
    assert extensions["bound"] == "execution_deadline_seconds", extensions
    return extensions


@pytest.mark.django_db
def test_a_passed_deadline_stops_a_connection_before_it_reaches_the_database() -> None:
    """The connection seam: the head every ``resolve_connection`` shape passes through."""
    seed_data(1)
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            "/rp-deadline/",
            "{ allCategories(first: 1) { edges { node { name } } } }",
        )
    extensions = _deadline_rejection(payload)
    assert extensions["limit"] == 1
    sql = captured_sql(captured)
    assert tables_named(sql, *app_tables()) == [], sql


@pytest.mark.django_db
def test_a_passed_deadline_stops_a_raw_list_before_it_reaches_the_database() -> None:
    """The ``bounded_rows`` seam, shared by both raw-list spellings."""
    seed_data(1)
    with CaptureQueriesContext(connection) as captured:
        payload = _post("/rp-deadline/", "{ allLibraryBranchesViaListField { name } }")
    _deadline_rejection(payload)
    sql = captured_sql(captured)
    assert tables_named(sql, *app_tables()) == [], sql


@pytest.mark.django_db
def test_a_passed_deadline_stops_a_relay_refetch_before_any_id_is_decoded() -> None:
    """The Relay refetch seam: the check runs ahead of the decode."""
    seed_data(1)
    with CaptureQueriesContext(connection) as captured:
        payload = _post("/rp-deadline/", _NODES, {"ids": ["x"]})
    _deadline_rejection(payload)
    sql = captured_sql(captured)
    assert tables_named(sql, *app_tables()) == [], sql


def test_a_passed_deadline_answers_a_relay_refetch_of_no_ids() -> None:
    """An empty batch asks for nothing, so the check behind it never runs."""
    assert _post("/rp-deadline/", _NODES, {"ids": []}) == {"data": {"nodes": []}}


_NATIVE_NODE = "query($id: ID!){ node(id: $id){ ... on CategoryType { name } } }"
_NATIVE_NODES = "query($ids: [ID!]!){ nodes(ids: $ids){ ... on CategoryType { name } } }"


def _public_category_gid() -> tuple[str, str]:
    """A seeded public category's GlobalID and name; anonymous visibility admits it."""
    category = products_models.Category.objects.filter(is_private=False).order_by("pk").first()
    assert category is not None
    gid = str(relay.GlobalID(type_name="CategoryType", node_id=str(category.pk)))
    return gid, category.name


def _native_node_cases(gid: str, name: str) -> dict[str, tuple[str, JSONObject, JSONObject]]:
    """Per native field: the document, its variables, and the unarmed answer."""
    return {
        "node": (_NATIVE_NODE, {"id": gid}, {"node": {"name": name}}),
        "nodes": (_NATIVE_NODES, {"ids": [gid]}, {"nodes": [{"name": name}]}),
    }


@pytest.mark.parametrize("field", ["node", "nodes"])
@pytest.mark.django_db
def test_an_unarmed_deadline_lets_a_native_node_field_resolve(field: str) -> None:
    """The control: the same native fields with no deadline answer the row."""
    seed_data(1)
    query, variables, data = _native_node_cases(*_public_category_gid())[field]
    payload = _post("/rp-deadline-native-node-unarmed/", query, variables)
    assert payload.get("errors") is None, payload
    assert payload["data"] == data


@pytest.mark.parametrize("field", ["node", "nodes"])
@pytest.mark.django_db
def test_a_passed_deadline_stops_a_native_node_field_before_it_queries(field: str) -> None:
    """Strawberry's own ``relay.node()`` fields reach the package's node defaults.

    No package refetch field checks in front of them, so the check at the head of
    the ``resolve_nodes`` default, which ``resolve_node`` delegates to, is the one
    that rejects, with no query.
    """
    seed_data(1)
    query, variables, _data = _native_node_cases(*_public_category_gid())[field]
    with CaptureQueriesContext(connection) as captured:
        payload = _post("/rp-deadline-native-node/", query, variables)
    _deadline_rejection(payload)
    assert _error_paths(payload) == [[field]]
    sql = captured_sql(captured)
    assert tables_named(sql, *app_tables()) == [], sql


@pytest.mark.parametrize("field", ["node", "nodes"])
@pytest.mark.django_db(transaction=True)
def test_a_passed_deadline_stops_a_native_node_field_on_the_async_transport(field: str) -> None:
    """Sync/async parity: the head check runs ahead of the execution-mode branch.

    The rejection and its path rather than a query count, for the reason
    ``test_a_passed_deadline_stops_a_nested_relation_on_the_async_transport``
    gives; without the check the field answers the row.
    """
    seed_data(1)
    query, variables, _data = _native_node_cases(*_public_category_gid())[field]
    response = _await_response(
        AsyncTestClient().query(
            query,
            variables,
            assert_no_errors=False,
            url="/rp-deadline-native-node-async/",
        ),
    )
    payload = response_json(response.response)
    _deadline_rejection(payload)
    assert _error_paths(payload) == [[field]]


@pytest.mark.django_db(transaction=True)
def test_a_passed_deadline_stops_a_write_before_its_pipeline_transaction_opens() -> None:
    """Only the schema's completion transaction opens; the expired pipeline neither nests nor reads."""
    mutation = (
        'mutation { createBookViaCustomInput(data: { title: "t", subtitle: "s",'
        " shelfId: 1 }) { node { title } errors { field messages } } }"
    )
    before = library_models.Book.objects.count()
    with CaptureQueriesContext(connection) as captured:
        payload = _post("/rp-deadline/", mutation)
    _deadline_rejection(payload)
    assert _error_paths(payload) == [["createBookViaCustomInput"]]
    sql = captured_sql(captured)
    # The transaction opens and rolls back; no statement reads or writes any table.
    assert [statement_table(query) or query.upper() for query in sql] == ["BEGIN", "ROLLBACK"], sql
    assert library_models.Book.objects.count() == before


_BOOK_SHELVES = "{ allLibraryBooks { title shelf { code } } }"
_CARD_PATRONS = "{ allLibraryMembershipCards { barcode patron { name } } }"
_PATRON_CARDS = "{ allLibraryPatrons { name card { barcode } } }"
_BOOK_GENRES = "{ allLibraryBooks { title genres { name } } }"


def _seed_relation_deadline_rows() -> None:
    """Two of everything the nested-relation deadline rows walk.

    Two books on two shelves, two patrons each holding a card, and a genre on
    every book. The library roots these rows query are hand-written
    ``@strawberry.field`` resolvers returning a queryset, which the deadline does
    not reach, so the root list is always fetched and the first seam a request
    meets is the generated relation resolver below it. Inline
    ``Model.objects.create`` because the library app has no seed helper.
    """
    branch = library_models.Branch.objects.create(name="deadline-branch")
    genre = library_models.Genre.objects.create(name="deadline-genre")
    for index in range(2):
        shelf = library_models.Shelf.objects.create(code=f"deadline-shelf-{index}", branch=branch)
        book = library_models.Book.objects.create(title=f"deadline-book-{index}", shelf=shelf)
        book.genres.add(genre)
        patron = library_models.Patron.objects.create(name=f"deadline-patron-{index}")
        library_models.MembershipCard.objects.create(
            patron=patron,
            barcode=f"deadline-card-{index}",
        )


def _error_paths(payload: JSONObject) -> list[list[object]]:
    """Every error's path, after asserting each is the typed deadline rejection."""
    errors = json_list(payload, "errors")
    for error in errors:
        assert json_at(error, "extensions", "code") == RESOURCE_LIMIT_ERROR_CODE, errors
        assert json_at(error, "extensions", "bound") == "execution_deadline_seconds", errors
    return [json_list(error, "path") for error in errors]


@pytest.mark.django_db
def test_a_passed_deadline_stops_a_nested_forward_fk_before_its_lazy_load() -> None:
    """The forward FK resolver checks at its head, so the shelf hop never queries.

    ``ShelfType`` declares ``get_queryset``, so without the check each book would
    cost a lazy load plus a visibility re-check. One query is the root list; the
    first ``shelf`` rejects, and the non-null hop nulls the whole answer.
    """
    _seed_relation_deadline_rows()
    with CaptureQueriesContext(connection) as captured:
        payload = _post("/rp-deadline/", _BOOK_SHELVES)
    _deadline_rejection(payload)
    assert _error_paths(payload) == [["allLibraryBooks", 0, "shelf"]]
    assert payload["data"] is None
    sql = captured_sql(captured)
    assert table_reads(sql, "library_book", "library_shelf") == {
        "library_book": 1,
        "library_shelf": 0,
    }, sql


@pytest.mark.django_db
def test_a_passed_deadline_stops_a_nested_forward_one_to_one_before_its_lazy_load() -> None:
    """The forward OneToOne shares the forward resolver and its head check."""
    _seed_relation_deadline_rows()
    with CaptureQueriesContext(connection) as captured:
        payload = _post("/rp-deadline/", _CARD_PATRONS)
    _deadline_rejection(payload)
    assert _error_paths(payload) == [["allLibraryMembershipCards", 0, "patron"]]
    assert payload["data"] is None
    sql = captured_sql(captured)
    assert table_reads(sql, "library_membershipcard", "library_patron") == {
        "library_membershipcard": 1,
        "library_patron": 0,
    }, sql


@pytest.mark.django_db
def test_a_passed_deadline_stops_every_nested_reverse_one_to_one_before_its_lazy_load() -> None:
    """The reverse OneToOne resolver checks at its head, once per parent row.

    ``card`` is nullable, so each rejection nulls only its own hop and the next
    row's resolver runs - and rejects too. Two errors, two null cards, and no
    query past the root list.
    """
    _seed_relation_deadline_rows()
    with CaptureQueriesContext(connection) as captured:
        payload = _post("/rp-deadline/", _PATRON_CARDS)
    assert _error_paths(payload) == [
        ["allLibraryPatrons", 0, "card"],
        ["allLibraryPatrons", 1, "card"],
    ]
    assert payload["data"] == {
        "allLibraryPatrons": [
            {"name": "deadline-patron-0", "card": None},
            {"name": "deadline-patron-1", "card": None},
        ],
    }
    sql = captured_sql(captured)
    assert table_reads(sql, "library_patron", "library_membershipcard") == {
        "library_patron": 1,
        "library_membershipcard": 0,
    }, sql


@pytest.mark.django_db
def test_a_passed_deadline_stops_a_nested_many_side_relation_at_its_bound() -> None:
    """The many-side contrast: the same check, reached through ``bounded_rows``."""
    _seed_relation_deadline_rows()
    with CaptureQueriesContext(connection) as captured:
        payload = _post("/rp-deadline/", _BOOK_GENRES)
    _deadline_rejection(payload)
    assert _error_paths(payload) == [["allLibraryBooks", 0, "genres"]]
    assert payload["data"] is None
    sql = captured_sql(captured)
    assert table_reads(sql, "library_book", "library_genre", "library_book_genres") == {
        "library_book": 1,
        "library_genre": 0,
        "library_book_genres": 0,
    }, sql


@pytest.mark.parametrize(
    ("query", "reads", "data"),
    [
        (
            _BOOK_SHELVES,
            {"library_book": 1, "library_shelf": 4},
            {
                "allLibraryBooks": [
                    {"title": "deadline-book-0", "shelf": {"code": "deadline-shelf-0"}},
                    {"title": "deadline-book-1", "shelf": {"code": "deadline-shelf-1"}},
                ],
            },
        ),
        (
            _CARD_PATRONS,
            {"library_membershipcard": 1, "library_patron": 2},
            {
                "allLibraryMembershipCards": [
                    {"barcode": "deadline-card-0", "patron": {"name": "deadline-patron-0"}},
                    {"barcode": "deadline-card-1", "patron": {"name": "deadline-patron-1"}},
                ],
            },
        ),
        (
            _PATRON_CARDS,
            {"library_patron": 1, "library_membershipcard": 2},
            {
                "allLibraryPatrons": [
                    {"name": "deadline-patron-0", "card": {"barcode": "deadline-card-0"}},
                    {"name": "deadline-patron-1", "card": {"barcode": "deadline-card-1"}},
                ],
            },
        ),
    ],
    ids=["forward-fk", "forward-one-to-one", "reverse-one-to-one"],
)
@pytest.mark.django_db
def test_an_unarmed_deadline_lets_every_nested_relation_load(
    query: str,
    reads: dict[str, int],
    data: JSONObject,
) -> None:
    """The control: the same schema with no deadline pays every lazy hop.

    One root query, then per row a lazy load (plus a visibility re-check for the
    hooked ``ShelfType``). The armed rows' single query is therefore the
    rejection's doing, not the shape's.
    """
    _seed_relation_deadline_rows()
    with CaptureQueriesContext(connection) as captured:
        payload = _post("/rp-deadline-unarmed/", query)
    assert payload.get("errors") is None, payload
    assert payload["data"] == data
    sql = captured_sql(captured)
    assert table_reads(sql, *reads) == reads, sql


@pytest.mark.django_db
def test_a_passed_deadline_stops_a_forward_relation_the_optimizer_elided() -> None:
    """The FK-id elision stub sits behind the head check too.

    ``patron { id }`` selects nothing the card row does not already carry, and
    ``PatronType`` declares no ``get_queryset``, so the optimizer elides the
    hop: the resolver would build its answer from ``patron_id`` with no query
    and return before any lazy-load or planned path. The root list is the one
    query, and the first ``patron`` still rejects.
    """
    _seed_relation_deadline_rows()
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            "/rp-deadline-optimized/",
            "{ allLibraryMembershipCards { barcode patron { id } } }",
        )
    _deadline_rejection(payload)
    assert _error_paths(payload) == [["allLibraryMembershipCards", 0, "patron"]]
    assert payload["data"] is None
    sql = captured_sql(captured)
    assert table_reads(sql, "library_membershipcard", "library_patron") == {
        "library_membershipcard": 1,
        "library_patron": 0,
    }, sql


# ---------------------------------------------------------------------------
# A request context that refuses the published mirror
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mount",
    ["/rp-declared-context/", "/rp-declared-context-frozen/"],
    ids=["declared-fields", "frozen"],
)
@pytest.mark.django_db
def test_a_context_refusing_undeclared_attributes_still_serves_under_its_armed_budget(
    mount: str,
) -> None:
    """A context that refuses the stash with ``ValueError`` is a read-only context.

    The mirror and the optimizer stashes are skipped, the request is served, and
    the budget armed for it still rejects a document over its token bound.
    """
    _seed_relation_deadline_rows()
    payload = _post(mount, _BOOK_SHELVES)
    assert "errors" not in payload, payload
    assert json_list(payload, "data", "allLibraryBooks") == [
        {"title": "deadline-book-0", "shelf": {"code": "deadline-shelf-0"}},
        {"title": "deadline-book-1", "shelf": {"code": "deadline-shelf-1"}},
    ]
    fields = " ".join(f"a{index}: __typename" for index in range(MAX_TOKENS))
    extensions = _rejection(_post(mount, "{ %s }" % fields))
    assert extensions["bound"] == "max_document_tokens"


@pytest.mark.django_db
def test_a_delegating_context_still_serves_under_its_armed_budget() -> None:
    """A dict-backed delegating context serves under its armed budget.

    The absent mirror keys read as missing (not the store's ``KeyError``),
    the request is served, and the budget armed for it still rejects a
    document over its token bound.
    """
    _seed_relation_deadline_rows()
    payload = _post("/rp-delegating-context/", _BOOK_SHELVES)
    assert "errors" not in payload, payload
    assert json_list(payload, "data", "allLibraryBooks") == [
        {"title": "deadline-book-0", "shelf": {"code": "deadline-shelf-0"}},
        {"title": "deadline-book-1", "shelf": {"code": "deadline-shelf-1"}},
    ]
    fields = " ".join(f"a{index}: __typename" for index in range(MAX_TOKENS))
    extensions = _rejection(_post("/rp-delegating-context/", "{ %s }" % fields))
    assert extensions["bound"] == "max_document_tokens"


@pytest.mark.parametrize(
    ("query", "reads", "paths"),
    [
        (
            _CARD_PATRONS,
            {"library_membershipcard": 1, "library_patron": 0},
            [["allLibraryMembershipCards", 0, "patron"]],
        ),
        (
            _PATRON_CARDS,
            {"library_patron": 1, "library_membershipcard": 0},
            [["allLibraryPatrons", 0, "card"], ["allLibraryPatrons", 1, "card"]],
        ),
        (
            _BOOK_SHELVES,
            {"library_book": 1, "library_shelf": 1},
            [["allLibraryBooks", 0, "shelf"]],
        ),
        (
            _BOOK_GENRES,
            {"library_book": 1, "library_genre": 1},
            [["allLibraryBooks", 0, "genres"]],
        ),
    ],
    ids=[
        "forward-one-to-one",
        "reverse-one-to-one",
        "forward-fk-prefetched",
        "many-side",
    ],
)
@pytest.mark.django_db
def test_a_passed_deadline_stops_a_relation_the_optimizer_already_fetched(
    query: str,
    reads: dict[str, int],
    paths: list[list[object]],
) -> None:
    """Every generated relation resolver checks on every call, loaded or not.

    Under a plan the hop arrives already fetched - joined for the un-hooked
    targets (one query), prefetched for ``ShelfType`` and the genres (two) - so
    the resolver reads memory and would never reach a lazy-load path. It
    rejects anyway, as the many-side does through its bound: a hop served from
    memory still starts the subtree below it.
    """
    _seed_relation_deadline_rows()
    with CaptureQueriesContext(connection) as captured:
        payload = _post("/rp-deadline-optimized/", query)
    assert _error_paths(payload) == paths
    sql = captured_sql(captured)
    assert table_reads(sql, *reads) == reads, sql


@pytest.mark.parametrize(
    ("query", "error_path", "data"),
    [
        ("{ cards { barcode patron { name } } }", ["cards", 0, "patron"], None),
        (
            "{ patrons { name card { barcode } } }",
            ["patrons", 0, "card"],
            {"patrons": [{"name": "deadline-patron-0", "card": None}]},
        ),
    ],
    ids=["forward-one-to-one", "reverse-one-to-one"],
)
@pytest.mark.django_db(transaction=True)
def test_a_passed_deadline_stops_a_nested_relation_on_the_async_transport(
    query: str,
    error_path: list[object],
    data: JSONObject | None,
) -> None:
    """Sync/async parity: both OneToOne directions reject under async execution too.

    The async roots leave each hop an unloaded descriptor, the shape the
    resolver hands to ``sync_to_async``, and the typed rejection still lands at
    the hop's own path with the same partial data the sync rows answer. One
    patron holding one card, so each document meets exactly one relation
    resolver. Rows rather than a query count, for the reason
    ``test_a_project_queryset_class_relation_answers_the_same_rows_when_awaited``
    gives: the async roots fetch in a worker thread the capture cannot see.
    """
    patron = library_models.Patron.objects.create(name="deadline-patron-0")
    library_models.MembershipCard.objects.create(patron=patron, barcode="deadline-card-0")
    response = _await_response(
        AsyncTestClient().query(
            query,
            assert_no_errors=False,
            url="/rp-deadline-relation-async/",
        ),
    )
    payload = response_json(response.response)
    _deadline_rejection(payload)
    assert _error_paths(payload) == [error_path]
    assert payload["data"] == data


_AUTH_LOGIN = (
    "mutation($u: String!, $p: String!){ login(username: $u, password: $p){ "
    "node{ username } errors{ field messages } } }"
)
_AUTH_LOGOUT = "mutation{ logout{ ok errors{ field messages } } }"
_AUTH_ME = "{ me{ username } }"
_STAFF_CREDENTIALS = {"u": "staff_1", "p": TEST_USER_PASSWORD}


def _signed_in_client() -> Client:
    """A client holding a live ``staff_1`` session, signed in on the unarmed mount.

    Also the unarmed control: the same probe schema with no deadline logs in.
    """
    client = Client()
    payload = _post("/rp-deadline-unarmed/", _AUTH_LOGIN, _STAFF_CREDENTIALS, client=client)
    assert payload.get("errors") is None, payload
    assert payload["data"] == {"login": {"node": {"username": "staff_1"}, "errors": []}}
    assert "sessionid" in client.cookies
    return client


def _session_user(client: Client) -> object:
    """Who the client's session belongs to, read through ``me`` on the unarmed mount."""
    payload = _post("/rp-deadline-unarmed/", _AUTH_ME, client=client)
    assert payload.get("errors") is None, payload
    return json_at(payload, "data", "me")


def _last_login() -> object:
    return get_user_model().objects.get(username="staff_1").last_login


@pytest.mark.django_db
def test_an_unarmed_deadline_lets_login_establish_a_session() -> None:
    """The auth control: without a deadline the probe schema signs ``staff_1`` in."""
    create_users(1)
    client = _signed_in_client()
    assert _session_user(client) == {"username": "staff_1"}
    assert _last_login() is not None


@pytest.mark.django_db
def test_a_passed_deadline_stops_login_before_it_authenticates() -> None:
    """``login`` checks first: no user lookup, no password hash, no session.

    Zero queries means ``authenticate`` never ran; no cookie and an unchanged
    ``last_login`` mean no session was established.
    """
    create_users(1)
    client = Client()
    with CaptureQueriesContext(connection) as captured:
        payload = _post("/rp-deadline/", _AUTH_LOGIN, _STAFF_CREDENTIALS, client=client)
    _deadline_rejection(payload)
    assert _error_paths(payload) == [["login"]]
    assert payload["data"] is None
    sql = captured_sql(captured)
    assert tables_named(sql, *app_tables()) == [], sql
    assert "sessionid" not in client.cookies
    assert _last_login() is None


@pytest.mark.django_db
def test_a_passed_deadline_stops_logout_before_it_touches_the_session() -> None:
    """``logout`` checks first: the session is never loaded, so it is never flushed."""
    create_users(1)
    client = _signed_in_client()
    with CaptureQueriesContext(connection) as captured:
        payload = _post("/rp-deadline/", _AUTH_LOGOUT, client=client)
    _deadline_rejection(payload)
    assert _error_paths(payload) == [["logout"]]
    assert payload["data"] is None
    sql = captured_sql(captured)
    assert tables_named(sql, *app_tables()) == [], sql
    assert _session_user(client) == {"username": "staff_1"}


@pytest.mark.django_db
def test_a_passed_deadline_stops_me_before_it_resolves_the_user() -> None:
    """``me`` checks first: ``request.user`` is never forced, so neither lookup runs.

    A signed-in client, so the field would otherwise load the session and then
    the user - two queries the rejection leaves unpaid. ``me`` is nullable, so
    the rejection nulls only its own field.
    """
    create_users(1)
    client = _signed_in_client()
    with CaptureQueriesContext(connection) as captured:
        payload = _post("/rp-deadline/", _AUTH_ME, client=client)
    _deadline_rejection(payload)
    assert _error_paths(payload) == [["me"]]
    assert payload["data"] == {"me": None}
    sql = captured_sql(captured)
    assert tables_named(sql, *app_tables()) == [], sql


@pytest.mark.parametrize(
    (
        "query",
        "variables",
        "error_path",
        "data",
    ),
    [
        (
            _AUTH_LOGIN,
            _STAFF_CREDENTIALS,
            ["login"],
            None,
        ),
        (
            _AUTH_LOGOUT,
            None,
            ["logout"],
            None,
        ),
        (
            _AUTH_ME,
            None,
            ["me"],
            {"me": None},
        ),
    ],
    ids=["login", "logout", "me"],
)
@pytest.mark.django_db(transaction=True)
def test_a_passed_deadline_stops_the_auth_fields_on_the_async_transport(
    query: str,
    variables: Mapping[str, object] | None,
    error_path: list[object],
    data: JSONObject | None,
) -> None:
    """Sync/async parity for the auth fields, over a signed-in session.

    Outcomes rather than a query count, for the reason
    ``test_a_passed_deadline_stops_a_nested_relation_on_the_async_transport``
    gives. Each field would otherwise act on the session: ``login`` would
    re-authenticate and stamp ``last_login``, ``logout`` would flush the
    session, and ``me`` would answer ``staff_1``. The rejection leaves the
    session signed in and ``last_login`` where the sign-in put it.
    """
    create_users(1)
    client = _signed_in_client()
    signed_in_at = _last_login()
    async_client = AsyncClient()
    async_client.cookies = client.cookies
    response = _await_response(
        AsyncTestClient(client=async_client).query(
            query,
            variables,
            assert_no_errors=False,
            url="/rp-deadline-async/",
        ),
    )
    payload = response_json(response.response)
    _deadline_rejection(payload)
    assert _error_paths(payload) == [error_path]
    assert payload["data"] == data
    assert _session_user(client) == {"username": "staff_1"}
    assert _last_login() == signed_in_at


@pytest.mark.django_db
def test_an_unarmed_deadline_never_rejects() -> None:
    """With no deadline, the ordered five-row control reaches its one branch statement."""
    create_users(1)
    client = Client()
    client.force_login(get_user_model().objects.get(username="staff_1"))
    _seed_five_branches()
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            "/rp-deadline-unarmed/",
            "{ allLibraryBranchesViaListField(orderBy: [{name: ASC}]) { name } }",
            client=client,
        )
    assert "errors" not in payload, payload
    assert payload["data"] == {
        "allLibraryBranchesViaListField": [{"name": f"B{i}"} for i in range(5)],
    }
    statements = [
        q["sql"] for q in captured.captured_queries if 'FROM "library_branch"' in q["sql"]
    ]
    assert len(statements) == 1, statements


@pytest.fixture
def _held_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Have the deadline read ``_HeldClock``, at zero and with no point reached."""
    monkeypatch.setattr(_HeldClock, "now", 0.0)
    monkeypatch.setattr(_HeldClock, "points", {})
    monkeypatch.setattr(resource_policy_module, "time", _HeldClock)


def _held_operation(
    name: str,
    *,
    starts_at: int,
    after: str,
    reads_at: int,
) -> JSONObject:
    """One operation of a batch, reading ``heldRows`` with these arguments."""
    arguments = f'name: "{name}", startsAt: {starts_at}, after: "{after}", readsAt: {reads_at}'
    return {"query": f"query {name} {{ heldRows({arguments}) {{ deadline rows }} }}"}


@pytest.mark.usefixtures("_held_clock")
async def test_batched_operations_each_keep_their_own_deadline() -> None:
    """A batched operation is not refused at the deadline of a sibling that already ended.

    The operations of one batched request run together on one context. ``Second`` puts
    ``First``'s deadline back on it when it ends, and ``Third`` then reads its rows at
    12, past that deadline and inside its own.
    """
    batch = [
        _held_operation("First", starts_at=5, after="Third started", reads_at=6),
        _held_operation("Second", starts_at=6, after="First ended", reads_at=6),
        _held_operation("Third", starts_at=6, after="Second ended", reads_at=12),
    ]
    # raw-envelope exemption: a batched JSON array body, where the client builds one operation.
    response = await AsyncClient().post(
        "/rp-deadline-held-async/",
        data=json.dumps(batch),
        content_type="application/json",
    )
    assert response.status_code == 200, response.content
    assert json_loads(response.content) == [
        {"data": {"heldRows": {"deadline": 10, "rows": [1, 2]}}},
        {"data": {"heldRows": {"deadline": 15, "rows": [1, 2]}}},
        {"data": {"heldRows": {"deadline": 16, "rows": [1, 2]}}},
    ]


@pytest.mark.usefixtures("_held_clock")
def test_a_pool_thread_inside_the_deadline_reads_its_rows() -> None:
    """The control: the same thread answers its rows while the deadline has not passed."""
    payload = _post("/rp-deadline-held/", "{ pooledRows(readsAt: 9) }")
    assert payload == {"data": {"pooledRows": [1, 2]}}


@pytest.mark.usefixtures("_held_clock")
def test_a_deadline_stops_work_in_a_thread_without_the_operation_context() -> None:
    """Where no budget is armed, the deadline the request published still refuses the rows.

    A plain ``ThreadPoolExecutor`` does not copy the operation's context into its
    thread, so the request context is all the row bound can read there.
    """
    payload = _post("/rp-deadline-held/", "{ pooledRows(readsAt: 11) }")
    extensions = _deadline_rejection(payload)
    assert extensions["limit"] == HELD_DEADLINE_SECONDS
    assert _error_paths(payload) == [["pooledRows"]]
    assert payload["data"] is None


_GENRE_COUNT_PAGE = (
    "{ allLibraryGenresConnection(first: 1) { totalCount edges { node { name } } } }"
)
_ISSUE_COUNT_PAGE = (
    "{ allLibraryIssuesConnection(first: 1) { totalCount edges { node { title } } } }"
)


def _seed_counted_rows() -> None:
    """Two genres and two issues, so a one-row page and its count differ."""
    periodical = library_models.Periodical.objects.create(name="Late")
    for number in (1, 2):
        library_models.Genre.objects.create(name=f"late-{number}")
        library_models.Issue.objects.create(
            periodical=periodical,
            number=number,
            title=f"late-{number}",
        )


@pytest.mark.usefixtures("_held_clock")
@pytest.mark.django_db
@pytest.mark.parametrize(
    ("query", "field", "table"),
    [
        (_GENRE_COUNT_PAGE, "allLibraryGenresConnection", "library_genre"),
        (
            "{ allLibraryGenresConnection(last: 1) { edges { node { name } } } }",
            "allLibraryGenresConnection",
            "library_genre",
        ),
        (_ISSUE_COUNT_PAGE, "allLibraryIssuesConnection", "library_issue"),
    ],
    ids=["count-after-page", "page-after-count", "keyset-count-after-page"],
)
def test_a_deadline_that_passes_in_a_connections_first_statement_stops_its_second(
    query: str,
    field: str,
    table: str,
) -> None:
    """A connection reads its page and its count apart, and checks the deadline before each."""
    _seed_counted_rows()

    def spend_the_budget(execute: Callable[..., object], *statement: object) -> object:
        result = execute(*statement)
        _HeldClock.now = HELD_DEADLINE_SECONDS + 1
        return result

    with connection.execute_wrapper(spend_the_budget):
        with CaptureQueriesContext(connection) as unarmed:
            _no_rejection(_post("/rp-deadline-unarmed/", query))
        _HeldClock.now = 0.0
        with CaptureQueriesContext(connection) as armed:
            payload = _post("/rp-deadline-late/", query)

    assert table_reads(captured_sql(unarmed), table) == {table: 2}
    _deadline_rejection(payload)
    assert _error_paths(payload) == [[field]]
    assert table_reads(captured_sql(armed), table) == {table: 1}


@pytest.mark.usefixtures("_held_clock")
@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("query", "field", "model"),
    [
        (_GENRE_COUNT_PAGE, "allLibraryGenresConnection", library_models.Genre),
        (_ISSUE_COUNT_PAGE, "allLibraryIssuesConnection", library_models.Issue),
    ],
    ids=["offset", "keyset"],
)
def test_a_deadline_that_passes_in_a_page_stops_its_count_on_the_async_transport(
    query: str,
    field: str,
    model: type[Model],
) -> None:
    """Sync/async parity: loading the page's rows spends the budget, so the count is refused.

    The rows load in a worker thread whose connection the test cannot wrap, so the clock is
    moved by the ``post_init`` each loaded row sends.
    """
    _seed_counted_rows()

    def spend_the_budget(**_kwargs: object) -> None:
        _HeldClock.now = HELD_DEADLINE_SECONDS + 1

    post_init.connect(spend_the_budget, sender=model)
    try:
        payload = _post_async("/rp-deadline-late-async/", query)
    finally:
        _ = post_init.disconnect(spend_the_budget, sender=model)

    _deadline_rejection(payload)
    assert _error_paths(payload) == [[field]]


# ---------------------------------------------------------------------------
# What a bound declared by an entry holds, and when an argument is charged
# ---------------------------------------------------------------------------


def test_a_bound_declared_by_an_entry_is_the_one_a_request_is_held_to() -> None:
    """An entry carrying a policy is a declaration, and the declaration is what bounds.

    Read once where it is accepted and folded into the schema's own record, so
    the operation is bounded by it while the object that declared it never
    reaches the chain - and the package defaults, which would pass all three
    rows, never answer a bound the deployment did configure.
    """
    payload = _post("/rp-entry-rows/", "{ rows }")
    _no_rejection(payload)
    assert payload["data"] == {"rows": ["a"]}


def _opaque_request(source: str, width: int) -> tuple[str, dict[str, list[int]] | None, list[int]]:
    """One request carrying ``width`` members to the scalar argument, by ``source``.

    The three places a value enters an operation. A supplied variable arrives
    beside the document; an inline literal and a variable definition's default
    arrive INSIDE it, and those two are the ones GraphQL's own validation parses
    through the argument's scalar before execution begins.
    """
    members = list(range(width))
    literal = "[" + ", ".join(str(member) for member in members) + "]"
    if source == "variable":
        return "query T($p: OpaqueValue) { take(payload: $p) }", {"p": members}, members
    if source == "literal":
        return f"{{ take(payload: {literal}) }}", None, members
    return f"query T($p: OpaqueValue = {literal}) {{ take(payload: $p) }}", None, members


@pytest.mark.parametrize(
    "source",
    ["variable", "literal", "default"],
    ids=["supplied-variable", "inline-literal", "variable-default"],
)
def test_a_scalar_argument_is_bounded_by_the_shape_the_request_carried(source: str) -> None:
    """The value budget charges the RAW argument, before any scalar converts it.

    The walk reads the variables the request supplied and the argument ASTs the
    document carries, so an argument typed by a custom scalar is measured as the
    JSON container the client sent. Charging it before VALIDATION is what makes
    that true of all three sources: graphql-core validates a literal by parsing
    it through the scalar it is typed as, so a budget that ran after validation
    would have let the parser do its work on an argument the request was going
    to be refused for.
    """
    _scalar_parses.clear()
    query, variables, _ = _opaque_request(source, MAX_CONTAINER_WIDTH + 1)
    payload = _post("/rp-authority/", query, variables)
    extensions = _rejection(payload)
    assert extensions["bound"] == "max_container_width"
    assert extensions["charged"] == MAX_CONTAINER_WIDTH + 1
    assert _scalar_parses == []


@pytest.mark.parametrize(
    "source",
    ["variable", "literal", "default"],
    ids=["supplied-variable", "inline-literal", "variable-default"],
)
def test_a_scalar_argument_within_the_bound_reaches_its_parser(source: str) -> None:
    """The control, and the other half of the boundary: an admitted argument converts.

    One member fewer, at the bound, the same request runs, and the parser sees the
    raw container the budget already charged - which is what makes the empty
    parse log in the rejecting row mean refused-before-conversion rather than
    never-wired-up.
    """
    _scalar_parses.clear()
    query, variables, members = _opaque_request(source, MAX_CONTAINER_WIDTH)
    payload = _post("/rp-authority/", query, variables)
    _no_rejection(payload)
    assert payload["data"] == {"take": str(members)}
    assert _scalar_parses
    assert all(parsed == members for parsed in _scalar_parses)


@pytest.mark.django_db
def test_a_manager_returned_through_bounded_rows_is_bounded_live() -> None:
    """A resolver handing ``bounded_rows`` the manager itself bounds as its queryset.

    The schema's ``max_list_rows`` is 1 here, so three seeded categories answer
    exactly one name - the manager coerced and bounded, never detonated raw.
    """
    seed_data(3)
    payload = _post("/rp-authority/", "{ managerRows }", {})
    _no_rejection(payload)
    assert len(json_list(payload, "data", "managerRows")) == 1


def test_a_literal_in_an_unselected_operation_is_refused_before_its_scalar_parses_it() -> None:
    """Admission refuses an unselected operation's literal before validation converts it.

    Validation parses every literal argument in the document through its scalar,
    the operation the request did not select included, so a budget charged after
    validation would let the consumer's parser run on a request that is refused.
    The parse log stays empty.
    """
    _scalar_parses.clear()
    members = list(range(MAX_CONTAINER_WIDTH + 1))
    query = f"query A {{ __typename }} query B {{ take(payload: {members}) }}"
    extensions = _rejection(_post_named("/rp-authority/", query, "A"))
    assert extensions["bound"] == "max_container_width"
    assert _scalar_parses == []


def test_a_shadowed_variable_default_is_refused_before_its_scalar_parses_it() -> None:
    """A default the supplied variable shadows is still refused before its scalar parses it.

    Validation parses a variable's default whether or not the request supplies
    the variable, so the default is charged at admission and the parse log of the
    refused request stays empty.
    """
    _scalar_parses.clear()
    members = list(range(MAX_CONTAINER_WIDTH + 1))
    query = f"query T($p: OpaqueValue = {members}) {{ take(payload: $p) }}"
    extensions = _rejection(_post("/rp-authority/", query, {"p": [1]}))
    assert extensions["bound"] == "max_container_width"
    assert _scalar_parses == []


def test_an_extension_factory_still_builds_one_per_operation() -> None:
    """A factory entry builds a fresh extension for every operation.

    A factory entry is how a consumer gets an extension per operation, and it is
    called once per operation by design. Each request must still get an instance
    of its own while the schema's own bound goes on holding it.
    """
    initial = len(_FACTORY_BUILDS)
    before = _post("/rp-factory-entry/", "{ builds }")
    assert "errors" not in before, before
    assert before["data"] == {"builds": initial + 1}
    bounded = _post("/rp-factory-entry/", "{ rows }")
    assert "errors" not in bounded, bounded
    assert bounded["data"] == {"rows": ["a"]}
    after = _post("/rp-factory-entry/", "{ builds }")
    assert "errors" not in after, after
    assert after["data"] == {"builds": initial + 3}
    fresh = _FACTORY_BUILDS[initial:]
    assert len(fresh) == 3
    assert len({id(instance) for instance in fresh}) == 3


# ---------------------------------------------------------------------------
# Composition: admission and an installed validation extension
# ---------------------------------------------------------------------------

#: No validation cache, and one ahead of or behind another consumer entry. The
#: package's own extension is behind both.
CACHE_ORDERS = ["none", "cache-first", "cache-last"]

CACHE_ORDER_IDS = [
    "no-cache",
    "cache-before-the-automatic-entry",
    "explicit-entry-before-the-cache",
]


def _empty_validation_cache() -> None:
    """Empty the module-level store ``ValidationCache`` shares across schemas.

    The cache is keyed by its ``maxsize`` and lives in upstream's module, not on
    any schema, so "cold" is a state of the process rather than of the mount and
    naming a row cold proves nothing unless the row puts the process in it.
    """
    store = _get_validate_cache(None)
    # Upstream annotates the ``lru_cache`` wrapper it returns as a bare ``Callable``.
    assert isinstance(store, _lru_cache_wrapper)
    store.cache_clear()


CACHE_MOUNTS = {
    "none": "/rp-cache-none/",
    "cache-first": "/rp-cache-first/",
    "cache-last": "/rp-cache-last/",
}


@pytest.mark.parametrize("order", CACHE_ORDERS, ids=CACHE_ORDER_IDS)
@pytest.mark.parametrize("cache_state", ["cold", "warm"])
def test_an_alias_rejection_survives_an_installed_validation_extension(
    order: str,
    cache_state: str,
) -> None:
    """A rejection is not the mutable field it is published in.

    A validation extension that runs the pass itself assigns its own result over
    ``pre_execution_errors``. The cache's store is module-level and shared by
    every schema that asks for the same size, so the two states are set up
    rather than named: cold is the store emptied immediately before the request,
    warm is the same request made twice. Aliases are charged from the document's
    shape alone, so this row needs no custom scalar at all - if the only witness
    were a scalar parser, a rejection erased for an ordinary document would have
    nothing to report it.
    """
    _empty_validation_cache()
    query = "{ a: rows b: rows }"
    if cache_state == "warm":
        _rejection(_post(CACHE_MOUNTS[order], query))
    extensions = _rejection(_post(CACHE_MOUNTS[order], query))
    assert extensions["bound"] == "max_aliases"
    assert extensions["limit"] == CACHE_ALIASES
    assert extensions["charged"] == CACHE_ALIASES + 1


@pytest.mark.parametrize("order", CACHE_ORDERS, ids=CACHE_ORDER_IDS)
@pytest.mark.parametrize(
    "source",
    ["variable", "literal", "default"],
    ids=["supplied-variable", "inline-literal", "variable-default"],
)
def test_an_over_bound_argument_is_refused_before_any_installed_validation_runs(
    order: str,
    source: str,
) -> None:
    """Admission precedes the validation stage, whatever position the consumer chose.

    An installed validation extension runs the pass itself, and that pass parses
    every inline literal and every variable default through the scalar it is
    typed as. Ordering the package's own entry earlier or later cannot fix that
    for both halves of the matrix, so admission is not in the chain at all: it
    charges once the document is parsed and before any validation hook is
    entered, and a refused document is one nothing validates.
    """
    _scalar_parses.clear()
    query, variables, _ = _opaque_request(source, MAX_CONTAINER_WIDTH + 1)
    extensions = _rejection(_post(CACHE_MOUNTS[order], query, variables))
    assert extensions["bound"] == "max_container_width"
    assert extensions["charged"] == MAX_CONTAINER_WIDTH + 1
    assert _scalar_parses == []


@pytest.mark.parametrize("order", CACHE_ORDERS, ids=CACHE_ORDER_IDS)
@pytest.mark.parametrize(
    "source",
    ["variable", "literal", "default"],
    ids=["supplied-variable", "inline-literal", "variable-default"],
)
def test_an_argument_within_the_bound_still_executes_beside_a_validation_extension(
    order: str,
    source: str,
) -> None:
    """The other verdict, which is what keeps the rejecting row from being vacuous."""
    _scalar_parses.clear()
    query, variables, members = _opaque_request(source, MAX_CONTAINER_WIDTH)
    payload = _post(CACHE_MOUNTS[order], query, variables)
    _no_rejection(payload)
    assert payload["data"] == {"take": str(members)}
    assert _scalar_parses
    assert all(parsed == members for parsed in _scalar_parses)


#: The witness mounts, each with the transport driver its view answers on.
_WITNESS_DRIVES = [
    pytest.param(_post, "/rp-witness-cache-first/", id="cache-before-the-witness"),
    pytest.param(_post, "/rp-witness-cache-last/", id="cache-after-the-witness"),
    pytest.param(_post_async, "/rp-witness-cache-last-async/", id="cache-after-the-witness-async"),
]


@pytest.mark.parametrize(("drive", "mount"), _WITNESS_DRIVES)
def test_a_rejected_operation_never_enters_the_executing_stage(
    drive: Callable[[str, str], JSONObject],
    mount: str,
) -> None:
    """Asked from outside the guard, on a schema carrying a validation cache.

    Upstream decides whether to execute from inside the validation stage, so
    what that decision reads is whatever the LAST validation hook to set up
    left published - and the cache publishes its own result there. The
    difference between "nothing ran" and "something ran and was stopped on the
    way out" is visible only to an entry in the chain ahead of the package's
    own, which is what this one is.
    ``test_an_admitted_operation_enters_the_executing_stage`` keeps the witness honest.
    """
    _ExecutionWitness.entered.clear()
    payload = drive(mount, "{ a: rows b: rows }")
    assert payload == _refusal_envelope(
        "max_aliases",
        "the document carries more aliases after fragment expansion than the policy allows",
        charged=CACHE_ALIASES + 1,
        limit=CACHE_ALIASES,
    ), payload
    assert _ExecutionWitness.entered == []


@pytest.mark.parametrize(("drive", "mount"), _WITNESS_DRIVES)
def test_an_admitted_operation_enters_the_executing_stage(
    drive: Callable[[str, str], JSONObject],
    mount: str,
) -> None:
    """The witness ahead of the package's entry sees an admitted operation execute."""
    _ExecutionWitness.entered.clear()
    query = "{ a: rows }"
    payload = drive(mount, query)
    _no_rejection(payload)
    assert payload["data"] == {"a": ["a", "b", "c"]}
    assert _ExecutionWitness.entered == [query]


@pytest.mark.parametrize("order", CACHE_ORDERS, ids=CACHE_ORDER_IDS)
def test_ordinary_validation_still_answers_beside_the_admission_stage(order: str) -> None:
    """Admission stands down a document's validation only when it refused it.

    Emptying an admitted operation's validation rules would turn every schema
    carrying a cache into one that accepts nonsense, so the row an unknown field
    fails on is the control for the mechanism the refusing rows rely on.
    """
    payload = _post(CACHE_MOUNTS[order], "{ nosuchfield }")
    _no_rejection(payload)
    assert payload["data"] is None
    assert "nosuchfield" in json_str(payload, "errors", 0, "message")


@pytest.mark.parametrize(
    ("order", "mount"),
    [("cache-first", "/rp-cache-first-async/"), ("cache-last", "/rp-cache-last-async/")],
    ids=["cache-before-its-neighbour", "cache-after-its-neighbour"],
)
def test_the_composed_admission_stage_answers_the_same_on_the_async_transport(
    order: str,
    mount: str,
) -> None:
    """One verdict per request, whichever transport carried it."""
    _scalar_parses.clear()
    query, variables, _ = _opaque_request("literal", MAX_CONTAINER_WIDTH + 1)
    sync_extensions = _rejection(_post(CACHE_MOUNTS[order], query, variables))

    _scalar_parses.clear()
    response = _await_response(
        AsyncTestClient().query(
            query,
            variables=variables,
            assert_no_errors=False,
            url=mount,
        ),
    )
    assert _rejection(response_json(response.response)) == sync_extensions
    assert _scalar_parses == []


def _seed_hostile_relation() -> None:
    """One patron with four loans, so a ceiling of one cannot be mistaken for the data."""
    branch = library_models.Branch.objects.create(name="hostile-branch")
    shelf = library_models.Shelf.objects.create(branch=branch, code="hostile-shelf")
    patron = library_models.Patron.objects.create(name="hostile-patron")
    for index in range(4):
        book = library_models.Book.objects.create(shelf=shelf, title=f"hostile-{index}")
        library_models.Loan.objects.create(book=book, patron=patron, note=f"loan-{index}")


_HOSTILE_RELATION_QUERY = "{ patrons { name loans { note } } }"


def _assert_bounded_relation(
    payload: JSONObject,
    held: dict[str, set[str]],
    *,
    patrons: int,
    loans: int,
) -> None:
    """``payload`` serves ``patrons`` of ``held``'s patrons, each with ``loans`` of its own loans.

    Neither list declares an order, so which rows a bound keeps is the database's choice.
    """
    served = {
        json_str(patron, "name"): [json_str(loan, "note") for loan in json_list(patron, "loans")]
        for patron in json_list(payload, "data", "patrons")
    }
    assert len(json_list(payload, "data", "patrons")) == len(served) == patrons, payload
    assert [len(notes) for notes in served.values()] == [loans] * patrons, payload
    assert [len(set(notes) & held[name]) for name, notes in served.items()] == (
        [loans] * patrons
    ), payload


@pytest.mark.django_db
def test_a_project_queryset_class_relation_is_bounded_in_sql() -> None:
    """A many-side relation over a project queryset class carries the bound as ``LIMIT``.

    ``Loan`` declares ``LoanQuerySet.as_manager()``, so the relation resolver's
    source is that class; the bound slices it, and the loans statement asks the
    database for one row rather than fetching all four and counting.
    """
    _seed_hostile_relation()
    with CaptureQueriesContext(connection) as captured:
        payload = _post("/rp-hostile-relation/", _HOSTILE_RELATION_QUERY)
    _no_rejection(payload)
    loans_sql = [
        query["sql"] for query in captured.captured_queries if '"library_loan"' in query["sql"]
    ]
    assert loans_sql
    assert all("LIMIT 1" in sql for sql in loans_sql), loans_sql
    _assert_bounded_relation(
        payload,
        {"hostile-patron": {f"loan-{index}" for index in range(4)}},
        patrons=1,
        loans=HOSTILE_RELATION_ROWS,
    )


def _seed_carry_relation(patrons: int, loans_each: int) -> None:
    """``patrons`` patrons with ``loans_each`` loans apiece, over one shelf."""
    branch = library_models.Branch.objects.create(name="carry-branch")
    shelf = library_models.Shelf.objects.create(branch=branch, code="carry-shelf")
    for patron_index in range(patrons):
        patron = library_models.Patron.objects.create(name=f"carry-patron-{patron_index}")
        for loan_index in range(loans_each):
            book = library_models.Book.objects.create(
                shelf=shelf,
                title=f"carry-{patron_index}-{loan_index}",
            )
            library_models.Loan.objects.create(
                book=book,
                patron=patron,
                note=f"loan-{patron_index}-{loan_index}",
            )


CARRY_RELATION_LOANS = 3


def _carry_relation_payload(patrons: int) -> dict[str, object]:
    """The response the public ``LoanQuerySet.as_manager()`` relation must produce."""
    return {
        "patrons": [
            {
                "name": f"carry-patron-{patron_index}",
                "loans": [
                    {"note": f"loan-{patron_index}-{loan_index}"}
                    for loan_index in range(CARRY_RELATION_LOANS)
                ],
            }
            for patron_index in range(patrons)
        ],
    }


@pytest.mark.django_db
@pytest.mark.parametrize("patrons", [2, 3], ids=["two-parents", "three-parents"])
def test_a_project_queryset_class_relation_costs_two_prefetch_queries(patrons: int) -> None:
    """The real project manager is windowed from the rows prefetch already fetched.

    Two parent cardinalities pin batching rather than merely one request's shape:
    the absolute number is one parent query plus one prefetch, and the payload
    comparison stops a cheaper count from meaning fewer rows.
    """
    _seed_carry_relation(patrons, CARRY_RELATION_LOANS)
    expected = _carry_relation_payload(patrons)

    with CaptureQueriesContext(connection) as query_ctx:
        payload = _post("/rp-carry-relation/", _HOSTILE_RELATION_QUERY)

    _no_rejection(payload)
    assert order_free(payload["data"]) == expected
    sql = captured_sql(query_ctx)
    assert table_reads(sql, *CARRY_RELATION_READS) == CARRY_RELATION_READS, sql


@pytest.mark.django_db(transaction=True)
def test_a_project_queryset_class_relation_answers_the_same_rows_when_awaited() -> None:
    """Sync/async parity for a relation over a project queryset class.

    Rows rather than a query count: ``CaptureQueriesContext`` binds to the
    calling thread's connection while the async branch runs its ORM work in
    ``sync_to_async`` worker threads, so an empty capture here would read exactly
    like a green zero. The payload cannot be produced without the relation's rows.
    """
    _seed_carry_relation(2, CARRY_RELATION_LOANS)
    response = _await_response(
        AsyncTestClient().query(
            _HOSTILE_RELATION_QUERY,
            assert_no_errors=False,
            url="/rp-carry-relation-async/",
        ),
    )
    payload = response_json(response.response)
    _no_rejection(payload)
    assert order_free(payload["data"]) == _carry_relation_payload(2)


class _AliasChoices(TextChoices):
    """A database alias a project names through ``TextChoices``."""

    DEFAULT = "default"


class _AliasEnum(str, enum.Enum):
    """The same alias as an ``enum.StrEnum`` member, the shape spelled by hand so 3.10 reads it."""

    __str__ = str.__str__
    __format__ = str.__format__

    DEFAULT = "default"


#: The relation's two raw-list seams: the unprefetched resolver (``rp-hostile-relation``,
#: bound to one row) and the prefetch cache the optimizer fills (``rp-carry-relation``).
_RAW_LIST_RELATION_MOUNTS = {
    "resolver": ("/rp-hostile-relation/", HOSTILE_RELATION_ROWS),
    "prefetch-cache": ("/rp-carry-relation/", CARRY_RELATION_LOANS),
}


@pytest.mark.parametrize(
    "alias",
    [_AliasChoices.DEFAULT, _AliasEnum.DEFAULT],
    ids=["text-choices", "str-enum"],
)
@pytest.mark.parametrize("mount", list(_RAW_LIST_RELATION_MOUNTS))
@pytest.mark.django_db
def test_a_project_manager_routing_through_an_enum_member_alias_is_served(
    mount: str,
    alias: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``LoanQuerySet`` manager routed with ``using(<member>)`` reaches the raw-list bound.

    Django stores the member as the queryset's alias and routes it as its text, and
    the bound slices that queryset as it is: the resolver's own source and the
    prefetch cache's entry both answer every patron's loans up to the mount's bound.
    """
    _seed_carry_relation(2, CARRY_RELATION_LOANS)
    manager_cls = type(library_models.Loan._default_manager)
    shipped = manager_cls.get_queryset

    def routed(self: Manager[library_models.Loan]) -> QuerySet[library_models.Loan]:
        return shipped(self).using(alias)

    monkeypatch.setattr(manager_cls, "get_queryset", routed)
    url, rows = _RAW_LIST_RELATION_MOUNTS[mount]

    payload = _post(url, _HOSTILE_RELATION_QUERY)

    _no_rejection(payload)
    _assert_bounded_relation(
        payload,
        {
            f"carry-patron-{patron_index}": {
                f"loan-{patron_index}-{loan_index}" for loan_index in range(CARRY_RELATION_LOANS)
            }
            for patron_index in range(2)
        },
        patrons=min(rows, 2),
        loans=rows,
    )


@pytest.mark.django_db
def test_a_bound_at_the_representable_maximum_reaches_the_database() -> None:
    """The configured collection bound serves real ordered branch rows in one bounded statement."""
    create_users(1)
    client = Client()
    client.force_login(get_user_model().objects.get(username="staff_1"))
    _seed_five_branches()
    with CaptureQueriesContext(connection) as captured:
        payload = _post(
            "/rp-max-bound/",
            "{ allLibraryBranchesViaListField(orderBy: [{name: ASC}]) { name } }",
            client=client,
        )
    assert "errors" not in payload, payload
    assert payload["data"] == {
        "allLibraryBranchesViaListField": [{"name": f"B{i}"} for i in range(5)],
    }
    statements = [
        q["sql"] for q in captured.captured_queries if 'FROM "library_branch"' in q["sql"]
    ]
    assert len(statements) == 1, statements
    assert f"LIMIT {MAX_RESOURCE_BOUND}" in statements[0].upper(), statements


# ---------------------------------------------------------------------------
# Cross-cutting: one typed code on both transports
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("drive", "mount"),
    [
        pytest.param(_post, "/rp-values/", id="sync"),
        pytest.param(_post_async, "/rp-values-async/", id="async"),
    ],
)
def test_sync_and_async_transports_share_one_typed_error_code(
    drive: Callable[[str, str, Mapping[str, object]], JSONObject],
    mount: str,
) -> None:
    """Each native transport independently preserves the exact typed node-ID refusal."""
    payload = drive(mount, _NODES, {"ids": ["x"] * (MAX_NODE_IDS + 1)})
    assert _rejection(payload) == {
        "code": RESOURCE_LIMIT_ERROR_CODE,
        "bound": "max_node_ids",
        "charged": MAX_NODE_IDS + 1,
        "limit": MAX_NODE_IDS,
    }


_AsyncResponse: TypeAlias = "Response[_MonkeyPatchedASGIResponse]"


def _await_response(coroutine: Coroutine[object, object, _AsyncResponse]) -> _AsyncResponse:
    """Run one ``AsyncTestClient.query`` coroutine to completion on a fresh event loop."""
    return asyncio.run(_resolve(coroutine))


async def _resolve(coroutine: Coroutine[object, object, _AsyncResponse]) -> _AsyncResponse:
    return await coroutine


def _entry_request(entry: tuple[str, str], query: str) -> JSONObject:
    """POST one document to a shared-entry mount through that entry's own view color.

    ``entry`` is the ``(spelling, color)`` key rather than the mount, because the
    mount is display text ``ENTRY_MOUNTS`` derives from that key: reading the color
    back out of the URL would route an async mount through the synchronous client
    the moment the mount naming changes, and the row would still pass.
    """
    _, color = entry
    mount = ENTRY_MOUNTS[entry]
    if color == "async":
        response = _await_response(
            AsyncTestClient().query(query, assert_no_errors=False, url=mount),
        )
        return response_json(response.response)
    return _post(mount, query)


@pytest.fixture
def _reset_overlap_state() -> Iterator[None]:
    """Give each parametrized case fresh coordinator and witness state."""
    _ExecutionWitness.entered.clear()
    _OverlapCoordinator.parked = threading.Event()
    _OverlapCoordinator.released = threading.Event()
    _OverlapCoordinator.armed = False
    try:
        yield
    finally:
        _OverlapCoordinator.armed = False
        _OverlapCoordinator.released.set()
        _ExecutionWitness.entered.clear()


@pytest.mark.usefixtures("_reset_overlap_state")
@pytest.mark.parametrize(("spelling", "color"), ENTRY_ROWS, ids=ENTRY_IDS)
def test_an_overlapping_request_does_not_admit_an_oversized_one(spelling: str, color: str) -> None:
    """Whichever object a consumer entry resolves to, the charge lands on its own document.

    Strawberry resolves a class and a fresh factory into a new extension per
    operation, and passes an instance and a singleton-returning factory through
    as ONE object every operation shares. The engine assigns
    ``execution_context`` on whatever it resolved, so for the shared pair a
    second request's assignment is a write onto the object the first request is
    still running through - and an enforcing hook reading its request off a
    shared entry would read the second request's benign document.

    The oversized request is held open between its parse hooks, the benign one
    runs to completion, and only then is the first released. The rejection has
    to be identical to the one the same document gets with no overlap at all,
    and the executing stage has to have been entered for the benign document
    alone.
    """
    entry = (spelling, color)
    oversized = "{ a: rows b: rows }"
    benign = "{ rows }"
    _ExecutionWitness.entered.clear()
    _OverlapCoordinator.parked = threading.Event()
    _OverlapCoordinator.released = threading.Event()
    _OverlapCoordinator.armed = False
    alone = _rejection(_entry_request(entry, oversized))
    assert alone["bound"] == "max_aliases"
    assert alone["limit"] == ENTRY_ALIASES
    assert _ExecutionWitness.entered == []
    _OverlapCoordinator.armed = True
    overlapped: dict[str, JSONObject] = {}

    def _run_oversized() -> None:
        overlapped["payload"] = _entry_request(entry, oversized)

    held = threading.Thread(target=_run_oversized)
    try:
        held.start()
        assert _OverlapCoordinator.parked.wait(timeout=10), "the oversized request never parked"
        benign_payload = _entry_request(entry, benign)
    finally:
        _OverlapCoordinator.released.set()
        held.join(timeout=10)
        _OverlapCoordinator.armed = False
    assert not held.is_alive(), "the held request did not terminate after release"
    assert "payload" in overlapped, "the held request raised before recording its response"
    assert "errors" not in benign_payload, benign_payload
    assert benign_payload["data"] == {"rows": ["a", "b", "c"]}
    assert _rejection(overlapped["payload"]) == alone
    assert _ExecutionWitness.entered == [benign]
    _ExecutionWitness.entered.clear()
    assert _rejection(_entry_request(entry, oversized)) == alone
    assert _ExecutionWitness.entered == []


@pytest.mark.parametrize(
    ("mount", "field"),
    [("/rp-nested/", "nested"), ("/rp-nested-async/", "nestedAsync")],
    ids=["sync", "async"],
)
def test_a_nested_schema_restores_the_outer_policy_and_deadline(mount: str, field: str) -> None:
    """An inner schema run on the request's context must not widen the outer request.

    The inner ``DjangoSchema`` arms the package defaults while it runs; once it
    returns, the policy the outer resolver reads, its deadline and the budget a
    later collection is bounded by are the outer operation's again. The inner
    teardown (``resource_policy.py::resource_budget``) resets the armed binding,
    which keeps those values right, and puts the context mirror back. The last
    field is the mirror restore alone: every attribute of the request context,
    the published ``dst_resource_policy`` / ``dst_resource_deadline`` included,
    holds after the inner run exactly what it held before, so a key the inner
    operation published and did not put back fails it.
    """
    if mount.endswith("-async/"):
        response = _await_response(
            AsyncTestClient().query(f"{{ {field} }}", assert_no_errors=False, url=mount),
        )
        payload = response_json(response.response)
    else:
        payload = _post(mount, f"{{ {field} }}")
    assert "errors" not in payload, payload
    rows = NESTED_POLICY.max_list_rows
    deadline = NESTED_POLICY.execution_deadline_seconds
    assert payload["data"] == {field: f"{rows}:{rows}:{rows}:{deadline}:{deadline}:None:True"}


def test_a_later_setup_failure_leaves_no_budget_armed() -> None:
    """A hook setup failing after a consumer resource entry entered ends that entry's budget.

    The mount's chain arms through the consumer entry, then the next hook's
    setup raises. The operation scope unwinds the arming hook: the response
    carries the failure as an error, nothing stays armed in this thread, and
    the next request on it answers under its own policy.
    """
    payload = _post("/rp-setup-failure/", "{ ping }")
    assert payload["data"] is None, payload
    assert payload["errors"], payload
    assert _active_budget.get() is None
    rows = NESTED_POLICY.max_list_rows
    deadline = NESTED_POLICY.execution_deadline_seconds
    follow_up = _post("/rp-nested/", "{ nested }")
    assert follow_up["data"] == {
        "nested": f"{rows}:{rows}:{rows}:{deadline}:{deadline}:None:True",
    }
    assert _active_budget.get() is None


@pytest.mark.parametrize(
    ("mount", "field"),
    [
        ("/rp-setup-failure-nested/", "nestedSetupFailure"),
        ("/rp-setup-failure-nested-async/", "nestedSetupFailureAsync"),
    ],
    ids=["sync", "async"],
)
def test_a_nested_setup_failure_hands_the_outer_budget_back(mount: str, field: str) -> None:
    """An inner setup failure after its resource entry armed leaves the outer budget standing.

    The inner run fails in setup and answers one error; the outer policy
    the resolver read before it, the policy it reads after it, and every
    attribute of the request context are the outer operation's again, so
    the remainder of the frame runs under the outer budget rather than the
    inner schema's.
    """
    if mount.endswith("-async/"):
        response = _await_response(
            AsyncTestClient().query(f"{{ {field} }}", assert_no_errors=False, url=mount),
        )
        payload = response_json(response.response)
    else:
        payload = _post(mount, f"{{ {field} }}")
    assert "errors" not in payload, payload
    rows = NESTED_POLICY.max_list_rows
    assert payload["data"] == {field: f"{rows}:{rows}:1:True"}
