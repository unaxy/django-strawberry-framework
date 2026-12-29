"""``DjangoErrorPolicyExtension`` - the response-side enforcement of ``ErrorPolicy``.

Spec: ``docs/SPECS/spec-048-secure_output_defaults-0_0_14.md``.

``error_policy.py`` owns the policy object; this module is the one place that
applies it. ``DjangoSchema`` installs the extension automatically, so a schema
built through this package does not leak an unexpected exception's message by
default.

One pass over a completed result: every error on it is classified and, when it is
unexpected, replaced by a fresh ``GraphQLError`` carrying the policy's stable
message and a correlation identifier, while the original exception is logged
server-side under that same identifier.

**There are three seams, because a response is not always one result and is not
always a result this extension can still reach.** A query or mutation answered
through ``schema.execute`` normally produces exactly one already-torn-down result,
and this extension's ``on_operation`` teardown masks its current errors. A
STREAMED operation is not: a subscription delivers one ``ExecutionResult`` PER EVENT,
and a query or mutation run over a streaming transport has its single result yielded
from inside the operation lifecycle - either way that teardown runs only when the
operation ENDS, so the errors would already be on the wire by the time it ran. The
per-result seam is therefore Strawberry's own ``on_stream_result`` hook, which
``Schema.stream`` brackets around every frame it yields on every streaming transport;
this extension masks the frame there, in place, under the shared
``is_maskable_result`` shape gate.

On ``execute`` and ``execute_sync``, Strawberry converts an exception escaping
an extension hook into a result after the operation's teardowns have run. The
extension can no longer see that result. The third seam is the schema's
own return (``schema.py::DjangoSchema._masked_return``), applying this module's
same masking under the same gates. It is idempotent with the teardown by
construction: a result the teardown already masked carries errors whose
``original_error`` is ``None``, which the structural classifier reads as
deliberate and leaves alone, so nothing is masked or logged twice. A streamed
operation has no returned result: while masking is active, a plain exception
that escapes the stream before its first frame becomes one frame built by
``schema.py::DjangoSchema._masked_escape`` through that same return seam,
and any other exception that escapes a stream ends it with no error entry.

One masking implementation, three places it is applied, and none of them
re-states the classification or the replacement. The three sites become one
only if the engine offers a single hook that sees every yielded frame and
every result built after teardown; until then a check moved to any one of
them observes different state than the other two. A plain ``strawberry.Schema``
that a consumer assembled themselves with ``DjangoErrorPolicyExtension`` in its
extensions list relies on the extension alone. It cannot mask a result
built after teardown or create a frame for a failure escaping the stream.
Teardown snapshots the error list on both schema shapes. Later resolver
errors cannot append to the published list during result collection.
Managed schemas also snapshot at final return to cover hook failures.

``mask_execution_result`` RETURNS a masked value: the teardown and streamed-frame seams
adopt its error list onto the result they hold, and the schema's return hands the value
itself back. A streamed frame IS the engine's own result object, so
on a streamed operation every extension hook that runs after this one's
``on_stream_result`` - each consumer ``on_stream_result`` and every ``on_operation``
teardown - reads the masked errors rather than ``original_error``.

**Install position is load-bearing, and it is the FRONT of the extension
chain.** Strawberry's ``on_operation`` teardowns unwind LIFO, so the
first-listed extension tears down LAST. Masking must happen after every
extension that reads ``original_error`` has had its turn - in particular
``debug.py::DjangoDebugExtension``, which is documented to be listed after any
masking extension - so ``schema.py::DjangoSchema.get_extensions`` lists the policy ahead
of every consumer extension. The resource policy goes behind them for the
mirror-image reason: it gates BEFORE execution, so it sets up last, with its
budget armed around every consumer hook; the error policy rewrites AFTER
execution, so it finishes last.

Sync and async execution share one implementation. The teardown is a plain
synchronous generator - the engine enters sync generator hooks on the async
path too - so there is exactly one masking code path and no color-specific
branch to keep in parity.
"""

from __future__ import annotations

import copy
from traceback import walk_tb
from typing import TYPE_CHECKING, TypeVar

