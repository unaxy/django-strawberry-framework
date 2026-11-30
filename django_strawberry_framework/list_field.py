"""``DjangoListField`` - non-Relay ``list[T]`` field for root Query fields.

Spec: ``docs/SPECS/spec-020-list_field-0_0_7.md``.
Extension spec: ``docs/SPECS/spec-050-list_field_arguments-0_0_15.md``.
"""

from __future__ import annotations

import functools
import inspect
from dataclasses import dataclass
from types import GenericAlias
from typing import TYPE_CHECKING, Literal, TypeVar, cast, get_args

import strawberry
from graphql import GraphQLError
from strawberry.types import Info
from typing_extensions import override

from .exceptions import ConfigurationError, DjangoStrawberryFrameworkError
from .optimizer.plans import has_random_term
from .registry import registry
from .resource_policy import (
    _cleanup_rejected_async_iterable,
    _windowed_rows,
    _windowed_rows_async,
    effective_bound,
    policy_from_info,
    validate_collection_bound,
    validate_trusted_flag,
)
from .types import DjangoType
from .types.base import _is_relay_shaped
from .utils import introspection
from .utils._narrowing import is_class, is_str
from .utils.connections import is_supplied, published_page_argument_name
from .utils.directives import validated_field_directives
from .utils.errors import coded_error_extensions
from .utils.execution_mode import async_execution, operation_is_async
from .utils.input_values import UNSET
from .utils.querysets import (
    ORDER_FROM_MODEL_DEFAULT,
    apply_sidecar_async,
    apply_sidecar_sync,
    apply_type_visibility_async,
    apply_type_visibility_sync,
    base_queryset,
    is_async_only_iterable,
    prepared_resolver_source,
    reject_async_iterable_in_sync_context,
    reject_awaitable_sync_source,
    reject_residual_async_source,
    require_orderset_class,
    selected_order,
)
from .utils.typing import is_async_callable

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine, Sequence

    from django.db import models
    from typing_extensions import Never

    from .orders.sets import OrderSet
    from .types.definition import DjangoTypeDefinition

__all__ = ("DjangoListField", "ListArgumentError")

_TargetT = TypeVar("_TargetT")

_ListArgumentReason = Literal[
    "negative",
    "non_integer",
    "order_required",
    "over_ceiling",
    "queryset_required",
]
_KNOWN_LIST_ARGUMENT_REASONS: frozenset[str] = frozenset(get_args(_ListArgumentReason))


def _validate_djangotype_target(
    target_type: object,
    resolver: object,
    *,
    field: str,
) -> DjangoTypeDefinition:
    """Run the shared DjangoType-target constructor guards for a field factory.

    Shared by ``DjangoListField``, ``DjangoConnectionField``, and the Relay node
    fields (via ``_validate_relay_djangotype_target``). ``field`` is the
    factory's public name
    (e.g. ``"DjangoListField"``) interpolated into the ``ConfigurationError``
    messages so each factory's errors name itself. These constructor-site
    checks fail at the line that wrote ``<field>(...)`` rather than at
    finalize-time.

    Order is load-bearing - each target-type check assumes the previous one
    passed. The class gate reads the value's real class
    (``utils/_narrowing.py::is_class``); the registration check accepts only a target the registry
    holds a definition for (``registry.py::TypeRegistry.get_definition``), so a
    Meta-less abstract base and a class the registry dropped are rejected here, at
    the line that constructed the field, instead
    of surfacing later as a Strawberry runtime-type error over an unrelated
    model. Rejection messages render the target through ``repr`` /
    ``utils/introspection.py::name``.

    Raises ``ConfigurationError`` on failure; returns the canonical
    ``DjangoTypeDefinition`` when every guard passes, so the Relay validator
    consumes the SAME read instead of a second registry read.
    The caller runs any factory-specific guards (e.g. the connection field's
    Relay-Node guard) AFTER this returns.
    """
    if not is_class(target_type):
        raise ConfigurationError(f"{field} requires a DjangoType class; got {target_type!r}.")
    if not issubclass(target_type, DjangoType):
        raise ConfigurationError(
            f"{field} requires a DjangoType subclass; got {introspection.name(target_type)}.",
        )
    definition = registry.get_definition(target_type)
    if definition is None:
        raise ConfigurationError(
            f"{field} target {introspection.name(target_type)} is not a registered DjangoType. "
            f"This usually means {introspection.name(target_type)} declares no `class Meta` "
            "(a Meta-less abstract base never registers a definition), or its definition "
            "was cleared.",
        )
    if resolver is not None and not callable(resolver):
        raise ConfigurationError(f"{field} resolver must be callable.")
    return definition


