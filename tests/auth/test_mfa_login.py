"""Second step of the login (AU02, AU03): ticket from the password, then code, backup code or passkey."""

from unittest import mock

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from webauthn.helpers import bytes_to_base64url

from fmc_django.auth import mfa, signals
from fmc_django.auth.mfa_views import TICKET_ERROR
from fmc_django.auth.models import WebAuthnCredential
from fmc_django.auth.throttling import MfaVerifyThrottle

from .fake_passkey import FakePasskey
from .test_mfa import current_code
from .test_views import Recorder

PASSWORD = "x-long-password-1"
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
        self.user = get_user_model().objects.create_user(username="a@example.it", password=PASSWORD)
        self.client = APIClient(enforce_csrf_checks=True)
        self.client.get("/api/auth/csrf/")

    def post(self, url, data):
        csrf = self.client.cookies["csrftoken"].value
        return self.client.post(url, data, format="json", HTTP_X_CSRFTOKEN=csrf)

    def password_step(self):
        return self.post("/api/auth/login/", {"email": "a@example.it", "password": PASSWORD})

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
        self.assertEqual(response.json()["detail"], str(TICKET_ERROR))
        self.assertFalse(self.logged_in())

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
