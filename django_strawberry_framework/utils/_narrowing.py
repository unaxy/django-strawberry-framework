"""Narrowing predicates and typed base slots for values whose type is only ``object``.

The package reads consumer-controlled values (input payloads, ``Meta`` options,
context objects, stored queryset state) that arrive typed ``object``. A bare
``isinstance(value, dict)`` on such a value narrows to ``dict[Unknown, Unknown]``
because ``dict``'s slots are invariant, and a bare unbound slot call
(``dict.items(value)``, ``list.__iter__(value)``) specializes the class with
``Unknown`` the same way. Each predicate here runs exactly the check its call
sites spell and states the element types as ``object``, so the narrowed value is
a container of ``object`` the caller then checks member by member.

Two families of container check, kept apart because they answer different questions:

* ``is_dict`` / ``is_list`` / ... are ``isinstance`` checks (subclasses pass) and
  ``TypeIs`` predicates. At runtime each name IS the class's own
  ``__instancecheck__`` bound to it, so a check costs no extra Python frame on the
  input walks that make one per value.
* ``is_exact_*`` are ``type(value) is C`` checks (subclasses fail) and
  ``TypeGuard`` predicates, since a negative answer says nothing about a subclass.

``is_str`` and ``is_text_atom`` stand apart from both:
``issubclass(type(value), C)`` checks (subclasses pass) that ask the value's real
type. ``isinstance`` falls back to a ``__class__`` read when the real type does not
match, and a ``__class__`` property can raise or claim a class the value is not;
the real type can do neither, so these are the predicates for a value whose answer
gates an operation that itself checks the real type (``str.__eq__`` refuses a value
that is not really a ``str``).

``is_class`` asks the same of ``type``, and ``is_real_instance`` of any class handed to it
(one class, or a tuple of classes answered as the disjunction): a
Django lazy proxy forwards ``__class__`` and passes ``isinstance(proxy, type)``, yet
``issubclass(type(proxy), type)`` refuses it. ``class_namespace`` and
``instance_state`` are ``vars``, typed ``Mapping[str, object]`` for a class's own namespace
and ``dict[str, object]`` for an instance's ``__dict__``.

The typed slots (``dict_items``, ``dict_get``, ...) are the builtin base
methods themselves at runtime, so a subclass override of ``items`` /
``get`` still cannot decide what a read sees; under the checker they are
declared generic over the container they read.

The typed reads (``read_attr``, ``call_method``, ``pk_of``, ``enum_value``,
``dict_of``, ``list_of``) are, at runtime, ``getattr`` (read, or read and called),
``operator.attrgetter("pk")`` / ``("value")``, ``dict`` and ``list``. Typeshed
declares a ``getattr`` read and an enum member's ``value`` ``Any``, django-stubs
declares ``Model.pk`` ``Any``, and ``dict`` / ``list`` of an ``object`` match no
overload; under the checker each answers in ``object`` terms, which the caller
narrows like any other consumer value.

``is_instance`` is ``isinstance`` itself, typed to narrow to the class it is handed with that
class's own type arguments, for a generic class (``ModelChoiceField[Model]`` through a typed
alias) where a bare ``isinstance`` leaves them ``Unknown``.

``is_concrete_field``, ``is_queryset`` and ``is_lookup``
are ``isinstance`` checks (like ``is_dict``, each name IS the class's own ``__instancecheck__``)
whose claim is only what the check proves: a model ``Field`` (never a reverse
``ForeignObjectRel``), a ``QuerySet`` whose rows are ``object`` (a ``.values()`` queryset
passes the same check, so no model-row claim is made), a Django ``Lookup`` whose output
is ``object``.
``is_real_mapping``, ``is_real_collection`` and ``is_real_sequence`` stand with ``is_str``:
the ``issubclass(type(value), C)`` check asked of the real type for a fixed ABC ``C``.

``optional_annotation``, ``get_item`` / ``set_item`` / ``del_item`` and ``iter_of`` are typed
slots over ``annotation | None``, ``operator.getitem`` / ``setitem`` / ``delitem`` and
``iter``: each takes and answers ``object``, which is all the operation guarantees, so a
call site narrows the answer like any other consumer value.

``require_instance`` / ``require`` are the narrowing for a value whose source
guarantees its class but types it loosely: each checks the guarantee (``isinstance``,
or a ``TypeIs`` / ``TypeGuard`` predicate for a generic class) and raises ``TypeError`` the moment it
stops holding. ``optional_instance`` is ``require_instance`` for a slot that may hold
``None``; ``require_class`` is ``require`` for a value that must BE a ``cls`` subclass.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, MutableMapping, Sequence
from operator import attrgetter
from typing import TYPE_CHECKING, TypeGuard, TypeVar, overload

from django.utils.functional import Promise

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, ItemsView, Iterator
    from enum import Enum
    from types import CoroutineType
    from typing import Protocol, TypeAlias

    from django.core.files import File
    from django.db.models import Model, QuerySet
    from django.db.models.lookups import Lookup
    from typing_extensions import TypeIs

    from .typing import ConcreteField

    _KeyT = TypeVar("_KeyT")
    _ValueT = TypeVar("_ValueT")
    _LookupAny: TypeAlias = Lookup[object]
    _CoroutineObject: TypeAlias = CoroutineType[object, object, object]
    _FileStrObject: TypeAlias = File[str]
    _FileBytesObject: TypeAlias = File[bytes]

    def is_dict(_value: object, /) -> TypeIs[dict[object, object]]:
        """Return whether the value is a ``dict`` (subclasses included)."""
        ...

    def is_list(_value: object, /) -> TypeIs[list[object]]:
        """Return whether the value is a ``list`` (subclasses included)."""
        ...

    def is_tuple(_value: object, /) -> TypeIs[tuple[object, ...]]:
        """Return whether the value is a ``tuple`` (subclasses included)."""
        ...

    def is_iterable(_value: object, /) -> TypeIs[Iterable[object]]:
        """Return whether the value is a ``collections.abc.Iterable`` (declares ``__iter__``)."""
        ...

    def is_mapping(_value: object, /) -> TypeIs[Mapping[object, object]]:
        """Return whether the value is a ``Mapping`` (registered virtual subclasses included)."""
        ...

    def is_mutable_mapping(_value: object, /) -> TypeIs[MutableMapping[object, object]]:
        """Return whether the value is a ``MutableMapping`` (virtual subclasses included)."""
        ...

    def is_concrete_field(_value: object, /) -> TypeIs[ConcreteField]:
        """Return whether the value is a model ``Field`` (a reverse ``ForeignObjectRel`` is not one).

        Any ``models.Field``, not only a ``.concrete`` column: a many-to-many, a
        ``GenericRelation`` and a ``GenericForeignKey`` (a ``Field`` subclass in the Django
        releases this package supports) pass too.
        """
        ...

    def is_queryset(_value: object, /) -> TypeIs[QuerySet[Model, object]]:
        """Return whether the value is a ``QuerySet`` (subclasses included).

        The claim is ``object`` rows: a ``.values()`` queryset passes the same check, so
        a caller reads ``model`` / ``db`` and nothing about the rows.
        """
        ...

    def is_lookup(_value: object, /) -> TypeIs[_LookupAny]:
        """Return whether the value is a Django ``Lookup`` (subclasses included)."""
        ...

    def dict_items(_value: dict[_KeyT, _ValueT], /) -> ItemsView[_KeyT, _ValueT]:
        """``dict.items`` read through the base slot."""
        ...

    def dict_get(_value: dict[_KeyT, _ValueT], _key: _KeyT, /) -> _ValueT | None:
        """``dict.get`` read through the base slot."""
        ...

    def is_instance(_value: object, _cls: type[_ValueT], /) -> TypeIs[_ValueT]:
        """Return ``isinstance(value, cls)``, narrowing to ``cls``'s own type arguments."""
        ...

    def is_awaitable(_value: object, /) -> TypeIs[Awaitable[object]]:
        """Return whether ``await`` accepts the value (``inspect.isawaitable``).

        A generator-based coroutine (``@types.coroutine``) answers ``True`` without being an
        ``Awaitable`` instance; ``await`` is the one operation the narrowing licenses.
        """
        ...

    def optional_annotation(_annotation: object, /) -> object:
        """Return ``annotation | None``: the annotation widened to accept ``None``.

        A class, an alias or a special form (``Annotated[...]``) widens; a value with no
        ``|`` raises the ``TypeError`` the expression raises.
        """
        ...

    def get_item(_container: object, _key: object, /) -> object:
        """Return ``container[key]``: the lookup raises whatever the container raises."""
        ...

    def set_item(_container: object, _key: object, _value: object, /) -> None:
        """Run ``container[key] = value``: the store raises whatever the container raises."""
        ...

    def del_item(_container: object, _key: object, /) -> None:
        """Run ``del container[key]``: the delete raises whatever the container raises."""
        ...

    def iter_of(_value: object, /) -> Iterator[object]:
        """Return ``iter(value)``, raising whatever ``iter`` raises for a value it cannot iterate."""
        ...

    class _AttrReader(Protocol):
        """``getattr``'s two call shapes, each answering ``object``."""

        @overload
        def __call__(self, value: object, name: str, /) -> object: ...
        @overload
        def __call__(
            self,
            value: object,
            name: str,
            default: object,
            /,
        ) -> object: ...

    #: ``getattr``, its read typed ``object``.
    read_attr: _AttrReader

    def dict_of(_value: object, /) -> dict[object, object]:
        """Return ``dict(value)``, raising whatever ``dict`` raises for a value it cannot copy."""
        ...

    def call_method(_value: object, _name: str, /, *_args: object) -> object:
        """Return ``value.<name>(*args)``: the lookup and the call each raise what they raise."""
        ...

    def list_of(_value: object, /) -> list[object]:
        """Return ``list(value)``, raising whatever ``list`` raises for a value it cannot iterate."""
        ...

