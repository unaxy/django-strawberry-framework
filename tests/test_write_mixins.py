"""Pins for the write-flavor substrate shared by every ``Mutation`` family.

Covers ``django_strawberry_framework/write_mixins.py``: the shared ``Meta``
vocabulary each flavor composes its allowed keys from; the ``Meta`` validation
primitives (``normalize_meta_field_selection``,
``require_subclass`` / ``require_model_class`` / ``require_operation``,
``_validate_permission_classes``, ``validate_select_for_update``,
``model_backed_permission_and_lock``), including their hostile-input reads; the
declaration-ledger factory and the ``Meta``-validating metaclass; the frozen
validated snapshot and the sealed ``_mutation_meta`` head; and the shared
phase-2.5 drain (``bind_write_declarations``); and, once per flavor, the shared
``Meta`` rules each flavor's own ``_validate_meta`` applies.

Class-creation and bind contracts a request cannot express: every row here
raises or stashes at declaration / finalize time. The flavors' wire behavior is
live in ``examples/fakeshop/test_query/``.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterator
from types import SimpleNamespace

import pytest
from apps.products import models as product_models
from django import forms
from django.utils.functional import SimpleLazyObject, lazy
from django.utils.translation import gettext_lazy

from django_strawberry_framework import (
    DjangoModelPermission,
    DjangoMutation,
    DjangoType,
    finalize_django_types,
)
from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.forms.sets import (
    _ALLOWED_MODELFORM_META_KEYS,
    _ALLOWED_PLAIN_FORM_META_KEYS,
    DjangoFormMutation,
    DjangoModelFormMutation,
    bind_form_mutations,
    iter_form_mutations,
)
from django_strawberry_framework.mutations.inputs import _materialized_names
from django_strawberry_framework.mutations.operations import NON_DELETE_WRITE_OPERATIONS
from django_strawberry_framework.mutations.sets import (
    _ALLOWED_MUTATION_META_KEYS,
    bind_mutations,
    iter_mutations,
)
from django_strawberry_framework.registry import registry
from django_strawberry_framework.rest_framework.sets import (
    _ALLOWED_SERIALIZER_META_KEYS,
    SerializerMutation,
)
from django_strawberry_framework.write_mixins import (
    COMMON_WRITE_META_KEYS,
    MODEL_BACKED_WRITE_META_KEYS,
    DeclarationRegistry,
    DjangoMutationMetaclass,
    _validate_permission_classes,
    _ValidatedMutationMeta,
    backing_model_of,
    bind_write_declarations,
    make_declaration_registry,
    model_backed_permission_and_lock,
    normalize_meta_field_selection,
    require_model_class,
    require_operation,
    require_subclass,
    validate_select_for_update,
)
from tests._idioms import (
    UNHASHABLE_AND_NON_STRING_OPERATIONS,
    HostileHashStr,
    HostileRepr,
    InheritingModelPermission,
    ModelSerializerBase,
    OverridingModelPermission,
    canonical_order,
    scrambled,
)

pytestmark = pytest.mark.usefixtures("isolate_global_registry")


def _create_item_mutation() -> type[DjangoMutation]:
    """A ``create`` ``DjangoMutation`` over the products ``Item`` model."""

    class CreateItem(DjangoMutation):
        class Meta:
            model = product_models.Item
            operation = "create"

    return CreateItem


def _meta_class(**attrs: object) -> type[object]:
    """A ``Meta`` class carrying exactly ``attrs``, the shape ``_validate_meta`` reads."""
    return type("Meta", (), attrs)


def test_write_flavor_meta_vocabulary_composition() -> None:
    """All write flavors compose their allowed Meta keys from the mutation foundation vocabulary."""
    assert frozenset({"fields", "exclude", "permission_classes"}) == COMMON_WRITE_META_KEYS
    assert (
        COMMON_WRITE_META_KEYS | frozenset({"operation", "select_for_update"})
    ) == MODEL_BACKED_WRITE_META_KEYS
    assert (
        MODEL_BACKED_WRITE_META_KEYS
        | frozenset(
            {"model", "input_class", "partial_input_class"},
        )
    ) == _ALLOWED_MUTATION_META_KEYS
    assert (
        MODEL_BACKED_WRITE_META_KEYS
        | frozenset(
            {
                "form_class",
            },
        )
    ) == _ALLOWED_MODELFORM_META_KEYS
    assert (
        COMMON_WRITE_META_KEYS
        | frozenset(
            {
                "form_class",
            },
        )
    ) == _ALLOWED_PLAIN_FORM_META_KEYS
    assert (
        MODEL_BACKED_WRITE_META_KEYS
        | frozenset(
            {
                "serializer_class",
                "optional_fields",
                "injected_fields",
                "nested_fields",
            },
        )
    ) == _ALLOWED_SERIALIZER_META_KEYS


def test_make_declaration_registry_dedupes_and_rejects_post_finalize() -> None:
    """The factory-built declaration registry dedupes and rejects post-finalize.

    The ``make_declaration_registry`` factory single-sources the dedup / clear /
    post-finalize reject; a fresh registry over a disjoint list still dedupes by
    identity and rejects a declaration after finalization.
    """
    reg: DeclarationRegistry[type[object]] = make_declaration_registry("ProbeFlavor")

    class Probe:
        pass

    reg.register(Probe)
    reg.register(Probe)  # identity dedup
    assert reg.iter_().count(Probe) == 1
    assert reg.iter_() == (Probe,)

    reg.clear()
    assert reg.iter_() == ()

    class ItemType(DjangoType):
        class Meta:
            model = product_models.Item
            fields = ("id", "name")
            primary = True

    assert registry.get(product_models.Item) is ItemType

    finalize_django_types()
    remedy = (
        r"ProbeFlavor Probe after finalization; declare it before finalize_django_types\(\), "
        r"or call registry\.clear\(\) first if this is a test\."
    )
    with pytest.raises(ConfigurationError, match=remedy):
        reg.register(Probe)


def test_mutation_metaclass_validates_registers_and_skips_abstract() -> None:
    """The metaclass single-sources validate-then-register over each base's register hook.

    ``DjangoMutationMetaclass`` is the spec-038 Decision 13 twin of
    ``make_declaration_registry``: over a probe register hook it still skips a
    no-``Meta`` base, validates + registers a concrete subclass, and keeps ledgers
    disjoint when two bases supply different hooks.
    """
    ledger_a: list[type] = []
    ledger_b: list[type] = []

    class BaseA(metaclass=DjangoMutationMetaclass):
        _mutation_meta = None
        _register_declaration = staticmethod(ledger_a.append)

        @classmethod
        def _validate_meta(cls, _meta: type) -> str:
            return f"a:{cls.__name__}"

    class BaseB(metaclass=DjangoMutationMetaclass):
        _mutation_meta = None
        _register_declaration = staticmethod(ledger_b.append)

        @classmethod
        def _validate_meta(cls, _meta: type) -> str:
            return f"b:{cls.__name__}"

    class AbstractA(BaseA):
        pass

    assert AbstractA._mutation_meta is None
    assert ledger_a == []

    class ConcreteA(BaseA):
        class Meta:
            pass

    class ConcreteB(BaseB):
        class Meta:
            pass

    assert ConcreteA._mutation_meta == "a:ConcreteA"
    assert ConcreteB._mutation_meta == "b:ConcreteB"
    assert ledger_a == [ConcreteA]
    assert ledger_b == [ConcreteB]


def test_require_subclass_accepts_expected_and_rejects_with_rendered_value() -> None:
    """The shared Meta type-gate returns the class or raises naming the rendered value."""

    class Expected:
        pass

    class Child(Expected):
        pass

    assert (
        require_subclass(
            "Probe",
            Child,
            base_label="ProbeBase",
            key="backing",
            expected=Expected,
            expected_label="Expected",
        )
        is Child
    )

    with pytest.raises(ConfigurationError) as exc:
        require_subclass(
            "Probe",
            "Expected",
            base_label="ProbeBase",
            key="backing",
            expected=Expected,
            expected_label="Expected",
        )
    assert str(exc.value) == (
        "ProbeBase Probe.Meta.backing must be a Expected subclass; got 'Expected'."
    )

    with pytest.raises(ConfigurationError, match=r"belongs on OtherBase"):
        require_subclass(
            "Probe",
            object,
            base_label="ProbeBase",
            key="backing",
            expected=Expected,
            expected_label="Expected",
            note="(A plain value belongs on OtherBase.)",
        )


@pytest.mark.parametrize("operation", ["create", "update"])
def test_require_operation_returns_an_operation_in_the_allowed_set(operation: str) -> None:
    """An operation the flavor's set holds is returned as declared."""
    assert (
        require_operation(
            "ProbeBase",
            "Probe",
            _meta_class(operation=operation),
            allowed=NON_DELETE_WRITE_OPERATIONS,
        )
        == operation
    )


