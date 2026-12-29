"""Neutral write-value primitives shared by the model, form, and serializer flavors.

At decode: the text preflight, choice unwrapping, the relation-id decoders and the kind-routed walk
over a bound write input. Each flavor calls the ones its values need. A relation decoder answers a
row the request may not see exactly as it answers a missing one; ``type_check_relation_id`` alone
reads no visibility.

After a failed save: which row's save the database or a column refused (``refused_save``) and which
of its columns held an empty value they could not store (``unstorable_columns``,
``refused_null_errors``), read from the exception and the in-memory row.
"""

from __future__ import annotations

from enum import Enum
from operator import attrgetter
from traceback import walk_tb
from typing import TYPE_CHECKING

from django.db import DataError, IntegrityError, connections, models
from django.db import Error as DatabaseError
from django.db.models.deletion import ProtectedError, RestrictedError
from django.dispatch import Signal
from strawberry import relay
from strawberry.types.base import get_object_definition

from django_strawberry_framework.registry import registry
from django_strawberry_framework.types.relay import (
    GlobalIDDecode,
    _decode_and_coerce,
    _resolve_real_pks_batched,
    decode_model_global_id,
)

from . import introspection
from ._narrowing import (
    enum_value,
    is_list,
    read_attr,
    require,
)
from .errors import (
    field_error,
    integrity_error_field_errors,
    join_error_path,
    null_field_error,
    relation_field_error,
    unstorable_text,
)
from .input_values import UNSET
from .inputs import FILE, RELATION_MULTI, RELATION_SINGLE
from .querysets import (
    coerce_field_value_or_none,
    identity_key,
    lookup_read_alias,
    names_visible_row,
    objects_present,
    pks_present,
    related_visibility_queryset_or_default,
    visible_related_object,
)
from .relations import carrier_backed_link, is_model_class
from .typing import _FieldAny, object_result, strawberry_schema_from_info
from .write_transaction import pinned_write_alias

if TYPE_CHECKING:
    from collections.abc import Callable, Container, Iterable, Mapping
    from types import FrameType
    from typing import TypeAlias

    from strawberry import Info

    from django_strawberry_framework.types.base import DjangoType
    from django_strawberry_framework.types.relay import _RelayDjangoType
    from django_strawberry_framework.utils.errors import ErrorKeyMap, FieldError

    from .inputs import InputFieldSpec
    from .typing import ConcreteField

    #: One kind handler: decode ``(spec, value)``, store it, and report a ``FieldError``.
    _FieldHandler: TypeAlias = Callable[[InputFieldSpec, object], FieldError | None]
    #: One flavor relation decoder, called with the shared keyword arguments.
    _RelationDecoder: TypeAlias = Callable[..., tuple[object, FieldError | None]]
    #: What ``refused_save`` answers: (row, the save's ``update_fields``, its exception).
    RefusedSave: TypeAlias = tuple[models.Model, Container[str] | None, BaseException]


def unstorable_text_error(field_name: str, value: object) -> FieldError | None:
    """Reject an input value holding text the package refuses to store (lone surrogate, NUL).

    ``utils/errors.py::unstorable_text`` owns the rule and the walk. This is its ``FieldError``,
    keyed to the first refused leaf's dotted path under ``field_name`` (``tags.1``,
    ``attributes.color``, ``rows.0.name``).

    Reject it HERE, before any database-bound work: a uniqueness lookup, an ``INSERT`` or a lookup
    by a text key would raise the backend's own error, which is neither the ``ValidationError`` nor
    the ``IntegrityError`` a write maps, so it would escape as a top-level error with
    ``data: null``. A ``JSON`` value is held to the same rule rather than trusted to its column:
    whether that stores an escaped lone surrogate or NUL depends on the backend and on the field's
    encoder.
    """
    refusal = unstorable_text(field_name, value)
    if refusal is None:
        return None
    return field_error(refusal.path, refusal.message, codes=refusal.code)


