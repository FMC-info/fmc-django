"""Independent attack tests: temporary password, forced change and hierarchy of the users.

Written from the requirements, not from the code or the other tests. Each test tries a way around one
requirement and checks that nothing changed:
- the forced change: until the user changes the temporary password every API answers 403 with
  `code: "password_change_required"`, except change, logout, CSRF, login configuration and the read of
  the profile (GET, HEAD, OPTIONS);
- the temporary password: shown once, never in log, console, signals, email, errors, cache, headers or
  database in clear; it closes the sessions and expires after PASSWORD_RESET_TIMEOUT;
- the hierarchy: staff against a superuser and anyone against themselves;
- the explicit confirmation for a user with an email;
- the deletion of a user with traces.

The classes with "InFlight" in the name run only on PostgreSQL (`select_for_update`).
"""

import base64
import logging
import threading
from datetime import timedelta
from unittest import mock

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth import signals as django_auth_signals
from django.contrib.auth import views as django_auth_views
from django.contrib.auth.models import Group, Permission
from django.core import mail
from django.core.cache import cache, caches
from django.db import connection, transaction
from django.db.models.signals import post_save, pre_save
from django.dispatch import Signal
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import NoReverseMatch, URLResolver, get_resolver, path, reverse
from django.utils import timezone
from rest_framework.authentication import BasicAuthentication, SessionAuthentication
from rest_framework.test import APIClient
from rest_framework.views import APIView

from fmc_django.auth import passwords
from fmc_django.auth import signals as fmc_signals
from fmc_django.auth.models import PasswordChangeRequired
from fmc_django.system.log.models import Log
from tests.models import Document
from tests.urls import urlpatterns as test_urlpatterns

from .modes import EMAIL_LOGIN, LOGIN, username_login_only

PASSWORD = "x-long-password-1"
NEW_PASSWORD = "Another-long-Password-2!"
URL = "/api/manage/accounts/users/"
ME = "/api/auth/users/me/"
CODE = "password_change_required"
# Rotte ammesse durante il cambio obbligato, scritte qui dai requisiti e non lette dal codice.
ALWAYS = {"auth-set-password", "auth-logout", "auth-csrf", "auth-config"}
READ_ONLY = {"auth-me"}
SAFE = {"GET", "HEAD", "OPTIONS"}
WRITES = ("POST", "PUT", "PATCH", "DELETE")
HANDLER = {**settings.REST_FRAMEWORK, "EXCEPTION_HANDLER": "fmc_django.common.exceptions.exception_handler"}
# Pagina di accesso di Django (come quella dell'admin): un'altra porta per la stessa password.
LOGIN_TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "OPTIONS": {"loaders": [("django.template.loaders.locmem.Loader", {"registration/login.html": "login"})]},
    }
]
urlpatterns = [
    path("accounts/login/", django_auth_views.LoginView.as_view(), name="django-login"),
    *test_urlpatterns,
]
THIS_URLCONF = __name__


def make_user(name, email=None, **extra):
    """A user of the run; with the email login every user has the email `<name>@example.it`."""
    users = get_user_model().objects
    if EMAIL_LOGIN:
        return users.create_user(email or f"{name}@example.it", password=PASSWORD, **extra)
    return users.create_user(name, email=email, password=PASSWORD, **extra)


def detail(user):
    return f"{URL}{user.pk}/"


def other_login(name):
    """A value of the login field different from every user of the tests."""
    return f"{name}@example.it" if EMAIL_LOGIN else name


def session_client(user):
    client = APIClient()
    client.force_login(user)
    return client


def login(client, user, password):
    return client.post("/api/auth/login/", {LOGIN: user.get_username(), "password": password}, format="json")


def snapshot(user):
    """What must not change on a user that an attack did not reach."""
    fresh = get_user_model()._base_manager.filter(pk=user.pk).first()
    if fresh is None:
        return None
    return {
        "login": fresh.get_username(),
        "email": fresh.email,
        "password": fresh.password,
        "is_active": fresh.is_active,
        "is_staff": fresh.is_staff,
        "is_superuser": fresh.is_superuser,
        "groups": list(fresh.groups.values_list("pk", flat=True)),
        "permissions": list(fresh.user_permissions.values_list("pk", flat=True)),
        "change_required": PasswordChangeRequired.objects.filter(user_id=fresh.pk).exists(),
    }


def database_values():
    """Every value of every column of every table, as text: the password must never be there."""
    texts = []
    for model in apps.get_models():
        columns = [field.attname for field in model._meta.concrete_fields]
        for row in model._base_manager.values_list(*columns):
            for value in row:
                if isinstance(value, bytes | memoryview):
                    value = bytes(value).decode("latin-1")
                texts.append(str(value))
    return texts


def cache_values():
    """The raw content of the local memory caches (pickled values)."""
    raw = []
    for alias in settings.CACHES:
        store = getattr(caches[alias], "_cache", {})
        raw.extend(
            bytes(value) if isinstance(value, bytes | bytearray) else repr(value).encode() for value in store.values()
        )
    return raw


def named_routes(pk):
    """Every named route of the URLconf as {name: path}, with `pk` for the routes with a parameter."""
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
        for kwargs in ({}, {"pk": pk}):
            try:
                routes[name] = reverse(name, kwargs=kwargs)
                break
            except NoReverseMatch:
                continue
    return routes


