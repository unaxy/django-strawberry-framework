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

    The ``CommandError`` has the original's message, and the original as its cause. Any other
    exception propagates.
    """
    try:
        return importer()
    except (ImportError, AttributeError) as e:
        raise CommandError(str(e)) from e


def _validate_absolute_module_path(value: str, module_path: str, *, label: str) -> None:
    """Refuse an empty or relative module path: ``importlib``'s own error is no ``ImportError``."""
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


def _import_or_read(path: str) -> object:
    """Import ``path``, or read its last name off its parent where there is no such module.

    There is none when a ``ModuleNotFoundError`` names ``path`` or a dotted prefix of it, as for
    a class that holds a nested type. Any other error propagates, such as one for a dependency
    the module cannot find, and so does the error for a missing top-level module.
    """
    try:
        return import_module(path)
    except ModuleNotFoundError as e:
        parent, _, name = path.rpartition(".")
        if not parent or e.name is None or not f"{path}.".startswith(f"{e.name}."):
            raise
        return read_attr(_import_or_read(parent), name)


def import_string_or_command_error(dotted_path: str) -> object:
    """Resolve an absolute dotted object path: import its longest module prefix, read the rest."""
    parent, _, name = dotted_path.rpartition(".")
    _validate_absolute_module_path(dotted_path, parent, label="dotted object path")
    return import_or_command_error(lambda: read_attr(_import_or_read(parent), name))
