"""Tests for the shared generated-input substrate (``utils/inputs.py``).

Name collision and ``Meta.fields`` canonicalization are construction-time.
Shipped filter/order input names live in
``examples/fakeshop/test_query/test_library_api.py`` and
``examples/fakeshop/test_query/test_connection_pagination_api.py``.
"""

import importlib.util
import re
import sys
from collections import OrderedDict
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, ClassVar, NoReturn, cast

import pytest
import strawberry
from apps.library import models as library_models
from django.db.models import F, QuerySet
from django.test import override_settings
from django.utils.functional import LazyObject, SimpleLazyObject, lazy
from django.utils.translation import gettext_lazy
from django_filters import CharFilter, Filter
from graphql import GraphQLInputObjectType, get_named_type
from strawberry import relay
from strawberry.exceptions import DuplicatedTypeName, MissingReturnAnnotationError
from strawberry.schema.name_converter import HasGraphQLName, NameConverter
from strawberry.types import get_object_definition
from strawberry.types.base import StrawberryOptional
from strawberry.types.field import StrawberryField
from typing_extensions import override

from django_strawberry_framework import (
    DjangoConnection,
    DjangoConnectionField,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
    strawberry_config,
)
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.filters import (
    FilterSet,
    RangeFilter,
    RelatedFilter,
    filter_input_type,
)
from django_strawberry_framework.filters import inputs as filter_inputs
from django_strawberry_framework.filters import sets as filter_sets
from django_strawberry_framework.filters.inputs import filter_lookup_table, lookup_leaf_names
from django_strawberry_framework.forms import sets as form_sets
from django_strawberry_framework.mutations import sets as mutation_sets
from django_strawberry_framework.orders import OrderSet
from django_strawberry_framework.orders import inputs as order_inputs
from django_strawberry_framework.orders import sets as order_sets
from django_strawberry_framework.registry import registry
from django_strawberry_framework.rest_framework import inputs as ser_inputs
from django_strawberry_framework.sets_mixins import ClassBasedTypeNameMixin
from django_strawberry_framework.utils._narrowing import (
    is_dict,
    is_list,
    is_set_or_frozenset,
    is_tuple,
    read_attr,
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
from django_strawberry_framework.utils.typing import graphql_input_fields, graphql_type_of
from tests._idioms import (
    NAME_LOOKUPS,
    STR_ENUM,
    STR_SUBCLASS_KINDS,
    ClaimsClass,
    ClassReadRaises,
    IsIdentifierRaisesStr,
    UpperCaseNames,
    canonical_order,
    module_binding,
    respelled_filter,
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


def test_normalize_field_name_sequence_rejects_unordered_sets_for_an_ordered_key() -> None:
    """A set / frozenset is rejected where the key's order reaches the generated shape.

    ``Meta.fields`` order is the generated input's field order, and the serializer
    flavor also folds it into the input type name
    (``rest_framework/inputs.py::serializer_input_type_name``), so an unordered container
    would make one declaration produce different SDL under different ``PYTHONHASHSEED``
    values.
    """
    declared: tuple[set[str] | frozenset[str], ...] = ({"b", "a"}, frozenset(("b", "a")))
    for value in declared:
        with pytest.raises(ConfigurationError, match="ordered sequence of field name strings"):
            normalize_field_name_sequence(
                value,
                label="fields",
                flavor="SerializerMutation",
                ordered=True,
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


_PLAIN_SHAPES: dict[str, tuple[Callable[[Callable[[str], str]], object], object]] = {
    "name": (lambda n: n("title"), "title"),
    "top-level __all__": (lambda n: n("__all__"), "__all__"),
    "list": (lambda n: [n("title"), "isbn"], ["title", "isbn"]),
    "list subclass": (lambda n: _NameList([n("title")]), ["title"]),
    "tuple": (lambda n: (n("title"), "isbn"), ("title", "isbn")),
    "set": (lambda n: {n("title"), "isbn"}, {"title", "isbn"}),
    "frozenset": (lambda n: frozenset({n("title")}), frozenset({"title"})),
    "non-str member": (lambda n: [n("title"), None], ["title", None]),
    "dict key": (
        lambda n: {"isbn": ["exact"], n("title"): ["exact", "icontains"]},
        {"isbn": ["exact"], "title": ["exact", "icontains"]},
    ),
    "dict lookup value": (lambda n: {"title": [n("icontains")]}, {"title": ["icontains"]}),
    "dict per-field __all__": (lambda n: {"title": n("__all__")}, {"title": "__all__"}),
    "dict_keys": (lambda n: {n("title"): None}.keys(), _PlainNames(("title",))),
    "custom Collection": (lambda n: _Names(n("title"), "isbn"), _PlainNames(("title", "isbn"))),
}


@pytest.mark.parametrize("kind", STR_SUBCLASS_KINDS)
@pytest.mark.parametrize("shape", list(_PLAIN_SHAPES))
def test_plain_set_meta_fields_reads_every_str_subclass_name_as_plain_text(
    shape: str,
    kind: str,
) -> None:
    """Every name a set-family declaration can hold comes back as the plain ``str`` it spells.

    The container keeps its built-in kind (a ``list`` subclass becomes a
    ``list``; a view or project ``Collection`` becomes a ``tuple``), a lookup-bag
    ``dict`` keeps its key order, a non-``str`` member passes through, and no
    dunder of the subclass runs on the way.
    """
    calls: list[str] = []
    build, expected = _PLAIN_SHAPES[shape]
    declaration = build(lambda text: str_subclass_name(kind, text, calls))
    calls.clear()

    plain = plain_set_meta_fields(declaration)

    assert calls == []
    assert _plain_text_only(plain)
    assert type(plain) is type(expected)
    if isinstance(expected, _PlainNames):
        # No base slot to rebuild from: an ordered, re-readable copy that is, like the
        # declaration, no ``list`` / ``tuple`` / ``set``.
        expected_members = list(expected)
        assert list(cast("_PlainNames", plain)) == expected_members
        assert list(cast("_PlainNames", plain)) == expected_members
        assert is_re_readable_field_declaration(plain)
        assert not isinstance(
            plain,
            (
                list,
                tuple,
                set,
                frozenset,
            ),
        )
    else:
        assert plain == expected
    if is_dict(expected):
        assert list(base_container_values(plain)) == list(base_container_values(expected))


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


_LAZY_SHAPES: dict[str, tuple[Callable[[], object], object]] = {
    "list": (lambda: ["title", "isbn"], ["title", "isbn"]),
    "tuple": (lambda: ("title", "isbn"), ("title", "isbn")),
    "set": (lambda: {"title", "isbn"}, {"title", "isbn"}),
    "frozenset": (lambda: frozenset({"title"}), frozenset({"title"})),
    "dict": (lambda: {"title": ["exact", "icontains"]}, {"title": ["exact", "icontains"]}),
    "dict with lazy lookups": (
        lambda: {"title": SimpleLazyObject(lambda: ["exact"])},
        {"title": ["exact"]},
    ),
    "str-enum member": (lambda: [STR_ENUM("Names", {"TITLE": "title"})["TITLE"]], ["title"]),
    "top-level __all__": (lambda: "__all__", "__all__"),
    "nested lazy": (lambda: SimpleLazyObject(lambda: ["title"]), ["title"]),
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
    the proxy, whether or not the proxy was evaluated before the read.
    """
    target, expected = _LAZY_SHAPES[shape]
    lazy = SimpleLazyObject(target)
    if set_up:
        assert len(lazy) == len(cast("Collection[object]", target()))

    plain = plain_set_meta_fields(lazy)

    assert type(plain) is type(expected)
    assert plain == expected
    assert _plain_text_only(plain)
    if is_dict(plain):
        assert all(type(lookups) is list for _key, lookups in base_container_values(plain))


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


def test_each_write_flavor_shape_build_cache_empties_on_its_clear_and_registry_clear() -> None:
    """Each flavor's shape cache is its own dict, emptied by its clear and ``registry.clear()``."""
    caches: list[dict[object, object]] = []
    for module, cache_name, clear_name in (
        (mutation_sets, "_shape_build_cache", "clear_mutation_shape_build_cache"),
        (form_sets, "_form_shape_build_cache", "clear_form_shape_build_cache"),
        (ser_inputs, "_serializer_shape_build_cache", "clear_serializer_shape_build_cache"),
    ):
        cache = module_binding(module, cache_name)
        clear = module_binding(module, clear_name)
        assert is_dict(cache)
        assert callable(clear)
        cache["probe"] = object()
        _ = clear()
        assert cache == {}
        cache["probe"] = object()
        caches.append(cache)
    assert len({id(cache) for cache in caches}) == len(caches)
    registry.clear()
    assert all(cache == {} for cache in caches)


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
            row_identity=row_identity,
        ),
    )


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


# ---------------------------------------------------------------------------
# Filter-set members a schema's name converter names alike. Raised by
# ``django_strawberry_framework/schema.py::_refuse_field_name_collisions`` while
# ``DjangoSchema(...)`` is built, with the set's remedy from
# ``django_strawberry_framework/utils/inputs.py::field_name_collision_remedy``: the
# schema never exists, so no request can phrase the refusal. Each row's docstring
# names the live sibling serving the accepting shape over HTTP.
# ---------------------------------------------------------------------------

_BRANCH = library_models.Branch
_SHELF = library_models.Shelf
_BOOK = library_models.Book


class _StripTrailingE(NameConverter):
    """Drop a trailing ``e``, which names the ``gt`` and ``gte`` lookups alike."""

    @override
    def get_graphql_name(self, obj: HasGraphQLName) -> str:
        return super().get_graphql_name(obj).removesuffix("e")


class _MembersAlike(NameConverter):
    """Name the root members ``members`` alike, as a project converter may."""

    def __init__(self, *members: str) -> None:
        super().__init__()
        self.members = members

    @override
    def get_graphql_name(self, obj: HasGraphQLName) -> str:
        name = super().get_graphql_name(obj)
        applied = {self.apply_naming_config(member) for member in self.members}
        return "sameMember" if name in applied else name


class _BagLookupsAlike(NameConverter):
    """Name the lookups ``tokens`` alike inside the operator-bag input type ``bag`` alone."""

    def __init__(self, bag: str, *tokens: str) -> None:
        super().__init__()
        self.bag = bag
        self.attrs = {lookup_leaf_names(token)[0] for token in tokens}

    @override
    def from_field(self, field: StrawberryField) -> str:
        name = super().from_field(field)
        origin: object = getattr(field, "origin", None)
        in_bag = read_attr(origin, "__name__", None) == self.bag
        return "sameLookup" if in_bag and field.python_name in self.attrs else name


def _converter_schema(filterset_cls: type[FilterSet], converter: NameConverter) -> DjangoSchema:
    """Build a schema serving branches through ``filterset_cls`` under ``converter``."""

    class ConverterNode(DjangoType):
        class Meta:
            model = _BRANCH
            fields = ("id", "name")
            interfaces = (relay.Node,)
            filterset_class = filterset_cls

    @strawberry.type
    class Query:
        branches: DjangoConnection[ConverterNode] = DjangoConnectionField(ConverterNode)

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config(name_converter=converter))


def _digit_naming_schema(declarations: Mapping[str, Filter]) -> DjangoSchema:
    """Build a default-config schema serving branches through ``NamingFilter``'s declarations."""
    naming_filter = type(
        "NamingFilter",
        (FilterSet,),
        {"Meta": type("Meta", (), {"model": _BRANCH, "fields": []}), **declarations},
    )

    class NamingNode(DjangoType):
        class Meta:
            model = _BRANCH
            fields = ("id", "name")
            interfaces = (relay.Node,)
            filterset_class = naming_filter

        @classmethod
        @override
        def get_queryset(
            cls,
            queryset: QuerySet[library_models.Branch],
            info: object,
            **kwargs: object,
        ) -> QuerySet[library_models.Branch]:
            return queryset.annotate(price2=F("city"), price_2=F("name"))

    @strawberry.type
    class Query:
        branches: DjangoConnection[NamingNode] = DjangoConnectionField(NamingNode)

    finalize_django_types()
    return DjangoSchema(query=Query, config=strawberry_config())


@pytest.mark.usefixtures("isolate_global_registry")
def test_a_path_member_beside_a_declared_filter_the_converter_names_alike_names_the_path() -> None:
    """The refusal names a ``Meta.fields`` path as declared, not by the attr it flattens to.

    ``shelves__code`` flattens to the input attr ``shelves_code``, which the default
    converter names ``shelvesCode``, the declared filter's name; the consumer changes
    the ``Meta.fields`` entry, so the refusal names ``shelves__code``.

    Raised while ``DjangoSchema(...)`` is built, before any request exists; the live sibling
    serving filter members the converter names apart is
    ``examples/fakeshop/test_query/test_filter_declarations_api.py::
    test_filter_input_names_preserve_digit_and_underscore_boundaries_over_http``.
    """
    path_naming_filter = type(
        "PathNamingFilter",
        (FilterSet,),
        {
            "shelvesCode": CharFilter(field_name="name", lookup_expr="exact"),
            "Meta": type("Meta", (), {"model": _BRANCH, "fields": {"shelves__code": ["exact"]}}),
        },
    )
    assert issubclass(path_naming_filter, FilterSet)

    with pytest.raises(ConfigurationError) as exc:
        _ = _converter_schema(path_naming_filter, NameConverter())

    assert str(exc.value) == (
        "PathNamingFilterInputType: fields 'shelves_code' and 'shelvesCode' both publish the "
        "GraphQL field name 'shelvesCode' under this schema's name converter, so one would "
        "silently replace the other. FilterSet 'PathNamingFilter' generates them from members "
        "'shelves__code' and 'shelvesCode'. Drop 'shelves__code' via Meta.fields / "
        "Meta.exclude, or rename or remove the declaration 'shelvesCode' (disable an "
        "inherited one with `shelvesCode = None`)."
    )


@pytest.mark.usefixtures("isolate_global_registry")
def test_a_member_the_converter_names_like_a_logic_key_names_the_key_reserved() -> None:
    """A filter the converter names like ``and`` is refused, naming the logic key reserved.

    Under a converter that upper-cases every name, the declared ``AND`` and the logic
    key ``and_`` (``name="and"``) both publish ``AND``; the key is the package's, so
    the remedy names the member's own lever only.

    Raised while ``DjangoSchema(...)`` is built, before any request exists; the live sibling
    serving filter members the converter names apart is
    ``examples/fakeshop/test_query/test_filter_declarations_api.py::
    test_filter_input_names_preserve_digit_and_underscore_boundaries_over_http``.
    """

    class LogicNamingFilter(FilterSet):
        AND = CharFilter(field_name="name", lookup_expr="exact")

        class Meta:
            model = _BRANCH
            fields = []

    with pytest.raises(ConfigurationError) as exc:
        _ = _converter_schema(LogicNamingFilter, UpperCaseNames())

    assert str(exc.value).startswith(
        "LogicNamingFilterInputType: fields 'AND' and 'and_' both publish the GraphQL field "
        "name 'AND'",
    )
    assert str(exc.value).endswith(
        "generates them from members 'AND' and 'and_'. 'and_' is a reserved logic key: rename "
        "or remove the declaration 'AND' (disable an inherited one with `AND = None`).",
    )


@pytest.mark.usefixtures("isolate_global_registry")
def test_operator_bag_lookups_the_converter_names_alike_name_the_lookup_list() -> None:
    """Two lookups of one head the converter names alike point at that head's lookup list.

    ``gt`` and ``gte`` both publish ``gt`` under a converter that drops a trailing ``e``;
    a lookup takes no declaration of its own, so the remedy names the ``Meta.fields``
    lookup list of ``name``.

    Raised while ``DjangoSchema(...)`` is built, before any request exists; the live sibling
    serving filter members the converter names apart is
    ``examples/fakeshop/test_query/test_filter_declarations_api.py::
    test_filter_input_names_preserve_digit_and_underscore_boundaries_over_http``.
    """

    class BagNamingFilter(FilterSet):
        class Meta:
            model = _BRANCH
            fields = {"name": ["gt", "gte"]}

    with pytest.raises(ConfigurationError) as exc:
        _ = _converter_schema(BagNamingFilter, _StripTrailingE())

    assert str(exc.value) == (
        "BagNamingFilterNameFilterInputType: fields 'gt' and 'gte' both publish the GraphQL "
        "field name 'gt' under this schema's name converter, so one would silently replace "
        "the other. FilterSet 'test_operator_bag_lookups_the_converter_names_alike_name_the_"
        "lookup_list.<locals>.BagNamingFilter' generates them from lookups 'gt' and 'gte'. "
        "Drop one from the Meta.fields lookup list of 'name'."
    )


@pytest.mark.usefixtures("isolate_global_registry")
@pytest.mark.parametrize(
    ("declarations", "first", "second"),
    [
        pytest.param(
            lambda: {
                "field_2": CharFilter(field_name="name", lookup_expr="exact"),
                "field2": CharFilter(field_name="name", lookup_expr="icontains"),
            },
            "field_2",
            "field2",
            id="digit-bags",
        ),
        pytest.param(
            lambda: {
                "price_2": RangeFilter(field_name="price_2"),
                "price2": RangeFilter(field_name="price2"),
            },
            "price_2",
            "price2",
            id="digit-ranges",
        ),
    ],
)
def test_filter_members_the_default_converter_names_alike_refuse_the_schema(
    declarations: Callable[[], Mapping[str, Filter]],
    first: str,
    second: str,
) -> None:
    """``field_2`` beside ``field2`` both publish ``field2`` by default, so the build refuses them.

    Generated filter fields carry no ``name=``; the executing schema's ``NameConverter``
    names each, so the refusal names the generated filter input type, the set and the
    two declared members to rename or remove.

    Raised while ``DjangoSchema(...)`` is built, before any request exists; the live sibling
    serving the same members under ``auto_camel_case=False``, which names them apart, is
    ``examples/fakeshop/test_query/test_filter_declarations_api.py::
    test_filter_input_names_preserve_digit_and_underscore_boundaries_over_http``.
    """
    with pytest.raises(ConfigurationError) as exc:
        _ = _digit_naming_schema(declarations())
    assert str(exc.value).startswith(
        f"NamingFilterInputType: fields {first!r} and {second!r} both publish the GraphQL "
        f"field name {second!r}",
    )
    assert str(exc.value).endswith(
        f"FilterSet 'NamingFilter' generates them from members {first!r} and {second!r}. "
        "Rename or remove one of the declarations (disable an inherited one with "
        "`<name> = None`).",
    )


def _flat_copy_schema(
    shelf_lookups: list[str],
    declarations: Mapping[str, object],
    converter: NameConverter | None = None,
) -> DjangoSchema:
    """A schema whose branch filter set expands ``RelatedFilter`` ``shelves`` into flat copies."""
    registry.clear()
    shelf_filter = type(
        "FlatShelfFilter",
        (FilterSet,),
        {"Meta": type("Meta", (), {"model": _SHELF, "fields": {"code": shelf_lookups}})},
    )
    flat_branch_filter = type(
        "FlatBranchFilter",
        (FilterSet,),
        {
            "shelves": RelatedFilter(shelf_filter, field_name="shelves"),
            "Meta": type("Meta", (), {"model": _BRANCH, "fields": ["name"]}),
            **declarations,
        },
    )

    class FlatShelfNode(DjangoType):
        class Meta:
            model = _SHELF
            fields = ("id", "code")

    class FlatBranchNode(DjangoType):
        class Meta:
            model = _BRANCH
            fields = ("id", "name")
            interfaces = (relay.Node,)
            filterset_class = flat_branch_filter

    del FlatShelfNode

    @strawberry.type
    class Query:
        branches: DjangoConnection[FlatBranchNode] = DjangoConnectionField(FlatBranchNode)

    finalize_django_types()
    config = (
        strawberry_config() if converter is None else strawberry_config(name_converter=converter)
    )
    return DjangoSchema(query=Query, config=config)


@pytest.mark.usefixtures("isolate_global_registry")
def test_a_flat_copy_the_converter_names_like_a_declared_filter_names_its_relatedfilter() -> None:
    """A ``RelatedFilter`` flat copy beside a declared filter names the branch and the setting.

    ``shelves__code`` (the flat copy of ``shelves``' ``code``) publishes ``shelvesCode``,
    the declared filter's name; no ``Meta.fields`` entry of the branch set lists the copy,
    so its lever is the ``RelatedFilter`` or ``HIDE_FLAT_FILTERS``, which builds.

    Raised while ``DjangoSchema(...)`` is built, before any request exists; the live sibling
    serving a set under ``HIDE_FLAT_FILTERS`` is
    ``examples/fakeshop/test_query/test_filter_declarations_api.py::
    test_flat_filter_hiding_uses_the_set_that_actually_declares_the_branch``.
    """
    declarations = {"shelvesCode": CharFilter(field_name="name", lookup_expr="exact")}
    with pytest.raises(ConfigurationError) as exc:
        _ = _flat_copy_schema(["exact"], declarations)

    assert str(exc.value).endswith(
        "FilterSet 'FlatBranchFilter' generates them from members 'shelvesCode' and "
        "'shelves__code'. Rename or remove the declaration 'shelvesCode' (disable an "
        "inherited one with `shelvesCode = None`), or rename the RelatedFilter 'shelves' that "
        "'shelves__code' is the flat copy of, or hide flat copies with the HIDE_FLAT_FILTERS "
        "setting.",
    )
    with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"HIDE_FLAT_FILTERS": True}):
        schema = _flat_copy_schema(["exact"], declarations)
    assert "shelvesCode" in str(schema)


