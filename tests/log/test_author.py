"""
Who started a row (L32): user, anonymous, command or system, never an empty author.

The order is: authenticated user (of the request when the row is written, or explicit), then a request or an
explicit anonymous user, then `log_context(command=...)`, then the command of manage.py or django-admin, then
system.
"""

import os
from io import StringIO
from unittest.mock import patch

import django
from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.management import call_command
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, override_settings
from rest_framework.test import APIClient

from fmc_django.auth import signals
from fmc_django.system.log import LogCode, log_context, log_created, log_event
from fmc_django.system.log.middleware import LogContextMiddleware
from fmc_django.system.log.models import Log
from tests.models import Document

SENT = LogCode("TST", "ML", 4, "I")
RESET = LogCode("TST", "AU", 5, "W")
DOMAINS = {"TST": "tests", "SYS": "system"}
MANAGE = os.path.join("srv", "app", "django", "manage.py")
MODULE_RUN = os.path.join(os.path.dirname(django.__file__), "__main__.py")


def argv(*values):
    return patch("sys.argv", list(values))


class AuthorTestCase(TestCase):
    def setUp(self):
        # A process that no command started: the tests that need another one patch it again.
        patcher = argv("gunicorn", "config.wsgi")
        patcher.start()
        self.addCleanup(patcher.stop)

    def user(self, name="staff1", **extra):
        return get_user_model().objects.create_user(name, password="x-long-password", **extra)

    def written(self, **context):
        """One row written inside log_context(**context), as (created_by, created_by_name, author_kind)."""
        with log_context(**context):
            log_event(SENT, "create", info="x")
        return self.author(Log.objects.latest("pk"))

    def author(self, row):
        return row.created_by, row.created_by_name, row.detail.get("author_kind")

    def request(self, user=None):
        request = RequestFactory().get("/api/x/")
        if user is not None:
            request.user = user
        return request


@override_settings(FMC_LOG_DOMAINS=DOMAINS)
class AuthorOrderTests(AuthorTestCase):
    def test_nothing_known_is_the_system(self):
        self.assertEqual(self.written(), (None, "system", "system"))

    def test_an_explicit_user(self):
        user = self.user()
        self.assertEqual(self.written(user=user), (user, "staff1", "user"))

    def test_the_user_of_the_request_read_when_the_row_is_written(self):
        user = self.user()
        self.assertEqual(self.written(request=self.request(user)), (user, "staff1", "user"))

    def test_an_anonymous_request(self):
        self.assertEqual(self.written(request=self.request(AnonymousUser())), (None, "anonymous", "anonymous"))

    def test_a_request_without_a_user_is_anonymous(self):
        self.assertEqual(self.written(request=self.request()), (None, "anonymous", "anonymous"))

    def test_an_explicit_anonymous_user(self):
        self.assertEqual(self.written(user=AnonymousUser()), (None, "anonymous", "anonymous"))

    def test_the_command_of_the_context(self):
        self.assertEqual(self.written(command="import_clients"), (None, "import_clients", "command"))

    def test_the_context_command_wins_over_the_one_of_the_process(self):
        with argv(MANAGE, "shell"):
            self.assertEqual(self.written(command="import_clients"), (None, "import_clients", "command"))

    def test_a_user_wins_over_the_command(self):
        user = self.user()
        with argv(MANAGE, "shell"):
            self.assertEqual(self.written(user=user, command="import_clients"), (user, "staff1", "user"))

    def test_a_request_wins_over_the_command(self):
        with argv(MANAGE, "shell"):
            row = self.written(request=self.request(AnonymousUser()), command="import_clients")
        self.assertEqual(row, (None, "anonymous", "anonymous"))

    def test_a_command_inside_the_context_of_a_user_keeps_the_user(self):
        # call_command() from a view: the user who asked for it is still the author.
        user = self.user()
        with log_context(user=user, path="/api/x/"):
            with log_context(command="cleanup_old_logs"):
                log_event(SENT, "create", info="x")
        row = Log.objects.latest("pk")
        self.assertEqual(self.author(row), (user, "staff1", "user"))
        self.assertIn("/api/x/", row.summary)

    def test_a_long_command_name_is_cut_to_the_column(self):
        self.assertEqual(self.written(command="c" * 200), (None, "c" * 150, "command"))

    def test_a_signal_row_written_outside_everything_is_the_system(self):
        log_created("TST", Document.objects.create(title="Offer"))
        self.assertEqual(self.author(Log.objects.get()), (None, "system", "system"))

    def test_the_middleware_gives_anonymous_and_user(self):
        def view(request):
            log_event(SENT, "create", info="x")
            return HttpResponse()

        user = self.user()
        for who, expected in ((AnonymousUser(), (None, "anonymous", "anonymous")), (user, (user, "staff1", "user"))):
            with self.subTest(who=str(who)):
                LogContextMiddleware(view)(self.request(who))
                self.assertEqual(self.author(Log.objects.latest("pk")), expected)


