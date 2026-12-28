"""`password_validators()` and the MinimumLengthValidator of the package (D23)."""

from django.contrib.auth.password_validation import get_password_validators
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase
from django.utils import translation

from fmc_django.common.passwords import password_validators
from fmc_django.common.validators import MinimumLengthValidator

DJANGO = "django.contrib.auth.password_validation"
PACKAGE = "fmc_django.common.validators"
COMPOSITION = (
    "SpecialCharactersPasswordValidator",
    "UppercasePasswordValidator",
    "LowercasePasswordValidator",
    "NumericPasswordValidator",
)


class PasswordValidatorsListTests(SimpleTestCase):
    def test_the_default_is_the_four_validators_of_django_with_12_characters(self):
        self.assertEqual(
            password_validators(),
            [
                {"NAME": f"{DJANGO}.UserAttributeSimilarityValidator"},
                {"NAME": f"{PACKAGE}.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
                {"NAME": f"{DJANGO}.CommonPasswordValidator"},
                {"NAME": f"{DJANGO}.NumericPasswordValidator"},
            ],
        )

    def test_composition_adds_the_four_validators_of_the_package(self):
        rows = password_validators(min_length=15, composition=True)
        self.assertEqual(rows[:4], password_validators(min_length=15))
        self.assertEqual([row["NAME"] for row in rows[4:]], [f"{PACKAGE}.{name}" for name in COMPOSITION])
        self.assertEqual(rows[1]["OPTIONS"], {"min_length": 15})
        # Every name can be imported and built as Django does it.
        self.assertEqual(len(get_password_validators(rows)), 8)


class MinimumLengthMessageTests(SimpleTestCase):
    def test_error_and_help_text_singular_and_plural_in_both_languages(self):
        short = "This password is too short. It must contain at least "
        corta = "Questa password è troppo corta. Deve contenere almeno "
        must = "Your password must contain at least "
        deve = "La tua password deve contenere almeno "
        cases = (
            (1, "en", f"{short}1 character.", f"{must}1 character."),
            (12, "en", f"{short}12 characters.", f"{must}12 characters."),
            (1, "it", f"{corta}1 carattere.", f"{deve}1 carattere."),
            (12, "it", f"{corta}12 caratteri.", f"{deve}12 caratteri."),
        )
        for count, language, error, help_text in cases:
            with self.subTest(count=count, language=language), translation.override(language):
                validator = MinimumLengthValidator(min_length=count)
                with self.assertRaises(ValidationError) as raised:
                    validator.validate("")
                self.assertEqual(raised.exception.messages, [error])
                self.assertEqual(raised.exception.code, "password_too_short")
                self.assertEqual(raised.exception.params, {"min_length": count})
                self.assertEqual(validator.get_help_text(), help_text)

    def test_a_long_enough_password_passes(self):
        MinimumLengthValidator(min_length=12).validate("x" * 12)
