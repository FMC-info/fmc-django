"""Validators of common.validators: uploads, passwords, generic codes and the Italian ones."""

import re
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings
from django.utils import timezone, translation
from PIL import Image
from reportlab.pdfgen.canvas import Canvas

from fmc_django.common import validators
from fmc_django.common.validators import (
    GOOGLE_MAPS_EMBED_PREFIX,
    AspectRatioValidator,
    FileTypeValidator,
    LowercasePasswordValidator,
    MaxUploadSizeValidator,
    NumericPasswordValidator,
    SpecialCharactersPasswordValidator,
    UppercasePasswordValidator,
    italian_vat_check_digit,
    validate_country_code,
    validate_date_not_future,
    validate_digits_only,
    validate_google_maps_embed_url,
    validate_italian_phone,
    validate_italian_province,
    validate_italian_vat_number,
    validate_latitude,
    validate_longitude,
    validate_phone_international,
    validate_postal_code,
    validate_province_code,
    validate_sdi,
    validate_vat,
)
from tests.models import Document

MB = 1024 * 1024


class ValidatorTestCase(SimpleTestCase):
    def assertRefused(self, validator, value, code=None):
        with self.assertRaises(ValidationError, msg=repr(value)) as raised:
            validator(value)
        if code is not None:
            self.assertEqual(raised.exception.code, code, repr(value))

    def assertAccepted(self, validator, *values):
        for value in values:
            with self.subTest(value=value):
                validator(value)


class MaxUploadSizeValidatorTests(SimpleTestCase):
    def test_the_default_limit_is_5_mb(self):
        self.assertEqual(MaxUploadSizeValidator.limit_bytes(), 5 * MB)
        MaxUploadSizeValidator()(SimpleUploadedFile("a.bin", b"x" * 1024))

    def test_the_limit_is_read_at_every_check_from_the_setting(self):
        validator = MaxUploadSizeValidator()
        file = SimpleUploadedFile("a.bin", b"x" * (MB + 1))
        with override_settings(UPLOAD_MAX_SIZE_MB=1):
            self.assertEqual(validator.limit_bytes(), MB)
            with self.assertRaises(ValidationError) as raised:
                validator(file)
            self.assertEqual(raised.exception.code, "file_too_large")
            self.assertIn("1 MB", raised.exception.messages[0])
        with override_settings(UPLOAD_MAX_SIZE_MB=2):
            validator(file)

    def test_a_file_exactly_at_the_limit_passes(self):
        with override_settings(UPLOAD_MAX_SIZE_MB=1):
            MaxUploadSizeValidator()(SimpleUploadedFile("a.bin", b"x" * MB))

    def test_the_message_is_translated(self):
        with override_settings(UPLOAD_MAX_SIZE_MB=1), translation.override("it"):
            with self.assertRaises(ValidationError) as raised:
                MaxUploadSizeValidator()(SimpleUploadedFile("a.bin", b"x" * (MB + 1)))
        self.assertEqual(raised.exception.messages[0], "Il file è troppo grande: il limite è 1 MB.")

    def test_two_validators_are_equal_for_the_migrations(self):
        self.assertEqual(MaxUploadSizeValidator(), MaxUploadSizeValidator())
        self.assertEqual(len({MaxUploadSizeValidator(), MaxUploadSizeValidator()}), 1)


def image_file(width, height):
    buffer = BytesIO()
    Image.new("RGB", (width, height)).save(buffer, "PNG")
    buffer.seek(0)
    return buffer


