"""Names of foreign keys and labels of the details, composed when the log is read (L09, L10, L29, L31)."""

from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.core.management import call_command
from django.db import connection, models
from django.test import override_settings
from django.test.utils import CaptureQueriesContext, isolate_apps
from django.utils import timezone, translation
from django.utils.translation import gettext_lazy as _
from rest_framework.pagination import PageNumberPagination

from fmc_django.system.log import LogCode, bulk_operation, log_event, names
from fmc_django.system.log.models import Log
from fmc_django.system.log.redaction import REDACTED
from tests.auth.modes import EMAIL_LOGIN
from tests.auth.test_temporary_password import make_user
from tests.log.test_messages import make_row, track
from tests.log.test_names import NamesTestCase
from tests.models import Document, Entry, Folder, Parcel, SmallRef, UuidRef

OWN_CODE = LogCode("TST", "DC", 4, "I")
BULK_CODE = LogCode("TST", "DC", 5, "I")


class ForeignKeyNameTests(NamesTestCase):
    def setUp(self):
        super().setUp()
        track(self, Parcel)

    def linked(self, log, language="en"):
        """{field: (old, new, old_display, new_display)} of the changes of a row."""
        changes = self.row(log, language)["detail"]["changes"]
        keys = ("old", "new", "old_display", "new_display")
        return {change["field"]: tuple(change.get(key) for key in keys) for change in changes}

    def test_the_changes_of_a_foreign_key_have_the_names(self):
        small = SmallRef.objects.create(name="Zebra small")
        other = SmallRef.objects.create(name="Zebra other")
        parcel = Parcel.objects.create(label="p", small_ref=small)
        parcel.small_ref = other
        parcel.label = "q"
        parcel.save()
        log = self.last()

        self.assertEqual(self.linked(log)["small_ref"], (small.pk, other.pk, "Zebra small", "Zebra other"))
        changes = {change["field"]: change for change in self.row(log)["detail"]["changes"]}
        self.assertEqual(set(changes["label"]), {"field", "label", "old", "new"})
        # L10: the names are read now, never written in the row.
        self.assertNotIn("Zebra", self.saved())
        SmallRef.objects.filter(pk=other.pk).update(name="Renamed")
        self.assertEqual(self.linked(log)["small_ref"][3], "Renamed")

    def test_an_empty_side_has_no_name(self):
        small = SmallRef.objects.create(name="S")
        parcel = Parcel.objects.create(label="p")
        parcel.small_ref = small
        parcel.save()
        self.assertEqual(self.linked(self.last())["small_ref"], (None, small.pk, None, "S"))

    def test_a_record_that_no_longer_exists_is_its_id(self):
        small = SmallRef.objects.create(name="Gone")
        key = uuid_key = UuidRef.objects.create(name="Kept").pk
        parcel = Parcel.objects.create(label="p")
        parcel.small_ref, parcel.uuid_ref_id = small, uuid_key
        parcel.save()
        log, small_pk = self.last(), small.pk
        small.delete()

        linked = self.linked(log)
        self.assertEqual(linked["small_ref"], (None, small_pk, None, f"#{small_pk}"))
        self.assertEqual(linked["uuid_ref"], (None, str(key), None, "Kept"))

    def test_the_copy_of_a_deleted_record_has_the_names(self):
        small = SmallRef.objects.create(name="Zebra small")
        folder = Folder.objects.create(name="Zebra folder")
        parcel = Parcel.objects.create(label="p", small_ref=small, folder=folder)
        parcel.delete()
        log = self.last()
        folder_pk = folder.pk
        folder.delete()

        detail = self.row(Log.objects.get(pk=log.pk))["detail"]

        self.assertEqual(detail["data_display"], {"small_ref": "Zebra small", "folder": f"#{folder_pk}"})
        self.assertEqual((detail["data"]["small_ref"], detail["data"]["folder"]), (small.pk, folder_pk))
        self.assertNotIn("Zebra", repr(Log.objects.filter(pk=log.pk).values()))

    def test_only_a_copy_of_a_record_has_data_display(self):
        folder = Folder.objects.create(name="F")
        for action, expected in (("create", {"folder": "F"}), ("delete", {"folder": "F"}), ("bulk", {})):
            with self.subTest(action=action):
                log = make_row(action=action, detail={"data": {"folder": folder.pk, "title": "x"}})
                self.assertEqual(self.row(log)["detail"]["data_display"], expected)

    def test_a_field_with_personal_data_has_no_name(self):
        folder = Folder.objects.create(name="Secret name")
        document = Document.objects.create(title="d", folder=folder)
        document.folder = None
        document.save()
        changed = self.last()
        for listed in ("folder", "folder_id"):
            # The field became personal after the row: the saved ids are there, no name is read.
            with self.subTest(listed=listed), patch.object(Document, "gdpr_sensitive_fields", [listed], create=True):
                change = self.row(changed)["detail"]["changes"][0]
                self.assertEqual(set(change), {"field", "label", "old", "new"})

    def test_a_redacted_value_has_no_name(self):
        with patch.object(Document, "gdpr_sensitive_fields", ["folder"], create=True):
            folder = Folder.objects.create(name="Secret name")
            document = Document.objects.create(title="d", folder=folder)
            document.folder = None
            document.save()
            changed = self.last()
            document.delete()
            deleted = self.last()

        change = self.row(changed)["detail"]["changes"][0]
        self.assertEqual(change, {"field": "folder", "label": "folder", "old": REDACTED, "new": REDACTED})
        detail = self.row(deleted)["detail"]
        self.assertEqual((detail["data"]["folder"], detail["data_display"]), (REDACTED, {}))

    def test_a_related_record_with_personal_data_is_named_when_read(self):
        # L31: as record_name(), the name of a living record is read from it and never saved.
        with patch.object(SmallRef, "gdpr_sensitive_fields", ["name"], create=True):
            small = SmallRef.objects.create(name="Mario Rossi")
            parcel = Parcel.objects.create(label="p")
            parcel.small_ref = small
            parcel.save()
            self.assertEqual(self.linked(self.last())["small_ref"][3], "Mario Rossi")
        self.assertNotIn("Mario", self.saved())

    def test_a_foreign_key_to_the_user_shows_its_login_field(self):
        # The display is str() of the user: with the email login it is the email (the API is for staff only).
        user = make_user("mario", email="mario@example.it")
        entity = "fmc_auth.PasswordChangeRequired"
        changed = make_row(entity=entity, detail={"changes": [{"field": "user", "old": None, "new": user.pk}]})
        created = make_row(entity=entity, action="create", detail={"data": {"user": user.pk}})

        shown = "mario@example.it" if EMAIL_LOGIN else "mario"
        self.assertEqual(self.row(changed)["detail"]["changes"][0]["new_display"], shown)
        self.assertEqual(self.row(created)["detail"]["data_display"], {"user": shown})

    def test_values_that_are_not_keys_have_no_name(self):
        changes = [{"field": "folder", "label": "Folder", "old": "Archive", "new": value} for value in ([1], True)]
        changes.append({"field": "folder_id", "label": "Folder", "old": "9" * 30, "new": {"a": 1}})
        log = make_row(detail={"changes": changes})
        rows = self.row(log)["detail"]["changes"]
        self.assertEqual([(row["old_display"], row["new_display"]) for row in rows], [(None, None)] * 3)

    def test_a_str_that_reads_the_database_gives_the_id(self):
        folder = Folder.objects.create(name="F")
        parent = Parcel.objects.create(label="parent", folder=folder)
        child = Parcel.objects.create(label="child")
        child.parent = parent
        child.save()
        log = self.last()
        self.patched(Parcel, "__str__", lambda self: self.folder.name)
        with self.assertLogs("fmc_django.system.log.names", "WARNING"):
            self.assertEqual(self.linked(log)["parent"][3], f"#{parent.pk}")
        self.patched(Parcel, "log_name_related", ("folder",))
        self.assertEqual(self.linked(log)["parent"][3], "F")

    def rows_with_keys(self, count):
        folder = Folder.objects.create(name=f"folder {count}")
        small = SmallRef.objects.create(name=f"small {count}")
        uuid_ref = UuidRef.objects.create(name=f"uuid {count}")
        parent = Parcel.objects.create(label=f"parent {count}")
        parcels = []
        for number in range(count):
            parcel = Parcel.objects.create(label=str(number))
            parcel.folder, parcel.small_ref, parcel.uuid_ref, parcel.parent = folder, small, uuid_ref, parent
            parcel.save()
            parcels.append(parcel)
        # A page of `count` rows: the updates of all the parcels but the first, then its deletion.
        first = str(parcels[0].pk)
        parcels[0].delete()
        Log.objects.filter(action="create").delete()
        Log.objects.filter(action="update", object_id=first).delete()

    def test_one_query_per_model_whatever_the_rows(self):
        with patch.object(PageNumberPagination, "page_size", 100):
            self.rows_with_keys(5)
            with CaptureQueriesContext(connection) as few:
                self.assertEqual(len(self.rows()), 5)
            Log.objects.all().delete()
            self.rows_with_keys(50)
            with self.assertNumQueries(len(few)), CaptureQueriesContext(connection) as many:
                rows = self.rows()
        self.assertEqual(len(rows), 50)
        self.assertEqual(rows[0]["detail"]["data_display"]["folder"], "folder 50")
        self.assertEqual(rows[1]["detail"]["changes"][0]["new_display"], "folder 50")
        # The rows are parcels and link to parcels too: still one query for that table.
        for table in ("tests_parcel", "tests_folder", "tests_smallref", "tests_uuidref"):
            with self.subTest(table=table):
                self.assertEqual(sum(f'FROM "{table}"' in query["sql"] for query in many.captured_queries), 1)

    @isolate_apps("tests")
    def test_a_foreign_key_to_another_column_and_a_secret_name(self):
        class Holder(models.Model):
            entry = models.ForeignKey(Entry, to_field="title", on_delete=models.CASCADE, related_name="+")
            token = models.ForeignKey(Folder, on_delete=models.CASCADE, related_name="+")

            def __str__(self):
                return "holder"

        self.assertIsNone(names.reference(Holder, "token"))
        self.assertIsNone(names.reference(Holder, "nothing"))
        Entry.objects.create(title="Invoice")
        row = make_row(entity="tests.Holder", object_id="", detail={"changes": [{"field": "entry", "new": "Invoice"}]})
        with patch.object(names, "model_of", lambda entity: Holder):
            found = names.page_names([row])[1]
        field = names.reference(Holder, "entry")
        self.assertEqual(found, {(Entry, "title", "Invoice"): "Invoice"})
        self.assertEqual(names.display_name(field, "Invoice", found), "Invoice")
        self.assertEqual(names.display_name(field, "Missing", found), "#Missing")