def raw_choice_value(value: object) -> object:
    """Unwrap a choice member or the members in a flat list to their raw values.

    A list is rebuilt with its immediate members unwrapped; nested containers keep their contents
    and identity. A string becomes a base ``str``.

    DRF needs the raw value: its ``ChoiceField.to_internal_value`` tests ``data == ""`` for
    ``allow_blank`` before it unwraps an ``Enum``, so the raw ``""`` is what lets it admit a
    submitted ``BLANK`` where blank is allowed.
    """
    if is_list(value):
        return [_raw_choice_scalar(element) for element in value]
    return _raw_choice_scalar(value)


def _raw_choice_scalar(value: object) -> object:
    """Unwrap one non-list value: an enum member to its value, a ``str`` to the base ``str``."""
    raw_value = enum_value(value) if isinstance(value, Enum) else value
    return introspection.plain_str(raw_value)


def coerce_relation_pk_or_none(related_model: type[models.Model], pk: object) -> object:
    """Coerce a raw pk through the target's pk field; ``None`` if uncoercible / out of range.

    For the id of a model with no Relay-shaped primary type, a relation target or the row a
    mutation locates; ``types/relay.py::_coerce_pk_or_none`` is the ``GlobalID`` counterpart. The
    value is cast (``to_python``), prepared for the database the lookup reads
    (``querysets.py::lookup_read_alias``) and held to the range of the column storing it, a
    key-valued pk's referenced column included, so an out-of-range integer is ``None`` here and
    never the driver's ``OverflowError``. The pk field's own validators are not run, so a pk they
    would refuse still names a row that holds it. ``None`` identifies no row: answer it as a
    missing pk is answered and never query with it.
    """
    pk_field = related_model._meta.pk
    return coerce_field_value_or_none(pk_field, pk, alias=lookup_read_alias(related_model))


def relation_takes_global_id(related_primary_type: type[DjangoType] | None) -> bool:
    """Return whether a write-input relation to a target with this primary takes a GlobalID.

    True when the target model's primary ``DjangoType`` is Relay-Node-shaped; a target with no
    registered primary, or a non-Relay one, takes its raw pk. Both ends of a write read this one
    rule: ``mutations/inputs.py::relation_id_scalar`` types the input from it, and the decode picks
    the id's interpretation from it, never from the value, passing ``registry.get`` of the target
    model, the lookup the bind types the input from.
    """
    return related_primary_type is not None and issubclass(related_primary_type, relay.Node)


def type_check_relation_id(
    value: object,
    *,
    graphql_name: str,
    related_model: type[models.Model],
    info: object = None,
    index: int | None = None,
) -> tuple[object, FieldError | None]:
    """Type-check + coerce ONE relation id to a pk.

    The single definition of a well-formed relation id. The branch is the TARGET's, never the
    value's (``relation_takes_global_id`` over the registered primary). A Relay target's raw ``ID``
    string is decoded against ``related_model`` under the schema executing ``info``, whose
    published type names a ``type``-strategy slot carries; any other target's value is coerced
    through its pk field, and ``info`` is not read. Whatever fails there (a malformed string,
    another model's id, an uncoercible value) is the one uniform ``relation_field_error``.

    Visibility is NOT checked here: the caller confirms the pk. The raw-pk branch runs no query; a
    GlobalID whose id is not the pk is resolved to the pk with one.

    The pk then meets ``unstorable_text_error``, before a caller binds it into a query: a lone
    surrogate in the id of a text-keyed target coerces cleanly, while the coercion already answers
    an embedded NUL as naming no row. The preflight's ``invalid`` error is keyed to
    ``graphql_name``, or to ``graphql_name.<index>`` (``boundWith.1``) when ``index`` names the
    id's position in a list.
    """
    if relation_takes_global_id(registry.get(related_model)):
        result = decode_model_global_id(
            value,
            related_model,
            schema=strawberry_schema_from_info(info),
        )
        if result.status is not GlobalIDDecode.OK:
            return None, relation_field_error(graphql_name)
        pk = result.pk
    else:
        pk = coerce_relation_pk_or_none(related_model, value)
        if pk is None:
            return None, relation_field_error(graphql_name)
    text_error = unstorable_text_error(_relation_id_error_path(graphql_name, index), pk)
    if text_error is not None:
        return None, text_error
    return pk, None


