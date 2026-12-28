"""The sync + async create / update / delete write pipeline + the skeleton every flavor rides.

``run_write_pipeline_sync`` is the one order and transaction of every write flavor. The model's
own steps are here too (``run_model_write``, ``_run_delete``); the form and serializer flavors
supply theirs, and ``register`` its own write step. spec-036 Decisions 7 to 10 and 15 own the
contract, and these must hold:

- **No existence leak.** The addressed row, and a related row whose model has a registered
  primary type, are looked up through that type's ``get_queryset``; a hidden row and a missing
  one give the same ``FieldError``. A GlobalID for another model is refused, never used as a
  bare key.
- **Authorization is separate from visibility, and runs before the decode.** A denial is a
  top-level ``GraphQLError``.
- **An error envelope never commits.** Whatever a failed step wrote is rolled back with it.
- **A model or ``ModelForm`` create never overwrites a row, and an update never re-inserts
  one** (``save_new_row``, ``save_located_row``).
- **The re-fetch skips ``get_queryset``**, because the caller just wrote the row, and
  introduces no ``.only(...)`` of its own (``refetch_optimized``).
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple, cast

from django.core.exceptions import NON_FIELD_ERRORS, ObjectDoesNotExist, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import (
    BaseConstraint,
    DurationField,
    GeneratedField,
    Model,
    ProtectedError,
    RestrictedError,
)
from django.db.models.constants import LOOKUP_SEP
from django.forms import Field as FormField
from django.utils import timezone
from graphql import GraphQLError

from django_strawberry_framework.conf import django_setting
from django_strawberry_framework.optimizer.extension import (
    apply_connection_optimization,
    mutation_payload_child_selections,
)
from django_strawberry_framework.resource_policy import check_deadline
from django_strawberry_framework.types.relay import (
    GlobalIDDecode,
    decode_model_global_id,
    implements_relay_node,
)
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    call_method,
    is_concrete_field,
    is_exact_dict,
    is_exact_pair,
    is_str,
    is_tuple,
    list_of,
    pk_of,
    read_attr,
    require,
    require_instance,
)
from django_strawberry_framework.utils._queryset_private import (
    queryset_prefetch_lookups,
    unshared_lookups,
)
from django_strawberry_framework.utils.errors import (
    FIELD_ERROR_CODE_INVALID,
    FIELD_ERROR_CODE_NOT_FOUND,
    FIELD_ERROR_CODE_NULL,
    FIELD_ERROR_CODE_PROTECTED,
    UNBINDABLE_TEMPORAL_MESSAGE,
    FieldError,
    build_error_key_map,
    field_error,
    integrity_error_field_errors,
    model_field_error_names,
    null_field_error,
    unstorable_value,
    unstorable_value_errors,
    validation_error_to_field_errors,
)
from django_strawberry_framework.utils.input_values import UNSET
from django_strawberry_framework.utils.inputs import (
    FILE,
    RELATION_MULTI,
    RELATION_SINGLE,
    published_input_specs,
)
from django_strawberry_framework.utils.permissions import resolve_auth_aliases
from django_strawberry_framework.utils.query_bind import date_checks_guarded
from django_strawberry_framework.utils.querysets import (
    apply_type_visibility_sync,
    initial_queryset,
    model_for,
    names_row,
    related_queryset,
    sync_pipeline_recourse,
)
from django_strawberry_framework.utils.relations import is_row_key_column
from django_strawberry_framework.utils.typing import (
    object_result,
    published_argument_wire_name,
    strawberry_schema_from_info,
)
from django_strawberry_framework.utils.write_transaction import (
    authorization_phase,
    base_locked_queryset,
    base_visible_queryset,
    check_instance_write_alias,
    conflict_error,
    located_row_vanished,
    locks_rows,
    lookup_id_name,
    not_updated_exceptions,
    open_write_pipeline,
    pin_write_queryset,
    pinned_write_alias,
    pipeline_alias_guard,
    pipeline_write_phase,
    reject_substituted_row,
    require_write_pipeline,
    rows_visible_after_lock,
)
from django_strawberry_framework.utils.write_values import (
    coerce_relation_pk_or_none,
    decode_provided_fields,
    decode_scalar_leaf,
    decode_visible_relation_ids,
    decoded_into,
    hidden_carrier_errors,
    refused_null_errors,
    refused_save,
    relation_into,
    unstorable_text_error,
)

from . import inputs
from .inputs import EXCLUDED, payload_object_slot
from .operations import ID_OPERATIONS
from .permissions import _require_sync_bool_auth_result

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence
    from collections.abc import Set as AbstractSet
    from typing import Protocol, TypeAlias, TypeVar

    from django.db import models
    from strawberry.schema import Schema
    from strawberry.types import Info

    from django_strawberry_framework.auth.mutations import _AuthHolderMeta
    from django_strawberry_framework.forms.sets import DjangoFormMutation
    from django_strawberry_framework.types.base import DjangoType
    from django_strawberry_framework.utils.errors import ErrorKeyMap
    from django_strawberry_framework.utils.inputs import InputFieldSpec
    from django_strawberry_framework.utils.typing import ModelField
    from django_strawberry_framework.write_mixins import WriteMutationClass

    from .inputs import ModelFieldIndex
    from .sets import DjangoMutation

    # A class ``authorize_or_raise`` / ``payload_cls_for`` receives: every
    # write-mutation declaration, plus the auth surfaces' synthesized permission
    # holders (zero-arg-constructible classes carrying ``check_permission`` and the
    # bind outputs, typed as ``_AuthHolderMeta``).
    _AuthorizedClass: TypeAlias = WriteMutationClass | _AuthHolderMeta

    class _GeneratedPayload(Protocol):
        """An instance of a bind-materialized ``<Name>Payload`` class.

        A Strawberry dataclass built from keyword field values: ``ok`` / ``errors`` for
        the model-less shape, the object slot / ``errors`` for the model-backed one.
        """

        def __init__(self, **fields: object) -> None: ...

    # The provided M2M replace-sets the model decode hands its write step, in
    # assignment order: ``(m2m field name, decoded key list)``.
    _M2MAssignments: TypeAlias = list[tuple[str, object]]
    # A flavor's ``decode_step`` product and ``write_step`` product, threaded through
    # the shared skeleton unchanged.
    _DecodedT = TypeVar("_DecodedT")
    _SavedT = TypeVar("_SavedT")
    _WriteMutationT = TypeVar("_WriteMutationT", bound="DjangoMutation | DjangoFormMutation")
    # The mutation class a flavor's sync pipeline body is written against.
    _MutationClassT = TypeVar("_MutationClassT")
    _MutationClassT_contra = TypeVar("_MutationClassT_contra", contravariant=True)

    class _ModelWriteStep(Protocol):
        """The write step ``run_model_write`` takes: ``_model_write_step`` or register's."""

        def __call__(
            self,
            mutation_cls: type[DjangoMutation],
            instance: models.Model | None,
            decoded: _ModelDecoded,
            *,
            specs: Sequence[InputFieldSpec],
        ) -> models.Model | StepFailure:
            """Validate and save the decoded row."""
            ...

    class _SyncResolverEntry(Protocol[_MutationClassT_contra]):
        """A flavor's module-level sync resolver entry (``make_resolver_entry``)."""

        def __call__(
            self,
            mutation_cls: _MutationClassT_contra,
            info: Info[object, object],
            *,
            data: object = UNSET,
            id: object = UNSET,  # noqa: A002 - the GraphQL argument name
        ) -> object: ...


