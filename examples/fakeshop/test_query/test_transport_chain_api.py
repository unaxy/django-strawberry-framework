"""Live HTTP tests for configured middleware policies and GraphQL callback fallbacks.

They also pin that a resolver's context request is the boundary middleware's current request
while the operation runs, that a request the resolver dispatches in-process leaves it current
whether that request answers, raises or is cancelled, that the middleware clears it
afterwards, that a mount the resolver calls under ``csrf_protect`` measures its own
request before CSRF reads it, and that a mount reads the URL arguments its callback was
called with, a lazy one unevaluated.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
from collections.abc import Awaitable, Callable, Coroutine, Generator
from typing import IO, NoReturn

import pytest
import strawberry
from django.core.files.uploadhandler import MemoryFileUploadHandler
from django.db.models import TextChoices
from django.http import HttpRequest, HttpResponse, HttpResponseBase, HttpResponseForbidden
from django.middleware.csrf import CsrfViewMiddleware, get_token
from django.test import (
    AsyncClient,
    AsyncRequestFactory,
    Client,
    RequestFactory,
    override_settings,
)
from django.test.client import encode_multipart
from django.urls import URLPattern, path, re_path, resolve
from django.utils.deprecation import MiddlewareMixin
from django.utils.functional import SimpleLazyObject
from django.views.decorators.csrf import csrf_protect
from graphql_client import SchemaMount
from strawberry.django.context import StrawberryDjangoContext
from typing_extensions import override

from django_strawberry_framework import DjangoSchema
from django_strawberry_framework._boundary_ordering import (
    _BOUNDARY_MARKER,
    _boundary_middleware_request,
)
from django_strawberry_framework.middleware.request_body import _package_view_instance
from django_strawberry_framework.testing import AsyncTestClient, TestClient
from django_strawberry_framework.utils._narrowing import (
    instance_state,
    is_awaitable,
    is_dict,
    is_tuple,
    require,
    require_instance,
)
from django_strawberry_framework.utils.typing import object_result
from django_strawberry_framework.views import AsyncDjangoGraphQLView, DjangoGraphQLView

pytestmark = pytest.mark.usefixtures("private_registry")
_CAP = 1024
_BOUNDARY_ENTRY = (
    "django_strawberry_framework.middleware.request_body.GraphQLRequestBodyBoundaryMiddleware"
)
_STOCK_CSRF_ENTRY = "django.middleware.csrf.CsrfViewMiddleware"
_BOUNDARY = "GraphQLChainBoundary"
_POLICY_CALLS: list[str] = []
_UPLOAD_CALLS: list[str] = []
_ARGUMENTS_READ: list[tuple[tuple[object, ...], dict[object, object]]] = []
_EVALUATED: list[str] = []


def _nested_answer(request: HttpRequest) -> HttpResponse:
    """Answer whether the boundary's current request is this nested one."""
    scoped = _boundary_middleware_request.get() is request
    return HttpResponse("answered in its own scope" if scoped else "answered unscoped")


def _nested_raise(_request: HttpRequest) -> NoReturn:
    """Fail the nested dispatch."""
    raise RuntimeError("nested dispatch failed")


async def _nested_cancel(_request: HttpRequest) -> NoReturn:
    """Await work that is cancelled, so the cancellation leaves the view."""
    pending = asyncio.get_running_loop().create_future()
    _ = pending.cancel()
    await pending
    raise AssertionError("the cancelled await returned")


#: Each nested in-process dispatch, by the route it is mounted at.
_NESTED_ROUTES = {"answer": _nested_answer, "raise": _nested_raise, "cancel": _nested_cancel}


def _upload_body(*, oversized: bool) -> bytes:
    """A multipart ``ping`` operation on one side of ``_CAP``."""
    body = encode_multipart(
        _BOUNDARY,
        {
            "operations": json.dumps({"query": "{ ping }"}),
            "map": "{}",
            "padding": "x" * (2 * _CAP if oversized else 1),
        },
    )
    assert (len(body) > _CAP) is oversized
    return body


def _in_process_upload(
    factory: RequestFactory | AsyncRequestFactory,
    url: str,
    *,
    oversized: bool,
    token: bool,
) -> HttpRequest:
    """A cookie-bearing upload no middleware chain has handled."""
    csrf_token = get_token(RequestFactory().get(url))
    # raw-envelope exemption: multipart framing, token headers and declared body size.
    request = factory.generic(
        "POST",
        url,
        data=_upload_body(oversized=oversized),
        content_type=f"multipart/form-data; boundary={_BOUNDARY}",
        headers={"X-CSRFToken": csrf_token} if token else {},
    )
    request.COOKIES["csrftoken"] = csrf_token
    return request


@strawberry.type
class _NestedDispatch:
    inner: str
    outer_request_current: bool