@pytest.mark.usefixtures("isolate_global_registry")
def test_flat_copy_lookups_the_converter_names_alike_name_the_child_lookup_list() -> None:
    """A flat copy's two lookups the converter names alike point at the child set's list.

    ``shelves__code`` copies ``code``'s ``gt`` and ``gte`` lookups off the shelf set,
    which a converter dropping a trailing ``e`` names alike; the branch set lists no
    lookup of the copy, so the remedy names ``code`` on the shelf set.

    Raised while ``DjangoSchema(...)`` is built, before any request exists; the live sibling
    serving a set's flat copies is
    ``examples/fakeshop/test_query/test_filter_declarations_api.py::
    test_flat_filter_hiding_uses_the_set_that_actually_declares_the_branch``.
    """
    with pytest.raises(ConfigurationError) as exc:
        _ = _flat_copy_schema(["gt", "gte"], {}, _StripTrailingE())

    assert str(exc.value).endswith(
        "FilterSet 'FlatBranchFilter' generates them from lookups 'gt' and 'gte'. Drop one "
        "from the Meta.fields lookup list of 'code' on FlatShelfFilter.",
    )


def _constructed_branch_filter(construction: str, excluded: list[str]) -> type[FilterSet]:
    """A ``Branch`` set whose ``get_filters()`` adds, replaces or rekeys ``name`` and ``city``."""

    class ConstructedBranchFilter(FilterSet):
        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            filters = super().get_filters()
            if construction == "rekeyed":
                for name in ("name", "city"):
                    if name in filters:
                        filters[f"borrowed_{name}"] = filters.pop(name)
            else:
                for name in ("name", "city"):
                    filters[name] = CharFilter(field_name=name, lookup_expr="exact")
            return filters

        class Meta:
            model = _BRANCH
            fields = [] if construction == "added" else ["name", "city"]
            exclude = excluded

    return ConstructedBranchFilter


