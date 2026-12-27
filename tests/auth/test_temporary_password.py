"""Temporary password given by the staff and change required at the first login (AU06, D23).

The password is random (`secrets`), valid for the validators, shown once, never in the log, the
signals or the database in clear; it expires after PASSWORD_RESET_TIMEOUT and closes the sessions of
the user. Until the change the middleware answers 403 with `code: "password_change_required"` on every
route except those of the list.
"""

from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.apps import apps
from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth import views as django_auth_views
from django.contrib.auth.password_validation import validate_password
from django.core.cache import cache
from django.core.checks import run_checks
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import models
from django.test import Client, TestCase, override_settings
from django.urls import NoReverseMatch, URLResolver, get_resolver, resolve, reverse
from django.urls import path as url_path
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate

from fmc_django.auth import log_messages, passwords, signals
from fmc_django.auth.hierarchy import can_reset_password
from fmc_django.auth.middleware import (
    ALLOWED_URL_NAMES,
    PASSWORD_CHANGE_REQUIRED,
    READ_ONLY_URL_NAMES,
)
from fmc_django.auth.models import PasswordChangeRequired
from fmc_django.auth.password_rules import password_rules
from fmc_django.auth.views import SetPasswordView
from fmc_django.common import validators
from fmc_django.common.exceptions import ConfirmationRequired
from fmc_django.common.passwords import password_validators
from tests.urls import urlpatterns as test_urlpatterns

from .modes import EMAIL_LOGIN, LOGIN, username_login_only
from .test_views import Recorder

PASSWORD = "x-long-password-1"
NEW_PASSWORD = "Another-long-Password-2!"
MIDDLEWARE = "fmc_django.auth.middleware.PasswordChangeRequiredMiddleware"
AUTHENTICATION = "django.contrib.auth.middleware.AuthenticationMiddleware"
PACKAGE_BACKEND = "fmc_django.auth.backends.ModelBackend"
DJANGO_BACKEND = "django.contrib.auth.backends.ModelBackend"
# Pagina di accesso di Django (come quella dell'admin): un'altra porta per la stessa password.
LOGIN_TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "OPTIONS": {"loaders": [("django.template.loaders.locmem.Loader", {"registration/login.html": "login"})]},
    }
]
urlpatterns = [
    url_path("accounts/login/", django_auth_views.LoginView.as_view(), name="django-login"),
    *test_urlpatterns,
]
THIS_URLCONF = __name__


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


class NoPasswordValidator:
    """Refuses every password, whatever its length."""

    def validate(self, password, user=None):
        raise ValidationError("No password is good enough.")

    def get_help_text(self):
        return "No password is good enough."


# D23: composition on, the strictest case for the generator: 0.7.0 and 0.7.1 failed on these validators.
@override_settings(AUTH_PASSWORD_VALIDATORS=password_validators(composition=True))
class GenerationTests(TestCase):
    def test_the_tests_use_every_password_validator_of_the_package(self):
        package = {
            f"{validators.__name__}.{name}"
            for name, value in vars(validators).items()
            if isinstance(value, type) and name.endswith("PasswordValidator")
        }
        self.assertEqual(len(package), 4)
        self.assertLessEqual(package, {row["NAME"] for row in settings.AUTH_PASSWORD_VALIDATORS})

    def test_random_and_accepted_by_the_validators(self):
        user = make_user("mario")
        generated = {passwords.generate_temporary_password(user) for _ in range(50)}
        self.assertEqual(len(generated), 50)
        for password in generated:
            self.assertGreaterEqual(len(password), 16)
            self.assertTrue(any(c.islower() for c in password))
            self.assertTrue(any(c.isupper() for c in password))
            self.assertTrue(any(c.isdigit() for c in password))
            validate_password(password, user)

    def test_accepted_at_the_first_attempt(self):
        user = make_user("mario")
        with mock.patch.object(passwords, "ATTEMPTS", 1):
            for _ in range(50):
                validate_password(passwords.generate_temporary_password(user), user)

    def test_a_refused_password_is_generated_again(self):
        user, seen = make_user("mario"), []

        def refuse_the_first_two(password, checked_user):
            seen.append((password, checked_user))
            if len(seen) < 3:
                raise ValidationError("No.")

        with mock.patch.object(passwords, "validate_password", side_effect=refuse_the_first_two):
            password = passwords.generate_temporary_password(user)
        self.assertEqual(len({given for given, _ in seen}), 3)
        self.assertEqual(seen[-1], (password, user))

    @override_settings(AUTH_PASSWORD_VALIDATORS=[{"NAME": f"{__name__}.NoPasswordValidator"}])
    def test_validators_that_refuse_every_password_are_a_clear_configuration_error(self):
        with self.assertRaises(ImproperlyConfigured) as caught:
            passwords.generate_temporary_password()
        # How many attempts and which rule refuses, so the settings can be fixed.
        self.assertIn(f"{passwords.ATTEMPTS} attempts", str(caught.exception))
        self.assertIn("No password is good enough.", str(caught.exception))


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
            str(log_messages.TEMPORARY_PASSWORD_ISSUED) % {"record": "#7"}, "Temporary password given to user #7"
        )
        self.assertIn("#7", str(log_messages.TEMPORARY_PASSWORD_ISSUED_WITH_EMAIL) % {"record": "#7"})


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
        self.target.set_password(NEW_PASSWORD)
        self.target.save()
        self.client.force_login(self.target)
        body = {"current_password": NEW_PASSWORD, "new_password": NEW_PASSWORD}
        response = self.client.post("/api/auth/users/set_password/", body, format="json")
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