class AspectRatioValidatorTests(SimpleTestCase):
    def test_the_right_ratio_passes_and_the_wrong_one_does_not(self):
        square = AspectRatioValidator(1, 1)
        square(image_file(100, 100))
        AspectRatioValidator(16, 9)(image_file(160, 90))
        with self.assertRaises(ValidationError) as raised:
            square(image_file(200, 100))
        self.assertEqual(raised.exception.code, "aspect_ratio")
        self.assertIn("1:1", raised.exception.messages[0])

    def test_the_tolerance(self):
        AspectRatioValidator(1, 1)(image_file(100, 101))
        with self.assertRaises(ValidationError):
            AspectRatioValidator(1, 1)(image_file(100, 103))
        AspectRatioValidator(1, 1, tolerance=0.1)(image_file(100, 105))

    def test_a_file_that_is_not_an_image_is_left_to_the_image_field(self):
        AspectRatioValidator(1, 1)(BytesIO(b"not an image"))

    def test_the_position_of_the_file_is_restored(self):
        file = image_file(100, 100)
        file.seek(7)
        AspectRatioValidator(1, 1)(file)
        self.assertEqual(file.tell(), 7)

    def test_ratio_and_equality(self):
        self.assertEqual(AspectRatioValidator(16, 9).ratio, 16 / 9)
        self.assertEqual(AspectRatioValidator(1, 1), AspectRatioValidator(1, 1))
        self.assertNotEqual(AspectRatioValidator(1, 1), AspectRatioValidator(4, 3))
        self.assertEqual(len({AspectRatioValidator(1, 1), AspectRatioValidator(1, 1)}), 1)


def real_pdf():
    buffer = BytesIO()
    pdf = Canvas(buffer)
    pdf.drawString(72, 720, "Invoice")
    pdf.save()
    return buffer.getvalue()


def real_image(image_format):
    buffer = BytesIO()
    Image.new("RGB", (4, 4)).save(buffer, image_format)
    return buffer.getvalue()


class FileTypeValidatorTests(SimpleTestCase):
    def upload(self, name, content, content_type="application/octet-stream"):
        return SimpleUploadedFile(name, content, content_type=content_type)

    def assertRefused(self, validator, file, code):
        with self.assertRaises(ValidationError) as raised:
            validator(file)
        self.assertEqual(raised.exception.code, code)
        self.assertEqual(file.tell(), 0)

    def test_a_real_file_of_each_type_is_accepted(self):
        validator = FileTypeValidator(["pdf", "png", "jpeg", "webp"])
        for name, content, content_type in (
            ("a.pdf", real_pdf(), "application/pdf"),
            ("a.png", real_image("PNG"), "image/png"),
            ("a.jpg", real_image("JPEG"), "image/jpeg"),
            ("A.JPEG", real_image("JPEG"), "image/pjpeg"),
            ("a.webp", real_image("WEBP"), "image/webp"),
        ):
            with self.subTest(name=name):
                validator(self.upload(name, content, content_type))

    def test_a_name_that_says_pdf_with_another_content_is_refused(self):
        validator = FileTypeValidator(["pdf"])
        self.assertRefused(validator, self.upload("a.pdf", b"<html><script></script>", "application/pdf"), "file_type")

    def test_a_type_outside_the_list_is_refused(self):
        self.assertRefused(
            FileTypeValidator(["pdf"]), self.upload("a.png", real_image("PNG"), "image/png"), "file_type"
        )
        self.assertRefused(FileTypeValidator(["pdf"]), self.upload("a.pdf", b""), "file_type")

    def test_name_and_declared_type_must_match_the_content(self):
        validator = FileTypeValidator(["pdf", "png"])
        # Served by extension, a PDF named .html would be a page of the site.
        for name, content_type in (("a.html", "application/pdf"), ("a", ""), ("a.png", ""), ("a.pdf", "text/html")):
            with self.subTest(name=name, content_type=content_type):
                self.assertRefused(validator, self.upload(name, real_pdf(), content_type), "file_type_mismatch")

    def test_a_type_the_browser_does_not_know_is_accepted(self):
        for content_type in ("", "application/octet-stream"):
            with self.subTest(content_type=content_type):
                FileTypeValidator(["pdf"])(self.upload("a.pdf", real_pdf(), content_type))

    def test_the_pointer_goes_back_to_the_start(self):
        file = self.upload("a.pdf", real_pdf(), "application/pdf")
        file.seek(7)
        FileTypeValidator(["pdf"])(file)
        self.assertEqual(file.tell(), 0)

    def test_a_new_upload_of_a_model_field_keeps_its_declared_type(self):
        validator = FileTypeValidator(["pdf"])
        validator(Document(attachment=self.upload("a.pdf", real_pdf(), "application/pdf")).attachment)
        document = Document(attachment=self.upload("a.pdf", real_pdf(), "text/html"))
        with self.assertRaises(ValidationError) as raised:
            validator(document.attachment)
        self.assertEqual(raised.exception.code, "file_type_mismatch")

    def test_a_file_already_saved_is_not_opened(self):
        storage = Document._meta.get_field("attachment").storage
        with patch.object(storage, "open") as opened:
            # Missing from the storage, and of a type saved before the validator.
            for name in ("docs/missing.pdf", "docs/old.docx"):
                FileTypeValidator(["pdf"])(Document(attachment=name).attachment)
        opened.assert_not_called()

    def test_the_messages_are_translated(self):
        validator = FileTypeValidator(["pdf", "jpeg"])
        with translation.override("it"):
            for content, message in (
                (b"text", "Questo tipo di file non è ammesso. Tipi ammessi: PDF, JPEG."),
                (real_pdf(), "Il contenuto del file non corrisponde al nome o al tipo dichiarato."),
            ):
                with self.subTest(message=message), self.assertRaises(ValidationError) as raised:
                    validator(self.upload("a.jpg", content))
                self.assertEqual(raised.exception.messages, [message])

    def test_only_known_types_can_be_allowed(self):
        for allowed in ([], ["svg"], ["pdf", "html"], "pdf"):
            with self.subTest(allowed=allowed), self.assertRaises(ValueError):
                FileTypeValidator(allowed)

    def test_migrations_can_write_it_and_compare_it(self):
        path, args, kwargs = FileTypeValidator(["pdf", "png"]).deconstruct()
        self.assertEqual(
            (path, args, kwargs), ("fmc_django.common.validators.FileTypeValidator", (["pdf", "png"],), {})
        )
        self.assertEqual(FileTypeValidator(["pdf"]), FileTypeValidator(("pdf",)))
        self.assertNotEqual(FileTypeValidator(["pdf"]), FileTypeValidator(["png"]))
        self.assertEqual(len({FileTypeValidator(["pdf"]), FileTypeValidator(["pdf"])}), 1)


