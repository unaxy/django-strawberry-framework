"""Fakeshop project command tests for inspect_django_type against example DjangoTypes.

Happy-path coverage via in-process ``call_command``. Bare-name resolution needs
a finalized registry, so the bare-name tests run under a registry-clear +
reload fixture backed by ``schema_reload.reload_all_project_schemas``;
the cold-path ``--schema`` test instead simulates a process that has not imported
the project schema by evicting
the schema modules from ``sys.modules`` so the ``--schema`` import re-runs
registration + finalization on its own.
"""

import importlib
import sys
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command
from schema_reload import reload_all_project_schemas

from django_strawberry_framework.registry import registry


def _field_row(text: str, field_name: str) -> str:
    """Return the single table row whose first token is ``field_name``.

    The command renders one row per selected field with a leading two-space
    indent, the field name in a left-justified column, then the django field
    type / graphql type / nullable / converter columns. Splitting on the row's
    first whitespace token isolates the row so per-row substring assertions
    (e.g. ``String`` vs ``String!``) cannot false-green against another row.
    """
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.split(" ", 1)[:1] == [field_name]:
            return line
    raise AssertionError(f"no row for field {field_name!r} in:\n{text}")


_SCHEMA_MODULES = (
    "config.schema",
    "apps.library.schema",
    "apps.products.schema",
    "apps.scalars.schema",
    "apps.kanban.schema",
    "apps.glossary.schema",
    "apps.accounts.schema",
)


def _reload_inspect_schema() -> None:
    """Clear the registry and reload the full project schema.

    Bare-name resolution must be order-independent: a test run alone behaves
    identically to one run after a sibling package test cleared the global
    registry or stranded a cached app schema module. Delegate to the shared
    full-reload helper so every contributing app is re-registered before the
    aggregate ``config.schema`` build.
    """
    reload_all_project_schemas()


@pytest.fixture
def reload_inspect_schema() -> None:
    """Recreate the project schema around package-test registry clears."""
    _reload_inspect_schema()


@pytest.mark.usefixtures("reload_inspect_schema")
def test_inspect_by_meta_name() -> None:
    """Bare lookup honors ``Meta.name`` (``PublicPatron``), not only ``__name__``.

    ``PublicPatronType`` declares ``name = "PublicPatron"`` - the SDL surface an
    operator sees in introspection. Pasting that GraphQL name into the CLI must
    resolve the type and title the table with the same authoritative name. The
    Python class name resolves too and titles the same SDL name.
    """
    out = StringIO()
    call_command("inspect_django_type", "PublicPatron", stdout=out)
    text = out.getvalue()
    assert text.splitlines()[0].startswith(
        "PublicPatron  (model: apps.library.models.Patron)",
    )
    assert "PublicPatronType" not in text.splitlines()[0]
    # A kept scalar column still renders (exclude drops email / fines only).
    assert "name" in text
    # The Python class name resolves too.
    out_cls = StringIO()
    call_command("inspect_django_type", "PublicPatronType", stdout=out_cls)
    assert out_cls.getvalue().splitlines()[0].startswith("PublicPatron  (model:")


@pytest.mark.usefixtures("reload_inspect_schema")
def test_inspect_by_registered_name() -> None:
    out = StringIO()
    call_command("inspect_django_type", "BookType", stdout=out)
    text = out.getvalue()
    assert "BookType" in text
    # Relay-Node pk (BookType declares ``interfaces = (relay.Node,)``,
    # spec-032): the interface-supplied ID!, not a plain Int!.
    assert " ID! " in _field_row(text, "id")
    assert "relay.Node id" in text
    # Per-row assertions so ``subtitle``'s String intent cannot false-green
    # against the ``title`` row's ``String!`` (``String`` is a substring of it).
    title_row = _field_row(text, "title")
    assert "String!" in title_row
    assert " no " in title_row
    # The converter column names the matched SCALAR_MAP row (TextField), the
    # MRO ancestor that fired -- not, in the subclass case, the concrete class.
    assert "SCALAR_MAP[TextField]" in title_row
    subtitle_row = _field_row(text, "subtitle")
    assert "String" in subtitle_row
    assert "String!" not in subtitle_row
    assert " yes " in subtitle_row
    assert "circulation_status" in text
    assert "choice enum" in text
    assert "genres" in text
    assert "[GenreType!]!" in text