from graphql import GraphQLError, VariableDefinitionNode
from graphql.execution import ExecutionResult as GraphQLExecutionResult
from graphql.execution import executor, values
from graphql.type import definition, scalars
from strawberry.types.execution import ExecutionResult as StrawberryExecutionResult
from typing_extensions import override

from django_strawberry_framework import logger
from django_strawberry_framework.conf import django_setting
from django_strawberry_framework.error_policy import (
    DEFAULT_ERROR_POLICY,
    ErrorPolicy,
    new_correlation_id,
)
from django_strawberry_framework.utils.policies import carried_policy

from .operation_state import OperationState, _OperationBoundExtension

if TYPE_CHECKING:
    from collections.abc import Iterator

    from strawberry.types.execution import StreamExecutionResult
    from typing_extensions import TypeIs

#: Either result shape ``is_maskable_result`` admits; masking hands back the same shape.
_MaskableResultT = TypeVar(
    "_MaskableResultT",
    bound="GraphQLExecutionResult | StrawberryExecutionResult",
)

#: The graphql-core modules that refuse a value: an enum, a built-in scalar, a list or an
#: object the executor completes, and a subscription's event stream.
_REFUSING_MODULES = (
    definition.__name__,
    scalars.__name__,
    executor.__name__,
    "graphql.execution.execute",
)

__all__ = [
    "DjangoErrorPolicyExtension",
    "is_maskable_result",
    "mask_execution_result",
    "masking_is_active",
]


def _raised_error(error: GraphQLError) -> GraphQLError:
    """Return the error the classifier reads: ``error``, or the one a variable wrapper holds.

    graphql-core reports a refused variable as "Variable '$v' has invalid value: ..."
    around the error value coercion produced. Nobody chose that outer message: the
    engine builds it from the inner one, which itself quotes a plain exception a
    scalar's ``parse_value`` raised. The wrapper has no ``path`` and points at the
    variable's definition, a shape a resolver's own nested ``GraphQLError`` never has.
    """
    original = error.original_error
    if (
        error.path is None
        and error.nodes
        and isinstance(error.nodes[0], VariableDefinitionNode)
        and isinstance(original, GraphQLError)
    ):
        return original
    return error


def _is_engine_refusal(error: GraphQLError, original: GraphQLError) -> bool:
    """Whether ``original`` is graphql-core's own refusal of a value a field resolved.

    graphql-core quotes a value its output type refuses in a ``GraphQLError``, the class a
    consumer types a client message with, so the frame that raised it tells the two apart.
    A refused variable has no ``path`` and a refused argument passed through graphql-core's
    argument coercion (``values``): both describe the client's own document.
    """
    if error.path is None:
        return False
    refused = False
    for frame, _ in walk_tb(original.__traceback__):
        module = frame.f_globals.get("__name__")
        if module == values.__name__:
            return False
        # An error the raising frame was handed is one the resolver returned.
        handed = id(original) in map(id, frame.f_locals.values())
        refused = module in _REFUSING_MODULES and not handed
    return refused


def _is_unexpected(error: GraphQLError) -> bool:
    """Whether ``error`` reached the wire by accident (spec-048 Decision 8).

    Three cases, in the order graphql-core produces them:

    - ``original_error is None`` on a ``GraphQLError`` - a parse, syntax, or
      validation error, an error graphql-core constructed itself with nothing
      behind it, or a ``GraphQLError`` an extension hook raised. It wraps no
      exception, so there is nothing to hide. Not masked.
    - ``original_error`` IS a ``GraphQLError`` - something raised a GraphQL error
      deliberately. Every framework rejection does this (the invalid-GlobalID
      boundary, the resource bounds, the connection / keyset / filter argument
      rejections, and the mutation pipeline's authorization denial), and a
      consumer raising ``GraphQLError`` is making the same statement about their
      own message. Not masked, unless graphql-core raised it over a resolved value
      (``_is_engine_refusal``): nobody wrote that message for the client.
    - anything else - a plain Python exception that escaped a resolver, a hook or
      a scalar's ``parse_value``. Masked.

    A refused variable is classified by the error inside graphql-core's variable
    wrapper (``_raised_error``), so a scalar's refusal gets one verdict whether the
    value arrived as a variable or as a literal.

    **The rule reads through graphql-core's ``located_error`` wrapping, which is
    why it covers the completion phase as well as the resolve phase.** Every
    exception graphql-core surfaces from a field - whether it escaped the
    resolver, escaped an awaited value, or was raised while COMPLETING the
    resolved value (non-nullable ``null`` propagation, list-item completion, a
    custom scalar's ``serialize``) - arrives as a ``GraphQLError`` whose
    ``original_error`` IS that exception. So a resolver failure surfaced through
    value completion is still an unexpected plain exception here and is still
    masked; graphql-core's own completion ``TypeError`` is masked for the same
    structural reason, which is the fail-closed direction. Only a completion
    error whose ``original_error`` a consumer deliberately typed as a
    ``GraphQLError`` travels unchanged.

    The rule is structural rather than an allowlist of ``extensions.code``
    values on purpose: an allowlist must be extended by every future rejection
    site and fails OPEN when it is not, while this fails CLOSED for every new
    exception type the package or a consumer ever raises.
    """
    original = _raised_error(error).original_error
    if original is None:
        return False
    return not isinstance(original, GraphQLError) or _is_engine_refusal(error, original)