@override_settings(FMC_LOG_DOMAINS=DOMAINS)
class CommandOfTheProcessTests(AuthorTestCase):
    def test_manage_py(self):
        for program in (MANAGE, "manage.py", "./manage.py"):
            with self.subTest(program=program), argv(program, "import_clients", "--verbose"):
                self.assertEqual(self.written(), (None, "import_clients", "command"))

    def test_django_admin(self):
        for program in ("django-admin", os.path.join("venv", "bin", "django-admin"), "django-admin.exe"):
            with self.subTest(program=program), argv(program, "send-reminders"):
                self.assertEqual(self.written(), (None, "send-reminders", "command"))

    def test_python_m_django(self):
        with argv(MODULE_RUN, "migrate"):
            self.assertEqual(self.written(), (None, "migrate", "command"))

    def test_another_module_named_main_is_not_django(self):
        with argv(os.path.join("lib", "uvicorn", "__main__.py"), "config.asgi"):
            self.assertEqual(self.written(), (None, "system", "system"))

    def test_the_servers_are_the_system(self):
        for server in ("runserver", "testserver", "runserver_plus", "runsslserver"):
            with self.subTest(server=server), argv(MANAGE, server, "0.0.0.0:8000"):
                self.assertEqual(self.written(), (None, "system", "system"))

    def test_only_a_plain_name_is_accepted(self):
        for name in ("x;rm -rf", "Mario Rossi", "a.b", "../x", "--help", "--settings=x", "", "nàme"):
            with self.subTest(name=name), argv(MANAGE, name):
                self.assertEqual(self.written(), (None, "system", "system"))

    def test_the_arguments_of_the_command_never_enter(self):
        with argv(MANAGE, "reset_mfa", "mario@example.com"):
            self.assertEqual(self.written(), (None, "reset_mfa", "command"))
        self.assertNotIn("mario", repr(Log.objects.values().latest("pk")))

    def test_a_missing_or_broken_argv_is_the_system(self):
        for values in ([], [""], [MANAGE], [None, "x"]):
            with self.subTest(values=values), patch("sys.argv", values):
                self.assertEqual(self.written(), (None, "system", "system"))


class _BrokenRequest:
    @property
    def user(self):
        raise RuntimeError("session backend down")


class _NamelessUser:
    is_authenticated = True
    pk = 7

    def get_username(self):
        raise RuntimeError("no name")


@override_settings(FMC_LOG_DOMAINS=DOMAINS)
class AuthorFailureTests(AuthorTestCase):
    """A failure while finding the author never breaks the row."""

    def test_a_request_whose_user_cannot_be_read_is_anonymous(self):
        self.assertEqual(self.written(request=_BrokenRequest()), (None, "anonymous", "anonymous"))

    def test_a_user_without_a_readable_name_keeps_a_name(self):
        self.assertEqual(self.written(user=_NamelessUser()), (None, "#7", "user"))

    def test_a_user_that_cannot_be_the_foreign_key_keeps_the_name(self):
        class TokenUser:
            is_authenticated = True
            pk = 3

            def get_username(self):
                return "service"

        self.assertEqual(self.written(user=TokenUser()), (None, "service", "user"))


@override_settings(FMC_LOG_DOMAINS=DOMAINS)
class PackageCommandTests(AuthorTestCase):
    """The commands of the package name themselves, also when they run through call_command()."""

    @override_settings(FMC_LOG_CLEANUP_CODE="SYSLG10I")
    def test_cleanup_old_logs(self):
        call_command("cleanup_old_logs", stdout=StringIO())
        self.assertEqual(self.author(Log.objects.get(code="SYSLG10I")), (None, "cleanup_old_logs", "command"))

    @override_settings(FMC_SETTINGS_ROTATE_CODE="SYSIS11I", SETTINGS_ENCRYPTION_KEY=Fernet.generate_key().decode())
    def test_rotate_encryption_key(self):
        call_command("rotate_encryption_key", stdout=StringIO())
        self.assertEqual(self.author(Log.objects.get(code="SYSIS11I")), (None, "rotate_encryption_key", "command"))

    def test_reset_mfa(self):
        def receiver(sender, user, **kwargs):
            log_event(RESET, "update", info="second factor removed")

        signals.mfa_reset.connect(receiver, weak=False, dispatch_uid="tests.author.mfa")
        self.addCleanup(signals.mfa_reset.disconnect, dispatch_uid="tests.author.mfa")
        user_model = get_user_model()
        login = "mario@example.com" if user_model.USERNAME_FIELD == "email" else "mario"
        self.user(login)
        call_command("reset_mfa", login, stdout=StringIO())
        self.assertEqual(self.author(Log.objects.get(code="TSTAU05W")), (None, "reset_mfa", "command"))


@override_settings(
    FMC_LOG_DOMAINS=DOMAINS,
    ROOT_URLCONF="tests.common.test_exceptions",
    REST_FRAMEWORK={**settings.REST_FRAMEWORK, "EXCEPTION_HANDLER": "fmc_django.common.exceptions.exception_handler"},
)
class RefusedRequestAuthorTests(AuthorTestCase):
    """The rows of the exception handler also where the log middleware is missing."""

    def test_a_refused_request_of_a_logged_user_has_that_user(self):
        api = APIClient()
        user = self.user()
        api.force_authenticate(user)
        self.assertEqual(api.delete("/entries/").status_code, 405)
        self.assertEqual(self.author(Log.objects.get()), (user, "staff1", "user"))

    def test_an_anonymous_refusal_kept_in_the_log_is_anonymous(self):
        from rest_framework.test import APIRequestFactory
        from rest_framework.throttling import ScopedRateThrottle

        from tests.common.test_exceptions import RefusingViewWithLimit

        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {"refusing_test": "100/min"}):
            request = APIRequestFactory().post("/refusing/", {"name": "x"}, format="json")
            self.assertEqual(RefusingViewWithLimit.as_view()(request).status_code, 400)
        self.assertEqual(self.author(Log.objects.get()), (None, "anonymous", "anonymous"))