else:
    import inspect
    from operator import delitem, getitem, setitem

    from django.db import models
    from django.db.models.lookups import Lookup

    is_dict = dict.__instancecheck__
    is_list = list.__instancecheck__
    is_tuple = tuple.__instancecheck__
    is_mapping = Mapping.__instancecheck__
    is_mutable_mapping = MutableMapping.__instancecheck__
    is_iterable = Iterable.__instancecheck__
    is_concrete_field = models.Field.__instancecheck__
    is_queryset = models.QuerySet.__instancecheck__
    is_lookup = Lookup.__instancecheck__
    dict_items = dict.items
    dict_get = dict.get
    is_awaitable = inspect.isawaitable
    is_instance = isinstance
    read_attr = getattr
    dict_of = dict
    list_of = list
    get_item = getitem
    set_item = setitem
    del_item = delitem
    iter_of = iter

    def optional_annotation(annotation: object, /) -> object:
        return annotation | None

    def call_method(value: object, name: str, /, *args: object) -> object:
        return getattr(value, name)(*args)


#: The namespace a class defines in its own body.
class_namespace: Callable[[type[object]], Mapping[str, object]] = vars
#: A value's own ``__dict__``.
instance_state: Callable[[object], dict[str, object]] = vars
#: A model row's ``pk``, typed ``object``.
pk_of: Callable[[Model], object] = attrgetter("pk")
#: An enum member's ``value``, typed ``object`` (typeshed declares it ``Any``).
enum_value: Callable[[Enum], object] = attrgetter("value")