class PasswordValidatorTests(SimpleTestCase):
    def message(self, validator, password, language="en"):
        # Il testo è pigro: si legge dentro override, nella lingua richiesta.
        with translation.override(language):
            with self.assertRaises(ValidationError) as raised:
                validator.validate(password)
            return str(raised.exception.messages[0]), raised.exception.code

    def test_special_characters(self):
        validator = SpecialCharactersPasswordValidator()
        validator.validate("With-Special!123")
        text, code = self.message(validator, "NoSpecialChars123")
        self.assertTrue(text.startswith("This password does not contain any special character"))
        self.assertEqual(code, "password_no_special_characters")
        self.assertTrue(
            self.message(validator, "NoSpecialChars123", "it")[0].startswith(
                "La password non contiene nessun carattere speciale"
            )
        )
        with translation.override("it"):
            self.assertIn("almeno uno dei seguenti caratteri speciali", str(validator.get_help_text()))

    def test_uppercase_lowercase_and_numbers_with_the_count_in_the_message(self):
        cases = (
            (UppercasePasswordValidator, "lowercase1", "uppercase", "maiuscoli", "password_no_enough_uppercase"),
            (LowercasePasswordValidator, "UPPERCASE1", "lowercase", "minuscoli", "password_no_enough_lowercase"),
            (NumericPasswordValidator, "NoDigitsHere", "numbers", "numeri", "password_no_enough_numeric"),
        )
        for cls, bad, word, italian_word, expected_code in cases:
            with self.subTest(validator=cls.__name__):
                validator = cls(min_count=2)
                text, code = self.message(validator, bad)
                self.assertIn("at least 2", text)
                self.assertIn(word, text)
                self.assertNotIn("%", text)  # il segnaposto è stato riempito
                self.assertEqual(code, expected_code)
                self.assertIn("almeno 2", self.message(validator, bad, "it")[0])
                with translation.override("it"):
                    self.assertIn(italian_word, str(validator.get_help_text()))

    def test_singular_and_plural_in_both_languages(self):
        english = "The password must contain at least "
        italian = "La password deve contenere almeno "
        cases = (
            (UppercasePasswordValidator, "", "uppercase character", "carattere maiuscolo", "caratteri maiuscoli"),
            (LowercasePasswordValidator, "", "lowercase character", "carattere minuscolo", "caratteri minuscoli"),
            (NumericPasswordValidator, "", "number", "numero", "numeri"),
        )
        for cls, bad, noun, italian_singular, italian_plural in cases:
            expected = (
                (1, "en", f"{english}1 {noun}."),
                (2, "en", f"{english}2 {noun}s."),
                (1, "it", f"{italian}1 {italian_singular}."),
                (2, "it", f"{italian}2 {italian_plural}."),
            )
            for count, language, text in expected:
                with self.subTest(validator=cls.__name__, count=count, language=language):
                    validator = cls(min_count=count)
                    self.assertEqual(self.message(validator, bad, language)[0], text)
                    with translation.override(language):
                        self.assertEqual(str(validator.get_help_text()), text)

    def test_good_passwords_pass_with_the_default_count(self):
        for cls in (UppercasePasswordValidator, LowercasePasswordValidator, NumericPasswordValidator):
            cls().validate("Abc123")

    def test_the_count_is_enforced(self):
        with self.assertRaises(ValidationError):
            UppercasePasswordValidator(min_count=2).validate("Abcdef")
        UppercasePasswordValidator(min_count=2).validate("ABcdef")

    def test_help_text_has_the_count_as_a_number(self):
        self.assertEqual(
            str(UppercasePasswordValidator(min_count=3).get_help_text()),
            "The password must contain at least 3 uppercase characters.",
        )


