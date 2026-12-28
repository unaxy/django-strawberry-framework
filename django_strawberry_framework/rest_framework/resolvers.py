"""The sync + async serializer-mutation resolver pipeline.

The DRF-serializer write runtime. The order is (spec-039 Decision 8):

    (update) locate -> authorize -> decode -> construct -> validate
            -> write -> re-fetch -> payload

``mutations/resolvers.py::run_write_pipeline_sync`` owns that order, the transaction, the locate,
the re-fetch and the payload for every write flavor. This module supplies the serializer's
``decode_step`` and ``write_step``. The async path runs the same sync body in one ``sync_to_async``
call (``DjangoMutation.resolve_async``).

- **Authorize runs BEFORE the relation decode.** The decode issues visibility-scoped
  ``get_queryset`` queries, so decoding first would let an unauthorized caller probe related-object
  visibility by id.
- **The decode is keyed by DECLARED serializer field name**, the key DRF reads, and an upload goes
  into ``data`` like any other value. The specs stashed at bind
  (``mutation_cls._input_field_specs``) carry each relation's target model, so the decode never
  reads the serializer's field set. A hidden, wrong-model or uncoercible id is a ``FieldError``
  keyed to the GraphQL name the client sent.
- **A relation ``GlobalID`` is decoded against the target type's RECORDED strategy**, never a live
  settings read.
- **The framework owns ``data``, ``instance``, ``partial``, ``context["request"]`` and
  ``context["write_alias"]``.** ``get_serializer_kwargs`` only adds constructor kwargs
  (``_serializer_kwargs``).
- **``serializer.save()`` runs exactly once, in a savepoint of its own**, rolled back before a save
  failure becomes a ``FieldError``, so a ``save()`` that wrote rows and then raised leaves none of
  them.
- **The re-fetch adds no ``.only(...)``** to a queryset that carries none (the optimizer's
  operation gate, spec-035 Decision 4) and skips the visibility filter (spec-039 Decision 9).
"""

from __future__ import annotations

import copy
import functools
import threading
from contextlib import contextmanager
from typing import TYPE_CHECKING, TypeGuard, TypeVar, cast

from django.db import transaction
from django.db.models import ForeignKey, Model, QuerySet
from django.db.models.signals import post_save
from rest_framework import serializers
from rest_framework.exceptions import ErrorDetail
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.settings import api_settings
from rest_framework.validators import (
    BaseUniqueForValidator,
    UniqueTogetherValidator,
    UniqueValidator,
)

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.mutations.resolvers import (
    StepFailure,
    make_resolver_entry,
    run_write_pipeline_sync,
    save_or_field_errors,
)
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    is_dict,
    is_list,
    is_mapping,
    is_real_instance,
    is_str,
    list_of,
    pk_of,
    read_attr,
    require,
)
from django_strawberry_framework.utils.errors import (
    FIELD_ERROR_CODE_INVALID,
    FIELD_ERROR_CODE_TRUNCATED,
    NON_FIELD_ERROR_KEY,
    UNBINDABLE_TEMPORAL_MESSAGE,
    FieldError,
    build_error_key_map,
    empty_validation_error,
    field_error,
    join_error_path,
    rekey_error_segment,
    save_time_error_key_map,
    unstorable_value,
    unstorable_value_errors,
)
from django_strawberry_framework.utils.inputs import (
    RELATION_MULTI,
    RELATION_SINGLE,
    published_input_specs,
)
from django_strawberry_framework.utils.permissions import request_from_info
from django_strawberry_framework.utils.querysets import (
    is_manager,
    linkable_rows,
    related_visibility_queryset,
    sync_pipeline_recourse,
)
from django_strawberry_framework.utils.relations import (
    is_model_class,
    written_model_field,
)
from django_strawberry_framework.utils.typing import _FieldAny, call_forwarded, object_result
from django_strawberry_framework.utils.write_transaction import (
    base_locked_queryset,
    conflict_error,
    pin_write_queryset,
    pinned_write_alias,
    pipeline_write_phase,
    pks_match,
    require_write_pipeline,
)
from django_strawberry_framework.utils.write_values import (
    decode_field_handlers,
    decode_provided_fields,
    decode_visible_relation,
    decode_visible_relation_ids,
    decoded_into,
    hidden_carrier_errors,
    refused_null_errors,
    refused_save,
)

from .accessors import (
    bound_fields,
    child_relation_of,
    is_drf_field,
    list_child_of,
    serializer_errors,
    validated_data_of,
)
from .hook_context import SerializerHookContext
from .inputs import (
    _is_serializer_class,
)
from .serializer_converter import (
    NESTED_MULTI,
    NESTED_SINGLE,
    nested_serializer_child,
)
from .validator_guard import guard_uniqueness_validator

if TYPE_CHECKING:
    import datetime
    from collections.abc import Generator, Iterable, Iterator, Mapping, Sequence
    from typing import Protocol, TypeAlias

    from django.db import models
    from strawberry.types import Info

    from django_strawberry_framework.mutations.resolvers import _SyncResolverEntry
    from django_strawberry_framework.utils.errors import ErrorKeyMap
    from django_strawberry_framework.utils.inputs import InputFieldSpec
    from django_strawberry_framework.utils.typing import ConcreteField

    from .serializer_converter import DRFField, DRFSerializer
    from .sets import SerializerMutation

    # One ``post_save`` witness record: (instance, pk at write, created, alias).
    _WrittenRow: TypeAlias = tuple[models.Model, object, bool, str | None]

    class _Saving(Protocol):
        """A bound serializer as far as ``save()`` goes: it returns what ``create()`` / ``update()`` did."""

        def save(self, **kwargs: object) -> object: ...

    class _DateTimeToInternal(Protocol):
        """A ``DateTimeField``'s ``to_internal_value``, as the overflow translation wraps it."""

        def __call__(self, value: datetime.datetime | str) -> datetime.datetime: ...

    class _ToInternal(Protocol):
        """A field's ``to_internal_value``, as the storability hold wraps it."""

        def __call__(self, data: object) -> object: ...

    class _RowSource(Protocol):
        """A validator's ``queryset``: a queryset or a manager, either of which ``all()`` re-reads."""

        def all(self) -> QuerySet[models.Model, object]: ...

    class _QuerysetValidator(Protocol):
        """A DRF validator that reads the database through a ``queryset`` (``UniqueValidator`` and kin)."""

        queryset: _RowSource


