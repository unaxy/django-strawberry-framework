"""Shared test idioms written so the type checker can follow them.

``definition_raises`` decorates a class statement that a test wraps in ``pytest.raises``
because declaring the class is the call under test. The metaclass raises before the class
object exists, so the decorator never runs and the name is never bound; the decorator is
the read that keeps basedpyright from reporting the never-used local class
(``reportUnusedClass``), so such sites carry no per-site suppression. If the statement
unexpectedly succeeds, the decorator fails the test with a message naming the class, ahead
of ``pytest.raises``'s generic ``DID NOT RAISE``.

``module_binding`` reads a name out of a module's own namespace. A single-source check
asserts that a consumer module holds the SAME object as its owner, so it reads the
consumer's binding rather than importing the owner again; basedpyright flags that attribute
read as use of a private local import (``reportPrivateLocalImportUsage``). ``vars()`` reads
the ``__dict__`` entry, which a package ``__getattr__`` cannot satisfy, so the check is at
least as strict as the attribute read it replaces.

``ModelSerializerBase`` is ``serializers.ModelSerializer`` with the nested ``Meta`` the
stubs declare but the runtime class lacks (``djangorestframework-stubs`` types
``ModelSerializer.Meta``; DRF's class has no such attribute to subclass). Every test
serializer that declares ``class Meta:`` derives from it, so the one override of the stub's
attribute is declared here rather than suppressed at each ``class Meta:``. The annotation
creates no class attribute, so DRF's metaclass and ``__class_getitem__`` see the same class
body and the same ``ModelSerializer`` they see without it.

``websocket_scope`` builds a complete ASGI WebSocket handshake scope, so a row that cares
about only the headers and the ``server`` pair still hands a typed scope to code that
declares asgiref's ``WebSocketScope``.

``relay_hooks`` / ``async_relay_hooks`` read the Relay resolvers ``finalize_django_types()``
installs on a Relay ``DjangoType``. The declared class gains ``relay.Node`` only when the
finalizer injects it, so its static type carries none of them; and ``relay.Node``'s own
signatures type the rows as the node class, not the model rows the installed defaults
return. The accessor asserts the type really is a ``relay.Node`` over ``model`` and hands
it back as a protocol naming the call shapes the tests use: rows typed as ``model``, and
``info`` as ``object`` because the paths under test never read it. ``relay_hooks`` is the
sync executor's shape; ``async_relay_hooks`` is the async one, where ``resolve_node`` and
``resolve_nodes`` return the coroutine the caller awaits.

``declare_django_type`` is ``type(name, (DjangoType,), namespace)`` handed back as
``type[DjangoType]``: the three-argument ``type`` call is typed as returning ``type``, so the
helper checks the subclass relation it built and every later read of the class (its
definition, its hooks) resolves.

``resolver_function`` reads the function a Strawberry field's resolver wraps
(``field.base_resolver.wrapped_func``), asserting the field has a resolver and the wrapped
object is a plain function; Strawberry annotates ``base_resolver`` as the bare generic
``StrawberryResolver``, so the one read that inherits its Unknown lives here.

``pickle_roundtrip`` dumps a value and loads the bytes straight back, so every pickle test
shares the one unpickle; the loaded value is asserted to be an instance of the original's
class, so the result reads as the original type rather than ``Any``.

``run_capturing`` is the target a test hands a ``threading.Thread`` (``args=(errors, fn)``):
it runs ``fn`` and appends whatever it raises to ``errors``, so the main thread asserts the
list is empty after ``join`` instead of every worker body carrying its own catch-all.

``hidden_while_waited_on`` is the concurrent commit a PostgreSQL row-lock test needs: a second
connection holds a row's lock for the block and marks the row private, committing once the
block's own statement waits on it.

``ClassReadRaisesBase`` / ``ClaimsClassBase`` hold the two hostile ``__class__`` shapes a guard
on a consumer-supplied value is tested against, so the one override the checker rejects (a
read-only ``__class__`` property in place of ``object``'s settable attribute) is suppressed once
per shape. A ``ClassReadRaisesBase`` instance raises ``escape(message)`` from every
``__class__`` read, so a bare ``isinstance`` raises with it; a ``ClaimsClassBase`` subclass
sets ``claimed`` and its ``__class__`` answers that class, so a bare ``isinstance`` is true
while ``type()`` tells the truth. A test subclasses either to give the double its own name,
``repr`` or other behavior; ``ClaimsClassBase`` has no ``__init__`` and empty ``__slots__``, so
it also mixes into a real base (a ``list``, a ``Mapping``, an extension class) without changing
how that base builds its instances. ``ClassReadRaises`` / ``ClaimsClass`` are the ready-made
instances (``ClaimsClass(claimed)`` takes the claim per instance); both render as
``<ClassReadRaises>`` / ``<ClaimsClass>`` so a rejection message that quotes the value is
deterministic.

``comparing_metaclass`` derives a metaclass from ``base`` whose ``__eq__`` answers every
comparison of its classes with ``verdict`` (equal, unequal, or a raised ``RuntimeError``) and
records each call, so a row declares a consumer class under it and asserts both the honest
outcome and that nothing compared the class by equality. ``__hash__`` stays ``base``'s, so
hash-keyed stores keep finding the class by identity. ``against`` narrows the hostile answer
to comparisons with that one class (any other comparison is ``NotImplemented`` and unrecorded),
for a row whose class also passes through a standard-library equality test it cannot avoid.

``str_subclass_name`` spells a field name through one of the ``str`` subclass kinds a
consumer can hand a declaration (``STR_SUBCLASS_KINDS``): an honest subclass, one whose
``__eq__`` / ``__ne__`` answer "never equal", one whose comparisons raise, a ``(str, Enum)``
member and an ``enum.StrEnum`` member (its own shape spelled by hand before 3.11). The three plain
subclasses record every ``__eq__`` / ``__ne__`` / ``__hash__`` / ``__repr__`` / ``__str__``
call into ``calls``, so a row asserts both the honest outcome and that nothing read the name
through its own dunders. Build the declaration first, then clear ``calls``: building a ``set``
or ``dict`` hashes its members.

``canonical_order`` sorts names by ``repr``, the order the package expands an
unordered declaration in. ``scrambled`` builds a ``set`` or ``frozenset`` over ``members``
(plus every ``drop`` name, which the order judgement ignores) that iterates out of that order
in this process, so a row asserting the canonical expansion fails under every
``PYTHONHASHSEED`` when the package follows the hash order instead. A set iterates in
hash-table slot order, and the slot moves with the seed and the table size, so the search
tries every subset of at least two members, largest first, in several layouts: the
constructor, a ``dict.fromkeys`` copy, and for a ``set`` the same names left alone in a table
grown through padding names that are then discarded (a ``discard`` never shrinks the table).
A ``frozenset`` is re-sized by its member count, so its extra layouts are copies of those
grown sets, whose insertion order can resolve a slot collision differently. A pool no layout
scrambles fails the test naming the kind and the members, never a row that passes vacuously.

``is_object_dict`` / ``is_object_list`` narrow an ``object`` (a JSON payload, a GraphQL
result, a hook's input) the way ``isinstance`` does at run time, but to ``dict[object,
object]`` / ``list[object]``: a bare ``isinstance`` on an ``object`` narrows to the class
over Unknown element types, which every later read inherits.

``saved_pk`` reads a saved row's integer primary key. django-stubs types ``Model.pk`` as
``Any``, so a bare ``row.pk`` hands ``Any`` to every global-id build, filter and assertion
that reads it; the helper reads it as ``object`` and fails the test on an unsaved row or a
non-integer key instead of passing either on.

``json_loads`` is ``json.loads`` typed as returning ``object``, so a decoded payload is
narrowed like any other value the test did not build. ``json_at`` reads one value out of a
JSON-shaped payload (a ``result.data``, a decoded response body, a ``receive_json_from``
message) along a path of keys: a ``str`` step reads a ``dict``, an ``int`` step a ``list``,
and each step's container is checked first, so every read is typed ``object`` instead of
inheriting the ``Any`` of ``ExecutionResult.data``'s values. A step whose container is the
wrong kind raises ``TypeError`` and a missing key raises what the bare subscript raises, so
a payload of the wrong shape fails the test where the subscript chain it replaces would.
``json_object`` / ``json_list`` are ``json_at`` asserting the kind of the value it reaches.

``receive_json`` awaits a channels WebsocketCommunicator's next JSON frame (``receive_json_from``),
typed ``object``: channels annotates the decoded frame ``Any``.

``type_args`` is ``typing.get_args`` typed as returning ``tuple[object, ...]``: typeshed
declares its members ``Any``, so every annotation argument a test inspects would read as
``Any`` without it.

``consumer_module`` executes a consumer program as a real ``sys.modules`` entry for the
length of a ``with`` block and yields its namespace. Strawberry evaluates a deferred
annotation in the globals of the module its class names, so a PEP 563 consumer needs a
module that exists, not a bare ``exec`` namespace. The program compiles with
``dont_inherit=True``, so its future features are exactly the ones its own source declares.
``consumer_query`` reads the program's ``Query`` class out of that namespace as a ``type``.

``FETCH_MODES`` holds Django 6.1's three fetch modes by name, plus ``"project"``: an instance
of a project ``FetchPeers`` subclass, a fetch mode Django never builds. Below 6.1, which has
no fetch modes, it is empty, so a row that reads it carries ``requires_fetch_modes``.
"""

