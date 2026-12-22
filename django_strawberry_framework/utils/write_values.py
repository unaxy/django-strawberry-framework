"""Neutral write-value primitives shared by the model, form, and serializer flavors.

The flavor-neutral owner of the per-value write checks every write flavor
runs at decode time:

- ``unstorable_text_error`` - the text storability preflight (lone surrogate, NUL);
- ``raw_choice_value`` - choice-enum member unwrapping;
- ``coerce_relation_pk_or_none`` - raw relation-pk coercion;
- ``relation_takes_global_id`` - whether a relation's id is a Relay GlobalID;
- ``type_check_relation_id`` - the structural relation-id check;
- ``decode_scalar_leaf`` - the shared text-preflight + choice-unwrap compose;
- ``decode_visible_relation`` - the visibility-on-every-branch single-relation
  decode spine (type-check -> visible object -> flavor projection);
- ``decode_visible_relation_ids`` - the batched id-set compose (type-check each
  id, batched NodeID mapping, then one visibility / existence ``pk__in`` query
  answering the stored keys, or each visible object's projection);
- ``decoded_into`` / ``relation_into`` / ``decode_field_handlers`` - the SCALAR / RELATION / FILE
  store-into-dest vocabulary the write-flavor walks share;
- ``decode_provided_fields`` - the kind-routed walk over a bound write input;
- ``unstorable_columns`` - the save-time diagnosis of an attempted row: the
  declared columns holding an empty value the column cannot store (``None`` its own
  preparation sends as ``NULL`` to a ``null=False`` column), named only when the
  refused save's own exception is one of those columns' own refusal, read from the
  in-memory instance after a failed save;
- ``refused_as_prepared`` - whether a caught exception is a column's own refusal of a
  value, asked of the column's save-time preparation (``column_verdict``);
- ``saves_rows_of`` - whether a ``pre_save`` / ``post_save`` sender saves rows of a
  model (the model, a proxy of it or a multi-table child), the one predicate every
  save recorder filters by;
- ``attempted_saves`` - the thread-scoped ``pre_save`` / ``post_save`` record of the
  saves that started and whose ``post_save`` it has not received (a save that completed
  but an earlier ``post_save`` receiver failed among them), each with its
  ``update_fields`` and the call that sent its ``pre_save``;
- ``refused_save`` - the one rule every flavor reads that record by: the innermost
  recorded save the caught exception (or the refusal it was raised from, or re-raised
  by that refusal's handler) propagated out of, never out of one of its ``pre_save`` /
  ``post_save`` receivers, the row that diagnosis reads, the columns its save wrote and
  the exception that save itself raised.
"""

from __future__ import annotations

import inspect
import threading
from contextlib import contextmanager
from enum import Enum
from operator import attrgetter
from traceback import walk_tb
from typing import TYPE_CHECKING

from django.db import DataError, IntegrityError, connections
from django.db import Error as DatabaseError
from django.db.models.deletion import ProtectedError, RestrictedError
from django.db.models.signals import post_save, pre_save
from django.dispatch import Signal
from strawberry import relay
from strawberry.types.base import get_object_definition

from django_strawberry_framework.registry import registry