__all__ = (
    "call_method",
    "class_namespace",
    "del_item",
    "dict_get",
    "dict_items",
    "dict_of",
    "enum_value",
    "get_item",
    "instance_state",
    "is_awaitable",
    "is_class",
    "is_concrete_field",
    "is_dict",
    "is_exact_dict",
    "is_exact_pair",
    "is_exact_tuple",
    "is_instance",
    "is_iterable",
    "is_list",
    "is_list_or_tuple",
    "is_lookup",
    "is_mapping",
    "is_mutable_mapping",
    "is_queryset",
    "is_real_collection",
    "is_real_instance",
    "is_real_mapping",
    "is_real_sequence",
    "is_set_or_frozenset",
    "is_str",
    "is_text_atom",
    "is_tuple",
    "iter_of",
    "list_of",
    "optional_annotation",
    "optional_instance",
    "pk_of",
    "read_attr",
    "require",
    "require_class",
    "require_instance",
    "set_item",
)


def is_list_or_tuple(value: object) -> TypeIs[list[object] | tuple[object, ...]]:
    """Return whether ``value`` is a ``list`` or a ``tuple`` (subclasses included)."""
    return isinstance(value, (list, tuple))


def is_set_or_frozenset(value: object) -> TypeIs[set[object] | frozenset[object]]:
    """Return whether ``value`` is a ``set`` or a ``frozenset`` (subclasses included)."""
    return isinstance(value, (set, frozenset))


