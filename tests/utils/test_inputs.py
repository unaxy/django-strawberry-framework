"""Tests for the shared generated-input substrate (``utils/inputs.py``).

Name collision and ``Meta.fields`` canonicalization are construction-time.
Shipped filter/order input names live in
``examples/fakeshop/test_query/test_library_api.py`` and
``examples/fakeshop/test_query/test_connection_pagination_api.py``.
"""

import importlib.util
import re
import sys
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, ClassVar, NoReturn

import pytest
import strawberry
from apps.library import models as library_models
from django.utils.functional import LazyObject, SimpleLazyObject, lazy
from django.utils.translation import gettext_lazy
from django_filters import CharFilter
from strawberry import relay
from strawberry.exceptions import DuplicatedTypeName, MissingReturnAnnotationError
from strawberry.schema.name_converter import NameConverter
from typing_extensions import override

from django_strawberry_framework import (
    DjangoSchema,
    DjangoType,
    finalize_django_types,
)
from django_strawberry_framework.auth import queries as auth_queries
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.filters import FilterSet, filter_input_type
from django_strawberry_framework.filters import inputs as filter_inputs
from django_strawberry_framework.filters import sets as filter_sets
from django_strawberry_framework.forms import inputs as form_inputs
from django_strawberry_framework.forms import sets as form_sets
from django_strawberry_framework.mutations import inputs as mutation_inputs
from django_strawberry_framework.mutations import sets as mutation_sets
from django_strawberry_framework.orders import OrderSet
from django_strawberry_framework.orders import inputs as order_inputs
from django_strawberry_framework.orders import sets as order_sets
from django_strawberry_framework.registry import iter_subsystem_clears, registry
from django_strawberry_framework.rest_framework import inputs as ser_inputs
from django_strawberry_framework.sets_mixins import ClassBasedTypeNameMixin
from django_strawberry_framework.utils._narrowing import (
    is_dict,
    is_list,
    is_set_or_frozenset,
    is_tuple,
    read_attr,
    require,
    require_instance,
)
from django_strawberry_framework.utils.canonical import base_container_values
from django_strawberry_framework.utils.input_values import UNSET
from django_strawberry_framework.utils.inputs import (
    FILTERSET_FIELDS_ALIAS,
    GeneratedFieldSources,
    GeneratedInputFieldSpec,
    InputFieldSpec,
    _PlainNames,
    _sorted_meta_values,
    _type_name_claims,
    build_strawberry_input_class,
    canonicalize_set_meta_fields,
    claim_generated_type_name,
    duplicate_name_message,
    emit_set_input_field_triples,
    generated_input_type_name,
    generated_type_name_collision,
    get_or_store_shape_build,
    is_input_attribute_name,
    is_re_readable_field_declaration,
    iter_input_field_collisions,
    make_input_namespace,
    make_set_input_namespace,
    materialize_generated_input_class,
    name_set_input_type_name,
    normalize_field_name_sequence,
    optional_field_kwargs,
    optional_input_field,
    pascalize_token,
    plain_set_meta_fields,
    predicted_input_field_name,
    promote_set_meta_fields,
    read_set_meta_fields,
    reject_unknown_meta_keys,
    resolve_effective_fields,
    resolve_set_meta_fields,
)
from tests._idioms import (
    NAME_LOOKUPS,
    STR_ENUM,
    STR_SUBCLASS_KINDS,
    ClaimsClass,
    ClassReadRaises,
    IsIdentifierRaisesStr,
    canonical_order,
    module_binding,
    scrambled,
    str_subclass_name,
)

if TYPE_CHECKING:
    from django_strawberry_framework.utils.inputs import SetInputNamespace

# Field names and lookups an unordered ``Meta.fields`` declares, scrambled per process.
_BOOK_NAMES = (
    "title",
    "subtitle",
    "circulation_status",
    "shelf",
)

# ---------------------------------------------------------------------------
# build_strawberry_input_class
# ---------------------------------------------------------------------------


def test_build_strawberry_input_class_emits_name_and_description() -> None:
    """``name=`` lands as the GraphQL name, ``description=`` on the field; no ``name=`` is unset."""
    cls = build_strawberry_input_class(
        "SharedScratchInputType",
        [
            ("in_", list[int] | None, {"name": "in", "default": None}),
            ("note", str | None, {"default": None, "description": "a note"}),
        ],
    )
    assert hasattr(cls, "__strawberry_definition__")
    fields = cls.__strawberry_definition__.fields
    assert any(field.graphql_name == "in" for field in fields)
    note = next(field for field in fields if field.python_name == "note")
    assert note.description == "a note"
    assert note.graphql_name is None


def test_build_strawberry_input_class_refuses_a_decorator_that_attaches_no_definition(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``strawberry.input`` that hands back the bare class raises instead of passing it on."""

    def bare(cls: type[object], **_kwargs: object) -> type[object]:
        return cls

    monkeypatch.setattr(strawberry, "input", bare)
    with pytest.raises(TypeError, match="attached no object definition to 'BareInput'"):
        build_strawberry_input_class("BareInput", [("note", str, {})])


def test_builder_rejects_duplicate_python_attributes() -> None:
    """The last defensive layer rejects a duplicate before the namespace drops a field."""
    with pytest.raises(ConfigurationError, match=r"input attribute 'same'.*more than once"):
        build_strawberry_input_class(
            "DuplicateAttrInput",
            [("same", int, {}), ("same", str, {})],
        )


@pytest.mark.parametrize(
    "kwargs",
    [{"name": 5}, {"description": 5}, {"name": b"x", "description": ["d"]}],
    ids=["name", "description", "both"],
)
def test_builder_rejects_non_string_name_and_description(kwargs: dict[str, object]) -> None:
    """The builder forwards only strings into ``strawberry.field``'s ``name`` / ``description``."""
    with pytest.raises(ConfigurationError, match="takes a string name and description"):
        build_strawberry_input_class("NonStringKwargInput", [("field", int, kwargs)])


# ---------------------------------------------------------------------------
# is_input_attribute_name
# ---------------------------------------------------------------------------


class _HashRaisesStr(str):
    """A ``str`` whose ``__hash__`` override raises, so a set membership test on it raises."""

    __slots__ = ()

    @override
    def __hash__(self) -> NoReturn:
        raise RuntimeError("hostile hash boom")


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("good", True),
        ("match", True),
        ("class", False),
        ("9lead", False),
        pytest.param(5, False, id="int"),
        pytest.param(None, False, id="none"),
        pytest.param(IsIdentifierRaisesStr("ok"), True, id="isidentifier-override"),
        pytest.param(_HashRaisesStr("ok"), True, id="hash-override"),
        pytest.param(_HashRaisesStr("class"), False, id="hash-override-keyword"),
    ],
)
def test_is_input_attribute_name(name: object, *, expected: bool) -> None:
    """A non-keyword identifier passes; a soft keyword is one; a ``str`` subclass's overrides never run."""
    assert is_input_attribute_name(name) is expected


# ---------------------------------------------------------------------------
# Single-siting: both families share ONE substrate path
# ---------------------------------------------------------------------------


def test_filter_and_order_families_share_one_substrate() -> None:
    """``filters/inputs.py`` binds the SAME shared field spec and builder by identity.

    This is the single-substrate contract guard: if a future change re-introduces a
    family-local copy of the builder or the field-spec, these identity assertions fail.
    """
    assert filter_inputs.FieldSpec is GeneratedInputFieldSpec
    assert filter_inputs.build_input_class is build_strawberry_input_class


# ---------------------------------------------------------------------------
# materialize_generated_input_class -- family-labelled collision
# ---------------------------------------------------------------------------


def test_materialize_generated_input_class_names_family_in_collision() -> None:
    """The collision message is parameterized by ``family_label``.

    Proves the family-specific wording (``FilterSet`` / ``OrderSet``) is a
    parameter of the shared helper, not hard-coded -- using a throwaway label
    and a real (this) module so the ``setattr`` target exists.
    """
    module_path = __name__
    module = sys.modules[module_path]
    ledger: dict[str, type] = {}

    class _WidgetA:
        pass

    class _WidgetB:
        pass

    materialize_generated_input_class(
        "WidgetSubstrateInputType",
        _WidgetA,
        module_path=module_path,
        family_label="WidgetSet",
        ledger=ledger,
    )
    # Idempotent on the same pair.
    materialize_generated_input_class(
        "WidgetSubstrateInputType",
        _WidgetA,
        module_path=module_path,
        family_label="WidgetSet",
        ledger=ledger,
    )
    with pytest.raises(ConfigurationError, match="two distinct WidgetSet input classes"):
        materialize_generated_input_class(
            "WidgetSubstrateInputType",
            _WidgetB,
            module_path=module_path,
            family_label="WidgetSet",
            ledger=ledger,
        )
    delattr(module, "WidgetSubstrateInputType")


# ---------------------------------------------------------------------------
# make_set_input_namespace clear: the set-subclass walk
# ---------------------------------------------------------------------------


class _DiamondRoot:
    _lifecycle = SimpleNamespace(binding_attrs=("_bound",))
    _bound: ClassVar[str]


class _DiamondB(_DiamondRoot):
    pass


class _DiamondC(_DiamondRoot):
    pass


class _DiamondD(_DiamondB, _DiamondC):
    pass


