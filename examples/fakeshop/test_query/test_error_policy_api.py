"""Live production error policy tests over JSON and GraphQL Server-Sent Events.

The sync and async GraphQL clients read ordinary JSON responses. The streaming
tests use Django's ``AsyncClient`` to read ``graphql-sse`` events and distinguish
a masked first frame from a stream ending without a further error entry. A
subscription's event frame is read the same way over ``graphql-sse`` and
``multipart-subscription``, masked under the policy and unmasked when opted out.

The cases cover three error classifications (spec-048 Decision 8):

- **Masked failures.** Resolver, value completion and extension hook failures are
  masked, graphql-core's own refusal of a resolved value is masked at every output
  type, and a scalar's plain refusal is masked as a literal, as a variable and as a
  literal holding a variable. The response carries the policy message and a
  correlation ID.
- **Errors without an original exception.** Parse and validation errors travel
  unchanged.
- **Deliberate GraphQL errors.** Framework rejections and a consumer's own
  ``GraphQLError`` travel unchanged. ``FieldError`` envelopes are returned in
  ``data``.

Around the matrix sit the properties a single row cannot state: one FRESH id per
masked error, the id reaching the server log with the original traceback, the
retained ``path``, sync/async parity, the two ways out (``DEBUG=True`` and
``error_policy={"enabled": False}``), a ``DEBUG`` value that is set but is not
the boolean ``True`` (still masked), an extension entry that resolves to the
masking extension (an ordinary entry: masked once), a directly
listed masking extension beside a debug factory (one masker, and debug still
captures the original), and a hand-wired plain ``strawberry.Schema`` carrying the
exported extension (masked by the package default it falls back to, while a hook
failure on it reaches the client unmasked: the hook seam is ``DjangoSchema``'s).

The scaffolding is one probe-schema factory over fakeshop's own ``Query`` /
``Mutation``, extended with resolvers that raise on demand - a real schema
carrying deliberate failures, rather than a synthetic one that would not exercise
the framework's own rejection sites. It is built per request rather than cached
because the acceptance tier rebuilds ``config.schema`` whenever a test leaves the
registry stale.

``tests/test_error_policy.py`` holds what no request can express: the policy
object's validation and precedence ladder, the correlation-id format sampled
from the generator, the extension's install position and what a directly
supplied entry of its own kind declares, the standalone schema's absent policy
attribute, and teardown no-ops.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import threading
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Coroutine,
    Generator,
    Iterator,
    Mapping,
)
from functools import cache
from logging import LogRecord
from typing import TYPE_CHECKING, NewType, TypeAlias

import pytest
import strawberry
from apps.library import models as library_models
from apps.products import models as product_models
from apps.products import schema as products_schema
from apps.products.services import create_users, seed_data
from config import schema as config_schema
from django.conf import settings
from django.contrib.auth.models import Permission, User
from django.http.response import HttpResponseBase, StreamingHttpResponse
from django.test import AsyncClient, Client
from django.test import override_settings as _override_settings
from django.urls import include, path
from graphql import FieldNode, GraphQLError, GraphQLInt
from graphql_client import (
    JSONObject,
    async_schema_view,
    drain_sse_stream,
    json_at,
    json_list,
    json_loads,
    json_object,
    json_str,
    middleware_without_debug_toolbar,
    post_graphql,
    read_attr,
    response_json,
    schema_view,
    sse_next_payloads,
)
from strawberry import relay
from strawberry.extensions import DisableValidation, ParserCache
from strawberry.extensions.base_extension import SchemaExtension
from strawberry.subscriptions import GRAPHQL_SSE_PROTOCOL, MULTIPART_SUBSCRIPTION_PROTOCOL
from strawberry.types.scalar import ScalarDefinition
from typing_extensions import TypedDict, Unpack, override

from django_strawberry_framework import (
    RESOURCE_LIMIT_ERROR_CODE,
    DjangoErrorPolicyExtension,
    DjangoSchema,
    strawberry_config,
)
from django_strawberry_framework.error_policy import DEFAULT_ERROR_POLICY
from django_strawberry_framework.extensions import DjangoDebugExtension
from django_strawberry_framework.testing import AsyncTestClient, Response
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils._narrowing import call_method, is_real_mapping, list_of
from django_strawberry_framework.views import DjangoGraphQLView

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedASGIResponse, _MonkeyPatchedWSGIResponse


def _debug_setting() -> bool:
    """Return ``settings.DEBUG``, failing when it is not a ``bool``."""
    debug = read_attr(settings, "DEBUG")
    assert isinstance(debug, bool), debug
    return debug


pytestmark = pytest.mark.urls(__name__)

#: The string a masked response must not contain. Shaped like something a real
#: exception would carry by accident - a tenant identifier and a server path - so
#: the "appears nowhere in the body" assertion is about disclosure, not about a
#: token chosen to be easy to find.
_SENSITIVE = "internal tenant secret /srv/private/tenant-42.key"

#: A second, DIFFERENT sensitive string, so the two-errors-one-response row can tell
#: which failure produced which entry.
_SENSITIVE_OTHER = "second internal secret /srv/private/tenant-99.key"

#: What the deliberately refusing probe scalar says to the client.
_SCALAR_REFUSAL = "This scalar refusal was written for the client."

_PACKAGE_LOGGER = "django_strawberry_framework"

#: 32 lowercase hex characters and nothing else - the pinned ``uuid4().hex`` shape.
_CORRELATION_ID = re.compile(r"\A[0-9a-f]{32}\Z")

_CUSTOM_MESSAGE = "The request could not be completed."
_CUSTOM_KEY = "supportReference"


#: Settings that open the policy's ``DEBUG`` pass-through gate for one live request.
#: Fakeshop's shipped settings also wire django-debug-toolbar behind ``DEBUG``, so
#: the toolbar middleware is dropped for the duration: left in, it would try to
#: inject a panel referencing the ``djdt`` routes that ``config.urls`` computed
#: under the ambient ``DEBUG=False`` and fail the request for a reason that has
#: nothing to do with the policy.
_DEBUG_PASS_THROUGH = {"DEBUG": True, "MIDDLEWARE": middleware_without_debug_toolbar()}


class _FailingCompletionList(list[str]):
    """A resolved list whose iteration fails after one successfully completed item."""

    @override
    def __iter__(self) -> Iterator[str]:
        yield "first"
        raise RuntimeError(_SENSITIVE_OTHER)


def _refuse_plainly(_value: object) -> str:
    """Refuse an input with a plain exception that carries a sensitive string."""
    raise ValueError(_SENSITIVE)


def _refuse_once_filled(value: object) -> object:
    """Refuse an object literal plainly once its variable has a value.

    Validation parses the literal with ``Undefined`` in the variable's place and accepts
    it, so the refusal comes from the executing field's argument coercion.
    """
    if is_real_mapping(value) and value.get("text"):
        raise ValueError(_SENSITIVE)
    return value


def _refuse_deliberately(_value: object) -> str:
    """Refuse an input with a message written for the client."""
    raise GraphQLError(_SCALAR_REFUSAL)


def _coerce_by_engine(value: object) -> object:
    """Serialize through graphql-core's own ``Int``, whose refusal quotes the value."""
    return call_method(GraphQLInt, "coerce_output_value", value)


def _reword_the_engine(value: object) -> object:
    """Coerce through graphql-core's own ``Int`` and put the author's words over its refusal."""
    try:
        return _coerce_by_engine(value)
    except GraphQLError as refusal:
        raise GraphQLError(_SCALAR_REFUSAL, original_error=refusal) from refusal


def _parse_by_engine(value: object) -> object:
    """Coerce an object literal's ``text`` through graphql-core's own ``Int`` once it is filled."""
    text = value.get("text") if is_real_mapping(value) else None
    return call_method(GraphQLInt, "coerce_input_value", text) if text else value


#: The operations a probe runs of its own, by what is refused, each with its variable's value.
_NESTED_OPERATIONS = {
    "leaf": ("query ($v: Int) { takesInput(count: $v) }", _SENSITIVE),
    "scalar": ("query ($v: DeliberatelyRefused) { takesInput(deliberate: $v) }", _SENSITIVE),
    "reworded": ("query ($v: RewordedByScalar) { takesInput(reworded: $v) }", _SENSITIVE),
    "leafPassedOn": ("query ($v: PassesOn) { takesInput(passedOn: $v) }", "leaf"),
    "leafPassedOnTwice": ("query ($v: PassesOn) { takesInput(passedOn: $v) }", "leafPassedOn"),
    "fieldPassedOn": ("query ($v: PassesOn) { takesInput(passedOn: $v) }", "field"),
    "nullPassedOn": ("query ($v: PassesOn) { takesInput(passedOn: $v) }", "null"),
    "field": ("{ textAsInt }", None),
    "null": ("{ nullInt }", None),
}


def _nested_refusal(kind: str) -> GraphQLError:
    """Return the error of a nested operation.

    Its schema masks where a leaf is refused, which it reports as the client's own, and not
    for the other kinds, whose error it could mask itself. ``ParserCache`` hands operations
    with one text one document, so the report of ``leafPassedOnTwice`` points at the same
    variable definition as the report it holds.
    """
    query, value = _NESTED_OPERATIONS[kind]
    nested = _completion_schema(
        error_policy={"enabled": kind.startswith("leaf")},
        extensions=[ParserCache],
    ).execute_sync(query, variable_values={"v": value})
    [error] = nested.errors or []
    return error


def _pass_a_refusal_on(kind: str) -> str:
    """Refuse an input with the error of the nested operation it names."""
    raise _nested_refusal(kind)


_PlainlyRefused = NewType("_PlainlyRefused", str)
_RefusedOnceFilled = NewType("_RefusedOnceFilled", object)
_DeliberatelyRefused = NewType("_DeliberatelyRefused", str)
_RefusedOnOutput = NewType("_RefusedOnOutput", str)
_CoercedByEngine = NewType("_CoercedByEngine", int)
_RewordedByScalar = NewType("_RewordedByScalar", int)
_PassesOn = NewType("_PassesOn", str)

_PROBE_SCALARS: dict[object, ScalarDefinition] = {
    _PlainlyRefused: strawberry.scalar(
        name="PlainlyRefused",
        serialize=str,
        parse_value=_refuse_plainly,
    ),
    _RefusedOnceFilled: strawberry.scalar(
        name="RefusedOnceFilled",
        serialize=str,
        parse_value=_refuse_once_filled,
    ),
    _DeliberatelyRefused: strawberry.scalar(
        name="DeliberatelyRefused",
        serialize=str,
        parse_value=_refuse_deliberately,
    ),
    _RefusedOnOutput: strawberry.scalar(
        name="RefusedOnOutput",
        serialize=_refuse_deliberately,
        parse_value=str,
    ),
    _CoercedByEngine: strawberry.scalar(
        name="CoercedByEngine",
        serialize=_coerce_by_engine,
        parse_value=_parse_by_engine,
    ),
    _RewordedByScalar: strawberry.scalar(
        name="RewordedByScalar",
        serialize=_reword_the_engine,
        parse_value=_reword_the_engine,
    ),
    _PassesOn: strawberry.scalar(
        name="PassesOn",
        serialize=str,
        parse_value=_pass_a_refusal_on,
    ),
}


@strawberry.input(name="PlainlyRefusedInput")
class _PlainlyRefusedInput:
    """An input object whose one field takes the plainly refusing scalar."""

    value: _PlainlyRefused


class _RefusingList(list[str]):
    """A resolved list whose iteration refuses with a message written for the client."""

    @override
    def __iter__(self) -> Iterator[str]:
        yield "first"
        raise GraphQLError(_SCALAR_REFUSAL)


class _RefusingText:
    """A resolved object whose text refuses with a message written for the client."""

    @override
    def __str__(self) -> str:
        raise GraphQLError(_SCALAR_REFUSAL)


def _resolved(value: object, graphql_type: object) -> object:
    """A field of ``graphql_type`` whose resolver returns ``value``, whatever its type."""

    def resolve() -> object:
        return value

    return strawberry.field(resolver=resolve, graphql_type=graphql_type)


def _resolved_later(value: object, graphql_type: object) -> object:
    """The ``async def`` twin of ``_resolved``."""

    async def resolve() -> object:
        await asyncio.sleep(0)
        return value

    return strawberry.field(resolver=resolve, graphql_type=graphql_type)


def _resolved_through(coerce: Callable[[object], object]) -> object:
    """A nullable ``Int`` field whose resolver hands the sensitive text to ``coerce``."""

    def resolve() -> object:
        return coerce(_SENSITIVE)

    return strawberry.field(resolver=resolve, graphql_type=int | None)


@strawberry.interface
class _Shape:
    """An interface no returned value resolves to an implementing type."""

    name: str


@strawberry.type
class _Square(_Shape):
    """The one implementing type, so the interface has a possible type."""


