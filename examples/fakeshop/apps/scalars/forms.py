"""Consumer Django forms for the scalars app's live form-mutation surface.

Wraps ``MediaSpecimen`` (the spec-037 ``FileField`` / ``ImageField`` model) in a
``DjangoModelFormMutation`` so the spec-038 FORM path's ``ImageField -> Upload`` mapping
is earned over a LIVE multipart ``/graphql/`` request - the form-mutation twin of the
spec-037 model-path ``createMediaSpecimen`` upload. ``MediaSpecimen`` already carries an
``ImageField`` (so no model change / migration is needed) and a ``MediaSpecimenType`` for
the payload's ``node`` slot.

``ScalarSpecimenTemporalForm`` is the ``ModelForm`` half of the temporal write surface:
the ``occurred_at`` / ``occurred_time`` columns written through Django's own
``DateTimeField`` / ``TimeField`` form fields, so a value those fields clean but the
database cannot store is refused over a live request. ``ScalarSpecimenSplitStampForm``
writes ``occurred_at`` through Django's ``SplitDateTimeField`` (the admin's form field for a
``DateTimeField``), whose ``SplitDateTimeWidget`` reads a date key and a time key, and
``PrefixedScalarSpecimenSplitStampForm`` reads them under the prefix ``specimen``.
``ScalarSpecimenDayInstantForm``'s ``clean_occurred_on`` answers the aware midnight UTC of
the date sent, which the ``DateField`` column stores as its date in the default time zone,
so a day whose midnight falls outside years 1..9999 there is refused over a live request.
``ScalarSpecimenLockedStampForm`` disables ``occurred_at``, ``occurred_time`` and
``external_id``, so an update writes ``label`` / ``occurred_on`` and keeps the stored instant,
microseconds included.
``as_posted_text`` re-encodes form data as the text a browser posts, the mapping the
``ViaPosted`` mutations' ``get_form_kwargs`` binds over both forms.

``NullableScalarSpecimenFlagForm`` writes the ``null=True`` ``flag`` column through a
checkbox, whose widget reads an absent or ``None`` value as ``False``, and the ``null=True``
``payload`` JSON and ``score`` float columns through a ``CharField``, which cleans ``None``
to ``""``, so an explicit ``null``, or a create omitting the field, is read as the form
field's own cleaning and stores ``NULL``. An update omitting a field keeps its column's
stored value, ``NULL`` included, where the form field's own cleaning would rewrite it (the
``label`` ``CharField``'s strip, the ``payload`` ``CharField``'s text of a JSON object or
list). Its ``payload`` input is the ``CharField``'s ``String``, not the column's ``JSON``.

``NullableScalarSpecimenJsonTextForm`` writes ``payload`` through ``JsonTextField``, a
``CharField`` reading JSON text: its ``clean`` parses the text sent and its
``prepare_value`` presents a value as its JSON text, as ``forms.JSONField``'s does. An update
omitting ``payload`` hands its ``clean`` the stored Python value, never that presentation: a
stored number or ``NULL`` cleans and is kept, while the text of a stored object, list or string
is no JSON text, so the update is refused as the field's ``invalid`` error.

``NullableScalarSpecimenJsonForm`` writes ``payload`` through the form field the ``JSONField``
builds itself, a ``forms.JSONField``, typed ``JSON``: each JSON value sent is bound as the
field's presentation of it, its JSON text, which the field parses back, so a JSON string is
stored as that string, never as the JSON value its text spells.

``UniqueScalarSpecimenForm`` writes ``UniqueScalarSpecimen``, whose temporal and decimal
columns are each under a uniqueness rule the form's ``validate_unique()`` /
``validate_constraints()`` binds in a query inside ``is_valid()``: a value the database cannot
store is refused as the field's error before that query runs.

``DatedEntrySpecimenForm`` writes ``DatedEntrySpecimen``, whose text columns are each under one
of Django's date checks against ``published_at``, which the form's ``validate_unique()`` runs
inside ``is_valid()``, and whose ``span`` text Django's ``forms.DurationField`` parses.
"""

from __future__ import annotations

import datetime
import json
from collections.abc import Callable
from typing import TYPE_CHECKING

from django import forms
from django.core.exceptions import ValidationError
from django.http import QueryDict
from typing_extensions import override

from apps.scalars import models

if TYPE_CHECKING:
    from collections.abc import Mapping


