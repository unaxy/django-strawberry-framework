"""Form-field -> Strawberry annotation conversion + the decode kinds the form resolver reads.

The model-less registry maps form fields to Strawberry annotations and requiredness
(spec-038 Decision 7). ``forms/inputs.py::_input_typing_column`` decides when it types a field: one
with no backing column, and some column-backed ones. The input build supplies relation and file
annotations.

There is no catch-all row for ``forms.Field``: the exact base class maps to ``str``, and a field no
precheck or registered ancestor covers raises ``ConfigurationError``, where graphene-django's base
entry converts it. The shared decode kinds live in ``utils/inputs.py``.
"""

from __future__ import annotations

import datetime
import decimal
import uuid
from collections.abc import Callable, Mapping
from types import MappingProxyType

import strawberry
from django import forms

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils.converters import (
    convert_with_mro,
    make_kind_converter,
)
from django_strawberry_framework.utils.imports import import_class_if_importable
from django_strawberry_framework.utils.inputs import (
    FILE,
    RELATION_MULTI,
    RELATION_SINGLE,
    SCALAR,
    FieldConversionBase,
)

# The off-column conversion uses the field's declared requiredness except for the
# exact built-in ``NullBooleanField``, which is optional without a column. The input
# builder supplies relation and file annotations for conversions that carry ``None``.
FormFieldConversion = FieldConversionBase


# The value shape of every form converter table entry: a ``forms.Field`` in, its
# ``FormFieldConversion`` out.
FormFieldConverter = Callable[[forms.Field], FormFieldConversion]


def form_field_kind(field: forms.Field) -> str:
    """Return the decode kind a form field reads its value as, by its class and widget.

    A ``ModelMultipleChoiceField`` is ``relation_multi`` (checked before the ``ModelChoiceField``
    it subclasses), a ``ModelChoiceField`` ``relation_single``, a ``FileField`` or any field whose
    widget is a ``forms.FileInput`` ``file`` (that widget's ``value_from_datadict`` reads
    ``files``), and every other field ``scalar``.

    A static read that runs no consumer code and never converts, so a field ``convert_form_field``
    refuses still has a kind. ``needs_multipart_form`` is not read: a widget setting it may still
    read ``data``. A custom widget that reads ``files`` without subclassing ``forms.FileInput``
    reads as ``scalar``: subclass ``forms.FileInput`` for it.
    """
    if isinstance(field, forms.ModelMultipleChoiceField):
        return RELATION_MULTI
    if isinstance(field, forms.ModelChoiceField):
        return RELATION_SINGLE
    if isinstance(field, forms.FileField) or isinstance(
        introspection.mro_attr(field, "widget", None),
        forms.FileInput,
    ):
        return FILE
    return SCALAR


def form_field_required(field: forms.Field, *, column: object = None) -> bool:
    """Return the effective GraphQL input requiredness of a form field.

    Django's built-in ``NullBooleanField`` accepts omission and ``None`` whatever its declared
    flag, so that exact class is optional. With a non-null backing ``column`` it keeps the declared
    flag, because model validation can still reject ``None``. Subclasses keep theirs, because they
    can validate differently.
    """
    nullable = column is None or getattr(column, "null", True)
    return field.required and not (type(field) is forms.NullBooleanField and nullable)


def _kind_converter(kind: str, annotation: object = None) -> FormFieldConverter:
    """Return a form kind or scalar-table converter (``form_field_required`` for requiredness)."""
    return make_kind_converter(
        FormFieldConversion,
        kind,
        annotation=annotation,
        required_of=form_field_required,
    )


# Each supported form-field class with its scalar, registered individually: a base
# ``forms.Field`` row would match every custom field and make the unsupported-field refusal
# unreachable. The most specific class in a field's MRO wins whatever the order here
# (``form_field_scalar``). ``ChoiceField`` -> ``str`` is the column-less default.
#
# ``JSONField`` must stay an explicit row: without it the ``CharField`` parent would type a
# JSON payload as ``String``, rejecting the object and array literals the form field accepts.
#
# A filter's form-typed value reads this table too
# (``filters/inputs.py::_scalar_from_form_field``).
FORM_FIELD_SCALARS: Mapping[type[forms.Field], object] = MappingProxyType(
    {
        forms.CharField: str,
        forms.ChoiceField: str,
        forms.IntegerField: int,
        forms.FloatField: float,
        forms.DecimalField: decimal.Decimal,
        forms.NullBooleanField: bool,
        forms.BooleanField: bool,
        forms.UUIDField: uuid.UUID,
        forms.JSONField: strawberry.scalars.JSON,
        forms.DateTimeField: datetime.datetime,
        forms.DateField: datetime.date,
        forms.TimeField: datetime.time,
    },
)