@pytest.mark.parametrize(
    ("attrs", "got"),
    [
        pytest.param({"operation": "delete"}, "'delete'", id="delete"),
        pytest.param({}, "None", id="unset"),
    ],
)
def test_require_operation_refuses_a_delete_or_an_unset_operation_with_the_redirect(
    attrs: dict[str, object],
    got: str,
) -> None:
    """A set without ``delete`` ends every refusal, an unset operation's too, with the redirect."""
    with pytest.raises(ConfigurationError) as exc:
        require_operation(
            "ProbeBase",
            "Probe",
            _meta_class(**attrs),
            allowed=NON_DELETE_WRITE_OPERATIONS,
        )
    assert str(exc.value) == (
        "ProbeBase Probe.Meta.operation must be one of ['create', 'update']; "
        f"got {got}. {_NO_DELETE_NOTE}"
    )


def test_require_model_class_accepts_model_and_rejects_string_or_instance() -> None:
    """The shared model-class gate returns the model or raises at class-creation wording."""
    assert (
        require_model_class("Probe", product_models.Item, base_label="ProbeBase")
        is product_models.Item
    )
    with pytest.raises(ConfigurationError, match="must be a Django model class"):
        require_model_class("Probe", "Item", base_label="ProbeBase")
    with pytest.raises(ConfigurationError, match="must be a Django model class"):
        require_model_class("Probe", product_models.Item(), base_label="ProbeBase")