def _validate_relay_djangotype_target(
    target_type: type[object],
    resolver: object,
    *,
    field: str,
    relay_error_message: str,
) -> DjangoTypeDefinition:
    """Run the shared DjangoType-target guards plus the Relay-Node-shaped one.

    The Relay-shaped target guard shared by ``DjangoConnectionField`` and
    ``relay.py::_validate_node_target`` (which backs ``DjangoNodeField`` /
    ``DjangoNodesField``) -- single-sited. Delegates the base checks -
    including the registration check - to
    ``_validate_djangotype_target`` (with the call site's
    ``resolver`` seam), then rejects a non-Relay-Node-shaped target.
    ``_is_relay_shaped`` reads the declared ``Meta.interfaces`` (a
    Meta-declared ``relay.Node`` is in ``definition.interfaces`` before Phase
    2.5 injects it into ``__bases__``) OR direct ``relay.Node`` inheritance.
    The caller supplies the full ``relay_error_message`` so each factory keeps
    its own wording, and the same single definition read is returned onward so a
    factory can build its whole field from it without a second read.

    Reconsideration triggers: a new Relay-shape arm
    (``types/base.py::_is_relay_shaped`` owns the predicate), a
    registration-lookup change
    (``registry.py::TypeRegistry.get_definition`` owns it), or a
    guard reading ``DecodeResult`` statuses (row existence lives in the
    ``types/relay.py`` resolve defaults, relation-target existence in the
    finalizer audit - construction answers registered + shaped only).
    """
    # The definition comes back from the base validator's one read; the Relay
    # guard and the field build consume that same object.
    definition = _validate_djangotype_target(target_type, resolver, field=field)
    # The registry keys each definition by its own class, so ``origin`` is ``target_type``.
    if not _is_relay_shaped(definition.origin, definition.interfaces):
        raise ConfigurationError(relay_error_message)
    return definition


# basedpyright: ``GraphQLError.__init__`` calls ``super().__init__(message)``, which reaches
# ``BaseException.__init__`` through the package base (it defines no ``__init__``)
class ListArgumentError(GraphQLError, DjangoStrawberryFrameworkError):  # pyright: ignore[reportUnsafeMultipleInheritance]
    """An argument to ``DjangoListField`` was invalid or violated policy bounds.

    Dual-inherits ``GraphQLError`` (so Strawberry/GraphQL transport serializes it
    as an execution error with structured extensions) and
    ``DjangoStrawberryFrameworkError`` (so consumers can catch it alongside any
    other framework error).

    Every numeric value interpolated into the wording is an exact ``int`` the boundary
    admitted. A wire ``Int`` is a 32-bit value, and any int parsed from request text is
    within ``sys.get_int_max_str_digits()``, so its ``repr`` never raises.
    """

    def __init__(
        self,
        field: str,
        argument: str,
        reason: _ListArgumentReason,
        value: object = None,
        ceiling: int | None = None,
        order_argument: str | None = None,
    ) -> None:
        """Record which argument of ``field`` failed and why; ``reason`` must be a known reason."""
        if reason not in _KNOWN_LIST_ARGUMENT_REASONS:
            raise ValueError(f"Unknown ListArgumentError reason {reason!r}.")
        self.field: str = field
        self.argument: str = argument
        self.reason: _ListArgumentReason = reason
        self.ceiling: int | None = ceiling
        self.order_argument: str | None = order_argument
        self.value: object = value

        if reason == "non_integer":
            self.value = (
                introspection.text(value) if is_str(value) else introspection.describe(value)
            )
            msg = (
                f"Invalid argument {argument!r} on {field}: expected a non-negative "
                f"integer, got {self.value}."
            )
        elif reason == "negative":
            msg = (
                f"Invalid argument {argument!r} on {field}: expected a non-negative "
                f"integer, got {value!r}."
            )
        elif reason == "over_ceiling":
            msg = (
                f"Invalid argument {argument!r} on {field}: value {value!r} "
                f"exceeds the maximum allowed ceiling of {ceiling}."
            )
        elif reason == "order_required":
            if order_argument:
                ordering_phrase = f"via {order_argument!r} or model 'Meta.ordering'"
            else:
                ordering_phrase = "via model 'Meta.ordering'"
            msg = (
                f"Invalid argument {argument!r} on {field}: non-zero offset "
                f"({value!r}) requires an active ordering {ordering_phrase}."
            )
        elif reason == "queryset_required":
            msg = (
                f"Invalid argument {argument!r} on {field}: an ordering argument "
                "requires a QuerySet source."
            )
        detail: dict[str, object] = {"argument": argument, "reason": reason}
        if self.value is not None:
            detail["value"] = self.value
        if ceiling is not None:
            detail["ceiling"] = ceiling

        super().__init__(msg, extensions=coded_error_extensions("LIST_ARGUMENT_INVALID", **detail))

    @override
    def __reduce__(self) -> tuple[object, ...]:
        """Preserve constructor arguments and instance state across pickle roundtrips."""
        return (
            type(self),
            (
                self.field,
                self.argument,
                self.reason,
                self.value,
                self.ceiling,
                self.order_argument,
            ),
            vars(self),  # the exception's own pickle state, read by its own __reduce__
        )