def _masked(error: GraphQLError, policy: ErrorPolicy) -> GraphQLError:
    """Return the client-safe replacement for one unexpected ``error``.

    The location information - ``nodes``, ``source``, ``positions``, and ``path``
    - is deliberately RETAINED. It names which field of the client's own document
    failed, which the client already knows and which a client needs in order to
    report the failure usefully; nothing about it comes from the server's
    internals. What is dropped is the message, ``original_error`` and any
    ``extensions``, which are the parts written by whatever raised.
    """
    correlation_id = new_correlation_id()
    logger.error(
        "Unhandled exception during GraphQL execution; the client received the "
        "policy message and correlation id %s.",
        correlation_id,
        exc_info=_raised_error(error).original_error,
    )
    return GraphQLError(
        message=policy.message,
        nodes=error.nodes,
        source=error.source,
        positions=error.positions,
        path=error.path,
        original_error=None,
        extensions={policy.correlation_extension_key: correlation_id},
    )


def masking_is_active(policy: ErrorPolicy) -> bool:
    """Whether ``policy`` masks anything for the operation being answered now.

    An enabled policy is off only under a ``DEBUG`` that is exactly ``True``. ``enabled``
    is an exact ``bool`` field of an exact ``ErrorPolicy`` and is read as stored.
    """
    return policy.enabled and django_setting("DEBUG") is not True


def is_maskable_result(
    value: object,
) -> TypeIs[GraphQLExecutionResult | StrawberryExecutionResult]:
    """Whether ``value`` is the execution-result shape this policy can rewrite.

    Both result classes carry a flat ``errors`` list. Strawberry's
    ``PreExecutionError`` is an ``ExecutionResult`` too. Validation errors pass
    through, while a hook exception on a first frame carries an
    ``original_error`` for the classifier to inspect.

    What the gate excludes is what makes it necessary rather than decorative. The
    operation-teardown seam meets a sync parse or validation early-return, which
    has nothing masked to begin with. The streaming seam meets a raw graphql-core
    incremental-delivery frame (``@defer`` / ``@stream``), which is neither class:
    the initial frame has a flat ``errors`` of its own, a later one nests its errors
    inside incremental payloads. Both pass untouched, which is one reason
    ``DjangoSchema`` refuses incremental delivery.
    """
    return isinstance(value, (GraphQLExecutionResult, StrawberryExecutionResult))


def schema_error_policy(schema: object) -> ErrorPolicy:
    """Return the resolved policy carried by ``schema``, or the package default.

    A plain ``strawberry.Schema`` a consumer wired the extension into by hand has
    no ``error_policy`` attribute; that is a supported standalone use, so it falls
    back rather than raising, to the MASKING policy, because an extension whose
    whole job is to mask must not become a no-op because it could not find its
    configuration. ``DjangoSchema`` always supplies one, validated at construction.
    """
    return carried_policy(
        getattr(schema, "error_policy", None),
        policy_cls=ErrorPolicy,
        default=DEFAULT_ERROR_POLICY,
    )