import enum
import importlib
import inspect
import itertools
import json
import pickle
import struct
import sys
import threading
import time
import zlib
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping, Sequence, Sized
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from decimal import Decimal
from pathlib import Path
from types import FunctionType, ModuleType
from typing import (
    TYPE_CHECKING,
    Annotated,
    ClassVar,
    Literal,
    NoReturn,
    Protocol,
    TypeAlias,
    TypeGuard,
    TypeVar,
    cast,
    get_args,
    overload,
)

import django
import graphql_client
import pytest
import strawberry
from apps.library.models import Genre
from apps.products import models as product_models
from django import forms
from django.db import connection, transaction
from django.db.models import DecimalField, Field, IntegerField, Model, QuerySet
from django.test.testcases import SimpleTestCase
from django_filters import Filter, TypedChoiceFilter
from graphql import GraphQLInputObjectType, get_named_type
from rest_framework import serializers
from strawberry import relay
from strawberry.schema.name_converter import HasGraphQLName, NameConverter
from strawberry.types.base import (
    StrawberryObjectDefinition,
    StrawberryOptional,
    get_object_definition,
)
from typing_extensions import Never, override

from django_strawberry_framework import DjangoModelPermission, DjangoSchema, DjangoType
from django_strawberry_framework.orders import OrderSet, order_input_type
from django_strawberry_framework.registry import registry
from django_strawberry_framework.testing.relay import global_id_for
from django_strawberry_framework.utils._narrowing import (
    call_method,
    dict_of,
    instance_state,
    is_awaitable,
    is_list_or_tuple,
    list_of,
    pk_of,
    read_attr,
    require_instance,
)
from django_strawberry_framework.utils.errors import NON_FIELD_ERROR_KEY
from django_strawberry_framework.utils.querysets import model_for
from django_strawberry_framework.utils.typing import (
    graphql_fields,
    graphql_input_fields,
    graphql_type_of,
    object_result,
)

if TYPE_CHECKING:
    from asgiref.typing import WebSocketScope
    from channels.testing import WebsocketCommunicator
    from django.db.models.fetch_modes import FetchMode
    from graphql_client import JSONObject
    from strawberry.types.field import StrawberryField
    from typing_extensions import TypeIs

    from django_strawberry_framework.rest_framework.serializer_converter import DRFField
    from django_strawberry_framework.utils.typing import ConcreteField
    from tests.types.fixtures.lazy_relation_target_module import LazyItemType

FETCH_MODES: "dict[str, FetchMode]" = {}
with suppress(ImportError):
    from django.db.models.fetch_modes import FETCH_ONE, FETCH_PEERS, FETCH_RAISE, FetchPeers

    class _ProjectFetchPeers(FetchPeers):
        """A project's own ``FetchPeers`` subclass."""

        __slots__ = ()

    FETCH_MODES.update(
        FETCH_ONE=FETCH_ONE,
        FETCH_PEERS=FETCH_PEERS,
        FETCH_RAISE=FETCH_RAISE,
        project=_ProjectFetchPeers(),
    )

requires_fetch_modes = pytest.mark.skipif(
    django.VERSION < (6, 1),
    reason="QuerySet.fetch_mode() arrived in Django 6.1",
)

_ClassT = TypeVar("_ClassT", bound=type)
_MetaT = TypeVar("_MetaT", bound=type)
_T = TypeVar("_T")
_ModelT = TypeVar("_ModelT", bound=Model)
_FieldT = TypeVar("_FieldT", bound="Field[Never, object]")
_DRFFieldT = TypeVar("_DRFFieldT", bound="DRFField")
_UnorderedKind: TypeAlias = "type[set[str] | frozenset[str]]"
# Padding counts ``scrambled`` grows a layout through before discarding it: each re-tables the names anew.
_GROWN_SIZES = (
    0,
    8,
    32,
    128,
    512,
    2048,
)


