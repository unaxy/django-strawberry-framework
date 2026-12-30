"""Shape helpers for the form-input tests: a form class and its narrowing in, the generator's answer out."""

from __future__ import annotations

from typing import TYPE_CHECKING

from django import forms

from django_strawberry_framework import DjangoFormMutation, DjangoModelFormMutation
from django_strawberry_framework.forms import inputs as form_inputs
from django_strawberry_framework.forms import sets as form_sets
from django_strawberry_framework.forms.inputs import (
    FORM,
    FormInputShape,
    form_input_shape,
    get_form_fields,
    normalize_form_field_basis,
)
from django_strawberry_framework.mutations.inputs import PARTIAL

if TYPE_CHECKING:
    from collections.abc import Sequence

    from django_strawberry_framework.forms.inputs import FormClass
    from django_strawberry_framework.utils.inputs import InputFieldSpec


def form_shape(
    form_class: FormClass,
    *,
    operation_kind: str = FORM,
    fields: object = None,
    exclude: object = None,
    form_fields: object = None,
) -> FormInputShape:
    """Return the shape one declaration over ``form_class`` describes."""
    basis = get_form_fields(form_class) if form_fields is None else form_fields
    return form_input_shape(
        form_class,
        operation_kind,
        normalize_form_field_basis(form_class, basis),
        fields=fields,
        exclude=exclude,
    )


def build_form_input_class(
    form_class: FormClass,
    *,
    operation_kind: str,
    fields: object = None,
    exclude: object = None,
    form_fields: object = None,
) -> tuple[type[object], list[InputFieldSpec]]:
    """Build one input from a form class and a narrowing."""
    return form_inputs.build_form_input_class(
        form_shape(
            form_class,
            operation_kind=operation_kind,
            fields=fields,
            exclude=exclude,
            form_fields=form_fields,
        ),
    )


def _sent_form_kwargs(_self: object, _info: object, **kwargs: object) -> dict[str, object]:
    """Stand for a project's ``get_form_kwargs`` override."""
    return kwargs


def bind_declared_form_input(
    form_class: FormClass,
    *,
    operation_kind: str,
    fields: tuple[str, ...] | None = None,
    guard_required: bool = True,
) -> tuple[type[object], Sequence[InputFieldSpec]]:
    """Declare one mutation over ``form_class`` and build its input as the bind does.

    ``guard_required=False`` overrides ``get_form_kwargs``, which waives the required-field guard.
    """
    declared: dict[str, object] = {"form_class": form_class}
    if fields is not None:
        declared["fields"] = fields
    base: type[DjangoModelFormMutation | DjangoFormMutation] = DjangoFormMutation
    if issubclass(form_class, forms.ModelForm):
        base = DjangoModelFormMutation
        declared["operation"] = "update" if operation_kind == PARTIAL else "create"
    body: dict[str, object] = {"Meta": type("Meta", (), declared)}
    if not guard_required:
        body["get_form_kwargs"] = _sent_form_kwargs
    mutation = type("DeclaredFormWrite", (base,), body)
    assert issubclass(mutation, (DjangoModelFormMutation, DjangoFormMutation))
    input_cls = form_sets._cached_build_form_input(mutation, mutation._mutation_meta, base)
    return input_cls, mutation._input_field_specs