@strawberry.type
class _AsyncChecked:
    """A type whose awaited ``is_type_of`` turns every value away."""

    name: str

    @classmethod
    def is_type_of(cls, _value: object, _info: object) -> Awaitable[bool]:
        """Answer from a coroutine, as a check that awaits does."""

        async def refuse() -> bool:
            await asyncio.sleep(0)
            return False

        return refuse()


@strawberry.type
class _Holder:
    """An object whose sub-selection reaches the nested positions."""

    fine: str = "fine"
    count: object = _resolved(_SENSITIVE, int)
    deliberate: object = _resolved(GraphQLError(_SCALAR_REFUSAL), int)


@strawberry.type
class _CompletionQuery:
    """Fields whose resolved value graphql-core, or the consumer's own code, refuses."""

    text_as_int: object = _resolved(_SENSITIVE, int)
    null_int: object = _resolved(None, int)
    big_int: object = _resolved(9_999_999_999, int)
    text_as_float: object = _resolved(_SENSITIVE, float)
    not_a_number: object = _resolved(float("nan"), float | None)
    text_as_boolean: object = _resolved(_SENSITIVE, bool | None)
    mapping_as_string: object = _resolved({"secret": _SENSITIVE}, str | None)
    mapping_as_id: object = _resolved({"secret": _SENSITIVE}, strawberry.ID | None)
    text_as_list: object = _resolved(_SENSITIVE, list[int] | None)
    matrix: object = _resolved([[1], [2, _SENSITIVE]], list[list[int]])
    text_as_square: object = _resolved(_SENSITIVE, _Square | None)
    text_as_shape: object = _resolved(_SENSITIVE, _Shape | None)
    holder: object = _resolved(_Holder(), _Holder)
    coerced_by_engine: object = _resolved(_SENSITIVE, _CoercedByEngine)
    later_int: object = _resolved_later(_SENSITIVE, int)
    async_checked: object = _resolved(_SENSITIVE, _AsyncChecked)
    coerced_by_resolver: object = _resolved_through(_coerce_by_engine)

    returned_refusal: object = _resolved(GraphQLError(_SCALAR_REFUSAL), int)
    refused_item: object = _resolved([1, GraphQLError(_SCALAR_REFUSAL)], list[int])
    refusing_items: object = _resolved(_RefusingList(), list[str])
    refusing_scalar: object = _resolved("x", _RefusedOnOutput)
    refusing_text: object = _resolved(_RefusingText(), str)
    reworded_by_resolver: object = _resolved_through(_reword_the_engine)
    reworded_by_scalar: object = _resolved(_SENSITIVE, _RewordedByScalar | None)

    @strawberry.field
    def refused_object(self, info: strawberry.Info) -> _Holder:
        """Refuse an object field with an error pointing at the field, as graphql-core's does."""
        field_nodes = list_of(read_attr(read_attr(info, "_raw_info"), "field_nodes"))
        nodes = [node for node in field_nodes if isinstance(node, FieldNode)]
        assert nodes, field_nodes
        raise GraphQLError(_SCALAR_REFUSAL, nodes=nodes)

    @strawberry.field
    def takes_count(self, count: int = 1) -> int:
        """Take a non-null argument with a default, which a null variable reaches."""
        return count

    @strawberry.field
    def takes_input(
        self,
        count: int | None = None,
        deliberate: _DeliberatelyRefused | None = None,
        reworded: _RewordedByScalar | None = None,
        passed_on: _PassesOn | None = None,
    ) -> str:
        """Take the variable of a nested operation."""
        return f"{count} {deliberate} {reworded} {passed_on}"

    @strawberry.field
    def passes_on(self, kind: str) -> int | None:
        """Raise the error of a nested operation again."""
        raise _nested_refusal(kind)

    @strawberry.field
    def rewords_nested(self, kind: str, *, copies_nodes: bool = False) -> int | None:
        """Put the author's words over a nested operation's error, or the exception it reports."""
        refusal = _nested_refusal(kind)
        reported = refusal.original_error
        raise GraphQLError(
            _SCALAR_REFUSAL,
            nodes=refusal.nodes if copies_nodes else None,
            original_error=refusal if isinstance(reported, GraphQLError) else reported,
        )


def _null_completion_value() -> object:
    """Return the intentionally invalid resolved value through its declared object boundary."""
    return None


def _probe_query_type() -> type:
    """Fakeshop's own ``Query``, extended with resolvers that fail on demand.

    Inheriting rather than replacing keeps every framework rejection site the
    matrix needs - the library app's ``GLOBALID_INVALID`` filter boundary in
    particular - reachable through the same schema that carries the deliberate
    failures, so no row has to be split across two mounts to get its comparison.

    The raising fields are NULLABLE on purpose. A non-null field's error
    propagates to the root and nulls ``data`` wholesale, which would make the
    two-errors-in-one-response row depend on graphql-core's propagation rules
    rather than on the policy; nullable fields let each error stay attributed to
    its own ``path``.
    """

    @strawberry.type
    class ProbeQuery(config_schema.Query):
        """The fakeshop query surface plus resolvers that fail or mutate on demand."""

        @strawberry.field
        def boom(self) -> str | None:
            """Raise a plain ``ValueError`` carrying a sensitive string."""
            raise ValueError(_SENSITIVE)

        @strawberry.field
        def boom_other(self) -> str | None:
            """Raise a DIFFERENT plain exception, for the two-ids row."""
            raise RuntimeError(_SENSITIVE_OTHER)

        @strawberry.field
        def deliberate(self) -> str | None:
            """Raise a consumer-authored ``GraphQLError`` - a client-facing statement."""
            raise GraphQLError(
                "This message was written for the client.",
                extensions={"code": "CONSUMER_REJECTION"},
            )

        @strawberry.field
        def wrapped(self) -> str | None:
            """Wrap a plain exception in a ``GraphQLError`` whose message the author chose."""
            raise GraphQLError(
                "The author chose this message.",
                original_error=ValueError(_SENSITIVE),
            )

        @strawberry.field
        def takes_plain(
            self,
            value: _PlainlyRefused | None = None,
            values: list[_PlainlyRefused] | None = None,
            nested: _PlainlyRefusedInput | None = None,
            filled: _RefusedOnceFilled | None = None,
            filled_list: list[_RefusedOnceFilled] | None = None,
        ) -> str:
            """Accept the plainly refusing scalar at each input position."""
            return f"{value} {values} {nested} {filled} {filled_list}"

        @strawberry.field
        def takes_deliberate(self, value: _DeliberatelyRefused) -> str:
            """Accept the deliberately refusing scalar."""
            return value

        @strawberry.field
        def takes_coerced(self, value: _CoercedByEngine) -> str:
            """Accept the scalar that asks graphql-core's ``Int``."""
            return str(value)

        @strawberry.field
        def fine(self) -> str:
            """Succeed, so a partially-failing response has something in ``data``."""
            return "fine"

        boom_non_null: object = strawberry.field(
            resolver=_null_completion_value,
            graphql_type=str,
            description="Return an invalid null during non-null completion.",
        )

        @strawberry.field
        def boom_items(self) -> list[str]:
            """Return a list that raises while graphql-core completes its iteration."""
            return _FailingCompletionList()

    return ProbeQuery


class _ProbeSchemaOptions(TypedDict, total=False):
    """The ``DjangoSchema`` keywords a probe mount varies."""

    error_policy: Mapping[str, object]
    resource_policy: Mapping[str, object]
    extensions: list[type[SchemaExtension] | Callable[[], SchemaExtension] | SchemaExtension]


def _probe_schema(**schema_kwargs: Unpack[_ProbeSchemaOptions]) -> DjangoSchema:
    """Build a probe schema over fakeshop's types, passing ``schema_kwargs`` through.

    Deliberately NOT cached: the acceptance tier rebuilds ``config.schema`` whenever
    a test leaves the registry stale, so a cached schema could hold types from a
    previous test's registry.
    """
    return DjangoSchema(
        query=_probe_query_type(),
        mutation=config_schema.Mutation,
        config=strawberry_config(extra_scalar_map=_PROBE_SCALARS),
        **schema_kwargs,
    )


def _probe_view(**schema_kwargs: Unpack[_ProbeSchemaOptions]) -> Callable[..., HttpResponseBase]:
    """Mount the sync package view over a probe schema built per request."""
    return schema_view(lambda: _probe_schema(**schema_kwargs))


def _probe_async_view(
    **schema_kwargs: Unpack[_ProbeSchemaOptions],
) -> Callable[..., Coroutine[object, object, HttpResponseBase]]:
    """The async twin of ``_probe_view``, so parity is proven on a real event loop."""
    return async_schema_view(lambda: _probe_schema(**schema_kwargs))


def _probe_stream_view(
    **schema_kwargs: Unpack[_ProbeSchemaOptions],
) -> Callable[..., Coroutine[object, object, HttpResponseBase]]:
    """The async view serving ``graphql-sse``, which runs every operation through ``schema.stream``."""
    return async_schema_view(
        lambda: _probe_schema(**schema_kwargs),
        subscription_protocols=(GRAPHQL_SSE_PROTOCOL,),
    )


#: The document-token ceiling the ``RESOURCE_LIMIT_EXCEEDED`` row trips. Small
#: enough that any real document exceeds it, so the row is about the CODE
#: surviving the policy, not about where the bound sits (spec-047 owns that).
_MAX_TOKENS = 4


def _error_policy_factory() -> DjangoErrorPolicyExtension:
    """A factory resolving to the masking extension, an ordinary consumer entry."""
    return DjangoErrorPolicyExtension()


class _FactoryHookWitness(SchemaExtension):
    """Record the operation, parse and execute hooks run on the factory mount."""

    ran: list[str] = []

    @override
    def on_operation(self) -> Iterator[None]:
        """Note the operation seam, on both sides of the request."""
        _FactoryHookWitness.ran.append("operation")
        yield
        _FactoryHookWitness.ran.append("operation-done")

    @override
    def on_parse(self) -> Iterator[None]:
        """Note the parse seam."""
        _FactoryHookWitness.ran.append("parse")
        yield

    @override
    def on_execute(self) -> Iterator[None]:
        """Note execution."""
        _FactoryHookWitness.ran.append("execute")
        yield


def _hook_exception() -> RuntimeError:
    """The plain exception a failing consumer hook raises by default."""
    return RuntimeError(_SENSITIVE)


def _failing_resolution_factory() -> SchemaExtension:
    """Fail when an operation resolves the schema's extension entries."""
    raise _hook_exception()


#: What a hook raising a ``GraphQLError`` says. Deliberate, client-facing, and
#: therefore the one hook failure that travels unchanged.
_DELIBERATE_HOOK_MESSAGE = "This hook message was written for the client."


def _deliberate_hook_exception() -> GraphQLError:
    """A hook's own ``GraphQLError`` - a statement written for the client."""
    return GraphQLError(_DELIBERATE_HOOK_MESSAGE, extensions={"code": "CONSUMER_HOOK_REJECTION"})


class _ArmedHookFailure(TypedDict):
    """The hook and half armed to fail (``None`` when disarmed), and what it raises."""

    where: str | None
    build: Callable[[], Exception]


#: Which hook and half the consumer extension below fails at for the row running
#: now, and what it raises there. Module state rather than a constructor
#: argument, because the entry is a CLASS: the schema resolves a fresh extension
#: per operation, so the row arms the failure before it posts and whatever
#: extension the operation builds carries it.
_HOOK_FAILURE: _ArmedHookFailure = {"where": None, "build": _hook_exception}


class _HookFailure(SchemaExtension):
    """An ordinary consumer extension that raises at one chosen hook and half.

    Nothing about it is an enforcement authority - it is the plain
    ``DjangoSchema(extensions=[...])`` entry any deployment writes, failing the
    way consumer code fails.
    """

    @override
    def on_operation(self) -> Iterator[None]:
        """Fail at the teardown half, which unwinds INSIDE the masking authority's."""
        yield
        _fail_hook("operation-teardown")

    @override
    def on_validate(self) -> Iterator[None]:
        """Fail at either half of the validation stage."""
        _fail_hook("validate-setup")
        yield
        _fail_hook("validate-teardown")

    @override
    def on_execute(self) -> Iterator[None]:
        """Fail as execution begins."""
        _fail_hook("execute-setup")
        yield


def _fail_hook(where: str) -> None:
    """Raise the armed exception when ``where`` is the armed failure point."""
    if _HOOK_FAILURE["where"] != where:
        return
    failure = _HOOK_FAILURE["build"]()
    raise failure


@contextlib.contextmanager
def _failing_hook(
    where: str,
    build: Callable[[], Exception] = _hook_exception,
) -> Generator[None, None, None]:
    """Arm the consumer extension to fail at ``where`` for the duration of one row."""
    _HOOK_FAILURE["where"] = where
    _HOOK_FAILURE["build"] = build
    try:
        yield
    finally:
        _HOOK_FAILURE["where"] = None
        _HOOK_FAILURE["build"] = _hook_exception


#: Hook failures converted by Strawberry on execute and execute_sync.
HOOK_HALVES = (
    "validate-setup",
    "validate-teardown",
    "operation-teardown",
    "execute-setup",
)

