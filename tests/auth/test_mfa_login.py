"""Second step of the login (AU02, AU03): ticket from the password, then code, backup code or passkey."""

import threading
import time
from unittest import mock

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from rest_framework.test import APIClient
from webauthn.helpers import bytes_to_base64url

from fmc_django.auth import mfa, signals
from fmc_django.auth.mfa_views import TICKET_ERROR, TICKET_ERROR_USERNAME
from fmc_django.auth.models import WebAuthnCredential
from fmc_django.auth.throttling import MfaVerifyThrottle

from .fake_passkey import FakePasskey
from .modes import EMAIL_LOGIN, LOGIN
from .test_mfa import current_code
from .test_views import Recorder

PASSWORD = "x-long-password-1"
# Default del pacchetto: se cambiano, questi test devono accorgersene.
USER_MAX_FAILURES = 10
USER_FAILURE_SECONDS = 3600
SETTINGS = {
    "MFA_TOTP_ACT": True,
    "MFA_PASSKEY_ACT": True,
    "MFA_PASSKEY_RP_ID": "example.it",
    "MFA_PASSKEY_ORIGINS": "https://example.it",
    "SETTINGS_ENCRYPTION_KEY": Fernet.generate_key().decode(),
}


@override_settings(**SETTINGS)
class MfaLoginTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user("a@example.it", password=PASSWORD)
        self.client = APIClient(enforce_csrf_checks=True)
        self.client.get("/api/auth/csrf/")

    def post(self, url, data):
        csrf = self.client.cookies["csrftoken"].value
        return self.client.post(url, data, format="json", HTTP_X_CSRFTOKEN=csrf)

    def password_step(self):
        return self.post("/api/auth/login/", {LOGIN: "a@example.it", "password": PASSWORD})

    def logged_in(self):
        return "_auth_user_id" in self.client.session

    def with_totp(self):
        device = mfa.start_totp(self.user)
        mfa.verify_totp(self.user, current_code(device), confirmed=False)
        # Il codice appena usato non vale più: il test riparte dal passo dopo.
        device.refresh_from_db()
        device.last_t -= 1
        device.save()
        return device

    def with_passkey(self):
        key = FakePasskey()
        WebAuthnCredential.objects.create(
            user=self.user,
            credential_id=key.id,
            public_key=bytes_to_base64url(key._cose_key()),
        )
        return key

    def test_without_second_factor_the_login_is_unchanged(self):
        response = self.password_step()
        self.assertEqual(response.status_code, 204)
        self.assertTrue(self.logged_in())

    def test_required_without_method_asks_the_setup(self):
        with override_settings(MFA_REQUIRED_USERS=True, MFA_METHODS_USERS="passkey"):
            response = self.password_step()
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual((body["mfa_required"], body["setup_required"], body["methods"]), (True, True, ["passkey"]))
        self.assertFalse(self.logged_in())
        # Un ticket di configurazione non apre la sessione dal secondo passo.
        verify = self.post("/api/auth/mfa/verify/", {"ticket": body["ticket"], "method": "totp", "code": "123456"})
        self.assertEqual(verify.status_code, 400)

    def test_totp_opens_the_session_once(self):
        device = self.with_totp()
        body = self.password_step().json()
        self.assertEqual((body["setup_required"], body["methods"]), (False, ["totp"]))
        self.assertFalse(self.logged_in())
        recorder = Recorder(self, signals.login_succeeded)
        data = {"ticket": body["ticket"], "method": "totp", "code": current_code(device)}
        self.assertEqual(self.post("/api/auth/mfa/verify/", data).status_code, 204)
        self.assertTrue(self.logged_in())
        self.assertEqual(recorder.calls[0]["method"], "totp")
        self.assertEqual(self.post("/api/auth/mfa/verify/", data).status_code, 400)  # ticket usato

    def test_wrong_codes_are_counted_and_end_the_ticket(self):
        device = self.with_totp()
        ticket = self.password_step().json()["ticket"]
        recorder = Recorder(self, signals.mfa_failed)
        for _ in range(mfa.TICKET_MAX_FAILURES):
            response = self.post("/api/auth/mfa/verify/", {"ticket": ticket, "method": "totp", "code": "000000"})
            self.assertEqual(response.status_code, 400)
        self.assertEqual(len(recorder.calls), mfa.TICKET_MAX_FAILURES)
        right = {"ticket": ticket, "method": "totp", "code": current_code(device)}
        response = self.post("/api/auth/mfa/verify/", right)
        self.assertEqual(response.status_code, 400)
        # Il messaggio nomina il campo di accesso: email o nome utente.
        self.assertEqual(response.json()["detail"], str(TICKET_ERROR if EMAIL_LOGIN else TICKET_ERROR_USERNAME))
        self.assertFalse(self.logged_in())

    def wrong_on_new_tickets(self, count):
        """One wrong code on each of `count` different tickets: the per-ticket limit never triggers."""
        for _ in range(count):
            ticket = mfa.issue_ticket(self.user, mfa.VERIFY)
            response = self.post("/api/auth/mfa/verify/", {"ticket": ticket, "method": "totp", "code": "000000"})
            self.assertEqual(response.status_code, 400)

    def test_user_limit_blocks_across_tickets_even_with_the_right_code(self):
        device = self.with_totp()
        self.wrong_on_new_tickets(USER_MAX_FAILURES)
        recorder = Recorder(self, signals.mfa_failed)
        ticket = mfa.issue_ticket(self.user, mfa.VERIFY)
        data = {"ticket": ticket, "method": "totp", "code": current_code(device)}
        response = self.post("/api/auth/mfa/verify/", data)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["detail"], str(mfa.TOO_MANY_ATTEMPTS))
        self.assertFalse(self.logged_in())
        # Il rifiuto per limite non consuma il ticket e non conta come errore in più.
        self.assertIsNotNone(mfa.read_ticket(ticket, mfa.VERIFY))
        self.assertEqual(mfa.read_ticket(ticket)["failures"], 0)
        self.assertEqual(recorder.calls, [])
        self.assertEqual(self.post("/api/auth/mfa/verify/", data).status_code, 429)
        # I rifiuti per limite non contano: il contatore resta fermo.
        self.assertEqual(cache.get(mfa.user_failures_key(self.user))["count"], USER_MAX_FAILURES)

    def test_reaching_the_user_limit_sends_mfa_user_locked_once(self):
        self.with_totp()
        recorder = Recorder(self, signals.mfa_user_locked)
        self.wrong_on_new_tickets(USER_MAX_FAILURES - 1)
        self.assertEqual(recorder.calls, [])
        # L'errore che raggiunge il limite manda il segnale, con la richiesta e l'utente.
        self.wrong_on_new_tickets(1)
        self.assertEqual(len(recorder.calls), 1)
        self.assertEqual(recorder.calls[0]["user"], self.user)
        self.assertIsNotNone(recorder.calls[0]["request"])
        # I tentativi rifiutati con 429 non lo ripetono.
        ticket = mfa.issue_ticket(self.user, mfa.VERIFY)
        self.post("/api/auth/mfa/verify/", {"ticket": ticket, "method": "totp", "code": "000000"})
        self.assertEqual(len(recorder.calls), 1)
        # Nella finestra dopo (orologio finto solo nel modulo) il limite raggiunto di nuovo lo rimanda.
        # La voce di prima resta nella cache con il contatore a 10: deve valere come scaduta e
        # ripartire da zero, non arrivare a 11 senza segnale.
        later = mock.Mock(time=lambda: time.time() + USER_FAILURE_SECONDS + 1)
        with mock.patch("fmc_django.auth.mfa.time", later):
            self.wrong_on_new_tickets(USER_MAX_FAILURES)
        self.assertEqual(len(recorder.calls), 2)

    def test_count_failure_reports_the_limit_even_without_the_ticket(self):
        # Il ticket può essere già sparito (scaduto o usato): l'errore conta lo stesso per l'utente.
        cache.set(
            mfa.user_failures_key(self.user),
            {"count": USER_MAX_FAILURES - 1, "expires": time.time() + USER_FAILURE_SECONDS},
            USER_FAILURE_SECONDS,
        )
        self.assertTrue(mfa.count_failure("no-such-ticket", self.user))
        self.assertFalse(mfa.count_failure("no-such-ticket", self.user))

    def test_mfa_user_locked_propagates_the_receiver_error(self):
        # L01: il segnale parte con send() dentro la transazione, come gli altri della doppia chiave:
        # un errore del receiver del log arriva alla vista e non passa in silenzio.
        self.with_totp()
        self.wrong_on_new_tickets(USER_MAX_FAILURES - 1)

        def broken(sender, **kwargs):
            raise RuntimeError("log down")

        signals.mfa_user_locked.connect(broken)
        self.addCleanup(signals.mfa_user_locked.disconnect, broken)
        ticket = mfa.issue_ticket(self.user, mfa.VERIFY)
        with self.assertRaises(RuntimeError):
            self.post("/api/auth/mfa/verify/", {"ticket": ticket, "method": "totp", "code": "000000"})

    def test_user_limit_ends_with_its_fixed_window(self):
        self.with_totp()
        codes = mfa.new_backup_codes(self.user)
        self.wrong_on_new_tickets(USER_MAX_FAILURES)
        ticket = mfa.issue_ticket(self.user, mfa.VERIFY)
        blocked = self.post("/api/auth/mfa/verify/", {"ticket": ticket, "method": "backup", "code": codes[0]})
        self.assertEqual(blocked.status_code, 429)
        # Orologio finto solo nel modulo: la cache continua a usare quello vero.
        later = mock.Mock(time=lambda: time.time() + USER_FAILURE_SECONDS + 1)
        with mock.patch("fmc_django.auth.mfa.time", later):
            ticket = mfa.issue_ticket(self.user, mfa.VERIFY)
            data = {"ticket": ticket, "method": "backup", "code": codes[0]}
            self.assertEqual(self.post("/api/auth/mfa/verify/", data).status_code, 204)
        self.assertTrue(self.logged_in())

    def test_window_is_fixed_from_the_first_error(self):
        self.with_totp()
        self.wrong_on_new_tickets(1)
        key = mfa.user_failures_key(self.user)
        first = cache.get(key)["expires"]
        self.wrong_on_new_tickets(2)
        self.assertEqual(cache.get(key)["expires"], first)
        self.assertEqual(cache.get(key)["count"], 3)

    def test_custom_limit_from_settings(self):
        device = self.with_totp()
        with override_settings(MFA_USER_MAX_FAILURES=2):
            self.wrong_on_new_tickets(2)
            ticket = mfa.issue_ticket(self.user, mfa.VERIFY)
            data = {"ticket": ticket, "method": "totp", "code": current_code(device)}
            self.assertEqual(self.post("/api/auth/mfa/verify/", data).status_code, 429)

    def test_success_resets_the_user_counter(self):
        device = self.with_totp()
        self.wrong_on_new_tickets(USER_MAX_FAILURES - 1)
        ticket = mfa.issue_ticket(self.user, mfa.VERIFY)
        data = {"ticket": ticket, "method": "totp", "code": current_code(device)}
        self.assertEqual(self.post("/api/auth/mfa/verify/", data).status_code, 204)
        self.assertIsNone(cache.get(mfa.user_failures_key(self.user)))

    def test_counter_key_uses_the_user_id_not_the_email(self):
        self.with_totp()
        self.wrong_on_new_tickets(1)
        self.assertEqual(mfa.user_failures_key(self.user), f"fmc_mfa_user_failures:{self.user.pk}")
        self.assertNotIn("example.it", mfa.user_failures_key(self.user))
        self.assertEqual(cache.get(f"fmc_mfa_user_failures:{self.user.pk}")["count"], 1)

    def test_other_users_are_not_blocked(self):
        self.with_totp()
        self.wrong_on_new_tickets(USER_MAX_FAILURES)
        other = get_user_model().objects.create_user("b@example.it", password=PASSWORD)
        self.assertFalse(mfa.user_blocked(other))

    def test_backup_code_opens_the_session(self):
        self.with_totp()
        codes = mfa.new_backup_codes(self.user)
        ticket = self.password_step().json()["ticket"]
        response = self.post("/api/auth/mfa/verify/", {"ticket": ticket, "method": "backup", "code": codes[0]})
        self.assertEqual(response.status_code, 204)
        self.assertEqual(mfa.backup_codes_left(self.user), mfa.BACKUP_CODES - 1)

    def test_switched_off_method_is_not_asked_nor_accepted(self):
        device = self.with_totp()
        with override_settings(MFA_TOTP_ACT=False):
            self.assertEqual(self.password_step().status_code, 204)

        self.client.logout()
        self.client.get("/api/auth/csrf/")  # logout() toglie anche il cookie CSRF
        ticket = self.password_step().json()["ticket"]
        with override_settings(MFA_TOTP_ACT=False):
            data = {"ticket": ticket, "method": "totp", "code": current_code(device)}
            self.assertEqual(self.post("/api/auth/mfa/verify/", data).status_code, 400)

    def test_deactivated_user_cannot_finish(self):
        device = self.with_totp()
        ticket = self.password_step().json()["ticket"]
        self.user.is_active = False
        self.user.save()
        data = {"ticket": ticket, "method": "totp", "code": current_code(device)}
        self.assertEqual(self.post("/api/auth/mfa/verify/", data).status_code, 400)
        self.assertFalse(self.logged_in())

    def test_passkey_login(self):
        key = self.with_passkey()
        body = self.password_step().json()
        self.assertEqual(body["methods"], ["passkey"])
        options = self.post("/api/auth/mfa/passkey/login-options/", {"ticket": body["ticket"]}).json()
        self.assertEqual(options["rpId"], "example.it")
        self.assertEqual([c["id"] for c in options["allowCredentials"]], [key.id])
        data = {"ticket": body["ticket"], "method": "passkey", "credential": key.login(options)}
        self.assertEqual(self.post("/api/auth/mfa/verify/", data).status_code, 204)
        self.assertTrue(self.logged_in())
        stored = WebAuthnCredential.objects.get()
        self.assertEqual(stored.sign_count, key.sign_count)
        self.assertIsNotNone(stored.last_used_at)

    def test_passkey_from_another_site_or_replayed_is_refused(self):
        key = self.with_passkey()
        for wrong in ({"origin": "https://evil.example"}, {"rp_id": "evil.example"}):
            with self.subTest(wrong=wrong):
                ticket = self.password_step().json()["ticket"]
                options = self.post("/api/auth/mfa/passkey/login-options/", {"ticket": ticket}).json()
                data = {"ticket": ticket, "method": "passkey", "credential": key.login(options, **wrong)}
                self.assertEqual(self.post("/api/auth/mfa/verify/", data).status_code, 400)
        # Risposta già accettata, ripetuta in un login nuovo: firmata su una sfida vecchia.
        ticket = self.password_step().json()["ticket"]
        options = self.post("/api/auth/mfa/passkey/login-options/", {"ticket": ticket}).json()
        accepted = key.login(options)
        self.assertEqual(
            self.post(
                "/api/auth/mfa/verify/", {"ticket": ticket, "method": "passkey", "credential": accepted}
            ).status_code,
            204,
        )
        self.client.logout()
        self.client.get("/api/auth/csrf/")
        ticket = self.password_step().json()["ticket"]
        self.post("/api/auth/mfa/passkey/login-options/", {"ticket": ticket})
        data = {"ticket": ticket, "method": "passkey", "credential": accepted}
        self.assertEqual(self.post("/api/auth/mfa/verify/", data).status_code, 400)

    def test_login_options_need_a_valid_ticket_and_a_passkey(self):
        self.with_totp()
        ticket = self.password_step().json()["ticket"]
        url = "/api/auth/mfa/passkey/login-options/"
        self.assertEqual(self.post(url, {"ticket": ticket}).status_code, 400)  # solo il codice da app
        self.assertEqual(self.post(url, {"ticket": "unknown"}).status_code, 400)
        self.with_passkey()
        with override_settings(MFA_PASSKEY_ACT=False):
            self.assertEqual(self.post(url, {"ticket": ticket}).status_code, 400)
        self.assertEqual(self.post(url, {"ticket": ticket}).status_code, 200)

    def test_unknown_or_unregistered_method(self):
        device = self.with_totp()
        ticket = self.password_step().json()["ticket"]
        for data in ({"ticket": ticket}, {"ticket": ticket, "method": "sms", "code": "123456"}):
            with self.subTest(data=data):
                self.assertEqual(self.post("/api/auth/mfa/verify/", data).status_code, 400)
        recorder = Recorder(self, signals.mfa_failed)
        data = {"ticket": ticket, "method": "passkey", "credential": {"id": "x"}}
        self.assertEqual(self.post("/api/auth/mfa/verify/", data).status_code, 400)
        self.assertEqual(recorder.calls[0]["method"], "passkey")
        # Gli errori di prima non hanno chiuso il ticket: il codice giusto entra.
        data = {"ticket": ticket, "method": "totp", "code": current_code(device)}
        self.assertEqual(self.post("/api/auth/mfa/verify/", data).status_code, 204)

    def test_second_step_is_limited_per_ip(self):
        self.with_totp()
        ticket = self.password_step().json()["ticket"]
        with mock.patch.object(MfaVerifyThrottle, "THROTTLE_RATES", {"mfa_verify": "2/min"}):
            codes = [
                self.post("/api/auth/mfa/verify/", {"ticket": ticket, "method": "backup", "code": "X"}).status_code
                for _ in range(3)
            ]
        self.assertEqual(codes, [400, 400, 429])

    def verify_backup(self, code):
        ticket = mfa.issue_ticket(self.user, mfa.VERIFY)
        data = {"ticket": ticket, "method": "backup", "code": code}
        return self.post("/api/auth/mfa/verify/", data).status_code

    def test_successful_verifications_do_not_use_the_limit(self):
        self.with_totp()
        codes = mfa.new_backup_codes(self.user)
        with mock.patch.object(MfaVerifyThrottle, "THROTTLE_RATES", {"mfa_verify": "2/min"}):
            self.assertEqual([self.verify_backup(code) for code in codes[:4]], [204] * 4)
            self.assertEqual([self.verify_backup("X") for _ in range(3)], [400, 400, 429])
            # Over the limit the right code is refused too.
            self.assertEqual(self.verify_backup(codes[4]), 429)

    def test_a_success_gives_back_its_own_slot_only(self):
        self.with_totp()
        codes = mfa.new_backup_codes(self.user)
        with mock.patch.object(MfaVerifyThrottle, "THROTTLE_RATES", {"mfa_verify": "2/min"}):
            answers = [self.verify_backup(code) for code in ("X", codes[0], "X", codes[1])]
        self.assertEqual(answers, [400, 204, 400, 429])

    def test_passkey_options_stay_counted(self):
        key = self.with_passkey()
        url = "/api/auth/mfa/passkey/login-options/"
        with mock.patch.object(MfaVerifyThrottle, "THROTTLE_RATES", {"mfa_verify": "3/min"}):
            ticket = mfa.issue_ticket(self.user, mfa.VERIFY)
            options = self.post(url, {"ticket": ticket}).json()
            data = {"ticket": ticket, "method": "passkey", "credential": key.login(options)}
            self.assertEqual(self.post("/api/auth/mfa/verify/", data).status_code, 204)
            # One slot left by the options, none by the verification: two more requests fit.
            ticket = mfa.issue_ticket(self.user, mfa.VERIFY)
            self.assertEqual([self.post(url, {"ticket": ticket}).status_code for _ in range(3)], [200, 200, 429])

    def test_an_anonymous_options_request_stays_counted(self):
        with mock.patch.object(MfaVerifyThrottle, "THROTTLE_RATES", {"mfa_verify": "2/min"}):
            answers = [self.client.options("/api/auth/mfa/verify/").status_code for _ in range(3)]
        self.assertEqual(answers, [200, 200, 429])

    def test_cloned_passkey_with_old_counter_is_refused(self):
        key = self.with_passkey()
        WebAuthnCredential.objects.update(sign_count=10)
        ticket = self.password_step().json()["ticket"]
        options = self.post("/api/auth/mfa/passkey/login-options/", {"ticket": ticket}).json()
        data = {"ticket": ticket, "method": "passkey", "credential": key.login(options)}
        self.assertEqual(self.post("/api/auth/mfa/verify/", data).status_code, 400)

    def test_malformed_passkey_answer(self):
        self.with_passkey()
        ticket = self.password_step().json()["ticket"]
        self.post("/api/auth/mfa/passkey/login-options/", {"ticket": ticket})
        for credential in ({}, {"id": "x"}, "nope", None):
            with self.subTest(credential=credential):
                data = {"ticket": ticket, "method": "passkey", "credential": credential}
                self.assertEqual(self.post("/api/auth/mfa/verify/", data).status_code, 400)

    def test_verify_without_csrf_is_refused(self):
        response = APIClient(enforce_csrf_checks=True).post(
            "/api/auth/mfa/verify/", {"ticket": "x", "method": "totp", "code": "123456"}, format="json"
        )
        self.assertEqual(response.status_code, 403)


