"""Live HTTP tests for ``DebugToolbarMiddleware`` across GraphQL, panel, and pass-through routes.

Fakeshop's shipped settings wire the debug-toolbar (the
``debug_toolbar`` app, the package middleware near the front of ``MIDDLEWARE``,
``INTERNAL_IPS``, and ``debug_toolbar_urls()`` in ``config.urls``), so the
toolbar's ``/graphql/`` integration is reachable through the example's REAL
request path - exactly what ``test_query/README.md``'s live-first coverage rule
sends here. These tests drive fakeshop's real ``/graphql/`` URL through
``django.test.Client``: the GraphiQL HTML render (through the real
``ensure_csrf_cookie`` decorator) and real SQL-emitting operations (through the
real optimizer), asserting the two injections the middleware contributes.

pytest-django forces ``DEBUG=False``, and under it both ``debug_toolbar``'s
``show_toolbar`` gate AND ``debug_toolbar_urls()`` short-circuit - so the
toolbar-present group runs under ``override_settings(DEBUG=True)`` with an
always-true ``SHOW_TOOLBAR_CALLBACK``, ``RedirectsPanel`` taken out of
``DISABLE_PANELS`` (the live ``has_content``-false surface), and ``config.urls``
reloaded INSIDE the override so its DEBUG-gated ``djdt`` routes populate.
The fixture leaves everything else as fakeshop ships it.

Holder mounts beside the real ``/graphql/`` serve what it does not: a JSON view
that is no GraphQL view, a GraphQL view behind a wrapper object, a batched JSON-array
response, and a consumer view whose encoder answers a non-JSON, undecodable, or too deeply
nested declared-JSON body.

What these tests do not reach is tested in ``tests/middleware/test_debug_toolbar.py``,
whose module docstring lists it.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Callable, Generator, Iterator
from functools import wraps
from typing import TYPE_CHECKING, Protocol, runtime_checkable

import pytest
from apps.products.services import seed_data
from config import schema as config_schema
from debug_toolbar import middleware as dt_middleware
from debug_toolbar.toolbar import DebugToolbar
from django.core.serializers.json import DjangoJSONEncoder
from django.http import HttpRequest, HttpResponse
from django.http.response import HttpResponseBase
from django.test import Client, override_settings
from django.urls import include, path, reverse
from graphql_client import (
    JSONObject,
    json_at,
    json_object,
    middleware,
    response_json,
    schema_view,
)
from typing_extensions import override

from django_strawberry_framework import DjangoSchema, strawberry_config
from django_strawberry_framework.testing import TestClient
from django_strawberry_framework.utils._narrowing import read_attr, require_instance
from django_strawberry_framework.views import DjangoGraphQLView

if TYPE_CHECKING:
    from django.test.client import _MonkeyPatchedWSGIResponse


# A distinctive substring of the package's appended bridge asset: present only
# when the middleware's HTML branch fired, never in stock toolbar markup.
_TEMPLATE_MARKER = "Response.prototype.json"

# ``render_panel``'s miss fallback (debug-toolbar 7.0.0): a 200 JSON response
# with NON-empty content, so the round-trip test pins its ABSENCE, not just shape.
_PANEL_FALLBACK = "isn't available anymore"

# A NAMED operation: a non-null ``operationName`` in the JSON envelope requires a
# named operation document (an anonymous ``{ ... }`` document plus a non-null
# ``operationName`` fails GraphQL validation before proving anything).
_TOOLBAR_ITEMS_QUERY = """
query ToolbarItems {
  allItems(first: 1) {
    edges { node { name category { name } } }
  }
}
"""

_INTROSPECTION_QUERY = "query IntrospectionQuery { __schema { queryType { name } } }"


def _post_graphql(
    client: Client,
    query: str,
    operation_name: str | None = None,
) -> _MonkeyPatchedWSGIResponse:
    """POST a GraphQL JSON envelope to fakeshop's real ``/graphql/`` URL via ``TestClient``.

    Routes through the package client so the toolbar sees the same request path;
    ``assert_no_errors`` is off (introspection / degraded-body tests inspect the
    response themselves) and the raw ``HttpResponse`` is returned for the
    content-type / header / injected-payload assertions.
    """
    res = TestClient(client=client).query(
        query,
        operation_name=operation_name,
        assert_no_errors=False,
    )
    return res.response


def _content_type(response: HttpResponseBase) -> str:
    """The response media type without parameters - the middleware's own sniff.

    Mirrors the production first-segment split
    (``DebugToolbarMiddleware._postprocess``) so the tests key on the media
    type the branch actually inspects, not the raw header.
    """
    return response["Content-Type"].split(";")[0]


def _show_toolbar_always(_request: HttpRequest) -> bool:
    """The always-true show-toolbar callback: independent of REMOTE_ADDR / INTERNAL_IPS."""
    return True


def _assert_content_length_matches_body(response: _MonkeyPatchedWSGIResponse) -> None:
    """``CommonMiddleware`` sets ``Content-Length`` before the toolbar mutates the body."""
    assert "Content-Length" in response
    assert int(response["Content-Length"]) == len(response.content)


def _assert_injected_panel_payload(payload: JSONObject) -> JSONObject:
    """An injected payload has panels, no Templates, and null for ``has_content``-false titles."""
    toolbar_payload = json_object(payload, "debugToolbar")
    assert toolbar_payload["requestId"]
    panels = json_object(toolbar_payload, "panels")
    assert panels
    assert "TemplatesPanel" not in panels
    assert isinstance(json_at(panels, "SQLPanel", "title"), str)
    assert json_at(panels, "SQLPanel", "subtitle") is not None
    # RedirectsPanel is enabled in ``toolbar_client`` so ``has_content``-false is
    # a real panel, not a stub: the frontend is told not to open a content area.
    assert json_at(panels, "RedirectsPanel", "title") is None
    return toolbar_payload


class _StampGzipContentEncodingMiddleware:
    """Inner middleware that stamps ``Content-Encoding: gzip`` without compressing.

    Listed after the toolbar so the toolbar's response pass sees the header. A
    live-module class is a valid ``MIDDLEWARE`` settings string (``test_query/``
    is on the import path).
    """

    encoding = "gzip"

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponseBase]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        response = self.get_response(request)
        response["Content-Encoding"] = self.encoding
        return response


class _StampBrotliContentEncodingMiddleware(_StampGzipContentEncodingMiddleware):
    """The ``br`` twin: the encoding guard keys on the header's presence, not one value."""

    encoding = "br"


