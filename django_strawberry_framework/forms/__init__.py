"""Form-mutations subsystem - the Django-``Form`` / ``ModelForm`` write side.

A four-module subpackage in the spirit of ``mutations/`` (the module names
mirror it per spec-038 Decision 4):

- ``converter.py`` - ``convert_form_field(field)`` uses the form-field registry for
  annotations and requiredness, including selected column-backed fields. The
  converter and resolver's shared decode kinds live in ``utils/inputs.py``. The
  reverse-map record itself is ``utils/inputs.py::InputFieldSpec``
  (``target_name`` = form field name), built by ``forms/inputs.py``.
- ``inputs.py`` - generated ``<FormClass>Input`` /
  ``<FormClass>PartialInput`` ``@strawberry.input`` classes built from the mutation's
  ``get_form_fields()`` hook, which defaults to copying the form class's
  ``base_fields``. The builder uses the ``utils/inputs.py`` materialization core
  shared with ``mutations/inputs.py``.
- ``sets.py`` - the ``DjangoFormMutation`` / ``DjangoModelFormMutation``
  bases, their ``Meta`` validation, and the finalizer phase-2.5 bind.
- ``resolvers.py`` - the sync and async form construction and validation pipeline.
  After validation, a ``ModelForm`` is saved and the row is re-fetched. A plain
  form runs ``perform_mutate`` and returns a payload with ``ok`` and ``errors``.

``sets.py`` (the two bases + ``Meta`` validation + the phase-2.5 bind) backs the
public re-exports below; the package-root ``__init__.py`` exports
``DjangoFormMutation`` / ``DjangoModelFormMutation`` from here.
"""

from __future__ import annotations

from .sets import DjangoFormMutation, DjangoModelFormMutation

__all__: tuple[str, ...] = ("DjangoFormMutation", "DjangoModelFormMutation")