def _relation_id_error_path(graphql_name: str, index: int | None) -> str:
    """Key a relation id's error to ``graphql_name``, or to its ``graphql_name.<index>`` element."""
    return graphql_name if index is None else join_error_path(graphql_name, str(index))


def decode_scalar_leaf(graphql_name: str, value: object) -> tuple[object, FieldError | None]:
    """Run the shared scalar leaf decode: choice unwrap, then text preflight.

    Unwrapping MUST happen first: an enum member is not itself a string while its value can be one,
    so a preflight over the member would miss an unstorable choice value. Returns
    ``(decoded, None)`` on success or ``(None, FieldError)``.

    Flavor-specific scalar steps (the model path's explicit-null rejection and naive-datetime
    coercion) stay at the call site, and so does ``utils/errors.py::unstorable_value``: it reads
    the value each flavor stores, which on the form and serializer flavors exists only once their
    own validation has cleaned it.
    """
    decoded = raw_choice_value(value)
    error = unstorable_text_error(graphql_name, decoded)
    if error is not None:
        return None, error
    return decoded, None


def decode_visible_relation(
    value: object,
    *,
    graphql_name: str,
    related_model: type[models.Model],
    info: Info[object, object],
    async_recourse: str,
    skip: Callable[[object], bool],
    project: Callable[[models.Model], object],
    key_attname: str | None,
) -> tuple[object, FieldError | None]:
    """Decode ONE relation id to its visible, flavor-projected value.

    The form and serializer flavors' single-relation decoder, and the owner of their security rule:
    a writer must never attach a row it cannot see. The model flavor, and every flavor's list
    decoder, run ``decode_visible_relation_ids``, which holds the same rule.

    - ``skip(value)`` returns a clear / no-value UNCHANGED, so the bound form's or serializer's own
      validation decides required-ness.
    - ``type_check_relation_id`` checks and coerces the id.
    - ``visible_related_object`` reads the row through the target's visibility. A hidden row is the
      SAME field-keyed ``FieldError`` as a missing one, so nothing leaks that it exists.
    - ``project(obj)`` reduces the visible object to the value the flavor binds: the form's key
      (``forms/resolvers.py::_form_key_of``), the serializer's pk.

    ``key_attname`` is the column the relation stores when it is not the related pk
    (``InputFieldSpec.key_attname``), required so no caller can leave it out: a visible row whose
    key is ``NULL`` names no row through it (``utils/querysets.py::linkable_rows``) and is the same
    relation error, whatever key the flavor binds.

    Returns ``(projected, None)`` on success or ``(None, FieldError)``.
    """
    if skip(value):
        return value, None
    pk, error = type_check_relation_id(
        value,
        graphql_name=graphql_name,
        related_model=related_model,
        info=info,
    )
    if error is not None:
        return None, error
    obj = visible_related_object(related_model, pk, info, async_recourse, key_attname)
    if obj is None:
        return None, relation_field_error(graphql_name)
    return project(obj), None