@strawberry.type
class _Query:
    @strawberry.field
    def ping(self) -> str:
        return "pong"

    @strawberry.field
    def nested_dispatch(
        self,
        info: strawberry.Info[StrawberryDjangoContext, object],
        outcome: str,
    ) -> _NestedDispatch:
        """Run an in-process request through the configured chain, then read the current one."""
        try:
            inner = Client().get(f"/graphql-chain/nested-{outcome}/").content.decode()
        except RuntimeError as error:
            inner = f"raised: {error}"
        return _NestedDispatch(
            inner=inner,
            outer_request_current=_boundary_middleware_request.get() is info.context.request,
        )

    @strawberry.field
    async def cancelled_nested_dispatch(
        self,
        info: strawberry.Info[StrawberryDjangoContext, object],
    ) -> bool:
        """Await an in-process request its view cancels, then read the current one."""
        try:
            _ = await AsyncClient().get("/graphql-chain/nested-cancel/")
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("the nested dispatch was not cancelled")
        return _boundary_middleware_request.get() is info.context.request

    @strawberry.field
    def protected_upload(self, *, oversized: bool, token: bool) -> int:
        """Call the capped mount under ``csrf_protect`` with a request of its own."""
        url = _path(is_async=False, shape="marked")
        request = _in_process_upload(RequestFactory(), url, oversized=oversized, token=token)
        response = object_result(csrf_protect(resolve(url).func), request)
        return require_instance(response, HttpResponse).status_code

    @strawberry.field
    async def protected_async_upload(self, *, oversized: bool, token: bool) -> int:
        """The async twin of ``protected_upload``, over the async mount."""
        url = _path(is_async=True, shape="marked")
        request = _in_process_upload(AsyncRequestFactory(), url, oversized=oversized, token=token)
        answer = object_result(csrf_protect(resolve(url).func), request)
        return require_instance(await require(answer, is_awaitable), HttpResponse).status_code

    @strawberry.field
    def request_is_current(self, info: strawberry.Info[StrawberryDjangoContext, object]) -> bool:
        return _boundary_middleware_request.get() is info.context.request


def _partial_sync(
    callback: Callable[[HttpRequest], HttpResponseBase],
) -> Callable[[HttpRequest], HttpResponseBase]:
    """Delegate to the actual bound callback while carrying only its CSRF exemption."""

    def wrapped(request: HttpRequest) -> HttpResponseBase:
        return callback(request)

    vars(wrapped)["csrf_exempt"] = vars(callback)["csrf_exempt"]
    return wrapped


def _partial_async(
    callback: Callable[[HttpRequest], Awaitable[HttpResponseBase]],
) -> Callable[[HttpRequest], Coroutine[object, object, HttpResponseBase]]:
    """Keep the async callback's real coroutine execution and deliberate partial marks."""

    async def wrapped(request: HttpRequest) -> HttpResponseBase:
        return await callback(request)

    vars(wrapped)["csrf_exempt"] = vars(callback)["csrf_exempt"]
    return wrapped


def _routed_sync(
    copied: Callable[[HttpRequest], HttpResponseBase],
    dispatched: Callable[[HttpRequest], HttpResponseBase],
) -> Callable[[HttpRequest], HttpResponseBase]:
    """Carry every attribute of ``copied`` while dispatching ``dispatched``, another mount."""

    @functools.wraps(copied)
    def routed(request: HttpRequest) -> HttpResponseBase:
        return dispatched(request)

    return routed


def _routed_async(
    copied: Callable[[HttpRequest], Awaitable[HttpResponseBase]],
    dispatched: Callable[[HttpRequest], Awaitable[HttpResponseBase]],
) -> Callable[[HttpRequest], Coroutine[object, object, HttpResponseBase]]:
    """The async twin of :func:`_routed_sync`, a real coroutine function."""

    @functools.wraps(copied)
    async def routed(request: HttpRequest) -> HttpResponseBase:
        return await dispatched(request)

    return routed


def _read_arguments(
    view: DjangoGraphQLView[object, None] | AsyncDjangoGraphQLView[object, None],
) -> None:
    """Record the URL arguments ``setup`` left on the view."""
    state = instance_state(view)
    _ARGUMENTS_READ.append((require(state["args"], is_tuple), require(state["kwargs"], is_dict)))


class _TenantView(DjangoGraphQLView[object, None]):
    """A mount whose context hook reads the view's URL arguments."""

    @override
    def get_context(self, request: HttpRequest, response: HttpResponse) -> object:
        _read_arguments(self)
        return super().get_context(request, response)


class _AsyncTenantView(AsyncDjangoGraphQLView[object, None]):
    """The async twin of :class:`_TenantView`."""

    @override
    async def get_context(self, request: HttpRequest, response: HttpResponse) -> object:
        _read_arguments(self)
        return await super().get_context(request, response)


class _Tier(TextChoices):
    """Choices whose members equal the URL segment they are looked up by."""

    GOLD = "gold", "Gold tier"


_Rewrite = Callable[[str], tuple[tuple[object, ...], dict[str, object]]]


def _positional_tenant(slug: str) -> tuple[tuple[object, ...], dict[str, object]]:
    """Replace the one positional argument."""
    return (f"tenant:{slug}",), {}


