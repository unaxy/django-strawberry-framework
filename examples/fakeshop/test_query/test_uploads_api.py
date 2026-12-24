"""Live GraphQL HTTP tests for the file / image field wire contract.

These earn the package's ``FileField`` / ``ImageField`` coverage over a real
``/graphql/`` round-trip (the placement the ``test_query`` README reserves for
the consumer-visible contract), against the ``scalars`` app's ``MediaSpecimen``
model. They cover:

- the **read** output objects (`DjangoFileType` / `DjangoImageType`) over HTTP,
  the default-nullable SDL shape (a *required* column still renders nullable),
  populated subfield serialization, and the empty-file object-null behavior;
- the **selection** of file columns: a ``FileField`` / ``ImageField`` dropped by
  ``Meta.fields`` or ``Meta.exclude`` publishes no field on the read type;
- the **degradation** contract each subfield carries: a backend that cannot
  produce a filesystem path nulls only ``path``, a file gone from storage nulls
  only ``size``, unparsable image bytes null ``width`` / ``height``, and a
  ``SuspiciousFileOperation`` surfaces as a reported error rather than a silent
  ``null``;
- the **write** ``Upload`` mapping: the generated ``MediaSpecimenInput`` exposes
  ``Upload`` over HTTP, and a real GraphQL **multipart** request creates a row
  with uploaded files end to end (URL routing -> view -> multipart parse ->
  schema execution -> JSON response);
- the **update** path over a non-Relay primary: ``updateMediaSpecimen`` takes
  the raw pk ``id:``, and an uncoercible or missing pk is the not-found
  ``FieldError`` on ``id``;
- a holder ``ModelForm`` update over the ``null=True, blank=False`` ``spare_image``
  (no shipped form writes it): an explicit ``null`` is the form field's
  ``required`` error, never a kept or cleared image;
- holder ``ModelForm`` updates omitting ``attachment``: a ``FileField``, a field
  rendered with a ``forms.FileInput`` and a ``CharField`` with one keep the stored
  file and report ``changed_data`` as Django does; a ``FileField``'s
  ``clean_attachment`` clear is written; a required widget-only field refuses with
  its ``required`` error; a widget-only field's non-empty ``clean_attachment`` value
  and a model ``clean()``'s value are written;
- holder ``ModelForm`` updates clearing ``attachment`` or ``optionalAttachment`` with
  an explicit ``null`` through an
  optional ``CharField`` with a ``FileInput`` or ``ClearableFileInput``: the empty name is
  stored, never the text ``"False"`` the field would clean the clear sentinel to, over a
  column whose validators would refuse that text too, and beside a multipart upload
  spooled to a temporary file in the ``QueryDict`` a ``get_form_kwargs`` binds as ``files``,
  and a ``clean_attachment`` value is written;
- holder ``ModelForm`` updates over all four file columns: an explicit ``null`` on the
  optional one stores the empty name and keeps the other three files, and a ``disabled``
  file or image field ignores the ``null`` and keeps its stored file, its storage read once.

The suite drives through the package's own ``TestClient`` (spec-043):
the JSON posts earn the helper's happy-path lines live, and the multipart
mutations earn the owned path-keyed ``files=`` builder - the nested
input-object shape (``data.attachment`` / ``data.image``) combined with a named
operation is exactly the envelope the engine base's map builder cannot produce.
"""

from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import ClassVar, NoReturn

import pytest
import strawberry
from apps.products.services import create_users
from apps.scalars import models
from django import forms
from django.contrib.auth.models import Permission, User
from django.core.exceptions import SuspiciousFileOperation
from django.core.files.base import ContentFile, File
from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile, UploadedFile
from django.core.validators import FileExtensionValidator
from django.db.models import Model
from django.http import HttpRequest, HttpResponseBase, QueryDict
from django.test import override_settings
from django.urls import path
from graphql_client import (
    JSONObject,
    graphql_payload,
    json_at,
    json_list,
    json_object,
    json_str,
    middleware_without_debug_toolbar,
    read_attr,
    saved_pk,
)
from strawberry import relay
from typing_extensions import override

from django_strawberry_framework import (
    DjangoModelFormMutation,
    DjangoMutationField,
    DjangoSchema,
    DjangoType,
    finalize_django_types,
)
from django_strawberry_framework.testing import TestClient
from django_strawberry_framework.utils.typing import call_forwarded
from django_strawberry_framework.views import DjangoGraphQLView
from tests._idioms import PingQuery, needs_pillow, png_bytes


def _read_all(handle: "File[bytes]") -> object:
    """The whole remaining content of an open stored file."""
    read = read_attr(handle, "read")
    assert callable(read), read
    return read()


# A 5x9 PNG so the live ``width`` / ``height`` assertions read distinct,
# deterministic values rather than a square that could pass by coincidence.
_IMAGE_WIDTH = 5
_IMAGE_HEIGHT = 9

# The production error policy substitutes its own stable message for any
# exception it did not expect, so a row that asserts on the ORIGINAL message
# opens the policy's pass-through gate with ``DEBUG=True``. The toolbar
# middleware is dropped in the same override because fakeshop wires
# debug-toolbar behind ``DEBUG`` and it would inject a panel against ``djdt``
# routes the URLconf never computed.
_ERROR_POLICY_PASS_THROUGH = {"DEBUG": True, "MIDDLEWARE": middleware_without_debug_toolbar()}


def _png_bytes() -> bytes:
    return png_bytes(_IMAGE_WIDTH, _IMAGE_HEIGHT)


def _introspect_type(name: str, selection: str) -> JSONObject:
    # ``assert_no_errors=True`` (the TestClient default) asserts the body
    # carries no "errors".
    res = TestClient().query(f'query {{ __type(name: "{name}") {{ {selection} }} }}')
    assert res.response.status_code == 200
    assert res.data is not None
    return json_object(res.data, "__type")


# ---------------------------------------------------------------------------
# Read side (DjangoFileType / DjangoImageType output objects)
# ---------------------------------------------------------------------------


def test_media_specimen_output_sdl_is_default_nullable_over_http() -> None:
    """A *required* FileField / ImageField renders as a NULLABLE output object.

    The columns are ``null=False, blank=False`` yet the live SDL exposes
    ``attachment: DjangoFileType`` / ``image: DjangoImageType`` (OBJECT, not
    NON_NULL) - the spec-037 Decision 4 default-nullable object contract, proven
    over the wire via introspection.
    """
    media_type = _introspect_type(
        "MediaSpecimenType",
        "fields { name type { kind name } }",
    )
    by_name = {json_at(f, "name"): json_at(f, "type") for f in json_list(media_type, "fields")}
    assert by_name["attachment"] == {"kind": "OBJECT", "name": "DjangoFileType"}
    assert by_name["image"] == {"kind": "OBJECT", "name": "DjangoImageType"}


@pytest.mark.parametrize("type_name", ["DjangoFileType", "DjangoImageType"], ids=["file", "image"])
def test_default_file_output_objects_expose_no_filesystem_path_over_http(type_name: str) -> None:
    """Neither default output object publishes ``path`` in the live schema (spec-048 Decision 1).

    Introspection over the real endpoint, not a rendered SDL string: this is the
    surface an untrusted client actually sees, and an absent field is exactly
    what "the server's absolute path is not client data" has to mean on the
    wire.
    """
    output_type = _introspect_type(type_name, "fields { name }")
    names = {json_at(field, "name") for field in json_list(output_type, "fields")}
    expected = {"name", "size", "url"}
    if type_name == "DjangoImageType":
        expected |= {"width", "height"}
    assert names == expected