def test_normalize_meta_field_selection_returns_normalized_pair() -> None:
    """The shared fields/exclude pair normalizes both keys with one flavor label."""
    assert normalize_meta_field_selection(
        _meta_class(fields=["name"], exclude=None),
        flavor="DjangoMutation",
        fields_ordered=False,
    ) == (("name",), None)
    with pytest.raises(ConfigurationError, match="not a bare string"):
        normalize_meta_field_selection(
            _meta_class(fields="name", exclude=None),
            flavor="DjangoMutation",
            fields_ordered=False,
        )


@pytest.mark.parametrize("kind", [set, frozenset])
def test_normalize_meta_field_selection_takes_a_set_only_where_fields_are_unordered(
    kind: type[set[str] | frozenset[str]],
) -> None:
    """A set ``Meta.fields`` is stored sorted where unordered and refused where ordered."""
    declared = scrambled(
        kind,
        (
            "name",
            "city",
            "code",
            "notes",
            "topic",
        ),
    )
    meta = _meta_class(fields=declared, exclude=None)

    assert normalize_meta_field_selection(
        meta,
        flavor="DjangoMutation",
        fields_ordered=False,
    ) == (tuple(canonical_order(declared)), None)
    with pytest.raises(ConfigurationError, match="ordered sequence of field name strings"):
        normalize_meta_field_selection(meta, flavor="SerializerMutation", fields_ordered=True)


def test_model_backed_permission_and_lock_defaults_and_explicit_opt_out() -> None:
    """Model-backed flavors share the DjangoModelPermission default + FOR UPDATE pair."""
    classes, lock = model_backed_permission_and_lock(
        "Probe",
        _meta_class(),
        flavor="DjangoMutation",
    )
    assert classes == (DjangoModelPermission,)
    assert lock is True

    classes, lock = model_backed_permission_and_lock(
        "Probe",
        _meta_class(select_for_update=False, permission_classes=[]),
        flavor="DjangoMutation",
    )
    assert classes == ()
    assert lock is False


def test_bind_write_declarations_stashes_model_less_payload_and_slots() -> None:
    """The shared drain writes the three bind-output slots both ledgers fill."""

    class ProbeForm(forms.Form):
        name = forms.CharField()

    class BindOutputsProbe(DjangoFormMutation):
        class Meta:
            form_class = ProbeForm
            permission_classes = []

    bind_write_declarations(
        cache={},
        iterate=lambda: (BindOutputsProbe,),
        resolve_object_type=lambda _cls, _meta: None,
    )
    assert BindOutputsProbe._primary_type is None
    assert BindOutputsProbe._input_class is not None
    assert BindOutputsProbe._payload_type_name == "BindOutputsProbePayload"
    assert "BindOutputsProbePayload" in _materialized_names