def hidden_carrier_errors(
    model: type[models.Model],
    sent: Mapping[object, str],
    read: Callable[[ConcreteField], object],
    info: object,
    async_recourse: str,
) -> list[FieldError]:
    """Return the relation ``FieldError`` of each sent carrier whose link names no visible row.

    A forward ``ForeignObject`` that is not a ``ForeignKey`` has no input of its own: each write
    flavor writes its carrier columns as the ordinary columns they are. ``sent`` maps each carrier
    column the request sent to its published input name; ``read`` returns a carrier's value as the
    write will store it, sent or kept (a partial update's stored column, a create's default), so a
    link a single sent carrier completes is read whole.

    A link with a ``NULL`` carrier names no row and is not refused. Any other must name a row the
    target's visibility admits (``utils/querysets.py::names_visible_row``): a hidden or missing one
    is the uniform ``relation_field_error`` on each sent carrier of the link, once per carrier
    however many refused links share it.
    """
    refused: dict[str, None] = {}
    for field in model._meta.get_fields():
        link = carrier_backed_link(field)
        if link is None or not any(carrier in sent for carrier in link.carriers):
            continue
        values = [read(carrier) for carrier in link.carriers]
        if any(value is None for value in values):
            continue
        lookup = dict(zip(link.target_attnames, values, strict=True))
        related_model = require(read_attr(field, "related_model", None), is_model_class)
        if not names_visible_row(related_model, lookup, info, async_recourse):
            refused.update(dict.fromkeys(sent[c] for c in link.carriers if c in sent))
    return [relation_field_error(name) for name in refused]


def decode_visible_relation_ids(
    values: object,
    *,
    graphql_name: str,
    related_model: type[models.Model],
    info: Info[object, object],
    async_recourse: str,
    key_attname: str | None = None,
    project: Callable[[object, object], object] | None = None,
    project_row: Callable[[models.Model], object] | None = None,
    single: bool = False,
) -> tuple[list[object], None] | tuple[None, FieldError]:
    """Type-check each relation id, then confirm the whole set in one visibility query.

    The model flavor's decoder for a single id and a list, and the form and serializer flavors'
    list decoder. ``values`` must be a list even when a consumer input override publishes a wider
    scalar; anything else, ``None`` included, is the relation error, so a flavor with another null
    policy applies it before calling.

    - Each id is checked by the target's id kind, as ``type_check_relation_id`` checks one, its
      text included, before any query binds it. The ids of a Relay target whose id is not the pk
      are mapped to pks in one ``__in`` query per distinct ``(type, id_attr)``; one that matches no
      row is the uniform relation error.
    - An empty list is ``[]`` without touching the database (a valid M2M clear).
    - The pks are then read in ONE ``pk__in`` query through the target's visibility
      (``related_visibility_queryset_or_default``: the default manager when no primary is
      registered). Any pk not among the visible rows, compared by column value (``identity_key``),
      is the same relation error, so hidden and missing are indistinguishable. A repeated id still
      passes.

    The answer is the key the relation stores for each id, read by that same query: the pk, or the
    ``key_attname`` column of a relation keyed by another
    (``utils/relations.py::non_pk_relation_key_attname``). A visible row whose key is ``NULL``
    names no row through it (``utils/querysets.py::linkable_rows``) and is the same relation error.
    ``project(pk, key)`` replaces the answer for a flavor whose field resolves pks (the
    serializer's ``PrimaryKeyRelatedField``); the ``NULL``-key refusal holds either way.

    Without ``project_row`` the first malformed id is answered before any query. ``project_row``
    answers from the visible object instead (the form, whose field may key its choices by any
    column) and judges the ids in list order: the ids before the first malformed one are looked up
    too, so a hidden or missing row there is reported before the later id's own error.

    A text error is keyed to the id's index (``boundWith.1``); ``single`` marks ``values`` as one
    id the caller wrapped in a list, whose error keys to ``graphql_name`` alone. Returns
    ``(keys, None)`` in input order on success or ``(None, FieldError)``.
    """
    if not is_list(values):
        return None, relation_field_error(graphql_name)
    takes_global_id = relation_takes_global_id(registry.get(related_model))
    pks: list[object] = []
    error: FieldError | None = None
    pending: list[tuple[int, type[_RelayDjangoType], object]] = []
    for position, value in enumerate(values):
        index = None if single else position
        if takes_global_id:
            # Only a Relay target reads ``info`` (for the executing schema); raw pks never do.
            intermediate = _decode_and_coerce(
                value,
                related_model,
                schema=strawberry_schema_from_info(info),
            )
            if intermediate.status is not GlobalIDDecode.OK:
                error = relation_field_error(graphql_name)
                break
            # The coerced id is bound into the batched NodeID query below, so it meets the
            # same text preflight ``type_check_relation_id`` holds a raw pk to.
            pk = intermediate.pk
            error = unstorable_text_error(_relation_id_error_path(graphql_name, index), pk)
            if error is not None:
                break
            pending.append((position, intermediate.resolved_type, pk))
        else:
            pk, error = type_check_relation_id(
                value,
                graphql_name=graphql_name,
                related_model=related_model,
                info=info,
                index=index,
            )
            if error is not None:
                break
        pks.append(pk)
    if error is not None and project_row is None:
        return None, error
    if pending:
        resolved = _resolve_real_pks_batched(
            [(resolved_type, coerced) for _, resolved_type, coerced in pending],
        )
        for (position, _resolved_type, _coerced), real_pk in zip(pending, resolved, strict=True):
            if real_pk is None:
                error = relation_field_error(graphql_name)
                del pks[position:]
                break
            pks[position] = real_pk
    if error is not None and (project_row is None or not pks):
        return None, error
    if not pks:
        return [], None
    queryset = related_visibility_queryset_or_default(related_model, info, async_recourse)
    pk_field = related_model._meta.pk
    if project_row is not None:
        rows = objects_present(queryset, pks, key_attname)
        projected: list[object] = []
        for pk in pks:
            row = rows.get(identity_key(pk_field, pk))
            if row is None:
                return None, relation_field_error(graphql_name)
            projected.append(project_row(row))
        return (projected, None) if error is None else (None, error)
    visible = pks_present(queryset, pks, key_attname)
    if not {identity_key(pk_field, pk) for pk in pks} <= visible.keys():
        return None, relation_field_error(graphql_name)
    keys = [visible[identity_key(pk_field, pk)] for pk in pks]
    if project is None:
        return keys, None
    return [project(pk, key) for pk, key in zip(pks, keys, strict=True)], None