class Leaks:
    """Everything the temporary password could leak into during a test: signals, console, email."""

    def __init__(self, test):
        self.signal_calls = []
        self.records = []
        self.signals = [value for value in vars(fmc_signals).values() if isinstance(value, Signal)] + [
            django_auth_signals.user_logged_in,
            django_auth_signals.user_logged_out,
            django_auth_signals.user_login_failed,
            pre_save,
            post_save,
        ]
        for signal in self.signals:
            signal.connect(self.receive, weak=False)
            test.addCleanup(signal.disconnect, self.receive)
        leaks = self

        class Capture(logging.Handler):
            def emit(self, record):
                leaks.records.append(f"{record.name} {record.getMessage()} {record.args!r} {record.exc_text or ''}")

        handler = Capture(level=logging.DEBUG)
        root = logging.getLogger()
        previous = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        test.addCleanup(root.removeHandler, handler)
        test.addCleanup(root.setLevel, previous)

    def receive(self, sender, signal=None, **kwargs):
        text = repr(kwargs)
        # Dei segnali del pacchetto anche lo stato degli oggetti passati (es. `_password` sull'utente).
        if signal is not None and signal not in (pre_save, post_save):
            for value in kwargs.values():
                if hasattr(value, "_meta") and hasattr(value, "__dict__"):
                    text += repr({k: v for k, v in vars(value).items() if k != "_state"})
        self.signal_calls.append(text)

    def assert_nowhere(self, test, secret):
        for text in self.signal_calls:
            test.assertNotIn(secret, text, "the temporary password went into a signal")
        for text in self.records:
            test.assertNotIn(secret, text, "the temporary password went into the console")
        for message in mail.outbox:
            parts = [
                message.subject,
                message.body,
                *[content for content, _type in getattr(message, "alternatives", [])],
            ]
            test.assertTrue(all(secret not in str(part) for part in parts), "the temporary password went into an email")
        test.assertTrue(all(secret not in text for text in database_values()), "the password is in the database")
        test.assertTrue(all(secret.encode() not in raw for raw in cache_values()), "the password is in the cache")


class BlockedUserTestCase(TestCase):
    """A user logged in with a temporary password given by the staff, through the real login view."""

    def setUp(self):
        cache.clear()
        self.root = make_user("root", is_staff=True, is_superuser=True)
        self.staff = make_user("staff", is_staff=True)
        self.target = make_user("mario", email="m@example.it")
        self.temporary = passwords.issue_temporary_password(self.staff, self.target, confirmed=True)
        self.client = APIClient()
        self.assertEqual(login(self.client, self.target, self.temporary).status_code, 204)
        self.before = snapshot(self.target)

    def assert_blocked(self, response):
        self.assertEqual(response.status_code, 403, getattr(response, "content", b""))
        if response.content:
            self.assertEqual(response.json().get("code"), CODE)

    def assert_still_blocked(self):
        self.assertEqual(snapshot(self.target), self.before)
        self.assert_blocked(self.client.get("/api/auth/mfa/"))