def test_backing_model_of_refuses_a_model_less_snapshot() -> None:
    """Only a model-backed snapshot names a model; the plain form flavor's is a ``TypeError``."""

    class ProbeForm(forms.Form):
        name = forms.CharField()

    class ModelLessProbe(DjangoFormMutation):
        class Meta:
            form_class = ProbeForm
            permission_classes = []

    assert ModelLessProbe._mutation_meta.model is None
    with pytest.raises(TypeError, match="expected the type the source guarantees"):
        _ = backing_model_of(ModelLessProbe._mutation_meta)


def test_model_and_plain_form_binds_ride_bind_write_declarations() -> None:
    """Both declaration-ledger drains stash payload + slots through one shared drain."""
    # Both public drains delegate to the one shared body ...
    assert "bind_write_declarations" in bind_mutations.__code__.co_names
    assert "bind_write_declarations" in bind_form_mutations.__code__.co_names
    assert bind_form_mutations.__globals__["bind_write_declarations"] is bind_write_declarations
    # ... which is the single site stashing payload + slots.
    assert "build_payload_type" in bind_write_declarations.__code__.co_names


@pytest.mark.parametrize("invalid_op", UNHASHABLE_AND_NON_STRING_OPERATIONS)
def test_require_operation_rejects_unhashable_and_non_string_operation(
    invalid_op: object,
) -> None:
    """require_operation raises ConfigurationError for unhashable or non-string operations."""
    with pytest.raises(
        ConfigurationError,
        match=r"Meta\.operation must be one of \['create', 'update'\]; got ",
    ):
        require_operation(
            "DjangoModelFormMutation",
            "BadOpMutation",
            _meta_class(operation=invalid_op),
            allowed=NON_DELETE_WRITE_OPERATIONS,
        )


def test_require_model_class_hostile_repr_propagates() -> None:
    """The rejection renders the value through its own ``__repr__``; what that raises propagates."""
    hostile = HostileRepr()
    with pytest.raises(RuntimeError, match="HostileRepr exploded"):
        require_model_class("Probe", hostile, base_label="DjangoMutation")


def test_validate_select_for_update_hostile_repr_propagates() -> None:
    """The non-bool rejection renders the value through its own ``__repr__``; it propagates."""
    hostile = HostileRepr()

    class BadMeta:
        select_for_update = hostile

    with pytest.raises(RuntimeError, match="HostileRepr exploded"):
        validate_select_for_update("DjangoMutation", "Probe", BadMeta)


def test_validate_select_for_update_refuses_a_lazy_bool() -> None:
    """A lazy proxy over a bool is no bool: it is refused by its real class, unevaluated."""
    evaluated: list[object] = []

    def _factory() -> bool:
        evaluated.append(1)
        return True

    class LazyMeta:
        select_for_update = SimpleLazyObject(_factory)

    with pytest.raises(ConfigurationError, match="select_for_update must be a bool"):
        validate_select_for_update("DjangoMutation", "Probe", LazyMeta)
    assert evaluated == []


def test_validate_permission_classes_messages_open_with_the_site() -> None:
    """Every message opens with ``site``; the model-backed pair builds its own from the flavor."""
    with pytest.raises(
        ConfigurationError,
        match=(
            r"^login_mutation\(\) permission_classes must be a sequence of permission "
            r"classes; got 'bad_sequence'\.$"
        ),
    ):
        _validate_permission_classes("login_mutation() permission_classes", "bad_sequence")

    with pytest.raises(
        ConfigurationError,
        match=(
            r"^CustomFlavor BadPermsMutation\.Meta\.permission_classes entry 123 is not a "
            r"permission class exposing has_permission"
        ),
    ):
        _validate_permission_classes(
            "CustomFlavor BadPermsMutation.Meta.permission_classes",
            [123],
        )

    with pytest.raises(
        ConfigurationError,
        match=(
            r"^DjangoModelFormMutation BadPermsMutation\.Meta\.permission_classes entry "
            r"123 is not a permission class exposing has_permission"
        ),
    ):
        model_backed_permission_and_lock(
            "BadPermsMutation",
            _meta_class(permission_classes=[123]),
            flavor="DjangoModelFormMutation",
        )


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param(DjangoModelPermission, id="bare"),
        pytest.param(InheritingModelPermission, id="inheriting-subclass"),
    ],
)
def test_validate_permission_classes_model_less_refuses_an_unoverridden_model_permission(
    entry: type[DjangoModelPermission],
) -> None:
    """``model_less=True`` refuses a ``DjangoModelPermission`` that keeps the base hook.

    That hook reads the mutation's model, which a model-less surface never has.
    """
    with pytest.raises(ConfigurationError) as excinfo:
        _validate_permission_classes("Probe.Meta.permission_classes", [entry], model_less=True)

    assert excinfo.type is ConfigurationError
    assert str(excinfo.value) == (
        f"Probe.Meta.permission_classes includes {entry.__name__}, a DjangoModelPermission "
        "that does not override has_permission; it requires a model and this surface has "
        "none. Override has_permission without calling the base hook, omit permission_classes "
        "for this surface's default, or set [] to allow any."
    )