class ModelSerializerBase(serializers.ModelSerializer[_ModelT]):
    """``ModelSerializer`` carrying the ``Meta`` the stubs declare and the runtime class lacks."""

    # basedpyright: the DRF stubs declare ModelSerializer.Meta; the runtime class has none
    Meta: ClassVar[type[object]]  # pyright: ignore[reportIncompatibleVariableOverride]


def declare_django_type(name: str, namespace: Mapping[str, object]) -> type[DjangoType]:
    """Declare ``class <name>(DjangoType)`` with ``namespace`` as its body, typed as such."""
    declared = type(name, (DjangoType,), dict(namespace))
    assert issubclass(declared, DjangoType)
    return declared


def comparing_metaclass(
    base: type[_MetaT],
    verdict: Literal["equal", "unequal", "raises"],
    calls: list[str],
    *,
    against: type | None = None,
) -> type[_MetaT]:
    """A metaclass over ``base`` whose ``__eq__`` answers ``verdict`` and records each call."""

    def answer(cls: type, other: object) -> bool:
        if against is not None and other is not against:
            return NotImplemented
        calls.append(cls.__name__)
        if verdict == "raises":
            raise RuntimeError("metaclass __eq__")
        return verdict == "equal"

    namespace = {"__eq__": answer, "__hash__": base.__hash__}
    meta = object_result(type, f"{verdict.title()}EqMeta", (base,), namespace)
    assert isinstance(meta, type)
    assert issubclass(meta, base)
    return meta


#: The ``SyncMisuseError`` recourse a test hands the visibility helpers, which require one
#: per surface; the tests that pass it never assert on its wording.
TEST_ASYNC_RECOURSE = "Test recourse: redefine get_queryset as a sync method."


#: The ``str`` subclass kinds ``str_subclass_name`` builds, as parametrize values.
STR_SUBCLASS_KINDS = (
    "honest",
    "unequal",
    "raises",
    "str-enum-mixin",
    "str-enum",
)


class _StrEnum(str, enum.Enum):
    """``enum.StrEnum``'s shape where the interpreter predates it: ``str()`` is the value."""

    __str__ = str.__str__
    __format__ = str.__format__


#: ``enum.StrEnum`` (Python 3.11+), or the same shape spelled by hand below it; call it with
#: the functional enum API to declare a whole ``StrEnum`` class of field names.
STR_ENUM = cast("type[enum.Enum]", getattr(enum, "StrEnum", _StrEnum))


def str_subclass_name(kind: str, text: str, calls: list[str]) -> str:
    """``text`` as an instance of the ``str`` subclass ``kind`` names; its dunders record into ``calls``."""
    if kind == "str-enum-mixin":
        member: object = enum.Enum("Names", {"MEMBER": text}, type=str)["MEMBER"]
    elif kind == "str-enum":
        names = object_result(STR_ENUM, "Names", {"MEMBER": text})
        assert isinstance(names, type)
        assert issubclass(names, enum.Enum)
        member = names["MEMBER"]
    else:
        assert kind in ("honest", "unequal", "raises"), kind

        def compare(*, equal: bool) -> Callable[[str, object], bool]:
            def answer(self: str, other: object) -> bool:
                calls.append("__eq__" if equal else "__ne__")
                if kind == "raises":
                    raise RuntimeError("str subclass comparison")
                if kind == "unequal":
                    return not equal
                return str.__eq__(self, other) if equal else str.__ne__(self, other)

            return answer

        def record(name: str, slot: Callable[[str], _T]) -> Callable[[str], _T]:
            def read(self: str) -> _T:
                calls.append(name)
                return slot(self)

            return read

        namespace = {
            "__eq__": compare(equal=True),
            "__ne__": compare(equal=False),
            "__hash__": record("__hash__", str.__hash__),
            "__repr__": record("__repr__", str.__repr__),
            "__str__": record("__str__", str.__str__),
        }
        member_cls = object_result(type, f"{kind.title()}Name", (str,), namespace)
        assert isinstance(member_cls, type)
        member = object_result(member_cls, text)
    assert isinstance(member, str)
    assert type(member) is not str
    return member


def canonical_order(names: Iterable[str]) -> list[str]:
    """``names`` sorted by ``repr``."""
    return sorted(names, key=repr)


def _grown(names: Iterable[str], size: int) -> set[str]:
    """A ``set`` of ``names`` alone in a table grown by ``size`` discarded padding names."""
    padding = [f"padding_{index}" for index in range(size)]
    grown = set(names)
    grown.update(padding)
    for name in padding:
        grown.discard(name)
    return grown


def _layouts(kind: _UnorderedKind, names: tuple[str, ...]) -> Iterator[set[str] | frozenset[str]]:
    """``kind`` over ``names`` in each hash-table layout ``scrambled`` searches."""
    yield kind(names)
    yield kind(dict.fromkeys(names))
    for size in _GROWN_SIZES:
        grown = _grown(names, size)
        yield grown if kind is set else frozenset(grown)


CATEGORY_COLUMNS = (
    "name",
    "description",
    "is_private",
    "created_date",
    "updated_date",
    "id",
)


def scrambled(
    kind: _UnorderedKind,
    members: Sequence[str],
    *,
    drop: tuple[str, ...] = (),
) -> set[str] | frozenset[str]:
    """A ``kind`` over ``members`` (plus every ``drop`` name) iterating out of canonical order."""
    for size in range(len(members), 1, -1):
        for combo in itertools.combinations(members, size):
            for declared in _layouts(kind, combo + drop):
                kept = [name for name in declared if name not in drop]
                if kept != canonical_order(kept):
                    assert isinstance(declared, kind), declared
                    assert set(declared) == {*combo, *drop}, declared
                    assert [name for name in declared if name not in drop] != canonical_order(kept)
                    return declared
    pytest.fail(f"no {kind.__name__} over {tuple(members)!r} iterates out of canonical order")


def resolver_function(field: "StrawberryField") -> FunctionType:
    """The plain function ``field``'s resolver wraps (``base_resolver.wrapped_func``)."""
    resolver = read_attr(field, "base_resolver")
    assert resolver is not None
    wrapped = read_attr(resolver, "wrapped_func")
    assert isinstance(wrapped, FunctionType)
    return wrapped


def is_object_dict(value: object) -> "TypeIs[dict[object, object]]":
    """Whether ``value`` is a ``dict`` (subclasses included), its items typed ``object``."""
    return isinstance(value, dict)


def is_object_list(value: object) -> "TypeIs[list[object]]":
    """Whether ``value`` is a ``list`` (subclasses included), its items typed ``object``."""
    return isinstance(value, list)


def instances_of(cls: type[_T], items: Iterable[object]) -> list[_T]:
    """Materialize ``items``, proving each is a ``cls`` instance."""
    return [require_instance(item, cls) for item in items]


