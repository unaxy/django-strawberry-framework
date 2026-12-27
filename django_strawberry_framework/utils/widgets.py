"""The form-data keys a Django widget reads, the entries binding a value, and what it reads back.

The one owner of "which keys a widget reads", shared by the filter and form subsystems,
neither of which owns a widget:

- ``multi_widget_keys`` - the keys a ``MultiWidget`` (django-filter's
  ``SuffixedMultiWidget`` included) reads for a field name; the filter side types and
  binds a range filter's bounds through it;
- ``widget_keys`` / ``widget_entries`` - every key a widget reads, recursing into a
  ``MultiWidget``'s and PostgreSQL's ``SplitArrayWidget``'s sub-widgets, and the
  form-data entries binding one value under them. Form mutations bind values through
  ``forms/resolvers.py::_bind_under_form_keys`` and filter forms through
  ``filters/form_binding.py::NormalizedFormValue.render``. Filters use ``widget_keys``
  to name a flat copy and tell a supplied leaf from an absent one
  (``filters/sets.py::_widget_keys``,
  ``filters/sets.py::FilterSet._leaf_absent``);
- ``reads_json_text`` - whether a form field parses the text its widget reads under one
  key as JSON (a ``forms.JSONField``), so a JSON value is bound as the field's
  ``prepare_value`` of it, the text an HTML form posts: the form flavors through
  ``forms/resolvers.py::_bind_provided_presentations``, the filter side through
  ``filters/inputs.py::FilterLookupTable``'s ``json_text_fields``;
- ``split_array_reading`` - the list a ``SplitArrayWidget`` reads back for a value bound
  under its keys, the one ``SplitArrayField.clean`` takes: the form flavors clean an
  omitted field's initial and compare a stored value through it
  (``forms/resolvers.py::_disable_omitted``, ``forms/resolvers.py::_is_stored_initial``).
"""

from __future__ import annotations

import datetime
import json
from typing import TYPE_CHECKING

from django import forms
from django.contrib.postgres.validators import ArrayMaxLengthValidator
from django.core.exceptions import ValidationError
from django.forms import MultiWidget, SelectDateWidget, Widget
from django.forms.utils import to_current_timezone
from django.utils.datastructures import MultiValueDict
from django_filters.widgets import SuffixedMultiWidget

from django_strawberry_framework.exceptions import ConfigurationError

from . import introspection
from ._narrowing import (
    call_method,
    is_list_or_tuple,
    is_real_instance,
    list_of,
    read_attr,
    require_instance,
)
from .errors import FIELD_ERROR_CODE_INVALID, UNREPRESENTABLE_IN_ZONE_MESSAGE
from .imports import import_class_if_importable

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = (
    "bound_value",
    "multi_widget_keys",
    "reads_json_text",
    "split_array_reading",
    "widget_entries",
    "widget_keys",
)


#: PostgreSQL's ``SplitArrayWidget`` (``None`` without a PostgreSQL driver, where no consumer
#: form can declare the widget either).
_SPLIT_ARRAY_WIDGET = import_class_if_importable(
    "django.contrib.postgres.forms",
    "SplitArrayWidget",
    Widget,
)


# Upstream widget definitions audited over the listed release ranges:
#
#   django-filter 21.1 -> 26.2   ``SuffixedMultiWidget`` reads ``suffixed(name, suffix)`` per
#                                ``suffixes``: ``RangeWidget`` ``min`` / ``max``,
#                                ``DateRangeWidget`` ``after`` / ``before``
#   Django 5.2.16 -> 6.1.2       ``MultiWidget`` reads ``name + widgets_names[i]`` through
#                                ``widgets[i]``: ``_0`` / ``_1`` for a two-widget sequence;
#                                ``get_context`` splits a value that is no list or tuple
#                                with ``decompress`` and gives a missing part ``None``
#   Django 5.2.16 -> 6.1.2       ``SplitArrayWidget`` reads ``"%s_%s" % (name, index)``
#                                through ``widget`` for each index in ``range(size)``, and
#                                ignores every key past ``size``; ``ArrayMaxLengthValidator``
#                                (code ``max_length``) carries one message
#   Django 5.2.16 -> 6.1.2       ``SelectDateWidget.value_from_datadict`` reads
#                                ``year_field % name``, ``month_field % name`` and
#                                ``day_field % name``, then ``name`` when any is missing
#
# A widget is asked for its own keys, never assumed to read one of these pairs, so a
# consumer ``SuffixedMultiWidget`` with its own ``suffixes`` is read as it reads itself.
def multi_widget_keys(widget: object, name: str) -> list[str] | None:
    """Return the form-data keys a multi-widget reads for the field ``name``, in widget order.

    A django-filter ``SuffixedMultiWidget`` (``RangeWidget``, ``DateRangeWidget``, a
    consumer's) reads ``suffixed(name, suffix)`` for each of its ``suffixes``; any other
    Django ``MultiWidget`` (the package's ``_RangeWidget`` included) reads ``name`` plus
    each of its ``widgets_names``. ``None`` for a widget that is not a ``MultiWidget``.
    """
    if isinstance(widget, SuffixedMultiWidget):
        return [widget.suffixed(name, suffix) for suffix in widget.suffixes]
    if isinstance(widget, MultiWidget):
        # django-stubs declare no ``widgets_names``; ``MultiWidget.__init__`` sets it.
        return [f"{name}{suffix}" for suffix in list_of(read_attr(widget, "widgets_names"))]
    return None