@pytest.mark.parametrize(
    ("entry", "model_less"),
    [
        pytest.param(OverridingModelPermission, True, id="model-less-overriding-subclass"),
        pytest.param(DjangoModelPermission, False, id="model-backed-bare"),
        pytest.param(InheritingModelPermission, False, id="model-backed-inheriting-subclass"),
        pytest.param(OverridingModelPermission, False, id="model-backed-overriding-subclass"),
    ],
)
def test_validate_permission_classes_admits_a_model_permission_whose_hook_has_a_model(
    entry: type[DjangoModelPermission],
    *,
    model_less: bool,
) -> None:
    """A subclass overriding ``has_permission`` is admitted model-less; a model-backed one admits all.

    Only the base hook reads the mutation's model, so a model-less surface admits an override
    and a model-backed surface, which has a model, admits the base hook and both subclasses.
    """
    site = "Probe.Meta.permission_classes"
    assert _validate_permission_classes(site, [entry], model_less=model_less) == (entry,)


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("DjangoModelPermission", id="str"),
        pytest.param(b"DjangoModelPermission", id="bytes"),
        pytest.param(bytearray(b"DjangoModelPermission"), id="bytearray"),
        pytest.param(memoryview(b"DjangoModelPermission"), id="memoryview"),
        pytest.param(gettext_lazy("DjangoModelPermission"), id="lazy-translation"),
        pytest.param(
            SimpleLazyObject(lambda: gettext_lazy("DjangoModelPermission")),
            id="simple-lazy-over-lazy",
        ),
        pytest.param(SimpleLazyObject(lambda: "DjangoModelPermission"), id="simple-lazy-str"),
        pytest.param(lazy(lambda: [DjangoModelPermission], list)(), id="lazy-translation-list"),
    ],
)
def test_validate_permission_classes_refuses_a_text_atom_as_a_sequence(value: object) -> None:
    """A text atom is one name, never a sequence of permission classes.

    Iterated, it would surface a misleading per-character "entry 'D' is not a permission
    class". A lazy translation string walks its text the same way, a ``SimpleLazyObject`` is
    read as the object it stands for, and every lazy ``Promise`` is text whatever result
    class it wraps, so a lazy list is refused with it.
    """
    with pytest.raises(
        ConfigurationError,
        match=r"^Probe\.Meta\.permission_classes must be a sequence of permission classes",
    ):
        _validate_permission_classes("Probe.Meta.permission_classes", value)


def test_validate_permission_classes_reads_a_simple_lazy_list_as_the_list() -> None:
    """A ``SimpleLazyObject`` over a list of classes is that list."""
    assert _validate_permission_classes(
        "Probe.Meta.permission_classes",
        SimpleLazyObject(lambda: [DjangoModelPermission]),
    ) == (DjangoModelPermission,)


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(DjangoModelPermission, id="bare-class"),
        pytest.param(SimpleLazyObject(lambda: DjangoModelPermission), id="simple-lazy-bare-class"),
        pytest.param(5, id="non-iterable"),
        pytest.param(SimpleLazyObject(lambda: 5), id="simple-lazy-non-iterable"),
    ],
)
def test_validate_permission_classes_refuses_a_bare_class_or_non_iterable(value: object) -> None:
    """A bare class or a non-iterable is no sequence, read through a ``SimpleLazyObject`` too."""
    with pytest.raises(
        ConfigurationError,
        match=r"^Probe\.Meta\.permission_classes must be a sequence of permission classes; got ",
    ):
        _validate_permission_classes("Probe.Meta.permission_classes", value)


def test_validate_permission_classes_reads_a_simple_lazy_none_as_unset() -> None:
    """A ``SimpleLazyObject`` over ``None`` is the unset value: the surface's default applies."""
    assert _validate_permission_classes(
        "Probe.Meta.permission_classes",
        SimpleLazyObject(lambda: None),
    ) == (DjangoModelPermission,)