def first_column_texts(cursor: object) -> list[str]:
    """The first column of every row the cursor's last statement returned, each a ``str``.

    Django's ``CursorWrapper`` delegates ``fetchall`` to the driver cursor through
    ``__getattr__``, so the stub types the read ``Any``; each row is checked here instead.
    """
    rows = call_method(cursor, "fetchall")
    assert is_object_list(rows), rows
    texts: list[str] = []
    for row in rows:
        assert is_list_or_tuple(row), row
        first = row[0]
        assert isinstance(first, str), first
        texts.append(first)
    return texts


#: The dev group has no Pillow on Python 3.10, since its security fixes need 3.11.
_NO_PILLOW = sys.version_info < (3, 11)
#: Marks a test in which Django opens an image.
needs_pillow = pytest.mark.skipif(_NO_PILLOW, reason="no Pillow on Python 3.10")


def png_bytes(width: int, height: int) -> bytes:
    """Return a blank PNG for Django to open, skipping the calling test where Pillow is absent."""
    if _NO_PILLOW:
        pytest.skip("no Pillow on Python 3.10")
    header = struct.pack(">2I5B", width, height, 8, 2, 0, 0, 0)
    rows = zlib.compress(bytes(1 + 3 * width) * height)
    return b"\x89PNG\r\n\x1a\n" + b"".join(
        struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        for kind, data in ((b"IHDR", header), (b"IDAT", rows), (b"IEND", b""))
    )


def with_null(column: _FieldT, null: object) -> _FieldT:
    """Set ``null`` on an unbound ``column``: its constructor is typed for a literal flag only."""
    column.null = bool(null)
    return column


#: ``json.loads``, its result typed ``object``.
json_loads: Callable[..., object] = json.loads


async def receive_json(communicator: "WebsocketCommunicator", timeout: float = 10) -> object:
    """Return the communicator's next JSON frame (``receive_json_from(timeout=...)``)."""
    pending = object_result(communicator.receive_json_from, timeout=timeout)
    assert is_awaitable(pending), pending
    return await pending


#: ``typing.get_args``, its members typed ``object``.
type_args: Callable[[object], tuple[object, ...]] = get_args


def json_at(value: object, *path: str | int) -> object:
    """Return ``value[path[0]][path[1]]...``, checking each step's container kind first."""
    for key in path:
        if isinstance(key, str):
            if not is_object_dict(value):
                raise TypeError(f"expected a JSON object to read {key!r} from, got {value!r}")
            value = value[key]
        else:
            if not is_object_list(value):
                raise TypeError(f"expected a JSON array to read [{key}] from, got {value!r}")
            value = value[key]
    return value


def json_object(value: object, *path: str | int) -> dict[object, object]:
    """Return the JSON object ``json_at(value, *path)`` reaches, failing on any other kind."""
    found = json_at(value, *path)
    if not is_object_dict(found):
        raise TypeError(f"expected a JSON object at {path!r}, got {found!r}")
    return found


def json_list(value: object, *path: str | int) -> list[object]:
    """Return the JSON array ``json_at(value, *path)`` reaches, failing on any other kind."""
    found = json_at(value, *path)
    if not is_object_list(found):
        raise TypeError(f"expected a JSON array at {path!r}, got {found!r}")
    return found


class ClassReadRaisesBase:
    """A value whose ``__class__`` read raises ``escape(message)``, so ``isinstance(value, C)`` does."""

    __slots__: tuple[str, ...] = ("_escape", "_message")

    def __init__(
        self,
        escape: type[BaseException] = RuntimeError,
        message: str = "hostile __class__",
    ) -> None:
        self._escape = escape
        self._message = message

    @property
    @override
    # basedpyright: object declares ``__class__`` as a settable ``type[Self]``; the hostile double
    # replaces it with a read-only property that raises, the guard's input under test
    def __class__(self) -> NoReturn:  # pyright: ignore[reportIncompatibleMethodOverride]
        raise self._escape(self._message)


class ClaimsClassBase:
    """A value whose ``__class__`` claims ``claimed``: ``isinstance(value, claimed)`` is true."""

    __slots__ = ()

    #: The class every ``__class__`` read answers; a subclass sets it.
    claimed: type = object

    @property
    @override
    # basedpyright: object declares ``__class__`` as a settable ``type[Self]``; the hostile double
    # replaces it with a read-only property forging another class, the guard's input under test
    def __class__(self) -> type:  # pyright: ignore[reportIncompatibleMethodOverride]
        return self.claimed


class ClassReadRaises(ClassReadRaisesBase):
    """The ready-made ``ClassReadRaisesBase``, rendered ``<ClassReadRaises>``."""

    @override
    def __repr__(self) -> str:
        return "<ClassReadRaises>"


class ClaimsClass(ClaimsClassBase):
    """The ready-made ``ClaimsClassBase`` claiming ``claimed``, rendered ``<ClaimsClass>``."""

    def __init__(self, claimed: type) -> None:
        self.claimed = claimed

    @override
    def __repr__(self) -> str:
        return "<ClaimsClass>"


class ClaimsStr(ClaimsClassBase):
    """A non-``str`` value whose ``__class__`` claims ``str``."""

    claimed = str


def claiming_class(value: _T, claimed: type) -> _T:
    """Return ``value`` with its ``__class__`` made to claim ``claimed``.

    The lying-``__class__`` shape for a value whose real type must stay what
    it is: ``isinstance`` then answers for ``claimed`` while ``type()`` tells
    the truth. Written here, generic in the value, so a caller passes the
    result where the value's own type is declared and the checker follows
    (``value.__class__`` on a bare ``MagicMock`` is typed to the mock class,
    so the assignment cannot be written at the call site).
    """
    value.__class__ = claimed
    return value


class HostileRepr:
    """A value whose ``repr`` and ``str`` both raise."""

    @override
    def __repr__(self) -> str:
        raise RuntimeError("HostileRepr exploded")

    @override
    def __str__(self) -> str:
        raise RuntimeError("HostileRepr str exploded")


class RaisingRepr:
    """A value whose ``repr`` raises while the rejection message is being built."""

    @override
    def __repr__(self) -> str:
        raise RuntimeError("hostile __repr__")


class HostileHashStr(str):
    """A str subclass whose __hash__ raises (hostile-Meta truthful-read parity test)."""

    @override
    def __hash__(self) -> int:
        raise RuntimeError("hostile hash")


class IsIdentifierRaisesStr(str):
    """A ``str`` key whose ``isidentifier`` override raises; its text is a valid identifier."""

    __slots__ = ()

    @override
    def isidentifier(self) -> NoReturn:
        raise RuntimeError("hostile isidentifier boom")


#: Each value an operation key can never be: unhashable containers and non-string scalars.
UNHASHABLE_AND_NON_STRING_OPERATIONS: tuple[object, ...] = (
    list[object](),
    dict[object, object](),
    {"a": 1},
    set[object](),
    123,
    True,
    None,
)


