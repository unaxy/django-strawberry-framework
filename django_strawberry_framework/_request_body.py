"""The one place the package touches Django's private request-body internals.

:func:`body_exceeds_limit` answers one question for ``views.py``'s cumulative body cap
(spec-046 Decision 7): "is this request body larger than ``limit`` bytes?" This module is the
only file in the package that names ``HttpRequest._stream``, ``HttpRequest._body``, or
``HttpRequest._read_started``.

The public API cannot answer it. ``HttpRequest.body`` materializes the body before
``len(request.body)`` can compare it. Its own size checks differ by release (Django 6.0.0
through 6.0.3 compare the declared ``CONTENT_LENGTH`` alone), read Django's setting and not
the package's cap, and are all off under ``DATA_UPLOAD_MAX_MEMORY_SIZE = None``.

The Django contract this module pins
------------------------------------

The three attributes behave identically at both ends of the supported range: the
``Django>=`` floor pinned in ``pyproject.toml`` and the newest release ``uv.lock`` resolves.

- ``_body`` is set as an *instance* attribute, once, by ``HttpRequest.body`` after it has
  read the stream. Django declares no class-level default, so ``hasattr(request, "_body")``
  is an exact test for "the body has already been materialized", the one Django itself makes.
- ``_read_started`` is initialized to ``False`` by ``WSGIRequest.__init__`` and
  ``ASGIRequest.__init__`` - **not** by ``HttpRequest.__init__``, so a bare ``HttpRequest``
  has no such attribute - and set to ``True`` by ``HttpRequest.read`` / ``readline``.
  ``HttpRequest.body`` raises ``RawPostDataException`` when it is true and ``_body`` is
  absent.
- ``_stream`` is the byte source: the ``SpooledTemporaryFile`` that ``read_body`` filled on
  ``ASGIRequest``, a ``LimitedStream`` that truncates reads at ``CONTENT_LENGTH`` on
  ``WSGIRequest`` and from ``django.test.AsyncRequestFactory``. After materializing,
  ``HttpRequest.body`` closes the old stream and replaces it with ``BytesIO(self._body)``, so
  substituting a rewound ``BytesIO`` for a consumed stream is a shape Django both produces
  and accepts.

This module never writes ``_body``. Filling Django's cache would make ``HttpRequest.body``
short-circuit past its own ``DATA_UPLOAD_MAX_MEMORY_SIZE`` check, so the bounded branch hands
its bytes back as a *stream*. The package adds a ceiling and never removes Django's.

Seekability
-----------

- ``LimitedStream`` *declares* ``seekable()`` and returns ``False``, so WSGI and the async
  test client take the bounded-read branch.
- ``tempfile.SpooledTemporaryFile`` is seekable in fact on every supported Python, but on the
  **Python 3.10 floor it has no ``seekable`` attribute at all**. :func:`_measured_remaining`
  therefore believes ``seekable()`` when the method exists and otherwise defers to
  ``tell()``; anything narrower would silently drop the ASGI spool onto the read branch at
  that floor.

What this module deliberately does not do
-----------------------------------------

It never raises ``HTTPException`` and never looks at settings: which limit applies, and what
the ``413`` says, stays in ``views.py::_RequestBodyBoundaryMixin``. It never sees a multipart
form POST either: the view applies only the declared-length check to one. When the bounded read
cannot complete, :func:`body_exceeds_limit` returns ``True``, the client receives the ordinary
body-limit response, and the server records a ``WARNING`` with the traceback.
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

    1. **Already materialized** (``_body`` present, e.g. a urlencoded body some consumer
       middleware, or Django's own CSRF check before a routed wrapper's second view, read on
       the way in). The allocation cannot be undone, so the length is simply measured; the
       caller must still refuse an over-limit body.
    2. **Measurable without reading** (a seekable stream, which is what ASGI's spooled body
       file is). The size is probed with ``seek`` / ``tell``, the original position is
       restored, and nothing is read or copied.
    3. **Bounded read** (a non-seekable stream or a probe that needs confirmation, see
       :func:`_measured_remaining`). The body is read in chunks up to ``limit + 1`` bytes. That
       last byte distinguishes a body exactly at the limit from one over it. An allowed body
       is handed back as a rewound stream, so ``HttpRequest.body`` still runs normally over
       the original bytes and Django's own ceiling still applies. A read that cannot complete
       answers ``True`` without a measurement, and logs one ``WARNING``.

    Returns ``False`` without measuring anything in two states the package cannot bound: no
    ``_stream`` at all (a synthetic ``HttpRequest``), and a stream some earlier component
    already read from without caching ``_body``. In the second Django's ``request.body``
    raises ``RawPostDataException`` for the component that accesses it.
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