#: One serializer's validators, kept in their own type through the queryset pinning.
_ValidatorT = TypeVar("_ValidatorT")


# Appended to the ``SyncMisuseError`` an ``async def get_queryset`` raises here: the whole pipeline
# runs synchronously (in one ``sync_to_async`` worker on the async surface), so it is never
# awaited.
_SERIALIZER_ASYNC_RECOURSE = sync_pipeline_recourse("serializer mutation")


# The serializer coloring of the shared single-relation spine. An explicit ``None`` passes through
# so the serializer's own validation decides; a visible id becomes the pk DRF's
# ``PrimaryKeyRelatedField`` expects.
_decode_relation_single = functools.partial(
    decode_visible_relation,
    async_recourse=_SERIALIZER_ASYNC_RECOURSE,
    skip=lambda candidate: candidate is None,
    project=pk_of,
)


def _decode_relation_multi(
    values: object,
    *,
    graphql_name: str,
    related_model: type[models.Model],
    key_attname: str | None,
    info: Info[object, object],
) -> tuple[list[object] | None, FieldError | None]:
    """Decode an M2M ``list[<id>]`` to visible pks in ONE batched visibility query.

    The serializer coloring of ``utils/write_values.py::decode_visible_relation_ids``: a hidden, a
    missing and a ``NULL``-keyed member are the same field-keyed relation error (no existence
    leak). An explicit ``None`` (the whole list) is passed through so the serializer's own
    validation decides; an empty list is a valid clear.
    """
    if values is None:
        return None, None
    return decode_visible_relation_ids(
        values,
        graphql_name=graphql_name,
        related_model=related_model,
        info=info,
        async_recourse=_SERIALIZER_ASYNC_RECOURSE,
        key_attname=key_attname,
        # The pk a ``PrimaryKeyRelatedField`` resolves, not the key the relation stores.
        project=lambda pk, _key: pk,
    )


def _nested_specs_of(spec: InputFieldSpec) -> tuple[InputFieldSpec, ...]:
    """Return a nested kind's recorded nested reverse map.

    ``nested_specs`` is optional on the shared ``InputFieldSpec`` because only the
    serializer's ``nested_single`` / ``nested_multi`` kinds record one; a nested
    kind's spec always carries it, and a spec recording none raises ``TypeError``.
    """
    nested = spec.nested_specs
    if nested is None:
        raise TypeError(
            f"input field spec {spec.input_attr!r} ({spec.kind}) records no nested specs",
        )
    return nested


def _decode_input_object(
    specs: Iterable[InputFieldSpec],
    data: object,
    info: Info[object, object],
    *,
    path_prefix: str = "",
) -> tuple[dict[str, object], FieldError | None]:
    """Decode ONE strawberry input dataclass into a serializer-field-keyed dict.

    Each provided field (``UNSET`` is skipped) is routed by its spec's ``kind`` to
    ``result[spec.target_name]``, the DECLARED serializer field name, which DRF maps to ``source``
    itself. ``utils/write_values.py::decode_provided_fields`` walks the input and
    ``decode_field_handlers`` supplies the scalar, relation and file handlers; an ``Upload`` lands
    in the same dict as any other value. A nested field recurses with ``spec.nested_specs``, so a
    nested relation is visibility-checked and nested text preflighted exactly like a top-level one.

    ``path_prefix`` is the dotted GraphQL path of the enclosing nested field (empty at the top), so
    a decode ``FieldError`` is keyed to its FULL path (``shelves.0.altBranches``), not just the
    leaf name. The first ``FieldError`` ends the decode.
    """
    if data is None:
        return {}, None
    provided_data: dict[str, object] = {}

    def _field_path(spec: InputFieldSpec) -> str:
        return join_error_path(path_prefix, spec.graphql_name)

    nested = decoded_into(
        provided_data,
        lambda spec, value: _decode_nested(spec, value, info, path_prefix=_field_path(spec)),
    )
    handlers, scalar_handler = decode_field_handlers(
        provided_data,
        info=info,
        single=_decode_relation_single,
        multi=_decode_relation_multi,
        field_name=_field_path,
        extra_handlers={NESTED_SINGLE: nested, NESTED_MULTI: nested},
    )
    error = decode_provided_fields(
        specs,
        data,
        handlers=handlers,
        scalar_handler=scalar_handler,
    )
    if error is not None:
        return {}, error
    return provided_data, None


def _decode_nested(
    spec: InputFieldSpec,
    value: object,
    info: Info[object, object],
    *,
    path_prefix: str,
) -> tuple[object, FieldError | None]:
    """Recursively decode a nested input value into nested serializer-keyed data.

    A single nested input gives one decoded dict; a ``NESTED_MULTI`` list gives a list of them,
    each keyed under its index in the path (``shelves.0``). An explicit ``None`` passes through so
    the serializer's own validation decides. The first ``FieldError`` ends the decode. The parent
    serializer's ``create()`` / ``update()`` writes the nested data: the framework never saves a
    nested relation.
    """

    def _decode_one(item: object, path: str) -> tuple[object, FieldError | None]:
        if item is None:
            return None, None
        decoded, error = _decode_input_object(_nested_specs_of(spec), item, info, path_prefix=path)
        return (decoded if error is None else None), error

    if value is None or spec.kind != NESTED_MULTI:
        return _decode_one(value, path_prefix)
    decoded_items: list[object] = []
    for index, item in enumerate(list_of(value)):
        decoded, error = _decode_one(item, join_error_path(path_prefix, str(index)))
        if error is not None:
            return None, error
        decoded_items.append(decoded)
    return decoded_items, None