def is_real_mapping(value: object) -> TypeIs[Mapping[object, object]]:
    """Return whether ``value`` IS a ``Mapping`` (virtual subclasses included), asked of its real type.

    ``issubclass(type(value), Mapping)`` rather than ``isinstance``: a ``__class__``
    property on the value can neither claim ``Mapping`` nor raise.
    """
    return issubclass(type(value), Mapping)


def is_real_collection(value: object) -> TypeIs[Collection[object]]:
    """Return whether ``value`` IS a ``Collection`` (virtual subclasses included), asked of its real type.

    ``issubclass(type(value), Collection)`` rather than ``isinstance``: a ``__class__``
    property on the value can neither claim ``Collection`` nor raise.
    """
    return issubclass(type(value), Collection)


def is_real_sequence(value: object) -> TypeIs[Sequence[object]]:
    """Return whether ``value`` IS a ``Sequence`` (virtual subclasses included), asked of its real type.

    ``issubclass(type(value), Sequence)`` rather than ``isinstance``: a ``__class__``
    property on the value can neither claim ``Sequence`` nor raise.
    """
    return issubclass(type(value), Sequence)


_InstanceT = TypeVar("_InstanceT")


def _kind(value: object) -> str:
    """Name ``value`` for a refusal: a class by its own name, anything else by its class's."""
    return value.__name__ if isinstance(value, type) else type(value).__name__


def require_instance(value: object, cls: type[_InstanceT], /) -> _InstanceT:
    """Return ``value`` as the ``cls`` instance it must be, raising ``TypeError`` when it is not."""
    if not isinstance(value, cls):
        raise TypeError(f"expected an instance of {cls.__name__}, got {_kind(value)}")
    return value


def optional_instance(value: object, cls: type[_InstanceT], /) -> _InstanceT | None:
    """``require_instance`` for an optional slot: ``None`` stays ``None``, anything else must be a ``cls``."""
    return None if value is None else require_instance(value, cls)


def require_class(value: object, cls: type[_InstanceT], /) -> type[_InstanceT]:
    """``require`` for a class: ``value`` must BE a ``cls`` subclass, asked of its real type."""
    if is_class(value) and issubclass(value, cls):
        return value
    raise TypeError(f"expected the type the source guarantees, got {_kind(value)}")


@overload
def require(value: object, predicate: Callable[[object], TypeIs[_InstanceT]], /) -> _InstanceT: ...
@overload
def require(
    value: object,
    predicate: Callable[[object], TypeGuard[_InstanceT]],
    /,
) -> _InstanceT: ...
def require(value: object, predicate: Callable[[object], bool], /) -> object:
    """Return ``value`` as the type ``predicate`` proves, raising ``TypeError`` when it does not.

    ``predicate`` is a ``TypeIs`` or a ``TypeGuard`` predicate: only its positive
    answer is read, which both forms prove.
    """
    if not predicate(value):
        raise TypeError(f"expected the type the source guarantees, got {_kind(value)}")
    return value


def is_str(value: object) -> TypeIs[str]:
    """Return whether ``value`` IS a ``str`` (subclasses included), asked of its real type.

    ``issubclass(type(value), str)`` rather than ``isinstance(value, str)``: a
    ``__class__`` property on the value can neither claim ``str`` nor raise, so a
    ``True`` answer is one the base ``str`` slots accept.
    """
    return issubclass(type(value), str)