def pickle_roundtrip(value: _T) -> _T:
    """``value`` after a pickle dump and load: the one place a test unpickles."""
    # The bytes were produced from ``value`` on the same line, so loading them reads no untrusted input.
    restored = object_result(pickle.loads, pickle.dumps(value))  # noqa: S301 - loads only the bytes it dumps
    assert isinstance(restored, type(value)), restored
    return restored


def saved_pk(row: Model) -> int:
    """Return ``row``'s integer primary key, failing the test when the row has none."""
    pk = pk_of(row)
    if type(pk) is not int:
        raise TypeError(f"expected a saved row with an integer pk, got {pk!r}")
    return pk


@contextmanager
def model_tables(*models: type[Model]) -> Generator[None]:
    """Give unmanaged ``models`` real tables in order for the block, then drop them reversed."""
    with connection.schema_editor() as editor:
        for model in models:
            editor.create_model(model)
    try:
        yield
    finally:
        with connection.schema_editor() as editor:
            for model in reversed(models):
                editor.delete_model(model)


#: The JSON value an update omitting ``payload`` starts from, and keeps.
STORED_JSON = [
    pytest.param({"k": "v"}, id="object"),
    pytest.param(["x", 1], id="list"),
    pytest.param("s", id="string"),
    pytest.param(5, id="number"),
    pytest.param(None, id="null"),
]

CONSTRAINT_ENVELOPE = [
    {
        "field": NON_FIELD_ERROR_KEY,
        "messages": ["A database constraint was violated."],
        "codes": ["constraint"],
    },
]
NULL_AMOUNT_ERROR = {
    "field": "amount",
    "messages": ["This field cannot be null."],
    "codes": ["null"],
}
NULL_IS_PRIVATE_ERROR = {
    "field": "isPrivate",
    "messages": ["This field cannot be null."],
    "codes": ["null"],
}


def run_capturing(errors: list[BaseException], fn: Callable[[], object]) -> None:
    """Run ``fn`` on a worker thread, recording what it raises in ``errors`` for the main thread.

    An exception escaping a ``threading.Thread`` target prints through ``threading.excepthook``
    and ends only that thread, so the test that started it would pass on a failed worker; the
    thread target is this function and the test asserts ``errors`` is empty after ``join``.
    """
    try:
        fn()
    except BaseException as exc:  # noqa: BLE001 - worker thread reports to the main thread
        errors.append(exc)


def _await_a_lock_waiter() -> None:
    """Return once another backend of this database waits on a lock; fail after 10 seconds."""
    deadline = time.monotonic() + 10
    with connection.cursor() as cursor:
        while time.monotonic() < deadline:
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' "
                "AND datname = current_database() AND pid <> pg_backend_pid()",
            )
            if call_method(cursor, "fetchall") != [(0,)]:
                return
            time.sleep(0.01)
    pytest.fail("no backend waited on the held row lock")


def _hide_while_a_reader_waits(
    model: type[Model],
    pk: object,
    held: threading.Event,
    change: dict[str, object],
) -> None:
    """On this thread's connection, ``change`` a row and commit once another backend waits on it."""
    try:
        with transaction.atomic():
            model._base_manager.filter(pk=pk).update(**change)
            held.set()
            _await_a_lock_waiter()
    finally:
        connection.close()


@contextmanager
def hidden_while_waited_on(model: type[Model], pk: object, **change: object) -> Generator[None]:
    """Run the body while another connection holds ``pk``'s row and hides it once the body waits.

    ``change`` is the update that hides it, ``is_private=True`` when none is named.
    PostgreSQL only, under ``@pytest.mark.django_db(transaction=True)``: the row must be
    committed for the second connection to lock it.
    """
    held = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as other:
        hiding = other.submit(
            _hide_while_a_reader_waits,
            model,
            pk,
            held,
            change or {"is_private": True},
        )
        assert held.wait(10)
        yield
        hiding.result()


def run_once_before_reading(
    monkeypatch: pytest.MonkeyPatch,
    target: Path,
    action: Callable[[], object],
) -> None:
    """Run ``action`` once, right before the first ``read_text`` of ``target`` reads it."""
    real_read_text = Path.read_text
    pending = [action]

    def _read_text(path: Path, encoding: str | None = None, errors: str | None = None) -> str:
        if path == target and pending:
            pending.pop()()
        return real_read_text(path, encoding=encoding, errors=errors)

    monkeypatch.setattr(Path, "read_text", _read_text)


def definition_raises(cls: _ClassT) -> _ClassT:
    """Mark a class statement that must raise before its name is bound."""
    raise AssertionError(f"class statement for {cls.__qualname__} did not raise")


def module_binding(module: ModuleType, name: str) -> object:
    """Return ``module``'s own binding for ``name`` (its ``__dict__`` entry)."""
    return instance_state(module)[name]


def stub_module(name: str, **attributes: object) -> ModuleType:
    """Build a run-time module called ``name`` whose namespace holds ``attributes``."""
    module = ModuleType(name)
    vars(module).update(attributes)
    return module


@contextmanager
def consumer_module(name: str, program: str) -> Generator[dict[str, object], None, None]:
    """Execute ``program`` as the module ``name`` and yield its namespace until the block exits."""
    module = ModuleType(name)
    sys.modules[name] = module
    try:
        exec(compile(program, name, "exec", dont_inherit=True), vars(module))  # noqa: S102 - literal test program
        yield vars(module)
    finally:
        del sys.modules[name]


def consumer_query(namespace: Mapping[str, object]) -> type:
    """Return the ``Query`` class a ``consumer_module`` program declares."""
    query = namespace["Query"]
    assert isinstance(query, type)
    return query


def _test_case_classmethod(
    cls: type[SimpleTestCase],
    name: str,
) -> "classmethod[SimpleTestCase, ..., object]":
    """``cls``'s private classmethod descriptor ``name``, found along the MRO unbound.

    django-stubs omits ``SimpleTestCase``'s private database-failure classmethods, so a test
    cannot name them on the class. ``inspect.getattr_static`` fetches the descriptor without
    binding it and the ``isinstance`` check makes the read assert the shape the callers use.
    """
    descriptor = object_result(inspect.getattr_static, cls, name)
    assert _is_test_case_classmethod(descriptor)
    return descriptor


def _is_test_case_classmethod(
    value: object,
) -> "TypeGuard[classmethod[SimpleTestCase, ..., object]]":
    """Whether ``value`` is a ``classmethod`` descriptor (a ``SimpleTestCase`` one, by its owner)."""
    return isinstance(value, classmethod)


def call_add_databases_failures(cls: type[SimpleTestCase]) -> None:
    """Run ``cls._add_databases_failures()``: the descriptor's function called with ``cls``."""
    _test_case_classmethod(cls, "_add_databases_failures").__func__(cls)