def _sub_widgets(widget: object, key: str) -> list[tuple[str, object]] | None:
    """Return each sub-widget of ``widget`` beside the key it reads under ``key``.

    A ``MultiWidget`` pairs each of its ``widgets`` with its own key
    (``multi_widget_keys``); a ``SplitArrayWidget`` reads its one ``widget`` under
    ``<key>_<index>`` for each index below its ``size``. ``None`` for any other widget,
    which reads ``key`` alone.
    """
    multi_keys = multi_widget_keys(widget, key)
    if multi_keys is not None:
        return list(zip(multi_keys, list_of(read_attr(widget, "widgets")), strict=False))
    if _SPLIT_ARRAY_WIDGET is not None and isinstance(widget, _SPLIT_ARRAY_WIDGET):
        inner = read_attr(widget, "widget")
        size = require_instance(read_attr(widget, "size"), int)
        return [(f"{key}_{index}", inner) for index in range(size)]
    return None


def widget_keys(widget: object, key: str) -> list[str]:
    """Return every form-data key ``widget`` reads for a field bound under ``key``.

    ``[key]`` for a widget reading one key; a ``MultiWidget`` or ``SplitArrayWidget``
    reads the keys its sub-widgets read (``_sub_widgets``), recursively. A
    ``SelectDateWidget`` reads ``key`` and the year, month and day keys its own
    ``year_field`` / ``month_field`` / ``day_field`` name, which are no sub-widgets:
    a value binds whole under ``key`` (``widget_entries``), the key it falls back to.
    """
    if isinstance(widget, SelectDateWidget):
        fields = (widget.year_field, widget.month_field, widget.day_field)
        return [key, *(field % key for field in fields)]
    subs = _sub_widgets(widget, key)
    if subs is None:
        return [key]
    return [read for sub_key, sub_widget in subs for read in widget_keys(sub_widget, sub_key)]


def _json_value_signature(value: object) -> str | None:
    """Identify a wire JSON value by content, including its JSON scalar types."""
    try:
        return json.dumps(value, sort_keys=True)
    except (TypeError, ValueError):
        # A consumer may bind a Python value that was never on the wire.
        return None


def reads_json_text(field: object) -> bool:
    """Return whether form field ``field`` parses the text its widget reads under one key as JSON.

    A ``forms.JSONField`` (a subclass included) whose widget reads one form-data key: its
    ``to_python`` parses a string as JSON text, and its ``prepare_value`` presents a value as
    that text (``json.dumps`` with the field's encoder), the text an HTML form posts and the
    field parses back with its decoder. Django's forms answer this only through the class,
    since a ``forms.JSONField``'s ``to_python`` takes a string as text whatever its kind
    (``forms/converter.py::form_field_reads_list`` reads the class the same way). One whose
    widget reads parts under several keys (a ``SplitArrayWidget``, a ``MultiWidget``) is
    handed the list the widget assembles, never text, so it reads the value as given.
    """
    if not isinstance(field, forms.JSONField):
        return False
    widget = read_attr(field, "widget")
    return _sub_widgets(widget, "name") is None and widget_keys(widget, "name") == ["name"]


def widget_entries(widget: object, key: str, value: object) -> dict[str, object]:
    """Return the form-data entries that bind ``value`` where ``widget`` reads it under ``key``.

    A widget reading one key binds ``{key: value}``. A ``MultiWidget`` binds each part
    of ``value`` under its sub-widget's key: a list or tuple is its parts, any other value
    is split by the widget's own ``decompress`` (``_decompressed``). A non-list/tuple
    answer or the widget's own overflow is a ``ConfigurationError``. A ``datetime`` whose
    native current-zone presentation also overflows is the ``invalid`` ``ValidationError``;
    any other exception propagates. A part past the end is ``None``, as
    ``MultiWidget.get_context`` renders it. A ``SplitArrayWidget`` binds each
    element under ``<key>_<index>`` and pads to its ``size`` with ``None``, so an empty
    list binds every key and is never read as an omitted field; ``None`` binds no element
    and a value that is no list or tuple binds as its one element. A list longer than
    ``size`` cannot be bound (the widget reads no key past it, so the extra elements would
    be dropped): ``ArrayMaxLengthValidator`` refuses it with Django's own
    ``ValidationError``, code ``max_length``. Each part recurses into its sub-widget.
    """
    subs = _sub_widgets(widget, key)
    if subs is None:
        return {key: value}
    if _SPLIT_ARRAY_WIDGET is not None and isinstance(widget, _SPLIT_ARRAY_WIDGET):
        parts = [] if value is None else list(value) if is_list_or_tuple(value) else [value]
        ArrayMaxLengthValidator(len(subs))(parts)
    elif is_list_or_tuple(value):
        parts = list(value)
    else:
        parts = _decompressed(widget, key, value, [sub_key for sub_key, _sub in subs])
    entries: dict[str, object] = {}
    for index, (sub_key, sub_widget) in enumerate(subs):
        part = parts[index] if index < len(parts) else None
        entries.update(widget_entries(sub_widget, sub_key, part))
    return entries


