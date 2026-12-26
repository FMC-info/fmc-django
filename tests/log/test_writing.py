"""Writing of the log without the model: the rows that log_event() sends (L01, L07-L10, L14, L18)."""

import datetime
import json
import uuid
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.test import TestCase, override_settings
from django.utils import timezone

from fmc_django.system.log import (
    LogCode,
    audit_event,
    diff_instances,
    log_context,
    log_created,
    log_deleted,
    log_event,
    log_m2m,
    log_updated,
    record_snapshot,
)
from fmc_django.system.log.receivers import save_row
from fmc_django.system.log.redaction import REDACTED
from fmc_django.system.log.writing import SUMMARY_MAX_LENGTH, build_summary
from fmc_django.system.settings.models import AppSettings
from tests.models import Document, Folder, Parcel, Person

SENT = LogCode("TST", "ML", 4, "I")


@override_settings(FMC_LOG_DOMAINS={"TST": "tests"})
class WritingTestCase(TestCase):
    def setUp(self):
        # A process that no command started: `python -m django test` would otherwise be the author of the rows.
        process = patch("sys.argv", ["runtests.py"])
        process.start()
        self.addCleanup(process.stop)
        self.rows = []
        # Solo le righe inviate, senza salvarle: questi test non riguardano il modello.
        audit_event.disconnect(dispatch_uid="fmc_log.save_row")
        self.addCleanup(audit_event.connect, save_row, dispatch_uid="fmc_log.save_row")

        def receiver(sender, row, **kwargs):
            self.rows.append(row)

        audit_event.connect(receiver, weak=False, dispatch_uid="tests-receiver")
        self.addCleanup(audit_event.disconnect, dispatch_uid="tests-receiver")

    @property
    def row(self):
        self.assertEqual(len(self.rows), 1)
        return self.rows[0]


