"""Second factor of the user (AU02, AU03): status, app code, passkeys, backup codes, setup by ticket."""

import time
from contextlib import contextmanager
from io import StringIO
from unittest import mock

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from fmc_django.auth import mfa, signals
from fmc_django.auth.mfa_manage_views import NO_METHOD, TOO_MANY
from fmc_django.auth.models import BackupCode, TotpDevice, WebAuthnCredential

from .fake_passkey import FakePasskey
from .modes import LOGIN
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
BASE = "/api/auth/mfa/"
# A logged user gives the password to change the second factor; with the setup ticket it is not asked.
OWN = {"current_password": PASSWORD}


@override_settings(**SETTINGS)
class MfaTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user("a@example.it", password=PASSWORD)
        self.client = APIClient(enforce_csrf_checks=True)
        self.client.get("/api/auth/csrf/")

    def csrf(self):
        return {"HTTP_X_CSRFTOKEN": self.client.cookies["csrftoken"].value}

    def post(self, path, data=None):
        return self.client.post(BASE + path, data or {}, format="json", **self.csrf())

    def delete(self, path):
        return self.client.delete(BASE + path, OWN, format="json", **self.csrf())

    def sign_in(self):
        response = self.client.post(
            "/api/auth/login/", {LOGIN: "a@example.it", "password": PASSWORD}, format="json", **self.csrf()
        )
        self.client.get("/api/auth/csrf/")  # login() ruota il token CSRF
        return response

    def setup_totp(self, ticket=None):
        data = {"ticket": ticket} if ticket else {}
        body = self.post("totp/setup/", data or OWN).json()
        secret = TotpDevice.objects.get(user=self.user).key
        code = current_code(TotpDevice(key=secret))
        return body, self.post("totp/confirm/", {**data, "code": code})

    def register_passkey(self, key=None, ticket=None, name="Phone"):
        key = key or FakePasskey()
        data = {"ticket": ticket} if ticket else {}
        options = self.post("passkey/register-options/", data or OWN).json()
        return key, options, self.post("passkey/register/", {**data, "credential": key.register(options), "name": name})


class MfaStatusAndSetupTests(MfaTestCase):
    def test_anonymous_without_ticket_is_refused(self):
        self.assertIn(self.client.get(BASE).status_code, (401, 403))
        self.assertEqual(self.post("totp/setup/").status_code, 400)

    def test_status(self):
        self.sign_in()
        body = self.client.get(BASE).json()
        self.assertEqual(
            body,
            {
                "required": False,
                "allowed": ["totp", "passkey"],
                "registered": [],
                "passkeys": [],
                "backup_codes_left": 0,
                "stored": {"totp": False, "passkeys": 0},
            },
        )

    def test_totp_setup_gives_backup_codes_the_first_time(self):
        self.sign_in()
        added = Recorder(self, signals.mfa_method_added)
        body, confirm = self.setup_totp()
        self.assertTrue(body["uri"].startswith("otpauth://totp/"))
        self.assertEqual(confirm.status_code, 200)
        self.assertEqual(len(confirm.json()["backup_codes"]), mfa.BACKUP_CODES)
        self.assertEqual(added.calls[0]["method"], "totp")
        self.assertEqual(self.client.get(BASE).json()["registered"], ["totp"])
        # Già attivo: una nuova configurazione non lo sostituisce.
        self.assertEqual(self.post("totp/setup/", OWN).status_code, 400)

    def test_wrong_confirmation_code(self):
        self.sign_in()
        self.post("totp/setup/", OWN)
        self.assertEqual(self.post("totp/confirm/", {"code": "000000"}).status_code, 400)
        self.assertEqual(mfa.registered_methods(self.user), [])

    def test_method_not_allowed_for_the_group(self):
        self.sign_in()
        with override_settings(MFA_METHODS_USERS="passkey"):
            self.assertEqual(self.post("totp/setup/", OWN).status_code, 400)
        with override_settings(MFA_PASSKEY_ACT=False):
            self.assertEqual(self.post("passkey/register-options/", OWN).status_code, 400)

    def test_passkey_registration_and_list(self):
        self.sign_in()
        key, _options, response = self.register_passkey()
        self.assertEqual(response.status_code, 201)
        self.assertEqual(len(response.json()["backup_codes"]), mfa.BACKUP_CODES)
        stored = WebAuthnCredential.objects.get()
        self.assertEqual((stored.credential_id, stored.name, stored.transports), (key.id, "Phone", ["internal"]))
        passkeys = self.client.get(BASE).json()["passkeys"]
        self.assertEqual([(p["id"], p["name"]) for p in passkeys], [(stored.pk, "Phone")])
        self.assertNotIn("public_key", passkeys[0])
        # Seconda passkey: niente codici nuovi, quelli di prima restano validi.
        _key, _options, second = self.register_passkey(name="PC")
        self.assertEqual(second.json()["backup_codes"], [])

    def test_passkey_registration_from_another_site_or_reused_challenge(self):
        self.sign_in()
        key = FakePasskey()
        options = self.post("passkey/register-options/", OWN).json()
        bad = self.post("passkey/register/", {"credential": key.register(options, origin="https://evil.example")})
        self.assertEqual(bad.status_code, 400)
        again = self.post("passkey/register/", {"credential": key.register(options)})
        self.assertEqual(again.status_code, 400)  # sfida già usata
        self.assertFalse(WebAuthnCredential.objects.exists())

    def test_same_passkey_twice_is_refused(self):
        self.sign_in()
        key, _options, _response = self.register_passkey()
        _key, _options, again = self.register_passkey(key=key)
        self.assertEqual(again.status_code, 400)
        self.assertEqual(WebAuthnCredential.objects.count(), 1)

    def test_backup_codes_need_a_method_and_replace_the_old_ones(self):
        self.sign_in()
        self.assertEqual(self.post("backup-codes/", OWN).json()["detail"], str(NO_METHOD))
        _body, confirm = self.setup_totp()
        old = confirm.json()["backup_codes"]
        renewed = Recorder(self, signals.mfa_backup_codes_renewed)
        new = self.post("backup-codes/", OWN).json()["backup_codes"]
        self.assertEqual(len(new), mfa.BACKUP_CODES)
        self.assertFalse(mfa.use_backup_code(self.user, old[0]))
        self.assertEqual(len(renewed.calls), 1)