class ForcedChangeBypassTests(BlockedUserTestCase):
    def test_the_profile_is_only_readable(self):
        for method in ("get", "head", "options"):
            with self.subTest(method=method):
                self.assertEqual(getattr(self.client, method)(ME).status_code, 200)
        self.assertIs(self.client.get(ME).json()["password_change_required"], True)
        body = {LOGIN: other_login("changed"), "email": "changed@example.it"}
        for method in ("post", "put", "patch", "delete"):
            with self.subTest(method=method):
                self.assert_blocked(getattr(self.client, method)(ME, body, format="json"))
                # Anche come form: il formato del corpo non cambia la risposta.
                self.assert_blocked(getattr(self.client, method)(ME, body))
        self.assert_still_blocked()

    def test_head_and_options_do_not_open_the_blocked_routes(self):
        for url in ("/api/auth/mfa/", URL, detail(self.target), "/api/manage/system/logs/", "/api/health/"):
            for method in ("get", "head", "options"):
                with self.subTest(url=url, method=method):
                    self.assert_blocked(getattr(self.client, method)(url))

    def test_variants_of_the_path_do_not_open_anything(self):
        reading = [
            "/api/auth/mfa",
            "/API/AUTH/MFA/",
            "/api/auth//mfa/",
            "//api/auth/mfa/",
            "/api/auth/./mfa/",
            "/api/auth/csrf/../mfa/",
            "/api/auth/config/../mfa/",
            "/api/auth/users/me/../../mfa/",
            "/api/auth/%6Dfa/",
            "/api/auth/mfa/?next=/api/auth/csrf/",
            "/api/auth/mfa/;/api/auth/csrf/",
            "/api/auth/csrf/%2e%2e/mfa/",
            "/x/api/auth/csrf/",
            f"{URL}?path=/api/auth/users/me/",
            f"{URL}%3F/api/auth/config/",
        ]
        for url in reading:
            with self.subTest(url=url):
                self.assert_blocked(self.client.get(url))
        writing = [
            "/api/auth/users/me",
            "/API/auth/users/me/",
            "/api/auth/users/me/?x=1",
            "/api/auth/users/me/?_method=GET",
            "/api/auth/users//me/",
            "/api/auth/users/me/.",
            "/api/auth/users/%6De/",
            "/api/auth/users/me/%2F",
        ]
        for url in writing:
            for method in ("post", "put", "patch", "delete"):
                with self.subTest(url=url, method=method):
                    self.assert_blocked(getattr(self.client, method)(url, {LOGIN: other_login("x")}, format="json"))
        self.assert_still_blocked()

    def test_method_override_headers_change_nothing(self):
        body = {LOGIN: other_login("override")}
        for header in ("HTTP_X_HTTP_METHOD_OVERRIDE", "HTTP_X_METHOD_OVERRIDE", "HTTP_X_HTTP_METHOD"):
            with self.subTest(header=header):
                # Una lettura con l'header di una scrittura resta una lettura.
                self.client.generic("GET", ME, data=b'{"x": 1}', content_type="application/json", **{header: "PATCH"})
                # Una scrittura che si dice lettura resta bloccata.
                self.assert_blocked(self.client.patch(ME, body, format="json", **{header: "GET"}))
                self.assert_blocked(self.client.post(ME, body, format="json", **{header: "GET"}))
                self.assert_blocked(self.client.post("/api/auth/mfa/totp/setup/", {}, format="json", **{header: "GET"}))
        self.assert_still_blocked()

    def test_every_named_route_with_every_method_through_the_whole_stack(self):
        routes = named_routes(self.target.pk)
        self.assertTrue(ALWAYS | READ_ONLY <= set(routes))
        tried = 0
        for name, url in sorted(routes.items()):
            for method in (*sorted(SAFE), *WRITES):
                passes = name in ALWAYS or (name in READ_ONLY and method in SAFE)
                if passes:
                    # Le rotte ammesse non si chiamano qui: uscita e cambio cambierebbero la sessione.
                    continue
                with self.subTest(name=name, method=method):
                    self.assert_blocked(self.client.generic(method, url, data=b"{}", content_type="application/json"))
                    tried += 1
        self.assertGreater(tried, 50)
        self.assert_still_blocked()

    def test_the_two_factor_views_are_blocked(self):
        for url in (
            "/api/auth/mfa/",
            "/api/auth/mfa/totp/setup/",
            "/api/auth/mfa/totp/confirm/",
            "/api/auth/mfa/totp/",
            "/api/auth/mfa/backup-codes/",
            "/api/auth/mfa/passkey/register-options/",
            "/api/auth/mfa/passkey/register/",
            "/api/auth/mfa/passkeys/1/",
            "/api/auth/mfa/verify/",
            "/api/auth/mfa/passkey/login-options/",
        ):
            for method in ("get", "post", "delete"):
                with self.subTest(url=url, method=method):
                    self.assert_blocked(getattr(self.client, method)(url, {"code": "123456"}, format="json"))
        self.assert_still_blocked()

    def test_unnamed_and_non_api_routes_are_blocked(self):
        for url in ("/", "/site-admin/", "/site-admin/login/", "/admin/", "/accounts/login/", "/static/x.css"):
            for method in ("get", "post"):
                with self.subTest(url=url, method=method):
                    self.assert_blocked(getattr(self.client, method)(url))

    def test_the_login_and_reset_views_are_blocked_for_the_blocked_session(self):
        for url, body in (
            ("/api/auth/login/", {LOGIN: self.staff.get_username(), "password": PASSWORD}),
            ("/api/auth/users/reset_password/", {LOGIN: self.target.get_username()}),
            ("/api/auth/users/reset_password_confirm/", {"uid": "x", "token": "y", "new_password": NEW_PASSWORD}),
        ):
            with self.subTest(url=url):
                self.assert_blocked(self.client.post(url, body, format="json"))
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.target.pk)

    def test_the_temporary_password_is_not_accepted_as_the_new_one(self):
        for new in (self.temporary,):
            for fmt in ("json", "multipart"):
                with self.subTest(fmt=fmt):
                    response = self.client.post(
                        "/api/auth/users/set_password/",
                        {"current_password": self.temporary, "new_password": new},
                        format=fmt,
                    )
                    self.assertEqual(response.status_code, 400)
                    self.assertIn("new_password", response.json())
        self.assert_still_blocked()
        self.assertTrue(get_user_model().objects.get(pk=self.target.pk).check_password(self.temporary))

    def test_the_block_survives_a_new_login_and_ends_only_with_the_change(self):
        self.assertEqual(self.client.post("/api/auth/logout/").status_code, 204)
        self.assertEqual(login(self.client, self.target, self.temporary).status_code, 204)
        self.assert_blocked(self.client.get("/api/auth/mfa/"))
        changed = self.client.post(
            "/api/auth/users/set_password/",
            {"current_password": self.temporary, "new_password": NEW_PASSWORD},
            format="json",
        )
        self.assertEqual(changed.status_code, 204)
        # La password provvisoria non vale più, la nuova sì e senza blocco.
        self.assertEqual(login(self.client, self.target, self.temporary).status_code, 400)
        self.assertEqual(login(self.client, self.target, NEW_PASSWORD).status_code, 204)
        self.assertEqual(self.client.get("/api/auth/mfa/").status_code, 200)

    def test_a_session_opened_before_the_reset_is_closed(self):
        luigi = make_user("luigi", email="l@example.it")
        earlier = APIClient()
        self.assertEqual(login(earlier, luigi, PASSWORD).status_code, 204)
        self.assertEqual(earlier.get(ME).status_code, 200)
        temporary = passwords.issue_temporary_password(self.staff, luigi, confirmed=True)
        # La sessione di prima non legge più niente, nemmeno il profilo, e non cambia la password.
        for url in (ME, "/api/auth/mfa/"):
            with self.subTest(url=url):
                response = earlier.get(url)
                self.assertEqual(response.status_code, 403)
                self.assertNotIn("password_change_required", response.json())
        for current in (PASSWORD, temporary):
            response = earlier.post(
                "/api/auth/users/set_password/",
                {"current_password": current, "new_password": NEW_PASSWORD},
                format="json",
            )
            self.assertEqual(response.status_code, 403)
        self.assertNotIn("_auth_user_id", earlier.session)
        luigi.refresh_from_db()
        self.assertTrue(luigi.check_password(temporary))
        self.assertTrue(passwords.requires_password_change(luigi))

    def test_another_authentication_does_not_skip_the_block(self):
        # Un membro dello staff con la password provvisoria che entra con Basic invece che con la sessione.
        # Le viste leggono le classi di autenticazione all'import: si cambiano sulla base di DRF.
        basic = [SessionAuthentication, BasicAuthentication]
        blocked_staff = make_user("blockedstaff", email="bs@example.it", is_staff=True)
        temporary = passwords.issue_temporary_password(self.root, blocked_staff, confirmed=True)
        credentials = base64.b64encode(f"{blocked_staff.get_username()}:{temporary}".encode()).decode()
        client = APIClient(HTTP_AUTHORIZATION=f"Basic {credentials}")
        with mock.patch.object(APIView, "authentication_classes", basic):
            # Prima la prova che Basic funziona: lo stesso staff con una password normale entra.
            normal = base64.b64encode(f"{self.staff.get_username()}:{PASSWORD}".encode()).decode()
            self.assertEqual(APIClient(HTTP_AUTHORIZATION=f"Basic {normal}").get(URL).status_code, 200)
            for url in ("/api/auth/mfa/", URL):
                with self.subTest(url=url):
                    self.assert_blocked(client.get(url))
            self.assert_blocked(client.patch(detail(self.target), {"is_active": False}, format="json"))
        self.assertTrue(get_user_model().objects.get(pk=self.target.pk).is_active)


