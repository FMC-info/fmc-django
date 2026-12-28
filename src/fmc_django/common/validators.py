"""Validators shared by the projects: uploads, passwords, codes and Italian data.

The Italian ones (`validate_italian_phone`, `validate_postal_code`, `validate_italian_vat_number`,
`validate_italian_province`, `validate_date_not_future`) raise with an explicit `code`. The generic ones
(`validate_vat`, `validate_sdi`...) keep the behaviour the projects already have.
"""

import os
import re
from datetime import date, datetime
from typing import NamedTuple

from django.contrib.auth import password_validation
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.deconstruct import deconstructible
from django.utils.translation import gettext_lazy as _

# D23: aliased on purpose, makemessages must not copy a msgid of Django into the package catalog.
from django.utils.translation import ngettext as django_ngettext
from django.utils.translation import ngettext_lazy

from fmc_django.common.provinces import PROVINCE_CODES
from fmc_django.common.settings import fmc_setting


@deconstructible
class MaxUploadSizeValidator:
    """Reject uploaded files heavier than the setting UPLOAD_MAX_SIZE_MB (default 5)."""

    # Il limite si legge a ogni controllo: la migrazione non fissa il numero e il .env lo cambia
    # con un riavvio. I metadati OPTIONS lo espongono al form (common/metadata.py).

    @staticmethod
    def limit_mb():
        return fmc_setting("UPLOAD_MAX_SIZE_MB")

    @classmethod
    def limit_bytes(cls):
        return cls.limit_mb() * 1024 * 1024

    def __call__(self, file):
        if file.size > self.limit_bytes():
            raise ValidationError(
                _("The file is too large: the limit is %(size)s MB.") % {"size": self.limit_mb()},
                code="file_too_large",
            )

    def __eq__(self, other):
        return isinstance(other, MaxUploadSizeValidator)

    def __hash__(self):
        return hash(type(self))


class _FileType(NamedTuple):
    label: str
    extensions: tuple[str, ...]
    # What a browser may declare for it.
    mime_types: tuple[str, ...]
    # (offset, bytes) that the content must have.
    signature: tuple[tuple[int, bytes], ...]


# D59: only types the browser does not run; never add HTML, SVG or XML.
_FILE_TYPES = {
    "pdf": _FileType("PDF", ("pdf",), ("application/pdf", "application/x-pdf"), ((0, b"%PDF-"),)),
    "png": _FileType("PNG", ("png",), ("image/png", "image/x-png"), ((0, b"\x89PNG\r\n\x1a\n"),)),
    "jpeg": _FileType("JPEG", ("jpg", "jpeg"), ("image/jpeg", "image/pjpeg", "image/jpg"), ((0, b"\xff\xd8\xff"),)),
    "webp": _FileType("WebP", ("webp",), ("image/webp",), ((0, b"RIFF"), (8, b"WEBP"))),
}


@deconstructible
class FileTypeValidator:
    """
    Reject a file that is not of one of the allowed types (D59): `FileTypeValidator(["pdf", "jpeg"])`,
    among `pdf`, `png`, `jpeg` and `webp`. The first bytes of the content say what the file is; the
    extension of its name, and the type declared by who sends it when there is one, must say the same:
    the web server answers by extension. It does not read the rest of the file, so it does not say that
    the file is whole or harmless. A file already saved in the storage is not checked again.
    """

    def __init__(self, allowed):
        self.allowed = tuple(allowed)
        unknown = [kind for kind in self.allowed if kind not in _FILE_TYPES]
        if unknown or not self.allowed:
            raise ValueError(f"FileTypeValidator takes a list of {', '.join(_FILE_TYPES)}, not {allowed!r}")

    @property
    def extensions(self):
        """The accepted extensions, for `accept` in the metadata of the form."""
        return [extension for kind in self.allowed for extension in _FILE_TYPES[kind].extensions]

    def __call__(self, file):
        # D59: a saved file is not opened: a missing or older one would make its record impossible to save.
        if getattr(file, "_committed", False):
            return
        file.seek(0)
        head = file.read(16)
        file.seek(0)
        found = next(
            (
                file_type
                for file_type in (_FILE_TYPES[kind] for kind in self.allowed)
                if all(head[offset : offset + len(value)] == value for offset, value in file_type.signature)
            ),
            None,
        )
        if found is None:
            types = ", ".join(_FILE_TYPES[kind].label for kind in self.allowed)
            raise ValidationError(
                _("This type of file is not allowed. Allowed types: %(types)s.") % {"types": types},
                code="file_type",
            )
        extension = os.path.splitext(file.name or "")[1].lstrip(".").lower()
        # A FieldFile with a new upload keeps the declared type on the upload itself.
        declared = getattr(file, "content_type", None) or getattr(getattr(file, "_file", None), "content_type", None)
        declared = (declared or "").split(";")[0].strip().lower()
        # D59: «application/octet-stream» is what a browser sends when it does not know the type.
        if extension not in found.extensions or declared not in ("", "application/octet-stream", *found.mime_types):
            raise ValidationError(
                _("The content of the file does not match its name or its declared type."),
                code="file_type_mismatch",
            )

    def __eq__(self, other):
        return isinstance(other, FileTypeValidator) and self.allowed == other.allowed

    def __hash__(self):
        return hash(self.allowed)


