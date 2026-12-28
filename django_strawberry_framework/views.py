"""The package's Django GraphQL HTTP endpoint, declared in the consumer's URLconf.

``DjangoGraphQLView`` and ``AsyncDjangoGraphQLView`` are the package's thin subclasses of
Strawberry's Django views. Mounting one of them in the project's ``urlpatterns`` is what puts
GraphQL HTTP inside Django's real request lifecycle: the whole ``MIDDLEWARE`` stack, the
``ALLOWED_HOSTS`` host check, CSRF, security headers, cache policy, and every
consumer-authored middleware (spec-046 Decision 6)::

    # myproject/urls.py
    from django.urls import path

    from django_strawberry_framework.views import DjangoGraphQLView

    from myproject.schema import schema

    urlpatterns = [
        path("graphql/", DjangoGraphQLView.as_view(schema=schema)),
    ]

HTTP path matching is Django's, and independent of ``routers.py``'s
``websocket_url_pattern``, which governs the WebSocket branch alone.

The module also owns the package's raw-request-body boundary on this path: the cumulative
body cap (spec-046 Decision 7) and the strict UTF-8 wire contract (Decision 9).
``_RequestBodyBoundaryMixin`` holds both, and states what an application-level cap can and
cannot bound (Decision 8). ``_RawBodyRequestAdapter`` hands the sync view the undecoded bytes
the strict decode needs. ``_request_body.py`` measures the body, and is where Django's private
request attributes are read.

The boundary has to run before Django's CSRF check, which parses a multipart form to look for
its token (Decision 18). A deployment gets that order from the middleware chain by installing
``middleware/request_body.py::GraphQLRequestBodyBoundaryMiddleware`` before its own
``CsrfViewMiddleware`` entry. Without it, both views mark their callback exempt from the CSRF
middleware (:func:`_boundary_view`) and run Django's check themselves after the boundary (see
:func:`_run_after_csrf_check`). The exemption is an ORDERING MECHANISM, never a bypass: in
either arrangement every request that gets past the body boundary goes through exactly one
complete CSRF check. ``_boundary_ordering.py`` owns the marks the two sides exchange.

This module is ``channels``-free, and so is everything it imports, so a WSGI-only project can
adopt the endpoint without the soft dependency that ``routers.py::require_channels`` guards.
Tests re-execute this body and upstream's under a simulated ``channels`` absence to keep that
true. Like every other integration surface, these are leaf-module imports and never
package-root exports.
"""

from __future__ import annotations

import codecs
from functools import wraps
from typing import TYPE_CHECKING, Any, TypeVar, overload

from asgiref.sync import sync_to_async
from cross_web import DjangoHTTPRequestAdapter, HTTPException
from django.middleware.csrf import CsrfViewMiddleware
from django.utils.decorators import classonlymethod
from django.views.decorators.csrf import csrf_protect
from strawberry.django.views import AsyncGraphQLView, GraphQLView
from strawberry.http.typevars import Context, RootValue
from typing_extensions import override

from django_strawberry_framework._boundary_ordering import (
    _BOUNDARY_MARKER,
    _CSRF_ORDERING_EXEMPTION,
    clear_boundary_enforced,
    consume_prepared_view,
)
from django_strawberry_framework._json_decode import decode_json
from django_strawberry_framework._request_body import body_exceeds_limit
from django_strawberry_framework.conf import django_setting, max_request_body_bytes_setting
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    is_awaitable,
    is_dict,
    is_list,
    is_str,
    read_attr,
    require,
)
from django_strawberry_framework.utils.typing import is_marked_coroutine_function, object_result

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Coroutine, Mapping

    from cross_web import AsyncHTTPRequestAdapter, SyncHTTPRequestAdapter
    from django.http import HttpRequest, HttpResponseBase
    from strawberry.http.types import QueryParams

    # The three upstream members the boundary mixin extends (each delegates to
    # Strawberry's ``BaseView``); at run time the mixin's base stays ``object`` so it
    # adds nothing to either view's MRO. Declared without a constructor so each view
    # below inherits exactly one.
    class _BoundaryMixinBase:
        """The three upstream members the boundary mixin extends."""

        def parse_json(self, data: str | bytes) -> object:
            """Return upstream's parse of ``data``."""
            return data

        def decode_json(self, data: str | bytes) -> object:
            """Return upstream's decode of ``data``."""
            return data

        def parse_query_params(self, params: QueryParams) -> dict[str, object]:
            """Return upstream's parse of the GET query parameters."""
            return dict(params)
else:
    _BoundaryMixinBase = object

__all__ = ("AsyncDjangoGraphQLView", "DjangoGraphQLView")

#: The response a CSRF-checked ``run`` delegate produces, handed back unchanged.
_ResponseT = TypeVar("_ResponseT")


#: The wire reason for an over-limit body, verbatim from spec-046's Error
#: shapes. Named once so the package tier can import the exact bytes the live
#: tier reads off the response.
_BODY_LIMIT_REASON = "Request body exceeded the configured GraphQL request-body limit."

#: The view-callback attribute Django's ``CsrfViewMiddleware.process_view`` reads.
_CSRF_EXEMPT = "csrf_exempt"

#: The wire reason for a request body the endpoint refuses to read as JSON -
#: ``strawberry.http.base.BaseView.parse_json``'s own literal, reproduced
#: verbatim rather than invented. Identity with upstream is the contract, not a
#: coincidence: a body rejected by the package's strict decode and a body
#: rejected by upstream's ``json.loads`` must be indistinguishable on the wire,
#: so one byte sequence has one interpretation at every hop and no caller can
#: attribute a rejection by message (spec-046 Decision 9). ``__cause__`` is the
#: only discriminator.
#: ``tests/test_views.py::test_the_wire_reason_is_upstreams_own_parse_json_literal``
#: pins this constant against what upstream actually raises, so a message change
#: on either side fails loudly instead of splitting the contract.
_JSON_PARSE_REASON = "Unable to parse request body as JSON"

#: The wire reason for a parsed body that is not a GraphQL-over-HTTP envelope: a
#: JSON scalar, or an array holding a non-object.
_ENVELOPE_REASON = (
    "The GraphQL request body must be a JSON object "
    "(or an array of operations for a batch request)."
)

