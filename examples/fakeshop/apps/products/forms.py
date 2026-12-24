"""Consumer Django forms for the products live form-mutation surface.

These are plain Django forms (declared the standard Django way - no package imports
beyond ``django.forms``); ``apps/products/schema.py`` wraps them in the shipped
``DjangoModelFormMutation`` / ``DjangoFormMutation`` bases so the live ``/graphql/``
tests in ``test_query/test_products_api.py`` exercise the form-mutation pipeline end to
end. These forms cover the spec's Decision-12 live matrix:

* ``ItemModelForm`` - a ``ModelForm`` over ``Item`` carrying ``name`` / ``description`` /
  ``category`` (the FK that drives the ``categoryId``-through-the-form reverse map).
  Its ``clean_name`` rejects a sentinel value for the field-level ``form.errors`` case,
  and the model's ``unique_item_per_category`` constraint surfaces through ``_post_clean``
  as a ``NON_FIELD_ERRORS`` -> ``"__all__"`` entry (the constraint case needs no custom
  ``clean()``). Drives create + update (including partial-update preservation).
* ``ContactForm`` - a model-less plain ``forms.Form`` (a ``CharField`` + an
  ``EmailField``) with a ``clean_subject`` that can fail, for the plain-form
  ``{ ok, errors }`` success / validation-failure shapes.
* ``StampedItemModelForm`` - a ``ModelForm`` over ``Item`` whose ``__init__`` REQUIRES a
  ``user`` kwarg (popped + validated in ``clean()``), for the ``get_form_kwargs``
  override-injects-``user`` case. Schema-time discovery reads ``base_fields`` (no
  instantiation), so the required-kwarg ``__init__`` is fine at bind; the mutation's
  ``get_form_kwargs`` override supplies the ``user`` at runtime.
* ``PingForm`` - a trivial model-less ``forms.Form`` backing the mutation that declares
  NO ``permission_classes``, for the plain-form deny-by-default posture.
* ``ItemFileModelForm`` - a ``ModelForm`` over ``Item`` carrying the nullable
  ``attachment`` ``FileField``, for the raw multipart ``Upload`` test (the form's
  converter maps the ``FileField`` -> ``Upload`` and the resolver routes the upload into
  ``files=``) and for the omit-the-file partial update that must preserve the stored file
  via the bound form's ``initial``.
* ``DefaultCategoryItemModelForm`` - a ``ModelForm`` over ``Item`` narrowing ``category``
  out of its ``Meta.fields`` and receiving it as a constructor kwarg, so a duplicate
  ``name`` reaches a real write-time ``IntegrityError`` (the post-validation constraint
  case Django's own validation cannot see).
* ``ItemHoldModelForm`` - a standard ``ModelForm`` over ``ItemHold`` carrying ``reason`` /
  ``item``. ``item`` is ``blank=True, null=False``, so its ``ModelChoiceField`` is
  optional and an omitted or explicit ``null`` cleans to ``None`` past ``full_clean`` to the
  database's ``NOT NULL`` refusal, which the save must report as the ``itemId`` ``null``
  error the model flavor gives the same input.
* ``ItemFlagsModelForm`` / ``PrefixedItemFlagsModelForm`` - ``ModelForm`` s over ``Item``
  carrying ``name`` / ``description`` / ``category`` / ``is_private``, the second with
  the class-level form prefix ``item``, for the prefixed-form binding: a form prefixed by
  its class, by a ``get_form_kwargs`` ``prefix=``, or by a ``get_form`` that re-keys the
  data itself reads the client's values, and an explicit ``null`` the ``null=False``
  ``is_private`` / ``description`` columns' form fields clean to a value is still that
  column's ``null`` error.
* ``PrefixedRequiredFileItemModelForm`` - a ``ModelForm`` over ``Item`` under the form
  prefix ``item`` whose declared ``attachment`` ``FileField`` is required, so an
  update's explicit ``attachment: null`` on the prefixed form is the field's ``required``
  error, never a kept file.
"""

from django import forms
from django.contrib.auth.models import AbstractUser, AnonymousUser
from typing_extensions import override

from .models import Category, Item, ItemHold