class MediaSpecimenImageForm(forms.ModelForm[models.MediaSpecimen]):
    """A ``MediaSpecimen`` ``ModelForm`` carrying the ``image`` ``ImageField``.

    For the spec's named ``ImageField -> Upload`` case over the FORM path: the converter
    maps ``image`` to the ``Upload`` scalar, the resolver routes the upload into the bound
    form's ``files=``, and the bound ``ImageField`` validates it as a real image (Pillow),
    so the live test asserts the stored image AND its dimensions (the products
    ``FileField`` form test skips dimensions). ``attachment`` is intentionally NOT a form
    field, so it is excluded from ``full_clean`` and a single-image create is reachable.
    """

    class Meta:
        model = models.MediaSpecimen
        fields = ("label", "image")


class ScalarSpecimenTemporalForm(forms.ModelForm[models.ScalarSpecimen]):
    """A ``ScalarSpecimen`` ``ModelForm`` over the required columns, temporal ones included.

    Django's form fields parse a datetime or time and range-check nothing past what Python
    holds, so an aware ``occurred_at`` whose UTC projection leaves years 1..9999, or an
    aware ``occurred_time`` on SQLite, is a valid form the database cannot store; the
    mutation answers it as the field's ``invalid`` error before the save.
    """

    class Meta:
        model = models.ScalarSpecimen
        fields = (
            "label",
            "occurred_on",
            "occurred_at",
            "occurred_time",
            "external_id",
        )


class ScalarSpecimenSplitStampForm(ScalarSpecimenTemporalForm):
    """``ScalarSpecimenTemporalForm`` with ``occurred_at`` split into a date box and a time box.

    ``SplitDateTimeField``'s ``SplitDateTimeWidget`` reads ``occurred_at_0`` (the date) and
    ``occurred_at_1`` (the time), so the package binds the datetime sent under those keys,
    split by the widget's own ``decompress``.
    """

    occurred_at = forms.SplitDateTimeField()


class ScalarSpecimenDayInstantForm(ScalarSpecimenTemporalForm):
    """``ScalarSpecimenTemporalForm`` keeping ``occurred_on`` as the instant its day starts in UTC.

    ``clean_occurred_on`` answers the aware midnight UTC of the date sent, which the
    ``DateField`` column stores as its date in the default time zone (``TIME_ZONE``). Under a
    zone behind UTC the midnight of ``0001-01-01`` falls in year 0 there, a value the
    database cannot represent: the mutation answers the field's ``invalid`` error.
    """

    def clean_occurred_on(self) -> datetime.datetime:
        """Answer the aware midnight UTC of the date sent."""
        day: object = self.cleaned_data.get("occurred_on")
        if not isinstance(day, datetime.date):
            # Django runs ``clean_occurred_on`` only once the field cleaned to a date.
            raise TypeError(f"expected the cleaned date, got {type(day).__name__}")
        return datetime.datetime.combine(day, datetime.time.min, tzinfo=datetime.timezone.utc)


class ScalarSpecimenLockedStampForm(ScalarSpecimenTemporalForm):
    """``ScalarSpecimenTemporalForm`` with ``occurred_at``, ``occurred_time`` and ``external_id`` disabled.

    Django cleans a disabled field's initial, the stored value, and ignores any value bound
    for it. The ``DateTimeInput`` / ``TimeInput`` of ``occurred_at`` / ``occurred_time``
    present that initial with its microseconds zeroed, so the form field's own cleaning of
    a stored instant drops them; an update keeps each stored value as stored, whether the
    input omits the field or sends a value Django ignores.
    """

    occurred_at = forms.DateTimeField(disabled=True)
    occurred_time = forms.TimeField(disabled=True)
    external_id = forms.UUIDField(disabled=True)


class PrefixedScalarSpecimenSplitStampForm(ScalarSpecimenSplitStampForm):
    """``ScalarSpecimenSplitStampForm`` under the class-level prefix ``specimen``."""

    prefix = "specimen"


def as_posted_text(data: Mapping[str, object]) -> QueryDict:
    """Re-encode form data as the immutable ``QueryDict`` an HTML form post binds.

    Each value becomes its text, as a browser posts it: a ``datetime`` its ``str()``.
    """
    query = QueryDict(mutable=True)
    for key, value in data.items():
        query[key] = str(value)
    return QueryDict(query.urlencode())