class DataLabelTests(NamesTestCase):
    def test_the_labels_are_saved_in_english_and_translated_when_read(self):
        data = {"status": "x", "documents": [{"type": "A", "id": 1}], "extra": 2}
        with translation.override("it"):
            log_event(
                OWN_CODE,
                "bulk",
                data=data,
                data_labels={
                    "status": _("Warning"),
                    "documents": _("Error"),
                    "documents.type": _("Severe"),
                    "absent": _("Fatal"),
                },
            )
        log = self.last()

        self.assertEqual(
            log.detail["data_labels"], {"status": "Warning", "documents": "Error", "documents.type": "Severe"}
        )
        self.assertEqual(
            self.row(log, "it")["detail"]["data_labels"],
            {"status": "Avviso", "documents": "Errore", "documents.type": "Grave", "extra": "extra"},
        )
        self.assertEqual(self.row(log)["detail"]["data_labels"]["status"], "Warning")

    def test_a_given_label_wins_over_the_one_of_the_field(self):
        log_event(OWN_CODE, "bulk", entity="tests.Document", data={"status": 1}, data_labels={"status": _("Warning")})
        self.assertEqual(self.row(self.last(), "it")["detail"]["data_labels"], {"status": "Avviso"})

    def test_without_labels_the_row_is_as_before(self):
        for data_labels in (None, {}, {"absent": "Absent"}):
            with self.subTest(data_labels=data_labels):
                log_event(OWN_CODE, "bulk", data={"sent": 1}, data_labels=data_labels)
                self.assertNotIn("data_labels", self.last().detail)
                self.assertEqual(self.row(self.last())["detail"]["data_labels"], {"sent": "sent"})

    def test_labels_that_are_not_a_dict(self):
        with self.assertRaises(TypeError):
            log_event(OWN_CODE, "bulk", data={"sent": 1}, data_labels=["sent"])
        self.assertFalse(Log.objects.exists())

    def test_the_counts_of_a_bulk_operation_have_a_label(self):
        with bulk_operation(BULK_CODE):
            pass
        row = self.row(self.last(), "it")["detail"]
        self.assertEqual(
            row["data_labels"],
            {"created": "Record creati", "updated": "Record modificati", "deleted": "Record eliminati"},
        )
        self.assertEqual(self.row(self.last())["detail"]["data_labels"]["created"], "Created records")

    def test_the_words_of_the_operation_win(self):
        with bulk_operation(BULK_CODE, data_labels={"created": _("Warning")}):
            pass
        labels = self.row(self.last(), "it")["detail"]["data_labels"]
        self.assertEqual((labels["created"], labels["updated"]), ("Avviso", "Record modificati"))

    def test_the_counts_are_labelled_in_the_rows_already_written(self):
        log = make_row(action="bulk", entity="tests.Document", detail={"data": {"created": 1, "title": 2}})
        self.assertEqual(self.row(log, "it")["detail"]["data_labels"], {"created": "Record creati", "title": "Title"})
        other = make_row(action="update", detail={"data": {"created": 1}})
        self.assertEqual(self.row(other, "it")["detail"]["data_labels"], {"created": "created"})

    def assert_all_labelled(self, log):
        detail = self.row(log, "it")["detail"]
        nested = [
            f"{key}.{inner}" for key, value in detail["data"].items() if isinstance(value, dict) for inner in value
        ]
        for key in [*detail["data"], *nested]:
            with self.subTest(key=key):
                self.assertNotIn(detail["data_labels"].get(key), (None, key))
        return detail["data_labels"]

    @override_settings(FMC_LOG_CLEANUP_CODE="SYSLG10I")
    def test_the_rows_of_the_cleanup_are_labelled(self):
        make_row(created_at=timezone.now() - timedelta(days=4000), domain="SYS")
        call_command("cleanup_old_logs", stdout=StringIO())
        labels = self.assert_all_labelled(self.last(code="SYSLG10I"))
        self.assertEqual(labels["days"], "Giorni di conservazione")
        self.assertEqual(labels["days.log_retention_days"], "Righe di informazione")

    @override_settings(FMC_SETTINGS_ROTATE_CODE="SYSIS10I", SETTINGS_ENCRYPTION_KEY=Fernet.generate_key().decode())
    def test_the_rows_of_the_key_rotation_are_labelled(self):
        call_command("rotate_encryption_key", stdout=StringIO())
        labels = self.assert_all_labelled(self.last(code="SYSIS10I"))
        self.assertEqual(labels, {"rotated": "Segreti ricifrati", "unreadable": "Segreti illeggibili"})
