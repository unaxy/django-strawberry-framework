"""Fail-loud converter-dispatch skeleton shared by the write-field converters.

Shared by ``forms/converter.py::convert_form_field`` and
``rest_framework/serializer_converter.py::convert_serializer_field``. Each
caller supplies its ordered prechecks, scalar registry, and error factory.
Form and serializer registries use their respective field classes. A miss
raises as required by spec-039 Decision 4.

``make_kind_converter`` builds converters for fixed annotations and kinds.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, TypeVar

from . import introspection
from .inputs import FieldConversionBase

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

__all__ = ["convert_with_mro", "make_kind_converter"]


class _RequiredFlagField(Protocol):
    """A flavor field whose requiredness a converter reads (``forms`` / DRF ``Field``)."""

    @property
    def required(self) -> bool: ...


_FieldT = TypeVar("_FieldT")
_FlagFieldT = TypeVar("_FlagFieldT", bound=_RequiredFlagField)
_ConversionT = TypeVar("_ConversionT", bound=FieldConversionBase)
_ResultT = TypeVar("_ResultT")


def convert_with_mro(
    field: _FieldT,
    *,
    isinstance_prechecks: Sequence[
        # basedpyright: each handler takes the class its paired isinstance narrows to; Callable
        # parameters are contravariant, so no common spelling admits them all
        tuple[type[object] | tuple[type[object], ...], Callable[[Any], _ResultT]]  # pyright: ignore[reportExplicitAny]
    ],
    scalar_registry: Mapping[type[_FieldT], Callable[[_FieldT], _ResultT]],
    fallthrough_error_factory: Callable[[_FieldT], Exception],
    validate_registry_result: Callable[[_ResultT, _FieldT], _ResultT] | None = None,
) -> _ResultT:
    """Dispatch a field via ordered prechecks, the nearest registered converter, or a raise.

    Return the first matching precheck's result. A precheck can select a shape
    that needs dedicated handling, such as DRF's ``ListField``, or take precedence
    over a mapped ancestor, such as ``MultipleChoiceField`` before ``ChoiceField``.

    Otherwise ``utils/introspection.py::mro_entry`` selects the nearest registration.
    Django form fields ``FloatField`` and ``DecimalField`` resolve to their own
    registrations even when ``IntegerField`` is registered first. Invoke the
    selected converter with the field and apply any validator to its return value.

    Raise the exception supplied by the factory on a miss. The built-in
    registries omit a base-class entry so fields without a supported ancestor
    reach this error.
    """
    for types, handler in isinstance_prechecks:
        if isinstance(field, types):
            return handler(field)
    entry = introspection.mro_entry(scalar_registry, type(field))
    if entry is None:
        raise fallthrough_error_factory(field)
    conversion = entry[1](field)
    if validate_registry_result is not None:
        return validate_registry_result(conversion, field)
    return conversion


def make_kind_converter(
    conversion_cls: type[_ConversionT],
    kind: str,
    *,
    annotation: object = None,
    required_of: Callable[[_FlagFieldT], bool] | None = None,
) -> Callable[[_FlagFieldT], _ConversionT]:
    """Return a converter emitting a ``conversion_cls`` instance for a fixed kind.

    Fixed-annotation registry entries and kind prechecks can share this factory.
    The default reads ``field.required``. Form rows using this factory pass
    ``form_field_required``.
    """

    def _convert(field: _FlagFieldT) -> _ConversionT:
        required = field.required if required_of is None else required_of(field)
        return conversion_cls(annotation=annotation, kind=kind, required=required)

    return _convert