# ``slots=True`` is deliberately absent: combined with ``frozen=True`` the
# dataclass-generated ``__setattr__`` closes over the pre-slots class, so an
# undeclared attribute raises ``TypeError`` from ``super()`` instead of the
# ``FrozenInstanceError`` every other write path raises.
@dataclass(frozen=True)
class _ListArguments:
    offset: int | None
    limit: int | None
    order_by: object
    order_by_supplied: bool


def _checked_bound(
    field_name: str,
    info: Info[object, object],
    argument: str,
    value: object,
    ceiling: int,
) -> int:
    """Return ``value`` when it is an exact ``int`` in ``0..ceiling``; raise the typed rejection.

    Rejections name the argument as the executing schema published it
    (``utils/connections.py::published_page_argument_name``), read only on the
    error path.
    """
    reason: _ListArgumentReason
    if type(value) is not int:
        reason, shown = "non_integer", introspection.describe(value)
    elif value < 0:
        reason, shown = "negative", value
    elif value > ceiling:
        reason, shown = "over_ceiling", value
    else:
        return value
    raise ListArgumentError(
        field_name,
        published_page_argument_name(info, argument),
        reason=reason,
        value=shown,
        ceiling=ceiling if reason == "over_ceiling" else None,
    )


def _normalize_list_arguments(
    field_name: str,
    info: Info[object, object],
    max_rows: int | None,
    *,
    trusted_max_rows: bool,
    offset: object = None,
    limit: object = None,
    order_by: object = UNSET,
) -> _ListArguments:
    """Normalize and validate pagination arguments against effective resource policy ceilings.

    ``offset`` and ``limit`` must each be an EXACT ``int``. GraphQL's own ``Int``
    coercion always supplies one, so the exactness costs a wire request nothing;
    what it closes is the direct call the spec also promises to keep typed. An
    ``int`` SUBCLASS would otherwise reach the range comparisons and the error
    rendering below, running its ``__lt__`` / ``__gt__`` / ``__format__`` inside
    the argument boundary and replacing the typed rejection with whatever that
    consumer hook raised. Everything that is not exactly an ``int`` -- ``bool``
    included, which is a subclass -- takes the ``non_integer`` arm and renders
    through ``introspection.describe``.

    Delegation guarantee:
        While offset and limit are validated here (integer type, non-negative, and limit
        within the effective ceiling), order_by structure and semantics are delegated to
        the target DjangoType's OrderSet (or to Strawberry's schema-level input validation
        when executed over GraphQL). Direct callers supplying non-null order_by to a target
        without an OrderSet are caught by
        ``django_strawberry_framework/utils/querysets.py::require_orderset_class``
        at pipeline execution time.
    """
    offset_supplied = is_supplied(offset)
    limit_supplied = is_supplied(limit)
    order_by_supplied = is_supplied(order_by)
    any_argument_supplied = offset_supplied or limit_supplied or order_by_supplied

    norm_offset = None if not offset_supplied else offset
    norm_limit = None if not limit_supplied else limit
    norm_order_by = None if not order_by_supplied else order_by

    if not any_argument_supplied:
        return _ListArguments(offset=None, limit=None, order_by=None, order_by_supplied=False)

    policy = policy_from_info(info)
    if norm_offset is not None:
        norm_offset = _checked_bound(field_name, info, "offset", norm_offset, policy.max_list_rows)
    if norm_limit is not None:
        norm_limit = _checked_bound(
            field_name,
            info,
            "limit",
            norm_limit,
            effective_bound(policy.max_list_rows, max_rows, trusted=trusted_max_rows),
        )

    return _ListArguments(
        offset=norm_offset,
        limit=norm_limit,
        order_by=norm_order_by,
        order_by_supplied=order_by_supplied,
    )