@pytest.mark.usefixtures("isolate_global_registry")
@pytest.mark.parametrize(
    ("construction", "excluded", "members"),
    [
        pytest.param("added", [], ("name", "city"), id="added"),
        pytest.param("added", ["name"], ("name", "city"), id="added-name-excluded"),
        pytest.param("replaced", [], ("name", "city"), id="replaced"),
        pytest.param("replaced", ["name"], ("name", "city"), id="replaced-name-excluded"),
        pytest.param("rekeyed", [], ("borrowed_name", "borrowed_city"), id="rekeyed"),
    ],
)
def test_override_constructed_members_name_the_actual_get_filters_remedy(
    construction: str,
    excluded: list[str],
    members: tuple[str, str],
) -> None:
    """A published addition, replacement or rekey is owned by the actual override.

    Raised while ``DjangoSchema(...)`` is built, before any request exists; the live sibling
    serving filter members the converter names apart is
    ``examples/fakeshop/test_query/test_filter_declarations_api.py::
    test_filter_input_names_preserve_digit_and_underscore_boundaries_over_http``.
    """
    with pytest.raises(ConfigurationError) as error:
        _ = _converter_schema(
            _constructed_branch_filter(construction, excluded),
            _MembersAlike(*members),
        )
    message = str(error.value)
    assert repr(members[0]) in message
    assert repr(members[1]) in message
    assert ".get_filters()" in message
    assert "Meta.fields / Meta.exclude" not in message