class GenericCodeValidatorTests(ValidatorTestCase):
    def test_sdi(self):
        self.assertAccepted(validate_sdi, "ABCDEFG", "0000000")
        for value in ("", "ABCDEF", "ABCDEFGH"):
            self.assertRefused(validate_sdi, value)

    def test_vat_keeps_its_shape_check(self):
        # Solo la forma (due lettere e 11 cifre): non controlla la cifra della partita IVA italiana.
        self.assertAccepted(validate_vat, "IT12345678903", "IT12345678900", "DE12345678901")
        for value in ("IT1234567890", "1T12345678903", "IT1234567890A"):
            self.assertRefused(validate_vat, value)

    def test_vat_accepts_ascii_characters_only(self):
        # 13 caratteri in ogni caso: cambia solo l'alfabeto (cifre arabo-indiche, lettere cirilliche e accentate).
        arabic_digits = "٠١٢٣٤٥٦٧٨٩٠"
        self.assertEqual(len(arabic_digits), 11)
        for value in (f"IT{arabic_digits}", "IT1234567890١", "ИТ12345678903", "ÀB12345678903", "ßÀ12345678903"):
            with self.subTest(value=value):
                self.assertEqual(len(value), 13)
                self.assertRefused(validate_vat, value)

    def test_digits_only_accepts_ascii_digits_only(self):
        self.assertAccepted(validate_digits_only, "0123456789", "39")
        for value in ("", "+39123", "12 34", "12.5", "١٢٣"):
            self.assertRefused(validate_digits_only, value)

    def test_latitude_and_longitude(self):
        self.assertAccepted(validate_latitude, -90, 0, 90, 45.46)
        self.assertAccepted(validate_longitude, -180, 0, 180, 9.19)
        for value in (-90.01, 91):
            self.assertRefused(validate_latitude, value)
        for value in (-180.5, 181):
            self.assertRefused(validate_longitude, value)

    def test_country_code(self):
        self.assertAccepted(validate_country_code, "IT", "DE")
        for value in ("it", "I", "ITA", "I1", "ÌT", ""):
            self.assertRefused(validate_country_code, value)

    def test_province_code_of_any_case_but_two_letters(self):
        self.assertAccepted(validate_province_code, "MB", "mb", "XX")
        for value in ("M", "MBX", "M1", "ÀB", ""):
            self.assertRefused(validate_province_code, value)

    def test_google_maps_embed_url(self):
        self.assertAccepted(
            validate_google_maps_embed_url,
            "",
            GOOGLE_MAPS_EMBED_PREFIX,
            f"{GOOGLE_MAPS_EMBED_PREFIX}?pb=!1m18",
        )
        for value in (
            "https://www.google.com/maps/place/x",
            f"{GOOGLE_MAPS_EMBED_PREFIX}x",
            "https://evil.example/maps/embed",
        ):
            self.assertRefused(validate_google_maps_embed_url, value)
        with self.assertRaises(ValidationError) as raised:
            validate_google_maps_embed_url("https://example.com")
        self.assertIn(GOOGLE_MAPS_EMBED_PREFIX, raised.exception.messages[0])

    def test_international_phone(self):
        self.assertAccepted(
            validate_phone_international, "+39 02 1234567", "+1 555-123-4567", "0212345678", "(02) 123.4567"
        )
        for value in ("123", "phone", "+39 02 123 abc", "1" * 26):
            self.assertRefused(validate_phone_international, value)