@deconstructible
class AspectRatioValidator:
    """
    Reject images whose width:height ratio differs from the required one by more than the
    tolerance. Nothing is cropped on the server: the user crops before uploading.

    It ignores the EXIF orientation (exact for 1:1 or for already straightened images) and
    leaves invalid files and decompression bombs to ImageField: do not use it alone outside
    an ImageField. It needs Pillow (the `images` extra of the package).
    """

    def __init__(self, width, height, tolerance=0.01):
        self.width = width
        self.height = height
        self.tolerance = tolerance

    @property
    def ratio(self):
        return self.width / self.height

    def __call__(self, file):
        # Pillow è un extra facoltativo: si importa qui, solo quando serve davvero.
        from PIL import Image

        # Pillow legge solo l'intestazione: l'immagine non si decodifica. Un file che non è
        # un'immagine non è affare di questo validatore: lo rifiuta già ImageField.
        position = file.tell() if hasattr(file, "tell") else None
        try:
            file.seek(0)
            with Image.open(file) as image:
                width, height = image.size
        except Exception:
            return
        finally:
            if position is not None:
                file.seek(position)
        if not width or not height:
            return
        if abs((width / height) / self.ratio - 1) > self.tolerance:
            raise ValidationError(
                _("The image must have a %(width)s:%(height)s aspect ratio.")
                % {"width": self.width, "height": self.height},
                code="aspect_ratio",
            )

    def __eq__(self, other):
        return isinstance(other, AspectRatioValidator) and (self.width, self.height, self.tolerance) == (
            other.width,
            other.height,
            other.tolerance,
        )

    def __hash__(self):
        return hash((self.width, self.height, self.tolerance))


class MinimumLengthValidator(password_validation.MinimumLengthValidator):
    """The one of Django, with an error message that its catalogues translate."""

    # validate() too: a Django without get_error_message() would keep its own untranslated text.
    def validate(self, password, user=None):
        try:
            super().validate(password, user)
        except ValidationError as error:
            raise ValidationError(self.get_error_message(), code=error.code, params=error.params) from None

    def get_error_message(self):
        # D23: Django looks up a msgid with "%d" that its catalogues do not have; this one they have.
        return django_ngettext(
            "This password is too short. It must contain at least %(min_length)d character.",
            "This password is too short. It must contain at least %(min_length)d characters.",
            self.min_length,
        ) % {"min_length": self.min_length}


class SpecialCharactersPasswordValidator:
    def validate(self, password, user=None):
        if not re.search(r'[!@#$%^&*(),.?":{}|<>]', password):
            raise ValidationError(
                _('This password does not contain any special character (!@#$%^&*(),.?":{}|<>).'),
                code="password_no_special_characters",
            )

    def get_help_text(self):
        return _('Your password must contain at least one of the following special characters. (!@#$%^&*(),.?":{}|<>)')


class UppercasePasswordValidator:
    def __init__(self, min_count=1):
        self.min_count = min_count

    def validate(self, password, user=None):
        uppercase_count = sum(1 for char in password if char.isupper())
        if uppercase_count < self.min_count:
            raise ValidationError(self.get_help_text(), code="password_no_enough_uppercase")

    def get_help_text(self):
        return ngettext_lazy(
            "The password must contain at least %(count)s uppercase character.",
            "The password must contain at least %(count)s uppercase characters.",
            "count",
        ) % {"count": self.min_count}


class LowercasePasswordValidator:
    def __init__(self, min_count=1):
        self.min_count = min_count

    def validate(self, password, user=None):
        lowercase_count = sum(1 for char in password if char.islower())
        if lowercase_count < self.min_count:
            raise ValidationError(self.get_help_text(), code="password_no_enough_lowercase")

    def get_help_text(self):
        return ngettext_lazy(
            "The password must contain at least %(count)s lowercase character.",
            "The password must contain at least %(count)s lowercase characters.",
            "count",
        ) % {"count": self.min_count}


class NumericPasswordValidator:
    def __init__(self, min_count=1):
        self.min_count = min_count

    def validate(self, password, user=None):
        numeric_count = sum(1 for char in password if char.isdigit())
        if numeric_count < self.min_count:
            raise ValidationError(self.get_help_text(), code="password_no_enough_numeric")

    def get_help_text(self):
        return ngettext_lazy(
            "The password must contain at least %(count)s number.",
            "The password must contain at least %(count)s numbers.",
            "count",
        ) % {"count": self.min_count}


# Validatori dei campi del modello


def validate_sdi(value):
    if len(value) != 7:
        raise ValidationError(_("The SDI code must be 7 characters long."))


def validate_vat(value):
    if len(value) != 13:
        raise ValidationError(_("The VAT code must be 13 characters long."))
    # Solo ASCII: isalpha() e isdigit() accettano anche lettere e cifre di altri alfabeti (٠١٢...).
    if not (value[:2].isascii() and value[:2].isalpha()):
        raise ValidationError(_("The first two characters must be letters representing the state."))
    if not (value[2:].isascii() and value[2:].isdigit()):
        raise ValidationError(_("The last 11 characters must be numbers."))