#: What each project decorator calls its mount with, by the route it is mounted at. Each
#: replaces the ``slug`` keyword the route matched.
_KEYWORD_REWRITES: dict[str, _Rewrite] = {
    "decorated": lambda slug: ((), {"tenant": f"tenant:{slug}"}),
    "member": lambda slug: ((), {"slug": _Tier(slug)}),
    "lazy": lambda slug: ((), {"slug": SimpleLazyObject(lambda: _EVALUATED.append(slug))}),
}


def _rewritten_sync(
    callback: Callable[..., HttpResponseBase],
    rewrite: _Rewrite,
) -> Callable[[HttpRequest, str], HttpResponseBase]:
    """Call the mount with other URL arguments, as a project decorator does."""

    @functools.wraps(callback)
    def rewritten(request: HttpRequest, slug: str) -> HttpResponseBase:
        args, kwargs = rewrite(slug)
        return callback(request, *args, **kwargs)

    return rewritten


def _rewritten_async(
    callback: Callable[..., Awaitable[HttpResponseBase]],
    rewrite: _Rewrite,
) -> Callable[[HttpRequest, str], Coroutine[object, object, HttpResponseBase]]:
    """The async twin of :func:`_rewritten_sync`, a real coroutine function."""

    @functools.wraps(callback)
    async def rewritten(request: HttpRequest, slug: str) -> HttpResponseBase:
        args, kwargs = rewrite(slug)
        return await callback(request, *args, **kwargs)

    return rewritten


urlpatterns: list[URLPattern] = []
_MOUNT = SchemaMount(
    __name__,
    "graphql-chain/sync-mount/",
    async_route="graphql-chain/async-mount/",
)


class ProjectPolicyMiddleware(CsrfViewMiddleware):
    """A configured project policy whose additional refusal precedes GraphQL execution."""

    @override
    def process_view(
        self,
        request: HttpRequest,
        callback: Callable[..., HttpResponseBase],
        callback_args: tuple[object, ...],
        callback_kwargs: dict[str, object],
    ) -> HttpResponseForbidden | None:
        if request.method in {
            "GET",
            "HEAD",
            "OPTIONS",
            "TRACE",
        } or getattr(
            callback,
            "csrf_exempt",
            False,
        ):
            return super().process_view(request, callback, callback_args, callback_kwargs)
        _POLICY_CALLS.append(request.path)
        return HttpResponseForbidden("project policy refused the operation")


class TenantArgumentMiddleware(MiddlewareMixin):
    """Turn a ``raw_tenant`` URL argument into ``tenant`` in place, as Django permits."""

    def process_view(
        self,
        _request: HttpRequest,
        _callback: Callable[..., HttpResponseBase],
        _callback_args: tuple[object, ...],
        callback_kwargs: dict[str, object],
    ) -> None:
        if "raw_tenant" in callback_kwargs:
            callback_kwargs["tenant"] = f"tenant:{callback_kwargs.pop('raw_tenant')}"


class RecordingUploadHandler(MemoryFileUploadHandler):
    """Record Django's public multipart-parser handoff without taking over parsing."""

    @override
    def handle_raw_input(
        self,
        input_data: IO[bytes],
        META: dict[str, str],
        content_length: int,
        boundary: str,
        encoding: str | None = None,
    ) -> None:
        _UPLOAD_CALLS.append("parse")
        super().handle_raw_input(input_data, META, content_length, boundary, encoding)


def _marked_callback_without_a_view_class(_request: HttpRequest) -> HttpResponse:
    """A callback carrying the boundary marker and none of the bookkeeping behind it."""
    return HttpResponse("marked, no view_class")


def _marked_callback_with_unusable_initkwargs(_request: HttpRequest) -> HttpResponse:
    """A callback whose ``view_class`` is real and whose ``view_initkwargs`` is no mapping."""
    return HttpResponse("marked, unusable initkwargs")


class _NotAPackageView:
    """What calling a non-class ``view_class`` would hand the middleware."""


def _view_class_factory(**_initkwargs: object) -> _NotAPackageView:
    """A ``view_class`` that is callable and is not a class."""
    return _NotAPackageView()


def _marked_callback_with_a_callable_view_class(_request: HttpRequest) -> HttpResponse:
    """A callback whose ``view_class`` is a factory answering an object for any keywords."""
    return HttpResponse("marked, callable view_class")


# The marker ``views.py::_boundary_view`` stamps, forged onto three callbacks the
# middleware cannot run a boundary for; Django's ``as_view()`` callback contract puts
# ``view_class`` / ``view_initkwargs`` in the callback's namespace, mimicked here with
# values ``as_view`` never produces.
setattr(_marked_callback_without_a_view_class, _BOUNDARY_MARKER, True)
setattr(_marked_callback_with_unusable_initkwargs, _BOUNDARY_MARKER, True)
setattr(_marked_callback_with_a_callable_view_class, _BOUNDARY_MARKER, True)
vars(_marked_callback_with_unusable_initkwargs).update(
    view_class=DjangoGraphQLView,
    view_initkwargs=[("schema", None)],
)
vars(_marked_callback_with_a_callable_view_class).update(
    view_class=_view_class_factory,
    view_initkwargs={},
)