def named_routes():
    """Every named route of the URLconf of the tests, as {name: path}, walking the includes."""
    names = []

    def walk(resolver, namespace):
        for entry in resolver.url_patterns:
            if isinstance(entry, URLResolver):
                walk(entry, f"{namespace}{entry.namespace}:" if entry.namespace else namespace)
            elif entry.name:
                names.append(f"{namespace}{entry.name}")

    walk(get_resolver(), "")
    routes = {}
    for name in names:
        # Le rotte con un parametro (`<int:pk>`) si ricavano con un valore qualunque.
        for kwargs in ({}, {"pk": 1}):
            try:
                routes[name] = reverse(name, kwargs=kwargs)
                break
            except NoReverseMatch:
                continue
        else:
            raise AssertionError(f"cannot build a path for the route {name!r}")
    return routes


class MiddlewareListTests(TestCase):
    def test_the_allowed_routes(self):
        # Un nome sbagliato qui bloccherebbe tutti gli utenti con la password provvisoria.
        self.assertEqual(ALLOWED_URL_NAMES, ("auth-set-password", "auth-logout", "auth-csrf", "auth-config"))
        self.assertEqual(READ_ONLY_URL_NAMES, ("auth-me",))
        views = {name: resolve(reverse(name)).func.view_class.__name__ for name in ALLOWED_URL_NAMES}
        self.assertEqual(
            views,
            {
                "auth-set-password": "SetPasswordView",
                "auth-logout": "LogoutView",
                "auth-csrf": "CsrfCookieView",
                "auth-config": "LoginConfigView",
            },
        )

    def test_the_list_does_not_grow_without_updating_this_test(self):
        """Every named route of the URLconf, asked with a blocked user: only the expected names pass."""
        root = make_user("root", is_staff=True, is_superuser=True)
        # Un superuser: i permessi delle rotte di gestione lo fanno passare, quindi ogni 403 viene dal blocco.
        target = make_user("mario", email="m@example.it", is_staff=True, is_superuser=True)
        passwords.issue_temporary_password(root, target, confirmed=True)
        target.refresh_from_db()
        always = {"auth-set-password", "auth-logout", "auth-csrf", "auth-config"}
        reading_only = always | {"auth-me"}
        routes = named_routes()
        self.assertTrue(reading_only <= set(routes), "an expected route is not in the URLconf")
        # Le viste DRF le ferma la vista stessa, non il middleware: la richiesta attraversa tutta la pila,
        # con la sessione dell'utente bloccato (uno per rotta, perché il logout chiude la sessione).
        for method, expected in (
            ("GET", reading_only),
            ("HEAD", reading_only),
            ("OPTIONS", reading_only),
            ("POST", always),
            ("PUT", always),
            ("PATCH", always),
            ("DELETE", always),
        ):
            passing = set()
            for name, path in routes.items():
                client = Client()
                client.force_login(target)
                if client.generic(method, path).status_code != 403:
                    passing.add(name)
            with self.subTest(method=method):
                self.assertEqual(passing, expected)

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


