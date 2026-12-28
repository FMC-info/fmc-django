"""Password of who acts before a change of a second factor, lifetime of the setup ticket, `no-store` (AU02, AU13)."""

import time
from contextlib import contextmanager
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings
from django_otp.oath import TOTP as OathTotp
from rest_framework.test import APIClient

from fmc_django.auth import mfa, signals
from fmc_django.auth.checks import check_mfa_settings
from fmc_django.auth.mfa_views import ticket_error
from fmc_django.auth.models import BackupCode, TotpDevice, WebAuthnCredential
from fmc_django.auth.throttling import PasswordChangeThrottle

from .fake_passkey import FakePasskey
from .test_mfa_manage import BASE, PASSWORD, MfaTestCase
from .test_views import Recorder

OWN = {"current_password": PASSWORD}
WRONG = {"current_password": "wrong-password-1"}
USERS = "/api/manage/accounts/users/"


def guesses(user):
    """Slots of the `password_change` limit that `user` has used."""
    return len(cache.get(f"throttle_password_change_{user.pk}", []))


def code_now(key):
    """The code of this moment, also with a patched clock (django-otp keeps its own reference to `time`)."""
    totp = OathTotp(bytes.fromhex(key))
    totp.time = time.time()
    return f"{totp.token():06d}"


@contextmanager
def later(seconds):
    """The clock of the cache and of the tickets, `seconds` ahead."""
    with mock.patch("time.time", return_value=time.time() + seconds):
        yield


