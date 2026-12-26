"""Model, receiver, many-to-many, bulk operations, middleware and cleanup (L01, L15, L16, L19, L21, L22)."""

from datetime import timedelta
from io import StringIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.management import CommandError, call_command
from django.db import transaction
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_save
from django.http import HttpResponse
from django.test import RequestFactory, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from fmc_django.system.log import (
    LogCode,
    audit_event,
    log_context,
    log_created,
    log_event,
    log_updated,
    track_model,
)
from fmc_django.system.log.authors import author_of
from fmc_django.system.log.codes import SEVERITIES, vocabulary_errors
from fmc_django.system.log.context import LogContext, current_context
from fmc_django.system.log.messages import describe_row
from fmc_django.system.log.middleware import LogContextMiddleware
from fmc_django.system.log.models import Log, Severity
from fmc_django.system.log.redaction import REDACTED
from fmc_django.system.log.writing import bulk_operation, log_m2m, m2m_receiver
from tests.models import Document, Folder, Person, Tag

SENT = LogCode("TST", "ML", 4, "I")
DOMAINS = {"TST": "tests", "SYS": "system"}


@override_settings(FMC_LOG_DOMAINS=DOMAINS)
class ReceiverTests(TestCase):
    def test_receiver_is_connected_and_saves_the_row(self):
        self.assertTrue(audit_event.has_listeners())
        user = get_user_model().objects.create_user("staff1", password="x-long-password")
        document = Document.objects.create(title="Offer")
        with log_context(user=user, path="/api/manage/documents/"):
            log_created("TST", document)
        log = Log.objects.get()
        self.assertEqual(
            (log.domain, log.object_code, log.code, log.severity, log.entity, log.object_id, log.action),
            ("TST", "DC", "TSTDC01I", "I", "tests.Document", str(document.pk), "create"),
        )
        self.assertEqual((log.created_by, log.created_by_name), (user, "staff1"))
        self.assertEqual(log.summary, "CREATE | 'Offer' | Document | /api/manage/documents/")
        self.assertIsNotNone(log.created_at)

    def test_author_name_stays_when_the_user_is_deleted(self):
        user = get_user_model().objects.create_user("staff2", password="x-long-password")
        with log_context(user=user):
            log_event(SENT, "create")
        user.delete()
        log = Log.objects.get()
        self.assertEqual((log.created_by, log.created_by_name), (None, "staff2"))

    def test_severity_choices_are_the_code_vocabulary(self):
        self.assertEqual(set(Severity.values), set(SEVERITIES))

    def test_ordering_newest_first(self):
        log_event(SENT, "create", info="old")
        log_event(SENT, "create", info="new")
        Log.objects.filter(detail__info="old").update(created_at=timezone.now() - timedelta(days=1))
        self.assertEqual([log.detail["info"] for log in Log.objects.all()], ["new", "old"])


@override_settings(FMC_LOG_DOMAINS=DOMAINS)
class TrackModelTests(TestCase):
    def setUp(self):
        track_model("TST", Folder)
        for signal, name in ((pre_save, "pre_save"), (post_save, "post_save"), (post_delete, "post_delete")):
            self.addCleanup(signal.disconnect, sender=Folder, dispatch_uid=f"fmc_log.tests.Folder.{name}")

    def test_create_update_delete(self):
        folder = Folder.objects.create(name="Clients")
        folder.name = "Customers"
        folder.save()
        folder.save()  # nessuna modifica: nessuna riga (L07)
        pk = folder.pk
        folder.delete()
        rows = list(Log.objects.order_by("id"))
        self.assertEqual([row.code for row in rows], ["TSTFD01I", "TSTFD02I", "TSTFD03I"])
        self.assertEqual(
            rows[1].detail["changes"], [{"field": "name", "label": "name", "old": "Clients", "new": "Customers"}]
        )
        self.assertEqual(rows[2].detail["data"], {"id": pk, "name": "Customers"})
        self.assertEqual(rows[2].object_id, str(pk))

    def test_failed_save_leaves_no_row(self):
        folder = Folder.objects.create(name="Clients")
        Log.objects.all().delete()
        folder.name = "Customers"
        with self.assertRaises(RuntimeError), transaction.atomic():
            folder.save()
            raise RuntimeError("the save failed")
        self.assertFalse(Log.objects.exists())

    def test_explicit_pk_on_create(self):
        Folder.objects.create(pk=99, name="Fixed")
        self.assertEqual(Log.objects.get().code, "TSTFD01I")

    @override_settings(FMC_LOG_OBJECTS={})
    def test_a_tracked_table_without_a_code_is_listed_and_cannot_be_saved(self):
        self.assertIn("tests.Folder", " ".join(vocabulary_errors()))
        with self.assertRaisesMessage(ValueError, "FMC_LOG_OBJECTS"), transaction.atomic():
            Folder.objects.create(name="Clients")
        self.assertFalse(Folder.objects.exists())
        self.assertFalse(Log.objects.exists())