@pytest.mark.parametrize("type_name", ["DjangoFileType", "DjangoImageType"], ids=["file", "image"])
def test_file_output_objects_publish_nullable_subfields_over_http(type_name: str) -> None:
    """Every subfield a storage read can fail is nullable; only the stored ``name`` is not.

    The divergence from upstream's all-non-null subfields, read off the live
    schema: ``size`` / ``url`` (and ``width`` / ``height`` on the image type)
    are the reads that answer ``null`` for a vanished file, a backend with no
    absolute paths, or bytes no image parser recognizes, so declaring any of
    them non-null would let one such row take the whole object down. ``name``
    is the stored column string and stays non-null.
    """
    fields = {
        json_str(field, "name"): json_at(field, "type")
        for field in json_list(
            _introspect_type(type_name, "fields { name type { kind name } }"),
            "fields",
        )
    }

    expected = {
        "name": {"kind": "NON_NULL", "name": None},
        "size": {"kind": "SCALAR", "name": "Int"},
        "url": {"kind": "SCALAR", "name": "String"},
    }
    if type_name == "DjangoImageType":
        expected.update(
            width={"kind": "SCALAR", "name": "Int"},
            height={"kind": "SCALAR", "name": "Int"},
        )
    assert fields == expected


def test_filesystem_path_opt_in_is_absent_unless_declared_over_http() -> None:
    """The opt-in is per column and per type: only the declared column gets the path type.

    ``MediaSpecimenType`` declares no opt-in and keeps the pathless objects;
    ``MediaSpecimenWithPathType`` names ``attachment`` only, so ``attachment``
    resolves to ``DjangoFilePathType`` while its own ``image`` stays
    ``DjangoImageType`` (spec-048 Decision 2).
    """
    default_fields = {
        json_str(field, "name"): json_at(field, "type")
        for field in json_list(
            _introspect_type("MediaSpecimenType", "fields { name type { kind name } }"),
            "fields",
        )
    }
    assert default_fields["attachment"] == {"kind": "OBJECT", "name": "DjangoFileType"}
    assert default_fields["image"] == {"kind": "OBJECT", "name": "DjangoImageType"}

    opt_in_fields = {
        json_str(field, "name"): json_at(field, "type")
        for field in json_list(
            _introspect_type("MediaSpecimenWithPathType", "fields { name type { kind name } }"),
            "fields",
        )
    }
    assert opt_in_fields["attachment"] == {"kind": "OBJECT", "name": "DjangoFilePathType"}
    assert opt_in_fields["image"] == {"kind": "OBJECT", "name": "DjangoImageType"}

    path_field = next(
        field
        for field in json_list(
            _introspect_type("DjangoFilePathType", "fields { name description }"),
            "fields",
        )
        if json_at(field, "name") == "path"
    )
    assert "SECURITY" in json_str(path_field, "description")


@pytest.mark.parametrize(
    ("type_name", "attachment_type"),
    [("MediaSpecimenType", "DjangoFileType"), ("MediaSpecimenWithPathType", "DjangoFilePathType")],
    ids=["meta_fields", "meta_exclude"],
)
def test_file_and_image_columns_left_out_of_the_selection_are_absent_over_http(
    type_name: str,
    attachment_type: str,
) -> None:
    """A file / image column the type's selection drops publishes no field.

    ``MediaSpecimenType`` narrows by ``Meta.fields`` and
    ``MediaSpecimenWithPathType`` by ``Meta.exclude``; each leaves out the
    ``optional_attachment`` ``FileField`` and the ``spare_image`` ``ImageField``.
    The generated file resolvers attach only to the selected columns, so neither
    dropped column surfaces as a resolver-backed field, while the selected
    ``attachment`` / ``image`` beside them keep their output objects.
    """
    fields = {
        json_str(field, "name"): json_at(field, "type")
        for field in json_list(
            _introspect_type(type_name, "fields { name type { kind name } }"),
            "fields",
        )
    }
    assert set(fields) == {
        "id",
        "label",
        "attachment",
        "image",
    }
    assert fields["attachment"] == {"kind": "OBJECT", "name": attachment_type}
    assert fields["image"] == {"kind": "OBJECT", "name": "DjangoImageType"}


@pytest.mark.django_db
def test_opted_in_filesystem_path_resolves_over_http(tmp_path: Path) -> None:
    """The declared column serves its real absolute path; the default type still cannot.

    Both halves matter: the opt-in has to actually work (or a consumer who needs
    the path has no supported route and forks the type), and the un-opted type
    has to remain incapable of producing one in the same request.
    """
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        specimen = models.MediaSpecimen(label="p1")
        specimen.attachment.save("doc.txt", ContentFile(b"hello bytes"), save=False)
        specimen.image.save("pic.png", ContentFile(_png_bytes()), save=False)
        specimen.save()

        res = TestClient().query(
            """
            query {
              allMediaSpecimensWithPath {
                label
                attachment { name path url }
                image { name url }
              }
            }
            """,
        )
        assert res.response.status_code == 200
        assert res.data is not None
        row = json_object(res.data, "allMediaSpecimensWithPath", 0)
        assert json_at(row, "attachment", "path") == specimen.attachment.path
        assert json_str(row, "attachment", "path").startswith(str(tmp_path))

        # The un-opted type cannot even be asked for it.
        refused = TestClient().query(
            "query { allMediaSpecimens { attachment { path } } }",
            assert_no_errors=False,
        )
        assert refused.data is None
        assert refused.errors is not None
        refused_error = refused.errors[0]
        assert "message" in refused_error
        assert "path" in refused_error["message"]


@pytest.mark.django_db
def test_populated_file_and_image_resolve_subfields_over_http(tmp_path: Path) -> None:
    """A populated FileField / ImageField resolves name/size/url (+ width/height) over HTTP."""
    image_bytes = _png_bytes()
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        specimen = models.MediaSpecimen(label="m1")
        specimen.attachment.save("doc.txt", ContentFile(b"hello bytes"), save=False)
        specimen.image.save("pic.png", ContentFile(image_bytes), save=False)
        specimen.save()

        res = TestClient().query(
            """
            query {
              allMediaSpecimens {
                label
                attachment { name size url }
                image { name size url width height }
              }
            }
            """,
        )
        assert res.response.status_code == 200
        assert res.data is not None
        rows = json_list(res.data, "allMediaSpecimens")
        assert len(rows) == 1, rows
        row = json_object(rows, 0)

    assert row["label"] == "m1"
    assert json_str(row, "attachment", "name").endswith("doc.txt")
    assert json_at(row, "attachment", "size") == len(b"hello bytes")
    # ``url`` is string-built from MEDIA_URL (+ the stored name); it never raises.
    assert json_str(row, "attachment", "url").startswith("/media/")
    assert json_str(row, "attachment", "url").endswith("doc.txt")
    assert json_str(row, "image", "name").endswith("pic.png")
    assert json_at(row, "image", "size") == len(image_bytes)
    assert json_str(row, "image", "url").startswith("/media/")
    assert json_str(row, "image", "url").endswith("pic.png")
    assert json_at(row, "image", "width") == _IMAGE_WIDTH
    assert json_at(row, "image", "height") == _IMAGE_HEIGHT


@pytest.mark.django_db
def test_empty_required_file_resolves_to_null_over_http(tmp_path: Path) -> None:
    """An empty value on a required FileField / ImageField resolves the object to ``null``.

    A row created with no files stores ``""`` (the legacy / direct-create edge);
    because the generated SDL is nullable by default, the object resolves to
    ``null`` over HTTP instead of raising a non-null execution error.
    """
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        models.MediaSpecimen.objects.create(label="empty")

        res = TestClient().query(
            "{ allMediaSpecimens { label attachment { url } image { url } } }",
        )
        assert res.response.status_code == 200

    assert res.data is not None
    row = json_object(res.data, "allMediaSpecimens", 0)
    assert row["label"] == "empty"
    assert row["attachment"] is None
    assert row["image"] is None


