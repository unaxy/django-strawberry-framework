"""Package-init tests pinning the ``utils`` package's re-export surface.

``django_strawberry_framework/utils/__init__.py`` re-exports nothing: every caller
imports the owning submodule. The SET is pinned because a name added here is a
public-surface widening that fails silently.
"""

from django_strawberry_framework import utils


def test_utils_package_reexport_surface_is_pinned() -> None:
    """The package's ``__all__`` is empty."""
    assert utils.__all__ == ()