#: Default GraphQL error-path: the spec's own wire name.
_GRAPHQL_NAME: Callable[[InputFieldSpec], str] = attrgetter("graphql_name")


def _no_relation_extra(_spec: InputFieldSpec) -> Mapping[str, object]:
    """Default relation-decoder extras: none."""
    return {}


def decoded_into(
    dest: dict[str, object],
    decode: Callable[[InputFieldSpec, object], tuple[object, FieldError | None]],
) -> _FieldHandler:
    """Build a handler that decodes and stores one successful value in ``dest``.

    The key is ``spec.target_name``, the receiving field name or model attribute. A failed decode
    returns its ``FieldError`` and stores nothing.
    """

    def handler(spec: InputFieldSpec, value: object) -> FieldError | None:
        decoded, error = decode(spec, value)
        if error is None:
            dest[spec.target_name] = decoded
        return error

    return handler


def relation_into(
    dest: dict[str, object],
    *,
    single: _RelationDecoder,
    multi: _RelationDecoder,
    info: Info[object, object],
    field_name: Callable[[InputFieldSpec], str] = _GRAPHQL_NAME,
    extra: Callable[[InputFieldSpec], Mapping[str, object]] = _no_relation_extra,
) -> _FieldHandler:
    """RELATION_SINGLE / RELATION_MULTI handler over flavor decoders.

    ``spec.kind`` picks ``multi`` or ``single``, and ``extra`` adds a flavor's own keyword
    arguments (the form's ``form_field``). Null, skip and projection policy stays on the decoder.
    """

    def decode(spec: InputFieldSpec, value: object) -> tuple[object, FieldError | None]:
        decoder = multi if spec.kind == RELATION_MULTI else single
        return decoder(
            value,
            graphql_name=field_name(spec),
            related_model=spec.related_model,
            key_attname=spec.key_attname,
            info=info,
            **extra(spec),
        )

    return decoded_into(dest, decode)