def _rekeyed_lookup_attrs() -> tuple[str, str]:
    """The input attributes of the ``exact`` and ``icontains`` lookups."""
    return lookup_leaf_names("exact")[0], lookup_leaf_names("icontains")[0]


def _rekeyed_branch_shape(lookups: list[str]) -> tuple[type[FilterSet], NameConverter, str]:
    """A branch set rekeying its ``shelves`` flat copies, a converter and the bag type name."""
    registry.clear()
    lookup_attrs = _rekeyed_lookup_attrs()

    class SourceShelfFilter(FilterSet):
        class Meta:
            model = _SHELF
            fields = {"code": lookups}

    class RekeyBranchFilter(FilterSet):
        shelves = RelatedFilter(SourceShelfFilter, field_name="shelves")

        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            filters = super().get_filters()
            for old, new in (
                ("shelves__code", "borrowed"),
                ("shelves__code__icontains", "borrowed__icontains"),
            ):
                if old in filters:
                    filters[new] = filters.pop(old)
            return filters

        class Meta:
            model = _BRANCH
            fields = ["name"]

    class SourceShelfNode(DjangoType):
        class Meta:
            model = _SHELF
            fields = ("id", "code")

    assert SourceShelfNode in registry.types_for(_SHELF)
    lazy_input = filter_input_type(RekeyBranchFilter)
    target = RekeyBranchFilter.type_name_for("borrowed")

    class BagNames(NameConverter):
        @override
        def from_field(self, field: StrawberryField) -> str:
            assert isinstance(lazy_input, strawberry.LazyType)
            definition = get_object_definition(lazy_input.resolve_type(), strict=True)
            borrowed = next(f for f in definition.fields if f.python_name == "borrowed")
            assert isinstance(borrowed.type, StrawberryOptional)
            bag = get_object_definition(borrowed.type.of_type, strict=True)
            assert bag.name == target
            name = super().from_field(field)
            if (
                any(field is expected for expected in bag.fields)
                and field.python_name in lookup_attrs
            ):
                return "sameLookup"
            return name

    return RekeyBranchFilter, BagNames(), target


@pytest.mark.usefixtures("isolate_global_registry")
def test_rekeyed_flat_lookup_remedy_follows_the_actual_child_table() -> None:
    """A parent's spelling cannot change which child's lookup list generated the copies.

    Raised while ``DjangoSchema(...)`` is built, before any request exists; the live sibling
    serving a set's flat copies is
    ``examples/fakeshop/test_query/test_filter_declarations_api.py::
    test_flat_filter_hiding_uses_the_set_that_actually_declares_the_branch``.
    """
    lookup_attrs = _rekeyed_lookup_attrs()
    parent, converter, target = _rekeyed_branch_shape(["exact", "icontains"])
    with pytest.raises(ConfigurationError) as error:
        _ = _converter_schema(parent, converter)
    message = str(error.value)
    assert message.startswith(f"{target}: fields {lookup_attrs[0]!r} and {lookup_attrs[1]!r}")
    assert "Meta.fields lookup list of 'code' on " in message
    assert "SourceShelfFilter" in message
    assert set(filter_lookup_table(parent).heads["borrowed"]) == {"exact", "icontains"}

    repaired, converter, target = _rekeyed_branch_shape(["exact"])
    assert target in str(_converter_schema(repaired, converter))


def _mixed_head_filter(*, own_lookup: bool) -> type[FilterSet]:
    """A branch set whose ``shelves_code`` head mixes its own lookup with the flat copy's."""
    registry.clear()

    class MixedShelfFilter(FilterSet):
        class Meta:
            model = _SHELF
            fields = {"code": ["exact"]}

    class MixedBranchFilter(FilterSet):
        shelves = RelatedFilter(MixedShelfFilter, field_name="shelves")

        class Meta:
            model = _BRANCH
            fields: dict[str, list[str]] = {"shelves__code": ["istartswith"]} if own_lookup else {}

    colliding_filter = type(
        "MixedBranchFilter",
        (MixedBranchFilter,),
        {"shelvesCode": CharFilter(field_name="name", lookup_expr="exact")},
    )

    class MixedShelfNode(DjangoType):
        class Meta:
            model = _SHELF
            fields = ("id", "code")

    assert MixedShelfNode in registry.types_for(_SHELF)
    assert issubclass(colliding_filter, FilterSet)
    return colliding_filter


