"""Access views of the package: session login with CSRF, logout, password change and reset (AU01, D22).

Le credenziali vanno sotto il campo di accesso del giro (`modes.LOGIN`): "email" con `tests.settings`,
"username" con `tests.settings_username`; "a@example.it" vale come email e come nome utente. Le prove
sugli argomenti dei segnali con `email` valgono solo per l'accesso con l'email; quelle del nome utente
sono in `test_login_field.py`. I flussi completi (email, log, righe bloccate) li provano i progetti.
"""

from unittest import mock

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework.settings import api_settings
from rest_framework.test import APIClient

from fmc_django.auth import signals
from fmc_django.auth.throttling import (
    LoginIpThrottle,
    LoginUserThrottle,
    PasswordChangeThrottle,
    PasswordResetIpThrottle,
)
from fmc_django.system.log.context import current_context

from .modes import LOGIN, email_login_only

PASSWORD = "x-long-password-1"
NEW_PASSWORD = "Another-long-Password-2!"


class Recorder:
    """Collect the calls of a signal for the duration of a test."""

    def __init__(self, test, signal):
        self.calls = []
        signal.connect(self.receive)
        test.addCleanup(signal.disconnect, self.receive)

    def receive(self, sender, **kwargs):
        self.calls.append(kwargs)


class AccessViewTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user("a@example.it", password=PASSWORD)
        self.client = APIClient(enforce_csrf_checks=True)
        self.client.get("/api/auth/csrf/")
        self.csrf = {"HTTP_X_CSRFTOKEN": self.client.cookies["csrftoken"].value}

    def post(self, url, data):
        return self.client.post(url, data, format="json", **self.csrf)

    def test_login_without_csrf_is_refused(self):
        response = APIClient(enforce_csrf_checks=True).post(
            "/api/auth/login/", {LOGIN: "a@example.it", "password": PASSWORD}, format="json"
        )
        self.assertEqual(response.status_code, 403)

    def test_login_opens_the_session_and_sends_the_signal(self):
        recorder = Recorder(self, signals.login_succeeded)
        response = self.post("/api/auth/login/", {LOGIN: "a@example.it", "password": PASSWORD})
        self.assertEqual(response.status_code, 204)
        self.assertIn("sessionid", self.client.cookies)
        self.assertEqual(recorder.calls[0]["user"], self.user)

    @email_login_only
    def test_wrong_password_gives_one_generic_answer(self):
        recorder = Recorder(self, signals.login_failed)
        wrong = self.post("/api/auth/login/", {LOGIN: "a@example.it", "password": "nope-nope-nope"})
        unknown = self.post("/api/auth/login/", {LOGIN: "nobody@example.it", "password": PASSWORD})
        self.assertEqual(wrong.status_code, 400)
        self.assertEqual(wrong.json(), unknown.json())
        self.assertEqual([c["email"] for c in recorder.calls], ["a@example.it", "nobody@example.it"])

    def test_logout_sends_the_signal_and_closes_the_session(self):
        recorder = Recorder(self, signals.logged_out)
        self.post("/api/auth/login/", {LOGIN: "a@example.it", "password": PASSWORD})
        self.csrf = {"HTTP_X_CSRFTOKEN": self.client.cookies["csrftoken"].value}
        self.assertEqual(self.post("/api/auth/logout/", {}).status_code, 204)
        self.assertEqual(recorder.calls[0]["user"], self.user)
        self.assertEqual(self.post("/api/auth/logout/", {}).status_code, 403)

    @email_login_only
    def test_reset_request_answers_the_same_for_unknown_emails(self):
        recorder = Recorder(self, signals.password_reset_requested)
        known = self.post("/api/auth/users/reset_password/", {LOGIN: "a@example.it"})
        unknown = self.post("/api/auth/users/reset_password/", {LOGIN: "nobody@example.it"})
        self.assertEqual((known.status_code, unknown.status_code), (204, 204))
        self.assertEqual(len(recorder.calls), 2)
        self.assertEqual(set(recorder.calls[0]) - {"signal"}, {"email", "lang", "protocol"})

    def test_reset_confirm_sets_the_password_once(self):
        recorder = Recorder(self, signals.password_changed)
        data = {
            "uid": urlsafe_base64_encode(force_bytes(self.user.pk)),
            "token": default_token_generator.make_token(self.user),
            "new_password": NEW_PASSWORD,
        }
        self.assertEqual(self.post("/api/auth/users/reset_password_confirm/", data).status_code, 204)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(NEW_PASSWORD))
        self.assertEqual(len(recorder.calls), 1)
        # Il link è già stato usato: last_login fa parte del token.
        self.assertEqual(self.post("/api/auth/users/reset_password_confirm/", data).status_code, 400)

    def test_password_change_checks_the_current_password_and_logs_out(self):
        recorder = Recorder(self, signals.password_changed)
        self.post("/api/auth/login/", {LOGIN: "a@example.it", "password": PASSWORD})
        self.csrf = {"HTTP_X_CSRFTOKEN": self.client.cookies["csrftoken"].value}
        wrong = self.post(
            "/api/auth/users/set_password/", {"current_password": "nope-nope-nope", "new_password": NEW_PASSWORD}
        )
        self.assertEqual(wrong.status_code, 400)
        ok = self.post("/api/auth/users/set_password/", {"current_password": PASSWORD, "new_password": NEW_PASSWORD})
        self.assertEqual(ok.status_code, 204)
        self.assertEqual(len(recorder.calls), 1)
        self.assertEqual(self.post("/api/auth/logout/", {}).status_code, 403)