def _unrelated_json_view(_request: HttpRequest) -> HttpResponse:
    """A non-Strawberry JSON view: the leak guard must leave the body untouched."""
    return HttpResponse(b'{"probe": "ok"}', content_type="application/json")


@runtime_checkable
class _ClearableCache(Protocol):
    """The one ``functools.cache`` wrapper method ``_clear_show_toolbar_cache`` calls."""

    def cache_clear(self) -> None: ...


def _clear_show_toolbar_cache() -> None:
    """Clear the toolbar's memoized ``show_toolbar_func_or_path``.

    django-debug-toolbar annotates the function as returning a bare ``Callable``,
    so the static type of its ``@cache`` wrapper is partially Unknown. The
    wrapper is read as ``object`` and checked at run time to carry
    ``cache_clear``, the one member called on it.
    """
    memoized = read_attr(dt_middleware, "show_toolbar_func_or_path")
    require_instance(memoized, _ClearableCache).cache_clear()


@contextlib.contextmanager
def _debug_toolbar_cache_state() -> Generator[None]:
    """Save / clear / restore the toolbar's process-level caches (spec-042 Decision 9 hygiene).

    ``show_toolbar_func_or_path`` is ``@cache``-memoized and ``DebugToolbar``
    caches ``_panel_classes`` / ``_urlpatterns`` on the class - none reset with a
    settings override, and under ``--dist loadscope`` a leaked always-true
    callback would let this file pass while a later same-worker test inherits it.
    Restore puts back the SAVED values (not ``None``), so a neighboring test gets
    back exactly the state it had.
    """
    _clear_show_toolbar_cache()
    saved_panel_classes = DebugToolbar._panel_classes
    saved_urlpatterns = DebugToolbar._urlpatterns
    DebugToolbar._panel_classes = None
    DebugToolbar._urlpatterns = None
    try:
        yield
    finally:
        _clear_show_toolbar_cache()
        DebugToolbar._panel_classes = saved_panel_classes
        DebugToolbar._urlpatterns = saved_urlpatterns


