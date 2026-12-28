"""Shape-agnostic read / write / delete helpers for Strawberry's ``info.context``.

Spec: ``docs/SPECS/spec-047-resource_policy-0_0_14.md``.

``info.context`` can take several shapes:

- ``None`` - Strawberry's default when no ``context_value`` is provided.
- An object - the typical Strawberry context (attribute access).
- A dict - consumers sometimes pass a plain dict.
- A frozen object - ``MappingProxyType``, frozen dataclass, ``pydantic`` model
  with ``frozen=True``.

Two subsystems hand off through the request context and therefore share these
helpers: the optimizer's plan / elision / strictness stashes
(``optimizer/_context.py``) and the request resource policy
(``resource_policy.py``). Centralizing the dispatch means a future broadening
(a new context shape, a new exception class to swallow on write) lands in one
place.

Defensive-coerce stance (package-wide). Reflective shape reads off Strawberry /
graphql-core / Django descriptors use the pattern ``getattr(obj, name, None) or
{}``. That is *correct* for upstream descriptors whose attribute may legitimately
be absent or ``None``, and is the opposite of the posture taken for
consumer-supplied input (see ``conf.py``'s module docstring). The two should not
be conflated when refactoring.
"""

from __future__ import annotations

from typing import Final

from ._narrowing import del_item, get_item, is_dict, set_item

__all__ = (
    "MISSING",
    "clear_context_key",
    "get_context_value",
    "stash_on_context",
)

MISSING: Final = object()
"""Sentinel distinguishing a missing context key from one explicitly stashed as ``None``.

Public because the distinction is not private to the read: any caller that
stashes over an existing key and means to put the context back has to be able to
say "this key was ABSENT", and a consumer that mints its own sentinel for that
is one ``is`` comparison away from restoring the wrong thing.
"""


def get_context_value(context: object, key: str, default: object = None) -> object:
    """Return ``key`` from an object-or-dict context, or ``default``.

    Dispatch mirrors ``stash_on_context`` so the read and write paths stay
    symmetric:

    - ``None`` short-circuits to ``default`` so callers can pass
      ``getattr(info, "context", None)`` without an extra guard.
    - ``dict`` instances (and subclasses) take the mapping branch via
      ``context.get(key, default)``; this matches Strawberry's normal
      usage and lets ``Box``-style dict subclasses that *also* expose
      attribute access still resolve through the mapping first (through
      the subclass's own ``get``; one overriding only ``__getitem__`` is
      read by ``dict.get``, which does not call it).
      Values stashed by code outside this module via ``setattr`` on a
      dict subclass are intentionally invisible to this branch - the
      read helper preserves write/read symmetry with
      ``stash_on_context``, which routes ``dict`` writes through
      ``__setitem__``.
    - Non-``dict`` contexts try attribute access first via ``getattr``;
      if the attribute is genuinely absent (sentinel ``MISSING``) the
      helper falls through to ``context[key]``. The fallback is
      load-bearing for non-``dict`` mappings whose values were stashed
      via ``__setitem__`` because their object disallowed ``setattr``
      (e.g. ``__slots__`` classes, or consumer contexts like
      ``strawberry-graphql-django``'s ``StrawberryDjangoContext`` whose
      ``__getitem__`` is bridged to ``__getattribute__``). Pinned by
      ``tests/utils/test_context.py::test_context_stash_round_trips_and_clears_object_dict_and_slots_mapping``
      (``__slots__`` mapping shape) and
      ``tests/utils/test_context.py::test_get_context_value_swallows_attribute_error_from_getitem``
      (bridged-``AttributeError`` shape) - a future refactor that
      removes this fallback must trip those pins.
    - A missing key is an unavailable key and returns ``default``: the
      ``KeyError`` / ``TypeError`` / ``AttributeError`` a read documents for
      an absent key or a non-subscriptable context, from the attribute read
      as well as the item read. Anything else a consumer context's own
      descriptor or mapping method raises is its behaviour and propagates.
    """
    if context is None:
        return default
    if not is_dict(context):
        try:
            val: object = getattr(context, key, MISSING)
        except KeyError:
            # A dict-backed delegating context raises its mapping's KeyError
            # for an absent key; getattr's default absorbs only
            # AttributeError. It is the unavailable key the item read below
            # documents, so it falls through to that read like MISSING.
            val = MISSING
        if val is not MISSING:
            return val
    try:
        if is_dict(context):
            found: object = context.get(key, default)
            return found
        # Item access is attempted on any context shape: one without ``__getitem__``
        # raises ``TypeError``, which the ``except`` below turns into ``default``.
        return get_item(context, key)
    except (KeyError, TypeError, AttributeError):
        # A missing key, a non-subscriptable context, or a ``__getitem__``
        # bridged to attribute access all mean that this key is unavailable.
        return default