def is_class(value: object) -> TypeIs[type[object]]:
    """Return whether ``value`` IS a class, asked of its real type."""
    return issubclass(type(value), type)


# The builtin containers narrow through their own overload to a container of ``object``
# (a bare ``type[_InstanceT]`` solves a generic class with ``Unknown`` arguments), which
# the caller then checks member by member. A coroutine narrows to object-typed
# parameters, and a ``File`` to its ``str``/``bytes`` content union.
@overload
def is_real_instance(
    value: object,
    cls: type[dict[object, object]],
    /,
) -> TypeIs[dict[object, object]]: ...
@overload
def is_real_instance(value: object, cls: type[list[object]], /) -> TypeIs[list[object]]: ...
@overload
def is_real_instance(
    value: object,
    cls: type[_CoroutineObject],
    /,
) -> TypeIs[_CoroutineObject]: ...
@overload
def is_real_instance(
    value: object,
    cls: type[_FileStrObject | _FileBytesObject],
    /,
) -> TypeIs[_FileStrObject | _FileBytesObject]: ...
@overload
def is_real_instance(value: object, cls: type[_InstanceT], /) -> TypeIs[_InstanceT]: ...
@overload
def is_real_instance(value: object, cls: tuple[type[object], ...], /) -> bool: ...
def is_real_instance(value: object, cls: type[object] | tuple[type[object], ...], /) -> bool:
    """Return whether ``value`` is an instance of ``cls`` (subclasses included), asked of its real type.

    A Django lazy proxy forwards ``__class__``, so ``isinstance`` would run its factory
    and answer for the wrapped value; the real type answers for the proxy itself, which
    the base slots (``dict_items``, ``dict_get``, ...) refuse. ``cls`` may be one class
    or a tuple of classes (the ``issubclass`` tuple form); the tuple form answers the
    disjunction only, narrowing to no single class.
    """
    return issubclass(type(value), cls)


def is_text_atom(value: object) -> TypeIs[str | bytes | bytearray | memoryview | Promise]:
    """Return whether ``value`` is one piece of text, asked of its real type.

    Text and bytes-like values (subclasses included), which iterate character by
    character or byte by byte into ``int``, plus a Django lazy ``Promise`` (a
    ``gettext_lazy(...)`` string). A ``__class__`` property on the value can neither
    claim one of these types nor raise. The ``Promise`` proxy is no ``str``, yet it
    stands for one and forwards ``__iter__`` / ``__len__`` / ``__contains__`` to it, so
    it walks and answers membership character by character exactly as the text does.
    Django reads a ``Promise`` as text it has not evaluated yet
    (``django.utils.encoding.smart_str`` returns it unchanged), and so does this
    predicate: the proxy is recognised by its real class and never evaluated. Every
    ``Promise`` counts, whatever result class it wraps, since the proxy does not say
    which without evaluating it (a ``lazy(..., list)`` value is text here too). Any
    other lazy proxy is judged as itself, so a caller that means the wrapped object
    unwraps it first (``utils/lazy.py::unwrap_lazy_object``).
    """
    return issubclass(
        type(value),
        (
            str,
            bytes,
            bytearray,
            memoryview,
            Promise,
        ),
    )


def is_exact_dict(value: object) -> TypeGuard[dict[object, object]]:
    """Return whether ``value`` is EXACTLY a builtin ``dict`` (never a subclass)."""
    return type(value) is dict


def is_exact_tuple(value: object) -> TypeGuard[tuple[object, ...]]:
    """Return whether ``value`` is EXACTLY a builtin ``tuple`` (never a subclass)."""
    return type(value) is tuple


def is_exact_pair(value: object) -> TypeGuard[tuple[object, object]]:
    """Return whether ``value`` is EXACTLY a builtin ``tuple`` of two members (never a subclass).

    The type is proven first, so the length read and the pattern never dispatch a
    consumer ``__len__`` / ``__getitem__``.
    """
    if not is_exact_tuple(value):
        return False
    match value:
        case (_, _):
            return True
        case _:
            return False
