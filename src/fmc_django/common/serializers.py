"""Serializer pieces shared by the projects: line endings of the texts, durations as HH:MM, web addresses.

Texts received by the API with Unix line endings, for every ModelSerializer of the project.
A form with a file is sent in multipart, and the browser turns every new line of the texts into
CRLF (HTML standard); JSON keeps what the user wrote. Saved as they arrive, the same text would
change at every save and the audit log would show changes that are not there.

`HoursMinutesField` is the duration written as `HH:MM` (D48). It is declared by hand in the
serializer: `install_text_normalization()` does not touch the model's DurationFields.

`WebAddressField` is the field for a web address typed by a person: it accepts `www.example.com` as well
as `https://www.example.com`, so the form does not make people write a scheme they do not know.
`WebAddressFieldsMixin` makes a ModelSerializer use it for every `models.URLField`, keeping label,
help_text and validators of the model in the OPTIONS metadata. `GoogleMapsEmbedField` and `LinesField`
are the other two fields with a form of their own.

`PhoneField` removes the spaces of a phone number before the validators (D65), so the same number is always
saved the same way and nobody gets an error for a space; `PhoneFieldsMixin` uses it for the fields listed in
`Meta.phone_fields`. `AuditFieldsMixin` gives who and when of a record, read only (U40).
"""

import html
import re
import unicodedata
from datetime import timedelta

from django.core.exceptions import ObjectDoesNotExist
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import URLValidator
from django.db import models
from django.db.models import QuerySet
from django.utils.text import capfirst
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers
from rest_framework.fields import empty, get_attribute

from fmc_django.common.durations import DurationParseError, format_duration, parse_duration, whole_minutes
from fmc_django.common.fields import EncryptedTextField
from fmc_django.common.text import fold_text
from fmc_django.common.validators import validate_google_maps_embed_url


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


# Schema con "//" davanti (https://, ftp://): è sempre uno schema.
_SCHEME_WITH_SLASHES = re.compile(r"^([a-z][a-z0-9+.\-]*)://", re.IGNORECASE)
# Schema senza "//" (javascript:, mailto:, tel:, data:). "dominio:8080/percorso" non lo è: dopo i
# due punti c'è una porta, cioè solo cifre seguite da fine, "/", "?" o "#".
_SCHEME_WITHOUT_SLASHES = re.compile(r"^[a-z][a-z0-9+.\-]*:(?!\d+(?:[/?#]|$))", re.IGNORECASE)

_URL_VALIDATOR = URLValidator(schemes=["http", "https"])


class WebAddressField(serializers.URLField):
    """URL field that adds `https://` when the scheme is missing.

    Keeps `http://` and `https://`, refuses any other scheme (javascript:, ftp:, mailto:, tel:,
    data:), spaces and domains without a dot. Blank is allowed only where the model allows it.
    `max_length` is checked after the scheme is added, on the value that will be saved.
    """

    default_error_messages = {
        "invalid": _("Enter a valid web address (e.g. https://www.example.com)."),
        "scheme": _("Only http:// and https:// addresses are allowed."),
    }

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # Il validatore di DRF pretende lo schema: qui lo si controlla dopo averlo aggiunto.
        self.validators = [v for v in self.validators if not isinstance(v, URLValidator)]

    def prepare(self, value):
        """Hook for subclasses: the text already stripped, before the address is checked."""
        return value

    def to_internal_value(self, data):
        value = self.prepare(super().to_internal_value(data))  # CharField toglie gli spazi ai lati
        # Spazi e caratteri di controllo (tab, a capo, NUL) dentro l'indirizzo, e "\": i browser lo
        # trattano come "/" e "https://example.com\@evil.it" porterebbe a un altro dominio.
        if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value) or "\\" in value:
            self.fail("invalid")

        if value.startswith("//"):
            value = f"https:{value}"
        elif match := _SCHEME_WITH_SLASHES.match(value):
            if match.group(1).lower() not in ("http", "https"):
                self.fail("scheme")
            value = match.group(1).lower() + value[len(match.group(1)) :]
        elif _SCHEME_WITHOUT_SLASHES.match(value):
            self.fail("scheme")
        else:
            value = f"https://{value}"

        authority = value.split("://", 1)[1].split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        # Niente utente e password nell'indirizzo ("user:pass@host", e "info@dominio.it" scritto
        # al posto di un sito): confonde chi legge il link e serve a mascherare il vero dominio.
        if "@" in authority:
            self.fail("invalid")
        # Senza punto nel dominio (es. "localhost", "https://abc") non è un indirizzo del sito di qualcuno.
        if not authority.startswith("[") and "." not in authority.rsplit(":", 1)[0]:
            self.fail("invalid")
        try:
            _URL_VALIDATOR(value)
        except DjangoValidationError:
            self.fail("invalid")
        return value


# <iframe ... src="..." ...></iframe>, l'unico HTML ammesso nel campo della mappa
_IFRAME = re.compile(
    r"<iframe\b[^>]*?\ssrc\s*=\s*(?:\"([^\"]*)\"|'([^']*)')[^>]*>\s*(?:</iframe\s*>)?",
    re.IGNORECASE,
)