# Appended to the ``SyncMisuseError`` an ``async def get_queryset`` raises here: the pipeline
# runs synchronously on the async surface too, so the hook can never be awaited.
_MUTATION_ASYNC_RECOURSE = sync_pipeline_recourse("DjangoMutation")


@dataclass(frozen=True)
class CleanExcludes:
    """The two ``exclude`` sets the model write validates a decoded row with (spec-036 Decision 8).

    ``fields`` is every field the input did not provide, for ``clean_fields()``; the model-wide
    ``clean()`` takes no exclusion. ``checks`` leaves out of that set each field that shares a
    check with a provided one, so the uniqueness and constraint checks still read its value.
    """

    fields: list[str]
    checks: list[str]


@dataclass(frozen=True)
class StepFailure:
    """A pipeline step's failure: the field errors ``run_write_pipeline_sync`` envelopes.

    Its own type rather than a bare ``list[FieldError]``, so the skeleton tells a
    failed ``decode_step`` / ``write_step`` from one whose product is itself a list.
    """

    errors: list[FieldError]


class _ModelDecoded(NamedTuple):
    """The model ``decode_step`` product its write step reads.

    ``exclude`` is the row's ``CleanExcludes`` pair; ``excluded_values`` holds the values
    captured for the bind's ``EXCLUDED`` specs, empty when it stashed none.
    """

    target: models.Model
    m2m_assignments: _M2MAssignments
    exclude: CleanExcludes
    excluded_values: dict[str, object]


class _WriteTarget(NamedTuple):
    """A model-backed mutation's write target: its primary type, payload object slot, and model.

    The model-less plain form has none, so the skeleton holds ``None`` in its place.
    """

    primary_type: type[DjangoType]
    slot: str
    model: type[models.Model]


def run_write_pipeline_sync(
    mutation_cls: type[_WriteMutationT],
    info: Info[object, object],
    data: object,
    id_: object,
    *,
    decode_step: Callable[[models.Model | None], _DecodedT | StepFailure],
    write_step: Callable[[_WriteMutationT, models.Model | None, _DecodedT], _SavedT | StepFailure],
    tail_step: Callable[[_SavedT], object] | None = None,
) -> object:
    """Run the shared write orchestration every mutation flavor rides.

    The order and the transaction are owned here, once, for the model, ``ModelForm``, serializer
    and plain-form flavors and for delete (spec-036 Decision 8):

    1. open the transaction on the managed write alias (``open_write_pipeline``);
    2. on an update or delete, decode ``id`` and locate the row through the target type's
       visibility ``get_queryset``;
    3. **authorize BEFORE decode**: the decode looks related rows up by the client's ids, so an
       unauthorized caller could otherwise probe which of them are visible;
    4. ``decode_step(instance)``;
    5. ``write_step(mutation, instance, decoded)``, which validates and saves;
    6. ``tail_step(saved)`` when given (delete's snapshot payload), ``{ ok: true }`` for a
       model-less mutation, else the ``refetch_optimized`` row in the payload's object slot.

    ``instance`` is ``None`` on a create and on a plain form. Either step may return a
    ``StepFailure``, which answers the error envelope and rolls back whatever the step wrote. On a
    located row, a failed step or a ``DoesNotExist`` escaping one answers ``conflict`` instead
    when the row is found gone (``utils/write_transaction.py::located_row_vanished``).
    """
    # Before ``open_write_pipeline``, so a refusal never has a partial write to unwind
    # (spec-047 Decision 9).
    check_deadline(info)
    meta = mutation_cls._mutation_meta
    primary_type = mutation_cls._primary_type
    payload_cls = payload_cls_for(mutation_cls)
    # ``target`` is ``None`` only for the model-less plain form, which never locates,
    # holds no located row, and returns before the object-slot tail.
    target = (
        None
        if primary_type is None
        else _WriteTarget(primary_type, payload_object_slot(primary_type), model_for(primary_type))
    )
    locate_target = None if target is None or meta.operation not in ID_OPERATIONS else target

    # A plain ``strawberry.Schema`` execution fails HERE, before any database work. The
    # locate, the relation checks and the re-fetch are all pinned to this alias.
    with open_write_pipeline(mutation_cls) as using:

        def _error_payload(errors: list[FieldError]) -> object:
            # An error envelope never commits, whatever a failed write step inserted first.
            transaction.set_rollback(True, using=using)
            if target is None:
                return payload_cls(ok=False, errors=errors)
            return payload_cls(errors=errors, **{target.slot: None})

        pipeline_context = require_write_pipeline()

        instance = None
        if locate_target is not None:
            # Every error about the addressed row keys to the ``id`` name the client sent.
            pipeline_context.id_name = published_argument_wire_name(info, "id", "id")
            node_id, id_error = coerce_lookup_id(
                id_,
                locate_target.primary_type,
                schema=strawberry_schema_from_info(info),
            )
            if id_error is not None:
                return _error_payload([id_error])
            instance = locate_instance(
                locate_target.primary_type,
                node_id,
                info,
                alias=using,
                select_for_update=meta.select_for_update,
            )
            if instance is None:
                return _error_payload([not_found_error()])
            # An instance-sensitive router answering differently now that the row
            # is known cannot be honored mid-pipeline - fail closed before writing.
            check_instance_write_alias(locate_target.model, using, instance)

        # Captured BEFORE the permission hook can touch the mutable located instance. Everything
        # downstream that claims "the authorized row" compares against THIS value, never the
        # live ``instance.pk`` a hook could have re-pointed.
        authorized_pk = None if instance is None else pk_of(instance)
        pipeline_context.authorized_pk = authorized_pk

        def row_vanished() -> bool:
            return instance is not None and located_row_vanished(
                type(instance),
                authorized_pk,
                using,
            )

        # The aliases the lazy user and permission set are read from, which a read/write router
        # may keep off the write alias (spec-039 Decision 8). ``permission_classes = []``
        # promises the pipeline never touches an auth backend, so it grants none.
        auth_aliases = resolve_auth_aliases() if meta.permission_classes else frozenset[str]()
        # From here until this function returns, any SQL statement on a non-pinned connection
        # raises before it executes (the authorization phase aside), so no hook can write or
        # probe through another database. The locate above precedes the guard and GraphQL
        # completion of the payload follows it.
        with pipeline_alias_guard(mutation_cls.__name__, using):
            # Read-only auth-alias queries are permitted for exactly this call. Resolving
            # permissions here fills the per-user cache, so later ``has_perm`` reads stay
            # cache-only.
            with authorization_phase(auth_aliases):
                mutation = mutation_cls()
                authorize_or_raise(
                    mutation_cls,
                    info,
                    meta.operation,
                    data,
                    instance=instance,
                    mutation=mutation,
                )
                if locate_target is not None and instance is not None:
                    reject_substituted_row(
                        locate_target.model,
                        pk_of(instance),
                        authorized_pk,
                        message=(
                            f"{mutation_cls.__name__}: the located instance's pk changed from "
                            f"{authorized_pk!r} to {pk_of(instance)!r} during "
                            "authorization; an update must "
                            "write the row that was authorized, never a substituted one."
                        ),
                    )

            # A located row removed since the locate makes later reads answer about a row that
            # no longer exists: an omitted M2M re-read as empty, a stored key whose target
            # cascaded away with the row.
            try:
                decoded = decode_step(instance)
                saved = (
                    decoded
                    if isinstance(decoded, StepFailure)
                    else write_step(mutation, instance, decoded)
                )
            except ObjectDoesNotExist:
                if not row_vanished():
                    raise
                return _error_payload([conflict_error()])
            if isinstance(saved, StepFailure):
                errors = saved.errors
                if errors != [conflict_error()] and row_vanished():
                    errors = [conflict_error()]
                return _error_payload(errors)

            if tail_step is not None:
                return tail_step(saved)

            if target is None:
                return payload_cls(ok=True, errors=[])
            # A model-backed flavor's ``write_step`` answers the saved model instance.
            saved_row = require_instance(saved, Model)
            # A returned multi-table child may declare its own independent primary key.
            # Compare and re-fetch the row of the backing model, whose key Django reads
            # from the corresponding inherited field on the returned instance.
            saved_pk = object_result(target.model._meta.pk.value_from_object, saved_row)

            # Whatever the flavor's own validation concluded, an update result whose pk drifted
            # from the authorized snapshot is never re-fetched into a success payload.
            if meta.operation == "update":
                reject_substituted_row(
                    target.model,
                    saved_pk,
                    authorized_pk,
                    message=(
                        f"{mutation_cls.__name__}: the write step returned "
                        f"{target.model.__name__} pk={saved_pk!r}, but the located, "
                        f"authorized row is pk={authorized_pk!r}; an update must write "
                        "the row that was "
                        "authorized, never a substituted one."
                    ),
                )

            obj = refetch_optimized(
                target.primary_type,
                saved_pk,
                info,
                alias=using,
            )
            if obj is None:
                # The written row is gone: a save hook or receiver deleted it, or another
                # transaction did after ``save_located_row``'s existence check.
                return _error_payload([conflict_error()])
            return payload_cls(errors=[], **{target.slot: obj})


