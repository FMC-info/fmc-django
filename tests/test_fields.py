"""Encrypted secrets in the database (D38): stored encrypted, key rotation, missing or wrong key."""

from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured
from django.db import connection
from django.test import TestCase, override_settings

from fmc_django.common.fields import encryption_available, rotate
from tests.models import Credential

KEY_A = Fernet.generate_key().decode()
KEY_B = Fernet.generate_key().decode()


def stored(pk):
    """Raw value in the column, without the field's decryption."""
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT secret FROM {Credential._meta.db_table} WHERE id = %s", [pk])
        return cursor.fetchone()[0]


@override_settings(SETTINGS_ENCRYPTION_KEY=KEY_A)
class EncryptedFieldTests(TestCase):
    def test_value_is_encrypted_in_the_column_and_readable_from_the_model(self):
        item = Credential.objects.create(name="smtp", secret="p4ssw0rd")
        self.assertNotIn("p4ssw0rd", stored(item.pk))
        self.assertEqual(Credential.objects.get(pk=item.pk).secret, "p4ssw0rd")

    def test_empty_value_stays_empty(self):
        item = Credential.objects.create(name="none", secret="")
        self.assertEqual(stored(item.pk), "")
        self.assertEqual(Credential.objects.get(pk=item.pk).secret, "")

    def test_old_key_still_reads_and_rotation_moves_to_the_new_one(self):
        item = Credential.objects.create(name="smtp", secret="p4ssw0rd")
        token = stored(item.pk)
        with override_settings(SETTINGS_ENCRYPTION_KEY=f"{KEY_B},{KEY_A}"):
            self.assertEqual(Credential.objects.get(pk=item.pk).secret, "p4ssw0rd")
            rotated = rotate(token)
        # Il token ricifrato si legge con la sola chiave nuova.
        with override_settings(SETTINGS_ENCRYPTION_KEY=KEY_B):
            with connection.cursor() as cursor:
                cursor.execute(f"UPDATE {Credential._meta.db_table} SET secret = %s WHERE id = %s", [rotated, item.pk])
            self.assertEqual(Credential.objects.get(pk=item.pk).secret, "p4ssw0rd")

    def test_wrong_key_reads_empty_without_errors(self):
        item = Credential.objects.create(name="smtp", secret="p4ssw0rd")
        with override_settings(SETTINGS_ENCRYPTION_KEY=KEY_B):
            with self.assertLogs("fmc_django.common.fields", "WARNING") as logs:
                self.assertEqual(Credential.objects.get(pk=item.pk).secret, "")
        # Nel log nessun valore né chiave.
        self.assertNotIn(KEY_A, str(logs.output))
        self.assertNotIn("p4ssw0rd", str(logs.output))


class MissingKeyTests(TestCase):
    @override_settings(SETTINGS_ENCRYPTION_KEY="")
    def test_without_key_a_secret_is_not_saved(self):
        self.assertFalse(encryption_available())
        with self.assertRaises(ImproperlyConfigured):
            Credential.objects.create(name="smtp", secret="p4ssw0rd")

    @override_settings(SETTINGS_ENCRYPTION_KEY="")
    def test_without_key_an_empty_secret_is_fine(self):
        Credential.objects.create(name="none", secret="")

    def test_without_key_a_saved_secret_reads_empty(self):
        with override_settings(SETTINGS_ENCRYPTION_KEY=KEY_A):
            item = Credential.objects.create(name="smtp", secret="p4ssw0rd")
        with override_settings(SETTINGS_ENCRYPTION_KEY=""):
            self.assertEqual(Credential.objects.get(pk=item.pk).secret, "")

    @override_settings(SETTINGS_ENCRYPTION_KEY="not-a-key")
    def test_invalid_key_is_a_clear_configuration_error(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "not a valid Fernet key"):
            encryption_available()
