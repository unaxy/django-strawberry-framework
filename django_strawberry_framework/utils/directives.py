"""Construction-time validation for the consumer-supplied ``directives=`` forward.

Every field factory in the package hands a consumer ``directives`` value on to
the Strawberry field it builds, and Strawberry does not check the elements when
it builds the field. An unvalidated value fails with an unrelated error, fails away
from the assignment line that supplied it, or silently reads as no directives:

- a bare ``str`` / ``bytes`` / ``bytearray`` / ``memoryview`` satisfies
  ``Iterable`` but iterates CHARACTER-wise (into ``str`` chars, or into ``int``
  bytes), so Strawberry builds a field whose "directives" are chars or ints
  without ``__strawberry_directive__``: the schema builds, and printing its SDL
  raises a raw ``AttributeError``. A lazy translation ``Promise``
  (``gettext_lazy(...)``) walks its text the same way;
- a non-iterable gets no refusal of its own: a truthy one raises a raw ``TypeError``
  inside the Strawberry field, and a falsy one (``None``, ``0``) reads as no directives;
- a value whose ``__class__`` read raises escapes an ``isinstance`` text-or-bytes
  check itself, before any iteration starts.

This module owns the ONE validation behind all of them: a text atom
(``utils/_narrowing.py::is_text_atom``) is refused by its real class (never a
``__class__`` read), and a value ``iter()`` cannot iterate is refused by the
``TypeError`` ``iter()`` raises for it (one the value's own ``__iter__`` raises
included). The iterator ``iter()`` returns is the consumer's behaviour and runs
untouched: whatever it raises, a ``TypeError`` included, propagates.

Exception policy, package-wide. ``SystemExit``, ``KeyboardInterrupt``,
``GeneratorExit`` and ``asyncio.CancelledError`` always propagate: no handler
in the package catches ``BaseException`` (or one of those) except to clean up
and re-raise. Consumer behaviour - hooks, resolvers, iterators, a consumer object's
``__repr__`` / ``__str__`` - runs untouched, and its exceptions propagate to the
one boundary, the schema's production error policy. Untrusted wire bytes are
parsed with pre-validation or one arm no wider than the parse's own documented
error. ``scripts/check_truthful_reads.py`` enforces the ``BaseException`` half.
"""

from typing import TYPE_CHECKING

import strawberry

from django_strawberry_framework.exceptions import ConfigurationError

from . import introspection
from ._narrowing import is_text_atom, iter_of
from .lazy import unwrap_lazy_object

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ("factory_field", "validated_field_directives")


def factory_field(
    label: str,
    resolver: "Callable[..., object]",
    description: str | None,
    deprecation_reason: str | None,
    directives: object,
) -> object:
    """Return the Strawberry field factory ``label`` builds over ``resolver``."""
    return strawberry.field(
        resolver=resolver,
        description=description,
        deprecation_reason=deprecation_reason,
        directives=validated_field_directives(label, directives),
    )


def validated_field_directives(label: str, directives: object) -> tuple[object, ...]:
    """Return ``directives`` as a tuple, or raise the typed construction-time reject.

    ``label`` names the consuming factory (``"DjangoListField"``,
    ``"DjangoMutationField"``, ``"auth field"``, ...) so the ``ConfigurationError``
    points at the assignment line the consumer actually wrote.

    The message wording is fixed across every caller on purpose: it is the one
    string a consumer greps for, and the callers' tests match on it.
    """
    # Text atoms are ``Iterable`` but their elements are never directives: ``bytearray``
    # and ``memoryview`` iterate into ``int`` exactly as ``bytes`` does, and a lazy
    # translation ``Promise`` (``gettext_lazy(...)``) walks its text character by
    # character, so they share the reject arm rather than silently building character or
    # integer directives (``utils/_narrowing.py::is_text_atom``). The check reads the
    # value's real class, never its ``__class__``; a ``SimpleLazyObject`` is checked as the
    # object it wraps (``utils/lazy.py::unwrap_lazy_object``). Every ``Promise`` is a text
    # atom whatever result class it wraps, so a ``lazy(..., list)`` value is refused too.
    if is_text_atom(unwrap_lazy_object(directives)):
        raise ConfigurationError(
            f"{label} directives must be a sequence of directive instances; "
            f"got {introspection.kind(directives)}.",
        )
    try:
        iterator = iter_of(directives)
    except TypeError as exc:
        # ``iter()``'s documented refusal of a value it cannot iterate. The message
        # names the exception's type, never its text.
        raise ConfigurationError(
            f"{label} directives could not be read ({introspection.kind(exc)}).",
        ) from exc
    # The consumer's iterator runs outside the arm, so what it raises propagates.
    return tuple(iterator)
