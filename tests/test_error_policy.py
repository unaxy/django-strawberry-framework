"""``ErrorPolicy`` construction, precedence, and install position.

The package tests cover policy construction, configuration precedence, invalid
settings and correlation ID format and sampling. They check extension position
and how DjangoSchema handles a directly supplied masker. The schema exposes its
stored policy as a read-only attribute, and the standalone extension uses the
default when the schema has no policy attribute.

The helper tests check no-op results, identity, the verdict on an error beside
others that share its original, and in-place replacement of errors on a streamed
frame. The async validation case inspects the error's original exception. The live HTTP acceptance tests
cover client-visible responses, and the router tests cover streamed responses.
"""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace

import graphql
import pytest
import pytest_django
import strawberry
from graphql import (
    GraphQLArgument,
    GraphQLError,
    GraphQLField,
    GraphQLInputField,
    GraphQLInputObjectType,
    GraphQLInt,
    GraphQLObjectType,
    GraphQLResolveInfo,
    GraphQLScalarType,
    GraphQLSchema,
    GraphQLString,
    Undefined,
    located_error,
)
from graphql.execution import ExecutionResult as GraphQLExecutionResult
from graphql.execution import SubsequentIncrementalExecutionResult
from strawberry.extensions import SchemaExtension
from strawberry.types.execution import ExecutionResult as StrawberryExecutionResult
from typing_extensions import override

from django_strawberry_framework import DjangoSchema
from django_strawberry_framework.error_policy import (
    DEFAULT_ERROR_POLICY,
    ErrorPolicy,
    new_correlation_id,
    resolve_error_policy,
)
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.extensions import error_policy
from django_strawberry_framework.extensions.error_policy import (
    DjangoErrorPolicyExtension,
    mask_execution_result,
    schema_error_policy,
)
from django_strawberry_framework.extensions.resource_policy import DjangoResourcePolicyExtension
from django_strawberry_framework.resource_policy import ResourcePolicy
from django_strawberry_framework.utils._narrowing import (
    call_method,
    read_attr,
    require_instance,
)
from tests._execution import make_execution_context

_SENSITIVE = "standalone schema secret /srv/private/standalone.key"


@strawberry.type
class _Query:
    """A schema-shaped query with one always-failing field."""

    @strawberry.field
    def ping(self) -> int:
        return 1

    @strawberry.field
    def boom(self) -> str | None:
        raise ValueError(_SENSITIVE)


# ---------------------------------------------------------------------------
# Construction and validation
# ---------------------------------------------------------------------------


def test_the_package_default_is_masking_on_with_the_documented_strings() -> None:
    """The fail-closed answer is the one a deployment gets by doing nothing."""
    assert DEFAULT_ERROR_POLICY.enabled is True
    assert DEFAULT_ERROR_POLICY.message == "An unexpected error occurred."
    assert DEFAULT_ERROR_POLICY.correlation_extension_key == "correlationId"


@pytest.mark.parametrize(
    "value",
    [
        1,
        0,
        "yes",
        None,
    ],
    ids=[
        "truthy-int",
        "falsy-int",
        "string",
        "none",
    ],
)
def test_a_non_bool_enabled_is_rejected_at_construction(value: object) -> None:
    """``enabled`` is a switch, not a truthiness test.

    ``1`` and ``"yes"`` would both silently work under a ``bool()`` coercion, and
    so would ``0`` - which is the dangerous one, because a deployment that meant
    to disable masking and a deployment that fat-fingered the type would be
    indistinguishable. The rejection names the field.
    """
    with pytest.raises(ConfigurationError, match=r"ErrorPolicy\.enabled must be a bool"):
        # basedpyright: each non-bool value is the hostile input under test; ErrorPolicy types
        # the parameter as bool
        ErrorPolicy(enabled=value)  # pyright: ignore[reportArgumentType]