class ProfileAndConfigDuringTheChangeTests(TestCase):
    """What the frontend needs to open the page of the change: the profile (read) and the login config."""

    ME = "/api/auth/users/me/"
    CONFIG = "/api/auth/config/"
    NEW_LOGIN = "changed@example.it" if EMAIL_LOGIN else "changed"

    def setUp(self):
        cache.clear()
        self.staff = make_user("staff", is_staff=True)
        self.target = make_user("mario", email="m@example.it")
        self.client = APIClient()

    def blocked(self):
        password = passwords.issue_temporary_password(self.staff, self.target, confirmed=True)
        response = self.client.post(
            "/api/auth/login/", {LOGIN: self.target.get_username(), "password": password}, format="json"
        )
        self.assertEqual(response.status_code, 204)
        return password

    def test_the_blocked_user_reads_the_profile_with_the_flag_on(self):
        self.blocked()
        response = self.client.get(self.ME)
        self.assertEqual(response.status_code, 200)
        self.assertIs(response.json()["password_change_required"], True)
        self.assertEqual(response.json()[LOGIN], self.target.get_username())

    def test_the_blocked_user_cannot_edit_the_profile(self):
        self.blocked()
        before = self.client.get(self.ME).json()
        for method in ("patch", "put"):
            with self.subTest(method=method):
                response = getattr(self.client, method)(self.ME, {LOGIN: self.NEW_LOGIN}, format="json")
                self.assertEqual(response.status_code, 403)
                self.assertEqual(response.json()["code"], "password_change_required")
        self.assertEqual(self.client.get(self.ME).json(), before)
        self.target.refresh_from_db()
        self.assertNotEqual(self.target.get_username(), self.NEW_LOGIN)

    def test_the_blocked_user_reads_the_login_config(self):
        self.blocked()
        response = self.client.get(self.CONFIG)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"login_field": LOGIN, "password_rules": password_rules()})

    def test_without_the_block_the_flag_is_off_and_the_profile_is_editable(self):
        self.client.force_login(self.target)
        self.assertIs(self.client.get(self.ME).json()["password_change_required"], False)
        response = self.client.patch(self.ME, {LOGIN: self.NEW_LOGIN}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()[LOGIN], self.NEW_LOGIN)

    def test_the_flag_turns_off_after_the_change(self):
        password = self.blocked()
        changed = self.client.post(
            "/api/auth/users/set_password/", {"current_password": password, "new_password": NEW_PASSWORD}, format="json"
        )
        self.assertEqual(changed.status_code, 204)
        # Il cambio chiude la sessione: si rientra con la password nuova.
        self.client.post(
            "/api/auth/login/", {LOGIN: self.target.get_username(), "password": NEW_PASSWORD}, format="json"
        )
        self.assertIs(self.client.get(self.ME).json()["password_change_required"], False)

    def test_the_config_is_public_and_says_only_the_login_field_and_the_password_rules(self):
        response = APIClient().get(self.CONFIG)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"login_field": LOGIN, "password_rules": password_rules()})

    def test_the_config_accepts_only_reading(self):
        client = APIClient()
        for method in ("post", "put", "patch", "delete"):
            with self.subTest(method=method):
                self.assertEqual(getattr(client, method)(self.CONFIG).status_code, 405)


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


class BackendCheckTests(TestCase):
    """The expiry lives in the authentication backend of the package: a project must use it."""

    def warnings(self):
        return [m for m in run_checks() if m.id == "fmc_auth.W004"]

    def test_a_warning_with_the_backend_of_django(self):
        with override_settings(AUTHENTICATION_BACKENDS=[DJANGO_BACKEND]):
            self.assertEqual(len(self.warnings()), 1)

    def test_no_warning_with_the_backend_of_the_package(self):
        with override_settings(AUTHENTICATION_BACKENDS=[PACKAGE_BACKEND]):
            self.assertEqual(self.warnings(), [])