def test_set_input_namespace_clear_resets_each_diamond_subclass_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A diamond hierarchy is walked to every subclass, the one reached twice cleared once."""
    for subclass in (_DiamondB, _DiamondD):
        subclass._bound = "bound"
    monkeypatch.setitem(sys.modules, "tests.utils.sets", sys.modules[__name__])
    make_set_input_namespace(__name__, "_DiamondRoot")[3]()
    assert "_bound" not in vars(_DiamondB)
    assert "_bound" not in vars(_DiamondD)


# ---------------------------------------------------------------------------
# spec-039 shared input primitives: InputFieldSpec / make_input_namespace / shape-build caches
# ---------------------------------------------------------------------------


def test_input_field_spec_carries_five_axes_and_optional_source() -> None:
    """``InputFieldSpec`` carries the five axes + the optional ``source`` (default ``None``)."""
    # Default source is None (the form-symmetric shape, no source axis).
    no_source = InputFieldSpec(
        input_attr="name",
        graphql_name="name",
        target_name="name",
        kind="scalar",
    )
    assert no_source.source is None
    # The serializer-only ``source`` axis carries the resolved one-segment source.
    with_source = InputFieldSpec(
        input_attr="category_pk",
        graphql_name="categoryPk",
        target_name="category_pk",
        kind="relation_single",
        source="category",
    )
    assert with_source.source == "category"
    assert with_source.input_attr == "category_pk"
    assert with_source.graphql_name == "categoryPk"
    assert with_source.target_name == "category_pk"
    assert with_source.kind == "relation_single"
    # Frozen.
    with pytest.raises((AttributeError, TypeError)):
        # basedpyright: a write to the frozen dataclass is the rejected operation under test
        with_source.source = "other"  # pyright: ignore[reportAttributeAccessIssue]


def test_make_input_namespace_returns_ledger_materialize_clear_trio() -> None:
    """``make_input_namespace`` returns ``(ledger, materialize, clear)``; clear empties the ledger.

    ``materialize`` writes a real module global; ``clear`` empties only the ledger
    (the one-ledger shape, NOT the heavy ``make_set_input_namespace`` clear). Uses
    THIS test module as the ``setattr`` target so the global slot exists.
    """
    module_path = __name__
    module = sys.modules[module_path]
    ledger, materialize, clear = make_input_namespace(module_path, "ProbeFamily")
    assert ledger == {}

    class _ProbeInput:
        pass

    materialize("ProbeNamespaceInputType", _ProbeInput)
    assert ledger["ProbeNamespaceInputType"] is _ProbeInput
    assert module_binding(module, "ProbeNamespaceInputType") is _ProbeInput
    # Idempotent on the same pair; a distinct class under one name raises (the
    # ledger collision, named by the family label).
    materialize("ProbeNamespaceInputType", _ProbeInput)

    class _OtherProbe:
        pass

    with pytest.raises(ConfigurationError, match="two distinct ProbeFamily input classes"):
        materialize("ProbeNamespaceInputType", _OtherProbe)

    clear()
    assert ledger == {}
    # The materialized global stays PARKED (not delattr'd) per the lifecycle.
    assert module_binding(module, "ProbeNamespaceInputType") is _ProbeInput
    delattr(module, "ProbeNamespaceInputType")


def test_an_input_namespace_registers_its_clear_as_a_pre_bind_row_under_its_owner() -> None:
    """Each family's clear, the ledger's or the heavy one, is a callback both reset passes replay."""
    before_bind = iter_subsystem_clears(before_bind=True)
    clears = (
        mutation_inputs.clear_mutation_input_namespace,
        form_inputs.clear_form_input_namespace,
        auth_queries.clear_current_user_alias_namespace,
        filter_inputs.clear_filter_input_namespace,
        order_inputs.clear_order_input_namespace,
    )
    assert [before_bind.count(clear) for clear in clears] == [1] * len(clears)


def test_make_set_input_namespace_returns_heavy_ledger_field_specs_materialize_clear() -> None:
    """Heavy quartet: materialize writes the ledger; clear empties ledger AND field_specs.

    Unimportable factory / set modules (``tests.utils.factories`` / ``tests.utils.sets``,
    derived from this module's package) are tolerated (the same cycle-safe skip
    ``make_set_input_namespace``'s clear uses). The materialized global stays
    PARKED -- this is the heavy sibling of ``make_input_namespace``, not a
    ``delattr`` teardown.
    """
    module_path = __name__
    module = sys.modules[module_path]
    assert importlib.util.find_spec("tests.utils.factories") is None
    assert importlib.util.find_spec("tests.utils.sets") is None
    namespace: SetInputNamespace = make_set_input_namespace(module_path, "ProbeSet")
    ledger, field_specs, materialize, clear = namespace
    assert ledger == {}
    assert field_specs == {}

    class _ProbeSet(ClassBasedTypeNameMixin):
        pass

    class _ProbeInput:
        pass

    materialize("ProbeSetInputType", _ProbeInput)
    assert ledger["ProbeSetInputType"] is _ProbeInput
    assert module_binding(module, "ProbeSetInputType") is _ProbeInput
    field_specs[_ProbeSet, "title"] = GeneratedInputFieldSpec(
        python_attr="title",
        django_source_path="title",
        member="title",
    )
    materialize("ProbeSetInputType", _ProbeInput)

    class _OtherProbe:
        pass

    with pytest.raises(ConfigurationError, match="two distinct ProbeSet input classes"):
        materialize("ProbeSetInputType", _OtherProbe)

    clear()
    assert ledger == {}
    assert field_specs == {}
    assert module_binding(module, "ProbeSetInputType") is _ProbeInput
    delattr(module, "ProbeSetInputType")


def test_filter_and_order_input_namespaces_ride_make_set_input_namespace() -> None:
    """Both set families unpack the same factory closures."""
    assert read_attr(filter_inputs.materialize_input_class, "__code__") is read_attr(
        order_inputs.materialize_input_class,
        "__code__",
    )
    assert (
        filter_inputs.clear_filter_input_namespace.__code__
        is order_inputs.clear_order_input_namespace.__code__
    )


def test_base_container_values_reads_builtin_dict_items() -> None:
    """The container reader exposes built-in dict entries without invoking overrides."""
    assert base_container_values({"name": 1}) == (("name", 1),)


class _RefusingIterable:
    """A value whose own ``__iter__`` raises the ``TypeError`` of a value it cannot iterate."""

    def __iter__(self) -> NoReturn:
        raise TypeError("not iterable")


@pytest.mark.parametrize(
    ("value", "kind"),
    [
        pytest.param(5, "int", id="int"),
        pytest.param(_RefusingIterable(), "_RefusingIterable", id="own-iter"),
    ],
)
def test_normalize_field_name_sequence_rejects_a_non_iterable_value(
    value: object,
    kind: str,
) -> None:
    """A value ``iter()`` cannot iterate, its own ``__iter__`` refusing included, is refused."""
    with pytest.raises(ConfigurationError) as excinfo:
        normalize_field_name_sequence(value, flavor="Probe", ordered=True)
    assert str(excinfo.value) == (
        f"Probe Meta.fields must be a readable sequence of field name strings; got {kind}."
    )


def _names_then_raise(error: type[Exception]) -> Iterator[str]:
    """Yield one name, then raise ``error`` from the generator body, as a consumer bug would."""
    yield "name"
    raise error("consumer iterator")


@pytest.mark.parametrize("error", [RuntimeError, TypeError])
@pytest.mark.parametrize(("label", "ordered"), [("fields", True), ("exclude", False)])
def test_normalize_field_name_sequence_propagates_what_the_consumer_iterator_raises(
    error: type[Exception],
    label: str,
    *,
    ordered: bool,
) -> None:
    """The iterator ``iter()`` returns is the consumer's: whatever it raises propagates."""
    with pytest.raises(error, match=r"^consumer iterator$"):
        normalize_field_name_sequence(
            _names_then_raise(error),
            label=label,
            flavor="Probe",
            ordered=ordered,
        )


@pytest.mark.parametrize(
    "value",
    [pytest.param({"b", "a"}, id="set"), pytest.param(frozenset(("b", "a")), id="frozenset")],
)
def test_normalize_field_name_sequence_rejects_unordered_sets_for_an_ordered_key(
    value: set[str] | frozenset[str],
) -> None:
    """A set / frozenset is rejected where the key's order reaches the generated shape.

    ``Meta.fields`` order is the generated input's field order, and the serializer
    flavor also folds it into the input type name
    (``rest_framework/inputs.py::serializer_input_type_name``), so an unordered container
    would make one declaration produce different SDL under different ``PYTHONHASHSEED``
    values.
    """
    with pytest.raises(ConfigurationError) as excinfo:
        normalize_field_name_sequence(
            value,
            label="fields",
            flavor="SerializerMutation",
            ordered=True,
        )
    assert excinfo.type is ConfigurationError
    assert str(excinfo.value) == (
        "SerializerMutation Meta.fields must be an ordered sequence of field name strings "
        f"(a list or tuple), not an unordered {type(value).__name__}: {value!r}. The order "
        "of Meta.fields is the generated input's field order, and a set's iteration order "
        "varies between processes."
    )


@pytest.mark.parametrize("kind", [set, frozenset])
@pytest.mark.parametrize("label", ["exclude", "optional_fields", "injected_fields"])
def test_normalize_field_name_sequence_sorts_an_unordered_name_key(
    kind: type[set[str]] | type[frozenset[str]],
    label: str,
) -> None:
    """A key whose order never reaches the shape accepts a set, stored in canonical order.

    ``scrambled`` iterates out of ``canonical_sort_key`` order in this process, so the row
    fails under every ``PYTHONHASHSEED`` if the stored tuple follows the hash order.
    """
    declared = scrambled(kind, (*_BOOK_NAMES, "publisher"))

    normalized = normalize_field_name_sequence(
        declared,
        label=label,
        flavor="SerializerMutation",
        ordered=False,
    )

    assert normalized == tuple(canonical_order(declared))
    assert list(normalized or ()) != list(declared)


@pytest.mark.parametrize(
    ("value", "ordered"),
    [
        pytest.param({10**5000}, False, id="set-unprintable-int"),
        pytest.param({(10**5000,)}, False, id="set-tuple-unprintable-int"),
        pytest.param({10**5000}, True, id="ordered-set-unprintable-int"),
        pytest.param(["name", 10**5000], True, id="list-unprintable-int"),
    ],
)
def test_normalize_field_name_sequence_refuses_an_unprintable_int_entry_typed(
    value: object,
    *,
    ordered: bool,
) -> None:
    """An entry CPython cannot print is refused by this gate, never by ``repr`` raising."""
    with pytest.raises(ConfigurationError, match="an unprintable"):
        normalize_field_name_sequence(value, flavor="Probe", ordered=ordered)


class _ConstantReprStr(str):
    @override
    def __repr__(self) -> str:
        return "CONSTANT"


def test_normalize_field_name_sequence_stores_a_constant_repr_str_set_by_text() -> None:
    """A set of ``str`` subclasses whose ``__repr__`` is constant stores in text order.

    The stored tuple must be the same in every process; ordering the members by a
    spelling their ``__repr__`` collapses would leave it to identity instead.
    """
    normalized = normalize_field_name_sequence(
        {_ConstantReprStr("name"), _ConstantReprStr("label")},
        flavor="Probe",
        ordered=False,
    )

    assert normalized == ("label", "name")


@pytest.mark.parametrize("label", ["optional_fields", "injected_fields"])
def test_normalize_field_name_sequence_refuses_a_duplicate_in_an_unordered_name_key(
    label: str,
) -> None:
    """Accepting a set for a name key keeps the duplicate refusal for a sequence."""
    with pytest.raises(ConfigurationError) as excinfo:
        normalize_field_name_sequence(
            ["name", "name"],
            label=label,
            flavor="SerializerMutation",
            ordered=False,
        )
    assert str(excinfo.value) == (
        f"SerializerMutation Meta.{label} declares duplicate field name(s): ['name']. "
        "Each field may appear at most once."
    )


def test_meta_fields_canonicalization_bypasses_container_overrides() -> None:
    """``Meta.fields`` canonicalization reads containers through base slots, not their hooks."""

    class _HostileDict(dict[str, object]):
        @override
        def items(self) -> NoReturn:
            raise RuntimeError("hostile items")

    class _HostileSet(set[object]):
        @override
        def __iter__(self) -> NoReturn:
            raise RuntimeError("hostile set iterator")

    class _HostileList(list[object]):
        @override
        def __iter__(self) -> NoReturn:
            raise RuntimeError("hostile list iterator")

    assert canonicalize_set_meta_fields(_HostileSet(["b", "a"])) == ["a", "b"]
    assert canonicalize_set_meta_fields(
        _HostileDict(name=_HostileSet(["exact", "contains"])),
    ) == {"name": ["contains", "exact"]}
    assert _sorted_meta_values(_HostileList(["z", "a"])) == ["a", "z"]


def test_read_set_meta_fields_sorts_a_lazy_set_as_the_set_it_stands_for() -> None:
    """A lazy proxy of a set expands as that set: sorted, never in hash order, never refused."""
    names = scrambled(set, _BOOK_NAMES)

    class Meta:
        fields = SimpleLazyObject(lambda: names)

    assert read_set_meta_fields(Meta) == canonical_order(names)


@pytest.mark.parametrize(
    ("entry", "rendered"),
    [
        pytest.param(ClassReadRaises(RuntimeError), "<ClassReadRaises>", id="class-read-raises"),
        pytest.param(
            ClassReadRaises(KeyboardInterrupt),
            "<ClassReadRaises>",
            id="class-read-interrupts",
        ),
        pytest.param(ClaimsClass(str), "<ClaimsClass>", id="claims-str"),
    ],
)
def test_normalize_field_name_sequence_rejects_an_entry_that_is_not_really_a_string(
    entry: object,
    rendered: str,
) -> None:
    """An entry is a name only if its real type is a string: its ``__class__`` is never consulted.

    The base ``str`` slot the accepted names are copied through refuses an object that is not
    really a ``str``, so a ``__class__`` that raises or claims ``str`` must be listed as a
    non-string entry before it gets there.
    """
    with pytest.raises(ConfigurationError) as excinfo:
        normalize_field_name_sequence(["name", entry], flavor="Probe", ordered=True)
    assert str(excinfo.value) == (
        "Probe Meta.fields must be a sequence of field name strings; "
        f"got non-string entry(ies): [{rendered}]."
    )


@pytest.mark.parametrize(
    ("make_value", "rendered"),
    [
        pytest.param(lambda: SimpleLazyObject(lambda: "name"), "'name'", id="simple-lazy-str"),
        pytest.param(lambda: gettext_lazy("name"), "'name'", id="lazy-translation"),
        pytest.param(
            lambda: SimpleLazyObject(lambda: gettext_lazy("name")),
            "'name'",
            id="simple-lazy-over-lazy-translation",
        ),
        pytest.param(lazy(lambda: ["name"], list), "['name']", id="lazy-list"),
        pytest.param(lambda: b"ab", "b'ab'", id="bytes"),
        pytest.param(lambda: bytearray(b"ab"), "bytearray(b'ab')", id="bytearray"),
    ],
)
def test_normalize_field_name_sequence_judges_a_lazy_whole_value_by_its_class(
    make_value: Callable[[], object],
    rendered: str,
) -> None:
    """A text atom, lazy or bytes-like, is the bare-string refusal naming the slot it was given.

    A ``SimpleLazyObject`` is judged as the object it stands for; a lazy translation
    ``Promise`` is text by its own class, whatever result class it wraps, so a lazy list is
    refused with it. Reading any of them as a sequence would split it into one name per
    character (or one integer per byte), a silent no-op as ``exclude``.
    """
    with pytest.raises(ConfigurationError) as excinfo:
        normalize_field_name_sequence(
            make_value(),
            label="exclude",
            flavor="Probe",
            ordered=False,
        )
    assert str(excinfo.value) == (
        f"Probe Meta.exclude must be a sequence of field names, not a bare string: {rendered}."
    )


def test_normalize_field_name_sequence_refuses_a_memoryview_as_a_bare_string() -> None:
    """A ``memoryview`` iterates into byte integers, so it takes the bare-string refusal too."""
    with pytest.raises(ConfigurationError, match=r"Meta\.fields must be .*not a bare string"):
        normalize_field_name_sequence(memoryview(b"ab"), flavor="Probe", ordered=True)


def test_normalize_field_name_sequence_reads_a_simple_lazy_list_as_the_list() -> None:
    """A ``SimpleLazyObject`` over a list is that list, never a text atom."""
    assert normalize_field_name_sequence(
        SimpleLazyObject(lambda: ["name"]),
        flavor="Probe",
        ordered=True,
    ) == ("name",)


def test_resolve_set_meta_fields_promotes_the_alias_on_a_meta_class() -> None:
    """A class Meta supplying only ``filter_fields`` resolves through the synonym."""
    alias = {"code": ["exact"]}

    class Meta:
        filter_fields = alias

    assert resolve_set_meta_fields(Meta, fields_alias=FILTERSET_FIELDS_ALIAS) == (alias, True)


def test_resolve_set_meta_fields_fields_wins_over_the_alias() -> None:
    """``fields`` wins over ``filter_fields``; ``from_alias`` is False."""

    class Both:
        fields = ["name"]
        filter_fields = ["other"]

    assert resolve_set_meta_fields(Both, fields_alias=FILTERSET_FIELDS_ALIAS) == (["name"], False)


def test_resolve_set_meta_fields_none_source_and_no_alias_family() -> None:
    """``None`` source and the order-side ``fields_alias=None`` are no-ops."""
    assert resolve_set_meta_fields(None, fields_alias=FILTERSET_FIELDS_ALIAS) == (None, False)

    class AliasOnly:
        filter_fields = ["name"]

    assert resolve_set_meta_fields(AliasOnly, fields_alias=None) == (None, False)


def test_set_metaclasses_share_the_fields_alias_owner() -> None:
    """Both set families promote and read ``Meta.fields`` through one rule."""
    assert module_binding(filter_sets, "FILTERSET_FIELDS_ALIAS") is FILTERSET_FIELDS_ALIAS
    assert module_binding(filter_sets, "promote_set_meta_fields") is promote_set_meta_fields
    assert module_binding(order_sets, "read_set_meta_fields") is read_set_meta_fields


def test_promote_set_meta_fields_writes_the_alias_onto_class_meta() -> None:
    """Class Meta gets ``.fields``; the consumer's alias attribute stays."""

    class Meta:
        filter_fields = ["code"]
        fields: ClassVar[list[str]]

    assert promote_set_meta_fields(Meta, fields_alias=FILTERSET_FIELDS_ALIAS) == ["code"]
    assert Meta.fields == ["code"]
    assert Meta.filter_fields == ["code"]


@pytest.mark.parametrize(
    "invalid_meta",
    [
        123,
        "string",
        [1, 2, 3],
        (1, 2),
        lambda: None,
    ],
)
def test_reject_unknown_meta_keys_rejects_non_class_meta(invalid_meta: object) -> None:
    """reject_unknown_meta_keys raises ConfigurationError if meta is not a class."""
    with pytest.raises(ConfigurationError, match=r"TestMutation\.Meta must be a class; got "):
        reject_unknown_meta_keys("TestMutation", invalid_meta, frozenset())


def test_read_set_meta_fields_canonicalizes_sets_without_mutating_source() -> None:
    """Expansion reads process-stable order; class Meta keeps the original set."""
    names = scrambled(set, _BOOK_NAMES)
    lookups = scrambled(set, NAME_LOOKUPS)
    snapshot = (set(names), set(lookups))

    class Meta:
        fields = names

    assert read_set_meta_fields(Meta) == canonical_order(names)
    assert Meta.fields is names

    class LookupMeta:
        fields = {"name": lookups}

    assert read_set_meta_fields(LookupMeta) == {"name": canonical_order(lookups)}
    assert LookupMeta.fields["name"] is lookups
    assert (names, lookups) == snapshot
    assert read_set_meta_fields(None) is None


class _Names(Collection[object]):
    """A project ``Collection`` of field names: re-readable, with no base slot to read."""

    def __init__(self, *names: object) -> None:
        super().__init__()
        self._names = names

    @override
    def __iter__(self) -> Iterator[object]:
        return iter(self._names)

    @override
    def __len__(self) -> int:
        return len(self._names)

    @override
    def __contains__(self, item: object) -> bool:
        return item in self._names


class _NameList(list[object]):
    """A ``list`` subclass declaration."""


def _plain_text_only(value: object) -> bool:
    """Whether every ``str`` reachable in ``value`` (keys, members, lookups) is exactly ``str``."""
    if isinstance(value, str):
        return type(value) is str
    if is_dict(value):
        return all(
            _plain_text_only(key) and _plain_text_only(lookups)
            for key, lookups in base_container_values(value)
        )
    if is_list(value) or is_tuple(value) or is_set_or_frozenset(value):
        return all(_plain_text_only(member) for member in base_container_values(value))
    if isinstance(value, _PlainNames):
        return all(_plain_text_only(member) for member in value)
    return True


_PlainShape = tuple[Callable[[Callable[[str], str]], object], object]

#: Declarations whose plain copy is a built-in value equal to the expected one.
_BUILT_IN_SHAPES: dict[str, _PlainShape] = {
    "name": (lambda n: n("title"), "title"),
    "top-level __all__": (lambda n: n("__all__"), "__all__"),
    "list": (lambda n: [n("title"), "isbn"], ["title", "isbn"]),
    "list subclass": (lambda n: _NameList([n("title")]), ["title"]),
    "tuple": (lambda n: (n("title"), "isbn"), ("title", "isbn")),
    "set": (lambda n: {n("title"), "isbn"}, {"title", "isbn"}),
    "frozenset": (lambda n: frozenset({n("title")}), frozenset({"title"})),
    "non-str member": (lambda n: [n("title"), None], ["title", None]),
}

#: Lookup-bag declarations, whose plain copy also keeps the declaration's key order.
_LOOKUP_BAG_SHAPES: dict[str, _PlainShape] = {
    "dict key": (
        lambda n: {"isbn": ["exact"], n("title"): ["exact", "icontains"]},
        {"isbn": ["exact"], "title": ["exact", "icontains"]},
    ),
    "dict lookup value": (lambda n: {"title": [n("icontains")]}, {"title": ["icontains"]}),
    "dict per-field __all__": (lambda n: {"title": n("__all__")}, {"title": "__all__"}),
}

#: Views and project collections, whose plain copy is an ordered re-readable collection.
_RE_READABLE_SHAPES: dict[str, tuple[Callable[[Callable[[str], str]], object], list[str]]] = {
    "dict_keys": (lambda n: {n("title"): None}.keys(), ["title"]),
    "custom Collection": (lambda n: _Names(n("title"), "isbn"), ["title", "isbn"]),
}

_PLAIN_SHAPES: dict[str, tuple[Callable[[Callable[[str], str]], object], object]] = {
    **_BUILT_IN_SHAPES,
    **_LOOKUP_BAG_SHAPES,
    **_RE_READABLE_SHAPES,
}


@pytest.mark.parametrize("kind", STR_SUBCLASS_KINDS)
@pytest.mark.parametrize("shape", list(_BUILT_IN_SHAPES))
def test_plain_set_meta_fields_reads_every_str_subclass_name_as_plain_text(
    shape: str,
    kind: str,
) -> None:
    """Every name a set-family declaration can hold comes back as the plain ``str`` it spells.

    The container keeps its built-in kind (a ``list`` subclass becomes a ``list``), a
    non-``str`` member passes through, and no dunder of the subclass runs on the way.
    A lookup-bag ``dict`` and a view or project ``Collection`` are their own rows
    (``test_plain_set_meta_fields_keeps_a_lookup_bags_key_order`` and
    ``test_plain_set_meta_fields_reads_a_view_or_collection_as_an_ordered_re_readable_copy``).
    """
    calls: list[str] = []
    build, expected = _BUILT_IN_SHAPES[shape]
    declaration = build(lambda text: str_subclass_name(kind, text, calls))
    calls.clear()

    plain = plain_set_meta_fields(declaration)

    assert calls == []
    assert _plain_text_only(plain)
    assert type(plain) is type(expected)
    assert plain == expected


@pytest.mark.parametrize("kind", STR_SUBCLASS_KINDS)
@pytest.mark.parametrize("shape", list(_LOOKUP_BAG_SHAPES))
def test_plain_set_meta_fields_keeps_a_lookup_bags_key_order(shape: str, kind: str) -> None:
    """A lookup-bag ``dict`` naming a ``str`` subclass comes back as a plain ``dict`` in key order.

    Its keys and lookups are the plain ``str`` they spell, and no dunder of the subclass
    runs on the way.
    """
    calls: list[str] = []
    build, expected = _LOOKUP_BAG_SHAPES[shape]
    declaration = build(lambda text: str_subclass_name(kind, text, calls))
    calls.clear()

    plain = plain_set_meta_fields(declaration)

    assert calls == []
    assert _plain_text_only(plain)
    assert type(plain) is type(expected)
    assert plain == expected
    assert list(base_container_values(plain)) == list(base_container_values(expected))


@pytest.mark.parametrize("kind", STR_SUBCLASS_KINDS)
@pytest.mark.parametrize("shape", list(_RE_READABLE_SHAPES))
def test_plain_set_meta_fields_reads_a_view_or_collection_as_an_ordered_re_readable_copy(
    shape: str,
    kind: str,
) -> None:
    """A view or project ``Collection`` naming a ``str`` subclass comes back as a plain copy.

    No base slot rebuilds it, so the copy is an ordered, re-readable collection that is,
    like the declaration, no ``list`` / ``tuple`` / ``set``; its names are the plain
    ``str`` they spell, and no dunder of the subclass runs on the way.
    """
    calls: list[str] = []
    build, expected_members = _RE_READABLE_SHAPES[shape]
    declaration = build(lambda text: str_subclass_name(kind, text, calls))
    calls.clear()

    plain = plain_set_meta_fields(declaration)

    assert calls == []
    assert _plain_text_only(plain)
    assert type(plain) is _PlainNames
    copy = require_instance(plain, _PlainNames)
    assert list(copy) == expected_members
    assert list(copy) == expected_members
    assert is_re_readable_field_declaration(copy)


@pytest.mark.parametrize("shape", list(_PLAIN_SHAPES))
def test_plain_set_meta_fields_returns_a_plain_declaration_as_the_same_object(shape: str) -> None:
    """A declaration holding no ``str`` subclass is returned unchanged, by identity."""
    build, _expected = _PLAIN_SHAPES[shape]
    declaration = build(str)
    assert plain_set_meta_fields(declaration) is declaration


@pytest.mark.parametrize(
    "declaration",
    [
        None,
        b"title",
        (name for name in ["title"]),
        {"title": None},
    ],
    ids=[
        "None",
        "bytes",
        "one-shot iterator",
        "lookup-less dict",
    ],
)
def test_plain_set_meta_fields_passes_other_values_through(declaration: object) -> None:
    """A value that names nothing through a ``str`` subclass is left for each family's own gate."""
    assert plain_set_meta_fields(declaration) is declaration


@pytest.mark.parametrize("kind", STR_SUBCLASS_KINDS)
def test_read_set_meta_fields_orders_a_str_subclass_set_as_the_plain_names(kind: str) -> None:
    """A ``set`` declaration holding a ``str`` subclass sorts exactly as the plain names would."""
    calls: list[str] = []

    class Meta:
        fields = {str_subclass_name(kind, "title", calls), "subtitle", "isbn"}

    calls.clear()
    names = read_set_meta_fields(Meta)

    assert calls == []
    assert names == read_set_meta_fields(
        type("PlainMeta", (), {"fields": {"title", "subtitle", "isbn"}}),
    )
    assert _plain_text_only(names)


_LAZY_SHAPES: dict[str, tuple[Callable[[], Collection[object]], object]] = {
    "list": (lambda: ["title", "isbn"], ["title", "isbn"]),
    "tuple": (lambda: ("title", "isbn"), ("title", "isbn")),
    "set": (lambda: {"title", "isbn"}, {"title", "isbn"}),
    "frozenset": (lambda: frozenset({"title"}), frozenset({"title"})),
    "str-enum member": (lambda: [STR_ENUM("Names", {"TITLE": "title"})["TITLE"]], ["title"]),
    "top-level __all__": (lambda: "__all__", "__all__"),
    "nested lazy": (lambda: SimpleLazyObject(lambda: ["title"]), ["title"]),
}

#: Lazy lookup bags: the target, the plain dict it stands for and each key's lookup kind.
_LAZY_LOOKUP_BAG_SHAPES: dict[
    str,
    tuple[Callable[[], Collection[object]], dict[str, list[str]], dict[str, type]],
] = {
    "dict": (
        lambda: {"title": ["exact", "icontains"]},
        {"title": ["exact", "icontains"]},
        {"title": list},
    ),
    "dict with lazy lookups": (
        lambda: {"title": SimpleLazyObject(lambda: ["exact"])},
        {"title": ["exact"]},
        {"title": list},
    ),
}


@pytest.mark.parametrize("set_up", [False, True], ids=["unevaluated", "evaluated"])
@pytest.mark.parametrize("shape", list(_LAZY_SHAPES))
def test_plain_set_meta_fields_reads_a_lazy_declaration_as_the_object_it_stands_for(
    shape: str,
    *,
    set_up: bool,
) -> None:
    """A ``SimpleLazyObject`` declaration comes back as its target's own kind, names as plain text.

    The proxy passes the container ``isinstance`` tests its target passes, but no
    base slot reads it, so the result is the target (or its plain copy) and never
    the proxy, whether or not the proxy was evaluated (by ``len()``, which reads its
    target) before the read.
    """
    target, expected = _LAZY_SHAPES[shape]
    lazy = SimpleLazyObject(target)
    if set_up:
        _ = len(lazy)

    plain = plain_set_meta_fields(lazy)

    assert type(plain) is type(expected)
    assert plain == expected
    assert _plain_text_only(plain)


@pytest.mark.parametrize("set_up", [False, True], ids=["unevaluated", "evaluated"])
@pytest.mark.parametrize("shape", list(_LAZY_LOOKUP_BAG_SHAPES))
def test_plain_set_meta_fields_reads_a_lazy_lookup_bag_as_a_dict_of_lookup_lists(
    shape: str,
    *,
    set_up: bool,
) -> None:
    """A ``SimpleLazyObject`` lookup bag comes back as a plain ``dict`` whose lookups are lists.

    A lazy lookup list inside it is read as its target too, never left a proxy that
    merely compares equal to one, whether or not the outer proxy was evaluated before
    the read.
    """
    target, expected, lookup_kinds = _LAZY_LOOKUP_BAG_SHAPES[shape]
    lazy = SimpleLazyObject(target)
    if set_up:
        _ = len(lazy)

    plain = plain_set_meta_fields(lazy)

    lookup_bag = require(plain, is_dict)
    assert type(lookup_bag) is dict
    assert lookup_bag == expected
    assert _plain_text_only(lookup_bag)
    assert {
        key: type(lookups) for key, lookups in base_container_values(lookup_bag)
    } == lookup_kinds


# The stubs make ``LazyObject`` generic; the runtime class takes no subscript.
if TYPE_CHECKING:
    _LazyNamesBase = LazyObject[list[str]]
else:
    _LazyNamesBase = LazyObject


class _LazyFieldNames(_LazyNamesBase):
    """A project ``LazyObject`` subclass whose own ``_setup`` builds the declaration."""

    def _setup(self) -> None:
        self._wrapped = ["title", "isbn"]


def test_plain_set_meta_fields_reads_a_custom_lazy_object_as_the_object_it_stands_for() -> None:
    """Any ``LazyObject`` subclass, not only ``SimpleLazyObject``, is read as its target."""
    plain = plain_set_meta_fields(_LazyFieldNames())

    assert type(plain) is list
    assert plain == ["title", "isbn"]


def test_plain_set_meta_fields_never_evaluates_a_lazy_string() -> None:
    """A lazy translation string is a text atom: it comes back as itself, never evaluated.

    Its proxy forwards the ``str`` protocol, so a walk would evaluate it and read
    characters; the family gate (``sets_mixins.py::require_field_names``)
    refuses it as a bare string after this read.
    """
    evaluations: list[str] = []

    def _spell() -> str:
        evaluations.append("title")
        return "title"

    declaration = lazy(_spell, str)()

    assert plain_set_meta_fields(declaration) is declaration
    assert evaluations == []


# ---------------------------------------------------------------------------
# The shared ``Meta.fields`` re-readability gate
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "shape",
    [
        "list",
        "tuple",
        "set",
        "frozenset",
        "mapping",
        "keys",
        "values",
        "range",
        "project",
    ],
)
def test_re_readable_gate_accepts_every_sized_collection(shape: str) -> None:
    """The contract is ``Collection``, not a hardcoded builtin allow-list.

    A consumer legitimately computes ``Meta.fields`` from a mapping
    (``spec.keys()`` / ``spec.values()``), from a ``range``, or from a project
    container of their own: all of those hold their members, so the expansion
    re-runs to the same field names. Pinning the accepted set to
    ``(dict, list, tuple, set, frozenset)`` would reject them for a property they
    have. Class-creation only; a request never sees the declaration object.
    """

    class _NameSet:
        """A minimal ``Collection`` that is none of the builtin containers."""

        def __init__(self, *names: str) -> None:
            self._names = names

        def __iter__(self) -> Iterator[str]:
            return iter(self._names)

        def __len__(self) -> int:
            return len(self._names)

        def __contains__(self, item: object) -> bool:
            return item in self._names

    accepted: dict[str, object] = {
        "list": ["code"],
        "tuple": ("code",),
        "set": {"code"},
        "frozenset": frozenset({"code"}),
        "mapping": {"code": ["exact"]},
        "keys": {"code": ["exact"]}.keys(),
        "values": {"exact": "code"}.values(),
        "range": range(3),
        "project": _NameSet("code"),
    }
    assert is_re_readable_field_declaration(accepted[shape]) is True