def decode_field_handlers(
    dest: dict[str, object],
    *,
    info: Info[object, object],
    single: _RelationDecoder,
    multi: _RelationDecoder,
    file_dest: dict[str, object] | None = None,
    field_name: Callable[[InputFieldSpec], str] = _GRAPHQL_NAME,
    extra: Callable[[InputFieldSpec], Mapping[str, object]] = _no_relation_extra,
    extra_handlers: Mapping[str, _FieldHandler] | None = None,
) -> tuple[dict[str, _FieldHandler], _FieldHandler]:
    """Build the SCALAR / RELATION_* / FILE handler map the form + serializer flavors share.

    Returns ``(handlers, scalar_handler)`` for ``decode_provided_fields``. ``file_dest`` is the
    form's ``provided_files`` split (Django ``files=``); omitted, FILE lands in ``dest`` (DRF
    ``data``). ``extra_handlers`` spreads last, so it can override a default kind (the serializer's
    nested kinds).

    The model flavor composes its own map from ``decoded_into`` and ``relation_into``, because its
    FILE and M2M destinations replace every default but ``RELATION_SINGLE``.
    """
    relation = relation_into(
        dest,
        single=single,
        multi=multi,
        info=info,
        field_name=field_name,
        extra=extra,
    )
    handlers = {
        RELATION_SINGLE: relation,
        RELATION_MULTI: relation,
        FILE: decoded_into(
            dest if file_dest is None else file_dest,
            lambda _spec, value: (value, None),
        ),
        **(extra_handlers or {}),
    }
    return handlers, decoded_into(
        dest,
        lambda spec, value: decode_scalar_leaf(field_name(spec), value),
    )


def decode_provided_fields(
    specs: Iterable[InputFieldSpec],
    data: object,
    *,
    handlers: Mapping[str, _FieldHandler],
    scalar_handler: _FieldHandler,
) -> FieldError | None:
    """Route each provided input field by ``spec.kind`` through a handler map.

    A field left ``UNSET`` is omitted; an explicit ``None`` is provided. A kind with no handler
    goes to ``scalar_handler``. A field with no spec, and ``data`` that is no Strawberry input, are
    passed over. Returns the first handler ``FieldError`` or ``None``; no later field is decoded.
    """
    definition = get_object_definition(data)
    if definition is None:
        return None
    spec_by_attr = {spec.input_attr: spec for spec in specs}
    for field in definition.fields:
        value: object = getattr(data, field.python_name, UNSET)
        spec = spec_by_attr.get(field.python_name)
        if value is UNSET or spec is None:
            continue
        error = handlers.get(spec.kind, scalar_handler)(spec, value)
        if error is not None:
            return error
    return None


def unstorable_columns(
    instance: models.Model,
    names: Container[str],
    error: BaseException,
    *,
    also: Callable[[_FieldAny, object], bool] | None = None,
    update_fields: Container[str] | None = None,
) -> list[_FieldAny]:
    """Return the declared columns of ``instance`` holding an empty value the save could not store.

    Call it AFTER the failed save, never before, so a consumer ``save()`` that fills the value in
    still writes (spec-036 Decision 8). ``error`` and ``update_fields`` are the refused save's own
    (``refused_save``), and ``names`` holds the columns the write flavor's input declares.

    Among those, a concrete, editable, non-primary-key column counts when it holds a ``None`` that
    its own ``get_db_prep_save`` sends as ``NULL`` to a ``null=False`` column, or when
    ``also(field, value)`` accepts it. They are named, in the model's column order, only when
    ``error`` is the own refusal of at least one of them (``refused_as_prepared``), and then all of
    them, since the save stopped at the first.

    With ``update_fields``, a column it does not name, by field name or ``attname``, is skipped
    before it is read, so a deferred column the save left untouched never queries. Only the
    in-memory ``instance`` is read, so this is safe on a connection the failure left unusable. Each
    column's ``attname`` is read, so a foreign key with no related row reads ``None`` instead of
    raising.

    What it cannot see: a value a ``pre_save`` returns without writing it back, or a database
    trigger fills, is read as the ``None`` the row holds; and a column whose own preparation raises
    an ``IntegrityError`` cannot be told from the database's refusal, so a ``None`` column beside
    it is named.
    """
    columns: list[_FieldAny] = []
    refused = False
    for field in instance._meta.concrete_fields:
        if field.name not in names or not field.editable or field.primary_key:
            continue
        if (
            update_fields is not None
            and field.name not in update_fields
            and field.attname not in update_fields
        ):
            continue
        value = read_attr(instance, field.attname)
        if (value is None and not field.null and _prepared(field, value) == (None, None)) or (
            also is not None and also(field, value)
        ):
            columns.append(field)
            refused = refused or refused_as_prepared(field, value, error)
    return columns if refused else []