def serializer_errors_to_field_errors(errors: object, key_map: ErrorKeyMap) -> list[FieldError]:
    """Flatten nested DRF validation errors into the shared ``FieldError`` envelope depth-first.

    One ``FieldError`` per leaf path, its messages in their original order. At every depth a
    serializer field key becomes its GraphQL input name from ``key_map`` (a field the input does
    not expose keeps its serializer name), an item's index keeps the level's map, and DRF's
    non-field bucket becomes ``"__all__"``. Below a mapped field with no nested map (a JSON, dict
    or list value) the keys are the value's own members and keep their spelling
    (``_error_node_children``).

    The error tree mirrors client-controlled nesting, so the walk is an explicit stack (a recursive
    one would raise ``RecursionError`` on a deep payload) and a node budget caps it: past the
    budget the list ends with one ``"__all__"`` ``truncated`` marker.
    """
    children = _error_node_children(errors, key_map, "")
    if children is None:
        return [_error_leaf(errors, "")]
    flattened: list[FieldError] = []
    budget = _ERROR_FLATTEN_NODE_BUDGET
    frames: list[Iterator[tuple[object, ErrorKeyMap | None, str]]] = [iter(children)]
    while frames:
        entries = frames[-1]
        descended = False
        for child, child_map, child_prefix in entries:
            budget -= 1
            if budget < 0:
                flattened.append(
                    field_error(
                        NON_FIELD_ERROR_KEY,
                        "Too many validation error details to report; the list was truncated.",
                        codes=FIELD_ERROR_CODE_TRUNCATED,
                    ),
                )
                return flattened
            grand = _error_node_children(child, child_map, child_prefix)
            if grand is None:
                flattened.append(_error_leaf(child, child_prefix))
                continue
            frames.append(iter(grand))
            descended = True
            break
        if not descended:
            _ = frames.pop()
    if not flattened:
        return [empty_validation_error()]
    return flattened


# The flattener's node budget: far above any legitimate ``serializer.errors`` shape (hundreds of
# fields x nested items), far below pathological fan-out.
_ERROR_FLATTEN_NODE_BUDGET = 10_000


def _error_node_children(
    errors: object,
    key_map: ErrorKeyMap | None,
    prefix: str,
) -> list[tuple[object, ErrorKeyMap | None, str]] | None:
    """Expand one error node into ``(child, child_map, child_prefix)`` entries, or ``None`` for a leaf.

    A dict re-keys each key through ``utils/errors.py::rekey_error_segment`` with the level's own
    map. DRF's non-field bucket becomes ``"__all__"`` with no child map; its name is read from
    ``api_settings.NON_FIELD_ERRORS_KEY`` per node, as DRF's own ``as_serializer_error`` reads it,
    so a key DRF reloads on ``setting_changed`` is honoured. An ``int`` key is an item index and
    carries the SAME level map: DRF 3.18's ``ListSerializer`` reports its failing items as
    ``{index: errors}`` where 3.17's lists every item. A list holding any dict or list is indexed
    by position, with the same map, every item included, so a stray message is not dropped.
    Anything else is a leaf.

    A ``None`` key map marks the inside of a JSON / dict / list value: its keys stay verbatim and
    DRF's bucket name is an ordinary member there.
    """
    if is_dict(errors):
        error_map = errors
        drf_non_field_key = api_settings.NON_FIELD_ERRORS_KEY
        children: list[tuple[object, ErrorKeyMap | None, str]] = []
        for key, value in error_map.items():
            name = str(key)
            child_map: ErrorKeyMap | None
            if key_map is None or isinstance(key, int):
                segment, child_map = name, key_map
            elif name == drf_non_field_key:
                segment, child_map = NON_FIELD_ERROR_KEY, {}
            else:
                segment, child_map = rekey_error_segment(name, key_map)
                mapped = key_map.get(name)
                if mapped is not None and mapped[1] is None:
                    # A mapped field with no nested map holds a value (JSON, dict, list): the
                    # keys below it are the value's own, never a field or DRF's bucket.
                    child_map = None
            children.append((value, child_map, join_error_path(prefix, segment)))
        return children
    if is_list(errors) and any(isinstance(item, (dict, list)) for item in errors):
        return [
            (item, key_map, join_error_path(prefix, str(index)))
            for index, item in enumerate(errors)
        ]
    return None


def _error_leaf(errors: object, prefix: str) -> FieldError:
    """Build the shared leaf for one flattened error path.

    ``prefix`` is the full GraphQL path, re-keyed during the descent. Each DRF ``ErrorDetail.code``
    is kept beside its message.
    """
    # DRF reads ``None`` as its own default detail; a detail made with no code answers ``None``.
    codes: object = ()
    if errors is not None:
        codes = call_forwarded(DRFValidationError, (errors,), {}).get_codes()
    leaf_codes = [code for code in list_of(codes) if code]
    if (
        errors
        in (
            None,
            "",
            [],
            {},
        )
        and not leaf_codes
    ):
        return empty_validation_error(prefix)
    return field_error(prefix, errors, codes=leaf_codes)


def _serializer_kwargs(
    mutation: SerializerMutation,
    info: Info[object, object],
    *,
    final_data: dict[str, object],
    instance: models.Model | None,
    alias: str,
    hook_context: SerializerHookContext,
) -> dict[str, object]:
    """Construct the serializer kwargs through ``get_serializer_kwargs`` + the framework merge.

    The hook gets a shallow copy of ``final_data`` and returns constructor kwargs. The framework
    then sets what it owns over that return: ``data``, ``context["request"]`` and
    ``context["write_alias"]`` always, and for an UPDATE ``instance`` (the located, authorized row)
    with ``partial=True``.
    """
    data = dict(final_data)
    kwargs = dict(mutation.get_serializer_kwargs(info, data=data, hook_context=hook_context))
    kwargs["data"] = final_data
    if instance is not None:
        kwargs["instance"] = instance
        kwargs["partial"] = True
    request = request_from_info(info, family_label="SerializerMutation")
    context = require(kwargs.get("context") or {}, is_mapping)
    kwargs["context"] = {**context, "request": request, "write_alias": alias}
    return kwargs