def test_the_enabled_rejection_message_names_the_value() -> None:
    """The honest rejection message, byte for byte."""
    with pytest.raises(ConfigurationError) as excinfo:
        # basedpyright: the non-bool value is the hostile input under test; ErrorPolicy types the
        # parameter as bool
        ErrorPolicy(enabled="yes")  # pyright: ignore[reportArgumentType]
    assert str(excinfo.value) == "ErrorPolicy.enabled must be a bool; got str 'yes'."


@pytest.mark.parametrize(
    "value",
    ["", None, 42],
    ids=["empty", "none", "int"],
)
def test_a_non_string_or_empty_message_is_rejected_at_construction(value: object) -> None:
    """An empty mask is not a mask - the client would read a blank error."""
    with pytest.raises(
        ConfigurationError,
        match=r"ErrorPolicy\.message must be a non-empty string",
    ):
        # basedpyright: each non-string value is the hostile input under test; ErrorPolicy types
        # the parameter as str
        ErrorPolicy(message=value)  # pyright: ignore[reportArgumentType]


@pytest.mark.parametrize(
    "value",
    ["", None, 42],
    ids=["empty", "none", "int"],
)
def test_a_non_string_or_empty_correlation_key_is_rejected_at_construction(value: object) -> None:
    """An unusable extensions key would publish the id where no client can find it."""
    with pytest.raises(
        ConfigurationError,
        match=r"ErrorPolicy\.correlation_extension_key must be a non-empty string",
    ):
        # basedpyright: each non-string value is the hostile input under test; ErrorPolicy types
        # the parameter as str
        ErrorPolicy(correlation_extension_key=value)  # pyright: ignore[reportArgumentType]


class _HostileMessage(str):
    """A ``str`` SUBCLASS: ``isinstance``-valid, with a hostile ``__format__``."""

    @override
    def __format__(self, spec: str) -> str:
        raise RuntimeError("Hostile message format")


def _with_message(value: str) -> ErrorPolicy:
    return ErrorPolicy(message=value)


def _with_key(value: str) -> ErrorPolicy:
    return ErrorPolicy(correlation_extension_key=value)


@pytest.mark.parametrize(
    ("field", "build"),
    [("message", _with_message), ("correlation_extension_key", _with_key)],
    ids=["message", "correlation_extension_key"],
)
def test_a_str_subclass_is_rejected_at_construction(
    field: str,
    build: Callable[[str], ErrorPolicy],
) -> None:
    """Construction rejects a string subclass and names the affected field."""
    with pytest.raises(
        ConfigurationError,
        match=f"ErrorPolicy.{field} must be a non-empty string",
    ):
        build(_HostileMessage("Nope."))


def test_a_schema_refuses_a_policy_option_carrying_a_str_subclass() -> None:
    """The schema is refused at construction, so the value never reaches a masked error."""
    with pytest.raises(
        ConfigurationError,
        match=r"ErrorPolicy\.message must be a non-empty string",
    ):
        DjangoSchema(query=_Query, error_policy={"message": _HostileMessage("Nope.")})


def test_the_policy_is_frozen_so_a_plain_assignment_raises() -> None:
    """Frozen rejects the accident, not the adversary: a plain assignment raises."""
    with pytest.raises(Exception, match="cannot assign to field"):
        # basedpyright: the write to the frozen dataclass field is the mutation under test; the
        # checker rejects assignment to a frozen field
        DEFAULT_ERROR_POLICY.enabled = False  # pyright: ignore[reportAttributeAccessIssue]


# ---------------------------------------------------------------------------
# The precedence ladder
# ---------------------------------------------------------------------------


def test_an_explicit_mapping_is_applied_over_the_package_defaults() -> None:
    """A deployment overrides only what it cares about."""
    policy = resolve_error_policy({"message": "Nope."})
    assert policy.message == "Nope."
    assert policy.enabled is True
    assert policy.correlation_extension_key == "correlationId"


