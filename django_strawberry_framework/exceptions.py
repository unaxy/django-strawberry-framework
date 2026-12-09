"""Exceptions raised by django-strawberry-framework.

No Django or Strawberry imports run at module scope. The message builders defer
``introspection`` because its typing helper imports ``ConfigurationError`` from
this module.
"""

from __future__ import annotations

from typing import ClassVar

from typing_extensions import override

__all__ = (
    "ConfigurationError",
    "DjangoStrawberryFrameworkError",
    "LookupValidationError",
    "OptimizerError",
    "PathResolutionError",
)


class DjangoStrawberryFrameworkError(Exception):
    """Base exception for the package.

    Catch ``DjangoStrawberryFrameworkError`` to handle exceptions in this hierarchy.
    Catch a specific subclass for more granular handling. Direct instances use
    standard ``Exception`` rendering. Subclasses can supply their own formatting.
    """


class _PickledByArguments:
    """Pickle support for constructor arguments and instance dictionary state.

    Reconstruction calls the class with the values named in ``_pickle_arguments``
    in order and restores the instance ``__dict__`` as dictionary state.
    """

    _pickle_arguments: ClassVar[tuple[str, ...]]

    @override
    def __reduce__(self) -> tuple[object, ...]:
        """Reduce the exception to its class, named argument values, and instance dictionary."""
        return (
            type(self),
            tuple(getattr(self, name) for name in self._pickle_arguments),
            vars(self),
        )


class ConfigurationError(DjangoStrawberryFrameworkError):
    """Raised when consumer configuration is invalid or inconsistent.

    Covers type creation, finalization, schema construction, and runtime reads
    of configuration. Examples:

        - Missing ``Meta.model``.
        - ``fields`` and ``exclude`` declared together.
        - A deferred-surface key (``aggregate_class``, ``fields_class``,
          ``search_fields``) declared before the feature that owns it has
          shipped.
        - A second ``DjangoType`` claiming ``Meta.primary`` for a model that
          already has one, or a ``primary`` flag flipped on re-register.
          Registering several types against one model is supported; only the
          ambiguity raises.
        - Several ``DjangoType`` subclasses for one model with none declared
          primary, which ``types/finalizer.py`` detects at finalization
          rather than at registration.
        - A non-mapping ``DJANGO_STRAWBERRY_FRAMEWORK`` settings value.

    ``SyncMisuseError`` also inherits ``RuntimeError`` for unsupported synchronous execution,
    including a synchronous resolver invoking an asynchronous hook.
    """


def _model_label(model: object) -> str:
    """Return a model's ``app_label.ModelName``, or the value's kind when it has no ``_meta.label``."""
    from .utils import introspection  # noqa: PLC0415 - import cycle

    meta = introspection.mro_attr(model, "_meta")
    label = None if meta is None else getattr(meta, "label", None)
    if isinstance(label, str):
        return introspection.text(label, fallback=introspection.kind(model))
    return introspection.kind(model)


def _terminal_label(terminal: object) -> str:
    """Return a Django field's ``name``, or the value's kind for anything else."""
    from .utils import introspection  # noqa: PLC0415 - import cycle

    name = getattr(terminal, "name", None)
    if isinstance(name, str):
        return introspection.text(name, fallback=introspection.kind(terminal))
    return introspection.kind(terminal)


class PathResolutionError(_PickledByArguments, ConfigurationError):
    """Raised when a model-field path cannot be strictly classified.

    This is a ``ConfigurationError`` for a framework-generated or consumer-declared
    traversal. The lenient to-many probe catches this error from strict
    classification before trying its fallback walk.

    ``utils/relations.py::classify_path`` raises it for these inputs:

        - A segment that ``Model._meta.get_field`` rejects (``FieldDoesNotExist``),
          including a hidden reverse relation declared ``related_name="+"``.
        - A non-final scalar segment that cannot be traversed.
        - A forward ``GenericForeignKey``, whether terminal or mid-path.
        - A ``field_path`` whose type is anything other than exact ``str``.
          This refusal names the whole value as the segment.

    ``orders/sets.py::_classify_declared_path`` also raises it when the declared
    owner is not a model class. The message gives the model label or owner kind,
    the full path, and the offending segment.
    """

    _pickle_arguments: ClassVar[tuple[str, ...]] = ("model", "field_path", "segment")

    def __init__(
        self,
        model: object,
        field_path: str,
        segment: str,
    ) -> None:
        """Build the message from the unclassifiable ``segment`` of ``field_path`` on ``model``."""
        super().__init__(
            f"Cannot classify path {field_path!r} on model {_model_label(model)}: "
            f"segment {segment!r} is not a traversable model-field relation.",
        )
        self.model: object = model
        self.field_path: str = field_path
        self.segment: str = segment


class LookupValidationError(_PickledByArguments, ConfigurationError):
    """An invalid Django lookup expression for a field or expression.

    ``utils/relations.py::_walk_lookup_expr`` raises this ``ConfigurationError`` for:

        - A ``lookup_expr`` whose type is anything other than exact ``str``.
        - ``lookup_expr`` is empty, or splitting it on ``LOOKUP_SEP`` yields an
          empty part (e.g. ``"date__"`` or a leading ``"__"``).
        - A non-final part does not resolve as a transform on the current
          output field (``get_transform`` returns ``None``).
        - The final part resolves as neither a lookup (``get_lookup``) nor a
          trailing transform whose output supports the implicit ``exact``.

    The message gives the terminal name or kind, the full ``lookup_expr``,
    and the offending part.
    """

    _pickle_arguments: ClassVar[tuple[str, ...]] = ("terminal", "lookup_expr", "part")

    def __init__(
        self,
        terminal: object,
        lookup_expr: str,
        part: str,
    ) -> None:
        """Build the message from the invalid ``part`` of ``lookup_expr`` for ``terminal``."""
        super().__init__(
            f"Invalid lookup expression {lookup_expr!r} for terminal "
            f"{_terminal_label(terminal)}: part {part!r} is not a valid transform "
            "or lookup.",
        )
        self.terminal: object = terminal
        self.lookup_expr: str = lookup_expr
        self.part: str = part


class OptimizerError(DjangoStrawberryFrameworkError):
    """An optimizer planning refusal or a strictness failure for a relation that would load.

    Raise sites:

        - Strictness ``"raise"`` refuses a lazy load during unplanned or
          unsatisfied relation access. This includes an unsafe planned
          foreign-key elision and a nested connection's per-parent fallback
          when the planned window cannot serve it.
        - Window fetch-mode contract: ``utils/connections.py::
          assert_window_fetch_mode`` rejects a window that engages the
          count-free ``hasNextPage`` probe while also annotating the partition
          count (a planner/strategy bug that would otherwise pass the n+1
          sentinel through as a real edge).
        - Window bounds: ``utils/connections.py::window_range_plan`` rejects
          a negative offset or limit on a direct window request.
        - Reversed keyset window: ``optimizer/plans.py::apply_window_pagination``
          rejects a keyset-seek window that is also reversed, since backward
          keyset pagination resolves through the per-parent/root slicer, never a
          reversed window plan.
        - Hooked relation without resolve info
          (``optimizer/walker.py::_hook_info``): a direct walk planned with no
          operation's resolve info reaches a relation whose target declares
          ``get_queryset``, which receives ``strawberry.Info`` and never ``None``.
    """
