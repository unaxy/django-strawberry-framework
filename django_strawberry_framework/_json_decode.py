"""Strawberry's JSON decode seam, refusing an over-long integer literal as malformed JSON.

``json.loads`` raises a plain ``ValueError``, not a ``JSONDecodeError``, for an integer literal
longer than CPython's integer string conversion limit (``sys.get_int_max_str_digits``, 4300
digits by default, present from 3.10.7 on and configurable per process). Strawberry decodes
every JSON document a request carries, over HTTP and WebSocket, through
``strawberry.http.base.BaseView.decode_json``, whose callers answer a ``JSONDecodeError`` and
nothing else. Without the translation such an HTTP body or GET parameter would be an unhandled
``500``, and such a frame would close the package WebSocket consumer with ``1011`` as a
server-side failure.

:func:`decode_json` is the override body the package's HTTP views and WebSocket consumer
share. It re-raises that refusal as the ``json.JSONDecodeError`` upstream already answers, so
the package writes no status, message or close of its own (spec-046 Decision 9). It is package
policy (spec-047 Decision 13), not gated by ``APPLY_UPSTREAM_PATCHES``.

The translation is scoped by type, never by message: CPython's text differs
between 3.10 and 3.11+, and a configured limit changes the number in it. It
applies to any exception of exactly ``ValueError`` from the decode chain, a
cooperating consumer decoder's own included (``JSONDecodeError`` and
``UnicodeDecodeError`` are subclasses and pass through untouched).

A document nested past the recursion limit raises ``RecursionError`` and is not answered
here: ``views.py::_RequestBodyBoundaryMixin.parse_json`` answers it on HTTP and the
consumer's loop containment on WebSocket.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ("decode_json",)


def decode_json(decode: Callable[[str | bytes], object], data: str | bytes) -> object:
    """Return ``decode(data)``, re-raising an exact ``ValueError`` as ``JSONDecodeError``.

    ``decode`` is the caller's ``super().decode_json``. The translated error
    carries no document or position (the scanner reports neither); the
    original ``ValueError`` is its ``__cause__``.
    """
    try:
        return decode(data)
    except ValueError as exc:
        if type(exc) is not ValueError:
            raise
        raise json.JSONDecodeError(str(exc), "", 0) from exc
