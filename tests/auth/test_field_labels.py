"""The log names a refused field by its translated label (L29), and every serializer of the package has one."""

import gettext
import importlib
import pkgutil
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import translation
from django.utils.encoding import force_bytes
from django.utils.functional import Promise
from django.utils.http import urlsafe_base64_encode
from rest_framework import serializers
from rest_framework.test import APIClient

import fmc_django.auth
from fmc_django.auth import passwords
from fmc_django.system.log.messages import describe_row
from fmc_django.system.log.models import Log

from .modes import EMAIL_LOGIN, LOGIN
from .test_temporary_password import NEW_PASSWORD, PASSWORD, make_user

HANDLER = {**settings.REST_FRAMEWORK, "EXCEPTION_HANDLER": "fmc_django.common.exceptions.exception_handler"}
DOMAINS = {"SYS": "system", "APP": "application"}
SET_PASSWORD = "/api/auth/users/set_password/"
RESET = "/api/auth/users/reset_password/"
CONFIRM = "/api/auth/users/reset_password_confirm/"
LOGIN_LABEL = "Email" if EMAIL_LOGIN else "Nome utente"
# Every label of the serializers of the package; "Username" is the one of the user model, translated by Django.
ITALIAN = {
    "Email": "Email",
    "Password": "Password",
    "Username": "Nome utente",
    "Current password": "Password attuale",
    "New password": "Nuova password",
    "User of the link": "Utente del link",
    "Link code": "Codice del link",
    "Sign-in ticket": "Ticket di accesso",
    "Verification method": "Metodo di verifica",
    "Verification code": "Codice di verifica",
    "App code": "Codice dell’app",
    "Passkey": "Passkey",
    "Passkey name": "Nome della passkey",
    "Confirmation of the temporary password": "Conferma della password provvisoria",
}


@override_settings(REST_FRAMEWORK=HANDLER, FMC_LOG_DOMAINS=DOMAINS)
class RefusedFieldLabelTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = make_user("mario", email="mario@example.it")
        self.client = APIClient()

    def assert_refused(self, url, data, expected):
        """A 400 with the field names as keys, and one row of the log with their Italian labels."""
        Log.objects.all().delete()
        with translation.override("it"):
            response = self.client.post(url, data, format="json")
            self.assertEqual(response.status_code, 400, response.content)
            self.assertEqual(set(response.json()), set(expected))
            [row] = Log.objects.all()
            sentence = describe_row(row)
        self.assertEqual({reason["field"]: reason["label"] for reason in row.detail["reasons"]}, expected)
        for label in expected.values():
            self.assertIn(label, sentence)

    def test_missing_fields_of_the_password_change(self):
        self.client.force_login(self.user)
        self.assert_refused(
            SET_PASSWORD, {}, {"current_password": "Password attuale", "new_password": "Nuova password"}
        )

    def test_a_wrong_current_password(self):
        self.client.force_login(self.user)
        data = {"current_password": "nope-nope-nope", "new_password": NEW_PASSWORD}
        self.assert_refused(SET_PASSWORD, data, {"current_password": "Password attuale"})

    def test_a_current_password_refused_by_the_view_on_the_locked_row(self):
        self.client.force_login(self.user)
        data = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
        with mock.patch.object(get_user_model(), "check_password", side_effect=[True, False]):
            self.assert_refused(SET_PASSWORD, data, {"current_password": "Password attuale"})

    def test_the_temporary_password_sent_back(self):
        root = make_user("root", is_staff=True, is_superuser=True)
        temporary = passwords.issue_temporary_password(root, self.user, confirmed=True)
        self.client.force_login(get_user_model().objects.get(pk=self.user.pk))
        data = {"current_password": temporary, "new_password": temporary}
        self.assert_refused(SET_PASSWORD, data, {"new_password": "Nuova password"})

    def test_the_fields_of_the_reset_link(self):
        expected = {"uid": "Utente del link", "token": "Codice del link", "new_password": "Nuova password"}
        self.assert_refused(CONFIRM, {}, expected)

    def test_a_link_refused_by_the_view_on_the_locked_row(self):
        data = {
            "uid": urlsafe_base64_encode(force_bytes(self.user.pk)),
            "token": default_token_generator.make_token(self.user),
            "new_password": NEW_PASSWORD,
        }
        with mock.patch.object(default_token_generator, "check_token", side_effect=[True, False]):
            self.assert_refused(CONFIRM, data, {"token": "Codice del link"})

    def test_the_login_field_of_the_run(self):
        self.assert_refused("/api/auth/login/", {}, {LOGIN: LOGIN_LABEL, "password": "Password"})
        self.assert_refused(RESET, {}, {LOGIN: LOGIN_LABEL})

    def test_the_fields_of_the_second_step(self):
        expected = {"ticket": "Ticket di accesso", "method": "Metodo di verifica"}
        self.assert_refused("/api/auth/mfa/verify/", {}, expected)


class SerializerLabelTests(SimpleTestCase):
    def serializer_classes(self):
        found = set()
        for info in pkgutil.walk_packages(fmc_django.auth.__path__, "fmc_django.auth."):
            if ".migrations" in info.name:
                continue
            module = importlib.import_module(info.name)
            found.update(
                value
                for value in vars(module).values()
                if isinstance(value, type)
                and issubclass(value, serializers.Serializer)
                and value.__module__ == module.__name__
            )
        return found

    def test_every_field_has_a_translated_label(self):
        classes = self.serializer_classes()
        self.assertGreaterEqual(len(classes), 14)
        seen = set()
        for cls in classes:
            # The base of the users has no model: its own fields only, the others take the label of the model.
            model_serializer = issubclass(cls, serializers.ModelSerializer)
            serializer = None if model_serializer else cls()
            fields = cls._declared_fields if model_serializer else serializer.fields
            for name, field in fields.items():
                with self.subTest(serializer=cls.__name__, field=name):
                    # The label given in the code, not the one DRF makes from the name when the field is bound.
                    label = field._kwargs.get("label")
                    self.assertIsInstance(label, Promise)
                    with translation.override("en"):
                        english = str(label)
                    with translation.override("it"):
                        self.assertEqual(str(label), ITALIAN[english])
                    seen.add(english)
                    # L29: the log ignores the label of a field built in get_fields(): it needs the model of Meta.
                    if not model_serializer and name not in cls._declared_fields:
                        model = getattr(getattr(serializer, "Meta", None), "model", None)
                        self.assertIsNotNone(model)
                        self.assertTrue(model._meta.get_field(name).verbose_name)
        self.assertEqual(seen, set(ITALIAN) - ({"Username"} if EMAIL_LOGIN else set()))

    def test_the_compiled_catalog_of_the_package_has_the_labels(self):
        # Read alone: merged with the others, Django's own catalogs would answer for the words they share.
        path = Path(fmc_django.auth.__file__).parent / "locale" / "it" / "LC_MESSAGES" / "django.mo"
        with path.open("rb") as file:
            catalog = gettext.GNUTranslations(file)
        for english, italian in ITALIAN.items():
            if english != "Username":
                with self.subTest(label=english):
                    self.assertEqual(catalog.gettext(english), italian)