def _scope_relation_querysets_to_visibility(
    mutation_cls: type[SerializerMutation],
    serializer: DRFSerializer,
    info: Info[object, object],
) -> None:
    """Intersect each runtime relation field's queryset WITH the visibility queryset.

    Every relation the schema recorded, a ``Meta.injected_fields`` one included, is narrowed at
    every nesting level (``_scope_specs_over_serializer``), so DRF's own ``is_valid()`` lookup can
    never re-fetch a row the visibility check hid. Visibility is an ADDITIONAL constraint, never a
    replacement: reassigning the queryset would erase a serializer author's own
    ``PrimaryKeyRelatedField(queryset=...)`` restriction.

    The rewrite goes onto ``serializer.fields``, whose declared fields DRF deep-copies for each
    serializer instance, never onto the class's shared ``_declared_fields``, so concurrent requests
    scope their relation fields independently
    (``tests/rest_framework/test_resolvers.py::test_relation_queryset_scope_is_isolated_between_concurrent_serializer_instances``).
    """
    _scope_specs_over_serializer(
        [*mutation_cls._input_field_specs, *(mutation_cls._injected_field_specs or [])],
        serializer,
        info,
    )


def _reads_a_queryset(validator: object) -> TypeGuard[_QuerysetValidator]:
    """Whether ``validator`` holds a ``queryset`` it reads during ``is_valid()``.

    ``TypeGuard``: a held ``queryset`` is read as a row source without checking its
    shape, and a validator holding none says nothing about its type.
    """
    return read_attr(validator, "queryset", None) is not None


def _validation_tree(serializer: DRFField, *, path: str = "") -> Iterator[tuple[DRFField, str]]:
    """Yield every serializer and field instance ``serializer.is_valid()`` validates through.

    Each node comes with the owner label naming it (the innermost serializer class and the
    dotted path from the root). A serializer is yielded before its bound fields, a field
    before what it validates through: a ``ListSerializer`` field's ``child`` serializer, a
    nested serializer's own fields, a field's ``child`` (``ListField`` / ``DictField``) and
    ``child_relation`` (a many relation). A nested serializer field is yielded both as its
    parent's field and as the root of its own level. These are the per-request instances DRF
    deep-copies from the declared fields, never shared class state.
    """
    serializer_name = type(serializer).__name__
    yield serializer, f"{serializer_name}{f'.{path}' if path else ''}"
    if not isinstance(serializer, serializers.Serializer):
        # A plain ``BaseSerializer`` (a read-only ``source="*"`` renderer, a list
        # child) declares no ``fields``.
        return

    def _field_nodes(field: DRFField, field_path: str) -> Iterator[tuple[DRFField, str]]:
        yield field, f"{serializer_name}.{field_path}"
        if isinstance(field, serializers.ListSerializer):
            yield from _validation_tree(list_child_of(field), path=field_path)
            return
        if isinstance(field, serializers.BaseSerializer):
            yield from _validation_tree(field, path=field_path)
            return
        child: object = getattr(field, "child", None)
        if is_drf_field(child):
            yield from _field_nodes(child, f"{field_path}.child")
        child_relation: object = getattr(field, "child_relation", None)
        if is_drf_field(child_relation):
            yield from _field_nodes(child_relation, f"{field_path}.child_relation")

    for field_name, field in bound_fields(serializer).items():
        yield from _field_nodes(field, f"{path}.{field_name}" if path else field_name)


def _pin_validator_querysets(serializer: DRFField, alias: str) -> None:
    """Pin every queryset-backed DRF validator in ``serializer``'s validation tree to the write alias.

    DRF's uniqueness validators read the database during ``is_valid()``, so at every level
    (``_validation_tree``) they must use the transaction's alias. DRF shares validator objects
    while it copies serializer fields, so each one is shallow-copied and replaced on its serializer
    or field instance before its queryset is pinned: pinning the shared one would reroute a
    concurrent request's validator.
    """

    def _pinned(validators: Iterable[_ValidatorT], owner: str) -> list[_ValidatorT]:
        pinned: list[_ValidatorT] = []
        for validator in validators:
            if not _reads_a_queryset(validator):
                pinned.append(validator)
                continue
            queryset = validator.queryset
            local_validator = copy.copy(validator)
            local_validator.queryset = pin_write_queryset(
                queryset.all(),
                alias,
                owner=f"{owner} {introspection.kind(validator)} queryset",
            )
            pinned.append(local_validator)
        return pinned

    for node, owner in _validation_tree(serializer):
        node.validators = _pinned(node.validators, owner)


def _translate_datetime_overflow(serializer: DRFSerializer) -> None:
    """Answer DRF's own ``overflow`` error where a ``DateTimeField`` raises a raw ``OverflowError``.

    DRF answers that error itself only for an aware value it projects onto the field's time zone. A
    naive value placed in a non-UTC time zone, or an aware one projected onto UTC under
    ``USE_TZ = False``, raises the ``OverflowError`` out of ``is_valid()``. Every ``DateTimeField``
    instance in the validation tree gets its current ``to_internal_value`` wrapped, so an override
    that handles the ``OverflowError`` itself keeps its own answer.
    """
    for node, _owner in _validation_tree(serializer):
        if isinstance(node, serializers.DateTimeField):
            node.to_internal_value = _overflow_failing(node, node.to_internal_value)


