"""Settings edited by the staff (D38): single row, write-only secrets, log without values, key rotation."""

from io import StringIO

from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from fmc_django.system.log.models import Log
from fmc_django.system.settings.checks import check_encryption_key
from fmc_django.system.settings.models import AppSettings, get_settings

KEY_A = Fernet.generate_key().decode()
KEY_B = Fernet.generate_key().decode()
URL = "/api/manage/system/settings/"


def raw_password():
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT mail_password FROM {AppSettings._meta.db_table} WHERE id = 1")
        return cursor.fetchone()[0]


DOMAINS = {"SYS": "system"}


@override_settings(SETTINGS_ENCRYPTION_KEY=KEY_A, FMC_LOG_DOMAINS=DOMAINS)
class AppSettingsApiTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.staff = users.create_user("staff", password="x-long-password-1", is_staff=True)
        self.client = APIClient()
        self.client.force_authenticate(self.staff)

    def test_the_migration_creates_the_single_row(self):
        self.assertEqual(AppSettings.objects.count(), 1)
        self.assertFalse(get_settings().mail_configured)

    def test_only_staff_reads_and_writes(self):
        user = get_user_model().objects.create_user("client", password="x-long-password-1")
        client = APIClient()
        self.assertEqual(client.get(URL).status_code, 403)
        client.force_authenticate(user)
        self.assertEqual(client.get(URL).status_code, 403)
        self.assertEqual(client.patch(URL, {"mail_host": "x"}, format="json").status_code, 403)

    def test_secret_is_write_only_and_stored_encrypted(self):
        response = self.client.patch(URL, {"mail_password": "s3cret-pass"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("mail_password", response.json())
        self.assertTrue(response.json()["mail_password_set"])
        self.assertNotIn("s3cret-pass", raw_password())
        self.assertEqual(get_settings().mail_password, "s3cret-pass")

    def test_empty_secret_keeps_the_saved_one(self):
        self.client.patch(URL, {"mail_password": "s3cret-pass"}, format="json")
        self.client.patch(URL, {"mail_password": "", "mail_host": "smtp.example.it"}, format="json")
        self.assertEqual(get_settings().mail_password, "s3cret-pass")
        self.assertEqual(get_settings().mail_host, "smtp.example.it")

    def test_log_names_the_secret_field_without_its_value(self):
        self.client.patch(URL, {"mail_password": "s3cret-pass", "mail_host": "smtp.example.it"}, format="json")
        row = Log.objects.filter(entity=AppSettings._meta.label).latest("pk")
        self.assertEqual((row.domain, row.code), ("SYS", "SYSIS02I"))
        self.assertNotIn("s3cret-pass", str(row.detail) + row.summary)
        self.assertIn("mail_password", str(row.detail))

    def test_without_key_a_secret_gives_400(self):
        with override_settings(SETTINGS_ENCRYPTION_KEY=""):
            response = self.client.patch(URL, {"mail_password": "s3cret-pass"}, format="json")
            self.assertEqual(response.status_code, 400)
            self.assertIn("mail_password", response.json())
            # Gli altri campi si salvano anche senza chiave.
            ok = self.client.patch(URL, {"mail_host": "smtp.example.it"}, format="json")
            self.assertEqual(ok.status_code, 200)

    def test_saving_without_the_right_key_keeps_the_stored_secret(self):
        self.client.patch(URL, {"mail_password": "s3cret-pass"}, format="json")
        token = raw_password()
        for key in ("", KEY_B):
            with self.subTest(key=key or "missing"), override_settings(SETTINGS_ENCRYPTION_KEY=key):
                response = self.client.patch(URL, {"mail_host": f"smtp{len(key)}.example.it"}, format="json")
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.json()["mail_password_set"])
                self.assertEqual(raw_password(), token)
        self.assertEqual(get_settings().mail_password, "s3cret-pass")

    def test_people_data_are_redacted_in_the_log(self):
        self.client.patch(URL, {"mail_from_email": "office@example.it", "mail_username": "mario"}, format="json")
        row = Log.objects.filter(entity=AppSettings._meta.label).latest("pk")
        text = str(row.detail) + row.summary
        self.assertNotIn("office@example.it", text)
        self.assertNotIn("mario", text)

    def test_a_change_that_changes_nothing_writes_no_row(self):
        self.client.patch(URL, {"mail_host": "smtp.example.it"}, format="json")
        before = Log.objects.count()
        self.client.patch(URL, {"mail_host": "smtp.example.it"}, format="json")
        self.assertEqual(Log.objects.count(), before)

    def test_ssl_is_refused_when_tls_is_already_saved(self):
        self.client.patch(URL, {"mail_use_tls": True}, format="json")
        self.assertEqual(self.client.patch(URL, {"mail_use_ssl": True}, format="json").status_code, 400)

    def test_port_must_be_a_real_port(self):
        self.assertEqual(self.client.patch(URL, {"mail_port": 70000}, format="json").status_code, 400)

    @override_settings(
        REST_FRAMEWORK={
            **settings.REST_FRAMEWORK,
            "EXCEPTION_HANDLER": "fmc_django.common.exceptions.exception_handler",
        }
    )
    def test_a_refused_change_is_logged_on_the_settings_table(self):
        # L32: the table of the view, not RQ (a view without a table).
        self.client.patch(URL, {"mail_port": 80}, format="json")
        row = Log.objects.get(action="rejected")
        self.assertEqual((row.code, row.entity), ("SYSIS90W", "fmc_settings.AppSettings"))
        self.assertEqual([reason["field"] for reason in row.detail["reasons"]], ["mail_port"])

    def test_port_only_among_the_smtp_ones(self):
        for port in (1, 80, 143, 2526, 65535):
            response = self.client.patch(URL, {"mail_port": port}, format="json")
            self.assertEqual(response.status_code, 400, port)
            self.assertIn("mail_port", response.json())
        for port in (25, 465, 587, 2525):
            self.assertEqual(self.client.patch(URL, {"mail_port": port}, format="json").status_code, 200, port)

    def test_model_refuses_a_port_that_is_not_smtp(self):
        row = get_settings()
        row.mail_port = 8025
        with self.assertRaises(ValidationError) as caught:
            row.full_clean()
        self.assertIn("mail_port", caught.exception.message_dict)
        for port in (25, 465, 587, 2525):
            row.mail_port = port
            row.full_clean()

    def test_recipients_must_be_emails(self):
        bad = self.client.patch(URL, {"notify_recipients": "a@example.it\nnot-an-email"}, format="json")
        self.assertEqual(bad.status_code, 400)
        ok = self.client.patch(URL, {"notify_recipients": "a@example.it\n\nb@example.it"}, format="json")
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(get_settings().recipients, ["a@example.it", "b@example.it"])

    def test_tls_and_ssl_together_are_refused(self):
        response = self.client.patch(URL, {"mail_use_tls": True, "mail_use_ssl": True}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_put_and_delete_are_not_allowed(self):
        self.assertEqual(self.client.put(URL, {}, format="json").status_code, 405)
        self.assertEqual(self.client.delete(URL).status_code, 405)


RETENTION = ("log_retention_days", "log_error_retention_days", "log_system_retention_days")
MINIMUMS = dict(zip(RETENTION, (30, 90, 90), strict=True))


@override_settings(
    FMC_LOG_DOMAINS=DOMAINS,
    FMC_LOG_RETENTION_DAYS=100,
    FMC_LOG_ERROR_RETENTION_DAYS=200,
    FMC_LOG_SYSTEM_RETENTION_DAYS=300,
)
class LogRetentionSettingsTests(TestCase):
    defaults = dict(zip(RETENTION, (100, 200, 300), strict=True))

    def setUp(self):
        users = get_user_model().objects
        self.boss = users.create_user("boss", password="x-long-password-1", is_staff=True, is_superuser=True)
        self.staff = users.create_user("staff", password="x-long-password-1", is_staff=True)
        self.client = APIClient()
        self.client.force_authenticate(self.boss)
        self.staff_client = APIClient()
        self.staff_client.force_authenticate(self.staff)

    def stored(self):
        row = get_settings()
        return [getattr(row, name) for name in RETENTION]

    def test_empty_fields_and_the_durations_of_the_site(self):
        body = self.client.get(URL).json()
        self.assertEqual([body[name] for name in RETENTION], [None, None, None])
        self.assertEqual(body["log_retention_defaults"], self.defaults)
        self.assertEqual(body["log_retention_minimums"], MINIMUMS)

    def test_who_can_edit_the_durations(self):
        self.assertIs(self.client.get(URL).json()["can_edit_log_retention"], True)
        self.assertIs(self.staff_client.get(URL).json()["can_edit_log_retention"], False)

    def test_staff_cannot_change_any_duration(self):
        for stored, sent in ((None, 1000), (500, 1000), (500, None)):
            AppSettings.objects.filter(pk=1).update(**dict.fromkeys(RETENTION, stored))
            for name in RETENTION:
                with self.subTest(name=name, stored=stored, sent=sent):
                    body = {name: sent, "mail_host": "smtp.example.it"}
                    response = self.staff_client.patch(URL, body, format="json")
                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(self.stored(), [stored] * 3)
                    self.assertEqual(get_settings().mail_host, "")

    def test_staff_saves_the_rest_sending_the_durations_back(self):
        for stored in (None, 500):
            with self.subTest(stored=stored):
                AppSettings.objects.filter(pk=1).update(**dict.fromkeys(RETENTION, stored))
                body = {**dict.fromkeys(RETENTION, stored), "mail_host": f"smtp{stored}.example.it"}
                self.assertEqual(self.staff_client.patch(URL, body, format="json").status_code, 200)
                self.assertEqual(get_settings().mail_host, f"smtp{stored}.example.it")
                self.assertEqual(self.stored(), [stored] * 3)

    def test_superuser_writes_and_empties_the_durations(self):
        values = dict(zip(RETENTION, (45, 100, 120), strict=True))
        response = self.client.patch(URL, values, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual({name: response.json()[name] for name in RETENTION}, values)
        # The defaults stay those of the site, whatever is stored.
        self.assertEqual(response.json()["log_retention_defaults"], self.defaults)
        self.assertEqual(self.stored(), [45, 100, 120])
        row = Log.objects.filter(entity=AppSettings._meta.label).latest("pk")
        self.assertEqual(row.code, "SYSIS02I")
        self.assertLessEqual(set(RETENTION), {change["field"] for change in row.detail["changes"]})
        self.assertEqual(self.client.patch(URL, dict.fromkeys(RETENTION), format="json").status_code, 200)
        self.assertEqual(self.stored(), [None, None, None])

    def test_only_between_the_minimum_and_a_hundred_years(self):
        for name, minimum in MINIMUMS.items():
            for value in (minimum - 1, 0, -1, 36501, "a year", 90.5):
                with self.subTest(name=name, value=value):
                    response = self.client.patch(URL, {name: value}, format="json")
                    self.assertEqual(response.status_code, 400)
                    self.assertIn(name, response.json())
            for value in (minimum, 36500):
                self.assertEqual(self.client.patch(URL, {name: value}, format="json").status_code, 200)

    def test_the_model_refuses_the_same_values(self):
        row = get_settings()
        for values in ((29, 89, 89), (36501, 36501, 36501)):
            for name, value in zip(RETENTION, values, strict=True):
                setattr(row, name, value)
            with self.assertRaises(ValidationError) as caught:
                row.full_clean()
            self.assertEqual(set(caught.exception.message_dict), set(RETENTION))
        for values in ((None, None, None), (30, 90, 90), (36500, 36500, 36500)):
            for name, value in zip(RETENTION, values, strict=True):
                setattr(row, name, value)
            row.full_clean()

    def test_what_the_interface_only_reads(self):
        body = {
            "log_retention_defaults": dict.fromkeys(RETENTION, 1),
            "log_retention_minimums": dict.fromkeys(RETENTION, 1),
            "can_edit_log_retention": True,
        }
        response = self.staff_client.patch(URL, body, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["log_retention_defaults"], self.defaults)
        self.assertEqual(response.json()["log_retention_minimums"], MINIMUMS)
        self.assertIs(response.json()["can_edit_log_retention"], False)
        self.assertEqual(self.stored(), [None, None, None])

    @override_settings(FMC_LOG_SYSTEM_RETENTION_DAYS=0)
    def test_system_rows_kept_forever_by_the_site_are_a_null_default(self):
        self.assertIsNone(self.client.get(URL).json()["log_retention_defaults"]["log_system_retention_days"])

    def test_only_staff_reads_and_writes_the_durations(self):
        user = get_user_model().objects.create_user("client", password="x-long-password-1")
        for who in (None, user):
            with self.subTest(user=who):
                client = APIClient()
                client.force_authenticate(who)
                self.assertEqual(client.get(URL).status_code, 403)
                self.assertEqual(client.patch(URL, {"log_retention_days": 1}, format="json").status_code, 403)
        self.assertEqual(self.stored(), [None, None, None])


class EncryptionKeyCheckTests(TestCase):
    def test_a_malformed_key_stops_the_start(self):
        with override_settings(SETTINGS_ENCRYPTION_KEY="not-a-key"):
            self.assertEqual([e.id for e in check_encryption_key()], ["fmc_settings.E001"])
        for key in ("", KEY_A, f"{KEY_A},{KEY_B}"):
            with override_settings(SETTINGS_ENCRYPTION_KEY=key):
                self.assertEqual(check_encryption_key(), [])


@override_settings(FMC_LOG_DOMAINS=DOMAINS)
class RotateKeyCommandTests(TestCase):
    def test_summary_row_with_counts_only(self):
        with override_settings(SETTINGS_ENCRYPTION_KEY=KEY_A):
            settings_row = get_settings()
            settings_row.mail_password = "s3cret-pass"
            settings_row.save()
        with override_settings(SETTINGS_ENCRYPTION_KEY=f"{KEY_B},{KEY_A}", FMC_SETTINGS_ROTATE_CODE="SYSIS11I"):
            call_command("rotate_encryption_key", stdout=StringIO())
        row = Log.objects.get(code="SYSIS11I")
        self.assertEqual(row.detail.get("data"), {"rotated": 1, "unreadable": 0})
        self.assertNotIn("s3cret-pass", str(row.detail))

    def test_a_wrong_code_in_the_settings_rewrites_nothing(self):
        with override_settings(SETTINGS_ENCRYPTION_KEY=KEY_A):
            settings_row = get_settings()
            settings_row.mail_password = "s3cret-pass"
            settings_row.save()
        token, rows = raw_password(), Log.objects.count()
        for value in ("SYSDB11I", "SYSIS02I", "nonsense"):
            with self.subTest(value=value):
                with override_settings(SETTINGS_ENCRYPTION_KEY=f"{KEY_B},{KEY_A}", FMC_SETTINGS_ROTATE_CODE=value):
                    with self.assertRaisesMessage(CommandError, "FMC_SETTINGS_ROTATE_CODE"):
                        call_command("rotate_encryption_key", stdout=StringIO())
                self.assertEqual((raw_password(), Log.objects.count()), (token, rows))

    def test_rotation_moves_the_secrets_to_the_new_key(self):
        with override_settings(SETTINGS_ENCRYPTION_KEY=KEY_A):
            settings_row = get_settings()
            settings_row.mail_password = "s3cret-pass"
            settings_row.save()
        out = StringIO()
        with override_settings(SETTINGS_ENCRYPTION_KEY=f"{KEY_B},{KEY_A}"):
            call_command("rotate_encryption_key", stdout=out)
        self.assertIn("Rotated: 1.", out.getvalue())
        with override_settings(SETTINGS_ENCRYPTION_KEY=KEY_B):
            self.assertEqual(get_settings().mail_password, "s3cret-pass")

    def test_unreadable_secret_is_counted_and_left_alone(self):
        with override_settings(SETTINGS_ENCRYPTION_KEY=KEY_A):
            settings_row = get_settings()
            settings_row.mail_password = "s3cret-pass"
            settings_row.save()
        before = raw_password()
        out = StringIO()
        with override_settings(SETTINGS_ENCRYPTION_KEY=KEY_B):
            call_command("rotate_encryption_key", stdout=out)
        self.assertIn("Unreadable (to be entered again): 1.", out.getvalue())
        self.assertEqual(raw_password(), before)