#: Each marked callback, by the route it is mounted at.
_MARKED_ROUTES = {
    "no-view-class": _marked_callback_without_a_view_class,
    "bad-initkwargs": _marked_callback_with_unusable_initkwargs,
    "callable-view-class": _marked_callback_with_a_callable_view_class,
}


def csrf_failure(_request: HttpRequest, reason: str = "") -> HttpResponseForbidden:
    """Give Django's real token-check refusal a stable project response."""
    del reason
    return HttpResponseForbidden("project token check refused the operation")


@contextlib.contextmanager
def _mounted(chain: list[str]) -> Generator[None, None, None]:
    previous_patterns = list(urlpatterns)
    schema = DjangoSchema(query=_Query)
    sync_callback = DjangoGraphQLView.as_view(
        schema=schema,
        max_request_body_bytes=_CAP,
        multipart_uploads_enabled=True,
    )
    async_callback = AsyncDjangoGraphQLView.as_view(
        schema=schema,
        max_request_body_bytes=_CAP,
        multipart_uploads_enabled=True,
    )
    # A mount whose cap admits what ``_CAP`` refuses: copied onto the routed wrappers,
    # dispatched by the strict-routed ones.
    sync_lax = DjangoGraphQLView.as_view(schema=schema, max_request_body_bytes=8 * _CAP)
    async_lax = AsyncDjangoGraphQLView.as_view(schema=schema, max_request_body_bytes=8 * _CAP)
    sync_tenant = _TenantView.as_view(schema=schema)
    async_tenant = _AsyncTenantView.as_view(schema=schema)
    urlpatterns[:] = [
        path("graphql-chain/sync-marked/", sync_callback),
        path("graphql-chain/async-marked/", async_callback),
        path("graphql-chain/sync-routed/", _routed_sync(sync_lax, sync_callback)),
        path("graphql-chain/async-routed/", _routed_async(async_lax, async_callback)),
        path("graphql-chain/sync-strict-routed/", _routed_sync(sync_callback, sync_lax)),
        path("graphql-chain/async-strict-routed/", _routed_async(async_callback, async_lax)),
        path("graphql-chain/sync-partial/", _partial_sync(sync_callback)),
        path("graphql-chain/async-partial/", _partial_async(async_callback)),
        *(
            path(f"graphql-chain/sync-{shape}/<str:slug>/", _rewritten_sync(sync_tenant, rewrite))
            for shape, rewrite in _KEYWORD_REWRITES.items()
        ),
        *(
            path(
                f"graphql-chain/async-{shape}/<str:slug>/",
                _rewritten_async(async_tenant, rewrite),
            )
            for shape, rewrite in _KEYWORD_REWRITES.items()
        ),
        re_path(
            r"^graphql-chain/sync-positional/(\w+)/$",
            _rewritten_sync(sync_tenant, _positional_tenant),
        ),
        re_path(
            r"^graphql-chain/async-positional/(\w+)/$",
            _rewritten_async(async_tenant, _positional_tenant),
        ),
        path("graphql-chain/sync-process-view/<str:raw_tenant>/", sync_tenant),
        path("graphql-chain/async-process-view/<str:raw_tenant>/", async_tenant),
        *(
            path(f"graphql-chain/marked-{route}/", callback)
            for route, callback in _MARKED_ROUTES.items()
        ),
        *(
            path(f"graphql-chain/nested-{route}/", callback)
            for route, callback in _NESTED_ROUTES.items()
        ),
        *_MOUNT.urlpatterns,
    ]
    _POLICY_CALLS.clear()
    _UPLOAD_CALLS.clear()
    try:
        with override_settings(
            ROOT_URLCONF=__name__,
            MIDDLEWARE=chain,
            CSRF_FAILURE_VIEW=f"{__name__}.csrf_failure",
            FILE_UPLOAD_HANDLERS=[f"{__name__}.RecordingUploadHandler"],
        ):
            yield
    finally:
        urlpatterns[:] = previous_patterns
        _POLICY_CALLS.clear()
        _UPLOAD_CALLS.clear()


def _path(*, is_async: bool, shape: str) -> str:
    color = "async" if is_async else "sync"
    return f"/graphql-chain/{color}-{shape}/"


async def _json_response(
    *,
    is_async: bool,
    shape: str = "marked",
    token: bool = False,
    padding: int = 0,
) -> HttpResponse:
    url = _path(is_async=is_async, shape=shape)
    client = (
        AsyncClient(enforce_csrf_checks=True) if is_async else Client(enforce_csrf_checks=True)
    )
    headers: dict[str, object] = {}
    if token:
        csrf_token = get_token(RequestFactory().get(url))
        client.cookies["csrftoken"] = csrf_token
        headers["X-CSRFToken"] = csrf_token
    body: dict[str, object] = {"query": "{ ping }" + " " * padding}
    if isinstance(client, AsyncClient):
        response = await AsyncTestClient(path=url, client=client).request(body, headers=headers)
    else:
        response = TestClient(path=url, client=client).request(body, headers=headers)
    assert isinstance(response, HttpResponse)
    return response


