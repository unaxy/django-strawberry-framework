"""FilterSet declarations for the library acceptance app.

The filtersets mirror the relation shape ``apps.library.schema`` exposes
through the live ``/graphql/`` endpoint. Inter-filterset references use
the same-module unqualified-name form (e.g. ``RelatedFilter("ShelfFilter")``)
so the lazy-resolution Layer-2 prefix-with-owner branch is exercised end
to end; the ``BookFilter.genres = RelatedFilter("apps.library.filters_genre.GenreFilter")``
declaration deliberately uses the absolute-import-path form so the
Layer-2 ``import_string`` first-attempt branch is also exercised
(spec-027).

``GenreFilter`` lives in the sibling ``filters_genre.py`` module so the
absolute-import-path resolution path has a real cross-module target;
both branches of the Layer-2 fallback are visible from the fakeshop
filter graph.
"""

from __future__ import annotations

import copy
from collections import OrderedDict
from typing import TypeVar

from django import forms
from django.contrib.auth.models import AbstractUser
from django.db.models import Model, QuerySet
from django.http import HttpRequest, QueryDict
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy
from django_filters import (
    BooleanFilter,
    CharFilter,
    Filter,
    ModelChoiceFilter,
    ModelMultipleChoiceFilter,
    MultipleChoiceFilter,
)
from django_filters.filters import BaseInFilter
from typing_extensions import override

from apps.library import models
from django_strawberry_framework.filters import (
    FilterSet,
    GlobalIDFilter,
    ListFilter,
    RangeFilter,
    RelatedFilter,
)


def _validate_email_must_have_at_sign(value: str) -> None:
    """Reject email strings without an ``@`` sign.

    A plain ``String!`` declared filter whose custom validator raises
    ``forms.ValidationError("missing @", code="missing_at_sign")``. Used by
    ``PatronFilter.email_must_have_at_sign``
    so the filter input bypasses GraphQL enum coercion and reaches
    ``_validate_form_or_raise``'s ``FILTER_INVALID`` path.
    """
    if "@" not in value:
        raise forms.ValidationError("missing @", code="missing_at_sign")


_FilterT = TypeVar("_FilterT", bound=Filter)

# The shelf codes ``BranchFilter.shelf_codes`` accepts.
_SHELF_CODE_CHOICES = (("A1", "A1"), ("B1", "B1"), ("C1", "C1"))


def _spelled_lazily(filter_instance: _FilterT, **names: Promise) -> _FilterT:
    """``filter_instance`` holding each of ``names`` as the lazy text a project may declare it with.

    The stubs type ``field_name`` and ``lookup_expr`` as ``str``; a project hands Django's lazy
    translation text (``gettext_lazy``) where a ``str`` is read.
    """
    for attribute, value in names.items():
        setattr(filter_instance, attribute, value)
    return filter_instance


_RequestScopedFilterT = TypeVar(
    "_RequestScopedFilterT",
    ModelChoiceFilter,
    ModelMultipleChoiceFilter,
)


def _unrestricted_branches(_request: HttpRequest | None = None) -> QuerySet[models.Branch]:
    """Every branch but the ``city="restricted"`` ones: the declared model-choice queryset.

    ``ShelfFilter``'s model-choice filters validate against it.
    ``_request_scoped_branches`` passes it uncalled as a callable ``queryset``, which
    django-filter calls with the request when it builds the form.
    """
    return models.Branch.objects.exclude(city="restricted")


def _request_scoped_branches(
    filter_class: type[_RequestScopedFilterT],
    field_name: str,
    to_field_name: str | None = None,
) -> _RequestScopedFilterT:
    """Declare ``filter_class`` over ``field_name`` with ``_unrestricted_branches`` as a callable queryset.

    The queryset is passed uncalled, so django-filter calls it with the request when it
    builds the form, and the schema types the input from the model ``field_name`` ends on.
    """
    extra = {} if to_field_name is None else {"to_field_name": to_field_name}
    # basedpyright: types-django-filter types ``queryset`` as a ``QuerySet``;
    # ``QuerySetRequestMixin.get_queryset`` calls a callable one with the request
    return filter_class(field_name, queryset=_unrestricted_branches, **extra)  # pyright: ignore[reportArgumentType]


