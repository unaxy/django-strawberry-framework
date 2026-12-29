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
mirror-image reason: it gates BEFORE execution, so it sets up last; the error
policy rewrites AFTER execution, so it finishes last.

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
    from types import FrameType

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


def _holds(frame: FrameType, error: GraphQLError) -> bool:
    """Whether one of ``frame``'s local variables is ``error`` itself."""
    return id(error) in map(id, frame.f_locals.values())


def _is_variable_refusal(error: GraphQLError) -> bool:
    """Whether ``error`` has the shape of graphql-core's report of a refused variable.

    The report points at the variable's definition.
    """
    node = error.nodes[0] if error.nodes else None
    return isinstance(node, VariableDefinitionNode)


def _raised_error(error: GraphQLError) -> GraphQLError:
    """Return the error the classifier reads: ``error``, or the one a coercion wrapper holds.

    graphql-core reports a refused variable as "Variable '$v' has invalid value: ..."
    around the error value coercion produced. Nobody chose that outer message: the
    engine builds it from the inner one, which itself quotes a plain exception a
    scalar's ``parse_value`` raised. The wrapper has no ``path``
    (``_is_variable_refusal``).

    An argument refused while its field executes is reported as "Argument 'a' has
    invalid value: ...", which quotes that exception too (``_is_argument_refusal``).
    """
    original = error.original_error
    if not isinstance(original, GraphQLError):
        return error
    refused = _is_variable_refusal(error) if error.path is None else _is_argument_refusal(original)
    return original if refused else error


def _is_argument_refusal(original: GraphQLError) -> bool:
    """Whether ``original`` is graphql-core's refusal of an argument over a plain exception.

    graphql-core builds that refusal around the exception, points it at the refused literal
    and raises it from argument coercion (``values``), so a frame there holds it. Such a
    frame in the traceback is not enough: a ``GraphQLError`` takes over the traceback of its
    ``original_error``, so one a resolver builds can carry frames of a coercion that never
    held it.
    """
    if not original.nodes or isinstance(original.original_error, (GraphQLError, type(None))):
        return False
    return any(
        frame.f_globals.get("__name__") == values.__name__ and _holds(frame, original)
        for frame, _ in walk_tb(original.__traceback__)
    )


def _is_reworded(error: GraphQLError) -> bool:
    """Whether an author built ``error``, or an error whose message it quotes, over another one.

    graphql-core builds one over a ``GraphQLError`` in two places, and quotes its message in
    both: a field's error, which has a ``path``, and the report of a refused variable. What
    those quote may be its own error over a plain exception, so that proves no author.
    """
    held = error.original_error
    if held is None:
        return False
    if not isinstance(held, GraphQLError):
        return True
    if error.path is None and not _is_variable_refusal(error):
        return True
    return isinstance(held.original_error, GraphQLError) and _is_reworded(held)


def _is_engine_refusal(error: GraphQLError, original: GraphQLError) -> bool:
    """Whether ``original`` is graphql-core's own refusal of a value a field's code gave it.

    graphql-core quotes a value its output type refuses in a ``GraphQLError``, the class a
    consumer types a client message with, so the frame that raised it tells the two apart.
    An error built over that refusal with ``original_error=`` takes over its traceback, so
    there the frame says nothing and who built the error decides (``_is_reworded``).
    A refused variable has no ``path`` and a refused argument passed through graphql-core's
    argument coercion (``values``): both describe the client's own document.
    """
    if error.path is None or _is_reworded(original):
        return False
    raised = original.__traceback__
    while raised is not None and raised.tb_next is not None:
        raised = raised.tb_next
    if raised is None or raised.tb_frame.f_globals.get("__name__") not in _REFUSING_MODULES:
        return False
    # An error the raising frame was handed is one the resolver returned.
    if _holds(raised.tb_frame, original):
        return False
    modules = (frame.f_globals.get("__name__") for frame, _ in walk_tb(original.__traceback__))
    return values.__name__ not in modules