@pytest.mark.django_db
def test_empty_image_beside_populated_file_resolves_only_the_image_to_null_over_http(
    tmp_path: Path,
) -> None:
    """The empty-file guard is per column: an unset image is ``null`` beside a resolved file.

    Both columns are required, so a row stored with only the attachment leaves
    ``image`` holding ``""``. The generated parent resolver maps that one empty
    ``FieldFile`` to ``None`` without disturbing its populated sibling in the
    same row - the whole-row ``null`` that a shared guard would produce is the
    failure this rules out.
    """
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        specimen = models.MediaSpecimen(label="file-only")
        specimen.attachment.save("doc.txt", ContentFile(b"hello bytes"), save=False)
        specimen.save()

        res = TestClient().query(
            "{ allMediaSpecimens { label attachment { name } image { name } } }",
        )
        assert res.response.status_code == 200
        assert res.data is not None
        row = json_object(res.data, "allMediaSpecimens", 0)

    assert row["label"] == "file-only"
    assert json_str(row, "attachment", "name").endswith("doc.txt")
    assert row["image"] is None


@pytest.mark.django_db
def test_storage_without_absolute_paths_nulls_only_the_path_subfield_over_http(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A backend that cannot produce a path nulls ``path`` alone; ``name`` / ``url`` resolve.

    ``types/converters.py::_safe_file_attr`` guards each subfield, not the parent
    object: a storage backend whose ``path`` raises ``NotImplementedError`` (the
    S3-style case, and the reason the opt-in subfield is nullable) degrades that
    one subfield while the sibling subfields of the SAME object still answer.
    All three are selected in one request, so a guard that sat on the parent
    would show up as ``attachment: null`` rather than a null ``path``.
    """
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        specimen = models.MediaSpecimen(label="unpathable")
        specimen.attachment.save("doc.txt", ContentFile(b"hello bytes"), save=False)
        specimen.save()

        def _no_absolute_path(_self: FileSystemStorage, _name: str) -> NoReturn:
            raise NotImplementedError("This backend doesn't support absolute paths.")

        monkeypatch.setattr(FileSystemStorage, "path", _no_absolute_path)

        res = TestClient().query(
            "{ allMediaSpecimensWithPath { attachment { name path url } } }",
        )
        assert res.response.status_code == 200
        assert res.data is not None
        attachment = json_object(res.data, "allMediaSpecimensWithPath", 0, "attachment")

    assert attachment["path"] is None
    assert json_str(attachment, "name").endswith("doc.txt")
    # ``url`` is string-built from MEDIA_URL and never consults storage paths.
    assert json_str(attachment, "url").endswith("doc.txt")


@pytest.mark.django_db
def test_vanished_file_resolves_size_to_null_over_http(tmp_path: Path) -> None:
    """A file gone from storage nulls ``size``; the stored ``name`` still resolves.

    ``FieldFile.size`` raises ``FileNotFoundError`` (an ``OSError``) once the
    underlying file is deleted, and the subfield guard degrades it to ``null``
    instead of failing the request. ``name`` is the stored column string, read
    without the guard, so it proves the object itself survived.
    """
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        specimen = models.MediaSpecimen(label="vanished")
        specimen.attachment.save("doc.txt", ContentFile(b"hello bytes"), save=False)
        specimen.save()
        Path(specimen.attachment.path).unlink()

        res = TestClient().query("{ allMediaSpecimens { attachment { name size } } }")
        assert res.response.status_code == 200
        assert res.data is not None
        attachment = json_object(res.data, "allMediaSpecimens", 0, "attachment")

    assert attachment["size"] is None
    assert json_str(attachment, "name").endswith("doc.txt")


@pytest.mark.django_db
@needs_pillow
def test_corrupt_image_resolves_width_and_height_to_null_over_http(tmp_path: Path) -> None:
    """Unparsable image bytes resolve ``width`` / ``height`` to ``null``; ``name`` survives.

    Django answers a dimension read on bytes Pillow cannot parse with ``None``
    rather than an exception, so what carries this case is the nullability
    ``DjangoImageType`` declares on both dimensions - the deliberate divergence
    from upstream's all-non-null subfields. Declaring them non-null would turn a
    single corrupt row into a non-null execution error that takes the whole
    object down; the sibling rows read the same two subfields from a valid
    image, which is only the success half. The bytes are stored with
    ``save=False`` so nothing validates them as an image on the way to storage.
    """
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        specimen = models.MediaSpecimen(label="corrupt")
        specimen.attachment.save("doc.txt", ContentFile(b"hello bytes"), save=False)
        specimen.image.save("broken.png", ContentFile(b"not an image"), save=False)
        specimen.save()

        res = TestClient().query("{ allMediaSpecimens { image { name width height } } }")
        assert res.response.status_code == 200
        assert res.data is not None
        image = json_object(res.data, "allMediaSpecimens", 0, "image")

    assert image["width"] is None
    assert image["height"] is None
    assert json_str(image, "name").endswith("broken.png")


@pytest.mark.django_db
def test_suspicious_file_operation_is_reported_not_nulled_over_http(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``SuspiciousFileOperation`` on a subfield is reported, never a silent ``null``.

    It is a ``SuspiciousOperation`` - not one of the storage-shaped exceptions
    the subfield guard degrades - so a path-traversal signal has to reach the
    client as an error instead of reading like an ordinary backend that cannot
    produce a path. The request runs under the ``DEBUG`` pass-through so the
    original message is readable; with the production policy in force the same
    exception would still be reported, under the policy's stable text.
    """
    with override_settings(MEDIA_ROOT=str(tmp_path), **_ERROR_POLICY_PASS_THROUGH):
        specimen = models.MediaSpecimen(label="suspicious")
        specimen.attachment.save("doc.txt", ContentFile(b"hello bytes"), save=False)
        specimen.save()

        def _suspicious_path(_self: FileSystemStorage, _name: str) -> NoReturn:
            raise SuspiciousFileOperation("escaped media root")

        monkeypatch.setattr(FileSystemStorage, "path", _suspicious_path)

        res = TestClient().query(
            "{ allMediaSpecimensWithPath { attachment { path } } }",
            assert_no_errors=False,
        )
        assert res.response.status_code == 200

    assert res.errors, res.data
    error = res.errors[0]
    assert "message" in error
    assert "escaped media root" in error["message"], res.errors


# ---------------------------------------------------------------------------
# Write side (Upload mutation-input mapping + real multipart transport)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("field", ["attachment", "image"], ids=["file", "image"])
def test_media_specimen_input_exposes_upload_over_http(field: str) -> None:
    """The generated ``MediaSpecimenInput`` maps file/image columns to NON_NULL ``Upload``.

    A file column is a scalar input under its own field name, never the
    ``<field>Id`` spelling a relation key takes.
    """
    upload = _introspect_type("Upload", "name kind")
    assert upload == {"name": "Upload", "kind": "SCALAR"}

    input_type = _introspect_type(
        "MediaSpecimenInput",
        "inputFields { name type { kind name ofType { kind name } } }",
    )
    by_name = {
        json_at(f, "name"): json_at(f, "type") for f in json_list(input_type, "inputFields")
    }
    assert "attachmentId" not in by_name, by_name
    # The columns are required (no null / blank / default), so the input field is
    # ``Upload!``. Assert the DIRECT wrapper is NON_NULL -> Upload: a nullable
    # ``Upload`` (kind SCALAR at the top) must NOT pass.
    assert by_name[field] == {
        "kind": "NON_NULL",
        "name": None,
        "ofType": {"kind": "SCALAR", "name": "Upload"},
    }


@pytest.mark.django_db
def test_multipart_create_uploads_real_files_over_http(tmp_path: Path) -> None:
    """A real GraphQL multipart request creates a ``MediaSpecimen`` with uploaded files.

    Exercises the full transport the resolver-level ``SimpleUploadedFile`` tests
    cannot: URL routing -> GraphQLView (``multipart_uploads_enabled=True``) ->
    multipart request parse -> schema execution -> JSON response. The caller is a
    seeded non-superuser with ``add_mediaspecimen`` so the default
    ``DjangoModelPermission`` gate checks the real codename.

    The spec-043 scenario-5 vehicle: the nested two-file input object rides
    ``TestClient``'s path-keyed ``files=`` contract (each key is the variable
    path a ``None`` placeholder marks), combined with ``operation_name=`` so
    ``operationName`` is proven to land INSIDE the multipart ``operations``
    field - the exact envelope the engine base's map builder cannot produce.
    """
    create_users(1)
    mutation = """
    mutation Create($data: MediaSpecimenInput!) {
      createMediaSpecimen(data: $data) {
        result {
          label
          attachment { name size url }
          image { name width height }
        }
        errors { field messages }
      }
    }
    """
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        user = User.objects.get(username="regular_1")
        user.user_permissions.add(
            Permission.objects.get(
                codename="add_mediaspecimen",
                content_type__app_label="scalars",
            ),
        )
        client = TestClient()

        with client.login(user):
            res = client.query(
                mutation,
                variables={"data": {"label": "uploaded", "attachment": None, "image": None}},
                files={
                    "data.attachment": SimpleUploadedFile(
                        "up.txt",
                        b"multipart bytes",
                        content_type="text/plain",
                    ),
                    "data.image": SimpleUploadedFile(
                        "up.png",
                        _png_bytes(),
                        content_type="image/png",
                    ),
                },
                operation_name="Create",
            )
        assert res.response.status_code == 200
        assert res.data is not None
        payload = json_object(res.data, "createMediaSpecimen")
        assert payload["errors"] == []
        result = json_object(payload, "result")

        # The row landed in the database with both files attached.
        assert models.MediaSpecimen.objects.filter(label="uploaded").exists()

    assert result["label"] == "uploaded"
    assert json_str(result, "attachment", "name").endswith("up.txt")
    assert json_at(result, "attachment", "size") == len(b"multipart bytes")
    assert json_str(result, "attachment", "url").endswith("up.txt")
    assert json_str(result, "image", "name").endswith("up.png")
    assert json_at(result, "image", "width") == _IMAGE_WIDTH
    assert json_at(result, "image", "height") == _IMAGE_HEIGHT


@pytest.mark.django_db
def test_multipart_upload_variables_can_share_the_envelope_names(tmp_path: Path) -> None:
    """The public file paths can be named operations and map in the same multipart post."""
    create_users(1)
    user = User.objects.get(username="regular_1")
    user.user_permissions.add(
        Permission.objects.get(codename="add_mediaspecimen", content_type__app_label="scalars"),
    )
    client = TestClient()
    document = """
        mutation UploadParts($operations: Upload!, $map: Upload!) {
          createMediaSpecimen(data:{label:"reserved-paths", attachment:$operations, image:$map}) {
            result { attachment { name size } image { name width } }
            errors { field }
          }
        }
    """
    with override_settings(MEDIA_ROOT=str(tmp_path)), client.login(user):
        result = client.query(
            document,
            variables={"operations": None, "map": None},
            files={
                "operations": SimpleUploadedFile(
                    "attachment.txt",
                    b"text",
                    content_type="text/plain",
                ),
                "map": SimpleUploadedFile("image.png", _png_bytes(), content_type="image/png"),
            },
            operation_name="UploadParts",
        )
    assert result.response.status_code == 200
    payload = json_object(result.data, "createMediaSpecimen")
    node = json_object(payload, "result")
    assert payload["errors"] == []
    assert json_str(node, "attachment", "name").endswith("attachment.txt")
    assert json_at(node, "attachment", "size") == 4
    assert json_str(node, "image", "name").endswith("image.png")
    assert json_at(node, "image", "width") == _IMAGE_WIDTH
    assert models.MediaSpecimen.objects.filter(label="reserved-paths").exists()


@pytest.mark.django_db
def test_multipart_create_media_specimen_image_via_form_over_http(tmp_path: Path) -> None:
    """The spec-038 FORM path maps an ``ImageField`` to ``Upload`` over a live multipart request.

    The form-mutation twin of ``test_multipart_create_uploads_real_files_over_http`` (the
    spec-037 model path): ``createMediaSpecimenImageViaForm`` wraps ``MediaSpecimenImageForm``
    (a ``ModelForm`` over the ``image`` ``ImageField``), so the converter maps ``image`` ->
    ``Upload``, the resolver routes the upload into the bound form's ``files=``, and the bound
    ``ImageField`` validates it as a real image (Pillow). Asserts the stored image's
    width/height - the dimension proof the products ``FileField`` form test skips. The form
    opts out of write-auth (``permission_classes = []``), so no perm / login is needed.
    """
    mutation = """
    mutation Create($data: MediaSpecimenImageFormInput!) {
      createMediaSpecimenImageViaForm(data: $data) {
        result {
          label
          image { name width height }
        }
        errors { field messages }
      }
    }
    """
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        res = TestClient().query(
            mutation,
            variables={"data": {"label": "form-uploaded", "image": None}},
            files={
                "data.image": SimpleUploadedFile(
                    "form.png",
                    _png_bytes(),
                    content_type="image/png",
                ),
            },
            operation_name="Create",
        )
        assert res.response.status_code == 200
        assert res.data is not None
        payload = json_object(res.data, "createMediaSpecimenImageViaForm")
        assert payload["errors"] == []
        result = json_object(payload, "result")

        # The row landed via the FORM path with the image routed into ``files=``.
        assert models.MediaSpecimen.objects.filter(label="form-uploaded").exists()

    assert result["label"] == "form-uploaded"
    assert json_str(result, "image", "name").endswith("form.png")
    assert json_at(result, "image", "width") == _IMAGE_WIDTH
    assert json_at(result, "image", "height") == _IMAGE_HEIGHT


_UPDATE_MEDIA_SPECIMEN = """
mutation Update($id: ID!, $data: MediaSpecimenPartialInput!) {
  updateMediaSpecimen(id: $id, data: $data) {
    result { label attachment { name } }
    errors { field messages codes }
  }
}
"""


def _stored_specimen(label: str) -> models.MediaSpecimen:
    """Save a ``MediaSpecimen`` whose ``attachment`` holds ``b"original"`` under ``MEDIA_ROOT``."""
    specimen = models.MediaSpecimen(label=label)
    specimen.attachment.save("orig.txt", ContentFile(b"original"), save=False)
    specimen.image.save("orig.png", ContentFile(_png_bytes()), save=False)
    specimen.save()
    return specimen


def _update_specimen(
    specimen: models.MediaSpecimen,
    data: dict[str, object],
    files: dict[str, object] | None = None,
    *,
    lookup_id: str | None = None,
) -> JSONObject:
    """Post ``updateMediaSpecimen`` as a seeded user holding its change permission.

    ``MediaSpecimenType`` is not a Relay node, so the ``id:`` is the raw pk
    string (``str(specimen.pk)`` unless ``lookup_id`` overrides it).
    """
    user = User.objects.get(username="regular_1")
    user.user_permissions.add(
        Permission.objects.get(codename="change_mediaspecimen", content_type__app_label="scalars"),
    )
    client = TestClient()
    with client.login(user):
        res = client.query(
            _UPDATE_MEDIA_SPECIMEN,
            variables={"id": str(specimen.pk) if lookup_id is None else lookup_id, "data": data},
            files=files,
            operation_name="Update",
        )
    assert res.response.status_code == 200
    assert res.data is not None
    return json_object(res.data, "updateMediaSpecimen")


def test_media_specimen_partial_input_makes_the_required_file_an_optional_upload_over_http() -> (
    None
):
    """``MediaSpecimenPartialInput.attachment`` is a nullable ``Upload`` though the column is required.

    Every partial-input column is omittable, file columns included, so the
    required-on-create ``attachment`` publishes as bare ``Upload`` (no ``NON_NULL``
    wrapper) on the update input.
    """
    input_type = _introspect_type(
        "MediaSpecimenPartialInput",
        "inputFields { name type { kind name ofType { kind name } } }",
    )
    by_name = {
        json_at(f, "name"): json_at(f, "type") for f in json_list(input_type, "inputFields")
    }
    assert by_name["attachment"] == {"kind": "SCALAR", "name": "Upload", "ofType": None}


@pytest.mark.django_db
def test_update_omitting_the_file_keeps_the_stored_file_over_http(tmp_path: Path) -> None:
    """An update that leaves ``attachment`` out keeps the stored file byte-identical.

    ``UNSET`` is stripped in ``django_strawberry_framework/mutations/resolvers.py``
    before the update's ``setattr`` loop, so an omitted file column is never
    re-assigned.
    """
    create_users(1)
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        specimen = _stored_specimen("keep-file")
        original_name = specimen.attachment.name
        payload = _update_specimen(specimen, {"label": "renamed"})
        assert payload["errors"] == [], payload
        assert json_at(payload, "result", "label") == "renamed"
        specimen.refresh_from_db()
        assert specimen.attachment.name == original_name
        with specimen.attachment.open("rb") as handle:
            assert _read_all(handle) == b"original"


@pytest.mark.django_db
def test_update_with_a_new_upload_replaces_the_stored_file_over_http(tmp_path: Path) -> None:
    """A multipart update carrying a new ``attachment`` replaces the stored file."""
    create_users(1)
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        specimen = _stored_specimen("replace-file")
        payload = _update_specimen(
            specimen,
            {"attachment": None},
            files={
                "data.attachment": SimpleUploadedFile(
                    "replacement.txt",
                    b"replaced bytes",
                    content_type="text/plain",
                ),
            },
        )
        assert payload["errors"] == [], payload
        specimen.refresh_from_db()
        assert specimen.attachment.name is not None
        assert specimen.attachment.name.endswith("replacement.txt")
        with specimen.attachment.open("rb") as handle:
            assert _read_all(handle) == b"replaced bytes"


@pytest.mark.django_db
def test_update_explicit_null_on_the_required_file_is_a_field_error_over_http(
    tmp_path: Path,
) -> None:
    """An explicit ``attachment: null`` on the ``null=False`` column is a ``null`` field error.

    ``django_strawberry_framework/mutations/resolvers.py::_explicit_null_error``
    rejects a provided ``None`` on a ``null=False`` scalar column before any
    write; a file column is a scalar input, so omittable is not clearable. The
    stored file is untouched.
    """
    create_users(1)
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        specimen = _stored_specimen("null-file")
        payload = _update_specimen(specimen, {"attachment": None})
        assert payload["result"] is None, payload
        assert [
            (json_at(error, "field"), json_at(error, "codes"))
            for error in json_list(payload, "errors")
        ] == [
            ("attachment", ["null"]),
        ]
        specimen.refresh_from_db()
        with specimen.attachment.open("rb") as handle:
            assert _read_all(handle) == b"original"


@pytest.mark.django_db
@pytest.mark.parametrize(
    "raw_id",
    [
        "not-a-number",
        "99999999999999999999999",
        str(relay.GlobalID(type_name="scalars.mediaspecimen", node_id="1")),
    ],
    ids=["non-numeric", "past-the-column-range", "globalid-is-just-a-literal"],
)
def test_update_with_an_uncoercible_raw_pk_is_the_not_found_field_error_over_http(
    tmp_path: Path,
    raw_id: str,
) -> None:
    """An ``id:`` the ``MediaSpecimen`` pk field cannot coerce is the not-found ``FieldError``.

    ``MediaSpecimenType`` is not a Relay node, so
    ``django_strawberry_framework/mutations/resolvers.py::coerce_lookup_id`` coerces
    the raw pk through the model's pk field: a non-numeric or out-of-range literal
    identifies no row, never a top-level error or a backend ``OverflowError``. No
    GlobalID names a non-Relay type, so a GlobalID string is one more uncoercible
    literal here, not the Relay arm's invalid-id error. The stored row is untouched.
    """
    create_users(1)
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        specimen = _stored_specimen("bad-id")
        payload = _update_specimen(specimen, {"label": "renamed"}, lookup_id=raw_id)
        assert payload["result"] is None, payload
        assert [
            (json_at(error, "field"), json_at(error, "codes"))
            for error in json_list(payload, "errors")
        ] == [
            ("id", ["not_found"]),
        ]
        specimen.refresh_from_db()
        assert specimen.label == "bad-id"


@pytest.mark.django_db
def test_update_with_a_missing_raw_pk_is_the_not_found_field_error_over_http(
    tmp_path: Path,
) -> None:
    """A well-formed raw pk naming no row reaches the locate and returns the same not-found error.

    ``MediaSpecimenType`` declares no ``get_queryset``, so no row is hidden from
    this viewer; the missing-row verdict is the one the visibility-scoped locate
    also gives a hidden row.
    """
    create_users(1)
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        specimen = _stored_specimen("missing-id")
        payload = _update_specimen(
            specimen,
            {"label": "renamed"},
            lookup_id=str(saved_pk(specimen.pk) + 1000),
        )
        assert payload["result"] is None, payload
        assert [
            (json_at(error, "field"), json_at(error, "codes"))
            for error in json_list(payload, "errors")
        ] == [
            ("id", ["not_found"]),
        ]


_HOLDER: dict[str, DjangoSchema | None] = {"schema": None}


@wraps(DjangoGraphQLView.as_view())
def _holder_view(request: HttpRequest) -> HttpResponseBase:
    schema = _HOLDER["schema"]
    assert schema is not None
    return DjangoGraphQLView.as_view(schema=schema, multipart_uploads_enabled=True)(request)


urlpatterns = [path("graphql-media-form/", _holder_view)]


def _spare_image_form_schema() -> DjangoSchema:
    """A holder ``updateMedia`` ``ModelForm`` mutation over ``label`` and ``spare_image``."""

    class SpareImageForm(forms.ModelForm[models.MediaSpecimen]):
        class Meta:
            model = models.MediaSpecimen
            fields = ("label", "spare_image")

    class MediaNode(DjangoType):
        class Meta:
            model = models.MediaSpecimen
            fields = ("id", "label")

    class UpdateMedia(DjangoModelFormMutation):
        class Meta:
            form_class = SpareImageForm
            operation = "update"
            permission_classes = []

    @strawberry.type
    class Mutation:
        update_media = DjangoMutationField(UpdateMedia)

    del MediaNode
    finalize_django_types()
    return DjangoSchema(query=PingQuery, mutation=Mutation)


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
def test_form_update_explicit_null_on_a_required_image_is_its_required_error_over_http(
    tmp_path: Path,
) -> None:
    """``spareImage: null`` on the ``null=True, blank=False`` image is the ``required`` error.

    ``ImageField.clean(False, initial)`` validates a required field's ``False`` as ``None``
    and returns the stored image, so ``is_valid()`` passes; the form flavor answers it with
    the form field's ``required`` error
    (``django_strawberry_framework/forms/resolvers.py::_required_file_clears``), the create's
    answer to the same ``null``. A ``null=True`` column is no exception. Nothing is written.
    """
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        specimen = models.MediaSpecimen.objects.create(
            label="spare",
            attachment="scalar_media/files/stored.txt",
            image="scalar_media/images/stored.png",
            spare_image="scalar_media/images/spare.png",
        )
        _HOLDER["schema"] = _spare_image_form_schema()
        try:
            with override_settings(ROOT_URLCONF=__name__):
                payload = graphql_payload(
                    "mutation($id: ID!, $d: SpareImageFormPartialInput!){ updateMedia(id:$id, "
                    "data:$d){ result{ label } errors{ field messages codes } } }",
                    variables={
                        "id": str(specimen.pk),
                        "d": {"label": "renamed", "spareImage": None},
                    },
                    url="/graphql-media-form/",
                )
        finally:
            _HOLDER["schema"] = None

    assert payload == {
        "data": {
            "updateMedia": {
                "result": None,
                "errors": [
                    {
                        "field": "spareImage",
                        "messages": ["This field is required."],
                        "codes": ["required"],
                    },
                ],
            },
        },
    }
    specimen.refresh_from_db()
    assert (specimen.label, specimen.spare_image.name) == (
        "spare",
        "scalar_media/images/spare.png",
    )


class _UploadOnlyField(forms.Field):
    """A file field by its ``FileInput`` widget alone: it cleans an upload or nothing."""

    widget = forms.FileInput

    @override
    def clean(self, value: object) -> object:
        if value is not None and not isinstance(value, UploadedFile):
            raise forms.ValidationError("Expected an uploaded file.", code="upload_only")
        return value


def _attachment_form_schema(
    field: forms.Field,
    changed: list[str],
    *,
    cleaned: str | None = None,
) -> DjangoSchema:
    """A holder ``updateMedia`` ``ModelForm`` mutation over ``label`` and ``attachment``.

    Its ``clean()`` records the form's ``changed_data`` in ``changed``; with ``cleaned``, its
    ``clean_attachment`` returns that value (``""`` is Django's clear of a stored file).
    """

    class AttachmentForm(forms.ModelForm[models.MediaSpecimen]):
        attachment = field

        class Meta:
            model = models.MediaSpecimen
            fields = ("label", "attachment")

        if cleaned is not None:

            def clean_attachment(self) -> object:
                return cleaned

        @override
        def clean(self) -> dict[str, object] | None:
            changed.extend(self.changed_data)
            return super().clean()

    class MediaNode(DjangoType):
        class Meta:
            model = models.MediaSpecimen
            fields = ("id", "label")

    class UpdateMedia(DjangoModelFormMutation):
        class Meta:
            form_class = AttachmentForm
            operation = "update"
            permission_classes = []

    @strawberry.type
    class Mutation:
        update_media = DjangoMutationField(UpdateMedia)

    del MediaNode
    finalize_django_types()
    return DjangoSchema(query=PingQuery, mutation=Mutation)


def _label_only_update(
    tmp_path: Path,
    field: forms.Field,
    changed: list[str],
    *,
    cleaned: str | None = None,
    sent: dict[str, object] | None = None,
) -> tuple[object, tuple[str, str | None]]:
    """Post an update renaming a stored specimen; the payload and the row's label and file.

    ``sent`` adds input fields beside the label (an explicit ``attachment: null``).
    """
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        specimen = models.MediaSpecimen.objects.create(
            label="stored",
            attachment="scalar_media/files/stored.txt",
            image="scalar_media/images/stored.png",
        )
        _HOLDER["schema"] = _attachment_form_schema(field, changed, cleaned=cleaned)
        try:
            with override_settings(ROOT_URLCONF=__name__):
                payload = graphql_payload(
                    "mutation($id: ID!, $d: AttachmentFormPartialInput!){ updateMedia(id:$id, "
                    "data:$d){ result{ label } errors{ field messages codes } } }",
                    variables={"id": str(specimen.pk), "d": {"label": "renamed", **(sent or {})}},
                    url="/graphql-media-form/",
                )
        finally:
            _HOLDER["schema"] = None
    specimen.refresh_from_db()
    return payload, (specimen.label, specimen.attachment.name)


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize(
    ("attachment", "changed"),
    [
        pytest.param(forms.FileField(required=False), ["label"], id="stock-file-field"),
        pytest.param(
            _UploadOnlyField(required=False),
            ["label", "attachment"],
            id="file-input-widget",
        ),
        pytest.param(
            forms.CharField(required=False, widget=forms.FileInput),
            ["label", "attachment"],
            id="charfield-file-input",
        ),
    ],
)
def test_form_update_omitting_an_upload_keeps_the_stored_file_over_http(
    tmp_path: Path,
    attachment: forms.Field,
    changed: list[str],
) -> None:
    """A label-only update keeps the stored file, whatever makes the form field a file field.

    The schema reads a field rendered with a ``forms.FileInput`` as an upload as it reads a
    ``forms.FileField`` (spec-038 Decision 7), and a file field is never disabled (spec-038
    Decision 8): its ``clean()`` gets the omitted upload's ``None``, as in Django, never the
    stored ``FieldFile``, and an empty cleaned value (a ``CharField``'s ``""``) never replaces
    the stored file. The field stays enabled, so ``changed_data`` in ``clean()`` answers for
    it as Django does for a form posted without an upload: ``FileField.has_changed`` leaves
    it out, and a field of the consumer's own answers through its own ``has_changed()``. The
    stock ``FileField`` row is the control.
    """
    recorded: list[str] = []
    payload, row = _label_only_update(tmp_path, attachment, recorded)
    assert payload == {"data": {"updateMedia": {"result": {"label": "renamed"}, "errors": []}}}
    assert recorded == changed
    assert row == ("renamed", "scalar_media/files/stored.txt")


_SAVED: dict[str, object] = {"result": {"label": "renamed"}, "errors": []}


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize(
    (
        "attachment",
        "cleaned",
        "model_set",
        "expected",
        "row",
    ),
    [
        pytest.param(
            forms.FileField(required=False),
            "",
            None,
            _SAVED,
            ("renamed", ""),
            id="stock-file-field-clean-clears",
        ),
        pytest.param(
            forms.Field(widget=forms.FileInput),
            None,
            None,
            {
                "result": None,
                "errors": [
                    {
                        "field": "attachment",
                        "messages": ["This field is required."],
                        "codes": ["required"],
                    },
                ],
            },
            ("stored", "scalar_media/files/stored.txt"),
            id="required-file-input-widget",
        ),
        pytest.param(
            forms.CharField(required=False, widget=forms.FileInput),
            None,
            "scalar_media/files/model.txt",
            _SAVED,
            ("renamed", "scalar_media/files/model.txt"),
            id="file-input-widget-model-clean-sets",
        ),
        pytest.param(
            forms.CharField(required=False, widget=forms.FileInput),
            "scalar_media/files/cleaned.txt",
            None,
            _SAVED,
            ("renamed", "scalar_media/files/cleaned.txt"),
            id="file-input-widget-clean-field-sets",
        ),
    ],
)
def test_form_update_omitting_an_upload_answers_with_the_fields_own_cleaning_over_http(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    attachment: forms.Field,
    cleaned: str | None,
    model_set: str | None,
    expected: dict[str, object],
    row: tuple[str, str | None],
) -> None:
    """An omitted upload is cleaned as Django cleans a form posted without one.

    A ``FileField`` cleans it to the stored file, so a ``clean_attachment`` returning ``""``
    is the consumer's clear and is written. A field that is a file field only by its
    ``FileInput`` widget cleans ``None``, so a required one refuses the update with its own
    ``required`` error and the row is unchanged; for an optional one, a non-empty value its
    ``clean_attachment`` returns, or a value a model ``clean()`` sets on the column, is
    written.
    """
    if model_set is not None:

        def clean(specimen: models.MediaSpecimen) -> None:
            specimen.attachment = model_set

        monkeypatch.setattr(models.MediaSpecimen, "clean", clean)
    payload, stored = _label_only_update(tmp_path, attachment, [], cleaned=cleaned)
    assert payload == {"data": {"updateMedia": expected}}
    assert stored == row


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize(
    (
        "attachment",
        "cleaned",
        "validators",
        "row",
    ),
    [
        pytest.param(
            forms.CharField(required=False, widget=forms.FileInput),
            None,
            [],
            "",
            id="charfield-file-input",
        ),
        pytest.param(
            forms.CharField(required=False, widget=forms.ClearableFileInput),
            None,
            [],
            "",
            id="charfield-clearable-file-input",
        ),
        pytest.param(
            forms.CharField(required=False, widget=forms.FileInput),
            None,
            [FileExtensionValidator(["txt"])],
            "",
            id="charfield-file-input-validated-column",
        ),
        pytest.param(
            forms.CharField(required=False, widget=forms.FileInput),
            "scalar_media/files/cleaned.txt",
            [],
            "scalar_media/files/cleaned.txt",
            id="charfield-clean-field-sets",
        ),
    ],
)
def test_form_update_clearing_an_upload_stores_the_empty_name_over_http(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    attachment: forms.Field,
    cleaned: str | None,
    validators: list[FileExtensionValidator],
    row: str,
) -> None:
    """An update's explicit ``attachment: null`` clears the file through a widget-only field.

    Django's clear sentinel ``False`` is ``FileField``'s alone: an optional ``CharField``
    rendered with a file widget would clean it to the text ``"False"``, which the model
    ``FileField`` stores as the file's name and the column's validators read (a
    ``FileExtensionValidator`` refusing it). Such a field is bound ``""``, cleaned to its
    empty value, left out of model validation and stored as the empty name. A
    ``clean_attachment`` value is the consumer's and is written.
    """
    if validators:
        column = models.MediaSpecimen._meta.get_field("attachment")
        monkeypatch.setattr(column, "validators", validators)
    payload, stored = _label_only_update(
        tmp_path,
        attachment,
        [],
        cleaned=cleaned,
        sent={"attachment": None},
    )
    assert payload == {"data": {"updateMedia": _SAVED}}
    assert stored == ("renamed", row)


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
def test_form_update_clearing_an_upload_beside_a_temporary_upload_over_http(
    tmp_path: Path,
) -> None:
    """A clear through a widget-only field beside an upload spooled to a temporary file.

    The multipart upload of ``image`` (``FILE_UPLOAD_MAX_MEMORY_SIZE = 0``) arrives as a
    ``TemporaryUploadedFile``, which cannot be deep-copied; a ``get_form_kwargs`` binding the
    package's files as a ``QueryDict`` keeps it beside the explicit
    ``optionalAttachment: null``. The image is written and the optional attachment's
    ``CharField`` with a ``FileInput`` stores the empty name.
    """

    class ClearingForm(forms.ModelForm[models.MediaSpecimen]):
        optional_attachment = forms.CharField(required=False, widget=forms.FileInput)

        class Meta:
            model = models.MediaSpecimen
            fields = ("label", "image", "optional_attachment")

    class MediaNode(DjangoType):
        class Meta:
            model = models.MediaSpecimen
            fields = ("id", "label")

    class UpdateMedia(DjangoModelFormMutation):
        class Meta:
            form_class = ClearingForm
            operation = "update"
            permission_classes = []

        @override
        def get_form_kwargs(
            self,
            info: strawberry.Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: Model | None = None,
        ) -> dict[str, object]:
            kwargs = super().get_form_kwargs(info, data=data, files=files, instance=instance)
            bound = QueryDict(mutable=True)
            for key, value in files.items():
                # A ``QueryDict`` types its values as text; these are the package's uploads.
                call_forwarded(bound.setlist, (key, [value]), {})
            kwargs["files"] = bound
            return kwargs

    @strawberry.type
    class Mutation:
        update_media = DjangoMutationField(UpdateMedia)

    del MediaNode
    finalize_django_types()
    with override_settings(MEDIA_ROOT=str(tmp_path), FILE_UPLOAD_MAX_MEMORY_SIZE=0):
        specimen = models.MediaSpecimen.objects.create(
            label="stored",
            attachment="scalar_media/files/stored.txt",
            image="scalar_media/images/stored.png",
            optional_attachment="scalar_media/files/optional.txt",
        )
        _HOLDER["schema"] = DjangoSchema(query=PingQuery, mutation=Mutation)
        try:
            with override_settings(ROOT_URLCONF=__name__):
                res = TestClient().query(
                    "mutation($id: ID!, $d: ClearingFormPartialInput!){ updateMedia(id:$id, "
                    "data:$d){ result{ label } errors{ field messages codes } } }",
                    variables={
                        "id": str(specimen.pk),
                        "d": {"label": "renamed", "image": None, "optionalAttachment": None},
                    },
                    files={
                        "d.image": SimpleUploadedFile(
                            "up.png",
                            _png_bytes(),
                            content_type="image/png",
                        ),
                    },
                    url="/graphql-media-form/",
                )
        finally:
            _HOLDER["schema"] = None
    assert res.response.status_code == 200
    assert res.data == {"updateMedia": _SAVED}
    specimen.refresh_from_db()
    assert specimen.label == "renamed"
    assert str(specimen.image.name).endswith("up.png")
    assert specimen.optional_attachment.name == ""


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
def test_prefixed_form_update_keeps_a_temporary_upload_in_a_bound_querydict_over_http(
    tmp_path: Path,
) -> None:
    """A prefixed form re-keys a ``QueryDict`` of temporary uploads under its prefix.

    The form declares ``prefix = "m"``, so the package re-keys the bound files under
    ``m-`` (spec-038 Decision 8: a ``MultiValueDict``, a ``QueryDict`` included, as a
    copy of its own type). The multipart upload of ``image``
    (``FILE_UPLOAD_MAX_MEMORY_SIZE = 0``) arrives as a ``TemporaryUploadedFile``,
    which ``QueryDict.copy()`` refuses to deep-copy; the re-key copies shallowly, so
    the upload is written under the prefixed form and the label rename lands beside it.
    """

    class PrefixedMediaForm(forms.ModelForm[models.MediaSpecimen]):
        prefix = "m"

        class Meta:
            model = models.MediaSpecimen
            fields = ("label", "image")

    class MediaNode(DjangoType):
        class Meta:
            model = models.MediaSpecimen
            fields = ("id", "label")

    class UpdateMedia(DjangoModelFormMutation):
        class Meta:
            form_class = PrefixedMediaForm
            operation = "update"
            permission_classes = []

        @override
        def get_form_kwargs(
            self,
            info: strawberry.Info[object, object],
            *,
            data: dict[str, object],
            files: dict[str, object],
            instance: Model | None = None,
        ) -> dict[str, object]:
            kwargs = super().get_form_kwargs(info, data=data, files=files, instance=instance)
            bound = QueryDict(mutable=True)
            for key, value in files.items():
                # A ``QueryDict`` types its values as text; these are the package's uploads.
                call_forwarded(bound.setlist, (key, [value]), {})
            kwargs["files"] = bound
            return kwargs

    @strawberry.type
    class Mutation:
        update_media = DjangoMutationField(UpdateMedia)

    del MediaNode
    finalize_django_types()
    with override_settings(MEDIA_ROOT=str(tmp_path), FILE_UPLOAD_MAX_MEMORY_SIZE=0):
        specimen = models.MediaSpecimen.objects.create(
            label="stored",
            attachment="scalar_media/files/stored.txt",
            image="scalar_media/images/stored.png",
            optional_attachment="scalar_media/files/optional.txt",
        )
        _HOLDER["schema"] = DjangoSchema(query=PingQuery, mutation=Mutation)
        try:
            with override_settings(ROOT_URLCONF=__name__):
                res = TestClient().query(
                    "mutation($id: ID!, $d: PrefixedMediaFormPartialInput!){ updateMedia(id:$id, "
                    "data:$d){ result{ label } errors{ field messages codes } } }",
                    variables={"id": str(specimen.pk), "d": {"label": "renamed", "image": None}},
                    files={
                        "d.image": SimpleUploadedFile(
                            "up.png",
                            _png_bytes(),
                            content_type="image/png",
                        ),
                    },
                    url="/graphql-media-form/",
                )
        finally:
            _HOLDER["schema"] = None
    assert res.response.status_code == 200
    assert res.data == {"updateMedia": _SAVED}
    specimen.refresh_from_db()
    assert specimen.label == "renamed"
    assert str(specimen.image.name).endswith("up.png")


#: The stored file names the updates over all four file columns start from.
_STORED_FILES = {
    "attachment": "scalar_media/files/stored.txt",
    "image": "scalar_media/images/stored.png",
    "optional_attachment": "scalar_media/files/optional.txt",
    "spare_image": "scalar_media/images/spare.png",
}


def _four_files_update(
    sent: dict[str, object],
    declared: dict[str, forms.Field],
    **settings: object,
) -> tuple[JSONObject, list[dict[str, object]]]:
    """Update a specimen holding ``_STORED_FILES`` under ``settings``; the payload and the rows.

    The holder ``ModelForm`` writes ``label`` and all four file columns, declaring
    ``declared``; the update renames the row and sends ``sent``.
    """
    meta = {"model": models.MediaSpecimen, "fields": ("label", *_STORED_FILES)}
    media_form = type(
        "MediaForm",
        (forms.ModelForm,),
        {"Meta": type("Meta", (), meta), **declared},
    )

    class MediaNode(DjangoType):
        class Meta:
            model = models.MediaSpecimen
            fields = ("id", "label")

    class UpdateMedia(DjangoModelFormMutation):
        class Meta:
            form_class = media_form
            operation = "update"
            permission_classes = []

    @strawberry.type
    class Mutation:
        update_media = DjangoMutationField(UpdateMedia)

    del MediaNode
    finalize_django_types()
    specimen = models.MediaSpecimen.objects.create(label="stored", **_STORED_FILES)
    _HOLDER["schema"] = DjangoSchema(query=PingQuery, mutation=Mutation)
    try:
        with override_settings(ROOT_URLCONF=__name__, **settings):
            payload = graphql_payload(
                "mutation($id: ID!, $d: MediaFormPartialInput!){ updateMedia(id:$id, "
                "data:$d){ result{ label } errors{ field messages codes } } }",
                variables={"id": str(specimen.pk), "d": {"label": "renamed", **sent}},
                url="/graphql-media-form/",
            )
    finally:
        _HOLDER["schema"] = None
    return payload, list(models.MediaSpecimen.objects.values("label", *_STORED_FILES))


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
def test_form_update_explicit_null_on_an_optional_file_clears_it_alone_over_http(
    tmp_path: Path,
) -> None:
    """``optionalAttachment: null`` stores the empty name and leaves the other files stored.

    The form flavor binds the ``null`` as Django's clear sentinel ``False``
    (``django_strawberry_framework/forms/resolvers.py::_file_clears``), which the
    ``blank=True`` column's own ``FileField`` cleans to a clear.
    """
    payload, rows = _four_files_update(
        {"optionalAttachment": None},
        {},
        MEDIA_ROOT=str(tmp_path),
    )
    assert payload == {"data": {"updateMedia": _SAVED}}
    assert rows == [{"label": "renamed", **_STORED_FILES, "optional_attachment": ""}]


class _RecordingStorage(FileSystemStorage):
    """A consumer ``FileSystemStorage`` recording its ``size()`` reads and its opens.

    It keeps each file it opens: Django's ``ImageField.to_python`` reads a stored image
    through the instance's ``FieldFile`` and leaves it open, so the test closes them.
    """

    reads: ClassVar[list[str]] = []
    opened: ClassVar[list[File[bytes]]] = []

    @override
    def size(self, name: str) -> int:
        self.reads.append(f"size {name}")
        return super().size(name)

    @override
    def open(self, name: str, mode: str = "rb") -> File[bytes]:
        self.reads.append(f"open {name}")
        opened = super().open(name, mode)
        self.opened.append(opened)
        return opened


@pytest.mark.django_db
@pytest.mark.usefixtures("private_registry")
@pytest.mark.parametrize(
    (
        "column",
        "form_field",
        "input_name",
        "content",
        "reads",
    ),
    [
        pytest.param(
            "optional_attachment",
            forms.FileField(disabled=True, required=False),
            "optionalAttachment",
            lambda: b"stored",
            ["size scalar_media/files/optional.txt"],
            id="file",
        ),
        pytest.param(
            "spare_image",
            forms.ImageField(disabled=True, required=False),
            "spareImage",
            _png_bytes,
            ["size scalar_media/images/spare.png", "open scalar_media/images/spare.png"],
            id="image",
        ),
    ],
)
def test_form_update_sending_null_for_a_disabled_file_keeps_it_over_http(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    column: str,
    form_field: forms.Field,
    input_name: str,
    content: Callable[[], bytes],
    reads: list[str],
) -> None:
    """A ``disabled`` file field ignores the ``null`` sent and reads its stored file once.

    Django cleans the disabled field's initial, the stored ``FieldFile``: ``FileField``
    reads its ``size()`` and an ``ImageField`` opens it for Pillow too, so the file exists
    under the storage's location. The update cleans it no second time, so the storage
    records each read once.
    """
    stored = tmp_path / _STORED_FILES[column]
    stored.parent.mkdir(parents=True)
    _ = stored.write_bytes(content())
    monkeypatch.setattr(_RecordingStorage, "reads", [])
    monkeypatch.setattr(_RecordingStorage, "opened", [])
    storages = {
        "default": {
            "BACKEND": f"{__name__}.{_RecordingStorage.__qualname__}",
            "OPTIONS": {"location": str(tmp_path)},
        },
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }
    try:
        payload, rows = _four_files_update(
            {input_name: None},
            {column: form_field},
            STORAGES=storages,
        )
    finally:
        for opened in _RecordingStorage.opened:
            opened.close()
    assert payload == {"data": {"updateMedia": _SAVED}}
    assert rows == [{"label": "renamed", **_STORED_FILES}]
    assert _RecordingStorage.reads == reads