async def _multipart_response(*, is_async: bool, shape: str, oversized: bool) -> HttpResponse:
    url = _path(is_async=is_async, shape=shape)
    csrf_token = get_token(RequestFactory().get(url))
    client = (
        AsyncClient(enforce_csrf_checks=True) if is_async else Client(enforce_csrf_checks=True)
    )
    client.cookies["csrftoken"] = csrf_token
    body = _upload_body(oversized=oversized)
    if isinstance(client, AsyncClient):
        # raw-envelope exemption: multipart framing, token headers and declared body size.
        response = await client.generic(
            "POST",
            url,
            data=body,
            content_type=f"multipart/form-data; boundary={_BOUNDARY}",
            headers={"X-CSRFToken": csrf_token},
        )
    else:
        # raw-envelope exemption: multipart framing, token headers and declared body size.
        response = client.generic(
            "POST",
            url,
            data=body,
            content_type=f"multipart/form-data; boundary={_BOUNDARY}",
            headers={"X-CSRFToken": csrf_token},
        )
    assert isinstance(response, HttpResponse)
    return response


def _assert_success(response: HttpResponse) -> None:
    assert response.status_code == 200
    assert json.loads(response.content) == {"data": {"ping": "pong"}}


@pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
async def test_graphql_resolver_sees_the_current_boundary_request(*, is_async: bool) -> None:
    url = _path(is_async=is_async, shape="marked")
    query = {"query": "{ requestIsCurrent }"}
    assert _boundary_middleware_request.get() is None
    with _mounted([_BOUNDARY_ENTRY, _STOCK_CSRF_ENTRY]):
        if is_async:
            response = await AsyncClient().get(url, query)
        else:
            response = Client().get(url, query)
    assert response.json() == {"data": {"requestIsCurrent": True}}
    assert _boundary_middleware_request.get() is None


@pytest.mark.parametrize(
    ("outcome", "inner"),
    [("answer", "answered in its own scope"), ("raise", "raised: nested dispatch failed")],
    ids=["response", "exception"],
)
def test_a_nested_dispatch_restores_the_enclosing_boundary_request(
    outcome: str,
    inner: str,
) -> None:
    """A request dispatched in-process from a resolver leaves the outer request current.

    The resolver sends a second request through the configured chain on its own thread,
    so the boundary scopes the nested request inside the outer one and, when the nested
    call returns or raises, restores the outer request rather than clearing it
    (``django_strawberry_framework/middleware/request_body.py::_request_scope``).
    ``DEBUG_PROPAGATE_EXCEPTIONS`` lets the nested view's exception leave Django's
    handler through the boundary instead of being converted to a 500 below it.
    """
    with (
        _mounted([_BOUNDARY_ENTRY, _STOCK_CSRF_ENTRY]),
        override_settings(DEBUG_PROPAGATE_EXCEPTIONS=True),
    ):
        # The nested request's exception signal reaches every listening client.
        response = Client(raise_request_exception=False).get(
            _path(is_async=False, shape="marked"),
            {
                "query": f'{{ nestedDispatch(outcome: "{outcome}") {{ inner outerRequestCurrent }} }}',
            },
        )
    assert response.json() == {
        "data": {"nestedDispatch": {"inner": inner, "outerRequestCurrent": True}},
    }
    assert _boundary_middleware_request.get() is None


async def test_a_cancelled_nested_dispatch_restores_the_enclosing_boundary_request() -> None:
    """A request dispatched in-process and cancelled in the resolver's task restores the outer one.

    On the async chain the resolver awaits a second request in its own task, whose view
    awaits cancelled work: the ``CancelledError`` leaves the nested boundary's
    ``__acall__`` as a ``BaseException`` no ``except Exception`` handler on the way
    catches, and the boundary still restores the outer request
    (``django_strawberry_framework/middleware/request_body.py::_request_scope``) before
    the resolver catches the cancellation and reads the current request.
    """
    with _mounted([_BOUNDARY_ENTRY, _STOCK_CSRF_ENTRY]):
        response = await AsyncClient().get(
            _path(is_async=True, shape="marked"),
            {"query": "{ cancelledNestedDispatch }"},
        )
    assert response.json() == {"data": {"cancelledNestedDispatch": True}}
    assert _boundary_middleware_request.get() is None


_TRANSPORTS = pytest.mark.parametrize("is_async", [False, True], ids=["sync", "async"])
_OVER_CAP_BODY = b"Request body exceeded the configured GraphQL request-body limit."