@pytest.mark.usefixtures("isolate_global_registry")
@pytest.mark.parametrize(
    ("hide_copies", "names_the_copy", "bag_lookups"),
    [
        pytest.param(False, True, ("istartswith", "exact"), id="copies-shown"),
        pytest.param(True, False, ("istartswith",), id="copies-hidden"),
    ],
)
def test_mixed_head_remedy_accounts_for_every_emitted_contributor(
    *,
    hide_copies: bool,
    names_the_copy: bool,
    bag_lookups: tuple[str, ...],
) -> None:
    """Removing a whole mixed head requires its own path and every visible flat copy.

    The head ``shelves_code`` is emitted by its own ``Meta.fields`` path and, unless
    ``HIDE_FLAT_FILTERS`` hides it, by the ``shelves`` flat copy, whose lookups then share
    its operator bag; following the remedy with copies hidden builds the schema.

    Raised while ``DjangoSchema(...)`` is built, before any request exists; the live sibling
    serving a set under ``HIDE_FLAT_FILTERS`` is
    ``examples/fakeshop/test_query/test_filter_declarations_api.py::
    test_flat_filter_hiding_uses_the_set_that_actually_declares_the_branch``.
    """
    with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"HIDE_FLAT_FILTERS": hide_copies}):
        with pytest.raises(ConfigurationError) as error:
            _ = _converter_schema(_mixed_head_filter(own_lookup=True), NameConverter())
        parent = _mixed_head_filter(own_lookup=True)
        schema = _converter_schema(parent, NameConverter(auto_camel_case=False))
    message = str(error.value)
    assert "'shelves_code'" in message
    assert "'shelvesCode'" in message
    assert "Meta.fields / Meta.exclude" in message
    assert ("HIDE_FLAT_FILTERS" in message) is names_the_copy
    assert (") and (" in message) is names_the_copy
    root = schema._schema.get_type(parent.type_name_for())
    assert isinstance(root, GraphQLInputObjectType)
    bag = get_named_type(graphql_type_of(graphql_input_fields(root)["shelves_code"]))
    assert isinstance(bag, GraphQLInputObjectType)
    assert set(graphql_input_fields(bag)) == {lookup_leaf_names(token)[0] for token in bag_lookups}

    with override_settings(DJANGO_STRAWBERRY_FRAMEWORK={"HIDE_FLAT_FILTERS": True}):
        repaired = _mixed_head_filter(own_lookup=False)
        assert repaired.type_name_for() in str(_converter_schema(repaired, NameConverter()))


def _remedy_child_nodes() -> None:
    """Register the shelf and book types a ``RelatedFilter`` target's input reads."""

    class RemedyShelfNode(DjangoType):
        class Meta:
            model = _SHELF
            fields = ("id", "code")

    class RemedyBookNode(DjangoType):
        class Meta:
            model = _BOOK
            fields = ("id", "title")

    assert RemedyShelfNode in registry.types_for(_SHELF)
    assert RemedyBookNode in registry.types_for(_BOOK)


_RemedyShape = tuple[type[FilterSet], NameConverter, str]


def _override_added_beside_listed(*, repaired: bool) -> _RemedyShape:
    registry.clear()

    class AddingBranchFilter(FilterSet):
        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            filters = super().get_filters()
            filters["city"] = CharFilter(field_name="city", lookup_expr="exact")
            return filters

        class Meta:
            model = _BRANCH
            fields = [] if repaired else ["name"]

    return (
        AddingBranchFilter,
        _MembersAlike("name", "city"),
        (
            "generates them from members 'name' and 'city'. Drop 'name' via Meta.fields / "
            f"Meta.exclude, or rename or remove 'city' in what "
            f"{AddingBranchFilter.__qualname__}.get_filters() returns."
        ),
    )


def _override_replacing_a_flat_key(*, repaired: bool) -> _RemedyShape:
    registry.clear()
    _remedy_child_nodes()

    class ReplacedShelfFilter(FilterSet):
        class Meta:
            model = _SHELF
            fields = {"code": ["exact"]}

    class ReplacingBranchFilter(FilterSet):
        shelves = RelatedFilter(ReplacedShelfFilter, field_name="shelves")

        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            filters = super().get_filters()
            if repaired:
                _ = filters.pop("shelves__code", None)
            else:
                filters["shelves__code"] = CharFilter(field_name="shelves__code")
            return filters

        class Meta:
            model = _BRANCH
            fields = ["name"]

    colliding = type(
        "CollidingBranchFilter",
        (ReplacingBranchFilter,),
        {"shelvesCode": CharFilter(field_name="name", lookup_expr="exact")},
    )
    assert issubclass(colliding, FilterSet)
    return (
        colliding,
        NameConverter(),
        (
            "generates them from members 'shelvesCode' and 'shelves__code'. Rename or remove the "
            "declaration 'shelvesCode' (disable an inherited one with `shelvesCode = None`), or "
            "rename or remove 'shelves__code' in what CollidingBranchFilter.get_filters() returns."
        ),
    )


def _mixed_operator_bag(*, repaired: bool) -> _RemedyShape:
    registry.clear()
    _remedy_child_nodes()

    class MixedBagShelfFilter(FilterSet):
        class Meta:
            model = _SHELF
            fields = {"code": ["exact"]}

    class MixedBagBranchFilter(FilterSet):
        shelves = RelatedFilter(MixedBagShelfFilter, field_name="shelves")

        class Meta:
            model = _BRANCH
            fields: dict[str, list[str]] = {} if repaired else {"shelves__code": ["istartswith"]}

    bag = MixedBagBranchFilter.type_name_for("shelves_code")
    return (
        MixedBagBranchFilter,
        _BagLookupsAlike(bag, "exact", "istartswith"),
        (
            "generates them from lookups 'istartswith' and 'exact'. Drop 'istartswith' from the "
            "Meta.fields lookup list of 'shelves__code', or drop 'exact' from the Meta.fields "
            f"lookup list of 'code' on {MixedBagShelfFilter.__qualname__}."
        ),
    )


def _declared_head_with_generated_lookups(*, repaired: bool) -> _RemedyShape:
    registry.clear()

    class DeclaredHeadBranchFilter(FilterSet):
        class Meta:
            model = _BRANCH
            fields: dict[str, list[str]] = (
                {"city": ["exact"]} if repaired else {"name": ["icontains"], "city": ["exact"]}
            )

    declarations = {} if repaired else {"name": CharFilter(field_name="name")}
    declared_head = type("DeclaredHeadFilter", (DeclaredHeadBranchFilter,), declarations)
    assert issubclass(declared_head, FilterSet)
    return (
        declared_head,
        _MembersAlike("name", "city"),
        (
            "generates them from members 'name' and 'city'. (Drop 'icontains' from the "
            "Meta.fields lookup list of 'name') and (rename or remove the declaration 'name' "
            "(disable an inherited one with `name = None`)), or drop 'city' via Meta.fields / "
            "Meta.exclude."
        ),
    )


def _override_returning_its_super(*, repaired: bool) -> _RemedyShape:
    registry.clear()

    class UnchangedBranchFilter(FilterSet):
        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            return super().get_filters()

        class Meta:
            model = _BRANCH
            fields = ["name", "city"]
            exclude = ["name"] if repaired else []

    return (
        UnchangedBranchFilter,
        _MembersAlike("name", "city"),
        "generates them from members 'name' and 'city'. Drop one via Meta.fields / Meta.exclude.",
    )