class BranchFilter(FilterSet):
    """Branch filterset bound to ``BranchType`` at finalize phase 2.5.

    ``alt_shelves`` is a relation key over a reverse many-to-many whose target
    (``ShelfType``) is not a Relay node, so it filters by a list of shelf primary keys.

    ``names_for_request`` is django-filter's ``to_field_name`` idiom on the set's own
    ``name`` column with a callable queryset: its ``field_name`` crosses no relation, so
    the model its form field looks each name up in is ``Branch`` itself, and its input
    is a list of branch names. ``pks_for_request`` takes a list of branch pks the same
    way over Django's ``pk`` alias (``to_field_name="pk"`` too, so the predicate compares
    each value's key rather than the row), typed from ``Branch``'s key.

    ``shelf_codes`` is django-filter's ``MultipleChoiceFilter`` whose ``field_name`` is lazy
    translation text (``gettext_lazy("shelves__code")``), a flat leaf walked across the
    ``shelves`` branch onto the reverse foreign key's target column: the set reads the name
    as the text it renders, so it answers what ``field_name="shelves__code"`` answers.
    """

    shelves = RelatedFilter(
        "ShelfFilter",
        field_name="shelves",
        queryset=models.Shelf.objects.filter(topic="permanent collection"),
    )
    names_for_request = _request_scoped_branches(
        ModelMultipleChoiceFilter,
        "name",
        to_field_name="name",
    )
    pks_for_request = _request_scoped_branches(
        ModelMultipleChoiceFilter,
        "pk",
        to_field_name="pk",
    )
    shelf_codes = _spelled_lazily(
        MultipleChoiceFilter(choices=_SHELF_CODE_CHOICES),
        field_name=gettext_lazy("shelves__code"),
    )

    class Meta:
        model = models.Branch
        fields = {
            "id": ["exact", "in"],
            "name": ["exact", "icontains"],
            "city": ["exact", "icontains"],
            "alt_shelves": ["exact"],
        }


# basedpyright: each ``__init__`` above ``Filter`` forwards ``*args, **kwargs`` to ``super()``
class ModelChoiceInFilter(BaseInFilter, ModelChoiceFilter):  # pyright: ignore[reportUnsafeMultipleInheritance]
    """The django-filter ``in`` idiom over a model-choice filter: a list of branch keys."""


class ShelfFilterForm(forms.Form):
    """``ShelfFilter``'s form: the home branch is named once, by pk or by name.

    ``home_branch`` and ``home_branch_named`` select the same relation, so a request
    sending both is ambiguous; ``clean`` refuses it as a non-field error
    (``"__all__"``, code ``home_branch_named_twice``), which a nested branch reports
    under its path (``shelf____all__``).
    """

    @override
    def clean(self) -> dict[str, object] | None:
        """Refuse a request naming the home branch both by pk and by name."""
        cleaned = super().clean()
        if cleaned and cleaned.get("home_branch") and cleaned.get("home_branch_named"):
            raise forms.ValidationError(
                "Name the home branch by id or by name, not both.",
                code="home_branch_named_twice",
            )
        return cleaned