@override_settings(**SETTINGS)
class MfaUserLimitConcurrencyTests(TransactionTestCase):
    """D39: two requests at the last useful error must not pass the limit nor lose a count."""

    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user("a@example.it", password=PASSWORD)

    @skipUnlessDBFeature("has_select_for_update")
    def test_two_wrong_codes_together_at_the_last_slot(self):
        device = mfa.start_totp(self.user)
        mfa.verify_totp(self.user, current_code(device), confirmed=False)
        # Un solo errore ancora disponibile; due ticket diversi dello stesso utente.
        cache.set(
            mfa.user_failures_key(self.user),
            {"count": USER_MAX_FAILURES - 1, "expires": time.time() + USER_FAILURE_SECONDS},
            USER_FAILURE_SECONDS,
        )
        tickets = [mfa.issue_ticket(self.user, mfa.VERIFY) for _ in range(2)]
        barrier = threading.Barrier(2)
        recorder = Recorder(self, signals.mfa_user_locked)
        codes = []

        def attempt(ticket):
            try:
                client = APIClient(enforce_csrf_checks=True)
                client.get("/api/auth/csrf/")
                csrf = client.cookies["csrftoken"].value
                barrier.wait(timeout=10)
                data = {"ticket": ticket, "method": "totp", "code": "000000"}
                response = client.post("/api/auth/mfa/verify/", data, format="json", HTTP_X_CSRFTOKEN=csrf)
                codes.append(response.status_code)
            finally:
                connection.close()  # ogni thread ha la sua connessione

        def slow_wrong_code(*args, **kwargs):
            # La verifica dura mezzo secondo dentro la sezione critica: senza il blocco della riga
            # i due thread ci stanno insieme e contano tutti e due (400, 400); con il blocco il
            # secondo aspetta il primo e trova l'utente già al limite (429).
            time.sleep(0.5)
            return False

        threads = [threading.Thread(target=attempt, args=(ticket,)) for ticket in tickets]
        with mock.patch.object(mfa, "verify_totp", side_effect=slow_wrong_code):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(sorted(codes), [400, 429])
        # Solo il thread che conta il decimo errore manda il segnale: né due volte né nessuna.
        self.assertEqual(len(recorder.calls), 1)
        self.assertEqual(cache.get(mfa.user_failures_key(self.user))["count"], USER_MAX_FAILURES)
