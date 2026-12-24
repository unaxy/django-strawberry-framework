"""The one place the package touches Django's private request-body internals.

``views.py``'s cumulative body cap (spec-046 Decision 7) needs an answer to
exactly one question - "is this request body larger than ``limit`` bytes?" - and
it must obtain that answer *without* first materializing the body it may be
about to refuse. :func:`body_exceeds_limit` is that answer, and this module is
the only file in the package that names ``HttpRequest._stream``,
``HttpRequest._body``, or ``HttpRequest._read_started``. Centralizing them here
rather than spreading them across the two view classes is what makes the
compatibility surface with Django's request object auditable from one file and
pinnable to one documented contract.

Why the public API cannot do this
---------------------------------

Accessing ``HttpRequest.body`` asks Django to materialize the request body under
Django's upload rules. By the time ``len(request.body)`` can compare against the
package limit, Django has already materialized the body. On ASGI that read uses
a ``SpooledTemporaryFile`` which ``django.core.handlers.asgi.ASGIHandler.read_body``
may already have rolled to disk past ``FILE_UPLOAD_MAX_MEMORY_SIZE``. For the async
view, accessing the property reads the spool synchronously on the event loop.

Django's own ``HttpRequest.body`` narrows that window, unevenly across the
supported range: every release compares ``CONTENT_LENGTH`` against
``DATA_UPLOAD_MAX_MEMORY_SIZE`` before reading; the 5.2.x series from the
``Django>=`` floor and the 6.x series from 6.0.4 also seek a *seekable* stream to
its end to check the real buffered size, but 6.0.0 through 6.0.3 do not; and only
the 5.2.x series reads at most one byte past that limit from a stream it could not
size. Every one of those checks is against Django's setting, not the package's
cap, and ``DATA_UPLOAD_MAX_MEMORY_SIZE = None`` turns all of them off, leaving the
read unbounded. The package cap therefore has to measure the body itself on every
supported release, and measuring it means reaching for the stream Django keeps
private.

The Django contract this module pins
------------------------------------

The following holds in Django's request, handler and test-client modules at both
ends of the supported range: the ``Django>=`` floor pinned in ``pyproject.toml``
and the newest release ``uv.lock`` resolves. The three attributes behave
identically across them; only ``body``'s own size checks differ, and none of those
checks reads the package's cap.

- ``_body`` is set as an *instance* attribute, once, by ``HttpRequest.body``
  after it has read the stream. Neither release declares a class-level default,
  so ``hasattr(request, "_body")`` is an exact test for "the body has already
  been materialized" - the same test ``HttpRequest.body`` and
  ``_load_post_and_files`` themselves perform.
- ``_read_started`` is initialized to ``False`` by ``WSGIRequest.__init__`` and
  ``ASGIRequest.__init__`` - **not** by ``HttpRequest.__init__``, so a bare
  ``HttpRequest`` has no such attribute - and set to ``True`` by
  ``HttpRequest.read`` / ``readline``. ``HttpRequest.body`` raises
  ``RawPostDataException`` when it is true and ``_body`` is absent.
- ``_stream`` is the byte source. ``ASGIRequest`` assigns the
  ``SpooledTemporaryFile`` that ``read_body`` filled; ``WSGIRequest`` assigns a
  ``LimitedStream`` that truncates reads at ``CONTENT_LENGTH``;
  ``django.test.AsyncRequestFactory`` also assigns a ``LimitedStream``. After
  materializing, ``HttpRequest.body`` closes the old stream and replaces it with
  ``BytesIO(self._body)``, so substituting a rewound ``BytesIO`` for a consumed
  stream is a shape Django both produces and accepts.

Note which attribute this module never writes: ``_body``. Filling Django's cache
would make ``HttpRequest.body`` short-circuit past its own
``DATA_UPLOAD_MAX_MEMORY_SIZE`` check, so the bounded branch hands its bytes back
as a *stream* instead and leaves the property fully in charge (see
:func:`body_exceeds_limit`). The package's job is to add a ceiling, never
to remove Django's.

Seekability, measured rather than assumed
-----------------------------------------

- ``LimitedStream`` subclasses ``io.IOBase``, so it *declares* ``seekable()`` and
  returns ``False``. WSGI and the async test client therefore take the
  bounded-read branch.
- ``tempfile.SpooledTemporaryFile`` is seekable in fact on every supported
  Python, but only *declares* it from 3.11, where it became an ``io.IOBase``
  subclass. On the **Python 3.10 floor the attribute is absent entirely**
  (verified: ``hasattr(spool, "seekable")`` is ``False`` at 3.10.19 and ``True``
  at 3.14.2), while ``tell()`` / ``seek()`` work and return positions on both.
  That is why :func:`_measured_remaining` believes ``seekable()`` when the method
  exists and otherwise defers to ``tell()``: anything narrower would silently drop
  the ASGI spool onto the read branch at the exact floor the boundary protects.

What this module deliberately does not do
-----------------------------------------

It never raises ``HTTPException`` and never looks at settings: the cap's policy -
which limit applies, and what the ``413`` says - stays in
``views.py::_RequestBodyBoundaryMixin``. It never sees a multipart form POST either:
the view applies only the declared-length check to one and returns before calling
here, leaving the body to Django's streaming upload handlers (spec-046 Decision 7).

Django's ``HttpRequest.read`` translates a stream ``OSError`` into
``UnreadablePostError``. When the bounded read cannot complete,
:func:`body_exceeds_limit` returns ``True`` and the client receives the ordinary
body-limit response; the server records a ``WARNING`` with the traceback
(:data:`_UNREADABLE_STREAM_LOG_MESSAGE`).
"""

