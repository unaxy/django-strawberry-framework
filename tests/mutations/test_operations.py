"""Tests for the canonical mutation operation vocabulary (operations.py).

The id-argument operation set and the operation -> input-kind / permission-action
maps. No GraphQL field; shipped create/update/delete argument presence is live
in ``examples/fakeshop/test_query/test_products_api.py``.
"""

from __future__ import annotations

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.mutations.inputs import CREATE, PARTIAL
from django_strawberry_framework.mutations.operations import (
    _OPERATION_INPUT_OVERRIDE_ATTR,
    _OPERATION_PERMISSION_ACTION,
    _VALID_OPERATIONS,
    ID_OPERATIONS,
    NON_DELETE_OPERATION_INPUT_KIND,
    NON_DELETE_WRITE_OPERATIONS,
    non_delete_operation_error,
)


def test_derived_mappings_and_sets() -> None:
    """Derived operation mappings and sets match expected values."""
    assert NON_DELETE_OPERATION_INPUT_KIND == {"create": CREATE, "update": PARTIAL}
    assert _OPERATION_INPUT_OVERRIDE_ATTR == {
        "create": "input_class",
        "update": "partial_input_class",
    }
    assert frozenset({"create", "update"}) == NON_DELETE_WRITE_OPERATIONS
    assert frozenset({"update", "delete"}) == ID_OPERATIONS
    assert frozenset({"create", "update", "delete"}) == _VALID_OPERATIONS
    assert _OPERATION_PERMISSION_ACTION == {
        "create": "add",
        "update": "change",
        "delete": "delete",
    }


def test_non_delete_operation_error_formatting() -> None:
    """non_delete_operation_error formats the shared create/update-only reject."""
    err = non_delete_operation_error("DjangoModelFormMutation", "ItemMutation", "delete")
    assert isinstance(err, ConfigurationError)
    assert str(err) == (
        "DjangoModelFormMutation ItemMutation.Meta.operation must be one of ['create', 'update']; "
        "got 'delete'. (This flavor has no delete pipeline - declare a 036 DjangoMutation with "
        "operation='delete' instead.)"
    )