def test_require_operation_reads_a_hostile_hash_operation_as_its_text() -> None:
    """The shared operation check reads the operation as plain text, never hashing it."""
    operation = require_operation(
        "SerializerMutation",
        "HashOpMutation",
        _meta_class(operation=HostileHashStr("create")),
        allowed=NON_DELETE_WRITE_OPERATIONS,
    )
    assert operation == "create"
    assert type(operation) is str


def test_whole_record_swap_and_deletion_on_a_real_mutation_class_are_sealed() -> None:
    """A mutation class's validated ``_mutation_meta`` head refuses reassignment and deletion.

    The metaclass guard (``DjangoMutationMetaclass.__setattr__`` /
    ``__delattr__``) refuses a post-creation rebind or deletion of
    ``_mutation_meta`` through those methods: a ``has_permission`` hook receives
    the mutation class, so an unguarded head would let one request replace the validated record
    wholesale with a hook-chosen namespace (the empty allow-any posture) - the
    persistent cross-request bypass the frozen snapshot closes at the field
    level. Creation time is the one honored write, so the guards are unreachable
    from a live request and are earned here at the unit tier. Related bind
    outputs (``_primary_type`` etc.) are unaffected.
    """
    sealed = _create_item_mutation()
    original = sealed._mutation_meta
    hook_chosen = SimpleNamespace(permission_classes=())
    with pytest.raises(ConfigurationError, match="sealed and cannot be rebound"):
        # basedpyright: the hook-chosen namespace is the hostile rebind under test; the slot is
        # typed as the validated record
        sealed._mutation_meta = hook_chosen  # pyright: ignore[reportAttributeAccessIssue]
    with pytest.raises(ConfigurationError, match="sealed and cannot be deleted"):
        del sealed._mutation_meta
    # The validated record survived both attempts, record identity included.
    assert isinstance(sealed._mutation_meta, _ValidatedMutationMeta)
    assert sealed._mutation_meta is original
    assert sealed._mutation_meta.permission_classes == (DjangoModelPermission,)
    # Unrelated class attributes (the bind's outputs) stay writable and deletable:
    # the head seal narrows ONLY the ``_mutation_meta`` head.
    sealed._primary_type = DjangoType
    assert sealed._primary_type is DjangoType
    del sealed._primary_type
    assert "_primary_type" not in sealed.__dict__


def _assign_empty_tuple(record: object, name: str) -> None:
    setattr(record, name, ())


def _assign_none(record: object, name: str) -> None:
    setattr(record, name, None)


@pytest.mark.parametrize(
    ("attempt", "name", "message"),
    [
        pytest.param(
            _assign_empty_tuple,
            "permission_classes",
            "cannot assign to field 'permission_classes'",
            id="assign-permission-classes",
        ),
        pytest.param(
            _assign_none,
            "model",
            "cannot assign to field 'model'",
            id="assign-model",
        ),
        pytest.param(
            delattr,
            "permission_classes",
            "cannot delete field 'permission_classes'",
            id="delete-permission-classes",
        ),
        pytest.param(delattr, "model", "cannot delete field 'model'", id="delete-model"),
    ],
)
def test_validated_mutation_meta_record_refuses_slot_writes_and_deletes(
    attempt: Callable[[object, str], None],
    name: str,
    message: str,
) -> None:
    """The validated snapshot is a frozen record.

    The record is the per-request authorization source (``run_permission_classes``
    reads ``type(self)._mutation_meta.permission_classes``), so attribute
    reassignment and deletion raise ``FrozenInstanceError``. A consumer who needs
    different authorization declares a new mutation class.
    """
    snapshot = _create_item_mutation()._mutation_meta
    with pytest.raises(dataclasses.FrozenInstanceError) as excinfo:
        attempt(snapshot, name)

    assert (excinfo.type, str(excinfo.value)) == (dataclasses.FrozenInstanceError, message)
    # The validated configuration is untouched by the attempt.
    assert snapshot.permission_classes == (DjangoModelPermission,)
    assert snapshot.operation == "create"


# ---------------------------------------------------------------------------
# The shared Meta rules, pinned once per flavor's ``_validate_meta``
# ---------------------------------------------------------------------------


def _item_model_form_meta() -> dict[str, object]:
    """The ``Meta`` keys backing a ``DjangoModelFormMutation`` over products ``Item``."""

    class ItemModelForm(forms.ModelForm[product_models.Item]):
        class Meta:
            model = product_models.Item
            fields = ("name", "category", "is_private")

    return {"form_class": ItemModelForm}


