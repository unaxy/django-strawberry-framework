"""Cooperative connection-method wrapping for consumer test instrumentation.

Guards against Django Trac #37064 at wrap time. Consumers (or
third-party libraries) that need to replace a method on
``django.db.connections[alias]`` between ``setUpClass`` and
``tearDownClass`` use :func:`safe_wrap_connection_method` to install
their wrapper. The helper refuses to wrap when Django's
``_DatabaseFailure`` is already in place - mirroring the pattern
``django-debug-toolbar`` ships in
:func:`debug_toolbar.panels.sql.tracking.wrap_cursor`.
"""

from typing import TYPE_CHECKING

from django.test.testcases import _DatabaseFailure

from django_strawberry_framework.utils._narrowing import read_attr

if TYPE_CHECKING:
    from collections.abc import Callable

    from django.db.backends.base.base import BaseDatabaseWrapper


def _require_callable_wrapper(wrapper: object) -> None:
    """Refuse a non-callable ``wrapper`` with the ``TypeError`` the wrap site documents."""
    if not callable(wrapper):
        raise TypeError("safe_wrap_connection_method() received a non-callable wrapper")


def safe_wrap_connection_method(
    connection: "BaseDatabaseWrapper",
    method_name: str,
    wrapper: "Callable[..., object]",
) -> bool:
    """Wrap a connection method, declining if Django wrapped it first.

    For code that replaces a database-connection method (typically ``cursor``,
    ``chunked_cursor`` or ``create_cursor``) between ``setUpClass`` and ``tearDownClass``:
    a test ``setUp`` that mocks a cursor, middleware that logs queries, an instrumentation
    library.

    Django puts a ``_DatabaseFailure`` wrapper on each guarded method of a disallowed
    connection during class setup and restores it during class cleanup by reading
    ``method.wrapped``. A plain callable left in its place can raise ``AttributeError``
    there (Django Trac #37064, <https://code.djangoproject.com/ticket/37064>).

    **Restoration is the caller's.** Django's cleanup restores only its own wrappers, so a
    wrapper left unrestored stays on the connection for later tests. Save the original
    first:

    .. code-block:: python

        from django.db import connections
        from django.test import TransactionTestCase
        from django_strawberry_framework.testing import safe_wrap_connection_method


        class _MyTest(TransactionTestCase):
            def setUp(self):
                super().setUp()
                self._connection = connections["default"]
                self._original_cursor = self._connection.cursor

                def my_wrapped_cursor(*args, **kwargs):
                    return self._original_cursor(*args, **kwargs)

                self._wrapped = safe_wrap_connection_method(
                    self._connection, "cursor", my_wrapped_cursor,
                )

            def tearDown(self):
                if self._wrapped:
                    self._connection.cursor = self._original_cursor
                super().tearDown()

    Args:
        connection: A Django ``BaseDatabaseWrapper`` (``django.db.connections[alias]``).
        method_name: The attribute to replace on ``connection``.
        wrapper: The callable to install there.

    Returns:
        ``True`` if ``wrapper`` was installed; ``False`` if Django's ``_DatabaseFailure``
        was in place, and the method is left untouched.

    Raises:
        TypeError: If ``wrapper`` is not callable.
        AttributeError: If ``connection`` has no ``method_name`` attribute.

    """
    _require_callable_wrapper(wrapper)
    current = read_attr(connection, method_name)
    if isinstance(current, _DatabaseFailure):
        return False
    setattr(connection, method_name, wrapper)
    return True
