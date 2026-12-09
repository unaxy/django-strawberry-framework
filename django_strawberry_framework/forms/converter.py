"""Form-field -> Strawberry annotation conversion + the decode kinds the form resolver reads.

The model-less registry maps declared form fields to Strawberry annotations
and requiredness (spec-038 Decision 7). The input builder reuses the model
converters when the input is typed by a resolved column. A column's choice
enum may narrow to the form's admitted values.

Selected column-backed shapes use the form-field registry too. This includes
a single-value field over a JSON column holding values as given. The builder
can choose the element enum when a single-choice form field reads one element
of a choice array. The builder checks column-kind compatibility separately,
including scalar form fields that receive a relation key.

The upstream base field entry in graphene-django is a catch-all. This registry
reserves its ``str`` conversion for the exact base class and raises
``ConfigurationError`` for a field unmatched by a precheck or registered ancestor.

The generated Python attribute for a ``ModelChoiceField`` named ``category``
is ``category_id``, which becomes ``categoryId`` with the default schema name
converter. The input builder records the original form key ``category`` in
``utils/inputs.py::InputFieldSpec``. The resolver uses that key to bind the value.
The shared decode kinds live in ``utils/inputs.py``.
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
    finish_field_conversion,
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

    A ``ModelMultipleChoiceField`` reads a list of rows (``relation_multi``, checked before
    the ``ModelChoiceField`` it subclasses), a ``ModelChoiceField`` one row
    (``relation_single``), a ``FileField`` / ``ImageField``, or any field whose widget is a
    ``forms.FileInput`` (``ClearableFileInput`` included: Django's widget whose
    ``value_from_datadict`` reads ``files``; a custom field rendered with it, a ``CharField``
    with ``FileInput``), an upload (``file``), and every other field a ``data`` value
    (``scalar``). The widget is read statically and checked by its real type, so no
    consumer code runs; ``needs_multipart_form`` is not read, since it only asks for a
    multipart form and a widget setting it may still read ``data``. A custom widget that
    reads ``files`` without subclassing ``forms.FileInput`` reads as ``scalar``: subclass
    ``forms.FileInput`` for it. A pure static read that never converts, so a field
    ``convert_form_field`` refuses still has a kind. It is the kind ``convert_form_field``
    gives a column-less field and the kind
    ``forms/inputs.py::require_column_kind_agreement`` compares with a backing column's.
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

    The exact-type check identifies Django's built-in ``NullBooleanField``, whose
    ``validate`` accepts omission and ``None``. A non-null backing column preserves
    the field's declared requiredness because model validation can still reject
    ``None``. An exact built-in with no backing column or a nullable backing column
    is optional. Subclasses keep their declared flags because they can validate
    differently.

    The converter uses this rule without a column. Input publication and required
    field discovery use the resolved column. Discovery can inspect excluded or
    unsupported fields without invoking scalar conversion.
    """
    if type(field) is not forms.NullBooleanField:
        return field.required
    if column is not None and not getattr(column, "null", True):
        return field.required
    return False


def _null_boolean_converter(field: forms.Field) -> FormFieldConversion:
    """Convert an off-column nullable Boolean field according to its requiredness.

    The exact built-in and optional subclasses keep ``bool | None``. A required
    subclass gets ``bool`` so GraphQL can reject omission and null before form
    construction.
    """
    required = form_field_required(field)
    annotation = bool if required else bool | None
    return FormFieldConversion(annotation=annotation, kind=SCALAR, required=required)


def _kind_converter(kind: str, annotation: object = None) -> FormFieldConverter:
    """Return a form kind or scalar-table converter (``form_field_required`` for requiredness)."""
    return make_kind_converter(
        FormFieldConversion,
        kind,
        annotation=annotation,
        required_of=form_field_required,
    )