class MfaLimitsAndFailuresTests(MfaTestCase):
    def test_passkeys_have_a_maximum(self):
        self.sign_in()
        WebAuthnCredential.objects.bulk_create(
            WebAuthnCredential(user=self.user, credential_id=f"k{n}", public_key="k") for n in range(mfa.MAX_PASSKEYS)
        )
        response = self.post("passkey/register-options/", OWN)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"], str(TOO_MANY))

    def test_backup_codes_failing_leave_no_method(self):
        self.sign_in()
        self.post("totp/setup/", OWN)
        code = current_code(TotpDevice.objects.get())
        with mock.patch.object(mfa, "new_backup_codes", side_effect=DatabaseError("boom")):
            with self.assertRaises(DatabaseError):
                self.post("totp/confirm/", {"code": code})
        self.assertEqual(mfa.registered_methods(self.user), [])
        with mock.patch.object(mfa, "new_backup_codes", side_effect=DatabaseError("boom")):
            with self.assertRaises(DatabaseError):
                self.register_passkey()
        self.assertFalse(WebAuthnCredential.objects.exists())

    def test_reset_command(self):
        self.sign_in()
        self.setup_totp()
        reset = Recorder(self, signals.mfa_reset)
        out = StringIO()
        call_command("reset_mfa", "A@example.it", stdout=out)
        self.assertEqual(mfa.registered_methods(self.user), [])
        self.assertIn(f"{1 + mfa.BACKUP_CODES} rows", out.getvalue())
        self.assertEqual((reset.calls[0]["actor"], reset.calls[0]["user"]), (None, self.user))
        with self.assertRaises(CommandError):
            call_command("reset_mfa", "nobody@example.it", stdout=out)