class ShelfFilter(FilterSet):
    """Shelf filterset bound to ``ShelfType`` at finalize phase 2.5.

    ``alt_branches`` is a relation key over a forward many-to-many whose target
    (``BranchType``) is not a Relay node, so it filters by a list of branch primary keys.

    The ``home_branch*`` filters are django-filter's own model-choice filters declared
    over the ``branch`` foreign key (``home_branches_named`` over its ``name``). Each
    keeps its form validation: a value outside its queryset (every branch but the
    ``city="restricted"`` ones) answers "Select a valid choice". ``home_branch`` takes
    one branch pk, ``home_branches`` a list, ``home_branch_named`` one branch ``name``
    (its ``to_field_name``), ``home_branch_in`` a list through the ``BaseInFilter`` wrapper,
    ``home_branches_named`` a list of branch names (``field_name="branch__name"``: a
    multiple-choice filter compares each value's ``to_field_name`` on its ``field_name``,
    so that path ends on the ``name`` column), ``home_branch_for_request`` one branch pk
    and ``home_branches_named_for_request`` a list of branch names: each passes the
    queryset uncalled, which names its model only once a request arrives, so its input
    is typed from the model its ``field_name`` path ends on (``Branch``, by primary key
    and by ``to_field_name``). ``home_branch_pks_for_request`` takes a list of branch pks
    the same way over ``branch__pk`` (``to_field_name="pk"``): a path ending on Django's
    ``pk`` alias ends on the model the part before it reaches, ``Branch``.

    ``condition_span`` and ``tier_span`` are declared ``RangeFilter`` filters over the text and
    integer choice columns: each bound is compared with the stored values, so a bound off
    the column's choices (``a``, ``0``) is a value like any other. ``condition_among`` and
    ``tier_among`` are the declared ``ListFilter`` (``in``) counterparts, which publish the
    column's enum.

    ``pk_span`` / ``pk_among`` and ``branch_pk_span`` / ``branch_pk_among`` are a declared
    ``RangeFilter`` / ``ListFilter`` over Django's ``pk`` alias and ``branch__pk``: each is
    typed and cleaned by the primary-key column it names, as ``id_span`` and the generated
    ``id`` ``in`` are.

    ``Meta.form`` is ``ShelfFilterForm``, whose ``clean`` refuses a request naming the
    home branch both by pk and by name.

    The ``*_or_none`` filters are django-filter's model-choice filters under a
    ``null_label`` keyed by branch ``name`` (``to_field_name``) over every branch:
    ``branch_named_or_none`` over the forward ``branch``, ``alt_branches_named_or_none`` a
    list over the many-to-many ``alt_branches`` (over its ``name`` column, as
    ``home_branches_named``), and ``alt_branches_named_not_none`` the latter with
    ``exclude=True``.
    Their ``null_value`` (``"null"``) is the relation's null test, read over the branches
    ``BranchType`` lets the request see: a shelf whose related branches are all hidden
    matches as one with none, alone or beside branch names.
    """

    branch = RelatedFilter("BranchFilter", field_name="branch")
    books = RelatedFilter("BookFilter", field_name="books")
    home_branch = ModelChoiceFilter(field_name="branch", queryset=_unrestricted_branches())
    home_branches = ModelMultipleChoiceFilter(
        field_name="branch",
        queryset=_unrestricted_branches(),
    )
    home_branch_named = ModelChoiceFilter(
        field_name="branch",
        queryset=_unrestricted_branches(),
        to_field_name="name",
    )
    home_branch_in = ModelChoiceInFilter(field_name="branch", queryset=_unrestricted_branches())
    home_branches_named = ModelMultipleChoiceFilter(
        field_name="branch__name",
        queryset=_unrestricted_branches(),
        to_field_name="name",
    )
    home_branch_for_request = _request_scoped_branches(ModelChoiceFilter, "branch")
    home_branches_named_for_request = _request_scoped_branches(
        ModelMultipleChoiceFilter,
        "branch__name",
        to_field_name="name",
    )
    home_branch_pks_for_request = _request_scoped_branches(
        ModelMultipleChoiceFilter,
        "branch__pk",
        to_field_name="pk",
    )
    condition_span = RangeFilter(field_name="condition", lookup_expr="range")
    tier_span = RangeFilter(field_name="tier", lookup_expr="range")
    condition_among = ListFilter(field_name="condition", lookup_expr="in")
    tier_among = ListFilter(field_name="tier", lookup_expr="in")
    pk_span = RangeFilter(field_name="pk", lookup_expr="range")
    id_span = RangeFilter(field_name="id", lookup_expr="range")
    pk_among = ListFilter(field_name="pk", lookup_expr="in")
    branch_pk_span = RangeFilter(field_name="branch__pk", lookup_expr="range")
    branch_pk_among = ListFilter(field_name="branch__pk", lookup_expr="in")
    branch_named_or_none = ModelChoiceFilter(
        field_name="branch",
        queryset=models.Branch.objects.all(),
        to_field_name="name",
        null_label="No branch",
    )
    alt_branches_named_or_none = ModelMultipleChoiceFilter(
        field_name="alt_branches__name",
        queryset=models.Branch.objects.all(),
        to_field_name="name",
        null_label="No branch",
    )
    alt_branches_named_not_none = ModelMultipleChoiceFilter(
        field_name="alt_branches__name",
        queryset=models.Branch.objects.all(),
        to_field_name="name",
        null_label="No branch",
        exclude=True,
    )

    class Meta:
        model = models.Shelf
        form = ShelfFilterForm
        fields = {
            "id": ["exact", "in"],
            "code": ["exact", "icontains"],
            # The database-computed columns filter as their output columns: integer lookups,
            # no text pattern; ``code_length``'s ``in`` drops a member past its 64-bit range.
            "code_length": [
                "exact",
                "gt",
                "lt",
                "in",
                "range",
                "isnull",
            ],
            "topic": ["exact", "icontains"],
            "topic_length": [
                "exact",
                "gt",
                "lt",
                "in",
                "range",
                "isnull",
            ],
            # Every single-value lookup on the blank-admitting choice column publishes the
            # column's enum, so ``BLANK`` and every named member are values on each of them.
            "condition": [
                "exact",
                "iexact",
                "contains",
                "icontains",
                "startswith",
                "istartswith",
                "endswith",
                "iendswith",
                "regex",
                "iregex",
                "gt",
                "gte",
                "lt",
                "lte",
                "in",
            ],
            "alt_branches": ["exact"],
        }


class TitleStartsFilter(CharFilter):
    """A ``CharFilter`` whose ``__init__`` stores a ``filter`` of its own on the instance.

    ``_starts_with`` reads ``field_name`` from the filter it was bound to, so
    the filter set that declares it owns it: reached flat from another filter
    set (``booksTitleStarts`` on genres and shelves) it runs inside a
    ``BookFilter`` over the books ``BookType.get_queryset`` lets the viewer see,
    as the nested ``books: {some: {titleStarts: ...}}`` does.
    """

    def __init__(self, field_name: str) -> None:
        """Declare the filter over ``field_name`` and install its own ``filter``."""
        super().__init__(field_name=field_name, lookup_expr="startswith")
        self.filter = self._starts_with

    def _starts_with(self, qs: QuerySet[Model], value: object) -> QuerySet[Model]:
        """Keep the rows whose ``field_name`` starts with ``value``; an empty value keeps all."""
        if value is None or value == "":
            return qs
        return qs.filter(**{f"{self.field_name}__startswith": value})