def _written_columns(
    serializer: DRFSerializer,
    model: type[models.Model],
) -> dict[str, tuple[DRFField, _FieldAny]]:
    """Map each writable bound field whose ``source`` names a concrete column to the column.

    The source is a top-level ``validated_data`` key DRF assigns onto the instance
    (``utils/relations.py::written_model_field``); a ``read_only`` field and one naming no
    concrete column of ``model`` write nothing the storability rule reads.
    """
    columns: dict[str, tuple[DRFField, _FieldAny]] = {}
    for name, field in bound_fields(serializer).items():
        if field.read_only:
            continue
        column = written_model_field(model, field.source or name)
        if column is not None:
            columns[name] = (field, column)
    return columns


def _hidden_carrier_errors(
    serializer: DRFSerializer,
    model: type[models.Model],
    instance: models.Model | None,
    info: Info[object, object],
    specs: Sequence[InputFieldSpec],
) -> list[FieldError]:
    """Read every carrier-written link a validated column belongs to (``hidden_carrier_errors``).

    A carrier ``validated_data`` holds reads as ``save()`` assigns it (a relation field's
    row as the key the column stores), a ``Meta.injected_fields`` value included; any other
    reads as the located row keeps it, or as a create's default. Only a carrier the input
    sent is a key of the refusal.
    """
    validated = validated_data_of(serializer)
    names = {spec.target_name: spec.graphql_name for spec in specs}
    sent: dict[object, str] = {}
    values: dict[object, object] = {}
    if is_mapping(validated):
        for name, (field, column) in _written_columns(serializer, model).items():
            source = field.source or name
            if source in validated:
                values[column] = validated[source]
                if name in names:
                    sent[column] = names[name]

    def read(carrier: ConcreteField) -> object:
        if carrier in values:
            value = values[carrier]
            if isinstance(carrier, ForeignKey) and isinstance(value, Model):
                return read_attr(value, carrier.target_field.attname)
            return value
        if instance is not None:
            return read_attr(instance, carrier.attname)
        return object_result(carrier.get_default)

    return hidden_carrier_errors(model, sent, read, info, _SERIALIZER_ASYNC_RECOURSE)


def _hold_unstorable_values(serializer: DRFSerializer, model: type[models.Model]) -> None:
    """Guard each actual uniqueness query and each root writable field's conversion.

    The uniqueness validators are guarded at every nesting level. Storability is separate: only the
    root serializer's writable concrete columns are held, here and in ``_unstorable_value_errors``
    after validation.
    """
    written = _written_columns(serializer, model)
    held: set[int] = set()
    for node, _owner in _validation_tree(serializer):
        # A nested serializer is yielded as its parent's field and as its own level's root.
        if not isinstance(node, serializers.Serializer) or id(node) in held:
            continue
        held.add(id(node))
        _hold_serializer_values(node, written if node is serializer else {})


def _hold_serializer_values(
    serializer: DRFSerializer,
    written: Mapping[str, tuple[DRFField, _FieldAny]],
) -> None:
    """Hold real root writes and guard each uniqueness validator in DRF's own order.

    The writable field's conversion is checked against its save column. Read-only
    defaults are absent from that write path: DRF adds them only to its separate
    validator mapping. Each validator's copied, pinned queryset is guarded at its
    actual filter/exists calls, after defaults and earlier validators have run.
    """
    for name, field in bound_fields(serializer).items():
        entry = written.get(name)
        if entry is not None:
            field.to_internal_value = _storability_failing(entry[1], field.to_internal_value)
        # A nested Serializer owns its serializer-level validators. It appears here
        # as a parent field and is visited again as its own validation-tree node.
        if not field.read_only and not isinstance(field, serializers.Serializer):
            field.validators = [
                guard_uniqueness_validator(
                    validator,
                    alias=pinned_write_alias(),
                    keyed=False,
                    # DRF UniqueValidator queries the bound source's final
                    # attribute, even when the field writes a nested attrs path.
                    sources={name: field.source_attrs[-1]} if field.source_attrs else {},
                )
                if isinstance(validator, UniqueValidator)
                else validator
                for validator in field.validators
            ]
    fields = bound_fields(serializer)

    def _guard_serializer_validator(validator: _ValidatorT) -> _ValidatorT:
        if isinstance(validator, UniqueTogetherValidator):
            names = [
                *validator.fields,
                *(
                    name
                    for name in list_of(read_attr(validator, "condition_fields", ()))
                    if is_str(name)
                ),
            ]
            sources = {name: fields[name].source or name for name in names if name in fields}
        elif isinstance(validator, BaseUniqueForValidator):
            # The date field's year bound is client data the query compiles too.
            names = [validator.field, validator.date_field]
            # BaseUniqueForValidator.__call__ uses source_attrs[-1], whereas
            # UniqueTogetherValidator.filter_queryset uses the complete source.
            sources = {
                name: fields[name].source_attrs[-1]
                for name in names
                if name in fields and fields[name].source_attrs
            }
        else:
            return validator
        return guard_uniqueness_validator(
            validator,
            alias=pinned_write_alias(),
            keyed=True,
            sources=sources,
        )

    serializer.validators = [
        _guard_serializer_validator(validator) for validator in serializer.validators
    ]


def _storability_failing(column: _FieldAny, original: _ToInternal) -> _ToInternal:
    """Fail a converted root writable value the pinned alias cannot save to ``column``."""

    def _to_internal_value(data: object) -> object:
        value = original(data)
        if unstorable_value(column, value, pinned_write_alias):
            raise DRFValidationError(UNBINDABLE_TEMPORAL_MESSAGE, code=FIELD_ERROR_CODE_INVALID)
        return value

    return _to_internal_value


def _overflow_failing(
    field: serializers.DateTimeField,
    original: _DateTimeToInternal,
) -> _DateTimeToInternal:
    """Return ``original`` wrapped to fail ``field`` with ``overflow`` on a raw ``OverflowError``."""

    def _to_internal_value(value: datetime.datetime | str) -> datetime.datetime:
        try:
            return original(value)
        except OverflowError:
            field.fail("overflow")

    return _to_internal_value