def _decode_relations(
    data: object,
    info: Info[object, object],
    *,
    specs: Sequence[InputFieldSpec],
    model_fields: ModelFieldIndex,
) -> tuple[dict[str, object], _M2MAssignments, dict[str, object], FieldError | None]:
    """Decode provided input fields into model attrs + M2M key lists.

    The model rider of ``utils/write_values.py::decode_provided_fields``. Returns
    ``(scalar_and_fk_attrs, m2m_assignments, excluded_values, error)``. A foreign key lands under
    ``<field>_id`` as the key the relation stores (the related pk, or the ``to_field`` value). A
    file lands beside the scalars, so an explicit ``null`` meets ``_explicit_null_error`` too
    (spec-037 Decision 6). An ``EXCLUDED`` value is kept apart and never reaches the model
    constructor (spec-040 Decision 6). With an ``error`` the other three are empty.
    """

    def extra(spec: InputFieldSpec) -> dict[str, object]:
        return {"relation_field": model_fields[spec.input_attr]}

    def _model_scalar_decode(
        spec: InputFieldSpec,
        value: object,
    ) -> tuple[object, FieldError | None]:
        graphql_name = spec.graphql_name
        null_error = _explicit_null_error(model_fields[spec.input_attr], graphql_name, value)
        if null_error is not None:
            return None, null_error
        decoded, text_error = decode_scalar_leaf(graphql_name, value)
        if text_error is not None:
            return None, text_error
        overflow_error = _duration_overflow_error(
            graphql_name,
            model_fields[spec.input_attr],
            decoded,
        )
        if overflow_error is not None:
            return None, overflow_error
        stored = _make_aware_if_naive(decoded)
        if unstorable_value(model_fields[spec.input_attr], stored, pinned_write_alias):
            return None, field_error(
                graphql_name,
                UNBINDABLE_TEMPORAL_MESSAGE,
                codes=FIELD_ERROR_CODE_INVALID,
            )
        return stored, None

    def relation_handler(
        dest: dict[str, object],
    ) -> Callable[[InputFieldSpec, object], FieldError | None]:
        return relation_into(
            dest,
            single=_decode_single_relation_id,
            multi=_decode_relation_id_list,
            info=info,
            extra=extra,
        )

    scalar_and_fk_attrs: dict[str, object] = {}
    m2m_keys: dict[str, object] = {}
    excluded_values: dict[str, object] = {}
    scalar_handler = decoded_into(scalar_and_fk_attrs, _model_scalar_decode)

    def _model_excluded_decode(
        spec: InputFieldSpec,
        value: object,
    ) -> tuple[object, FieldError | None]:
        graphql_name = spec.graphql_name
        null_error = _explicit_null_error(model_fields[spec.input_attr], graphql_name, value)
        if null_error is not None:
            return None, null_error
        return value, None

    handlers = {
        RELATION_SINGLE: relation_handler(scalar_and_fk_attrs),
        RELATION_MULTI: relation_handler(m2m_keys),
        FILE: scalar_handler,
        EXCLUDED: decoded_into(excluded_values, _model_excluded_decode),
    }
    error = decode_provided_fields(
        specs,
        data,
        handlers=handlers,
        scalar_handler=scalar_handler,
    )
    if error is not None:
        return {}, [], {}, error
    return scalar_and_fk_attrs, list(m2m_keys.items()), excluded_values, None


def _explicit_null_error(
    django_field: ModelField,
    field_name: str,
    value: object,
) -> FieldError | None:
    """Reject an explicit ``null`` on a non-nullable column or foreign key.

    It is refused at decode because ``full_clean`` skips a ``blank=True`` column holding an empty
    value, ``None`` included. The database's ``NOT NULL`` error would then come from the write,
    naming no field on an update, and on a create named only after the failed INSERT. ``None`` on a
    ``null=True`` column is left to ``full_clean``, which refuses it unless the column is
    ``blank=True`` too.
    """
    if value is not None:
        return None
    if django_field.null:
        return None
    return null_field_error(field_name, require(django_field, is_concrete_field))


def _duration_overflow_error(
    graphql_name: str,
    django_field: ModelField,
    value: object,
) -> FieldError | None:
    """Answer text spelling a span past ``timedelta``'s range as the column's ``overflow`` error.

    For a ``DurationField`` a project maps to a text scalar. The column's own ``to_python`` lets
    ``parse_duration``'s ``OverflowError`` out for such text, so the form field the column builds
    is asked first (spec-036 Decision 8). Any other text is left to ``clean_fields``, whose
    ``invalid`` error stands.
    """
    if not (isinstance(django_field, DurationField) and isinstance(value, str)):
        return None
    form_field = require_instance(django_field.formfield(), FormField)
    try:
        _ = form_field.to_python(value)
    except ValidationError as exc:
        if exc.code == _DURATION_OVERFLOW_CODE:
            return field_error(graphql_name, exc.messages, codes=[exc.code])
    return None


#: The code Django's ``forms.DurationField`` refuses a span past ``timedelta``'s range with.
_DURATION_OVERFLOW_CODE = "overflow"


def _make_aware_if_naive(value: object) -> object:
    """Make a naive ``datetime`` input timezone-aware under ``USE_TZ``.

    It is read in the current time zone, as DRF's ``DateTimeField`` reads one. Left naive, Django
    warns at ``save()`` (an error under ``-W error``) and reads it in the default time zone.
    A ``date`` or a ``time`` is returned unchanged.
    """
    if (
        django_setting("USE_TZ")
        and isinstance(value, datetime.datetime)
        and timezone.is_naive(value)
    ):
        return timezone.make_aware(value)
    return value