class BookFilter(FilterSet):
    """Book filterset bound to ``BookType`` at finalize phase 2.5.

    ``BookFilter.genres`` uses the absolute-import-path form
    ``"apps.library.filters_genre.GenreFilter"`` so the Layer-2
    ``import_string`` first-attempt branch resolves cross-module per
    spec-027. ``title_starts`` is a ``TitleStartsFilter``, a filter holding a
    ``filter`` of its own.
    """

    shelf = RelatedFilter("ShelfFilter", field_name="shelf")
    genres = RelatedFilter(
        "apps.library.filters_genre.GenreFilter",
        field_name="genres",
    )
    loans = RelatedFilter("LoanFilter", field_name="loans")
    title_starts = TitleStartsFilter("title")

    class Meta:
        model = models.Book
        fields = {
            "id": ["exact", "in"],
            "title": ["exact", "icontains"],
            "subtitle": ["exact", "icontains", "isnull"],
            "circulation_status": ["exact", "in"],
        }


class LoanFilter(FilterSet):
    """Loan filterset bound to ``LoanType`` at finalize phase 2.5."""

    book = RelatedFilter("BookFilter", field_name="book")
    patron = RelatedFilter("PatronFilter", field_name="patron")

    class Meta:
        model = models.Loan
        fields = {
            "id": ["exact", "in"],
            "note": ["exact", "icontains"],
            "book__loans__patron__email": ["icontains"],
        }


class PatronFilter(FilterSet):
    """Patron filterset bound to ``PatronType`` at finalize phase 2.5.

    ``email_must_have_at_sign`` is the declared custom filter. The underlying
    form field carries ``_validate_email_must_have_at_sign`` as a validator so
    an input
    without ``@`` raises ``forms.ValidationError("missing @",
    code="missing_at_sign")``; ``_validate_form_or_raise`` in
    ``sets.py::FilterSet`` then translates that into the
    ``GraphQLError("Invalid filter input", extensions={"code":
    "FILTER_INVALID", "errors": ...})`` payload the test asserts on.

    ``email_contains`` shows a ``get_filters()`` override: the filter it adds is
    one of the set's filters everywhere, on its own input (``emailContains``),
    nested under ``LoanFilter.patron`` and flat as ``patronEmailContains``, though
    the set sits in the ``LoanFilter`` <-> ``PatronFilter`` cycle and overrides
    ``__init__``. The same override also publishes the flat copy of
    ``BookFilter.title``'s ``icontains`` reached through ``loans`` then ``book``
    under a second key, ``borrowed_title``: still a copy of that child filter, so
    ``HIDE_FLAT_FILTERS`` hides it with ``loansBookTitle``, leaving
    ``loans: { some: { book: { title: { iContains } } } }``.
    """

    loans = RelatedFilter("LoanFilter", field_name="loans")
    email_must_have_at_sign = CharFilter(
        field_name="email",
        method="filter_email_must_have_at_sign",
    )

    class Meta:
        model = models.Patron
        fields = {"id": ["exact", "in"], "name": ["exact", "icontains"]}

    @classmethod
    @override
    def get_filters(cls) -> OrderedDict[str, Filter]:
        """Add ``email_contains`` and ``borrowed_title``, a second key for a borrowed-title copy."""
        filters = OrderedDict(super().get_filters())
        filters["email_contains"] = CharFilter(field_name="email", lookup_expr="icontains")
        # Absent where the set contributes unexpanded inside its ``LoanFilter`` cycle.
        borrowed_title = filters.get("loans__book__title__icontains")
        if borrowed_title is not None:
            filters["borrowed_title"] = copy.deepcopy(borrowed_title)
        return filters

    def __init__(
        self,
        data: QueryDict | dict[str, object] | None = None,
        queryset: QuerySet[Model] | None = None,
        *,
        request: HttpRequest | None = None,
        prefix: str | None = None,
    ) -> None:
        """Build the filterset and wire the ``@`` validator onto ``email_must_have_at_sign``."""
        super().__init__(data=data, queryset=queryset, request=request, prefix=prefix)
        # Wire the validator on the underlying ``forms.CharField`` so
        # ``form.is_valid()`` fires the "missing @" gate on inputs without
        # an ``@`` sign per spec-027.
        email_filter = self.filters.get("email_must_have_at_sign")
        if email_filter is not None:
            email_filter.field.validators.append(_validate_email_must_have_at_sign)

    def filter_email_must_have_at_sign(
        self,
        queryset: QuerySet[models.Patron],
        _name: str,
        value: str,
    ) -> QuerySet[models.Patron]:
        """Apply the declared filter once the validator has accepted the value."""
        return queryset.filter(email=value)