@pytest.mark.parametrize(
    "shape",
    [
        "generator",
        "iterator",
        "map",
        "text",
        "lazy-text",
        "bytes",
        "bytearray",
        "memoryview",
        "int",
        "object",
        "none",
    ],
)
def test_re_readable_gate_rejects_one_shot_and_text_atoms(shape: str) -> None:
    """The predicate returns false for text atoms, one-shot iterables and non-collections."""
    rejected: dict[str, object] = {
        "generator": (name for name in ["code"]),
        "iterator": iter(["code"]),
        "map": map(str, ["code"]),
        "text": "code",
        "lazy-text": gettext_lazy("code"),
        "bytes": b"code",
        "bytearray": bytearray(b"code"),
        "memoryview": memoryview(b"code"),
        "int": 123,
        "object": object(),
        "none": None,
    }
    assert is_re_readable_field_declaration(rejected[shape]) is False


def test_re_readable_gate_never_iterates_the_declaration() -> None:
    """The gate is structural, so a hostile ``__iter__`` is never entered.

    An object defining only ``__iter__`` is not a ``Collection``, so it is
    rejected before the walk and its body cannot raise into class creation.
    """

    class _Boom:
        def __iter__(self) -> NoReturn:
            raise RuntimeError("boom")  # never entered

    assert is_re_readable_field_declaration(_Boom()) is False


