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
from ._narrowing import is_mapping, is_real_instance, is_str, read_attr, require
from .canonical import base_container_values

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from typing import TypeAlias

    from .inputs import GeneratedInputFieldSpec

    #: One active related branch: ``(gate name, related_obj, child_inputs)``. The
    #: declaration is read reflectively off the set class, so it is ``object`` here.
    RelatedBranch: TypeAlias = tuple[str, object, tuple[object, ...]]

# Default maximum traversal depth across set input graphs (logical operators and related branches).
# Sets with custom depth requirements (e.g. FilterSet._MAX_LOGIC_DEPTH) can override the class-level
# limit, while traversal algorithms (e.g. permission checks in utils/permissions.py) fall back to this
# neutral default.
DEFAULT_SET_INPUT_TRAVERSAL_DEPTH = 8

# Each returned field has one ``ActiveField.kind`` marker for a logical operator
# key (filter ``and_`` / ``or_`` / ``not_``), a related branch (a ``RelatedFilter`` /
# ``RelatedOrder`` declaration), or a leaf.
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

    Dictionaries use insertion order. For a Strawberry input dataclass, the
    field mapping supplies names in dataclass field order and the instance
    supplies their values. Return ``[]`` for an empty dictionary or dataclass
    field mapping and ``None`` for other input shapes.
    """
    if is_real_instance(input_value, dict):
        pairs = base_container_values(input_value)
        return [(_field_name(name, input_value=input_value), value) for name, value in pairs]
    dataclass_fields: object = introspection.mro_attr(input_value, "__dataclass_fields__")
    if not is_mapping(dataclass_fields):
        return None
    return [
        (field_name, read_attr(input_value, field_name))
        for field_name in (_field_name(name, input_value=input_value) for name in dataclass_fields)
    ]


#: ``strawberry.UNSET``, typed as the instance it is. Strawberry annotates its sentinel ``Any``
#: so it can default a field of any type; ``UnsetType()`` hands back that one instance, so
#: ``value is UNSET`` holds for every ``strawberry.UNSET`` the engine supplies.
UNSET: Final[UnsetType] = UnsetType()

#: ``published_related`` leaf answer: classify LEAF, never the declaration.
PUBLISHED_LEAF: Final[object] = object()


def is_inactive_value(value: object) -> bool:
    """Return ``True`` when ``value`` should be treated as "not supplied".

    The single active-input rule shared by every traversal surface: a value is
    inactive when it is ``None`` or ``strawberry.UNSET``. A generated filter or
    order input defaults every optional field, operator-bag lookups included, to
    ``None``; ``UNSET`` is the default of an input field or argument that
    declares it. Defined once so the ``UNSET`` / ``None``
    decision cannot drift between the normalizers, the permission walkers, and
    ``extract_branch_value``.
    """
    return value is None or value is UNSET


@dataclass(frozen=True)
class SetInputTraversal:
    """Family-specific configuration for ``iter_active_fields``.

    Carries everything the neutral walker needs to classify a supplied field
    without knowing filter / order leaf semantics:

    * ``field_specs`` -- the per-``(set_cls, python_attr)`` provenance map
      (``filters/inputs.py::_field_specs`` / ``orders/inputs.py::_field_specs``);
      consulted for every field so leaf and related consumers can read
      ``django_source_path`` off the returned record.
    * ``related_attr`` -- the per-class related-collection attribute name
      (``"related_filters"`` / ``"related_orders"``); read off ``set_cls`` to
      recognize related branches.
    * ``logic_keys`` -- the python-attr tokens of the logical operators (filter
      ``and_`` / ``or_`` / ``not_``); empty for the order side, which has no
      logical operator bag.
    * ``handle_top_level_list`` -- the order side's top-level ``list[<T>]`` input
      shape; when set, a list ``input_value`` is flattened element-by-element, and
      a value that is neither a list nor walkable, or a list element that is not
      walkable, is refused.
    """

    field_specs: Mapping[tuple[type[object], str], GeneratedInputFieldSpec]
    related_attr: str
    logic_keys: frozenset[str] = frozenset()
    handle_top_level_list: bool = False
    published_related: Callable[[type[object], str], object | None] | None = None
    published_entries_attr: str | None = None


@dataclass(frozen=True)
class ActiveField:
    """One supplied, active top-level input field, classified.

    ``spec`` is the ``GeneratedInputFieldSpec`` from ``config.field_specs`` (``None`` when the
    map has no entry -- the permission walk then reads the set's fallback path
    (``sets_mixins.py::ActiveInputPermissionMixin._permission_fallback_path``), and the
    order normalizer refuses it). ``related_obj`` is the declared
    ``RelatedFilter`` / ``RelatedOrder`` instance for a ``RELATED`` field and
    ``None`` otherwise.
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

    ONE budget for both traversals over the same input tree: a ``FilterSet``
    declares an int ``_MAX_LOGIC_DEPTH`` (and consumers may raise it on a
    subclass), while an ``OrderSet`` has no such knob and takes
    ``DEFAULT_SET_INPUT_TRAVERSAL_DEPTH``, as does a knob that is not an int.
    The sentence names the knob only when the knob set the cap.

    The reason both walks cap at all is the same - a self-referential set
    (``CardFilter.dependencies`` -> ``CardFilter``) would otherwise recurse
    input-deep into a ``RecursionError`` instead of a typed error at the source -
    so the sentence is shared and only the three words that name WHICH walk hit
    the cap are per-caller.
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

    Owns the mechanics every consumer would otherwise re-spell:

    * the ``None`` / ``UNSET`` inactive-value skip (via
      ``is_inactive_value``), applied to the whole input and to each field;
    * the dict-vs-dataclass walk (via ``iter_input_items`` -- a non-walkable
      input answers ``None``, except on the order side (``handle_top_level_list``),
      which refuses it and a non-walkable element of its top-level list);
    * the order side's top-level ``list[<T>]`` flattening
      (``handle_top_level_list``), recursing per element without the flag so each
      element's fields follow in order and a nested list is a non-walkable element;
    * the per-field ``GeneratedInputFieldSpec`` lookup;
    * the leaf / related / logic classification: the branch is the published
      ``Related*`` entry when one answers, else the declaration ``related_attr``
      names for the spec's ``member`` (``shelf__branch`` -> ``shelf_branch``).

    It does NOT recurse into child set inputs -- a ``RELATED`` field carries its
    raw child value on the record and the consumer recurses with the
    family-appropriate entry point (the order normalizer re-enters
    ``normalize_input_value``; the filter normalizer strips the branch and lets
    ``_apply_related_constraints`` own it). Leaf shape (operator bags, ranges,
    directions) is the consumer's business too; this walker only marks the kind.
    """
    if is_inactive_value(input_value):
        return []
    fields: list[ActiveField] = []
    if config.handle_top_level_list and is_real_instance(input_value, list):
        for element in base_container_values(input_value):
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
            continue
        branch = related.get(member)
        if config.published_related is not None:
            published = config.published_related(set_cls, member)
            if published is PUBLISHED_LEAF:
                branch = None
            elif published is not None:
                branch = published
        if branch is not None:
            fields.append(ActiveField(python_attr, raw_value, spec, RELATED, branch))
        else:
            fields.append(ActiveField(python_attr, raw_value, spec, LEAF))
    return fields