def _child_override_building_the_copied_key(*, repaired: bool) -> _RemedyShape:
    registry.clear()
    _remedy_child_nodes()

    class BuildingShelfFilter(FilterSet):
        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            filters = super().get_filters()
            if not repaired:
                filters["code__gte"] = CharFilter(field_name="code", lookup_expr="gte")
            return filters

        class Meta:
            model = _SHELF
            fields = {"code": ["gt"]}

    class ChildBuiltBranchFilter(FilterSet):
        shelves = RelatedFilter(BuildingShelfFilter, field_name="shelves")

        class Meta:
            model = _BRANCH
            fields = ["name"]

    child = BuildingShelfFilter.__qualname__
    return (
        ChildBuiltBranchFilter,
        _BagLookupsAlike(ChildBuiltBranchFilter.type_name_for("shelves_code"), "gt", "gte"),
        (
            "generates them from lookups 'gt' and 'gte'. Drop 'gt' from the Meta.fields lookup "
            f"list of 'code' on {child}, or rename or remove 'code__gte' in what "
            f"{child}.get_filters() returns."
        ),
    )


def _grandchild_flat_copy(*, repaired: bool) -> _RemedyShape:
    registry.clear()
    _remedy_child_nodes()

    class GrandBookFilter(FilterSet):
        class Meta:
            model = _BOOK
            fields = {"title": ["gt"] if repaired else ["gt", "gte"]}

    class GrandShelfFilter(FilterSet):
        books = RelatedFilter(GrandBookFilter, field_name="books")

        class Meta:
            model = _SHELF
            fields = ["code"]

    class GrandBranchFilter(FilterSet):
        shelves = RelatedFilter(GrandShelfFilter, field_name="shelves")

        class Meta:
            model = _BRANCH
            fields = ["name"]

    bag = GrandBranchFilter.type_name_for("shelves_books_title")
    return (
        GrandBranchFilter,
        _BagLookupsAlike(bag, "gt", "gte"),
        (
            "generates them from lookups 'gt' and 'gte'. Drop one from the Meta.fields lookup list "
            f"of 'title' on {GrandBookFilter.__qualname__}."
        ),
    )


def _two_mixed_heads(*, repaired: bool) -> _RemedyShape:
    registry.clear()
    _remedy_child_nodes()

    class TwoHeadShelfFilter(FilterSet):
        class Meta:
            model = _SHELF
            fields = {"code": ["exact"], "topic": ["exact"]}

    own: dict[str, list[str]] = {} if repaired else {"shelves__code": ["istartswith"]}
    own["shelves__topic"] = ["istartswith"]
    two_heads = type(
        "TwoHeadBranchFilter",
        (FilterSet,),
        {
            "racks" if repaired else "shelves": RelatedFilter(
                TwoHeadShelfFilter,
                field_name="shelves",
            ),
            "Meta": type("Meta", (), {"model": _BRANCH, "fields": own}),
        },
    )
    assert issubclass(two_heads, FilterSet)
    copy = (
        "rename the RelatedFilter 'shelves' that {0!r} is the flat copy of, or hide flat copies "
        "with the HIDE_FLAT_FILTERS setting"
    )
    return (
        two_heads,
        _MembersAlike("shelves_code", "shelves_topic"),
        (
            "generates them from members 'shelves__code' and 'shelves__topic'. (Drop "
            f"'shelves__code' via Meta.fields / Meta.exclude) and ({copy.format('shelves__code')}"
            "), or (drop 'shelves__topic' via Meta.fields / Meta.exclude) and "
            f"({copy.format('shelves__topic')})."
        ),
    )


def _lazy_declaration_shape(*, repaired: bool, overrides: bool) -> _RemedyShape:
    registry.clear()

    class LazyNameBranchFilter(FilterSet):
        class Meta:
            model = _BRANCH
            fields = [] if repaired else ["city"]

    class UnchangedLazyNameFilter(LazyNameBranchFilter):
        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            return super().get_filters()

    lazy_name = type(
        "LazyDeclarationFilter",
        (UnchangedLazyNameFilter if overrides else LazyNameBranchFilter,),
        {"name": respelled_filter(CharFilter(), field_name=gettext_lazy("name"))},
    )
    assert issubclass(lazy_name, FilterSet)
    return (
        lazy_name,
        _MembersAlike("name", "city"),
        (
            "generates them from members 'city' and 'name'. Drop 'city' via Meta.fields / "
            "Meta.exclude, or rename or remove the declaration 'name' (disable an inherited one "
            "with `name = None`)."
        ),
    )


def _lazy_declaration(*, repaired: bool) -> _RemedyShape:
    return _lazy_declaration_shape(repaired=repaired, overrides=False)


def _lazy_declaration_under_an_override_returning_its_super(*, repaired: bool) -> _RemedyShape:
    return _lazy_declaration_shape(repaired=repaired, overrides=True)


@pytest.mark.usefixtures("isolate_global_registry")
@pytest.mark.parametrize(
    "shape",
    [
        _override_added_beside_listed,
        _override_replacing_a_flat_key,
        _mixed_operator_bag,
        _declared_head_with_generated_lookups,
        _override_returning_its_super,
        _child_override_building_the_copied_key,
        _grandchild_flat_copy,
        _two_mixed_heads,
        _lazy_declaration,
        _lazy_declaration_under_an_override_returning_its_super,
    ],
    ids=[
        "override-added-beside-listed",
        "override-replacing-a-flat-key",
        "mixed-operator-bag",
        "declared-head-with-generated-lookups",
        "override-returning-its-super",
        "child-override-building-the-copied-key",
        "grandchild-flat-copy",
        "two-mixed-heads",
        "lazy-declaration",
        "lazy-declaration-under-an-override-returning-its-super",
    ],
)
def test_a_collision_remedy_names_what_removes_each_emitted_source(
    shape: Callable[..., _RemedyShape],
) -> None:
    """Each source a colliding input field is emitted from names the change that removes it.

    A filter a ``get_filters()`` override publishes names that override and the key it
    returns, a flat copy's lookup the child set's own lever however deep, a generated
    lookup under a declared head its ``Meta.fields`` lookup list, a head several sources
    emit every one of them; an override returning ``super().get_filters()`` unchanged keeps
    the ``Meta.fields`` sentence. Following the remedy builds the schema.

    Raised while ``DjangoSchema(...)`` is built, before any request exists; the live sibling
    serving filter members the converter names apart is
    ``examples/fakeshop/test_query/test_filter_declarations_api.py::
    test_filter_input_names_preserve_digit_and_underscore_boundaries_over_http``.
    """
    filterset_cls, converter, remedy = shape(repaired=False)
    with pytest.raises(ConfigurationError) as error:
        _ = _converter_schema(filterset_cls, converter)
    assert str(error.value).endswith(f"{filterset_cls.__qualname__!r} {remedy}")

    repaired, converter, _remedy = shape(repaired=True)
    assert repaired.type_name_for() in str(_converter_schema(repaired, converter))


_DECLARED_NAME = (
    "rename or remove the declaration 'name' (disable an inherited one with `name = None`)"
)


def _stand_in_branch_filter(entries: object, *, declare: bool) -> type[FilterSet]:
    """A ``Branch`` set listing ``entries``, declaring a ``name`` filter when asked."""
    registry.clear()
    declarations = {"name": CharFilter(field_name="name")} if declare else {}
    meta = type("Meta", (), {"model": _BRANCH, "fields": entries})
    filterset_cls = type("StandInBranchFilter", (FilterSet,), {**declarations, "Meta": meta})
    assert issubclass(filterset_cls, FilterSet)
    return filterset_cls


