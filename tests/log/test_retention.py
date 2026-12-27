"""Log retention (L21): the durations of the Settings first, the Django settings when a field is empty."""

from datetime import timedelta
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.db import OperationalError, connection
from django.test import TestCase, modify_settings, override_settings
from django.utils import timezone

from fmc_django.system.log.models import Log
from fmc_django.system.log.retention import log_retention_days
from fmc_django.system.settings.models import AppSettings

SITE = {"log_retention_days": 100, "log_error_retention_days": 200, "log_system_retention_days": 300}
STORED = {"log_retention_days": 50, "log_error_retention_days": 400, "log_system_retention_days": 600}
# Ages in days of the rows of each group: around the site durations and around the stored ones.
AGES = {("TST", "I"): (40, 60, 90, 110), ("TST", "W"): (190, 210, 390, 410), ("SYS", "I"): (290, 310, 590, 610)}


def store(**values):
    # update() writes no log row, so only the rows made by the tests are counted.
    AppSettings.objects.filter(pk=1).update(**values)


@override_settings(
    FMC_LOG_DOMAINS={"SYS": "system"},
    FMC_LOG_RETENTION_DAYS=100,
    FMC_LOG_ERROR_RETENTION_DAYS=200,
    FMC_LOG_SYSTEM_RETENTION_DAYS=300,
)
class RetentionTests(TestCase):
    def setUp(self):
        self.rows = {}
        for (domain, severity), ages in AGES.items():
            for age in ages:
                log = Log.objects.create(
                    domain=domain,
                    object_code="DC",
                    code=f"{domain}DC04{severity}",
                    severity=severity,
                    action="create",
                    summary="x",
                )
                Log.objects.filter(pk=log.pk).update(created_at=timezone.now() - timedelta(days=age))
                self.rows[log.pk] = (domain, severity, age)

    def cleanup(self, *args):
        out = StringIO()
        call_command("cleanup_old_logs", *args, stdout=out)
        return out.getvalue()

    def kept(self):
        """Ages of the rows still there, per group."""
        left = [self.rows[pk] for pk in Log.objects.filter(pk__in=self.rows).values_list("pk", flat=True)]
        return {group: tuple(sorted(age for *found, age in left if tuple(found) == group)) for group in AGES}

    def assert_site_durations(self):
        self.assertEqual(log_retention_days(), SITE)
        self.cleanup()
        self.assertEqual(self.kept(), {("TST", "I"): (40, 60, 90), ("TST", "W"): (190,), ("SYS", "I"): (290,)})

    def test_the_stored_durations_win(self):
        store(**STORED)
        self.assertEqual(log_retention_days(), STORED)
        self.cleanup()
        self.assertEqual(
            self.kept(), {("TST", "I"): (40,), ("TST", "W"): (190, 210, 390), ("SYS", "I"): (290, 310, 590)}
        )

    def test_dry_run_counts_with_the_stored_durations(self):
        store(**STORED)
        self.assertIn("info=3, warnings_and_errors=1, system=1", self.cleanup("--dry-run"))
        self.assertEqual(Log.objects.filter(pk__in=self.rows).count(), len(self.rows))

    def test_empty_fields_use_the_site_durations(self):
        self.assert_site_durations()

    def test_each_field_falls_back_on_its_own(self):
        store(log_error_retention_days=400)
        self.assertEqual(log_retention_days(), {**SITE, "log_error_retention_days": 400})
        self.cleanup()
        self.assertEqual(self.kept(), {("TST", "I"): (40, 60, 90), ("TST", "W"): (190, 210, 390), ("SYS", "I"): (290,)})

    def test_without_the_row(self):
        AppSettings.objects.all().delete()
        self.assert_site_durations()

    def test_without_the_table(self):
        with connection.cursor() as cursor:
            cursor.execute(f"DROP TABLE {AppSettings._meta.db_table}")
        self.assert_site_durations()

    def test_before_the_migration_of_the_columns(self):
        store(**STORED)
        with connection.cursor() as cursor:
            cursor.execute(
                f"ALTER TABLE {AppSettings._meta.db_table} RENAME COLUMN log_retention_days TO not_yet_there"
            )
        self.assert_site_durations()

    @modify_settings(INSTALLED_APPS={"remove": "fmc_django.system.settings"})
    def test_without_the_settings_app(self):
        self.assert_site_durations()

    def test_a_stored_value_under_the_minimum_is_an_empty_field(self):
        # Only a write that skips the validators can leave one: it must not shorten the audit.
        for values in ((0, 0, 0), (29, 89, 89)):
            with self.subTest(values=values):
                store(**dict(zip(STORED, values, strict=True)))
                self.assertEqual(log_retention_days(), SITE)
        self.assert_site_durations()

    def test_the_minimums_are_used(self):
        minimums = dict(zip(STORED, (30, 90, 90), strict=True))
        store(**minimums)
        self.assertEqual(log_retention_days(), minimums)

    @override_settings(FMC_LOG_CLEANUP_CODE="SYSLG10I")
    def test_the_summary_row_says_the_durations_used(self):
        store(**STORED)
        self.cleanup()
        self.assertEqual(Log.objects.get(code="SYSLG10I").detail["data"]["days"], STORED)

    @override_settings(FMC_LOG_CLEANUP_CODE="SYSLG10I", FMC_LOG_SYSTEM_RETENTION_DAYS=0)
    def test_the_summary_row_says_that_system_rows_are_kept_forever(self):
        self.cleanup()
        self.assertEqual(
            Log.objects.get(code="SYSLG10I").detail["data"]["days"], {**SITE, "log_system_retention_days": None}
        )

    def test_a_database_error_deletes_nothing(self):
        store(**STORED)
        with mock.patch.object(AppSettings.objects, "filter", side_effect=OperationalError("gone")):
            with self.assertRaises(OperationalError):
                self.cleanup()
        self.assertEqual(Log.objects.filter(pk__in=self.rows).count(), len(self.rows))

    def test_the_site_can_keep_the_system_rows_forever(self):
        for value in (0, None, -1):
            with self.subTest(value=value), override_settings(FMC_LOG_SYSTEM_RETENTION_DAYS=value):
                self.assertIsNone(log_retention_days()["log_system_retention_days"])
                self.cleanup()
                self.assertEqual(self.kept()[("SYS", "I")], AGES[("SYS", "I")])

    @override_settings(FMC_LOG_SYSTEM_RETENTION_DAYS=0)
    def test_a_stored_duration_wins_over_forever(self):
        store(log_system_retention_days=600)
        self.cleanup()
        self.assertEqual(self.kept()[("SYS", "I")], (290, 310, 590))
