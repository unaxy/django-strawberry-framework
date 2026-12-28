"""DRF serializer mutations: generated inputs, conversion, binding, and execution behind an import guard.

``djangorestframework`` is optional. The package root exports the DRF names lazily and outside
``__all__``, and Python runs the guard below before it loads any submodule, so a direct import and
a root export reach the same install-hint ``ImportError`` when DRF is absent (spec-039 Decision
12).
"""

from __future__ import annotations

from django_strawberry_framework.utils.imports import DRF_FLOOR, require_optional_module

# Install hint shared by direct subpackage imports and lazy root export lookups.
_DRF_INSTALL_HINT: str = (
    "SerializerMutation requires djangorestframework, which is not installed. Install it "
    f"with `pip install 'djangorestframework>={DRF_FLOOR}'` (the package's verified DRF floor)."
)

_drf = require_optional_module("rest_framework", install_hint=_DRF_INSTALL_HINT)
del _drf  # only the raise is wanted; the module stays out of this namespace