class NullableScalarSpecimenFlagForm(forms.ModelForm[models.NullableScalarSpecimen]):
    """A ``NullableScalarSpecimen`` ``ModelForm`` writing ``flag`` through a checkbox.

    ``flag`` is a ``BooleanField(null=True)``, whose own form field is a
    ``NullBooleanField``; the declared ``BooleanField(required=False)`` is a checkbox
    instead, whose ``CheckboxInput`` reads an explicit ``null`` or an absent key as
    ``False``. ``payload`` is a ``JSONField(null=True)`` written through a declared
    ``CharField(required=False)``, which cleans an explicit ``null`` to ``""``, a JSON string
    the column would store, and ``score`` a ``FloatField(null=True)`` written through one
    too, whose ``""`` the column cannot store (its input stays ``Float``, the column's). The
    ``payload`` input is the ``CharField``'s ``String``, not the column's ``JSON``: the column
    stores the text the field cleans as a JSON string, so an object sent would be stored as
    its Python text. The mutation stores ``NULL`` for an explicit ``null`` or a create omitting
    the field, while a value sent is written as sent and an update omitting one keeps its
    stored value as stored.
    """

    flag = forms.BooleanField(required=False)
    payload = forms.CharField(required=False)
    score = forms.CharField(required=False)

    class Meta:
        model = models.NullableScalarSpecimen
        fields = (
            "label",
            "flag",
            "payload",
            "score",
        )


#: ``json.loads`` and ``CharField.clean`` typed as the ``object`` each returns.
_loads: Callable[[str], object] = json.loads
_clean_text: Callable[[forms.CharField, object], object] = forms.CharField.clean


class JsonTextField(forms.CharField):
    """A ``CharField`` reading JSON text: the value is the JSON value the text spells.

    ``clean`` parses the text the ``CharField`` cleans (empty text is ``None``) and refuses
    text that is no JSON as the field's ``invalid`` error; ``prepare_value`` presents a value
    as its JSON text, the text an HTML form posts back for an unchanged field.
    """

    @override
    def clean(self, value: object) -> object:
        text = _clean_text(self, value)
        if not isinstance(text, str) or not text:
            return None
        try:
            return _loads(text)
        except json.JSONDecodeError as error:
            raise ValidationError("Enter valid JSON text.", code="invalid") from error

    @override
    def prepare_value(self, value: object) -> object:
        return json.dumps(value)


class NullableScalarSpecimenJsonTextForm(forms.ModelForm[models.NullableScalarSpecimen]):
    """A ``NullableScalarSpecimen`` ``ModelForm`` writing the JSON column ``payload`` as JSON text.

    ``payload`` is the ``JsonTextField``'s ``String``: the text sent is parsed and its JSON
    value stored. An update omitting ``payload`` cleans the stored Python value, which keeps a
    stored number or ``NULL`` and refuses a stored object, list or string as the field's
    ``invalid`` error.
    """

    payload = JsonTextField(required=False)

    class Meta:
        model = models.NullableScalarSpecimen
        fields = ("label", "payload")


class NullableScalarSpecimenJsonForm(forms.ModelForm[models.NullableScalarSpecimen]):
    """A ``NullableScalarSpecimen`` ``ModelForm`` writing ``payload`` through its own ``forms.JSONField``.

    ``payload`` declares no form field, so the ``ModelForm`` builds the ``JSONField``'s own,
    a ``forms.JSONField(required=False)``, whose input keeps the column's ``JSON``.
    """

    class Meta:
        model = models.NullableScalarSpecimen
        fields = ("label", "payload")


class UniqueScalarSpecimenForm(forms.ModelForm[models.UniqueScalarSpecimen]):
    """A ``UniqueScalarSpecimen`` ``ModelForm`` over every column, each under a uniqueness rule.

    Django's form fields clean an aware time, an aware datetime under ``USE_TZ = False`` and,
    on PostgreSQL, a zero whose exponent ``numeric`` refuses; the form's uniqueness checks would
    bind each in a query. The mutation answers each as the field's ``invalid`` error first.
    """

    class Meta:
        model = models.UniqueScalarSpecimen
        fields = (
            "label",
            "opened_time",
            "opened_at",
            "amount",
            "active",
        )


class DatedEntrySpecimenForm(forms.ModelForm[models.DatedEntrySpecimen]):
    """A ``DatedEntrySpecimen`` ``ModelForm`` over every column.

    ``validate_unique()`` runs the ``slug`` / ``edition`` / ``issue`` date checks against
    ``published_at`` inside ``is_valid()``; ``span`` is cleaned by ``forms.DurationField``,
    which refuses text past ``timedelta``'s range with its ``overflow`` error.
    """

    class Meta:
        model = models.DatedEntrySpecimen
        fields = (
            "slug",
            "edition",
            "issue",
            "published_at",
            "span",
        )