def _is_unexpected(error: GraphQLError) -> bool:
    """Whether ``error`` reached the wire by accident (spec-048 Decision 8).

    Three cases:

    - ``original_error is None`` on a ``GraphQLError`` - a parse, syntax, or
      validation error, an error graphql-core constructed itself with nothing
      behind it, or a ``GraphQLError`` an extension raised or reported, as the
      resource policy does for a document over a bound. It wraps no exception, so
      there is nothing to hide. Not masked.
    - ``original_error`` IS a ``GraphQLError`` - something raised a GraphQL error
      deliberately: a framework rejection, or a consumer making the same statement
      about their own message. Not masked, unless it is graphql-core's refusal of a
      value a field's code gave it (``_is_engine_refusal``): nobody wrote that
      message for the client.
    - anything else - a plain Python exception, whatever raised it. Masked.

    A refused variable or argument is classified by the error graphql-core wrapped
    (``_raised_error``), so a plain exception from a scalar's ``parse_value`` is
    masked as well when the value is a variable, or a literal refused only when its
    field executes.

    **The rule reads through graphql-core's ``located_error`` wrapping, which is
    why it covers the completion phase as well as the resolve phase.** Every
    plain exception graphql-core surfaces from a field - whether it escaped the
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
    values on purpose: an allowlist masks every deliberate rejection nobody
    listed, while this needs no list.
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

    An enabled policy is off only under a ``DEBUG`` that is exactly ``True``.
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

    What the gate excludes passes untouched. The operation teardown meets ``None``
    when an operation ends without a result, as a subscription with no event does.
    With incremental delivery (``@defer`` / ``@stream``) both seams meet graphql-core's
    incremental result classes: the initial frame has a flat ``errors`` of its own, a
    later one nests its errors inside incremental payloads. That is one reason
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


def mask_execution_result(result: _MaskableResultT, policy: ErrorPolicy) -> _MaskableResultT:
    """Return the client-safe value for one completed or per-event ``result``.

    ``result`` itself is returned whenever nothing needed masking, so the caller
    can test identity to learn whether the policy did anything. Otherwise a SHALLOW
    COPY carries the rewritten error list, and ``result`` itself keeps its originals
    until a seam adopts that list onto it.

    Order and arity are preserved - every error keeps its position whether it was
    masked or not, so a client matching errors to its document by index is
    unaffected.
    """
    errors = result.errors
    if errors is None:
        return result
    # The verdict on a field's error reads its original alone, so rows that raise one stored
    # exception share it: that exception's traceback grows at each raise. An error with no
    # ``path`` can itself be another's original; it is read by itself, and shares nothing.
    verdicts: dict[int, bool] = {}
    replacements: list[GraphQLError] = []
    for error in errors:
        if error.path is None:
            unexpected = _is_unexpected(error)
        else:
            key = id(error.original_error)
            if key not in verdicts:
                verdicts[key] = _is_unexpected(error)
            unexpected = verdicts[key]
        replacements.append(_masked(error, policy) if unexpected else error)
    if all(new is old for new, old in zip(replacements, errors, strict=True)):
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

    The teardown masks the result of the operation it is answering, which
    ``extensions/operation_state.py`` keeps apart from any other operation's. On a
    plain ``strawberry.Schema`` that holds only for an entry built fresh per
    operation, so the supported entry there is the class or a fresh factory, never
    a shared instance.

    A pass-through while :func:`masking_is_active` is false, so a developer under
    ``DEBUG = True`` reads the original message.
    """

    @override
    def on_operation(self) -> Iterator[None]:
        """Apply the policy to the completed result, once, at teardown.

        The completed result is the whole response for a query or a mutation
        upstream ran through ``schema.execute`` and finished normally. For
        anything the transport streamed - every subscription, and a query or
        mutation over a streaming transport - it is only the operation's end,
        because each yielded result was already masked by :meth:`on_stream_result`.
        On ``execute`` and ``execute_sync``, ``DjangoSchema`` masks a result Strawberry
        builds from a hook exception after teardown; a plain ``strawberry.Schema`` does
        not. The module docstring describes how a stream handles a hook exception.

        The shape gate is ``is_maskable_result``, which carries what it admits and
        what it excludes.
        """
        yield
        context = self._hook_context()
        policy = schema_error_policy(context.schema)
        result = context.result
        if masking_is_active(policy) and is_maskable_result(result):
            # Adopt the masked errors onto the value the transport will render.
            result.errors = mask_execution_result(result, policy).errors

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
        policy = schema_error_policy(self._hook_context().schema)
        if masking_is_active(policy) and is_maskable_result(result):
            result.errors = mask_execution_result(result, policy).errors
        yield