def _scope_specs_over_serializer(
    specs: Iterable[InputFieldSpec],
    serializer: DRFSerializer,
    info: Info[object, object],
) -> None:
    """Scope one serializer's relation-field querysets to visibility, recursing into nested.

    Each relation field's final queryset is **author queryset AND target visibility, pinned to the
    write alias, and locked when ``Meta.select_for_update`` locks**. A nested field recurses with
    its nested reverse map, so every depth gets the same discipline.

    - An author queryset EXPLICITLY routed to a different alias (``.using("other")``) fails closed
      BEFORE validation (``pin_write_queryset``), never a lookup outside the transaction.
    - A target with no registered primary has no visibility to add, and is STILL pinned and locked.
    - The lock keeps a row DRF's lookup confirmed from being deleted under the write. It goes on a
      base-manager query over a pk subquery (``base_locked_queryset``), never on the author's
      arbitrary queryset shape.
    - A relation keyed by a ``to_field`` (``spec.key_attname``) admits only the rows whose key is
      not ``NULL`` (``utils/querysets.py::linkable_rows``), the set the decode admits.
    """
    pipeline = require_write_pipeline()
    for spec in specs:
        if spec.kind in (NESTED_SINGLE, NESTED_MULTI):
            child_serializer, _many = nested_serializer_child(
                bound_fields(serializer)[spec.target_name],
            )
            _scope_specs_over_serializer(_nested_specs_of(spec), child_serializer, info)
            continue
        if spec.kind not in (RELATION_SINGLE, RELATION_MULTI):
            continue
        field = bound_fields(serializer)[spec.target_name]
        # A relation spec records a PrimaryKeyRelatedField, or a ManyRelatedField over one,
        # and ``get_serializer_for_schema()`` describes the runtime serializer's own fields.
        relation = cast(
            "serializers.PrimaryKeyRelatedField[models.Model]",
            child_relation_of(field) if isinstance(field, serializers.ManyRelatedField) else field,
        )
        # ``.all()`` normalizes a Manager to a QuerySet (preserving an explicit ``.using``);
        # the pin fails closed on a cross-alias author queryset BEFORE any validation runs.
        author_queryset = read_attr(relation, "queryset")
        if not (is_manager(author_queryset) or isinstance(author_queryset, QuerySet)):
            # DRF admits ``queryset=None`` beside a ``get_queryset()`` override; the scope
            # composes onto the field's own ``queryset``, so that spelling has nothing to pin.
            raise ConfigurationError(
                f"SerializerMutation: relation field {spec.target_name!r} has no queryset at "
                f"runtime (got {introspection.kind(author_queryset)}); a writable relation is scoped "
                "through its own queryset attribute. Declare queryset= on the field instead "
                "of overriding get_queryset().",
            )
        # The decode resolved the id against the recorded model's visibility; a runtime
        # queryset over another model would AND that model's rows with the recorded model's
        # visible pks, linking a row the visibility query never saw.
        if author_queryset.model is not spec.related_model:
            raise ConfigurationError(
                f"SerializerMutation: relation field {spec.target_name!r} targets "
                f"{author_queryset.model.__name__} at runtime but "
                f"{introspection.name(spec.related_model)} in the schema field map; the decoded id "
                "would be validated against a different model. Align the runtime relation's "
                "queryset with get_serializer_for_schema().",
            )
        scoped = pin_write_queryset(
            author_queryset.all(),
            pipeline.alias,
            owner=(f"{type(serializer).__name__}.{spec.target_name} relation queryset"),
        )
        # ``None``: the target has no registered primary, so there is no visibility to AND on.
        visible = related_visibility_queryset(
            # A relation spec always records its target model.
            require(spec.related_model, is_model_class),
            info,
            _SERIALIZER_ASYNC_RECOURSE,
        )
        if visible is not None:
            # A subquery, so DRF still makes one lookup per field.
            scoped = scoped.filter(pk__in=pin_write_queryset(visible, pipeline.alias).values("pk"))
        if pipeline.lock:
            scoped = base_locked_queryset(
                require(spec.related_model, is_model_class),
                pipeline.alias,
                scoped,
            )
        scoped = linkable_rows(scoped, spec.key_attname)
        # basedpyright: drf-stubs types the slot's rows as the model; isinstance proves a QuerySet,
        # not its row type (a ``.values()`` queryset passes it)
        relation.queryset = scoped  # pyright: ignore[reportAttributeAccessIssue]


@contextmanager
def _write_witness(model: type[models.Model]) -> Generator[list[_WrittenRow], None, None]:
    """Record the rows of ``model`` written in the consumer-controlled write phase.

    Yields the list a ``post_save`` receiver appends ``(instance, pk_at_write, created, using)``
    to, for saves on THIS thread only: each concurrent request installs its own witness. On an
    update, a ``created=True`` record under the authorized pk is the re-INSERT of a row that
    vanished after the locate (``_inserted_authorized_row``).

    Django sends ``post_save`` with the saved instance's own class, so the receiver connects
    without a sender and keeps an instance of the model, a proxy of it or a multi-table child, the
    classes the saved-result check accepts. A save of the concrete base under a proxy model, of a
    sibling proxy, of a multi-table parent or of an unrelated model is not recorded.

    Signal-less SAME-alias writes (``bulk_create``, ``QuerySet.update()``) are invisible here. A
    cross-alias write cannot hide the same way:
    ``utils/write_transaction.py::pipeline_alias_guard`` refuses it whatever signals it sends.
    """
    owner = threading.get_ident()
    written: list[_WrittenRow] = []

    def _record(
        sender: object,
        instance: models.Model,
        *,
        created: bool,
        using: str | None,
        **kwargs: object,
    ) -> None:
        del sender, kwargs
        if threading.get_ident() != owner or not isinstance(instance, model):
            return
        written.append(
            (
                instance,
                pk_of(instance),
                created,
                using,
            ),
        )

    post_save.connect(_record, weak=False)
    try:
        yield written
    finally:
        _ = post_save.disconnect(_record)


