"""Public API of django-strawberry-framework, a DRF-inspired Django integration for Strawberry GraphQL."""

from importlib import import_module
from typing import TYPE_CHECKING, Any

# The package logger comes first among the package's own imports (isort sorts ``._logger``
# ahead of every subpackage), since subpackages read it as
# ``from django_strawberry_framework import logger``.
from ._logger import logger as logger
from .connection import DjangoConnection, DjangoConnectionField
from .error_policy import (
    DEFAULT_ERROR_POLICY,
    ErrorPolicy,
)
from .extensions.error_policy import DjangoErrorPolicyExtension
from .extensions.resource_policy import DjangoResourcePolicyExtension
from .forms import DjangoFormMutation, DjangoModelFormMutation
from .list_field import DjangoListField, ListArgumentError
from .mutations import (
    DjangoModelPermission,
    DjangoMutation,
    DjangoMutationField,
    FieldError,
)
from .optimizer import DjangoOptimizerExtension
from .optimizer.hints import OptimizerHint
from .permissions import (
    aapply_cascade_permissions,
    apply_cascade_permissions,
)
from .relay import DjangoNodeField, DjangoNodesField
from .resource_policy import (
    DEFAULT_RESOURCE_POLICY,
    RESOURCE_LIMIT_ERROR_CODE,
    ResourceLimitExceeded,
    ResourcePolicy,
)
from .scalars import BigInt, Upload, strawberry_config
from .schema import (
    SCHEMA_CONFIGURATION_ERROR_CODE,
    DjangoMutationExecutionContext,
    DjangoSchema,
)
from .types import DjangoType, SyncMisuseError, finalize_django_types
from .types.base import auto
from .types.converters import (
    DjangoFilePathType,
    DjangoFileType,
    DjangoImagePathType,
    DjangoImageType,
)
from .utils._narrowing import read_attr as _read_attr
from .utils.connections import PaginationArgumentError

# DjangoDebugExtension is not root-exported; import it from django_strawberry_framework.extensions.

# Hatchling reads this release literal through ``[tool.hatch.version]`` in pyproject.toml.
__version__ = "0.0.15"


# The optional DRF export table maps root names to their defining modules.
# These names stay outside ``__all__`` so star import leaves DRF unloaded.
_DRF_SOFT_EXPORTS: dict[str, str] = {
    "SerializerMutation": ".rest_framework.sets",
    "register_serializer_field_converter": ".rest_framework.serializer_converter",
    "SerializerFieldConversion": ".rest_framework.serializer_converter",
    "describe_serializer_input": ".rest_framework.inputs",
    "NestedSerializerConfig": ".rest_framework.inputs",
    # The frozen hook surface: the context every serializer consumer hook
    # receives instead of the live located instance.
    "SerializerHookContext": ".rest_framework.hook_context",
}

# The same names, imported for the type checker only, so a consumer's
# ``from django_strawberry_framework import SerializerMutation`` is the real class
# to it (a typed ``SerializerMutation`` subclass, ``@override`` on its hooks)
# instead of ``__getattr__``'s ``Any``. Runtime never executes this block: the
# names still resolve through the lazy guard below, so ``import
# django_strawberry_framework`` stays DRF-free. The redundant ``as`` aliases mark
# them re-exported. Each line mirrors one ``_DRF_SOFT_EXPORTS`` entry.
if TYPE_CHECKING:
    from .rest_framework.hook_context import SerializerHookContext as SerializerHookContext
    from .rest_framework.inputs import NestedSerializerConfig as NestedSerializerConfig
    from .rest_framework.inputs import describe_serializer_input as describe_serializer_input
    from .rest_framework.serializer_converter import (
        SerializerFieldConversion as SerializerFieldConversion,
    )
    from .rest_framework.serializer_converter import (
        register_serializer_field_converter as register_serializer_field_converter,
    )
    from .rest_framework.sets import SerializerMutation as SerializerMutation


# basedpyright: PEP 562 module __getattr__; a lazy re-export is whatever the named attribute is
def __getattr__(name: str) -> Any:  # pyright: ignore[reportExplicitAny, reportAny]  # noqa: ANN401 - lazy re-export is whatever the attribute is
    """Resolve optional DRF exports by name through the subpackage's import guard.

    Loading the ``rest_framework`` subpackage runs ``require_drf()``, which raises an
    install-hint ``ImportError`` when DRF is absent. An unrelated attribute miss raises
    the usual ``AttributeError``.

    The resolved name stays outside the root namespace. Each lookup uses Python's
    module cache. The next lookup after the subpackage and its defining modules are
    evicted runs the guard again. These exports stay outside ``__all__``, so star
    import leaves DRF unloaded (spec-039 Decision 12).
    """
    submodule = _DRF_SOFT_EXPORTS.get(name)
    if submodule is not None:
        return _read_attr(import_module(submodule, __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = (
    "DEFAULT_ERROR_POLICY",
    "DEFAULT_RESOURCE_POLICY",
    "RESOURCE_LIMIT_ERROR_CODE",
    "SCHEMA_CONFIGURATION_ERROR_CODE",
    "BigInt",
    "DjangoConnection",
    "DjangoConnectionField",
    "DjangoErrorPolicyExtension",
    "DjangoFilePathType",
    "DjangoFileType",
    "DjangoFormMutation",
    "DjangoImagePathType",
    "DjangoImageType",
    "DjangoListField",
    "DjangoModelFormMutation",
    "DjangoModelPermission",
    "DjangoMutation",
    "DjangoMutationExecutionContext",
    "DjangoMutationField",
    "DjangoNodeField",
    "DjangoNodesField",
    "DjangoOptimizerExtension",
    "DjangoResourcePolicyExtension",
    "DjangoSchema",
    "DjangoType",
    "ErrorPolicy",
    "FieldError",
    "ListArgumentError",
    "OptimizerHint",
    "PaginationArgumentError",
    "ResourceLimitExceeded",
    "ResourcePolicy",
    "SyncMisuseError",
    "Upload",
    "__version__",
    "aapply_cascade_permissions",
    "apply_cascade_permissions",
    "auto",
    "finalize_django_types",
    "strawberry_config",
)