from __future__ import annotations

import os
from io import BytesIO
from typing import TYPE_CHECKING

from . import logger
from .utils._narrowing import call_method, read_attr, require_instance

if TYPE_CHECKING:
    from django.http import HttpRequest


__all__ = ("body_exceeds_limit",)


#: Ceiling on one bounded ``read()`` call. The bounded branch never reads more
#: than ``limit + 1`` bytes in total, so this caps the size of a single
#: allocation on the way there: a mount configured with a very large limit must
#: not turn one hostile request into one very large ``read()``. A body that arrives
#: in one read is handed back without being copied, and at this size every body the
#: default limit allows fits in one.
_READ_CHUNK_BYTES = 1024 * 1024

#: The server-side record of a bounded read that could not complete. It is a
#: ``WARNING`` - a broken client stream is a condition a deployment should be able
#: to see, not this process's error - and carries ``exc_info``, because the
#: traceback is the actionable part: it names whether the request stream died, the
#: consumed stream refused to close, or the replacement could not be installed.
#: ``logger.exception`` would say the same thing at ``ERROR``, which would classify
#: an aborted upload as a package failure.
_UNREADABLE_STREAM_LOG_MESSAGE = (
    "The GraphQL request-body cap could not finish its bounded read of this request's stream "
    "(%s), so the body is reported as over-limit (fail closed) rather than passed on "
    "unmeasured or allowed to escape as a server error. The client sees the endpoint's "
    "ordinary body-limit rejection, which says nothing about this condition by design - so a "
    "burst of these for requests that are NOT oversized is a broken or aborted client stream, "
    "or a stream a middleware installed that cannot be read or closed, not the configured "
    "limit."
)