@pytest.mark.usefixtures("isolate_global_registry")
@pytest.mark.parametrize(
    ("fields", "listed", "repaired_fields"),
    [
        (["name", "city"], "drop 'name' via Meta.fields / Meta.exclude", ["city"]),
        (
            {"name": ["exact"], "city": ["exact"]},
            "drop 'exact' from the Meta.fields lookup list of 'name'",
            {"name": [], "city": ["exact"]},
        ),
        (
            {"name": ["exact", "icontains"], "city": ["exact"]},
            (
                "drop 'exact' from the Meta.fields lookup list of 'name') and (drop 'icontains' "
                "from the Meta.fields lookup list of 'name'"
            ),
            {"name": [], "city": ["exact"]},
        ),
    ],
    ids=["field-list", "lookup-bag", "lookup-bag-with-a-generated-lookup"],
)
def test_a_declared_filter_standing_in_for_a_listed_one_names_both_changes(
    fields: object,
    listed: str,
    repaired_fields: object,
) -> None:
    """A declared filter named like the ``exact`` filter a ``Meta.fields`` entry generates.

    django-filter keeps the declaration in the generated filter's place, so removing the
    declaration alone publishes the generated filter under the same name: the remedy names
    the declaration's change and the entry's together, and making both builds the schema.

    Raised while ``DjangoSchema(...)`` is built, before any request exists; the live sibling
    serving filter members the converter names apart is
    ``examples/fakeshop/test_query/test_filter_declarations_api.py::
    test_filter_input_names_preserve_digit_and_underscore_boundaries_over_http``.
    """
    converter = _MembersAlike("name", "city")
    with pytest.raises(ConfigurationError) as error:
        _ = _converter_schema(_stand_in_branch_filter(fields, declare=True), converter)
    assert str(error.value).endswith(
        f"generates them from members 'name' and 'city'. ({_DECLARED_NAME[0].upper()}"
        f"{_DECLARED_NAME[1:]}) and ({listed}), or drop 'city' via Meta.fields / Meta.exclude.",
    )
    with pytest.raises(ConfigurationError, match="generates them from members 'name' and 'city'"):
        _ = _converter_schema(_stand_in_branch_filter(fields, declare=False), converter)
    repaired = _stand_in_branch_filter(repaired_fields, declare=False)
    assert repaired.type_name_for() in str(_converter_schema(repaired, converter))


def _stand_in_parent_filter(entries: object, *, declare: bool) -> type[FilterSet]:
    """A ``Branch`` set copying a shelf set listing ``entries``, declaring ``code`` when asked."""
    registry.clear()
    _remedy_child_nodes()
    declarations = {"code": CharFilter(field_name="code")} if declare else {}
    child_meta = type("Meta", (), {"model": _SHELF, "fields": entries})
    child = type("StandInShelfFilter", (FilterSet,), {**declarations, "Meta": child_meta})
    meta = type("Meta", (), {"model": _BRANCH, "fields": {"shelves__code": ["istartswith"]}})
    shelves = RelatedFilter(child, field_name="shelves")
    filterset_cls = type(
        "StandInParentFilter",
        (FilterSet,),
        {"shelves": shelves, "Meta": meta},
    )
    assert issubclass(filterset_cls, FilterSet)
    return filterset_cls


def _stand_in_lookups_alike(filterset_cls: type[FilterSet]) -> NameConverter:
    """Name ``exact`` and ``istartswith`` alike in the set's ``shelves_code`` operator bag."""
    return _BagLookupsAlike(filterset_cls.type_name_for("shelves_code"), "exact", "istartswith")


@pytest.mark.usefixtures("isolate_global_registry")
@pytest.mark.parametrize(
    ("child_fields", "listed", "repaired_fields"),
    [
        (["code", "topic"], "drop 'code' on {child} via Meta.fields / Meta.exclude", ["topic"]),
        (
            {"code": ["exact"], "topic": ["exact"]},
            "drop 'exact' from the Meta.fields lookup list of 'code' on {child}",
            {"code": [], "topic": ["exact"]},
        ),
    ],
    ids=["child-field-list", "child-lookup-bag"],
)
def test_a_flat_copy_of_a_child_declaration_standing_in_for_a_listed_one_names_both_changes(
    child_fields: object,
    listed: str,
    repaired_fields: object,
) -> None:
    """A flat copy of a child declaration named like the child's generated ``exact`` filter.

    The copied lookup names the child's declaration and the child's ``Meta.fields`` entry,
    each on the child set, beside the parent's own lookup list; making the child's two
    changes builds the schema.

    Raised while ``DjangoSchema(...)`` is built, before any request exists; the live sibling
    serving a set's flat copies is
    ``examples/fakeshop/test_query/test_filter_declarations_api.py::
    test_flat_filter_hiding_uses_the_set_that_actually_declares_the_branch``.
    """
    refused = _stand_in_parent_filter(child_fields, declare=True)
    with pytest.raises(ConfigurationError) as error:
        _ = _converter_schema(refused, _stand_in_lookups_alike(refused))
    child = "StandInShelfFilter"
    assert str(error.value).endswith(
        "generates them from lookups 'istartswith' and 'exact'. Drop 'istartswith' from the "
        f"Meta.fields lookup list of 'shelves__code', or (rename or remove the declaration 'code' "
        f"on {child} (disable an inherited one with `code = None`)) and "
        f"({listed.format(child=child)}).",
    )
    alone = _stand_in_parent_filter(child_fields, declare=False)
    with pytest.raises(ConfigurationError, match="generates them from lookups 'istartswith'"):
        _ = _converter_schema(alone, _stand_in_lookups_alike(alone))
    repaired = _stand_in_parent_filter(repaired_fields, declare=False)
    assert repaired.type_name_for() in str(
        _converter_schema(repaired, _stand_in_lookups_alike(repaired)),
    )


def _declared_bag_set(
    name: str,
    declarations: Mapping[str, Filter | None],
    fields: dict[str, list[str]],
    base: type[FilterSet] = FilterSet,
) -> type[FilterSet]:
    """Build a ``Branch`` filter set holding ``declarations`` beside the ``fields`` lookups."""
    meta = type("Meta", (), {"model": _BRANCH, "fields": fields})
    filterset_cls = type(name, (base,), {**declarations, "Meta": meta})
    assert issubclass(filterset_cls, FilterSet)
    return filterset_cls


def _declared_head_beside_a_listed_lookup(*, repaired: bool) -> _RemedyShape:
    registry.clear()
    key = "name_exact" if repaired else "name"
    declared = _declared_bag_set(
        "DeclaredBagBranchFilter",
        {key: CharFilter(field_name="name")},
        {"name": ["icontains"]},
    )
    return (
        declared,
        _BagLookupsAlike(declared.type_name_for("name"), "exact", "icontains"),
        (
            "generates them from lookups 'icontains' and 'exact'. Drop 'icontains' from the "
            f"Meta.fields lookup list of 'name', or {_DECLARED_NAME}."
        ),
    )