#: The two transports for the non-streaming rows.
HOOK_COLORS = ("sync", "async")

HOOK_ROWS = [(where, color) for where in HOOK_HALVES for color in HOOK_COLORS]
HOOK_IDS = [f"{where}-{color}" for where, color in HOOK_ROWS]


def _acknowledged_debug() -> DjangoDebugExtension:
    """A debug extension acknowledged for production, built fresh per operation."""
    return DjangoDebugExtension(allow_unsafe_production=True)


@strawberry.type
class _PlainSchemaQuery:
    """A standalone surface for the hand-wired plain ``strawberry.Schema`` mount."""

    @strawberry.field
    def boom(self) -> str | None:
        """Raise a plain exception carrying the sensitive string."""
        raise ValueError(_SENSITIVE)

    text_as_int: object = _resolved(_SENSITIVE, int | None)

    @strawberry.field
    def fine(self) -> str:
        """Succeed, so the only failure on the hook mount is the hook's own."""
        return "fine"


#: A plain ``strawberry.Schema`` with the exported masking extension installed by
#: hand: it has no ``error_policy`` of its own for the extension to read.
_PLAIN_SCHEMA = strawberry.Schema(query=_PlainSchemaQuery, extensions=[DjangoErrorPolicyExtension])

#: The same hand-wired schema with a consumer extension that can fail at a hook.
_PLAIN_HOOK_SCHEMA = strawberry.Schema(
    query=_PlainSchemaQuery,
    extensions=[DjangoErrorPolicyExtension, _HookFailure],
)


#: Where the completion-refusal mounts live, per view color.
COMPLETION_MOUNTS = {"sync": "/ep-completion/", "async": "/ep-completion-async/"}


def _completion_schema(**schema_kwargs: Unpack[_ProbeSchemaOptions]) -> DjangoSchema:
    """Build the schema over ``_CompletionQuery``."""
    return DjangoSchema(
        query=_CompletionQuery,
        types=[_Square],
        config=strawberry_config(extra_scalar_map=_PROBE_SCALARS),
        **schema_kwargs,
    )


#: Where the hook-failure mounts live, per view color, and the opt-out twin.
HOOK_MOUNTS = {"sync": "/ep-hook/", "async": "/ep-hook-async/"}
HOOK_OFF_MOUNTS = {"sync": "/ep-hook-off/", "async": "/ep-hook-off-async/"}

#: The ``graphql-sse`` mounts of the failing consumer extension, policy on and off.
STREAM_HOOK_MOUNT = "/ep-hook-sse/"
STREAM_HOOK_OFF_MOUNT = "/ep-hook-sse-off/"

#: Where the extension-resolution-failure mounts live, per view color, and the stream twin.
RESOLUTION_MOUNTS = {"sync": "/ep-resolution/", "async": "/ep-resolution-async/"}
RESOLUTION_STREAM_MOUNT = "/ep-resolution-sse/"


@strawberry.type
class _StreamedEvent:
    """One subscription event whose fields each fail."""

    text_as_int: object = _resolved(_SENSITIVE, int | None)

    @strawberry.field
    def boom(self) -> str | None:
        """Raise the sensitive string, nullable so the event still arrives."""
        raise ValueError(_SENSITIVE)


def _returned_stream(value: object) -> object:
    """A subscription field of ``int`` whose resolver returns ``value`` as its stream."""

    async def subscribe() -> object:
        await asyncio.sleep(0)
        return value

    return strawberry.subscription(resolver=subscribe, graphql_type=int)


@strawberry.type
class _StreamedSubscription:
    """A subscription root emitting one event whose every field fails."""

    @strawberry.subscription
    async def leaky(self) -> AsyncIterator[_StreamedEvent]:
        """Emit one failing event."""
        yield _StreamedEvent()

    not_a_stream: object = _returned_stream([_SENSITIVE])
    refused_stream: object = _returned_stream(GraphQLError(_SCALAR_REFUSAL))


#: Each HTTP stream transport: its protocol and the ``Accept`` header selecting it.
SUBSCRIPTION_TRANSPORTS = {
    "multipart": (MULTIPART_SUBSCRIPTION_PROTOCOL, 'multipart/mixed;subscriptionSpec="1.0"'),
    "sse": (GRAPHQL_SSE_PROTOCOL, "text/event-stream"),
}


def _subscription_view(
    transport: str,
    **schema_kwargs: Unpack[_ProbeSchemaOptions],
) -> Callable[..., Coroutine[object, object, HttpResponseBase]]:
    """The async view streaming ``_StreamedSubscription`` over one HTTP transport."""
    return async_schema_view(
        lambda: DjangoSchema(
            query=_probe_query_type(),
            subscription=_StreamedSubscription,
            config=strawberry_config(extra_scalar_map=_PROBE_SCALARS),
            **schema_kwargs,
        ),
        subscription_protocols=(SUBSCRIPTION_TRANSPORTS[transport][0],),
    )


def _subscription_mount(transport: str, *, policy: bool) -> str:
    """The mount streaming the subscription over ``transport``, policy on or opted out."""
    return f"/ep-subscription-{transport}{'' if policy else '-off'}/"


#: The four spellings Strawberry accepts for an extension entry. A class and a
#: fresh entry resolve to a new extension per operation; an instance and a
#: factory returning a singleton resolve to ONE object every operation shares,
#: which is what makes the masking question different for them.
ENTRY_SPELLINGS = (
    "class",
    "fresh-factory",
    "instance",
    "singleton-factory",
)


@strawberry.type
class _SharedEntryQuery:
    """A standalone surface with one failing field and one that nests an operation.

    Deliberately not fakeshop's ``Query``: these mounts are CACHED, because the
    shared spellings only mean anything when every request meets the same schema
    object, and a cached schema over reloaded fakeshop types would hold a
    previous test's registry.
    """

    @strawberry.field
    def fine(self) -> str:
        """Succeed, so a later request can prove the mount still answers normally."""
        return "fine"

    @strawberry.field
    def boom(self) -> str | None:
        """Raise a plain exception carrying the sensitive string."""
        raise ValueError(_SENSITIVE)

    @strawberry.field
    def nested_then_boom(self, info: strawberry.Info) -> str | None:
        """Run a whole inner operation through this schema, then fail.

        The inner operation is the second assignment onto a shared entry, made
        while the outer operation is still running. When the outer teardown
        masks by reading its own state, the inner call changes nothing; when it
        reads an attribute, the outer failure is the one that goes to the client
        unmasked.
        """
        inner = info.schema.execute_sync("{ fine }")
        assert inner.errors is None, inner.errors
        raise ValueError(_SENSITIVE)


class _SharedEntryCoordinator(SchemaExtension):
    """Hold one operation open between the parse hooks while another one runs.

    Parks in the parsing hook's setup half and changes nothing else - no policy,
    no execution context, no extension list, no result - so the overlap is a
    property of the schedule rather than of anything this wrote. Bounded by an
    event, never a sleep.
    """

    parked = threading.Event()
    released = threading.Event()
    armed = False

    @override
    def on_parse(self) -> Iterator[None]:
        """Park the failing document, once, while the overlap row is armed."""
        if _SharedEntryCoordinator.armed and "boom" in (self.execution_context.query or ""):
            _SharedEntryCoordinator.parked.set()
            _SharedEntryCoordinator.released.wait(timeout=10)
        yield


class _SharedEntryConsumer(SchemaExtension):
    """An ordinary consumer extension: present in the chain, enforcing nothing.

    It carries the factory spellings. A factory is opaque until it is called, so
    nothing it returns can be the schema's masker; what a factory spelling is
    still needed for is the object-lifetime axis - one extension per operation
    against one shared between all of them - and an unrelated extension puts
    exactly that axis under test without asking consumer code to enforce
    anything.
    """

    @override
    def on_operation(self) -> Iterator[None]:
        """Occupy the operation seam and change nothing about the result."""
        yield


@cache
def _shared_error_extension() -> DjangoErrorPolicyExtension:
    """Return the exact masker instance the schema absorbs as a direct entry."""
    return DjangoErrorPolicyExtension()


@cache
def _shared_consumer_extension() -> _SharedEntryConsumer:
    """The ONE consumer extension the singleton-factory spelling hands every operation."""
    return _SharedEntryConsumer()


def _fresh_consumer_extension() -> _SharedEntryConsumer:
    """A NEW consumer extension per operation, the other half of the lifetime axis."""
    return _SharedEntryConsumer()


def _shared_entry_entry(
    spelling: str,
) -> type[SchemaExtension] | Callable[[], SchemaExtension] | SchemaExtension:
    """The ``extensions=[...]`` entry that spells ``spelling``.

    Strawberry resolves an entry as ``ext if isinstance(ext, SchemaExtension)
    else ext()`` once per operation, so a class and a factory take the same
    branch and differ only in what the call returns. The fresh spelling is
    therefore a real callable rather than the class a second time: handing back
    the class would make that row the class row under another id, and the pair
    would be counted twice while only one of them was ever built.

    The class and instance spellings are the policy's own type, which
    ``DjangoSchema`` reads as a declaration and folds into the schema's own
    configuration; the factory spellings are an unrelated consumer extension.
    Either way the masker is the schema's own authority, built fresh per
    operation - so all four rows ask the same question about the same masker and
    differ only in what else the consumer put in the chain.
    """
    if spelling == "class":
        return DjangoErrorPolicyExtension
    if spelling == "fresh-factory":
        return _fresh_consumer_extension
    if spelling == "instance":
        return _shared_error_extension()
    return _shared_consumer_extension


@cache
def _shared_entry_schema(spelling: str) -> DjangoSchema:
    """One cached schema per entry spelling.

    Whatever the consumer spelled, the masker is the one the schema installs
    around the chain, so the row cannot be answered by a second masker arriving
    from somewhere else.
    """
    return DjangoSchema(
        query=_SharedEntryQuery,
        extensions=[_shared_entry_entry(spelling), _SharedEntryCoordinator],
    )


def _shared_entry_view(spelling: str) -> Callable[..., HttpResponseBase]:
    """Mount the synchronous package view over one entry spelling."""
    return schema_view(lambda: _shared_entry_schema(spelling))


def _shared_entry_async_view(
    spelling: str,
) -> Callable[..., Coroutine[object, object, HttpResponseBase]]:
    """Mount the asynchronous package view over one entry spelling."""
    return async_schema_view(lambda: _shared_entry_schema(spelling))


#: Where each entry spelling is mounted, per view color.
ENTRY_MOUNTS = {
    (spelling, color): f"/ep-entry-{spelling}-{color}/"
    for spelling in ENTRY_SPELLINGS
    for color in ("sync", "async")
}


#: Every shared-entry row, with the node id its spelling and color read as.
ENTRY_ROWS = list(ENTRY_MOUNTS)
ENTRY_IDS = [f"{spelling}-{color}" for spelling, color in ENTRY_ROWS]


urlpatterns = [
    path("", include("config.urls")),
    path("ep/", _probe_view()),
    # Mounted from ``ENTRY_MOUNTS`` rather than spelled out, so the mounts and the
    # parametrized rows cannot disagree about which spellings exist.
    *(
        path(
            mount.lstrip("/"),
            (_shared_entry_view if color == "sync" else _shared_entry_async_view)(spelling),
        )
        for (spelling, color), mount in ENTRY_MOUNTS.items()
    ),
    path("ep-async/", _probe_async_view()),
    path(
        "ep-declared-debug/",
        _probe_view(extensions=[DjangoErrorPolicyExtension(), _acknowledged_debug]),
    ),
    path("ep-plain/", DjangoGraphQLView.as_view(schema=_PLAIN_SCHEMA)),
    path("ep-plain-hook/", DjangoGraphQLView.as_view(schema=_PLAIN_HOOK_SCHEMA)),
    path("ep-off/", _probe_view(error_policy={"enabled": False})),
    path(COMPLETION_MOUNTS["sync"].lstrip("/"), schema_view(_completion_schema)),
    path(COMPLETION_MOUNTS["async"].lstrip("/"), async_schema_view(_completion_schema)),
    path(
        "ep-completion-off/",
        schema_view(lambda: _completion_schema(error_policy={"enabled": False})),
    ),
    path(
        "ep-completion-unvalidated/",
        schema_view(lambda: _completion_schema(extensions=[DisableValidation])),
    ),
    path(
        "ep-custom/",
        _probe_view(
            error_policy={"message": _CUSTOM_MESSAGE, "correlation_extension_key": _CUSTOM_KEY},
        ),
    ),
    path("ep-limits/", _probe_view(resource_policy={"max_document_tokens": _MAX_TOKENS})),
    path(
        "ep-factory/",
        _probe_view(extensions=[_error_policy_factory, _FactoryHookWitness]),
    ),
    path(HOOK_MOUNTS["sync"].lstrip("/"), _probe_view(extensions=[_HookFailure])),
    path(HOOK_MOUNTS["async"].lstrip("/"), _probe_async_view(extensions=[_HookFailure])),
    path(
        RESOLUTION_MOUNTS["sync"].lstrip("/"),
        _probe_view(extensions=[_failing_resolution_factory]),
    ),
    path(
        RESOLUTION_MOUNTS["async"].lstrip("/"),
        _probe_async_view(extensions=[_failing_resolution_factory]),
    ),
    path(
        RESOLUTION_STREAM_MOUNT.lstrip("/"),
        _probe_stream_view(extensions=[_failing_resolution_factory]),
    ),
    path(
        HOOK_OFF_MOUNTS["sync"].lstrip("/"),
        _probe_view(extensions=[_HookFailure], error_policy={"enabled": False}),
    ),
    path(
        HOOK_OFF_MOUNTS["async"].lstrip("/"),
        _probe_async_view(extensions=[_HookFailure], error_policy={"enabled": False}),
    ),
    path(STREAM_HOOK_MOUNT.lstrip("/"), _probe_stream_view(extensions=[_HookFailure])),
    *(
        path(
            _subscription_mount(transport, policy=policy).lstrip("/"),
            _subscription_view(transport)
            if policy
            else _subscription_view(transport, error_policy={"enabled": False}),
        )
        for transport in SUBSCRIPTION_TRANSPORTS
        for policy in (True, False)
    ),
    path(
        STREAM_HOOK_OFF_MOUNT.lstrip("/"),
        _probe_stream_view(extensions=[_HookFailure], error_policy={"enabled": False}),
    ),
]


