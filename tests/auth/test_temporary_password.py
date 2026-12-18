"""Temporary password given by the staff and change required at the first login (AU06, D23).

The password is random (`secrets`), valid for the validators, shown once, never in the log, the
signals or the database in clear; it expires after PASSWORD_RESET_TIMEOUT and closes the sessions of
the user. Until the change the middleware answers 403 with `code: "password_change_required"` on every
route except those of the list.
"""

from datetime import timedelta
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.checks import run_checks
from django.core.exceptions import ImproperlyConfigured
from django.db import models
from django.test import TestCase, override_settings
from django.urls import resolve, reverse
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient

from fmc_django.auth import log_messages, passwords, signals
from fmc_django.auth.hierarchy import can_reset_password
from fmc_django.auth.middleware import ALLOWED_URL_NAMES, PASSWORD_CHANGE_REQUIRED
from fmc_django.auth.models import PasswordChangeRequired
from fmc_django.common.exceptions import ConfirmationRequired

from .modes import EMAIL_LOGIN, LOGIN, username_login_only
from .test_views import Recorder

PASSWORD = "x-long-password-1"
NEW_PASSWORD = "Another-long-Password-2!"
DJANGO_VALIDATORS = [
    {"NAME": f"django.contrib.auth.password_validation.{name}"}
    for name in (
        "UserAttributeSimilarityValidator",
        "MinimumLengthValidator",
        "CommonPasswordValidator",
        "NumericPasswordValidator",
    )
]
MIDDLEWARE = "fmc_django.auth.middleware.PasswordChangeRequiredMiddleware"
AUTHENTICATION = "django.contrib.auth.middleware.AuthenticationMiddleware"


def make_user(name, email=None, **extra):
    """A user of the run: with the email login every user has the email (`<name>@example.it`)."""
    users = get_user_model().objects
    if EMAIL_LOGIN:
        return users.create_user(email or f"{name}@example.it", password=PASSWORD, **extra)
    return users.create_user(name, email=email, password=PASSWORD, **extra)


def stored_texts():
    """Every text value of every table of the test database, to look for a password in clear."""
    texts = []
    for model in apps.get_models():
        fields = [f.attname for f in model._meta.concrete_fields if isinstance(f, models.CharField | models.TextField)]
        if fields:
            for row in model._base_manager.values_list(*fields):
                texts.extend(str(value) for value in row if value)
    return texts


class GenerationTests(TestCase):
    @override_settings(AUTH_PASSWORD_VALIDATORS=DJANGO_VALIDATORS)
    def test_random_and_accepted_by_the_validators(self):
        user = make_user("mario")
        generated = {passwords.generate_temporary_password(user) for _ in range(50)}
        self.assertEqual(len(generated), 50)
        for password in generated:
            self.assertGreaterEqual(len(password), 16)
            self.assertTrue(any(c.islower() for c in password))
            self.assertTrue(any(c.isupper() for c in password))
            self.assertTrue(any(c.isdigit() for c in password))

    @override_settings(
        AUTH_PASSWORD_VALIDATORS=[
            {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 60}}
        ]
    )
    def test_validators_that_refuse_every_password_are_a_configuration_error(self):
        with self.assertRaises(ImproperlyConfigured):
            passwords.generate_temporary_password()


class HierarchyTests(TestCase):
    def user(self, pk, staff=False, superuser=False):
        return SimpleNamespace(pk=pk, is_staff=staff, is_superuser=superuser)

    def test_who_resets_whom(self):
        root, other_root = self.user(1, superuser=True), self.user(2, superuser=True)
        staff, plain = self.user(3, staff=True), self.user(4)
        self.assertTrue(can_reset_password(staff, plain))
        self.assertTrue(can_reset_password(root, staff))
        self.assertTrue(can_reset_password(root, other_root))
        self.assertFalse(can_reset_password(staff, root))
        self.assertFalse(can_reset_password(staff, staff))
        self.assertFalse(can_reset_password(root, root))
        self.assertFalse(can_reset_password(plain, self.user(5)))