def split_array_reading(widget: object, key: str, value: object) -> object:
    """Return ``value`` as a ``SplitArrayWidget`` reads it back once bound under ``key``.

    The widget's own ``value_from_datadict`` of the entries ``widget_entries`` binds
    ``value`` under: one element per index below ``size``, padded with ``None`` (``None``
    and ``[]`` read as ``size`` of them), the list ``SplitArrayField.clean`` indexes and
    never decompresses itself. ``value`` as is for any other widget, and for a list longer
    than ``size``, which the widget cannot bind (``widget_entries`` refuses it).
    """
    if _SPLIT_ARRAY_WIDGET is None or not isinstance(widget, _SPLIT_ARRAY_WIDGET):
        return value
    try:
        entries = widget_entries(widget, key, value)
    except ValidationError:
        return value
    no_files: dict[str, object] = {}
    return call_method(widget, "value_from_datadict", entries, no_files, key)


def _decompressed(
    widget: object,
    key: str,
    value: object,
    part_keys: list[str],
) -> list[object]:
    """Return the parts ``widget``'s own ``decompress`` splits ``value`` into.

    Django's ``MultiWidget.decompress`` takes the field's compressed value, which it "can
    be assumed to be valid" (a ``datetime`` for ``SplitDateTimeWidget``): the value the
    package decodes and binds. Django calls it on an initial it renders or compares, never
    on form data. A non-list, non-tuple answer raises ``ConfigurationError`` at widget
    binding, naming the key and the widget's part keys. Form mutations bind before
    validation. Filter forms bind when the bound widget is read, including during cleaning.
    Exceptions apart from overflow propagate, including ``ValidationError`` for the value.
    An ``OverflowError`` splitting a ``datetime`` is that value's refusal only when
    Django's native ``to_current_timezone`` also overflows: its current-zone wall clock
    leaves years 1..9999, whether or not the database could store it. That is the
    ``invalid`` ``ValidationError`` ``UNREPRESENTABLE_IN_ZONE_MESSAGE``, chained to the
    widget's error. Otherwise the overflow is the widget's own ``ConfigurationError``,
    including when ``USE_TZ`` disables native conversion. The widget is called only once.
    """
    try:
        parts = call_method(widget, "decompress", value)
    except OverflowError as error:
        if is_real_instance(value, datetime.datetime):
            try:
                _ = to_current_timezone(value)
            except OverflowError:
                raise ValidationError(
                    UNREPRESENTABLE_IN_ZONE_MESSAGE,
                    code=FIELD_ERROR_CODE_INVALID,
                ) from error
        raise ConfigurationError(
            _unsplittable(
                widget,
                key,
                value,
                part_keys,
                f"raised {introspection.kind(error)}: {error}",
            ),
        ) from error
    if not is_list_or_tuple(parts):
        raise ConfigurationError(
            _unsplittable(widget, key, value, part_keys, f"answered {introspection.kind(parts)}"),
        )
    return list(parts)


def _unsplittable(
    widget: object,
    key: str,
    value: object,
    part_keys: list[str],
    answer: str,
) -> str:
    """Return the ``ConfigurationError`` message for a value ``widget`` cannot split."""
    return (
        f"{introspection.kind(widget)}.decompress cannot split the {introspection.kind(value)} bound under "
        f"{key!r} into the parts the widget reads ({', '.join(map(repr, part_keys))}): it "
        f"{answer}. decompress takes the field's value as the package binds it, so a "
        "mapping a get_form or get_form_kwargs hook or the form's __init__ binds keeps that "
        "value as it is (never its text), or binds its parts under those keys."
    )


def bound_value(bound: Mapping[str, object], name: str) -> object:
    """Return the value to bind from ``bound`` under ``name``.

    For a ``MultiValueDict`` such as ``QueryDict``, return its single entry unchanged or
    its full entry list when there are zero or multiple entries. Read other mappings with
    direct key access.
    """
    if not isinstance(bound, MultiValueDict):
        return bound[name]
    values = list_of(bound.getlist(name))
    return values[0] if len(values) == 1 else values
