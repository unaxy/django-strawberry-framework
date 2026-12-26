"""Test-local models whose relations join on links other than a pk ``ForeignKey``.

The fixture isolates scalar-carried two-column links, reverse ``to_field``
relations, and M2M through tables keyed on non-pk unique columns. Fakeshop's
``ShelfLabel.shelf`` also uses ``ForeignObject`` but carries one join column
through a relation and its target type applies visibility, so it exercises a
different accepted-order boundary. These models enter native HTTP holder
schemas as well as private projection and registry tests. One parent is keyed
three ways, the two-column child link is both required and nullable, and the
M2M through table joins both sides on non-pk unique columns. A multi-table child
of two parents reaches its second parent's key only through a parent link that
is not its own key, and a reverse FK and a reverse M2M onto that parent read it;
``second_parent_tables`` creates and seeds those tables. A child of such a child, and a child
of a model with a key of its own beside its parent link, have links behind their first parent
link that are no keys; ``grandchild_tables`` creates their tables. A multi-table family whose members
also hold one-to-ones onto their own parent model, a grandparent and a sibling has the
columns two relatives share in one table, read for two rows; ``second_link_tables`` creates
those tables.
``app_label = "products"`` names an installed app so Django wires the reverse
relations into ``_meta.get_fields()``;
``managed = False`` keeps ``migrate`` from touching their tables, which
``link_fixture_tables`` creates, seeds and drops on demand. Both these models
and the ``Rp*`` models of ``tests/_relation_fixtures.py`` enter explicit native
HTTP holders while staying outside the shipped project schema.
"""

from __future__ import annotations

import contextlib
from collections.abc import Generator
from typing import TYPE_CHECKING, TypeAlias, TypeVar

from django.db import models
from django.db.backends.base.base import BaseDatabaseWrapper

from tests._idioms import saved_pk

if TYPE_CHECKING:
    _M = TypeVar("_M", bound=models.Model)

    # Each field's descriptor types as django-stubs declares them (set type, get type), spelled
    # out because the checker runs without the django-stubs mypy plugin that would infer them;
    # ``null=True`` adds ``None`` to both.
    _Auto: TypeAlias = models.AutoField[int | str, int]
    _FK: TypeAlias = models.ForeignKey[_M, _M]
    _Int: TypeAlias = models.IntegerField[float | int | str, int]
    _NullInt: TypeAlias = models.IntegerField[float | int | str | None, int | None]
    _NullText: TypeAlias = models.TextField[str | None, str | None]
    _Text: TypeAlias = models.TextField[str, str]


class LnkParent(models.Model):
    """A parent keyed three ways: pk, the ``(tenant, code)`` pair, and ``slug``."""

    tenant: _Int = models.IntegerField()
    code: _Text = models.TextField()
    slug: _Text = models.TextField(unique=True)
    label: _Text = models.TextField()
    tags: models.ManyToManyField[LnkTag, LnkTagging] = models.ManyToManyField(
        "LnkTag",
        through="LnkTagging",
        through_fields=("parent", "tag"),
        related_name="parents",
    )

    class Meta:
        app_label = "products"
        managed = False
        ordering = ["id"]
        unique_together = (("tenant", "code"),)


class LnkTag(models.Model):
    """An M2M target keyed by its non-pk unique ``code``."""

    code: _Text = models.TextField(unique=True)
    name: _Text = models.TextField()

    class Meta:
        app_label = "products"
        managed = False
        ordering = ["id"]


class LnkTagging(models.Model):
    """The ``LnkParent.tags`` through table: both foreign keys target non-pk columns.

    ``parent`` stores the parent's ``slug`` and ``tag`` the tag's ``code``, so an
    M2M hop in either direction matches through rows by a source-row column the
    primary key does not carry.
    """

    parent: _FK[LnkParent] = models.ForeignKey(
        LnkParent,
        on_delete=models.CASCADE,
        to_field="slug",
    )
    tag: _FK[LnkTag] = models.ForeignKey(
        LnkTag,
        on_delete=models.CASCADE,
        to_field="code",
    )

    class Meta:
        app_label = "products"
        managed = False
        ordering = ["id"]