class IssueTests(TestCase):
    def setUp(self):
        self.root = make_user("root", is_staff=True, is_superuser=True)
        self.staff = make_user("staff", is_staff=True)
        self.target = make_user("mario", email="m@example.it")

    def test_a_user_with_email_needs_the_confirmation(self):
        recorder = Recorder(self, signals.temporary_password_issued)
        with self.assertRaises(ConfirmationRequired):
            passwords.issue_temporary_password(self.staff, self.target)
        self.target.refresh_from_db()
        self.assertTrue(self.target.check_password(PASSWORD))
        self.assertFalse(PasswordChangeRequired.objects.exists())
        self.assertEqual(recorder.calls, [])
        password = passwords.issue_temporary_password(self.staff, self.target, confirmed=True)
        self.target.refresh_from_db()
        self.assertTrue(self.target.check_password(password))
        self.assertEqual(recorder.calls[0]["with_email"], True)

    @username_login_only
    def test_a_user_without_email_needs_no_confirmation(self):
        luigi = make_user("luigi")
        recorder = Recorder(self, signals.temporary_password_issued)
        password = passwords.issue_temporary_password(self.staff, luigi)
        luigi.refresh_from_db()
        self.assertTrue(luigi.check_password(password))
        self.assertEqual(recorder.calls[0]["with_email"], False)

    def test_the_change_is_required_and_the_password_is_never_in_clear(self):
        recorder = Recorder(self, signals.temporary_password_issued)
        password = passwords.issue_temporary_password(self.staff, self.target, confirmed=True)
        self.assertTrue(passwords.requires_password_change(self.target))
        self.assertTrue(all(password not in text for text in stored_texts()))
        # Il segnale (e quindi la riga del log del progetto) non porta mai la password.
        call = recorder.calls[0]
        self.assertEqual(set(call) - {"signal"}, {"request", "actor", "user", "with_email"})
        self.assertEqual((call["actor"], call["user"]), (self.staff, self.target))
        self.assertNotIn(password, repr(call))

    def test_the_hierarchy(self):
        other_root = make_user("other", is_staff=True, is_superuser=True)
        plain = make_user("plain")
        refused = [
            (self.staff, self.root),  # uno staff non tocca un superuser
            (self.staff, self.staff),  # nessuno su sé stesso
            (self.root, self.root),
            (plain, self.target),  # solo lo staff
        ]
        for actor, target in refused:
            with self.subTest(actor=actor.pk, target=target.pk), self.assertRaises(PermissionDenied):
                passwords.issue_temporary_password(actor, target, confirmed=True)
        self.assertFalse(PasswordChangeRequired.objects.exists())
        # Un superuser la dà a un altro superuser.
        password = passwords.issue_temporary_password(self.root, other_root, confirmed=True)
        other_root.refresh_from_db()
        self.assertTrue(other_root.check_password(password))

    def test_a_failing_log_undoes_everything(self):
        def fail(**kwargs):
            raise RuntimeError("log down")

        signals.temporary_password_issued.connect(fail, dispatch_uid="failing-log")
        self.addCleanup(signals.temporary_password_issued.disconnect, dispatch_uid="failing-log")
        with self.assertRaises(RuntimeError):
            passwords.issue_temporary_password(self.staff, self.target, confirmed=True)
        self.target.refresh_from_db()
        self.assertTrue(self.target.check_password(PASSWORD))
        self.assertFalse(PasswordChangeRequired.objects.exists())

    def test_the_log_sentences(self):
        self.assertEqual(
            str(log_messages.TEMPORARY_PASSWORD_ISSUED) % {"user": 7}, "Temporary password given to user #7"
        )
        self.assertIn("#7", str(log_messages.TEMPORARY_PASSWORD_ISSUED_WITH_EMAIL) % {"user": 7})