def _synthesized_list_signature(
    orderset_class: type[OrderSet] | None,
) -> tuple[inspect.Signature, dict[str, object]]:
    """Build the resolver ``__signature__`` and ``__annotations__`` for DjangoListField.

    Carries ``offset`` and ``limit`` arguments, plus conditional ``order_by`` when
    the field captured an ``OrderSet`` for its target. The return annotation is left empty
    (``inspect.Signature.empty``) and omitted from annotations so the outer class attribute
    annotation retains sole ownership of outer nullability (``list[T]`` vs ``list[T] | None``).

    ``orderset_class`` is the field's ONE selected class, read from the single
    definition the target validator returned; the SDL published here and the
    class the resolver dispatches through are therefore the same object by
    construction.
    """
    params: list[inspect.Parameter] = [
        *_RESERVED_RESOLVER_PARAMETERS,
        inspect.Parameter(
            "offset",
            inspect.Parameter.KEYWORD_ONLY,
            default=None,
            annotation=int | None,
        ),
        inspect.Parameter(
            "limit",
            inspect.Parameter.KEYWORD_ONLY,
            default=None,
            annotation=int | None,
        ),
    ]
    annotations: dict[str, object] = {"info": Info, "offset": int | None, "limit": int | None}

    if orderset_class is not None:
        order_parameter, annotations["order_by"] = _order_by_parameter(orderset_class)
        params.append(order_parameter)

    return inspect.Signature(params, return_annotation=inspect.Signature.empty), annotations


#: The ``root`` / ``info`` parameters every synthesized field resolver opens with.
#: Strawberry binds the source value to ``root`` and the resolver ``Info`` to ``info``
#: without publishing either as a GraphQL argument.
_RESERVED_RESOLVER_PARAMETERS: tuple[inspect.Parameter, ...] = (
    inspect.Parameter("root", inspect.Parameter.POSITIONAL_OR_KEYWORD, default=None),
    inspect.Parameter("info", inspect.Parameter.KEYWORD_ONLY, annotation=Info),
)


def _order_by_parameter(orderset_class: type[OrderSet]) -> tuple[inspect.Parameter, object]:
    """Return the optional ``order_by`` resolver parameter and its annotation.

    The one ``orderBy:`` argument shape, ``list[<OrderSet input>] | None``, the list and
    connection fields publish for a target declaring ``Meta.orderset_class``.
    """
    from .orders import order_input_type  # noqa: PLC0415 - keeps orders/filters out of the root graph

    annotation = GenericAlias(list, (order_input_type(orderset_class),)) | None
    parameter = inspect.Parameter(
        "order_by",
        inspect.Parameter.KEYWORD_ONLY,
        default=None,
        annotation=annotation,
    )
    return parameter, annotation


def _is_model_default_ordering_active(queryset: models.QuerySet[models.Model]) -> bool:
    """Return True when the model's own ``Meta.ordering`` is the order Django will compile.

    The selection is ``utils/querysets.py::selected_order``, the compiler's own
    one-collection choice: the model default counts only when no ``extra`` or
    explicit ordering supersedes it and ``query.default_ordering`` stands.
    Grouping suppresses the default for the same reason ``QuerySet.ordered``
    does: an aggregate query does not carry the model's row order. The property
    itself is not read, because it answers ``True`` for an ``EmptyQuerySet``
    whatever the query carries.
    """
    query = queryset.query
    source, _terms = selected_order(query, queryset.model)
    return source == ORDER_FROM_MODEL_DEFAULT and not query.group_by


