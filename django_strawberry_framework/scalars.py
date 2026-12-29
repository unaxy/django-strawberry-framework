"""Public GraphQL scalars + the ``strawberry_config()`` schema-config factory.

Strawberry's default registry resolves ``Upload`` without package
configuration. Strawberry applies an explicit scalar map over that default.
This module re-exports ``Upload`` and ``UploadDefinition`` (spec-037 Decision 5).

``BigInt`` typically maps Django's 64-bit integer fields (``BigIntegerField``
and ``PositiveBigIntegerField``). It accepts GraphQL integer literals and JSON integer variables
as well as canonical decimal strings. The serializer uses the base
``int.__repr__`` to produce decimal strings, preserving values beyond GraphQL's
signed 32-bit ``Int`` and JavaScript's safe integer range. The scalar adds no
fixed-width range check. Decimal conversion follows Python's limits.
"""

import re
from typing import TYPE_CHECKING, NewType

import strawberry
from graphql import GraphQLError
from strawberry.file_uploads.scalars import Upload
from strawberry.file_uploads.scalars import UploadDefinition as _UploadDefinition
from strawberry.schema.config import StrawberryConfig
from strawberry.types.scalar import ScalarDefinition

from .utils import introspection
from .utils._narrowing import is_real_instance, is_str
from .utils.typing import call_forwarded

if TYPE_CHECKING:
    from collections.abc import Mapping

# Strawberry binds its ``UploadDefinition`` without an annotation; the re-export
# declares the ``ScalarDefinition`` that ``strawberry.scalar(...)`` returns.
UploadDefinition: ScalarDefinition = _UploadDefinition

__all__ = [
    "BigInt",
    "Upload",
    "UploadDefinition",
    "strawberry_config",
]

# Plain ASCII decimal, optional ASCII minus for non-zero values, no leading
# zeroes except "0" itself. Read it with ``fullmatch``: ``$`` also matches before
# a final newline.
_BIGINT_STRING_PATTERN = re.compile(r"^(0|-?[1-9][0-9]*)$")


def _parse_bigint(value: object) -> int:
    """Parse an integer or a canonical decimal string as BigInt.

    Accepts:
        - Python int (excluding bool)
        - Decimal integer strings matching ``^(0|-?[1-9][0-9]*)$``.

    Rejects (with ``GraphQLError``, so the reason reaches the client under the
    production error policy, spec-048 Decision 8):
        - bool (True / False) - bool subclasses int; explicit reject
        - float (1.9, 0.0, -1.0) - would otherwise truncate via int()
        - empty / whitespace-padded strings
        - underscore-separated digits ("1_000")
        - leading-plus strings ("+1")
        - leading-zero strings ("01", "007")
        - "-0" (regex permits "0" only)
        - Unicode (e.g. fullwidth) decimal digit strings
        - non-decimal strings ("abc", "1.9", "1e3", "0x10")
        - strings past Python's integer digit limit
        - None and other types
    """
    if type(value) is int:
        return value
    if type(value) is bool:
        raise GraphQLError("BigInt does not accept boolean values")
    if is_real_instance(value, int):
        # The base slot, so an int subclass's own ``__int__`` never decides the
        # value handed to a resolver.
        return int.__int__(value)
    if not is_str(value):
        raise GraphQLError(f"BigInt cannot parse {introspection.kind(value)}")
    if not _BIGINT_STRING_PATTERN.fullmatch(value):
        raise GraphQLError(
            f"BigInt requires a plain ASCII decimal integer string "
            f"(optional leading minus for non-zero, no leading zeroes, "
            f"no underscores, no plus sign, no Unicode digits); got "
            f"{value!r}",
        )
    try:
        return int(value)
    except ValueError:
        raise GraphQLError(
            f"BigInt cannot parse a decimal string of {len(value)} characters",
        ) from None