def _decode_single_relation_id(
    value: object,
    *,
    graphql_name: str,
    related_model: type[models.Model],
    key_attname: str | None,
    info: Info[object, object],
    relation_field: ModelField,
) -> tuple[object, FieldError | None]:
    """Decode one FK / OneToOne id via the shared set decoder (spec-036 Decision 8 / 10).

    Returns the key the column stores (the related pk, or the ``to_field`` value) for the row
    ``decode_visible_relation_ids`` admits. ``single=True`` keys a text error to the input itself
    (``editionId``), not to an element of the one-element list built here. An explicit ``None``
    decodes to ``None`` without a query on a nullable relation and is ``_explicit_null_error``'s
    error on any other.
    """
    if value is None:
        return None, _explicit_null_error(relation_field, graphql_name, value)
    decoded = decode_visible_relation_ids(
        [value],
        graphql_name=graphql_name,
        related_model=related_model,
        info=info,
        async_recourse=_MUTATION_ASYNC_RECOURSE,
        key_attname=key_attname,
        single=True,
    )
    if decoded[1] is not None:
        return None, decoded[1]
    return decoded[0][0], None


def _decode_relation_id_list(
    value: object,
    *,
    graphql_name: str,
    related_model: type[models.Model],
    key_attname: str | None,
    info: Info[object, object],
    relation_field: ModelField,
) -> tuple[list[object], FieldError | None]:
    """Decode an M2M ``list[<id>]`` to stored keys: null-reject, then the shared set decoder.

    The list replaces the whole set, so ``[]`` is the clear, and an explicit ``null``, which the
    generated optional field admits, is a ``FieldError``. Each key is what the through row stores
    for that target (its pk, or a ``to_field`` value), the value ``_assign_m2m``'s ``.set()``
    takes.
    """
    del relation_field  # M2M nullability is the list contract, not the field's ``null``.
    if value is None:
        return [], field_error(
            graphql_name,
            f"Relation {graphql_name!r} cannot be null; send an empty list to clear it.",
            codes=FIELD_ERROR_CODE_NULL,
        )
    decoded = decode_visible_relation_ids(
        value,
        graphql_name=graphql_name,
        related_model=related_model,
        info=info,
        async_recourse=_MUTATION_ASYNC_RECOURSE,
        key_attname=key_attname,
    )
    if decoded[1] is not None:
        return [], decoded[1]
    return decoded[0], None


def locate_instance(
    target_type: type[DjangoType],
    node_id: object,
    info: Info[object, object],
    *,
    alias: str,
    select_for_update: bool = True,
) -> models.Model | None:
    """Locate an update / delete row through the visibility ``get_queryset`` (spec-036 Decision 10).

    Returns ``None`` for a hidden row, for a missing one, and for one ``node_id`` matches only
    through the key column's collation (``utils/querysets.py::names_row``), so the caller answers
    all three alike. An ``async def get_queryset`` raises ``SyncMisuseError``, and a hook that
    re-routes away from ``alias`` is refused (``pin_write_queryset``).

    The row is read through the model's base manager over the visibility queryset reduced to a pk
    subquery. The ``Meta.select_for_update`` lock rides that read, never the consumer's queryset,
    whose joins, unions or annotations a ``FOR UPDATE`` cannot carry (``base_locked_queryset``).
    A locked row is confirmed by a fresh visibility read (``rows_visible_after_lock``), so one a
    concurrent commit hid while the lock waited is not found either. On a backend without
    ``FOR UPDATE``, such as SQLite, Django skips the clause silently.
    """
    model = model_for(target_type)
    visible = pin_write_queryset(
        apply_type_visibility_sync(
            target_type,
            initial_queryset(target_type),
            info,
            _MUTATION_ASYNC_RECOURSE,
        ),
        alias,
    )
    queryset = (base_locked_queryset if select_for_update else base_visible_queryset)(
        model,
        alias,
        visible,
    )
    try:
        instance = queryset.get(pk=node_id)
    except model.DoesNotExist:
        return None
    if not names_row(instance, node_id):
        return None
    # The locked read kept its pre-wait visibility snapshot; a fresh statement confirms the row.
    if (
        select_for_update
        and locks_rows(alias)
        and not rows_visible_after_lock(model, alias, visible, [pk_of(instance)])
    ):
        return None
    return instance


def _column_field_names(model: type[models.Model]) -> set[str]:
    """Return the name of every forward field of ``model``, a column-less one included."""
    return {field.name for field in model._meta.get_fields() if hasattr(field, "column")}


def _unprovided_exclude(row: models.Model, provided_attrs: AbstractSet[str]) -> list[str]:
    """Compute the ``validate_unique`` / ``validate_constraints`` exclude for a decoded row.

    Every field the input did not provide, **minus any that shares a check with a provided one**
    (``_constraint_groups``): a ``name``-only update still validates ``unique_item_per_category``
    against the row's own ``category`` (spec-036 Decision 8).

    ``pk`` is never excluded: Django names a composite key's check by its member columns
    and skips it when either ``pk`` or a member is excluded.
    """
    keep_validating = {"pk"}
    for group in _constraint_groups(row):
        if group & provided_attrs:
            keep_validating |= group

    return sorted(_column_field_names(type(row)) - provided_attrs - keep_validating)


def _constraint_groups(row: models.Model) -> list[set[str]]:
    """Return the field-name set of every multi-field check ``full_clean`` runs for ``row``.

    Django's own answers over the model and every parent: ``Model.get_constraints``, each
    constraint's group being every field its ``validate`` tests against ``exclude``
    (``_constraint_members``), and ``Model._get_unique_checks``, whose unique checks are
    ``(model, names)`` (``unique_together``, a composite primary key) and whose date checks
    are ``(model, lookup, field, date field)`` (``unique_for_date`` / ``_month`` /
    ``_year``). A one-field check has no co-member to keep, so it forms no group.
    """
    unique_checks, date_checks = list_of(call_method(row, "_get_unique_checks"))
    unique_names = [list_of(list_of(check)[1]) for check in list_of(unique_checks)]
    return [
        *(
            _constraint_members(declarer, constraint)
            for declarer, constraints in row.get_constraints()
            for constraint in constraints
        ),
        *(
            _member_field_names(type(row), map(str, names))
            for names in unique_names
            if len(names) > 1
        ),
        *(set(map(str, list_of(check)[2:])) for check in list_of(date_checks)),
    ]


def _constraint_members(declarer: type[models.Model], constraint: BaseConstraint) -> set[str]:
    """Return the field names ``constraint.validate`` skips the constraint over when excluded.

    Django's constraints return from ``validate`` without checking when ``exclude``
    names any of their ``fields`` (``UniqueConstraint``), any column their
    ``expressions`` reference (``UniqueConstraint``; postgres ``ExclusionConstraint``,
    whose entries are ``(expression, operator)`` pairs and whose expression may be a
    field name), or any column their ``condition`` references (``UniqueConstraint``,
    ``CheckConstraint``, ``ExclusionConstraint``; on Django 5.2 a condition over an
    excluded column raises ``FieldError``, which ``validate`` swallows the same way); a
    generated member counts every column its expression references. Each name is the
    field's ``name`` (an attname or ``pk`` resolves to its field), the spelling
    ``exclude`` carries.
    """
    references: list[str] = [
        str(name) for name in list_of(read_attr(constraint, "fields", None) or ())
    ]
    for entry in list_of(read_attr(constraint, "expressions", None) or ()):
        expression = entry[0] if is_tuple(entry) else entry
        if is_str(expression):
            references.append(expression.split(LOOKUP_SEP, 1)[0])
        else:
            references.extend(_expression_references(declarer, expression))
    condition = read_attr(constraint, "condition", None)
    if condition is not None:
        references.extend(_expression_references(declarer, condition))
    return _member_field_names(declarer, references)