class LnkPairChild(models.Model):
    """A child joined on two carrier columns (``p_tenant``, ``p_code``)."""

    p_tenant: _Int = models.IntegerField()
    p_code: _Text = models.TextField()
    name: _Text = models.TextField()
    parent: models.ForeignObject[LnkParent, LnkParent] = models.ForeignObject(
        LnkParent,
        on_delete=models.CASCADE,
        from_fields=["p_tenant", "p_code"],
        to_fields=["tenant", "code"],
        related_name="pair_children",
    )

    class Meta:
        app_label = "products"
        managed = False
        ordering = ["id"]


class LnkOptionalPairChild(models.Model):
    """A child whose two-column link may be absent: ``null=True`` over nullable carriers.

    ``related_name="+"`` keeps the link off ``LnkParent``'s field set, so the
    parent's declared and generated surfaces are those of the other children.
    """

    p_tenant: _NullInt = models.IntegerField(null=True)
    p_code: _NullText = models.TextField(null=True)  # noqa: DJ001 - NULL is the fixture input
    name: _Text = models.TextField()
    parent: models.ForeignObject[LnkParent | None, LnkParent | None] = models.ForeignObject(
        LnkParent,
        on_delete=models.CASCADE,
        from_fields=["p_tenant", "p_code"],
        to_fields=["tenant", "code"],
        null=True,
        related_name="+",
    )

    class Meta:
        app_label = "products"
        managed = False
        ordering = ["id"]


class LnkColumnChild(models.Model):
    """A child joined through a one-column ``ForeignObject`` on the parent pk."""

    p_id: _Int = models.IntegerField()
    name: _Text = models.TextField()
    parent: models.ForeignObject[LnkParent, LnkParent] = models.ForeignObject(
        LnkParent,
        on_delete=models.CASCADE,
        from_fields=["p_id"],
        to_fields=["id"],
        related_name="column_children",
    )

    class Meta:
        app_label = "products"
        managed = False
        ordering = ["id"]


class LnkSlugChild(models.Model):
    """A child whose ``ForeignKey`` targets the parent's non-pk ``slug``."""

    name: _Text = models.TextField()
    parent: _FK[LnkParent] = models.ForeignKey(
        LnkParent,
        on_delete=models.CASCADE,
        to_field="slug",
        related_name="slug_children",
    )

    class Meta:
        app_label = "products"
        managed = False
        ordering = ["id"]


class LnkSlugObjectChild(models.Model):
    """A child joined through a one-column ``ForeignObject`` on the parent's non-pk ``slug``."""

    p_slug: _Text = models.TextField()
    name: _Text = models.TextField()
    parent: models.ForeignObject[LnkParent, LnkParent] = models.ForeignObject(
        LnkParent,
        on_delete=models.CASCADE,
        from_fields=["p_slug"],
        to_fields=["slug"],
        related_name="slug_object_children",
    )

    class Meta:
        app_label = "products"
        managed = False
        ordering = ["id"]


class _LnkUnmanaged(models.Model):
    """The ``Meta`` the second-parent models inherit: an unmanaged ``products`` table each.

    Inherited rather than declared per class: a multi-table child that declared its own
    ``Meta`` would override its parents' ``Meta`` in a way the type checker refuses.
    """

    class Meta:
        abstract = True
        app_label = "products"
        managed = False
        ordering = ["pk"]


class LnkLeft(_LnkUnmanaged):
    """The first parent of ``LnkBoth``, whose key is the child's own key."""

    name: _Text = models.TextField()


class LnkRight(_LnkUnmanaged):
    """The second parent of ``LnkBoth``, keyed by ``right_key``.

    The child reaches this table through a parent link that is not its own key, so a child
    row does not load ``right_key`` as its key. The explicit name keeps the two parents'
    keys from clashing on the child.
    """

    right_key: _Auto = models.AutoField(primary_key=True)


class LnkBoth(LnkLeft, LnkRight):
    """A multi-table child of two parents; ``lnkleft_ptr`` is its key."""