@pytest.fixture
def toolbar_client(project_schema_override: Callable[[], None]) -> Iterator[Client]:
    """Real fakeshop ``/graphql/`` client with the toolbar active under ``DEBUG=True``.

    Fakeshop's shipped settings already carry the ``debug_toolbar`` app, the
    package middleware, ``INTERNAL_IPS`` and ``debug_toolbar_urls()`` - so no
    ``INSTALLED_APPS`` / ``MIDDLEWARE`` / ``ROOT_URLCONF`` override is needed, only
    ``DEBUG=True`` (which pytest-django forces off) and ``DEBUG_TOOLBAR_CONFIG``.
    ``config.urls`` is reloaded INSIDE the override so its
    ``debug_toolbar_urls()`` recomputes the ``djdt``
    routes (empty under ``DEBUG=False``); the always-true callback keeps the
    show-toolbar gate independent of ``REMOTE_ADDR``. The schema-override fixture
    restores ``config.schema`` and ``config.urls`` under ambient ``DEBUG=False``
    after the settings context exits, so the ``djdt`` routes cannot leak.
    """
    with (
        override_settings(
            DEBUG=True,
            DEBUG_TOOLBAR_CONFIG={
                "SHOW_TOOLBAR_CALLBACK": _show_toolbar_always,
                # Default DISABLE_PANELS hides RedirectsPanel; enabling it is the live
                # ``has_content``-false surface (ProfilingPanel stays off).
                "DISABLE_PANELS": {"debug_toolbar.panels.profiling.ProfilingPanel"},
            },
        ),
        _debug_toolbar_cache_state(),
    ):
        project_schema_override()
        yield Client()


@pytest.fixture
def stock_client() -> Client:
    """A client under fakeshop's SHIPPED settings (pytest-django forces ``DEBUG=False``)."""
    return Client()


#: The package view over fakeshop's reloaded ``Query`` with operation batching on.
#:
#: A batched request answers a JSON ARRAY of results, the one ordinary GraphQL
#: response body that is valid JSON and not an object. Built per request, so the
#: schema is composed of the types the reload fixture just registered; ``wraps``
#: carries ``view_class``, which is what tags the request as a GraphQL view.
_batching_graphql_view = schema_view(
    lambda: DjangoSchema(
        query=config_schema.Query,
        config=strawberry_config(batching_config={"max_operations": 2}),
    ),
)


#: A nesting depth no thread's stack decodes: a million levels need far more stack than
#: any thread the test runs on has.
_UNDECODABLE_DEPTH = 1_000_000

#: The fixed declared-JSON bodies ``_MalformedJsonView`` answers with: text that is not
#: JSON, an integer past the interpreter's digit limit, bytes the declared ``utf-8``
#: charset cannot decode, and a JSON object nested deeper than the thread can decode. The
#: re-encode test adds an entry at run time, an object the thread decodes but cannot
#: re-encode.
_MALFORMED_JSON_BODIES = {
    "not-json": b"not json",
    "digit-limit": b'{"data":' + b"1" * 5000 + b"}",
    "undecodable": b"\xff",
    "too-deep": b'{"data":' + b"[" * _UNDECODABLE_DEPTH + b"1" + b"]" * _UNDECODABLE_DEPTH + b"}",
}


def _nested_object_text(depth: int) -> str:
    """A JSON object nested ``depth`` levels deep through one ``"k"`` member per level."""
    return '{"k":' * depth + "1" + "}" * depth


def _encodes(depth: int) -> bool:
    """Whether this thread's stack re-encodes a ``depth``-deep object as the middleware does."""
    value: object = 1
    for _ in range(depth):
        value = {"k": value}
    try:
        json.dumps(value, cls=DjangoJSONEncoder)
    except RecursionError:
        return False
    return True


def _decodes(depth: int) -> bool:
    """Whether this thread's stack decodes a ``depth``-deep object."""
    try:
        json.loads(_nested_object_text(depth))
    except RecursionError:
        return False
    return True


def _encode_ceiling() -> int:
    """The deepest object nesting this thread re-encodes: doubling, then a binary search."""
    high = 1024
    while _encodes(high):
        high *= 2
    low = high // 2
    while low + 1 < high:
        mid = (low + high) // 2
        if _encodes(mid):
            low = mid
        else:
            high = mid
    return low


class _MalformedJsonView(DjangoGraphQLView):
    """A consumer view whose JSON encoder answers a fixed body the middleware cannot rewrite."""

    body = b""

    @override
    def encode_json(self, data: object) -> str | bytes:
        del data
        return self.body