@pytest.mark.parametrize("escape", [RuntimeError, KeyboardInterrupt])
def test_re_readable_gate_rejects_a_value_whose_class_read_raises(
    escape: type[BaseException],
) -> None:
    """A ``__class__`` that raises is "not a container", so the typed rejection can name it."""
    assert is_re_readable_field_declaration(ClassReadRaises(escape)) is False


@pytest.mark.parametrize("claimed", [Collection, list])
def test_re_readable_gate_rejects_a_value_whose_class_claims_a_collection(claimed: type) -> None:
    """A ``__class__`` claiming a ``Collection`` is not believed: the real class answers."""
    assert is_re_readable_field_declaration(ClaimsClass(claimed)) is False


#: Each write flavor's shape-build cache: its module, the cache's name and its clear's name.
_SHAPE_BUILD_CACHES = {
    "mutation": (mutation_sets, "_shape_build_cache", "clear_mutation_shape_build_cache"),
    "form": (form_sets, "_form_shape_build_cache", "clear_form_shape_build_cache"),
    "serializer": (
        ser_inputs,
        "_serializer_shape_build_cache",
        "clear_serializer_shape_build_cache",
    ),
}


@pytest.mark.parametrize("flavor", list(_SHAPE_BUILD_CACHES))
def test_each_write_flavor_shape_build_cache_empties_on_its_clear(flavor: str) -> None:
    """Each flavor's shape cache is a dict its own clear empties."""
    module, cache_name, clear_name = _SHAPE_BUILD_CACHES[flavor]
    cache = require(module_binding(module, cache_name), is_dict)
    clear = module_binding(module, clear_name)
    assert callable(clear)
    cache["probe"] = object()
    _ = clear()
    assert cache == {}