def _item_serializer_meta() -> dict[str, object]:
    """The ``Meta`` keys backing a ``SerializerMutation`` over products ``Item``."""

    class ItemSerializer(ModelSerializerBase[product_models.Item]):
        class Meta:
            model = product_models.Item
            fields = (
                "name",
                "description",
                "category",
                "is_private",
            )

    return {"serializer_class": ItemSerializer}


_FLAVORS: dict[str, tuple[type[DjangoMutation], Callable[[], dict[str, object]]]] = {
    "mutation": (DjangoMutation, lambda: {"model": product_models.Item}),
    "model-form": (DjangoModelFormMutation, _item_model_form_meta),
    "serializer": (SerializerMutation, _item_serializer_meta),
}


_BOTH_FIELDS_AND_EXCLUDE = {"operation": "create", "fields": ("name",), "exclude": ("category",)}


def _declare_item_mutation(flavor: str, **meta: object) -> type[DjangoMutation]:
    """Declare a ``flavor`` mutation over ``Item`` whose ``Meta`` adds ``meta`` to its backing."""
    base, backing = _FLAVORS[flavor]

    class CreateItem(base):
        Meta = type("Meta", (), {**backing(), **meta})

    return CreateItem


@pytest.mark.parametrize(
    ("flavor", "meta", "match"),
    [
        ("model-form", {"operation": "delete"}, "operation must be one of"),
        ("serializer", {"operation": "delete"}, "operation must be one of"),
        ("mutation", {}, "operation must be one of"),
        ("model-form", {}, "operation must be one of"),
        ("serializer", {}, "operation must be one of"),
        ("mutation", {"operation": "create", "widget": "nope"}, "unknown keys"),
        ("model-form", {"operation": "create", "widget": "nope"}, "unknown keys"),
        ("serializer", {"operation": "create", "widget": "nope"}, "unknown keys"),
        ("mutation", _BOTH_FIELDS_AND_EXCLUDE, "both `fields` and `exclude`"),
        ("model-form", _BOTH_FIELDS_AND_EXCLUDE, "both `fields` and `exclude`"),
        ("serializer", _BOTH_FIELDS_AND_EXCLUDE, "both `fields` and `exclude`"),
    ],
    ids=[
        "model-form-delete",
        "serializer-delete",
        "mutation-missing-operation",
        "model-form-missing-operation",
        "serializer-missing-operation",
        "mutation-unknown-key",
        "model-form-unknown-key",
        "serializer-unknown-key",
        "mutation-fields-and-exclude",
        "model-form-fields-and-exclude",
        "serializer-fields-and-exclude",
    ],
)
def test_every_flavor_applies_the_shared_meta_rules(
    flavor: str,
    meta: dict[str, object],
    match: str,
) -> None:
    """Each flavor's own ``_validate_meta`` applies the shared operation, key and narrowing rules.

    Forms and serializers never delete, so only those two flavors refuse ``delete``.
    """
    with pytest.raises(ConfigurationError, match=match):
        _ = _declare_item_mutation(flavor, **meta)


@pytest.mark.parametrize("flavor", list(_FLAVORS))
def test_every_flavor_propagates_what_a_consumer_fields_iterator_raises(flavor: str) -> None:
    """A ``Meta.fields`` generator's own ``TypeError`` reaches the declaring code unconverted.

    The generator is readable; the exception is the consumer's code, so it propagates rather
    than reading as a value the flavor could not iterate.
    """

    def selected() -> Iterator[str]:
        yield "name"
        raise TypeError("consumer iterator")

    with pytest.raises(TypeError, match=r"^consumer iterator$"):
        _ = _declare_item_mutation(flavor, operation="create", fields=selected())


_NO_DELETE_NOTE = (
    "(This flavor has no delete pipeline - declare a DjangoMutation with "
    "operation='delete' instead.)"
)