class LogEventTests(WritingTestCase):
    def test_row_of_an_own_operation(self):
        log_event(SENT, "create", info="summary sent")
        self.assertEqual(
            self.row,
            {
                "domain": "TST",
                "object_code": "ML",
                "code": "TSTML04I",
                "severity": "I",
                "entity": "",
                "object_id": "",
                "action": "create",
                "summary": "CREATE | 'summary sent'",
                "detail": {
                    "action": "create",
                    "info": "summary sent",
                    "changes": None,
                    "data": None,
                    "author_kind": "system",
                },
                "created_by": None,
                "created_by_name": "system",
            },
        )

    def test_record_gives_table_id_and_name(self):
        document = Document.objects.create(title="Offer 2026")
        with log_context(path="/api/manage/documents/"):
            log_event(SENT, "create", instance=document)
        self.assertEqual(self.row["entity"], "tests.Document")
        self.assertEqual(self.row["object_id"], str(document.pk))
        self.assertEqual(self.row["summary"], "CREATE | 'Offer 2026' | Document | /api/manage/documents/")
        self.assertEqual(self.row["detail"]["info"], "Offer 2026")

    def test_record_with_personal_data_is_named_by_id(self):
        person = Person.objects.create(name="Mario Rossi", email="mario@example.com")
        log_event(SENT, "create", instance=person)
        self.assertEqual(self.row["summary"], f"CREATE | 'Person #{person.pk}' | Person")
        self.assertNotIn("Mario", str(self.row))

    def test_str_with_personal_data_of_another_record_is_named_by_id(self):
        # Folder non ha campi personali, ma il suo str() può mostrare il nome di un cliente (L10).
        folder = Folder.objects.create(name="Mario Rossi S.n.c.")
        with patch.object(Folder, "gdpr_str_is_personal", True, create=True):
            log_event(SENT, "create", instance=folder)
        self.assertEqual(self.row["summary"], f"CREATE | 'Folder #{folder.pk}' | Folder")
        self.assertNotIn("Mario", str(self.row))

    def test_author_comes_from_the_context(self):
        user = get_user_model().objects.create_user("staff1", password="x-long-password")
        with log_context(user=user):
            log_event(SENT, "login")
        self.assertEqual((self.row["created_by"], self.row["created_by_name"]), (user, "staff1"))

    def test_unknown_action_or_code_is_refused(self):
        with self.assertRaises(ValueError):
            log_event(SENT, "explode")
        with self.assertRaises(ValueError):
            log_event(LogCode("ZZZ", "ML", 4, "I"), "create")
        self.assertEqual(self.rows, [])

    @override_settings(FMC_LOG_ACTIONS=("recalculate",))
    def test_project_actions(self):
        log_event(SENT, "recalculate")
        self.assertEqual(self.row["action"], "recalculate")

    def test_secrets_never_reach_the_row(self):
        log_event(
            SENT,
            "update",
            info="password=abc123",
            changes=[{"field": "token", "old": "t1", "new": "t2"}, {"field": "note", "old": "x", "new": "api_key=K"}],
            data={"secret": "s", "nested": {"note": "token=zzz"}},
        )
        self.assertNotIn("abc123", str(self.row))
        self.assertNotIn("t1", str(self.row["detail"]["changes"]))
        self.assertNotIn("zzz", str(self.row))
        self.assertEqual(self.row["detail"]["changes"][1]["new"], f"api_key={REDACTED}")

    def test_summary_is_cut_at_the_limit(self):
        changes = [{"field": f"f{i}", "old": "a" * 50, "new": "b" * 50} for i in range(50)]
        summary = build_summary("update", "x", "app.Model", "/p/", changes)
        self.assertEqual(len(summary), SUMMARY_MAX_LENGTH)
        self.assertTrue(summary.endswith("…"))

    def test_summary_stays_within_the_limit_after_hiding_secrets(self):
        changes = [{"field": "note", "old": "k=1", "new": "key=2"} for _ in range(200)]
        log_event(SENT, "update", name="x", changes=changes)
        self.assertLessEqual(len(self.row["summary"]), SUMMARY_MAX_LENGTH)
        self.assertNotIn("key=2", self.row["summary"])

    def test_values_that_json_cannot_store(self):
        error = ValueError("password=abc")
        log_event(
            SENT,
            "error",
            info=error,
            changes=["password=abc", {"field": "amount", "old": Decimal("1.50"), "new": {"a", "b"}}],
            data={"when": datetime.date(2026, 1, 2), "blob": b"\x00\x01", "id": uuid.UUID(int=1)},
        )
        detail = self.row["detail"]
        self.assertEqual(detail["info"], f"password={REDACTED}")
        self.assertEqual(detail["changes"][0], f"password={REDACTED}")
        self.assertEqual(detail["changes"][1]["old"], "1.50")
        self.assertEqual(sorted(detail["changes"][1]["new"]), ["a", "b"])
        self.assertEqual(detail["data"], {"when": "2026-01-02", "blob": "<2 bytes>", "id": str(uuid.UUID(int=1))})
        json.dumps(self.row["detail"])

    def test_receiver_errors_go_up(self):
        def broken(sender, row, **kwargs):
            raise RuntimeError("cannot save")

        audit_event.connect(broken, weak=False, dispatch_uid="tests-broken")
        self.addCleanup(audit_event.disconnect, dispatch_uid="tests-broken")
        with self.assertRaises(RuntimeError):
            log_event(SENT, "create")


@override_settings(FMC_LOG_DOMAINS={"TST": "tests"})
class NoReceiverTests(TestCase):
    def setUp(self):
        # Senza il receiver dell'app: come un progetto che non ha fmc_django.system.log in INSTALLED_APPS.
        audit_event.disconnect(dispatch_uid="fmc_log.save_row")
        self.addCleanup(audit_event.connect, save_row, dispatch_uid="fmc_log.save_row")

    def test_without_receiver_nothing_is_lost_silently(self):
        with self.assertRaises(ImproperlyConfigured):
            log_event(SENT, "create")