def column_verdict(call: Callable[[], object]) -> tuple[object, Exception | None]:
    """Return ``call()``'s result and ``None``, or ``None`` and the exception it raised.

    What a column's own code (``get_db_prep_save``, ``to_python``) raises here is its verdict on
    the value, never an error of the diagnosis: the save's own exception is the one that
    propagates.
    """
    try:
        return call(), None
    except Exception as exc:  # noqa: BLE001 - the column's verdict, never raised here
        return None, exc


def _prepared(field: _FieldAny, value: object) -> tuple[object, Exception | None]:
    """Return what ``field``'s ``get_db_prep_save`` sends for ``value``, or what it raises.

    Asked on the write pipeline's pinned connection. Django runs it for every column before the
    database sees the row, and it is pure for Django's own fields, so asking again after the
    failure reproduces what the save sent, with no query.
    """
    connection = connections[pinned_write_alias()]
    return column_verdict(lambda: object_result(field.get_db_prep_save, value, connection))


def refused_as_prepared(field: _FieldAny, value: object, error: BaseException) -> bool:
    """Whether ``error`` is ``field``'s own refusal of ``value`` as the save prepared it.

    It is when the column's ``get_db_prep_save`` (``_prepared``) raises an exception of ``error``'s
    class and arguments (an integer column's ``ValueError`` for ``""``, a decimal or date column's
    ``ValidationError``), sends ``NULL`` to a ``null=False`` column under an ``IntegrityError``, or
    sends ``""`` unchanged under a ``DataError`` (PostgreSQL's malformed array literal). A refusal
    whose message differs from one call to the next is not recognized.
    """
    sent, refusal = _prepared(field, value)
    if refusal is not None:
        return type(error) is type(refusal) and error.args == refusal.args
    if sent is None:
        return not field.null and isinstance(error, IntegrityError)
    return value == "" and sent == "" and isinstance(error, DataError)


# The call every row save goes through, below any consumer ``save()`` / ``save_base()``
# override: its frame holds the row as ``self`` and the columns it writes as
# ``update_fields``. That is observed upstream behaviour (the body rebinds neither,
# Django 5.2.20 and 6.1.4), not a documented one.
_SAVE_BASE_CODE = models.Model.save_base.__code__
# The code of the dispatch every ``pre_save`` / ``post_save`` receiver runs under: the
# frame above it is the save call that sent the signal.
_SIGNAL_SEND_CODE = Signal.send.__code__


# The database errors Django raises itself with no cause, a delete the collector refuses
# (``django/db/models/deletion.py``): read as a fallback's own failure, never as a
# translation. Audited on Django 5.2.16 and 6.1.2 (the same set on both): the causeless
# ``raise`` of a ``django.db.Error`` subclass a write flavor catches (``IntegrityError``,
# ``DataError``) outside the backends' cursor wrappers, which re-raise over the driver's
# error, and ``DatabaseWrapper.check_constraints``, which no write calls (6.1.2's
# causeless ``Model.NotUpdated`` is a ``DatabaseError`` no flavor catches).
# ``tests/utils/test_write_values.py::test_django_defines_exactly_the_audited_database_errors``
# fails on a release that adds a ``django.db.Error`` subclass.
_DJANGO_CAUSELESS_REFUSALS = (ProtectedError, RestrictedError)


