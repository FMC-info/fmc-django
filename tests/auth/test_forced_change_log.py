"""The row of the log of a request stopped by the middleware of the forced password change (L12).

The exception handler never sees that request, so the middleware writes its own "access denied" row: one per
request, never two with the bases of the DRF views, none for an anonymous user, and a log that cannot be written
never changes the 403.
"""

import base64
from unittest import mock

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.utils import translation
from rest_framework.authentication import BasicAuthentication, SessionAuthentication
from rest_framework.test import APIClient
from rest_framework.views import APIView

from fmc_django.auth import passwords
from fmc_django.system.log.messages import describe_row
from fmc_django.system.log.models import Log

from .test_temporary_password import MIDDLEWARE, make_user

CODE = "password_change_required"
MFA = "/api/auth/mfa/"
CSRF = "/api/auth/csrf/"
CONSOLE = "fmc_django.auth.middleware"
QUESTION = "fmc_django.auth.forced_change.requires_password_change"
LOG_EVENT = "fmc_django.auth.middleware.log_event"
GET_USER = "fmc_django.auth.backends.ModelBackend.get_user"
HANDLER = {**settings.REST_FRAMEWORK, "EXCEPTION_HANDLER": "fmc_django.common.exceptions.exception_handler"}
DOMAINS = {"SYS": "system", "APP": "application"}