class RecoveryOfTheTemporaryPasswordTests(TestCase):
    """After the first answer nobody reads the temporary password again, anywhere."""

    def setUp(self):
        cache.clear()
        self.root = make_user("root", is_staff=True, is_superuser=True)
        self.staff = make_user("staff", is_staff=True)
        self.target = make_user("mario", email="m@example.it")
        self.api = session_client(self.staff)

    def assert_not_in_answer(self, response, secret):
        self.assertNotIn(secret.encode(), response.content)
        for header, value in response.items():
            self.assertNotIn(secret, value, f"the password is in the header {header}")
        for cookie in response.cookies.values():
            self.assertNotIn(secret, cookie.value)

    def assert_not_cached(self, response):
        control = response["Cache-Control"]
        self.assertIn("no-store", control)
        self.assertIn("private", control)
        self.assertNotIn("public", control)

    @override_settings(REST_FRAMEWORK=HANDLER, FMC_LOG_DOMAINS={"SYS": "system"})
    def test_the_reset_shows_the_password_once_and_nowhere_else(self):
        leaks = Leaks(self)
        reset = f"{detail(self.target)}reset-password/"
        own = {"current_password": PASSWORD}
        answers = [self.api.post(reset, own, format="json")]
        self.assertEqual(answers[0].status_code, 409)
        first = self.api.post(reset, {"confirm": True, **own}, format="json")
        self.assertEqual(first.status_code, 200)
        self.assert_not_cached(first)
        password = first.json()["temporary_password"]
        self.assertEqual(set(first.json()), {"temporary_password"})
        self.assertGreaterEqual(len(password.replace(passwords.SEPARATOR, "")), 16)
        for header, value in first.items():
            self.assertNotIn(password, value, header)
        # Dopo la prima risposta: rilettura, elenco, dettaglio, metadati, metodi diversi.
        answers += [
            self.api.get(reset),
            self.api.head(reset),
            self.api.options(reset),
            self.api.get(URL),
            self.api.get(detail(self.target)),
            self.api.options(detail(self.target)),
            self.api.options(URL),
        ]
        for response in answers[1:3]:
            self.assertEqual(response.status_code, 405)
        # La stessa richiesta ripetuta dà un'altra password e la prima smette di valere.
        second = self.api.post(reset, {"confirm": True, **own}, format="json")
        self.assertEqual(second.status_code, 200)
        again = second.json()["temporary_password"]
        self.assertNotEqual(again, password)
        self.assert_not_in_answer(second, password)
        target = APIClient()
        self.assertEqual(login(target, self.target, password).status_code, 400)
        self.assertEqual(login(target, self.target, again).status_code, 204)
        # Gli errori dell'utente bloccato non ripetono la password.
        answers += [
            target.post("/api/auth/users/set_password/", {"current_password": again, "new_password": again}),
            target.post("/api/auth/users/set_password/", {"current_password": "wrong", "new_password": again}),
            target.post("/api/auth/users/set_password/", {"current_password": again, "new_password": "short"}),
            target.get(ME),
            target.get("/api/auth/mfa/"),
        ]
        for response in answers:
            with self.subTest(status=response.status_code):
                self.assert_not_in_answer(response, password)
                self.assert_not_in_answer(response, again)
        self.assertTrue(Log.objects.exists(), "the exception handler wrote no row: the log check proves nothing")
        stored = get_user_model().objects.get(pk=self.target.pk).password
        self.assertTrue(stored.startswith("md5$"), "only the hash is stored")
        for secret in (password, again):
            leaks.assert_nowhere(self, secret)

    @override_settings(REST_FRAMEWORK=HANDLER, FMC_LOG_DOMAINS={"SYS": "system"})
    def test_the_creation_shows_the_password_once_and_nowhere_else(self):
        leaks = Leaks(self)
        body = {LOGIN: other_login("nuovo"), "password": "Chosen-by-staff-1", "temporary_password": "Chosen-2-x"}
        created = self.api.post(URL, body, format="json")
        self.assertEqual(created.status_code, 201)
        self.assert_not_cached(created)
        password = created.json()["temporary_password"]
        self.assertNotIn(password, {"Chosen-by-staff-1", "Chosen-2-x"})
        user = get_user_model().objects.get(pk=created.json()["id"])
        self.assertTrue(user.check_password(password))
        self.assertFalse(user.check_password("Chosen-by-staff-1"))
        for response in (
            self.api.post(URL, body, format="json"),  # stessa richiesta: utente già esistente
            self.api.get(URL),
            self.api.get(detail(user)),
            self.api.patch(detail(user), {"is_active": True}, format="json"),
            self.api.options(URL),
        ):
            with self.subTest(status=response.status_code):
                self.assert_not_in_answer(response, password)
        leaks.assert_nowhere(self, password)

    def test_the_signal_of_the_reset_carries_no_password(self):
        calls = []

        def receive(sender, **kwargs):
            calls.append(kwargs)

        fmc_signals.temporary_password_issued.connect(receive, weak=False)
        self.addCleanup(fmc_signals.temporary_password_issued.disconnect, receive)
        body = {"confirm": True, "current_password": PASSWORD}
        response = self.api.post(f"{detail(self.target)}reset-password/", body, format="json")
        password = response.json()["temporary_password"]
        self.assertEqual(len(calls), 1)
        self.assertNotIn(password, repr(calls[0]))
        # Nemmeno nello stato dell'oggetto utente passato ai receiver (Django tiene la password in `_password`).
        self.assertIsNone(getattr(calls[0]["user"], "_password", None))
        self.assertNotIn(password, repr(vars(calls[0]["user"])))
        self.assertNotIn(password, repr(calls[0]["request"].data))


