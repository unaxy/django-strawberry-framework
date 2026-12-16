"""Django ``AppConfig`` - registers the package and applies its Strawberry patches at app load."""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.apps import AppConfig
from typing_extensions import override

if TYPE_CHECKING:
    from django_stubs_ext import StrOrPromise


class DjangoStrawberryFrameworkConfig(AppConfig):
    """Register django-strawberry-framework with Django's app loader."""

    name: str = "django_strawberry_framework"
    # Declared at the base type: ``AppConfig.verbose_name`` is a mutable attribute that
    # accepts a lazy translation, so a plain ``str`` here would narrow it covariantly.
    verbose_name: StrOrPromise = "Django Strawberry Framework"

    @override
    def ready(self) -> None:
        """Apply the Strawberry patches at app load.

        ``_strawberry_patches.apply`` reads ``APPLY_UPSTREAM_PATCHES`` and owns the patch
        inventory; listing the package in ``INSTALLED_APPS`` is the whole opt-in, and a
        repeated ``ready()`` is safe.
        """
        from django_strawberry_framework._strawberry_patches import apply as apply_strawberry  # noqa: PLC0415 - patches load once Django is configured

        apply_strawberry()