@override_settings(REST_FRAMEWORK=HANDLER, FMC_LOG_DOMAINS=DOMAINS)
class MiddlewareRowTests(TestCase):
    def setUp(self):
        cache.clear()
        root = make_user("root", is_staff=True, is_superuser=True)
        self.blocked = make_user("blocked", email="b@example.it", is_staff=True)
        self.free = make_user("free", email="f@example.it", is_staff=True)
        self.temporary = passwords.issue_temporary_password(root, self.blocked, confirmed=True)
        self.blocked = get_user_model().objects.get(pk=self.blocked.pk)
        self.client = APIClient()
        self.client.force_login(self.blocked)
        Log.objects.all().delete()

    def assert_blocked(self, response):
        self.assertEqual(response.status_code, 403, getattr(response, "content", b""))
        self.assertEqual(response.json()["code"], CODE)

    def test_one_row_with_the_data_of_the_refusal(self):
        body = {"password": "body-secret"}
        self.assert_blocked(self.client.post("/nowhere/?token=query-secret", body, format="json"))
        [row] = Log.objects.all()
        self.assertEqual(
            (row.domain, row.object_code, row.code, row.severity, row.action, row.entity, row.object_id),
            ("SYS", "AU", "SYSAU93W", "W", "rejected", "", ""),
        )
        self.assertEqual((row.created_by, row.created_by_name), (self.blocked, self.blocked.get_username()))
        self.assertEqual(
            row.summary, "REJECTED | '403 POST PasswordChangeRequiredError' | /nowhere/\npassword_change_required"
        )
        self.assertEqual(row.detail["info"], "403 POST PasswordChangeRequiredError")
        self.assertEqual(row.detail["params"], {"method": "POST", "status": 403})
        self.assertIsNone(row.detail["data"])
        self.assertEqual(row.detail["reasons"], [{"code": CODE}])
        with translation.override("en"):
            self.assertEqual(describe_row(row), "Access denied (POST, 403)")
        text = repr(list(Log.objects.values()))
        for secret in ("query-secret", "body-secret", self.temporary):
            self.assertNotIn(secret, text)

    @override_settings(FMC_LOG_SYSTEM_DOMAIN="APP")
    def test_the_row_is_in_the_system_domain(self):
        self.assert_blocked(self.client.get("/nowhere/"))
        self.assertEqual([row.code for row in Log.objects.all()], ["APPAU93W"])

    @override_settings(MIDDLEWARE=[*settings.MIDDLEWARE, "fmc_django.system.log.middleware.LogContextMiddleware"])
    def test_the_same_row_with_the_log_middleware_after_it(self):
        self.assert_blocked(self.client.get("/nowhere/"))
        [row] = Log.objects.all()
        first_line = row.summary.splitlines()[0]
        self.assertEqual((row.created_by, first_line.rsplit(" | ", 1)[-1]), (self.blocked, "/nowhere/"))

    def test_a_drf_route_of_the_package_writes_one_row(self):
        self.assert_blocked(self.client.get(MFA))
        self.assertEqual([row.code for row in Log.objects.all()], ["SYSAU93W"])

    def test_without_the_middleware_the_view_writes_one_row(self):
        with self.settings(MIDDLEWARE=[name for name in settings.MIDDLEWARE if name != MIDDLEWARE]):
            self.assert_blocked(self.client.get(MFA))
        self.assertEqual([row.code for row in Log.objects.all()], ["SYSRQ93W"])
        # The same reasons as the row of the middleware.
        self.assertEqual([row.detail["reasons"] for row in Log.objects.all()], [[{"code": CODE}]])

    def test_a_user_of_another_authentication_gets_one_row_from_the_view(self):
        # La sessione è di chi non è fermato (o non c'è): il middleware lascia passare e scrive solo la vista.
        credentials = base64.b64encode(f"{self.blocked.get_username()}:{self.temporary}".encode()).decode()
        # Prima Basic: con la sessione davanti la vista autenticherebbe l'utente libero.
        authentication = [BasicAuthentication, SessionAuthentication]
        with mock.patch.object(APIView, "authentication_classes", authentication):
            for session in (None, self.free):
                with self.subTest(session=session and session.get_username()):
                    Log.objects.all().delete()
                    client = APIClient(HTTP_AUTHORIZATION=f"Basic {credentials}")
                    if session:
                        client.cookies = self.session_of(session).cookies
                    self.assert_blocked(client.get(MFA))
                    self.assertEqual(Log.objects.count(), 1)

    @staticmethod
    def session_of(user):
        client = APIClient()
        client.force_login(user)
        return client

    def test_a_route_of_the_list_writes_nothing(self):
        self.assertEqual(self.client.get(CSRF).status_code, 204)
        self.assertFalse(Log.objects.exists())

    def test_an_anonymous_request_writes_nothing(self):
        with mock.patch(QUESTION, side_effect=DatabaseError("down")):
            self.assertEqual(APIClient().get("/nowhere/").status_code, 404)
        self.assertFalse(Log.objects.exists())

    def test_a_log_that_cannot_be_written_never_changes_the_403(self):
        for failure in (RuntimeError("secret-value"), DatabaseError("secret-value")):
            with self.subTest(failure=type(failure).__name__):
                with mock.patch(LOG_EVENT, side_effect=failure):
                    with self.assertLogs(CONSOLE, "ERROR") as logs:
                        self.assert_blocked(self.client.get("/nowhere/"))
                [line] = logs.output
                self.assertIn("Could not log the outcome of the request: 403 GET PasswordChangeRequiredError", line)
                self.assertIn(type(failure).__name__, line)
                self.assertNotIn("secret-value", line)

    @override_settings(FMC_LOG_DOMAINS={})
    def test_a_system_domain_that_is_not_declared_does_not_change_the_403(self):
        with self.assertLogs(CONSOLE, "ERROR"):
            self.assert_blocked(self.client.get("/nowhere/"))
        self.assertFalse(Log.objects.exists())

    def test_a_check_that_fails_stops_the_request_and_writes_its_row(self):
        with self.assertLogs("fmc_django", "ERROR"):
            with mock.patch(QUESTION, side_effect=DatabaseError("down")):
                self.assert_blocked(self.client.get("/nowhere/"))
        self.assertEqual([row.code for row in Log.objects.all()], ["SYSAU93W"])

    def test_with_the_database_down_the_403_stays_and_the_console_has_no_text(self):
        with self.assertLogs("fmc_django", "ERROR") as logs:
            with mock.patch(QUESTION, side_effect=DatabaseError("value-of-a-user")):
                with mock.patch(LOG_EVENT, side_effect=DatabaseError("value-of-a-row")):
                    self.assert_blocked(self.client.get("/nowhere/"))
        self.assertEqual(len(logs.output), 2)
        self.assertNotIn("value-of", "".join(logs.output))

    def test_a_user_that_cannot_be_read_is_stopped_and_writes_no_row(self):
        with self.assertLogs("fmc_django", "ERROR") as logs:
            with mock.patch(GET_USER, side_effect=DatabaseError("value-of-a-user")):
                self.assert_blocked(self.client.get("/nowhere/"))
        self.assertFalse(Log.objects.exists())
        self.assertNotIn("value-of-a-user", "".join(logs.output))