class RecordHelpersTests(WritingTestCase):
    def test_created_and_deleted(self):
        document = Document.objects.create(title="Offer", api_key="k-1", created_by_name="staff@example.com")
        log_created("TST", document)
        log_deleted("TST", document)
        created, deleted = self.rows
        self.assertEqual((created["code"], created["action"]), ("TSTDC01I", "create"))
        self.assertEqual((created["object_code"], deleted["object_code"]), ("DC", "DC"))
        self.assertEqual((deleted["code"], deleted["severity"], deleted["action"]), ("TSTDC03I", "I", "delete"))
        self.assertEqual(deleted["detail"]["data"]["title"], "Offer")

    def test_update_without_changes_writes_nothing(self):
        document = Document.objects.create(title="Offer")
        log_updated("TST", document, [])
        self.assertEqual(self.rows, [])
        log_updated("TST", document, [{"field": "title", "label": "Title", "old": "a", "new": "b"}])
        self.assertEqual(self.row["code"], "TSTDC02I")
        self.assertEqual(self.row["summary"], "UPDATE | 'Offer' | Document\nTitle: a → b")

    def test_a_failing_str_never_stops_the_row(self):
        document = Document.objects.create(title="Offer")
        for error in (ValueError("Mario Rossi"), AttributeError("x"), TypeError("x")):
            with self.subTest(error=error), patch.object(Document, "__str__", side_effect=error):
                self.rows.clear()
                log_created("TST", document)
                log_deleted("TST", document)
                self.assertEqual(self.rows[0]["detail"]["info"], f"Document #{document.pk}")
                self.assertEqual(self.rows[1]["summary"], f"DELETE | 'Document #{document.pk}' | Document")
                self.assertNotIn("Mario", str(self.rows))

    def test_a_package_table_has_its_code(self):
        log_created("TST", AppSettings(pk=1))
        self.assertEqual(self.row["code"], "TSTIS01I")


@override_settings(FMC_LOG_OBJECTS={})
class TableWithoutCodeTests(WritingTestCase):
    """The helpers of a record take the code of its table: without one they fail and name what to add."""

    def test_the_helpers_name_the_table_and_the_setting(self):
        document = Document.objects.create(title="Offer")
        change = {"field": "title", "label": "Title", "old": "a", "new": "b"}
        calls = {
            "created": lambda: log_created("TST", document),
            "updated": lambda: log_updated("TST", document, [change]),
            "deleted": lambda: log_deleted("TST", document),
            "m2m": lambda: log_m2m("TST", document, "m2m_add", "tags", "Tags", [1]),
        }
        for name, call in calls.items():
            with self.subTest(name=name):
                with self.assertRaisesMessage(ValueError, "tests.Document") as caught:
                    call()
                self.assertIn("FMC_LOG_OBJECTS", str(caught.exception))
        self.assertEqual(self.rows, [])

    def test_nothing_to_write_asks_for_no_code(self):
        document = Document.objects.create(title="Offer")
        log_updated("TST", document, [])
        log_m2m("TST", document, "m2m_add", "tags", "Tags", [])
        self.assertEqual(self.rows, [])


AUTOMATIC = [
    {"field": name, "label": name, "old": 1, "new": 2}
    for name in (
        "created_by",
        "created_by_id",
        "created_by_name",
        "created_at",
        "updated_by",
        "updated_by_id",
        "updated_by_name",
        "updated_at",
    )
]