def _expression_references(model: type[models.Model], expression: object) -> list[str]:
    """Return the first path segment of every name ``expression`` references on ``model``.

    Django's own walk, ``Model._get_expr_references``: the one constraint validation
    and ``GeneratedField`` read.
    """
    return [
        require(require(path, is_tuple)[0], is_str)
        for path in list_of(call_method(model, "_get_expr_references", expression))
    ]


def _member_field_names(declarer: type[models.Model], names: Iterable[str]) -> set[str]:
    """Resolve constraint member ``names`` on ``declarer`` to field names, generated inputs added.

    ``pk`` names ``declarer``'s primary key and an attname its field (``Options.get_field``
    answers both); a ``GeneratedField`` member adds every column its expression
    references, as ``validate`` recurses into it.
    """
    members: set[str] = set()
    pending = list(names)
    while pending:
        name = pending.pop()
        field = declarer._meta.pk if name == "pk" else declarer._meta.get_field(name)
        if field.name in members:
            continue
        members.add(field.name)
        if isinstance(field, GeneratedField):
            pending.extend(_expression_references(declarer, read_attr(field, "expression")))
    return members


def _assign_m2m(instance: models.Model, m2m_assignments: _M2MAssignments) -> None:
    """Assign provided M2M relations on a saved instance.

    ``.set()`` replaces a relation's whole set, so an empty list clears it; an omitted relation is
    not in ``m2m_assignments`` and is left unchanged. The keys are the values the through rows
    store, which is how ``.set()`` reads a member that is no model instance.
    """
    for m2m_name, keys in m2m_assignments:
        _ = call_method(read_attr(instance, m2m_name), "set", keys)


def refetch_optimized(
    target_type: type[DjangoType],
    pk: object,
    info: Info[object, object],
    *,
    alias: str,
) -> models.Model | None:
    """Re-fetch the written row by pk + optimizer plan (spec-036 Decision 9).

    **By pk, WITHOUT the visibility ``get_queryset`` filter**: the actor just wrote the row, so
    returning it is not an existence leak. A row the model's default manager hides is read from
    every row of the model instead, without what that manager adds: a filtered default manager is
    not a visibility rule. Because the operation is a ``MUTATION``, the plan introduces no
    ``.only(...)``; it widens one the default manager carries to every selected column.

    The planned relations are loaded before this returns, so a delete's snapshot keeps them once
    the row is gone. The row and those relations are read from ``alias``, where the uncommitted
    write is. Django asks the router again for each prefetch, so each is pinned too
    (``utils/_queryset_private.py::unshared_lookups``); Decision 9 lists the reads that stay with
    the router.
    """
    slot = payload_object_slot(target_type)

    def planned_row(rows: models.QuerySet[models.Model]) -> models.Model | None:
        planned = apply_connection_optimization(
            target_type,
            rows.filter(pk=pk),
            info,
            selection_extractor=mutation_payload_child_selections(slot),
        )
        lookups = unshared_lookups(queryset_prefetch_lookups(planned), alias)
        return planned.prefetch_related(None).prefetch_related(*lookups).first()

    row = planned_row(initial_queryset(target_type).using(alias))
    if row is None:
        row = planned_row(related_queryset(model_for(target_type), using=alias))
    return row


def _run_pipeline_sync(
    mutation_cls: type[DjangoMutation],
    info: Info[object, object],
    data: object,
    id_: object,
) -> object:
    """Run the synchronous model write in the shared pipeline's nested atomic."""
    meta = mutation_cls._mutation_meta

    if meta.operation == "delete":
        return _run_delete(mutation_cls, info, id_)

    return run_model_write(
        mutation_cls,
        info,
        data,
        id_,
        write_step=_model_write_step,
    )


def run_model_write(
    mutation_cls: type[DjangoMutation],
    info: Info[object, object],
    data: object,
    id_: object,
    *,
    write_step: _ModelWriteStep,
) -> object:
    """Run a model create / update through the shared skeleton with ``write_step``.

    The ONE model wiring of ``run_write_pipeline_sync``: the model flavor passes
    ``_model_write_step`` and the register rider its password-aware one
    (``auth/mutations.py::_register_write_step``).
    """
    model = model_for(mutation_cls._primary_type)
    # A create / update has an input, so the bind stashed the decode's reverse maps;
    # their wire names are read from the executing schema once per request.
    specs = published_input_specs(info, mutation_cls._input_field_specs)
    return run_write_pipeline_sync(
        mutation_cls,
        info,
        data,
        id_,
        decode_step=lambda instance: _model_decode_step(
            model,
            data,
            info,
            instance=instance,
            specs=specs,
            model_fields=_bound_model_fields(mutation_cls),
        ),
        write_step=lambda _mutation, instance, decoded: write_step(
            mutation_cls,
            instance,
            decoded,
            specs=specs,
        ),
    )


def _model_decode_step(
    model: type[models.Model],
    data: object,
    info: Info[object, object],
    *,
    instance: models.Model | None,
    specs: Sequence[InputFieldSpec],
    model_fields: ModelFieldIndex,
) -> _ModelDecoded | StepFailure:
    """Run the model ``decode_step``: relation-decode + construct / ``setattr``.

    A create builds a fresh row from the decoded attrs; an update sets them on the located row.

    A forward ``ForeignObject`` that is not a ``ForeignKey`` is written through its carrier
    columns, which decode as scalars. Once the row holds them, each such link a sent carrier
    belongs to is read through its target's visibility (``_hidden_carrier_link_errors``), so a
    permitted writer cannot attach a row they could not see through carriers either.

    An ``EXCLUDED`` value stays off the row but still counts as provided, so ``full_clean``
    validates its column (spec-040 Decision 6).
    """
    scalar_and_fk_attrs, m2m_assignments, excluded_values, decode_error = _decode_relations(
        data,
        info,
        specs=specs,
        model_fields=model_fields,
    )
    if decode_error is not None:
        return StepFailure([decode_error])

    if instance is None:
        target = model(**scalar_and_fk_attrs)
    else:
        target = instance
        for attr, value in scalar_and_fk_attrs.items():
            setattr(target, attr, value)
    carrier_errors = _hidden_carrier_link_errors(
        target,
        scalar_and_fk_attrs.keys(),
        info,
        specs=specs,
        model_fields=model_fields,
    )
    if carrier_errors:
        return StepFailure(carrier_errors)

    # FK attrs map back through the bind-time index (``category_id`` -> ``category``); a blind
    # ``_id`` suffix strip would mangle a scalar such as ``library.TaggedItem.object_id``, so its
    # column would read as unprovided and skip ``full_clean`` validation.
    provided = {model_fields[attr].name for attr in (*scalar_and_fk_attrs, *excluded_values)} | {
        name for name, _keys in m2m_assignments
    }
    exclude = CleanExcludes(
        fields=sorted(_column_field_names(model) - provided),
        checks=_unprovided_exclude(target, provided),
    )
    return _ModelDecoded(target, m2m_assignments, exclude, excluded_values)