class ExpiredPasswordAndTheSessionTests(TestCase):
    """The temporary password that expires cannot become a definitive one from any road (AU06, D23)."""

    def setUp(self):
        cache.clear()
        self.staff = make_user("staff", is_staff=True)
        self.target = make_user("mario", email="m@example.it")
        self.password = passwords.issue_temporary_password(self.staff, self.target, confirmed=True)
        # L'oggetto in memoria deve avere il nuovo hash, come l'utente che la vista legge dalla sessione.
        self.target.refresh_from_db()

    def age(self, seconds):
        PasswordChangeRequired.objects.filter(user=self.target).update(
            created_at=timezone.now() - timedelta(seconds=seconds)
        )

    def assert_password_unchanged(self):
        fresh = get_user_model().objects.get(pk=self.target.pk)
        self.assertFalse(fresh.check_password(NEW_PASSWORD))
        self.assertTrue(fresh.check_password(self.password))
        self.assertTrue(passwords.requires_password_change(fresh))

    @override_settings(PASSWORD_RESET_TIMEOUT=60)
    def test_a_session_opened_before_the_expiry_stops_working_after_it(self):
        client = APIClient()
        login = client.post(
            "/api/auth/login/", {LOGIN: self.target.get_username(), "password": self.password}, format="json"
        )
        self.assertEqual(login.status_code, 204)
        # Prima della scadenza l'utente c'è, bloccato dal cambio obbligato.
        before = client.get("/api/auth/mfa/")
        self.assertEqual(before.status_code, 403)
        self.assertEqual(before.json()["code"], "password_change_required")

        self.age(61)

        # Dopo la scadenza la stessa sessione è anonima: non è più l'utente bloccato.
        after = client.get("/api/auth/mfa/")
        self.assertIn(after.status_code, (401, 403))
        self.assertNotEqual(after.json().get("code"), "password_change_required")
        changed = client.post(
            "/api/auth/users/set_password/",
            {"current_password": self.password, "new_password": NEW_PASSWORD},
            format="json",
        )
        self.assertNotEqual(changed.status_code, 204)
        self.assert_password_unchanged()

    @override_settings(PASSWORD_RESET_TIMEOUT=60)
    def test_the_view_refuses_an_expired_password_even_when_the_request_arrives_authenticated(self):
        self.age(61)
        request = APIRequestFactory().post(
            "/api/auth/users/set_password/",
            {"current_password": self.password, "new_password": NEW_PASSWORD},
            format="json",
        )
        # La sessione serve al logout del ramo riuscito: senza, la vista dell'errore non sarebbe un 204.
        request.session = self.client.session
        # `force_authenticate` salta i backend: la vista deve difendersi da sola.
        force_authenticate(request, user=self.target)
        response = SetPasswordView.as_view()(request)
        self.assertEqual(response.status_code, 400)
        self.assertIn("current_password", response.data)
        self.assert_password_unchanged()

    @override_settings(PASSWORD_RESET_TIMEOUT=60)
    def test_the_view_accepts_the_temporary_password_before_the_expiry(self):
        # Prova che il rifiuto sopra è dovuto alla scadenza e non a come si monta la richiesta.
        self.age(50)
        request = APIRequestFactory().post(
            "/api/auth/users/set_password/",
            {"current_password": self.password, "new_password": NEW_PASSWORD},
            format="json",
        )
        request.session = self.client.session
        force_authenticate(request, user=self.target)
        response = SetPasswordView.as_view()(request)
        self.assertEqual(response.status_code, 204)
        self.assertTrue(get_user_model().objects.get(pk=self.target.pk).check_password(NEW_PASSWORD))

    @override_settings(PASSWORD_RESET_TIMEOUT=60, ROOT_URLCONF=THIS_URLCONF, TEMPLATES=LOGIN_TEMPLATES)
    def test_the_login_page_of_django_refuses_an_expired_password(self):
        self.age(61)
        client = Client()
        response = client.post("/accounts/login/", {"username": self.target.get_username(), "password": self.password})
        self.assertNotEqual(response.status_code, 302, "the expired temporary password opened a session")
        self.assertNotIn("_auth_user_id", client.session)

    @override_settings(PASSWORD_RESET_TIMEOUT=60, ROOT_URLCONF=THIS_URLCONF, TEMPLATES=LOGIN_TEMPLATES)
    def test_the_login_page_of_django_accepts_the_password_before_the_expiry(self):
        # Prova che il rifiuto sopra è dovuto alla scadenza e non alla pagina montata male.
        self.age(50)
        client = Client()
        response = client.post("/accounts/login/", {"username": self.target.get_username(), "password": self.password})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(client.session["_auth_user_id"], str(self.target.pk))

    @override_settings(PASSWORD_RESET_TIMEOUT=60)
    def test_authenticate_refuses_an_expired_password(self):
        self.age(61)
        self.assertIsNone(authenticate(username=self.target.get_username(), password=self.password))

    @override_settings(PASSWORD_RESET_TIMEOUT=60)
    def test_authenticate_accepts_the_password_before_the_expiry(self):
        self.age(50)
        user = authenticate(username=self.target.get_username(), password=self.password)
        self.assertEqual(user, self.target)
