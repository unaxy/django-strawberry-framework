"""Debug-toolbar middleware exposing panels for Strawberry Django GraphQL views.

``DebugToolbarMiddleware`` subclasses the stock
``debug_toolbar.middleware.DebugToolbarMiddleware`` and contributes exactly the
two GraphQL-shaped overrides its strawberry-graphql-django counterpart ships.
This module and its ``django_strawberry_framework/debug_toolbar.html`` template
are adapted from strawberry-graphql-django's
``strawberry_django/middlewares/debug_toolbar.py`` and
``templates/strawberry_django/debug_toolbar.html`` (MIT,
``LICENSE.strawberry-django``), themselves based on
https://github.com/flavors/django-graphiql-debug-toolbar (MIT,
``LICENSE.django-graphiql-debug-toolbar``). The overrides:
``process_view`` tags requests whose resolved view is a Strawberry Django view
(``strawberry.django.views.BaseView``), and ``_postprocess`` appends the
GraphiQL bridge template to the IDE's HTML page and injects the ``debugToolbar``
panel payload into tagged JSON operation responses (introspection queries
skipped, spec-042 Decision 8). Everything else - panels, request tracking,
history storage, handle rendering, show-toolbar gating - stays the stock
toolbar's own (spec-042 Decision 6).

``django-debug-toolbar`` is a SOFT dependency (the package's third, after
djangorestframework and channels). Importing THIS leaf module is the opt-in
boundary - Django's ``MIDDLEWARE`` dotted path reaches it via ``import_string``
at server startup - so its ``utils/imports.py::require_optional_module`` guard runs at
module import time
(the ``rest_framework/`` shape, spec-042 Decision 5) and a toolbar-less machine
gets one actionable install-hint ``ImportError`` at the first moment the
integration is reached for, while ``import django_strawberry_framework`` and
``import django_strawberry_framework.middleware`` both stay clean.

Wiring (the toolbar's own three standard pieces, one package-specific swap):
list ``"debug_toolbar"`` in ``INSTALLED_APPS``, list this class's dotted path
near the front of ``MIDDLEWARE``, after any response-encoding middleware such as
``GZipMiddleware`` (an encoded response gets no package addition), REPLACING the
stock ``debug_toolbar.middleware.DebugToolbarMiddleware`` entry (it subclasses it;
listing both runs the toolbar twice), and add ``debug_toolbar_urls()`` to the
URLconf - omitting the URLconf step fails every toolbar-processed request with
``NoReverseMatch``, not a quiet panel-click 404. Omitting ``"debug_toolbar"``
from ``INSTALLED_APPS`` raises ``ImproperlyConfigured`` at leaf import (a second
wiring gate, spec-042 Error shapes): the ``debug_toolbar.middleware`` import
below defines a Django model, and an unregistered app would otherwise surface
Django's cryptic ``HistoryEntry`` app-label ``RuntimeError`` instead.

Each robustness divergence from the upstream borrow is documented on the method
that carries it (``process_view``, ``_get_payload``, ``_postprocess``); the
GraphiQL bridge template's DOM guards are listed in spec-042 ``## Borrowing posture``.
"""

from __future__ import annotations

import json
from http import HTTPStatus
from typing import TYPE_CHECKING

from django.apps import apps
from django.core.exceptions import ImproperlyConfigured
from django.core.serializers.json import DjangoJSONEncoder
from django.template.loader import render_to_string
from django.utils.encoding import force_str
from strawberry.django.views import BaseView
from typing_extensions import override

from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    call_method,
    is_class,
    is_dict,
)
from django_strawberry_framework.utils.imports import DEBUG_TOOLBAR_FLOOR, require_optional_module

if TYPE_CHECKING:
    from collections.abc import Callable

    from debug_toolbar.panels import Panel
    from debug_toolbar.toolbar import DebugToolbar
    from django.http.request import HttpRequest
    from django.http.response import HttpResponse

#: ``json.loads``: typeshed types the decoded document ``Any``; it is whatever JSON
#: the body held.
_load_json: Callable[..., object] = json.loads

# The single django-debug-toolbar install-hint string (spec-042 Decision 5).
# Every toolbar-absent raise routes through the import guard below so the
# hint lives in exactly one source location. The hint interpolates the floor
# constant ``utils/imports.py::DEBUG_TOOLBAR_FLOOR``.
_DEBUG_TOOLBAR_INSTALL_HINT: str = (
    "DebugToolbarMiddleware requires django-debug-toolbar, which is not installed. Install it "
    f"with `pip install 'django-debug-toolbar>={DEBUG_TOOLBAR_FLOOR}'` (the package's verified "
    "debug-toolbar floor)."
)