class PasswordToChangeOwnFactorTests(MfaTestCase):
    """With the session every change asks `current_password`; only the wrong ones count."""

    def setUp(self):
        super().setUp()
        self.sign_in()
        self.failed_logins = Recorder(self, signals.login_failed)

    def with_app(self):
        TotpDevice.objects.create(user=self.user, key="ab" * 20, confirmed=True)

    def with_passkey(self):
        return WebAuthnCredential.objects.create(user=self.user, credential_id="k1", public_key="k")

    def state(self):
        return (
            [(d.key, d.confirmed) for d in TotpDevice.objects.filter(user=self.user)],
            list(WebAuthnCredential.objects.filter(user=self.user).values_list("pk", flat=True)),
            sorted(BackupCode.objects.filter(user=self.user).values_list("code_hash", flat=True)),
            cache.get(f"fmc_mfa_challenge:register:user:{self.user.pk}"),
        )

    def remove(self, path, data):
        return self.client.delete(BASE + path, data, format="json", **self.csrf())

    def assert_password_asked(self, send, success):
        before = self.state()
        missing = send({})
        self.assertEqual((missing.status_code, set(missing.json())), (400, {"current_password"}))
        self.assertEqual((self.state(), guesses(self.user)), (before, 0))
        wrong = send(WRONG)
        self.assertEqual((wrong.status_code, wrong.json()), (400, {"current_password": ["Invalid password."]}))
        self.assertEqual((self.state(), guesses(self.user)), (before, 1))
        right = send(OWN)
        self.assertEqual(right.status_code, success)
        self.assertNotEqual(self.state(), before)
        self.assertEqual(guesses(self.user), 1)
        # A wrong password here is not a failed login.
        self.assertEqual(self.failed_logins.calls, [])

    def test_new_authenticator_app(self):
        self.assert_password_asked(lambda body: self.post("totp/setup/", body), 200)

    def test_new_passkey(self):
        self.assert_password_asked(lambda body: self.post("passkey/register-options/", body), 200)

    def test_new_backup_codes(self):
        self.with_app()
        self.assert_password_asked(lambda body: self.post("backup-codes/", body), 200)

    def test_remove_the_app(self):
        self.with_app()
        self.assert_password_asked(lambda body: self.remove("totp/", body), 204)

    def test_remove_a_passkey(self):
        row = self.with_passkey()
        self.assert_password_asked(lambda body: self.remove(f"passkeys/{row.pk}/", body), 204)

    def test_the_second_step_alone_does_nothing(self):
        # No password here: without the secret or the challenge of the first step nothing can be added.
        self.assertEqual(self.post("totp/confirm/", {"code": "123456"}).status_code, 400)
        answer = self.post("passkey/register-options/", OWN).json()
        cache.delete(f"fmc_mfa_challenge:register:user:{self.user.pk}")
        response = self.post("passkey/register/", {"credential": FakePasskey().register(answer)})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(mfa.registered_methods(self.user), [])

    def test_a_ticket_does_not_spare_the_password_to_a_logged_user(self):
        ticket = mfa.issue_ticket(self.user, mfa.SETUP)
        for path in ("totp/setup/", "passkey/register-options/"):
            with self.subTest(path=path):
                response = self.post(path, {"ticket": ticket})
                self.assertEqual((response.status_code, set(response.json())), (400, {"current_password"}))
        self.assertFalse(TotpDevice.objects.exists())

    def test_the_wrong_passwords_have_the_limit_of_the_password_change(self):
        self.with_app()
        with mock.patch.object(PasswordChangeThrottle, "rate", "2/min", create=True):
            for _ in range(5):  # the right one never uses it up
                self.assertEqual(self.post("backup-codes/", OWN).status_code, 200)
            self.assertEqual(self.post("backup-codes/", WRONG).status_code, 400)
            self.assertEqual(self.remove("totp/", WRONG).status_code, 400)
            before = self.state()
            self.assertEqual(self.post("backup-codes/", OWN).status_code, 429)
            self.assertEqual(self.remove("totp/", OWN).status_code, 429)
            self.assertEqual(self.post("passkey/register-options/", OWN).status_code, 429)
            body = {"current_password": PASSWORD, "new_password": "Another-long-Password-2!"}
            changed = self.client.post("/api/auth/users/set_password/", body, format="json", **self.csrf())
            self.assertEqual(changed.status_code, 429)
            self.assertEqual(self.state(), before)

    def test_the_second_step_is_not_stopped_by_the_limit_of_the_password(self):
        self.post("totp/setup/", OWN)
        code = code_now(TotpDevice.objects.get().key)
        with mock.patch.object(PasswordChangeThrottle, "rate", "1/min", create=True):
            self.assertEqual(self.post("backup-codes/", WRONG).status_code, 400)
            self.assertEqual(self.post("totp/confirm/", {"code": code}).status_code, 200)

    def test_the_answers_with_a_secret_are_not_kept(self):
        setup = self.post("totp/setup/", OWN)
        confirm = self.post("totp/confirm/", {"code": code_now(TotpDevice.objects.get().key)})
        options = self.post("passkey/register-options/", OWN).json()
        passkey = self.post("passkey/register/", {"credential": FakePasskey().register(options)})
        renewed = self.post("backup-codes/", OWN)
        for name, response in {"setup": setup, "confirm": confirm, "passkey": passkey, "codes": renewed}.items():
            with self.subTest(answer=name):
                self.assertLess(response.status_code, 300)
                self.assertIn("no-store", response["Cache-Control"])
                self.assertIn("private", response["Cache-Control"])