def _order_required_error(
    info: Info[object, object],
    offset: int,
    orderset_class: type[OrderSet] | None,
) -> ListArgumentError:
    """Return the ``order_required`` rejection of a positive ``offset`` no active order backs."""
    order_argument = (
        published_page_argument_name(info, "order_by", "orderBy")
        if orderset_class is not None
        else ""
    )
    return ListArgumentError(
        info.field_name,
        published_page_argument_name(info, "offset"),
        reason="order_required",
        value=offset,
        order_argument=order_argument,
    )


def _build_non_queryset_rejection_error(
    args_record: _ListArguments,
    info: Info[object, object],
    *,
    orderset_class: type[OrderSet] | None = None,
) -> ListArgumentError | None:
    if args_record.order_by_supplied:
        return ListArgumentError(
            info.field_name,
            published_page_argument_name(info, "order_by", "orderBy"),
            reason="queryset_required",
        )
    if args_record.offset is not None and args_record.offset > 0:
        return _order_required_error(info, args_record.offset, orderset_class)
    return None


async def _handle_non_queryset_rejections_async(
    source: object,
    args_record: _ListArguments,
    info: Info[object, object],
    *,
    orderset_class: type[OrderSet] | None = None,
) -> None:
    """Reject a non-queryset source, closing an async-only one before the rejection raises.

    spec-050 Decision 8 promises a rejected async-only source is never advanced and is
    closed when possible.
    """
    err = _build_non_queryset_rejection_error(args_record, info, orderset_class=orderset_class)
    if err is not None:
        if is_async_only_iterable(source):
            await _cleanup_rejected_async_iterable(source)
        raise err


def _check_nonzero_offset_guard(
    queryset: models.QuerySet[models.Model],
    args_record: _ListArguments,
    orderset_class: type[OrderSet] | None,
    info: Info[object, object],
) -> None:
    """Refuse a positive ``offset`` unless a visible, non-random order backs the window.

    The order must come from a source the request can name: active ``OrderSet``
    terms the consumer supplied, or the model's own still-effective
    ``Meta.ordering`` (``_is_model_default_ordering_active``). An order the
    resolver or a ``get_queryset`` hook alone put on the queryset does not
    count. With neither in effect the rows the offset skips are whichever rows
    the database returned first.

    The empty-queryset allowance lives inside the active-input branch alone.
    Django reports ``ordered`` True for an ``EmptyQuerySet`` whatever it carries,
    so an empty window supplied with active terms rides through on an order that
    orders nothing, while a request with no active input and no effective model
    ordering is refused whether its queryset is empty or not.

    The order Django will compile (``utils/querysets.py::selected_order``) must
    also draw none of its terms at random
    (``optimizer/plans.py::has_random_term``): ``"?"`` or ``Random()``, alone or
    mixed with other terms, behind an alias, under a composition, in a predicate
    or through a relation's ``Meta.ordering``, is a new permutation on each of the
    queries an offset window spans. Only those Django spellings are recognized and
    nothing else about a term is judged; a stable tiebreak is the consumer's to
    supply.
    """
    if args_record.offset is None or args_record.offset <= 0:
        return
    has_active_input = (
        args_record.order_by_supplied
        and orderset_class is not None
        and orderset_class._input_has_active_terms(args_record.order_by)
        and queryset.ordered
    )
    if not has_active_input and not _is_model_default_ordering_active(queryset):
        raise _order_required_error(info, args_record.offset, orderset_class)
    _source, terms = selected_order(queryset.query, queryset.model)
    if has_random_term(terms, queryset):
        raise _order_required_error(info, args_record.offset, orderset_class)