@pytest.mark.usefixtures("reload_inspect_schema")
def test_inspect_labels_a_generated_column_by_the_column_it_computes() -> None:
    """A ``GeneratedField`` row names the ``SCALAR_MAP`` row of its ``output_field``.

    ``Shelf.code_length`` computes a ``BigIntegerField`` and ``Shelf.topic_length`` a
    nullable ``IntegerField``: each converter column reads ``GeneratedField ->`` the output's
    label, and the nullability column follows the output for ``topic_length``.
    """
    out = StringIO()
    call_command("inspect_django_type", "ShelfType", stdout=out)
    text = out.getvalue()
    code_length = _field_row(text, "code_length")
    assert "BigInt!" in code_length
    assert " no " in code_length
    assert "GeneratedField -> SCALAR_MAP[BigIntegerField]" in code_length
    topic_length = _field_row(text, "topic_length")
    assert "Int!" not in topic_length
    assert " yes " in topic_length
    assert "GeneratedField -> SCALAR_MAP[IntegerField]" in topic_length


@pytest.mark.usefixtures("reload_inspect_schema")
def test_inspect_by_dotted_path() -> None:
    out = StringIO()
    call_command("inspect_django_type", "apps.library.schema.BookType", stdout=out)
    text = out.getvalue()
    assert "BookType" in text
    assert " ID! " in _field_row(text, "id")
    assert "title" in text
    assert "String!" in text
    assert "subtitle" in text
    assert "circulation_status" in text
    assert "choice enum" in text


@pytest.mark.parametrize("selector", ["config.schema", "config.schema:schema"])
def test_inspect_with_schema_option(selector: str) -> None:
    """Cold path: --schema must register + finalize on its own.

    An in-process ``registry.clear()`` alone is not a cold start because
    ``import_module_symbol`` returns the cached module without re-running its
    import-time side effects. Evict the schema modules from ``sys.modules`` so
    the ``--schema`` import re-executes class registration + finalize.

    Teardown puts the ORIGINAL module objects back (in ``sys.modules`` and as their
    parent package's attribute): a module-level ``from apps.library import schema``
    binding in another test module must keep naming the live module, and the
    half-registered re-import would otherwise collide at a later same-worker
    aggregate build -> ``DuplicatedTypeName``. The shared
    ``schema_reload.reload_all_project_schemas`` discipline then rebuilds the FULL
    project schema in place, so this cold-start simulation leaves the worker clean.
    """
    saved = {name: sys.modules.pop(name) for name in _SCHEMA_MODULES if name in sys.modules}
    registry.clear()

    try:
        out = StringIO()
        call_command("inspect_django_type", "BookType", "--schema", selector, stdout=out)
        text = out.getvalue()
        assert "BookType" in text
        assert "title" in text
        assert "String!" in text
        assert "subtitle" in text
        assert "circulation_status" in text
        assert "choice enum" in text
    finally:
        sys.modules.update(saved)
        for name, module in saved.items():
            parent, _, leaf = name.rpartition(".")
            setattr(sys.modules[parent], leaf, module)
        reload_all_project_schemas()


@pytest.mark.usefixtures("reload_inspect_schema")
def test_inspect_choice_field_row() -> None:
    out = StringIO()
    call_command("inspect_django_type", "BookType", stdout=out)
    text = out.getvalue()
    assert "circulation_status" in text
    assert "BookTypeCirculationStatusEnum" in text
    assert "choice enum" in text


@pytest.mark.usefixtures("reload_inspect_schema")
def test_inspect_relation_field_rows() -> None:
    out = StringIO()
    call_command("inspect_django_type", "BookType", stdout=out)
    text = out.getvalue()
    # Forward FK, M2M, and reverse FK render their resolved list / type
    # annotations and the friendly relation label in the converter column.
    shelf_row = _field_row(text, "shelf")
    assert "ShelfType!" in shelf_row
    assert "relation: forward FK" in shelf_row
    genres_row = _field_row(text, "genres")
    assert "[GenreType!]!" in genres_row
    assert "relation: M2M" in genres_row
    loans_row = _field_row(text, "loans")
    assert "[LoanType!]!" in loans_row
    assert "relation: reverse FK" in loans_row