def mask_execution_result(
    result: _MaskableResultT,
    policy: ErrorPolicy,
    *,
    snapshot: bool = False,
) -> _MaskableResultT:
    """Return the client-safe value for one completed or per-event ``result``.

    By default ``result`` itself is returned whenever nothing needed masking,
    so the caller can test identity to learn whether the policy did anything.
    ``snapshot=True`` instead owns a fresh list even when every entry is deliberate
    or the list is empty; error identity and order remain unchanged. A SHALLOW
    COPY carries the rewritten error list, and ``result`` itself keeps its originals
    until a seam adopts that list onto it.

    Order and arity are preserved - every error keeps its position whether it was
    masked or not, so a client matching errors to its document by index is
    unaffected.
    """
    errors = result.errors
    if errors is None:
        return result
    replacements = [_masked(error, policy) if _is_unexpected(error) else error for error in errors]
    if not snapshot and all(new is old for new, old in zip(replacements, errors, strict=True)):
        return result
    masked = copy.copy(result)
    masked.errors = replacements
    return masked


class DjangoErrorPolicyExtension(_OperationBoundExtension[OperationState]):
    """Replace unexpected exception messages with a stable message plus a correlation id.

    ``DjangoSchema`` installs one of these on every operation: the policy object
    is resolved once at schema construction and read from ``schema.error_policy``
    (``schema_error_policy`` states the fallback). A ``DjangoSchema(extensions=[...])``
    entry that IS this class, or an exact instance of it, is read as a
    declaration of the schema's own masker and does not travel into the chain.

    **Which result is masked is per-operation state, not an attribute.** The
    teardown reads the completed result off the operation's engine context, and
    that context is bound by the package runner for the operation being answered
    (``extensions/operation_state.py``). Read from an ordinary attribute on a
    shared instance it would be whichever operation assigned last - a nested
    ``info.schema.execute_sync(...)`` is enough - and the teardown would then
    mask the inner operation's result while the outer one's unexpected exception
    reached the client with its own message on it. On a plain
    ``strawberry.Schema`` the supported entry is therefore the class or a fresh
    factory, never a shared instance.

    Active only when the policy is enabled AND the schema is not in debug
    execution. Under ``settings.DEBUG`` the extension is a pass-through: the
    unmasked message is the reason a developer set the setting, and a
    development schema has no untrusted reader to protect the message from.
    """

    @override
    def on_operation(self) -> Iterator[None]:
        """Apply the policy to the completed result, once, at teardown.

        The completed result is the whole response for a query or a mutation
        upstream ran through ``schema.execute`` and finished normally. For
        anything the transport streamed - every subscription, and a query or
        mutation over a streaming transport - it is only the operation's end,
        because each yielded result was already masked by :meth:`on_stream_result`.
        On ``execute`` and ``execute_sync``, the schema masks a result Strawberry
        builds from a hook exception after teardown. The module docstring
        describes how a stream handles a hook exception.

        The shape gate is ``is_maskable_result``, which carries what it admits and
        what it excludes.
        """
        yield
        context = getattr(self, "execution_context", None)
        policy = schema_error_policy(getattr(context, "schema", None))
        result = getattr(context, "result", None)
        if masking_is_active(policy) and is_maskable_result(result):
            # Adopt the masked errors onto the value the transport will render.
            result.errors = mask_execution_result(result, policy, snapshot=True).errors

    @override
    def on_stream_result(self, result: StreamExecutionResult) -> Iterator[None]:
        """Mask one streamed frame in place, before the transport renders it.

        ``Schema.stream`` brackets every frame it yields with this hook - each
        subscription event and the single result of a query or mutation run over
        a streaming transport, on every transport (both WebSocket protocols,
        multipart, SSE) - while ``on_operation`` runs only when the operation ends.
        A frame ``DjangoSchema`` builds for an exception that escaped the stream
        is not yielded by ``Schema.stream`` and is masked by the schema instead.
        The hook cannot swap the frame, so the masked error list is adopted onto
        it; the teardown then finds no original left to mask or log a second time.
        """
        policy = schema_error_policy(getattr(self.execution_context, "schema", None))
        if masking_is_active(policy) and is_maskable_result(result):
            result.errors = mask_execution_result(result, policy).errors
        yield