def call_remove_databases_failures(cls: type[SimpleTestCase]) -> None:
    """Run ``cls._remove_databases_failures()``: the descriptor's function called with ``cls``."""
    _test_case_classmethod(cls, "_remove_databases_failures").__func__(cls)


class RelayNodeHooks(Protocol[_ModelT]):
    """The installed Relay resolvers of a finalized type, called on the sync executor."""

    def resolve_id_attr(self) -> str: ...

    def resolve_id(self, root: object, *, info: object) -> object: ...

    @overload
    def resolve_node(
        self,
        node_id: object,
        *,
        info: object,
        required: Literal[True],
    ) -> _ModelT: ...

    @overload
    def resolve_node(
        self,
        node_id: object,
        *,
        info: object,
        required: bool = False,
    ) -> _ModelT | None: ...

    @overload
    def resolve_nodes(
        self,
        *,
        info: object,
        node_ids: None = None,
        required: bool = False,
    ) -> QuerySet[_ModelT]: ...

    @overload
    def resolve_nodes(
        self,
        *,
        info: object,
        node_ids: Iterable[object],
        required: bool = False,
    ) -> list[_ModelT | None]: ...

    def resolve_typename(self, root: object, info: object) -> str: ...


class AsyncRelayNodeHooks(Protocol[_ModelT]):
    """The installed Relay node lookups of a finalized type, called on the async executor."""

    @overload
    async def resolve_node(
        self,
        node_id: object,
        *,
        info: object,
        required: Literal[True],
    ) -> _ModelT: ...

    @overload
    async def resolve_node(
        self,
        node_id: object,
        *,
        info: object,
        required: bool = False,
    ) -> _ModelT | None: ...

    @overload
    async def resolve_nodes(
        self,
        *,
        info: object,
        node_ids: None = None,
        required: bool = False,
    ) -> QuerySet[_ModelT]: ...

    @overload
    async def resolve_nodes(
        self,
        *,
        info: object,
        node_ids: Iterable[object],
        required: bool = False,
    ) -> list[_ModelT | None]: ...


def _relay_type_over(type_cls: type[DjangoType], model: type[Model]) -> bool:
    """Return whether ``type_cls`` is a finalized ``relay.Node`` type over ``model``."""
    return issubclass(type_cls, relay.Node) and model_for(type_cls) is model


def _sync_hooks_over(
    type_cls: type[DjangoType],
    model: type[_ModelT],
) -> TypeGuard[RelayNodeHooks[_ModelT]]:
    return _relay_type_over(type_cls, model)


def _async_hooks_over(
    type_cls: type[DjangoType],
    model: type[_ModelT],
) -> TypeGuard[AsyncRelayNodeHooks[_ModelT]]:
    return _relay_type_over(type_cls, model)


def relay_hooks(type_cls: type[DjangoType], model: type[_ModelT]) -> RelayNodeHooks[_ModelT]:
    """Return finalized Relay type ``type_cls`` over ``model`` as its sync resolver hooks."""
    assert _sync_hooks_over(type_cls, model), f"{type_cls!r} is not a Relay type over {model!r}"
    return type_cls


def async_relay_hooks(
    type_cls: type[DjangoType],
    model: type[_ModelT],
) -> AsyncRelayNodeHooks[_ModelT]:
    """Return finalized Relay type ``type_cls`` over ``model`` as its async node lookups."""
    assert _async_hooks_over(type_cls, model), f"{type_cls!r} is not a Relay type over {model!r}"
    return type_cls


def websocket_scope(
    headers: Iterable[tuple[bytes, bytes]] = (),
    server: tuple[str, int | None] | None = None,
) -> "WebSocketScope":
    """Return a complete ASGI WebSocket handshake scope carrying ``headers`` and ``server``."""
    return {
        "type": "websocket",
        "asgi": {"spec_version": "2.3", "version": "3.0"},
        "http_version": "1.1",
        "scheme": "ws",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "root_path": "",
        "headers": list(headers),
        "client": None,
        "server": server,
        "subprotocols": [],
        "state": {},
        "extensions": None,
    }


def bind_parentless(field: _DRFFieldT, name: str) -> _DRFFieldT:
    """Bind a serializer field to ``name`` with no parent serializer, and return it.

    DRF populates ``field_name`` / ``source`` / ``source_attrs`` at bind time, and the
    converters read bound fields, as the schema-time discovery hands them. The field a
    row holds directly has no serializer above it.
    """
    # basedpyright: drf-stubs types parent as BaseSerializer; the runtime accepts None (an
    # parentless bound field); drf-stubs also spells that parameter as the bare generic
    # BaseSerializer, so bind reads as partially Unknown
    field.bind(name, None)  # pyright: ignore[reportArgumentType, reportUnknownMemberType]
    return field


class AllowAll:
    """A permission class that authorizes every write (isolates the pipeline from auth)."""

    def has_permission(
        self,
        _info: object,
        _mutation: type[object],
        _operation: str,
        _data: object,
        _instance: object = None,
    ) -> bool:
        return True


class InheritingModelPermission(DjangoModelPermission):
    """A ``DjangoModelPermission`` subclass that keeps the base ``has_permission``."""


class OverridingModelPermission(DjangoModelPermission):
    """A ``DjangoModelPermission`` subclass whose ``has_permission`` reads no model."""

    @override
    def has_permission(
        self,
        info: object,
        mutation: object,
        operation: str,
        data: object,
        instance: object = None,
    ) -> bool:
        return True


@strawberry.type(name="Query")
class PingQuery:
    """A root ``Query`` with one ``ping`` field, for schemas that exercise only mutations."""

    @strawberry.field
    def ping(self) -> int:
        return 1


def register_products_types() -> None:
    """Register non-Relay ``DjangoType``s for products ``Item`` / ``Category``."""

    class CategoryType(DjangoType):
        class Meta:
            model = product_models.Category
            fields = ("id", "name")

    assert registry.get(product_models.Category) is CategoryType

    class ItemType(DjangoType):
        class Meta:
            model = product_models.Item
            fields = ("id", "name", "category")

    assert registry.get(product_models.Item) is ItemType


#: The module holding the ``strawberry.lazy`` relation-override target, bound for the
#: ``sys.modules`` eviction and the assertions. ``declare_lazy_category_type`` keeps the
#: literal in its ``strawberry.lazy("...")`` call: a consumer writes one, and it is
#: what is under test.
LAZY_TARGET_MODULE = "tests.types.fixtures.lazy_relation_target_module"