class AutomaticFieldTests(WritingTestCase):
    """created_by, created_at, updated_by and updated_at are never changes (L07, L31)."""

    def test_not_even_when_they_are_asked_by_name(self):
        previous = Document(title="a", created_by_name="one", updated_at=datetime.datetime(2026, 1, 1))
        current = Document(title="a", created_by_name="two", updated_at=datetime.datetime(2026, 2, 1))
        fields = ["created_by", "created_by_id", "created_by_name", "updated_at"]
        self.assertEqual(diff_instances(previous, current, fields), [])

    def test_an_update_of_automatic_fields_only_writes_nothing(self):
        document = Document.objects.create(title="Offer")
        log_updated("TST", document, AUTOMATIC)
        log_event(SENT, "update", instance=document, changes=AUTOMATIC)
        self.assertEqual(self.rows, [])

    def test_they_are_dropped_from_the_changes_passed_by_hand(self):
        document = Document.objects.create(title="Offer")
        real = {"field": "title", "label": "Title", "old": "a", "new": "b"}
        log_updated("TST", document, [*AUTOMATIC, real])
        self.assertEqual(self.row["detail"]["changes"], [real])
        self.assertEqual(self.row["summary"], "UPDATE | 'Offer' | Document\nTitle: a → b")

    def test_changes_that_can_be_read_only_once(self):
        document = Document.objects.create(title="Offer")
        real = {"field": "title", "label": "Title", "old": "a", "new": "b"}
        log_updated("TST", document, (change for change in [*AUTOMATIC, real]))
        self.assertEqual(self.row["detail"]["changes"], [real])

    def test_another_action_is_still_written_without_them(self):
        log_event(SENT, "bulk", info="x", changes=AUTOMATIC)
        self.assertIsNone(self.row["detail"]["changes"])

    @override_settings(FMC_LOG_OBJECTS={})
    def test_nothing_to_write_asks_for_no_code(self):
        log_updated("TST", Document.objects.create(title="Offer"), AUTOMATIC)
        self.assertEqual(self.rows, [])


class EmptyTextTests(WritingTestCase):
    """In a text field NULL and the empty text are the same value (L07); for the other types they are not."""

    def test_no_difference_and_no_row_between_null_and_empty_text(self):
        document = Document.objects.create(title="Offer")
        # CharField with choices, TextField, a subclass of CharField (EmailField).
        cases = ((Document, "status"), (Document, "notes"), (Person, "email"))
        for model, field in cases:
            for old, new in ((None, ""), ("", None)):
                with self.subTest(field=field, old=old, new=new):
                    changes = diff_instances(model(**{field: old}), model(**{field: new}))
                    self.assertEqual(changes, [])
                    log_updated("TST", document, changes)
                    self.assertEqual(self.rows, [])

    def test_a_text_that_appears_or_disappears_is_a_change(self):
        document = Document.objects.create(title="Offer")
        for old, new in ((None, "x"), ("x", None), ("", "x")):
            with self.subTest(old=old, new=new):
                self.rows.clear()
                changes = diff_instances(Document(notes=old), Document(notes=new))
                self.assertEqual(changes, [{"field": "notes", "label": "notes", "old": old, "new": new}])
                log_updated("TST", document, changes)
                self.assertEqual(self.row["code"], "TSTDC02I")

    def test_the_other_types_keep_their_empty_values_apart(self):
        cases = (
            (Parcel, "number", None, 0),
            (Parcel, "flag", None, False),
            (Document, "extra", None, []),
            (Document, "extra", None, ""),
            (Document, "extra", [], ""),
        )
        for model, field, empty, other in cases:
            for old, new in ((empty, other), (other, empty)):
                with self.subTest(field=field, old=old, new=new):
                    changes = diff_instances(model(**{field: old}), model(**{field: new}))
                    self.assertEqual([change["field"] for change in changes], [field])