class GoogleMapsEmbedField(WebAddressField):
    """Address of an embedded Google map. Whoever pastes the whole `<iframe ...>` that Google
    gives gets its `src` (with `&amp;` read as `&`); any other HTML is refused with the message of
    the map validator, which says what to copy. The final address, the one that is saved, always goes
    through `validate_google_maps_embed_url`: an address of any other site is refused, with or
    without the iframe around it."""

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        # Il dominio si giudica sul valore finale (dopo l'estrazione del src e lo schema aggiunto), mai su
        # quello incollato: il sito mette questo indirizzo in un iframe.
        try:
            validate_google_maps_embed_url(value)
        except DjangoValidationError as error:
            raise serializers.ValidationError(error.messages) from error
        return value

    def prepare(self, value):
        if "<" not in value and ">" not in value:
            return value
        match = _IFRAME.fullmatch(value)
        if match is None:
            try:
                validate_google_maps_embed_url(value)
            except DjangoValidationError as error:
                raise serializers.ValidationError(error.messages) from error
            return value  # un indirizzo di Google con "<" o ">" nella query: lo giudicano i controlli
        return html.unescape(match.group(1) if match.group(1) is not None else match.group(2)).strip()


class LinesField(serializers.Field):
    """A list of names edited as text, one per line (metadata type `lines`).

    Reads a list (of strings, or of objects with a `name`) as the text and writes the text back as a
    list of names: lines are stripped, empty lines and repeated names (same name without regard to
    case, accents and spaces) are dropped, the order of the person is kept. The form can send an
    empty text: it means an empty list."""

    metadata_type = "lines"
    default_error_messages = {
        "invalid": _("Enter the text with one entry per line."),
        "too_many": _("Too many entries: at most {max_lines}."),
        "too_long": _("Each entry can have at most {max_length} characters."),
    }

    def __init__(self, *, max_lines=100, max_line_length=100, **kwargs):
        kwargs.setdefault("required", False)
        super().__init__(**kwargs)
        self.max_lines = max_lines
        self.max_line_length = max_line_length
        # In multipart il campo vuoto arriva come stringa vuota: senza questo DRF lo salterebbe.
        self.allow_blank = True

    def to_internal_value(self, data):
        if not isinstance(data, str):
            self.fail("invalid")
        # Un testo più lungo di così non può stare nei limiti nemmeno con righe vuote e spazi in abbondanza:
        # si rifiuta subito, senza scorrerlo.
        if len(data) > self.max_lines * (self.max_line_length + 2) * 2:
            self.fail("too_many", max_lines=self.max_lines)
        names, seen = [], set()
        for raw in data.splitlines():
            name = " ".join(raw.split())
            if not name:
                continue
            if len(name) > self.max_line_length:
                self.fail("too_long", max_length=self.max_line_length)
            # NUL e gli altri caratteri di controllo (e i surrogati) non sono testo: il database li rifiuta (500)
            if any(unicodedata.category(char) in ("Cc", "Cs") for char in name):
                self.fail("invalid")
            key = fold_text(name)
            if key in seen:
                continue
            seen.add(key)
            names.append(name)
            if len(names) > self.max_lines:
                self.fail("too_many", max_lines=self.max_lines)
        return names

    def to_representation(self, value):
        return "\n".join(item["name"] if isinstance(item, dict) else str(item) for item in value or [])


class WebAddressFieldsMixin:
    """ModelSerializer mixin: every `models.URLField` becomes a `WebAddressField`."""

    # Calcolato a ogni uso: install_text_normalization() cambia il mapping di ModelSerializer in ready(),
    # e una copia fatta all'import (se questo modulo arriva prima) perderebbe i suoi campi.
    @property
    def serializer_field_mapping(self):
        return {**super().serializer_field_mapping, models.URLField: WebAddressField}


class PhoneField(serializers.CharField):
    """Phone number saved without spaces: `+39 02 1234567` becomes `+39021234567` (D65).

    Removes every kind of space and the invisible marks of a copied number (Unicode category Cf) before all the
    checks, `blank` and `max_length` included. The other characters stay: the validators decide on them.
    """

    def run_validation(self, data=empty):
        if isinstance(data, str):
            data = "".join(char for char in data if not char.isspace() and unicodedata.category(char) != "Cf")
        return super().run_validation(data)


class PhoneFieldsMixin:
    """ModelSerializer mixin: the text fields named in `Meta.phone_fields` become a `PhoneField`, with the label,
    help_text, max_length and validators of the model."""

    def build_standard_field(self, field_name, model_field):
        field_class, field_kwargs = super().build_standard_field(field_name, model_field)
        if field_name in self._phone_fields() and issubclass(field_class, serializers.CharField):
            field_class = PhoneField
        return field_class, field_kwargs

    def get_fields(self):
        fields = super().get_fields()
        text = (models.CharField, models.TextField)
        columns = {field.name for field in self.Meta.model._meta.concrete_fields if isinstance(field, text)}
        # The columns written under another name: there the spaces would stay.
        columns -= {field.source for field in fields.values()}
        for name in self._phone_fields():
            # A wrong name would leave the spaces in the database without saying so; a subclass may have fewer fields.
            right = isinstance(fields[name], PhoneField) if name in fields else name in columns
            assert right, f"{type(self).__name__}.Meta.phone_fields: {name!r} is not a text field of this serializer."
        return fields

    def _phone_fields(self):
        return getattr(self.Meta, "phone_fields", ())


class AuditFieldsMixin:
    """ModelSerializer mixin: `created_by`, `created_at`, `updated_by`, `updated_at` in read only (U40).

    The users are the text of the record (`str()`), or null, and the dates ISO. Only the names listed in
    `Meta.fields` are in the output. A list needs `select_related("created_by", "updated_by")` in its queryset.
    """

    audit_fields = ("created_by", "created_at", "updated_by", "updated_at")

    def build_field(self, field_name, info, model_class, nested_depth):
        if field_name not in self.audit_fields:
            return super().build_field(field_name, info, model_class, nested_depth)
        label = capfirst(model_class._meta.get_field(field_name).verbose_name)
        if field_name in info.relations:
            return serializers.StringRelatedField, {"label": label}
        field_class, _kwargs = super().build_field(field_name, info, model_class, nested_depth)
        return field_class, {"label": label, "read_only": True}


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