#: Strawberry's own reason for a multipart body its async parser cannot read, reused
#: for an ``operations`` / ``map`` pair whose file substitution raises one of
#: :data:`_MULTIPART_TRAVERSAL_ERRORS` or leaves a file in place of a batched operation,
#: so all are indistinguishable on the wire. A file the request does not hold, or a path
#: that goes on through an absent object key, is a ``KeyError``, which upstream answers
#: with its own "File(s) missing" ``400``. A field that is not JSON, or parses to no
#: envelope, is refused earlier, by ``parse_json`` and with its reasons.
_MULTIPART_PARSE_REASON = "Unable to parse the multipart body"

#: What ``replace_placeholders_with_files`` raises on a malformed ``operations`` /
#: ``map`` pair: ``.items()`` on a non-mapping, iterating a ``null`` path list,
#: ``.split(".")`` on a non-string path, ``int(key)`` on a non-numeric list index, an
#: out-of-range list index, and its ``copy.deepcopy`` of a document nested past the
#: recursion limit. Upstream catches only ``KeyError`` around that call.
_MULTIPART_TRAVERSAL_ERRORS = (
    AttributeError,
    IndexError,
    RecursionError,
    TypeError,
    ValueError,
)

#: Django's own spelling for a multipart request, as ``HttpRequest.content_type``
#: reports it (the bare media type, with ``boundary=...`` split off into
#: ``content_params``).
_MULTIPART_CONTENT_TYPE = "multipart/form-data"

#: U+FFFD REPLACEMENT CHARACTER, written as an escape to keep this file ASCII.
#: Django decodes non-file multipart fields with ``errors="replace"``, so every
#: byte sequence it could not decode arrives as exactly this character - which is
#: what makes its presence a loss detector rather than a taste judgement.
_REPLACEMENT_CHARACTER = "\ufffd"

#: The canonical name every UTF-8 alias resolves to (``"utf8"``, ``"UTF-8"``,
#: ``"u8"``, ...). Compared against rather than string-matched so an alias the
#: package never heard of is still accepted when Python says it IS UTF-8, and so
#: ``utf-8-sig`` - a *different* codec that would silently eat a BOM Decision 10
#: deliberately refuses - is not mistaken for one.
_UTF8_CODEC_NAME = codecs.lookup("utf-8").name


def _resolved_max_request_body_bytes(value: object) -> int | None:
    """Resolve the per-mount cap: constructor > setting > default.

    ``value`` is the view instance's ``max_request_body_bytes``. ``None`` there means "this
    mount did not override anything", so the ``MAX_REQUEST_BODY_BYTES`` setting, or its own
    default, decides. ``None`` from the *setting* disables the package cap entirely (spec-046
    Decision 7).

    ``0`` is rejected: it is the near-universal "unlimited" spelling elsewhere, yet here it
    would mean "reject every non-empty body".

    The type gate admits the built-in ``int`` EXACTLY, so never ``bool``. A subclass may
    override ``__le__`` to raise, and that exception would escape in place of the promised
    ``ConfigurationError``.

    The message renders the value through ``utils/introspection.py::describe``, because a
    negative integer beyond ``sys.get_int_max_str_digits()`` cannot be formatted: an f-string
    would raise ``ValueError`` from inside the message.
    """
    if value is None:
        value = max_request_body_bytes_setting()
    if value is None:
        return None
    if type(value) is not int or value <= 0:
        raise ConfigurationError(
            f"max_request_body_bytes must be a positive int of bytes or None to disable "
            f"the package request-body cap; got {introspection.describe(value)}.",
        )
    return value


def _declared_content_length(request: HttpRequest) -> int | None:
    """Return the request's declared ``CONTENT_LENGTH`` as an ``int``, or ``None``.

    ``None`` covers every unmeasurable shape: the header is absent, is a
    non-string a hand-built ``META`` carries, or is a string ``int`` refuses with
    ``ValueError``. The caller then measures the body rather than trusting the
    header, the fail-safe direction. A multipart form POST is not measured
    (:func:`_is_multipart_form_post`); Django parses nothing of one whose declared
    length it cannot read.
    """
    declared: object = request.META.get("CONTENT_LENGTH")
    if not is_str(declared):
        return None
    try:
        return int(declared)
    except ValueError:
        return None


def _canonicalizes_to_utf8(encoding: object) -> bool:
    """Whether ``encoding`` names a codec Python canonicalizes to UTF-8.

    ``codecs.lookup`` supplies the answer instead of a name comparison, so every
    UTF-8 alias is accepted (``"utf8"``, ``"U8"``, an alias the package never
    heard of) and only codecs that genuinely canonicalize to UTF-8 are -
    ``utf-8-sig`` is a *different* codec and is refused. A non-string (a
    consumer-set ``request.encoding`` is uncoerced, so ``b"utf-8"`` can arrive),
    an unknown name (``LookupError``) and a name ``codecs`` cannot even search
    for (``ValueError``: an embedded NUL, or a lone surrogate's
    ``UnicodeEncodeError``) all mean "the package cannot prove this is UTF-8",
    which is a rejection.
    """
    if not isinstance(encoding, str):
        return False
    try:
        return codecs.lookup(encoding).name == _UTF8_CODEC_NAME
    except (LookupError, ValueError):
        return False


def _declared_charset_is_unhonourable(request: HttpRequest) -> bool:
    """Whether the request declares a ``charset`` this endpoint will not honour.

    What the client declared about the body's bytes, and whether this endpoint
    will decode with it - named once because the two guards that ask it must keep
    agreeing about what "declared" means, exactly as
    :func:`_is_multipart_form_post` is named once so they cannot drift apart on
    what "multipart" means.

    Absent is not a declaration, so it is honourable by default: the strict decode then
    decides alone, or for a multipart form the encoding Django will use
    (:func:`_form_encoding_is_utf8`). Anything present must canonicalize to
    UTF-8 by :func:`_canonicalizes_to_utf8`, so every alias is accepted while
    ``utf-8-sig`` - a different codec, whose BOM spec-046 Decision 10 refuses - and
    an unknown codec name are not.
    """
    declared = (request.content_params or {}).get("charset")
    return declared is not None and not _canonicalizes_to_utf8(declared)