def test_no_source_at_all_resolves_to_the_package_defaults() -> None:
    assert resolve_error_policy(None) == DEFAULT_ERROR_POLICY


def test_the_setting_supplies_the_policy_when_no_argument_does(
    settings: pytest_django.Settings,
) -> None:
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {"ERROR_POLICY": {"message": "From settings."}}
    assert resolve_error_policy(None).message == "From settings."


def test_an_explicit_argument_outranks_the_setting(settings: pytest_django.Settings) -> None:
    """A process running a public schema and an internal one must be able to differ."""
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {"ERROR_POLICY": {"message": "From settings."}}
    assert resolve_error_policy({"message": "From the argument."}).message == "From the argument."


def test_a_policy_setting_neither_a_policy_nor_a_mapping_is_rejected(
    settings: pytest_django.Settings,
) -> None:
    settings.DJANGO_STRAWBERRY_FRAMEWORK = {"ERROR_POLICY": 12}
    with pytest.raises(ConfigurationError, match="must be an ErrorPolicy or a mapping"):
        resolve_error_policy(None)


def test_a_policy_argument_neither_a_policy_nor_a_mapping_is_rejected() -> None:
    with pytest.raises(ConfigurationError, match="must be an ErrorPolicy or a mapping"):
        # basedpyright: a value neither an ErrorPolicy nor a mapping is the hostile input;
        # resolve_error_policy types the parameter as ErrorPolicy | Mapping[str, object] | None
        resolve_error_policy("invalid")  # pyright: ignore[reportArgumentType]


def test_an_unknown_option_name_is_rejected_with_the_valid_vocabulary() -> None:
    """Naming the valid options in the message is what makes a typo self-correcting."""
    with pytest.raises(ConfigurationError, match=r"Unknown error-policy option\(s\): mesage"):
        resolve_error_policy({"mesage": "typo"})


# ---------------------------------------------------------------------------
# The correlation identifier
# ---------------------------------------------------------------------------


def test_a_correlation_id_is_thirty_two_lowercase_hex_characters() -> None:
    """The ID has exactly 32 lowercase hexadecimal characters."""
    value = new_correlation_id()
    assert len(value) == 32
    assert value == value.lower()
    assert all(character in "0123456789abcdef" for character in value)


def test_correlation_ids_do_not_repeat() -> None:
    """The 1000 sampled IDs are distinct."""
    assert len({new_correlation_id() for _ in range(1000)}) == 1000


# ---------------------------------------------------------------------------
# Schema construction and install position
# ---------------------------------------------------------------------------


def test_the_schema_resolves_and_exposes_its_policy_once() -> None:
    """The schema resolves its policy once, at construction, for the extension to read."""
    schema = DjangoSchema(query=_Query, error_policy={"message": "Nope."})
    assert isinstance(schema.error_policy, ErrorPolicy)
    assert schema.error_policy.message == "Nope."


def test_an_invalid_policy_fails_the_deployment_at_schema_construction() -> None:
    """A bad policy stops the schema being built, before any error is there to mask."""
    with pytest.raises(ConfigurationError, match=r"Unknown error-policy option\(s\): nope"):
        DjangoSchema(query=_Query, error_policy={"nope": 1})


def test_the_error_policy_extension_runs_first_in_every_chain() -> None:
    """Position is the contract, not a detail (spec-048 Decision 10).

    ``on_operation`` teardowns unwind LIFO, so the FIRST-listed extension tears
    down LAST - and masking must be last, after every extension that reads
    ``original_error`` has had its turn. The resource policy's position is
    asserted alongside it, because the two directions are what make the rule
    ("put the extension where its own half of the lifecycle runs last")
    legible: a future refactor that tidies them into a symmetric append fails
    here rather than silently emptying the debug payload's exception rows.
    """
    schema = DjangoSchema(query=_Query)
    resolved = schema.get_extensions(sync=True)
    assert isinstance(resolved[0], DjangoErrorPolicyExtension)
    assert isinstance(resolved[-2], DjangoResourcePolicyExtension)


