"""Second factor rules and secrets (AU02, AU03, D38): groups, switches, TOTP, backup codes, tickets."""

import time
from io import StringIO
from unittest import mock

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.checks import run_checks
from django.core.management import call_command
from django.db import DatabaseError, connection
from django.test import TestCase, override_settings
from django_otp.oath import TOTP as OathTotp

from fmc_django.auth import mfa
from fmc_django.auth.models import BackupCode, TotpDevice, WebAuthnCredential

KEY = Fernet.generate_key().decode()
ALL_ON = {"MFA_TOTP_ACT": True, "MFA_PASSKEY_ACT": True, "SETTINGS_ENCRYPTION_KEY": KEY}


def current_code(device):
    return f"{OathTotp(bytes.fromhex(device.key)).token():06d}"


@override_settings(**ALL_ON)
class MfaRulesTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.user = users.create_user(username="u@example.it", password="x")
        self.staff = users.create_user(username="s@example.it", password="x", is_staff=True)
        self.superuser = users.create_user(username="r@example.it", password="x", is_superuser=True)

    def confirm_totp(self, user):
        device = mfa.start_totp(user)
        self.assertTrue(mfa.verify_totp(user, current_code(device), confirmed=False))
        return device

    def test_methods_follow_group_and_site_switches(self):
        with override_settings(MFA_METHODS_STAFF="passkey", MFA_METHODS_USERS=("totp",)):
            self.assertEqual(mfa.allowed_methods(self.staff), ["passkey"])
            self.assertEqual(mfa.allowed_methods(self.user), ["totp"])
            self.assertEqual(mfa.allowed_methods(self.superuser), ["totp", "passkey"])
        with override_settings(MFA_TOTP_ACT=False):
            self.assertEqual(mfa.allowed_methods(self.user), ["passkey"])

    def test_required_only_with_an_allowed_method(self):
        with override_settings(MFA_REQUIRED_STAFF=True):
            self.assertTrue(mfa.is_required(self.staff))
            self.assertFalse(mfa.is_required(self.user))
        with override_settings(MFA_REQUIRED_STAFF=True, MFA_TOTP_ACT=False, MFA_PASSKEY_ACT=False):
            self.assertFalse(mfa.is_required(self.staff))

    def test_login_step(self):
        self.assertIsNone(mfa.login_step(self.user))
        with override_settings(MFA_REQUIRED_USERS=True):
            self.assertEqual(mfa.login_step(self.user), mfa.SETUP)
        self.confirm_totp(self.user)
        self.assertEqual(mfa.login_step(self.user), mfa.VERIFY)
        # Metodo spento dall'interruttore: non si chiede più.
        with override_settings(MFA_TOTP_ACT=False):
            self.assertIsNone(mfa.login_step(self.user))

    def test_totp_secret_is_encrypted_and_a_code_works_once(self):
        device = mfa.start_totp(self.user)
        self.assertFalse(mfa.verify_totp(self.user, current_code(device)))  # non ancora confermato
        code = current_code(device)
        self.assertTrue(mfa.verify_totp(self.user, code, confirmed=False))
        self.assertFalse(mfa.verify_totp(self.user, code))  # stesso passo: rifiutato
        with connection.cursor() as cursor:
            # Valore grezzo della colonna: il campo cifrato lo decifrerebbe leggendolo dal modello.
            cursor.execute(f"SELECT key FROM {TotpDevice._meta.db_table} WHERE id = %s", [device.pk])
            stored = cursor.fetchone()[0]
        self.assertNotIn(device.key, stored)
        self.assertTrue(mfa.totp_uri(device).startswith("otpauth://totp/"))
        self.assertIn(f"secret={mfa.totp_secret(device)}", mfa.totp_uri(device))

    def test_wrong_or_malformed_codes(self):
        self.confirm_totp(self.user)
        for code in ("", "12345", "abcdef", "1234567", "²²²²²²", "١٢٣٤٥٦", None, 123456):
            with self.subTest(code=code):
                self.assertFalse(mfa.verify_totp(self.user, code))

    def test_unreadable_secret_never_verifies(self):
        device = self.confirm_totp(self.user)
        with override_settings(SETTINGS_ENCRYPTION_KEY=Fernet.generate_key().decode()):
            with self.assertLogs("fmc_django.common.fields", "WARNING"):
                self.assertFalse(mfa.verify_totp(self.user, current_code(device)))

    def test_restarting_the_setup_replaces_the_secret(self):
        first = mfa.start_totp(self.user)
        second = mfa.start_totp(self.user)
        self.assertEqual(TotpDevice.objects.count(), 1)
        self.assertNotEqual(first.key, second.key)

    def test_a_confirmed_app_is_never_replaced_by_a_new_setup(self):
        device = self.confirm_totp(self.user)
        self.assertIsNone(mfa.start_totp(self.user))
        device.refresh_from_db()
        self.assertTrue(device.confirmed)

    def test_a_code_of_an_earlier_step_after_a_later_one_is_refused(self):
        device = self.confirm_totp(self.user)
        totp = OathTotp(bytes.fromhex(device.key))
        earlier = f"{totp.token():06d}"
        TotpDevice.objects.update(last_t=totp.t() + 1)  # già usato un codice del passo dopo
        self.assertFalse(mfa.verify_totp(self.user, earlier))

    def test_uri_label_escapes_the_slash(self):
        device = mfa.start_totp(self.user)
        self.user.username = "a/b@example.it"
        self.assertIn("a%2Fb", mfa.totp_uri(device).split("?")[0])

    def test_rotation_of_the_encryption_key_covers_the_app_secret(self):
        device = self.confirm_totp(self.user)
        new_key = Fernet.generate_key().decode()
        with override_settings(SETTINGS_ENCRYPTION_KEY=f"{new_key},{KEY}"):
            call_command("rotate_encryption_key", stdout=StringIO())
        with override_settings(SETTINGS_ENCRYPTION_KEY=new_key):
            self.assertEqual(TotpDevice.objects.get().key, device.key)

    def test_backup_codes_are_hashed_and_single_use(self):
        codes = mfa.new_backup_codes(self.user)
        self.assertEqual(len(codes), mfa.BACKUP_CODES)
        self.assertEqual(len(set(codes)), mfa.BACKUP_CODES)
        stored = set(BackupCode.objects.values_list("code_hash", flat=True))
        self.assertFalse(stored & {code.replace("-", "") for code in codes})
        self.assertTrue(mfa.use_backup_code(self.user, codes[0].lower().replace("-", " ")))
        self.assertFalse(mfa.use_backup_code(self.user, codes[0]))
        self.assertEqual(mfa.backup_codes_left(self.user), mfa.BACKUP_CODES - 1)
        other = get_user_model().objects.create_user(username="o@example.it", password="x")
        self.assertFalse(mfa.use_backup_code(other, codes[1]))
        mfa.new_backup_codes(self.user)
        self.assertFalse(mfa.use_backup_code(self.user, codes[1]))  # i vecchi non valgono più
        self.assertFalse(mfa.use_backup_code(self.user, None))

    def test_new_backup_codes_failing_halfway_keep_the_old_ones(self):
        codes = mfa.new_backup_codes(self.user)
        with mock.patch.object(BackupCode.objects, "bulk_create", side_effect=DatabaseError("boom")):
            with self.assertRaises(DatabaseError):
                mfa.new_backup_codes(self.user)
        self.assertTrue(mfa.use_backup_code(self.user, codes[0]))

    def test_remove_all_failing_halfway_removes_nothing(self):
        self.confirm_totp(self.user)
        mfa.new_backup_codes(self.user)
        with mock.patch.object(BackupCode.objects, "filter", side_effect=DatabaseError("boom")):
            with self.assertRaises(DatabaseError):
                mfa.remove_all(self.user)
        self.assertEqual(TotpDevice.objects.count(), 1)

    def test_ticket_single_use_purpose_and_failures(self):
        cache.clear()
        token = mfa.issue_ticket(self.user, mfa.VERIFY)
        self.assertEqual(mfa.read_ticket(token, mfa.VERIFY)["user_id"], self.user.pk)
        self.assertIsNone(mfa.read_ticket(token, mfa.SETUP))
        self.assertIsNone(mfa.read_ticket("other"))
        self.assertTrue(mfa.consume_ticket(token))
        self.assertFalse(mfa.consume_ticket(token))
        token = mfa.issue_ticket(self.user, mfa.VERIFY)
        for _ in range(mfa.TICKET_MAX_FAILURES):
            mfa.count_failure(token, self.user)
        self.assertIsNone(mfa.read_ticket(token))

    def test_failures_do_not_extend_the_ticket(self):
        cache.clear()
        token = mfa.issue_ticket(self.user, mfa.VERIFY)
        with mock.patch("fmc_django.auth.mfa.time.time", return_value=time.time() + mfa.TICKET_SECONDS):
            mfa.count_failure(token, self.user)
        self.assertIsNone(mfa.read_ticket(token))

    def test_challenge_is_kept_and_usable_once(self):
        cache.clear()
        mfa.remember_challenge("login", "abc", b"challenge")
        self.assertEqual(mfa.pop_challenge("login", "abc"), b"challenge")
        self.assertIsNone(mfa.pop_challenge("login", "abc"))
        self.assertIsNone(mfa.pop_challenge("register", "abc"))

    def test_split_setting_and_passkey_config(self):
        self.assertEqual(mfa.split_setting(" totp , ,passkey "), ("totp", "passkey"))
        self.assertEqual(mfa.split_setting(("totp", "")), ("totp",))
        with override_settings(
            MFA_PASSKEY_RP_ID="example.it", MFA_PASSKEY_RP_NAME="", MFA_PASSKEY_ORIGINS="https://a.it, https://b.it"
        ):
            self.assertEqual(
                mfa.passkey_config(),
                {"rp_id": "example.it", "rp_name": "example.it", "origins": ["https://a.it", "https://b.it"]},
            )

    def test_the_last_method_of_a_required_user_stays(self):
        self.confirm_totp(self.user)
        self.assertTrue(mfa.can_remove(self.user, mfa.TOTP))
        with override_settings(MFA_REQUIRED_USERS=True):
            self.assertFalse(mfa.can_remove(self.user, mfa.TOTP))
            WebAuthnCredential.objects.create(user=self.user, credential_id="a", public_key="k")
            self.assertTrue(mfa.can_remove(self.user, mfa.TOTP))
            self.assertTrue(mfa.can_remove(self.user, mfa.PASSKEY))
            TotpDevice.objects.all().delete()
            self.assertFalse(mfa.can_remove(self.user, mfa.PASSKEY))
            WebAuthnCredential.objects.create(user=self.user, credential_id="b", public_key="k")
            self.assertTrue(mfa.can_remove(self.user, mfa.PASSKEY))

    def test_remove_all(self):
        self.confirm_totp(self.user)
        mfa.new_backup_codes(self.user)
        WebAuthnCredential.objects.create(user=self.user, credential_id="a", public_key="k")
        self.assertEqual(mfa.remove_all(self.user), 1 + 1 + mfa.BACKUP_CODES)
        self.assertEqual(mfa.registered_methods(self.user), [])