def test_registry_clear_empties_every_write_flavor_shape_build_cache() -> None:
    """The three flavors' shape caches are three dicts, every one emptied by ``registry.clear()``."""
    caches = {
        flavor: require(module_binding(module, cache_name), is_dict)
        for flavor, (module, cache_name, _clear_name) in _SHAPE_BUILD_CACHES.items()
    }
    for cache in caches.values():
        cache["probe"] = object()
    assert len({id(cache) for cache in caches.values()}) == len(caches)
    registry.clear()
    assert caches == {"mutation": {}, "form": {}, "serializer": {}}


def test_get_or_store_shape_build_stores_on_miss_and_reuses_on_hit() -> None:
    """A miss stores ``factory()``; a later hit returns it without calling factory again."""
    cache: dict[str, str] = {}
    calls: list[int] = []

    def factory() -> str:
        calls.append(1)
        return "built"

    assert get_or_store_shape_build(cache, "k", factory) == "built"
    assert get_or_store_shape_build(cache, "k", factory) == "built"
    assert calls == [1]
    assert cache["k"] == "built"


def test_write_flavor_shape_caches_share_get_or_store_owner() -> None:
    """Model bind, form build, and serializer dedupe import one get-or-store."""
    assert module_binding(mutation_sets, "get_or_store_shape_build") is get_or_store_shape_build
    assert module_binding(form_sets, "get_or_store_shape_build") is get_or_store_shape_build
    assert module_binding(ser_inputs, "get_or_store_shape_build") is get_or_store_shape_build


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("a_b", "ab"),
        ("field_2", "field2"),
        ("field2_x", "field2x"),
        ("fooBar", "foobar"),
        ("_foo", "x_foo"),
    ],
    ids=[
        "underscore",
        "digit-underscore",
        "after-digit",
        "camel-case",
        "leading-underscore",
    ],
)
def test_pascalize_token_is_injective_across_legal_field_name_boundaries(
    left: str,
    right: str,
) -> None:
    """Underscore, digit, and case distinctions survive without interior capitals."""
    assert pascalize_token("") == ""
    assert pascalize_token("is_private") == "Is_uprivate"
    assert pascalize_token("category") == "Category"
    assert pascalize_token("a_b") == "A_ub"
    assert pascalize_token("field2") == "Field2"
    assert pascalize_token("field_2") == "Field_u2"
    assert pascalize_token("Foo") == "X_hfoo"
    assert pascalize_token("2fa") == "X_d2fa"
    assert pascalize_token("\N{LATIN SMALL LETTER E WITH ACUTE}x") == "X_ze9_x"
    assert pascalize_token("a\N{LATIN SMALL LETTER E WITH ACUTE}") == "A_xe9_"
    assert pascalize_token(left) != pascalize_token(right)