def test_a_consumer_extension_is_prepended_behind_the_policy_not_in_front_of_it() -> None:
    """Consumer extensions sit between the two policies, in the order they are listed."""

    class _ConsumerExtension(SchemaExtension):
        """A consumer extension with no behavior, present only to hold a position."""

    class _LaterConsumerExtension(SchemaExtension):
        """A second one, so the order between consumer entries is visible."""

    entries = [_ConsumerExtension, _LaterConsumerExtension]
    schema = DjangoSchema(query=_Query, extensions=entries)
    assert list(schema.extensions) == entries
    assert [type(entry).__name__ for entry in schema.get_extensions(sync=True)] == [
        "DjangoErrorPolicyExtension",
        "_ConsumerExtension",
        "_LaterConsumerExtension",
        "DjangoResourcePolicyExtension",
        "_OperationModeMarker",
    ]


def test_a_consumer_supplied_policy_entry_declares_the_automatic_one() -> None:
    """A direct masker entry leaves one schema-owned masker and preserves its neighbor."""

    class _Other(SchemaExtension):
        """A neighbour, so "kept its position" is a real claim."""

    schema = DjangoSchema(query=_Query, extensions=[_Other, DjangoErrorPolicyExtension])
    assert list(schema.extensions) == [_Other]
    resolved = schema.get_extensions(sync=True)
    assert sum(isinstance(item, DjangoErrorPolicyExtension) for item in resolved) == 1
    assert isinstance(resolved[1], _Other)


# ---------------------------------------------------------------------------
# The standalone-schema fallback
# ---------------------------------------------------------------------------


def test_a_plain_schema_with_the_extension_installed_by_hand_masks_with_no_policy_attribute(
    settings: pytest_django.Settings,
) -> None:
    """A hand-wired ``strawberry.Schema`` has no ``error_policy``; its masked error, no original.

    What the client reads - the default policy's message and a correlation id, the
    sensitive text absent - is pinned over HTTP in
    ``examples/fakeshop/test_query/test_error_policy_api.py::test_a_plain_schema_with_the_extension_installed_by_hand_falls_back_to_the_default``.
    What stays here has no wire shape: the schema really has no attribute to read,
    and the error the policy hands back has shed its ``original_error``.
    """
    assert read_attr(settings, "DEBUG") is False
    schema = strawberry.Schema(query=_Query, extensions=[DjangoErrorPolicyExtension])
    assert not hasattr(schema, "error_policy")

    result = schema.execute_sync("{ boom }")
    assert result.errors is not None
    assert result.errors[0].original_error is None


# ---------------------------------------------------------------------------
# The teardown no-ops
# ---------------------------------------------------------------------------


def _run_teardown(result: GraphQLExecutionResult | None) -> None:
    """Drive one ``on_operation`` teardown over ``result`` under the default policy.

    Built directly rather than through a schema so that a test holds the result
    object the hook rewrites. The context's schema is a plain
    ``strawberry.Schema``, which carries no ``error_policy``, so the hook falls
    back to the package's default policy.
    """
    extension = DjangoErrorPolicyExtension()
    # ``SchemaExtension.__init__`` accepts the argument but stores nothing; the
    # engine assigns the attribute, so the harness does the same.
    context = make_execution_context()
    context.result = result
    extension.execution_context = context
    hook = extension.on_operation()
    next(hook)
    with pytest.raises(StopIteration):
        next(hook)


def test_a_none_result_is_a_no_op() -> None:
    """A teardown with no result, as after a subscription without events, masks nothing."""
    _run_teardown(None)


def test_an_error_free_result_is_left_alone() -> None:
    """The happy path must not allocate a new error list or touch ``data``."""
    result = GraphQLExecutionResult(data={"ping": 1}, errors=None)
    _run_teardown(result)
    assert result.errors is None
    assert result.data == {"ping": 1}


