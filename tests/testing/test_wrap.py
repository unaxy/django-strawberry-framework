"""Connection-method wrapping tests for cooperative consumer instrumentation.

System-under-test:
:func:`django_strawberry_framework.testing.safe_wrap_connection_method` -
the wrap-time guard against Django Trac #37064. No GraphQL request can
observe whether a connection method was wrapped or declined; that is
connection-object identity, not a wire shape. There is no live sibling.

These tests don't require ``FAKESHOP_SHARDED=1``; the helper operates
on any Django connection, and the `default` alias is always present.
"""

import unittest
from unittest import mock

import pytest
from django.db import connections
from django.test import SimpleTestCase
from django.test.testcases import _DatabaseFailure
from typing_extensions import override

from django_strawberry_framework.testing import safe_wrap_connection_method
from django_strawberry_framework.utils._narrowing import read_attr


@pytest.mark.parametrize(
    ("allowed", "name", "installed"),
    [
        pytest.param({"default"}, "cursor", True, id="allowed-cursor"),
        pytest.param({"default"}, "chunked_cursor", True, id="allowed-chunked_cursor"),
        pytest.param(set[str](), "cursor", False, id="disallowed-cursor"),
        pytest.param(set[str](), "chunked_cursor", False, id="disallowed-chunked_cursor"),
        pytest.param(set[str](), "create_cursor", True, id="unguarded-create_cursor"),
    ],
)
def test_a_test_class_wraps_a_free_method_and_leaves_a_guarded_one_to_django(
    monkeypatch: pytest.MonkeyPatch,
    allowed: set[str],
    name: str,
    *,
    installed: bool,
) -> None:
    """The documented ``setUp`` / ``tearDown`` shape inside Django's own class setup and cleanup.

    The wrapper is installed unless Django's ``_DatabaseFailure`` is on that very method.
    Django puts none on a connection the class allows, and none on ``create_cursor``. Either
    way the class cleanup raises nothing and the original method is back afterwards.
    """
    connection = connections["default"]
    original = read_attr(connection, name)
    # Puts the method back even when a claim below fails.
    monkeypatch.setattr(connection, name, original)
    # It has no ``wrapped`` attribute, so the class cleanup raises if it is left over Django's.
    wrapper = mock.Mock(spec=[])
    seen: list[tuple[bool, bool, bool]] = []

    class _Case(SimpleTestCase):
        databases = allowed

        @override
        def setUp(self) -> None:
            super().setUp()
            self.found = read_attr(connection, name)
            self.wrapped = safe_wrap_connection_method(connection, name, wrapper)

        @override
        def tearDown(self) -> None:
            if self.wrapped:
                setattr(connection, name, self.found)
            super().tearDown()

        def test_slot(self) -> None:
            slot = read_attr(connection, name)
            seen.append((self.wrapped, slot is wrapper, isinstance(slot, _DatabaseFailure)))

    result = unittest.TestResult()
    unittest.TestSuite([_Case("test_slot")]).run(result)

    assert (result.errors, result.failures) == ([], [])
    assert seen == [(installed, installed, not installed)]
    assert read_attr(connection, name) == original


def test_safe_wrap_connection_method_keeps_type_error_boundary_for_hostile_repr() -> None:
    """A non-callable ``wrapper`` raises ``TypeError`` at the wrap site, whatever its ``repr``."""
    connection = connections["default"]
    # The instance slot: while it is empty, ``connection.cursor`` binds a new method per read.
    installed_before = connection.__dict__.get("cursor")

    class _HostileRepr:
        @override
        def __repr__(self) -> str:
            raise RuntimeError("repr exploded")

    with pytest.raises(TypeError, match="non-callable wrapper"):
        # basedpyright: the non-callable wrapper with a raising repr is the hostile input under
        # test; safe_wrap_connection_method types the parameter as a callable
        safe_wrap_connection_method(connection, "cursor", _HostileRepr())  # pyright: ignore[reportArgumentType]

    assert connection.__dict__.get("cursor") is installed_before


def test_safe_wrap_connection_method_raises_attribute_error_on_missing_method() -> None:
    """Attempting to wrap a non-existent connection method raises AttributeError."""
    connection = connections["default"]
    with pytest.raises(AttributeError):
        safe_wrap_connection_method(
            connection,
            "non_existent_method_on_connection",
            lambda: None,
        )