@wraps(_MalformedJsonView.as_view())
def _malformed_json_graphql_view(
    request: HttpRequest,
    shape: str,
    *args: object,
    **kwargs: object,
) -> HttpResponseBase:
    """Serve fakeshop's reloaded schema through ``_MalformedJsonView`` answering ``shape``."""
    view = _MalformedJsonView.as_view(
        schema=config_schema.schema,
        body=_MALFORMED_JSON_BODIES[shape],
    )
    return view(request, *args, **kwargs)


class _ForwardingView:
    """A view wrapper that copies nothing and forwards attribute reads, as ``wrapt`` proxies do."""

    def __init__(self, view: Callable[..., HttpResponseBase]) -> None:
        self._view = view

    def __call__(self, request: HttpRequest) -> HttpResponseBase:
        return self._view(request)

    def __getattr__(self, name: str) -> object:
        return read_attr(self._view, name)


#: The two inner middlewares that stamp a ``Content-Encoding`` value, with the value.
_ENCODING_STAMPS = pytest.mark.parametrize(
    ("encoding_middleware", "encoding"),
    [
        (f"{__name__}.{_StampGzipContentEncodingMiddleware.__qualname__}", "gzip"),
        (f"{__name__}.{_StampBrotliContentEncodingMiddleware.__qualname__}", "br"),
    ],
    ids=["gzip", "br"],
)


def _assert_unencoded_operation_is_injected() -> None:
    """The positive control: without the stamp, the named operation carries the panel payload."""
    control_response = _post_graphql(Client(), _TOOLBAR_ITEMS_QUERY, "ToolbarItems")
    assert control_response.status_code == 200
    _assert_injected_panel_payload(response_json(control_response))