class HierarchyAttackTests(TestCase):
    def setUp(self):
        cache.clear()
        self.root = make_user("root", is_staff=True, is_superuser=True)
        self.other_root = make_user("otherroot", is_staff=True, is_superuser=True)
        self.staff = make_user("staff", is_staff=True)
        self.other_staff = make_user("otherstaff", is_staff=True)
        self.plain = make_user("plain", email="p@example.it")

    def attempts_on(self, target):
        """Every write of the management API on `target`, as (label, method, url, body)."""
        put_body = {LOGIN: target.get_username(), "email": target.email, "is_active": False}
        return [
            ("deactivate", "patch", detail(target), {"is_active": False}),
            ("deactivate as text", "patch", detail(target), {"is_active": "false"}),
            ("remove staff", "patch", detail(target), {"is_staff": False}),
            ("remove superuser", "patch", detail(target), {"is_superuser": False}),
            ("change login", "patch", detail(target), {LOGIN: other_login("renamed")}),
            ("change email", "patch", detail(target), {"email": "attacker@example.it"}),
            ("put", "put", detail(target), put_body),
            ("reset", "post", f"{detail(target)}reset-password/", {"confirm": True, "current_password": PASSWORD}),
            ("mfa reset", "post", f"{detail(target)}mfa-reset/", {"current_password": PASSWORD}),
            ("delete", "delete", detail(target), {"current_password": PASSWORD}),
        ]

    def run_refused(self, actor, target, attempts, expected=403):
        api = session_client(actor)
        before = snapshot(target)
        for label, method, url, body in attempts:
            with self.subTest(attempt=label):
                response = getattr(api, method)(url, body, format="json")
                if isinstance(expected, int):
                    self.assertEqual(response.status_code, expected, response.content)
                else:
                    self.assertIn(response.status_code, expected, response.content)
                self.assertNotIn(b"temporary_password", response.content)
        self.assertEqual(snapshot(target), before)

    def test_staff_against_a_superuser(self):
        self.run_refused(self.staff, self.root, self.attempts_on(self.root))
        # Anche il dettaglio e l'elenco non danno modo di agire: il superuser è solo letto.
        api = session_client(self.staff)
        self.assertEqual(api.get(detail(self.root)).status_code, 200)

    def test_staff_cannot_grant_superuser_or_staff_in_any_spelling(self):
        api = session_client(self.staff)
        before = snapshot(self.plain)
        users = get_user_model().objects.count()
        for field in ("is_superuser", "is_staff"):
            for value in (True, "true", "True", 1, "1", "on", "yes"):
                with self.subTest(field=field, value=value):
                    self.assertEqual(api.patch(detail(self.plain), {field: value}, format="json").status_code, 403)
                    self.assertEqual(api.patch(detail(self.plain), {field: value}).status_code, 403)
                    created = api.post(URL, {LOGIN: other_login(f"new{field}{value}"), field: value}, format="json")
                    self.assertEqual(created.status_code, 403)
                    self.assertNotIn(b"temporary_password", created.content)
        self.assertEqual(snapshot(self.plain), before)
        self.assertEqual(get_user_model().objects.count(), users)

    def test_extra_fields_of_the_body_are_ignored(self):
        group = Group.objects.create(name="admins")
        permission = Permission.objects.first()
        api = session_client(self.staff)
        body = {
            "id": self.root.pk,
            "pk": self.root.pk,
            "password": "Chosen-by-staff-1",
            "temporary_password": "Chosen-by-staff-1",
            "groups": [group.pk],
            "user_permissions": [permission.pk],
            "last_login": None,
            "is_superuser": False,
            "is_staff": False,
        }
        root_before = snapshot(self.root)
        response = api.patch(detail(self.plain), body, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["id"], self.plain.pk)
        plain = get_user_model().objects.get(pk=self.plain.pk)
        self.assertTrue(plain.check_password(PASSWORD))
        self.assertFalse(plain.check_password("Chosen-by-staff-1"))
        self.assertEqual(list(plain.groups.all()), [])
        self.assertEqual(list(plain.user_permissions.all()), [])
        self.assertFalse(plain.is_superuser or plain.is_staff)
        self.assertEqual(snapshot(self.root), root_before)

    def test_the_id_in_the_body_does_not_move_the_reset_to_another_user(self):
        api = session_client(self.staff)
        root_before = snapshot(self.root)
        body = {"confirm": True, "id": self.root.pk, "pk": self.root.pk, "user": self.root.pk}
        body["current_password"] = PASSWORD
        response = api.post(f"{detail(self.plain)}reset-password/", body, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(snapshot(self.root), root_before)
        plain = get_user_model().objects.get(pk=self.plain.pk)
        self.assertTrue(plain.check_password(response.json()["temporary_password"]))

    def test_ids_that_do_not_exist_or_are_not_numbers(self):
        api = session_client(self.staff)
        for pk in ("0", "-1", "999999", "abc", f"{self.root.pk}.0", f"{self.root.pk}%20", "1;2"):
            with self.subTest(pk=pk):
                body = {"confirm": True, "current_password": PASSWORD}
                response = api.post(f"{URL}{pk}/reset-password/", body, format="json")
                self.assertIn(response.status_code, (400, 403, 404))
                self.assertNotIn(b"temporary_password", response.content)
        self.assertTrue(get_user_model().objects.get(pk=self.root.pk).check_password(PASSWORD))

    def test_staff_against_themselves(self):
        own = {"current_password": PASSWORD}
        attempts = [
            ("reset", "post", f"{detail(self.staff)}reset-password/", {"confirm": True, **own}),
            ("mfa reset", "post", f"{detail(self.staff)}mfa-reset/", own),
            ("delete", "delete", detail(self.staff), own),
            ("deactivate", "patch", detail(self.staff), {"is_active": False}),
            ("deactivate 0", "patch", detail(self.staff), {"is_active": 0}),
            ("deactivate text", "patch", detail(self.staff), {"is_active": "off"}),
            ("promote", "patch", detail(self.staff), {"is_superuser": True}),
            ("remove own staff", "patch", detail(self.staff), {"is_staff": False}),
        ]
        self.run_refused(self.staff, self.staff, attempts)
        self.run_refused(
            self.staff,
            self.staff,
            [
                ("own login", "patch", detail(self.staff), {LOGIN: other_login("mine")}),
                ("own email", "patch", detail(self.staff), {"email": "mine@example.it"}),
            ],
            expected=(400, 403),
        )

    def test_a_superuser_against_themselves(self):
        own = {"current_password": PASSWORD}
        attempts = [
            ("reset", "post", f"{detail(self.root)}reset-password/", {"confirm": True, **own}),
            ("mfa reset", "post", f"{detail(self.root)}mfa-reset/", own),
            ("delete", "delete", detail(self.root), own),
            ("deactivate", "patch", detail(self.root), {"is_active": False}),
            ("remove superuser", "patch", detail(self.root), {"is_superuser": False}),
            ("remove superuser 0", "patch", detail(self.root), {"is_superuser": 0}),
            ("remove superuser text", "patch", detail(self.root), {"is_superuser": "false"}),
            (
                "put without superuser",
                "put",
                detail(self.root),
                {LOGIN: self.root.get_username(), "email": self.root.email, "is_superuser": False},
            ),
        ]
        self.run_refused(self.root, self.root, attempts)

    def test_a_superuser_on_another_superuser(self):
        api = session_client(self.root)
        body = {"confirm": True, "current_password": PASSWORD}
        response = api.post(f"{detail(self.other_root)}reset-password/", body, format="json")
        self.assertEqual(response.status_code, 200)
        other = get_user_model().objects.get(pk=self.other_root.pk)
        self.assertTrue(other.check_password(response.json()["temporary_password"]))
        own = {"current_password": PASSWORD}
        self.assertEqual(api.post(f"{detail(self.other_root)}mfa-reset/", own, format="json").status_code, 204)
        self.assertEqual(api.patch(detail(self.other_root), {"is_superuser": False}, format="json").status_code, 200)
        self.assertFalse(get_user_model().objects.get(pk=self.other_root.pk).is_superuser)

    def test_staff_on_another_staff_member(self):
        api = session_client(self.staff)
        self.assertEqual(api.patch(detail(self.other_staff), {"is_staff": False}, format="json").status_code, 403)
        self.assertTrue(get_user_model().objects.get(pk=self.other_staff.pk).is_staff)
        body = {"confirm": True, "current_password": PASSWORD}
        response = api.post(f"{detail(self.other_staff)}reset-password/", body, format="json")
        self.assertEqual(response.status_code, 200)

    def test_a_plain_user_and_an_anonymous_do_nothing(self):
        for actor in (self.plain, None):
            api = session_client(actor) if actor else APIClient()
            for target in (self.root, self.staff, self.other_staff):
                before = snapshot(target)
                for label, method, url, body in [*self.attempts_on(target), ("read", "get", detail(target), None)]:
                    with self.subTest(actor=actor and actor.pk, target=target.pk, attempt=label):
                        response = getattr(api, method)(url, body, format="json")
                        self.assertIn(response.status_code, (401, 403))
                self.assertEqual(snapshot(target), before)
            created = api.post(URL, {LOGIN: other_login("intruder")}, format="json")
            self.assertIn(created.status_code, (401, 403))
            self.assertIn(api.get(URL).status_code, (401, 403))

    def test_a_lookalike_of_the_superuser_login_is_refused(self):
        api = session_client(self.staff)
        root_login = self.root.get_username()
        lookalikes = [root_login.upper(), root_login.capitalize(), f" {root_login} "]
        if not EMAIL_LOGIN:
            # Lettere a larghezza piena: in forma NFKC diventano il nome del superuser.
            lookalikes.append("".join(chr(ord(c) + 0xFEE0) for c in root_login))
        users = get_user_model().objects.count()
        for value in lookalikes:
            with self.subTest(value=value):
                self.assertEqual(api.post(URL, {LOGIN: value}, format="json").status_code, 400)
                self.assertEqual(api.patch(detail(self.plain), {LOGIN: value}, format="json").status_code, 400)
        self.assertEqual(get_user_model().objects.count(), users)
        self.assertEqual(get_user_model().objects.get(pk=self.plain.pk).get_username(), self.plain.get_username())

    @username_login_only
    def test_the_login_with_another_case_reaches_the_same_user(self):
        # Con il nome utente senza maiuscole: "ROOT" entra come "root", mai come un altro utente.
        client = APIClient()
        self.assertEqual(login(client, self.root, PASSWORD).status_code, 204)
        response = client.post("/api/auth/login/", {LOGIN: "ROOT", "password": PASSWORD}, format="json")
        self.assertEqual(response.status_code, 204)
        self.assertEqual(int(client.session["_auth_user_id"]), self.root.pk)


class DeletionAttackTests(TestCase):
    def setUp(self):
        cache.clear()
        self.staff = make_user("staff", is_staff=True)
        self.api = session_client(self.staff)

    def assert_refused_with_traces(self, user):
        response = self.api.delete(detail(user), {"current_password": PASSWORD}, format="json")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "user_has_traces")
        self.assertTrue(get_user_model().objects.filter(pk=user.pk).exists())

    def test_a_user_who_logged_in_is_never_deleted(self):
        user = make_user("logged")
        self.assertEqual(login(APIClient(), user, PASSWORD).status_code, 204)
        # Il tentativo di cancellare la traccia passa da un campo in sola lettura: non cambia niente.
        self.assertEqual(self.api.patch(detail(user), {"last_login": None}, format="json").status_code, 200)
        self.assert_refused_with_traces(user)

    def test_a_user_linked_by_a_record_or_a_log_row_is_never_deleted(self):
        author = make_user("author")
        Document.objects.create(title="Doc", created_by=author)
        self.assert_refused_with_traces(author)
        logged = make_user("inlog")
        Log.objects.create(
            domain="SYS",
            object_code="00",
            code="SYS0000",
            severity="I",
            action="update",
            summary="x",
            created_by=logged,
        )
        self.assert_refused_with_traces(logged)

    def test_a_user_with_only_a_temporary_password_is_deleted(self):
        created = self.api.post(URL, {LOGIN: other_login("fresh")}, format="json")
        self.assertEqual(created.status_code, 201)
        pk = created.json()["id"]
        own = {"current_password": PASSWORD}
        self.assertEqual(self.api.delete(f"{URL}{pk}/", own, format="json").status_code, 204)
        self.assertFalse(get_user_model().objects.filter(pk=pk).exists())
        self.assertFalse(PasswordChangeRequired.objects.filter(user_id=pk).exists())


