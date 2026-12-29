"""Django lazy-proxy unwrapping: the object a ``LazyObject`` stands for, before a type check.

A proxy passes ``isinstance`` for the object it wraps only by forwarding
``__class__``, which ``utils/_narrowing.py::is_real_instance`` deliberately ignores. The
package reads the wrapped object here, for example where a caller is handed a runtime
value (``request.user`` is a ``SimpleLazyObject``, and a resolver may return it as a
row), or in a gate that reads a protocol ``LazyObject`` forwards (``__iter__``,
``__len__``, ``__contains__``), which would otherwise read a proxied ``str``
character by character or a proxied ``set`` in hash order. Elsewhere a proxy
is taken as the value it is: ``Meta.model``, ``Meta.name``,
``OptimizerHint.strategy`` given as a string, ``strictness=`` and ``SESSION_ENGINE`` read
its real class and refuse it with their existing typed errors, while ``Meta.interfaces``
given as a tuple or list and ``Meta.globalid_strategy`` given as a strategy name
only ask ``isinstance``, iterate or compare, and read through what the proxy
forwards. Only
a ``LazyObject`` (any subclass) is unwrapped, recognised by its real class; any
other object that forwards ``__class__`` (a ``Mock(spec=...)``, a hand-written
stand-in) wraps no real object and is never unwrapped, so an ``isinstance``
gate takes it for the class it claims, as Python does.

This module sits below every subsystem that unwraps.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.utils.functional import LazyObject, empty

from ._narrowing import call_method, is_real_instance, read_attr

__all__ = ("unwrap_lazy_object",)

# Django's proxy class with its parameter solved, so the real-class check narrows to a known type.
# The annotation is checker-only: ``LazyObject`` is generic in django-stubs but not subscriptable
# at run time unless django-stubs-ext patches it, and the package never requires that patch.
if TYPE_CHECKING:
    _LAZY_OBJECT: type[LazyObject[object]]
else:
    _LAZY_OBJECT = LazyObject


def unwrap_lazy_object(obj: object) -> object:
    """Return the object a Django lazy proxy stands for; any other value unchanged.

    Django's ``LazyObject`` (``request.user`` is a ``SimpleLazyObject``) passes
    for the object it wraps by forwarding ``__class__``, which a real-class
    read deliberately ignores. The proxy is recognised by its real class and
    the wrapped object is read from it, so the type check runs against the
    object itself. Reading ``_wrapped`` does not evaluate the proxy. If it holds
    Django's ``empty`` sentinel, the helper calls ``_setup()`` and lets any exception
    propagate. A proxy whose target is itself a proxy is followed to the first
    object that is not one.

    Typed ``object`` in and out: the answer is whatever the innermost proxy's
    factory built, which no static type of the argument states, so a caller
    checks it like any other value of unknown type.
    """
    while is_real_instance(obj, _LAZY_OBJECT):
        if read_attr(obj, "_wrapped") is empty:
            _ = call_method(obj, "_setup")
        obj = read_attr(obj, "_wrapped")
    return obj
