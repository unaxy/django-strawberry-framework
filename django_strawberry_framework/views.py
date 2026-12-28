"""The package's Django GraphQL HTTP endpoint, declared in the consumer's URLconf.

``DjangoGraphQLView`` and ``AsyncDjangoGraphQLView`` are the package's thin
subclasses of Strawberry's Django views. Mounting one of them in the project's
``urlpatterns`` is what puts GraphQL HTTP inside Django's real request
lifecycle - the whole ``MIDDLEWARE`` stack, the ``ALLOWED_HOSTS`` host check,
CSRF, security headers, cache policy, and every consumer-authored middleware
(spec-046 Decision 6)::

    # myproject/urls.py
    from django.urls import path

    from django_strawberry_framework.views import DjangoGraphQLView

    from myproject.schema import schema

    urlpatterns = [
        path("graphql/", DjangoGraphQLView.as_view(schema=schema)),
    ]

HTTP path matching is therefore Django's: ``path("graphql/", ...)`` matches
``/graphql/`` and nothing else, ``/graphql`` is handled by ``CommonMiddleware``'s
``APPEND_SLASH``, and ``/graphql-admin`` reaches the rest of the URLconf. This
declaration is independent of ``routers.py``'s ``websocket_url_pattern``, which
governs the WebSocket branch alone.

The module also owns the package's whole raw-request-body boundary on this path -
the cumulative body cap (spec-046 Decision 7) and the strict UTF-8 wire contract
(Decision 9). Both are properties of the bytes this endpoint is willing to
process, so both decisions land on one mixin, ``_RequestBodyBoundaryMixin``: see
it for the contract, including the honest statement of what an application-level
cap can and cannot bound (Decision 8). The private-Django interaction the cap
needs to measure a body without materializing it is centralized in
``_request_body.py``, which this module reads one boolean out of.

A cap that runs after something else has already parsed the body is not a gate,
and Django's own ``CsrfViewMiddleware.process_view`` reads
``request.POST.get("csrfmiddlewaretoken", "")`` on **every** cookie-bearing POST -
before the view, and on a multipart request that read is what invokes
``MultiPartParser`` and the upload handlers. The ordering therefore belongs in the
middleware chain, and
``middleware/request_body.py::GraphQLRequestBodyBoundaryMiddleware`` is where a
deployment puts it: installed before its own ``CsrfViewMiddleware`` entry, it runs
this module's boundary from ``process_view`` and the project's *configured* CSRF
class - base or subclass - then runs in full behind it. If a wrapper routes
to another mount, that mount checks its own limit at dispatch, after the
configured CSRF check (see :func:`_boundary_view`).

A deployment that has not installed it keeps the view-owned arrangement:
both package views mark the callback ``as_view`` returns exempt from the CSRF
middleware - once, in :func:`_boundary_view` - and re-enter Django's own
``CsrfViewMiddleware`` from inside the view, after the boundary has run, through
the public ``csrf_protect`` decorator (see :func:`_run_after_csrf_check`). The
exemption is an ORDERING MECHANISM, never a bypass. It is withdrawn from the moment
the chain has run a request's boundary until a package callback takes that request
(``_boundary_ordering.py::_CsrfOrderingExemption``; that module owns the marks the
two sides exchange). In either arrangement every request that gets past the body
boundary goes through exactly one complete CSRF check.

The wire contract needs one thing the mixin cannot provide, which is why it has a
second owner here: upstream's sync adapter decodes inside its own ``body``
property, so the mixin's strict decode would never see the bytes at all.
``_RawBodyRequestAdapter`` supplies the raw-bytes body source through upstream's
own ``request_adapter_class`` seam, so the decode is reached - a decode the bytes
never reach is not an enforcement. The async view needs no
counterpart, because upstream's async adapter already hands over bytes; that
asymmetry is deliberate and pinned by test.

This module is ``channels``-free, and so is everything it imports:
``strawberry.django.views`` reaches only for the standard library, ``asgiref``,
``cross_web``, ``django``, ``strawberry.http``, ``strawberry.subscriptions``, and
its own ``strawberry.django.context`` sibling; ``cross_web`` is part of that same
existing hard dependency chain; and no first-party module it imports reaches
for ``channels`` either. A WSGI-only project can therefore adopt the package's GraphQL
HTTP endpoint without ever touching the soft ``channels`` dependency that
``routers.py::require_channels`` guards - both this body and upstream's
re-execute under a simulated ``channels`` absence to keep that true. Like every
other integration surface
(``routers.py``, ``middleware/debug_toolbar.py``, ``extensions/``), these are
leaf-module imports and never package-root exports.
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

    ``value`` is the view instance's ``max_request_body_bytes``. ``None`` there
    means "this mount did not override anything", so the
    ``MAX_REQUEST_BODY_BYTES`` setting decides (and its own default supplies the
    1 MiB package default - this module never restates that number). ``None``
    from the *setting* is the documented way to disable the package cap
    entirely, which is why the two rungs read the same sentinel differently
    (spec-046 Decision 7).

    Validation lives here rather than in ``conf.py``, which stays a thin reader
    - the same split ``optimizer/nested_fetch.py::resolve_strategy`` uses for
    ``NESTED_CONNECTION_STRATEGY``. ``0`` is rejected rather than treated as
    "unlimited": it is the near-universal unlimited spelling elsewhere, yet
    under this module's ``>`` comparison it would mean "reject every non-empty
    body", so failing loud is the only reading that cannot be misread.

    The type gate admits the built-in ``int`` EXACTLY - never a subclass, and
    therefore never ``bool`` (``isinstance(True, int)`` is ``True``, so an
    ``isinstance`` gate needed a second clause to say so; an exact-type gate says
    it once). Exactness is what makes the ``value <= 0`` arm trustworthy: a
    subclass may override ``__le__`` to raise, and an admitted subclass would
    then evaluate consumer code INSIDE this boundary and escape it with a raw
    exception in place of the promised ``ConfigurationError``.

    The ``got`` tail is rendered by ``utils/introspection.py::describe`` rather than
    interpolated directly, because the f-string runs at the RAISE SITE: a
    negative integer too large to convert to a string (CPython refuses
    beyond ``sys.get_int_max_str_digits()``) reaches the ``value <= 0`` arm and
    would raise ``ValueError`` from inside the message instead of the promised
    ``ConfigurationError`` - on exactly the hostile-configuration path where the
    typed error IS the contract.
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

    Two INDEPENDENT conditions, joined with ``and``. They are deliberately not a
    fallback chain: Django applies no such order, and reading them as one is a
    bypass. What Django actually does, in ``django/http/request.py`` and
    ``django/http/multipartparser.py``:

    * the declaration is consulted exactly **once**, at
      ``HttpRequest._set_content_type_params``, which promotes a *usable*
      ``charset`` onto ``request.encoding`` and silently ignores an unusable one;
    * at parse time ``content_params`` is never read again.
      ``HttpRequest.parse_file_upload`` hands ``MultiPartParser`` only
      ``self.encoding``, and ``MultiPartParser.__init__`` resolves
      ``encoding or settings.DEFAULT_CHARSET``. **That pair is the only value
      Django decodes with.**

    So the conditions are, numbered in the order the body below evaluates them:

    1. **A declared ``charset``, when present, must canonicalize to UTF-8.** Not
       implied by condition 2: for a codec name Django cannot load, the promotion
       does not happen, so ``request.encoding`` stays ``None`` and condition 2 is
       satisfied by ``DEFAULT_CHARSET`` - accepting a request whose declaration
       nobody honoured. The package refuses instead. A client that asks for an
       encoding this endpoint will not honour gets a controlled ``400`` rather
       than a decode in some other encoding, and that stays true for a *usable*
       non-UTF-8 name as well, so the two conditions never have to be reasoned
       about jointly.
    2. **The encoding Django will actually use** - ``request.encoding or
       settings.DEFAULT_CHARSET``, verbatim the expression
       ``parse_file_upload`` and ``MultiPartParser.__init__`` produce between
       them - must canonicalize to UTF-8. It is checked whatever the client
       declared, which is the whole point: ``request.encoding`` is Django's
       documented per-request override, so one line of consumer middleware
       assigning it overwrites the promotion, and a declared ``charset=utf-8``
       must not be allowed to mask that. Reading the declaration *instead* would let a
       client pick which value was validated while Django decoded with the other
       one - and a Latin-1 decode never fails, so it produces no
       :data:`_REPLACEMENT_CHARACTER` and
       :meth:`_RequestBodyBoundaryMixin._reject_lossy_multipart_control_fields`
       could not see it either.

    A project that reconfigures ``DEFAULT_CHARSET`` away from UTF-8 is therefore
    refused when nothing else supplies the encoding, and accepted when the client
    declares UTF-8 - because that declaration is promoted onto
    ``request.encoding`` and is genuinely what Django decodes with. The package
    tracks Django's real behavior rather than restating a rung order of its own.

    A per-*part* charset is deliberately not consulted, because Django does not
    consult it either: ``MultiPartParser._parse`` honours it only in the FILE
    branch, so on ``operations`` / ``map`` it has no effect and treating it as
    meaningful would be inventing a contract Django does not implement.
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

    ``strawberry.http.sync_base_view`` reads the request body at exactly one site,
    as ``request_adapter.body``, and upstream's sync adapter answers it with
    ``self.request.body.decode()`` - a bare UTF-8 decode performed inside a
    *property*. A property cannot own an error contract: the
    ``UnicodeDecodeError`` it raises escapes ``dispatch``'s
    ``except HTTPException`` and surfaces as an unhandled ``500``, and
    ``parse_json`` is never entered with bytes at all, so the decode below it
    cannot run.

    The strict UTF-8 wire contract (spec-046 Decision 9) therefore needs two
    things from the sync transport, not one: a strict decode
    (``_RequestBodyBoundaryMixin.parse_json``) *and* the bytes arriving there
    undecoded. ``request_adapter_class`` is upstream's own per-view seam for the
    second half - every integration sets it (Django, Flask, Starlette, Sanic,
    Chalice, ...) - so the package view sets its own, and this subclass overrides
    exactly one property to match ``AsyncDjangoHTTPRequestAdapter.get_body``'s
    contract: raw bytes, handed to the one method that can answer a bad body with
    a response.

    This class is the package view's own body source, scoped to the package
    view: a consumer who mounts *Strawberry's own* view keeps upstream's adapter,
    which answers ``500`` for a BOM'd UTF-16 / UTF-32 body. Nothing here is gated
    by ``APPLY_UPSTREAM_PATCHES``.

    Subclassing rather than copying keeps every other adapter member upstream's.

    The async view needs no counterpart - upstream's
    ``AsyncDjangoHTTPRequestAdapter.get_body`` already returns
    ``self.request.body`` untouched, which is the contract this class reproduces
    for sync - and ``tests/test_views.py`` pins that so the asymmetry cannot
    silently become a gap.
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

    The ordering half of the body boundary (spec-046 Decision 18), stamped
    once, here, so both views get it and a URLconf author cannot forget it.
    The marks live on the callback the URL resolver holds, because that is the
    object the chain reads them off - the CSRF middleware reads ``csrf_exempt``
    there, and
    ``middleware/request_body.py::GraphQLRequestBodyBoundaryMiddleware`` reads
    its marker off the ``view_func`` it is handed. Putting them there rather
    than on ``dispatch`` for ``View.as_view`` to copy means a consumer subclass
    that overrides ``dispatch`` keeps the ordering too.

    The small wrapper has one second job: when the chain prepared this exact
    mount's view instance, ran ``setup``, and enforced its boundary, dispatch
    continues on that instance instead of constructing and setting up a second
    one. The opaque mount token and the URL arguments make the handoff exact even
    when ordinary Django decorators copy the callback's attributes or a decorator
    or later ``process_view`` changes what it is called with. If a wrapper
    dispatches another mount, or calls this one with other arguments, the callback
    builds a fresh view and applies its own limit. The chain checks the view it
    prepared first, so both limits apply.
    ``functools.wraps`` preserves the coroutine marking and Django's
    ``view_class`` / ``view_initkwargs`` that prepare the instance.

    ``csrf_exempt`` is the withdrawable exemption rather than a plain ``True``:
    it is false once a chain entry has run the request's boundary, so the
    deployment's configured CSRF class runs on this endpoint like on any other
    view, and true again once a package callback has taken the request. It stays
    true for a request whose callback that entry did not recognize, which keeps
    the arrangement below intact rather than losing the ordering. See
    :func:`_run_after_csrf_check` for why an exemption is what buys this
    endpoint *more* CSRF ordering rather than less, and for the two shapes that
    can still lose the ordering (a wrapper that drops the attributes, and a
    consumer middleware that reads the body inbound). A third is the fresh view
    above: the chain withdraws the exemption on the prepared view's measurement,
    so on a cookie-bearing multipart POST the fresh view's refusal follows the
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

    One mixin, one subject: the bytes of an incoming GraphQL request, and the
    two questions the package answers about them before Strawberry sees
    anything.

    1. **How many of them will be processed** - the cumulative request-body cap
       (spec-046 Decision 7), enforced through :meth:`_enforce_request_boundary`: by
       the boundary middleware on the view it prepares, otherwise by ``run``.
    2. **How they become text** - the strict UTF-8 wire contract (Decision 9),
       enforced by overriding ``parse_json`` for a ``bytes`` body and, for the
       multipart control documents Django decodes before the package sees them,
       by :meth:`_enforce_multipart_form_encoding` and
       :meth:`_reject_lossy_multipart_control_fields`. Overriding ``decode_json``
       answers an integer literal past the interpreter's digit limit, which
       upstream's ``json.loads`` refuses without a ``json.JSONDecodeError``,
       through upstream's own ``400``.

    The same ``parse_json`` also answers the parse failures upstream leaves as a
    ``500``: a document nested past the parser's C stack, and a body that parses
    but is not a GraphQL-over-HTTP envelope (see ``parse_json``); the two
    ``parse_multipart`` overrides answer a multipart ``operations`` / ``map`` pair
    whose file substitution raises one of :data:`_MULTIPART_TRAVERSAL_ERRORS`, or leaves
    a file in place of a batched operation, with Strawberry's own
    :data:`_MULTIPART_PARSE_REASON` ``400``.

    They belong together because they are the same boundary read twice: the cap
    decides which bytes reach the parse, and the parse decides how those exact
    bytes are decoded. Both are package policy that a consumer opts into by
    mounting a package view, and none of it is gated by ``APPLY_UPSTREAM_PATCHES``.

    Sits first in each view's bases so this mixin's attribute and its methods take
    precedence over any same-named attribute or method upstream may later add:
    ``max_request_body_bytes`` and ``parse_json`` resolve to this policy ahead of
    anything upstream defines, and a consumer subclass can still override any part.
    Mixin-FIRST is not what satisfies ``View.as_view``'s keyword guard - that guard
    is a ``hasattr`` over the whole MRO, so a mixin-last subclass would bind
    ``max_request_body_bytes=`` identically; precedence over upstream is the
    operative reason.

    **Precedence.** ``as_view(max_request_body_bytes=...)`` > the
    ``MAX_REQUEST_BODY_BYTES`` setting > the setting's own 1 MiB default. A
    ``None`` kwarg defers to the setting; ``None`` *in the setting* disables the
    cap project-wide. A single mount therefore cannot disable the cap for itself
    - only the project-wide setting can - which is the documented cost of
    keeping one sentinel instead of adding a second one to a URLconf-facing
    keyword.

    **What is counted.** Bytes the application actually received, not the
    client's ``Content-Length``: a declaration that is absent or lying cannot
    buy a larger body. A declared over-limit length is refused first, without
    reading the body at all; otherwise the real length decides. A body exactly
    at the limit is allowed. A multipart form POST is the exception, below.

    **How it is counted, and why that matters.** Never by
    ``len(request.body)``. That property performs an unbounded read of the whole
    request into one ``bytes`` value, so counting it would detect an over-limit
    body only *after* the attacker-sized allocation the cap exists to prevent -
    and Django 6.0.0 through 6.0.3 have no seekable-stream size check of their own
    to shrink that window. ``_request_body.py::body_exceeds_limit`` measures
    instead: a seekable ASGI spool is size-probed with ``seek`` / ``tell`` and
    refused with nothing read, a non-seekable stream is read in bounded chunks up
    to ``limit + 1`` bytes and no further, and a body an earlier middleware
    already cached is measured from that cache and still refused. A request stream
    whose read fails part way, which is what an aborted client looks like, is
    refused by the same ``413`` rather than escaping as a ``500``: that module
    answers a ``bool`` in the fail-closed direction and records the distinction
    server side, because the wire deliberately cannot carry it. An allowed body
    is handed back as a rewound stream rather than as a pre-filled cache, so
    ``HttpRequest.body`` still runs in full: Strawberry receives the original bytes
    byte-for-byte, and Django's own ``DATA_UPLOAD_MAX_MEMORY_SIZE`` ceiling
    fires inside that property. Whichever ceiling is lower wins.

    **Multipart, on a POST.** Held to its declared length alone; the bytes
    received are not counted. The carve-out is POST-scoped - a
    multipart content type on any other method is counted like any other body,
    which is the stricter direction (see :func:`_is_multipart_form_post`). The
    body is deliberately never
    materialized for a multipart request - reading it would pull the whole
    payload into memory and defeat Django's streaming upload handlers, breaking
    the ``Upload``-scalar path this package ships. A form declaring more than the
    cap is refused, so a mount that takes larger uploads needs a larger cap. One
    that declares less than it sends is not: under ASGI Django parses every byte
    received, under WSGI its stream ends at the declared length. With a declared
    length of zero, or none it can read, Django parses no field and no file.

    File count, per-file size and total file size have other owners. On a
    ``DjangoSchema`` they are the ``max_upload_*`` fields of
    ``resource_policy.py::ResourcePolicy``, checked once Django has parsed the form.
    During the parse Django applies ``DATA_UPLOAD_MAX_MEMORY_SIZE`` (to the non-file
    fields), ``DATA_UPLOAD_MAX_NUMBER_FIELDS`` and ``DATA_UPLOAD_MAX_NUMBER_FILES``,
    a CO-REQUIREMENT of this cap on any mount that enables uploads.
    ``FILE_UPLOAD_MAX_MEMORY_SIZE`` limits nothing: it decides when a file moves
    from memory to disk.

    **GET.** A no-op, on both halves: the view reads no body on GET, so the cap
    returns early, and a stray ``multipart/form-data`` ``Content-Type`` on a GET
    is not a form Django decodes either, so the encoding guard returns too (see
    :func:`_is_multipart_form_post`). The ``variables`` / ``extensions``
    query-param size is a separate concern, and :meth:`parse_query_params` keeps
    the body-envelope check off those parses.

    **The honest boundary** (spec-046 Decisions 7 and 8). For every body it counts,
    this guarantees that the application never parses, allocates a document from, or
    executes a schema against one over the limit, that measuring it reads at most
    ``limit + 1`` bytes, and that the rejection is a tested ``413``. A body an earlier
    middleware already materialized is refused too, though its allocation is done by
    then.

    For a **multipart** form the ``413`` answers the declared length alone. It is
    raised before ``request.POST``, ``request.FILES``, ``MultiPartParser``, or any
    upload handler is entered - because
    ``middleware/request_body.py::GraphQLRequestBodyBoundaryMiddleware`` runs this
    boundary from a chain position ahead of the CSRF middleware, or, where the
    chain did not run it for this request, because the package view's callback is
    exempt from that middleware at its outer dispatch callback and re-enters CSRF
    *after* this boundary (see
    :func:`_run_after_csrf_check`; ahead of the boundary, Django's
    ``CsrfViewMiddleware.process_view`` would parse the form to look for
    ``csrfmiddlewaretoken``). :func:`_boundary_view` names the three shapes that can
    lose that order; each still gets the ``413``, after a parse.

    What no application-level check can guarantee is that the bytes were never
    received: ``django.core.handlers.asgi.ASGIHandler.read_body`` has already
    drained the entire request into a spooled temporary file - rolling to disk
    past ``FILE_UPLOAD_MAX_MEMORY_SIZE`` - before any application cap can run. A
    reverse-proxy / ASGI-server cap is therefore a CO-REQUIREMENT of this one,
    not an alternative to it; this cap bounds what the application *processes*,
    never what the server *accepts*.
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

        The declaration half of the strict UTF-8 wire contract (spec-046
        Decision 9) for every body that is not a multipart form. ``parse_json``
        decodes those bytes as UTF-8 and nothing else, so a request that arrives as
        ``application/json; charset=iso-8859-1`` is one whose declaration the
        endpoint does not honour. Accepting it - which a decode-only contract does,
        for any body that happens to be valid UTF-8 - means the same byte sequence
        has two interpretations: this endpoint reads ``C3 A9`` as one character,
        while any hop that honours the declaration (a proxy, a WAF, an audit or
        signing layer) reads it as two. A parser differential of exactly that shape
        is what the decode narrowing exists to remove, so the declaration is part
        of the boundary rather than advice the endpoint ignores.

        Refused rather than honoured, because honouring it would re-open the
        multi-encoding success set Decision 9 closes, and because a client that
        cannot send UTF-8 must find out at the boundary instead of having its bytes
        reinterpreted.

        Which declarations this endpoint will not honour is
        :func:`_declared_charset_is_unhonourable`'s single answer, shared with the
        multipart guard's first condition so the two cannot come to disagree about
        it. Absent is not a declaration, and is the overwhelmingly common case: it
        leaves the strict decode as the only encoding contract, which is the
        stronger one because it inspects the bytes.

        Multipart is excluded here because it has its own, narrower owner
        (:meth:`_enforce_multipart_form_encoding`): Django consults that
        declaration itself and decodes the control documents before the package
        sees them, so the two guards must not both claim the same request shape.
        GET is excluded, the cap's own method scope. The endpoint reads no body on
        GET, yet a declaration there is not inert: Django promotes a usable
        ``charset`` onto ``request.encoding``, and a WSGI request decodes its whole
        query string with it. Every GET query-string parameter, ``operationName``
        as much as ``query``, ``variables`` and ``extensions``, is outside this
        contract (see :meth:`parse_json`).

        The ``400`` carries :data:`_JSON_PARSE_REASON` for the same reason every
        other refusal on this boundary does: a caller must not be able to attribute
        a rejection by message.
        """
        if request.method == "GET" or _is_multipart_form_post(request):
            return
        if _declared_charset_is_unhonourable(request):
            raise HTTPException(400, _JSON_PARSE_REASON)

    def _reject_lossy_multipart_control_fields(self, form: Mapping[str, str | bytes]) -> None:
        """Refuse ``operations`` / ``map`` that Django could not decode losslessly.

        The other half of the multipart wire contract, and the reason it cannot be
        ``parse_json``'s: by the time the package sees these fields they are
        ``str``, because ``django/http/multipartparser.py::MultiPartParser._parse``
        has already run them through ``force_str(data, encoding,
        errors="replace")``. The original bytes are gone and so is the decode
        failure - every byte sequence Django could not decode is now
        :data:`_REPLACEMENT_CHARACTER`. Detecting that marker is therefore how a
        malformed-UTF-8 control document is detected at all, and it is checked
        before ``json.loads`` runs, because a replaced byte often *repairs* the
        document into something that parses.

        **What this contract is, precisely.** An accepted multipart control
        document must use an effective UTF-8 encoding (see
        :meth:`_enforce_multipart_form_encoding`) and must survive Django's decode
        without a replacement marker. That is slightly narrower than "every valid
        UTF-8 document": a client that genuinely needs U+FFFD *as data* sends its
        six-character ASCII JSON escape instead, which is preserved exactly - only
        a **literal** U+FFFD in the serialized document is refused. Genuine
        multibyte UTF-8, including everything a browser's ``JSON.stringify``
        emits, is untouched, so this is not an ASCII-only contract.

        **Why the check lives here rather than in a private parser.** Django owns
        multipart framing, limits, and file streaming, and it must keep owning
        them: ``FileUploadHandler.receive_data_chunk`` is only called for file
        payloads, never for ``operations`` / ``map``; ``handle_raw_input``'s
        contract is to take over the *entire* multipart parse; and copying or
        subclassing ``MultiPartParser._parse`` would fork Django's parser into
        this package for every release it supports. Distinguishing a genuine
        literal U+FFFD from a replacement-generated one is not possible above
        Django's decode, and the root fix for that is an upstream Django public
        hook for strict, non-file multipart-field decoding. Until such a hook
        exists at the supported floor, the package must not own or copy Django's
        multipart parser, and this loss detector is the honest boundary instead.

        A ``bytes`` value (which Django never produces, but the adapter protocol
        permits) is left alone deliberately: it still carries its own encoding, so
        ``parse_json``'s strict decode is the correct owner of it, not this
        marker check.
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

        The strict UTF-8 wire contract (spec-046 Decision 9): the success set for
        a GraphQL-over-HTTP body is UTF-8, and UTF-8 only. Because the delegate
        never sees ``bytes``, ``json.loads``'s RFC 8259 encoding auto-detection
        cannot run, so UTF-16 / UTF-32 (BOM or BOM-less) and a leading UTF-8 BOM
        are not accepted request bodies - with **no rejection branch written
        for any of them**. The BOM of a multi-byte form is not valid UTF-8 and fails
        at the decode below. A BOM-less form fails there too unless its bytes happen to
        be valid UTF-8, as those of pure ASCII text are; it then decodes into text full
        of NULs, which upstream's own ``json.loads`` refuses as it refuses a UTF-8 BOM
        (deliberately not stripped and not decoded with
        ``utf-8-sig`` - Decision 10). Both routes end in the identical ``400``;
        only ``__cause__`` differs (``UnicodeDecodeError`` vs
        ``json.JSONDecodeError``).

        A ``str`` input is passed through **untouched** and never re-encoded:
        upstream's GET ``variables`` / ``extensions`` parses and the multipart
        ``operations`` / ``map`` form fields arrive already decoded by Django.
        For the multipart pair that pass-through is not the whole contract, and
        cannot be - the bytes were consumed by Django's own parser before this
        method could see them - so their encoding is enforced separately, and
        earlier, by :meth:`_enforce_multipart_form_encoding` and
        :meth:`_reject_lossy_multipart_control_fields`. The GET ``variables`` /
        ``extensions`` get no such treatment: they are ``str`` that Django decoded
        from the URL, not a body, and upstream's ``json.loads`` is their only parser
        here. The strict UTF-8 contract covers no GET query-string parameter,
        including the ``query`` and ``operationName`` that never reach this method:
        Django's decode turns an undecodable percent-escape into U+FFFD rather than
        refusing it, and under WSGI a usable declared ``charset`` chooses its codec
        (see :meth:`_enforce_body_charset_declaration`).

        A consumer who deliberately mounts Strawberry's own view keeps Strawberry's
        own semantics. The decode needs a second owner to be true on the sync
        transport: upstream's sync request adapter decodes inside a *property*
        before this method is entered, so the view supplies its own body source
        (:class:`_RawBodyRequestAdapter`) and ``bytes`` arrive here on both
        transports - see that class for the ``500`` upstream's eager decode
        answers without it.

        Two parse outcomes upstream leaves as a ``500`` are answered here too. A
        document nested past the parser's C stack raises ``RecursionError``, which
        upstream's ``except json.JSONDecodeError`` misses; it gets the same
        :data:`_JSON_PARSE_REASON` ``400``, ``__cause__`` the only discriminator. A
        body that parses to a JSON scalar, or to an array holding a non-object,
        reaches ``data.get("query")`` / ``item.get("query")`` in upstream's
        ``parse_http_body`` as an ``AttributeError``; it is refused with
        :data:`_ENVELOPE_REASON`. A well-typed array (``[]`` included) passes, so
        upstream's batch validation keeps enablement and size limits. The envelope
        check applies to the body and the multipart ``operations`` / ``map``
        fields, and not to the GET ``variables`` / ``extensions`` parses
        (:meth:`parse_query_params`), whose per-param handling upstream owns.

        Both package views inherit this one method, so sync and async cannot
        diverge; ``super()`` keeps delegating to upstream's ``parse_json`` rather
        than reimplementing any part of it, so upstream stays the only JSON
        parser in the path.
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

    The sync view's ``run`` calls the wrapped function after the body boundary, and
    ``csrf_protect`` checks the token on the way in: that is the view-owned order
    (spec-046 Decision 18). The async view makes the check just before its own
    continuation instead; see :func:`_async_run_after_csrf_check`.

    Django's ``CsrfViewMiddleware.process_view`` reads
    ``request.POST.get("csrfmiddlewaretoken", "")`` for every cookie-bearing POST,
    even one that will end up authenticating with the ``X-CSRFToken`` header, and
    on a multipart request that single read is what invokes ``MultiPartParser``
    and the project's upload handlers. Because ``process_view`` runs *before* the
    view, under a global ``CsrfViewMiddleware`` the package's declared-size gate is
    reached only after Django has already parsed - and possibly spooled to disk -
    the very body the gate exists to refuse.

    This function is the fallback arrangement, and what it costs is the reason
    ``middleware/request_body.py::GraphQLRequestBodyBoundaryMiddleware`` exists:
    ``csrf_protect`` is built from Django's *stock* ``CsrfViewMiddleware``, so on a
    project whose ``MIDDLEWARE`` names a subclass this continuation would run the
    base implementation in that subclass's place. A deployment that installs the
    middleware gets the ordering from the chain instead, the exemption withdraws
    itself, its own class runs, and this continuation becomes a no-op through
    Django's ``csrf_processing_done``. Everything below describes the arrangement
    that applies when it is not installed.

    The ordering is composition Django documents rather than machinery the package
    invents: :func:`_boundary_view` marks the callback the URL resolver
    holds - exactly the object ``process_view`` reads the mark off - so
    the project's global ``CsrfViewMiddleware.process_view`` skips the callback
    without touching ``request.POST`` (its ``process_request`` may still run, which
    parses nothing), and the view re-enters CSRF from *inside* ``run``, after the
    boundary, by calling this function through ``csrf_protect``.

    **This is an ordering mechanism, not a CSRF bypass.** ``csrf_protect`` is
    ``decorator_from_middleware(CsrfViewMiddleware)``: the same class, running its
    real ``process_request`` / ``process_view`` / ``process_response``, so cookie
    and header tokens, form tokens, ``Origin`` and ``Referer`` checks,
    ``CSRF_FAILURE_VIEW``, cookie rotation and ``Vary: Cookie`` all behave exactly
    as they did. Django anticipates this composition explicitly -
    ``process_response`` clears ``CSRF_COOKIE_NEEDS_UPDATE`` so "both a decorator
    and middleware" cannot double-set the cookie, and ``_accept`` sets
    ``request.csrf_processing_done`` so the check cannot run twice. Each
    view's CSRF step is package-owned and unconditional: there is no setting that
    turns it off, which also means the package's GraphQL endpoint stays
    CSRF-protected on a project that forgot ``CsrfViewMiddleware`` entirely.

    It is a module-level function decorated once at import, not a per-request
    decoration, so its ``CsrfViewMiddleware`` instance has the same lifetime a
    ``MIDDLEWARE`` entry has. ``delegate`` is
    passed *in* rather than closed over so the function stays stateless and both
    views can share one shape; the first positional parameter has to be the
    request because that is the view signature ``csrf_protect`` calls.

    **What this does NOT guarantee, stated rather than assumed.** Three limits,
    each of them a property of the surrounding stack rather than of this function:

    - It orders the package's own CSRF check behind the body boundary, and
      nothing else. **Any consumer middleware that touches ``request.POST`` (or
      ``request.body``) on the way in still runs before the view and therefore
      still beats the gate.** The cap then measures a body that is already
      materialized and refuses it (see ``_request_body.py``'s first rung), which
      is all that is left to do; a project that cares about the ordering for
      multipart must not parse the request in middleware.
    - A ``csrf_exempt`` mark reaches ``process_view`` only if it is on the
      callback the URL resolver holds. :func:`_boundary_view` puts it there, and
      every Django view decorator carries it onward through ``functools.wraps`` -
      so ``ensure_csrf_cookie(View.as_view(...))`` keeps it, and so does a consumer
      subclass that overrides ``dispatch``. A hand-written wrapper function that
      calls the view without copying its ``__dict__`` does NOT, and loses the
      ORDERING - but keeps the protection: CSRF then runs as middleware and again
      from the view, where it short-circuits on ``csrf_processing_done``.
    - An ``HTTPException`` raised *inside* the protected continuation, by Strawberry or
      by this module's own parse overrides, unwinds through here to upstream's
      ``dispatch`` (the boundary's refusals are raised before it) and never reaches
      ``csrf_protect``'s ``_post_process_request``, so the inner
      ``process_response`` does not run on that path and the response carries no
      rotated CSRF cookie from *this* decorator. The project's global
      ``CsrfViewMiddleware.process_response`` still runs and still honours
      ``CSRF_COOKIE_NEEDS_UPDATE``, so a project with the middleware installed
      loses nothing; a project without it gets an error response with no cookie
      refresh. That is left as-is deliberately - papering over it would mean
      re-implementing part of the middleware chain to catch and re-raise, which is
      exactly the ownership this function refuses to take.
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

    A subclass of ``strawberry.django.views.GraphQLView`` that overrides the
    request's way in. The raw request body: the cumulative cap, enforced before
    the view parses anything (spec-046 Decision 7), and the strict UTF-8 decode of the
    bytes that survive it (``parse_json``, Decision 9). The documents the
    request carries: the GET ``variables`` / ``extensions`` parameters
    (``parse_query_params``), the multipart ``operations`` / ``map`` fields
    (``parse_multipart``, which refuses lossily-decoded control fields and a
    malformed ``map``), and the JSON decode of each of those and of the body
    (``decode_json``), which answers an integer literal past the interpreter's
    digit limit with upstream's own ``400`` instead of a ``500`` (Decision 9).
    The rest is inherited: every upstream ``as_view()`` keyword still
    applies and behaves identically - ``schema``, ``graphql_ide``,
    ``allow_queries_via_get``, ``multipart_uploads_enabled``, and
    ``subscription_protocols`` - as do the
    ``get_context`` / ``get_root_value`` / ``process_result`` hooks a consumer
    may override. The one package keyword it adds is
    ``max_request_body_bytes=``, whose contract lives on
    ``_RequestBodyBoundaryMixin``.

    Like upstream's view it is generic over Strawberry's ``Context`` and
    ``RootValue`` type variables (each defaulting to ``None``), so a consumer
    whose ``get_context`` returns its own context type subclasses
    ``DjangoGraphQLView[MyContext, None]``; the async twin takes the same two
    parameters.

    It exists as a package-owned symbol so the URLconf entry, the documented
    recipe, and the transport bounds the package owns on the HTTP path all name
    one class instead of forking between "upstream's view" and "the package's"
    (spec-046 Decision 6).

    Beyond those it overrides upstream's ``request_adapter_class``, with a subclass
    that hands the raw body bytes to ``parse_json`` instead of decoding them inside
    a property, so the strict decode is reached on the sync transport; see
    :class:`_RawBodyRequestAdapter`.

    The ordering half of the body boundary - the marks on the callback ``as_view``
    returns - comes from the one :func:`_boundary_view`, so it cannot diverge
    between the two transports; see also :func:`_run_after_csrf_check`.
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

    ``AsyncGraphQLView.as_view`` marks the returned view as a coroutine function,
    so Django dispatches it on the event loop rather than an executor thread, and
    resolvers run there. Which view to mount therefore follows the consumer's
    resolvers, not the transport: this one for ``async def`` resolvers (a plain
    ``def`` resolver that reads the database raises Django's "You cannot call
    this from an async context" here), ``DjangoGraphQLView`` for plain ``def``
    ones (it cannot run an ``async def`` resolver).

    It carries the same ``max_request_body_bytes=`` keyword, the same cap
    contract, the same strict UTF-8 wire contract and the same refusal of an
    over-long integer literal in any JSON document it parses - all four from the
    one shared mixin, so the two transports cannot diverge. The cap check is
    synchronous on both: it reads ``request.META`` and at most ``limit + 1`` bytes, so
    a body it counts is never an unbounded synchronous read on the event loop. A
    multipart form is not counted; the CSRF check reads it, off the loop.

    It carries the same ``csrf_exempt``-then-``csrf_protect`` ordering as its sync
    twin; see :func:`_run_after_csrf_check`.

    What the sync twin has no counterpart for is one worker hop between the body
    boundary and the operation. It evaluates ``request.user``
    (:func:`_evaluate_request_user`), so code that reads the request actor
    on the event loop - a plain sync resolver, an ``async def get_queryset`` - never
    performs the session and user lookup there. Then it runs the CSRF check, so the
    project code Django calls from it may read the database, as it may on the sync view
    (:func:`_async_run_after_csrf_check`). A synchronous ``get_queryset`` runs
    in a thread-sensitive worker on this view and inline on the sync view, whose
    resolvers already run in a sync context.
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
