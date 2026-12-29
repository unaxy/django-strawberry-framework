"""Debug-toolbar middleware exposing panels for Strawberry Django GraphQL views.

``DebugToolbarMiddleware`` subclasses the stock
``debug_toolbar.middleware.DebugToolbarMiddleware`` and adds to two responses: the
GraphiQL page gets a script that updates the toolbar's panels, and an operation's JSON
gets the data that script reads. Everything else is the stock toolbar's own
(spec-042 Decision 6).

This module and its ``django_strawberry_framework/debug_toolbar.html`` template
are adapted from strawberry-graphql-django's
``strawberry_django/middlewares/debug_toolbar.py`` and
``templates/strawberry_django/debug_toolbar.html`` (MIT,
``LICENSE.strawberry-django``), themselves based on
https://github.com/flavors/django-graphiql-debug-toolbar (MIT,
``LICENSE.django-graphiql-debug-toolbar``).
Each robustness divergence from the upstream borrow is noted in the function that
makes it; the template's are listed in spec-042 ``## Borrowing posture``.

Wiring takes three steps: ``"debug_toolbar"`` in ``INSTALLED_APPS``; this class in
``MIDDLEWARE`` in place of the stock one, after any response-encoding middleware; and
``debug_toolbar_urls()`` in the URLconf, without which the GraphiQL page raises
``NoReverseMatch``. docs/README.md shows them together.

Importing this module is the opt-in, so a missing dependency or app is reported here, at
import; the package and its ``middleware`` parent import without either (spec-042
Decision 5).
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

from django_strawberry_framework.utils._narrowing import (
    call_method,
    is_class,
    is_dict,
    read_attr,
)
from django_strawberry_framework.utils.imports import DEBUG_TOOLBAR_FLOOR, require_optional_module

if TYPE_CHECKING:
    from collections.abc import Callable

    from debug_toolbar.toolbar import DebugToolbar
    from django.http.request import HttpRequest
    from django.http.response import HttpResponse

#: ``json.loads``: typeshed types the decoded document ``Any``; it is whatever JSON
#: the body held.
_load_json: Callable[..., object] = json.loads

_DEBUG_TOOLBAR_INSTALL_HINT: str = (
    "DebugToolbarMiddleware requires django-debug-toolbar, which is not installed. Install it "
    f"with `pip install 'django-debug-toolbar>={DEBUG_TOOLBAR_FLOOR}'` (the package's verified "
    "debug-toolbar floor)."
)

_DEBUG_TOOLBAR_APP_HINT: str = (
    'DebugToolbarMiddleware requires "debug_toolbar" in INSTALLED_APPS. Add "debug_toolbar" to '
    "INSTALLED_APPS before using "
    '"django_strawberry_framework.middleware.debug_toolbar.DebugToolbarMiddleware".'
)

# Only the top-level package: a broken submodule raises its own error at the import below.
_debug_toolbar = require_optional_module("debug_toolbar", install_hint=_DEBUG_TOOLBAR_INSTALL_HINT)
del _debug_toolbar  # only the raise is wanted; the module stays out of this namespace

# The import below defines a model, and without the app Django refuses it with a
# ``RuntimeError`` about the model's ``app_label``. Name the setting to change instead
# (spec-042 Error shapes). The app registry is ready when Django loads ``MIDDLEWARE``.
if not apps.is_installed("debug_toolbar"):
    raise ImproperlyConfigured(_DEBUG_TOOLBAR_APP_HINT)

from debug_toolbar.middleware import (  # noqa: E402 - imports stay beneath the INSTALLED_APPS guard
    DebugToolbarMiddleware as _DebugToolbarMiddleware,
)

# The content-type sniff set for the HTML injection path (upstream verbatim).
_HTML_TYPES = {"text/html", "application/xhtml+xml"}

# The request attribute ``process_view`` sets and ``_postprocess`` reads: whether the view is
# a Strawberry Django view. The name is upstream's; it says nothing about GraphiQL.
_IS_GRAPHIQL = "_is_graphiql"


def _get_payload(
    request: HttpRequest,
    response: HttpResponse,
    toolbar: DebugToolbar,
) -> dict[object, object] | None:
    """Return the response's JSON object with a ``debugToolbar`` member added, or ``None``.

    ``None`` when the toolbar has no ``request_id``, and when the body is not text in its
    declared charset, not JSON this interpreter decodes, or not an object. Upstream has no
    guard for the body and answers those with a 500 (spec-042 Decision 6). A body nested too
    deep to decode raises ``RecursionError``, which the caller handles.

    A panel without content gets the title ``None``, which tells the page's script to leave
    its content area alone. ``TemplatesPanel`` is left out, as upstream does without giving
    a reason.
    """
    del request  # upstream-verbatim signature (spec-042 Decision 6)
    if not toolbar.request_id:
        return None

    try:
        content = force_str(response.content, encoding=response.charset)
        payload = _load_json(content)
    except (LookupError, ValueError):  # ValueError covers JSON, Unicode and digit-limit refusals
        return None
    if not is_dict(payload):
        return None

    panels: dict[str, dict[str, object]] = {}
    payload["debugToolbar"] = {"panels": panels, "requestId": toolbar.request_id}

    for panel in reversed(toolbar.enabled_panels):
        if panel.panel_id == "TemplatesPanel":
            continue

        title = read_attr(panel, "title") if panel.has_content else None

        subtitle = panel.nav_subtitle
        panels[panel.panel_id] = {
            "title": title() if callable(title) else title,
            "subtitle": subtitle() if callable(subtitle) else subtitle,
        }

    return payload


class DebugToolbarMiddleware(_DebugToolbarMiddleware):
    """The stock debug-toolbar middleware, extended to GraphQL operations.

    ``MIDDLEWARE`` lists it in place of the stock class, whose name it keeps (spec-042
    Decision 3). While the toolbar is shown, the ``debugToolbar`` key goes to every client of
    a Strawberry Django view, not to GraphiQL alone; only the GraphiQL page's script removes it.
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
        """Record on the request whether its view is a Strawberry Django view.

        ``View.as_view()`` sets ``view_class`` on the callable it returns; a decorator using
        ``functools.wraps`` copies it, and a wrapper object can forward it. This runs for
        every view of the site, so a ``view_class`` that is no class must not raise, as it
        can upstream (spec-042 Decision 7). The stock middleware has no ``process_view`` to call.
        """
        view = read_attr(view_func, "view_class", None)
        setattr(request, _IS_GRAPHIQL, is_class(view) and issubclass(view, BaseView))

    @override
    def _postprocess(
        self,
        request: HttpRequest,
        response: HttpResponse,
        toolbar: DebugToolbar,
    ) -> HttpResponse:
        """Run the stock postprocess, then add to a Strawberry Django view's response.

        A 200 HTML page gets the script. An ``application/json`` object gets the payload,
        unless the request names the operation ``IntrospectionQuery`` or the body nests too
        deep to rewrite. A streamed or encoded response, or any other, stays as the stock
        method returned it.

        The stock method runs first: it computes what the panel titles and subtitles read, and
        stores the data each panel is rendered from when the page fetches it. It is private to
        the toolbar, and upstream overrides it too (spec-042 Risks).
        """
        response = super()._postprocess(request, response, toolbar)

        if response.streaming or not read_attr(request, _IS_GRAPHIQL, False):
            return response

        # A script appended to a compressed body corrupts it. The stock method has this guard
        # for its own insertion; upstream has none.
        if response.get("Content-Encoding", ""):
            return response

        content_type = response.get("Content-Type", "").split(";")[0]
        if content_type in _HTML_TYPES and response.status_code == HTTPStatus.OK:
            template = render_to_string("django_strawberry_framework/debug_toolbar.html")
            response.write(template)
        elif content_type == "application/json":
            try:
                operation_name = call_method(_load_json(request.body), "get", "operationName")
            except Exception:  # noqa: BLE001 - upstream verbatim: any unreadable body degrades to "inject"
                operation_name = None

            # An IDE asks for the schema under this name. A payload would put that request on
            # the page's panels in place of the last operation (spec-042 Decision 8).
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