def test_name_set_input_type_name_canonical_and_narrowed() -> None:
    """Full name-set shapes take ``<Base>Input`` / ``PartialInput``; a narrowing is tokenized."""
    full = ("name", "category")
    assert (
        name_set_input_type_name(
            "Item",
            is_partial=False,
            effective_field_names=full,
            full_field_names=full,
        )
        == "ItemInput"
    )
    assert (
        name_set_input_type_name(
            "Item",
            is_partial=True,
            effective_field_names=full,
            full_field_names=full,
        )
        == "ItemPartialInput"
    )
    assert (
        name_set_input_type_name(
            "Item",
            is_partial=False,
            effective_field_names=("name",),
            full_field_names=full,
        )
        == "ItemNameInput"
    )
    # Set identity: the narrowed name is independent of declaration order.
    assert name_set_input_type_name(
        "Item",
        is_partial=False,
        effective_field_names=("name", "other"),
        full_field_names=full,
    ) == name_set_input_type_name(
        "Item",
        is_partial=False,
        effective_field_names=("other", "name"),
        full_field_names=full,
    )


def test_name_set_input_type_name_token_boundaries_do_not_collide() -> None:
    """Sorted ``pascalize_token`` concatenation stays uniquely decomposable."""
    full = ("other",)
    left = name_set_input_type_name(
        "Item",
        is_partial=False,
        effective_field_names=("a_b", "c"),
        full_field_names=full,
    )
    right = name_set_input_type_name(
        "Item",
        is_partial=False,
        effective_field_names=("a", "b_c"),
        full_field_names=full,
    )
    assert left != right
    assert left == "ItemA_ubCInput"
    assert right == "ItemAB_ucInput"


def test_generated_input_type_name_refuses_names_outside_graphql_grammar() -> None:
    """An assembled write-input name GraphQL cannot publish is refused naming its base.

    The base is a declaration ``__name__`` (model, form or serializer class)
    the shape tokens cannot repair: they are ASCII-safe by construction, so
    only the base can put the assembled name outside the grammar. Without the
    refusal it escapes schema construction as a raw ``GraphQLError``.
    """
    with pytest.raises(ConfigurationError) as raised:
        _ = generated_input_type_name(
            "Caf\u00e9Probe",
            is_partial=False,
            is_full_shape=True,
            token="",
        )
    assert str(raised.value) == (
        "Generated input type name for Caf\u00e9Probe must be a valid GraphQL name; "
        "got 'Caf\u00e9ProbeInput'."
    )
    with pytest.raises(ConfigurationError) as raised:
        _ = generated_input_type_name(
            "Caf\u00e9Probe",
            is_partial=True,
            is_full_shape=False,
            token="Name",
        )
    assert str(raised.value) == (
        "Generated input type name for Caf\u00e9Probe must be a valid GraphQL name; "
        "got 'Caf\u00e9ProbeNamePartialInput'."
    )
    with pytest.raises(ConfigurationError) as raised:
        _ = generated_input_type_name("__Probe", is_partial=False, is_full_shape=True, token="")
    assert str(raised.value) == (
        "Generated input type name for __Probe must be a valid GraphQL name; got '__ProbeInput'."
    )
    with pytest.raises(ConfigurationError) as raised:
        _ = name_set_input_type_name(
            "Caf\u00e9Probe",
            is_partial=False,
            effective_field_names=("name",),
            full_field_names=("name",),
        )
    assert str(raised.value) == (
        "Generated input type name for Caf\u00e9Probe must be a valid GraphQL name; "
        "got 'Caf\u00e9ProbeInput'."
    )
    # ASCII shapes are byte-identical to the unvalidated assembly.
    assert (
        generated_input_type_name("PlainProbe", is_partial=False, is_full_shape=True, token="")
        == "PlainProbeInput"
    )
    assert (
        generated_input_type_name("PlainProbe", is_partial=True, is_full_shape=True, token="")
        == "PlainProbePartialInput"
    )
    assert (
        generated_input_type_name(
            "PlainProbe",
            is_partial=False,
            is_full_shape=False,
            token="Name",
        )
        == "PlainProbeNameInput"
    )


@dataclass(frozen=True)
class _CollisionSpec:
    """The naming record the collision walker reads, plus the target and source it is asked for."""

    input_attr: str
    target_name: str
    source: str


def test_input_collision_walker_reports_shared_write_sources() -> None:
    """The optional source axis detects two distinct fields writing one attribute."""
    specs = [
        _CollisionSpec(
            input_attr="name",
            target_name="name",
            source="name",
        ),
        _CollisionSpec(
            input_attr="alias",
            target_name="alias",
            source="name",
        ),
    ]

    messages = list(
        iter_input_field_collisions(
            specs,
            sources=GeneratedFieldSources(
                subject="Probe",
                field_noun="fields",
                rename_clause="Rename one",
                members={},
            ),
            name_of=lambda spec: spec.target_name,
            source_of=lambda spec: spec.source,
        ),
    )

    assert len(messages) == 1
    assert "'name' and 'alias' sharing one source 'name'" in messages[0]


def test_optional_field_kwargs_defaults_none_and_names_only_a_keyword_escape() -> None:
    """Only a keyword escape carries ``name=``; the schema's converter names the rest."""
    assert optional_field_kwargs() == {"default": None}
    assert optional_field_kwargs("in") == {"default": None, "name": "in"}


def test_optional_input_field_widens_per_flag_and_never_names() -> None:
    """A widened field is ``T | None`` defaulting to ``UNSET``; neither carries ``name=``."""
    annotation, kwargs = optional_input_field(int, widen=True)
    assert annotation == (int | None)
    assert kwargs == {"default": UNSET}

    annotation, kwargs = optional_input_field(str, widen=False)
    assert annotation is str
    assert kwargs == {}


@pytest.mark.parametrize(
    "python_attr",
    [
        "category_id",
        "field_2",
        "is_null",
        "in_",
        "title",
    ],
)
def test_predicted_input_field_name_is_the_default_converters_name(python_attr: str) -> None:
    """The bind-time prediction is Strawberry's default ``NameConverter`` answer."""
    assert predicted_input_field_name(python_attr) == NameConverter().apply_naming_config(
        python_attr,
    )


def test_build_strawberry_input_class_rejects_empty_specs_with_the_callers_remedy() -> None:
    """The zero-field guard lives at the construction site, not only at its callers.

    Strawberry rejects an empty input object at ``Schema(...)`` build with a raw
    ``ValueError`` naming the GENERATED type, which tells a consumer nothing
    about the class they wrote. A caller that knows the better remedy supplies
    it; one that does not is unaffected, because
    ``mutations/inputs.py`` legitimately builds an empty generated REMAINDER
    when a consumer ``input_class`` supplies the fields.
    """
    with pytest.raises(ConfigurationError, match="remedy from the caller"):
        build_strawberry_input_class(
            "EmptyInputType",
            [],
            empty_message="EmptyInputType has no fields; here is the remedy from the caller.",
        )

    # No message: the empty build is permitted, for the merged-override caller.
    built = build_strawberry_input_class("EmptyMergedInputType", [])
    assert built.__name__ == "EmptyMergedInputType"