@override_settings(FMC_LOG_DOMAINS=DOMAINS)
class TrackModelUpdateFieldsTests(TestCase):
    """save(update_fields=...) compares only the saved fields; none tracked = no read, no row."""

    def setUp(self):
        track_model("TST", Document, fields=["title", "folder_id"])
        for signal, name in ((pre_save, "pre_save"), (post_save, "post_save"), (post_delete, "post_delete")):
            self.addCleanup(signal.disconnect, sender=Document, dispatch_uid=f"fmc_log.tests.Document.{name}")
        self.document = Document.objects.create(title="Offer")
        Log.objects.all().delete()

    def test_untracked_update_fields_read_nothing_and_write_nothing(self):
        self.document.status = "sent"
        self.document.title = "Changed but not saved"
        # Una sola query: l'UPDATE, senza leggere la riga precedente.
        with self.assertNumQueries(1):
            self.document.save(update_fields=["status"])
        self.assertFalse(Log.objects.exists())

    def test_only_the_saved_fields_are_compared(self):
        self.document.title = "Renamed"
        self.document.folder = Folder.objects.create(name="Clients")
        Log.objects.all().delete()
        self.document.save(update_fields=["title"])
        self.assertEqual([change["field"] for change in Log.objects.get().detail["changes"]], ["title"])

    def test_update_fields_by_attname(self):
        self.document.folder = Folder.objects.create(name="Clients")
        Log.objects.all().delete()
        self.document.save(update_fields=["folder_id"])
        self.assertEqual([change["field"] for change in Log.objects.get().detail["changes"]], ["folder"])


class AtomicTests(TransactionTestCase):
    @override_settings(FMC_LOG_DOMAINS=DOMAINS)
    def test_row_rolls_back_with_the_transaction(self):
        with self.assertRaises(RuntimeError), transaction.atomic():
            log_event(SENT, "create")
            raise RuntimeError("the operation failed")
        self.assertFalse(Log.objects.exists())


@override_settings(FMC_LOG_DOMAINS=DOMAINS)
class ManyToManyTests(TestCase):
    def setUp(self):
        receiver = m2m_receiver("TST")
        m2m_changed.connect(receiver, sender=Document.tags.through, weak=False, dispatch_uid="tests.tags")
        self.addCleanup(m2m_changed.disconnect, sender=Document.tags.through, dispatch_uid="tests.tags")
        self.document = Document.objects.create(title="Offer")
        self.red, self.blue = Tag.objects.create(name="red"), Tag.objects.create(name="blue")

    def rows(self):
        return [(log.action, log.code, log.detail["changes"]) for log in Log.objects.order_by("id")]

    def test_add_remove_and_clear(self):
        self.document.tags.add(self.red, self.blue)
        self.document.tags.add(self.red)  # già presente: nessuna riga (L07)
        self.document.tags.remove(self.blue)
        self.document.tags.clear()
        ids = sorted([self.red.pk, self.blue.pk])
        change = {"field": "tags", "label": "Tags"}
        self.assertEqual(
            self.rows(),
            [
                ("m2m_add", "TSTDC02I", [{**change, "old": None, "new": ids}]),
                ("m2m_remove", "TSTDC02I", [{**change, "old": [self.blue.pk], "new": None}]),
                ("m2m_clear", "TSTDC02I", [{**change, "old": [self.red.pk], "new": None}]),
            ],
        )
        self.assertEqual(Log.objects.first().entity, "tests.Document")

    def test_change_from_the_other_side(self):
        self.red.documents.add(self.document)
        log = Log.objects.get()
        self.assertEqual((log.entity, log.object_id, log.action), ("tests.Tag", str(self.red.pk), "m2m_add"))
        self.assertEqual(log.code, "TSTTG02I")
        self.assertEqual(log.detail["changes"][0]["field"], "documents")

    def test_removing_ids_that_were_not_linked_writes_nothing(self):
        self.document.tags.add(self.red)
        Log.objects.all().delete()
        self.document.tags.remove(self.blue)
        self.assertFalse(Log.objects.exists())
        self.document.tags.remove(self.red, self.blue)
        self.assertEqual(Log.objects.get().detail["changes"][0]["old"], [self.red.pk])

    def test_ids_are_sorted_as_numbers(self):
        log_m2m("TST", self.document, "m2m_add", "tags", "Tags", {10, 9})
        self.assertEqual(Log.objects.get().detail["changes"][0]["new"], [9, 10])

    def test_receiver_on_a_foreign_through_model_fails_loudly(self):
        receiver = m2m_receiver("TST")
        with self.assertRaises(LookupError):
            receiver(sender=Document.tags.through, instance=Person(name="x"), action="post_add", pk_set={1})

    def test_clear_of_an_empty_field_writes_nothing(self):
        self.document.tags.clear()
        self.assertFalse(Log.objects.exists())

    def test_ids_of_a_personal_field_are_hidden(self):
        person = Person.objects.create(name="Mario")
        log_m2m("TST", person, "m2m_add", "name", "name", [1, 2])
        self.assertEqual(Log.objects.get().detail["changes"][0]["new"], REDACTED)