class MfaRemovalTests(MfaTestCase):
    def test_optional_methods_are_removed_with_their_codes(self):
        self.sign_in()
        self.setup_totp()
        removed = Recorder(self, signals.mfa_method_removed)
        self.assertEqual(self.delete("totp/").status_code, 204)
        self.assertEqual(removed.calls[0]["method"], "totp")
        # Nessun metodo rimasto: i codici di riserva non servono più.
        self.assertFalse(BackupCode.objects.exists())
        self.assertEqual(self.delete("totp/").status_code, 404)

    def test_the_last_method_of_a_required_user_stays(self):
        self.sign_in()
        self.setup_totp()
        _key, _options, _response = self.register_passkey()
        passkey = WebAuthnCredential.objects.get()
        with override_settings(MFA_REQUIRED_USERS=True):
            self.assertEqual(self.delete("totp/").status_code, 204)
            response = self.delete(f"passkeys/{passkey.pk}/")
            self.assertEqual(response.status_code, 400)
        self.assertTrue(WebAuthnCredential.objects.exists())

    def test_passkey_of_another_user_is_not_found(self):
        other = get_user_model().objects.create_user("o@example.it", password=PASSWORD)
        row = WebAuthnCredential.objects.create(user=other, credential_id="x", public_key="k")
        self.sign_in()
        self.assertEqual(self.delete(f"passkeys/{row.pk}/").status_code, 404)
        self.assertTrue(WebAuthnCredential.objects.filter(pk=row.pk).exists())


TOTP_OFF = {"MFA_TOTP_ACT": False}
PASSKEY_OFF = {"MFA_PASSKEY_ACT": False}