def declare_lazy_category_type() -> tuple[ModuleType, type[DjangoType]]:
    """Import the lazy target module fresh, then declare ``Category`` with ``items`` lazy.

    The target module is executed again under the current registry, so its
    ``LazyItemType`` registers before finalization (a module object left from an
    earlier test registered into a registry since cleared). ``items`` names
    ``LazyItemType`` as a string beside ``strawberry.lazy``: this module imports the
    target for checkers only, so the reference resolves through the module path.
    """
    sys.modules.pop(LAZY_TARGET_MODULE, None)
    target = importlib.import_module(LAZY_TARGET_MODULE)

    class LazyCategoryType(DjangoType):
        items: list[
            Annotated[
                "LazyItemType",
                strawberry.lazy("tests.types.fixtures.lazy_relation_target_module"),
            ]
        ]

        class Meta:
            model = product_models.Category
            fields = ("id", "name", "items")

    return target, LazyCategoryType


def declare_products_primaries() -> tuple[type[DjangoType], type[DjangoType]]:
    """Register primary ``DjangoType``s for ``Item`` and ``Category`` (Relay-shaped)."""

    class CategoryT(DjangoType, relay.Node):
        class Meta:
            model = product_models.Category
            fields = ("id", "name")
            primary = True

    class ItemT(DjangoType, relay.Node):
        class Meta:
            model = product_models.Item
            fields = ("id", "name")
            primary = True

    return CategoryT, ItemT


def declare_orphan_genre_order() -> type[OrderSet]:
    """Reference an ``OrderSet`` over ``library.Genre`` that no type serves.

    The order family's bind refuses the orphan, after the mutation and form binds ran.
    """

    class OrphanGenreOrder(OrderSet):
        class Meta:
            model = Genre
            fields = ("name",)

    _ = order_input_type(OrphanGenreOrder)
    return OrphanGenreOrder


def serve_genre_order(orderset: type[OrderSet]) -> type[DjangoType]:
    """Declare the ``DjangoType`` serving ``orderset``: the consumer's fix for an orphan."""

    class GenreOrderOwner(DjangoType):
        class Meta:
            model = Genre
            fields = ("id", "name")
            orderset_class = orderset

    return GenreOrderOwner


def make_relay_target() -> tuple[type[Genre], type[DjangoType]]:
    """Register a Relay-Node ``DjangoType`` over ``library.Genre`` and return both."""

    class GenreNode(DjangoType, relay.Node):
        class Meta:
            model = Genre
            fields = ("id", "name")

    return Genre, GenreNode


def concrete_field(model: type[Model], name: str) -> "ConcreteField":
    """Read ``model``'s concrete column ``name`` (``get_field`` also returns reverse relations)."""
    field = model._meta.get_field(name)
    assert isinstance(field, Field)
    return field


def field_map(input_cls: type) -> "dict[str, StrawberryField]":
    """Return ``python_name -> StrawberryField`` for a built input class."""
    return {f.python_name: f for f in get_object_definition(input_cls, strict=True).fields}


def is_optional(field: "StrawberryField") -> bool:
    """Return whether a Strawberry field's annotation is ``T | None``."""
    return isinstance(field.type, StrawberryOptional)


def inner_type(field: "StrawberryField") -> object:
    """Return the inner type of a ``StrawberryOptional`` field, else the type itself."""
    return field.type.of_type if isinstance(field.type, StrawberryOptional) else field.type


class CentsDecimalField(DecimalField[object, object]):
    """A project ``DecimalField`` whose ``to_python`` rounds to cents: the value its save binds."""

    @override
    def to_python(self, value: object) -> object:
        number = object_result(super().to_python, value)
        return number.quantize(Decimal("0.01")) if isinstance(number, Decimal) else number


class UnrangedIntegerField(IntegerField[int, int]):
    """An integer column type naming an internal type no backend states a range for."""

    @override
    def get_internal_type(self) -> str:
        return "UnrangedIntegerField"


class PairWidget(forms.MultiWidget):
    """Two text boxes holding a ``"<left>:<right>"`` value."""

    def __init__(self) -> None:
        super().__init__((forms.TextInput, forms.TextInput))

    @override
    def decompress(self, value: object) -> list[object]:
        """Split ``"<left>:<right>"``; an empty value is two empty boxes."""
        if isinstance(value, str) and value:
            return list(value.split(":", 1))
        return [None, None]


class MultipartTextarea(forms.Textarea):
    """A text widget that asks for a multipart form yet reads ``data``, as every ``Textarea``."""

    needs_multipart_form = True


class ListReadingField(forms.Field):
    """A consumer field no registered scalar class covers, reading a list."""

    @override
    def to_python(self, value: object) -> object:
        return list_of(value)


def counted_choices(calls: list[None]) -> Callable[[], list[tuple[str, str]]]:
    """Choices recording each evaluation in ``calls``."""

    def choices() -> list[tuple[str, str]]:
        calls.append(None)
        return [("good", "Good")]

    return choices


class CountingChoiceField(forms.TypedChoiceField):
    """A consumer choice form whose ``__init__`` reads ``len()`` of its own ``choices``."""

    choice_count: int

    def __init__(
        self,
        *,
        choices: Iterable[tuple[str, str]],
        coerce: Callable[[str], object] = str,
        required: bool,
        label: str | None,
    ) -> None:
        super().__init__(choices=choices, coerce=coerce, required=required, label=label)
        field_choices: object = self.choices
        assert isinstance(field_choices, Sized)
        self.choice_count = len(field_choices)


class CountingFieldClassFilter(TypedChoiceFilter):
    """A ``TypedChoiceFilter`` whose ``field_class`` counts its ``choices`` when built."""

    field_class: type[forms.TypedChoiceField] = CountingChoiceField


class CountingFieldOverrideFilter(TypedChoiceFilter):
    """A ``TypedChoiceFilter`` whose ``field`` override reads ``len()`` of its ``choices``."""

    @property
    @override
    def field(self) -> forms.Field:
        choices = dict_of(self.extra).get("choices")
        assert isinstance(choices, Sized)
        self.choice_count: int = len(choices)
        return super().field


NAME_LOOKUPS = (
    "exact",
    "icontains",
    "istartswith",
    "iendswith",
)


def rows_filter_input(schema: DjangoSchema) -> GraphQLInputObjectType:
    """The filter input type of ``schema``'s root ``rows`` field."""
    query = schema._schema.query_type
    assert query is not None
    named = get_named_type(graphql_type_of(graphql_fields(query)["rows"].args["filter"]))
    assert isinstance(named, GraphQLInputObjectType)
    return named


