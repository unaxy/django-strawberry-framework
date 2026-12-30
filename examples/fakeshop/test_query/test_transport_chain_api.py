"""Live HTTP tests for configured middleware policies and GraphQL callback fallbacks.

They also pin that a resolver's context request is the boundary middleware's current request
while the operation runs, that a request the resolver dispatches in-process leaves it current
whether that request answers, raises or is cancelled, that the middleware clears it
afterwards, that a mount the resolver calls under ``csrf_protect`` measures its own
request before CSRF reads it, and that a mount reads the URL arguments its callback was
called with, a lazy one unevaluated.

One set of rows counts what a request costs behind the boundary entry, on either server and
either view, beside a middleware of one transport only and with the entry listed twice: one
view set up, one CSRF check, and no parse of a form over the cap. The rest hold what a
project may do around a mount: call it twice, serve it in a task or thread of its own, call a
second mount before or after it, dispatch another mount behind its attributes, wrap it in an
object that forwards them, exempt it from CSRF, keep the token in the session,
dispatch its view twice, or refuse from the context hook. A form of another encoding is
refused before the CSRF entry parses it. Two overlapping requests never read each other's boundary.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import json
import threading
from collections.abc import Awaitable, Callable, Coroutine, Generator, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import IO, Generic, NamedTuple, NoReturn, TypeVar

import pytest
import strawberry
from asgiref.sync import markcoroutinefunction
from cross_web import HTTPException
from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.core.files.uploadhandler import MemoryFileUploadHandler
from django.db.models import TextChoices
from django.http import HttpRequest, HttpResponse, HttpResponseBase, HttpResponseForbidden
from django.middleware.csrf import CSRF_SESSION_KEY, CsrfViewMiddleware, get_token
from django.test import (
    AsyncClient,
    AsyncRequestFactory,
    Client,
    RequestFactory,
    override_settings,
)
from django.test.client import encode_multipart
from django.urls import URLPattern, path, re_path, resolve
from django.utils.decorators import async_only_middleware, sync_only_middleware
from django.utils.deprecation import MiddlewareMixin
from django.utils.functional import SimpleLazyObject
from django.views.decorators.csrf import csrf_exempt, csrf_protect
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
    read_attr,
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
#: The path of every request a recording mount set a view up for.
_SETUPS: list[str] = []
#: What a wrapper's other call answered: its first of two, or a second mount's.
_WRAPPER_CALLS: list[int] = []
#: How long a held request, or the test waiting for it, may wait before the row fails.
_HOLD_SECONDS = 20


class _Hold:
    """Where one request waits, on an event loop or in a thread, until the test releases it.

    ``headers`` are what a request sends to be held there.
    """

    def __init__(self, headers: Mapping[str, str]) -> None:
        self.headers = headers
        self._arrived, self._released = threading.Event(), threading.Event()

    def reset(self) -> None:
        """Forget the last row's request."""
        self._arrived.clear()
        self._released.clear()

    def wait(self) -> None:
        """Hold the calling request."""
        self._arrived.set()
        assert self._released.wait(_HOLD_SECONDS), "the test never released the request"

    async def arrival(self) -> None:
        """Wait for a request to be held."""
        arrived = await asyncio.to_thread(self._arrived.wait, _HOLD_SECONDS)
        assert arrived, "no request was held"

    def release(self) -> None:
        """Let the held request go on."""
        self._released.set()


#: Between the boundary entry's hook and the CSRF entry's, and inside the operation.
_HOOK_HOLD, _OPERATION_HOLD = _Hold({"X-Hold": "1"}), _Hold({})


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


