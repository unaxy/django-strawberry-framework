"""Import helpers for best-effort, loaded-only, and guarded optional-dependency lookups.

The owner for the package's "reach into a module that may not be
importable / may not be loaded" patterns. New optional-import handling (a
partially-installed extra, a sidecar package absent from a build) belongs
here, not inline at a new call site. One optional-dependency import is handled
inline: ``routers.py::_build_router_class_uncached`` names a present-but-broken
``channels`` install after ``require_channels`` passed.
"""

from __future__ import annotations

import importlib
import sys
from typing import TYPE_CHECKING, TypeVar

from ._narrowing import is_class, read_attr

if TYPE_CHECKING:
    from types import ModuleType

__all__ = [
    "CHANNELS_FLOOR",
    "CRYPTOGRAPHY_FLOOR",
    "DEBUG_TOOLBAR_FLOOR",
    "DRF_FLOOR",
    "STRAWBERRY_FLOOR",
    "import_attr_if_importable",
    "import_class_if_importable",
    "loaded_attr",
    "require_optional_module",
]


# Verified soft-dependency and Strawberry floors. Each ``*_FLOOR`` is the version
# its install hint interpolates, so no hint carries a bare literal;
# ``tests/test_ci_governance.py`` compares it to its ``pyproject.toml`` row. The
# CI floor cell and BUILD.md carry their own gates against that row, and each
# test re-types its hint literal; prose restatements (docs, specs, glossary) are
# ungated, so a bump sweeps the tree for the package name and reads each hit.

# The ``routers.py`` and ``auth/sessions.py`` Channels hints.
CHANNELS_FLOOR = "4.3.2"

# ``routers.py``'s broken-``strawberry.channels`` hint.
STRAWBERRY_FLOOR = "0.328.0"

# ``middleware/debug_toolbar.py``'s toolbar-absent hint.
DEBUG_TOOLBAR_FLOOR = "7.0.0"

# ``rest_framework/__init__.py``'s DRF-absent hint.
DRF_FLOOR = "3.17.0"

# ``keyset.py``'s ``Meta.cursor_field`` hint (the AES-SIV floor).
CRYPTOGRAPHY_FLOOR = "44.0.0"


def import_attr_if_importable(module_path: str, attr_name: str) -> object | None:
    """Return an attribute from a best-effort module import.

    An ``ImportError`` from importing the module returns ``None``, including
    for a ``None`` entry in ``sys.modules``. Attribute lookup on a successfully
    imported module propagates ``AttributeError`` for a missing name.
    """
    try:
        module = importlib.import_module(module_path)
    except ImportError:
        return None
    return read_attr(module, attr_name)


_T = TypeVar("_T")


def import_class_if_importable(
    module_path: str,
    attr_name: str,
    base: type[_T],
) -> type[_T] | None:
    """``import_attr_if_importable`` narrowed to a ``base`` subclass, else ``None``."""
    cls = import_attr_if_importable(module_path, attr_name)
    return cls if is_class(cls) and issubclass(cls, base) else None


def loaded_attr(module_path: str, attr_name: str) -> object | None:
    """Return an attribute from a module already present in ``sys.modules``.

    An absent key or a ``None`` entry returns ``None`` without importing.
    A loaded module missing the name raises ``AttributeError``.
    """
    module = sys.modules.get(module_path)
    if module is None:
        return None
    return read_attr(module, attr_name)


def require_optional_module(module_name: str, *, install_hint: str) -> ModuleType:
    """Return the imported module or raise ``ImportError`` with an install hint.

    Each call invokes ``importlib.import_module`` and uses Python's current module cache.
    The optional-dependency guard supplies its feature's ``install_hint``
    (spec-041 Decision 5). If the import raises ``ImportError``, the new
    ``ImportError`` carries that hint and chains the original exception.
    """
    try:
        return importlib.import_module(module_name)
    except ImportError as exc:
        raise ImportError(install_hint) from exc
