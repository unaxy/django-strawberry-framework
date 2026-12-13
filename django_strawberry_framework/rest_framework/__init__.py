"""DRF serializer mutations: generated inputs, conversion, binding, and execution behind an import guard.

``djangorestframework`` is an optional dependency. Root import and star import work
without it because the DRF integration names are lazy and omitted from the root
``__all__``. A named DRF export imports its defining submodule through the root
``__getattr__``.

This subpackage runs its ``utils/imports.py::require_optional_module`` guard when
Python loads it, before Python loads any of its submodules. Both direct imports and
lazy root exports reach the same install-hint ``ImportError`` when DRF is absent.
"""

from __future__ import annotations

from django_strawberry_framework.utils.imports import DRF_FLOOR, require_optional_module

# Install hint shared by direct subpackage imports and lazy root export lookups.
_DRF_INSTALL_HINT: str = (
    "SerializerMutation requires djangorestframework, which is not installed. Install it "
    f"with `pip install 'djangorestframework>={DRF_FLOOR}'` (the package's verified DRF floor)."
)

# Guard on import: ``import django_strawberry_framework.rest_framework`` raises the
# install-hint ``ImportError``, chaining the original, when DRF is absent (the root
# ``__getattr__`` reaches ``rest_framework.sets`` through this package, so the guard
# fires before the DRF-importing submodule loads).
_drf = require_optional_module("rest_framework", install_hint=_DRF_INSTALL_HINT)
del _drf  # only the raise is wanted; the module stays out of this namespace
