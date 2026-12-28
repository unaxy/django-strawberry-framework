"""Keyset (value-encoded) stable cursors - the ``Meta.cursor_field`` opt-in.

A ``DjangoType`` may declare::

    class ItemType(DjangoType):
        class Meta:
            model = Item
            cursor_field = ("-created_at", "id")

and each edge cursor of every connection over that type then carries the row's
ordering-column values, so ``after:`` seeks past those values instead of skipping a number of
rows, and an insert or a delete does not shift the next page. spec-030's "Keyset cursors"
section is the contract: which columns and orders anchor a cursor, the seek and the page
rules. Unset, a connection keeps Strawberry's offset cursors, and each vocabulary refuses the
other's.

- **Opaque, tamper-evident payload.** The cursor body is authenticated-encrypted with an
  AES-SIV key derived from ``SECRET_KEY`` (``SECRET_KEY_FALLBACKS`` tried on decrypt), because
  a merely signed or base64 cursor would disclose column values of the row it points at. It
  still reveals equality: equal positions under one order and key mint equal bytes. A
  cursor's length follows the length of its values' text.
- **One codec, one seek.** Root, per-parent, windowed and lateral pages all mint, decode and
  seek (``KeysetSeek.q``) through this module, so a cursor minted by any path replays on
  every other.
- **Bound to its order.** The payload embeds the fingerprint of the effective order it was
  minted under; decode refuses it under another order rather than seek the wrong columns.
- **Safe to replay across viewers.** The seek only narrows a queryset that ``get_queryset``
  and the cascade permissions have ALREADY scoped, so a cursor minted under one viewer
  returns no row another may not see.

``cryptography`` is a soft dependency, imported only when a cursor is minted or decoded.
Tests MINT cursors and round-trip them; literal cursor bytes are never pinned.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from functools import cache, lru_cache
from types import SimpleNamespace
from typing import TYPE_CHECKING, Literal

from django.conf import settings
from django.core import signing
from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.db import models
from django.db.models.fields.tuple_lookups import Tuple, TupleGreaterThan, TupleLessThan
from django.utils.crypto import salted_hmac
from django.utils.encoding import force_bytes
from graphql import GraphQLError
from strawberry.relay.utils import from_base64, to_base64

from .exceptions import ConfigurationError
from .utils import introspection
from .utils._narrowing import is_concrete_field, is_dict, is_list, list_of, read_attr, require
from .utils.connections import pagination_argument_error
from .utils.imports import CRYPTOGRAPHY_FLOOR, require_optional_module
from .utils.relations import _resolve_segment_field, generated_column, is_stored_column
from .utils.typing import object_result

if TYPE_CHECKING:
    from cryptography.hazmat.primitives.ciphers.aead import AESSIV
    from django.db.backends.base.base import BaseDatabaseWrapper
    from django.db.models.sql.compiler import SQLCompiler, _AsSqlType

    from .types.definition import DjangoTypeDefinition
    from .utils.typing import ConcreteField, EitherInfo

#: The keyset cursor namespace, package-owned (upstream strawberry uses
#: ``arrayconnection``; strawberry-graphql-django uses ``orderedcursor`` -
#: a distinct prefix keeps all three vocabularies mutually rejecting).
KEYSET_CURSOR_PREFIX = "dstcursor"

#: Domain separation for the AES-SIV key and associated data.
_CURSOR_ENCRYPTION_SALT = "django_strawberry_framework.keyset_cursor"
_CURSOR_ENCRYPTION_CONTEXT = b"django-strawberry-framework keyset cursor v1"
#: Writes the compact JSON ``signing.JSONSerializer`` writes, and that serializer reads
#: it back. Kept because ``JSONSerializer.dumps`` builds an encoder on every call and a
#: page mints one cursor per row.
_CURSOR_JSON = json.JSONEncoder(separators=(",", ":"))
#: The one malformed / tampered / mismatched keyset-cursor rejection.
_INVALID_CURSOR = "contains an invalid cursor for this connection."
_CRYPTOGRAPHY_INSTALL_HINT = (
    "Meta.cursor_field requires cryptography, which is not installed. Install it "
    f"with `pip install 'cryptography>={CRYPTOGRAPHY_FLOOR}'` (the package's verified AES-SIV "
    "floor)."
)


class _RowGreaterThan(TupleGreaterThan):
    """``(a, b) > (x, y)`` from ``django.db.models.fields.tuple_lookups``; the OR form on MySQL.

    MySQL runs the row comparison but serves only the OR form as an index range, so
    it compiles Django's own fallback, and MariaDB with it. Every other backend
    compiles what Django chooses for it.
    """

    def as_mysql(self, compiler: SQLCompiler, connection: BaseDatabaseWrapper) -> _AsSqlType:
        """Compile the OR form; Django names MariaDB ``mysql`` too."""
        return self.get_fallback_sql(compiler, connection)


class _RowLessThan(TupleLessThan):
    """``(a, b) < (x, y)``, the descending twin of ``_RowGreaterThan``."""

    def as_mysql(self, compiler: SQLCompiler, connection: BaseDatabaseWrapper) -> _AsSqlType:
        """Compile the OR form, as ``_RowGreaterThan.as_mysql`` does."""
        return self.get_fallback_sql(compiler, connection)


@dataclass(frozen=True)
class CursorColumn:
    """One resolved ordering column of a keyset cursor.

    ``name`` / ``descending`` are the parse of the order entry the column came
    from (``"-created_at"``), and all the seek reads of it;
    ``field`` is the model field whose codec writes and reads the cursor value
    (for a ``GeneratedField``, the column it computes);
    ``value_source`` is the attribute the mint reads the value from - the
    field's ``attname`` for a local column, or the annotation alias for a
    related effective-order column.
    """

    name: str
    descending: bool
    field: ConcreteField
    value_source: str


@dataclass(frozen=True)
class KeysetCursor:
    """A decoded keyset cursor: the ordering-column values at one row position."""

    values: tuple[object, ...]


@dataclass(frozen=True)
class KeysetSeek:
    """One fully-resolved seek: columns + decoded cursor + direction.

    The one carrier of a seek, for the nested fetch strategies and for the root / per-parent
    slicer. ``flip=False`` is the ``after:`` seek, ``flip=True`` the ``before:`` seek.
    """

    columns: tuple[CursorColumn, ...]
    cursor: KeysetCursor
    flip: bool = False

    def q(self) -> models.Q:
        """Return the ORM seek predicate: rows STRICTLY past the cursor in the total order.

        ``flip=True`` selects the rows before it, by inverting every per-column comparison. The
        REDUNDANT LEADING BOUND is ANDed with the row comparison when every column seeks one way,
        and with the OR-expansion otherwise; MySQL, MariaDB and any backend without tuple
        comparison get the OR-expansion for one direction too, when the query compiles. spec-030's
        "Keyset cursors" section says why. Columns are non-nullable by contract, so the predicate
        needs no ``isnull`` arms.
        """
        greater = [column.descending == self.flip for column in self.columns]
        values = self.cursor.values
        lead = greater[0]
        bound = models.Q(**{f"{self.columns[0].name}__{'gte' if lead else 'lte'}": values[0]})
        if all(up is lead for up in greater):
            past = _RowGreaterThan if lead else _RowLessThan
            row = Tuple(*(models.F(column.name) for column in self.columns))
            return bound & models.Q(past(row, values))
        seek = models.Q()
        equal_prefix = models.Q()
        for column, value, up in zip(self.columns, values, greater, strict=True):
            seek |= equal_prefix & models.Q(**{f"{column.name}__{'gt' if up else 'lt'}": value})
            equal_prefix &= models.Q(**{column.name: value})
        return bound & seek


def order_fingerprint(order_refs: tuple[str, ...]) -> str:
    """Return the canonical fingerprint of an effective order, embedded in every cursor.

    Human-readable rather than hashed, because the payload around it is encrypted. Decode
    refuses a cursor whose fingerprint is not the live connection's.
    """
    return ",".join(order_refs)


def split_order_ref(order_ref: str, *, owner: str | None = None) -> tuple[str, bool]:
    """Parse one ``order_by`` string into ``(name, descending)``.

    The ``cursor_field`` twin of ``plans.py::order_entry_name_and_direction``'s
    string branch, kept separate because here a malformed entry is a
    CONFIGURATION error (loud), never a fallback signal. This is the single
    syntax owner for both ``types/base.py::_validate_cursor_field`` and
    ``validate_cursor_field_columns``: one optional leading ``-`` followed by
    one local field name, with no relation traversal.
    """
    lead = f"{owner} entry" if owner is not None else "Invalid cursor_field entry:"
    descending = order_ref.startswith("-")
    name = order_ref[1:] if descending else order_ref
    if not name or name.startswith("-"):
        raise ConfigurationError(
            f"{lead} {order_ref!r} is not a valid order string. Expected one optional "
            "leading '-' followed by a local field name.",
        )
    if "__" in name:
        raise ConfigurationError(
            f"{lead} {order_ref!r} traverses a relation; keyset cursor columns must be "
            "local columns.",
        )
    return name, descending


def validate_cursor_field_references(
    order_refs: tuple[str, ...],
    *,
    owner: str,
) -> tuple[tuple[str, bool], ...]:
    """Validate and parse one complete cursor-field reference sequence.

    Declaration and finalization share these syntax and repeated-name checks.
    Finalization also rejects distinct names that resolve to the same field.
    """
    if not order_refs:
        raise ConfigurationError(f"{owner} must name at least one ordering column.")
    parsed: list[tuple[str, bool]] = []
    seen: set[str] = set()
    for order_ref in order_refs:
        name, descending = split_order_ref(order_ref, owner=owner)
        if name in seen:
            raise ConfigurationError(f"{owner} names {name!r} more than once.")
        seen.add(name)
        parsed.append((name, descending))
    return tuple(parsed)


def cursor_columns_for(
    model: type[models.Model],
    order_refs: tuple[str, ...],
) -> tuple[CursorColumn, ...]:
    """Resolve validated ``cursor_field`` entries into ``CursorColumn`` specs.

    Assumes ``validate_cursor_field_columns`` passed: a connection class is
    generated only after that check, and the nested planner runs on a finalized
    type. A ``GeneratedField`` entry's ``field`` is the column it computes
    (``utils/relations.py::generated_column``), whose codec is the output's.
    Each name resolves through ``utils/relations.py::_resolve_segment_field``, which
    owns the ``pk`` alias. Only a model changed after the check can raise here:
    ``FieldDoesNotExist`` for a name that resolves to nothing, ``TypeError`` from
    the ``require`` for a reverse relation.
    """
    columns: list[CursorColumn] = []
    for order_ref in order_refs:
        name, descending = split_order_ref(order_ref)
        field = require(_resolve_segment_field(model, name), is_concrete_field)
        field = generated_column(field) or field
        columns.append(
            CursorColumn(
                name=name,
                descending=descending,
                field=field,
                value_source=field.attname,
            ),
        )
    return tuple(columns)


@dataclass(frozen=True)
class CursorState:
    """The cursor vocabulary of one connection order over a ``Meta.cursor_field`` type.

    The declared one comes from ``declared_cursor_state_for_definition`` (the
    connection default); any other effective order of a page (an
    ``orderBy:``, a target ``get_queryset`` / manager order) derives its own
    through ``optimizer/plans.py::effective_cursor_state``. ``definition`` is
    the declaring definition; ``cursor_field`` the order refs the vocabulary
    mints and decodes under; ``columns`` is that order's canonical resolution
    through ``CursorColumn``.
    """

    definition: DjangoTypeDefinition
    cursor_field: tuple[str, ...]
    columns: tuple[CursorColumn, ...]

    @property
    def fingerprint(self) -> str:
        """The order every cursor of this vocabulary carries: ``order_fingerprint`` of ``cursor_field``.

        Derived, never passed, so no vocabulary can mint under an order other than
        the one it seeks by. A pure derivation, not cached.
        """
        return order_fingerprint(self.cursor_field)


def declared_cursor_state_for_definition(
    definition: DjangoTypeDefinition | None,
) -> CursorState | None:
    """Derive the declared keyset vocabulary from a ``DjangoTypeDefinition``.

    Return ``None`` for the offset vocabulary. A page with a different effective order derives
    its own through ``optimizer/plans.py::effective_cursor_state``.
    """
    if definition is None:
        return None
    cursor_field = definition.cursor_field
    if cursor_field is None:
        return None
    return CursorState(
        definition=definition,
        cursor_field=cursor_field,
        columns=cursor_columns_for(definition.model, cursor_field),
    )


def validate_cursor_field_columns(
    type_name: str,
    model: type[models.Model],
    cursor_field: tuple[str, ...] | None,
) -> None:
    """Validate a declared ``Meta.cursor_field`` against the model's columns; ``None`` passes.

    Runs at finalization, and when a connection class over the type is generated, which a
    ``DjangoConnectionField`` can do before finalization. Every entry must resolve to a distinct
    column ``admitted_cursor_column`` admits, and the terminal entry to a unique one: the
    tiebreak is DECLARED, never appended, so the declared order IS the connection order with no
    hidden tail. Raises ``ConfigurationError`` naming the offending entry.
    """
    if cursor_field is None:
        return
    lead = f"{type_name}.Meta.cursor_field"
    parsed = validate_cursor_field_references(cursor_field, owner=lead)
    resolved_columns: list[ConcreteField] = []
    for order_ref, (name, _descending) in zip(cursor_field, parsed, strict=True):
        try:
            field = _resolve_segment_field(model, name)
        except FieldDoesNotExist:
            raise ConfigurationError(
                f"{lead} entry {order_ref!r} does not resolve to a field on {introspection.name(model)}.",
            ) from None
        column = admitted_cursor_column(field, name)
        if column == "not-a-column":
            raise ConfigurationError(
                f"{lead} entry {order_ref!r} must be a local concrete column; "
                "relation and reverse fields cannot anchor a keyset cursor (a relation "
                "primary key anchors as 'pk').",
            )
        if column == "nullable":
            raise ConfigurationError(
                f"{lead} entry {order_ref!r} is nullable. Keyset cursor columns "
                "must be non-nullable: NULL placement diverges across database "
                "backends and poisons tuple comparisons. Use a non-nullable "
                "column (or a defaulted denormalization of the nullable one).",
            )
        if column == "unportable":
            raise ConfigurationError(
                f"{lead} entry {order_ref!r} uses JSONField. Keyset cursor columns "
                "must have portable ordering semantics across database backends; "
                "JSON ordering differs between SQLite and PostgreSQL. Use a scalar "
                "column containing the intended ordering key.",
            )
        if any(previous is field for previous in resolved_columns):
            raise ConfigurationError(f"{lead} names {field.name!r} more than once.")
        resolved_columns.append(require(field, is_concrete_field))
    terminal = resolved_columns[-1]
    if not (terminal.primary_key or terminal.unique):
        raise ConfigurationError(
            f"{lead} must end in a unique column so the cursor order is a total "
            f"order; got {cursor_field[-1]!r}. Append the pk (e.g. "
            f"cursor_field = ({', '.join(repr(entry) for entry in cursor_field)}, 'id')).",
        )


def serialize_cursor_value(field: ConcreteField, value: object) -> str:
    """Serialize one ordering-column value through the model field's own codec.

    ``Field.value_to_string`` (fed a shim carrying the value under the
    field's ``attname``) is the field-authored round-trip surface - dates
    isoformat, Decimals via ``str``, floats via shortest-repr ``str``.
    Decoding calls ``Field.to_python`` and requires the converted value to
    serialize back to the same text. The database compares the bound values
    using the column collation.
    """
    # basedpyright: value_from_object reads only obj.<attname>, which the shim carries; it rejects
    # the ``SimpleNamespace`` shim for the ``Model`` param
    return field.value_to_string(SimpleNamespace(**{field.attname: value}))  # pyright: ignore[reportArgumentType]


def _deserialize_cursor_value(
    field: ConcreteField,
    raw: object,
    argument: str,
    info: EitherInfo | None,
) -> object:
    """Invert ``serialize_cursor_value``; malformed/non-canonical values raise."""
    try:
        value = object_result(field.to_python, raw)
        # Refuse a value shape the active field cannot round-trip before binding it in SQL.
        if serialize_cursor_value(field, value) != raw:
            raise pagination_argument_error(info, argument, _INVALID_CURSOR)
    except (TypeError, ValidationError, ValueError):
        raise pagination_argument_error(info, argument, _INVALID_CURSOR) from None
    else:
        return value


def keyset_contract_error(detail: str) -> GraphQLError:
    """Build a keyset-contract rejection: the shared stem plus this site's ``detail``.

    ``detail`` names the single requirement the request violated.
    """
    return GraphQLError(f"This connection uses keyset cursors (Meta.cursor_field), which {detail}")


def admitted_cursor_column(
    field: object,
    name: str,
) -> ConcreteField | Literal["not-a-column", "nullable", "unportable"]:
    """Return the column ``field`` anchors a keyset cursor as, or the column rule it breaks.

    The one admissibility rule for a declared ``Meta.cursor_field`` entry
    (``validate_cursor_field_columns``) and an effective-order entry
    (``optimizer/plans.py::effective_cursor_state``). ``name`` is the entry's field name or path,
    as ordered; ``field`` is ``None`` when it resolved to no field.

    A relation anchors only as a ``primary_key`` the model has or inherits, named by its attname
    or, for the model's own key, ``pk``: Django orders a relation's own name by the related
    model's ``Meta.ordering`` when that model declares one. A ``GeneratedField`` is read as the
    column it computes (``utils/relations.py::generated_column``). Each caller words the refusal
    for its own audience, a finalize-time ``ConfigurationError`` or a request-time
    ``keyset_contract_error``, and keeps its own resolution of an entry to ``field``.
    """
    if not is_stored_column(field) or (
        field.is_relation and not (field.primary_key and name in ("pk", field.attname))
    ):
        return "not-a-column"
    column = generated_column(field) or field
    if column.null:
        return "nullable"
    if isinstance(column, models.JSONField):
        return "unportable"
    return column


@lru_cache(maxsize=1)
def _cursor_crypto_types() -> tuple[type[AESSIV], type[Exception]]:
    """Load the soft crypto dependency only when keyset cursors are exercised."""
    _ = require_optional_module(
        "cryptography.hazmat.primitives.ciphers.aead",
        install_hint=_CRYPTOGRAPHY_INSTALL_HINT,
    )
    # Importing ``aead`` above loads ``cryptography.exceptions`` too, so these
    # name both modules rather than load them.
    from cryptography.exceptions import InvalidTag  # noqa: PLC0415 - soft dependency
    from cryptography.hazmat.primitives.ciphers.aead import (  # noqa: PLC0415 - soft dependency
        AESSIV as _AESSIV,
    )

    return _AESSIV, InvalidTag


@cache
def _cursor_aessiv(secret_key: object) -> AESSIV:
    """Build and cache the authenticated-encryption primitive for one configured secret.

    The private caller supplies only ``SECRET_KEY`` and ``SECRET_KEY_FALLBACKS``.
    The cache is unbounded, so every configured key stays derived however many
    fallbacks a deployment carries; one smaller than that list could derive the
    keys again on each pass over it.
    """
    aessiv, _invalid_tag = _cursor_crypto_types()
    digest = salted_hmac(
        _CURSOR_ENCRYPTION_SALT,
        _CURSOR_ENCRYPTION_CONTEXT,
        secret=force_bytes(secret_key),
        algorithm="sha512",
    ).digest()
    return aessiv(digest)


def _encrypt_cursor_payload(payload: dict[str, str | list[str]]) -> str:
    """Serialize and authenticated-encrypt one cursor payload."""
    serialized = _CURSOR_JSON.encode(payload).encode("ascii")
    encrypted = _cursor_aessiv(read_attr(settings, "SECRET_KEY")).encrypt(
        serialized,
        [_CURSOR_ENCRYPTION_CONTEXT],
    )
    return base64.urlsafe_b64encode(encrypted).decode("ascii")


def _decrypt_cursor_payload(value: str, argument: str, info: EitherInfo | None = None) -> object:
    """Decrypt one payload with the active key or any configured fallback."""
    try:
        encrypted = base64.b64decode(value.encode("ascii"), altchars=b"-_", validate=True)
    except ValueError:
        raise pagination_argument_error(info, argument, _INVALID_CURSOR) from None
    _aessiv, invalid_tag = _cursor_crypto_types()
    secrets = (
        read_attr(settings, "SECRET_KEY"),
        *list_of(read_attr(settings, "SECRET_KEY_FALLBACKS", ())),
    )
    for secret_key in secrets:
        try:
            serialized = _cursor_aessiv(secret_key).decrypt(
                encrypted,
                [_CURSOR_ENCRYPTION_CONTEXT],
            )
        except invalid_tag:
            continue
        try:
            return object_result(signing.JSONSerializer().loads, serialized)
        except (TypeError, ValueError):
            raise pagination_argument_error(info, argument, _INVALID_CURSOR) from None
    raise pagination_argument_error(info, argument, _INVALID_CURSOR)


def encode_keyset_cursor(
    columns: tuple[CursorColumn, ...],
    row: object,
    *,
    fingerprint: str,
) -> str:
    """Mint the opaque encrypted cursor for ``row`` under the given effective order.

    spec-030's "Keyset cursors" section has the payload format. A value the row holds as text
    passes through ``Field.to_python`` first: a database can spell a value otherwise than its
    field does, and decode accepts only the text the field itself writes. Any other value, and
    text ``to_python`` refuses, is serialized as the row holds it, so its page is served even
    where decode will refuse the cursor.

    A ``None`` ordering value raises ``GraphQLError``: the contract forbids NULL cursor columns,
    and ``value_to_string(None)`` is not a safe encoding for Char/Text fields (it becomes the
    string ``"None"``).
    """
    values: list[str] = []
    for column in columns:
        value = read_attr(row, column.value_source)
        if value is None:
            raise keyset_contract_error(
                "require non-nullable ordering columns; a NULL value was read "
                f"from {column.value_source!r}.",
            )
        # Text alone, as decode reads it: ``to_python`` would turn a ``1.5`` SQLite keeps
        # in an integer column into ``1``, a cursor for another place in the order.
        if isinstance(value, str):
            text = value
            try:
                value = object_result(column.field.to_python, text)
            except (TypeError, ValidationError, ValueError):
                # Text the field refuses keeps its page; decode refuses only a cursor holding it.
                value = text
        values.append(serialize_cursor_value(column.field, value))
    encrypted = _encrypt_cursor_payload({"o": fingerprint, "v": values})
    return to_base64(KEYSET_CURSOR_PREFIX, encrypted)


def decode_keyset_cursor(
    value: str,
    columns: tuple[CursorColumn, ...],
    *,
    fingerprint: str,
    argument: str,
    info: EitherInfo | None = None,
) -> KeysetCursor:
    """Verify + decode one ``after:`` / ``before:`` keyset cursor.

    Rejections all surface as the same ``PaginationArgumentError`` (never a
    crypto traceback, always ``extensions.code`` ``PAGINATION_INVALID``):
    non-base64 input, a foreign prefix (an ``arrayconnection`` offset cursor
    replayed on a keyset connection), invalid authenticated ciphertext
    (tampering or a rotated-out ``SECRET_KEY``), an order-fingerprint mismatch
    (replay under a different ``orderBy:``), and a value-arity or value-shape
    mismatch. The error is deliberately uniform: distinguishing "tampered"
    from "stale order" would leak oracle detail about the opaque payload. It
    names ``argument`` (the Python name) as ``info``'s schema published it.
    """
    try:
        prefix, encrypted = from_base64(value)
    except ValueError:
        raise pagination_argument_error(info, argument, _INVALID_CURSOR) from None
    if prefix != KEYSET_CURSOR_PREFIX:
        raise pagination_argument_error(info, argument, _INVALID_CURSOR)
    payload = _decrypt_cursor_payload(encrypted, argument, info)
    # The decoded JSON object's keys and values are unchecked beyond the reads below.
    if not is_dict(payload) or payload.get("o") != fingerprint:
        raise pagination_argument_error(info, argument, _INVALID_CURSOR)
    raw_list = payload.get("v")
    # Each element is checked by ``_deserialize_cursor_value``, which takes ``object``.
    if not is_list(raw_list) or len(raw_list) != len(columns):
        raise pagination_argument_error(info, argument, _INVALID_CURSOR)
    return KeysetCursor(
        values=tuple(
            _deserialize_cursor_value(column.field, raw, argument, info)
            for column, raw in zip(columns, raw_list, strict=True)
        ),
    )