class ItalianPhoneTests(ValidatorTestCase):
    def test_valid_numbers(self):
        self.assertAccepted(validate_italian_phone, "+39 0212345678", "+390212345678", "+39 3331234567")

    def test_invalid_numbers_with_their_code(self):
        for value in (
            "0212345678",  # senza prefisso
            "+39 021234567",  # nove cifre
            "+39 02123456789",  # undici cifre
            "+39  0212345678",  # due spazi
            "+39\t0212345678",
            "+39 0212345678\n",  # a capo finale
            " +39 0212345678",
            "+39 02123456a8",
            "+39 ٠٢١٢٣٤٥٦٧٨",  # cifre di un altro alfabeto
            "+44 0212345678",
            "",
        ):
            with self.subTest(value=value):
                self.assertRefused(validate_italian_phone, value, "invalid_italian_phone")

    def test_the_message_is_the_one_of_the_projects(self):
        with self.assertRaises(ValidationError) as raised:
            validate_italian_phone("12")
        self.assertEqual(raised.exception.messages, ["The telephone number must be in the format: +391234567890."])


class PostalCodeTests(ValidatorTestCase):
    def test_five_digits(self):
        self.assertAccepted(validate_postal_code, "20121", "00100", "98100")

    def test_everything_else_is_refused_with_its_code(self):
        for value in ("2012", "201211", "2012a", "٢٠١٢١", "20121\n", " 20121", "20 121", ""):
            with self.subTest(value=value):
                self.assertRefused(validate_postal_code, value, "invalid_postal_code")


class ItalianVatNumberTests(ValidatorTestCase):
    def test_the_check_digit_of_known_numbers(self):
        self.assertEqual(italian_vat_check_digit("1234567890"), 3)
        self.assertEqual(italian_vat_check_digit("0123456789"), 7)

    def test_valid_numbers_with_or_without_the_prefix(self):
        self.assertAccepted(
            validate_italian_vat_number,
            "12345678903",
            "IT12345678903",
            "it12345678903",
            "01234567897",
            "IT01234567897",
        )

    def test_exactly_one_check_digit_is_right(self):
        accepted = []
        for digit in range(10):
            try:
                validate_italian_vat_number(f"1234567890{digit}")
            except ValidationError:
                continue
            accepted.append(digit)
        self.assertEqual(accepted, [3])

    def test_a_wrong_check_digit_has_its_code(self):
        for value in ("12345678900", "IT12345678901", "01234567890"):
            with self.subTest(value=value):
                self.assertRefused(validate_italian_vat_number, value, "vat_number_check_digit")

    def test_a_wrong_shape_has_its_code(self):
        for value in (
            "",
            "1234567890",
            "123456789030",
            "ABC45678903",
            "IT 12345678903",
            "ITIT12345678903",
            "DE12345678903",
            "12345678903\n",
            "٠١٢٣٤٥٦٧٨٩٠٣",
            "1234567890A",
        ):
            with self.subTest(value=value):
                self.assertRefused(validate_italian_vat_number, value, "invalid_vat_number")

    def test_a_swapped_pair_of_digits_is_caught(self):
        self.assertRefused(validate_italian_vat_number, "21345678903", "vat_number_check_digit")

    def test_the_messages_are_translated(self):
        for value, english, italian in (
            (
                "123",
                "Enter a valid Italian VAT number: 11 digits, optionally preceded by IT.",
                "Inserisci una partita IVA valida: 11 cifre, con IT facoltativo davanti.",
            ),
            (
                "12345678900",
                "The check digit of the Italian VAT number is wrong.",
                "La cifra di controllo della partita IVA non è corretta.",
            ),
        ):
            for language, message in (("en", english), ("it", italian)):
                with self.subTest(value=value, language=language), translation.override(language):
                    with self.assertRaises(ValidationError) as raised:
                        validate_italian_vat_number(value)
                    self.assertEqual(raised.exception.messages, [message])