class MfaChecksTests(TestCase):
    def ids(self):
        return {error.id for error in run_checks() if error.id.startswith("fmc_auth")}

    def test_defaults_pass(self):
        self.assertEqual(self.ids(), set())

    @override_settings(MFA_METHODS_STAFF="totp,sms")
    def test_unknown_method(self):
        self.assertEqual(self.ids(), {"fmc_auth.E001"})

    @override_settings(MFA_TOTP_ACT=True, SETTINGS_ENCRYPTION_KEY="")
    def test_totp_without_encryption_key(self):
        self.assertEqual(self.ids(), {"fmc_auth.E002"})

    @override_settings(
        MFA_REQUIRED_STAFF=True, MFA_METHODS_STAFF="passkey", MFA_TOTP_ACT=True, SETTINGS_ENCRYPTION_KEY=KEY
    )
    def test_required_group_without_a_method_switched_on_warns(self):
        self.assertEqual(self.ids(), {"fmc_auth.W001"})
        with override_settings(
            MFA_PASSKEY_ACT=True, MFA_PASSKEY_RP_ID="example.it", MFA_PASSKEY_ORIGINS="https://example.it"
        ):
            self.assertEqual(self.ids(), set())

    @override_settings(MFA_PASSKEY_ACT=True)
    def test_passkey_without_domain(self):
        self.assertEqual(self.ids(), {"fmc_auth.E003"})
        with override_settings(MFA_PASSKEY_RP_ID="example.it", MFA_PASSKEY_ORIGINS="https://example.it"):
            self.assertEqual(self.ids(), set())
