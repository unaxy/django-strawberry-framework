"""Tests for the shared fail-loud converter-dispatch skeleton (``utils/converters.py``).

Write-input builders dispatch scalar fields during schema publication. Mounted examples are
``examples/fakeshop/test_query/test_products_api.py::test_submit_contact_plain_form_success_shape``
and
``examples/fakeshop/test_query/test_serializer_runtime_api.py::test_registered_callable_conversion_publishes_its_return_value_over_http``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import NoReturn

import pytest
from django import forms
from rest_framework import serializers
from typing_extensions import override

from django_strawberry_framework.forms import converter as form_converter
from django_strawberry_framework.rest_framework import serializer_converter as ser_converter
from django_strawberry_framework.utils.converters import (
    convert_with_mro,
    make_kind_converter,
)
from django_strawberry_framework.utils.inputs import FILE, SCALAR, FieldConversionBase


def _answer(value: object) -> Callable[[object], object]:
    """Return a handler that ignores the field and supplies the given value."""
    return lambda _f: value


class _Base:
    pass


class _Child(_Base):
    pass


def test_precheck_match_wins_over_registry() -> None:
    """An ``isinstance`` precheck match returns before the scalar registry walk runs.

    ``_Child`` subclasses ``_Base``; a precheck on ``_Base`` must win even though
    ``_Child`` is also in the registry (the more-specific kind detection precedes
    the walk - the relation/file/multi-choice ordering both flavors rely on).
    """
    field = _Child()
    result = convert_with_mro(
        field,
        isinstance_prechecks=[(_Base, _answer("precheck-won"))],
        scalar_registry={_Child: _answer("registry-value")},
        fallthrough_error_factory=lambda _f: AssertionError("should not raise"),
    )
    assert result == "precheck-won"


def test_prechecks_run_in_order() -> None:
    """The first of two matching prechecks supplies the result."""
    field = _Child()
    result = convert_with_mro(
        field,
        isinstance_prechecks=[(_Base, _answer("first")), (_Child, _answer("second"))],
        scalar_registry={},
        fallthrough_error_factory=lambda _f: AssertionError("should not raise"),
    )
    assert result == "first"


def test_precheck_returning_none_is_a_value() -> None:
    """A matching precheck can return ``None`` as its result."""
    field = _Child()
    result = convert_with_mro(
        field,
        isinstance_prechecks=[(_Child, _answer(None))],
        scalar_registry={_Child: _answer("registry-value")},
        fallthrough_error_factory=lambda _f: AssertionError("should not raise"),
    )
    assert result is None


def test_mro_walk_resolves_most_specific_class() -> None:
    """The MRO walk resolves the field's OWN class before a registered parent.

    ``_Child`` and ``_Base`` are both registered; the walk visits ``_Child`` first
    (the field's own class), so it resolves to ``_Child``'s value regardless of
    insertion order (the ``FloatField`` / ``DecimalField`` non-collapse guarantee).
    """
    field = _Child()
    # Insert the parent FIRST to prove insertion order does not decide the winner.
    result = convert_with_mro(
        field,
        isinstance_prechecks=[],
        scalar_registry={_Base: _answer("base-value"), _Child: _answer("child-value")},
        fallthrough_error_factory=lambda _f: AssertionError("should not raise"),
    )
    assert result == "child-value"


def test_mro_walk_resolves_unregistered_subclass_to_parent() -> None:
    """An UNregistered subclass resolves to its registered parent's value.

    This is the EmailField-under-CharField shape.
    """
    field = _Child()
    result = convert_with_mro(
        field,
        isinstance_prechecks=[],
        scalar_registry={_Base: _answer("base-value")},
        fallthrough_error_factory=lambda _f: AssertionError("should not raise"),
    )
    assert result == "base-value"


def test_unhandled_field_raises_via_factory() -> None:
    """An unmatched field raises the exception supplied by the factory."""

    class _Unrelated:
        pass

    def _factory(field: object) -> ValueError:
        return ValueError(f"unsupported: {type(field).__name__}")

    # Use a common key type for the unrelated field and the registered class.
    scalar_registry: dict[type[object], Callable[[object], object]] = {
        _Child: _answer("won't match"),
    }
    with pytest.raises(ValueError, match="unsupported: _Unrelated"):
        convert_with_mro(
            _Unrelated(),
            isinstance_prechecks=[(_Base, _answer("won't match"))],
            scalar_registry=scalar_registry,
            fallthrough_error_factory=_factory,
        )


def test_registry_walk_scans_a_snapshot_not_a_live_items_view() -> None:
    """The identity scan runs over a C-level registry snapshot.

    Iterating the live registry (``for ... in registry.items()``) fails with
    ``RuntimeError: dictionary changed size during iteration`` when the
    process-global serializer registry is mutated by a concurrent consumer
    registration mid-walk. The walk copies the registry once (an exact-dict
    C-level copy runs no user protocol and is atomic under the GIL) and scans
    the snapshot, so an ``items()`` that fails the way a mutated dict does
    cannot abort a conversion.
    """

    class MutatedDuringIteration(dict[type[_Child], Callable[[object], object]]):
        """Registry whose ``items()`` fails the way a mutated dict does."""

        @override
        def items(self) -> NoReturn:
            raise RuntimeError("dictionary changed size during iteration")

    result = convert_with_mro(
        _Child(),
        isinstance_prechecks=[],
        scalar_registry=MutatedDuringIteration({_Child: _answer("registry-value")}),
        fallthrough_error_factory=lambda _f: AssertionError("should not raise"),
    )
    assert result == "registry-value"


# ---------------------------------------------------------------------------
# Fixed-annotation converter factory
# ---------------------------------------------------------------------------


@dataclass(kw_only=True, slots=True, eq=False)
class _Conv(FieldConversionBase):
    """A flavor's own conversion type."""


@dataclass(frozen=True)
class _FlagField:
    """A flavor field reduced to the requiredness flag the converters read."""

    required: bool


def test_make_kind_converter_defaults_to_field_required() -> None:
    """Omitted ``required_of`` reads ``field.required`` (the serializer default)."""
    convert: Callable[[_FlagField], _Conv] = make_kind_converter(_Conv, SCALAR, annotation=str)
    result = convert(_FlagField(required=True))
    assert isinstance(result, _Conv)
    assert result.annotation is str
    assert result.kind == SCALAR
    assert result.required is True


def test_make_kind_converter_uses_required_of_when_given() -> None:
    """A supplied ``required_of`` overrides the field flag."""
    convert: Callable[[_FlagField], _Conv] = make_kind_converter(
        _Conv,
        SCALAR,
        annotation=bool | None,
        required_of=lambda _f: False,
    )
    result = convert(_FlagField(required=True))
    assert result.annotation == (bool | None)
    assert result.kind == SCALAR
    assert result.required is False


def test_make_kind_converter_emits_fixed_kind_and_annotation() -> None:
    """Kind prechecks (file / multi-choice) share the same closure as scalar rows."""
    convert: Callable[[_FlagField], _Conv] = make_kind_converter(_Conv, FILE)
    result = convert(_FlagField(required=False))
    assert result.annotation is None
    assert result.kind == FILE
    assert result.required is False

    listed: Callable[[_FlagField], _Conv] = make_kind_converter(
        _Conv,
        SCALAR,
        annotation=list[str],
    )
    listed_result = listed(_FlagField(required=True))
    assert listed_result.annotation == list[str]
    assert listed_result.kind == SCALAR


def test_registry_result_validator_receives_conversion_and_original_field() -> None:
    """Pass the selected conversion and original field to the validator and return its result."""
    field = _Child()
    conversion = _Conv(annotation=str, required=True)
    validated_conversion = _Conv(annotation=int, required=True)

    def convert(received: _Child) -> _Conv:
        assert received is field
        return conversion

    def validate(received: _Conv, received_field: _Child) -> _Conv:
        assert received is conversion
        assert received_field is field
        return validated_conversion

    assert (
        convert_with_mro(
            field,
            isinstance_prechecks=[],
            scalar_registry={_Child: convert},
            fallthrough_error_factory=lambda _f: AssertionError("should not raise"),
            validate_registry_result=validate,
        )
        is validated_conversion
    )


def test_form_and_serializer_scalar_tables_ride_make_kind_converter() -> None:
    """The independent CharField rows share one closure body and return their flavor's result."""
    shared = make_kind_converter(FieldConversionBase, SCALAR, annotation=str).__code__
    assert form_converter._SCALAR_FORM_FIELDS[forms.CharField].__code__ is shared
    assert ser_converter._BUILTIN_SCALAR_CONVERTERS[serializers.CharField].__code__ is shared

    form_hit = form_converter._SCALAR_FORM_FIELDS[forms.CharField](forms.CharField(required=True))
    ser_hit = ser_converter._BUILTIN_SCALAR_CONVERTERS[serializers.CharField](
        serializers.CharField(),
    )
    assert isinstance(form_hit, form_converter.FormFieldConversion)
    assert not isinstance(form_hit, ser_converter.SerializerFieldConversion)
    assert isinstance(ser_hit, ser_converter.SerializerFieldConversion)
    assert form_hit.annotation is str
    assert ser_hit.annotation is str
    assert form_hit.kind == ser_hit.kind == SCALAR


def test_form_and_serializer_file_prechecks_ride_make_kind_converter() -> None:
    """File-kind prechecks on both flavors are ``make_kind_converter`` closures."""
    shared = make_kind_converter(FieldConversionBase, FILE).__code__
    assert form_converter._CONVERT_KIND[FILE].__code__ is shared
    assert ser_converter._CONVERT_FILE.__code__ is shared