@pytest.mark.parametrize(
    "attr",
    [
        "a-b",
        "9lead",
        "with space",
        "",
    ],
    ids=[
        "dash",
        "digit",
        "space",
        "empty",
    ],
)
def test_build_strawberry_input_class_rejects_nonidentifier_attrs(attr: str) -> None:
    """A non-identifier attr refuses typed at the construction site.

    The dataclass ``__init__`` source renders each attr as a parameter, so a
    name like ``a-b`` (a dynamic model field, an override-published set key)
    detonated as a raw ``SyntaxError`` naming neither the field nor the
    generated type, beside the duplicate and keyword refusals the builder
    already owns.
    """
    with pytest.raises(ConfigurationError, match="not a valid identifier"):
        build_strawberry_input_class("BadAttrInputType", [(attr, int, {})])


def test_emit_rejects_flatten_collision_between_traversal_and_declared_member() -> None:
    """``a__b`` (a relation traversal) flattens onto the declared member ``a_b``."""

    class _ProbeSet(ClassBasedTypeNameMixin):
        __qualname__ = "_ProbeSet"

    with pytest.raises(ConfigurationError, match="both generate the input attribute 'a_b'"):
        emit_set_input_field_triples(
            _ProbeSet,
            [("a_b", object()), ("a__b", object())],
            related_of=lambda _t, _e: None,
            leaf_of=lambda _t, _pa, _e: (int | None, _t),
            module_path=__name__,
            field_specs={},
        )


def test_emit_stages_field_specs_atomically_across_a_clean_walk_then_collision() -> None:
    """``field_specs`` rows commit only after the WHOLE set walks clean.

    Writing provenance rows as each field is emitted left the family table
    half-populated when a later member collided -- a schema build that failed
    loud but not cleanly. The staged batch is dropped on the collision, so
    rows emitted by earlier clean members do not survive either.
    """

    class _ProbeSet(ClassBasedTypeNameMixin):
        __qualname__ = "_ProbeSet"

    def _emit(
        entries: list[tuple[str, object]],
        field_specs: dict[tuple[type, str], GeneratedInputFieldSpec],
    ) -> list[tuple[str, object, dict[str, object]]]:
        return emit_set_input_field_triples(
            _ProbeSet,
            entries,
            related_of=lambda _t, _e: None,
            leaf_of=lambda _t, _pa, _e: (int | None, _t),
            module_path=__name__,
            field_specs=field_specs,
        )

    # A collision on the FIRST colliding pair commits nothing.
    collision: dict[tuple[type, str], GeneratedInputFieldSpec] = {}
    with pytest.raises(ConfigurationError, match="both generate the input attribute"):
        _emit([("a_b", object()), ("a__b", object())], collision)
    assert collision == {}

    # Clean members that emit BEFORE the late colliding member drop too.
    late: dict[tuple[type, str], GeneratedInputFieldSpec] = {}
    with pytest.raises(ConfigurationError, match="both generate the input attribute"):
        _emit([("a_b", object()), ("b", object()), ("a__b", object())], late)
    assert late == {}

    # The clean walk still commits every row.
    clean: dict[tuple[type, str], GeneratedInputFieldSpec] = {}
    triples = _emit([("a_b", object()), ("b", object())], clean)
    assert [triple[0] for triple in triples] == ["a_b", "b"]
    assert set(clean) == {(_ProbeSet, "a_b"), (_ProbeSet, "b")}


def _narrow_probe_basis(
    basis: dict[str, int],
    *,
    fields: tuple[str, ...] | None = None,
    exclude: tuple[str, ...] | None = None,
    fields_ordered: bool = True,
    row_identity: Collection[str] = (),
) -> list[str]:
    """Narrow ``basis`` through the shared spine under the probe flavor's message knobs."""
    return list(
        resolve_effective_fields(
            basis,
            fields=fields,
            exclude=exclude,
            subject="Probe for Row",
            seq_flavor="Probe",
            unknown_noun="unknown field(s)",
            empty_message="Probe input for Row has no fields",
            fields_ordered=fields_ordered,
            row_identity=row_identity,
        ),
    )


def test_resolve_effective_fields_keeps_the_declared_order_only_when_ordered() -> None:
    """``fields_ordered`` keeps the declared order; without it the basis orders the selection."""
    basis = {"key": 1, "name": 2, "note": 3}
    declared = ("note", "key")

    assert _narrow_probe_basis(basis, fields=declared) == ["note", "key"]
    assert _narrow_probe_basis(basis, fields=declared, fields_ordered=False) == ["key", "note"]


def test_resolve_effective_fields_leaves_the_row_identity_out_of_the_basis() -> None:
    """The row identity is no member of the basis an update input narrows.

    The un-narrowed set drops it; ``exclude`` naming it is accepted as the no-op it
    states; ``fields`` naming it is the targeted refusal; a basis holding only the
    identity is the empty-input error. With no identity the same name is an ordinary
    basis member.
    """
    basis = {"key": 1, "name": 2, "note": 3}
    identity = frozenset({"key"})

    assert _narrow_probe_basis(basis, row_identity=identity) == ["name", "note"]
    assert _narrow_probe_basis(basis, exclude=("key", "note"), row_identity=identity) == ["name"]
    assert _narrow_probe_basis(basis, fields=("key",)) == ["key"]
    with pytest.raises(
        ConfigurationError,
        match=re.escape(
            "Probe for Row declares `fields` naming ['key'], which write(s) the row's primary "
            "key. An update input never carries the primary key: the mutation's `id` argument "
            "names the row it writes. Remove it from `fields`.",
        ),
    ):
        _narrow_probe_basis(basis, fields=("name", "key"), row_identity=identity)
    with pytest.raises(ConfigurationError, match="Probe input for Row has no fields"):
        _narrow_probe_basis({"key": 1}, row_identity=identity)


# ---------------------------------------------------------------------------
# Generated type-name claims
# ---------------------------------------------------------------------------


@pytest.fixture
def fresh_type_name_claims() -> Iterator[None]:
    """Run a test against an empty claim ledger, and leave it empty."""
    _type_name_claims.clear()
    yield
    _type_name_claims.clear()


def _claimed_input(annotation: object, owner: str) -> type[object]:
    """Build a generated ``XIn`` input whose one field ``v`` has ``annotation``, and claim it."""
    built = build_strawberry_input_class("XIn", [("v", annotation, {})])
    claim_generated_type_name(built, owner=owner)
    return built


def _sdl_of(*types: type[object]) -> str:
    """Return the SDL of a schema serving ``types`` beside a one-field query."""

    @strawberry.type
    class Query:
        ok: int

    return str(strawberry.Schema(query=Query, types=list(types)))


@pytest.mark.usefixtures("fresh_type_name_claims")
def test_a_claim_names_each_field_shape_and_joins_the_shape_it_matches() -> None:
    """A second shape takes its own identity; a later class joins the shape it matches.

    Classes of one shape share one identity, so a schema serving them merges them into
    one type; classes of two shapes cannot share a schema.
    """
    text = _claimed_input(str, "the first declaration")
    number = _claimed_input(int, "the second declaration")
    other_number = _claimed_input(int, "the third declaration")

    assert [cls.__qualname__ for cls in (text, number, other_number)] == [
        "XIn",
        "XIn[1]",
        "XIn[1]",
    ]
    assert "input XIn {\n  v: Int!\n}" in _sdl_of(number, other_number)
    assert "input XIn {\n  v: String!\n}" in _sdl_of(text, text)
    with pytest.raises(DuplicatedTypeName):
        _sdl_of(text, number)


@strawberry.input(name="XIn")
class _ConsumerInput:
    v: str


class _PlainClass:
    v: str


@pytest.mark.usefixtures("fresh_type_name_claims")
@pytest.mark.parametrize(
    "cls",
    [
        pytest.param(_ConsumerInput, id="consumer-input"),
        pytest.param(_PlainClass, id="not-a-strawberry-type"),
    ],
)
def test_a_claim_skips_a_class_utils_inputs_did_not_build(cls: type[object]) -> None:
    """A class of its own module and qualname is not merged by name, so nothing is claimed."""
    claim_generated_type_name(cls, owner="a consumer declaration")
    assert _type_name_claims == {}
    assert generated_type_name_collision(cls, _claimed_input(int, "a generated input")) is None


@pytest.mark.usefixtures("fresh_type_name_claims")
def test_the_claim_ledger_empties_with_the_registry() -> None:
    """The full registry reset starts with no name claimed."""
    _claimed_input(int, "a generated input")
    assert _type_name_claims
    registry.clear()
    assert _type_name_claims == {}