@override_settings(FMC_LOG_DOMAINS=DOMAINS)
class BulkTests(TestCase):
    def test_one_summary_row_with_the_counts(self):
        with bulk_operation(LogCode("TST", "DC", 10, "I"), entity="tests.Document", info="import"):
            first = Document.objects.create(title="a")
            log_created("TST", first)
            log_created("TST", Document.objects.create(title="b"))
            log_updated("TST", first, [{"field": "title", "old": "a", "new": "c"}])
            log_event(SENT, "create", info="own operation")
        rows = list(Log.objects.order_by("id"))
        self.assertEqual([row.code for row in rows], ["TSTML04I", "TSTDC10I"])
        summary = rows[1]
        self.assertEqual(summary.action, "bulk")
        self.assertEqual(summary.detail["data"], {"created": 2, "updated": 1, "deleted": 0})
        self.assertEqual(summary.summary, "BULK | 'import: created 2, updated 1, deleted 0' | Document")

    def test_the_sentence_names_the_record_and_has_the_counts_and_the_params(self):
        # L31: without a sentence the row of a table with personal data says only `person · bulk`.
        person = Person.objects.create(name="Mario Rossi")
        message = "Import for %(record)s: %(created)d created, %(files)d files"
        params = {}
        code = LogCode("TST", "PS", 10, "I", message=message)
        with bulk_operation(code, entity="tests.Person", object_id=person.pk, info="import", params=params):
            log_created("TST", Document.objects.create(title="a"))
            params["files"] = 3
        row = Log.objects.get()
        self.assertEqual(row.object_id, str(person.pk))
        self.assertEqual(describe_row(row, name="Mario Rossi"), "Import for «Mario Rossi»: 1 created, 3 files")
        self.assertEqual(row.summary, "BULK | 'import: created 1, updated 0, deleted 0' | Person")
        self.assertNotIn("Mario", row.summary + str(row.detail))

    def test_a_code_without_a_sentence_saves_no_params(self):
        with bulk_operation(LogCode("TST", "DC", 10, "I")):
            log_created("TST", Document.objects.create(title="a"))
        self.assertNotIn("params", Log.objects.get().detail)

    def test_an_update_of_automatic_fields_only_is_not_counted(self):
        document = Document.objects.create(title="a")
        with bulk_operation(LogCode("TST", "DC", 10, "I")):
            log_updated("TST", document, [{"field": "updated_at", "old": 1, "new": 2}])
        self.assertEqual(Log.objects.get().detail["data"]["updated"], 0)

    def test_nested_blocks_add_to_the_outer_one(self):
        code = LogCode("TST", "DC", 10, "I")
        with bulk_operation(code):
            with bulk_operation(code):
                log_created("TST", Document.objects.create(title="a"))
            log_created("TST", Document.objects.create(title="b"))
        self.assertEqual(Log.objects.get().detail["data"]["created"], 2)

    def test_wrong_code_is_refused_before_the_operation(self):
        ran = []
        with self.assertRaises(ValueError), bulk_operation(LogCode("ZZZ", "DC", 10, "I")):
            ran.append(True)
        self.assertEqual(ran, [])

    def test_failed_block_writes_no_summary_and_rows_come_back(self):
        with self.assertRaises(RuntimeError), bulk_operation(LogCode("TST", "DC", 10, "I")):
            log_created("TST", Document.objects.create(title="a"))
            raise RuntimeError("stop")
        self.assertFalse(Log.objects.exists())
        log_created("TST", Document.objects.create(title="b"))
        self.assertEqual(Log.objects.get().code, "TSTDC01I")