def validate_digits_only(value):
    # ASCII: str.isdigit() accetta anche cifre di altri alfabeti, che wa.me non capisce.
    if not (value.isascii() and value.isdigit()):
        raise ValidationError(_("Enter digits only, without spaces or the plus sign."))


def validate_latitude(value):
    if not -90 <= value <= 90:
        raise ValidationError(_("Latitude must be between -90 and 90."))


def validate_longitude(value):
    if not -180 <= value <= 180:
        raise ValidationError(_("Longitude must be between -180 and 180."))


def validate_country_code(value):
    if not (len(value) == 2 and value.isascii() and value.isalpha() and value.isupper()):
        raise ValidationError(_("Enter a two-letter uppercase country code (e.g. IT)."))


def validate_province_code(value):
    if not (len(value) == 2 and value.isascii() and value.isalpha()):
        raise ValidationError(_("Enter a two-letter province code (e.g. MB)."))


GOOGLE_MAPS_EMBED_PREFIX = "https://www.google.com/maps/embed"


def validate_google_maps_embed_url(value):
    # Il sito mette questo URL in un iframe: accettare un indirizzo qualsiasi vorrebbe dire
    # incorporare nel sito il contenuto di un altro dominio.
    if value and not (value == GOOGLE_MAPS_EMBED_PREFIX or value.startswith(f"{GOOGLE_MAPS_EMBED_PREFIX}?")):
        raise ValidationError(
            _(
                "This is not the Google Maps embed address. In Google Maps choose Share, then Embed a map, "
                'and copy only the address inside src="…": it starts with %(prefix)s.'
            )
            % {"prefix": GOOGLE_MAPS_EMBED_PREFIX}
        )


def validate_phone_international(value):
    pattern = r"^\+?[\d\s.\-()]{7,25}$"
    if not re.match(pattern, value):
        raise ValidationError(_("Enter a valid phone number (e.g. +39 02 1234567 or +1 555-123-4567)."))


# Validatori italiani

_ITALIAN_PHONE = re.compile(r"\+39 ?[0-9]{10}")
_POSTAL_CODE = re.compile(r"[0-9]{5}")
_ITALIAN_VAT_NUMBER = re.compile(r"(?:IT)?([0-9]{11})", re.IGNORECASE)


def validate_italian_phone(value):
    """`+39` and ten digits; the space after the prefix of the numbers saved before PhoneField is still accepted."""
    if not _ITALIAN_PHONE.fullmatch(value):
        raise ValidationError(
            _("The telephone number must be in the format: +391234567890."), code="invalid_italian_phone"
        )


def validate_postal_code(value):
    """The Italian postal code (CAP): five digits 0-9."""
    if not _POSTAL_CODE.fullmatch(value):
        raise ValidationError(_("Enter a valid postal code: five digits (e.g. 20121)."), code="invalid_postal_code")


def italian_vat_check_digit(first_ten: str) -> int:
    """The check digit of an Italian VAT number from its first ten digits (Luhn on the odd and even places)."""
    total = 0
    for index, char in enumerate(first_ten):
        digit = int(char)
        if index % 2:  # D49: even places counting from 1 are doubled, minus 9 above 9
            digit = digit * 2
            if digit > 9:
                digit -= 9
        total += digit
    return (10 - total % 10) % 10


def validate_italian_vat_number(value):
    """An Italian VAT number: 11 digits 0-9 with the right check digit, optionally preceded by `IT`.

    Unlike `validate_vat`, which only checks the shape of a VAT code of any state, this one checks the
    Italian rule, so a typing mistake is caught.
    """
    match = _ITALIAN_VAT_NUMBER.fullmatch(value)
    if match is None:
        raise ValidationError(
            _("Enter a valid Italian VAT number: 11 digits, optionally preceded by IT."), code="invalid_vat_number"
        )
    digits = match.group(1)
    if italian_vat_check_digit(digits[:10]) != int(digits[10]):
        raise ValidationError(_("The check digit of the Italian VAT number is wrong."), code="vat_number_check_digit")


def validate_italian_province(value):
    """A province code (sigla) of the list in `provinces.PROVINCES`, in upper or lower case."""
    # isascii(): upper() trasforma «ß» in «SS», che altrimenti passerebbe per la sigla di Sassari.
    if not (isinstance(value, str) and value.isascii() and value.upper() in PROVINCE_CODES):
        raise ValidationError(_("Enter a valid Italian province code (e.g. MI)."), code="invalid_italian_province")


def validate_date_not_future(value):
    """The date (or the day of the datetime) must not be after today in the current time zone."""
    if isinstance(value, datetime):
        value = timezone.localtime(value).date() if timezone.is_aware(value) else value.date()
    if isinstance(value, date) and value > timezone.localdate():
        raise ValidationError(_("The date cannot be in the future"), code="date_in_future")