class LnkOwnKey(LnkLeft):
    """A multi-table child of one parent with a key of its own, ``code``, beside its link."""

    code: _Auto = models.AutoField(primary_key=True)
    left: models.OneToOneField[LnkLeft, LnkLeft] = models.OneToOneField(
        LnkLeft,
        on_delete=models.CASCADE,
        parent_link=True,
        related_name="+",
    )


class LnkRightNote(_LnkUnmanaged):
    """A reverse ``ForeignKey`` onto the second parent (``LnkRight.notes``)."""

    right: _FK[LnkRight] = models.ForeignKey(
        LnkRight,
        on_delete=models.CASCADE,
        related_name="notes",
    )
    name: _Text = models.TextField()


class LnkRightTag(_LnkUnmanaged):
    """A reverse many-to-many onto the second parent (``LnkRight.tags``)."""

    rights: models.ManyToManyField[LnkRight, models.Model] = models.ManyToManyField(
        LnkRight,
        related_name="tags",
    )
    name: _Text = models.TextField()


class LnkGrand(LnkBoth):
    """A child of the two-parent child; its key is ``LnkLeft``'s, through ``lnkboth_ptr``.

    ``lnkboth_ptr`` is the first link towards ``LnkRight`` as well, and says nothing about
    ``right_key``: ``lnkright_ptr``, the link behind it, is no key.
    """


class LnkOwnKeyChild(LnkOwnKey):
    """A child of the model with a key of its own, so ``LnkLeft``'s ``id`` is not its key."""


class LnkLeftNote(_LnkUnmanaged):
    """A reverse ``ForeignKey`` onto the first parent (``LnkLeft.left_notes``)."""

    left: _FK[LnkLeft] = models.ForeignKey(
        LnkLeft,
        on_delete=models.CASCADE,
        related_name="left_notes",
    )
    name: _Text = models.TextField()


class LnkRightBadge(_LnkUnmanaged):
    """A reverse one-to-one onto the second parent, from a model unrelated to the family."""

    right: models.OneToOneField[LnkRight, LnkRight] = models.OneToOneField(
        LnkRight,
        on_delete=models.CASCADE,
        related_name="badge",
    )
    name: _Text = models.TextField()


class LnkLeftKin(LnkLeft):
    """A reverse one-to-one onto the second parent, from a child of the first (``LnkRight.kin``)."""

    right: models.OneToOneField[LnkRight, LnkRight] = models.OneToOneField(
        LnkRight,
        on_delete=models.CASCADE,
        related_name="kin",
    )


class LnkSite(_LnkUnmanaged):
    """The root of a multi-table family whose members also link to one another."""

    name: _Text = models.TextField()


class LnkHall(LnkSite):
    """A child with a second one-to-one onto its own parent model, beside its parent link."""

    note: _Text = models.TextField()
    twin: models.OneToOneField[LnkSite, LnkSite] = models.OneToOneField(
        LnkSite,
        on_delete=models.CASCADE,
        related_name="twin_hall",
    )


class LnkAnnex(LnkHall):
    """A grandchild with a one-to-one onto its grandparent model."""

    far: models.OneToOneField[LnkSite, LnkSite] = models.OneToOneField(
        LnkSite,
        on_delete=models.CASCADE,
        related_name="far_annex",
    )


class LnkKiosk(LnkSite):
    """A child with a one-to-one onto its sibling ``LnkHall``."""

    stock: _Text = models.TextField()
    hall: models.OneToOneField[LnkHall, LnkHall] = models.OneToOneField(
        LnkHall,
        on_delete=models.CASCADE,
        related_name="kiosk",
    )


class _LnkSiteLink(_LnkUnmanaged):
    """An abstract base declaring the parent link of a child it is mixed into."""

    site: models.OneToOneField[LnkSite, LnkSite] = models.OneToOneField(
        LnkSite,
        on_delete=models.CASCADE,
        parent_link=True,
        related_name="booth",
    )

    class Meta(_LnkUnmanaged.Meta):
        abstract = True