def _hidden_carrier_link_errors(
    target: models.Model,
    sent_attrs: AbstractSet[str],
    info: Info[object, object],
    *,
    specs: Sequence[InputFieldSpec],
    model_fields: ModelFieldIndex,
) -> list[FieldError]:
    """Read every carrier-written link a sent column belongs to (``hidden_carrier_errors``).

    ``target`` holds the decoded values, so each carrier reads as the write stores it: the
    sent value, or the stored one a partial update keeps.
    """
    sent: dict[object, str] = {
        model_fields[spec.input_attr]: spec.graphql_name
        for spec in specs
        if spec.input_attr in sent_attrs
    }
    return hidden_carrier_errors(
        type(target),
        sent,
        lambda carrier: read_attr(target, carrier.attname),
        info,
        _MUTATION_ASYNC_RECOURSE,
    )


def _model_write_step(
    mutation_cls: type[DjangoMutation],
    instance: models.Model | None,
    decoded: _ModelDecoded,
    *,
    specs: Sequence[InputFieldSpec],
) -> models.Model | StepFailure:
    """Run the model ``write_step``: ``full_clean`` -> ``save`` -> M2M.

    ``instance`` (the located row, ``None`` on a create) picks the save: ``save_new_row`` or
    ``forced_save_or_field_errors``. ``specs`` are the request's published specs: a validation
    error on a field the input exposes is keyed to the name its spec carries.

    ``decoded``'s ``excluded_values`` are never read: only a flavor that knows what such a value
    means can write it, and it does so before it calls this
    (``auth/mutations.py::_register_write_step``).
    """
    target, m2m_assignments, exclude = decoded.target, decoded.m2m_assignments, decoded.exclude

    # ``full_clean`` and a save-time ``ValidationError`` key through one map, built only on a
    # failure path.
    def error_key_map() -> ErrorKeyMap:
        model_fields = _bound_model_fields(mutation_cls)
        return build_error_key_map(
            specs,
            keys_of=lambda spec: model_field_error_names(model_fields[spec.input_attr]),
        )

    clean_errors = _full_clean_or_field_errors(
        target,
        exclude=exclude,
        error_key_map=error_key_map,
    )
    if clean_errors is not None:
        return StepFailure(clean_errors)

    # The pinned-alias WRITE phase opens for exactly the save + M2M assignment:
    # the guarded phases before it (full_clean included) are database-read-only
    # under the pipeline's phased alias guard.
    with pipeline_write_phase():
        if instance is None:
            # A failed INSERT names each omitted ``blank=True, null=False`` column it sent as
            # ``NULL``, but only when ``target``'s own save was refused, never another write a
            # consumer ``save()`` ran.
            write_error = save_or_field_errors(
                lambda: save_new_row(target),
                error_key_map=error_key_map,
                integrity_errors=lambda exc: refused_null_errors(
                    refused_save(type(target), exc),
                    error_key_map(),
                    row=target,
                ),
            )
        else:
            write_error = forced_save_or_field_errors(target, error_key_map=error_key_map)
        if write_error is None:
            write_error = save_or_field_errors(
                lambda: _assign_m2m(target, m2m_assignments),
                error_key_map=error_key_map,
            )
    if write_error is not None:
        return StepFailure(write_error)
    return target


def save_new_row(row: models.Model) -> None:
    """Persist a create's freshly built ``row``, never as an UPDATE of an existing row.

    When ``adds_by_update_first(row)`` holds, a plain ``Model.save()`` tries an UPDATE first, so it
    would overwrite a row another transaction committed under the same key and report it as
    created. That row saves with ``force_insert``, which makes the competing row an
    ``IntegrityError``. The ``(Model,)`` tuple extends the INSERT to every multi-table parent,
    which ``force_insert=True`` leaves on UPDATE-then-INSERT.

    A consumer ``save()`` override must pass the keyword through. Any other row takes a plain
    ``save()``, so an override that saves twice keeps working on a key Django assigns or defaults;
    on a client-assigned key its second save is that ``IntegrityError``.
    """
    if adds_by_update_first(row):
        row.save(force_insert=(Model,))
    else:
        row.save()


def save_located_row(row: models.Model) -> None:
    """Persist an update's located ``row``, never as an INSERT of a row that vanished.

    A plain ``Model.save()`` would re-INSERT a row another transaction deleted since the locate and
    report it as updated. ``force_update`` makes zero matched rows Django's zero-row signal, which
    ``forced_save_or_field_errors`` answers as ``conflict``. It covers the row's own table only, so
    a multi-table row also names its loaded columns in ``update_fields``
    (``located_row_update_fields``), which ``Model._save_parents`` hands every parent table.

    Django counts a table that contributes no column to that set as updated, without a statement.
    Such a row is therefore checked for existence first, before ``save()`` and its signals; one
    deleted after the check is left to the post-write re-fetch. When no table contributes a
    column the row saves with ``force_update`` alone, since an empty ``update_fields`` skips the
    save. A single-table row keeps ``update_fields=None`` and runs no extra query.

    A consumer ``save()`` override must pass on the keywords it receives.
    """
    update_fields = located_row_update_fields(row)
    tables = _tables_of(row)
    if len(tables) > 1 and any(
        not any(field.name in update_fields for field in table._meta.local_concrete_fields)
        for table in tables
    ):
        model = type(row)
        if not model._base_manager.using(row._state.db).filter(pk=pk_of(row)).exists():
            raise not_updated_exceptions(model)[0]("Forced update did not affect any rows.")
    if update_fields:
        row.save(force_update=True, update_fields=update_fields)
    else:
        row.save(force_update=True)


def _tables_of(row: models.Model) -> tuple[type[models.Model], ...]:
    """Return the concrete models whose tables ``row`` spans: its own and each parent's.

    A proxy contributes no table of its own and lists its concrete model among its
    parents, so it answers with that model's chain; more than one entry means a parent
    link joins a second table.
    """
    model = type(row)
    return tuple(table for table in (model, *model._meta.all_parents) if not table._meta.proxy)


def located_row_update_fields(row: models.Model) -> tuple[str, ...]:
    """Return the columns an update of the multi-table ``row`` names in ``update_fields``.

    Every concrete column of every table the row spans, minus key, generated and deferred ones:
    the set ``Model.save()`` computes itself for a deferred row, so the statements are those of a
    plain forced save. Empty for a single-table row, a proxy of one included, whose one table
    ``force_update`` covers.
    """
    tables = _tables_of(row)
    if len(tables) == 1:
        return ()
    deferred = row.get_deferred_fields()
    return tuple(
        field.name
        for field in type(row)._meta.concrete_fields
        if not is_row_key_column(field) and not field.generated and field.attname not in deferred
    )


def adds_by_update_first(row: models.Model) -> bool:
    """Return whether saving the added ``row`` would try an UPDATE on one of its tables.

    Django's documented rule for a row being added, read per table the way ``Model._save_table``
    applies it: the key is set, and not every key column has a ``default`` / ``db_default``. A
    multi-table parent link is skipped: it takes its parent's key in ``Model._save_parents``, so
    the parent table answers for it.
    """
    for model in (type(row), *type(row)._meta.all_parents):
        pk_fields = model._meta.pk_fields
        if any(getattr(field.remote_field, "parent_link", False) for field in pk_fields):
            continue
        if all(read_attr(row, field.attname) is not None for field in pk_fields) and not all(
            field.has_default() or field.has_db_default() for field in pk_fields
        ):
            return True
    return False