#: The ``SyncMisuseError`` recourse ``_execute_queryset_pipeline_sync`` appends when
#: the target's ``get_queryset`` is ``async def``: the field is driven by the
#: synchronous executor, and the asynchronous one awaits the same hook on every
#: resolver shape.
_LIST_FIELD_ASYNC_RECOURSE = (
    "A DjangoListField runs its synchronous pipeline under schema.execute_sync(), "
    "which cannot await an async get_queryset hook; run the operation with await "
    "schema.execute() (or the async view), or redefine get_queryset as a sync method."
)


def _execute_queryset_pipeline_sync(
    target_type: type[DjangoType],
    source: models.QuerySet[models.Model, object],
    info: Info[object, object],
    args_record: _ListArguments,
    max_rows: int | None,
    *,
    trusted_max_rows: bool,
    model: type[models.Model],
    orderset_class: type[OrderSet] | None,
) -> object:
    queryset = apply_type_visibility_sync(
        target_type,
        source,
        info,
        async_recourse=_LIST_FIELD_ASYNC_RECOURSE,
        model=model,
    )
    if args_record.order_by_supplied:
        queryset = apply_sidecar_sync(
            require_orderset_class(target_type, orderset_class),
            queryset,
            args_record.order_by,
            info,
            model=model,
        )

    _check_nonzero_offset_guard(queryset, args_record, orderset_class, info)

    return _windowed_rows(
        queryset,
        info,
        max_rows,
        trusted=trusted_max_rows,
        offset=args_record.offset,
        requested_limit=args_record.limit,
    )


async def _execute_queryset_pipeline_async(
    target_type: type[DjangoType],
    source: models.QuerySet[models.Model, object],
    info: Info[object, object],
    args_record: _ListArguments,
    max_rows: int | None,
    *,
    trusted_max_rows: bool,
    model: type[models.Model],
    orderset_class: type[OrderSet] | None,
) -> object:
    queryset = await apply_type_visibility_async(target_type, source, info, model=model)
    if args_record.order_by_supplied:
        queryset = await apply_sidecar_async(
            require_orderset_class(target_type, orderset_class),
            queryset,
            args_record.order_by,
            info,
            model=model,
        )

    _check_nonzero_offset_guard(queryset, args_record, orderset_class, info)

    return _windowed_rows(
        queryset,
        info,
        max_rows,
        trusted=trusted_max_rows,
        offset=args_record.offset,
        requested_limit=args_record.limit,
    )