def _saved(serializer: _Saving, save_kwargs: Mapping[str, object]) -> object:
    """Return ``serializer.save(**save_kwargs)``; drf-stubs types the result ``Any``."""
    return serializer.save(**save_kwargs)


def _inserted_authorized_row(
    model: type[models.Model],
    authorized_pk: object,
    alias: str,
    written: Sequence[_WrittenRow],
) -> bool:
    """Return whether the witness saw the located row's table INSERTed under the authorized pk.

    ``written`` is the ``_write_witness`` record. A present row would have refused an INSERT under
    its own key, so one on the pinned alias proves the located row was gone. Only a row of the
    located row's own table counts (``_meta.concrete_model``): a multi-table child's ``created``
    names its own table's INSERT, which a child row saved over a present parent row reports too.
    """
    table = model._meta.concrete_model
    return any(
        created
        and using == alias
        and row._meta.concrete_model is table
        and pks_match(model, row_pk, authorized_pk)
        for row, row_pk, created, using in written
    )


def _checked_saved_result(mutation_cls: type[SerializerMutation], saved: object) -> models.Model:
    """Validate the ``serializer.save()`` result before the pipeline re-fetches it.

    The result must be a persisted row of the mutation's backing model by its real class
    (a wrong-model, unsaved or lazy-proxy return has no row to re-fetch; a lazy proxy is
    refused without evaluating it).
    """
    model = mutation_cls._mutation_meta.backing_model
    if not is_real_instance(saved, model) or pk_of(saved) is None or saved._state.adding:
        raise ConfigurationError(
            f"SerializerMutation {mutation_cls.__name__}: save() returned "
            f"{saved!r}; the serializer's create()/update() must persist and "
            f"return the written {model.__name__} row.",
        )
    return saved


def _serializer_write_step(
    mutation: SerializerMutation,
    info: Info[object, object],
    instance: models.Model | None,
    provided_data: dict[str, object],
    *,
    specs: Sequence[InputFieldSpec],
) -> models.Model | StepFailure:
    """Run the serializer ``write_step`` callback: construct -> validate -> save.

    Returns the saved object, which the skeleton re-fetches by pk, or a ``StepFailure`` whose
    writes are rolled back. ``_guarded_serializer_write`` is the body; this opens the write witness
    around it. ``specs`` are the mutation's input specs as the executing schema published them, the
    ones the decode step read.
    """
    meta = type(mutation)._mutation_meta
    # Class validation gated ``Meta.serializer_class`` to a ``ModelSerializer`` subclass.
    serializer_class = require(meta.serializer_class, _is_serializer_class)
    # The witness wraps the ENTIRE consumer-controlled phase: the data and kwargs hooks,
    # ``is_valid()``, the save-kwargs hook and ``save()``.
    with _write_witness(meta.backing_model) as written:
        return _guarded_serializer_write(
            mutation,
            info,
            instance,
            provided_data,
            serializer_class=serializer_class,
            written=written,
            specs=specs,
        )


def _unstorable_value_errors(
    serializer: DRFSerializer,
    model: type[models.Model],
) -> dict[str, list[ErrorDetail]]:
    """Map each field whose validated value the pinned alias cannot store to its error.

    Runs after ``is_valid()``, so it also catches a value a ``validate_<field>`` or ``validate()``
    hook set; ``_hold_unstorable_values`` holds each converted input to the same rule inside
    ``is_valid()``. DRF's own ``overflow`` answer comes first and stands. Each writable root field
    over a concrete column is held to ``utils/errors.py::unstorable_value`` on the pinned alias,
    and a refused one answers the ``invalid`` ``ErrorDetail`` under its field name, the shape
    ``serializer.errors`` carries. spec-039 Decision 8 lists the values DRF lets through.

    A nested serializer's values are written by the consumer's own ``create()`` / ``update()`` and
    are not read here. A ``validated_data`` that is no mapping (what a ``to_internal_value`` or
    ``validate()`` override returns in its place, which DRF passes on and its own ``save()``
    refuses) holds no column value to read.
    """
    values = validated_data_of(serializer)
    if not is_mapping(values):
        return {}
    return unstorable_value_errors(
        ErrorDetail,
        (
            (name, column, values[source])
            for name, (field, column) in _written_columns(serializer, model).items()
            if (source := field.source or name) in values
        ),
        pinned_write_alias,
    )


def _attempted_row_integrity_errors(
    model: type[models.Model],
    error: BaseException,
    error_key_map: ErrorKeyMap,
) -> list[FieldError]:
    """Map a failed ``serializer.save()``'s ``IntegrityError``, naming each input column left null.

    The row read is the backing-model row whose save raised ``error``
    (``utils/write_values.py::refused_save``), never one whose failed save the consumer's
    ``create()`` / ``update()`` swallowed. A ``blank=True, null=False`` column with no default
    skips ``Model.clean_fields`` on an empty value, so a generated ``required=False`` field left
    out, or a declared ``allow_null=True`` field sent ``null``, reaches the database's ``NOT NULL``
    refusal, which names no field. Each such input column the refused save writes answers the model
    flavor's ``null_field_error`` under its input name
    (``utils/write_values.py::refused_null_errors``). A failing write that was no backing-model
    save is the ``"__all__"`` ``constraint`` envelope.
    """
    return refused_null_errors(refused_save(model, error), error_key_map)