def _form_encoding_is_utf8(request: HttpRequest) -> bool:
    """Whether Django will decode this form's non-file fields as UTF-8.

    Two INDEPENDENT conditions, both required; neither is a fallback for the other (spec-046
    Decision 17):

    1. **A declared ``charset``, when present, must canonicalize to UTF-8.** Condition 2 does
       not imply it: Django silently ignores a codec name it cannot load, so a request whose
       declaration nobody honoured would pass.
    2. **The encoding Django will actually use** must canonicalize to UTF-8, whatever the
       client declared. It is ``request.encoding or settings.DEFAULT_CHARSET``, the only value
       Django decodes these fields with. Consumer middleware can assign ``request.encoding``
       over a declared ``charset=utf-8``, and a Latin-1 decode never fails, so
       :meth:`_RequestBodyBoundaryMixin._reject_lossy_multipart_control_fields` could not see
       it either.

    A project whose ``DEFAULT_CHARSET`` is not UTF-8 is therefore refused when nothing else
    supplies the encoding, and accepted when the client declares UTF-8, because Django
    promotes that declaration onto ``request.encoding``.

    A per-*part* charset is not consulted, because Django honours one only on a file part.
    """
    if _declared_charset_is_unhonourable(request):
        return False
    return _canonicalizes_to_utf8(request.encoding or str(django_setting("DEFAULT_CHARSET")))


def _is_multipart_form_post(request: HttpRequest) -> bool:
    """Whether Django will hand this request's fields to ``MultiPartParser``.

    Both halves are load-bearing and both are read off
    ``django/http/request.py::HttpRequest._load_post_and_files``: it installs an
    empty ``QueryDict`` without parsing anything unless ``request.method`` is
    ``"POST"``, and only then does a ``multipart/form-data`` content type reach
    ``parse_file_upload``. So a stray multipart ``Content-Type`` on a GET - a
    client reusing a previous request's headers - is not a multipart form at all:
    Django decodes no field, the view reads no body, and refusing it would be the
    package inventing a rejection for bytes nobody parses.

    Naming the discrimination once is also what keeps the cap and the two encoding
    guards from disagreeing about what "multipart" means. Upstream answers ``405`` to every
    method other than GET and POST, so the one shape this excludes from the cap's
    multipart carve-out - a multipart content type on some other method - is a
    request Django parses no form for and Strawberry refuses outright; it is
    counted like any other body, which is the stricter direction.
    """
    return request.method == "POST" and request.content_type == _MULTIPART_CONTENT_TYPE


class _RawBodyRequestAdapter(DjangoHTTPRequestAdapter):
    """Upstream's sync Django request adapter, minus the eager body decode.

    Upstream's sync adapter answers ``request_adapter.body`` with
    ``self.request.body.decode()``, a bare UTF-8 decode inside a *property*. The
    ``UnicodeDecodeError`` it raises escapes ``dispatch``'s ``except HTTPException`` as an
    unhandled ``500``, and ``parse_json`` is never entered with bytes, so its strict decode
    cannot run (spec-046 Decision 9).

    ``request_adapter_class`` is upstream's own per-view seam for the body source: every
    Strawberry integration sets it, and ``strawberry.http.sync_base_view`` reads the body
    through it alone. This subclass overrides that one property to hand over the raw bytes.

    It is scoped to the package view: a consumer who mounts *Strawberry's own* view keeps
    upstream's adapter, which answers ``500`` for a BOM'd UTF-16 / UTF-32 body. Nothing here
    is gated by ``APPLY_UPSTREAM_PATCHES``.

    The async view needs no counterpart: upstream's ``AsyncDjangoHTTPRequestAdapter.get_body``
    already returns ``self.request.body`` untouched, and ``tests/test_views.py`` pins that.
    """

    @property
    @override
    def body(self) -> bytes:
        """The raw request body, undecoded, for ``parse_json`` to decode strictly."""
        return self.request.body


@overload
def _boundary_view(
    upstream_view: Callable[..., Coroutine[object, object, HttpResponseBase]],
) -> Callable[..., Coroutine[object, object, HttpResponseBase]]: ...
@overload
def _boundary_view(
    upstream_view: Callable[..., HttpResponseBase],
) -> Callable[..., HttpResponseBase]: ...
def _boundary_view(upstream_view: Callable[..., object]) -> Callable[..., object]:
    """Return a package view's upstream callback, stamped with the ordering protocol.

    The ordering half of the body boundary (spec-046 Decision 18), stamped once, here, so
    both views get it. The marks live on the callback the URL resolver holds, because that is
    where the CSRF middleware reads ``csrf_exempt`` and where
    ``middleware/request_body.py::GraphQLRequestBodyBoundaryMiddleware`` reads its marker. A
    consumer subclass that overrides ``dispatch`` therefore keeps the ordering too.
    ``functools.wraps`` preserves the coroutine marking and Django's ``view_class`` /
    ``view_initkwargs``, which the middleware builds the view from.

    ``csrf_exempt`` is a withdrawable exemption rather than a plain ``True``: it is false once
    a chain entry has run the request's boundary, so the deployment's configured CSRF class
    runs on this endpoint like on any other view, and true again once a package callback has
    taken the request (``_boundary_ordering.py::_CsrfOrderingExemption``).

    When the chain prepared this exact mount's view and enforced its boundary, dispatch
    continues on that instance. If a wrapper dispatches another mount, or calls this one with
    other URL arguments, the callback builds a fresh view, which applies its own limit after
    the prepared view's.

    Three shapes can lose the order: a wrapper that drops the attributes, and a consumer
    middleware that reads the body inbound (see :func:`_run_after_csrf_check` for both), and
    the fresh view above, whose refusal on a cookie-bearing multipart POST follows the
    configured CSRF class's parse.
    """
    mount = object()

    def prepared_dispatch(
        request: HttpRequest,
        args: tuple[object, ...],
        kwargs: dict[str, object],
    ) -> Callable[..., object]:
        """Return the ``dispatch`` of the view the middleware prepared for this call.

        Upstream's own callback when the middleware prepared none. Its dispatch is
        sync on one view and returns a coroutine on the other.
        """
        clear_boundary_enforced(request)
        prepared = consume_prepared_view(request, mount, args, kwargs)
        if prepared is None:
            return upstream_view
        return require(read_attr(prepared, "dispatch"), callable)

    # The arm follows the callback Django will call, never ``view_is_async``: that
    # reads the HTTP handlers, and ``AsyncGraphQLView`` defines none - its
    # ``as_view`` marks the callback instead - so the async view gets a real
    # coroutine function, which every async detector recognizes, not a sync one
    # that is async only through the marker ``wraps`` copies. One name per arm, so
    # neither def redeclares the other; ``wraps`` gives the returned callback
    # upstream's ``__name__`` and ``__qualname__`` either way.
    view: Callable[..., object]
    if is_marked_coroutine_function(upstream_view):

        @wraps(upstream_view)
        async def async_view(request: HttpRequest, *args: object, **kwargs: object) -> object:
            dispatch = prepared_dispatch(request, args, kwargs)
            return await require(dispatch(request, *args, **kwargs), is_awaitable)

        view = async_view
    else:

        @wraps(upstream_view)
        def sync_view(request: HttpRequest, *args: object, **kwargs: object) -> object:
            return prepared_dispatch(request, args, kwargs)(request, *args, **kwargs)

        view = sync_view

    setattr(view, _CSRF_EXEMPT, _CSRF_ORDERING_EXEMPTION)
    setattr(view, _BOUNDARY_MARKER, mount)
    return view