class FlowTests(TestCase):
    """The user who enters with the temporary password: sessions, expiry, the middleware, the change."""

    def setUp(self):
        cache.clear()
        self.staff = make_user("staff", is_staff=True)
        self.target = make_user("mario", email="m@example.it")
        self.client = APIClient()

    def login(self, password):
        value = self.target.get_username()
        return self.client.post("/api/auth/login/", {LOGIN: value, "password": password}, format="json")

    def test_the_open_sessions_of_the_user_are_closed(self):
        self.client.force_login(self.target)
        self.assertEqual(self.client.get("/api/auth/mfa/").status_code, 200)
        passwords.issue_temporary_password(self.staff, self.target, confirmed=True)
        self.assertEqual(self.client.get("/api/auth/mfa/").status_code, 403)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_until_the_change_every_route_answers_403_with_the_code(self):
        password = passwords.issue_temporary_password(self.staff, self.target, confirmed=True)
        self.assertEqual(self.login(password).status_code, 204)
        for method, url in (("get", "/api/auth/mfa/"), ("get", "/api/manage/system/logs/"), ("get", "/nowhere/")):
            with self.subTest(url=url):
                response = getattr(self.client, method)(url)
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json()["code"], "password_change_required")
                self.assertEqual(response.json()["detail"], str(PASSWORD_CHANGE_REQUIRED))
        self.assertEqual(self.client.get("/api/auth/csrf/").status_code, 204)

    def test_the_change_removes_the_block(self):
        password = passwords.issue_temporary_password(self.staff, self.target, confirmed=True)
        self.login(password)
        same = self.client.post(
            "/api/auth/users/set_password/", {"current_password": password, "new_password": password}, format="json"
        )
        self.assertEqual(same.status_code, 400)
        self.assertIn("new_password", same.json())
        self.assertTrue(passwords.requires_password_change(self.target))
        changed = self.client.post(
            "/api/auth/users/set_password/", {"current_password": password, "new_password": NEW_PASSWORD}, format="json"
        )
        self.assertEqual(changed.status_code, 204)
        self.assertFalse(passwords.requires_password_change(self.target))
        self.assertEqual(self.login(NEW_PASSWORD).status_code, 204)
        self.assertEqual(self.client.get("/api/auth/mfa/").status_code, 200)

    def test_the_logout_is_allowed(self):
        self.login(passwords.issue_temporary_password(self.staff, self.target, confirmed=True))
        self.assertEqual(self.client.post("/api/auth/logout/").status_code, 204)

    def test_the_reset_link_removes_the_block_too(self):
        from django.contrib.auth.tokens import default_token_generator
        from django.utils.encoding import force_bytes
        from django.utils.http import urlsafe_base64_encode

        password = passwords.issue_temporary_password(self.staff, self.target, confirmed=True)
        self.target.refresh_from_db()
        data = {
            "uid": urlsafe_base64_encode(force_bytes(self.target.pk)),
            "token": default_token_generator.make_token(self.target),
        }
        same = self.client.post("/api/auth/users/reset_password_confirm/", {**data, "new_password": password})
        self.assertEqual(same.status_code, 400)
        ok = self.client.post("/api/auth/users/reset_password_confirm/", {**data, "new_password": NEW_PASSWORD})
        self.assertEqual(ok.status_code, 204)
        self.assertFalse(passwords.requires_password_change(self.target))

    def test_without_the_block_the_same_password_is_still_accepted(self):
        # Come nella 0.6.0: il rifiuto della stessa password vale solo per la password provvisoria.
        self.client.force_login(self.target)
        response = self.client.post(
            "/api/auth/users/set_password/", {"current_password": PASSWORD, "new_password": PASSWORD}, format="json"
        )
        self.assertEqual(response.status_code, 204)

    def test_the_temporary_password_expires(self):
        recorder = Recorder(self, signals.login_failed)
        password = passwords.issue_temporary_password(self.staff, self.target, confirmed=True)
        with override_settings(PASSWORD_RESET_TIMEOUT=60):
            PasswordChangeRequired.objects.update(created_at=timezone.now() - timedelta(seconds=61))
            expired = self.login(password)
        wrong = self.login("nope-nope-nope")
        self.assertEqual(expired.status_code, 400)
        self.assertEqual(expired.json(), wrong.json())
        self.assertEqual(len(recorder.calls), 2)
        self.assertNotIn("_auth_user_id", self.client.session)


class MiddlewareListTests(TestCase):
    def test_the_allowed_routes(self):
        # Un nome sbagliato qui bloccherebbe tutti gli utenti con la password provvisoria.
        self.assertEqual(ALLOWED_URL_NAMES, ("auth-set-password", "auth-logout", "auth-csrf"))
        views = {name: resolve(reverse(name)).func.view_class.__name__ for name in ALLOWED_URL_NAMES}
        self.assertEqual(
            views, {"auth-set-password": "SetPasswordView", "auth-logout": "LogoutView", "auth-csrf": "CsrfCookieView"}
        )

    def test_the_project_adds_its_routes(self):
        staff = make_user("staff", is_staff=True)
        target = make_user("mario", email="m@example.it")
        passwords.issue_temporary_password(staff, target, confirmed=True)
        target.refresh_from_db()  # la sessione è legata all'hash della password nuova
        client = APIClient()
        client.force_login(target)
        self.assertEqual(client.get("/api/health/").status_code, 403)
        with override_settings(FMC_AUTH_PASSWORD_CHANGE_ALLOWED=("health",)):
            self.assertNotEqual(client.get("/api/health/").status_code, 403)
        # Un nome solo scritto come testo vale come un elenco di un nome, non come un elenco di lettere.
        with override_settings(FMC_AUTH_PASSWORD_CHANGE_ALLOWED="health"):
            self.assertNotEqual(client.get("/api/health/").status_code, 403)

    def test_without_the_block_nothing_changes(self):
        client = APIClient()
        client.force_login(make_user("mario", email="m@example.it"))
        self.assertEqual(client.get("/api/auth/mfa/").status_code, 200)
        self.assertEqual(APIClient().get("/api/health/").status_code, 200)


class CheckTests(TestCase):
    def warnings(self):
        return [m for m in run_checks() if m.id == "fmc_auth.W003"]

    def test_no_warning_with_the_middleware_after_the_authentication(self):
        self.assertEqual(self.warnings(), [])

    def test_a_warning_without_the_middleware(self):
        from django.conf import settings

        without = [name for name in settings.MIDDLEWARE if name != MIDDLEWARE]
        with override_settings(MIDDLEWARE=without):
            self.assertEqual(len(self.warnings()), 1)

    def test_a_warning_with_the_middleware_before_the_authentication(self):
        from django.conf import settings

        others = [name for name in settings.MIDDLEWARE if name not in {MIDDLEWARE, AUTHENTICATION}]
        with override_settings(MIDDLEWARE=[*others, MIDDLEWARE, AUTHENTICATION]):
            self.assertEqual(len(self.warnings()), 1)