@pytest.mark.usefixtures("reload_inspect_schema")
def test_inspect_consumer_authored_relation_field() -> None:
    """A live ``@strawberry.field`` relation override renders from the resolved type.

    ``BranchType.shelves`` (``apps/library/schema.py``) shadows the ``shelves``
    reverse-FK column with a consumer ``@strawberry.field`` resolver, so
    ``_build_annotations`` skips auto-synthesis for it and ``origin.__annotations__``
    holds a ``StrawberryAnnotation`` (not a renderable type). The command must read
    the resolved type from the finalized Strawberry field metadata - printing the
    real ``[ShelfType!]!`` list and the ``consumer strawberry.field (relation)``
    converter, NOT the auto reverse-FK label nor the ``StrawberryAnnotation`` repr.
    """
    out = StringIO()
    call_command("inspect_django_type", "BranchType", stdout=out)
    text = out.getvalue()
    shelves_row = _field_row(text, "shelves")
    assert "[ShelfType!]!" in shelves_row
    assert " no (list) " in shelves_row
    assert "consumer strawberry.field (relation)" in shelves_row
    # The auto reverse-FK converter must NOT fire for the overridden field, and
    # the StrawberryAnnotation repr must never leak into the type column.
    assert "relation: reverse FK" not in shelves_row
    assert "StrawberryAnnotation" not in text


@pytest.mark.usefixtures("reload_inspect_schema")
def test_inspect_consumer_authored_scalar_override_matrix() -> None:
    """``OverriddenScalarSpecimenType`` shows every consumer-authored scalar corner live.

    The scalars app's ``OverriddenScalarSpecimenType`` (``apps/scalars/schema.py``)
    overrides four columns four different ways; the command's converter column must
    name the row that actually produced each field, never the auto ``SCALAR_MAP``
    converter that ``_build_annotations`` skipped:

    - ``label`` - assigned ``@strawberry.field`` -> ``consumer strawberry.field (scalar)``
    - ``quantity`` - annotation-only widening (``Int`` column -> nullable ``Float``)
      -> ``consumer annotation (scalar)``, exercising the ``StrawberryOptional`` path
    - ``score`` - ``annotation + strawberry.field`` overlap idiom
    - ``token`` - annotation escape hatch over the unsupported ``Base36Field``

    The ``note`` field is the inverse: declared ``note: auto`` (declare-but-infer),
    so it is *not* a consumer override and its converter column names the auto
    ``SCALAR_MAP`` row exactly as a bare-selected field would.
    """
    out = StringIO()
    call_command("inspect_django_type", "OverriddenScalarSpecimenType", stdout=out)
    text = out.getvalue()

    label_row = _field_row(text, "label")
    assert "String!" in label_row
    assert "consumer strawberry.field (scalar)" in label_row
    assert "SCALAR_MAP" not in label_row

    quantity_row = _field_row(text, "quantity")
    assert "Float" in quantity_row
    assert "Float!" not in quantity_row
    assert " yes " in quantity_row
    assert "consumer annotation (scalar)" in quantity_row

    score_row = _field_row(text, "score")
    assert "Int!" in score_row
    assert "consumer annotation + strawberry.field (scalar)" in score_row

    token_row = _field_row(text, "token")
    assert "String!" in token_row
    assert "consumer annotation (scalar)" in token_row
    assert "SCALAR_MAP" not in token_row

    # ``note: auto`` is declare-but-infer, not an override: the auto SCALAR_MAP
    # converter still produces it, and it never reports a consumer-authored source.
    note_row = _field_row(text, "note")
    assert "String!" in note_row
    assert "SCALAR_MAP" in note_row
    assert "consumer" not in note_row


@pytest.mark.usefixtures("reload_inspect_schema")
def test_inspect_bigint_field_rows_use_package_scalar_name() -> None:
    """Cold path (no ``--schema``) names the ``BigInt`` scalar from ``scalars.py``.

    Without ``--schema`` there is no schema converter to read, so the command names
    ``BigIntegerField`` / ``PositiveBigIntegerField`` columns through the converter a
    ``strawberry_config()`` schema builds, whose scalar registry carries the package's
    ``BigInt`` definition. This pins that cold path against the real
    ``ScalarSpecimen`` model end-to-end.
    """
    out = StringIO()
    call_command("inspect_django_type", "ScalarSpecimenType", stdout=out)
    text = out.getvalue()
    signed_row = _field_row(text, "signed_big")
    assert "BigInt!" in signed_row
    unsigned_row = _field_row(text, "unsigned_big")
    assert "BigInt!" in unsigned_row