class _RequestBodyBoundaryMixin(_BoundaryMixinBase):
    """The package's raw-request-body boundary, shared by both package views.

    It answers two questions about the bytes of a GraphQL request before Strawberry sees
    anything:

    1. **How many of them will be processed** - the cumulative request-body cap (spec-046
       Decision 7), enforced through :meth:`_enforce_request_boundary`: by the boundary
       middleware on the view it prepares, otherwise by ``run``.
    2. **How they become text** - the strict UTF-8 wire contract (Decision 9), enforced by
       :meth:`parse_json` for a ``bytes`` body and, for the multipart control documents
       Django decodes before the package sees them, by
       :meth:`_enforce_multipart_form_encoding` and
       :meth:`_reject_lossy_multipart_control_fields`.

    It also answers with a ``400`` what upstream leaves as a ``500``: an integer literal past
    the interpreter's digit limit (:meth:`decode_json`), a document nested past the parser's
    C stack or a body that is not a GraphQL-over-HTTP envelope (:meth:`parse_json`), and a
    multipart ``operations`` / ``map`` pair whose file substitution raises one of
    :data:`_MULTIPART_TRAVERSAL_ERRORS` or leaves a file in place of a batched operation (the
    two ``parse_multipart`` overrides). None of it is gated by ``APPLY_UPSTREAM_PATCHES``.

    Sits first in each view's bases, so its attribute and methods take precedence over any
    same-named one upstream may later add. A consumer subclass can still override any part.

    **Precedence.** ``as_view(max_request_body_bytes=...)`` > the ``MAX_REQUEST_BODY_BYTES``
    setting > the setting's own 1 MiB default. A ``None`` kwarg defers to the setting;
    ``None`` *in the setting* disables the cap project-wide. A single mount therefore cannot
    disable the cap for itself.

    **What is counted.** Bytes the application actually received, not the client's
    ``Content-Length``. A declared over-limit length is refused first, without reading the
    body; otherwise the real length decides. A body exactly at the limit is allowed.
    ``_request_body.py::body_exceeds_limit`` does the measuring, never ``len(request.body)``,
    which would allocate the whole body before comparing it. A request stream whose read fails
    part way, as an aborted client's does, is refused by the same ``413``. Strawberry receives
    an allowed body byte-for-byte, and Django's own ``DATA_UPLOAD_MAX_MEMORY_SIZE`` still
    applies to it: whichever ceiling is lower wins.

    **Multipart, on a POST.** Held to its declared length alone; the bytes received are not
    counted, because reading them would pull the payload into memory and defeat Django's
    streaming upload handlers. A multipart content type on any other method is counted like
    any other body (see :func:`_is_multipart_form_post`). A form declaring more than the cap
    is refused, so a mount that takes larger uploads needs a larger cap. One that declares
    less than it sends is not: under ASGI Django parses every byte received, under WSGI its
    stream ends at the declared length. With a declared length of zero, or none it can read,
    Django parses no field and no file.

    File count, per-file size and total file size have other owners. On a ``DjangoSchema``
    they are the ``max_upload_*`` fields of ``resource_policy.py::ResourcePolicy``, checked
    once Django has parsed the form. During the parse Django applies
    ``DATA_UPLOAD_MAX_MEMORY_SIZE`` (to the non-file fields),
    ``DATA_UPLOAD_MAX_NUMBER_FIELDS`` and ``DATA_UPLOAD_MAX_NUMBER_FILES``, a CO-REQUIREMENT
    of this cap on any mount that enables uploads. ``FILE_UPLOAD_MAX_MEMORY_SIZE`` limits
    nothing: it decides when a file moves from memory to disk.

    **GET.** A no-op: the view reads no body on GET. :meth:`parse_query_params` keeps the
    body-envelope check off the ``variables`` / ``extensions`` parameters.

    **The honest boundary** (spec-046 Decisions 7 and 8). For every body it counts, this
    guarantees that the application never parses, allocates a document from, or executes a
    schema against one over the limit, that measuring it reads at most ``limit + 1`` bytes,
    and that the rejection is a tested ``413``. A body an earlier middleware already
    materialized is refused too, though its allocation is done by then.

    For a **multipart** form the ``413`` answers the declared length alone. It is raised
    before Django's parser or any upload handler is entered, except in the three shapes
    :func:`_boundary_view` names; each of those still gets the ``413``, after a parse.

    What no application-level check can guarantee is that the bytes were never received:
    ``django.core.handlers.asgi.ASGIHandler.read_body`` has already drained the entire request
    into a spooled temporary file - rolling to disk past ``FILE_UPLOAD_MAX_MEMORY_SIZE`` -
    before any application cap can run. A reverse-proxy / ASGI-server cap is therefore a
    CO-REQUIREMENT of this one, not an alternative to it; this cap bounds what the
    application *processes*, never what the server *accepts*.
    """

    #: ``None`` means "this mount did not override the setting". Declared here
    #: rather than on each view so Django's ``as_view`` keyword guard admits it
    #: on both (``hasattr``, so an inherited attribute satisfies the guard).
    max_request_body_bytes: int | None = None

    #: True while :meth:`parse_query_params` runs upstream's GET parse, so
    #: :meth:`parse_json` leaves the body-envelope check to upstream's per-param
    #: handling there. An instance attribute: Django builds one view per request.
    _parsing_query_params: bool = False

    #: Only this instance's successful check of this request can be reused.
    #: Middleware may have prepared a different mount for the same request.
    _checked_boundary_request: HttpRequest | None = None

    def _enforce_request_boundary(self, request: HttpRequest) -> None:
        """Run the whole pre-CSRF, pre-parse boundary, in the one order that is safe.

        The size gate goes first because it is the only check that must run
        before anything else has touched the body, and the multipart encoding
        check goes second because it reads headers only - so neither of them
        parses the form.

        Both halves agree on what "multipart" means, through the one
        :func:`_is_multipart_form_post` discriminator, so the cap's carve-out and
        the encoding guard cannot drift apart on a request shape.

        The third check is the other declaration a client can make about the bytes
        it is sending - the ``charset`` on a non-multipart body's content type -
        and it reads headers only as well.
        """
        self._enforce_request_body_limit(request)
        self._enforce_multipart_form_encoding(request)
        self._enforce_body_charset_declaration(request)
        self._checked_boundary_request = request

    def _enforce_request_boundary_once(self, request: HttpRequest) -> None:
        """Run the boundary unless the middleware chain already ran it on this instance.

        Both transports reuse the measurement when middleware prepared this
        view for this request. A wrapper may dispatch a different mount after
        middleware checked the copied callback. The fresh view holds no record of
        a check, so it applies its own limit.

        The view's own CSRF step is NOT skipped in the same way, deliberately:
        Django's own ``csrf_processing_done`` already makes a second check a no-op,
        so taking the step unconditionally keeps the endpoint protected even
        on a chain that has neither the package middleware nor
        ``CsrfViewMiddleware``.
        """
        if self._checked_boundary_request is request:
            return
        self._enforce_request_boundary(request)

    def _enforce_request_body_limit(self, request: HttpRequest) -> None:
        """Raise ``HTTPException(413)`` when the request body exceeds the cap.

        Called first by :meth:`_enforce_request_boundary`. Raised from ``run``, it lands
        in upstream's ``dispatch`` ``except HTTPException`` and comes out as the ``413``
        ``text/plain`` response the spec pins; raised from the middleware chain, the
        boundary middleware builds the same response. Either way it comes before the
        view's own CSRF check; :func:`_boundary_view` names the shapes in which something
        else may have read ``request.POST`` by then. Resolving the cap first means a
        misconfigured mount fails loud on every request, GET included.
        """
        limit = _resolved_max_request_body_bytes(self.max_request_body_bytes)
        if limit is None or request.method == "GET":
            return
        declared = _declared_content_length(request)
        if declared is not None and declared > limit:
            raise HTTPException(413, _BODY_LIMIT_REASON)
        if _is_multipart_form_post(request):
            return
        if body_exceeds_limit(request, limit):
            raise HTTPException(413, _BODY_LIMIT_REASON)

    def _enforce_multipart_form_encoding(self, request: HttpRequest) -> None:
        """Refuse a multipart request whose form fields will not be decoded as UTF-8.

        Half of the multipart wire contract (spec-046 Decision 9), and the half that can be
        answered from headers alone - so it runs beside the size gate, ahead of the view's own
        form parse, and an unhonourable declaration costs nothing to refuse.

        Scoped by :func:`_is_multipart_form_post` rather than by the content type
        alone, so it applies to exactly the requests whose fields Django decodes:
        a stray multipart ``Content-Type`` on a GET is not a form Django will
        parse, and this endpoint reads no body on GET either.

        The ``400`` carries :data:`_JSON_PARSE_REASON`, the same reason every
        other body the endpoint refuses to read as JSON carries, because a caller
        must not be able to attribute a rejection by message.
        """
        if not _is_multipart_form_post(request):
            return
        if not _form_encoding_is_utf8(request):
            raise HTTPException(400, _JSON_PARSE_REASON)

    def _enforce_body_charset_declaration(self, request: HttpRequest) -> None:
        """Refuse a body whose content type declares a charset this endpoint will not use.

        The declaration half of the strict UTF-8 wire contract (spec-046 Decision 9) for every
        body that is not a multipart form. ``parse_json`` decodes those bytes as UTF-8 and
        nothing else, so accepting ``application/json; charset=iso-8859-1`` would let any hop
        that honours the declaration (a proxy, a WAF, an audit or signing layer) read the same
        bytes differently.

        Absent is not a declaration: it leaves the strict decode as the only encoding
        contract. :func:`_declared_charset_is_unhonourable` judges the rest. Multipart has its
        own owner (:meth:`_enforce_multipart_form_encoding`), because Django consults that
        declaration itself.

        GET is excluded, the cap's own method scope. The endpoint reads no body on GET, yet a
        declaration there is not inert: Django promotes a usable ``charset`` onto
        ``request.encoding``, and a WSGI request decodes its whole query string with it. Every
        GET query-string parameter, ``operationName`` as much as ``query``, ``variables`` and
        ``extensions``, is outside this contract.

        The ``400`` carries :data:`_JSON_PARSE_REASON`, as every other encoding refusal does,
        so a caller cannot attribute a rejection by message.
        """
        if request.method == "GET" or _is_multipart_form_post(request):
            return
        if _declared_charset_is_unhonourable(request):
            raise HTTPException(400, _JSON_PARSE_REASON)

    def _reject_lossy_multipart_control_fields(self, form: Mapping[str, str | bytes]) -> None:
        """Refuse ``operations`` / ``map`` that Django could not decode losslessly.

        These fields are ``str`` by the time the package sees them: Django decoded them with
        ``errors="replace"``, so :data:`_REPLACEMENT_CHARACTER` is the only sign left of a byte
        it could not decode (spec-046 Decision 17). It is checked before ``json.loads`` runs,
        because a replaced byte often *repairs* the document into something that parses.

        An accepted document must use an effective UTF-8 encoding (see
        :meth:`_enforce_multipart_form_encoding`) and carry no replacement marker. A
        **literal** U+FFFD is refused too, because nothing above Django's decode can tell the
        two apart; a client that needs one sends its six-character ASCII JSON escape, which is
        preserved exactly. Genuine multibyte UTF-8 is untouched.

        This is a loss detector and not a strict decode because Django owns multipart parsing
        and has no public hook for strict decoding of non-file fields. A private parser would
        fork Django's for every release the package supports.

        A ``bytes`` value (which Django never produces, but the adapter protocol permits) is
        left alone: ``parse_json``'s strict decode owns it.
        """
        for field in ("operations", "map"):
            value = form.get(field)
            if isinstance(value, str) and _REPLACEMENT_CHARACTER in value:
                raise HTTPException(400, _JSON_PARSE_REASON)

    def _refuse_replaced_operations(self, parsed: dict[str, str]) -> dict[str, str]:
        """Return ``parsed``, refusing a batch whose ``map`` put a file in place of an operation.

        :meth:`parse_json` has checked that every item of the ``operations`` batch is an
        object, but upstream substitutes the files after that check, and a path that names
        only a batch index replaces the operation itself. A single operation needs no check:
        every path into it names a key inside the object.
        """
        document: object = parsed
        if is_list(document) and not all(is_dict(item) for item in document):
            raise HTTPException(400, _MULTIPART_PARSE_REASON)
        return parsed

    @override
    def parse_json(self, data: str | bytes) -> object:
        """Decode a ``bytes`` request body as strict UTF-8, then delegate upstream.

        A GraphQL-over-HTTP body is UTF-8, and UTF-8 only (spec-046 Decision 9). The delegate
        never sees ``bytes``, so ``json.loads``'s encoding auto-detection cannot run: UTF-16
        and UTF-32, with or without a BOM, and a leading UTF-8 BOM (Decision 10) all end in
        the identical ``400``, with no rejection branch written for any of them. Only
        ``__cause__`` differs (``UnicodeDecodeError`` vs ``json.JSONDecodeError``). On the sync
        view the bytes arrive here because of :class:`_RawBodyRequestAdapter`.

        A ``str`` input is passed through **untouched**: Django has already decoded it. The
        multipart ``operations`` / ``map`` pair has its encoding enforced earlier, by
        :meth:`_enforce_multipart_form_encoding` and
        :meth:`_reject_lossy_multipart_control_fields`. The strict UTF-8 contract covers no
        GET query-string parameter (see :meth:`_enforce_body_charset_declaration`): Django
        turns an undecodable percent-escape there into U+FFFD rather than refusing it.

        Two parse outcomes upstream leaves as a ``500`` are answered here too. A document
        nested past the parser's C stack raises ``RecursionError``, which upstream's
        ``except json.JSONDecodeError`` misses; it gets the same :data:`_JSON_PARSE_REASON`
        ``400``, ``__cause__`` the only discriminator. A body that parses to a JSON scalar, or
        to an array holding a non-object, is refused with :data:`_ENVELOPE_REASON`. A
        well-typed array (``[]`` included) passes, so upstream's batch validation keeps
        enablement and size limits. The envelope check applies to the body and the multipart
        ``operations`` / ``map`` fields, and not to the GET ``variables`` / ``extensions``
        parses (:meth:`parse_query_params`), whose per-param handling upstream owns.

        Upstream stays the only JSON parser in the path. A consumer who mounts Strawberry's
        own view keeps Strawberry's own semantics.
        """
        if isinstance(data, bytes):
            try:
                data = data.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise HTTPException(400, _JSON_PARSE_REASON) from exc
        try:
            parsed = object_result(super().parse_json, data)
        except RecursionError as exc:
            raise HTTPException(400, _JSON_PARSE_REASON) from exc
        if self._parsing_query_params or is_dict(parsed):
            return parsed
        if is_list(parsed) and all(is_dict(item) for item in parsed):
            return parsed
        raise HTTPException(400, _ENVELOPE_REASON)

    @override
    def parse_query_params(self, params: QueryParams) -> dict[str, object]:
        """Run upstream's GET parse with :meth:`parse_json`'s envelope check off.

        Upstream parses ``variables`` / ``extensions`` through ``self.parse_json``
        and handles their shape downstream: ``null`` executes, a scalar gets its
        own per-param ``400``. The ``RecursionError`` translation still applies.
        """
        self._parsing_query_params = True
        try:
            return super().parse_query_params(params)
        finally:
            self._parsing_query_params = False

    @override
    def decode_json(self, data: str | bytes) -> object:
        """Decode through upstream, refusing an over-long integer literal as unparsable JSON.

        Every JSON document this endpoint parses - the body, the GET ``variables`` /
        ``extensions`` parameters, the multipart ``operations`` / ``map`` fields -
        reaches upstream's ``decode_json`` through ``parse_json``, which answers only a
        ``json.JSONDecodeError``. An integer literal past CPython's integer string
        conversion limit raises a plain ``ValueError`` there instead;
        ``_json_decode.py::decode_json`` re-raises any exact ``ValueError`` as the
        ``JSONDecodeError`` upstream's ``parse_json`` turns into its own ``400`` and
        literal, on both views.
        """
        return decode_json(super().decode_json, data)