# The sentinel value ``ItemModelForm.clean_name`` rejects - drives the field-level
# ``form.errors`` keyed-to-the-form-field live case (a ``clean_<field>`` error).
REJECTED_ITEM_NAME = "__rejected__"


class ItemModelForm(forms.ModelForm[Item]):
    """``ModelForm`` over ``Item`` for the create / update / partial-update live matrix.

    ``Meta.fields`` covers ``name`` / ``description`` / ``category`` - the FK
    ``category`` is the field the generated ``categoryId`` input writes through (the decode
    reverse map). ``clean_name`` rejects ``REJECTED_ITEM_NAME`` so a field-level
    ``form.errors`` entry keys to ``name``; the model's ``unique_item_per_category``
    constraint surfaces automatically through ``_post_clean`` -> ``validate_constraints``
    as a ``NON_FIELD_ERRORS`` entry the resolver maps to the ``"__all__"`` sentinel. A
    ``models.SAVE_REJECTED_ITEM_NAME`` name passes validation and is refused by
    ``Item.save()`` inside the form's save: the save-time ``ValidationError`` case.
    """

    class Meta:
        model = Item
        fields = ("name", "description", "category")

    def clean_name(self) -> str:
        """Reject ``REJECTED_ITEM_NAME`` as a field-level error on ``name``."""
        name = self.cleaned_data.get("name")
        if not isinstance(name, str):
            # Django runs ``clean_name`` only once the ``name`` field cleaned to a str.
            raise TypeError(f"expected the cleaned name, got {type(name).__name__}")
        if name == REJECTED_ITEM_NAME:
            raise forms.ValidationError("This name is not allowed.")
        return name


class ContactForm(forms.Form):
    """A model-less plain ``forms.Form`` for the ``DjangoFormMutation`` ``{ ok, errors }`` shapes.

    ``clean_subject`` rejects a blank-after-strip subject so the validation-failure case
    yields a field-keyed ``errors`` entry on ``subject``; otherwise both fields validate
    and the success case returns ``ok: true`` / empty ``errors``. No model column is ever
    written - the form is model-less, so its mutation defines an explicit
    ``Meta.permission_classes`` (no ``DjangoModelPermission`` default applies).
    """

    subject = forms.CharField(max_length=200)
    email = forms.EmailField()

    def clean_subject(self) -> str:
        """Strip the subject and reject it when blank."""
        subject = self.cleaned_data.get("subject")
        if not isinstance(subject, str):
            # Django runs ``clean_subject`` only once the ``subject`` field cleaned to a str.
            raise TypeError(f"expected the cleaned subject, got {type(subject).__name__}")
        subject = subject.strip()
        if not subject:
            raise forms.ValidationError("Subject must not be blank.")
        return subject


class PingForm(forms.Form):
    """A trivial model-less ``forms.Form`` for the deny-by-default live test.

    Backs a ``DjangoFormMutation`` that declares NO ``Meta.permission_classes``, so a
    model-less form falls to the ``DenyAll`` deny-by-default posture (spec-038
    Decision 11): the live mutation must reject every caller with a top-level
    authorization error, never run the form.
    """

    message = forms.CharField(max_length=200)


class StampedItemModelForm(forms.ModelForm[Item]):
    """``ModelForm`` over ``Item`` whose ``__init__`` REQUIRES a ``user`` kwarg.

    Models the construction-hook migration case: the form cannot be instantiated without
    a ``user``, and its ``clean()`` requires ``user.is_authenticated``. Schema-time
    discovery reads ``base_fields`` (no instantiation), so the required-kwarg ``__init__``
    is fine at bind; the mutation's ``get_form_kwargs`` override injects the request's
    ``user`` at runtime. The injected user stamps the created
    row's ``description`` so the test can pin that the user actually reached the form.
    """

    class Meta:
        model = Item
        fields = ("name", "category")

    def __init__(
        self,
        *args: object,
        user: AbstractUser | AnonymousUser,
        **kwargs: object,
    ) -> None:
        """Keep the injected ``user`` for ``clean`` and ``save``."""
        self._user = user
        # basedpyright: verbatim forward; ModelForm.__init__ checks each argument when it runs
        super().__init__(*args, **kwargs)  # pyright: ignore[reportArgumentType]

    @override
    def clean(self) -> dict[str, object] | None:
        cleaned = super().clean()
        if not self._user.is_authenticated:
            raise forms.ValidationError("An authenticated user is required.")
        return cleaned

    @override
    def save(self, commit: bool = True) -> Item:
        item = super().save(commit=False)
        item.description = f"stamped by {self._user.username}"
        if commit:
            item.save()
        return item