@pytest.mark.parametrize(
    (
        "oversized",
        "token",
        "status",
        "parses",
    ),
    [
        pytest.param(True, True, 413, [], id="oversized"),
        pytest.param(False, False, 403, ["parse"], id="tokenless"),
        pytest.param(False, True, 200, ["parse"], id="admitted"),
    ],
)
@_TRANSPORTS
async def test_a_protected_callback_called_in_a_resolver_measures_before_csrf(
    status: int,
    parses: list[str],
    *,
    is_async: bool,
    oversized: bool,
    token: bool,
) -> None:
    """A mount a resolver calls under ``csrf_protect`` refuses an oversized upload unparsed.

    The inner request travelled no chain, so the view orders its own cap ahead of CSRF
    although the chain measured the enclosing request, and an upload within the cap still
    passes one complete CSRF check.
    """
    field = "protectedAsyncUpload" if is_async else "protectedUpload"
    arguments = f"oversized: {str(oversized).lower()}, token: {str(token).lower()}"
    url = _path(is_async=is_async, shape="marked")
    query = {"query": f"{{ {field}({arguments}) }}"}
    with _mounted([_BOUNDARY_ENTRY, _STOCK_CSRF_ENTRY]):
        response = await AsyncClient().get(url, query) if is_async else Client().get(url, query)
        uploads = list(_UPLOAD_CALLS)
    assert response.json() == {"data": {field: status}}
    assert uploads == parses


@_TRANSPORTS
async def test_the_stock_policy_serves_a_recognized_callback(*, is_async: bool) -> None:
    """Under the stock CSRF entry a tokened request to a recognized callback executes.

    The project policy's refusal of the same request is
    ``test_the_configured_policy_decides_a_recognized_callbacks_response``.
    """
    with _mounted([_BOUNDARY_ENTRY, _STOCK_CSRF_ENTRY]):
        response = await _json_response(is_async=is_async, token=True)
        _assert_success(response)
        assert _POLICY_CALLS == []


@_TRANSPORTS
async def test_the_configured_policy_decides_a_recognized_callbacks_response(
    *,
    is_async: bool,
) -> None:
    """A project's additional refusal runs on recognized callbacks on both transports."""
    with _mounted([_BOUNDARY_ENTRY, f"{__name__}.ProjectPolicyMiddleware"]):
        response = await _json_response(is_async=is_async, token=True)
        assert response.status_code == 403
        assert response.content == b"project policy refused the operation"
        assert [_path(is_async=is_async, shape="marked")] == _POLICY_CALLS


_FALLBACK_SHAPES = pytest.mark.parametrize(
    ("shape", "boundary_present"),
    [
        pytest.param("marked", False, id="marked-no-boundary"),
        pytest.param("partial", False, id="partial-no-boundary"),
        pytest.param("partial", True, id="partial-with-boundary"),
    ],
)


def _fallback_chain(*, boundary_present: bool) -> list[str]:
    """The project policy, behind the boundary entry when the row installs one."""
    chain = [_BOUNDARY_ENTRY] if boundary_present else []
    chain.append(f"{__name__}.ProjectPolicyMiddleware")
    return chain


@_TRANSPORTS
@_FALLBACK_SHAPES
async def test_fallback_callbacks_parse_a_within_cap_multipart_body_without_the_extra_policy(
    shape: str,
    *,
    boundary_present: bool,
    is_async: bool,
) -> None:
    """A fallback mount hands a within-cap multipart body to Django's parser and executes it.

    The configured extra policy is skipped for the fallback callback. The over-cap body
    is ``test_fallback_callbacks_keep_the_cap_ahead_of_multipart_parsing``.
    """
    with _mounted(_fallback_chain(boundary_present=boundary_present)):
        response = await _multipart_response(is_async=is_async, shape=shape, oversized=False)
        assert _POLICY_CALLS == []
        _assert_success(response)
        assert _UPLOAD_CALLS == ["parse"]


@_TRANSPORTS
@_FALLBACK_SHAPES
async def test_fallback_callbacks_keep_the_cap_ahead_of_multipart_parsing(
    shape: str,
    *,
    boundary_present: bool,
    is_async: bool,
) -> None:
    """Fallback mounts refuse an over-cap body before parsing, skipping the extra policy."""
    with _mounted(_fallback_chain(boundary_present=boundary_present)):
        response = await _multipart_response(is_async=is_async, shape=shape, oversized=True)
        assert _POLICY_CALLS == []
        assert response.status_code == 413
        assert response.content == _OVER_CAP_BODY
        assert response.headers["Content-Type"].startswith("text/plain")
        assert _UPLOAD_CALLS == []


@_TRANSPORTS
async def test_a_partial_callback_serves_a_request_carrying_its_token(*, is_async: bool) -> None:
    """The view behind a wrapper that copies only the exemption accepts a valid token.

    The missing token's refusal is ``test_a_partial_callback_still_checks_the_requests_token``.
    """
    with _mounted([_BOUNDARY_ENTRY, _STOCK_CSRF_ENTRY]):
        response = await _json_response(is_async=is_async, shape="partial", token=True)
        _assert_success(response)


@_TRANSPORTS
async def test_a_partial_callback_still_checks_the_requests_token(*, is_async: bool) -> None:
    """The view behind a wrapper that copies only the exemption makes the token check itself."""
    with _mounted([_BOUNDARY_ENTRY, _STOCK_CSRF_ENTRY]):
        response = await _json_response(is_async=is_async, shape="partial", token=False)
        assert response.status_code == 403
        assert response.content == b"project token check refused the operation"