def DjangoListField(  # noqa: N802 - PascalCase for graphene-django parity
    target_type: type[_TargetT],
    *,
    resolver: Callable[..., object] | None = None,
    description: str | None = None,
    deprecation_reason: str | None = None,
    directives: Sequence[object] = (),
    max_rows: int | None = None,
    trusted_max_rows: bool = False,
) -> list[_TargetT]:
    """Build a non-Relay ``list[T]`` root Query field bound to a ``DjangoType``.

    The declared return type is the value the field resolves to, not the object
    returned: at run time this returns a ``StrawberryField``. The annotation states
    the resolved value, as ``strawberry.field``'s own overloads do, so a consumer's
    class-body ``rows: list[T] = DjangoListField(T)`` (or ``list[T] | None``)
    type-checks.

    Outer nullability comes from the class-attribute annotation: ``list[T]`` renders
    ``[T!]!`` and ``list[T] | None`` renders ``[T!]``. The default resolver pulls
    ``model._default_manager.all()`` and applies the target type's ``get_queryset``
    visibility hook in sync and async contexts. A custom ``resolver=`` overrides
    the default body; when its return value is a ``Manager`` or ``QuerySet``, the
    wrapper applies ``get_queryset``.

    Argument surface:
    - Every ``DjangoListField`` publishes nullable optional ``offset`` and ``limit``
      arguments (GraphQL ``Int``).
    - When the target ``DjangoType`` declares ``Meta.orderset_class``, a typed
      ``orderBy`` argument is conditionally published. Targets without an orderset
      publish only ``offset`` and ``limit``.
    - Wire argument names follow the active schema naming converter (by default
      camelCase ``offset``, ``limit``, ``orderBy``; with ``auto_camel_case=False``,
      ``order_by``).

    Ordering contract (strictly ordered offset):
    A ``DjangoListField`` provides ordered-offset paging, NOT stable or repeatable
    pagination. An active order fixes the sort expression, not which of two tied rows
    falls on either side of a page boundary. Unlike Relay connection fields, which
    make their order total (appending a primary-key tiebreaker unless the order
    already ends in a unique column), flat lists inject no tiebreaker and no
    ``DISTINCT``. Consumers wanting deterministic pagination across pages with
    duplicate values must add a unique final term to the ordering themselves.

    Non-zero offset precondition:
    A published ``offset`` argument is a runtime precondition rather than a per-field
    capability claim. Usable only where an order source exists, ``offset > 0``
    requires a materially active order on the post-visibility queryset -- either a
    supplied ``orderBy`` with surviving non-null ordering terms, or a still-effective
    model ``Meta.ordering`` -- and that order must draw none of its terms at random.
    An order a resolver or ``get_queryset`` hook applied is not an order source. On a
    target with neither ``Meta.orderset_class`` nor still-effective model
    ``Meta.ordering``, positive offset values permanently raise ``ListArgumentError``
    with ``reason="order_required"``.

    Row bounds and ceilings:
    Every ``DjangoListField`` is bounded. The effective row bound is the minimum of
    the client ``limit``, the field's ``max_rows``, and the request
    ``ResourcePolicy.max_list_rows`` (with ``trusted_max_rows=True`` permitting
    field-declared widening). Client ``offset`` is bounded by the request's
    ``ResourcePolicy.max_list_rows``. Both ceilings are accepted-coordinate ceilings,
    not physical database scan budgets. Exceeding either ceiling raises
    ``ListArgumentError`` with ``reason="over_ceiling"``.

    Async execution:
    Under asynchronous execution the field returns its final sliced queryset unevaluated,
    and graphql-core's list completion fetches its rows through ``QuerySet.__aiter__``,
    off the event loop, after the root optimizer has planned it.

    Optimizer cooperation rides the root-gated optimizer extension hook, so
    root-position list selections receive automatic select_related / prefetch_related
    / only planning.
    """
    if max_rows is not None:
        validate_collection_bound(max_rows, field="DjangoListField max_rows")
    validate_trusted_flag(trusted_max_rows, field="DjangoListField trusted_max_rows")
    # ONE definition read for the whole field: the validator's read is what the
    # signature, the SDL, the default seed, both visibility seals, and every
    # resolver dispatch below run on.
    definition = _validate_djangotype_target(target_type, resolver, field="DjangoListField")
    # The registry keys each definition by its own class, so ``origin`` is ``target_type``.
    node_type = definition.origin
    target_model = definition.model
    orderset_class = definition.orderset_class
    directives = validated_field_directives("DjangoListField", directives)

    # Factory-site async commitment (spec-020 Decision 3; spec-020 Decision 2
    # "Async-detection asymmetry - intentional, not a harmonization candidate"):
    # ``_default`` reads the operation's executor per call
    # (``utils/execution_mode.py::async_execution``) so the same factory output
    # dispatches correctly under both ``schema.execute_sync`` and
    # ``await schema.execute``. The consumer-wrapper branch below commits
    # per-construction via ``is_async_callable(user_resolver)`` (contract in
    # ``utils/typing.py::is_async_callable``) because Strawberry inspects the
    # resolver signature once at schema construction and freezes the
    # sync-vs-async handling.
    #
    # That commitment is per-RESOLVER, not per-request, so the sync wrapper is
    # the one that runs when a sync consumer resolver is executed under the
    # asynchronous executor - and on that path it returns a value graphql-core
    # completes asynchronously rather than a finished list: the queryset branch
    # returns ``_execute_queryset_pipeline_async``'s coroutine, exactly as
    # ``_default`` does, and the async-only-iterable branch returns
    # ``_resolve_async_iterable``'s coroutine, which the field executor awaits.
    # Neither is a slip. The alternative is running the ordering sidecar's
    # permission checks, ORM iteration or an async generator from a sync frame
    # on the event-loop thread, which is what the async pipeline exists to
    # avoid. Code reaching past the executor to ``field.base_resolver`` under a
    # running loop owes the return value the same completion the executor gives
    # it.
    # One binding of the field's closed-over pipeline arguments for every resolver shape.
    def normalize(info: Info[object, object], arguments: dict[str, object]) -> _ListArguments:
        return _normalize_list_arguments(
            info.field_name,
            info,
            max_rows,
            trusted_max_rows=trusted_max_rows,
            **arguments,
        )

    pipeline_async = functools.partial(
        _execute_queryset_pipeline_async,
        node_type,
        max_rows=max_rows,
        trusted_max_rows=trusted_max_rows,
        model=target_model,
        orderset_class=orderset_class,
    )
    pipeline_sync = functools.partial(
        _execute_queryset_pipeline_sync,
        node_type,
        max_rows=max_rows,
        trusted_max_rows=trusted_max_rows,
        model=target_model,
        orderset_class=orderset_class,
    )

    def _run_pipeline(
        source: models.QuerySet[models.Model, object],
        info: Info[object, object],
        args_record: _ListArguments,
    ) -> object:
        # The pipeline colored by the executor driving this call.
        pipeline = pipeline_async if async_execution() else pipeline_sync
        return pipeline(source, info, args_record)

    if resolver is None:

        def _default(
            root: object = None,
            *,
            info: Info[object, object],
            **arguments: object,
        ) -> object:
            # The published signature carries ``root``; the default reads the model instead.
            del root
            args_record = normalize(info, arguments)
            return _run_pipeline(base_queryset(target_model), info, args_record)

        wrapped = _default
    else:
        user_resolver = resolver

        async def _resolve_async_iterable(
            source: object,
            info: Info[object, object],
            args_record: _ListArguments,
        ) -> object:
            await _handle_non_queryset_rejections_async(
                source,
                args_record,
                info,
                orderset_class=orderset_class,
            )
            return await _windowed_rows_async(
                source,
                info,
                max_rows,
                trusted=trusted_max_rows,
                offset=args_record.offset,
                requested_limit=args_record.limit,
            )

        # Each wrapper is built in its own scope: one is a coroutine function and the
        # other is not, and both keep ``_wrap`` as the resolver name Strawberry reads.
        def _async_wrap(
            async_resolver: Callable[..., Coroutine[object, Never, object]],
        ) -> Callable[..., object]:

            async def _wrap(
                root: object = None,
                *,
                info: Info[object, object],
                **arguments: object,
            ) -> object:
                args_record = normalize(info, arguments)
                prepared = prepared_resolver_source(
                    await async_resolver(root, info),
                    node_type,
                    async_guard=reject_residual_async_source,
                )
                if prepared[1] is True:
                    return await pipeline_async(prepared[0], info, args_record)
                return await _resolve_async_iterable(prepared[0], info, args_record)

            return _wrap

        def _sync_wrap() -> Callable[..., object]:

            def _wrap(
                root: object = None,
                *,
                info: Info[object, object],
                **arguments: object,
            ) -> object:
                args_record = normalize(info, arguments)
                source = user_resolver(root, info)
                if is_async_only_iterable(source):
                    reject_async_iterable_in_sync_context(
                        source,
                        flavor_noun="DjangoListField",
                        async_executor=operation_is_async(),
                    )
                    return _resolve_async_iterable(source, info, args_record)
                prepared = prepared_resolver_source(
                    source,
                    node_type,
                    async_guard=reject_awaitable_sync_source,
                )
                if prepared[1] is True:
                    return _run_pipeline(prepared[0], info, args_record)
                rejection = _build_non_queryset_rejection_error(
                    args_record,
                    info,
                    orderset_class=orderset_class,
                )
                if rejection is not None:
                    raise rejection
                return _windowed_rows(
                    prepared[0],
                    info,
                    max_rows,
                    trusted=trusted_max_rows,
                    offset=args_record.offset,
                    requested_limit=args_record.limit,
                )

            return _wrap

        wrapped = _async_wrap(user_resolver) if is_async_callable(user_resolver) else _sync_wrap()

    signature, annotations = _synthesized_list_signature(orderset_class)
    wrapped.__signature__ = signature
    wrapped.__annotations__ = annotations

    # The field object stands in for the value it resolves to (see the docstring).
    return cast(
        "list[_TargetT]",
        strawberry.field(
            resolver=wrapped,
            description=description,
            deprecation_reason=deprecation_reason,
            directives=directives,
        ),
    )