@override_settings(MFA_REQUIRED_USERS=True)
class SetupTicketLifetimeTests(MfaTestCase):
    def ticket(self):
        body = self.sign_in().json()
        self.assertTrue(body["setup_required"])
        return body["ticket"]

    def set_up(self, ticket):
        setup = self.post("totp/setup/", {"ticket": ticket})
        if setup.status_code != 200:
            return setup, None
        code = code_now(TotpDevice.objects.get(user=self.user).key)
        return setup, self.post("totp/confirm/", {"ticket": ticket, "code": code})

    def test_the_setup_ticket_outlives_the_second_step_one(self):
        ticket = self.ticket()
        with later(mfa.TICKET_SECONDS + 1):
            setup, confirm = self.set_up(ticket)
        self.assertEqual((setup.status_code, confirm.status_code), (200, 200))
        self.assertIn("_auth_user_id", self.client.session)
        for response in (setup, confirm):
            self.assertIn("no-store", response["Cache-Control"])

    def test_the_setup_ticket_expires_with_its_setting(self):
        for seconds, extra in ((900, {}), (60, {"MFA_SETUP_TICKET_SECONDS": 60})):
            with self.subTest(seconds=seconds), override_settings(**extra):
                cache.clear()
                ticket = self.ticket()
                with later(seconds - 2):
                    self.assertIsNotNone(mfa.read_ticket(ticket, mfa.SETUP))
                with later(seconds + 1):
                    setup, _confirm = self.set_up(ticket)
                self.assertEqual(setup.status_code, 400)
        self.assertFalse(TotpDevice.objects.exists())

    def test_the_ticket_of_the_second_step_keeps_180_seconds(self):
        TotpDevice.objects.create(user=self.user, key="ab" * 20, confirmed=True)
        ticket = self.sign_in().json()["ticket"]
        with later(mfa.TICKET_SECONDS + 1):
            body = {"ticket": ticket, "method": "totp", "code": code_now("ab" * 20)}
            response = self.post("verify/", body)
        self.assertEqual((response.status_code, response.json()), (400, {"detail": str(ticket_error())}))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_a_setup_ticket_is_not_a_second_step(self):
        ticket = self.ticket()
        self.set_up_body = {"ticket": ticket, "method": "totp", "code": "000000"}
        self.assertEqual(self.post("verify/", self.set_up_body).status_code, 400)
        self.assertEqual(self.post("passkey/login-options/", {"ticket": ticket}).status_code, 400)
        self.assertIsNone(mfa.read_ticket(ticket, mfa.VERIFY))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_a_lifetime_below_one_second_stops_the_start(self):
        with override_settings(MFA_SETUP_TICKET_SECONDS=0):
            found = [message for message in check_mfa_settings(None) if message.id == "fmc_auth.E004"]
        self.assertEqual(len(found), 1)
        self.assertIn("MFA_SETUP_TICKET_SECONDS", found[0].msg)


class TicketEndsWithThePasswordTests(MfaTestCase):
    """A ticket issued with the old password is refused like an expired one (AU13)."""

    def change_by_the_user(self):
        self.user.set_password("Another-long-Password-2!")
        self.user.save()

    def reset_by_the_staff(self):
        staff = get_user_model().objects.create_user("staff@example.it", password=PASSWORD, is_staff=True)
        api = APIClient()
        api.force_login(staff)
        body = {**OWN, "confirm": True}
        self.assertEqual(api.post(f"{USERS}{self.user.pk}/reset-password/", body, format="json").status_code, 200)

    def assert_refused(self, response):
        self.assertEqual((response.status_code, response.json()), (400, {"detail": str(ticket_error())}))

    def setup_requests(self, ticket):
        return (
            ("totp/setup/", {"ticket": ticket}),
            ("totp/confirm/", {"ticket": ticket, "code": "123456"}),
            ("passkey/register-options/", {"ticket": ticket}),
            ("passkey/register/", {"ticket": ticket, "credential": {"id": "x"}}),
        )

    @override_settings(MFA_REQUIRED_USERS=True)
    def test_the_setup_ticket_of_the_old_password_is_refused(self):
        for change in (self.change_by_the_user, self.reset_by_the_staff):
            with self.subTest(change=change.__name__):
                cache.clear()
                self.user.set_password(PASSWORD)
                self.user.save()
                ticket = self.sign_in().json()["ticket"]
                secret = self.post("totp/setup/", {"ticket": ticket})
                self.assertEqual(secret.status_code, 200)
                change()
                code = code_now(TotpDevice.objects.get(user=self.user).key)
                for path, body in self.setup_requests(ticket):
                    with self.subTest(path=path):
                        self.assert_refused(self.post(path, body))
                self.assert_refused(self.post("totp/confirm/", {"ticket": ticket, "code": code}))
                self.assertFalse(TotpDevice.objects.filter(confirmed=True).exists())
                self.assertNotIn("_auth_user_id", self.client.session)

    def test_the_ticket_of_the_second_step_of_the_old_password_is_refused(self):
        TotpDevice.objects.create(user=self.user, key="ab" * 20, confirmed=True)
        for change in (self.change_by_the_user, self.reset_by_the_staff):
            with self.subTest(change=change.__name__):
                cache.clear()
                self.user.set_password(PASSWORD)
                self.user.save()
                ticket = self.sign_in().json()["ticket"]
                change()
                body = {"ticket": ticket, "method": "totp", "code": code_now("ab" * 20)}
                self.assert_refused(self.post("verify/", body))
                self.assert_refused(self.post("passkey/login-options/", {"ticket": ticket}))
                self.assertNotIn("_auth_user_id", self.client.session)

    def test_without_a_change_the_tickets_are_accepted(self):
        TotpDevice.objects.create(user=self.user, key="ab" * 20, confirmed=True)
        ticket = self.sign_in().json()["ticket"]
        # A save that does not touch the password keeps the ticket.
        self.user.save()
        body = {"ticket": ticket, "method": "totp", "code": code_now("ab" * 20)}
        self.assertEqual(self.post("verify/", body).status_code, 204)