@pytest.mark.django_db
class TestToolbarPresent:
    """The toolbar-present group: real ``/graphql/`` traffic under ``DEBUG=True``."""

    @pytest.mark.parametrize(
        "accept",
        ["text/html", "text/html,application/xhtml+xml", "text/html;q=1.0"],
        ids=["html", "html-xhtml", "html-q"],
    )
    def test_graphiql_page_carries_stock_handle_and_bridge_script(
        self,
        toolbar_client: Client,
        accept: str,
    ) -> None:
        """The GraphiQL HTML page gets BOTH injections."""
        response = toolbar_client.get("/graphql/", HTTP_ACCEPT=accept)
        assert response.status_code == 200
        assert _content_type(response) == "text/html"
        body = response.content.decode()
        # The stock toolbar handle: proves super()._postprocess ran and the
        # stock pipeline is intact.
        assert 'id="djDebug"' in body
        # The package's appended template script: proves the HTML branch fired.
        assert _TEMPLATE_MARKER in body
        _assert_content_length_matches_body(response)

    def test_no_toolbar_baseline_under_shipped_settings(self, stock_client: Client) -> None:
        """Fakeshop's shipped wiring is INERT under ``DEBUG=False`` (production safety).

        The middleware is in fakeshop's shipped ``MIDDLEWARE``, but
        ``debug_toolbar``'s ``show_toolbar`` returns ``False`` when ``DEBUG`` is
        false (pytest-django's forced default) - so a normal ``/graphql/`` request
        emits neither the stock handle nor the package bridge. This pins that the
        opt-in stays off wherever ``DEBUG`` is off, i.e. in production. Behavior,
        not bytes: under ``--dist loadscope`` an earlier toolbar-present test on
        the same worker legitimately leaves the leaf in ``sys.modules`` while this
        response is perfectly clean.
        """
        response = stock_client.get("/graphql/", HTTP_ACCEPT="text/html")
        assert response.status_code == 200
        assert _content_type(response) == "text/html"
        body = response.content.decode()
        assert "graphiql" in body.lower()
        assert _TEMPLATE_MARKER not in body
        assert 'id="djDebug"' not in body

    def test_a_plain_text_graphql_error_is_left_unchanged(self, toolbar_client: Client) -> None:
        """A GraphQL request without an operation keeps Strawberry's plain-text response."""
        response = toolbar_client.get("/graphql/", HTTP_ACCEPT="application/json")
        assert response.status_code == 400
        assert _content_type(response) == "text/plain"
        assert response.content == b"No GraphQL query found in the request"
        _assert_content_length_matches_body(response)

    def test_named_json_operation_gets_panel_payload(self, toolbar_client: Client) -> None:
        """A real SQL-emitting named operation carries the injected payload.

        Includes the TemplatesPanel skip, SQLPanel's title and subtitle, and
        RedirectsPanel ``title: null`` (``has_content`` false).
        """
        seed_data(1)
        response = _post_graphql(toolbar_client, _TOOLBAR_ITEMS_QUERY, "ToolbarItems")
        assert response.status_code == 200
        assert _content_type(response) == "application/json"
        payload = response_json(response)
        # Keep the operation's field order and append the toolbar member.
        assert tuple(payload) == ("data", "debugToolbar")
        node = json_object(payload, "data", "allItems", "edges", 0, "node")
        assert tuple(node) == ("name", "category")
        toolbar_payload = _assert_injected_panel_payload(payload)
        assert tuple(toolbar_payload) == ("panels", "requestId")
        _assert_content_length_matches_body(response)

    def test_a_view_behind_an_attribute_forwarding_wrapper_gets_panel_payload(
        self,
        toolbar_client: Client,
    ) -> None:
        """A wrapper object answering ``view_class`` through ``__getattr__`` is still detected."""
        seed_data(1)
        with override_settings(ROOT_URLCONF=__name__):
            response = TestClient(path="/graphql-forwarded/", client=toolbar_client).request(
                {"query": _TOOLBAR_ITEMS_QUERY, "operationName": "ToolbarItems"},
            )
        assert response.status_code == 200
        _assert_injected_panel_payload(response_json(response))

    def test_the_bridge_names_the_panel_route_when_the_page_renders_its_panels(
        self,
        toolbar_client: Client,
    ) -> None:
        """Under ``RENDER_PANELS`` the stock page has no panel URL, so the bridge supplies it."""
        config = {"SHOW_TOOLBAR_CALLBACK": _show_toolbar_always, "RENDER_PANELS": True}
        with override_settings(DEBUG_TOOLBAR_CONFIG=config):
            page = toolbar_client.get("/graphql/", HTTP_ACCEPT="text/html").content.decode()
        assert "data-render-panel-url" not in page
        assert f'renderPanelUrl ??= "{reverse("djdt:render_panel")}"' in page

    def test_introspection_query_is_skipped(self, toolbar_client: Client) -> None:
        """No payload for ``operationName == "IntrospectionQuery"``."""
        response = _post_graphql(toolbar_client, _INTROSPECTION_QUERY, "IntrospectionQuery")
        assert response.status_code == 200
        payload = response_json(response)
        assert json_at(payload, "data", "__schema", "queryType", "name") == "Query"
        assert "debugToolbar" not in payload

    def test_get_with_json_accept_hits_the_operation_name_except_branch(
        self,
        toolbar_client: Client,
    ) -> None:
        """A JSON-``Accept`` GET (empty body) degrades to inject.

        The empty GET body makes ``json.loads(request.body)`` raise, so
        ``operationName`` degrades to ``None`` and the payload is injected.
        """
        response = toolbar_client.get(
            "/graphql/",
            {"query": "{ __typename }"},
            HTTP_ACCEPT="application/json",
        )
        # Assert the content type BEFORE inspecting the body.
        assert _content_type(response) == "application/json"
        assert response.status_code == 200
        payload = response_json(response)
        assert json_at(payload, "data", "__typename") == "Query"
        _assert_injected_panel_payload(payload)
        _assert_content_length_matches_body(response)

    def test_get_introspection_query_param_still_gets_panel_payload(
        self,
        toolbar_client: Client,
    ) -> None:
        """A GET introspection is NOT skipped: the skip reads the JSON envelope only.

        The ``operationName`` query parameter never reaches the envelope sniff
        (a GET body is empty, so the name degrades to ``None``), so a
        ``GET``-param introspection against a JSON ``Accept`` carries the
        payload exactly like any other GET operation.
        """
        response = toolbar_client.get(
            "/graphql/",
            {"query": _INTROSPECTION_QUERY, "operationName": "IntrospectionQuery"},
            HTTP_ACCEPT="application/json",
        )
        assert _content_type(response) == "application/json"
        assert response.status_code == 200
        payload = response_json(response)
        assert json_at(payload, "data", "__schema", "queryType", "name") == "Query"
        _assert_injected_panel_payload(payload)
        _assert_content_length_matches_body(response)

    def test_injected_request_id_round_trips_to_stored_sql_panel_content(
        self,
        toolbar_client: Client,
    ) -> None:
        """The injected ``requestId`` is USABLE through the real panel route.

        ``render_panel`` returns 200 JSON with non-empty ``content`` even on a miss
        (the "isn't available anymore" fallback), so the success direction is
        pinned on both sides: fallback absent AND a seeded-operation SQL marker
        present. ``reverse("djdt:render_panel")`` resolves through the ``djdt``
        routes that ``config.urls`` computed under this fixture's ``DEBUG=True``.
        """
        seed_data(1)
        response = _post_graphql(toolbar_client, _TOOLBAR_ITEMS_QUERY, "ToolbarItems")
        payload = response_json(response)
        _assert_injected_panel_payload(payload)
        _assert_content_length_matches_body(response)
        request_id = json_at(payload, "debugToolbar", "requestId")
        assert isinstance(request_id, str), request_id

        # Resolve through the route, staying correct under a custom prefix.
        panel_url = reverse("djdt:render_panel")
        panel_response = toolbar_client.get(
            panel_url,
            {"request_id": request_id, "panel_id": "SQLPanel"},
        )
        assert panel_response.status_code == 200
        panel_payload = response_json(panel_response)
        assert set(panel_payload) >= {"content", "scripts"}
        # Panel JSON is not a Strawberry operation; the package must not add
        # ``debugToolbar`` here even if the content-type were injectable.
        assert "debugToolbar" not in panel_payload
        content = panel_payload["content"]
        assert isinstance(content, str), content
        assert _PANEL_FALLBACK not in content
        # The SQL panel rendered from the data stored for THIS id: the seeded SELECT
        # against the products table.
        assert "SELECT" in content
        assert "products_item" in content

    @pytest.mark.parametrize("url", ["/", "/login/"])
    def test_non_strawberry_html_views_pass_through(
        self,
        toolbar_client: Client,
        url: str,
    ) -> None:
        """HTML detection negatives for function-based AND class-based views.

        Package-scoped, not toolbar-scoped: under the fixture's always-true
        callback the STOCK toolbar handle may legitimately appear in this ordinary
        HTML (the subclass preserves stock behavior), so only the package's own
        injections are asserted absent.
        """
        response = toolbar_client.get(url)
        assert response.status_code == 200
        body = response.content.decode()
        assert _TEMPLATE_MARKER not in body
        assert "debugToolbar" not in body

    @pytest.mark.usefixtures("toolbar_client")
    @_ENCODING_STAMPS
    def test_an_encoded_graphiql_html_response_gets_no_package_append(
        self,
        encoding_middleware: str,
        encoding: str,
    ) -> None:
        """A ``Content-Encoding`` header skips the GraphiQL HTML append.

        The stamp middleware is INNER (appended after the toolbar) so the
        toolbar's response pass sees the header. Bodies stay uncompressed so
        the assertion can read them; the guard keys on the header, not on
        gzip bytes. ``Client()`` is built inside the ``MIDDLEWARE`` override
        because the handler caches its chain on first request. The operation
        JSON site is ``test_an_encoded_operation_json_response_gets_no_package_injection``.
        """
        seed_data(1)
        _assert_unencoded_operation_is_injected()

        with override_settings(MIDDLEWARE=[*middleware(), encoding_middleware]):
            response = Client().get("/graphql/", HTTP_ACCEPT="text/html")

        assert response.status_code == 200
        assert _TEMPLATE_MARKER not in response.content.decode()
        assert b"debugToolbar" not in response.content
        assert response["Content-Encoding"] == encoding

    @pytest.mark.usefixtures("toolbar_client")
    @_ENCODING_STAMPS
    def test_an_encoded_operation_json_response_gets_no_package_injection(
        self,
        encoding_middleware: str,
        encoding: str,
    ) -> None:
        """A ``Content-Encoding`` header skips the operation JSON injection.

        Same inner stamp as
        ``test_an_encoded_graphiql_html_response_gets_no_package_append``; the
        operation still answers its data, with no ``debugToolbar`` member.
        """
        seed_data(1)
        _assert_unencoded_operation_is_injected()

        with override_settings(MIDDLEWARE=[*middleware(), encoding_middleware]):
            response = _post_graphql(Client(), _TOOLBAR_ITEMS_QUERY, "ToolbarItems")

        assert response.status_code == 200
        payload = response_json(response)
        assert json_at(payload, "data", "allItems", "edges")
        assert "debugToolbar" not in payload
        assert response["Content-Encoding"] == encoding

    def test_unrelated_json_view_body_is_never_mutated(self, toolbar_client: Client) -> None:
        """Non-Strawberry ``application/json`` bodies are not injected into.

        The holder URL (rung 3) answers JSON from a view that ``process_view``
        tags ``_is_graphiql`` false. ``djdt:render_panel`` is also JSON-shaped,
        but the stock middleware returns the toolbar's own requests before
        ``_postprocess``, so it cannot pin this gate.
        """
        with override_settings(ROOT_URLCONF=__name__):
            response = toolbar_client.get("/unrelated.json")
        assert response.status_code == 200
        assert json.loads(response.content) == {"probe": "ok"}
        assert b"debugToolbar" not in response.content

    def test_a_batched_array_response_is_passed_through_without_a_payload(
        self,
        toolbar_client: Client,
    ) -> None:
        """A JSON array body gets no ``debugToolbar`` member and is never a 500.

        The batching holder answers a batched operation with a JSON array: valid
        JSON, a tagged GraphQL view, and no object to add a member to, so the
        payload builder declines it and the body reaches the client unchanged.
        """
        batch = [{"query": "query One { __typename }", "operationName": "One"}]
        with override_settings(ROOT_URLCONF=__name__):
            # raw-envelope exemption: a batched JSON array body, which the client's
            # single-operation builder cannot express.
            response = toolbar_client.post(
                "/graphql-batching/",
                data=json.dumps(batch),
                content_type="application/json",
            )
        assert response.status_code == 200
        assert json.loads(response.content) == [{"data": {"__typename": "Query"}}]
        assert b"debugToolbar" not in response.content
        _assert_content_length_matches_body(response)

    @pytest.mark.parametrize("shape", list(_MALFORMED_JSON_BODIES))
    def test_a_declared_json_body_that_does_not_decode_is_not_rewritten(
        self,
        toolbar_client: Client,
        shape: str,
    ) -> None:
        """A tagged ``application/json`` body that is not JSON, not text, or too deep passes through.

        A consumer view's encoder can answer bytes that are not JSON, that carry an
        integer past the interpreter's digit limit, that the declared charset cannot
        decode, or that nest deeper than the thread's stack decodes; the development
        middleware must neither rewrite that body nor turn the response into a 500.
        """
        seed_data(1)
        with override_settings(ROOT_URLCONF=__name__):
            response = TestClient(
                path=f"/graphql-malformed/{shape}/",
                client=toolbar_client,
            ).request({"query": _TOOLBAR_ITEMS_QUERY, "operationName": "ToolbarItems"})
        assert response.status_code == 200
        assert _content_type(response) == "application/json"
        assert response.content == _MALFORMED_JSON_BODIES[shape]
        _assert_content_length_matches_body(response)

    def test_a_body_the_thread_decodes_but_cannot_re_encode_is_not_rewritten(
        self,
        toolbar_client: Client,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A declared-JSON object too deep for the thread to re-encode keeps the view's bytes.

        A view can encode a body on a thread with a deeper stack than the one the
        middleware runs on, so the payload's re-encode can overflow where the view's
        encode did not. The depth is measured on this thread: one the decoder still
        reads with headroom and the encoder cannot write.
        """
        seed_data(1)
        depth = _encode_ceiling() * 3 // 2
        if not _decodes(depth * 6 // 5):
            pytest.skip("this interpreter's JSON decoder nests no deeper than its encoder")
        body = ('{"data":' + _nested_object_text(depth) + "}").encode()
        monkeypatch.setitem(_MALFORMED_JSON_BODIES, "re-encode", body)
        with override_settings(ROOT_URLCONF=__name__):
            response = TestClient(
                path="/graphql-malformed/re-encode/",
                client=toolbar_client,
            ).request({"query": _TOOLBAR_ITEMS_QUERY, "operationName": "ToolbarItems"})
        assert response.status_code == 200
        assert response.content == body
        _assert_content_length_matches_body(response)


urlpatterns = [
    path("", include("config.urls")),
    path("unrelated.json", _unrelated_json_view),
    path("graphql-batching/", _batching_graphql_view),
    path(
        "graphql-forwarded/",
        _ForwardingView(schema_view(lambda: config_schema.schema)),
    ),
    path("graphql-malformed/<str:shape>/", _malformed_json_graphql_view),
]
