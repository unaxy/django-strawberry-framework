"""The package's raw-request-body boundary, expressed as a ``MIDDLEWARE`` entry.

``views.py`` owns the boundary: the body cap (spec-046 Decision 7) and the header-only
encoding check (Decision 9). This module owns where in the request lifecycle it runs, for a
project that lists it (Decision 18)::

    MIDDLEWARE = [
        ...,
        "django_strawberry_framework.middleware.request_body"
        ".GraphQLRequestBodyBoundaryMiddleware",
        "django.middleware.csrf.CsrfViewMiddleware",
        ...,
    ]

Django's CSRF check reads ``request.POST``, which parses a multipart form, so the boundary has
to run first. Without this entry the view sees to that itself: its callback is exempt from the
CSRF middleware, and after the boundary the view makes the check with Django's stock class. A
project whose ``MIDDLEWARE`` names a ``CsrfViewMiddleware`` subclass lists this entry so that
its own class makes the check.

For a request that passes the boundary here, the exemption is withdrawn
until a package callback takes the request
(``_boundary_ordering.py::_CsrfOrderingExemption``). A callback this middleware does not
recognize (:func:`_package_view_instance`) is served as it is without this middleware.

For one it recognizes, the view's ``setup`` runs here: off the event loop, before any later
``process_view`` and before the callback's decorators, and Django passes what it raises to no
``process_exception`` hook. A callback that then dispatches another mount, or its own with
other URL arguments, sets up a second view, which applies its own limit.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import TYPE_CHECKING

from cross_web import HTTPException
from django.http import HttpResponse
from django.middleware.csrf import CsrfViewMiddleware
from django.utils.deprecation import MiddlewareMixin
from django.utils.module_loading import import_string
from django.views import View
from typing_extensions import override

from django_strawberry_framework._boundary_ordering import (
    _BOUNDARY_MARKER,
    _boundary_middleware_request,
    boundary_enforced,
    stamp_prepared_view,
)
from django_strawberry_framework.conf import django_setting
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.utils._narrowing import (
    call_method,
    is_class,
    is_dict,
    is_str,
    list_of,
    read_attr,
    require,
    require_instance,
)
from django_strawberry_framework.utils.typing import object_result

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Generator

    from django.http import HttpRequest, HttpResponseBase
    from typing_extensions import TypeIs

__all__ = ("GraphQLRequestBodyBoundaryMiddleware",)

#: Django's ``import_string``: django-stubs types its result ``Any``; a ``MIDDLEWARE``
#: entry names a class or a function middleware.
_import_entry: Callable[[str], object] = import_string


#: The ``ConfigurationError`` text for a CSRF entry listed before the first boundary entry.
_MISORDERED_MIDDLEWARE_MESSAGE = (
    "GraphQLRequestBodyBoundaryMiddleware must appear BEFORE Django's CsrfViewMiddleware in "
    "MIDDLEWARE: an earlier CSRF entry finds the GraphQL view still exempt and skips it, and "
    "so never checks the endpoint."
)


@contextmanager
def _request_scope(request: HttpRequest) -> Generator[None, None, None]:
    """Publish the request until downstream exits, then restore any enclosing request."""
    token = _boundary_middleware_request.set(request)
    try:
        yield
    finally:
        _boundary_middleware_request.reset(token)


class GraphQLRequestBodyBoundaryMiddleware(MiddlewareMixin):
    """Run the package views' request-body boundary from the middleware chain.

    Install it immediately before the project's ``CsrfViewMiddleware`` entry. The module
    docstring says why, and what changes on a mount.

    A request for any other view passes through untouched. Under ASGI it still pays for the
    worker hop Django gives every synchronous ``process_view``.
    """

    def __init__(
        self,
        get_response: Callable[[HttpRequest], HttpResponseBase | Awaitable[HttpResponseBase]],
    ) -> None:
        """Bind the downstream chain; refuse a CSRF entry listed before the first boundary entry."""
        super().__init__(get_response)
        # Chain-build time, so a misordered deployment fails at startup. Entries
        # resolve to classes so a subclass of either middleware counts; a function
        # middleware is skipped. The first boundary entry decides, against any CSRF entry
        # before it; a chain with no CSRF middleware passes (the view's own CSRF check
        # protects it).
        csrf_listed = False
        for path in list_of(django_setting("MIDDLEWARE")):
            entry = _import_entry(require(path, is_str))
            if not is_class(entry):
                continue
            if issubclass(entry, GraphQLRequestBodyBoundaryMiddleware):
                if csrf_listed:
                    raise ConfigurationError(_MISORDERED_MIDDLEWARE_MESSAGE)
                break
            csrf_listed = csrf_listed or issubclass(entry, CsrfViewMiddleware)

    @override
    def __call__(self, request: HttpRequest) -> HttpResponseBase | Awaitable[HttpResponseBase]:
        """Publish the request around the downstream call; in async mode ``__acall__`` does.

        The request, not an "installed" flag: ``_boundary_ordering.py::_CsrfOrderingExemption``
        is withdrawn only for a request that passed the boundary, and reads that off the request.
        """
        if self.async_mode:
            return self.__acall__(request)
        with _request_scope(request):
            return super().__call__(request)

    @override
    async def __acall__(self, request: HttpRequest) -> HttpResponseBase:
        """Enter the request scope when awaited and keep it through the downstream await."""
        with _request_scope(request):
            return await super().__acall__(request)

    def process_view(
        self,
        request: HttpRequest,
        view_func: object,
        view_args: tuple[object, ...],
        view_kwargs: dict[str, object],
    ) -> HttpResponseBase | None:
        """Run a package view's body boundary here, before any later ``process_view``.

        ``setup`` runs before the boundary because a consumer subclass may set what the boundary
        reads there, such as ``max_request_body_bytes``. When this mount's callback first
        runs with the same URL arguments, it dispatches this instance without measuring the
        body again. A refusal becomes the ``text/plain`` response upstream's ``dispatch``
        builds for the same ``HTTPException``.

        The boundary is invoked by name
        (``views.py::_RequestBodyBoundaryMixin._enforce_request_boundary``) because this module
        does not import ``views.py``.

        A request an earlier entry has stamped is left alone, and so is one whose callback
        :func:`_package_view_instance` declines.
        """
        if boundary_enforced(request):
            return None
        recognized = _package_view_instance(view_func)
        if recognized is None:
            return None
        mount, view = recognized
        view.setup(request, *view_args, **view_kwargs)
        try:
            _ = call_method(view, "_enforce_request_boundary", request)
        except HTTPException as exc:
            return HttpResponse(
                content=exc.reason,
                status=exc.status_code,
                content_type="text/plain",
            )
        stamp_prepared_view(request, view, mount, view_args, view_kwargs)
        return None


def _is_initkwargs(value: object) -> TypeIs[dict[str, object]]:
    """Whether ``value`` is a ``dict`` of keyword arguments: every key a ``str``."""
    return is_dict(value) and all(is_str(key) for key in value)


def _package_view_instance(view_func: object) -> tuple[object, View] | None:
    """Return this callback's mount token and the view instance whose boundary it would run.

    ``None`` means "not a callback this middleware can run a boundary for".

    A package callback carries the marker ``views.py::_boundary_view`` stamps, a
    ``view_class`` that is a class and a ``view_initkwargs`` mapping - Django's own
    ``as_view`` bookkeeping, and what makes the built instance carry the mount's
    own ``max_request_body_bytes``. They are read as Django reads ``csrf_exempt`` off
    the callback, so a wrapper object that forwards attributes is recognized as the
    mount it wraps. There is deliberately no ``or {}`` default: an absent attribute
    means "not ours", never "ours, with nothing configured". Forging the marker is
    outside the threat model.

    A ``TypeError`` from the construction is a decline too. A function view
    decorated with ``functools.wraps(DjangoGraphQLView.as_view())`` copies the
    marker and an empty ``view_initkwargs`` while building its own view with a
    schema per request; that class cannot be built from the copied kwargs, and
    the view it builds supplies the ordering itself.
    """
    mount = read_attr(view_func, _BOUNDARY_MARKER, None)
    if mount is None:
        return None
    view_class = read_attr(view_func, "view_class", None)
    initkwargs = read_attr(view_func, "view_initkwargs", None)
    if not is_class(view_class) or not _is_initkwargs(initkwargs):
        return None
    try:
        return mount, require_instance(object_result(view_class, **initkwargs), View)
    except TypeError:
        return None