def _post(
    mount: str,
    query: str,
    variables: Mapping[str, object] | None = None,
    *,
    client: Client | None = None,
) -> tuple[_MonkeyPatchedWSGIResponse, JSONObject]:
    """POST one GraphQL document to a mount and return ``(response, parsed envelope)``."""
    response = post_graphql(query, client=client, variables=variables, url=mount)
    assert response.status_code == 200, response.content
    return response, response_json(response)


def _masked_error(
    payload: JSONObject,
    *,
    key: str = DEFAULT_ERROR_POLICY.correlation_extension_key,
) -> JSONObject:
    """Return the single error after checking the default mask and correlation ID.

    The helper checks the default message and the sole extension key. The
    multiple-error and custom-message cases assert those shapes separately.
    """
    assert len(json_list(payload, "errors")) == 1, payload
    error = json_object(payload, "errors", 0)
    assert error["message"] == DEFAULT_ERROR_POLICY.message, error
    correlation_id = json_str(error, "extensions", key)
    assert _CORRELATION_ID.fullmatch(correlation_id), correlation_id
    assert set(json_object(error, "extensions")) == {key}, error
    return error


_AsyncResponse: TypeAlias = "Response[_MonkeyPatchedASGIResponse]"


def _await_response(coroutine: Awaitable[_AsyncResponse]) -> _AsyncResponse:
    """Run one ``AsyncTestClient.query`` coroutine to completion on a fresh event loop."""
    return asyncio.run(_resolve(coroutine))


async def _resolve(coroutine: Awaitable[_AsyncResponse]) -> _AsyncResponse:
    return await coroutine


# ---------------------------------------------------------------------------
# Masked: a plain exception that escaped a resolver
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_an_unexpected_exception_reaches_the_client_as_the_policy_message_only() -> None:
    """The masking contract, stated once over a real response body.

    Three claims, and the third is the one that matters: the client reads exactly
    the policy message, it can quote a correlation id back to an operator, and the
    exception's own text is absent from the WHOLE body - not merely from the
    message field, where a naive implementation would leave it duplicated under
    ``extensions`` or in a nested ``originalError``.
    """
    response, payload = _post("/ep/", "{ boom fine }")
    _masked_error(payload)
    assert payload["data"] == {"boom": None, "fine": "fine"}
    body = response.content.decode()
    assert _SENSITIVE not in body, body
    assert "tenant-42" not in body, body
    assert "ValueError" not in body, body


@pytest.mark.django_db
@pytest.mark.parametrize(
    (
        "document",
        "field",
        "sensitive",
        "raised",
        "raised_text",
    ),
    [
        pytest.param(
            "{ boomNonNull }",
            "boomNonNull",
            _SENSITIVE,
            TypeError,
            "Cannot return null for non-nullable field ProbeQuery.boomNonNull.",
            id="non-null-completion",
        ),
        pytest.param(
            "{ boomItems }",
            "boomItems",
            _SENSITIVE_OTHER,
            RuntimeError,
            _SENSITIVE_OTHER,
            id="list-completion",
        ),
    ],
)
def test_an_exception_surfaced_through_value_completion_is_masked_too(
    document: str,
    field: str,
    sensitive: str,
    raised: type[Exception],
    raised_text: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """graphql-core raises from two phases, and both are masked (spec-048 Decision 8).

    A resolver exception does not always reach the client from the resolve phase:
    a NON-NULL field propagates its failure while COMPLETING the resolved value,
    and a list field fails while completing its items. Both arrive
    ``located_error``-wrapped with the original exception attached, so the
    structural classifier covers them - but a masked surface with a hole shaped
    like the completion phase would look identical on every other row in this
    file, which is why these two are their own.
    """
    caplog.set_level(logging.ERROR, logger=_PACKAGE_LOGGER)
    response, payload = _post("/ep/", document)
    error = _masked_error(payload)
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": DEFAULT_ERROR_POLICY.message,
                "locations": [{"line": 1, "column": 3}],
                "path": [field],
                "extensions": error["extensions"],
            },
        ],
    }, payload
    assert sensitive not in response.content.decode()
    records = [
        record
        for record in caplog.records
        if record.name == _PACKAGE_LOGGER and record.levelno == logging.ERROR
    ]
    assert len(records) == 1, caplog.records
    original = records[0].exc_info
    assert original is not None
    assert original[2] is not None
    assert type(original[1]) is raised, original
    assert str(original[1]) == raised_text, original


def _completion_payload(
    color: str,
    query: str,
    variables: dict[str, object] | None = None,
) -> JSONObject:
    """Answer ``query`` over the completion-refusal mount of one view color."""
    if color == "sync":
        return _post(COMPLETION_MOUNTS["sync"], query, variables)[1]
    response = _await_response(
        AsyncTestClient().query(
            query,
            variables=variables,
            assert_no_errors=False,
            url=COMPLETION_MOUNTS["async"],
        ),
    )
    return response_json(response.response)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("rows", [1, 3])