@pytest.mark.usefixtures("reload_inspect_schema")
def test_inspect_relay_node_pk_row() -> None:
    """GenreType declares ``interfaces = (relay.Node,)`` - its pk is suppressed.

    The pk row must report the interface-supplied ``ID!`` / ``relay.Node id``,
    sourced from the interface rather than indexing
    ``origin.__annotations__[pk_name]`` (which would ``KeyError``). ``ID!`` is the
    scalar the schema publishes for ``relay.GlobalID`` under the default config
    (``relay_use_legacy_global_id`` off), so the row matches the SDL's ``id: ID!``.
    """
    out = StringIO()
    call_command("inspect_django_type", "GenreType", stdout=out)
    text = out.getvalue()
    assert "GenreType" in text
    id_row = _field_row(text, "id")
    assert " ID! " in id_row
    assert "relay.Node id" in id_row


@pytest.mark.usefixtures("reload_inspect_schema")
def test_inspect_node_id_column_is_not_a_graphql_field() -> None:
    """``PublisherType.house_code: relay.NodeID[str]`` is no GraphQL field; ``id`` is the Node's.

    Strawberry treats the ``relay.NodeID`` annotation as private, so the type's
    published fields carry no ``house_code`` (the SDL reads ``id: ID!``,
    ``name: String!`` and the relations). The row names the column with ``-`` for
    the GraphQL type and nullability rather than raising.
    """
    out = StringIO()
    call_command("inspect_django_type", "PublisherType", stdout=out)
    text = out.getvalue()
    assert _field_row(text, "house_code") == (
        f"  {'house_code':<20} {'TextField':<20} {'-':<32} {'-':<10} (not a GraphQL field)"
    )
    assert _field_row(text, "id") == (
        f"  {'id':<20} {'BigAutoField':<20} {'ID!':<32} {'no':<10} relay.Node id"
    )
    assert [line.split()[0] for line in text.splitlines()[3:]] == [
        "editions",
        "editions_2",
        "printings_2",
        "id",
        "name",
        "house_code",
    ]


@pytest.mark.usefixtures("reload_inspect_schema")
def test_inspect_reads_resolved_annotation_not_field_null() -> None:
    """The command reports the post-override nullability for the acceptance type.

    The command runs over the ``NullabilityOverrideBookType`` acceptance
    type. ``title`` is a ``NOT NULL`` column flipped to ``String`` by
    ``nullable_overrides``; ``subtitle`` is a ``null=True`` column flipped to
    ``String!`` by ``required_overrides``. The command reads the resolved
    annotation from ``origin.__annotations__`` (which the override bakes in),
    NOT a ``convert_scalar`` re-run - a re-run would reproduce the column-native
    ``field.null`` and report the OPPOSITE result, so this distinguishes the two.
    """
    out = StringIO()
    call_command("inspect_django_type", "NullabilityOverrideBookType", stdout=out)
    text = out.getvalue()
    assert "NullabilityOverrideBookType" in text
    # title: forced nullable -> reported String (NOT String!) and nullable=yes.
    title_row = _field_row(text, "title")
    assert "String" in title_row
    assert "String!" not in title_row
    assert " yes " in title_row
    # subtitle: forced required -> reported String! and nullable=no.
    subtitle_row = _field_row(text, "subtitle")
    assert "String!" in subtitle_row
    assert " no " in subtitle_row


@pytest.mark.parametrize(
    "selector",
    ["PeriodicalType", "apps.library.schema.PeriodicalType"],
    ids=["bare", "dotted"],
)
@pytest.mark.usefixtures("reload_inspect_schema")
def test_inspect_connection_only_relation_shape_renders_row(
    selector: str,
) -> None:
    """Render a connection-only relation from its generated connection field.

    ``relation_shapes = {"issues": "connection"}`` pops the generated list
    annotation while leaving the Django field in ``selected_fields``. The row
    must render from the synthesized ``issues_connection`` sibling
    (``IssueTypeConnection!``) and name the connection-only shape, never
    ``KeyError`` or the suppressed ``[IssueType!]!`` list form.
    """
    out = StringIO()
    call_command("inspect_django_type", selector, stdout=out)
    text = out.getvalue()
    issues_row = _field_row(text, "issues")
    assert "IssueTypeConnection!" in issues_row
    assert "[IssueType!]!" not in issues_row
    assert "relation: reverse FK (connection-only)" in issues_row


