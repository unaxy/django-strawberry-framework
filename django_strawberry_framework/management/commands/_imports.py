"""Import helpers that translate bad management-command paths to ``CommandError``."""

from importlib import import_module
from typing import TYPE_CHECKING, TypeVar

from django.core.management.base import CommandError
from strawberry.utils.importer import import_module_symbol

from django_strawberry_framework.utils._narrowing import read_attr

if TYPE_CHECKING:
    from collections.abc import Callable

T = TypeVar("T")


def import_or_command_error(importer: "Callable[[], T]") -> T:
    """Run ``importer`` and re-raise ``ImportError``/``AttributeError`` as ``CommandError``.

    Returns the importer's value unchanged (call sites that import purely for
    side effect simply discard it). The original exception is preserved as the
    ``__cause__`` via ``from e`` and its ``str(e)`` becomes the ``CommandError``
    message, so the consumer sees the underlying import error without a traceback.
    """
    try:
        return importer()
    except (ImportError, AttributeError) as e:
        raise CommandError(str(e)) from e


def _validate_absolute_module_path(value: str, module_path: str, *, label: str) -> None:
    """Reject malformed module paths before ``importlib`` raises an unrelated exception."""
    if not module_path:
        raise CommandError(f"{value!r} is not a valid {label}: the module path is empty.")
    if module_path.startswith("."):
        raise CommandError(
            f"{value!r} is not a valid {label}: relative module paths are not supported.",
        )


def import_module_symbol_or_command_error(selector: str, *, default_symbol_name: str) -> object:
    """Resolve an absolute Strawberry ``module[:symbol]`` selector."""
    module_name = selector.split(":", 1)[0]
    _validate_absolute_module_path(selector, module_name, label="schema selector")
    return import_or_command_error(
        lambda: import_module_symbol(selector, default_symbol_name=default_symbol_name),
    )


def import_string_or_command_error(dotted_path: str) -> object:
    """Resolve an absolute dotted object path: import the longest module prefix, then walk names.

    The module prefix shortens only while the failure is a ``ModuleNotFoundError`` naming the
    candidate module or a dot-prefix of it (no such module; an attribute value stands in its
    place, as in a nested ``module.Outer.Inner`` path). An ``ImportError`` or ``AttributeError``
    the module's own import raises -- a fault inside the module, or a dependency it cannot
    import -- is the one the ``CommandError`` carries, so a fault inside the module is reported
    as itself.
    """
    module_name, _, _attribute = dotted_path.rpartition(".")
    _validate_absolute_module_path(dotted_path, module_name, label="dotted object path")
    parts = dotted_path.split(".")

    def _resolve() -> object:
        end = len(parts) - 1
        while True:
            candidate = ".".join(parts[:end])
            try:
                target: object = import_module(candidate)
            except ModuleNotFoundError as e:
                if (
                    e.name
                    and end > 1
                    and (e.name == candidate or candidate.startswith(f"{e.name}."))
                ):
                    end = max(1, e.name.count("."))
                    continue
                raise
            for part in parts[end:]:
                target = read_attr(target, part)
            return target

    return import_or_command_error(_resolve)
