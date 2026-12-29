"""Class and callable identity for the package's own reads, and the spellings error messages use.

- ``overrides`` and ``mro_attr`` answer what a class stores under a name, or else its
  metaclass does, read by ``inspect.getattr_static`` so no descriptor runs. A
  ``classmethod`` or ``staticmethod`` wrapped around the same function is the same stored
  function, so a re-wrap is not an override. ``class_mro_attr`` reads the class's own MRO
  alone, so a name only the metaclass carries (``mro``) is absent.
- ``defined_in`` reads which top-level package defines a class or function by module
  spelling alone, a method unwrapped from its ``__func__``.
- ``genuinely_defined_in`` reads whether a class is the very member its
  ``__module__``/``__qualname__`` names in the loaded module.
- ``mro_stores`` reads whether a shipped class in a class's MRO stores a given
  function under a name, compared by identity.
- ``mro_entry`` finds the nearest registered ancestor in a class's MRO.
- ``kind`` and ``text`` spell a value for an error message: a class names itself, any other
  value names its type, and a ``str`` subclass such as a ``(str, Enum)`` member spells as
  its own text. ``plain_str`` passes any other value through unchanged.
- ``describe`` spells the ``got`` tail of a refusal: the kind, then the value's ``repr``.
- ``name`` names a C callable or a callable instance, which may carry no ``__name__`` of its
  own.
- ``source_digest`` hashes one function's docstring-free syntax, the identity the
  audited-upstream-body checks compare.

``kind``, ``name``, ``mro_entry`` and ``overrides`` ask a value's real class, never
``isinstance``: a Django ``SimpleLazyObject`` forwards ``__class__``, so an ``isinstance``
check would run its factory, and a lazy proxy is not the class it wraps.
"""

from __future__ import annotations

import ast
import hashlib
import inspect
import sys
import textwrap
import types
from typing import TYPE_CHECKING, TypeVar

from django_strawberry_framework.utils._narrowing import (
    call_method,
    class_namespace,
    instance_state,
    is_class,
    is_list_or_tuple,
    is_real_instance,
    is_str,
    read_attr,
)

if TYPE_CHECKING:
    from collections.abc import Container, Mapping

__all__ = (
    "class_mro_attr",
    "defined_in",
    "describe",
    "genuinely_defined_in",
    "kind",
    "mro_attr",
    "mro_entry",
    "mro_stores",
    "name",
    "overrides",
    "plain_str",
    "source_digest",
    "text",
)

_K = TypeVar("_K")
_V = TypeVar("_V")
_T = TypeVar("_T")

# The two C descriptor types a ``callable`` check does not cover.
_NON_CALLABLE_C_TYPES = (types.GetSetDescriptorType, types.MemberDescriptorType)


def mro_attr(cls: object, attr: str, default: object = None) -> object:
    """Return ``attr`` as ``inspect.getattr_static`` finds it on ``cls``, else ``default``."""
    return call_method(inspect, "getattr_static", cls, attr, default)


def class_mro_attr(cls: object, attr: str, default: object = None) -> object:
    """Return ``attr`` from the first class in the MRO of ``cls`` that stores it, else ``default``.

    Each class's own namespace is read by key, so no descriptor runs and no metaclass
    attribute answers: ``mro`` or ``__call__``, which only ``type`` carries, is absent. A
    non-class ``cls`` answers ``default``.
    """
    if not is_class(cls):
        return default
    for entry in cls.__mro__:
        namespace = class_namespace(entry)
        if attr in namespace:
            return namespace[attr]
    return default


def overrides(cls: object, base: type[object], *names: str) -> bool:
    """Whether ``cls`` stores a different function than ``base`` under any of ``names``.

    ``False`` unless ``cls`` is a class whose real MRO contains ``base``. Both sides are read
    by ``mro_attr`` and compared by the identity of the function a wrapper's ``__func__``
    holds, so a ``classmethod`` or ``staticmethod`` re-wrap of the same function, and a
    bound method stored on the subclass, are not overrides.
    """
    if not is_class(cls) or not any(entry is base for entry in cls.__mro__):
        return False
    for attr in names:
        own, inherited = mro_attr(cls, attr), mro_attr(base, attr)
        if read_attr(own, "__func__", own) is not read_attr(inherited, "__func__", inherited):
            return True
    return False


def defined_in(obj: object, packages: Container[str]) -> bool:
    """Whether the class or function ``obj`` is defined in one of the top-level ``packages``.

    A ``classmethod`` / ``staticmethod`` or bound method is read for the function its
    ``__func__`` holds; a C callable naming no module of its own (``str.strip``, a bound
    builtin) is in none.
    """
    module = read_attr(read_attr(obj, "__func__", obj), "__module__", None)
    return is_str(module) and module.partition(".")[0] in packages


def genuinely_defined_in(cls: object, packages: Container[str]) -> bool:
    """Whether ``cls`` is the class its ``__module__`` and ``__qualname__`` name in ``packages``.

    The named module must be loaded, and the qualname walked through the
    module's and each nested class's own namespace must yield ``cls`` itself,
    so a consumer class whose ``__module__`` is reassigned into a shipped
    package, or whose qualname names a shipped class it is not, answers
    ``False``. A class defined in a function (its qualname carries
    ``<locals>``) is no module member and answers ``False``.
    """
    if not is_class(cls):
        return False
    module_name = read_attr(cls, "__module__", None)
    qualname = read_attr(cls, "__qualname__", None)
    if not is_str(module_name) or not is_str(qualname) or not qualname:
        return False
    if module_name.partition(".")[0] not in packages:
        return False
    module = sys.modules.get(module_name)
    if module is None:
        return False
    parts = qualname.split(".")
    if any(part in ("<locals>", "<lambda>") for part in parts):
        return False
    member: object = instance_state(module).get(parts[0])
    for part in parts[1:]:
        if not is_class(member):
            return False
        member = class_namespace(member).get(part)
    return member is cls