@pytest.mark.parametrize(
    ("flavor", "operation", "message"),
    [
        pytest.param(
            "mutation",
            "upsert",
            "DjangoMutation CreateItem.Meta.operation must be one of "
            "['create', 'delete', 'update']; got 'upsert'.",
            id="mutation",
        ),
        pytest.param(
            "model-form",
            "delete",
            "DjangoModelFormMutation CreateItem.Meta.operation must be one of "
            f"['create', 'update']; got 'delete'. {_NO_DELETE_NOTE}",
            id="model-form",
        ),
        pytest.param(
            "serializer",
            "delete",
            "SerializerMutation CreateItem.Meta.operation must be one of "
            f"['create', 'update']; got 'delete'. {_NO_DELETE_NOTE}",
            id="serializer",
        ),
    ],
)
def test_every_flavor_refuses_an_operation_outside_its_set_in_its_own_words(
    flavor: str,
    operation: str,
    message: str,
) -> None:
    """Each flavor names its own accepted set; only the non-delete flavors redirect a delete."""
    with pytest.raises(ConfigurationError) as exc:
        _ = _declare_item_mutation(flavor, operation=operation)
    assert str(exc.value) == message


@pytest.mark.parametrize("flavor", _FLAVORS)
def test_every_flavor_gates_an_operation_inherited_from_a_base_meta(flavor: str) -> None:
    """``Meta.operation`` is read up the ``Meta`` MRO: an inherited value is gated like an own one."""
    base, backing = _FLAVORS[flavor]

    def declare(operation: str) -> type[DjangoMutation]:
        shared = type("SharedMeta", (), {"operation": operation})

        class CreateItem(base):
            Meta = type("Meta", (shared,), backing())

        return CreateItem

    assert declare("create")._mutation_meta.operation == "create"
    with pytest.raises(
        ConfigurationError,
        match=r"CreateItem\.Meta\.operation must be one of .*; got 'upsert'\.",
    ):
        _ = declare("upsert")


@pytest.mark.parametrize("flavor", _FLAVORS)
def test_every_flavor_refuses_a_lazy_backing_class_without_evaluating_it(flavor: str) -> None:
    """A lazy proxy forwards ``__class__``, so an ``isinstance`` check would run the factory."""
    _, backing = _FLAVORS[flavor]
    ((key, backing_class),) = backing().items()
    calls: list[str] = []

    def load() -> object:
        calls.append(key)
        return backing_class

    with pytest.raises(ConfigurationError, match=r"must be .*class;"):
        _ = _declare_item_mutation(flavor, operation="create", **{key: SimpleLazyObject(load)})
    assert calls == []


@pytest.mark.parametrize("flavor", _FLAVORS)
def test_every_flavor_refuses_a_lazy_text_operation(flavor: str) -> None:
    """A lazy translation spelling ``create`` is no ``str``: refused, never rendered and accepted."""
    with pytest.raises(ConfigurationError, match=r"Meta\.operation must be one of .*; got "):
        _ = _declare_item_mutation(flavor, operation=gettext_lazy("create"))


@pytest.mark.parametrize("flavor", _FLAVORS)
def test_every_flavor_refuses_a_lazy_bare_permission_class(flavor: str) -> None:
    """A ``SimpleLazyObject`` over one permission class is the forgotten-sequence refusal."""
    with pytest.raises(
        ConfigurationError,
        match=r"Meta\.permission_classes must be a sequence of permission classes; got ",
    ):
        _ = _declare_item_mutation(
            flavor,
            operation="create",
            permission_classes=SimpleLazyObject(lambda: DjangoModelPermission),
        )


@pytest.mark.parametrize("flavor", _FLAVORS)
def test_every_flavor_defaults_permission_classes_to_the_model_permission(flavor: str) -> None:
    """An unset ``permission_classes`` resolves to ``(DjangoModelPermission,)``."""
    mutation = _declare_item_mutation(flavor, operation="create")

    assert mutation._mutation_meta.permission_classes == (DjangoModelPermission,)


@pytest.mark.parametrize("flavor", ["model-form", "serializer"])
def test_a_model_backed_flavor_rides_the_mutation_registry(flavor: str) -> None:
    """A concrete form or serializer flavor records as a ``DjangoMutation``, not a plain form."""
    mutation = _declare_item_mutation(flavor, operation="create")

    assert mutation in iter_mutations()
    assert mutation not in iter_form_mutations()


@pytest.mark.parametrize("flavor", _FLAVORS)
def test_every_flavor_without_a_registered_primary_type_fails_finalize(flavor: str) -> None:
    """No ``DjangoType`` for the model leaves ``_resolve_primary_type`` no type to return."""
    mutation = _declare_item_mutation(flavor, operation="create")
    assert mutation in iter_mutations()

    with pytest.raises(ConfigurationError, match="no type to return"):
        finalize_django_types()