from . import introspection
from ._narrowing import (
    enum_value,
    is_class,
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
    from collections.abc import Callable, Container, Generator, Iterable, Mapping
    from types import FrameType
    from typing import TypeAlias

    from django.db import models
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
    #: One ``attempted_saves`` record: (instance, the save's ``update_fields``, the frame
    #: of the call that sent its ``pre_save``).
    AttemptedSave: TypeAlias = tuple[models.Model, frozenset[str] | None, FrameType | None]


def unstorable_text_error(field_name: str, value: object) -> FieldError | None:
    """Reject an input value holding text the package refuses to store (lone surrogate, NUL).

    The write decode's envelope for the shared refusal rule
    (``utils/errors.py::unstorable_text``, which walks every text leaf of the value,
    JSON keys and values included): a lone surrogate answers the ``invalid`` "Text
    contains invalid Unicode" error, an embedded NUL Django's own
    ``ProhibitNullCharactersValidator`` error, keyed to the first refused leaf's
    dotted path under ``field_name`` (``tags.1``, ``attributes.color``,
    ``rows.0.name``), the same indexed grammar a nested serializer error uses.

    Either would otherwise reach a DB-bound operation - ``validate_unique()``'s lookup
    query (a unique column) or ``save()``'s INSERT (a text, array-of-text, ``jsonb`` or
    ``hstore`` column, or a consumer write of the decoded value) - and the backend's
    error (a lone surrogate's ``UnicodeEncodeError``, PostgreSQL's NUL ``DataError``) is
    neither the ``ValidationError`` ``full_clean`` raises nor the ``IntegrityError``
    ``save`` raises, so it escapes as a top-level GraphQL error with ``data: null``
    instead of the field-keyed envelope. Reject it HERE, at decode, before any DB-bound
    work, as a ``FieldError`` (the same in-band envelope every other input failure
    returns); a model-flavor write so answers what a ``ModelForm`` or serializer one
    already does. A ``JSON`` value is held to the same rule as a top-level string
    rather than trusted to its column: whether a JSON column stores an escaped lone
    surrogate or NUL depends on the backend and on the field's encoder, so the decode
    refuses both on every backend. A relation id's coerced pk meets this check too
    (``type_check_relation_id``), since a text-keyed target binds it into the existence
    query; a NUL-bearing text id never reaches it, because the id coercion
    (``querysets.py::coerce_field_value_or_none``) already answers it as naming no row.
    """
    refusal = unstorable_text(field_name, value)
    if refusal is None:
        return None
    return field_error(refusal.path, refusal.message, codes=refusal.code)


def raw_choice_value(value: object) -> object:
    """Unwrap a choice member or the members in a flat list to their raw values.

    A submitted choice arrives as a member of the input's enum. Its ``.value`` is
    the raw choice validated by the receiving model, form or serializer. Model input
    enum publication follows spec-036 Decision 6. Explicit ``None`` passes through,
    and strings are normalized to base ``str`` instances.

    A list is rebuilt with its immediate members unwrapped. Nested containers
    keep their contents and identity. DRF's ``ChoiceField.to_internal_value``
    tests ``data == ""`` for ``allow_blank`` before unwrapping an ``Enum``. Giving
    it the raw ``""`` lets it admit a submitted ``BLANK`` when blank is allowed.
    """
    if is_list(value):
        return [_raw_choice_scalar(element) for element in value]
    return _raw_choice_scalar(value)


def _raw_choice_scalar(value: object) -> object:
    """Unwrap one non-list value: an enum member to its value, a ``str`` to the base ``str``."""
    raw_value = enum_value(value) if isinstance(value, Enum) else value
    return introspection.plain_str(raw_value)


def coerce_relation_pk_or_none(related_model: type[models.Model], pk: object) -> object:
    """Coerce a raw M2M pk through the target's pk field; ``None`` if uncoercible / out of range.

    The raw-pk M2M counterpart to ``relay.py::_coerce_pk_or_none`` (which coerces a
    ``GlobalID`` ``node_id`` through the resolved Strawberry type's id field). A raw-pk
    relation has no Relay-Node type and so no ``resolve_id_attr`` seam: the existence
    query filters on ``pk__in`` directly, so coercion is against
    ``related_model._meta.pk`` via the shared
    ``querysets.py::coerce_field_value_or_none`` primitive - the same mechanics the
    GlobalID path uses: ``to_python``, then the bind on the database the existence query
    reads (``querysets.py::lookup_read_alias``) and the storage domain of the column
    storing it (a key-valued pk included), so an out-of-range pk (beyond the backend's
    signed-64-bit column range) is answered here rather than reaching ``pk__in`` and
    raising a raw backend ``OverflowError`` (``Python int too large to convert to SQLite
    INTEGER``). The pk field's own validators are not run, so a pk they would refuse
    still names a row that holds it. An uncoercible / out-of-range pk is treated as
    "identifies no row" - excluded from the existence query and so absent from the
    visible set, which makes it the same not-found ``relation_field_error`` as a
    genuinely missing pk, never a backend crash.
    """
    pk_field = related_model._meta.pk
    return coerce_field_value_or_none(pk_field, pk, alias=lookup_read_alias(related_model))


def relation_takes_global_id(related_primary_type: type[DjangoType] | None) -> bool:
    """Return whether a write-input relation to a target with this primary takes a GlobalID.

    The one Relay-vs-raw-pk rule for a relation id, read at both ends of a write: the
    schema side types the input from it (``mutations/inputs.py::relation_id_scalar``:
    ``ID`` when it holds, the target pk column's scalar otherwise), and the decode side
    picks the id's interpretation from it, never from the value
    (``type_check_relation_id`` and ``decode_visible_relation_ids``, passing
    ``registry.get`` of the target model - the lookup every flavor's bind types the input
    from). It holds when the target model's primary ``DjangoType`` is Relay-Node-shaped,
    the subclass test ``types/relay.py::implements_relay_node`` applies (read here off
    ``strawberry.relay.Node`` directly, so ``utils`` imports no ``types`` module); a
    target with no registered primary, or a non-Relay one, takes its raw pk.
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

    The "Relay target -> ``decode_model_global_id`` (non-``OK`` -> uniform relation
    error) | raw-pk target -> ``coerce_relation_pk_or_none`` (``None`` -> uniform
    relation error)" two-branch structural check every write flavor shares: the
    single definition of "what counts as a well-formed relation id". Its callers are
    ``decode_visible_relation`` (the single spine the form and serializer decoders run,
    each adding its own ``skip`` and ``project``) and the raw-pk branch of
    ``decode_visible_relation_ids`` (every model relation decoder and the form and
    serializer set decoders), which calls it per element. The raw-pk
    branch touches no DB; the GlobalID branch resolves a non-pk NodeID value to
    its real pk with a query (batched per set by ``decode_visible_relation_ids``)
    - visibility is confirmed separately by the caller in both branches.

    The branch is the TARGET's, never the value's: ``relation_takes_global_id`` over the
    target model's registered primary (``registry.get``), the rule the input's id type was
    generated from.
    For a Relay target the value is the raw ``ID`` string the input carries, decoded
    against the target model under the schema executing ``info``
    (``strawberry_schema_from_info``), whose published type names a ``type``-strategy
    slot carries; every non-``OK`` status - a malformed string (bad base64, no
    ``type:id`` separator), an unresolvable or wrong-model type, an uncoercible node id
    - is the uniform ``relation_field_error``. For a raw-pk target the value is
    coerced through the target pk field (``None`` -> the uniform error) and ``info`` is
    never read.

    The coerced pk is then held to the text storability preflight
    (``unstorable_text_error``) before any caller binds it into an existence query: a
    lone surrogate in the id of a text-keyed target coerces cleanly through the
    target's text pk field, and the query would raise a raw backend
    ``UnicodeEncodeError``. It is the same field-keyed ``invalid`` error a scalar text
    leaf gets, keyed to ``graphql_name`` (``editionId``), or to the element's
    ``graphql_name.<index>`` path (``boundWith.1``) when ``index`` names its position
    in a relation-id list. A pk coerced to a non-text value (an int, a UUID) passes
    through it unchanged. An embedded NUL never reaches it: the coercion
    (``querysets.py::coerce_field_value_or_none``) answers a NUL-bearing text id as
    naming no row, so it is the uniform relation error, raw pk and GlobalID alike.

    The ``decode_model_global_id`` / ``GlobalIDDecode`` import is function-local:
    the package's ``relay`` module imports ``utils.querysets`` at module level, so
    a module-level import here would risk an import cycle through the utils
    package.
    """
    if relation_takes_global_id(registry.get(related_model)):
        from django_strawberry_framework.relay import GlobalIDDecode, decode_model_global_id  # noqa: PLC0415 - import cycle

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

    The two-step compose every write flavor runs on a provided scalar value -
    ``raw_choice_value`` (a choice-enum member unwrapped to the raw Django choice
    value) then ``unstorable_text_error`` (a lone surrogate or an embedded NUL anywhere
    in the value - a list element, a ``JSON`` key or value - is a ``FieldError`` keyed
    to its path at decode, never a raw backend ``UnicodeEncodeError`` / ``DataError``
    at ``save()``). Unwrapping MUST happen first because an enum member is not itself
    a string while its storage value can be one; a preflight over the member would
    miss an unstorable choice value. This owns the compose so a fourth flavor cannot
    mis-order it. Returns ``(decoded, None)`` on success or ``(None, FieldError)``.
    Flavor-specific scalar steps (the model path's explicit-null rejection and
    naive-datetime coercion) stay at the call site, composed around this leaf, and so
    does the storability check (``utils/errors.py::unstorable_value``): it reads the
    value each flavor stores, which on the form and serializer flavors exists only once
    their own validation has cleaned it.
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

    The single-relation decode spine the form and serializer flavors share - and
    the owner of the **cross-flavor security invariant** that a writer must never
    attach a row it cannot see:

    (i) ``skip(value)`` short-circuits a clear / no-value (the form's
    ``empty_values``, the serializer's explicit ``None``) UNCHANGED, so the bound
    form / serializer's own validation decides required-ness; (ii) the structural
    type-check + pk coercion is ``type_check_relation_id`` (a non-``OK``
    ``GlobalID`` / an uncoercible raw pk is the uniform field-keyed
    ``FieldError``); (iii) the type-checked pk is resolved to the VISIBLE object
    via ``visible_related_object`` - a hidden / missing row is the SAME
    field-keyed ``FieldError`` (hidden and missing indistinguishable, no
    existence leak); (iv) ``project(obj)`` reduces the visible object to the
    flavor's bound-data value (the form's form key, ``forms/resolvers.py::_form_key_of``:
    a model-choice field's ``prepare_value``, any other field the key the relation stores;
    the serializer's ``obj.pk``).

    ``key_attname`` is the column the relation stores when it is not the related pk
    (``InputFieldSpec.key_attname``), required so no caller can leave it out: a visible
    row whose key is ``NULL`` names no row through it
    (``utils/querysets.py::linkable_rows``) and is the same relation error, whatever key
    the flavor binds.

    Returns ``(projected, None)`` on success or ``(None, FieldError)``. Every flavor's
    MULTI decoder runs ``decode_visible_relation_ids`` (one ``pk__in`` visibility query)
    instead.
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

    A forward ``ForeignObject`` that is not a ``ForeignKey`` has no input of its own: each
    write flavor writes its carrier columns as the ordinary columns they are. ``sent`` maps
    each carrier column the request sent to its published input name; ``read`` returns a
    carrier's value as the write will store it, a sent value or the one the row keeps (a
    partial update's stored column, a create's default), so a link a single sent carrier
    completes is read whole. Every link of ``model`` with a sent carrier is read: a link
    with a ``NULL`` carrier names no row; otherwise the carriers must name a row the
    target's visibility admits (``utils/querysets.py::names_visible_row``), and a hidden or
    missing row is the uniform ``relation_field_error`` on each sent carrier of the link,
    once per carrier however many refused links share it, as a relation id naming such a
    row is.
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

    The batched compose the model FK / M2M set decoder and the form and serializer
    ``RELATION_MULTI`` decoders share:

    The container must be a list even when a consumer input override publishes a
    wider scalar.

    (i) every element is type-checked query-free first, by the target's id kind
    (``relation_takes_global_id``) - a raw pk through the target pk field, a Relay
    target's ``ID`` string through the shared decode/coerce half (a malformed string, a
    non-``OK`` decode or an uncoercible literal is the uniform field-keyed
    ``FieldError``, short-circuiting before any query) - then the decoded
    non-pk NodeID values are mapped to real pks in one ``__in`` query per
    distinct ``(type, id_attr)`` group (a value matching no row is the same
    uniform error, indistinguishable from missing); (ii) an empty set returns
    ``[]`` without touching the DB (a valid M2M clear); (iii) ``pks_present`` confirms
    the whole set in ONE ``pk__in`` query through the related primary's ``get_queryset``
    (``related_visibility_queryset_or_default``: the default manager when no primary is
    registered); (iv) a requested set, keyed by ``identity_key``, that is not a subset of
    the present keys (so a repeated id still passes) is the same ``relation_field_error``
    (hidden and missing indistinguishable, no existence leak).

    The ids name rows by pk; the answer is the key a relation stores for each, read by
    the same query: the pk itself when ``key_attname`` is ``None``, or the
    ``key_attname`` column of a relation keyed by another column
    (``utils/relations.py::non_pk_relation_key_attname``), so a model write never
    stores a pk where the column holds a ``to_field`` value. A visible row whose key is
    ``NULL`` names no row through it (``utils/querysets.py::linkable_rows``) and is the
    same relation error. ``project(pk, key)`` replaces the answer for a flavor whose
    field resolves pks (the serializer's ``PrimaryKeyRelatedField``); the NULL-key
    refusal holds either way.

    ``project_row`` answers from the visible object instead (the form, whose field may key
    its choices by any column), and judges the ids in list order: the ids before the first
    malformed one are looked up too, so a hidden or missing row there is reported before the
    later id's own error.

    Each element's type-check keys its text error to the element's index
    (``boundWith.1``); ``single`` marks ``values`` as one FK id the caller wrapped in a
    list, whose error keys to ``graphql_name`` alone.

    Flavor null policy stays at the caller: the model M2M path rejects a
    whole-list ``None``; the serializer passes it through so ``is_valid()``
    decides. Returns ``(keys, None)`` in input order on success or ``(None, FieldError)``.

    The ``relay`` imports are function-local for the same cycle dodge the
    ``type_check_relation_id`` docstring documents.
    """
    from django_strawberry_framework.relay import (  # noqa: PLC0415 - import cycle
        GlobalIDDecode,
        _decode_and_coerce,
        _resolve_real_pks_batched,
    )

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

    Store the value under ``spec.target_name``, the receiving field name or model
    attribute. A failed decode returns its ``FieldError`` before the store. Entries
    from earlier handlers remain in the destination.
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

    Picks ``multi`` vs ``single`` from ``spec.kind``, calls with the shared
    kwargs (``graphql_name``, ``related_model``, ``key_attname``, ``info``) plus flavor extras
    (the form's ``form_field``), then stores the value. Flavor null / skip /
    projection policy stays on the decoder (form ``empty_values`` + the
    ``_form_key_of`` projection; serializer ``None`` + ``obj.pk`` / batched ids).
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

    Returns ``(handlers, scalar_handler)`` for ``decode_provided_fields``.
    ``file_dest`` is the form ``provided_files`` split (Django ``files=``);
    omitted, FILE lands in ``dest`` (DRF ``data``). ``extra_handlers`` is the
    serializer nested map (spreads last, so it can override a default kind).
    Flavor relation decoders stay arguments: each flavor passes its own projection
    (the form its form key, the serializer the pk) to the shared decoders.
    The model rider composes its handler map directly from ``decoded_into`` and
    ``relation_into`` instead (its FILE and M2M dest policies replace every default
    but ``RELATION_SINGLE``).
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

    The kind-dispatch decode loop the write flavors share: build
    the ``{spec.input_attr: spec}`` reverse map, walk the PROVIDED input fields
    (a field left ``UNSET`` is omitted; an explicit ``None`` is provided), and
    hand each ``(spec, value)`` to the flavor's handler for ``spec.kind``
    (falling back to ``scalar_handler`` for the scalar leaf). Destination policy
    is the ``decode_field_handlers`` / ``*_into`` factories (the form splits
    ``provided_files`` for Django's ``files=``; the serializer routes everything
    into ``data``, including its ``NESTED_*`` recursion via ``extra_handlers``;
    the model flavor dest-splits M2M and captures ``EXCLUDED`` attrs the same
    way). Each handler returns a ``FieldError`` to short-circuit or ``None`` to
    continue. Returns the first handler ``FieldError`` or ``None``.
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

    Walks the concrete, editable, non-primary-key columns whose field name is in
    ``names`` (the columns the write flavor's input declares) and takes each one holding
    ``None`` its own ``get_db_prep_save`` sends as ``NULL`` to a ``null=False`` column, plus
    each one ``also(field, value)`` accepts, in the model's column order. The row's empty
    columns are named only when ``error``, the refused save's own exception
    (``refused_save``), is the own refusal of at least one of them as the column sent its
    value (``refused_as_prepared``: the ``NOT NULL`` ``IntegrityError`` for a ``NULL``, the
    column's own preparation refusal for a ``""``); then every one is named, since the
    database or the first preparation stops at one column and the others would fail in
    turn. A ``blank=True`` column
    skips ``Model.clean_fields`` on an empty value ("the developer is responsible for
    making sure they have a valid value"), so an omitted or ``null`` value with no default
    reaches the database's ``NOT NULL`` refusal as an ``IntegrityError`` naming no field.
    The caller runs this AFTER that failed save, never before it, so a consumer ``save()``
    that fills the value in still writes (django-trac 13776 / 20205); the exception is the
    trigger and this reading the diagnosis. A column whose preparation sends a value for
    ``None`` (django-extensions' ``JSONField`` sends the JSON text ``"null"``) is never
    named, and no column is when the save itself raised anything no empty column's own
    refusal explains: another column's own exception, raised before the database ran the
    ``INSERT`` / ``UPDATE``, propagates or maps as raised. An exception consumer code raises over the
    save's own ``IntegrityError`` (a ``ValidationError`` ``from`` it) is judged by that
    ``IntegrityError``.

    ``update_fields`` is the refused save's own ``update_fields`` (``None`` for a save of
    every column): only a column it names counts, by field name or ``attname`` the way
    ``Model.save()`` accepts either, and every other column is skipped before it is read,
    so a deferred column the save left untouched never queries.

    Reads only the in-memory ``instance`` the save was attempted on, never the
    database, so it is safe on a connection the ``IntegrityError`` left unusable. Each
    column's ``attname`` is read, so a foreign key with no related row reads ``None``
    instead of raising. The attribute is what Django's own ``pre_save`` sends, and what a
    filling ``pre_save`` sends once it writes the value back, as Django's custom-field
    documentation requires; a ``pre_save`` that returns a value without writing it back
    is read as the ``None`` it leaves, and a database trigger that fills the column is
    not seen. A column's own preparation that raises an ``IntegrityError`` itself cannot
    be told from the database's refusal, so a ``None`` column beside it is named.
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

    The save-time diagnosis asks a column's own code (``get_db_prep_save``, ``to_python``)
    what it does with a value after the save failed; what it raises is that verdict,
    never an error of the diagnosis, and the save's own exception is the one that
    propagates.
    """
    try:
        return call(), None
    except Exception as exc:  # noqa: BLE001 - the column's verdict, never raised here
        return None, exc


def _prepared(field: _FieldAny, value: object) -> tuple[object, Exception | None]:
    """Return what ``field``'s ``get_db_prep_save`` sends for ``value``, or what it raises.

    Asked on the write pipeline's pinned connection (the seam
    ``utils/errors.py::unstorable_temporal`` asks before a save): Django runs it for every
    column before the database sees the row, and it is pure for Django's own fields, so
    asking again after the failure reproduces what the save sent, with no query.
    """
    connection = connections[pinned_write_alias()]
    return column_verdict(lambda: object_result(field.get_db_prep_save, value, connection))


def refused_as_prepared(field: _FieldAny, value: object, error: BaseException) -> bool:
    """Whether ``error`` is ``field``'s own refusal of ``value`` as the save prepared it.

    Asks the column's own ``Field.get_db_prep_save`` (``_prepared``). ``error`` is the
    column's refusal when the preparation raises an
    exception of ``error``'s class and arguments (an integer column's ``ValueError`` for
    ``""``, a decimal or date column's ``ValidationError``), when it sends ``NULL`` to a
    ``null=False`` column and ``error`` is an ``IntegrityError`` (the ``NOT NULL``
    refusal), and when it sends ``""`` unchanged and ``error`` is a ``DataError``
    (PostgreSQL's malformed array literal). Another column's exception, and a value the
    preparation turns into a storable one, are not; nor is a refusal whose message
    differs from one call to the next.
    """
    sent, refusal = _prepared(field, value)
    if refusal is not None:
        return type(error) is type(refusal) and error.args == refusal.args
    if sent is None:
        return not field.null and isinstance(error, IntegrityError)
    return value == "" and sent == "" and isinstance(error, DataError)


# The code of the dispatch every ``pre_save`` / ``post_save`` receiver runs under: the
# frame above it is the save call that sent the signal.
_SIGNAL_SEND_CODE = Signal.send.__code__


def _signal_sender_frame() -> FrameType | None:
    """Return the frame of the call that sent the signal this receiver is running under.

    Django calls a synchronous receiver from inside ``Signal.send`` ("signals are sent
    synchronously"), so the frame above the innermost ``Signal.send`` on the stack is
    the call that sent the signal: for ``pre_save``, the save's ``Model.save_base``, below
    any consumer ``save()`` override. That ``pre_save`` is sent from the frame that then
    writes the row is observed upstream behaviour (Django 5.2.16 through 6.1.2), not a
    documented one; a release that moved the send would leave the record unpaired, the
    envelope, never a wrong row. A receiver another receiver wrapper calls (an APM
    integration) adds frames below ``Signal.send``, never above it; no ``Signal.send``
    frame at all leaves the record without a sender, paired with nothing.
    """
    frame = inspect.currentframe()
    while frame is not None and frame.f_code is not _SIGNAL_SEND_CODE:
        frame = frame.f_back
    return None if frame is None else frame.f_back


def saves_rows_of(model: type[models.Model], sender: object) -> bool:
    """Return whether a ``pre_save`` / ``post_save`` ``sender`` saves a row of ``model``.

    Django sends both signals with the saved instance's own class as ``sender``
    (``Model.save_base``), so a proxy of ``model`` or a multi-table child (and their
    proxies and children) sends its own class, never ``model``, and a receiver
    connected with ``sender=model`` hears none of them. Every such class is a subclass
    of ``model``, the rule the write flavors' saved-result checks read a returned row by
    (``isinstance``), so a recorder filtering by this predicate hears exactly the
    saves whose instance those checks accept: ``model``'s own, a proxy's, a multi-table
    child's. A concrete base of a proxy ``model``, a sibling proxy, a multi-table parent
    and an unrelated model are not subclasses and stay unheard.
    """
    return is_class(sender) and issubclass(sender, model)


@contextmanager
def attempted_saves(model: type[models.Model]) -> Generator[list[AttemptedSave], None, None]:
    """Record the saves of ``model`` rows that start on this thread and do not complete.

    The yielded list holds one ``(instance, update_fields, sender)`` record per save whose
    ``pre_save`` fired, with that save's ``update_fields`` (``None`` for a save of every
    column) and ``sender``, the frame of the save call that sent the signal
    (``_signal_sender_frame``);
    its ``post_save`` takes the record back out, by identity, never ``==`` (two saved
    instances of one row compare equal). Django sends no signal for a failed save, so a
    refused save's record stays, a save the consumer caught and swallowed among them, and
    so does a completed save whose ``post_save`` dispatch an earlier receiver aborted:
    ``refused_save`` names the one a given exception propagated out of. ``pre_save`` and
    ``post_save`` are global signals, so a save on another thread (a concurrent request)
    is never recorded. A save of ``model``'s rows is one whose sender (the class of the
    instance saved) ``saves_rows_of`` accepts: ``model``, a proxy of it or a multi-table
    child. The records are dropped when the block exits, so no frame outlives it.
    """
    owner = threading.get_ident()
    attempted: list[AttemptedSave] = []

    def _attempt(
        sender: object,
        instance: models.Model,
        *,
        update_fields: frozenset[str] | None = None,
        **kwargs: object,
    ) -> None:
        del kwargs
        if threading.get_ident() == owner and saves_rows_of(model, sender):
            attempted.append((instance, update_fields, _signal_sender_frame()))

    def _complete(sender: object, instance: models.Model, **kwargs: object) -> None:
        del sender, kwargs
        if threading.get_ident() != owner:
            return
        for index in range(len(attempted) - 1, -1, -1):
            if attempted[index][0] is instance:
                del attempted[index]
                break

    pre_save.connect(_attempt, weak=False)
    post_save.connect(_complete, weak=False)
    try:
        yield attempted
    finally:
        _ = post_save.disconnect(_complete)
        _ = pre_save.disconnect(_attempt)
        attempted.clear()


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


def refused_save(
    attempted: list[AttemptedSave],
    error: BaseException,
) -> tuple[models.Model, frozenset[str] | None, BaseException] | None:
    """Return the row, ``update_fields`` and exception of the recorded save ``error`` came from.

    ``attempted`` is an ``attempted_saves`` record and ``error`` the exception a write
    flavor caught around the save. The refused save is the innermost recorded save whose
    save call ``error`` propagated out of: its sending frame is on ``error``'s traceback, or
    on the traceback of an exception ``error`` stands for. ``error`` stands for its explicit
    cause (``raise ... from``) and, with none, for the exception it was raised while
    handling (``raise`` without ``from``, or ``from None``) when consumer code raised it
    over that exception: either it was raised in a frame that exception passed through (the
    handler itself), or it is a database error (``django.db.Error``) other than Django's own
    causeless refusals, which consumer code raised wherever it was raised (a helper the
    handler calls, a class context manager's ``__exit__``). Django raises every database
    error it translates ``from`` the driver's error (``DatabaseErrorWrapper.__exit__``);
    among the errors a write flavor catches, its own causeless raisers are its delete
    refusals (``ProtectedError``, ``RestrictedError``, ``_DJANGO_CAUSELESS_REFUSALS``,
    excluded) and the MySQL / Oracle cursor wrappers, which raise inside the driver error's
    handler, so the walk follows them to the driver error and stops. So a consumer
    translating the row's own refusal keeps it, while a fallback write or delete Django
    refused inside the handler, directly or through a helper, does not stand for it; a
    release that stopped chaining the driver's cause would read a fallback's failure as the
    row's, which the live fallback rows pin. On MySQL / Oracle, a fallback's failure
    consumer code re-raises inside the row's handler (``raise err``, ``async_to_sync``) has
    the row's refusal as its context and reads as the row's; no fail-closed separation
    exists without backend frame names or argument matching. A database error consumer code
    raises over the refusal for its own reason (``IntegrityError("taken")`` after its own
    check) cannot be told from a translation and reads as the row's. A non-database
    exception raised over the refusal outside the handler's frame without ``from`` is not
    followed; ``raise ... from`` names it. Each exception is read once, so a chain that loops
    back on itself ends where it repeats. A save that failed and was caught, a save that
    completed, and a write that sends no ``pre_save`` (``bulk_create``,
    ``QuerySet.update()``, raw SQL, another model's save) are on no such traceback, apart
    from a save the exception left through one of its own receivers, which is not counted
    (below), so a failure they did not raise is never pinned on them; ``None`` when no
    recorded save raised ``error``.

    A save the exception left through one of its own ``pre_save`` / ``post_save``
    receivers was not refused: ``Model.save_base`` sends both signals itself, so the frame
    below its sending frame is then ``Signal.send``, not the write (``_save_parents`` /
    ``_save_table``), and is not counted, whatever order the receivers were connected in
    (one connected at startup runs before the record's own ``post_save`` receiver). A save
    such a receiver runs that the database refuses keeps its own write frame.

    The exception returned is the one the refused save call raised: the first exception
    on the walk whose traceback holds the save's sending frame, so a translation consumer
    code raised over the save's refusal (a ``ValidationError`` ``from`` its
    ``IntegrityError``, or raised in its handler) returns that ``IntegrityError``, and a
    Django database error returns itself, never the driver error it was raised from.
    """
    frames: dict[FrameType, BaseException] = {}
    read: set[int] = set()
    cause: BaseException | None = error
    while cause is not None and id(cause) not in read:
        read.add(id(cause))
        chain = [frame for frame, _ in walk_tb(cause.__traceback__)]
        for frame, below in zip(chain, [*chain[1:], None], strict=False):
            if below is None or below.f_code is not _SIGNAL_SEND_CODE:
                _ = frames.setdefault(frame, cause)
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
    for instance, update_fields, sender in reversed(attempted):
        if sender in frames:
            return instance, update_fields, frames[sender]
    return None


def refused_null_errors(
    refused: tuple[models.Model, frozenset[str] | None, BaseException] | None,
    error_key_map: ErrorKeyMap,
    *,
    row: models.Model | None = None,
) -> list[FieldError]:
    """Map ``refused`` (``refused_save``; with ``row``, only that row's save) to its null columns.

    Each ``unstorable_columns`` column of the refused row, read in memory after the failed
    save (no query runs on the failed connection) and judged against the exception that
    save raised, answers ``null_field_error`` under its ``error_key_map`` input name; none,
    or no such refusal, is the ``"__all__"`` envelope.
    """
    if refused is None or (row is not None and refused[0] is not row):
        return integrity_error_field_errors()
    columns = unstorable_columns(refused[0], error_key_map, refused[2], update_fields=refused[1])
    if not columns:
        return integrity_error_field_errors()
    return [null_field_error(error_key_map[column.name][0], column) for column in columns]