# Each table row supplies the registered scalar annotation for its form-field class.
# Registered individually (not via a base-``Field`` catch-all) so subclasses map
# through the MRO walk - ``EmailField`` / ``SlugField`` / ``URLField`` /
# ``RegexField`` resolve under ``CharField``, the parity behavior. ``ChoiceField``
# -> ``str`` is the model-less default; a ``ChoiceField`` over a ModelForm model's
# ``choices`` is routed through the read-side enum (or the enum of the column values
# it admits) at the build site instead. Full conversion handles relation and file
# kinds first. It publishes the scalar list for ``MultipleChoiceField`` before
# the scalar registry can match its ``ChoiceField`` ancestor.
#
# Resolution is a walk of the field class's real MRO against this table
# (``form_field_scalar``, the same idiom ``types/converters.py::scalar_for_field``
# uses on the read side), so the MOST-specific registered class wins regardless of
# insertion order: ``FloatField`` / ``DecimalField`` both subclass ``IntegerField``
# and ``UUIDField`` / ``JSONField`` subclass ``CharField``, so a linear "first
# ``isinstance`` wins" walk would mis-map them to the parent's scalar.
# ``JSONField`` must stay an explicit row (``strawberry.scalars.JSON``) - without
# it the CharField parent would silently type JSON payloads as ``String``,
# rejecting object / array literals that Django's form field (and the serializer
# / model scalar tables) accept as structured JSON. The one table both form
# readers share: ``convert_form_field`` (``_SCALAR_FORM_FIELDS``) and a filter's
# form-typed value (``filters/inputs.py::_scalar_from_form_field``).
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
# ``SCALAR`` ``make_kind_converter`` callable, ``NullBooleanField``'s requiredness-matched.
_SCALAR_FORM_FIELDS: dict[type[forms.Field], FormFieldConverter] = {
    cls: _null_boolean_converter
    if cls is forms.NullBooleanField
    else _kind_converter(SCALAR, scalar)
    for cls, scalar in FORM_FIELD_SCALARS.items()
}


# The relation / file kinds ``form_field_kind`` answers, each converted before the scalar
# walk could reach a parent class (``ModelChoiceField`` subclasses ``ChoiceField`` -> ``str``).
# Relation / file annotations are finalized at the build site (``annotation=None``).
_CONVERT_KIND: dict[str, FormFieldConverter] = {
    kind: _kind_converter(kind) for kind in (RELATION_MULTI, RELATION_SINGLE, FILE)
}
_CONVERT_FILE = _CONVERT_KIND[FILE]


def convert_form_field(field: forms.Field) -> FormFieldConversion:
    """Map a form field to its Strawberry annotation and decode kind without a column.

    Check the relation and file kinds first. The exact base field maps to ``str``.
    ``MultipleChoiceField`` publishes ``list[str]`` with scalar kind before the nearest
    registered class in the field's MRO can match it as a single choice.
    The shared dispatcher raises for an unmatched field.

    The conversion uses off-column requiredness from ``form_field_required``.
    Relation and file kinds have an annotation of ``None`` until input publication
    supplies it.
    """
    kind = form_field_kind(field)
    if kind != SCALAR:
        return _CONVERT_KIND[kind](field)
    if type(field) is forms.Field:
        return _kind_converter(SCALAR, str)(field)
    result = convert_with_mro(
        field,
        isinstance_prechecks=[(forms.MultipleChoiceField, _kind_converter(SCALAR, list[str]))],
        scalar_registry=_SCALAR_FORM_FIELDS,
        fallthrough_error_factory=_unsupported_form_field,
    )
    return finish_field_conversion(result, field)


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

    ``form_field_reads_one_value`` reads it, which ``forms/inputs.py`` asks to tell a form
    field whose input shape disagrees with an ``ArrayField`` column (one reading a single
    value) from one that reads the column's list. A ``MultipleChoiceField``
    (``TypedMultipleChoiceField`` included) reads only a list; a ``JSONField`` reads any
    JSON value, a list among them; PostgreSQL's ``SimpleArrayField`` (the field
    ``ArrayField.formfield`` builds) and ``SplitArrayField`` read a list. Each is matched
    with its subclasses. It is a class list because Django states no class-agnostic "reads a
    list" fact: ``to_python`` is free to read anything, and ``convert_form_field``'s
    published annotation is not that fact either (it types a ``SimpleArrayField`` as the
    ``CharField`` it subclasses, and has no row for a ``SplitArrayField``).
    """
    return isinstance(field, _LIST_READING_FORM_FIELDS)


def form_field_reads_one_value(field: forms.Field) -> bool:
    """Return whether ``field`` is a built-in form field reading a single value.

    One of the scalar form-field classes ``convert_form_field`` registers
    (``_SCALAR_FORM_FIELDS``: a ``CharField``, ``ChoiceField``, ``IntegerField``, ...),
    subclasses included, that does not read a list (``form_field_reads_list``: a
    ``SimpleArrayField`` subclasses ``CharField``, a ``JSONField`` reads any JSON value). A
    bare ``forms.Field`` and a consumer ``forms.Field`` subclass no registered class covers
    answer ``False``: their ``to_python`` may read anything, a list included, so nothing
    states they read one value.
    """
    return not form_field_reads_list(field) and isinstance(field, tuple(_SCALAR_FORM_FIELDS))


def _unsupported_form_field(field: forms.Field) -> ConfigurationError:
    """Build the ``ConfigurationError`` for a form field no precheck or registry row matches."""
    return ConfigurationError(
        f"Unsupported form field type {introspection.kind(field)!r} on form "
        f"field {field!r}. convert_form_field has no mapping "
        "for it and no supported ancestor; subclass a supported form field, or "
        "drop it via Meta.fields / Meta.exclude.",
    )