def form_field_scalar(field: object) -> object | None:
    """Return the scalar one value ``field`` cleans is published as, ``None`` for no row.

    The row of the first class in ``field``'s real MRO the table keys
    (``utils/introspection.py::mro_entry``), so a subclass answers through its nearest
    registered ancestor and a registered subclass through its own row. ``None`` for a
    bare ``forms.Field``, a ``forms.Field`` subclass no row covers, and a non-field.
    """
    entry = introspection.mro_entry(FORM_FIELD_SCALARS, type(field))
    return None if entry is None else entry[1]


# ``FORM_FIELD_SCALARS`` as ``convert_form_field``'s scalar registry: each class -> a
# ``SCALAR`` ``make_kind_converter`` callable. The input build widens an optional field's
# annotation with ``None``, so a required ``NullBooleanField`` subclass publishes ``Boolean!``.
_SCALAR_FORM_FIELDS: dict[type[forms.Field], FormFieldConverter] = {
    cls: _kind_converter(SCALAR, scalar) for cls, scalar in FORM_FIELD_SCALARS.items()
}


_SCALAR_FORM_FIELD_CLASSES = tuple(_SCALAR_FORM_FIELDS)


# The relation / file kinds ``form_field_kind`` answers, each converted before the scalar
# walk could reach a parent class (``ModelChoiceField`` subclasses ``ChoiceField`` -> ``str``).
# Relation / file annotations are finalized at the build site (``annotation=None``).
_CONVERT_KIND: dict[str, FormFieldConverter] = {
    kind: _kind_converter(kind) for kind in (RELATION_MULTI, RELATION_SINGLE, FILE)
}


_CONVERT_EXACT_FIELD = _kind_converter(SCALAR, str)
_MULTIPLE_CHOICE_PRECHECK = ((forms.MultipleChoiceField, _kind_converter(SCALAR, list[str])),)


def convert_form_field(field: forms.Field) -> FormFieldConversion:
    """Map a form field to its Strawberry annotation and decode kind without a column.

    Relation and file kinds are matched first, with an annotation of ``None`` the input build
    supplies. The exact base field maps to ``str``, and ``MultipleChoiceField`` to ``list[str]``
    before its ``ChoiceField`` ancestor can match it as a single choice. Any other field takes its
    nearest registered class, or raises ``ConfigurationError``. Requiredness is
    ``form_field_required`` without a column.
    """
    kind = form_field_kind(field)
    if kind != SCALAR:
        return _CONVERT_KIND[kind](field)
    if type(field) is forms.Field:
        return _CONVERT_EXACT_FIELD(field)
    return convert_with_mro(
        field,
        isinstance_prechecks=_MULTIPLE_CHOICE_PRECHECK,
        scalar_registry=_SCALAR_FORM_FIELDS,
        fallthrough_error_factory=_unsupported_form_field,
    )


# The form field classes that read a list (``form_field_reads_list``), each matched with its
# subclasses; a PostgreSQL array form field is listed only where its module imports (it
# needs a PostgreSQL driver, without which no consumer form can declare the class either).
_LIST_READING_FORM_FIELDS: tuple[type[forms.Field], ...] = tuple(
    cls
    for cls in (
        forms.MultipleChoiceField,
        forms.JSONField,
        *(
            import_class_if_importable("django.contrib.postgres.forms", name, forms.Field)
            for name in ("SimpleArrayField", "SplitArrayField")
        ),
    )
    if cls is not None
)


def form_field_reads_list(field: forms.Field) -> bool:
    """Return whether ``field`` reads a list as its value, the single owner of that fact.

    A ``MultipleChoiceField``, a ``JSONField`` (any JSON value, a list among them), and
    PostgreSQL's ``SimpleArrayField`` (the field ``ArrayField.formfield`` builds) and
    ``SplitArrayField``, subclasses included. It is a class list because Django states no such
    fact: ``to_python`` is free to read anything, and ``convert_form_field``'s annotation is not
    that fact either (it types a ``SimpleArrayField`` as the ``CharField`` it subclasses, and has
    no row for a ``SplitArrayField``).
    """
    return isinstance(field, _LIST_READING_FORM_FIELDS)


def form_field_reads_one_value(field: forms.Field) -> bool:
    """Return whether ``field`` is a built-in form field reading a single value.

    A class ``convert_form_field`` registers (``_SCALAR_FORM_FIELDS``), subclasses included, that
    does not read a list (``form_field_reads_list``). A bare ``forms.Field`` and a consumer
    subclass no registered class covers answer ``False``: their ``to_python`` may read anything, a
    list included, so nothing states they read one value.
    """
    return not form_field_reads_list(field) and isinstance(field, _SCALAR_FORM_FIELD_CLASSES)


def _unsupported_form_field(field: forms.Field) -> ConfigurationError:
    """Build the ``ConfigurationError`` for a form field no precheck or registry row matches."""
    return ConfigurationError(
        f"Unsupported form field type {introspection.kind(field)!r} on form "
        f"field {field!r}. convert_form_field has no mapping "
        "for it and no supported ancestor; subclass a supported form field, or, if the "
        "field is optional, drop it via Meta.fields / Meta.exclude.",
    )
