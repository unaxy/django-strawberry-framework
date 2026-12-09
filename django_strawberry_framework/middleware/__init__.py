"""Django HTTP middleware integrations for django-strawberry-framework.

Importing this package leaves django-debug-toolbar unloaded. Configure
``django_strawberry_framework.middleware.debug_toolbar.DebugToolbarMiddleware``
in Django's ``MIDDLEWARE`` to load the guarded leaf module. The package
keeps parent imports independent of the optional dependency by leaving the
class on that leaf (spec-042 Decisions 3/4/5).
"""