@_TRANSPORTS
async def test_a_recognized_callback_serves_a_tokened_request_without_global_csrf_middleware(
    *,
    is_async: bool,
) -> None:
    """A chain with no CSRF entry still executes a request carrying a valid token.

    The missing token's refusal is
    ``test_a_recognized_callback_checks_tokens_without_global_csrf_middleware``.
    """
    with _mounted([_BOUNDARY_ENTRY]):
        response = await _json_response(is_async=is_async, token=True)
        _assert_success(response)


@_TRANSPORTS
async def test_a_recognized_callback_checks_tokens_without_global_csrf_middleware(
    *,
    is_async: bool,
) -> None:
    """A chain that measures the body without a CSRF entry still gets the view's token check."""
    with _mounted([_BOUNDARY_ENTRY]):
        response = await _json_response(is_async=is_async, token=False)
        assert response.status_code == 403
        assert response.content == b"project token check refused the operation"


def _routing_chain(*, boundary_present: bool) -> list[str]:
    """The stock CSRF entry, behind the boundary entry when the row installs one."""
    return [_BOUNDARY_ENTRY, _STOCK_CSRF_ENTRY] if boundary_present else [_STOCK_CSRF_ENTRY]


@_TRANSPORTS
@pytest.mark.parametrize(
    ("shape", "boundary_present"),
    [
        pytest.param("routed", False, id="view-local-routed"),
        pytest.param("routed", True, id="chain-routed"),
        pytest.param("strict-routed", True, id="chain-strict-routed"),
    ],
)
async def test_a_wrapper_routing_to_another_mount_enforces_the_dispatched_mounts_cap(
    shape: str,
    *,
    is_async: bool,
    boundary_present: bool,
) -> None:
    """The dispatched mount's cap always applies; under the chain the copied one's runs first.

    A routed wrapper is ``functools.wraps`` of one mount around a function dispatching
    another, so the chain prepares and measures the copied mount. Its token is foreign
    to the dispatched callback, which builds a fresh view that runs its own boundary.
    ``routed`` copies an ``8 * _CAP`` mount and dispatches the ``_CAP`` one: a body
    between the caps is refused in both arrangements. ``strict-routed`` copies the
    ``_CAP`` mount and dispatches the ``8 * _CAP`` one: the chain refuses that body by
    the copied cap. What either serves is
    ``test_a_wrapper_routing_to_another_mount_serves_a_body_its_applied_caps_admit``.
    """
    with _mounted(_routing_chain(boundary_present=boundary_present)):
        response = await _json_response(
            is_async=is_async,
            shape=shape,
            token=True,
            padding=2 * _CAP,
        )
    assert response.status_code == 413
    assert response.content == _OVER_CAP_BODY


@_TRANSPORTS
@pytest.mark.parametrize(
    ("shape", "boundary_present", "padding"),
    [
        pytest.param("routed", False, 0, id="view-local-routed-within-cap"),
        pytest.param("routed", True, 0, id="chain-routed-within-cap"),
        pytest.param("strict-routed", False, 0, id="view-local-strict-routed-within-cap"),
        pytest.param("strict-routed", True, 0, id="chain-strict-routed-within-cap"),
        pytest.param("strict-routed", False, 2 * _CAP, id="view-local-strict-routed-over-cap"),
    ],
)
async def test_a_wrapper_routing_to_another_mount_serves_a_body_its_applied_caps_admit(
    shape: str,
    *,
    is_async: bool,
    boundary_present: bool,
    padding: int,
) -> None:
    """A body within both caps is served in every arrangement, and one between them by one.

    The view-local arrangement measures only the dispatched mount, so ``strict-routed``
    (dispatching the ``8 * _CAP`` mount) serves a ``2 * _CAP`` body there.
    """
    with _mounted(_routing_chain(boundary_present=boundary_present)):
        response = await _json_response(
            is_async=is_async,
            shape=shape,
            token=True,
            padding=padding,
        )
    _assert_success(response)


@_TRANSPORTS
@pytest.mark.parametrize("rewrite", ["decorated", "process-view"])
@pytest.mark.parametrize("boundary_present", [False, True], ids=["view-local", "chain"])
async def test_a_mount_reads_the_url_arguments_its_callback_was_called_with(
    rewrite: str,
    *,
    is_async: bool,
    boundary_present: bool,
) -> None:
    """``self.kwargs`` is what the callback received, whoever changed what the route matched.

    The boundary middleware sets its view up before a decorator or a later
    ``process_view`` turns the matched segment into ``tenant``, so the callback
    dispatches a fresh view set up with the changed arguments, as it does without that
    middleware. The context hook runs once in every row.
    """
    _ARGUMENTS_READ.clear()
    chain = _routing_chain(boundary_present=boundary_present)
    with _mounted([*chain, f"{__name__}.TenantArgumentMiddleware"]):
        response = await _json_response(is_async=is_async, shape=f"{rewrite}/acme", token=True)
    _assert_success(response)
    assert _ARGUMENTS_READ == [((), {"tenant": "tenant:acme"})]