class MiddlewareTests(TestCase):
    def test_only_the_path_never_the_query(self):
        seen = {}

        def view(request):
            context = current_context()
            seen.update(user=context.actor, path=context.path)
            return HttpResponse()

        request = RequestFactory().get("/it/reset-password/", {"uid": "MQ", "token": "abc-123"})
        request.user = get_user_model()(**{get_user_model().USERNAME_FIELD: "u1"})
        LogContextMiddleware(view)(request)
        self.assertEqual(seen["path"], "/it/reset-password/")
        self.assertNotIn("abc-123", seen["path"])
        self.assertEqual(seen["user"], request.user)

    @override_settings(FMC_LOG_DOMAINS=DOMAINS)
    def test_user_who_logs_in_during_the_request(self):
        user = get_user_model().objects.create_user("staff3", password="x-long-password")

        def view(request):
            str(request.user)  # l'utente anonimo è già stato letto
            request.user = user  # come login() o l'autenticazione di DRF
            log_event(SENT, "login")
            return HttpResponse()

        request = RequestFactory().get("/api/auth/login/")
        request.user = AnonymousUser()
        LogContextMiddleware(view)(request)
        self.assertEqual((Log.objects.get().created_by, Log.objects.get().created_by_name), (user, "staff3"))

    def test_long_author_name_is_cut_to_the_field(self):
        class LongNameUser:
            is_authenticated = True

            def get_username(self):
                return "a" * 200 + "@example.com"

        _user, name, _kind = author_of(LogContext(user=LongNameUser()))
        self.assertEqual(len(name), Log._meta.get_field("created_by_name").max_length)
        self.assertTrue(name.startswith("aaa"))

    def test_context_is_cleared_after_the_request(self):
        request = RequestFactory().get("/a/")
        LogContextMiddleware(lambda request: HttpResponse())(request)
        self.assertEqual(current_context().path, "")

    @override_settings(FMC_LOG_DOMAINS=DOMAINS)
    def test_row_written_in_a_request_gets_the_path(self):
        def view(request):
            log_event(SENT, "create", info="x")
            return HttpResponse()

        LogContextMiddleware(view)(RequestFactory().get("/api/x/?token=secret-value"))
        log = Log.objects.get()
        self.assertEqual(log.summary, "CREATE | 'x' | /api/x/")
        self.assertNotIn("secret-value", str(log.detail) + log.summary)