def _upload_body(*, oversized: bool, query: str = "{ ping }") -> bytes:
    """A multipart operation on one side of ``_CAP``."""
    body = encode_multipart(
        _BOUNDARY,
        {
            "operations": json.dumps({"query": query}),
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


def _protected_status(url: str, *, oversized: bool, token: bool) -> int:
    """Call the sync mount at ``url`` under ``csrf_protect`` with an upload of its own."""
    request = _in_process_upload(RequestFactory(), url, oversized=oversized, token=token)
    response = object_result(csrf_protect(resolve(url).func), request)
    return require_instance(response, HttpResponse).status_code


async def _protected_async_status(url: str, *, oversized: bool, token: bool) -> int:
    """The async twin of :func:`_protected_status`, over an async mount."""
    request = _in_process_upload(AsyncRequestFactory(), url, oversized=oversized, token=token)
    answer = object_result(csrf_protect(resolve(url).func), request)
    return require_instance(await require(answer, is_awaitable), HttpResponse).status_code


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
        return _protected_status(url, oversized=oversized, token=token)

    @strawberry.field
    async def protected_async_upload(self, *, oversized: bool, token: bool) -> int:
        """The async twin of ``protected_upload``, over the async mount."""
        url = _path(is_async=True, shape="marked")
        return await _protected_async_status(url, oversized=oversized, token=token)

    @strawberry.field
    def request_is_current(self, info: strawberry.Info[StrawberryDjangoContext, object]) -> bool:
        return _boundary_middleware_request.get() is info.context.request

    @strawberry.field
    def held(self) -> str:
        """Wait inside the operation, in the thread the request runs in."""
        _OPERATION_HOLD.wait()
        return "released"

    @strawberry.field
    async def held_async(self) -> str:
        """Wait inside the operation, leaving the event loop free."""
        await asyncio.to_thread(_OPERATION_HOLD.wait)
        return "released"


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


_AnswerT = TypeVar("_AnswerT")


class _Forwarding(Generic[_AnswerT]):
    """Stand for a mount and answer its attributes, as a ``wrapt`` decorator's object does."""

    def __init__(self, mount: Callable[[HttpRequest], _AnswerT]) -> None:
        self._mount = mount

    def __call__(self, request: HttpRequest) -> _AnswerT:
        return self._mount(request)

    def __getattr__(self, name: str) -> object:
        return read_attr(self._mount, name)


_SyncMount = Callable[[HttpRequest], HttpResponseBase]
_AsyncMount = Callable[[HttpRequest], Awaitable[HttpResponseBase]]


class _Upload(NamedTuple):
    """The form a wrapper sends a second mount."""

    oversized: bool
    token: bool

    def sync_status(self) -> int:
        """What the capped sync mount answers it."""
        url = _path(is_async=False, shape="marked")
        return _protected_status(url, oversized=self.oversized, token=self.token)

    async def async_status(self) -> int:
        """What the capped async mount answers it."""
        url = _path(is_async=True, shape="marked")
        return await _protected_async_status(url, oversized=self.oversized, token=self.token)


#: Each second upload, by the last word of its wrapper's route.
_SECOND_UPLOADS = {
    "oversized": _Upload(oversized=True, token=True),
    "tokenless": _Upload(oversized=False, token=False),
}


def _twice_sync(mount: _SyncMount) -> _SyncMount:
    """Call the mount two times with the one request, and answer the second."""

    @functools.wraps(mount)
    def called(request: HttpRequest) -> HttpResponseBase:
        _WRAPPER_CALLS.append(mount(request).status_code)
        return mount(request)

    return called


def _twice_async(
    mount: _AsyncMount,
) -> Callable[[HttpRequest], Coroutine[object, object, HttpResponseBase]]:
    """The async twin of :func:`_twice_sync`."""

    @functools.wraps(mount)
    async def called(request: HttpRequest) -> HttpResponseBase:
        first = await mount(request)
        _WRAPPER_CALLS.append(first.status_code)
        return await mount(request)

    return called


def _detached_sync(mount: _SyncMount, upload: _Upload) -> _SyncMount:
    """Serve the mount in a thread with a copy of the context, then call a second mount."""

    @functools.wraps(mount)
    def detached(request: HttpRequest) -> HttpResponseBase:
        with ThreadPoolExecutor(max_workers=1) as pool:
            answer = pool.submit(contextvars.copy_context().run, mount, request).result()
        _WRAPPER_CALLS.append(upload.sync_status())
        return answer

    return detached


def _detached_async(
    mount: _AsyncMount,
    upload: _Upload,
) -> Callable[[HttpRequest], Coroutine[object, object, HttpResponseBase]]:
    """Serve the mount in a task of its own, as a timeout does, then call a second mount."""

    @functools.wraps(mount)
    async def detached(request: HttpRequest) -> HttpResponseBase:
        async def served() -> HttpResponseBase:
            return await mount(request)

        answer = await asyncio.create_task(served())
        _WRAPPER_CALLS.append(await upload.async_status())
        return answer

    return detached


def _preceded_sync(mount: _SyncMount, upload: _Upload) -> _SyncMount:
    """Call a second mount before the wrapped one takes the request."""

    @functools.wraps(mount)
    def preceded(request: HttpRequest) -> HttpResponseBase:
        _WRAPPER_CALLS.append(upload.sync_status())
        return mount(request)

    return preceded


def _preceded_async(
    mount: _AsyncMount,
    upload: _Upload,
) -> Callable[[HttpRequest], Coroutine[object, object, HttpResponseBase]]:
    """The async twin of :func:`_preceded_sync`."""

    @functools.wraps(mount)
    async def preceded(request: HttpRequest) -> HttpResponseBase:
        _WRAPPER_CALLS.append(await upload.async_status())
        return await mount(request)

    return preceded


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


class _RecordingView(DjangoGraphQLView[object, None]):
    """A mount that records every view set up for a request."""

    @override
    def setup(self, request: HttpRequest, *args: object, **kwargs: object) -> None:
        super().setup(request, *args, **kwargs)
        _SETUPS.append(request.path)


class _AsyncRecordingView(AsyncDjangoGraphQLView[object, None]):
    """The async twin of :class:`_RecordingView`."""

    @override
    def setup(self, request: HttpRequest, *args: object, **kwargs: object) -> None:
        super().setup(request, *args, **kwargs)
        _SETUPS.append(request.path)


class _RepeatingView(DjangoGraphQLView[object, None]):
    """A mount whose view answers with its second dispatch of the request, as a retry does."""

    @override
    def dispatch(self, request: HttpRequest, *args: object, **kwargs: object) -> HttpResponseBase:
        _ = super().dispatch(request, *args, **kwargs)
        return super().dispatch(request, *args, **kwargs)


class _AsyncRepeatingView(AsyncDjangoGraphQLView[object, None]):
    """The async twin of :class:`_RepeatingView`."""

    @override
    async def dispatch(
        self,
        request: HttpRequest,
        *args: object,
        **kwargs: object,
    ) -> HttpResponseBase:
        _ = await super().dispatch(request, *args, **kwargs)
        return await super().dispatch(request, *args, **kwargs)


#: The cap ``setup`` gives the first view of a request, then the second.
_NARROWING_CAPS = (8 * _CAP, _CAP)


class _NarrowingView(_RecordingView):
    """A mount whose second view of a request has the narrower cap."""

    @override
    def setup(self, request: HttpRequest, *args: object, **kwargs: object) -> None:
        super().setup(request, *args, **kwargs)
        self.max_request_body_bytes = _NARROWING_CAPS[len(_SETUPS) - 1]


class _AsyncNarrowingView(_AsyncRecordingView):
    """The async twin of :class:`_NarrowingView`."""

    @override
    def setup(self, request: HttpRequest, *args: object, **kwargs: object) -> None:
        super().setup(request, *args, **kwargs)
        self.max_request_body_bytes = _NARROWING_CAPS[len(_SETUPS) - 1]


def _refuse_with_a_token(request: HttpRequest) -> NoReturn:
    """Ask for the CSRF token, then refuse the operation."""
    _ = get_token(request)
    raise HTTPException(418, "the context hook refused the operation")


class _RefusingView(DjangoGraphQLView[object, None]):
    """A mount whose context hook refuses every operation."""

    @override
    def get_context(self, request: HttpRequest, response: HttpResponse) -> NoReturn:
        _refuse_with_a_token(request)


class _AsyncRefusingView(AsyncDjangoGraphQLView[object, None]):
    """The async twin of :class:`_RefusingView`."""

    @override
    async def get_context(self, request: HttpRequest, response: HttpResponse) -> NoReturn:
        _refuse_with_a_token(request)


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


class RecordingPolicyMiddleware(CsrfViewMiddleware):
    """A project's own CSRF class, recording each request it checks and deciding as Django does."""

    @override
    def process_view(
        self,
        request: HttpRequest,
        callback: Callable[..., HttpResponseBase],
        callback_args: tuple[object, ...],
        callback_kwargs: dict[str, object],
    ) -> HttpResponseForbidden | None:
        if not getattr(callback, "csrf_exempt", False):
            _POLICY_CALLS.append(request.path)
        return super().process_view(request, callback, callback_args, callback_kwargs)


class HoldMiddleware(MiddlewareMixin):
    """Hold a request that asks for it, once every ``process_view`` listed earlier has run."""

    async def process_view(
        self,
        request: HttpRequest,
        _callback: Callable[..., HttpResponseBase],
        _callback_args: tuple[object, ...],
        _callback_kwargs: dict[str, object],
    ) -> None:
        if "X-Hold" in request.headers:
            await asyncio.to_thread(_HOOK_HOLD.wait)


@sync_only_middleware
def sync_only(get_response: _SyncMount) -> _SyncMount:
    """A project middleware written for the sync chain alone."""

    def middleware(request: HttpRequest) -> HttpResponseBase:
        return get_response(request)

    return middleware


@async_only_middleware
def async_only(
    get_response: _AsyncMount,
) -> Callable[[HttpRequest], Coroutine[object, object, HttpResponseBase]]:
    """A project middleware written for the async chain alone."""

    async def middleware(request: HttpRequest) -> HttpResponseBase:
        return await get_response(request)

    return middleware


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
    sync_recorded = _RecordingView.as_view(
        schema=schema,
        max_request_body_bytes=_CAP,
        multipart_uploads_enabled=True,
    )
    async_recorded = _AsyncRecordingView.as_view(
        schema=schema,
        max_request_body_bytes=_CAP,
        multipart_uploads_enabled=True,
    )
    urlpatterns[:] = [
        path("graphql-chain/sync-marked/", sync_callback),
        path("graphql-chain/async-marked/", async_callback),
        path("graphql-chain/sync-routed/", _routed_sync(sync_lax, sync_callback)),
        path("graphql-chain/async-routed/", _routed_async(async_lax, async_callback)),
        path("graphql-chain/sync-strict-routed/", _routed_sync(sync_callback, sync_lax)),
        path("graphql-chain/async-strict-routed/", _routed_async(async_callback, async_lax)),
        path("graphql-chain/sync-partial/", _partial_sync(sync_callback)),
        path("graphql-chain/async-partial/", _partial_async(async_callback)),
        path("graphql-chain/sync-forwarded/", _Forwarding(sync_callback)),
        path("graphql-chain/async-forwarded/", markcoroutinefunction(_Forwarding(async_callback))),
        path("graphql-chain/sync-recorded/", sync_recorded),
        path("graphql-chain/async-recorded/", async_recorded),
        path("graphql-chain/sync-exempt/", csrf_exempt(sync_callback)),
        path("graphql-chain/async-exempt/", csrf_exempt(async_callback)),
        path("graphql-chain/sync-refusing/", _RefusingView.as_view(schema=schema)),
        path("graphql-chain/async-refusing/", _AsyncRefusingView.as_view(schema=schema)),
        path(
            "graphql-chain/sync-repeating/",
            _RepeatingView.as_view(schema=schema, max_request_body_bytes=_CAP),
        ),
        path(
            "graphql-chain/async-repeating/",
            _AsyncRepeatingView.as_view(schema=schema, max_request_body_bytes=_CAP),
        ),
        path("graphql-chain/sync-twice/", _twice_sync(_NarrowingView.as_view(schema=schema))),
        path(
            "graphql-chain/async-twice/",
            _twice_async(_AsyncNarrowingView.as_view(schema=schema)),
        ),
        *(
            path(f"graphql-chain/{color}-{order}-{name}/", wrapped)
            for name, upload in _SECOND_UPLOADS.items()
            for color, order, wrapped in (
                ("sync", "detached", _detached_sync(sync_callback, upload)),
                ("async", "detached", _detached_async(async_callback, upload)),
                ("sync", "preceded", _preceded_sync(sync_callback, upload)),
                ("async", "preceded", _preceded_async(async_callback, upload)),
            )
        ),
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
    _SETUPS.clear()
    _WRAPPER_CALLS.clear()
    _HOOK_HOLD.reset()
    _OPERATION_HOLD.reset()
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


async def _upload_response(
    url: str,
    *,
    is_async_server: bool,
    oversized: bool = False,
    token: bool = True,
    query: str = "{ ping }",
    headers: Mapping[str, str] | None = None,
    session: SessionStore | None = None,
    charset: str | None = None,
) -> HttpResponse:
    """Post a form through one server's handler, a thread serving the sync one.

    The CSRF secret is in the cookie, and in ``session`` where one is given.
    """
    csrf_token = get_token(RequestFactory().get(url))
    client = (AsyncClient if is_async_server else Client)(enforce_csrf_checks=True)
    client.cookies["csrftoken"] = csrf_token
    if session is not None:
        session[CSRF_SESSION_KEY] = csrf_token
        session.save()
        client.cookies["sessionid"] = str(session.session_key)
    sent = {**(headers or {}), **({"X-CSRFToken": csrf_token} if token else {})}
    body = _upload_body(oversized=oversized, query=query)
    content_type = f"multipart/form-data; boundary={_BOUNDARY}"
    if charset is not None:
        content_type += f"; charset={charset}"
    if isinstance(client, AsyncClient):
        # raw-envelope exemption: multipart framing, token headers and declared body size.
        response = await client.generic(
            "POST",
            url,
            data=body,
            content_type=content_type,
            headers=sent,
        )
    else:
        response = await asyncio.to_thread(
            client.generic,
            "POST",
            url,
            data=body,
            content_type=content_type,
            headers=sent,
        )
    assert isinstance(response, HttpResponse)
    return response


async def _multipart_response(*, is_async: bool, shape: str, oversized: bool) -> HttpResponse:
    url = _path(is_async=is_async, shape=shape)
    return await _upload_response(url, is_async_server=is_async, oversized=oversized)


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


@_TRANSPORTS
async def test_the_configured_policy_decides_behind_a_forwarding_wrapper(
    *,
    is_async: bool,
) -> None:
    """A wrapper object that forwards attributes leaves the project's CSRF class in charge.

    Django reads the callback's ``csrf_exempt`` through the wrapper, so the boundary reads its
    own marks the same way. The form over the cap is still refused unparsed.
    """
    with _mounted([_BOUNDARY_ENTRY, f"{__name__}.ProjectPolicyMiddleware"]):
        refused = await _multipart_response(is_async=is_async, shape="forwarded", oversized=False)
        over = await _multipart_response(is_async=is_async, shape="forwarded", oversized=True)
        parses, checked = list(_UPLOAD_CALLS), list(_POLICY_CALLS)
    assert refused.content == b"project policy refused the operation"
    assert over.content == _OVER_CAP_BODY
    assert parses == []
    assert checked == [_path(is_async=is_async, shape="forwarded")]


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


class _Counted(NamedTuple):
    """What one or more requests came to: the last status, and how often each step ran."""

    status: int
    parses: int
    checks: int
    setups: int


def _counted(response: HttpResponse) -> _Counted:
    """Count the steps recorded since the mounts were made."""
    return _Counted(
        status=response.status_code,
        parses=len(_UPLOAD_CALLS),
        checks=len(_POLICY_CALLS),
        setups=len(_SETUPS),
    )


_SERVERS = pytest.mark.parametrize(
    "is_async_server",
    [False, True],
    ids=["wsgi", "asgi"],
)
_RECORDING_ENTRY = f"{__name__}.RecordingPolicyMiddleware"
_SYNC_ONLY = f"{__name__}.sync_only"
_ASYNC_ONLY = f"{__name__}.async_only"


@pytest.mark.parametrize(
    ("oversized", "token", "expected"),
    [
        pytest.param(False, True, _Counted(200, parses=1, checks=1, setups=1), id="served"),
        pytest.param(False, False, _Counted(403, parses=1, checks=1, setups=1), id="tokenless"),
        pytest.param(True, True, _Counted(413, parses=0, checks=0, setups=1), id="oversized"),
    ],
)
@_TRANSPORTS
@_SERVERS
@pytest.mark.parametrize(
    "chain",
    [
        pytest.param([_BOUNDARY_ENTRY, _RECORDING_ENTRY], id="plain"),
        pytest.param([_BOUNDARY_ENTRY, _BOUNDARY_ENTRY, _RECORDING_ENTRY], id="listed-twice"),
        pytest.param([_SYNC_ONLY, _BOUNDARY_ENTRY, _RECORDING_ENTRY], id="sync-only-first"),
        pytest.param([_BOUNDARY_ENTRY, _SYNC_ONLY, _RECORDING_ENTRY], id="sync-only-between"),
        pytest.param([_BOUNDARY_ENTRY, _RECORDING_ENTRY, _SYNC_ONLY], id="sync-only-last"),
        pytest.param([_ASYNC_ONLY, _BOUNDARY_ENTRY, _RECORDING_ENTRY], id="async-only-first"),
        pytest.param([_BOUNDARY_ENTRY, _ASYNC_ONLY, _RECORDING_ENTRY], id="async-only-between"),
        pytest.param([_BOUNDARY_ENTRY, _RECORDING_ENTRY, _ASYNC_ONLY], id="async-only-last"),
    ],
)
async def test_a_request_behind_the_boundary_is_set_up_and_checked_once(
    chain: list[str],
    expected: _Counted,
    *,
    is_async_server: bool,
    is_async: bool,
    oversized: bool,
    token: bool,
) -> None:
    """One view, one CSRF check by the project's class, and no parse of a form over the cap.

    A middleware of the other transport makes Django hand the rest of the chain to another
    thread or loop, and a second boundary entry finds the first one's result.
    """
    with _mounted(chain):
        response = await _upload_response(
            _path(is_async=is_async, shape="recorded"),
            is_async_server=is_async_server,
            oversized=oversized,
            token=token,
        )
        counted = _counted(response)
    assert counted == expected


@_TRANSPORTS
@_SERVERS
async def test_a_form_of_another_encoding_is_refused_before_csrf_parses_it(
    *,
    is_async_server: bool,
    is_async: bool,
) -> None:
    """The boundary entry judges the encoding too, so a tokenless Latin-1 form is ``400``.

    Were only the view to judge it, the CSRF entry would parse the form first and answer
    ``403``. The same form without the charset is the ``tokenless`` row of
    ``test_a_request_behind_the_boundary_is_set_up_and_checked_once``.
    """
    with _mounted([_BOUNDARY_ENTRY, _RECORDING_ENTRY]):
        response = await _upload_response(
            _path(is_async=is_async, shape="recorded"),
            is_async_server=is_async_server,
            token=False,
            charset="iso-8859-1",
        )
        counted = _counted(response)
    assert counted == _Counted(400, parses=0, checks=0, setups=1)


@_TRANSPORTS
@pytest.mark.parametrize(
    ("padding", "status"),
    [pytest.param(0, 200, id="within-cap"), pytest.param(2 * _CAP, 413, id="over-cap")],
)
async def test_a_body_dispatched_twice_is_refused_twice(
    padding: int,
    status: int,
    *,
    is_async: bool,
) -> None:
    """A view that dispatches one request twice refuses an over-cap body both times.

    Only a body that passed is not measured again, so the second dispatch never serves what
    the first one refused.
    """
    with _mounted([]):
        response = await _json_response(
            is_async=is_async,
            shape="repeating",
            token=True,
            padding=padding,
        )
    assert response.status_code == status


@_TRANSPORTS
async def test_a_mount_called_twice_applies_the_second_views_own_cap(*, is_async: bool) -> None:
    """The view the chain prepared serves one call; the next builds and measures its own.

    The first view admits this body and the second, set up with the narrower cap, does not.
    The one CSRF check the chain made stands for both.
    """
    with _mounted([_BOUNDARY_ENTRY, _RECORDING_ENTRY]):
        response = await _json_response(
            is_async=is_async,
            shape="twice",
            token=True,
            padding=2 * _CAP,
        )
        counted, first = _counted(response), list(_WRAPPER_CALLS)
    assert first == [200]
    assert counted == _Counted(413, parses=0, checks=1, setups=2)


@_TRANSPORTS
@pytest.mark.parametrize(
    ("upload", "status", "parses"),
    [
        pytest.param("oversized", 413, 1, id="oversized"),
        pytest.param("tokenless", 403, 2, id="tokenless"),
    ],
)
async def test_a_second_mount_called_after_a_detached_one_measures_before_csrf(
    upload: str,
    status: int,
    parses: int,
    *,
    is_async: bool,
) -> None:
    """Taking the request ends the chain's claim, whatever task or thread takes it.

    A project's timeout serves the mount in a task or thread of its own, whose context
    changes never reach the wrapper. A second mount the wrapper then calls under
    ``csrf_protect`` still refuses an oversized form unparsed: the only parse is the
    outer request's.
    """
    with _mounted([_BOUNDARY_ENTRY, _STOCK_CSRF_ENTRY]):
        response = await _multipart_response(
            is_async=is_async,
            shape=f"detached-{upload}",
            oversized=False,
        )
        second, parsed = list(_WRAPPER_CALLS), len(_UPLOAD_CALLS)
    _assert_success(response)
    assert second == [status]
    assert parsed == parses


@_TRANSPORTS
@pytest.mark.parametrize(
    ("upload", "status"),
    [pytest.param("oversized", 413), pytest.param("tokenless", 403)],
)
async def test_a_second_mount_called_before_the_wrapped_one_refuses_its_own_request(
    upload: str,
    status: int,
    *,
    is_async: bool,
) -> None:
    """A second mount called first applies its cap and its token check, and the outer one serves."""
    with _mounted([_BOUNDARY_ENTRY, _STOCK_CSRF_ENTRY]):
        response = await _multipart_response(
            is_async=is_async,
            shape=f"preceded-{upload}",
            oversized=False,
        )
        second = list(_WRAPPER_CALLS)
    _assert_success(response)
    assert second == [status]


@pytest.mark.parametrize(
    (
        "shape",
        "oversized",
        "token",
        "expected",
    ),
    [
        pytest.param("marked", True, True, _Counted(413, 1, 1, 0), id="oversized"),
        pytest.param("partial", True, True, _Counted(413, 1, 1, 0), id="oversized-unrecognized"),
        pytest.param("marked", False, False, _Counted(403, 2, 2, 0), id="tokenless"),
    ],
)
@pytest.mark.parametrize(
    (
        "is_async_server",
        "is_async",
        "query",
        "hold",
    ),
    [
        pytest.param(False, False, "{ ping }", _HOOK_HOLD, id="wsgi-sync-between-hooks"),
        pytest.param(False, True, "{ ping }", _HOOK_HOLD, id="wsgi-async-between-hooks"),
        pytest.param(True, False, "{ ping }", _HOOK_HOLD, id="asgi-sync-between-hooks"),
        pytest.param(True, True, "{ ping }", _HOOK_HOLD, id="asgi-async-between-hooks"),
        pytest.param(False, False, "{ held }", _OPERATION_HOLD, id="wsgi-sync-operation"),
        pytest.param(False, True, "{ heldAsync }", _OPERATION_HOLD, id="wsgi-async-operation"),
        pytest.param(True, True, "{ heldAsync }", _OPERATION_HOLD, id="asgi-async-operation"),
    ],
)
async def test_overlapping_requests_never_read_each_others_boundary(
    shape: str,
    query: str,
    hold: _Hold,
    expected: _Counted,
    *,
    oversized: bool,
    token: bool,
    is_async_server: bool,
    is_async: bool,
) -> None:
    """A request held between two hooks, or in its operation, neither lends nor loses its result.

    The second request runs whole while the first is held: an oversized form is refused
    unparsed and a tokenless one by CSRF, so the counts beyond the second request's own are
    the first one's single parse and its single check by the project's class.
    """
    with _mounted([_BOUNDARY_ENTRY, f"{__name__}.HoldMiddleware", _RECORDING_ENTRY]):
        held = asyncio.create_task(
            _upload_response(
                _path(is_async=is_async, shape="marked"),
                is_async_server=is_async_server,
                query=query,
                headers=hold.headers,
            ),
        )
        try:
            await hold.arrival()
            second = await _upload_response(
                _path(is_async=is_async, shape=shape),
                is_async_server=is_async_server,
                oversized=oversized,
                token=token,
            )
        finally:
            hold.release()
        first = await held
        counted = _counted(second)
    assert first.status_code == 200
    assert counted == expected


@pytest.mark.parametrize(
    ("is_async_server", "is_async", "query"),
    [
        pytest.param(False, False, "{ held }", id="wsgi-sync"),
        pytest.param(False, True, "{ heldAsync }", id="wsgi-async"),
        pytest.param(True, True, "{ heldAsync }", id="asgi-async"),
    ],
)
async def test_a_request_resumed_while_another_runs_keeps_its_own_boundary(
    query: str,
    *,
    is_async_server: bool,
    is_async: bool,
) -> None:
    """The first request goes on to its CSRF check while the second one's operation runs.

    The second request started later and its view has taken it, so an answer read from the
    latest request would hand the first one's check to the view's stock class.
    """
    url = _path(is_async=is_async, shape="marked")
    with _mounted([_BOUNDARY_ENTRY, f"{__name__}.HoldMiddleware", _RECORDING_ENTRY]):
        first = asyncio.create_task(
            _upload_response(url, is_async_server=is_async_server, headers=_HOOK_HOLD.headers),
        )
        try:
            await _HOOK_HOLD.arrival()
            second = asyncio.create_task(
                _upload_response(url, is_async_server=is_async_server, query=query),
            )
            await _OPERATION_HOLD.arrival()
            _HOOK_HOLD.release()
            counted = _counted(await first)
        finally:
            _HOOK_HOLD.release()
            _OPERATION_HOLD.release()
        later = await second
    assert counted == _Counted(200, parses=2, checks=2, setups=0)
    assert later.status_code == 200


_EXEMPTED_CHAINS = pytest.mark.parametrize(
    "chain",
    [
        pytest.param([], id="empty"),
        pytest.param([_STOCK_CSRF_ENTRY], id="csrf"),
        pytest.param([_BOUNDARY_ENTRY], id="boundary"),
        pytest.param([_BOUNDARY_ENTRY, _STOCK_CSRF_ENTRY], id="boundary-and-csrf"),
    ],
)


@_TRANSPORTS
@_EXEMPTED_CHAINS
async def test_csrf_exempt_on_the_mount_does_not_turn_the_check_off(
    chain: list[str],
    *,
    is_async: bool,
) -> None:
    """``csrf_exempt(mount)`` in the URLconf exempts nothing, whichever side makes the check.

    Django's decorator copies the mount's own mark over the ``True`` it sets.
    """
    with _mounted(chain):
        response = await _json_response(is_async=is_async, shape="exempt", token=False)
    assert response.status_code == 403
    assert response.content == b"project token check refused the operation"


@_TRANSPORTS
@_EXEMPTED_CHAINS
async def test_a_csrf_exempt_mount_serves_a_tokened_request(
    chain: list[str],
    *,
    is_async: bool,
) -> None:
    """The check behind ``csrf_exempt`` is a check, not a blanket refusal."""
    with _mounted(chain):
        response = await _json_response(is_async=is_async, shape="exempt", token=True)
    _assert_success(response)


@_TRANSPORTS
@pytest.mark.parametrize(
    "chain",
    [pytest.param([], id="empty"), pytest.param([_BOUNDARY_ENTRY], id="boundary")],
)
async def test_a_hook_refusal_leaves_without_the_token_cookie(
    chain: list[str],
    *,
    is_async: bool,
) -> None:
    """An ``HTTPException`` raised after the view's own check carries no cookie and no ``Vary``.

    The hook asked for the token first, so an answer would have carried both.
    """
    url = _path(is_async=is_async, shape="refusing")
    query = {"query": "{ ping }"}
    with _mounted(chain):
        response = await AsyncClient().get(url, query) if is_async else Client().get(url, query)
    assert response.status_code == 418
    assert response.content == b"the context hook refused the operation"
    assert "csrftoken" not in response.cookies
    assert not response.has_header("Vary")


@pytest.mark.parametrize(
    ("token", "expected"),
    [
        pytest.param(True, _Counted(200, parses=1, checks=1, setups=1), id="tokened"),
        pytest.param(False, _Counted(403, parses=1, checks=1, setups=1), id="tokenless"),
    ],
)
@_TRANSPORTS
@_SERVERS
async def test_the_configured_class_checks_a_token_kept_in_the_session(
    expected: _Counted,
    *,
    is_async_server: bool,
    is_async: bool,
    token: bool,
) -> None:
    """Under ``CSRF_USE_SESSIONS`` the project's class behind the boundary makes the one check.

    Its answer stands on both servers: the view's own stock check has nothing left to do.
    """
    chain = [
        "django.contrib.sessions.middleware.SessionMiddleware",
        _BOUNDARY_ENTRY,
        _RECORDING_ENTRY,
    ]
    with (
        _mounted(chain),
        override_settings(
            SESSION_ENGINE="django.contrib.sessions.backends.signed_cookies",
            CSRF_USE_SESSIONS=True,
        ),
    ):
        response = await _upload_response(
            _path(is_async=is_async, shape="recorded"),
            is_async_server=is_async_server,
            token=token,
            session=SessionStore(),
        )
        counted = _counted(response)
    assert counted == expected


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