@_TRANSPORTS
@pytest.mark.parametrize(
    ("shape", "passed"),
    [
        pytest.param("member/gold", _Tier.GOLD, id="equal-member"),
        pytest.param("positional/acme", "tenant:acme", id="positional"),
    ],
)
@pytest.mark.parametrize("boundary_present", [False, True], ids=["view-local", "chain"])
async def test_a_mount_reads_the_objects_passed_to_its_callback(
    shape: str,
    passed: str,
    *,
    is_async: bool,
    boundary_present: bool,
) -> None:
    """The view holds the object the callback received, not an equal one the route matched.

    A ``TextChoices`` member equals the segment it replaces and carries a label the
    segment lacks. An unnamed route group reaches the view through ``self.args``.
    """
    _ARGUMENTS_READ.clear()
    with _mounted(_routing_chain(boundary_present=boundary_present)):
        response = await _json_response(is_async=is_async, shape=shape, token=True)
    _assert_success(response)
    [(args, kwargs)] = _ARGUMENTS_READ
    [read] = [*args, *kwargs.values()]
    assert type(read) is type(passed)
    assert read == passed


@_TRANSPORTS
@pytest.mark.parametrize("boundary_present", [False, True], ids=["view-local", "chain"])
async def test_a_lazy_url_argument_is_not_evaluated_before_the_view_reads_it(
    *,
    is_async: bool,
    boundary_present: bool,
) -> None:
    """A decorator's lazy argument reaches a view that never reads it unevaluated.

    Evaluating it would cost the request the lookup behind it, and on the async view a
    query there is refused outright.
    """
    _ARGUMENTS_READ.clear()
    _EVALUATED.clear()
    with _mounted(_routing_chain(boundary_present=boundary_present)):
        response = await _json_response(is_async=is_async, shape="lazy/acme", token=True)
    _assert_success(response)
    assert _EVALUATED == []
    [(_, kwargs)] = _ARGUMENTS_READ
    assert type(kwargs["slug"]) is SimpleLazyObject


@pytest.mark.parametrize("route", list(_MARKED_ROUTES))
def test_a_marked_callback_the_middleware_cannot_build_is_declined_not_crashed(
    route: str,
) -> None:
    """The boundary marker is a claim, not a guarantee that a view instance is behind it.

    Running the boundary needs ``view_class`` and ``view_initkwargs`` as well;
    reading them off the marker alone turns a callback carrying one and not the
    rest into an unhandled exception inside ``process_view``. The three routes are
    three ways ``middleware/request_body.py::_package_view_instance`` decides no:
    absent bookkeeping, bookkeeping of the wrong shape to splat, and a callable
    ``view_class`` that is not a class. Each is declined and the request reaches
    its own callback rather than a 500.
    """
    with _mounted([_BOUNDARY_ENTRY, _STOCK_CSRF_ENTRY]):
        response = Client().get(f"/graphql-chain/marked-{route}/")

    assert response.status_code == 200
    assert response.content == _MARKED_ROUTES[route](RequestFactory().get("/")).content


@pytest.mark.parametrize(
    ("is_async", "view_class"),
    [
        pytest.param(False, DjangoGraphQLView, id="sync"),
        pytest.param(True, AsyncDjangoGraphQLView, id="async"),
    ],
)
async def test_a_schema_mount_is_declined_and_refuses_an_oversize_body_as_the_real_route(
    view_class: type[DjangoGraphQLView | AsyncDjangoGraphQLView],
    *,
    is_async: bool,
) -> None:
    """``graphql_client.py::SchemaMount`` routes stay view-local fallbacks under the full chain.

    The ``functools.wraps`` copy carries the marker, the real ``view_class`` and an empty
    ``view_initkwargs``, so ``middleware/request_body.py::_package_view_instance`` cannot
    build the class and declines it; the view it builds per request still refuses a body
    over the cap with the status the recognized ``as_view`` route gives.
    """
    callback = vars(_MOUNT.urlpatterns[int(is_async)].callback)
    assert callback[_BOUNDARY_MARKER] is not None
    assert callback["view_class"] is view_class
    assert callback["view_initkwargs"] == {}
    assert _package_view_instance(_MOUNT.urlpatterns[int(is_async)].callback) is None
    cap = {"MAX_REQUEST_BODY_BYTES": _CAP}
    with (
        _mounted([_BOUNDARY_ENTRY, _STOCK_CSRF_ENTRY]),
        _MOUNT.serving(DjangoSchema(query=_Query), DJANGO_STRAWBERRY_FRAMEWORK=cap),
    ):
        mounted = await _json_response(
            is_async=is_async,
            shape="mount",
            token=True,
            padding=2 * _CAP,
        )
        real = await _json_response(is_async=is_async, token=True, padding=2 * _CAP)
    assert mounted.status_code == real.status_code == 413
