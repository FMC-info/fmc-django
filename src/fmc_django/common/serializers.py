"""Serializer pieces shared by the projects: line endings of the texts and durations as HH:MM.

Texts received by the API with Unix line endings, for every ModelSerializer of the project.
A form with a file is sent in multipart, and the browser turns every new line of the texts into
CRLF (HTML standard); JSON keeps what the user wrote. Saved as they arrive, the same text would
change at every save and the audit log would show changes that are not there.

`HoursMinutesField` is the duration written as `HH:MM` (D48). It is declared by hand in the
serializer: `install_text_normalization()` does not touch the model's DurationFields.
"""

from datetime import timedelta

from django.core.exceptions import ObjectDoesNotExist
from django.db import models
from django.db.models import QuerySet
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers
from rest_framework.fields import empty, get_attribute

from fmc_django.common.durations import DurationParseError, format_duration, parse_duration, whole_minutes
from fmc_django.common.fields import EncryptedTextField


def normalize_newlines(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n")


class NormalizedCharField(serializers.CharField):
    """CharField that turns CRLF and CR into LF before the validators (max_length included)."""

    def to_internal_value(self, data):
        return normalize_newlines(super().to_internal_value(data))


class HoursMinutesField(serializers.CharField):
    """
    A duration as text `HH:MM` in and out, for a model DurationField:

        time_taken = HoursMinutesField(label=_("Duration"), help_text="HH:MM", max_value=timedelta(hours=24))
        overtime = HoursMinutesField(required=False, default="00:00", min_value=timedelta(0))

    - In: `HH:MM` only (hours with 1-5 digits, minutes 00-59, no sign); numbers, booleans and lists
      are errors. The value is a timedelta. An empty text is None with `allow_null=True`, otherwise
      the usual `blank` error.
    - Out: `HH:MM`, rounded to the minute, with a `-` for a negative duration; None stays null.
    - `min_value` and `max_value` are timedeltas and the messages show them as HH:MM. `max_length`,
      `min_length` and `allow_blank` are not accepted: their validators would measure a timedelta.
    - A saved value with seconds (1 h 19 min 48 s is shown as `01:20`) is kept as it is when the
      text sent is the one shown for it: saving a form without touching the duration changes nothing
      in the record and leaves no row in the audit log. It works on an update of a single record;
      with `many=True` or in a nested serializer the text is always parsed.
    - `default="00:00"` is converted to a timedelta by `get_default()`; `self.default` stays the
      text, which is what the project's metadata show as initial value.

    The class is a CharField so that OPTIONS says `string`. The model field stays a DurationField.
    """

    default_error_messages = {
        "format": _("Enter a duration as HH:MM, for example 02:30."),
        "minutes": _("Minutes must be between 00 and 59."),
        "max_value": _("Ensure this duration is not longer than {max_value}."),
        "min_value": _("Ensure this duration is not shorter than {min_value}."),
    }

    def __init__(self, *, min_value=None, max_value=None, **kwargs):
        for name in ("max_length", "min_length"):
            if name in kwargs:
                # I validatori di lunghezza di CharField farebbero len() su un timedelta.
                raise TypeError(f"HoursMinutesField does not take {name}: use min_value and max_value (timedelta).")
        if "allow_blank" in kwargs:
            raise TypeError("HoursMinutesField does not take allow_blank: use allow_null for an optional duration.")
        for name, limit in (("min_value", min_value), ("max_value", max_value)):
            if limit is not None and not isinstance(limit, timedelta):
                raise TypeError(f"HoursMinutesField {name} must be a timedelta.")
        default = kwargs.get("default")
        if isinstance(default, str):
            parse_duration(default)  # un default sbagliato si vede subito, non alla prima richiesta
        super().__init__(**kwargs)
        # Non sono attributi pubblici: i metadati di DRF leggono min_value e max_value e li
        # scriverebbero come timedelta, che il JSON rende come secondi in un testo.
        self._min_value = min_value
        self._max_value = max_value

    def get_default(self):
        value = super().get_default()
        # DRF non passa il default da to_internal_value: il testo va convertito qui.
        return parse_duration(value) if isinstance(value, str) else value

    def run_validation(self, data=empty):
        if self.allow_null and isinstance(data, str) and (not data or (self.trim_whitespace and not data.strip())):
            return None
        return super().run_validation(data)

    def to_internal_value(self, data):
        if not isinstance(data, str):
            self.fail("format")
        text = data.strip() if self.trim_whitespace else data
        stored = self._stored_value()
        if stored is not None and text == format_duration(stored, signed=True):
            # Il testo è quello mostrato per il valore salvato: i limiti valgono per ciò che si vede,
            # ma il valore resta com'è (secondi compresi).
            self._check_limits(timedelta(minutes=whole_minutes(stored)))
            return stored
        value = self._parse(text)
        self._check_limits(value)
        return value

    def to_representation(self, value):
        return format_duration(value, signed=True)

    def _parse(self, text):
        try:
            return parse_duration(text)
        except DurationParseError as exc:
            self.fail("minutes" if exc.minutes_out_of_range else "format")

    def _check_limits(self, value):
        if self._max_value is not None and value > self._max_value:
            self.fail("max_value", max_value=format_duration(self._max_value, signed=True))
        if self._min_value is not None and value < self._min_value:
            self.fail("min_value", min_value=format_duration(self._min_value, signed=True))

    def _stored_value(self):
        """The value saved in the record being updated, or None (create, many=True, nested, no value)."""
        instance = getattr(self.parent, "instance", None)
        if instance is None or isinstance(instance, list | tuple | set | QuerySet):
            return None
        try:
            value = get_attribute(instance, self.source_attrs)
        except (AttributeError, KeyError, TypeError, ObjectDoesNotExist):
            return None
        return value if isinstance(value, timedelta) else None


def install_text_normalization():
    """Map the text model fields to NormalizedCharField in DRF's ModelSerializer.

    Called by the ready() of every app of the package: idempotent. The mapping follows the class
    hierarchy, so the translated fields of modeltranslation get it too. Secrets stay as sent: the
    encrypted field keeps DRF's plain CharField. Fields declared by hand in a serializer
    (`serializers.CharField(...)`) do not change.
    """
    mapping = serializers.ModelSerializer.serializer_field_mapping
    mapping[models.CharField] = NormalizedCharField
    mapping[models.TextField] = NormalizedCharField
    mapping[EncryptedTextField] = serializers.CharField