class MfaStoredAndSwitchedOffTests(MfaTestCase):
    """AU02: a method off is not offered, but the user sees what is stored and can remove it."""

    def status(self):
        return self.client.get(BASE).json()

    def store(self, totp=False, passkeys=0):
        if totp:
            TotpDevice.objects.create(user=self.user, key="00" * 20, confirmed=True)
        for n in range(passkeys):
            WebAuthnCredential.objects.create(user=self.user, credential_id=f"k{n}", public_key="k")

    def delete_passkey(self):
        return self.delete(f"passkeys/{WebAuthnCredential.objects.filter(user=self.user).first().pk}/")

    def test_stored_in_every_combination(self):
        self.sign_in()
        for totp, passkeys in ((False, 0), (True, 0), (False, 2), (True, 1)):
            TotpDevice.objects.all().delete()
            WebAuthnCredential.objects.all().delete()
            self.store(totp, passkeys)
            for totp_on, passkey_on in ((True, True), (False, True), (True, False), (False, False)):
                with self.subTest(totp=totp, passkeys=passkeys, totp_on=totp_on, passkey_on=passkey_on):
                    with override_settings(MFA_TOTP_ACT=totp_on, MFA_PASSKEY_ACT=passkey_on):
                        body = self.status()
                    self.assertEqual(body["stored"], {"totp": totp, "passkeys": passkeys})
                    self.assertEqual(len(body["passkeys"]), passkeys)
                    usable = {"totp": totp and totp_on, "passkey": passkeys and passkey_on}
                    self.assertEqual(body["registered"], [method for method, found in usable.items() if found])

    def test_stored_of_a_method_not_allowed_for_the_group(self):
        self.sign_in()
        self.store(totp=True)
        with override_settings(MFA_METHODS_USERS="passkey"):
            body = self.status()
        self.assertEqual((body["allowed"], body["registered"]), (["passkey"], []))
        self.assertEqual(body["stored"], {"totp": True, "passkeys": 0})

    def test_stored_ignores_unconfirmed_and_other_users(self):
        other = get_user_model().objects.create_user("o@example.it", password=PASSWORD)
        TotpDevice.objects.create(user=other, key="00" * 20, confirmed=True)
        WebAuthnCredential.objects.create(user=other, credential_id="o", public_key="k")
        self.sign_in()
        self.post("totp/setup/", OWN)
        for switches in ({}, TOTP_OFF):
            with self.subTest(switches=switches), override_settings(**switches):
                self.assertEqual(self.status()["stored"], {"totp": False, "passkeys": 0})

    def test_what_a_method_off_holds_is_removed_even_when_the_second_factor_is_required(self):
        # Required, the other method allowed and not set up: before 0.9.0 this answered "last method".
        for required in (False, True):
            for switches, stored, path in (
                (TOTP_OFF, {"totp": True}, "totp/"),
                (PASSKEY_OFF, {"passkeys": 1}, None),
                ({"MFA_METHODS_USERS": "passkey"}, {"totp": True}, "totp/"),
            ):
                with self.subTest(required=required, switches=switches):
                    cache.clear()
                    TotpDevice.objects.all().delete()
                    WebAuthnCredential.objects.all().delete()
                    self.client.logout()
                    self.client.get("/api/auth/csrf/")
                    self.sign_in()
                    self.store(**stored)
                    mfa.new_backup_codes(self.user)
                    removed = Recorder(self, signals.mfa_method_removed)
                    with override_settings(MFA_REQUIRED_USERS=required, **switches):
                        response = self.delete(path) if path else self.delete_passkey()
                        self.assertEqual(response.status_code, 204)
                        self.assertEqual(self.status()["stored"], {"totp": False, "passkeys": 0})
                    self.assertEqual(len(removed.calls), 1)
                    self.assertFalse(BackupCode.objects.exists())

    def test_app_is_removed_after_the_site_drops_the_encryption_key(self):
        self.sign_in()
        self.store(totp=True)
        with override_settings(MFA_TOTP_ACT=False, SETTINGS_ENCRYPTION_KEY=""):
            self.assertTrue(self.status()["stored"]["totp"])
            self.assertEqual(self.delete("totp/").status_code, 204)
        self.assertFalse(TotpDevice.objects.exists())

    def test_removal_of_a_method_off_asks_the_password(self):
        self.sign_in()
        self.store(totp=True, passkeys=1)
        passkey = WebAuthnCredential.objects.get()
        with override_settings(MFA_TOTP_ACT=False, MFA_PASSKEY_ACT=False):
            for path in ("totp/", f"passkeys/{passkey.pk}/"):
                for data in ({}, {"current_password": "wrong-password-1"}):
                    with self.subTest(path=path, data=data):
                        response = self.client.delete(BASE + path, data, format="json", **self.csrf())
                        self.assertEqual(response.status_code, 400)
                        self.assertIn("current_password", response.json())
            self.assertEqual(self.status()["stored"], {"totp": True, "passkeys": 1})

    def test_a_method_off_cannot_be_added(self):
        self.sign_in()
        with override_settings(MFA_TOTP_ACT=False, MFA_PASSKEY_ACT=False):
            self.assertEqual(self.post("totp/setup/", OWN).status_code, 400)
            self.assertEqual(self.post("passkey/register-options/", OWN).status_code, 400)
        # The first step was taken while the method was on: the second is refused all the same.
        self.post("totp/setup/", OWN)
        code = current_code(TotpDevice.objects.get())
        key = FakePasskey()
        options = self.post("passkey/register-options/", OWN).json()
        with override_settings(MFA_TOTP_ACT=False, MFA_PASSKEY_ACT=False):
            self.assertEqual(self.post("totp/confirm/", {"code": code}).status_code, 400)
            answer = {"credential": key.register(options)}
            self.assertEqual(self.post("passkey/register/", answer).status_code, 400)
            self.assertEqual(self.status()["stored"], {"totp": False, "passkeys": 0})

    @override_settings(MFA_REQUIRED_USERS=True)
    def test_the_last_method_on_stays_while_the_one_off_goes(self):
        for switches, kept, removed in ((TOTP_OFF, "passkey", "totp"), (PASSKEY_OFF, "totp", "passkey")):
            with self.subTest(switches=switches):
                cache.clear()
                TotpDevice.objects.all().delete()
                WebAuthnCredential.objects.all().delete()
                self.client.logout()
                self.client.get("/api/auth/csrf/")
                with override_settings(MFA_REQUIRED_USERS=False):
                    self.sign_in()
                self.store(totp=True, passkeys=1)
                calls = {"totp": lambda: self.delete("totp/"), "passkey": self.delete_passkey}
                with override_settings(**switches):
                    self.assertEqual(calls[kept]().status_code, 400)
                    self.assertEqual(calls[removed]().status_code, 204)
                    self.assertEqual(calls[kept]().status_code, 400)
                    self.assertEqual(self.status()["registered"], [kept])


@contextmanager
def failing_log(signal):
    """A receiver that fails like a log row that cannot be written."""

    def write_log(**kwargs):
        raise RuntimeError("log down")

    signal.connect(write_log, weak=False, dispatch_uid="failing-log")
    try:
        yield
    finally:
        signal.disconnect(dispatch_uid="failing-log")