def forced_save_or_field_errors(
    target: models.Model,
    *,
    error_key_map: Callable[[], ErrorKeyMap | None],
    save_callable: Callable[[], object] | None = None,
) -> list[FieldError] | None:
    """Save the located ``target`` as an update; map races to the envelope else ``None``.

    ``save_or_field_errors`` with the disappearing-row contract on top: a zero-row forced update is
    the ``conflict`` envelope when ``located_row_vanished`` finds the row gone, and otherwise its
    error propagates. ``save_callable`` replaces the default ``save_located_row(target)``
    for a flavor that wraps more around that save (the ``ModelForm``'s ``commit=False`` split).
    """
    alias = require_write_pipeline().alias

    def save() -> None:
        # The save gets its OWN savepoint: without one, the zero-row exception escaping Django's
        # ``save_base`` flags ``needs_rollback`` on the PIPELINE transaction, and the absence
        # probe below could not run.
        with transaction.atomic(using=alias):
            if save_callable is None:
                save_located_row(target)
            else:
                _ = save_callable()

    try:
        return save_or_field_errors(save, error_key_map=error_key_map)
    except not_updated_exceptions(type(target)):
        if located_row_vanished(type(target), pk_of(target), alias):
            return [conflict_error()]
        raise


def _run_delete(
    mutation_cls: type[DjangoMutation],
    info: Info[object, object],
    id_: object,
) -> object:
    """Delete rider of ``run_write_pipeline_sync``: snapshot-before-delete via ``tail_step``.

    The tail returns the snapshot because the default re-fetch would find no row. ``data`` is
    ``None``: a delete takes no input for the permission checks to read.
    """
    primary_type = mutation_cls._primary_type
    payload_cls = payload_cls_for(mutation_cls)
    slot = payload_object_slot(primary_type)
    return run_write_pipeline_sync(
        mutation_cls,
        info,
        None,
        id_,
        decode_step=lambda _instance: None,
        # A delete always locates: a missing row returned the not-found envelope
        # before the write step, so the step receives the located row.
        write_step=lambda _mutation, instance, _decoded: _delete_write_step(
            mutation_cls,
            info,
            require_instance(instance, Model),
        ),
        tail_step=lambda snapshot: payload_cls(errors=[], **{slot: snapshot}),
    )


def _delete_write_step(
    mutation_cls: type[DjangoMutation],
    info: Info[object, object],
    instance: models.Model,
) -> models.Model | StepFailure:
    """Snapshot the authorized row, then delete it (spec-036 snapshot-before-delete).

    The deletion runs against the **located instance**, not the returned snapshot:
    ``Model.delete()`` sets ``pk`` to ``None`` on the object it is called on, and the payload must
    keep the deleted id for the client's cache eviction. A missing snapshot means the located row
    has vanished, which is a ``conflict`` before any ``delete()`` override runs.
    """
    pipeline_context = require_write_pipeline()
    snapshot = refetch_optimized(
        mutation_cls._primary_type,
        pipeline_context.authorized_pk,
        info,
        alias=pipeline_context.alias,
    )
    if snapshot is None:
        return StepFailure([conflict_error()])
    # The DELETE statements run inside the pinned-alias write phase; the
    # snapshot re-fetch above and the permission phase stay read-only.
    with pipeline_write_phase():
        delete_errors = _delete_or_field_errors(instance)
    if delete_errors is not None:
        return StepFailure(delete_errors)
    return snapshot


def _delete_or_field_errors(instance: models.Model) -> list[FieldError] | None:
    """Delete the located instance and return its field errors, or ``None`` on success.

    A delete ``PROTECT`` or ``RESTRICT`` refuses is the ``protected`` envelope, any other
    ``IntegrityError`` the ``constraint`` one, and a ``ValidationError`` from consumer code keeps
    its keys verbatim, since a delete has no input fields (spec-036 Decision 8).

    **Zero-target-row delete is a ``conflict``**: a zero count for the target model in Django's own
    ``(total, per_model)`` return means another transaction removed the row, and a success would
    claim a deletion that did not happen. A consumer ``delete()`` override returning anything else
    (a soft-delete mixin's ``None``) reports no count, so a return without raising is success. A
    row-existence probe is no substitute: a hard-deleting override returning ``None`` would read
    as a false conflict.
    """
    try:
        result: object = instance.delete()
    except (ProtectedError, RestrictedError):
        return [
            field_error(
                "",
                "Cannot delete: other rows reference this one and are protected.",
                codes=FIELD_ERROR_CODE_PROTECTED,
            ),
        ]
    except IntegrityError:
        return integrity_error_field_errors()
    except ValidationError as exc:
        return validation_error_to_field_errors(exc)
    if not is_exact_pair(result):
        return None
    _total, per_model = result
    if is_exact_dict(per_model) and per_model.get(instance._meta.label, 0) == 0:
        return [conflict_error()]
    return None


def authorize_or_raise(
    mutation_cls: _AuthorizedClass,
    info: Info[object, object],
    operation: str,
    data: object,
    *,
    instance: models.Model | None,
    mutation: DjangoMutation | DjangoFormMutation | None = None,
) -> None:
    """Run ``check_permission``; a ``False`` return raises a top-level ``GraphQLError``.

    A denial is never a ``FieldError`` (spec-036 Decision 15). Any return that is not a ``bool``, a
    coroutine included, is refused by ``_require_sync_bool_auth_result`` instead of being read as
    "allow". A caller that already holds the ``mutation`` instance passes it, so a
    ``check_permission`` override can keep per-request state; otherwise one is built here.
    """
    holder = mutation_cls() if mutation is None else mutation
    allowed = _require_sync_bool_auth_result(
        holder.check_permission(info, operation, data, instance),
        owner=mutation_cls.__name__,
        method="check_permission",
    )
    if not allowed:
        # The message names the primary type, or the class itself where there is none (a plain
        # form, the auth ``logout`` holder).
        primary_type = mutation_cls._primary_type
        target_name = introspection.name(mutation_cls if primary_type is None else primary_type)
        raise GraphQLError(f"Not authorized to {operation} {target_name}.")


def _full_clean_or_field_errors(
    instance: models.Model,
    *,
    exclude: CleanExcludes,
    error_key_map: Callable[[], ErrorKeyMap],
) -> list[FieldError] | None:
    """Run ``Model.full_clean``'s sequence with two excludes; return the mapped errors or ``None``.

    1. ``full_clean(exclude=exclude.fields)`` without its uniqueness and constraint checks, so the
       model's own ``full_clean`` override and its model-wide ``clean()`` still run.
    2. A provided column that then holds a value the write alias cannot store is ``invalid``,
       before a uniqueness query binds it.
    3. ``validate_unique()`` and ``validate_constraints()`` with ``exclude.checks`` plus every
       field an earlier step failed, the errors merged as ``Model.full_clean`` merges them.

    ``utils/query_bind.py::date_checks_guarded`` guards the date checks of an audited Django body
    and no other. ``error_key_map`` is called only on a failure. spec-036 Decision 8 says why there
    are two excludes.
    """
    errors: dict[str, list[ValidationError]] = {}
    unprovided = set(exclude.fields)
    provided = {field.name for field in instance._meta.concrete_fields} - unprovided
    with date_checks_guarded(
        instance,
        provided=provided,
        alias=pinned_write_alias(),
        answer=lambda key, error: {key: [error]},
    ):
        try:
            instance.full_clean(
                exclude=exclude.fields,
                validate_unique=False,
                validate_constraints=False,
            )
        except ValidationError as exc:
            errors = exc.update_error_dict(errors)
        errors |= unstorable_value_errors(
            ValidationError,
            (
                (field.name, field, read_attr(instance, field.attname))
                for field in instance._meta.concrete_fields
                if field.name in provided and field.name not in errors
            ),
            pinned_write_alias,
        )
        checks = set(exclude.checks)
        for validate in (instance.validate_unique, instance.validate_constraints):
            checks |= {name for name in errors if name != NON_FIELD_ERRORS}
            try:
                validate(exclude=checks)
            except ValidationError as exc:
                errors = exc.update_error_dict(errors)
    if errors:
        return validation_error_to_field_errors(ValidationError(errors), error_key_map())
    return None