def fail(**kwargs):
    raise RuntimeError("receiver down")


class FailingReceiverTests(TestCase):
    """L01 for the password, and its wanted exception for the logout."""

    setUp = AccessViewTests.setUp
    post = AccessViewTests.post

    def failing(self, signal):
        signal.connect(fail, dispatch_uid="failing-receiver")
        self.addCleanup(signal.disconnect, dispatch_uid="failing-receiver")

    def sign_in(self):
        self.post("/api/auth/login/", {LOGIN: "a@example.it", "password": PASSWORD})
        self.csrf = {"HTTP_X_CSRFTOKEN": self.client.cookies["csrftoken"].value}

    def reset_data(self):
        return {
            "uid": urlsafe_base64_encode(force_bytes(self.user.pk)),
            "token": default_token_generator.make_token(self.user),
            "new_password": NEW_PASSWORD,
        }

    def assert_password(self, password):
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(password))

    def test_password_change_is_undone_when_the_log_fails(self):
        self.failing(signals.password_changed_log)
        self.sign_in()
        email = Recorder(self, signals.password_changed)
        with self.assertRaises(RuntimeError):
            self.post("/api/auth/users/set_password/", {"current_password": PASSWORD, "new_password": NEW_PASSWORD})
        self.assert_password(PASSWORD)
        self.assertEqual(email.calls, [])

    def test_password_reset_is_undone_when_the_log_fails(self):
        self.failing(signals.password_changed_log)
        with self.assertRaises(RuntimeError):
            self.post("/api/auth/users/reset_password_confirm/", self.reset_data())
        self.assert_password(PASSWORD)

    def test_failing_email_does_not_undo_the_change(self):
        self.failing(signals.password_changed)
        log = Recorder(self, signals.password_changed_log)
        self.sign_in()
        with self.assertLogs("django.dispatch", "ERROR"):
            ok = self.post(
                "/api/auth/users/set_password/", {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
            )
        self.assertEqual(ok.status_code, 204)
        self.assert_password(NEW_PASSWORD)
        self.assertEqual([call["user"] for call in log.calls], [self.user])
        with self.assertLogs("django.dispatch", "ERROR"):
            self.assertEqual(self.post("/api/auth/users/reset_password_confirm/", self.reset_data()).status_code, 204)

    def test_logout_rows_keep_who_left_as_author(self):
        # Il segnale parte dopo logout(): senza log_context l'autore delle righe sarebbe anonimo.
        seen = []

        def capture(**kwargs):
            context = current_context()
            seen.append((context.actor, context.path))

        signals.logged_out.connect(capture, dispatch_uid="capture-context")
        self.addCleanup(signals.logged_out.disconnect, dispatch_uid="capture-context")
        self.sign_in()
        self.assertEqual(self.post("/api/auth/logout/", {}).status_code, 204)
        self.assertEqual(seen, [(self.user, "/api/auth/logout/")])

    def test_logout_closes_the_session_even_when_the_log_fails(self):
        self.failing(signals.logged_out)
        recorder = Recorder(self, signals.logged_out)
        self.sign_in()
        with self.assertLogs("django.dispatch", "ERROR"):
            self.assertEqual(self.post("/api/auth/logout/", {}).status_code, 204)
        self.assertEqual(recorder.calls[0]["user"], self.user)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(self.post("/api/auth/logout/", {}).status_code, 403)


class ThrottleTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = APIClient()

    def test_login_is_limited_per_submitted_email(self):
        # I rate si leggono all'import nella classe: si cambia solo quello di questo limite.
        rates = {**api_settings.DEFAULT_THROTTLE_RATES, "login_user": "2/hour"}
        with mock.patch.object(LoginUserThrottle, "THROTTLE_RATES", rates):
            codes = [
                self.client.post(
                    "/api/auth/login/", {LOGIN: "A@example.it", "password": "nope-nope-nope"}, format="json"
                ).status_code
                for _ in range(3)
            ]
        self.assertEqual(codes, [400, 400, 429])

    def login(self, ip):
        data = {LOGIN: "a@example.it", "password": "nope-nope-nope"}
        return self.client.post("/api/auth/login/", data, format="json", REMOTE_ADDR=ip).status_code

    def test_a_request_blocked_by_ip_does_not_consume_the_email_counter(self):
        rates = {**api_settings.DEFAULT_THROTTLE_RATES, "login_ip": "1/hour", "login_user": "2/hour"}
        with (
            mock.patch.object(LoginIpThrottle, "THROTTLE_RATES", rates),
            mock.patch.object(LoginUserThrottle, "THROTTLE_RATES", rates),
        ):
            # Il secondo tentativo dallo stesso IP si ferma al primo limite: da un altro IP
            # l'utente vero ha ancora un tentativo (SequentialThrottlesMixin).
            self.assertEqual([self.login("10.0.0.1"), self.login("10.0.0.1")], [400, 429])
            self.assertEqual(self.login("10.0.0.2"), 400)
            self.assertEqual(self.login("10.0.0.3"), 429)

    def login_rates(self, ip="100/min", user="100/min"):
        rates = {**api_settings.DEFAULT_THROTTLE_RATES, "login_ip": ip, "login_user": user}
        for throttle in (LoginIpThrottle, LoginUserThrottle):
            patch = mock.patch.object(throttle, "THROTTLE_RATES", rates)
            patch.start()
            self.addCleanup(patch.stop)

    def attempt(self, password=PASSWORD, name="a@example.it", ip="10.0.0.1"):
        data = {LOGIN: name, "password": password}
        return self.client.post("/api/auth/login/", data, format="json", REMOTE_ADDR=ip).status_code

    def wrong(self, **kwargs):
        return self.attempt(password="nope-nope-nope", **kwargs)

    def test_successful_logins_never_use_up_the_limits(self):
        get_user_model().objects.create_user("a@example.it", password=PASSWORD)
        self.login_rates(ip="2/hour", user="2/hour")
        self.assertEqual([self.attempt() for _ in range(6)], [204] * 6)
        self.assertEqual([self.wrong() for _ in range(3)], [400, 400, 429])

    def test_failed_logins_block_at_the_limit_of_each_counter(self):
        get_user_model().objects.create_user("a@example.it", password=PASSWORD)
        self.login_rates(user="2/hour")
        codes = [self.wrong(ip=f"10.0.1.{index}") for index in range(3)]
        self.assertEqual(codes, [400, 400, 429])
        # A blocked name does not let the right password in either.
        self.assertEqual(self.attempt(ip="10.0.1.9"), 429)

    def test_a_success_after_failures_gives_back_only_its_own_slot(self):
        get_user_model().objects.create_user("a@example.it", password=PASSWORD)
        for limit in ({"ip": "3/hour"}, {"user": "3/hour"}):
            with self.subTest(limit=limit):
                cache.clear()
                self.login_rates(**limit)
                codes = [self.wrong(), self.wrong(), self.attempt(), self.wrong(), self.wrong()]
                self.assertEqual(codes, [400, 400, 204, 400, 429])

    def test_an_invalid_body_counts_as_a_failure(self):
        self.login_rates(ip="3/hour")
        codes = [
            self.client.post("/api/auth/login/", body, format="json").status_code
            for body in ({}, [], {LOGIN: 5, "password": PASSWORD}, {})
        ]
        self.assertEqual(codes, [400, 400, 400, 429])

    def test_a_method_not_allowed_counts_as_a_failure(self):
        self.login_rates(ip="3/hour")
        calls = (self.client.get, self.client.put, self.client.delete, self.client.patch)
        self.assertEqual([call("/api/auth/login/").status_code for call in calls], [405, 405, 405, 429])

    def test_options_is_counted_and_never_gives_a_slot_back(self):
        self.login_rates(user="2/hour")

        def options(ip):
            data = {LOGIN: "a@example.it"}
            return self.client.options("/api/auth/login/", data, format="json", REMOTE_ADDR=ip).status_code

        self.assertEqual(self.wrong(ip="10.0.3.1"), 400)
        self.assertEqual([options("10.0.3.2"), options("10.0.3.2")], [200, 429])
        self.assertEqual(self.wrong(ip="10.0.3.3"), 429)

    def test_a_refusal_for_the_name_keeps_the_slot_of_the_address(self):
        self.login_rates(ip="2/hour", user="1/hour")
        self.assertEqual(self.wrong(ip="10.0.2.1"), 400)
        self.assertEqual([self.wrong(ip="10.0.2.2"), self.wrong(ip="10.0.2.2")], [429, 429])
        self.assertEqual(self.wrong(name="other@example.it", ip="10.0.2.2"), 429)

    @override_settings(MFA_TOTP_ACT=True, MFA_REQUIRED_USERS=True, SETTINGS_ENCRYPTION_KEY=Fernet.generate_key())
    def test_a_login_that_asks_the_second_factor_is_not_a_failure(self):
        get_user_model().objects.create_user("a@example.it", password=PASSWORD)
        self.login_rates(ip="2/hour", user="2/hour")
        self.assertEqual([self.attempt() for _ in range(4)], [200] * 4)

    def test_reset_request_is_limited_per_ip(self):
        rates = {**api_settings.DEFAULT_THROTTLE_RATES, "password_reset_ip": "1/hour"}
        with mock.patch.object(PasswordResetIpThrottle, "THROTTLE_RATES", rates):
            codes = [
                self.client.post(
                    "/api/auth/users/reset_password/", {LOGIN: f"u{i}@example.it"}, format="json"
                ).status_code
                for i in range(2)
            ]
        self.assertEqual(codes, [204, 429])

    def test_password_change_is_limited_per_user(self):
        user = get_user_model().objects.create_user("b@example.it", password=PASSWORD)
        self.client.force_authenticate(user)
        rates = {**api_settings.DEFAULT_THROTTLE_RATES, "password_change": "1/hour"}
        data = {"current_password": "nope-nope-nope", "new_password": NEW_PASSWORD}
        with mock.patch.object(PasswordChangeThrottle, "THROTTLE_RATES", rates):
            codes = [
                self.client.post("/api/auth/users/set_password/", data, format="json").status_code for _ in range(2)
            ]
        self.assertEqual(codes, [400, 429])

    def test_only_a_wrong_password_uses_up_the_password_change_limit(self):
        user = get_user_model().objects.create_user("b@example.it", password=PASSWORD)
        self.client.force_authenticate(user)
        rates = {**api_settings.DEFAULT_THROTTLE_RATES, "password_change": "1/hour"}

        def change(current, new=NEW_PASSWORD):
            body = {"new_password": new} if current is None else {"current_password": current, "new_password": new}
            return self.client.post("/api/auth/users/set_password/", body, format="json").status_code

        with mock.patch.object(PasswordChangeThrottle, "THROTTLE_RATES", rates):
            # A refused new password and a missing current one are not guesses of the password.
            self.assertEqual([change(PASSWORD, "short"), change(None)], [400, 400])
            self.assertEqual(change(PASSWORD), 204)
            self.client.force_authenticate(user)
            self.assertEqual([change("nope-nope-nope"), change(NEW_PASSWORD, PASSWORD + "-New-3")], [400, 429])