def mro_stores(
    cls: object,
    name: str,
    method: object,
    packages: Container[str],
) -> bool:
    """Whether a shipped class in ``cls``'s MRO stores ``method`` as ``name``.

    Ownership is read off the storing class, and the stored functions are
    compared by identity, unwrapping ``__func__`` as ``overrides`` does. The
    storing class must be the very member its module names
    (``genuinely_defined_in``): a consumer wrapper can copy a shipped
    function's module, and a consumer class can copy a shipped module name,
    but neither is the shipped code. Directly reusing the shipped function,
    including a descriptor re-wrap, still runs shipped code.
    """
    if not is_class(cls):
        return False
    function = read_attr(method, "__func__", method)
    return any(
        function is read_attr(stored, "__func__", stored)
        for klass in cls.__mro__
        if genuinely_defined_in(klass, packages)
        and (stored := class_namespace(klass).get(name)) is not None
    )


def mro_entry(mapping: Mapping[_K, _V], cls: object) -> tuple[_K, _V] | None:
    """Return the ``(key, value)`` entry keyed by the first class in the real MRO of ``cls``.

    The most specific class wins whatever the mapping's insertion order, so an unregistered
    subclass answers through its nearest registered ancestor. A key mapped to ``None``
    answers ``(key, None)``. ``None`` when no class in the MRO is a key, and for a non-class
    ``cls``. ``mapping`` is copied once, so a registration on another thread cannot change it
    during the scan.
    """
    if not is_class(cls):
        return None
    entries: dict[object, tuple[_K, _V]] = {
        key: (key, value) for key, value in dict(mapping).items()
    }
    return next((entries[klass] for klass in cls.__mro__ if klass in entries), None)


def kind(value: object) -> str:
    """Return the kind an error message names ``value`` by.

    A class names itself, so a Django model reads ``Galaxy`` and not ``ModelBase``. Any other
    value names its real class. A name that is empty falls back to the metaclass's name, then
    to ``"object"``.
    """
    if is_class(value):
        return value.__name__ or type(value).__name__ or "object"
    return type(value).__name__ or "object"


def describe(value: object) -> str:
    """Return an error message's ``got`` tail for ``value``: its ``kind``, then its ``repr``.

    An ``int`` or ``str`` subclass other than ``bool`` renders through the builtin's own
    ``__repr__`` slot, so no subclass ``__repr__`` runs, and an int too long for CPython to
    print reads ``an unprintable`` and its ``kind`` (``an unprintable int`` for an exact
    ``int``) instead of raising.
    """
    if is_real_instance(value, int) and type(value) is not bool:
        try:
            return f"{kind(value)} {int.__repr__(value)}"
        except ValueError:
            return f"an unprintable {kind(value)}"
    if is_str(value):
        return f"{kind(value)} {str.__repr__(value)}"
    return f"{kind(value)} {value!r}"


def text(value: object, fallback: str = "") -> str:
    """Return ``value`` as an exact ``str``, or ``fallback`` when that text is empty.

    A ``str`` subclass is copied through the base ``str`` slot, so a ``(str, Enum)`` member
    or a ``TextChoices`` member spells its value and no consumer ``__str__`` runs. The class
    is the value's real one, so a lazy proxy is no ``str`` and renders through ``str()``, as
    anything else does; a ``str`` subclass that rendering returns is copied the same way.
    """
    rendered = str.__str__(value if is_str(value) else str(value))
    return rendered or fallback


def plain_str(value: _T) -> _T | str:
    """Return a ``str`` subclass as the exact ``str`` it spells (``text``); any other value as is."""
    return text(value) if is_str(value) else value


def name(obj: object) -> str:
    """Return the name a C callable or callable instance declares, else its type's name.

    A class, function, builtin, bound method or C descriptor answers its own ``__name__``. A
    callable instance answers a ``__name__`` it stores (the one ``functools.update_wrapper``
    copies onto a wrapper). Any other value answers its type's name, so the result is always
    a non-empty ``str``.
    """
    fallback = type(obj).__name__ or "object"
    if callable(obj) or issubclass(type(obj), _NON_CALLABLE_C_TYPES):
        declared: object = getattr(obj, "__name__", None)
        if isinstance(declared, str) and declared:
            return declared
    return fallback


def _syntax_shape(node: object) -> object:
    """Serialize syntax consistently across supported Python AST schema versions."""
    if isinstance(node, ast.AST):
        # ast.iter_fields yields each syntax value as Any; the list holds them as object,
        # since none is interpreted here.
        fields: list[tuple[str, object]] = list(ast.iter_fields(node))
        return (
            type(node).__name__,
            tuple(
                (field, _syntax_shape(value))
                for field, value in fields
                # Python 3.12 adds this field; retain any actual type parameters.
                if field != "type_params" or value
            ),
        )
    if is_list_or_tuple(node):
        return tuple(_syntax_shape(value) for value in node)
    return node


def source_digest(function: types.FunctionType | types.CodeType) -> str:
    """Hash the docstring-free syntax (sha256) of ``function``'s ``inspect.getsource`` text."""
    defined = ast.parse(textwrap.dedent(inspect.getsource(function))).body[0]
    for node in ast.walk(defined):
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and ast.get_docstring(node) is not None
        ):
            del node.body[0]
    return hashlib.sha256(repr(_syntax_shape(defined)).encode()).hexdigest()