def _bound_model_fields(mutation_cls: type[DjangoMutation]) -> ModelFieldIndex:
    """Return the input-attr -> model-field index the bind stashed for a create / update.

    Only a bound create / update holds one: a delete has no input and an unbound class
    no bind, so reading it there raises ``TypeError``.
    """
    model_fields = mutation_cls._model_fields_by_attr
    if model_fields is None:
        raise TypeError(
            f"{mutation_cls.__name__} holds no bound model-field index; "
            "only a bound create or update mutation decodes input.",
        )
    return model_fields


def save_or_field_errors(
    save_callable: Callable[[], object],
    *,
    error_key_map: Callable[[], ErrorKeyMap | None],
    integrity_errors: Callable[[IntegrityError], list[FieldError]] | None = None,
) -> list[FieldError] | None:
    """Run ``save_callable()``; map a save-time failure to the envelope else ``None``.

    The one save-time catch of every write flavor (spec-036 Decision 8). A model or
    ``ModelForm`` update goes through ``forced_save_or_field_errors``, which wraps this. Two
    failures map, and nothing else:

    - an ``IntegrityError`` (a race, or a constraint validation did not cover) returns
      ``integrity_errors(exc)``, the caller's diagnosis of the refused row, or the ``"__all__"``
      ``constraint`` envelope when no ``integrity_errors`` is given. The diagnosis must read
      memory only, since the failed connection may refuse a query;
    - a Django ``ValidationError`` raised by consumer save-time code returns
      ``validation_error_to_field_errors`` keyed through ``error_key_map()``, built only on this
      failure path (``None`` keys every name verbatim).

    Any other exception, a ``ValueError`` included, propagates. The caller must roll back on a
    returned error, as the skeleton's envelope does: the save may have written rows before it
    raised, and may have left the connection flagged ``needs_rollback``.
    """
    try:
        _ = save_callable()
    except IntegrityError as exc:
        if integrity_errors is None:
            return integrity_error_field_errors()
        return integrity_errors(exc)
    except ValidationError as exc:
        return validation_error_to_field_errors(exc, error_key_map())
    return None


def coerce_lookup_id(
    id_: object,
    target_type: type[DjangoType],
    *,
    schema: Schema | None = None,
) -> tuple[object, FieldError | None]:
    """Coerce the update/delete ``id:`` to a pk: GlobalID for a Relay primary, raw pk otherwise.

    Returns ``(pk, None)`` on success or ``(None, FieldError)`` otherwise, the error keyed to the
    argument's published name. The target primary's Relay shape picks the reading, never the value:

    - **Relay-Node primary**, through ``decode_model_global_id`` against the mutation's target
      model. A malformed id, a raw pk string or a well-formed id for another model is ``invalid``
      before any query, never coerced to a bare pk that would target the same-pk row of the right
      model. A node id that is no valid pk literal, or an id whose ``relay.NodeID`` attribute is no
      model field, is ``not_found``. ``schema`` is the executing schema, which a
      ``type``-strategy id's published name is resolved through.
    - **Any other primary**, through ``coerce_relation_pk_or_none``. A value the pk column cannot
      hold is ``not_found``, and text the database cannot encode is ``invalid``
      (``unstorable_text_error``), each before the locate query would raise the backend's raw
      error. The pk field's own validators are not run, so an id they would refuse still locates a
      row that holds it.

    A text key holding an embedded NUL is ``not_found`` under either reading, since no write stores
    one.
    """
    target_model = model_for(target_type)
    if not implements_relay_node(target_type):
        pk = coerce_relation_pk_or_none(target_model, id_)
        if pk is None:
            return None, not_found_error()
        text_error = unstorable_text_error(lookup_id_name(), pk)
        if text_error is not None:
            return None, text_error
        return pk, None
    result = decode_model_global_id(id_, target_model, schema=schema)
    if result.status in (GlobalIDDecode.DECODE_FAILED, GlobalIDDecode.WRONG_MODEL):
        return None, field_error(lookup_id_name(), "Invalid id.", codes=FIELD_ERROR_CODE_INVALID)
    if result.status is GlobalIDDecode.UNCOERCIBLE_PK:
        return None, not_found_error()
    return result.pk, None


def not_found_error() -> FieldError:
    """Build the not-found ``FieldError`` on the ``id`` argument (hidden or missing - no existence leak).

    Keyed to the argument's published name (``utils/write_transaction.py::lookup_id_name``).
    """
    return field_error(
        lookup_id_name(),
        "No matching row found.",
        codes=FIELD_ERROR_CODE_NOT_FOUND,
    )


def payload_cls_for(mutation_cls: _AuthorizedClass) -> type[_GeneratedPayload]:
    """Look up the bound payload class in the module that owns its lazy name.

    Bind publishes the class in ``mutations.inputs`` and records its name on the
    mutation. The shared pipeline uses this lookup for the write flavors, and
    delete also uses it for its snapshot tail.
    """
    # An auth permission holder reaching a pipeline is a bound ``login`` / ``logout``
    # holder, whose payload name the auth bind stashed; the bind materialized that
    # payload class as a module global of ``mutations.inputs``.
    return cast(
        "type[_GeneratedPayload]",
        getattr(inputs, require_instance(mutation_cls._payload_type_name, str)),
    )


def make_resolver_entry(
    sync_body: Callable[
        [
            _MutationClassT,
            Info[object, object],
            object,
            object,
        ],
        object,
    ],
) -> _SyncResolverEntry[_MutationClassT]:
    """Return a write flavor's module-level resolver entry over ``sync_body``.

    The entry hands its keyword ``data`` and ``id``, ``UNSET`` when absent, to ``sync_body``
    positionally. The flavors' ``resolve_sync`` seams call it, under either execution mode.
    """

    def resolve_sync(
        mutation_cls: _MutationClassT,
        info: Info[object, object],
        *,
        data: object = UNSET,
        id: object = UNSET,  # noqa: A002 - the GraphQL argument name
    ) -> object:
        """Normalize the ``UNSET``-default kwargs to ``sync_body``'s positional args."""
        return sync_body(mutation_cls, info, data, id)

    return resolve_sync


# The model-flavor module entry point (spec-036 Decision 8), via the shared factory; the
# ``DjangoMutation.resolve_sync`` seam reads it by name.
resolve_mutation_sync: _SyncResolverEntry[type[DjangoMutation]] = make_resolver_entry(
    _run_pipeline_sync,
)