@pytest.mark.parametrize(
    ("type_name", "attachment_type"),
    [("MediaSpecimenType", "DjangoFileType"), ("MediaSpecimenWithPathType", "DjangoFilePathType")],
    ids=["default-file", "path-opt-in"],
)
@pytest.mark.usefixtures("reload_inspect_schema")
def test_inspect_file_and_image_rows_name_output_converters(
    type_name: str,
    attachment_type: str,
) -> None:
    """File/image columns name ``convert_field_output``, not ``SCALAR_MAP``.

    Read-side ``FileField`` / ``ImageField`` annotations are the structured
    output objects from ``FIELD_OUTPUT_TYPE_MAP``. ``SCALAR_MAP`` keeps those
    rows as ``str`` for the filter-input path; attributing the displayed type to
    that map would mis-name the converter that actually fired. ``ImageField``
    must resolve to ``DjangoImageType`` via the shared MRO walk, never silently
    fall through to ``DjangoFileType``. The path-opt-in sibling swaps the
    attachment's output object to ``DjangoFilePathType``, and both the type
    column and the converter column name that swapped object.
    """
    out = StringIO()
    call_command("inspect_django_type", type_name, stdout=out)
    text = out.getvalue()

    attachment_row = _field_row(text, "attachment")
    attachment_cols = attachment_row.split()
    assert attachment_cols[2] == attachment_type
    assert attachment_cols[3] == "yes"
    assert " ".join(attachment_cols[4:]) == f"convert_field_output -> {attachment_type}"
    assert "SCALAR_MAP" not in attachment_row

    image_row = _field_row(text, "image")
    image_cols = image_row.split()
    assert image_cols[2] == "DjangoImageType"
    assert image_cols[3] == "yes"
    assert "convert_field_output -> DjangoImageType" in image_row
    assert "SCALAR_MAP" not in image_row
    assert "DjangoFileType" not in image_row


@pytest.mark.usefixtures("reload_inspect_schema")
def test_bad_dotted_path_raises_command_error() -> None:
    with pytest.raises(CommandError, match="No module named"):
        call_command("inspect_django_type", "does.not.exist.Type")


def test_dotted_path_reports_the_module_own_attribute_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ``AttributeError`` raised while the dotted path's module imports is the reported error."""
    _ = (tmp_path / "inspect_module_attribute_fault.py").write_text(
        "import os\nos.no_such_attribute_in_this_module\nBookType = None\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])
    importlib.invalidate_caches()
    with pytest.raises(
        CommandError,
        match="has no attribute 'no_such_attribute_in_this_module'",
    ) as exc_info:
        call_command("inspect_django_type", "inspect_module_attribute_fault.BookType")
    assert isinstance(exc_info.value.__cause__, AttributeError)
    assert "inspect_module_attribute_fault" not in sys.modules


@pytest.mark.usefixtures("reload_inspect_schema")
def test_malformed_dotted_path_raises_command_error() -> None:
    with pytest.raises(CommandError, match="module path is empty"):
        call_command("inspect_django_type", ".BookType")


def test_bad_schema_selector_raises_command_error() -> None:
    with pytest.raises(CommandError, match="No module named"):
        call_command("inspect_django_type", "BookType", "--schema", "nonexistent_xyz_module")


@pytest.mark.usefixtures("reload_inspect_schema")
@pytest.mark.parametrize("selector", ["config", "config.schema:Query"], ids=["package", "type"])
def test_schema_selector_naming_no_schema_raises_command_error(selector: str) -> None:
    """A ``--schema`` symbol that is not a schema is refused, not read as the default naming."""
    with pytest.raises(CommandError, match=r"is not an instance of strawberry\.Schema"):
        call_command("inspect_django_type", "BookType", "--schema", selector)


@pytest.mark.parametrize(
    ("selector", "message"),
    [
        ("", "module path is empty"),
        (":schema", "module path is empty"),
        (".config.schema", "relative module paths"),
    ],
    ids=["empty", "colon-only", "relative"],
)
def test_malformed_schema_selector_raises_command_error(selector: str, message: str) -> None:
    with pytest.raises(CommandError, match=message):
        call_command("inspect_django_type", "BookType", "--schema", selector)


@pytest.mark.usefixtures("reload_inspect_schema")
def test_unregistered_bare_name_raises_command_error() -> None:
    """A bare name with no registry match is refused even when the project schema is loaded."""
    with pytest.raises(CommandError, match="Import the project schema first"):
        call_command("inspect_django_type", "TotallyUnregisteredType")


@pytest.mark.usefixtures("reload_inspect_schema")
def test_non_djangotype_symbol_raises_command_error() -> None:
    with pytest.raises(CommandError, match="is not a DjangoType subclass"):
        call_command("inspect_django_type", "apps.library.models.Book")