def _finalize_twice_around_a_phase_3_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, type[object]]:
    """Mint ``BookFilterSetCodeFilterInputType`` three times, the third set rebuilt by a rerun.

    ``BookFilter.set_code`` (an ``exact`` bag) and ``BookFilterSet.code`` (an
    ``iContains`` bag) belong to types the first pass finalizes; the set named
    ``Book`` (an ``iContains`` bag through ``filter_set_code``) belongs to a type whose
    decoration fails, so the rerun rebuilds it while the other two keep their classes.
    Returns each set's root input by the set's role.
    """

    class BookFilter(FilterSet):
        set_code = CharFilter(field_name="name")

        class Meta:
            model = library_models.Branch
            fields = []

    class BookFilterSet(FilterSet):
        code = CharFilter(field_name="code", lookup_expr="icontains")

        class Meta:
            model = library_models.Shelf
            fields = []

    class Book(FilterSet):
        filter_set_code = CharFilter(field_name="title", lookup_expr="icontains")

        class Meta:
            model = library_models.Book
            fields = []

    class BranchNode(DjangoType):
        class Meta:
            model = library_models.Branch
            fields = ("id", "name")
            filterset_class = BookFilter

    class ShelfNode(DjangoType):
        class Meta:
            model = library_models.Shelf
            fields = ("id", "code")
            filterset_class = BookFilterSet

    class BookNode(DjangoType):
        class Meta:
            model = library_models.Book
            fields = ("id", "title")
            filterset_class = Book

        def label_resolver(self) -> str:
            del self  # Strawberry binds the root to ``self``; the resolver never reads it
            return "x"

        # A method resolver with no return annotation, named as the field it backs: Strawberry
        # refuses it while decorating.
        del label_resolver.__annotations__["return"]
        label_resolver.__qualname__ = label_resolver.__qualname__.removesuffix("_resolver")
        label = strawberry.field(label_resolver)

    assert registry.get(library_models.Branch) is BranchNode
    assert registry.get(library_models.Shelf) is ShelfNode
    with pytest.raises(MissingReturnAnnotationError):
        finalize_django_types()

    def _fixed_label() -> str:
        return "x"

    # The decoration-failing field is replaced in place by the fixed one.
    monkeypatch.setattr(BookNode, "label", strawberry.field(resolver=_fixed_label))
    finalize_django_types()
    # Each root is read where the schema resolves it: the ``filters.inputs`` global.
    roots: dict[str, type[object]] = {}
    for role, name in (
        ("exact", "BookFilterInputType"),
        ("icontains", "BookFilterSetInputType"),
        ("rebuilt", "BookInputType"),
    ):
        root = module_binding(filter_inputs, name)
        assert isinstance(root, type)
        roots[role] = root
    return roots


@pytest.mark.django_db
@pytest.mark.usefixtures("isolate_global_registry")
def test_a_rerun_after_a_failed_pass_joins_the_variants_the_first_pass_claimed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A set rebuilt by a recover-in-place rerun meets the classes the first pass kept.

    The rebuilt ``iContains`` bag merges with the first pass's ``iContains`` bag, and a
    schema serving it beside the first pass's ``exact`` bag still refuses the pair.
    """
    roots = _finalize_twice_around_a_phase_3_failure(monkeypatch)
    assert "iContains: String = null" in _sdl_of(roots["icontains"], roots["rebuilt"])
    with pytest.raises(DuplicatedTypeName):
        _sdl_of(roots["exact"], roots["rebuilt"])


@pytest.mark.django_db
@pytest.mark.usefixtures("isolate_global_registry")
@pytest.mark.parametrize("schema_class", [strawberry.Schema, DjangoSchema])
def test_a_set_rebuilt_by_a_rerun_is_not_refused_against_its_own_first_pass(
    monkeypatch: pytest.MonkeyPatch,
    schema_class: type[strawberry.Schema],
) -> None:
    """A rerun's rebuilt set may change a bag's shape; its discarded first pass is no clash.

    The first pass builds ``BookFilter.shelf`` as a raw-key bag; a relay ``Shelf`` type
    declared before the rerun turns it into a global-id bag. Only the rebuilt class is
    served, so the rerun finalizes and the schema publishes the rebuilt shape.
    """

    class BookFilter(FilterSet):
        class Meta:
            model = library_models.Book
            fields = {"shelf": ["exact"], "title": ["exact"]}

    class BookNode(DjangoType):
        class Meta:
            model = library_models.Book
            fields = ("id", "title")
            filterset_class = BookFilter

        def label_resolver(self) -> str:
            del self  # Strawberry binds the root to ``self``; the resolver never reads it
            return "x"

        # A method resolver with no return annotation, named as the field it backs: Strawberry
        # refuses it while decorating.
        del label_resolver.__annotations__["return"]
        label_resolver.__qualname__ = label_resolver.__qualname__.removesuffix("_resolver")
        label = strawberry.field(label_resolver)

    with pytest.raises(MissingReturnAnnotationError):
        finalize_django_types()

    class ShelfNode(DjangoType):
        class Meta:
            model = library_models.Shelf
            fields = ("id", "code")
            interfaces = (relay.Node,)

    assert registry.get(library_models.Shelf) is ShelfNode

    def _fixed_label() -> str:
        return "x"

    # The decoration-failing field is replaced in place by the fixed one.
    monkeypatch.setattr(BookNode, "label", strawberry.field(resolver=_fixed_label))
    finalize_django_types()
    root = module_binding(filter_inputs, "BookFilterInputType")
    assert isinstance(root, type)

    @strawberry.type
    class Query:
        ok: int

    sdl = str(schema_class(query=Query, types=[root]))
    assert "input BookFilterShelfFilterInputType {\n  exact: String = null\n}" in sdl


@pytest.mark.usefixtures("fresh_type_name_claims")
def test_a_collision_between_two_claimed_shapes_is_restated_with_both_owners() -> None:
    """Two claimed classes of different fields name both declarations."""
    text = _claimed_input(str, "the first declaration")
    number = _claimed_input(int, "the second declaration")
    restated = generated_type_name_collision(text, number)
    assert isinstance(restated, ConfigurationError)
    assert str(restated) == (
        "Generated GraphQL type 'XIn' is claimed with different fields by the first "
        "declaration and by the second declaration; a schema serves one input type per "
        "name, so it cannot serve both. Both are root inputs, each named from its "
        "declaration's name (a set, model, form or serializer class) plus a suffix, and "
        "the two derivations meet. Rename one so its generated type name is unique."
    )


@pytest.mark.usefixtures("fresh_type_name_claims")
@pytest.mark.parametrize(
    "pair",
    [
        pytest.param(lambda: (None, _claimed_input(int, "a generated input")), id="no-class"),
        pytest.param(
            lambda: (
                build_strawberry_input_class("XIn", [("v", int, {})]),
                _claimed_input(int, "a generated input"),
            ),
            id="unclaimed",
        ),
        pytest.param(
            lambda: (
                _claimed_input(int, "the first declaration"),
                _claimed_input(int, "the second declaration"),
            ),
            id="one-shape",
        ),
    ],
)
def test_any_other_duplicate_is_not_restated(
    pair: Callable[[], tuple[object, object]],
) -> None:
    """Only two claimed classes of different fields are this package's to restate."""
    first, second = pair()
    assert generated_type_name_collision(first, second) is None


# ---------------------------------------------------------------------------
# Class-labelled messages: read from the interpreter, pinned byte for byte
# ---------------------------------------------------------------------------


def test_duplicate_name_message_labels_both_classes_by_module_and_qualname() -> None:
    """The collision sentence names each class as ``module.qualname``."""

    class _HonestA:
        pass

    class _HonestB:
        pass

    assert duplicate_name_message(
        "claimed",
        "XInputType",
        _HonestA,
        _HonestB,
        family_label="OrderSet",
        rename_noun="orderset",
    ) == (
        "'XInputType' is claimed by two distinct OrderSet classes: "
        "tests.utils.test_inputs.test_duplicate_name_message_labels_both_classes_by_module_"
        "and_qualname.<locals>._HonestA vs "
        "tests.utils.test_inputs.test_duplicate_name_message_labels_both_classes_by_module_"
        "and_qualname.<locals>._HonestB. Rename one orderset "
        "so its class-derived input type name is unique."
    )


def test_emit_attribute_collision_message_is_pinned() -> None:
    """The flattened-attribute collision names the set by its qualname."""

    class HonestOrder(OrderSet):
        __qualname__ = "HonestOrder"

        class Meta:
            fields = ["a_b", "a__b"]

    with pytest.raises(ConfigurationError) as honest:
        order_inputs._build_input_fields(HonestOrder)
    assert str(honest.value) == (
        "HonestOrder: members 'a_b' and 'a__b' both "
        "generate the input attribute 'a_b' (Django path separators "
        "flatten to '_'), so one would silently overwrite the other in the "
        "generated input type. Rename one member or drop one via "
        "Meta.fields / Meta.exclude."
    )


def test_lazy_annotation_message_is_pinned() -> None:
    """The lazy-annotation ``TypeError`` rejection keeps its exact honest wording."""
    with pytest.raises(TypeError) as lazy:
        # basedpyright: the non-class argument is the hostile input under test;
        # filter_input_type types the parameter as type[FilterSet]
        filter_input_type("nope")  # pyright: ignore[reportArgumentType]
    assert str(lazy.value) == "filter_input_type() requires a FilterSet subclass; got 'nope'"


def test_normalize_sequence_unordered_rejection_names_the_set_type() -> None:
    """A ``frozenset`` declaration is rejected naming its real class."""
    with pytest.raises(ConfigurationError) as excinfo:
        normalize_field_name_sequence(frozenset({"a"}), flavor="Probe", ordered=True)
    assert str(excinfo.value) == (
        "Probe Meta.fields must be an ordered sequence of field name strings (a list or "
        "tuple), not an unordered frozenset: frozenset({'a'}). The order of Meta.fields is "
        "the generated input's field order, and a set's iteration order varies between "
        "processes."
    )