# The single "debug_toolbar app not in INSTALLED_APPS" hint (spec-042 Error
# shapes). django-debug-toolbar's ``middleware`` import chain defines a Django
# model (``debug_toolbar.models.HistoryEntry`` via ``debug_toolbar.store``), so
# importing this leaf without ``"debug_toolbar"`` in ``INSTALLED_APPS`` would
# otherwise fail with Django's cryptic model-registration ``RuntimeError``
# (naming ``HistoryEntry``, never the missing app). The ``apps.is_installed``
# gate below turns that into one actionable ``ImproperlyConfigured``.
_DEBUG_TOOLBAR_APP_HINT: str = (
    'DebugToolbarMiddleware requires "debug_toolbar" in INSTALLED_APPS. Add "debug_toolbar" to '
    "INSTALLED_APPS before using "
    '"django_strawberry_framework.middleware.debug_toolbar.DebugToolbarMiddleware".'
)


# Import the top-level ``debug_toolbar`` package or raise the install-hint ``ImportError``
# chaining the original; later toolbar submodule imports propagate their own errors.
_debug_toolbar = require_optional_module("debug_toolbar", install_hint=_DEBUG_TOOLBAR_INSTALL_HINT)
del _debug_toolbar  # only the raise is wanted; the module stays out of this namespace

# Second wiring gate (spec-042 Error shapes): the top-level package imports, but
# the ``debug_toolbar.middleware`` import below reaches
# ``debug_toolbar.models.HistoryEntry`` - defining a Django model requires
# ``"debug_toolbar"`` in ``INSTALLED_APPS``, else Django raises a cryptic
# ``HistoryEntry`` app-label ``RuntimeError`` that never names the missing app.
# The app registry is ready by the time Django's ``MIDDLEWARE`` resolution
# imports this leaf, so pre-check it and raise the one actionable
# ``ImproperlyConfigured`` (an ``INSTALLED_APPS`` omission is a settings error;
# ``ImproperlyConfigured`` is Django's idiom for it).
if not apps.is_installed("debug_toolbar"):
    raise ImproperlyConfigured(_DEBUG_TOOLBAR_APP_HINT)

# The toolbar imports need the optional dependency, so the guard above must run
# first and they stay beneath it (spec-042 Decision 5); ``E402`` is the
# deliberate price of the import-time-guard shape.
from debug_toolbar.middleware import (  # noqa: E402 - imports stay beneath the INSTALLED_APPS guard
    DebugToolbarMiddleware as _DebugToolbarMiddleware,
)

# The content-type sniff set for the HTML injection path (upstream verbatim).
_HTML_TYPES = {"text/html", "application/xhtml+xml"}

# The request attribute ``process_view`` stamps and ``_postprocess`` reads: whether the
# resolved view is a Strawberry Django view (the GraphiQL page the bridge script joins).
_IS_GRAPHIQL = "_is_graphiql"


def _is_graphiql_request(request: HttpRequest) -> bool:
    """Return whether ``process_view`` stamped ``request`` as resolved to a Strawberry view."""
    stamped: object = getattr(request, _IS_GRAPHIQL, False)
    return stamped is True


def _panel_title(panel: Panel) -> object:
    """Return a panel's full-screen ``title`` (a string, or a callable producing one)."""
    # basedpyright: debug-toolbar leaves ``Panel.title`` unannotated and its base body only
    # raises ``NotImplementedError``, so the checker reads the property as Unknown
    return panel.title  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]


def _get_payload(
    request: HttpRequest,
    response: HttpResponse,
    toolbar: DebugToolbar,
) -> dict[object, object] | None:
    """Build the ``debugToolbar`` payload for a JSON operation response, or ``None``.

    ``None`` when the toolbar assigned no ``request_id`` (nothing to reference),
    when the response bytes cannot be decoded with their declared charset, when
    the decoded text is not valid JSON, or when the decoded body is not a JSON
    object. Those response-shape guards leave an unusual declared-JSON response
    untouched instead of turning a development diagnostic into a 500. Otherwise
    the decoded body gains a top-level ``debugToolbar`` object carrying the
    toolbar ``requestId`` plus, per enabled panel, its ``title`` (only when
    ``panel.has_content`` - ``None`` tells the frontend not to touch that panel's
    content area) and ``nav_subtitle``, each called when callable.
    ``TemplatesPanel`` is skipped (upstream's deliberate exclusion: its nav
    content churns per request and floods the payload).
    """
    del request  # upstream-verbatim signature (spec-042 Decision 6)
    if not toolbar.request_id:
        return None

    try:
        content = force_str(response.content, encoding=response.charset)
        payload = _load_json(content)
    except (json.JSONDecodeError, LookupError, UnicodeError):
        return None
    if not is_dict(payload):
        return None
    document = payload

    panels: dict[str, dict[str, object]] = {}
    document["debugToolbar"] = {"panels": panels, "requestId": toolbar.request_id}

    for panel in reversed(toolbar.enabled_panels):
        if panel.panel_id == "TemplatesPanel":
            continue

        title = _panel_title(panel) if panel.has_content else None

        subtitle = panel.nav_subtitle
        panels[panel.panel_id] = {
            "title": title() if callable(title) else title,
            "subtitle": subtitle() if callable(subtitle) else subtitle,
        }

    return document


