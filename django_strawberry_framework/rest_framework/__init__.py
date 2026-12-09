"""DRF serializer mutations: generated inputs, conversion, binding, and execution behind an import guard.

``djangorestframework`` is an optional dependency. Root import and star import work
without it because the DRF integration names are lazy and omitted from the root
``__all__``. A named DRF export imports its defining submodule through the root
``__getattr__``.

This subpackage calls ``require_drf()`` when Python loads it, before Python loads
any of its submodules. Both direct imports and lazy root exports reach the same
install-hint ``ImportError`` when DRF is absent.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django_strawberry_framework.utils.imports import DRF_FLOOR, require_optional_module

if TYPE_CHECKING:
    from types import ModuleType

# Install hint shared by direct subpackage imports and lazy root export lookups.
_DRF_INSTALL_HINT: str = (
    "SerializerMutation requires djangorestframework, which is not installed. Install it "
    f"with `pip install 'djangorestframework>={DRF_FLOOR}'` (the package's verified DRF floor)."
)


def require_drf() -> ModuleType:
    """Import the DRF ``rest_framework`` package or raise an installation hint.

    The subpackage initializer calls this guard. The shared
    ``utils/imports.py::require_optional_module`` helper chains the original
    import failure under the hint. The hint uses ``utils/imports.py::DRF_FLOOR``.
    """
    return require_optional_module("rest_framework", install_hint=_DRF_INSTALL_HINT)


# Guard on import: ``import django_strawberry_framework.rest_framework`` raises the
# guarded ``ImportError`` when DRF is absent (the root ``__getattr__`` reaches
# ``rest_framework.sets`` through this package, so the guard fires before the
# DRF-importing submodule loads).
_drf = require_drf()
del _drf  # only the raise is wanted; the module stays out of this namespace