class ItemFileModelForm(forms.ModelForm[Item]):
    """``ModelForm`` over ``Item`` carrying the nullable ``attachment`` ``FileField``.

    The file-form for the raw multipart ``Upload`` test: the converter maps the
    ``attachment`` ``FileField`` to the ``Upload`` scalar on input, and the resolver
    routes the uploaded value into the form's ``files=`` (never ``data=``). ``name`` and
    ``category`` are also carried so a valid create is reachable.
    """

    class Meta:
        model = Item
        fields = ("name", "category", "attachment")


class DefaultCategoryItemModelForm(forms.ModelForm[Item]):
    """``ModelForm`` over ``Item`` that narrows ``category`` away and takes it as a kwarg.

    The write-time ``IntegrityError`` driver, with no mock anywhere in the path.
    ``Meta.fields`` carries only ``name``, so Django's ``_get_validation_exclusions``
    excludes ``category`` and ``_post_clean``'s ``validate_constraints()`` skips the
    ``unique_item_per_category`` constraint entirely - a duplicate ``(category, name)``
    therefore passes ``form.is_valid()`` and only fails at ``form.save()``'s INSERT,
    which is the post-validation database failure the ``FieldError`` envelope must
    absorb. The ``category`` itself arrives through the mutation's ``get_form_kwargs``
    override (the lowest-pk category the caller can see), the same construction-hook shape
    ``StampedItemModelForm`` uses for ``user``; it is attached to the unsaved instance so
    the row is complete by the time ``save()`` runs. With no category to give, the row
    stays without one and ``save()`` fails on the ``NOT NULL`` column.
    """

    class Meta:
        model = Item
        fields = ("name",)

    def __init__(
        self,
        *args: object,
        category: Category | None = None,
        **kwargs: object,
    ) -> None:
        """Attach the kwarg ``category`` to the unsaved instance when given."""
        # basedpyright: verbatim forward; ModelForm.__init__ checks each argument when it runs
        super().__init__(*args, **kwargs)  # pyright: ignore[reportArgumentType]
        if category is not None:
            self.instance.category = category


class ItemHoldModelForm(forms.ModelForm[ItemHold]):
    """``ModelForm`` over ``ItemHold``: an optional form field over a ``null=False`` column.

    Declared the standard Django way: ``item``'s ``ModelChoiceField`` is
    ``required=False`` because the column is ``blank=True``, so an omitted or explicit
    ``null`` is a valid form whose save the database refuses.
    """

    class Meta:
        model = ItemHold
        fields = ("reason", "item")


class ItemFlagsModelForm(forms.ModelForm[Item]):
    """``ModelForm`` over ``Item`` carrying the ``null=False`` ``is_private`` and ``description``.

    ``is_private``'s ``BooleanField`` reads a bound ``None`` as ``False`` and
    ``description``'s optional ``CharField`` cleans it to ``""``: both values the column
    stores, so an explicit ``null`` the form would write as a value the client never sent.
    Unprefixed; the ``get_form_kwargs`` ``prefix=`` shape binds it under a prefix.
    """

    class Meta:
        model = Item
        fields = (
            "name",
            "description",
            "category",
            "is_private",
        )


class PrefixedItemFlagsModelForm(ItemFlagsModelForm):
    """``ItemFlagsModelForm`` under the class-level form prefix ``item``.

    The form reads ``item-<name>`` for every field, as a page that renders two forms
    side by side posts them.
    """

    prefix = "item"


class PrefixedRequiredFileItemModelForm(forms.ModelForm[Item]):
    """``ModelForm`` over ``Item`` under the form prefix ``item`` with a required ``attachment``.

    ``Item.attachment`` is ``blank=True``, so its generated form field is optional; the
    declared ``FileField`` makes it required, the shape whose explicit ``null`` on an update
    cannot clear the stored file.
    """

    prefix = "item"
    attachment = forms.FileField()

    class Meta:
        model = Item
        fields = ("name", "category", "attachment")
