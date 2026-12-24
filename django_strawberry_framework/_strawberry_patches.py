"""Rebind Strawberry's Relay connection-page check, applied at app load.

``ListConnection.resolve_connection`` slices its source synchronously unless the
source is async iterable and an event loop is running. That synchronous branch
serves an empty page (no ``edges``, ``hasNextPage: false``) unless
``strawberry/relay/utils.py::should_resolve_list_connection_edges`` answers
``True``, and that check looks for a selection spelled ``edges`` or ``pageInfo``
on the wire. Under a ``NameConverter`` that respells each page field the query
selects (``page_info`` under ``auto_camel_case=False``), a query that selects the
page gets an empty one from that branch. Before 0.343.3 the same check also answers
``True`` for a fragment spread merely named ``edges``.

:func:`apply` rebinds the ``strawberry.relay.types`` global that branch reads to
:func:`_edges_requested`, which answers through
``optimizer/selections.py::connection_page_requested``:
the two fields matched by the Python names they were declared under, searched at
any depth below the resolved field as upstream's check searches.
``strawberry.relay.utils`` keeps its own binding. The ``DjangoConnection`` offset
page reaches the check through ``connection.py::_consume_fallback``; the keyset
page in ``connection.py::_resolve_keyset_connection`` asks
``connection_page_requested`` itself.

:func:`apply` runs once from
:meth:`django_strawberry_framework.apps.DjangoStrawberryFrameworkConfig.ready`.
It is gated by the ``APPLY_UPSTREAM_PATCHES`` setting (default on):
``DJANGO_STRAWBERRY_FRAMEWORK = {"APPLY_UPSTREAM_PATCHES": False}`` or
``{"APPLY_UPSTREAM_PATCHES": {"strawberry": False}}`` leaves upstream's check in
place, and a page the synchronous branch serves under such a converter is empty
again, whichever executor runs it.
A ``ListConnection.resolve_connection`` that no longer reads the global by name
fails :func:`apply` loudly, since the rebind would then change nothing.

Strawberry's pull request 4865 proposes the fix upstream: it gives the check the
names the schema publishes the two fields under (``field_names=``), an argument
:func:`_edges_requested` accepts. Retire the rebind once the supported floor holds a
release that decides by those names and ignores fragment-spread names. 0.334.4 is the
last release for Python 3.10, so the rebind stays while the package supports 3.10.
"""

from types import FunctionType
from typing import TYPE_CHECKING

from strawberry.relay import types as _relay_types

from .conf import upstream_patches_enabled
from .optimizer.extension import _raw_resolve_info
from .optimizer.selections import connection_page_requested
from .utils._narrowing import class_namespace, read_attr

if TYPE_CHECKING:
    from strawberry import Info

_EDGES_CHECK = "should_resolve_list_connection_edges"


def _edges_requested(info: "Info[object, object]", *_args: object, **_options: object) -> bool:
    """Answer upstream's check through ``connection_page_requested``, whatever else is passed.

    The answer reads the declared Python names, so wire names a release passes beside
    ``info`` change nothing, and an argument this refused would fail every offset page.
    """
    return connection_page_requested(_raw_resolve_info(info))


def apply() -> None:
    """Rebind the connection-page check, unless ``APPLY_UPSTREAM_PATCHES`` opts out.

    Idempotent: a repeated call rebinds the same function, and one after a third
    party restored upstream's check rebinds it again.
    """
    if not upstream_patches_enabled("strawberry"):
        return
    stored = class_namespace(_relay_types.ListConnection).get("resolve_connection")
    resolver = read_attr(stored, "__func__", stored)
    if not isinstance(resolver, FunctionType) or _EDGES_CHECK not in resolver.__code__.co_names:
        raise RuntimeError(
            "Cannot apply django-strawberry-framework's Strawberry patch: "
            "ListConnection.resolve_connection no longer calls "
            f"strawberry.relay.types.{_EDGES_CHECK}. "
            "Disable this patch with DJANGO_STRAWBERRY_FRAMEWORK = "
            '{"APPLY_UPSTREAM_PATCHES": {"strawberry": False}} '
            "or use a supported Strawberry version.",
        )
    setattr(_relay_types, _EDGES_CHECK, _edges_requested)