def test_a_graphql_core_execution_result_is_rewritten_in_place_preserving_order(
    settings: pytest_django.Settings,
) -> None:
    """Both result shapes are served by the one implementation (spec-048 Decision 11).

    Arity and order are preserved whether an entry was masked or not, so a client
    matching errors to its document by index is unaffected - asserted here over a
    mixed list, which a single-error response cannot show.
    """
    assert read_attr(settings, "DEBUG") is False
    deliberate = GraphQLError("Deliberate.", original_error=GraphQLError("Deliberate."))
    unexpected = GraphQLError(_SENSITIVE, original_error=ValueError(_SENSITIVE))
    result = GraphQLExecutionResult(data=None, errors=[deliberate, unexpected])

    _run_teardown(result)

    assert result.errors is not None
    assert len(result.errors) == 2
    assert result.errors[0] is deliberate
    assert result.errors[1].message == DEFAULT_ERROR_POLICY.message
    assert result.errors[1].original_error is None


async def test_an_async_pre_execution_error_carries_no_original_error(
    settings: pytest_django.Settings,
) -> None:
    """Strawberry's async validation result has ``original_error is None``.

    graphql-core never builds this shape during execution; the async path assigns
    a ``PreExecutionError`` that passes the teardown shape gate with nothing
    behind the errors. The JSON envelope cannot show that field. The
    client-visible message, ``data: null``, and absent correlation id live in
    ``examples/fakeshop/test_query/test_error_policy_api.py``.
    """
    assert read_attr(settings, "DEBUG") is False
    schema = DjangoSchema(query=_Query)

    result = await schema.execute("{ notAField }")

    assert result.errors is not None
    assert "notAField" in result.errors[0].message
    assert result.errors[0].original_error is None
    assert result.errors[0].extensions in (None, {})


# ---------------------------------------------------------------------------
# The schema policy read
# ---------------------------------------------------------------------------


def test_an_absent_attribute_and_a_real_policy_are_both_read_correctly() -> None:
    """The two shapes that are not failures: no attribute at all, and a real policy."""
    assert schema_error_policy(SimpleNamespace()) == DEFAULT_ERROR_POLICY
    policy = ErrorPolicy(message="Mine.")
    assert schema_error_policy(SimpleNamespace(error_policy=policy)) is policy


def test_an_unrecognized_carried_value_falls_back_to_the_masking_default() -> None:
    """A schema carrying something that is not an ``ErrorPolicy`` must not disable masking.

    The bypass attempt: whatever answers for ``error_policy`` on the schema, an
    unrecognized value reads back the package's masking-on default.
    """
    assert (
        schema_error_policy(SimpleNamespace(error_policy="not a policy")) is DEFAULT_ERROR_POLICY
    )
    assert (
        schema_error_policy(SimpleNamespace(error_policy=ResourcePolicy())) is DEFAULT_ERROR_POLICY
    )
    assert schema_error_policy(SimpleNamespace(error_policy=object())) is DEFAULT_ERROR_POLICY


# ---------------------------------------------------------------------------
# The masking helper's copy contract and the streamed-frame hook
# ---------------------------------------------------------------------------


def test_a_genuinely_empty_error_list_is_still_a_no_op() -> None:
    """An empty error list leaves nothing to mask, so the result itself comes back."""
    result = GraphQLExecutionResult(data={"ping": 1}, errors=[])

    assert mask_execution_result(result, DEFAULT_ERROR_POLICY) is result
    assert result.errors == []