def _serialize_bigint(value: object) -> str:
    """Serialize an integer as a canonical BigInt decimal string.

    Accepts:
        - Python int (excluding bool); past Python's digit limit, Python's ``ValueError``

    Rejects (with TypeError):
        - bool (True / False) - bool subclasses int; explicit reject
        - float, str, Decimal, None, custom objects, anything else

    Successful output uses the same canonical decimal spelling accepted by
    the parser. ``_parse_bigint`` admits the same integer types (``bool`` refused,
    a subclass read through ``int``'s base slot) but decides that itself, with
    its own exception class and message; a new kind of integer both must admit
    makes it one shared read.
    """
    if type(value) is int:
        return int.__repr__(value)
    if type(value) is bool:
        raise TypeError(f"BigInt cannot serialize bool value {value!r}")
    if is_real_instance(value, int):
        # The base slot produces decimal text even when a subclass overrides
        # ``__repr__`` or ``__str__``.
        return int.__repr__(value)
    raise TypeError(f"BigInt cannot serialize {introspection.kind(value)}")


BigInt = NewType("BigInt", int)

# The wire name derives from the ``NewType`` name above: one spelling owns
# both the Python identity and the GraphQL scalar name.
_BIGINT_SCALAR_DEFINITION: ScalarDefinition = strawberry.scalar(
    name=BigInt.__name__,
    serialize=_serialize_bigint,
    parse_value=_parse_bigint,
)

_PACKAGE_SCALAR_MAP: dict[object, ScalarDefinition] = {
    BigInt: _BIGINT_SCALAR_DEFINITION,
}


def strawberry_config(
    *,
    extra_scalar_map: "Mapping[object, ScalarDefinition] | None" = None,
    **config_kwargs: object,
) -> StrawberryConfig:
    """Build a fresh ``StrawberryConfig`` registering django-strawberry-framework scalars.

    The returned config carries ``_PACKAGE_SCALAR_MAP`` merged with the
    caller's ``extra_scalar_map``; pass it as ``DjangoSchema(query=...,
    config=strawberry_config(), extensions=[...])``.

    The keyword-only ``extra_scalar_map`` lets consumers register their own
    scalars alongside the package defaults; collisions with package-defined
    keys raise ``ValueError`` (per spec-025 Decision 4). The mapping is copied
    once with ``dict()``; that copy, and comparing its keys with the package's,
    run the mapping's and the keys' own code, whose errors propagate. Every other keyword
    argument in ``**config_kwargs`` is forwarded verbatim to
    ``StrawberryConfig(...)`` (e.g. ``auto_camel_case``, ``relay_max_results``).
    Passing ``scalar_map=`` directly is rejected with ``ValueError`` because
    the helper owns that field; route consumer scalars through
    ``extra_scalar_map=`` instead.
    """
    if "scalar_map" in config_kwargs:
        raise ValueError(
            "strawberry_config() owns scalar_map; pass consumer scalars with extra_scalar_map=...",
        )
    # ``dict`` deliberately retains Strawberry's permissive key/value contract,
    # while materializing once gives each call an isolated map.
    extra: dict[object, ScalarDefinition] = (
        {} if extra_scalar_map is None else dict(extra_scalar_map)
    )
    # A collision is named by the PACKAGE definition it redeclares, so the
    # message is built from framework-owned names only.
    collisions = sorted(
        definition.name for key, definition in _PACKAGE_SCALAR_MAP.items() if key in extra
    )
    merged: dict[object, ScalarDefinition] = dict(_PACKAGE_SCALAR_MAP)
    merged.update(extra)
    if collisions:
        raise ValueError(
            "strawberry_config(extra_scalar_map=...) cannot redeclare package-defined scalars: "
            f"{', '.join(collisions)}. "
            "Define a Strawberry custom scalar of a different NewType / class "
            "to register under a separate key.",
        )
    # Forwarded verbatim: ``StrawberryConfig``'s dataclass fields vary across the uncapped
    # supported Strawberry range, so their keyword types cannot be pinned here.
    return call_forwarded(StrawberryConfig, (), {"scalar_map": merged, **config_kwargs})