def _guarded_serializer_write(
    mutation: SerializerMutation,
    info: Info[object, object],
    instance: models.Model | None,
    provided_data: dict[str, object],
    *,
    serializer_class: type[DRFSerializer],
    written: Sequence[_WrittenRow],
    specs: Sequence[InputFieldSpec],
) -> models.Model | StepFailure:
    """Run the write-step body inside the ``_write_witness`` guards.

    Every validation and save-time error is keyed through ``specs``, the mutation's input specs
    named as the executing schema published them (``utils/inputs.py::published_input_specs``).
    """
    mutation_cls = type(mutation)
    model = mutation_cls._mutation_meta.backing_model
    pipeline = require_write_pipeline()
    alias = pipeline.alias
    # The skeleton's snapshot, taken right after the locate: a live ``instance.pk`` read here would
    # be too late, since the permission hook already ran. A direct call without the skeleton
    # snapshots now, before any of THIS step's hooks run.
    authorized_pk = pipeline.authorized_pk
    if authorized_pk is None and instance is not None:
        authorized_pk = pk_of(instance)
    hook_context = SerializerHookContext(
        operation=mutation_cls._mutation_meta.operation,
        write_alias=alias,
        instance_pk=authorized_pk,
    )
    # Class validation keeps every declared injected field out of the input, so none competes with
    # a client value. The returned keys are NOT checked against ``Meta.injected_fields``: an
    # undeclared one is merged too, over a client value of that name.
    injected = mutation.get_serializer_injected_data(
        info,
        data=dict(provided_data),
        hook_context=hook_context,
    )
    final_data = {**provided_data, **dict(injected)}

    def _rejected(errors: object) -> StepFailure:
        return StepFailure(serializer_errors_to_field_errors(errors, build_error_key_map(specs)))

    kwargs = _serializer_kwargs(
        mutation,
        info,
        final_data=final_data,
        instance=instance,
        alias=alias,
        hook_context=hook_context,
    )
    # The merged mapping comes from the consumer-overridable ``get_serializer_kwargs``,
    # whose keyword set no static signature can check.
    serializer = call_forwarded(serializer_class, (), kwargs)

    # Each of these rewrites this request's serializer instance, before ``is_valid()`` reads the
    # database.
    _scope_relation_querysets_to_visibility(mutation_cls, serializer, info)
    _pin_validator_querysets(serializer, alias)
    _translate_datetime_overflow(serializer)
    _hold_unstorable_values(serializer, model)

    if not serializer.is_valid():
        return _rejected(serializer_errors(serializer))

    storability_errors = _unstorable_value_errors(serializer, model)
    if storability_errors:
        return _rejected(storability_errors)
    carrier_errors = _hidden_carrier_errors(serializer, model, instance, info, specs)
    if carrier_errors:
        return StepFailure(carrier_errors)

    saved: object = None

    def _do_save() -> None:
        # The save-kwargs hook runs INSIDE this closure, so a validation or integrity error it
        # raises maps to the envelope like one from ``save()`` itself.
        nonlocal saved
        save_kwargs = dict(
            mutation.get_serializer_save_kwargs(
                info,
                data=dict(provided_data),
                hook_context=hook_context,
            ),
        )
        # The pinned alias accepts writes for exactly this call.
        with pipeline_write_phase():
            saved = _saved(serializer, save_kwargs)

    # The save runs inside its OWN savepoint, so a ``save()`` that wrote rows and THEN raised
    # leaves none. The exceptions are caught OUTSIDE the block deliberately: an ``IntegrityError``
    # escaping ``save_base`` flags the connection ``needs_rollback``, and only this atomic's own
    # rollback clears that flag: a manual savepoint, or a catch inside the block, would leave the
    # transaction refusing every later statement.
    def _savepointed_save() -> None:
        with transaction.atomic(using=alias):
            _do_save()

    def _error_key_map() -> ErrorKeyMap:
        return save_time_error_key_map(specs, model)

    try:
        write_error = save_or_field_errors(
            _savepointed_save,
            error_key_map=_error_key_map,
            integrity_errors=lambda exc: _attempted_row_integrity_errors(
                model,
                exc,
                _error_key_map(),
            ),
        )
    except DRFValidationError as exc:
        return _rejected(exc.detail)
    if write_error is not None:
        return StepFailure(write_error)
    # DRF's ``ModelSerializer.update()`` saves through Django's update-else-insert, so a row a
    # concurrent transaction deleted after the locate was re-inserted: the in-band ``conflict``
    # envelope, rolled back with that row.
    if authorized_pk is not None and _inserted_authorized_row(
        model,
        authorized_pk,
        alias,
        written,
    ):
        return StepFailure([conflict_error()])
    return _checked_saved_result(mutation_cls, saved)


def _serializer_decode_step(
    data: object,
    info: Info[object, object],
    *,
    specs: Sequence[InputFieldSpec],
) -> dict[str, object] | StepFailure:
    """Run the serializer ``decode_step`` callback: serializer-field-keyed decode.

    Returns the ``provided_data`` the write step takes, or a ``StepFailure`` whose error carries a
    name the client sent. The located ``instance`` is not threaded in: DRF's ``partial=True`` owns
    the partial update at construction.
    """
    provided_data, decode_error = _decode_input_object(specs, data, info)
    if decode_error is not None:
        return StepFailure([decode_error])
    return provided_data


def _run_serializer_pipeline_sync(
    mutation_cls: type[SerializerMutation],
    info: Info[object, object],
    data: object,
    id_: object,
) -> object:
    """Run the serializer decode/write callbacks through the shared write skeleton.

    Both steps key their errors through the mutation's input specs as the executing schema
    published them (``utils/inputs.py::published_input_specs``), read once per request.
    """
    specs = published_input_specs(info, mutation_cls._input_field_specs)
    return run_write_pipeline_sync(
        mutation_cls,
        info,
        data,
        id_,
        decode_step=lambda _instance: _serializer_decode_step(data, info, specs=specs),
        write_step=lambda mutation, instance, decoded: _serializer_write_step(
            mutation,
            info,
            instance,
            decoded,
            specs=specs,
        ),
    )


resolve_serializer_sync: _SyncResolverEntry[type[SerializerMutation]] = make_resolver_entry(
    _run_serializer_pipeline_sync,
)