class RemovedItalianNamesTests(SimpleTestCase):
    def test_the_old_names_cannot_be_imported(self):
        for name in ("validate_partita_iva", "partita_iva_check_digit"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(validators, name))

    def test_the_old_names_and_codes_are_nowhere_in_the_package(self):
        package = Path(validators.__file__).parents[1]
        # The Italian translation «partita IVA», with a space, is not a name.
        old = re.compile(rb"partita_?iva_|_partita_?iva|partitaiva", re.IGNORECASE)
        files = [path for path in package.rglob("*") if path.suffix in (".py", ".po", ".mo")]
        self.assertIn(Path(validators.__file__), files)
        self.assertEqual([path.name for path in files if old.search(path.read_bytes())], [])


class ItalianProvinceTests(ValidatorTestCase):
    def test_codes_of_the_list_in_any_case(self):
        self.assertAccepted(validate_italian_province, "MI", "mi", "Mi", "RM", "SU")

    def test_everything_else_is_refused_with_its_code(self):
        for value in ("XX", "M", "MIL", "", "M1", "ß", "Milano", None, 12):
            with self.subTest(value=value):
                self.assertRefused(validate_italian_province, value, "invalid_italian_province")


class DateNotFutureTests(ValidatorTestCase):
    def test_today_and_the_past_pass_and_tomorrow_does_not(self):
        today = timezone.localdate()
        self.assertAccepted(validate_date_not_future, today, today - timedelta(days=1), date(1999, 12, 31))
        self.assertRefused(validate_date_not_future, today + timedelta(days=1), "date_in_future")

    def test_today_is_the_day_of_the_current_time_zone(self):
        # 23:30 UTC del 31 marzo: in Italia è già il 1 aprile, e il 1 aprile non è nel futuro.
        now = datetime(2026, 3, 31, 23, 30, tzinfo=UTC)
        with timezone.override("Europe/Rome"), patch("django.utils.timezone.now", return_value=now):
            validate_date_not_future(date(2026, 4, 1))
            self.assertRefused(validate_date_not_future, date(2026, 4, 2), "date_in_future")

    def test_a_datetime_counts_by_its_local_day(self):
        now = datetime(2026, 3, 31, 23, 30, tzinfo=UTC)
        with timezone.override("Europe/Rome"), patch("django.utils.timezone.now", return_value=now):
            validate_date_not_future(datetime(2026, 4, 1, 21, 59, tzinfo=UTC))  # 23:59 del 1 aprile in Italia
            self.assertRefused(validate_date_not_future, datetime(2026, 4, 1, 22, 0, tzinfo=UTC), "date_in_future")
            validate_date_not_future(datetime(2026, 4, 1, 0, 0))  # senza fuso: il giorno com'è scritto
            self.assertRefused(validate_date_not_future, datetime(2026, 4, 2, 0, 0), "date_in_future")

    def test_the_message_is_translated(self):
        with translation.override("it"):
            with self.assertRaises(ValidationError) as raised:
                validate_date_not_future(timezone.localdate() + timedelta(days=30))
            # Il testo è pigro: si legge dentro override.
            self.assertEqual(raised.exception.messages, ["La data non può essere nel futuro"])