class DeletionSummaryTests(WritingTestCase):
    def test_name_and_id(self):
        document = Document.objects.create(title="Offer 2026")
        log_deleted("TST", document)
        self.assertEqual(self.row["summary"], f"DELETE | 'Offer 2026' (#{document.pk}) | Document")
        self.assertEqual(self.row["detail"]["info"], "Offer 2026")

    def test_a_personal_record_is_not_doubled(self):
        person = Person.objects.create(name="Mario Rossi")
        log_deleted("TST", person)
        self.assertEqual(self.row["summary"], f"DELETE | 'Person #{person.pk}' | Person")

    def test_by_hand_with_an_id_and_without(self):
        log_event(SENT, "delete", entity="tests.Document", object_id=128, info="Rossi 2026")
        log_event(SENT, "delete", info="Old files")
        self.assertEqual(
            [row["summary"] for row in self.rows],
            ["DELETE | 'Rossi 2026' (#128) | Document", "DELETE | 'Old files'"],
        )

    def test_the_other_actions_have_no_id(self):
        document = Document.objects.create(title="Offer")
        log_created("TST", document)
        self.assertEqual(self.row["summary"], "CREATE | 'Offer' | Document")

    def test_the_copy_stays_whole(self):
        document = Document.objects.create(title="Offer", created_by_name="staff@example.com")
        log_deleted("TST", document)
        self.assertEqual(set(self.row["detail"]["data"]), {field.name for field in Document._meta.concrete_fields})


class DiffTests(TestCase):
    def test_changes_with_labels_ids_and_hidden_values(self):
        folder = Folder.objects.create(name="Clients")
        previous = Document.objects.create(title="Offer", api_key="old-key")
        current = Document.objects.get(pk=previous.pk)
        current.title = "Offer v2"
        current.status = "sent"
        current.folder = folder
        current.api_key = "new-key"
        current.attachment.name = "docs/offer.pdf"
        current.created_by_name = "someone@example.com"
        self.assertEqual(
            diff_instances(previous, current),
            [
                {"field": "title", "label": "Title", "old": "Offer", "new": "Offer v2"},
                {"field": "status", "label": "Status", "old": "Draft", "new": "Sent"},
                {"field": "folder", "label": "folder", "old": None, "new": folder.pk},
                {"field": "attachment", "label": "attachment", "old": "", "new": "docs/offer.pdf"},
                {"field": "api_key", "label": "api key", "old": REDACTED, "new": REDACTED},
            ],
        )

    def test_no_change_and_empty_file(self):
        previous = Document(title="Offer")
        current = Document(title="Offer")
        current.attachment = None
        self.assertEqual(diff_instances(previous, current), [])

    def test_personal_data_says_which_field_changed(self):
        previous = Person(name="Mario", email="a@example.com")
        current = Person(name="Mario", email="b@example.com")
        self.assertEqual(
            diff_instances(previous, current), [{"field": "email", "label": "email", "old": REDACTED, "new": REDACTED}]
        )

    def test_secrets_by_name_and_by_type_and_authors(self):
        previous = Document(title="a", token="t1", private_notes="n1", created_by_name="a@example.com")
        current = Document(title="a", token="t2", private_notes="n2", created_by_name="b@example.com")
        changes = diff_instances(previous, current, ["token", "private_notes", "created_by_name"])
        self.assertEqual([change["field"] for change in changes], ["token", "private_notes"])
        self.assertTrue(all(change["old"] == change["new"] == REDACTED for change in changes))
        self.assertNotIn("example.com", str(changes))

    def test_json_field_stays_structured(self):
        previous = Document(title="a", extra={"n": 1})
        current = Document(title="a", extra={"n": 2, "tags": ["x"]})
        self.assertEqual(
            diff_instances(previous, current),
            [{"field": "extra", "label": "extra", "old": {"n": 1}, "new": {"n": 2, "tags": ["x"]}}],
        )

    def test_user_password_never_appears(self):
        user = get_user_model().objects.create_user("u1", password="first-long-password")
        previous = get_user_model().objects.get(pk=user.pk)
        user.set_password("second-long-password")
        changes = diff_instances(previous, user)
        self.assertEqual(changes, [{"field": "password", "label": "password", "old": REDACTED, "new": REDACTED}])
        snapshot = record_snapshot(user)
        self.assertEqual(snapshot["password"], REDACTED)
        self.assertNotIn("pbkdf2", str(snapshot))

    def test_only_the_requested_fields(self):
        previous = Document(title="a", status="draft")
        current = Document(title="b", status="sent")
        self.assertEqual([change["field"] for change in diff_instances(previous, current, ["status"])], ["status"])