class MfaLogInTheSameTransactionTests(MfaTestCase):
    """L01: the project writes the log from the signals; when it fails, the change does not stay."""

    def codes(self):
        return sorted(BackupCode.objects.filter(user=self.user).values_list("code_hash", flat=True))

    def test_new_app_is_undone_when_the_log_fails(self):
        self.sign_in()
        with failing_log(signals.mfa_method_added), self.assertRaises(RuntimeError):
            self.setup_totp()
        self.assertEqual(mfa.registered_methods(self.user), [])
        self.assertEqual(self.codes(), [])

    def test_new_passkey_is_undone_when_the_log_fails(self):
        self.sign_in()
        with failing_log(signals.mfa_method_added), self.assertRaises(RuntimeError):
            self.register_passkey()
        self.assertFalse(WebAuthnCredential.objects.exists())
        self.assertEqual(self.codes(), [])

    def test_renewed_codes_are_undone_when_the_log_fails(self):
        self.sign_in()
        self.setup_totp()
        before = self.codes()
        with failing_log(signals.mfa_backup_codes_renewed), self.assertRaises(RuntimeError):
            self.post("backup-codes/", OWN)
        self.assertEqual(self.codes(), before)

    def test_removal_is_undone_when_the_log_fails(self):
        self.sign_in()
        self.setup_totp()
        before = self.codes()
        with failing_log(signals.mfa_method_removed), self.assertRaises(RuntimeError):
            self.delete("totp/")
        self.assertEqual(mfa.registered_methods(self.user), ["totp"])
        self.assertEqual(self.codes(), before)

    def test_reset_command_is_undone_when_the_log_fails(self):
        self.sign_in()
        self.setup_totp()
        before = self.codes()
        with failing_log(signals.mfa_reset), self.assertRaises(RuntimeError):
            call_command("reset_mfa", "a@example.it", stdout=StringIO())
        self.assertEqual(mfa.registered_methods(self.user), ["totp"])
        self.assertEqual(self.codes(), before)


