"""Tests for Django lazy-proxy unwrapping (``utils/lazy.py::unwrap_lazy_object``).

The helper's own contract: a ``LazyObject`` is read as the object it wraps,
its factory running once and propagating what it raises, and every other value,
including one that merely forwards ``__class__``, comes back unchanged. A
caller's verdict on a proxy belongs in that caller's own tests, for example
``tests/auth/test_sessions.py`` (the request transport refuses it) and
``tests/types/test_relay_interfaces.py`` (``is_type_of`` unwraps it).
"""

from typing import NoReturn

import pytest
from django.utils.functional import SimpleLazyObject

from django_strawberry_framework.utils.lazy import _LAZY_OBJECT, unwrap_lazy_object
from tests._idioms import ClaimsClass


def test_a_lazy_proxy_is_read_as_the_object_it_wraps_running_its_factory_once() -> None:
    """The wrapped object comes back itself; a second read does not rerun the factory."""
    wrapped = object()
    calls: list[int] = []

    def factory() -> object:
        calls.append(1)
        return wrapped

    lazy = SimpleLazyObject(factory)
    assert unwrap_lazy_object(lazy) is wrapped
    assert unwrap_lazy_object(lazy) is wrapped
    assert calls == [1]


def test_a_raising_factory_propagates_its_own_exception() -> None:
    def factory() -> NoReturn:
        raise LookupError("factory")

    with pytest.raises(LookupError, match="factory"):
        unwrap_lazy_object(SimpleLazyObject(factory))


@pytest.mark.parametrize(
    ("value", "passes_isinstance"),
    [
        pytest.param(object(), False, id="ordinary-object"),
        pytest.param(ClaimsClass(_LAZY_OBJECT), True, id="claims-lazy-object"),
    ],
)
def test_a_value_that_is_not_a_django_lazy_proxy_comes_back_unchanged(
    value: object,
    *,
    passes_isinstance: bool,
) -> None:
    """Only Django's own proxy is unwrapped; a ``__class__``-forwarding stand-in is not.

    The stand-in passes ``isinstance(value, LazyObject)``, so only a read of the real
    class tells it apart.
    """
    assert isinstance(value, _LAZY_OBJECT) is passes_isinstance
    assert unwrap_lazy_object(value) is value