@override_settings(MFA_REQUIRED_USERS=True)
class SetupTicketAfterAFirstMethodTests(MfaTestCase):
    """Who knows only the password keeps a setup ticket: it opens nothing once a method exists (AU02)."""

    def assert_refused(self, response):
        self.assertEqual((response.status_code, response.json()), (400, {"detail": str(ticket_error())}))

    def two_tickets(self):
        """(owner's ticket, other ticket), the other one with its first steps already taken."""
        owner = self.sign_in().json()["ticket"]
        other = self.sign_in().json()["ticket"]
        return owner, other

    def assert_every_setup_route_refused(self, other, secret, passkey_answer):
        before = (self.client.session.get("_auth_user_id"), self.methods())
        code = code_now(secret) if secret else "123456"
        for path, body in (
            ("totp/setup/", {}),
            ("totp/confirm/", {"code": code}),
            ("passkey/register-options/", {}),
            ("passkey/register/", {"credential": passkey_answer}),
        ):
            with self.subTest(path=path):
                self.assert_refused(self.post(path, {**body, "ticket": other}))
        self.assertEqual((self.client.session.get("_auth_user_id"), self.methods()), before)

    def methods(self):
        return (
            list(TotpDevice.objects.filter(confirmed=True).values_list("key", flat=True)),
            list(WebAuthnCredential.objects.values_list("credential_id", flat=True)),
            BackupCode.objects.count(),
        )

    def test_after_an_app_the_other_ticket_adds_no_passkey(self):
        owner, other = self.two_tickets()
        # The other ticket has a valid challenge before the owner finishes.
        options = self.post("passkey/register-options/", {"ticket": other}).json()
        self.assertEqual(self.setup_totp(owner)[1].status_code, 200)
        self.client.logout()
        self.client.get("/api/auth/csrf/")
        self.assert_every_setup_route_refused(other, None, FakePasskey().register(options))
        self.assertFalse(WebAuthnCredential.objects.exists())
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_after_a_passkey_the_other_ticket_adds_no_app(self):
        owner, other = self.two_tickets()
        # The other ticket has a secret not yet confirmed before the owner finishes.
        self.assertEqual(self.post("totp/setup/", {"ticket": other}).status_code, 200)
        secret = TotpDevice.objects.get().key
        self.assertEqual(self.register_passkey(ticket=owner)[2].status_code, 201)
        self.client.logout()
        self.client.get("/api/auth/csrf/")
        self.assert_every_setup_route_refused(other, secret, {"id": "x"})
        self.assertFalse(TotpDevice.objects.filter(confirmed=True).exists())
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_the_login_answer_with_a_ticket_is_not_kept(self):
        response = self.sign_in()
        self.assertIn("ticket", response.json())
        self.assertIn("no-store", response["Cache-Control"])


