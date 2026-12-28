"""The ``DjangoFormMutation`` / ``DjangoModelFormMutation`` bases + ``Meta`` validation + bind.

Two bases (spec-038 Decision 6):

- ``DjangoModelFormMutation`` subclasses ``DjangoMutation`` and overrides its seams: the model, the
  ``Meta`` matrix, the input, the input's name and module, and the resolver entry. It binds through
  ``bind_mutations()`` like any model mutation.
- ``DjangoFormMutation`` is the model-LESS sibling over a plain ``forms.Form``. It shares
  ``DjangoMutationMetaclass`` but is no ``DjangoMutation``, so it has its own declaration registry,
  its own ``bind_form_mutations()`` and the pinned ``{ ok errors }`` payload.

Both carry the overridable ``get_form_fields``, ``get_form_kwargs`` and ``get_form`` hooks; the
plain flavor adds ``perform_mutate``. Overriding either construction hook, ``get_form_kwargs`` or
``get_form``, waives the required-field guard at bind.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar, cast

from asgiref.sync import sync_to_async
from django import forms
from typing_extensions import override

from django_strawberry_framework.exceptions import ConfigurationError
from django_strawberry_framework.mutations.inputs import PARTIAL
from django_strawberry_framework.mutations.operations import (
    NON_DELETE_OPERATION_INPUT_KIND,
    NON_DELETE_WRITE_OPERATIONS,
)
from django_strawberry_framework.mutations.permissions import DenyAll
from django_strawberry_framework.mutations.sets import DjangoMutation
from django_strawberry_framework.registry import register_subsystem_clear
from django_strawberry_framework.utils import introspection
from django_strawberry_framework.utils._narrowing import (
    is_class,
    require,
)
from django_strawberry_framework.utils.inputs import (
    get_or_store_shape_build,
    reject_unknown_meta_keys,
)
from django_strawberry_framework.utils.typing import call_forwarded
from django_strawberry_framework.write_mixins import (
    COMMON_WRITE_META_KEYS,
    MODEL_BACKED_WRITE_META_KEYS,
    DeclarationRegistry,
    DjangoMutationMetaclass,
    _validate_permission_classes,
    _ValidatedMutationMeta,
    bind_write_declarations,
    build_and_stash_input,
    dispatch_resolver_entry,
    model_backed_permission_and_lock,
    normalize_meta_field_selection,
    own_backing_class,
    require_backing_class,
    require_operation,
    require_subclass,
    resolve_backed_model_or_raise,
    resolve_meta_model,
)

from .inputs import (
    FORM,
    _form_basis_content_identity,
    build_form_input_class,
    form_binds_class_fields,
    form_input_type_name,
    get_form_fields,
    guard_required_fields,
    materialize_form_input_class,
    normalize_form_field_basis,
    require_class_choice_models,
    require_readable_choice_keys,
    resolve_effective_form_fields,
)
from .inputs import (
    INPUTS_MODULE_PATH as FORMS_INPUTS_MODULE_PATH,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from django.db import models
    from strawberry.types import Info
    from typing_extensions import TypeIs

    from django_strawberry_framework.types.base import DjangoType
    from django_strawberry_framework.utils.inputs import InputFieldSpec

    from .inputs import FormClass

# The form ``Meta``'s allowed-key sets (spec-038 Decision 6), composed from
# the shared mutation foundation key sets plus the local ``form_class`` key.
# The ``ModelForm`` flavor uses ``MODEL_BACKED_WRITE_META_KEYS`` (keeping
# ``operation`` and ``select_for_update``); the plain flavor uses
# ``COMMON_WRITE_META_KEYS`` (a model-less mutation has no model operation - Decision 10).
_ALLOWED_MODELFORM_META_KEYS: frozenset[str] = MODEL_BACKED_WRITE_META_KEYS | {"form_class"}
_ALLOWED_PLAIN_FORM_META_KEYS: frozenset[str] = COMMON_WRITE_META_KEYS | {"form_class"}

# Presence sentinel for a ``Meta`` key read through ``introspection.mro_attr``.
_ABSENT = object()

# The plain ``DjangoFormMutation`` flavor's declaration registry, a ledger disjoint from
# the model flavor's in ``mutations/sets.py`` (spec-038 Decision 13).
_form_mutation_declaration_registry: DeclarationRegistry[type[DjangoFormMutation]] = (
    DeclarationRegistry("DjangoFormMutation")
)
clear_form_mutation_registry: Callable[[], None] = _form_mutation_declaration_registry.clear
iter_form_mutations: Callable[[], tuple[type[DjangoFormMutation], ...]] = (
    _form_mutation_declaration_registry.iter_
)
register_subsystem_clear(clear_form_mutation_registry, owner="forms.declarations")


# Per-finalize-pass form-input build cache keyed by the form shape identity (spec-038
# Decision 7): form class, operation kind, effective field names and basis content
# (``forms/inputs.py::_form_basis_content_identity``). Without it two mutations over one
# form and field set would hand the materialize ledger two DISTINCT same-named classes and
# trip its collision raise. The value carries ``field_specs`` too, since the decode needs
# the reverse map of a reused class as well.
#
# ``before_bind=True`` makes ``finalize_django_types`` empty it before the bind sequence,
# so a class a failed pass built never reaches a retry; ``registry.clear()`` empties it too.
_form_shape_build_cache: dict[
    tuple[
        FormClass,
        str,
        frozenset[str],
        tuple[tuple[str, type[forms.Field], str, bool, object, object], ...],
    ],
    tuple[type[object], list[InputFieldSpec]],
] = {}
clear_form_shape_build_cache: Callable[[], None] = _form_shape_build_cache.clear
register_subsystem_clear(
    clear_form_shape_build_cache,
    owner="forms.shape_cache",
    before_bind=True,
)


def _is_form_class(value: object) -> TypeIs[FormClass]:
    """Whether ``value`` is a ``Form`` or ``ModelForm`` subclass, asked of its real MRO."""
    return is_class(value) and issubclass(value, (forms.Form, forms.ModelForm))


def _cached_build_form_input(
    form_class: FormClass,
    *,
    operation_kind: str,
    fields: tuple[str, ...] | None,
    exclude: tuple[str, ...] | None,
    guard_required: bool,
    binds_class_fields: bool,
    form_fields: Mapping[str, forms.Field] | None = None,
) -> tuple[type[object], list[InputFieldSpec]]:
    """Build the operation's form input once per shape; return ``(input_cls, field_specs)``.

    Mutations of one shape must share one class object, or the materialize ledger refuses the
    second as a collision. The ``field_specs`` are cached with the class, so every declaration gets
    the decode's reverse map.

    Every refusal that reads something the cache key leaves out runs before the lookup, for each
    declaration, so a mutation that builds a shape first cannot suppress it for a later one:

    - the per-declaration required-field guards (``guard_required_fields``): the key leaves out
      ``guard_required``;
    - the relation-key check (``require_readable_choice_keys``): ``to_field_name`` shapes no input;
    - the class-level model-choice check (``require_class_choice_models``), for a mutation whose
      bound form is certain to hold its class-level fields (``binds_class_fields``).

    The last two read every declared field for an update, since its bound form validates them all,
    and the input's own fields for a create, where the model-choice check reads only those the
    input makes required.
    """
    effective_fields = resolve_effective_form_fields(
        form_class,
        fields=fields,
        exclude=exclude,
        form_fields=form_fields,
        operation_kind=operation_kind,
    )
    effective = tuple(effective_fields)

    # An update validates every declared field; a create binds only its own.
    require_readable_choice_keys(
        form_class,
        form_fields if operation_kind == PARTIAL else effective_fields,
    )
    if binds_class_fields:
        if operation_kind == PARTIAL:
            require_class_choice_models(form_class, form_fields)
        else:
            require_class_choice_models(form_class, effective_fields, required_only=True)
    if guard_required:
        guard_required_fields(
            form_class,
            effective,
            form_fields,
            partial=operation_kind == PARTIAL,
        )

    def _build() -> tuple[type[object], list[InputFieldSpec]]:
        # The guard already ran per-declaration above, so each operation builds only its
        # own input: a create never builds the partial, whose row-identity drop can leave
        # it empty for a form whose only field is the primary key.
        return build_form_input_class(
            form_class,
            operation_kind=operation_kind,
            fields=fields,
            exclude=exclude,
            form_fields=form_fields,
        )

    effective_field_names = frozenset(effective)
    cache_key = (
        form_class,
        operation_kind,
        effective_field_names,
        _form_basis_content_identity(
            form_class,
            form_fields,
            effective_field_names=effective_field_names,
        ),
    )
    return get_or_store_shape_build(_form_shape_build_cache, cache_key, _build)


def _normalized_form_field_selection(
    meta: type[object],
    form_class: FormClass,
    *,
    form_fields: Mapping[str, forms.Field] | None = None,
    operation_kind: str | None = None,
) -> tuple[tuple[str, ...] | None, tuple[str, ...] | None]:
    """Normalize + fail-loud-validate ``Meta.fields`` / ``Meta.exclude`` for both form bases.

    Shape-normalize via the shared ``normalize_meta_field_selection``, then the
    form narrowing walk (mutual exclusion / unknown-name / empty-set). The
    snapshot stores the normalized pair; ``build_input`` re-resolves them.
    """
    fields, exclude = normalize_meta_field_selection(
        meta,
        flavor="DjangoFormMutation / DjangoModelFormMutation",
        fields_ordered=False,
    )
    _ = resolve_effective_form_fields(
        form_class,
        fields=fields,
        exclude=exclude,
        form_fields=form_fields,
        operation_kind=operation_kind,
    )
    return fields, exclude


def _build_and_stash_form_input(
    cls: type[DjangoModelFormMutation | DjangoFormMutation],
    meta: _ValidatedMutationMeta,
    *,
    operation_kind: str,
    base: type[DjangoModelFormMutation | DjangoFormMutation],
) -> type[object]:
    """Build + materialize a form input and stash its reverse map (both flavors' ``build_input`` tail).

    ``base`` is the framework base whose default ``get_form_kwargs`` / ``get_form`` an override is
    detected against. The class is materialized into ``forms.inputs`` and its ``field_specs`` are
    stashed as ``cls._input_field_specs`` for the decode
    (``write_mixins.py::build_and_stash_input``).
    """
    form_class = require(meta.form_class, _is_form_class)
    form_fields = normalize_form_field_basis(form_class, cls.get_form_fields())
    # The ``get_form_kwargs`` / ``get_form`` waiver (spec-038 Decision 7): an override of
    # either construction hook may inject fields the generated input does not carry, so the
    # create-required guard trusts it. The waiver is coarse by design: an override taken for
    # an unrelated reason while narrowing a required field away re-opens the "schema looks
    # valid but can never validate" hole; the strict alternative would reject legitimate
    # kwarg-injection forms. Serializer mutations subtract via ``Meta.injected_fields`` only.
    return build_and_stash_input(
        cls,
        build=lambda: _cached_build_form_input(
            form_class,
            operation_kind=operation_kind,
            fields=meta.fields,
            exclude=meta.exclude,
            guard_required=not introspection.overrides(cls, base, "get_form_kwargs", "get_form"),
            binds_class_fields=(
                not introspection.overrides(cls, base, "get_form")
                and form_binds_class_fields(form_class)
            ),
            form_fields=form_fields,
        ),
        materialize=materialize_form_input_class,
        specs_of=lambda field_specs: field_specs,
    )


def _form_input_type_name_for(
    mutation_cls: type[DjangoModelFormMutation | DjangoFormMutation],
    meta: _ValidatedMutationMeta,
    operation_kind: str,
) -> str:
    """Derive a form input's generated class name (both flavors' ``input_type_name`` body).

    The bind names the class through the same ``forms/inputs.py::form_input_type_name`` over the
    same effective fields, so the field factory's ``data:`` reference and the materialized class
    agree.
    """
    form_class = require(meta.form_class, _is_form_class)
    form_fields = normalize_form_field_basis(form_class, mutation_cls.get_form_fields())
    effective = tuple(
        resolve_effective_form_fields(
            form_class,
            fields=meta.fields,
            exclude=meta.exclude,
            form_fields=form_fields,
            operation_kind=operation_kind,
        ),
    )
    return form_input_type_name(form_class, operation_kind, effective, form_fields=form_fields)


class _FormConstructionHooks:
    """The form construction hooks both form bases inherit (spec-038 Decision 8).

    The build's waiver check (``_build_and_stash_form_input``) compares a mutation's
    ``get_form_kwargs`` / ``get_form`` with its base's by identity, so either override counts.
    """

    _mutation_meta: ClassVar[_ValidatedMutationMeta]

    @classmethod
    def get_form_fields(cls) -> dict[str, forms.Field]:
        """Return the form-field basis the input derives from (overridable hook).

        The default reads ``Meta.form_class.base_fields`` without instantiating the
        form. An override must return a request-independent mapping of form field
        names to ``forms.Field`` instances.
        """
        return get_form_fields(require(own_backing_class(cls, "form_class"), _is_form_class))

    def get_form_kwargs(
        self,
        info: Info[object, object],
        *,
        data: dict[str, object],
        files: dict[str, object],
        instance: models.Model | None = None,
        # basedpyright: splatted into the consumer form's constructor, whose stub types each kwarg
    ) -> dict[str, Any]:  # pyright: ignore[reportExplicitAny]
        """Return the form constructor kwargs (spec-038 Decision 8).

        The default passes ``data`` and ``files``, plus ``instance`` when it is not ``None``: the
        located row of a ``ModelForm`` update. Override it to inject extra constructor kwargs (a
        form's required ``user=``). Overriding this hook or ``get_form`` waives the required-field
        guard.
        """
        del info  # the default ignores ``info``; an override may consult it.
        kwargs: dict[str, object] = {"data": data, "files": files}
        if instance is not None:
            kwargs["instance"] = instance
        return kwargs

    def get_form(
        self,
        info: Info[object, object],
        *,
        data: dict[str, object],
        files: dict[str, object],
        instance: models.Model | None = None,
    ) -> forms.BaseForm:
        """Build the form: the default ``get_form`` for both bases (spec-038 Decision 8).

        The coarser construction hook: ``form_class(**self.get_form_kwargs(...))``. Override it for
        full control of instantiation; ``get_form_kwargs`` is enough to inject a kwarg. ``data`` /
        ``files`` are keyed by field name. A mapping still holding bare field names is re-keyed
        under the form's prefix and its widgets' keys once the form is built, and one an override
        keyed itself is left as bound (``forms/resolvers.py::_bind_under_form_keys``).

        The form it returns must meet these rules, or the request is a ``ConfigurationError`` with
        nothing written:

        - It is not yet validated (``forms/resolvers.py::_bound_form_or_field_errors``).
        - On the ``ModelForm`` flavor its ``instance`` is a row of the mutation's model or a
          subclass, since the save writes the instance's table
          (``forms/resolvers.py::_require_backing_row``).
        - Its model-choice fields look a relation key up over the model the input's ids name (or a
          subclass) and by the same key column as the fields ``get_form_fields`` returns
          (``forms/resolvers.py::_assert_bound_choice_agreement``).
        """
        # Both flavors' ``_validate_meta`` store a ``require_subclass``-checked form class. It is
        # called with the hook's kwargs mapping, which no static signature can check.
        form_class = require(type(self)._mutation_meta.form_class, _is_form_class)
        return call_forwarded(
            form_class,
            (),
            self.get_form_kwargs(info, data=data, files=files, instance=instance),
        )


if TYPE_CHECKING:

    class _ModelFormConstructionHooks(_FormConstructionHooks):
        """The ``ModelForm`` flavor's hooks: its ``get_form`` builds a ``ModelForm``.

        The resolver saves the form and reads its ``instance``. ``ModelForm``'s model
        parameter is invariant, so ``Any`` there lets an override return its own
        ``ModelForm[<Model>]``.
        """

        @override
        def get_form(
            self,
            info: Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: models.Model | None = None,
            # basedpyright: invariant model parameter: ModelForm[Model] rejects ModelForm[Item]
        ) -> forms.ModelForm[Any]:  # pyright: ignore[reportExplicitAny]
            """Construct the bound ``ModelForm`` (``form_class(**get_form_kwargs(...))``)."""
            # The flavor's ``_validate_meta`` stores a ``ModelForm`` subclass as its form class.
            return cast(
                # basedpyright: invariant model parameter, as on the return annotation above
                "forms.ModelForm[Any]",  # pyright: ignore[reportExplicitAny]
                super().get_form(info, data=data, files=files, instance=instance),
            )

else:
    _ModelFormConstructionHooks = _FormConstructionHooks

#: The form flavors' resolver module and its entry, which both bases' ``resolve_sync``
#: seams dispatch to.
_FORM_RESOLVERS_MODULE = "django_strawberry_framework.forms.resolvers"
_FORM_SYNC_ENTRY = "resolve_form_sync"


class DjangoModelFormMutation(DjangoMutation, _ModelFormConstructionHooks):
    """A ``ModelForm``-backed write mutation (spec-038 Decision 6).

    A ``DjangoMutation`` whose model is ``Meta.form_class._meta.model`` and whose input derives
    from the form. The payload, the ``DjangoModelPermission`` default, the visibility-scoped update
    locate and the optimizer re-fetch are the base's.

    A concrete subclass declares ``Meta.form_class`` (a ``forms.ModelForm`` subclass) and
    ``Meta.operation in {"create", "update"}``, plus optional ``Meta.fields`` / ``Meta.exclude`` /
    ``Meta.permission_classes`` / ``Meta.select_for_update``.
    """

    @classmethod
    @override
    def _resolve_model(cls, meta: type[object]) -> object:
        """Resolve the model from ``Meta.form_class._meta.model`` for the model mutation base.

        ``None`` when any link is missing. ``_validate_meta`` checks ``form_class`` before calling
        this, so there a ``None`` means a ``ModelForm`` with no model.
        """
        return resolve_meta_model(meta, key="form_class", meta_attr="_meta")

    @classmethod
    @override
    def _validate_meta(cls, meta: object) -> _ValidatedMutationMeta:
        """Validate a ``ModelForm``-mutation ``Meta`` at class creation (spec-038 Decision 6).

        Raises ``ConfigurationError`` naming the offending key for an unknown key, for a
        ``form_class`` that is missing, is no ``forms.ModelForm`` or has no model, for an
        ``operation`` other than ``"create"`` and ``"update"`` (no form flavor deletes), and for a
        ``fields`` / ``exclude``, ``permission_classes`` or ``select_for_update`` the shared checks
        refuse. The type of ``form_class`` is checked before ``_resolve_model`` reads it, so a
        wrong one is never a raw ``AttributeError``.
        """
        name = cls.__name__
        meta = reject_unknown_meta_keys(
            f"DjangoModelFormMutation {name}",
            meta,
            _ALLOWED_MODELFORM_META_KEYS,
        )

        form_class = require_subclass(
            name,
            require_backing_class(
                name,
                meta,
                key="form_class",
                base_label="DjangoModelFormMutation",
                expected_label="forms.ModelForm",
            ),
            base_label="DjangoModelFormMutation",
            key="form_class",
            expected=forms.ModelForm,
            expected_label="forms.ModelForm",
            note="(A plain forms.Form belongs on DjangoFormMutation.)",
        )

        model = resolve_backed_model_or_raise(
            cls,
            meta,
            base_label="DjangoModelFormMutation",
            key="form_class",
            noun="ModelForm",
        )

        operation = require_operation(
            "DjangoModelFormMutation",
            name,
            meta,
            allowed=NON_DELETE_WRITE_OPERATIONS,
        )

        # On an update a field writing the primary key is no input: ``fields`` naming it fails here.
        fields, exclude = _normalized_form_field_selection(
            meta,
            form_class,
            form_fields=normalize_form_field_basis(form_class, cls.get_form_fields()),
            operation_kind=NON_DELETE_OPERATION_INPUT_KIND[operation],
        )

        permission_classes, select_for_update = model_backed_permission_and_lock(
            name,
            meta,
            flavor="DjangoModelFormMutation",
        )

        return _ValidatedMutationMeta(
            model=model,
            operation=operation,
            fields=fields,
            exclude=exclude,
            permission_classes=permission_classes,
            form_class=form_class,
            select_for_update=select_for_update,
        )

    # The model-form mutation's lazy ``data:`` reference resolves its generated
    # input in ``forms.inputs``.
    input_module_path: ClassVar[str] = FORMS_INPUTS_MODULE_PATH

    @classmethod
    @override
    def build_input(
        cls,
        meta: _ValidatedMutationMeta,
        primary_type: type[DjangoType],
    ) -> type[object] | None:
        """Build + materialize the operation's form-derived input (the seam override).

        Create materializes ``<FormClass>Input`` and update ``<FormClass>PartialInput``, into
        ``forms.inputs``, where the lazy ``data:`` reference resolves. Overriding
        ``get_form_kwargs`` or ``get_form`` waives the required-field guard.
        """
        del primary_type  # the form input derives from the form, not the model primary.
        return _build_and_stash_form_input(
            cls,
            meta,
            operation_kind=NON_DELETE_OPERATION_INPUT_KIND[meta.operation],
            base=DjangoModelFormMutation,
        )

    @classmethod
    @override
    def input_type_name(cls, meta: _ValidatedMutationMeta) -> str:
        """Return the generated form-input class name (the name seam override).

        The same derivation the bind's ``build_input`` names the class by
        (``_form_input_type_name_for``).
        """
        return _form_input_type_name_for(
            cls,
            meta,
            NON_DELETE_OPERATION_INPUT_KIND[meta.operation],
        )

    # ``DjangoMutation.resolve_sync`` dispatches to the form pipeline, imported by name at
    # resolve time, so ``forms/sets.py`` has no load-time edge to ``forms/resolvers.py``.
    _resolver_module: ClassVar[str] = _FORM_RESOLVERS_MODULE
    _resolver_entry: ClassVar[str] = _FORM_SYNC_ENTRY


class DjangoFormMutation(_FormConstructionHooks, metaclass=DjangoMutationMetaclass):
    """A model-LESS plain-``forms.Form`` write mutation (spec-038 Decision 6).

    The lighter sibling: with no model it has no ``DjangoType`` object slot, and its payload is the
    pinned ``{ ok errors }``. It shares the form converter, the form pipeline and
    ``DjangoMutationMetaclass``, but has its OWN declaration registry and ``bind_form_mutations()``
    bind.

    A concrete subclass declares ``Meta.form_class`` (a ``forms.Form`` subclass; a ``ModelForm`` is
    rejected naming ``DjangoModelFormMutation``) and optional ``Meta.fields`` / ``Meta.exclude`` /
    ``Meta.permission_classes``. It rejects ANY ``Meta.operation``.
    """

    # The validated ``Meta`` snapshot the metaclass stashes on a concrete subclass.
    # ``None`` on the abstract base (no ``Meta``); a type checker sees the
    # concrete-subclass type, the only one the pipeline reads.
    if TYPE_CHECKING:
        _mutation_meta: ClassVar[_ValidatedMutationMeta]
    else:
        _mutation_meta = None

    #: The plain-form ledger ``DjangoMutationMetaclass`` registers a concrete subclass in.
    _register_declaration: ClassVar[Callable[[type[DjangoFormMutation]], None]] = staticmethod(
        _form_mutation_declaration_registry.register,
    )

    # Bind outputs. ``_primary_type`` is ALWAYS ``None`` (a model-less mutation returns no
    # ``DjangoType``). The resolver pipeline reads it and the payload name. A type checker
    # sees the bound payload name, since only a bound mutation is resolved.
    _primary_type: ClassVar[None] = None
    _input_class: ClassVar[type[object] | None] = None
    if TYPE_CHECKING:
        _payload_type_name: ClassVar[str]
    else:
        _payload_type_name = None

    # The reverse-map records, stashed at bind for the decode; empty until bind
    # (mirrors ``DjangoMutation._input_field_specs``).
    _input_field_specs: ClassVar[Sequence[InputFieldSpec]] = ()

    # The form-input namespace; mirrors ``DjangoModelFormMutation``.
    input_module_path: ClassVar[str] = FORMS_INPUTS_MODULE_PATH

    @classmethod
    def _validate_meta(cls, meta: object) -> _ValidatedMutationMeta:
        """Validate a plain-form-mutation ``Meta`` at class creation (spec-038 Decision 6 / 10).

        Raises ``ConfigurationError`` for, in order:

        - any ``operation``, ``None`` included: a model-less mutation has none. It is checked
          FIRST, so a ``Meta`` copied or inherited from a ``DjangoModelFormMutation`` gets that
          reason, not the unknown-key error;
        - an unknown key, then a missing ``form_class``;
        - a ``forms.ModelForm``, naming ``DjangoModelFormMutation``. It is no subclass of
          ``forms.Form``, so the general check after it would refuse it without naming the right
          base;
        - a ``form_class`` that is no ``forms.Form``, then a ``fields`` / ``exclude`` the form
          narrowing refuses;
        - a ``permission_classes`` the shared check refuses, among them a
          ``DjangoModelPermission`` that does not override ``has_permission``: that hook reads
          the model a plain form never has.

        An unset ``permission_classes`` denies by default (``DenyAll``); a public write is the
        explicit ``permission_classes = []`` (spec-038 Decision 11). The snapshot carries
        ``model=None`` and the ``"form"`` operation sentinel.
        """
        name = cls.__name__
        # Presence up the MRO, not value: an explicit ``operation = None`` and an inherited one
        # are refused too. The typo guard below allows the key because this check answers it.
        if introspection.mro_attr(meta, "operation", _ABSENT) is not _ABSENT:
            raise ConfigurationError(
                f"DjangoFormMutation {name}.Meta.operation is not supported; a model-less form "
                "mutation has no model operation (spec-038 Decision 10). Remove Meta.operation.",
            )

        meta = reject_unknown_meta_keys(
            f"DjangoFormMutation {name}",
            meta,
            _ALLOWED_PLAIN_FORM_META_KEYS | {"operation"},
        )

        form_class = require_backing_class(
            name,
            meta,
            key="form_class",
            base_label="DjangoFormMutation",
            expected_label="forms.Form",
        )
        if is_class(form_class) and issubclass(form_class, forms.ModelForm):
            raise ConfigurationError(
                f"DjangoFormMutation {name}.Meta.form_class {form_class.__name__} is a "
                "forms.ModelForm; use DjangoModelFormMutation for a ModelForm (it returns the "
                "saved object + applies the DjangoModelPermission default + the optimizer "
                "re-fetch). DjangoFormMutation is for a plain forms.Form only.",
            )
        form_class = require_subclass(
            name,
            form_class,
            base_label="DjangoFormMutation",
            key="form_class",
            expected=forms.Form,
            expected_label="forms.Form",
        )

        fields, exclude = _normalized_form_field_selection(
            meta,
            form_class,
            form_fields=normalize_form_field_basis(form_class, cls.get_form_fields()),
        )

        # Never the ``DjangoModelPermission`` default: it reads a model this flavor has not.
        permission_classes = _validate_permission_classes(
            f"DjangoFormMutation {name}.Meta.permission_classes",
            introspection.mro_attr(meta, "permission_classes", None),
            unset_default=(DenyAll,),
            model_less=True,
        )

        return _ValidatedMutationMeta(
            model=None,
            operation=FORM,
            fields=fields,
            exclude=exclude,
            permission_classes=permission_classes,
            form_class=form_class,
        )

    @classmethod
    def build_input(cls, meta: _ValidatedMutationMeta, primary_type: None = None) -> type[object]:
        """Build + materialize the plain form's model-less input (the ``"form"`` sentinel shape).

        Overriding ``get_form_kwargs`` or ``get_form`` waives the required-field guard.
        ``primary_type`` is always ``None`` here: it is part of the signature through which one
        drain (``write_mixins.py::bind_write_declarations``) calls every flavor's ``build_input``.
        """
        del primary_type
        return _build_and_stash_form_input(
            cls,
            meta,
            operation_kind=FORM,
            base=DjangoFormMutation,
        )

    def perform_mutate(self, form: forms.BaseForm, info: Info[object, object]) -> None:
        """Run the plain-form write hook (spec-038 Decision 6 / Decision 8).

        The default calls ``form.save()`` when the form defines one (a ``forms.Form`` does not by
        default), else a no-op. A consumer overrides this to perform the model-less side effect
        (write an audit row, or schedule an email or a job with
        ``transaction.on_commit(..., robust=True)``, since the write window spans response
        completion and a raising callback fails the answer of a stored write). An
        ``IntegrityError``, or a Django ``ValidationError`` the override raises (keyed by form
        field name), returns the ``{ ok: false }`` envelope with every write rolled back, never a
        top-level error. Any other exception propagates.
        """
        del info
        save = getattr(form, "save", None)
        if callable(save):
            _ = save()

    # The plain-flavor write-auth seam: the model flavor's default walk over
    # ``Meta.permission_classes`` (``mutations/permissions.py::run_permission_classes``),
    # bound here because the plain flavor is not a ``DjangoMutation`` subclass.
    check_permission: ClassVar[Callable[..., bool]] = DjangoMutation.check_permission

    @classmethod
    def input_type_name(cls, meta: _ValidatedMutationMeta) -> str:
        """Return the generated form-input class name (the ``FORM``-sentinel create shape)."""
        return _form_input_type_name_for(cls, meta, FORM)

    # The sync / async plain-form resolver seams. A model-less form has no row to locate,
    # so the signature is ``(info, *, data)``; the entry is imported by name at resolve
    # time, which keeps this module free of a load-time edge to ``forms/resolvers.py``, and
    # ``resolve_async`` runs ``resolve_sync`` in one ``sync_to_async`` call.
    @classmethod
    def resolve_sync(cls, info: Info, *, data: object) -> object:
        """Dispatch the mutation synchronously."""
        return dispatch_resolver_entry(
            _FORM_RESOLVERS_MODULE,
            _FORM_SYNC_ENTRY,
            cls,
            info,
            data=data,
        )

    @classmethod
    def resolve_async(cls, info: Info, *, data: object) -> object:
        """Run the ``resolve_sync`` seam in one ``sync_to_async`` call."""
        return sync_to_async(cls.resolve_sync)(info, data=data)


def bind_form_mutations() -> None:
    """Bind every registered plain ``DjangoFormMutation`` (the finalizer phase-2.5 entry point).

    The model-less rider of ``write_mixins.py::bind_write_declarations``: the object type is
    ``None``, which selects the pinned ``{ ok errors }`` payload. The ``ModelForm`` flavor is a
    ``DjangoMutation``, so ``bind_mutations()`` binds it and it is NOT bound here. The finalizer
    empties ``_form_shape_build_cache``, which both flavors share, before either bind runs, so a
    retry never reuses a class a failed pass built; do not clear it here.
    """
    bind_write_declarations(
        iterate=iter_form_mutations,
        resolve_object_type=lambda _mutation_cls, _meta: None,
    )