def _run_after_csrf_check(
    request: HttpRequest,
    delegate: Callable[..., _ResponseT],
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> _ResponseT:
    """Call ``delegate`` - and be the function ``csrf_protect`` wraps.

    The view-owned order of spec-046 Decision 18, for a request whose boundary the chain
    did not run: :func:`_boundary_view` exempts the callback, so a global
    ``CsrfViewMiddleware`` does not parse a multipart form looking for its token before the
    body cap has run, and the sync view's ``run`` calls this through ``csrf_protect`` once the
    cap has. The async view makes the check just before its own continuation instead; see
    :func:`_async_run_after_csrf_check`.

    **This is an ordering mechanism, not a CSRF bypass.** ``csrf_protect`` runs Django's
    complete check, no setting turns it off, and a project that forgot
    ``CsrfViewMiddleware`` is still protected. It is Django's *stock* class: a project whose
    ``MIDDLEWARE`` names a subclass gets that subclass here only by installing
    ``middleware/request_body.py::GraphQLRequestBodyBoundaryMiddleware``. A request already
    checked passes through (``csrf_processing_done``).

    Decorated once at import, so the ``CsrfViewMiddleware`` instance lives as long as a
    ``MIDDLEWARE`` entry's; ``delegate`` is a parameter because of that.

    **What this does NOT guarantee:**

    - Consumer middleware that reads ``request.POST`` or ``request.body`` on the way in still
      runs before the cap. The body is then refused after it was parsed.
    - A hand-written wrapper that calls the view without copying its ``__dict__`` drops the
      ``csrf_exempt`` mark (``functools.wraps``, and so every Django view decorator, keeps
      it). It loses the ordering, never the protection: CSRF runs as middleware first.
    - An ``HTTPException`` raised inside ``delegate`` skips this decorator's
      ``process_response``, so that error response carries no rotated CSRF cookie unless the
      project's own ``CsrfViewMiddleware`` adds it.
    """
    return delegate(request, *args, **kwargs)


async def _async_run_after_csrf_check(
    request: HttpRequest,
    delegate: Callable[..., Awaitable[_ResponseT]],
    args: tuple[object, ...],
    kwargs: dict[str, object],
) -> _ResponseT:
    """Run the async twin of :func:`_run_after_csrf_check` - see it for the whole contract.

    Needed as a separate function because ``csrf_protect`` branches on
    ``iscoroutinefunction(view_func)`` to decide whether to ``await`` the view, so
    the decorated callable must itself be a coroutine function for the async view
    to be handled correctly. Wrapping the sync one instead would hand a coroutine
    to ``process_response`` in place of a response. The branch is
    ``django/utils/decorators.py::make_middleware_decorator``'s on every supported
    Django, and ``examples/fakeshop/test_query/test_transport_api.py``'s async CSRF
    rows pin it.

    The check itself has run by the time this is called. ``csrf_protect``'s wrapper
    checks synchronously even when it awaits the view, which would run the project's
    ``CSRF_FAILURE_VIEW``, its upload handlers and, under ``CSRF_USE_SESSIONS``, the
    session read on the event loop, where none of them may read the database.
    ``AsyncDjangoGraphQLView.run`` therefore runs Django's check in its worker hop first.
    Django marks a request that passed (``csrf_processing_done``), so the pass here
    checks nothing again; it still sets the cookie on the response.
    """
    return await delegate(request, *args, **kwargs)


#: The two continuations, wrapped once at import rather than once per request.
#: ``csrf_protect`` keeps the wrapped function's signature; each binding names the one
#: response type its transport's ``run`` hands back.
_csrf_protected_run: Callable[
    [
        HttpRequest,
        Callable[..., HttpResponseBase],
        tuple[object, ...],
        dict[str, object],
    ],
    HttpResponseBase,
] = csrf_protect(_run_after_csrf_check)
_csrf_protected_async_run: Callable[
    [
        HttpRequest,
        Callable[..., Awaitable[object]],
        tuple[object, ...],
        dict[str, object],
    ],
    Awaitable[object],
] = csrf_protect(_async_run_after_csrf_check)


def _evaluate_request_user(user: object) -> None:
    """Evaluate the request's lazy ``user`` so no later read of it performs I/O.

    Django's ``AuthenticationMiddleware`` installs ``request.user`` as a
    ``SimpleLazyObject`` whose first attribute read loads the session and the user
    row. Under ``AsyncDjangoGraphQLView`` a plain sync resolver, and an
    ``async def get_queryset`` that reads the actor before its first ``await``, run
    on the event loop, where that first read raises ``SynchronousOnlyOperation``
    for any request carrying a session cookie. (A synchronous ``get_queryset`` runs
    in a sync worker: ``utils/querysets.py::apply_type_visibility_async``.) The
    async view therefore runs this function in one sync boundary before execution,
    so every reader on the loop sees an already-evaluated actor.

    Reading ``is_authenticated`` - the attribute every Django user, anonymous
    included, defines - evaluates the proxy in place rather than replacing it with
    ``await request.auser()``: ``request.user`` keeps its identity, and the separate
    cache behind ``request.auser`` stays unprimed. On Django before 6.1 the synchronous
    ``login`` replaces ``request.user`` but not ``request.auser``, so after a
    project's own call of it a primed cache would keep answering the pre-login actor for
    the rest of the request. An exception from the evaluation itself (a session or user store
    outage) propagates.
    """
    _ = getattr(user, "is_authenticated", None)


def _csrf_callback(_request: HttpRequest) -> HttpResponseBase:
    """Stand in for the view in Django's CSRF check, which never calls it.

    The check reads one thing off a callback, a ``csrf_exempt`` mark, and this one has none.
    """
    raise NotImplementedError


#: One instance for every request, as a ``MIDDLEWARE`` entry is: while it serves, Django's
#: class stores nothing on it but values read from the settings.
_async_view_csrf = CsrfViewMiddleware(_csrf_callback)


def _prepare_async_run(request: HttpRequest) -> HttpResponseBase | None:
    """Evaluate the actor, then run Django's CSRF check; return its refusal, if any."""
    user: object = getattr(request, "user", None)
    if user is not None:
        _evaluate_request_user(user)
    _async_view_csrf.process_request(request)
    return _async_view_csrf.process_view(request, _csrf_callback, (), {})


_prepare_async_run_async = sync_to_async(_prepare_async_run)


class DjangoGraphQLView(_RequestBodyBoundaryMixin, GraphQLView[Context, RootValue]):
    """The package's synchronous Django GraphQL view.

    A subclass of ``strawberry.django.views.GraphQLView`` that overrides the request's way in.
    The raw request body: the cumulative cap, enforced before the view parses anything
    (spec-046 Decision 7), and the strict UTF-8 decode of the bytes that survive it
    (``parse_json``, Decision 9), which ``request_adapter_class`` supplies undecoded
    (:class:`_RawBodyRequestAdapter`). The documents the request carries: the GET
    ``variables`` / ``extensions`` parameters (``parse_query_params``), the multipart
    ``operations`` / ``map`` fields (``parse_multipart``, which refuses lossily-decoded control
    fields and a malformed ``map``), and the JSON decode of each of those and of the body
    (``decode_json``), which answers an integer literal past the interpreter's digit limit
    with upstream's own ``400`` instead of a ``500`` (Decision 9).

    The rest is inherited: every upstream ``as_view()`` keyword still applies and behaves
    identically - ``schema``, ``graphql_ide``, ``allow_queries_via_get``,
    ``multipart_uploads_enabled``, and ``subscription_protocols`` - as do the ``get_context``
    / ``get_root_value`` / ``process_result`` hooks a consumer may override. The one package
    keyword it adds is ``max_request_body_bytes=``, whose contract lives on
    ``_RequestBodyBoundaryMixin``.

    Like upstream's view it is generic over Strawberry's ``Context`` and ``RootValue`` type
    variables (each defaulting to ``None``), so a consumer whose ``get_context`` returns its
    own context type subclasses ``DjangoGraphQLView[MyContext, None]``; the async twin takes
    the same two parameters.

    :func:`_boundary_view` keeps the body boundary ahead of Django's CSRF check.
    """

    #: The package's own body source (see :class:`_RawBodyRequestAdapter`), so
    #: the strict decode below is reached on this transport. The async twin needs
    #: no override: upstream's async adapter already hands over raw bytes.
    request_adapter_class: type[DjangoHTTPRequestAdapter] = _RawBodyRequestAdapter

    @classonlymethod
    @override
    def as_view(cls, **initkwargs: object) -> Callable[..., HttpResponseBase]:
        """Return upstream's view callback, stamped with the ordering protocol (``_boundary_view``)."""
        return _boundary_view(super().as_view(**initkwargs))

    @override
    def run(self, request: HttpRequest, *args: object, **kwargs: object) -> HttpResponseBase:
        """Enforce the request boundary, then run CSRF, then upstream's ``run``.

        The order is the contract (spec-046 Decision 7): nothing here may touch
        ``request.POST``, so a multipart request declaring more than the cap is
        refused before Django's multipart parser or any upload handler is entered
        (:func:`_boundary_view` names the shapes that can lose that order), and every
        request that survives the boundary still passes Django's complete CSRF
        check before Strawberry parses anything.
        """
        self._enforce_request_boundary_once(request)
        return _csrf_protected_run(request, super().run, args, kwargs)

    @override
    def parse_multipart(self, request: SyncHTTPRequestAdapter) -> dict[str, str]:
        """Refuse lossily-decoded control documents, then delegate upstream.

        A malformed ``map`` (an empty array or one of objects, a ``null`` path list, a
        non-string path, a bad list index) or an ``operations`` document nested past the
        recursion limit fails inside upstream's ``replace_placeholders_with_files``, which
        upstream guards for ``KeyError`` alone; that failure is Strawberry's own multipart
        ``400``, and so is a batch in which the substitution put a file in place of a whole
        operation. A scalar, ``null`` or any other array never gets that far: ``parse_json``
        refuses it as no envelope.

        The narrowest possible seam for the check: it runs only when Strawberry is
        actually about to parse ``operations`` / ``map``, reads the form Django has
        already cached, and hands the same adapter to upstream so upstream stays
        the only reader of the multipart request. The split into a sync and an
        async override is upstream's own - ``parse_multipart`` is a coroutine on
        the async base view - so the policy itself lives once, on
        ``_RequestBodyBoundaryMixin``.
        """
        self._reject_lossy_multipart_control_fields(request.post_data)
        try:
            return self._refuse_replaced_operations(super().parse_multipart(request))
        except _MULTIPART_TRAVERSAL_ERRORS as exc:
            raise HTTPException(400, _MULTIPART_PARSE_REASON) from exc


class AsyncDjangoGraphQLView(_RequestBodyBoundaryMixin, AsyncGraphQLView[Context, RootValue]):
    """The asynchronous twin, with an identical surface.

    ``AsyncGraphQLView.as_view`` marks the returned view as a coroutine function, so Django
    dispatches it on the event loop rather than an executor thread, and resolvers run there.
    Which view to mount therefore follows the consumer's resolvers, not the transport: this
    one for ``async def`` resolvers (a plain ``def`` resolver that reads the database raises
    Django's "You cannot call this from an async context" here), ``DjangoGraphQLView`` for
    plain ``def`` ones (it cannot run an ``async def`` resolver).

    The keyword, the body boundary and the CSRF ordering are the sync view's. The cap check
    is synchronous here too: it reads ``request.META`` and at most ``limit + 1`` bytes, so a
    body it counts is never an unbounded synchronous read on the event loop. A multipart form
    is not counted; the CSRF check reads it, off the loop.

    One worker hop between the body boundary and the operation evaluates ``request.user``
    (:func:`_evaluate_request_user`), so code that reads the request actor on the event loop
    never performs the session and user lookup there. It then runs the CSRF check, so the
    project code Django calls from it may read the database, as it may on the sync view
    (:func:`_async_run_after_csrf_check`). A synchronous ``get_queryset`` runs in a
    thread-sensitive worker on this view and inline on the sync view.
    """

    @classonlymethod
    @override
    # basedpyright: Strawberry (after django-stubs) types ``as_view``'s callback sync only; the
    # callback it returns here is the coroutine function its own ``as_view`` marks it
    def as_view(  # pyright: ignore[reportIncompatibleMethodOverride]
        cls,
        **initkwargs: object,
    ) -> Callable[..., Coroutine[object, object, HttpResponseBase]]:
        """Return upstream's coroutine view callback, stamped with the ordering protocol."""
        return _boundary_view(require(super().as_view(**initkwargs), is_marked_coroutine_function))

    @override
    # basedpyright: upstream overloads run(HttpRequest) to two response types; this must meet both
    async def run(self, request: HttpRequest, *args: object, **kwargs: object) -> Any:  # pyright: ignore[reportExplicitAny, reportAny]
        """Enforce the request boundary, evaluate the actor, run CSRF, then upstream's ``run``.

        The sync twin's docstring is the contract for the boundary and CSRF
        order. The differences are the ``await``; a second continuation function,
        because ``csrf_protect`` decides whether to await by inspecting the
        callable it wraps; and one worker hop before it, which evaluates the actor and
        then runs the CSRF check. The hop runs once the body boundary has admitted the
        request, so a refused body never costs a session or user lookup. A request with
        no ``user`` (no ``AuthenticationMiddleware``) still makes it, for the check.
        """
        self._enforce_request_boundary_once(request)
        refusal = await _prepare_async_run_async(request)
        if refusal is not None:
            return refusal
        return await _csrf_protected_async_run(request, super().run, args, kwargs)

    @override
    async def parse_multipart(self, request: AsyncHTTPRequestAdapter) -> dict[str, str]:
        """Refuse lossily-decoded control documents, then delegate upstream.

        The async twin of the sync override; ``get_form_data`` is awaited twice
        across the two calls, which costs nothing because Django caches ``POST`` /
        ``FILES`` after the first parse.
        """
        form_data = await request.get_form_data()
        self._reject_lossy_multipart_control_fields(form_data.form)
        try:
            return self._refuse_replaced_operations(await super().parse_multipart(request))
        except _MULTIPART_TRAVERSAL_ERRORS as exc:
            raise HTTPException(400, _MULTIPART_PARSE_REASON) from exc