class PublisherFilter(FilterSet):
    """Publisher filterset bound to ``PublisherType`` at finalize phase 2.5."""

    editions = RelatedFilter("EditionFilter", field_name="editions")

    class Meta:
        model = models.Publisher
        fields = {"id": ["exact", "in"], "name": ["exact", "icontains"], "house_code": ["exact"]}

    def check_house_code_permission(self, request: object) -> bool:
        """Return-form gate: only staff users may filter by ``house_code``.

        The DRF-style spelling: the gate returns the decision instead of
        raising. ``True`` (or ``None``) allows; ``False`` denies with the same
        ``GraphQLError`` a raising gate produces, so an anonymous request never
        reads the boolean as an allow.
        """
        user = getattr(request, "user", None)
        return isinstance(user, AbstractUser) and user.is_staff


class EditionFilter(FilterSet):
    """Edition filterset bound to ``EditionType`` at finalize phase 2.5.

    ``publisher_2`` takes a ``PublisherType`` id, which carries the house code.
    """

    publisher = RelatedFilter("PublisherFilter", field_name="publisher")

    class Meta:
        model = models.Edition
        fields = {
            "isbn_13": ["exact", "in"],
            "isbn_10": ["exact"],
            "imprint": ["exact", "icontains"],
            "publisher_2": ["exact", "in"],
        }


class PrintingFilter(FilterSet):
    """Printing filterset bound to ``PrintingType`` at finalize phase 2.5.

    ``publisher_2``, ``licensor`` (a key stored by the publisher's name),
    ``co_publishers`` and the two-hop ``edition__printings__co_publishers`` take
    a ``PublisherType`` id, which carries the house code; ``series`` takes a
    ``SeriesType`` id, whose handle no column holds, and compares it on the series
    rows ``SeriesType.get_queryset`` annotates, as ``in_series`` does: that hop
    into ``SeriesFilter`` compares the handle there, flat (``inSeriesId``,
    ``inSeriesHandle``) and nested alike. ``edition__imprint`` adds the set's own
    ``istartswith`` to the ``editionImprint`` head beside the ``exact`` and
    ``icontains`` copies ``edition`` expands from ``EditionFilter.imprint``, so
    ``HIDE_FLAT_FILTERS`` keeps that head with ``iStartsWith`` alone.
    """

    edition = RelatedFilter("EditionFilter", field_name="edition")
    in_series = RelatedFilter("SeriesFilter", field_name="series")

    class Meta:
        model = models.Printing
        fields = {
            "id": ["exact", "in"],
            "run_size": ["exact", "gt"],
            "publisher_2": ["exact", "in"],
            "licensor": ["exact", "in"],
            "co_publishers": ["exact", "in"],
            "edition__printings__co_publishers": ["exact", "in"],
            "edition__imprint": ["istartswith"],
            "series": ["exact", "in"],
        }


class SeriesFilter(FilterSet):
    """Series filterset bound to ``SeriesType``: its id is the handle the type annotates.

    ``handle`` filters that annotation directly, so it compiles only over the
    rows ``SeriesType.get_queryset`` returns.
    """

    handle = CharFilter(field_name="handle")

    class Meta:
        model = models.Series
        fields = {"id": ["exact", "in"]}


class IssueFilter(FilterSet):
    """Issue filterset bound to ``IssueType``: a child leaf whose absence acts.

    ``embargoed`` is django-filter's checkbox idiom: a ``CheckboxInput`` reads an
    absent key as ``False``, so this set's own form keeps only open issues on
    every request that builds it (at its root, or a nested ``issues`` branch of
    ``PeriodicalFilter``). The flat copy ``issuesEmbargoed`` on the parent is a
    spelling of the request, applied only when the request names it.

    ``title_starts`` shows a ``get_filters()`` override adding a ``method=``
    filter: it runs on this set, on its own input and under
    ``PeriodicalFilter.issues``, nested and flat (``issuesTitleStarts``) alike.
    """

    embargoed = BooleanFilter(field_name="embargoed", widget=forms.CheckboxInput)

    class Meta:
        model = models.Issue
        fields = {"title": ["exact"]}

    @classmethod
    @override
    def get_filters(cls) -> OrderedDict[str, Filter]:
        """Add ``title_starts``, which ``filter_title_starts`` applies."""
        filters = OrderedDict(super().get_filters())
        filters["title_starts"] = CharFilter(field_name="title", method="filter_title_starts")
        return filters

    def filter_title_starts(
        self,
        queryset: QuerySet[models.Issue],
        _name: str,
        value: str,
    ) -> QuerySet[models.Issue]:
        """Keep the issues whose title starts with ``value``, ignoring case."""
        return queryset.filter(title__istartswith=value)