def test_masking_returns_the_same_object_when_nothing_needed_masking() -> None:
    """Identity, so the caller can tell "nothing happened" without comparing lists."""
    deliberate = GraphQLError("Deliberate.", original_error=GraphQLError("Deliberate."))
    result = GraphQLExecutionResult(data=None, errors=[deliberate])

    assert mask_execution_result(result, DEFAULT_ERROR_POLICY) is result
    assert (
        mask_execution_result(
            GraphQLExecutionResult(data={"ping": 1}, errors=None),
            DEFAULT_ERROR_POLICY,
        ).errors
        is None
    )


def test_masking_leaves_the_original_result_holding_its_originals() -> None:
    """The helper hands back a COPY; each seam decides where the masked list goes.

    Until one adopts it, a caller holding the original reads ``original_error``
    unchanged.
    """
    original = GraphQLError(_SENSITIVE, original_error=ValueError(_SENSITIVE))
    result = GraphQLExecutionResult(data={"leaky": None}, errors=[original])

    masked = mask_execution_result(result, DEFAULT_ERROR_POLICY)

    assert masked is not result
    assert result.errors == [original]
    assert result.errors is not None
    assert isinstance(result.errors[0].original_error, ValueError)
    assert masked.data == {"leaky": None}
    assert masked.errors is not None
    assert masked.errors[0].message == DEFAULT_ERROR_POLICY.message


