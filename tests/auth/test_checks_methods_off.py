"""W002: a method switched off while users have it configured (they enter with the password only)."""

from unittest import mock

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.checks import run_checks
from django.test import TestCase, override_settings

from fmc_django.auth.models import TotpDevice, WebAuthnCredential

KEY = Fernet.generate_key().decode()


@override_settings(SETTINGS_ENCRYPTION_KEY=KEY)
class MethodSwitchedOffTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.first = users.create_user(username="a", password="x-long-password-1")
        self.second = users.create_user(username="b", password="x-long-password-1")

    def warnings(self):
        # Il controllo ha il tag database: gira solo se si passano i database.
        return [m for m in run_checks(databases=["default"]) if m.id == "fmc_auth.W002"]

    def test_totp_off_with_confirmed_devices_warns_with_the_count(self):
        TotpDevice.objects.create(user=self.first, key="k", confirmed=True)
        TotpDevice.objects.create(user=self.second, key="k", confirmed=True)
        found = self.warnings()
        self.assertEqual(len(found), 1)
        self.assertIn("2 user", found[0].msg)
        self.assertIn("MFA_TOTP_ACT", found[0].msg)

    def test_unconfirmed_totp_does_not_count(self):
        TotpDevice.objects.create(user=self.first, key="k", confirmed=False)
        self.assertEqual(self.warnings(), [])

    def test_passkey_off_with_credentials_counts_users_not_credentials(self):
        WebAuthnCredential.objects.create(user=self.first, credential_id="a", public_key="k")
        WebAuthnCredential.objects.create(user=self.first, credential_id="b", public_key="k")
        found = self.warnings()
        self.assertEqual(len(found), 1)
        self.assertIn("1 user", found[0].msg)
        self.assertIn("MFA_PASSKEY_ACT", found[0].msg)

    def test_no_users_no_warning(self):
        self.assertEqual(self.warnings(), [])

    def test_not_run_without_the_database_tag(self):
        TotpDevice.objects.create(user=self.first, key="k", confirmed=True)
        self.assertEqual([m for m in run_checks() if m.id == "fmc_auth.W002"], [])

    @override_settings(MFA_TOTP_ACT=True)
    def test_method_on_no_warning(self):
        TotpDevice.objects.create(user=self.first, key="k", confirmed=True)
        self.assertEqual(self.warnings(), [])

    def test_missing_tables_are_skipped_not_queried(self):
        # migrate lancia i check prima di creare le tabelle: nessuna eccezione.
        # La riga esiste davvero: senza il salto il controllo la conterebbe e avviserebbe.
        TotpDevice.objects.create(user=self.first, key="k", confirmed=True)
        with mock.patch("django.db.backends.base.introspection.BaseDatabaseIntrospection.table_names", return_value=[]):
            self.assertEqual(self.warnings(), [])


class UserFailureLimitSettingsTests(TestCase):
    def ids(self):
        return {m.id for m in run_checks() if m.id.startswith("fmc_auth")}

    def test_defaults_pass(self):
        self.assertNotIn("fmc_auth.E004", self.ids())

    @override_settings(MFA_USER_MAX_FAILURES=0)
    def test_zero_max_failures_is_an_error(self):
        self.assertIn("fmc_auth.E004", self.ids())

    @override_settings(MFA_USER_FAILURE_SECONDS=0)
    def test_zero_window_is_an_error(self):
        self.assertIn("fmc_auth.E004", self.ids())