@override_settings(MFA_REQUIRED_USERS=True)
class SetupTicketWithTheOnlyMethodOffTests(MfaTestCase):
    """A method switched off or not allowed counts as absent: the user sets up another one (AU02, wanted)."""

    def test_the_only_app_is_off_and_the_ticket_adds_a_passkey(self):
        for off in ({"MFA_TOTP_ACT": False}, {"MFA_METHODS_USERS": "passkey"}):
            with self.subTest(off=off):
                cache.clear()
                WebAuthnCredential.objects.all().delete()
                TotpDevice.objects.all().delete()
                TotpDevice.objects.create(user=self.user, key="ab" * 20, confirmed=True)
                with override_settings(**off):
                    body = self.sign_in().json()
                    self.assertTrue(body["setup_required"])
                    self.assertEqual(self.register_passkey(ticket=body["ticket"])[2].status_code, 201)
                    self.assertIn("_auth_user_id", self.client.session)
                    self.assertEqual(mfa.registered_methods(self.user), ["passkey"])
                # The data of the method that was off stay, and count again when it is back.
                self.assertEqual(mfa.registered_methods(self.user), ["totp", "passkey"])
                self.client.logout()
                self.client.get("/api/auth/csrf/")

    def test_the_only_passkey_is_off_and_the_ticket_adds_an_app(self):
        WebAuthnCredential.objects.create(user=self.user, credential_id="k1", public_key="k")
        with override_settings(MFA_PASSKEY_ACT=False):
            body = self.sign_in().json()
            self.assertTrue(body["setup_required"])
            self.assertEqual(self.setup_totp(body["ticket"])[1].status_code, 200)
            self.assertIn("_auth_user_id", self.client.session)
        self.assertEqual(mfa.registered_methods(self.user), ["totp", "passkey"])


class PasswordToUnlockAnotherUserTests(MfaTestCase):
    """`mfa-reset` asks the password of the staff who acts, like delete and temporary password (AU13)."""

    def setUp(self):
        super().setUp()
        self.staff = get_user_model().objects.create_user("staff@example.it", password=PASSWORD, is_staff=True)
        BackupCode.objects.create(user=self.user, code_hash="1" * 64)
        self.api = APIClient()
        self.api.force_login(self.staff)
        self.url = f"{USERS}{self.user.pk}/mfa-reset/"
        self.unlocked = Recorder(self, signals.mfa_reset)
        self.failed_logins = Recorder(self, signals.login_failed)

    def test_without_or_with_a_wrong_password_nothing_happens(self):
        for body, counted in (({}, 0), (WRONG, 1)):
            with self.subTest(body=body):
                response = self.api.post(self.url, body, format="json")
                self.assertEqual((response.status_code, set(response.json())), (400, {"current_password"}))
                self.assertEqual(guesses(self.staff), counted)
        self.assertTrue(BackupCode.objects.filter(user=self.user).exists())
        self.assertEqual((self.unlocked.calls, self.failed_logins.calls), ([], []))

    def test_the_password_of_the_target_is_not_the_one_asked(self):
        self.user.set_password("The-password-of-the-target-1")
        self.user.save()
        body = {"current_password": "The-password-of-the-target-1"}
        self.assertEqual(self.api.post(self.url, body, format="json").status_code, 400)
        self.assertTrue(BackupCode.objects.filter(user=self.user).exists())

    def test_the_right_password_unlocks_and_uses_no_slot(self):
        with mock.patch.object(PasswordChangeThrottle, "rate", "1/min", create=True):
            for _ in range(3):
                self.assertEqual(self.api.post(self.url, OWN, format="json").status_code, 204)
        self.assertEqual(guesses(self.staff), 0)
        self.assertFalse(BackupCode.objects.filter(user=self.user).exists())

    def test_the_wrong_passwords_block_the_unlock(self):
        with mock.patch.object(PasswordChangeThrottle, "rate", "1/min", create=True):
            self.assertEqual(self.api.post(self.url, WRONG, format="json").status_code, 400)
            self.assertEqual(self.api.post(self.url, OWN, format="json").status_code, 429)
        self.assertTrue(BackupCode.objects.filter(user=self.user).exists())