class PeriodicalFilter(FilterSet):
    """Periodical filterset bound to ``PeriodicalType``, expanding ``issues`` over ``IssueFilter``."""

    issues = RelatedFilter("IssueFilter", field_name="issues")

    class Meta:
        model = models.Periodical
        fields = {"name": ["exact"]}


class PatronProfileFilter(FilterSet):
    """Patron-profile filterset bound to ``PatronProfileType`` at finalize phase 2.5.

    The model's primary key is its one-to-one key, so the declared scalars are
    the profile's own address columns; the patron itself is reached through
    the ``patron`` related filter. ``pk_span`` and ``pk_among`` filter on that key through
    Django's ``pk`` alias, typed and cleaned by the ``Patron.id`` column it stores.
    ``favorite_genre`` takes the genre's GlobalID and compares its primary key,
    although the relation stores its name through ``to_field="name"``.
    """

    patron = RelatedFilter("PatronFilter", field_name="patron")
    pk_span = RangeFilter(field_name="pk", lookup_expr="range")
    pk_among = ListFilter(field_name="pk", lookup_expr="in")

    class Meta:
        model = models.PatronProfile
        fields = {"postal_code": ["exact", "icontains"], "favorite_genre": ["exact", "in"]}


class AnnotationFilter(FilterSet):
    """Annotation filterset bound to ``AnnotationType`` at finalize phase 2.5."""

    profile = RelatedFilter("PatronProfileFilter", field_name="profile")

    class Meta:
        model = models.Annotation
        fields = {"id": ["exact", "in"], "body": ["icontains"]}


class DistributorFilter(FilterSet):
    """Distributor filterset bound to ``DistributorType`` at finalize phase 2.5."""

    class Meta:
        model = models.Distributor
        fields = {"id": ["exact", "in"]}


class ConsignmentFilter(FilterSet):
    """Consignment filterset bound to ``ConsignmentType`` at finalize phase 2.5."""

    class Meta:
        model = models.Consignment
        fields = {"id": ["exact", "in"], "label": ["exact", "icontains"]}


class ReadingListFilter(FilterSet):
    """Reading-list filterset bound to ``ReadingListType`` at finalize phase 2.5.

    ``entries`` is the enabled half of the reading-list cycle: its target's
    filters are copied flat (``entriesTitle``, ``entriesReadingListTitle``).
    """

    entries = RelatedFilter("ReadingListEntryFilter", field_name="entries")

    class Meta:
        model = models.ReadingList
        fields = {"id": ["exact", "in"], "title": ["exact", "icontains"]}


class ReadingListEntryFilter(FilterSet):
    """Reading-list-entry filterset bound to ``ReadingListEntryType`` at finalize phase 2.5.

    ``reading_list`` is declared ``flat=False``: it publishes the nested
    ``readingList`` branch and copies nothing flat, so ``readingListTitle`` is
    this set's own ``Meta.fields`` traversal (``exact`` only).
    """

    reading_list = RelatedFilter(ReadingListFilter, field_name="reading_list", flat=False)

    class Meta:
        model = models.ReadingListEntry
        fields = {
            "id": ["exact", "in"],
            "title": ["exact", "icontains"],
            "reading_list__title": ["exact"],
        }


class VenueFilter(FilterSet):
    """Venue filterset bound to ``VenueType`` at finalize phase 2.5."""

    class Meta:
        model = models.Venue
        fields = {
            "id": ["exact", "in"],
            "name": ["exact", "icontains"],
            "opened_on": ["exact", "gt"],
        }


class LendingDeskFilter(FilterSet):
    """Lending-desk filterset bound to ``LendingDeskType`` at finalize phase 2.5.

    ``name`` and ``opened_on`` are inherited from ``Venue``, so their lookups
    resolve through the ``venue_ptr`` join; ``window_count`` is the child's own.
    """

    class Meta:
        model = models.LendingDesk
        fields = {
            "id": ["exact", "in"],
            "name": ["exact", "icontains"],
            "opened_on": ["exact", "gt"],
            "window_count": ["exact", "gt"],
        }


class SelfServeDeskFilter(FilterSet):
    """Self-serve-desk filterset bound to ``SelfServeDeskType`` at finalize phase 2.5."""

    class Meta:
        model = models.SelfServeDesk
        fields = {
            "id": ["exact", "in"],
            "name": ["exact", "icontains"],
            "opened_on": ["exact"],
            "window_count": ["exact"],
            "kiosk_code": ["exact"],
        }


class OpenVenueFilter(FilterSet):
    """Open-venue filterset bound to ``OpenVenueType`` at finalize phase 2.5."""

    class Meta:
        model = models.OpenVenue
        fields = {"id": ["exact", "in"], "name": ["exact", "icontains"]}