class LnkBooth(_LnkSiteLink, LnkSite):
    """A child whose parent link comes from an abstract base beside its parent model."""


_MODELS = (
    LnkParent,
    LnkTag,
    LnkTagging,
    LnkPairChild,
    LnkOptionalPairChild,
    LnkColumnChild,
    LnkSlugChild,
    LnkSlugObjectChild,
)


@contextlib.contextmanager
def link_fixture_tables(connection: BaseDatabaseWrapper) -> Generator[None, None, None]:
    """Create the ``Lnk*`` tables and seed three parents; drop the tables on exit.

    Two parents share ``code="A"`` under different tenants, so a link that
    joined on ``code`` alone would mix their children; the third has none.
    Children per parent: ``("a1", "a2", "a3")``, ``("b1",)``, ``()``, once per
    child model. Tags per parent: ``("t1", "t2", "t3")``, ``("t1",)``, ``()``, so
    ``t1`` belongs to the first two parents and ``t2`` / ``t3`` to the first.
    ``LnkOptionalPairChild`` rows, in order: ``o1`` linked to the first parent,
    ``o2`` with both carriers ``NULL``, ``o3`` with only ``p_code`` ``NULL``, and
    ``o4`` whose carriers match no parent.
    Callers run under ``@pytest.mark.django_db(transaction=True)`` (the SQLite
    schema editor refuses the plain ``django_db`` atomic wrapper).
    """
    created: list[type[models.Model]] = []
    try:
        with connection.schema_editor() as editor:
            for model in _MODELS:
                editor.create_model(model)
                created.append(model)
        parents = (
            LnkParent.objects.create(tenant=1, code="A", slug="s-a", label="pa"),
            LnkParent.objects.create(tenant=2, code="A", slug="s-b", label="pb"),
            LnkParent.objects.create(tenant=1, code="B", slug="s-c", label="pc"),
        )
        for parent, names in zip(parents, (("a1", "a2", "a3"), ("b1",), ()), strict=True):
            for name in names:
                LnkPairChild.objects.create(p_tenant=parent.tenant, p_code=parent.code, name=name)
                LnkColumnChild.objects.create(p_id=saved_pk(parent), name=name)
                LnkSlugChild.objects.create(parent=parent, name=name)
                LnkSlugObjectChild.objects.create(p_slug=parent.slug, name=name)
        tags = {
            name: LnkTag.objects.create(code=f"c-{name}", name=name) for name in ("t1", "t2", "t3")
        }
        for parent, names in zip(parents, (("t1", "t2", "t3"), ("t1",), ()), strict=True):
            for name in names:
                LnkTagging.objects.create(parent=parent, tag=tags[name])
        for name, tenant, code in (("o1", 1, "A"), ("o2", None, None), ("o3", 1, None)):
            LnkOptionalPairChild.objects.create(p_tenant=tenant, p_code=code, name=name)
        LnkOptionalPairChild.objects.create(p_tenant=9, p_code="Z", name="o4")
        yield
    finally:
        with connection.schema_editor() as editor:
            for model in reversed(created):
                editor.delete_model(model)


@contextlib.contextmanager
def second_parent_tables(connection: BaseDatabaseWrapper) -> Generator[None, None, None]:
    """Create the second-parent tables and seed three children; drop the tables on exit.

    Children ``a`` / ``b`` / ``c`` carry notes ``("n1", "n2")`` / ``("n3",)`` / ``()`` and
    tags ``("t1", "t2")`` / ``("t1",)`` / ``()``. Callers run under
    ``@pytest.mark.django_db(transaction=True)``, as ``link_fixture_tables`` callers do.
    """
    created: list[type[models.Model]] = []
    try:
        with connection.schema_editor() as editor:
            for model in (
                LnkLeft,
                LnkRight,
                LnkBoth,
                LnkRightNote,
                LnkRightTag,
            ):
                editor.create_model(model)
                created.append(model)
        tags = {name: LnkRightTag.objects.create(name=name) for name in ("t1", "t2")}
        for name, notes, tag_names in (("a", ("n1", "n2"), ("t1", "t2")), ("b", ("n3",), ("t1",))):
            child = LnkBoth.objects.create(name=name)
            for note in notes:
                LnkRightNote.objects.create(right=child, name=note)
            for tag_name in tag_names:
                tags[tag_name].rights.add(child)
        LnkBoth.objects.create(name="c")
        yield
    finally:
        with connection.schema_editor() as editor:
            for model in reversed(created):
                editor.delete_model(model)


