"""`password_rules` of `GET config/` and the temporary password under the active minimum (D23, AU14)."""

from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.db import OperationalError
from django.test import TestCase, modify_settings, override_settings
from django.utils import translation
from rest_framework.test import APIClient

from fmc_django.auth import passwords
from fmc_django.auth.checks import check_password_validators
from fmc_django.common.passwords import password_validators
from fmc_django.common.validators import UppercasePasswordValidator
from fmc_django.system.log.models import Log

from .modes import EMAIL_LOGIN, LOGIN

CONFIG = "/api/auth/config/"
DJANGO = "django.contrib.auth.password_validation"
PACKAGE = "fmc_django.common.validators"


class ProjectValidator:
    def validate(self, password, user=None):
        pass

    def get_help_text(self):
        return "Your password must rhyme."


class StricterUppercaseValidator(UppercasePasswordValidator):
    """A subclass of a known validator may check something else."""


def config():
    return APIClient().get(CONFIG).json()


def rules():
    return config()["password_rules"]


def keys():
    return [rule["rule"] for rule in rules()]


class PasswordRulesTests(TestCase):
    def test_the_rules_of_the_recommended_settings(self):
        self.assertEqual(
            rules(),
            [
                {
                    "rule": "similarity",
                    "text": "Your password can’t be too similar to your other personal information.",
                },
                {"rule": "minlength", "value": 12, "text": "Your password must contain at least 12 characters."},
                {"rule": "common", "text": "Your password can’t be a commonly used password."},
                {"rule": "numeric", "text": "Your password can’t be entirely numeric."},
            ],
        )

    def test_the_minimum_follows_the_settings(self):
        for minimum in (12, 15, 24):
            with (
                self.subTest(minimum=minimum),
                override_settings(AUTH_PASSWORD_VALIDATORS=password_validators(minimum)),
            ):
                rule = rules()[1]
                self.assertEqual((rule["rule"], rule["value"]), ("minlength", minimum))
                self.assertIn(f"at least {minimum} characters", rule["text"])

    def test_composition_adds_its_rules_without_a_value_for_one_character(self):
        base = ["similarity", "minlength", "common", "numeric"]
        self.assertEqual(keys(), base)
        with override_settings(AUTH_PASSWORD_VALIDATORS=password_validators(composition=True)):
            self.assertEqual(keys(), [*base, "special", "uppercase", "lowercase", "digit"])
            self.assertEqual([rule for rule in rules()[4:] if "value" in rule], [])

    def test_a_composition_count_other_than_one_is_the_value(self):
        names = ("Uppercase", "Lowercase", "Numeric")
        settings = [{"NAME": f"{PACKAGE}.{name}PasswordValidator", "OPTIONS": {"min_count": 2}} for name in names]
        with override_settings(AUTH_PASSWORD_VALIDATORS=settings):
            self.assertEqual(
                [(rule["rule"], rule["value"]) for rule in rules()],
                [("uppercase", 2), ("lowercase", 2), ("digit", 2)],
            )

    @override_settings(
        AUTH_PASSWORD_VALIDATORS=[{"NAME": f"{DJANGO}.MinimumLengthValidator", "OPTIONS": {"min_length": 15}}]
    )
    def test_the_minimum_length_validator_of_django_is_recognised_too(self):
        self.assertEqual(
            rules(), [{"rule": "minlength", "value": 15, "text": "Your password must contain at least 15 characters."}]
        )

    @override_settings(
        AUTH_PASSWORD_VALIDATORS=[
            {"NAME": f"{__name__}.ProjectValidator"},
            {"NAME": f"{__name__}.StricterUppercaseValidator"},
        ]
    )
    def test_an_unknown_validator_shows_its_own_help_text(self):
        self.assertEqual(
            rules(),
            [
                {"rule": "text", "text": "Your password must rhyme."},
                {"rule": "text", "text": "The password must contain at least 1 uppercase character."},
            ],
        )

    @override_settings(AUTH_PASSWORD_VALIDATORS=[])
    def test_no_validators_no_rules(self):
        self.assertEqual(rules(), [])

    @modify_settings(MIDDLEWARE={"append": "django.middleware.locale.LocaleMiddleware"})
    def test_the_texts_are_in_the_language_of_the_request(self):
        # The override restores the language that the middleware leaves active on the thread.
        with translation.override("en"):
            answer = APIClient().get(CONFIG, HTTP_ACCEPT_LANGUAGE="it").json()
        self.assertEqual(answer["password_rules"][1]["text"], "La tua password deve contenere almeno 12 caratteri.")

    def test_no_query_no_log_row_and_the_same_answer_for_everyone(self):
        with self.assertNumQueries(0):
            anonymous = APIClient().get(CONFIG)
        self.assertEqual(anonymous.status_code, 200)
        self.assertEqual(set(anonymous.json()), {"login_field", "password_rules"})
        self.assertEqual(anonymous.json()["login_field"], LOGIN)
        self.assertFalse(Log.objects.exists())
        name = "mario@example.it" if EMAIL_LOGIN else "mario"
        client = APIClient()
        client.force_login(get_user_model().objects.create_user(name, password="x-long-password-1"))
        self.assertEqual(client.get(CONFIG).json(), anonymous.json())