@override_settings(FMC_LOG_DOMAINS=DOMAINS, FMC_LOG_RETENTION_DAYS=365, FMC_LOG_ERROR_RETENTION_DAYS=730)
class CleanupTests(TestCase):
    DAYS = {"log_retention_days": 365, "log_error_retention_days": 730, "log_system_retention_days": 1825}

    def make(self, service, severity, days):
        log = Log.objects.create(
            domain=service,
            object_code="DC",
            code=f"{service}DC04{severity}",
            severity=severity,
            action="create",
            summary="x",
        )
        Log.objects.filter(pk=log.pk).update(created_at=timezone.now() - timedelta(days=days))
        return log.pk

    def setUp(self):
        self.kept = {
            self.make("TST", "I", 300),
            self.make("TST", "W", 400),
            self.make("TST", "F", 700),
            # System rows last longer than the others: four years old, still within their five.
            self.make("SYS", "I", 1460),
            self.make("SYS", "E", 1460),
        }
        self.deleted = {self.make("TST", "I", 400), *(self.make("TST", s, 800) for s in "WESF")}

    def run_command(self, *args):
        out = StringIO()
        call_command("cleanup_old_logs", *args, stdout=out)
        return out.getvalue()

    def test_retention_by_severity_and_system_rows_kept(self):
        output = self.run_command()
        self.assertEqual(set(Log.objects.values_list("pk", flat=True)), self.kept)
        self.assertIn("info=1, warnings_and_errors=4", output)

    def test_dry_run_deletes_nothing(self):
        output = self.run_command("--dry-run")
        self.assertEqual(Log.objects.count(), len(self.kept) + len(self.deleted))
        self.assertIn("info=1, warnings_and_errors=4", output)

    @override_settings(FMC_LOG_CLEANUP_CODE="SYSLG10I")
    def test_summary_row_in_the_system_domain(self):
        self.run_command()
        row = Log.objects.get(code="SYSLG10I")
        counts = {"info": 1, "warnings_and_errors": 4}
        self.assertEqual((row.action, row.detail["data"]), ("bulk", {**counts, "days": self.DAYS}))

    def test_a_wrong_code_in_the_settings_deletes_nothing(self):
        # SYSDB04I is the code a project of the format before may still have.
        for value in ("SYSDB04I", "SYSLG01I", "SYSZZ10I", "ZZZLG10I", "nonsense"):
            for args in ((), ("--dry-run",)):
                with self.subTest(value=value, args=args), override_settings(FMC_LOG_CLEANUP_CODE=value):
                    with self.assertRaisesMessage(CommandError, "FMC_LOG_CLEANUP_CODE"):
                        self.run_command(*args)
                    self.assertEqual(Log.objects.count(), len(self.kept) + len(self.deleted))

    @override_settings(FMC_LOG_SYSTEM_DOMAIN="TST")
    def test_system_domain_from_the_settings(self):
        self.run_command()
        self.assertEqual(set(Log.objects.values_list("domain", flat=True)), {"TST"})
        self.assertEqual(Log.objects.count(), 3 + len(self.deleted))

    def test_no_summary_row_by_default(self):
        self.run_command()
        self.assertEqual(Log.objects.count(), len(self.kept))

    def test_system_rows_older_than_five_years_are_deleted(self):
        old = {self.make("SYS", severity, 2190) for severity in "IWF"}
        output = self.run_command()
        self.assertEqual(set(Log.objects.values_list("pk", flat=True)), self.kept)
        self.assertTrue(old.isdisjoint(self.kept))
        self.assertIn("info=1, warnings_and_errors=4, system=3", output)

    def test_dry_run_counts_the_system_rows_without_deleting_them(self):
        old = self.make("SYS", "I", 2190)
        output = self.run_command("--dry-run")
        self.assertIn("system=1", output)
        self.assertTrue(Log.objects.filter(pk=old).exists())

    @override_settings(FMC_LOG_SYSTEM_RETENTION_DAYS=1000)
    def test_system_retention_from_the_settings(self):
        self.run_command()
        self.assertFalse(Log.objects.filter(domain="SYS").exists())
        self.assertEqual(Log.objects.count(), 3)

    def test_system_rows_kept_forever_with_zero_none_or_a_negative_value(self):
        old = self.make("SYS", "I", 20000)
        for value in (0, None, -1):
            with self.subTest(value=value), override_settings(FMC_LOG_SYSTEM_RETENTION_DAYS=value):
                self.assertIn("system=0", self.run_command())
                self.assertTrue(Log.objects.filter(pk=old).exists())

    @override_settings(FMC_LOG_CLEANUP_CODE="SYSLG10I")
    def test_summary_row_counts_the_system_rows_only_when_some_were_deleted(self):
        self.make("SYS", "I", 2190)
        self.run_command()
        row = Log.objects.get(code="SYSLG10I")
        counts = {"info": 1, "warnings_and_errors": 4, "system": 1}
        self.assertEqual(row.detail["data"], {**counts, "days": self.DAYS})
        self.assertEqual(row.detail["params"], counts)


class MigrationTests(TestCase):
    def test_no_missing_migrations(self):
        call_command("makemigrations", "fmc_log", "--check", "--dry-run", stdout=StringIO())