@override_settings(TIME_ZONE="Europe/Rome")
class LocalDatetimeTests(TestCase):
    """Old and new value of a datetime are written in the time zone of the site (D07)."""

    def changed(self, old, new):
        [change] = diff_instances(Parcel(pk=1, moment=old), Parcel(pk=1, moment=new), ["moment"])
        return change["old"], change["new"]

    def test_old_and_new_of_different_time_zones_have_the_same_offset(self):
        # The old value comes from the database in UTC, the new one from a form in another zone.
        old = datetime.datetime(2026, 7, 1, 8, 30, tzinfo=datetime.UTC)
        new = datetime.datetime(2026, 7, 1, 14, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=3)))
        self.assertEqual(self.changed(old, new), ("2026-07-01T10:30:00+02:00", "2026-07-01T13:00:00+02:00"))

    def test_the_time_zone_of_the_site_wins_over_the_active_one(self):
        old = datetime.datetime(2026, 7, 1, 8, 30, tzinfo=datetime.UTC)
        new = datetime.datetime(2026, 7, 2, 8, 30, tzinfo=datetime.UTC)
        with timezone.override("America/New_York"):
            self.assertEqual(self.changed(old, new), ("2026-07-01T10:30:00+02:00", "2026-07-02T10:30:00+02:00"))

    def test_a_saved_record_and_a_new_value_have_the_same_offset(self):
        parcel = Parcel.objects.create(moment=datetime.datetime(2026, 1, 10, 23, 30, tzinfo=datetime.UTC))
        previous = Parcel.objects.get(pk=parcel.pk)
        parcel.moment = datetime.datetime(2026, 1, 12, 9, 0, tzinfo=datetime.UTC)
        [change] = diff_instances(previous, parcel, ["moment"])
        self.assertEqual((change["old"], change["new"]), ("2026-01-11T00:30:00+01:00", "2026-01-12T10:00:00+01:00"))
        self.assertEqual(record_snapshot(previous)["moment"], "2026-01-11T00:30:00+01:00")

    def test_naive_datetimes_and_dates_stay_as_they_are(self):
        old, new = datetime.datetime(2026, 7, 1, 8, 30), datetime.datetime(2026, 7, 2, 8, 30)
        self.assertEqual(self.changed(old, new), ("2026-07-01T08:30:00", "2026-07-02T08:30:00"))
        [change] = diff_instances(Parcel(day=datetime.date(2026, 7, 1)), Parcel(day=datetime.date(2026, 7, 2)), ["day"])
        self.assertEqual((change["old"], change["new"]), ("2026-07-01", "2026-07-02"))

    def test_a_datetime_without_a_local_time_is_kept(self):
        last = datetime.datetime(9999, 12, 31, 23, 30, tzinfo=datetime.UTC)
        self.assertEqual(self.changed(None, last), (None, "9999-12-31T23:30:00+00:00"))


class SnapshotTests(TestCase):
    def test_copy_of_a_deleted_record(self):
        folder = Folder.objects.create(name="Clients")
        document = Document.objects.create(
            title="Offer", folder=folder, api_key="k", attachment="docs/a.pdf", created_by_name="staff@example.com"
        )
        data = record_snapshot(document)
        self.assertEqual(data["title"], "Offer")
        self.assertEqual(data["status"], "draft")
        self.assertEqual(data["folder"], folder.pk)
        self.assertEqual(data["attachment"], "docs/a.pdf")
        self.assertEqual(data["api_key"], REDACTED)
        self.assertEqual(data["extra"], {})
        self.assertEqual(data["created_by_name"], REDACTED)
        self.assertEqual(data["id"], document.pk)

    def test_personal_data_in_the_copy(self):
        person = Person.objects.create(name="Mario", email="m@example.com")
        self.assertEqual(record_snapshot(person), {"id": person.pk, "name": REDACTED, "email": REDACTED})