class RepairTicketFilter(FilterSet):
    """Repair-ticket filterset bound to ``RepairTicketType`` at finalize phase 2.5."""

    venue = RelatedFilter("VenueFilter", field_name="venue")

    class Meta:
        model = models.RepairTicket
        fields = {"id": ["exact", "in"], "code": ["exact", "icontains"]}


class VenueBadgeFilter(FilterSet):
    """Venue-badge filterset bound to ``VenueBadgeType`` at finalize phase 2.5."""

    venue = RelatedFilter("VenueFilter", field_name="venue")

    class Meta:
        model = models.VenueBadge
        fields = {"id": ["exact", "in"], "code": ["exact"]}


class VenueSponsorFilter(FilterSet):
    """Venue-sponsor filterset bound to ``VenueSponsorType`` at finalize phase 2.5."""

    venues = RelatedFilter("VenueFilter", field_name="venues")

    class Meta:
        model = models.VenueSponsor
        fields = {"id": ["exact", "in"], "name": ["exact", "icontains"]}


class VisibleBranchFilter(FilterSet):
    """Visible-branch filterset bound to ``VisibleBranchType`` at finalize phase 2.5."""

    class Meta:
        model = models.VisibleBranch
        fields = {"id": ["exact", "in"], "name": ["exact", "icontains"], "city": ["exact"]}


class BranchSignageFilter(FilterSet):
    """Branch-signage filterset bound to ``BranchSignageType`` at finalize phase 2.5."""

    branch = RelatedFilter("VisibleBranchFilter", field_name="branch")

    class Meta:
        model = models.BranchSignage
        fields = {"id": ["exact", "in"], "code": ["exact", "icontains"]}


class CirculationDeskFilter(FilterSet):
    """Circulation-desk filterset bound to ``CirculationDeskType`` at finalize phase 2.5.

    The whole-set ``"__all__"`` sweep over the model carrying every relation kind: it
    keeps the forward single-column relation ``shelf`` as a primary-key ``exact`` leaf
    and never includes the many-to-many ``genres`` or a reverse relation. The declared
    ``branch`` ``RelatedFilter`` takes the place of the swept ``branch`` leaf.
    ``Meta.exclude`` drops the generic foreign key's ``content_type`` / ``object_id``
    columns, which ``CirculationDeskType`` does not publish, so the sweep exposes no
    filter key on a column the type hides.
    """

    branch = RelatedFilter("BranchFilter", field_name="branch")

    class Meta:
        model = models.CirculationDesk
        fields = "__all__"
        exclude = ("content_type", "object_id")


class CatalogueBookFilter(FilterSet):
    """Catalogue-book filterset bound to ``CatalogueBookType`` at finalize phase 2.5.

    Declares only ``Meta.exclude``, which sweeps the whole model exactly as
    ``fields = "__all__"`` with that exclude does: the primary key is a filter
    key, the forward single-column relation ``shelf`` is a primary-key ``exact``
    leaf, and neither many-to-many (``genres``, nor the ``editable=False``
    ``archive_genres``) is. ``subtitle``, which ``CatalogueBookType`` hides, stays
    out.
    """

    class Meta:
        model = models.Book
        exclude = ("subtitle",)


class DeskDirectoryFilter(FilterSet):
    """Desk-directory filterset bound to ``DeskDirectoryType`` at finalize phase 2.5.

    The whole-set ``"__all__"`` sweep with a ``Meta.exclude`` naming the primary
    key: ``DeskDirectoryType`` hides ``id``, so the sweep adds no ``id`` key, and
    the generic foreign key's columns stay out as they do on
    ``CirculationDeskFilter``.
    """

    class Meta:
        model = models.CirculationDesk
        fields = "__all__"
        exclude = ("id", "content_type", "object_id")


class DeskShiftFilter(FilterSet):
    """Desk-shift filterset bound to ``DeskShiftType`` at finalize phase 2.5."""

    desk = RelatedFilter("CirculationDeskFilter", field_name="desk")

    class Meta:
        model = models.DeskShift
        fields = {"id": ["exact", "in"], "name": ["exact", "icontains"]}


class DeskProfileFilter(FilterSet):
    """Desk-profile filterset bound to ``DeskProfileType`` at finalize phase 2.5."""

    desk = RelatedFilter("CirculationDeskFilter", field_name="desk")

    class Meta:
        model = models.DeskProfile
        fields = {"id": ["exact", "in"], "code": ["exact"]}


class ShelfLabelFilter(FilterSet):
    """Shelf-label filterset bound to ``ShelfLabelType`` at finalize phase 2.5.

    ``shelf`` is the multi-column forward ``ForeignObject``: its key filters by the
    shelf's primary key (``ShelfType`` is not a Relay node) through both carriers, and
    its ``isnull`` is the Boolean null test a ``ForeignKey`` key carries, read over the
    shelves ``ShelfType`` lets the viewer see.
    """

    class Meta:
        model = models.ShelfLabel
        fields = {
            "id": ["exact", "in"],
            "text": ["exact", "icontains"],
            "shelf": ["exact", "in", "isnull"],
        }


