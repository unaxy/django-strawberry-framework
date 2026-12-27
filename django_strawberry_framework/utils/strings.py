"""GraphQL/Django naming helpers for case conversion and lookup-path flattening.

``pascal_case`` builds type-name stems for generated filter operator bags
and choice enums. ``flatten_lookup_path`` flattens Django paths for generated
Python field attributes, permission method names, and ordering annotation
aliases. ``check_graphql_name`` refuses a generated type name outside
GraphQL's Name grammar at its declaration seam. The schema's name converter
owns the published GraphQL field spelling.
"""

import re

from graphql import GraphQLError, assert_name

from django_strawberry_framework.exceptions import ConfigurationError

from . import introspection
from ._narrowing import is_str

__all__ = ("check_graphql_name", "flatten_lookup_path", "pascal_case")


def _plain_text(value: object) -> str:
    """Return ``value`` as an exact ``str``; raise ``ConfigurationError`` for a non-string.

    A string is a value whose real type is one: a lazy proxy, or an object whose
    ``__class__`` raises or claims ``str``, is a non-string. A ``str`` subclass is
    copied through the base slot (``utils/introspection.py::text``). The exact-``str`` test,
    the common case, runs first.
    """
    if type(value) is str:
        return value
    if not is_str(value):
        raise ConfigurationError(
            f"String helper input must be a string; got {introspection.kind(value)}.",
        )
    return introspection.text(value)


def pascal_case(name: str) -> str:
    """Convert a ``snake_case`` field name or ``LOOKUP_SEP`` path to ``PascalCase``.

    Preserve leading and trailing underscore runs. Join the nonempty
    segments after applying ``str.capitalize()`` to each, with one
    exception. A digit-leading segment after the first keeps one
    preceding underscore and its original text. For example,
    ``field_2HTTP`` yields ``Field_2HTTP``, and ``field_2`` and ``field2``
    yield distinct stems.

    Capitalizing segments can fold case, so ``my_HTTP`` and ``my_http``
    both yield ``MyHttp``. Collapsing interior separators can also
    produce the same stem, as ``category_name`` and ``category__name``
    both yield ``CategoryName``. Keeping a digit-leading segment's text
    can too, as ``code_2_x`` and ``code_2X`` both yield ``Code_2X``.

    For generated inputs, ``utils/inputs.py::claim_generated_type_name``
    handles shared names. Matching shapes merge. Conflicting shapes
    reached from one set fail at finalization. Conflicting shapes from
    separate declarations fail when a schema serves both.

    Return an empty stem for an empty or all-underscore name.
    ``sets_mixins.py::ClassBasedTypeNameMixin.type_name_for`` raises
    ``ConfigurationError`` for that stem.
    """
    name = _plain_text(name)
    parts = [part for part in name.split("_") if part]
    if not parts:
        return ""
    head, *rest = parts
    stem = head.capitalize() + "".join(
        f"_{part}" if part[0].isdigit() else part.capitalize() for part in rest
    )
    leading = name[: len(name) - len(name.lstrip("_"))]
    trailing = name[len(name.rstrip("_")) :]
    return f"{leading}{stem}{trailing}"


def flatten_lookup_path(name: str) -> str:
    """Flatten a Django ``LOOKUP_SEP`` path into a single identifier token.

    Replace every run of two or more underscores with one, so
    ``category__name`` becomes ``category_name``. Generated filter and
    order field specs retain the original Django path alongside the
    flattened Python attribute. The flattened name also supplies the
    field part of ``check_<field>_permission`` and the path part of an
    ordering aggregate annotation alias.
    """
    return re.sub(r"_{2,}", "_", _plain_text(name))


def check_graphql_name(name: str, subject: str) -> None:
    """Raise ``ConfigurationError`` unless ``name`` is a GraphQL Name a type can publish.

    graphql-core's ``assert_name`` owns the Name grammar; the ``__`` prefix GraphQL
    reserves for introspection is enforced by graphql-core only while validating a
    built schema, so it is checked here, where the name is declared. The generated
    name seams (``sets_mixins.py::ClassBasedTypeNameMixin.type_name_for``,
    ``types/converters.py::choice_enum_name``,
    ``utils/inputs.py::generated_input_type_name``) call this on the assembled
    name, so a field name outside the grammar is refused naming its declaration
    instead of escaping schema construction as a raw ``GraphQLError``.
    """
    message = f"{subject} must be a valid GraphQL name; got {name!r}."
    try:
        _ = assert_name(name)
    except GraphQLError as exc:
        raise ConfigurationError(message) from exc
    if name.startswith("__"):
        raise ConfigurationError(message)