@override_settings(MFA_REQUIRED_USERS=True)
class MfaSetupByTicketTests(MfaTestCase):
    def ticket(self):
        body = self.sign_in().json()
        self.assertTrue(body["setup_required"])
        return body["ticket"]

    def logged_in(self):
        return "_auth_user_id" in self.client.session

    def test_first_totp_through_the_ticket_opens_the_session(self):
        ticket = self.ticket()
        self.assertFalse(self.logged_in())
        succeeded = Recorder(self, signals.login_succeeded)
        _body, confirm = self.setup_totp(ticket=ticket)
        self.assertEqual(confirm.status_code, 200)
        self.assertEqual(len(confirm.json()["backup_codes"]), mfa.BACKUP_CODES)
        self.assertTrue(self.logged_in())
        self.assertEqual(succeeded.calls[0]["method"], "totp")
        self.assertIsNone(mfa.read_ticket(ticket))

    def test_first_passkey_through_the_ticket_opens_the_session(self):
        ticket = self.ticket()
        _key, _options, response = self.register_passkey(ticket=ticket)
        self.assertEqual(response.status_code, 201)
        self.assertTrue(self.logged_in())

    def test_ticket_of_the_second_step_cannot_add_methods(self):
        mfa.start_totp(self.user)
        device = TotpDevice.objects.get()
        mfa.verify_totp(self.user, current_code(device), confirmed=False)
        body = self.sign_in().json()
        self.assertFalse(body["setup_required"])
        self.assertEqual(self.post("passkey/register-options/", {"ticket": body["ticket"]}).status_code, 400)

    def test_first_method_by_ticket_is_undone_when_the_log_fails(self):
        # Il metodo torna indietro e la sessione non si apre; il ticket (in cache) resta consumato.
        ticket = self.ticket()
        succeeded = Recorder(self, signals.login_succeeded)
        with failing_log(signals.mfa_method_added), self.assertRaises(RuntimeError):
            self.setup_totp(ticket=ticket)
        self.assertEqual(mfa.registered_methods(self.user), [])
        self.assertFalse(BackupCode.objects.exists())
        self.assertFalse(self.logged_in())
        self.assertEqual(succeeded.calls, [])

    def test_wrong_codes_end_the_setup_ticket(self):
        ticket = self.ticket()
        self.post("totp/setup/", {"ticket": ticket})
        for _ in range(mfa.TICKET_MAX_FAILURES):
            self.post("totp/confirm/", {"ticket": ticket, "code": "000000"})
        self.assertIsNone(mfa.read_ticket(ticket))
        self.assertFalse(self.logged_in())

    def wrong_on_new_setup_tickets(self, count):
        for _ in range(count):
            ticket = mfa.issue_ticket(self.user, mfa.SETUP)
            self.post("totp/setup/", {"ticket": ticket})
            self.assertEqual(self.post("totp/confirm/", {"ticket": ticket, "code": "000000"}).status_code, 400)

    def test_user_limit_blocks_the_totp_confirmation_across_tickets(self):
        self.wrong_on_new_setup_tickets(10)
        ticket = mfa.issue_ticket(self.user, mfa.SETUP)
        self.post("totp/setup/", {"ticket": ticket})
        code = current_code(TotpDevice.objects.get(user=self.user))
        response = self.post("totp/confirm/", {"ticket": ticket, "code": code})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["detail"], str(mfa.TOO_MANY_ATTEMPTS))
        self.assertFalse(self.logged_in())
        self.assertEqual(mfa.registered_methods(self.user), [])
        # Il ticket non è consumato né contato: finita la finestra si può riprovare.
        self.assertEqual(mfa.read_ticket(ticket)["failures"], 0)
        later = mock.Mock(time=lambda: time.time() + 3601)
        with mock.patch("fmc_django.auth.mfa.time", later):
            self.assertFalse(mfa.user_blocked(self.user))

    def test_reaching_the_limit_on_setup_tickets_sends_mfa_user_locked(self):
        recorder = Recorder(self, signals.mfa_user_locked)
        self.wrong_on_new_setup_tickets(9)
        self.assertEqual(recorder.calls, [])
        self.wrong_on_new_setup_tickets(1)
        self.assertEqual(len(recorder.calls), 1)
        self.assertEqual(recorder.calls[0]["user"], self.user)

    def test_user_limit_blocks_the_passkey_registration_with_ticket(self):
        self.wrong_on_new_setup_tickets(10)
        ticket = mfa.issue_ticket(self.user, mfa.SETUP)
        _key, _options, response = self.register_passkey(ticket=ticket)
        self.assertEqual(response.status_code, 429)
        self.assertFalse(WebAuthnCredential.objects.exists())
        self.assertFalse(self.logged_in())

    @override_settings(MFA_REQUIRED_USERS=False)
    def test_user_limit_does_not_block_a_logged_user(self):
        self.wrong_on_new_setup_tickets(10)
        self.sign_in()  # senza obbligo il login con la sola password apre la sessione
        self.post("totp/setup/", OWN)
        code = current_code(TotpDevice.objects.get(user=self.user))
        self.assertEqual(self.post("totp/confirm/", {"code": code}).status_code, 200)

    def test_staff_unlock_clears_the_user_counter(self):
        self.wrong_on_new_setup_tickets(10)
        mfa.remove_all(self.user)
        _body, confirm = self.setup_totp(ticket=self.ticket())
        self.assertEqual(confirm.status_code, 200)

    def test_reset_command_clears_the_user_counter(self):
        self.wrong_on_new_setup_tickets(10)
        call_command("reset_mfa", "a@example.it", stdout=StringIO())
        _body, confirm = self.setup_totp(ticket=self.ticket())
        self.assertEqual(confirm.status_code, 200)

    def test_success_by_ticket_resets_the_user_counter(self):
        self.wrong_on_new_setup_tickets(3)
        _body, confirm = self.setup_totp(ticket=self.ticket())
        self.assertEqual(confirm.status_code, 200)
        self.assertIsNone(cache.get(mfa.user_failures_key(self.user)))

    def test_ticket_cannot_read_or_remove(self):
        ticket = self.ticket()
        self.assertEqual(self.client.get(BASE, {"ticket": ticket}).status_code, 403)
        self.assertEqual(self.delete("totp/").status_code, 403)
        self.assertEqual(self.post("backup-codes/", {"ticket": ticket}).status_code, 403)
