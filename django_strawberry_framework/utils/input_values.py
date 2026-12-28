"""Set-input traversal substrate shared by the FilterSet and OrderSet families.

The walker reads dictionaries and generated Strawberry input dataclasses, skips
``None`` and ``strawberry.UNSET``, and classifies the remaining fields as leaves,
related branches, or logical operators. It looks up each active field's
``GeneratedInputFieldSpec``.

This module owns the *traversal mechanics* only; the family-specific *leaf
semantics* stay at the call sites:

* the filter normalizer keeps its per-field operator-bag iteration and the
  range filter's patch of the keys its widget reads;
* the order normalizer keeps its ``Ordering`` direction handling and its
  recursion into child ordersets;
* the permission walkers keep the per-class ``check_*`` dedup and the
  parent-vs-child double dispatch.

Each consumer drives ``iter_active_fields`` with a ``SetInputTraversal`` config
and filters the returned ``ActiveField`` records by ``kind``. It depends on no
family package (it operates on a duck-typed ``set_cls`` plus a config), so both
families import it without a cycle -- same contract as ``utils/permissions.py``
/ ``utils/connections.py`` / ``utils/inputs.py``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Final

from strawberry.types.unset import UnsetType

from django_strawberry_framework.exceptions import ConfigurationError

from . import introspection
from ._narrowing import dict_items, is_mapping, is_real_instance, is_str, read_attr, require

if TYPE_CHECKING:
    from collections.abc import Mapping
    from typing import TypeAlias

    from .inputs import GeneratedInputFieldSpec

    #: One active related branch: ``(gate name, related_obj, child_inputs)``. The
    #: declaration is read reflectively off the set class, so it is ``object`` here.
    RelatedBranch: TypeAlias = tuple[str, object, tuple[object, ...]]

# Default traversal depth; an int ``_MAX_LOGIC_DEPTH`` on the set overrides it.
DEFAULT_SET_INPUT_TRAVERSAL_DEPTH = 8

# ``ActiveField.kind`` markers: logic operator, related branch, or leaf.
LOGIC = "logic"
RELATED = "related"
LEAF = "leaf"


def _field_name(value: object, *, input_value: object) -> str:
    """Normalize one input key or reject it before lookup/permission dispatch.

    The key's real type decides (an exact ``str``, else ``utils/_narrowing.py::is_str``).
    """
    if type(value) is str or is_str(value):
        return str.__str__(value)
    raise ConfigurationError(
        "Set input field names must be strings; received an invalid field name in an "
        f"input of type {introspection.kind(input_value)}.",
    )


def iter_input_items(input_value: object) -> list[tuple[str, object]] | None:
    """Return ``(name, value)`` pairs in input field order.

    Dictionaries use insertion order, read through ``dict.items`` so a ``MultiValueDict``
    gives every value of a key; a Strawberry input dataclass uses its field order,
    each value read off the instance. ``[]`` when empty, ``None`` for other shapes.
    """
    if is_real_instance(input_value, dict):
        return [
            (_field_name(name, input_value=input_value), value)
            for name, value in dict_items(input_value)
        ]
    dataclass_fields: object = introspection.mro_attr(input_value, "__dataclass_fields__")
    if not is_mapping(dataclass_fields):
        return None
    return [
        (field_name, read_attr(input_value, field_name))
        for field_name in (_field_name(name, input_value=input_value) for name in dataclass_fields)
    ]


#: ``strawberry.UNSET``, which Strawberry annotates ``Any``, typed as the instance it is:
#: ``UnsetType()`` returns that one instance, so ``value is UNSET`` holds for the engine's.
UNSET: Final[UnsetType] = UnsetType()


def is_inactive_value(value: object) -> bool:
    """Return ``True`` when ``value`` should be treated as "not supplied".

    The one active-input rule (``None``, the default of every optional generated filter
    or order input field, or ``strawberry.UNSET``) shared by the normalizers, permission
    walkers and ``extract_branch_value``, so it cannot drift.
    """
    return value is None or value is UNSET


@dataclass(frozen=True)
class SetInputTraversal:
    """Family-specific configuration for ``iter_active_fields``.

    * ``field_specs`` -- per-``(set_cls, python_attr)`` provenance
      (``filters/inputs.py::_field_specs`` / ``orders/inputs.py::_field_specs``);
    * ``related_attr`` -- related-collection attr name (``"related_filters"`` /
      ``"related_orders"``), read off ``set_cls``;
    * ``logic_keys`` -- logic-operator python attrs, empty for the order side;
    * ``handle_top_level_list`` -- flatten a top-level ``list[<T>]`` element-wise,
      refusing a non-list non-walkable value or element.
    """

    field_specs: Mapping[tuple[type[object], str], GeneratedInputFieldSpec]
    related_attr: str
    logic_keys: frozenset[str] = frozenset()
    handle_top_level_list: bool = False


@dataclass(frozen=True)
class ActiveField:
    """One supplied, active top-level input field, classified.

    ``spec`` is its ``GeneratedInputFieldSpec`` or ``None`` (the permission walk
    then reads ``sets_mixins.py::ActiveInputPermissionMixin._permission_fallback_path``,
    and the order normalizer refuses it);
    ``related_obj`` is the ``Related*`` instance for ``RELATED``, else ``None``.
    """

    python_attr: str
    raw_value: object
    spec: GeneratedInputFieldSpec | None
    kind: str
    related_obj: object = None


def assert_set_traversal_depth(
    set_cls: type[object],
    depth: int,
    *,
    branch: str,
    input_noun: str,
    subject: str = "",
) -> None:
    """Fail closed when ``depth`` passes ``set_cls``'s traversal budget.

    One budget for both walks over the same input tree: an int ``_MAX_LOGIC_DEPTH``
    sets the cap, else ``DEFAULT_SET_INPUT_TRAVERSAL_DEPTH``; the sentence names the
    knob only when it set the cap. A self-referential set would otherwise recurse
    input-deep into ``RecursionError`` instead of this typed error.
    """
    declared = introspection.mro_attr(set_cls, "_MAX_LOGIC_DEPTH")
    knob_governs = isinstance(declared, int)
    cap = declared if knob_governs else DEFAULT_SET_INPUT_TRAVERSAL_DEPTH
    if depth <= cap:
        return
    label = str(read_attr(set_cls, "__qualname__"))
    if subject:
        label = f"{subject} {label}"
    cap_detail = (
        f"_MAX_LOGIC_DEPTH={cap}" if knob_governs else f"the maximum traversal depth ({cap})"
    )
    raise ConfigurationError(
        f"{label}: {branch} nesting exceeded {cap_detail}. Flatten the "
        f"{input_noun} input or split into multiple queries.",
    )


def iter_active_fields(
    set_cls: type[object],
    input_value: object,
    config: SetInputTraversal,
) -> list[ActiveField] | None:
    """Return one ``ActiveField`` per supplied, active top-level field of ``input_value``.

    Owns: the ``None`` / ``UNSET`` skip (``is_inactive_value``); the dict-vs-dataclass
    walk (``iter_input_items`` -- non-walkable answers ``None``, except the order side
    refuses it and a non-walkable top-level-list element); top-level ``list[<T>]``
    flattening (each element walked without the flag, so a nested list is no walkable
    element); the per-field spec lookup; and the leaf / related / logic classification
    (related when ``related_attr`` declares the spec's ``member``).

    It does NOT recurse: a ``RELATED`` field carries its raw child value for the
    consumer to recurse with its own entry point, and leaf shape stays the consumer's.
    """
    if is_inactive_value(input_value):
        return []
    fields: list[ActiveField] = []
    if config.handle_top_level_list and is_real_instance(input_value, list):
        for element in input_value:
            if is_inactive_value(element):
                continue
            walked = iter_active_fields(
                set_cls,
                element,
                replace(config, handle_top_level_list=False),
            )
            if walked is None:
                raise ConfigurationError(
                    "Order input list elements must be dict or dataclass values; "
                    f"received {introspection.kind(element)}.",
                )
            fields.extend(walked)
        return fields
    items = iter_input_items(input_value)
    if items is None:
        if config.handle_top_level_list:
            raise ConfigurationError(
                "Order input must be a dict or dataclass value, or a list of them; "
                f"received {introspection.kind(input_value)}.",
            )
        return None
    related = require(introspection.mro_attr(set_cls, config.related_attr, {}), is_mapping)
    for python_attr, raw_value in items:
        if is_inactive_value(raw_value):
            continue
        spec = config.field_specs.get((set_cls, python_attr))
        # A declaration named with ``__`` publishes its flattened attr; its spec names it.
        member = python_attr if spec is None else spec.member
        if python_attr in config.logic_keys:
            fields.append(ActiveField(python_attr, raw_value, spec, LOGIC))
        elif member in related:
            fields.append(ActiveField(python_attr, raw_value, spec, RELATED, related[member]))
        else:
            fields.append(ActiveField(python_attr, raw_value, spec, LEAF))
    return fields