class SilentValidator:
    """No `get_help_text`: `config/` could not describe it."""

    def validate(self, password, user=None):
        pass


class OddLengthValidator(ProjectValidator):
    """A validator of the project whose `min_length` is not a number."""

    def __init__(self, min_length=None):
        self.min_length = min_length


class UncheckableValidator:
    """It describes itself but cannot check a password: no `validate`."""

    def get_help_text(self):
        return "Your password is never checked."


class DatabaseReadingValidator(ProjectValidator):
    """Its help text reads a table, which an empty database does not have yet."""

    def get_help_text(self):
        raise OperationalError("no such table: project_policy")


class PasswordValidatorsCheckTests(TestCase):
    def errors(self, *entries):
        with override_settings(AUTH_PASSWORD_VALIDATORS=list(entries)):
            return check_password_validators(None)

    def test_a_good_configuration_has_no_error(self):
        self.assertEqual(check_password_validators(None), [])
        self.assertEqual(self.errors(*password_validators(composition=True)), [])
        self.assertEqual(self.errors({"NAME": f"{__name__}.ProjectValidator"}), [])

    def test_a_validator_that_cannot_be_used_is_an_error_with_its_name(self):
        broken = {
            "name": {"NAME": f"{DJANGO}.NoSuchValidator"},
            "option": {"NAME": f"{PACKAGE}.MinimumLengthValidator", "OPTIONS": {"minimum": 12}},
            "help": {"NAME": f"{__name__}.SilentValidator"},
        }
        for case, entry in broken.items():
            with self.subTest(case=case):
                found = self.errors(*password_validators(), entry)
                self.assertEqual([error.id for error in found], ["fmc_auth.E008"])
                self.assertIn(entry["NAME"], found[0].msg)
        self.assertEqual(len(self.errors(*broken.values())), 3)

    def test_a_validator_without_validate_is_an_error(self):
        entry = {"NAME": f"{__name__}.UncheckableValidator"}
        found = self.errors(*password_validators(), entry)
        self.assertEqual([error.id for error in found], ["fmc_auth.E008"])
        self.assertIn(entry["NAME"], found[0].msg)

    def test_a_database_not_ready_is_a_warning_and_does_not_stop_migrate(self):
        entry = {"NAME": f"{__name__}.DatabaseReadingValidator"}
        found = self.errors(*password_validators(), entry)
        self.assertEqual([(message.id, message.is_serious()) for message in found], [("fmc_auth.W006", False)])
        self.assertIn(entry["NAME"], found[0].msg)
        self.assertNotIn("project_policy", found[0].msg)


class TemporaryPasswordLengthTests(TestCase):
    def generated(self, settings):
        # One attempt: the generator must be right at once, not by luck after many refusals.
        with override_settings(AUTH_PASSWORD_VALIDATORS=settings), mock.patch.object(passwords, "ATTEMPTS", 1):
            password = passwords.generate_temporary_password()
            validate_password(password)
        return password

    def test_the_length_follows_the_minimum_and_never_goes_below_19(self):
        for minimum, length in ((8, 19), (12, 19), (15, 19), (19, 19), (20, 24), (24, 24), (25, 29), (60, 64)):
            for composition in (False, True):
                with self.subTest(minimum=minimum, composition=composition):
                    self.assertEqual(len(self.generated(password_validators(minimum, composition))), length)

    def test_the_minimum_length_validator_of_django_counts_too(self):
        settings = [{"NAME": f"{DJANGO}.MinimumLengthValidator", "OPTIONS": {"min_length": 24}}]
        self.assertEqual(len(self.generated(settings)), 24)

    def test_a_minimum_that_is_not_a_number_is_ignored(self):
        for value in (None, "30", 0):
            odd = {"NAME": f"{__name__}.OddLengthValidator", "OPTIONS": {"min_length": value}}
            with self.subTest(value=value):
                self.assertEqual(len(self.generated([odd])), 19)
                self.assertEqual(len(self.generated([odd, *password_validators(24)])), 24)

    def test_the_longest_minimum_wins(self):
        settings = [
            {"NAME": f"{DJANGO}.MinimumLengthValidator", "OPTIONS": {"min_length": 30}},
            {"NAME": f"{PACKAGE}.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
        ]
        self.assertEqual(len(self.generated(settings)), 34)