class DebugToolbarMiddleware(_DebugToolbarMiddleware):
    """The stock debug-toolbar middleware taught to see Strawberry ``/graphql/`` traffic.

    Referenced by dotted settings path
    (``django_strawberry_framework.middleware.debug_toolbar.DebugToolbarMiddleware``)
    in ``MIDDLEWARE``, REPLACING the stock toolbar entry. The class name matches
    both upstream and the stock toolbar deliberately - a Django middleware's
    public identity is its dotted path, and the class name is the ecosystem
    convention (spec-042 Decision 3). Injection is view-scoped, not IDE-scoped:
    while the toolbar is enabled, a Strawberry Django view's JSON object response
    gets the ``debugToolbar`` key outside the exclusions ``_postprocess`` lists, whether
    the request came from GraphiQL or a programmatic client; the bridge
    template strips the key only inside the GraphiQL page.
    """

    def process_view(
        self,
        request: HttpRequest,
        view_func: object,
        # upstream's signature (spec-042 Decision 6) with the unread rest underscored; Django
        # passes the view's args and kwargs positionally, so both land in ``*_args``
        *_args: object,
        **_kwargs: object,
    ) -> None:
        """Tag the request when its resolved view is a Strawberry Django view.

        ``view_class`` is the attribute Django's ``View.as_view()`` sets on the
        returned callable (and ``functools.wraps``-copying decorators such as
        ``ensure_csrf_cookie`` preserve). The attribute is read statically and the
        class test asks the real type (``utils/_narrowing.py::is_class``), the module's first
        deliberate divergence from upstream (spec-042 Decision 7): this
        middleware runs for ALL global traffic, and a non-class ``view_class``
        attached by an unrelated decorator answers ``False`` where a bare
        ``issubclass`` would raise ``TypeError`` and 500 the request. No
        ``super()`` chain: the stock toolbar middleware defines no
        ``process_view`` hook to preserve.
        """
        view = introspection.mro_attr(view_func, "view_class", None)
        setattr(request, _IS_GRAPHIQL, is_class(view) and issubclass(view, BaseView))

    @override
    def _postprocess(
        self,
        request: HttpRequest,
        response: HttpResponse,
        toolbar: DebugToolbar,
    ) -> HttpResponse:
        """Run the stock postprocess, then arm the two GraphQL response shapes.

        Overrides (and chains FIRST to) the stock toolbar's private
        ``_postprocess`` - the knowingly borrowed coupling upstream carries too
        (spec-042 Risks). The stock method generates per-panel stats/timing,
        renders and stores the toolbar for every processed response (the
        mechanism the panel-content routes ride), adds headers, and inserts the
        handle into processable HTML. The package leaves streaming and encoded
        responses as returned by the stock method. It appends the bridge to
        tagged 200 HTML responses and adds a payload to tagged
        ``application/json`` object responses with a toolbar request ID.
        The request envelope name ``IntrospectionQuery`` skips the addition, and
        a body nested deeper than this thread can decode or re-encode keeps the
        bytes the view wrote. After either package body write, an existing
        ``Content-Length`` is refreshed.
        """
        response = super()._postprocess(request, response, toolbar)

        if response.streaming:
            return response

        # The stock postprocess refuses encoded bodies because its HTML handle
        # insertion operates on decoded response bytes. Keep the GraphQL
        # additions behind the same guard; appending the bridge script to a
        # gzip (or otherwise encoded) body would corrupt the response.
        if response.get("Content-Encoding", ""):
            return response

        content_type = response.get("Content-Type", "").split(";")[0]
        is_html = content_type in _HTML_TYPES
        is_graphiql = _is_graphiql_request(request)

        if not is_graphiql:
            return response

        if is_html and response.status_code == HTTPStatus.OK:
            template = render_to_string("django_strawberry_framework/debug_toolbar.html")
            response.write(template)
        elif content_type == "application/json":
            try:
                operation_name = call_method(_load_json(request.body), "get", "operationName")
            except Exception:  # noqa: BLE001 - upstream verbatim: any unreadable body degrades to "inject"
                operation_name = None

            # Do not return the payload for introspection queries, otherwise IDEs
            # such as apollo sandbox that query the introspection all the time will
            # remove older results from the history (spec-042 Decision 8).
            if operation_name == "IntrospectionQuery":
                return response
            # A body nested deeper than this thread's stack decodes or re-encodes stays as the
            # view wrote it: the view may have encoded it on a thread with a deeper stack.
            try:
                payload = _get_payload(request, response, toolbar)
                if payload is None:
                    return response
                content = json.dumps(payload, cls=DjangoJSONEncoder)
            except RecursionError:
                return response
            response.content = content
        else:
            return response

        if "Content-Length" in response:
            response["Content-Length"] = len(response.content)

        return response