def _declared_lookup_keyed_as_the_head(*, repaired: bool) -> _RemedyShape:
    registry.clear()
    declarations = {} if repaired else {"name": CharFilter("name", lookup_expr="icontains")}
    declared = _declared_bag_set("DeclaredLookupBranchFilter", declarations, {"name": ["iexact"]})
    return (
        declared,
        _BagLookupsAlike(declared.type_name_for("name"), "icontains", "iexact"),
        (
            "generates them from lookups 'iexact' and 'icontains'. Drop 'iexact' from the "
            f"Meta.fields lookup list of 'name', or {_DECLARED_NAME}."
        ),
    )


def _inherited_declaration_beside_a_listed_lookup(*, repaired: bool) -> _RemedyShape:
    registry.clear()
    base = _declared_bag_set("DeclaringBranchFilter", {"name": CharFilter("name")}, {})
    disabled: dict[str, Filter | None] = {"name": None} if repaired else {}
    inheriting = _declared_bag_set(
        "InheritingBranchFilter",
        disabled,
        {"name": ["icontains"]},
        base,
    )
    return (
        inheriting,
        _BagLookupsAlike(inheriting.type_name_for("name"), "exact", "icontains"),
        (
            "generates them from lookups 'icontains' and 'exact'. Drop 'icontains' from the "
            f"Meta.fields lookup list of 'name', or {_DECLARED_NAME}."
        ),
    )


def _flat_copy_of_a_child_declaration(*, repaired: bool) -> _RemedyShape:
    registry.clear()
    _remedy_child_nodes()
    declarations = {} if repaired else {"code": CharFilter(field_name="code")}
    meta = type("Meta", (), {"model": _SHELF, "fields": {"code": ["icontains"]}})
    child = type("DeclaringShelfFilter", (FilterSet,), {**declarations, "Meta": meta})
    assert issubclass(child, FilterSet)
    parent = _declared_bag_set(
        "CopyingBranchFilter",
        {"shelves": RelatedFilter(child, field_name="shelves")},
        {"name": ["exact"]},
    )
    return (
        parent,
        _BagLookupsAlike(parent.type_name_for("shelves_code"), "exact", "icontains"),
        (
            "generates them from lookups 'icontains' and 'exact'. Drop 'icontains' from the "
            "Meta.fields lookup list of 'code' on DeclaringShelfFilter, or rename or remove the "
            "declaration 'code' on DeclaringShelfFilter (disable an inherited one with "
            "`code = None`)."
        ),
    )


def _declaration_keyed_like_a_flat_copy(*, repaired: bool) -> _RemedyShape:
    registry.clear()
    _remedy_child_nodes()
    meta = type("Meta", (), {"model": _SHELF, "fields": {"code": ["icontains"]}})
    child = type("CopiedShelfFilter", (FilterSet,), {"Meta": meta})
    assert issubclass(child, FilterSet)
    declarations: dict[str, Filter | None] = {"shelves": RelatedFilter(child, "shelves")}
    if not repaired:
        declarations["shelves__code"] = CharFilter(field_name="shelves__code")
    parent = _declared_bag_set("RekeyingBranchFilter", declarations, {"name": ["exact"]})
    return (
        parent,
        _BagLookupsAlike(parent.type_name_for("shelves__code"), "exact", "icontains"),
        (
            "generates them from lookups 'exact' and 'icontains'. Rename or remove the "
            "declaration 'shelves__code' (disable an inherited one with `shelves__code = None`), "
            "or drop 'icontains' from the Meta.fields lookup list of 'code' on CopiedShelfFilter."
        ),
    )


def _declaration_beside_an_override_lookup(*, repaired: bool) -> _RemedyShape:
    registry.clear()

    class OverridingBranchFilter(FilterSet):
        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            filters = super().get_filters()
            filters["name__icontains"] = CharFilter(field_name="name", lookup_expr="icontains")
            return filters

        class Meta:
            model = _BRANCH
            fields: list[str] = []

    declarations = {} if repaired else {"name": CharFilter(field_name="name")}
    declared = _declared_bag_set(
        "DeclaredOverridingFilter",
        declarations,
        {},
        OverridingBranchFilter,
    )
    return (
        declared,
        _BagLookupsAlike(declared.type_name_for("name"), "exact", "icontains"),
        (
            "generates them from lookups 'exact' and 'icontains'. Rename or remove the "
            "declaration 'name' (disable an inherited one with `name = None`), or rename or "
            "remove 'name__icontains' in what DeclaredOverridingFilter.get_filters() returns."
        ),
    )


def _override_replacing_a_declaration(*, repaired: bool) -> _RemedyShape:
    registry.clear()

    class ReplacingDeclarationFilter(FilterSet):
        name = CharFilter(field_name="name")

        @classmethod
        @override
        def get_filters(cls) -> OrderedDict[str, Filter]:
            filters = super().get_filters()
            if repaired:
                _ = filters.pop("name")
            else:
                filters["name"] = CharFilter(field_name="name")
            return filters

        class Meta:
            model = _BRANCH
            fields = {"name": ["icontains"]}

    return (
        ReplacingDeclarationFilter,
        _BagLookupsAlike(ReplacingDeclarationFilter.type_name_for("name"), "exact", "icontains"),
        (
            "generates them from lookups 'icontains' and 'exact'. Drop 'icontains' from the "
            "Meta.fields lookup list of 'name', or rename or remove 'name' in what "
            f"{ReplacingDeclarationFilter.__qualname__}.get_filters() returns."
        ),
    )


@pytest.mark.usefixtures("isolate_global_registry")
@pytest.mark.parametrize(
    "shape",
    [
        pytest.param(_declared_head_beside_a_listed_lookup, id="declared-head"),
        pytest.param(_declared_lookup_keyed_as_the_head, id="declared-lookup-keyed-as-the-head"),
        pytest.param(_inherited_declaration_beside_a_listed_lookup, id="inherited-declaration"),
        pytest.param(_flat_copy_of_a_child_declaration, id="flat-copy-of-a-child-declaration"),
        pytest.param(_declaration_keyed_like_a_flat_copy, id="declaration-keyed-like-a-flat-copy"),
        pytest.param(_declaration_beside_an_override_lookup, id="declaration-beside-an-override"),
        pytest.param(_override_replacing_a_declaration, id="override-replacing-a-declaration"),
    ],
)
def test_a_declared_operator_bag_lookup_names_its_declaration(
    shape: Callable[..., _RemedyShape],
) -> None:
    """An operator-bag lookup a declaration emits names that declaration, never a lookup list.

    A declaration keyed as its head (with or without a ``lookup_expr``, inherited, or held by
    the child set a flat copy copies, named on that set) shares the head's operator bag; no
    ``Meta.fields`` edit removes it, so the refusal says to rename or remove it, an inherited
    one disabled with ``name = None``; one a ``get_filters()`` override replaces names that
    override and its key instead. Following the declaration's remedy builds the schema.

    Raised while ``DjangoSchema(...)`` is built, before any request exists; the live sibling
    serving filter members the converter names apart is
    ``examples/fakeshop/test_query/test_filter_declarations_api.py::
    test_filter_input_names_preserve_digit_and_underscore_boundaries_over_http``.
    """
    filterset_cls, converter, remedy = shape(repaired=False)
    with pytest.raises(ConfigurationError) as error:
        _ = _converter_schema(filterset_cls, converter)
    assert str(error.value).endswith(f"{filterset_cls.__qualname__!r} {remedy}")

    repaired, converter, _remedy = shape(repaired=True)
    assert repaired.type_name_for() in str(_converter_schema(repaired, converter))