@contextlib.contextmanager
def grandchild_tables(connection: BaseDatabaseWrapper) -> Generator[None, None, None]:
    """Create the tables of the grandchildren and of the models linked to their parents.

    ``add_grandchildren`` adds the rows. One ``LnkRight`` of no child comes first, so each
    grandchild's own key is the ``right_key`` of the one before it, for the first grandchildren
    added: a read of the wrong key finds another row's relatives. Callers run under
    ``@pytest.mark.django_db(transaction=True)``, as ``link_fixture_tables`` callers do.
    """
    family = (
        LnkLeft,
        LnkRight,
        LnkBoth,
        LnkGrand,
        LnkOwnKey,
        LnkOwnKeyChild,
        LnkLeftNote,
        LnkRightNote,
        LnkRightTag,
        LnkRightBadge,
        LnkLeftKin,
    )
    with connection.schema_editor() as editor:
        for model in family:
            editor.create_model(model)
    try:
        _ = LnkRight.objects.create()
        yield
    finally:
        with connection.schema_editor() as editor:
            for model in reversed(family):
                editor.delete_model(model)


def add_grandchildren(numbers: range) -> None:
    """Add, for each number, a grandchild, an own-key grandchild and one row linked to each.

    The tag is added to the ``LnkRight`` row itself: Django's ``add()`` stores a grandchild's
    own key.
    """
    grands = [(number, LnkGrand.objects.create(name=f"grand {number}")) for number in numbers]
    for number, grand in grands:
        _ = LnkRightNote.objects.create(right=grand, name=f"note {number}")
        right = LnkRight.objects.get(pk=grand.right_key)
        LnkRightTag.objects.create(name=f"tag {number}").rights.add(right)
        _ = LnkRightBadge.objects.create(right=grand, name=f"badge {number}")
        _ = LnkLeftKin.objects.create(right=grand, name=f"kin {number}")
        own = LnkOwnKeyChild.objects.create(name=f"own {number}")
        _ = LnkLeftNote.objects.create(left=own, name=f"left note {number}")


@contextlib.contextmanager
def second_link_tables(connection: BaseDatabaseWrapper) -> Generator[None, None, None]:
    """Create the ``LnkSite`` family's tables, one site no other row links to in them.

    ``add_linked_sites`` adds the linked rows. Callers run under
    ``@pytest.mark.django_db(transaction=True)``, as ``link_fixture_tables`` callers do.
    """
    family = (
        LnkSite,
        LnkHall,
        LnkAnnex,
        LnkKiosk,
        LnkBooth,
    )
    with connection.schema_editor() as editor:
        for model in family:
            editor.create_model(model)
    try:
        _ = LnkSite.objects.create(name="site alone")
        yield
    finally:
        with connection.schema_editor() as editor:
            for model in reversed(family):
                editor.delete_model(model)


def add_linked_sites(numbers: range) -> None:
    """Add, for each number, a site with its twin hall, that hall's kiosk, its far annex, a booth."""
    for number in numbers:
        _ = LnkBooth.objects.create(name=f"booth {number}")
        site = LnkSite.objects.create(name=f"site {number}")
        hall = LnkHall.objects.create(name=f"hall {number}", note=f"note {number}", twin=site)
        _ = LnkKiosk.objects.create(name=f"kiosk {number}", stock=f"stock {number}", hall=hall)
        spare = LnkSite.objects.create(name=f"spare {number}")
        _ = LnkAnnex.objects.create(
            name=f"annex {number}",
            note=f"annex note {number}",
            twin=spare,
            far=site,
        )