def stash_on_context(context: object, key: str, value: object) -> None:
    """Stash ``value`` on ``context`` under ``key``; silently skip if impossible.

    A ``dict`` (subclasses included) is written as a mapping, the branch
    ``get_context_value`` reads it by. Any other context takes ``setattr`` first, then
    ``__setitem__`` for one that refuses attributes (``__slots__``, a ``pydantic`` model, a
    bridged context such as ``StrawberryDjangoContext``). ``None`` and a read-only context (a
    ``MappingProxyType``, a frozen dataclass, a locked ``QueryDict``) are skipped, because a
    stash must not abort the resolver chain. Any other exception a custom mapping raises
    propagates.

    A stash that cannot land is not a silent loss of a bound: the budget an operation arms
    never depends on it, and with no budget armed a read that misses returns the package
    default policy (``resource_policy.py::policy_from_info``), never "unbounded".
    """
    if context is None:
        return
    if not is_dict(context):
        try:
            setattr(context, key, value)
        except (AttributeError, TypeError, ValueError):
            # ``pydantic`` refuses an undeclared name with ``ValueError``. Fall through to
            # the mapping write, as ``get_context_value`` falls through to the mapping read.
            pass
        else:
            return
    try:
        # Every context shape is tried: one without ``__setitem__`` raises ``TypeError``,
        # absorbed below like a frozen mapping's.
        set_item(context, key, value)
    except (TypeError, AttributeError):
        # A locked ``QueryDict`` raises ``AttributeError``, every other frozen mapping
        # ``TypeError``.
        return


def clear_context_key(context: object, key: str) -> None:
    """Delete ``key`` from ``context`` via the same access mode ``stash_on_context`` uses.

    Dispatch mirrors ``stash_on_context`` exactly: the ``dict``-vs-object
    decision is a guard *around* the ``delattr`` block (skipped for ``dict``
    instances) that falls through to one shared mapping-delete tail, rather
    than a separate unguarded ``dict`` fast-path. A locked ``QueryDict`` is a
    ``dict`` subclass whose mutation raises ``AttributeError``, so a
    ``.pop()``-based fast-path would raise uncaught; routing every mapping
    through the guarded ``del context[key]`` tail keeps the same
    defensive-coerce posture as the write helper. Missing keys and read-only
    contexts are silently skipped, including an attribute delete refused with
    ``ValueError`` (a frozen ``pydantic`` model can refuse one that way) or
    with ``KeyError`` (a dict-backed delegating context refuses an absent key
    that way, chaining into the mapping-delete tail that absorbs it).
    """
    if context is None:
        return
    if not is_dict(context):
        try:
            delattr(context, key)
        except (
            AttributeError,
            KeyError,
            TypeError,
            ValueError,
        ):
            # Chain into the mapping-delete path for ``__slots__`` / bridged
            # contexts where the stash landed via ``__setitem__`` (counterpart
            # to ``stash_on_context``'s setattr-fail -> dict-write chain).
            pass
        else:
            return
    try:
        # Every context shape is tried: one without ``__delitem__`` raises ``TypeError``,
        # absorbed below like an absent key's ``KeyError``.
        del_item(context, key)
    except (TypeError, AttributeError, KeyError):
        # Absent key, frozen mapping, or locked QueryDict (a ``dict`` subclass
        # whose ``__delitem__`` raises ``AttributeError`` when immutable) -
        # nothing to clear. Unexpected exceptions still surface.
        return