def test_one_stored_error_is_classified_once_for_every_row_it_fills(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its traceback grows with each raise, so reading it for each row costs rows squared."""
    classified: list[GraphQLError] = []
    classify = error_policy._is_unexpected

    def _count(error: GraphQLError) -> bool:
        classified.append(error)
        return classify(error)

    monkeypatch.setattr(error_policy, "_is_unexpected", _count)
    told = GraphQLError("Told.")
    leaked = ValueError(_SENSITIVE)
    errors = [
        located_error(original, None, ["rows", row, field])
        for row in range(25)
        for field, original in (("told", told), ("leaked", leaked))
    ]

    masked = mask_execution_result(
        GraphQLExecutionResult(data=None, errors=errors),
        DEFAULT_ERROR_POLICY,
    )

    assert len(classified) == 2
    assert masked.errors is not None
    messages = [error.message for error in masked.errors]
    assert messages == ["Told.", DEFAULT_ERROR_POLICY.message] * 25


@pytest.mark.parametrize("position", [0, 1], ids=["cause-first", "cause-last"])
def test_an_error_and_the_one_it_caused_keep_their_own_verdicts(position: int) -> None:
    """An error reported on its own is masked; a field that raised the same one is not.

    The first has the plain exception as its original, the second has the ``GraphQLError``
    its author wrote.
    """
    cause = GraphQLError("Written for the client.", original_error=ValueError(_SENSITIVE))
    field_error = located_error(cause, None, ["wrapped"])
    errors = [field_error]
    errors.insert(position, cause)

    masked = mask_execution_result(
        GraphQLExecutionResult(data=None, errors=errors),
        DEFAULT_ERROR_POLICY,
    )

    assert masked.errors is not None
    assert masked.errors.pop(position).message == DEFAULT_ERROR_POLICY.message
    assert masked.errors == [field_error]


def _executed(schema: GraphQLSchema, query: str) -> GraphQLExecutionResult:
    """Run ``query`` on a graphql-core schema, where a test needs a type Strawberry cannot declare."""
    return require_instance(
        call_method(graphql, "graphql_sync", schema, query),
        GraphQLExecutionResult,
    )


def _refuse_in_words(value: object) -> object:
    """Refuse a filled object literal in the author's own words, over the exception behind them."""
    if value == {"text": Undefined}:
        return value
    raise GraphQLError("Written for the client.", original_error=ValueError(_SENSITIVE))


def test_a_scalars_own_refusal_of_an_executing_argument_keeps_its_message() -> None:
    """The argument wrapper read for its cause is the one graphql-core builds, not the author's."""
    worded = GraphQLScalarType("Worded", coerce_input_value=_refuse_in_words)
    schema = GraphQLSchema(
        GraphQLObjectType(
            "Query",
            {"takes": GraphQLField(GraphQLString, args={"value": GraphQLArgument(worded)})},
        ),
    )
    result = _executed(schema, 'query ($v: String = "x") { takes(value: {text: $v}) }')

    assert mask_execution_result(result, DEFAULT_ERROR_POLICY) is result
    assert result.errors is not None
    [error] = result.errors
    assert error.message == "Argument 'value' has invalid value: Written for the client."


def _refuse_point(_fields: dict[str, object]) -> object:
    """Fail where graphql-core converts a coerced input object, outside its own ``except``."""
    raise ValueError(_SENSITIVE)


def test_an_error_built_over_a_nested_operations_coercion_failure_keeps_its_message() -> None:
    """The author's message stands though its traceback runs through argument coercion.

    A ``GraphQLError`` takes over the traceback of its ``original_error``, here that of an
    exception a nested operation met while graphql-core coerced an argument.
    """
    point = GraphQLInputObjectType(
        "Point",
        {"x": GraphQLInputField(GraphQLInt)},
        out_type=_refuse_point,
    )
    nested = GraphQLSchema(
        GraphQLObjectType(
            "Nested",
            {"at": GraphQLField(GraphQLString, args={"point": GraphQLArgument(point)})},
        ),
    )

    def _resolve(_root: object, info: GraphQLResolveInfo[object]) -> object:
        [failure] = _executed(nested, "{ at(point: {x: 1}) }").errors or []
        assert isinstance(failure.original_error, ValueError)
        raise GraphQLError(
            "Written for the client.",
            info.field_nodes,
            original_error=failure.original_error,
        )

    outer = GraphQLSchema(
        GraphQLObjectType("Query", {"nested": GraphQLField(GraphQLString, resolve=_resolve)}),
    )
    result = _executed(outer, "{ nested }")

    assert mask_execution_result(result, DEFAULT_ERROR_POLICY) is result
    assert result.errors is not None
    assert [error.message for error in result.errors] == ["Written for the client."]


def test_the_stream_hook_masks_a_frame_in_place_and_passes_an_incremental_frame() -> None:
    """``on_stream_result`` adopts the masked errors onto the frame it brackets.

    The hook cannot swap the frame ``Schema.stream`` yields, so a maskable frame is
    rewritten in place, while a later incremental-delivery frame, which has no flat
    error list, passes untouched. Per-frame masking on the wire is pinned at the
    consumer tier in ``tests/test_routers.py``.
    """
    leaked = GraphQLError(_SENSITIVE, original_error=ValueError(_SENSITIVE))
    maskable = StrawberryExecutionResult(data={"leaky": None}, errors=[leaked])
    incremental = SubsequentIncrementalExecutionResult(has_next=False)
    extension = DjangoErrorPolicyExtension()
    extension.execution_context = make_execution_context()

    assert [list(extension.on_stream_result(frame)) for frame in (incremental, maskable)] == [
        [None],
        [None],
    ]

    assert incremental == SubsequentIncrementalExecutionResult(has_next=False)
    assert maskable.errors is not None
    assert [error.message for error in maskable.errors] == [DEFAULT_ERROR_POLICY.message]
    assert maskable.errors[0].original_error is None


# ---------------------------------------------------------------------------
# The schema's return seam, over results no engine hands it
# ---------------------------------------------------------------------------


def test_the_return_seam_is_a_no_op_when_the_policy_is_disabled() -> None:
    """``error_policy={"enabled": False}`` reaches this seam like every other one."""
    schema = DjangoSchema(query=_Query, error_policy={"enabled": False})
    leaky = GraphQLError(_SENSITIVE, original_error=ValueError(_SENSITIVE))
    result = StrawberryExecutionResult(data=None, errors=[leaky])

    assert schema._masked_return(result) is result
    assert result.errors is not None
    assert result.errors[0].message == _SENSITIVE