def published_where(
    schema: DjangoSchema,
    python_path: Sequence[str],
    value: object,
    *,
    input_type: GraphQLInputObjectType | None = None,
) -> "JSONObject":
    """``value`` nested under the names ``schema`` publishes for ``python_path``, hop by hop."""
    current = rows_filter_input(schema) if input_type is None else input_type
    names: list[str] = []
    for index, name in enumerate(python_path):
        definition = schema.get_type_by_name(current.name)
        assert isinstance(definition, StrawberryObjectDefinition)
        field = next(field for field in definition.fields if field.python_name == name)
        wire = schema.config.name_converter.from_field(field)
        names.append(wire)
        child = get_named_type(graphql_type_of(graphql_input_fields(current)[wire]))
        if index < len(python_path) - 1:
            assert isinstance(child, GraphQLInputObjectType)
            current = child
    assert names
    result: JSONObject = {names[-1]: value}
    for wire in reversed(names[:-1]):
        result = {wire: result}
    return result


def leaf_type_name(schema: DjangoSchema, python_path: tuple[str, str]) -> str:
    """The published scalar of one operator-bag leaf of the ``rows`` filter, by wire name."""
    where = published_where(schema, python_path, None)
    head = next(iter(where))
    lookup = next(iter(graphql_client.json_object(where, head)))
    bag = get_named_type(graphql_type_of(graphql_input_fields(rows_filter_input(schema))[head]))
    assert isinstance(bag, GraphQLInputObjectType)
    return get_named_type(graphql_type_of(graphql_input_fields(bag)[lookup])).name


def as_django_type(cls: type[object]) -> type[DjangoType]:
    """Hand a plain stand-in class to an entry point that takes a ``DjangoType``."""
    # basedpyright: the stand-in is the input under test (a registry key, a class with no
    # definition, a host the interface cannot apply to, an async or unstamped ``get_queryset``);
    # the entry points type the parameter as type[DjangoType]
    return cls  # pyright: ignore[reportReturnType]


def rows_node(
    model: type[Model],
    scope: Callable[[QuerySet[Model]], QuerySet[Model]] | None = None,
) -> None:
    """Declare a Relay ``DjangoType`` over ``model``'s key, read through ``scope`` when given."""
    attrs: dict[str, object] = {
        "Meta": type(
            "Meta",
            (),
            {"model": model, "fields": (model._meta.pk.name,), "interfaces": (relay.Node,)},
        ),
    }
    if scope is not None:

        def get_queryset(
            _cls: type[DjangoType],
            queryset: QuerySet[Model],
            _info: object,
        ) -> QuerySet[Model]:
            return scope(queryset)

        attrs["get_queryset"] = classmethod(get_queryset)
    type(f"{model.__name__}Rows", (DjangoType,), attrs)


def respelled_filter(filter_instance: Filter, **values: object) -> Filter:
    """``filter_instance`` with each of ``values`` set on it as a consumer may set a lazy value.

    The stubs type ``field_name`` and ``lookup_expr`` as ``str``; a project hands Django's lazy
    text (``gettext_lazy``, ``SimpleLazyObject``) where a ``str`` is read.
    """
    for name, value in values.items():
        setattr(filter_instance, name, value)
    return filter_instance


def root_table_sql(sqls: Sequence[str], model: type[Model]) -> list[str]:
    """The ``SELECT`` statements in ``sqls`` whose ``FROM`` table is ``model``'s."""
    return [
        sql
        for sql in sqls
        if sql.lstrip().upper().startswith("SELECT ")
        and " FROM " in sql
        and sql.split(" FROM ", 1)[1].startswith(f'"{model._meta.db_table}"')
    ]


def no_value_refusal(
    subject: str,
    column: str,
    form: str,
    lookup: str,
) -> str:
    """The refusal of a leaf whose own form and lookup answer no value of its column."""
    return (
        f"{subject} is published as {column} values, but its own form field ({form}) and "
        f"lookup {lookup!r} answer no value of that column, so every value of its input would "
        "be refused or would constrain nothing (match every row); filter a transform of the "
        'column whose output its form cleans (a TimeFilter on `field_name="<column>__time"`), '
        "declare a filter class whose form cleans the column's kind, or read the value in "
        "`method=`."
    )


def rows_page(row_type: type[DjangoType], rows: Sequence[tuple[Model, str]]) -> "JSONObject":
    """The ``rows`` connection payload listing each ``(row, name)`` of ``rows`` as a node."""
    return {
        "data": {
            "rows": {
                "totalCount": len(rows),
                "edges": [
                    {"node": {"id": global_id_for(row_type, saved_pk(row)), "name": name}}
                    for row, name in rows
                ],
            },
        },
    }


async def async_identity_hook(
    _cls: type[DjangoType],
    qs: QuerySet[Model],
    _info: object,
) -> QuerySet[Model]:
    """An ``async def`` ``get_queryset`` hook that hands ``qs`` back unchanged."""
    return qs


def item_category_primaries() -> tuple[type[DjangoType], type[DjangoType]]:
    """Declare the Relay ``Category`` / ``Item`` primaries the product shapes decode against."""

    class CategoryT(DjangoType, relay.Node):
        class Meta:
            model = product_models.Category
            fields = ("id", "name")
            primary = True

    class ItemT(DjangoType, relay.Node):
        class Meta:
            model = product_models.Item
            fields = ("id", "name", "category")
            primary = True

    return CategoryT, ItemT


class ApiPrefix(NameConverter):
    """Publish every output object type and interface as ``Api<name>``; inputs keep theirs."""

    @override
    def from_object(self, object_type: StrawberryObjectDefinition) -> str:
        name = super().from_object(object_type)
        return name if object_type.is_input else f"Api{name}"


class UpperCaseNames(NameConverter):
    """Publish every field, argument and input field upper-cased, pinned names included."""

    @override
    def get_graphql_name(self, obj: HasGraphQLName) -> str:
        return super().get_graphql_name(obj).upper()


class RenameRelayId(NameConverter):
    """Publishes every field Strawberry declares as ``id`` under ``identity``.

    ``relay.Node``'s GlobalID field is one, so every Relay type's id reads ``identity``.
    """

    @override
    def get_graphql_name(self, obj: HasGraphQLName) -> str:
        if obj.graphql_name == "id":
            return "identity"
        return super().get_graphql_name(obj)


def write_fleet_list(tmp_path: Path, machines: list[dict[str, object]]) -> Path:
    """Write ``machines`` as a fleet ``machines.json`` under ``tmp_path``; return its path."""
    path = tmp_path / "machines.json"
    _ = path.write_text(json.dumps({"machines": machines}), encoding="utf-8")
    return path


def fleet_row(name: str, os_name: str, **fields: object) -> dict[str, object]:
    """One ``machines.json`` row for ``name`` on ``os_name``, ``fields`` added or overriding."""
    return {
        "name": name,
        "ssh": name,
        "os": os_name,
        "repo": "~/projects/repo",
        "weight": {"light": 1, "heavy": 1},
        "floors": {"light": {}, "heavy": {}},
        **fields,
    }