def refused_save(model: type[models.Model], error: BaseException) -> RefusedSave | None:
    """Return the row, ``update_fields`` and exception of the ``model`` save ``error`` came from.

    ``error`` is the exception a write flavor caught around the save. The refused save is the
    innermost save of a row of ``model`` (its own, a proxy's or a multi-table child's:
    ``isinstance``) whose ``Model.save_base`` frame is on the traceback of ``error`` or of an
    exception ``error`` stands for. The exception returned is the first on that walk whose
    traceback holds the frame, the one the save call raised: not a translation consumer code raised
    over it, nor the driver error under it.

    ``error`` stands for its explicit cause (``raise ... from``) and, with none (``from None``
    included), for the exception it was raised while handling, when it was raised in a frame that
    exception passed through (the handler itself) or is a ``django.db.Error`` other than
    ``_DJANGO_CAUSELESS_REFUSALS``, raised anywhere. spec-036 Decision 8 says why: Django raises
    every database error it translates ``from`` the driver's, so a fallback write Django refused
    inside the handler does not stand for the row's refusal. A release that stopped chaining that
    cause would read such a failure as the row's, which the live fallback rows pin.

    What the walk cannot tell apart:

    - on MySQL / Oracle, a fallback's failure that consumer code re-raises inside the row's handler
      reads as the row's; no fail-closed separation exists without backend frame names or argument
      matching;
    - a database error consumer code raises over the refusal for its own reason
      (``IntegrityError("taken")``) reads as the row's;
    - a non-database exception raised outside the handler's frame without ``from`` is not followed.

    ``None`` when no save of a ``model`` row raised ``error``: a save that completed, one that was
    caught, and a write that runs no ``save_base`` of such a row (``bulk_create``,
    ``QuerySet.update()``, raw SQL, another model's save) are never blamed for a failure they did
    not raise. Neither is a save the exception left through one of its own ``pre_save`` /
    ``post_save`` receivers: ``Model.save_base`` sends both signals itself, so the frame below its
    own is then ``Signal.send``, not the write. A save such a receiver runs that the database
    refuses keeps its own write frame.
    """
    saves: dict[FrameType, RefusedSave] = {}
    read: set[int] = set()
    cause: BaseException | None = error
    while cause is not None and id(cause) not in read:
        read.add(id(cause))
        chain = [frame for frame, _ in walk_tb(cause.__traceback__)]
        for frame, below in zip(chain, [*chain[1:], None], strict=False):
            if frame.f_code is not _SAVE_BASE_CODE or (
                below is not None and below.f_code is _SIGNAL_SEND_CODE
            ):
                continue
            row: object = frame.f_locals.get("self")
            update_fields: Container[str] | None = frame.f_locals.get("update_fields")
            if isinstance(row, model):
                _ = saves.setdefault(frame, (row, update_fields, cause))
        raised_in = chain[-1] if chain else None
        context = cause.__context__
        if (
            cause.__cause__ is None
            and context is not None
            and (
                (
                    isinstance(cause, DatabaseError)
                    and not isinstance(cause, _DJANGO_CAUSELESS_REFUSALS)
                )
                or any(frame is raised_in for frame, _ in walk_tb(context.__traceback__))
            )
        ):
            cause = context
        else:
            cause = cause.__cause__
    return next(reversed(saves.values()), None)


def refused_null_errors(
    refused: RefusedSave | None,
    error_key_map: ErrorKeyMap,
    *,
    row: models.Model | None = None,
) -> list[FieldError]:
    """Map ``refused`` (``refused_save``; with ``row``, only that row's save) to its null columns.

    Each ``unstorable_columns`` column answers ``null_field_error`` under its ``error_key_map``
    input name; none, or no such refusal, is the ``"__all__"`` envelope. No query runs on the
    failed connection.
    """
    if refused is None or (row is not None and refused[0] is not row):
        return integrity_error_field_errors()
    columns = unstorable_columns(refused[0], error_key_map, refused[2], update_fields=refused[1])
    if not columns:
        return integrity_error_field_errors()
    return [null_field_error(error_key_map[column.name][0], column) for column in columns]