__all__ = (
    "AnnotationFilter",
    "BookFilter",
    "BranchFilter",
    "BranchSignageFilter",
    "CatalogueBookFilter",
    "CirculationDeskFilter",
    "ConsignmentFilter",
    "DeskDirectoryFilter",
    "DeskProfileFilter",
    "DeskShiftFilter",
    "DistributorFilter",
    "EditionFilter",
    "IssueFilter",
    "LendingDeskFilter",
    "LoanFilter",
    "OpenVenueFilter",
    "PatronFilter",
    "PatronProfileFilter",
    "PeriodicalFilter",
    "PrintingFilter",
    "PublisherFilter",
    "ReadingListEntryFilter",
    "ReadingListFilter",
    "RepairTicketFilter",
    "SelfServeDeskFilter",
    "ShelfFilter",
    "ShelfLabelFilter",
    "VenueBadgeFilter",
    "VenueFilter",
    "VenueSponsorFilter",
    "VisibleBranchFilter",
)


class RoutedBookFilter(FilterSet):
    """Generated M2M leaves with no declared hop, for the opt-in predicate acceptance surface.

    ``BookFilter`` declares ``genres`` as a ``RelatedFilter``. These same paths
    instead come directly from ``Meta.fields``, so they exercise the audited
    row-preserving adapter rather than the declared-branch walker.
    """

    class Meta:
        model = models.Book
        fields = {"genres__name": ["icontains"], "genres": ["in"]}


class BindingBackBookFilter(FilterSet):
    """Book leaves reached by the opt-in owner-binding shelf graph."""

    class Meta:
        model = models.Book
        fields = {"title": ["exact"]}


class BindingShelfFilter(FilterSet):
    """A base set whose subclass can bind a different owner or remain unwired.

    The explicit ``branch_key`` is a consumer GlobalID filter on the branch relation;
    an unwired set has no owning type, so it validates the key against ``Branch``'s
    registry primary, as an unrelated unwired set does.
    """

    back = RelatedFilter(BindingBackBookFilter, field_name="branch__shelves__books")
    branch_key = GlobalIDFilter(field_name="branch", lookup_expr="exact")

    class Meta:
        model = models.Shelf
        fields = {"topic": ["exact"], "id": ["exact"], "branch__shelves__topic": ["exact"]}


class BindingSubShelfFilter(BindingShelfFilter):
    """A separately owned subclass of the opt-in shelf base filter."""


class BindingUnwiredShelfFilter(BindingShelfFilter):
    """An unserved subclass must read the primary type rather than its base's owner."""


class BindingLoneShelfFilter(FilterSet):
    """The unrelated unserved control with the same declarations as the subclass."""

    back = RelatedFilter(BindingBackBookFilter, field_name="branch__shelves__books")
    branch_key = GlobalIDFilter(field_name="branch", lookup_expr="exact")

    class Meta:
        model = models.Shelf
        fields = {"topic": ["exact"], "id": ["exact"], "branch__shelves__topic": ["exact"]}


class BindingHidingBookFilter(FilterSet):
    """Book filtering through the subclass owned by the hiding shelf type."""

    shelf = RelatedFilter(BindingSubShelfFilter, field_name="shelf")

    class Meta:
        model = models.Book
        fields = {"title": ["exact"]}


class BindingPlainBookFilter(FilterSet):
    """Book filtering through the base set owned by the plain shelf type."""

    shelf = RelatedFilter(BindingShelfFilter, field_name="shelf")

    class Meta:
        model = models.Book
        fields = {"title": ["exact"]}


class BindingBaseHidingBookFilter(FilterSet):
    """The reverse arrangement: the hiding shelf owns the base set."""

    shelf = RelatedFilter(BindingShelfFilter, field_name="shelf")

    class Meta:
        model = models.Book
        fields = {"title": ["exact"]}


class BindingSubPlainBookFilter(FilterSet):
    """The reverse arrangement: the plain shelf owns the subclass."""

    shelf = RelatedFilter(BindingSubShelfFilter, field_name="shelf")

    class Meta:
        model = models.Book
        fields = {"title": ["exact"]}


class BindingUnwiredBookFilter(FilterSet):
    """Book filtering through an unwired subclass of a bound shelf set."""

    shelf = RelatedFilter(BindingUnwiredShelfFilter, field_name="shelf")

    class Meta:
        model = models.Book
        fields = {"title": ["exact"]}


class BindingLoneBookFilter(FilterSet):
    """Book filtering through the unrelated unwired shelf control."""

    shelf = RelatedFilter(BindingLoneShelfFilter, field_name="shelf")

    class Meta:
        model = models.Book
        fields = {"title": ["exact"]}