def body_exceeds_limit(request: HttpRequest, limit: int) -> bool:
    """Measure a request body against the byte limit.

    Choose the cheapest available measurement in this order.

    1. **Already materialized** (``_body`` present, e.g. a urlencoded body some
       consumer middleware read on the way in). The allocation happened before
       this measurement and cannot be undone, so the length is simply measured -
       the caller must still refuse an over-limit body rather than process it.
       Django's own ``CsrfViewMiddleware`` caches a urlencoded body too, when its
       token check reads ``request.POST``. Both arrangements of spec-046
       Decision 18 run that check after a measurement, so a view that measures the
       request again, such as the one a routed wrapper dispatches, can meet that
       cache here.
    2. **Measurable without reading** (a seekable stream, which is what ASGI's
       spooled body file is). The size is probed with ``seek`` / ``tell``, the
       original position is restored, and nothing is read or copied. The probe
       leaves the existing ASGI spool in place.
    3. **Bounded read** (a non-seekable stream or a probe that needs
       confirmation, see :func:`_measured_remaining`). The body is read in
       chunks up to ``limit + 1`` bytes. That last byte distinguishes a body
       exactly at the limit from one over it. An allowed body is handed back as a
       rewound stream, so ``HttpRequest.body`` still runs normally over the
       original bytes and Django's own ceiling still applies. A read that cannot
       complete answers ``True`` without a measurement, and logs one ``WARNING``.

    Returns ``False`` without measuring anything in two states the package
    cannot bound and must not pretend to: no ``_stream`` at all (a synthetic
    ``HttpRequest``), and a stream some earlier component already read from
    without caching ``_body``. Django's ``request.body`` raises
    ``RawPostDataException`` in the second state. Deferring preserves the property's
    error for the component that accesses it.
    """
    if hasattr(request, "_body"):
        return len(request._body) > limit
    stream = read_attr(request, "_stream", None)
    if stream is None or getattr(request, "_read_started", False):
        return False
    remaining = _measured_remaining(stream)
    if remaining is not None:
        return remaining > limit
    # The bounded read. A failure reading the request stream, closing it, or installing the
    # replacement means the package cannot prove this body is within the limit, so it answers
    # the fail-closed ``True`` and the caller's ordinary ``413``: an aborted or broken client
    # (a non-seekable stream whose ``read`` raises ``OSError``, re-raised by Django as
    # ``UnreadablePostError``) would otherwise propagate through
    # ``views.py::_RequestBodyBoundaryMixin`` and past upstream's ``except HTTPException`` as
    # a ``500`` and an error log. ``Exception``, never ``BaseException``: cancellation and
    # process-control exceptions still propagate. A partially consumed stream is left as it
    # is (``_read_started`` stays ``True``, ``_body`` is never written), so anything
    # downstream that reached for the body would get Django's own ``RawPostDataException``
    # rather than the collected prefix; the caller refuses the request instead.
    try:
        # Reads through ``request.read`` so Django keeps its own bookkeeping: it sets
        # ``_read_started`` and translates a stream ``OSError`` into ``UnreadablePostError``.
        # Over the limit the loop stops at ``limit + 1`` bytes, the chunks are never joined
        # and the rest of the request stays unread.
        chunks: list[bytes] = []
        read_so_far = 0
        while read_so_far <= limit:
            chunk = request.read(min(_READ_CHUNK_BYTES, limit + 1 - read_so_far))
            if not chunk:
                break
            chunks.append(chunk)
            read_so_far += len(chunk)
        if read_so_far > limit:
            return True
        # Under the limit the prefix IS the whole body (the loop exits early only on
        # end-of-stream), handed back as an equivalent byte source rather than by pre-filling
        # Django's cache: writing ``request._body`` would make ``HttpRequest.body``
        # short-circuit on it and disable Django's own ``DATA_UPLOAD_MAX_MEMORY_SIZE`` ceiling
        # (a ``CONTENT_LENGTH`` comparison, plus a seekable-size check on the releases that
        # have one, which the ``BytesIO`` satisfies); the package adds a ceiling, never
        # removes one. The new stream contains the complete body at position zero.
        # Reset ``_read_started`` to ``False`` so Django can materialize it.
        _ = call_method(stream, "close")
        request._stream = BytesIO(b"".join(chunks))
        # basedpyright: django-stubs omits HttpRequest._read_started, which HttpRequest.body
        # reads; the omission reads as an unknown attribute
        request._read_started = False  # pyright: ignore[reportAttributeAccessIssue]
    except Exception:
        logger.warning(_UNREADABLE_STREAM_LOG_MESSAGE, type(stream).__name__, exc_info=True)
        return True
    return False


def _measured_remaining(stream: object) -> int | None:
    """Return the unread byte count of ``stream``, or ``None`` to measure it by reading.

    A stream that declares ``seekable()`` false is believed without being poked.
    One with no ``seekable`` method at all - the Python 3.10
    ``SpooledTemporaryFile``, the ASGI body file at the supported floor - is asked
    for its position instead. A ``tell()`` raising ``OSError``, which
    ``io.UnsupportedOperation`` is, sends it to the bounded read. Otherwise the
    stream is sought to its end and back to where it started, and nothing is read.

    A non-positive count is left for the bounded read to confirm. A stream can
    under-report its end position. A genuinely empty stream reaches end-of-stream
    on the first read.
    """
    if hasattr(stream, "seekable") and not call_method(stream, "seekable"):
        return None
    try:
        position = require_instance(call_method(stream, "tell"), int)
    except OSError:
        return None
    end = require_instance(call_method(stream, "seek", 0, os.SEEK_END), int)
    _ = call_method(stream, "seek", position)
    if end <= position:
        return None
    return end - position
