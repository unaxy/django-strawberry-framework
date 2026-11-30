"""The typed DRF reads every package module (and its tests) go through.

``rest_framework/accessors.py`` spells each DRF attribute djangorestframework-stubs
declares with a bare generic once; this test pins that ``choices_of`` returns
a copy the caller may change.
"""

from __future__ import annotations

from rest_framework import serializers

from django_strawberry_framework.rest_framework.accessors import choices_of


def test_choices_of_is_a_copy_of_the_value_display_mapping() -> None:
    """``choices_of`` is the field's value -> display mapping, in order, as a copy."""
    field = serializers.ChoiceField(choices=[("b", "Bee"), ("a", "Ay")])
    choices = choices_of(field)
    choices["c"] = "Sea"

    assert list(choices) == ["b", "a", "c"]
    assert list(choices_of(field).items()) == [("b", "Bee"), ("a", "Ay")]