class ConfirmationAttackTests(TestCase):
    def setUp(self):
        cache.clear()
        self.staff = make_user("staff", is_staff=True)
        self.target = make_user("mario", email="m@example.it")
        self.api = session_client(self.staff)
        self.reset = f"{detail(self.target)}reset-password/"

    def assert_untouched(self):
        target = get_user_model().objects.get(pk=self.target.pk)
        self.assertTrue(target.check_password(PASSWORD))
        self.assertFalse(PasswordChangeRequired.objects.filter(user_id=self.target.pk).exists())

    def test_anything_but_an_explicit_yes_is_refused(self):
        conflicts = [{}, {"confirm": False}, {"confirm": "false"}, {"confirm": 0}, {"confirm": "0"}]
        conflicts += [{"confirm": "no"}, {"confirm": "off"}, {"confirmed": True}, {"Confirm": True}]
        own = {"current_password": PASSWORD}
        for body in conflicts:
            with self.subTest(body=body):
                response = self.api.post(self.reset, {**body, **own}, format="json")
                self.assertEqual(response.status_code, 409)
                self.assertNotIn(b"temporary_password", response.content)
                self.assert_untouched()
        for body in ({"confirm": ""}, {"confirm": None}, {"confirm": "maybe"}, {"confirm": []}, {"confirm": {}}):
            with self.subTest(body=body):
                response = self.api.post(self.reset, {**body, **own}, format="json")
                self.assertIn(response.status_code, (400, 409))
                self.assertNotIn("current_password", response.json())
                self.assert_untouched()
        # Il sì nella query string o in un header non vale: solo nel corpo.
        self.assertEqual(self.api.post(f"{self.reset}?confirm=true", own, format="json").status_code, 409)
        self.assertEqual(self.api.post(self.reset, own, format="json", HTTP_X_CONFIRM="true").status_code, 409)
        self.assertEqual(self.api.post(self.reset, {"confirm": "false", **own}).status_code, 409)
        self.assert_untouched()
        self.assertEqual(self.api.post(self.reset, {"confirm": True, **own}, format="json").status_code, 200)

    @username_login_only
    def test_a_user_without_email_needs_no_confirmation(self):
        luigi = make_user("luigi")
        own = {"current_password": PASSWORD}
        response = self.api.post(f"{detail(luigi)}reset-password/", own, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(get_user_model().objects.get(pk=luigi.pk).check_password(response.json()["temporary_password"]))


class ExpiryAttackTests(TestCase):
    def setUp(self):
        cache.clear()
        self.staff = make_user("staff", is_staff=True)
        self.target = make_user("mario", email="m@example.it")
        self.temporary = passwords.issue_temporary_password(self.staff, self.target, confirmed=True)

    def age(self, seconds):
        PasswordChangeRequired.objects.filter(user=self.target).update(
            created_at=timezone.now() - timedelta(seconds=seconds)
        )

    @override_settings(PASSWORD_RESET_TIMEOUT=60)
    def test_an_expired_password_does_not_log_in_and_looks_like_a_wrong_one(self):
        self.age(61)
        client = APIClient()
        expired = login(client, self.target, self.temporary)
        wrong = login(client, self.target, "wrong-password-123")
        self.assertEqual(expired.status_code, 400)
        self.assertEqual(expired.json(), wrong.json())
        self.assertNotIn("_auth_user_id", client.session)
        # Il nome scritto in un altro modo non salta il controllo.
        variant = self.target.get_username().upper()
        response = client.post("/api/auth/login/", {LOGIN: variant, "password": self.temporary}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("_auth_user_id", client.session)

    @override_settings(PASSWORD_RESET_TIMEOUT=60)
    def test_before_the_expiry_it_works_and_a_new_reset_starts_again(self):
        self.age(50)
        self.assertEqual(login(APIClient(), self.target, self.temporary).status_code, 204)
        self.age(120)
        fresh = passwords.issue_temporary_password(self.staff, self.target, confirmed=True)
        self.assertEqual(login(APIClient(), self.target, self.temporary).status_code, 400)
        self.assertEqual(login(APIClient(), self.target, fresh).status_code, 204)

    @override_settings(PASSWORD_RESET_TIMEOUT=60, ROOT_URLCONF=THIS_URLCONF, TEMPLATES=LOGIN_TEMPLATES)
    def test_an_expired_password_does_not_open_a_session_through_another_login_page(self):
        # La pagina di accesso di Django (quella dell'admin è la stessa) con la password scaduta.
        staff_target = make_user("stafftarget", email="st@example.it", is_staff=True)
        root = make_user("root", is_staff=True, is_superuser=True)
        temporary = passwords.issue_temporary_password(root, staff_target, confirmed=True)
        PasswordChangeRequired.objects.filter(user=staff_target).update(
            created_at=timezone.now() - timedelta(seconds=61)
        )
        client = APIClient()
        response = client.post("/accounts/login/", {"username": staff_target.get_username(), "password": temporary})
        self.assertNotEqual(response.status_code, 302, "the expired temporary password opened a session")
        self.assertNotIn("_auth_user_id", client.session)
        # Con la sessione, la password scaduta diventerebbe definitiva con il cambio.
        changed = client.post(
            "/api/auth/users/set_password/",
            {"current_password": temporary, "new_password": NEW_PASSWORD},
            format="json",
        )
        self.assertNotEqual(changed.status_code, 204)
        self.assertFalse(get_user_model().objects.get(pk=staff_target.pk).check_password(NEW_PASSWORD))


# --- PostgreSQL: richieste contemporanee ---------------------------------------------------------------

WAIT = 2
JOIN = 30


class Worker(threading.Thread):
    """A thread with its own connection, started by `release()`; keeps its result or its error."""

    def __init__(self, work, name):
        super().__init__(name=name)
        self.work = work
        self.result = None
        self.error = None
        self.ready = threading.Event()
        self.go = threading.Event()

    def run(self):
        try:
            connection.ensure_connection()
            self.ready.set()
            self.go.wait(JOIN)
            self.result = self.work()
        except BaseException as error:  # noqa: BLE001 - il test la guarda dopo
            self.error = error
        finally:
            self.ready.set()
            connection.close()

    def release(self):
        self.go.set()


@skipUnlessDBFeature("has_select_for_update")
class StaffWriteWhileAPromotionIsInFlightTests(TransactionTestCase):
    """A superuser promotes a user while a staff member acts on them: the staff must see the superuser.

    The promotion is written and held open for WAIT seconds; the staff request starts right after the
    write, reads the user as it was and then meets the row: whatever it does must respect what it finds.
    """

    def setUp(self):
        self.staff = make_user("staff", is_staff=True)
        self.target = make_user("target", email="t@example.it")

    def race(self, staff_request):
        promoted = threading.Event()
        never = threading.Event()

        def promote():
            with transaction.atomic():
                get_user_model().objects.filter(pk=self.target.pk).update(is_superuser=True, is_staff=True)
                promoted.set()
                never.wait(timeout=WAIT)

        def act():
            api = APIClient()
            api.force_authenticate(get_user_model().objects.get(pk=self.staff.pk))
            return staff_request(api)

        promoter, actor = Worker(promote, "promoter"), Worker(act, "staff")
        for worker in (promoter, actor):
            worker.start()
        for worker in (promoter, actor):
            worker.ready.wait(JOIN)
        promoter.release()
        self.assertTrue(promoted.wait(JOIN))
        actor.release()
        for worker in (promoter, actor):
            worker.join(JOIN)
            self.assertFalse(worker.is_alive(), f"{worker.name} is stuck")
        self.assertIsNone(promoter.error)
        self.assertIsNone(actor.error)
        return actor.result

    def test_the_deletion_does_not_remove_a_user_promoted_meanwhile(self):
        own = {"current_password": PASSWORD}
        response = self.race(lambda api: api.delete(detail(self.target), own, format="json"))
        target = get_user_model().objects.filter(pk=self.target.pk).first()
        self.assertIsNotNone(target, f"a staff member deleted a superuser (answer {response.status_code})")
        self.assertTrue(target.is_superuser)

    def test_an_edit_does_not_undo_a_promotion_made_meanwhile(self):
        response = self.race(lambda api: api.patch(detail(self.target), {"email": "x@example.it"}, format="json"))
        target = get_user_model().objects.get(pk=self.target.pk)
        self.assertTrue(
            target.is_superuser, f"a staff edit removed the superuser status (answer {response.status_code})"
        )
        self.assertEqual(target.email, "t@example.it", "a staff member changed the email of a superuser")