@pytest.mark.parametrize("mount", ["/graphql/", "/ep/", "/ep-async/"])
def test_a_stored_choice_the_schema_no_longer_declares_is_masked(
    mount: str,
    rows: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An old row's undeclared choice reaches the log, and the client only its position.

    ``/graphql/`` plans the list with the optimizer and the probe mounts run without
    it, so the row is read both ways. The client's ``path`` names the row and the
    field; the stored value is in the log record alone, on the ``GraphQLError``
    graphql-core raised.
    """
    shelf = library_models.Shelf.objects.create(
        branch=library_models.Branch.objects.create(name="Stale"),
        code="S-1",
    )
    for index in range(rows):
        _ = library_models.Book.objects.create(title=f"Book {index}", shelf=shelf)
    stale = library_models.Book.objects.get(title=f"Book {rows - 1}")
    library_models.Book.objects.filter(pk=stale.pk).update(circulation_status="legacy-internal")
    caplog.set_level(logging.ERROR, logger=_PACKAGE_LOGGER)

    query = "{ allLibraryBooks(orderBy: [{ title: ASC }]) { title circulationStatus } }"
    if mount == "/ep-async/":
        response = _await_response(
            AsyncTestClient().query(query, assert_no_errors=False, url=mount),
        )
        payload = response_json(response.response)
    else:
        payload = _post(mount, query)[1]

    error = _masked_error(payload)
    assert error["path"] == ["allLibraryBooks", rows - 1, "circulationStatus"], payload
    assert "legacy-internal" not in json.dumps(payload), payload
    [record] = _package_error_records(caplog)
    assert json_str(error, "extensions", "correlationId") in record.getMessage()
    assert record.exc_info is not None
    logged = record.exc_info[1]
    assert isinstance(logged, GraphQLError)
    assert logged.message.endswith("cannot represent value: 'legacy-internal'"), logged


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("mount", ["/ep/", "/ep-async/"])
def test_a_stale_choice_in_a_mutation_payload_is_masked_and_the_write_rolled_back(
    mount: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A payload completed inside a generated mutation's window is classified alike."""
    shelf = library_models.Shelf.objects.create(
        branch=library_models.Branch.objects.create(name="Stale"),
        code="S-1",
    )
    _ = library_models.Book.objects.create(title="Old", shelf=shelf)
    library_models.Book.objects.update(circulation_status="legacy-internal")
    caplog.set_level(logging.ERROR, logger=_PACKAGE_LOGGER)

    query = (
        "mutation($id: ID!, $d: ShelfConditionPartialInput!) { updateShelfCondition(id: $id, "
        "data: $d) { result { books { circulationStatus } } errors { field } } }"
    )
    variables: dict[str, object] = {"id": str(shelf.pk), "d": {"condition": "worn"}}
    if mount == "/ep-async/":
        response = _await_response(
            AsyncTestClient().query(
                query,
                variables=variables,
                assert_no_errors=False,
                url=mount,
            ),
        )
        payload = response_json(response.response)
    else:
        payload = _post(mount, query, variables)[1]

    error = _masked_error(payload)
    assert error["path"] == [
        "updateShelfCondition",
        "result",
        "books",
        0,
        "circulationStatus",
    ], payload
    assert "legacy-internal" not in json.dumps(payload), payload
    assert len(_package_error_records(caplog)) == 1
    shelf.refresh_from_db()
    assert shelf.condition == "", shelf.condition


#: Each completion refusal graphql-core raises itself: the document, the path the client
#: keeps, and the text the log holds.
ENGINE_REFUSALS = [
    pytest.param(
        "{ textAsInt }",
        ["textAsInt"],
        f"Int cannot represent non-integer value: '{_SENSITIVE}'",
        id="int-text",
    ),
    pytest.param(
        "{ bigInt }",
        ["bigInt"],
        "Int cannot represent non 32-bit signed integer value: 9999999999",
        id="int-too-large",
    ),
    pytest.param(
        "{ textAsFloat }",
        ["textAsFloat"],
        f"Float cannot represent non numeric value: '{_SENSITIVE}'",
        id="float-text",
    ),
    pytest.param(
        "{ notANumber }",
        ["notANumber"],
        "Float cannot represent non numeric value: nan",
        id="float-nan",
    ),
    pytest.param(
        "{ textAsBoolean }",
        ["textAsBoolean"],
        f"Boolean cannot represent a non boolean value: '{_SENSITIVE}'",
        id="boolean-text",
    ),
    pytest.param(
        "{ mappingAsString }",
        ["mappingAsString"],
        f"String cannot represent value: {{'secret': '{_SENSITIVE}'}}",
        id="string-mapping",
    ),
    pytest.param(
        "{ mappingAsId }",
        ["mappingAsId"],
        f"ID cannot represent value: {{'secret': '{_SENSITIVE}'}}",
        id="id-mapping",
    ),
    pytest.param(
        "{ textAsList }",
        ["textAsList"],
        "Expected Iterable, but did not find one for field 'Completionquery.textAsList'.",
        id="list",
    ),
    pytest.param(
        "{ matrix }",
        ["matrix", 1, 1],
        f"Int cannot represent non-integer value: '{_SENSITIVE}'",
        id="nested-list-item",
    ),
    pytest.param(
        "{ holder { fine count } }",
        ["holder", "count"],
        f"Int cannot represent non-integer value: '{_SENSITIVE}'",
        id="nested-field",
    ),
    pytest.param(
        "{ textAsSquare { name } }",
        ["textAsSquare"],
        f"Expected value of type 'Square' but got: '{_SENSITIVE}'.",
        id="object",
    ),
    pytest.param(
        "{ textAsShape { name } }",
        ["textAsShape"],
        "Abstract type 'Shape' must resolve to an Object type at runtime",
        id="interface",
    ),
    pytest.param(
        "{ coercedByEngine }",
        ["coercedByEngine"],
        f"Int cannot represent non-integer value: '{_SENSITIVE}'",
        id="scalar-calling-graphql-core",
    ),
]


@pytest.mark.parametrize("color", list(COMPLETION_MOUNTS))
@pytest.mark.parametrize(("query", "path", "logged_text"), ENGINE_REFUSALS)
def test_graphql_cores_refusal_of_a_resolved_value_is_masked(
    color: str,
    query: str,
    path: list[str | int],
    logged_text: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """graphql-core's own completion ``GraphQLError`` was written for nobody, so it is masked.

    It quotes the resolved value, and only the log may hold that
    (``django_strawberry_framework/extensions/error_policy.py::_is_engine_refusal``).
    """
    caplog.set_level(logging.ERROR, logger=_PACKAGE_LOGGER)
    payload = _completion_payload(color, query)
    assert _masked_error(payload)["path"] == path, payload
    assert _SENSITIVE not in json.dumps(payload), payload
    [record] = _package_error_records(caplog)
    assert record.exc_info is not None
    assert isinstance(record.exc_info[1], GraphQLError)
    assert record.exc_info[1].message.startswith(logged_text), record.exc_info


@pytest.mark.parametrize(
    ("query", "field"),
    [("{ laterInt }", "laterInt"), ("{ asyncChecked { name } }", "asyncChecked")],
)
def test_a_value_refused_after_an_await_is_masked_too(
    query: str,
    field: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An async resolver's value, and one an awaited type check turns away, are masked alike."""
    caplog.set_level(logging.ERROR, logger=_PACKAGE_LOGGER)
    payload = _completion_payload("async", query)
    assert _masked_error(payload)["path"] == [field]
    assert _SENSITIVE not in json.dumps(payload), payload
    assert len(_package_error_records(caplog)) == 1


@pytest.mark.parametrize("color", list(COMPLETION_MOUNTS))
@pytest.mark.parametrize(
    (
        "query",
        "variables",
        "message",
        "path",
    ),
    [
        pytest.param("{ returnedRefusal }", None, None, ["returnedRefusal"], id="returned"),
        pytest.param("{ refusedItem }", None, None, ["refusedItem", 1], id="list-item"),
        pytest.param("{ refusingItems }", None, None, ["refusingItems"], id="iteration"),
        pytest.param("{ refusingScalar }", None, None, ["refusingScalar"], id="scalar-serialize"),
        pytest.param("{ refusingText }", None, None, ["refusingText"], id="text"),
        pytest.param(
            "{ refusedObject { fine } }",
            None,
            None,
            ["refusedObject"],
            id="object-field",
        ),
        pytest.param(
            "{ holder { deliberate } }",
            None,
            None,
            ["holder", "deliberate"],
            id="nested-field",
        ),
        pytest.param(
            "query ($n: Int = 1) { takesCount(count: $n) }",
            {"n": None},
            "Argument 'count' ",
            ["takesCount"],
            id="argument",
        ),
        pytest.param(
            "query ($b: Boolean = true) { holder { fine @include(if: $b) } }",
            {"b": None},
            "Argument 'if' ",
            ["holder"],
            id="directive-argument",
        ),
    ],
)
def test_a_deliberate_error_met_while_completing_keeps_its_message(
    color: str,
    query: str,
    variables: dict[str, object] | None,
    message: str | None,
    path: list[str | int],
) -> None:
    """Completion meets other ``GraphQLError``s, and each stays readable.

    The resolver, its values and its scalar speak for the consumer, and a refused
    argument describes the client's own document.
    """
    payload = _completion_payload(color, query, variables)
    [error] = json_list(payload, "errors")
    assert json_str(error, "message").startswith(message or _SCALAR_REFUSAL), payload
    assert json_at(error, "path") == path, payload
    assert "correlationId" not in json.dumps(payload), payload


@pytest.mark.parametrize("color", list(COMPLETION_MOUNTS))
@pytest.mark.parametrize("field", ["rewordedByResolver", "rewordedByScalar"])
def test_an_authors_words_over_a_graphql_core_refusal_keep_their_message(
    color: str,
    field: str,
) -> None:
    """A message built over graphql-core's refusal is the author's, and the bare refusal is not.

    Both carry the traceback of the refusal, so only the first may reach the client as worded.
    """
    payload = _completion_payload(color, f"{{ {field} coercedByResolver }}")
    messages = {
        json_str(error, "path", 0): json_str(error, "message")
        for error in json_list(payload, "errors")
    }
    assert messages == {
        field: _SCALAR_REFUSAL,
        "coercedByResolver": DEFAULT_ERROR_POLICY.message,
    }, payload
    assert _SENSITIVE not in json.dumps(payload), payload


@pytest.mark.parametrize("color", list(COMPLETION_MOUNTS))
@pytest.mark.parametrize(
    ("kind", "quoted"),
    [
        pytest.param("leaf", _SENSITIVE, id="leaf"),
        pytest.param("leafPassedOn", _SENSITIVE, id="leaf-passed-on"),
        pytest.param("leafPassedOnTwice", _SENSITIVE, id="leaf-passed-on-twice"),
        pytest.param("fieldPassedOn", _SENSITIVE, id="field-passed-on"),
        pytest.param(
            "nullPassedOn",
            "Cannot return null for non-nullable field",
            id="null-passed-on",
        ),
    ],
)
def test_a_nested_operations_refused_variable_is_masked(
    color: str,
    kind: str,
    quoted: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A resolver, not the client's document, gives a nested operation its value.

    graphql-core reports the refusal of a leaf, and that of a scalar passing on the error of
    an operation nested deeper: its refused variable, passed on once or twice, its refused
    field or its null field.
    """
    caplog.set_level(logging.ERROR, logger=_PACKAGE_LOGGER)
    payload = _completion_payload(color, f'{{ passesOn(kind: "{kind}") }}')
    assert _masked_error(payload)["path"] == ["passesOn"], payload
    assert _SENSITIVE not in json.dumps(payload), payload
    [record] = _package_error_records(caplog)
    assert record.exc_info is not None
    assert isinstance(record.exc_info[1], GraphQLError)
    assert record.exc_info[1].message.startswith("Variable '$v' has invalid value: ")
    assert quoted in record.exc_info[1].message


@pytest.mark.parametrize("color", list(COMPLETION_MOUNTS))
@pytest.mark.parametrize(
    ("selection", "message"),
    [
        pytest.param(
            'passesOn(kind: "scalar")',
            f"Variable '$v' has invalid value: {_SCALAR_REFUSAL}",
            id="by-scalar",
        ),
        pytest.param(
            'passesOn(kind: "reworded")',
            f"Variable '$v' has invalid value: {_SCALAR_REFUSAL}",
            id="by-scalar-over-a-refusal",
        ),
        pytest.param(
            'rewordsNested(kind: "leaf")',
            _SCALAR_REFUSAL,
            id="by-resolver-over-a-variable",
        ),
        pytest.param(
            'rewordsNested(kind: "null", copiesNodes: true)',
            _SCALAR_REFUSAL,
            id="by-resolver-over-an-exception",
        ),
    ],
)
def test_an_authors_words_about_a_nested_refusal_keep_their_message(
    color: str,
    selection: str,
    message: str,
) -> None:
    """A scalar's own refusal, or a message a resolver builds, was written for the client."""
    payload = _completion_payload(color, f"{{ {selection} }}")
    [error] = json_list(payload, "errors")
    assert json_str(error, "message") == message, payload
    assert _SENSITIVE not in json.dumps(payload), payload


@pytest.mark.parametrize("color", list(COMPLETION_MOUNTS))
def test_an_authors_error_pointing_at_the_refused_variable_is_masked(color: str) -> None:
    """An error with the ``nodes`` of graphql-core's report has the shape of the report."""
    payload = _completion_payload(color, '{ rewordsNested(kind: "leaf", copiesNodes: true) }')
    assert _masked_error(payload)["path"] == ["rewordsNested"], payload
    assert _SENSITIVE not in json.dumps(payload), payload


@pytest.mark.parametrize("color", list(COMPLETION_MOUNTS))
@pytest.mark.parametrize(
    ("query", "variables", "quoted"),
    [
        pytest.param(
            "query ($n: Int!) { takesCount(count: $n) }",
            {"n": "three"},
            "'three'",
            id="variable",
        ),
        pytest.param('{ takesCount(count: "three") }', None, '"three"', id="literal"),
    ],
)
def test_the_clients_own_refused_value_keeps_its_message(
    color: str,
    query: str,
    variables: dict[str, object] | None,
    quoted: str,
) -> None:
    """graphql-core quotes the value to the client that sent it."""
    payload = _completion_payload(color, query, variables)
    [error] = json_list(payload, "errors")
    assert json_str(error, "message").endswith(
        f"Int cannot represent non-integer value: {quoted}",
    ), payload


def test_an_argument_refused_while_executing_keeps_its_message() -> None:
    """With validation disabled, a scalar refuses the client's own literal during execution."""
    _, payload = _post("/ep-completion-unvalidated/", '{ takesCount(count: "three") }')
    [error] = json_list(payload, "errors")
    assert json_at(error, "path") == ["takesCount"], payload
    assert json_str(error, "message").endswith(
        'Int cannot represent non-integer value: "three"',
    ), payload


@pytest.mark.parametrize("pass_through", ["debug", "opt-out"])
def test_a_pass_through_policy_keeps_graphql_cores_refusal_as_worded(pass_through: str) -> None:
    """Under ``DEBUG`` or the opt-out the client reads graphql-core's own message."""
    if pass_through == "debug":
        with _override_settings(**_DEBUG_PASS_THROUGH):
            _, payload = _post(COMPLETION_MOUNTS["sync"], "{ textAsInt }")
    else:
        _, payload = _post("/ep-completion-off/", "{ textAsInt }")
    assert payload == {
        "data": None,
        "errors": [
            {
                "message": f"Int cannot represent non-integer value: '{_SENSITIVE}'",
                "locations": [{"line": 1, "column": 3}],
                "path": ["textAsInt"],
            },
        ],
    }, payload


@pytest.mark.django_db
def test_the_masked_error_retains_the_path_of_the_field_that_failed() -> None:
    """Masking removes the message, never the attribution (spec-048 Decision 9).

    The client wrote the query, so ``path`` discloses nothing - and without it
    every partial failure becomes unattributable and client-side error-to-field
    mapping breaks. Read on a response where a sibling field SUCCEEDED, so the
    path is load-bearing rather than trivially the only field present.
    """
    _, payload = _post("/ep/", "{ fine boom }")
    assert _masked_error(payload)["path"] == ["boom"]
    assert json_at(payload, "data", "fine") == "fine"


@pytest.mark.django_db
def test_the_correlation_id_reaches_the_server_log_with_the_original_exception(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The id the client holds resolves to the original exception, or masking is just deletion.

    Pinned on the exact log destination the spec fixes: the package logger
    ``django_strawberry_framework``, at ``ERROR``, with the id in the MESSAGE TEXT
    (so a plain-text logging stack resolves a support call with one ``grep``) and
    ``exc_info`` carrying the original exception and its traceback.
    """
    caplog.set_level(logging.ERROR, logger=_PACKAGE_LOGGER)
    _, payload = _post("/ep/", "{ boom }")
    correlation_id = json_str(_masked_error(payload), "extensions", "correlationId")

    records = [
        record
        for record in caplog.records
        if record.name == _PACKAGE_LOGGER and record.levelno == logging.ERROR
    ]
    assert len(records) == 1, caplog.records
    record = records[0]
    assert correlation_id in record.getMessage()
    assert record.exc_info is not None
    assert isinstance(record.exc_info[1], ValueError)
    assert str(record.exc_info[1]) == _SENSITIVE
    assert record.exc_info[2] is not None  # the traceback the operator needs


@pytest.mark.django_db
def test_a_factory_resolving_to_the_masker_runs_as_an_ordinary_entry() -> None:
    """A factory's masker runs beside the schema's own, and the response is masked once."""
    _FactoryHookWitness.ran.clear()
    _, payload = _post("/ep-factory/", "{ boom }")
    _masked_error(payload)
    assert "execute" in _FactoryHookWitness.ran


@pytest.mark.django_db
def test_a_declared_policy_beside_a_debug_factory_preserves_debug_exception_capture() -> None:
    """A directly listed masking extension is a declaration, so debug still reads the original.

    The entry is folded into the schema's own configuration and never joins the
    chain, so exactly one masker - the schema's, first in the chain and therefore
    last to tear down - rewrites the error: the client reads one masked entry
    with one correlation id, while the neighbouring debug factory, torn down
    before it, captured the exception that was masked.
    """
    _, payload = _post("/ep-declared-debug/", "{ boom }")
    _masked_error(payload)
    exceptions = json_list(payload, "extensions", "debug", "exceptions")
    assert len(exceptions) == 1, exceptions
    assert json_str(exceptions, 0, "message") == _SENSITIVE


def test_a_plain_schema_with_the_extension_installed_by_hand_falls_back_to_the_default() -> None:
    """A hand-wired ``strawberry.Schema`` has no policy to read and still masks.

    The fallback is the MASKING one on purpose: an extension whose whole job is to
    mask must not quietly become a no-op because it could not find its
    configuration, and a supported standalone use must not raise either.
    """
    assert _debug_setting() is False
    response, payload = _post("/ep-plain/", "{ boom }")
    error = _masked_error(payload)
    assert error["path"] == ["boom"]
    assert _SENSITIVE not in response.content.decode()


def test_a_plain_schema_masks_graphql_cores_refusal_of_a_value() -> None:
    """The classifier is the extension's own, so a hand-wired plain schema has it too."""
    _, payload = _post("/ep-plain/", "{ textAsInt }")
    assert _masked_error(payload)["path"] == ["textAsInt"], payload
    assert _SENSITIVE not in json.dumps(payload), payload


@pytest.mark.django_db
def test_a_plain_schema_leaves_a_hook_failure_unmasked() -> None:
    """The hook seam lives on ``DjangoSchema``, so a hand-wired plain schema has none.

    A hook exception is thrown into every enclosing teardown and converted into a
    result only after all of them have unwound, so the exported extension never
    holds that result; ``DjangoSchema`` masks it at its own return
    (``schema.py::DjangoSchema._masked_return``). A plain ``strawberry.Schema``
    carrying the extension by hand has no such return, so the identical hook
    failure reaches the client with its own message and no correlation id - the
    must-not beside ``test_an_exception_from_a_consumer_hook_is_masked_like_a_resolver_exception``.
    """
    assert _debug_setting() is False
    with _failing_hook("operation-teardown"):
        _, payload = _post("/ep-plain-hook/", "{ fine }")
    errors = [json_object(error) for error in json_list(payload, "errors")]
    assert [error["message"] for error in errors] == [_SENSITIVE], payload
    assert all("extensions" not in error for error in errors), payload


@pytest.mark.django_db
def test_two_unexpected_errors_in_one_response_carry_two_different_ids(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One FRESH id PER MASKED ERROR, not one per operation.

    A response reporting two unrelated failures is exactly when a shared id would
    be ambiguous: the user quotes one id and the operator cannot tell which of the
    two exceptions they hit. Both ids must also appear in the log, one record each.
    """
    caplog.set_level(logging.ERROR, logger=_PACKAGE_LOGGER)
    _, payload = _post("/ep/", "{ boom boomOther }")

    assert len(json_list(payload, "errors")) == 2, payload
    ids = [
        json_str(error, "extensions", "correlationId") for error in json_list(payload, "errors")
    ]
    assert all(_CORRELATION_ID.fullmatch(value) for value in ids), ids
    assert ids[0] != ids[1]
    assert {json_at(error, "message") for error in json_list(payload, "errors")} == {
        DEFAULT_ERROR_POLICY.message,
    }

    logged = [record.getMessage() for record in caplog.records if record.name == _PACKAGE_LOGGER]
    assert [sum(value in message for message in logged) for value in ids] == [1, 1], logged


# ---------------------------------------------------------------------------
# Untouched: no originating exception (parse / validation)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_a_parse_error_keeps_its_own_message_and_carries_no_correlation_id() -> None:
    """``original_error is None``, so nothing was masked - and nothing should be.

    A syntax error describes the client's own document. Masking it would tell a
    developer "an unexpected error occurred" about their own typo.
    """
    _, payload = _post("/ep/", "{ boom")
    error = json_object(payload, "errors", 0)
    assert "Syntax Error" in json_str(error, "message"), error
    assert "correlationId" not in json_object(error.get("extensions") or {})


@pytest.mark.django_db
def test_a_validation_error_keeps_its_own_message_and_carries_no_correlation_id() -> None:
    """The validation half of the ``original_error is None`` column.

    An unknown field is named back to the client verbatim; the schema is public,
    so the name discloses nothing the client could not introspect.
    """
    _, payload = _post("/ep/", "{ noSuchFieldAnywhere }")
    assert payload["data"] is None, payload
    error = json_object(payload, "errors", 0)
    assert "Cannot query field 'noSuchFieldAnywhere'" in json_str(error, "message"), error
    assert (error.get("extensions") or {}) == {}, error


@pytest.mark.django_db
def test_an_async_validation_error_keeps_its_own_message_and_carries_no_correlation_id() -> None:
    """The async validation half of the ``original_error is None`` column."""
    async_response = _await_response(
        AsyncTestClient().query(
            "{ noSuchFieldAnywhere }",
            assert_no_errors=False,
            url="/ep-async/",
        ),
    )
    payload = response_json(async_response.response)
    assert payload["data"] is None, payload
    assert len(json_list(payload, "errors")) == 1, payload
    error = json_object(payload, "errors", 0)
    assert "Cannot query field 'noSuchFieldAnywhere'" in json_str(error, "message"), error
    assert (error.get("extensions") or {}) == {}, error


# ---------------------------------------------------------------------------
# Untouched: a deliberate ``GraphQLError``
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_an_audited_globalid_rejection_keeps_its_message_and_its_code() -> None:
    """The ``GLOBALID_INVALID`` boundary survives the policy intact.

    The regression this row exists to catch is the one Strawberry's own
    ``MaskErrors`` would cause: a coded, audited, client-facing rejection becoming
    indistinguishable from a crash. Both halves are asserted - the message a client
    reads and the ``extensions.code`` a client branches on.
    """
    _, payload = _post(
        "/ep/",
        '{ allLibraryGenres(filter: { id: { exact: "not-a-valid-base64!!!" } }) { name } }',
    )
    error = json_object(payload, "errors", 0)
    assert json_at(error, "extensions", "code") == "GLOBALID_INVALID", error
    assert "Invalid GlobalID" in json_str(error, "message"), error
    assert "correlationId" not in json_object(error, "extensions")


@pytest.mark.django_db
def test_an_audited_resource_limit_rejection_keeps_its_message_and_its_code() -> None:
    """A ``RESOURCE_LIMIT_EXCEEDED`` refusal survives the policy intact.

    ``ResourceLimitExceeded`` multiple-inherits ``GraphQLError``, so the structural
    classifier sees a deliberate client-facing error with no allowlist entry
    required - the property the rule exists for. Mounted on its own narrowed
    ``max_document_tokens`` so the refusal is unambiguous.
    """
    _, payload = _post("/ep-limits/", "{ fine deliberate boomOther }")
    error = json_object(payload, "errors", 0)
    assert json_at(error, "extensions", "code") == RESOURCE_LIMIT_ERROR_CODE, error
    assert str(_MAX_TOKENS) in json_str(error, "message"), error
    assert "correlationId" not in json_object(error, "extensions")


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("query", "variables"),
    [
        ('{ takesPlain(value: "x") }', None),
        ("query ($v: PlainlyRefused) { takesPlain(value: $v) }", {"v": "x"}),
        ("query ($v: [PlainlyRefused!]) { takesPlain(values: $v) }", {"v": ["x"]}),
        ("query ($v: PlainlyRefusedInput) { takesPlain(nested: $v) }", {"v": {"value": "x"}}),
        ("query ($v: String) { takesPlain(filled: {text: $v}) }", {"v": "x"}),
        ("query ($v: String) { takesPlain(filledList: [{text: $v}]) }", {"v": "x"}),
    ],
    ids=[
        "literal",
        "variable",
        "variable-list-item",
        "variable-input-field",
        "literal-holding-a-variable",
        "list-of-literals-holding-a-variable",
    ],
)
def test_a_plain_scalar_refusal_is_masked_on_every_input_route(
    caplog: pytest.LogCaptureFixture,
    query: str,
    variables: Mapping[str, object] | None,
) -> None:
    """A scalar's plain exception is masked and logged whichever way its value arrived.

    graphql-core quotes the exception in a message of its own. For a variable, and for a
    literal refused while its field executes, a second ``GraphQLError`` nobody raised
    deliberately stands around that one.
    """
    caplog.set_level(logging.ERROR, logger=_PACKAGE_LOGGER)
    response, payload = _post("/ep/", query, variables)
    correlation_id = json_str(_masked_error(payload), "extensions", "correlationId")
    assert _SENSITIVE not in response.content.decode()

    [record] = [record for record in caplog.records if record.name == _PACKAGE_LOGGER]
    assert correlation_id in record.getMessage()
    assert record.exc_info is not None
    assert isinstance(record.exc_info[1], ValueError)
    assert str(record.exc_info[1]) == _SENSITIVE


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("query", "variables", "message"),
    [
        ('{ takesDeliberate(value: "x") }', None, _SCALAR_REFUSAL),
        (
            "query ($v: DeliberatelyRefused!) { takesDeliberate(value: $v) }",
            {"v": "x"},
            f"Variable '$v' has invalid value: {_SCALAR_REFUSAL}",
        ),
    ],
    ids=["literal", "variable"],
)
def test_a_deliberate_scalar_refusal_keeps_its_message_on_both_routes(
    query: str,
    variables: Mapping[str, object] | None,
    message: str,
) -> None:
    """A scalar that raises ``GraphQLError`` speaks to the client by literal and by variable."""
    _, payload = _post("/ep/", query, variables)
    [error] = json_list(payload, "errors")
    assert json_at(error, "message") == message
    assert "correlationId" not in json.dumps(payload)


@pytest.mark.django_db
def test_a_scalar_refusing_an_argument_through_graphql_core_keeps_the_refusal() -> None:
    """graphql-core's words about the client's own value travel, whoever asked for them."""
    query = "query ($v: String) { takesCoerced(value: {text: $v}) }"
    _, payload = _post("/ep/", query, {"v": "x"})
    [error] = json_list(payload, "errors")
    assert json_at(error, "message") == (
        "Argument 'value' has invalid value: Int cannot represent non-integer value: 'x'"
    )
    assert "correlationId" not in json.dumps(payload)


@pytest.mark.django_db
def test_a_resolver_graphql_error_wrapping_a_plain_exception_keeps_its_message() -> None:
    """The author of the wrapper chose its message, so the classifier stops at it."""
    response, payload = _post("/ep/", "{ wrapped }")
    assert json_at(payload, "errors", 0, "message") == "The author chose this message."
    assert "correlationId" not in response.content.decode()


@pytest.mark.django_db
def test_a_consumer_raised_graphql_error_keeps_its_own_message() -> None:
    """Consumer code is trusted: a ``GraphQLError`` IS the statement "this is for the client".

    The classifier is not a heuristic about this package's internals, so a
    resolver a consumer wrote gets the same treatment as a framework rejection
    site, with no registration step.
    """
    _, payload = _post("/ep/", "{ deliberate }")
    error = json_object(payload, "errors", 0)
    assert error["message"] == "This message was written for the client."
    assert json_at(error, "extensions", "code") == "CONSUMER_REJECTION"
    assert "correlationId" not in json_object(error, "extensions")


@pytest.mark.django_db(transaction=True)
def test_a_permission_denial_keeps_its_not_authorized_message() -> None:
    """The mutation pipeline's denial is a ``GraphQLError``, so it reaches the client verbatim.

    Masking this one would be a real UX regression rather than a security gain:
    the client cannot distinguish "you may not do this" from "the server broke",
    and would retry. Driven over the SHIPPED ``/graphql/`` mount, so it is the
    deployed schema's auto-installed policy under test, not a probe's.
    """
    create_users(1)
    seed_data(1)
    category = product_models.Category.objects.earliest("pk")
    _, payload = _post(
        "/graphql/",
        "mutation($d: ItemInput!) { createItem(data: $d) { node { name } errors { field } } }",
        variables={
            "d": {
                "name": "DeniedWidget",
                "categoryId": str(
                    relay.GlobalID(type_name="products.category", node_id=str(category.pk)),
                ),
            },
        },
    )
    assert payload["data"] is None
    assert "Not authorized to" in json_str(payload, "errors", 0, "message"), payload
    assert not product_models.Item.objects.filter(name="DeniedWidget").exists()


@pytest.mark.django_db(transaction=True)
def test_a_field_error_envelope_is_untouched_because_it_is_data_not_an_error() -> None:
    """A validation envelope needs no carve-out - the policy never sees it.

    A form / serializer validation failure is returned in ``data`` as a structured
    payload rather than raised, so it is outside the classifier by construction.
    Asserted rather than assumed, because "the policy ate my validation messages"
    is the failure a future reader would suspect first.
    """
    create_users(1)
    seed_data(1)
    category = product_models.Category.objects.earliest("pk")
    product_models.Category.objects.filter(pk=category.pk).update(is_private=False)
    existing = product_models.Item.objects.order_by("pk")[0]
    product_models.Item.objects.filter(pk=existing.pk).update(
        name="EnvelopeDup",
        category=category,
    )
    existing.refresh_from_db()
    user = User.objects.get(username="view_item_1")
    user.user_permissions.add(
        Permission.objects.get(codename="add_item", content_type__app_label="products"),
    )
    client = Client()
    client.force_login(User.objects.get(username=user.username))
    _, payload = _post(
        "/graphql/",
        "mutation($d: ItemInput!) { createItem(data: $d) { node { name } errors { field messages } } }",
        variables={
            "d": {
                "name": existing.name,
                "categoryId": global_id_for(products_schema.CategoryType, category.pk),
            },
        },
        client=client,
    )
    assert "errors" not in payload, payload
    envelope = json_object(payload, "data", "createItem")
    assert envelope == {
        "node": None,
        "errors": [
            {"field": "__all__", "messages": ["Item with this Category and Name already exists."]},
        ],
    }
    assert product_models.Item.objects.filter(category=category, name=existing.name).count() == 1


# ---------------------------------------------------------------------------
# Transport parity and the two ways out
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_sync_and_async_transports_produce_the_same_masked_entry() -> None:
    """One synchronous teardown serves both execution colors (spec-048 Decision 11).

    Both mounts are compared entry-for-entry with only the correlation id removed:
    a per-transport difference in message, path, or extension key would mean a
    client had to know its transport to read an error.
    """
    _, sync_payload = _post("/ep/", "{ boom fine }")
    sync_error = _masked_error(sync_payload)

    async_response = _await_response(
        AsyncTestClient().query(
            "{ boom fine }",
            assert_no_errors=False,
            url="/ep-async/",
        ),
    )
    async_payload = response_json(async_response.response)
    async_error = _masked_error(async_payload)

    assert async_payload["data"] == sync_payload["data"]
    assert json_at(sync_error, "extensions", "correlationId") != json_at(
        async_error,
        "extensions",
        "correlationId",
    )
    json_object(sync_error, "extensions").pop("correlationId")
    json_object(async_error, "extensions").pop("correlationId")
    assert async_error == sync_error


@pytest.mark.django_db
def test_debug_true_restores_the_original_message_end_to_end() -> None:
    """Under ``settings.DEBUG`` the policy is a pass-through, read at OPERATION time.

    The local traceback is the reason the setting exists, and the gate is read
    per operation rather than captured at construction.
    """
    with _override_settings(**_DEBUG_PASS_THROUGH):
        _, payload = _post("/ep/", "{ boom }")
    error = json_object(payload, "errors", 0)
    assert _SENSITIVE in json_str(error, "message"), error
    assert "correlationId" not in json_object(error.get("extensions") or {})


@pytest.mark.django_db
@pytest.mark.parametrize(
    "debug_value",
    [
        pytest.param("False", id="string-false"),
        pytest.param(1, id="truthy-int"),
        pytest.param(object(), id="object"),
    ],
)
def test_a_malformed_debug_setting_keeps_production_masking_end_to_end(
    debug_value: object,
) -> None:
    """Only an explicit ``DEBUG=True`` opens the development pass-through gate."""
    with _override_settings(
        DEBUG=debug_value,
        MIDDLEWARE=middleware_without_debug_toolbar(),
    ):
        _, payload = _post("/ep/", "{ boom }")
    error = _masked_error(payload)
    assert _SENSITIVE not in json.dumps(payload)
    assert error["path"] == ["boom"]


@pytest.mark.django_db
def test_the_explicit_opt_out_returns_the_original_message_under_debug_false() -> None:
    """``error_policy={"enabled": False}`` is a consumer's recorded decision to own its masking.

    Distinct from the ``DEBUG`` gate: this deployment is in production and has
    said so explicitly, which is the point - safety is not opt-in, but opting OUT
    is a written choice rather than an omission.
    """
    assert _debug_setting() is False
    _, payload = _post("/ep-off/", "{ boom }")
    error = json_object(payload, "errors", 0)
    assert _SENSITIVE in json_str(error, "message"), error
    assert "correlationId" not in json_object(error.get("extensions") or {})


@pytest.mark.django_db
def test_a_custom_message_and_extension_key_both_reach_the_wire() -> None:
    """Both configurable fields are honored on a real response."""
    _, payload = _post("/ep-custom/", "{ boom }")
    error = json_object(payload, "errors", 0)
    assert error["message"] == _CUSTOM_MESSAGE
    assert _CORRELATION_ID.fullmatch(json_str(error, "extensions", _CUSTOM_KEY))
    assert "correlationId" not in json_object(error, "extensions")
    assert _SENSITIVE not in json.dumps(payload)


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
    _, payload = _post(mount, query)
    return payload


def _assert_masked_and_clean(payload: JSONObject, body: str) -> JSONObject:
    """The whole masking contract for one shared-entry row, in one place."""
    error = _masked_error(payload)
    assert _SENSITIVE not in body
    assert error["message"] == DEFAULT_ERROR_POLICY.message
    return error


@pytest.mark.parametrize(
    ("spelling", "color"),
    ENTRY_ROWS,
    ids=ENTRY_IDS,
)
def test_a_nested_operation_does_not_unmask_the_outer_failure(spelling: str, color: str) -> None:
    """A whole inner operation runs mid-resolver, and the outer failure still masks.

    The masking teardown reads the completed result off its own operation's engine
    context, so the inner operation, whose result carries no errors, does not hide the
    outer one's. No scheduling is involved: one request is enough.

    The following request proves the mount was not left in some other state by
    the nesting.
    """
    entry = (spelling, color)
    payload = _entry_request(entry, "{ nestedThenBoom }")
    _assert_masked_and_clean(payload, json.dumps(payload))
    assert payload["data"] == {"nestedThenBoom": None}

    after = _entry_request(entry, "{ fine }")
    assert after["data"] == {"fine": "fine"}
    assert after.get("errors") is None


@pytest.mark.parametrize(
    ("spelling", "color"),
    ENTRY_ROWS,
    ids=ENTRY_IDS,
)
def test_an_overlapping_request_does_not_unmask_a_failing_one(spelling: str, color: str) -> None:
    """Two requests overlap on one entry, and the failing one is still masked.

    The failing request is held open between its parse hooks, a benign request
    runs to completion, and only then is the first released. Both a fresh id and
    the policy message have to be on the failing response, and the sensitive text
    on neither.
    """
    entry = (spelling, color)
    _SharedEntryCoordinator.parked.clear()
    _SharedEntryCoordinator.released.clear()
    _SharedEntryCoordinator.armed = True
    overlapped: dict[str, JSONObject] = {}

    def _run_failing() -> None:
        overlapped["payload"] = _entry_request(entry, "{ boom }")

    held = threading.Thread(target=_run_failing)
    held.start()
    try:
        assert _SharedEntryCoordinator.parked.wait(timeout=10), "the failing request never parked"
        benign = _entry_request(entry, "{ fine }")
    finally:
        _SharedEntryCoordinator.released.set()
        held.join(timeout=10)
        _SharedEntryCoordinator.armed = False

    assert benign["data"] == {"fine": "fine"}
    assert benign.get("errors") is None
    payload = overlapped["payload"]
    _assert_masked_and_clean(payload, json.dumps(payload))

    after = _entry_request(entry, "{ fine }")
    assert after["data"] == {"fine": "fine"}


# ---------------------------------------------------------------------------
# Masked: a plain exception that escaped a consumer extension HOOK
# ---------------------------------------------------------------------------


def _hook_request(
    color: str,
    mount: str | None = None,
    document: str = "{ fine }",
) -> tuple[str, JSONObject]:
    """POST one document to a hook mount of ``color``, returning ``(body, payload)``.

    The color selects both the mount and the client, so an async row cannot be
    answered by the synchronous transport the moment a mount is renamed.
    """
    target = HOOK_MOUNTS[color] if mount is None else mount
    if color == "sync":
        response, payload = _post(target, document)
        return response.content.decode(), payload
    response = _await_response(
        AsyncTestClient().query(document, assert_no_errors=False, url=target),
    )
    body = response.response.content.decode()
    return body, json_object(json_loads(body))


def _package_error_records(caplog: pytest.LogCaptureFixture) -> list[LogRecord]:
    """Every ``ERROR`` the package logger emitted during one row."""
    return [
        record
        for record in caplog.records
        if record.name == _PACKAGE_LOGGER and record.levelno == logging.ERROR
    ]


@pytest.mark.django_db
@pytest.mark.parametrize(("where", "color"), HOOK_ROWS, ids=HOOK_IDS)
def test_an_exception_from_a_consumer_hook_is_masked_like_a_resolver_exception(
    where: str,
    color: str,
) -> None:
    """A hook failure is an unexpected exception, and reads as one on the wire.

    A consumer extension raising a plain exception is exactly the resolver case
    one stack frame further out: the message is written by whatever raised, and
    the client is not the reader it was written for. The four halves are their
    own rows because each escapes from a different half - both halves of the
    validation stage, execution setup, and the operation teardown the masking
    authority itself unwinds behind - and a masked surface with a hole shaped
    like any one of them looks identical to a correct one on every resolver row
    in this file.
    """
    with _failing_hook(where):
        body, payload = _hook_request(color)
    _masked_error(payload)
    assert payload["data"] is None, payload
    assert _SENSITIVE not in body, body
    assert "tenant-42" not in body, body
    assert "RuntimeError" not in body, body


#: The two transports for the extension-resolution rows.
RESOLUTION_COLORS = ("sync", "async")


@pytest.mark.django_db
@pytest.mark.parametrize("color", RESOLUTION_COLORS, ids=RESOLUTION_COLORS)
def test_an_extension_resolution_failure_is_masked_like_a_hook_failure(color: str) -> None:
    """A factory failing at resolution is masked, not raised out of the view.

    Strawberry resolves ``extensions=`` entries before its operation lifecycle
    builds any result, so no hook ever runs: the schema answers the failure
    itself, with the same one masked entry a hook failure carries.
    """
    body, payload = _hook_request(color, mount=RESOLUTION_MOUNTS[color])
    _masked_error(payload)
    assert payload["data"] is None, payload
    assert _SENSITIVE not in body, body
    assert "RuntimeError" not in body, body


@pytest.mark.django_db
@pytest.mark.parametrize("color", RESOLUTION_COLORS, ids=RESOLUTION_COLORS)
def test_the_resolution_correlation_id_reaches_the_server_log(
    caplog: pytest.LogCaptureFixture,
    color: str,
) -> None:
    """One resolution failure is masked once and logged once, under one id."""
    caplog.set_level(logging.ERROR, logger=_PACKAGE_LOGGER)
    _, payload = _hook_request(color, mount=RESOLUTION_MOUNTS[color])
    correlation_id = json_str(_masked_error(payload), "extensions", "correlationId")

    records = _package_error_records(caplog)
    assert len(records) == 1, caplog.records
    record = records[0]
    assert correlation_id in record.getMessage()
    assert record.exc_info is not None
    assert isinstance(record.exc_info[1], RuntimeError)
    assert str(record.exc_info[1]) == _SENSITIVE
    assert record.exc_info[2] is not None  # the traceback the operator needs


@pytest.mark.django_db
def test_a_resolution_failure_before_a_streamed_operations_first_frame_is_masked(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The stream setup resolves entries before ``_stream``; its failure is one frame."""
    caplog.set_level(logging.ERROR, logger=_PACKAGE_LOGGER)
    received = bytearray()
    asyncio.run(drain_sse_stream(RESOLUTION_STREAM_MOUNT, "{ fine }", received))
    body = received.decode()

    assert _SENSITIVE not in body, body
    payloads = sse_next_payloads(body)
    assert len(payloads) == 1, body
    payload = payloads[0]
    assert payload["data"] is None, payload
    correlation_id = json_str(_masked_error(payload), "extensions", "correlationId")
    records = _package_error_records(caplog)
    assert len(records) == 1, caplog.records
    assert correlation_id in records[0].getMessage()


@pytest.mark.django_db
@pytest.mark.parametrize("color", HOOK_COLORS, ids=HOOK_COLORS)
def test_the_hook_correlation_id_reaches_the_server_log_with_the_original_exception(
    caplog: pytest.LogCaptureFixture,
    color: str,
) -> None:
    """The id a hook failure hands the client resolves to the exception that raised it.

    The same guarantee the resolver row states, over the seam where the masking
    authority's own teardown has already unwound: masking that only deleted the
    message would leave an operator with a support call and nothing to join it to.
    """
    caplog.set_level(logging.ERROR, logger=_PACKAGE_LOGGER)
    with _failing_hook("operation-teardown"):
        _, payload = _hook_request(color)
    correlation_id = json_str(_masked_error(payload), "extensions", "correlationId")

    records = _package_error_records(caplog)
    assert len(records) == 1, caplog.records
    record = records[0]
    assert correlation_id in record.getMessage()
    assert record.exc_info is not None
    assert isinstance(record.exc_info[1], RuntimeError)
    assert str(record.exc_info[1]) == _SENSITIVE
    assert record.exc_info[2] is not None  # the traceback the operator needs


@pytest.mark.django_db
@pytest.mark.parametrize(("where", "color"), HOOK_ROWS, ids=HOOK_IDS)
def test_one_hook_failure_produces_exactly_one_masked_entry_and_one_log_record(
    caplog: pytest.LogCaptureFixture,
    where: str,
    color: str,
) -> None:
    """One failure is masked once, whichever seam ends up doing it.

    The operation teardown and the schema's own return of the result upstream
    built are both masking seams, and a failure that travelled through both would
    show it here twice over: two entries on the wire, two correlation ids, or two
    server log records for one exception - and a second id would name a log record
    the client's first id does not.
    """
    caplog.set_level(logging.ERROR, logger=_PACKAGE_LOGGER)
    with _failing_hook(where):
        _, payload = _hook_request(color)

    assert len(json_list(payload, "errors")) == 1, payload
    records = _package_error_records(caplog)
    assert len(records) == 1, caplog.records
    assert json_str(payload, "errors", 0, "extensions", "correlationId") in records[0].getMessage()


@pytest.mark.django_db
@pytest.mark.parametrize("color", HOOK_COLORS, ids=HOOK_COLORS)
def test_debug_true_restores_the_original_hook_message(color: str) -> None:
    """The development pass-through covers the hook seam as well as the resolver one."""
    with _override_settings(**_DEBUG_PASS_THROUGH), _failing_hook("operation-teardown"):
        _, payload = _hook_request(color)
    error = json_object(payload, "errors", 0)
    assert _SENSITIVE in json_str(error, "message"), error
    assert "correlationId" not in json_object(error.get("extensions") or {})


@pytest.mark.django_db
@pytest.mark.parametrize("color", HOOK_COLORS, ids=HOOK_COLORS)
def test_the_explicit_opt_out_returns_the_original_hook_message(color: str) -> None:
    """``error_policy={"enabled": False}`` is honored at the hook seam too."""
    assert _debug_setting() is False
    with _failing_hook("operation-teardown"):
        _, payload = _hook_request(color, mount=HOOK_OFF_MOUNTS[color])
    error = json_object(payload, "errors", 0)
    assert _SENSITIVE in json_str(error, "message"), error
    assert "correlationId" not in json_object(error.get("extensions") or {})


@pytest.mark.django_db
@pytest.mark.parametrize(("where", "color"), HOOK_ROWS, ids=HOOK_IDS)
def test_a_hook_raising_a_graphql_error_keeps_its_own_message(where: str, color: str) -> None:
    """A hook's deliberate ``GraphQLError`` is a client-facing statement and travels.

    The same structural rule the resolver rows state, asked at the seam this file's
    other hook rows mask: what is masked is an exception nobody wrote for the
    client, not every exception a hook can raise.
    """
    with _failing_hook(where, build=_deliberate_hook_exception):
        _, payload = _hook_request(color)
    assert len(json_list(payload, "errors")) == 1, payload
    error = json_object(payload, "errors", 0)
    assert error["message"] == _DELIBERATE_HOOK_MESSAGE, error
    assert json_at(error, "extensions", "code") == "CONSUMER_HOOK_REJECTION", error
    assert "correlationId" not in json_object(error, "extensions"), error


# ---------------------------------------------------------------------------
# Masked: a hook exception escaping a STREAMED operation before its first frame
# ---------------------------------------------------------------------------

#: The hook halves that fail before a streamed operation yields anything.
STREAM_PRE_FRAME_HALVES = ("validate-setup", "validate-teardown", "execute-setup")


def _read_stream_until_it_raises(mount: str, expected: type[Exception]) -> tuple[str, Exception]:
    """The body a stream sent before raising ``expected``, and the exception itself."""
    received = bytearray()
    with pytest.raises(expected) as raised:
        asyncio.run(drain_sse_stream(mount, "{ fine }", received))
    return received.decode(), raised.value


@pytest.mark.django_db
@pytest.mark.parametrize("where", STREAM_PRE_FRAME_HALVES)
def test_a_hook_failure_before_a_streamed_operations_first_frame_is_masked(
    caplog: pytest.LogCaptureFixture,
    where: str,
) -> None:
    """The stream carries one masked frame, and its id names the hook's own exception.

    A hook failure that escapes the stream would end it with no error entry at
    all, so the client could not tell a failed operation from an empty one. On
    the execution-hook row the stream yields a frame for the failure itself, and
    the schema must not mask or log it a second time.
    """
    caplog.set_level(logging.ERROR, logger=_PACKAGE_LOGGER)
    received = bytearray()
    with _failing_hook(where):
        asyncio.run(drain_sse_stream(STREAM_HOOK_MOUNT, "{ fine }", received))
    body = received.decode()

    assert _SENSITIVE not in body, body
    payloads = sse_next_payloads(body)
    assert len(payloads) == 1, body
    payload = payloads[0]
    assert payload["data"] is None, payload
    correlation_id = json_str(_masked_error(payload), "extensions", "correlationId")
    records = _package_error_records(caplog)
    assert len(records) == 1, caplog.records
    assert correlation_id in records[0].getMessage()
    assert records[0].exc_info is not None
    assert isinstance(records[0].exc_info[1], RuntimeError)
    assert str(records[0].exc_info[1]) == _SENSITIVE


@pytest.mark.django_db
def test_a_hook_failure_after_a_streamed_operations_first_frame_ends_the_stream() -> None:
    """Once a frame is on the wire the stream is not rewritten: the exception ends it."""
    with _failing_hook("operation-teardown"):
        body, raised = _read_stream_until_it_raises(STREAM_HOOK_MOUNT, RuntimeError)
    assert str(raised) == _SENSITIVE
    assert sse_next_payloads(body) == [{"data": {"fine": "fine"}}], body


@pytest.mark.django_db
def test_a_hook_graphql_error_before_a_streamed_operations_first_frame_is_not_converted() -> None:
    """A hook's deliberate ``GraphQLError`` escaping a stream is left as raised."""
    with _failing_hook("validate-setup", build=_deliberate_hook_exception):
        body, raised = _read_stream_until_it_raises(STREAM_HOOK_MOUNT, GraphQLError)
    assert str(raised) == _DELIBERATE_HOOK_MESSAGE
    assert sse_next_payloads(body) == [], body


@pytest.mark.django_db
@pytest.mark.parametrize("pass_through", ["debug", "opt-out"])
def test_a_pass_through_policy_leaves_a_streamed_hook_failure_unconverted(
    pass_through: str,
) -> None:
    """Under ``DEBUG`` or the opt-out nothing masks, so no frame carries the exception's text."""
    if pass_through == "debug":
        context: contextlib.AbstractContextManager[object] = _override_settings(
            **_DEBUG_PASS_THROUGH,
        )
        mount = STREAM_HOOK_MOUNT
    else:
        context = contextlib.nullcontext()
        mount = STREAM_HOOK_OFF_MOUNT
    with context, _failing_hook("validate-setup"):
        body, raised = _read_stream_until_it_raises(mount, RuntimeError)
    assert str(raised) == _SENSITIVE
    assert _SENSITIVE not in body, body
    assert sse_next_payloads(body) == [], body


async def _drain_subscription(
    transport: str,
    mount: str,
    received: bytearray,
    selection: str = "leaky { boom }",
) -> None:
    """Keep every chunk the subscription stream sends over ``transport``."""
    response = await AsyncClient().get(
        mount,
        {"query": f"subscription {{ {selection} }}"},
        headers={"Accept": SUBSCRIPTION_TRANSPORTS[transport][1]},
    )
    assert response.status_code == 200, response
    assert isinstance(response, StreamingHttpResponse), response
    async for chunk in response:
        received.extend(chunk)


def _subscription_payloads(transport: str, body: str) -> list[JSONObject]:
    """The JSON payload of every event frame in a streamed subscription body."""
    if transport == "sse":
        return sse_next_payloads(body)
    payloads: list[JSONObject] = []
    for part in body.split("\r\n--graphql"):
        _headers, separator, data = part.partition("\r\n\r\n")
        frame = json_object(json_loads(data)) if separator else {}
        if "payload" in frame:
            payloads.append(json_object(frame, "payload"))
    return payloads


@pytest.mark.parametrize("transport", list(SUBSCRIPTION_TRANSPORTS))
def test_a_streamed_subscription_event_carries_the_policy_message(transport: str) -> None:
    """Each event frame of an HTTP-streamed subscription is masked before the transport renders it.

    ``subscription_protocols`` turns on Strawberry's HTTP stream transports, which
    iterate ``schema.stream`` and render every frame themselves, so the policy's
    ``on_stream_result`` (``django_strawberry_framework/extensions/error_policy.py::
    DjangoErrorPolicyExtension.on_stream_result``) is the one seam the event's
    resolver error passes through: the frame keeps its ``data`` and ``path`` and
    carries the policy message and a correlation id instead of the exception text.
    """
    received = bytearray()
    asyncio.run(
        _drain_subscription(transport, _subscription_mount(transport, policy=True), received),
    )
    body = received.decode()

    assert _SENSITIVE not in body, body
    payloads = _subscription_payloads(transport, body)
    assert len(payloads) == 1, body
    error = _masked_error(payloads[0])
    assert payloads == [
        {
            "data": {"leaky": {"boom": None}},
            "errors": [
                {
                    "message": DEFAULT_ERROR_POLICY.message,
                    "locations": [{"line": 1, "column": 24}],
                    "path": ["leaky", "boom"],
                    "extensions": error["extensions"],
                },
            ],
        },
    ], payloads


@pytest.mark.parametrize("transport", list(SUBSCRIPTION_TRANSPORTS))
def test_a_streamed_subscription_event_masks_graphql_cores_refusal(transport: str) -> None:
    """An event's value graphql-core refuses is masked on its frame like a query's."""
    received = bytearray()
    mount = _subscription_mount(transport, policy=True)
    asyncio.run(_drain_subscription(transport, mount, received, "leaky { textAsInt }"))
    body = received.decode()

    assert _SENSITIVE not in body, body
    [payload] = _subscription_payloads(transport, body)
    assert payload["data"] == {"leaky": {"textAsInt": None}}, payload
    assert _masked_error(payload)["path"] == ["leaky", "textAsInt"], payload


@pytest.mark.parametrize(
    ("field", "message"),
    [("notAStream", DEFAULT_ERROR_POLICY.message), ("refusedStream", _SCALAR_REFUSAL)],
)
def test_a_subscription_that_returns_no_stream_is_classified_alike(
    field: str,
    message: str,
) -> None:
    """graphql-core quotes what is not a stream; an error returned in its place is deliberate."""
    received = bytearray()
    transport = next(iter(SUBSCRIPTION_TRANSPORTS))
    mount = _subscription_mount(transport, policy=True)
    asyncio.run(_drain_subscription(transport, mount, received, field))
    body = received.decode()

    assert _SENSITIVE not in body, body
    [payload] = _subscription_payloads(transport, body)
    assert json_at(payload, "errors", 0, "message") == message, payload
    assert json_at(payload, "errors", 0, "path") == [field], payload


@pytest.mark.parametrize("transport", list(SUBSCRIPTION_TRANSPORTS))
def test_an_opted_out_policy_leaves_a_streamed_subscription_event_unmasked(
    transport: str,
) -> None:
    """With ``error_policy={"enabled": False}`` the event frame carries the exception text."""
    received = bytearray()
    asyncio.run(
        _drain_subscription(transport, _subscription_mount(transport, policy=False), received),
    )

    payloads = _subscription_payloads(transport, received.decode())
    assert payloads == [
        {
            "data": {"leaky": {"boom": None}},
            "errors": [
                {
                    "message": _SENSITIVE,
                    "locations": [{"line": 1, "column": 24}],
                    "path": ["leaky", "boom"],
                },
            ],
        },
    ], payloads


def _login_with_add_item(username: str = "staff_1") -> Client:
    """Log in as ``username`` holding the products ``add_item`` model perm."""
    user = User.objects.get(username=username)
    user.user_permissions.add(
        Permission.objects.get(codename="add_item", content_type__app_label="products"),
    )
    client = Client()
    client.force_login(User.objects.get(pk=read_attr(user, "pk")))
    return client


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "category_id",
    ["not-a-valid-global-id", "cHJvZHVjdHMuY2F0ZWdvcnk="],
    ids=["bad-base64", "no-separator"],
)
@pytest.mark.parametrize(
    ("field", "input_name"),
    [
        ("createItem", "ItemInput"),
        ("createItemViaForm", "ItemModelFormInput"),
        ("createItemViaSerializer", "ItemSerializerInput"),
    ],
    ids=["model", "form", "serializer"],
)
def test_a_malformed_relation_id_is_the_relation_field_error_never_a_masked_error(
    field: str,
    input_name: str,
    category_id: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A malformed relation id is the relation ``FieldError``; the error policy never sees it.

    A Relay relation input is the raw ``ID`` string the package decodes, so an id that
    is not a GlobalID at all - bad base64, or base64 text with no ``type:id``
    separator - fails the package decode, not Strawberry's argument conversion: the
    mutation answers its payload with the ``categoryId`` relation error, the response
    carries no top-level error, the package logger records nothing, and no row is
    written. All three write flavors share the one input scalar and the one decode,
    so they answer the same envelope.
    """
    create_users(1)
    seed_data(1)
    caplog.set_level(logging.ERROR, logger=_PACKAGE_LOGGER)
    client = _login_with_add_item()
    marker = f"Malformed-{field}"

    _, payload = _post(
        "/graphql/",
        f"mutation($d: {input_name}!) {{ {field}(data: $d) {{ "
        "node { __typename } errors { field messages } } }",
        variables={"d": {"name": marker, "categoryId": category_id}},
        client=client,
    )
    assert "errors" not in payload, payload
    assert json_at(payload, "data", field) == {
        "node": None,
        "errors": [
            {"field": "categoryId", "messages": ["Invalid id for relation 'categoryId'."]},
        ],
    }
    assert _package_error_records(caplog) == []
    assert not product_models.Item.objects.filter(name=marker).exists()
