"""New names of the log fields (L19) and the old ones kept for one version as deprecated properties."""

import warnings

from django.core.exceptions import FieldError
from django.db import connection
from django.test import TestCase

from fmc_django.system.log.models import Log

OLD_NAMES = (("service", "domain", "ACC"), ("subsystem", "object_code", "CL"), ("type", "severity", "I"))
NEW_VALUES = {"domain": "ACC", "object_code": "CL", "severity": "I", "code": "ACCCL01I", "action": "create"}


class FieldNamesTests(TestCase):
    def test_new_fields_keep_the_old_columns(self):
        columns = {name: Log._meta.get_field(name).column for name in ("domain", "object_code", "severity")}
        self.assertEqual(columns, {"domain": "service", "object_code": "subsystem", "severity": "type"})
        with connection.cursor() as cursor:
            physical = {column.name for column in connection.introspection.get_table_description(cursor, "fmc_log_log")}
        self.assertTrue({"service", "subsystem", "type"} <= physical)
        self.assertEqual(physical & {"domain", "object_code", "severity"}, set())

    def test_labels_and_comments(self):
        field = Log._meta.get_field("object_code")
        self.assertEqual(str(field.verbose_name), "object")
        self.assertNotIn("DB", field.db_comment)
        self.assertEqual(
            Log._meta.get_field("code").db_comment, "Full code of the event: domain, object, number and severity."
        )

    def test_indexes_keep_their_names(self):
        self.assertEqual(
            {index.name: index.fields for index in Log._meta.indexes},
            {
                "fmc_log_created_at_idx": ["-created_at"],
                "fmc_log_service_idx": ["domain"],
                "fmc_log_subsystem_idx": ["object_code"],
                "fmc_log_code_idx": ["code"],
                "fmc_log_entity_idx": ["entity"],
            },
        )


class DeprecatedNamesTests(TestCase):
    def assert_warns_here(self, old, new, caught):
        messages = [(str(item.message), item.filename) for item in caught]
        self.assertEqual([filename for _message, filename in messages], [__file__], messages)
        self.assertIn(f"Log.{old}", messages[0][0])
        self.assertIn(f"Log.{new}", messages[0][0])

    def catch(self):
        caught = self.enterContext(warnings.catch_warnings(record=True))
        warnings.simplefilter("always", DeprecationWarning)
        return caught

    def test_read_and_write(self):
        for old, new, value in OLD_NAMES:
            with self.subTest(old=old):
                row = Log(**{new: value})
                with self.assertWarns(DeprecationWarning):
                    self.assertEqual(getattr(row, old), value)
                with self.assertWarns(DeprecationWarning):
                    setattr(row, old, "W")
                self.assertEqual(getattr(row, new), "W")

    def test_constructor_and_create(self):
        for build in (Log, Log.objects.create):
            with self.subTest(build=build), self.assertWarns(DeprecationWarning):
                row = build(service="CRM", subsystem="ML", type="E", code="CRMML04E", action="error")
            self.assertEqual((row.domain, row.object_code, row.severity), ("CRM", "ML", "E"))
        saved = Log.objects.get()
        self.assertEqual((saved.domain, saved.object_code, saved.severity), ("CRM", "ML", "E"))

    def test_get_type_display(self):
        row = Log(severity="W")
        with self.assertWarns(DeprecationWarning):
            self.assertEqual(row.get_type_display(), "Warning")
        self.assertEqual(row.get_severity_display(), "Warning")

    def test_the_warning_points_to_the_caller(self):
        caught = self.catch()
        Log(service="ACC")
        self.assert_warns_here("service", "domain", caught)
        row = Log(**NEW_VALUES)
        caught.clear()
        self.assertEqual(row.type, "I")
        self.assert_warns_here("type", "severity", caught)

    def test_new_names_do_not_warn(self):
        caught = self.catch()
        row = Log.objects.create(**NEW_VALUES)
        row.refresh_from_db()
        self.assertEqual((row.domain, row.object_code, row.get_severity_display()), ("ACC", "CL", "Information"))
        self.assertEqual(caught, [])

    def test_the_old_names_are_not_query_lookups(self):
        # Voluto: le proprietà valgono sull'istanza, i filtri dei siti passano ai nomi nuovi.
        for old, _new, value in OLD_NAMES:
            with self.subTest(old=old), self.assertRaises(FieldError):
                Log.objects.filter(**{old: value})
