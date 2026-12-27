"""Names of the records and output of the log API, read when the log is shown (L10, L28, L29, L31, L32)."""

import uuid
from contextlib import contextmanager
from io import StringIO
from unittest import skipIf
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.management import call_command
from django.db import connection
from django.db.backends.utils import CursorWrapper
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import translation
from rest_framework import serializers
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import AllowAny
from rest_framework.test import APIClient, APIRequestFactory

from fmc_django.system.log import REJECTION_MESSAGES, LogCode, log_context, log_event, names, reserved
from fmc_django.system.log.api import LogSerializer, LogViewSet
from fmc_django.system.log.messages import describe_row
from fmc_django.system.log.models import Log
from tests.log.test_messages import make_row, track
from tests.models import Document, Folder, Person, SmallRef, Tag, UuidRef

URL = "/api/manage/system/logs/"
CHOICES_URL = f"{URL}choices/"
ROW_KEYS = {
    "id",
    "code",
    "domain",
    "domain_display",
    "object_code",
    "object_display",
    "severity",
    "severity_display",
    "entity",
    "entity_display",
    "object_id",
    "record_name",
    "action",
    "summary",
    "message",
    "author_kind",
    "author_display",
    "created_by",
    "created_by_name",
    "created_at",
    "detail",
    # The old names, for one version.
    "service",
    "subsystem",
    "type",
    "type_display",
}
DETAIL_KEYS = {"action", "info", "changes", "data", "data_display", "data_labels", "reasons"}
NAMES_LOGGER = "fmc_django.system.log.names"


def translated(context, text):
    """True once the Italian catalogue has the text."""
    with translation.override("it"):
        return translation.pgettext(context, text) != text


@contextmanager
def executed():
    """The statements that reach the database: CaptureQueriesContext counts the refused ones too."""
    statements = []
    original = CursorWrapper._execute

    def spy(cursor, sql, *args):
        statements.append(sql)
        return original(cursor, sql, *args)

    with patch.object(CursorWrapper, "_execute", spy):
        yield statements


@override_settings(FMC_LOG_DOMAINS={"TST": "tests", "SYS": "system"})
class NamesTestCase(TestCase):
    def setUp(self):
        # A process that no command started: the rows written by the tests are of the system.
        process = patch("sys.argv", ["runtests.py"])
        process.start()
        self.addCleanup(process.stop)
        # The console warns once per model and per process: each test starts anew.
        warned = patch.object(names, "_warned", set())
        warned.start()
        self.addCleanup(warned.stop)
        self.staff = get_user_model().objects.create_user("staff", password="x-long-password", is_staff=True)
        self.api = APIClient()
        self.api.force_authenticate(self.staff)
        for model in (Document, Folder, Person):
            track(self, model)

    def rows(self, language="en", **params):
        with translation.override(language):
            response = self.api.get(URL, params)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["results"]

    def row(self, log, language="en"):
        with translation.override(language):
            response = self.api.get(f"{URL}{log.pk}/")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def last(self, **filters):
        return Log.objects.filter(**filters).latest("pk")

    def named(self, log, language="en"):
        row = self.row(log, language)
        return row["record_name"], row["message"]

    def saved(self):
        return repr(list(Log.objects.values()))

    def patched(self, model, name, value):
        patcher = patch.object(model, name, value, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def queries(self, **params):
        with executed() as statements:
            rows = self.rows(**params)
        return len(statements), rows


class LiveNameTests(NamesTestCase):
    def test_the_name_is_the_one_of_today(self):
        folder = Folder.objects.create(name="Before")
        Folder.objects.filter(pk=folder.pk).update(name="After")
        row = self.row(self.last())
        self.assertEqual((row["record_name"], row["message"]), ("After", "Creation · folder «After»"))
        self.assertEqual((row["detail"]["info"], row["summary"]), ("Before", "CREATE | 'Before' | Folder"))

    def test_a_personal_record_is_named_when_read_and_never_saved(self):
        person = Person.objects.create(name="Mario Rossi", email="mario@example.com")
        log = self.last()
        self.assertEqual(self.named(log), ("Mario Rossi", "Creation · person «Mario Rossi»"))
        self.assertEqual(self.named(log, "it"), ("Mario Rossi", "Creazione · person «Mario Rossi»"))
        self.assertEqual(log.summary, f"CREATE | 'Person #{person.pk}' | Person")
        self.assertNotIn("Mario", self.saved())

    def test_a_record_whose_str_is_personal_is_named_while_it_lives(self):
        self.patched(Folder, "gdpr_str_is_personal", True)
        folder = Folder.objects.create(name="Rossi S.n.c.")
        self.assertEqual(self.named(self.last()), ("Rossi S.n.c.", "Creation · folder «Rossi S.n.c.»"))
        self.assertEqual(self.last().summary, f"CREATE | 'Folder #{folder.pk}' | Folder")

    def test_a_record_that_no_longer_exists_keeps_the_saved_name_only_without_personal_data(self):
        folder = Folder.objects.create(name="Gone")
        created = self.last()
        person = Person.objects.create(name="Mario Rossi")
        person_created, person_pk = self.last(), person.pk
        folder.delete()
        person.delete()
        self.assertEqual(self.named(created), ("Gone", "Creation · folder «Gone»"))
        self.assertEqual(self.named(person_created), (None, f"Creation · person #{person_pk}"))

    def test_a_table_that_no_longer_exists(self):
        log = make_row(entity="old_app.Customer", object_id="9", detail={"info": "Mario Rossi"})
        row = self.row(log)
        self.assertEqual((row["record_name"], row["entity_display"]), (None, "old_app.Customer"))
        self.assertEqual(row["message"], "Edit · old_app.Customer #9")

    def test_the_name_is_one_short_line_without_secrets(self):
        Folder.objects.create(name="F")
        log = self.last()
        with patch.object(Folder, "__str__", lambda self: "one\ntwo  " + "x" * 200):
            name = self.row(log)["record_name"]
        self.assertTrue(name.startswith("one two xxx"), name)
        self.assertEqual((len(name), name[-1]), (80, "…"))
        with patch.object(Folder, "__str__", lambda self: "token=abc123"):
            self.assertNotIn("abc123", self.row(log)["record_name"])

    def test_a_record_without_a_name(self):
        Folder.objects.create(name="Saved")
        folder_row = self.last()
        person = Person.objects.create(name="Mario")
        person_row = self.last()

        def broken(record):
            raise RuntimeError("Mario")

        for text in (lambda record: "", lambda record: "   ", broken, lambda record: None):
            with self.subTest(text=text):
                with patch.object(Folder, "__str__", text):
                    self.assertEqual(self.row(folder_row)["record_name"], "Saved")
                with patch.object(Person, "__str__", text):
                    self.assertEqual(self.named(person_row), (None, f"Creation · person #{person.pk}"))

    def test_other_actions_never_take_the_info_as_a_name(self):
        log = make_row(entity="tests.Folder", object_id="999", action="bulk", detail={"info": "Sent 3 emails"})
        self.assertIsNone(self.row(log)["record_name"])

    def test_keys_of_other_types(self):
        key = uuid.uuid4()
        UuidRef.objects.create(id=key, name="By uuid")
        small = SmallRef.objects.create(name="Small")
        by_uuid = make_row(entity="tests.UuidRef", object_id=str(key), action="create", detail={"info": "old"})
        by_small = make_row(entity="tests.SmallRef", object_id=str(small.pk), action="create", detail={"info": "old"})
        self.assertEqual(self.row(by_uuid)["record_name"], "By uuid")
        self.assertEqual(self.row(by_small)["record_name"], "Small")

    def test_ids_that_do_not_fit_the_key_never_break_the_page(self):
        Folder.objects.create(name="Real")
        for entity, object_id in (
            ("tests.Folder", "abc"),
            ("tests.Folder", "9" * 30),
            ("tests.Folder", "-"),
            ("tests.Folder", "1.5"),
            ("tests.Folder", "(1, 2)"),
            ("tests.SmallRef", "70000"),
            ("tests.UuidRef", "zz"),
            ("tests.UuidRef", "12"),
            ("contenttypes.ContentType", "x"),
            ("not a label", "1"),
            ("a.b.c", "1"),
        ):
            make_row(entity=entity, object_id=object_id, action="create", detail={"info": "Kept"})
        with patch.object(PageNumberPagination, "page_size", 100):
            rows = self.rows()
        self.assertEqual(rows[-1]["record_name"], "Real")
        self.assertEqual({row["record_name"] for row in rows[:-1]}, {"Kept", None})

    def test_a_failing_query_breaks_neither_the_page_nor_the_transaction(self):
        Folder.objects.create(name="Saved")
        log = self.last()
        with patch.object(Folder._meta, "db_table", "tests_no_such_table"), self.assertLogs(NAMES_LOGGER, "WARNING"):
            self.assertEqual(self.row(log)["record_name"], "Saved")
        # Inside the transaction of the test: on PostgreSQL only a savepoint keeps it usable.
        self.assertEqual(Tag.objects.count(), 0)


class DeletedNameTests(NamesTestCase):
    def deleted(self, record):
        pk = record.pk
        record.delete()
        return pk, self.last(action="delete")

    def person(self, **fields):
        return Person.objects.create(**{"name": "Mario Rossi", "email": "mario@example.com", **fields})

    def test_a_record_without_personal_data_shows_name_and_id(self):
        pk, log = self.deleted(Folder.objects.create(name="Archive"))
        self.assertEqual(self.named(log), ("Archive", f"Deletion · folder «Archive» (#{pk})"))
        self.assertEqual(self.named(log, "it"), ("Archive", f"Eliminazione · folder «Archive» (#{pk})"))
        self.assertEqual(log.summary, f"DELETE | 'Archive' (#{pk}) | Folder")

    def test_a_reused_id_never_names_the_deleted_row(self):
        _pk, folder_row = self.deleted(Folder.objects.create(pk=500, name="Old"))
        _pk, person_row = self.deleted(self.person(pk=500))
        Folder.objects.create(pk=500, name="New")
        self.person(pk=500, name="Luigi Verdi")
        self.assertEqual(self.named(folder_row), ("Old", "Deletion · folder «Old» (#500)"))
        self.assertEqual(self.named(person_row), (None, "Deletion · person #500"))

    def test_a_personal_record_whose_name_is_redacted_stays_an_id(self):
        pk, log = self.deleted(self.person())
        self.assertEqual(self.named(log), (None, f"Deletion · person #{pk}"))
        self.assertEqual(log.summary, f"DELETE | 'Person #{pk}' | Person")
        self.assertNotIn("Mario", str(self.row(log)))

    def test_a_name_made_of_fields_that_are_not_redacted(self):
        self.patched(Person, "gdpr_sensitive_fields", ["email"])
        pk, log = self.deleted(self.person())
        self.assertEqual(self.named(log), ("Mario Rossi", f"Deletion · person «Mario Rossi» (#{pk})"))
        self.assertEqual(log.summary, f"DELETE | 'Person #{pk}' | Person")
        self.assertNotIn("Mario", log.summary + log.detail["info"])

    def test_a_name_that_uses_a_redacted_field_in_any_way(self):
        self.patched(Person, "gdpr_sensitive_fields", ["email"])
        _pk, log = self.deleted(self.person())
        cases = {
            "f-string": lambda p: f"{p.name} <{p.email}>",
            "slicing": lambda p: f"{p.email[:1]} {p.name}",
            "upper": lambda p: p.email.upper(),
            "lower of a part": lambda p: p.email.split("@")[0].lower(),
            "conditional": lambda p: f"{p.name} ({p.email})" if p.email else p.name,
            "or": lambda p: p.email or p.name,
            "repr": lambda p: f"{p.name} {p.email!r}",
            "ascii": lambda p: f"{p.name} {ascii(p.email)}",
            "bytes": lambda p: f"{p.name} {p.email.encode()}",
            "the redaction text": lambda p: f"{p.name} [REDACTED]",
            "an error": lambda p: p.no_such_attribute,
            "empty": lambda p: "",
        }
        for case, text in cases.items():
            with self.subTest(case=case), patch.object(Person, "__str__", text):
                self.assertIsNone(self.row(log)["record_name"])
        with patch.object(Person, "__str__", lambda p: f"{p.name.upper()} #{p.pk}"):
            self.assertEqual(self.row(log)["record_name"], f"MARIO ROSSI #{log.object_id}")

    def test_fields_that_the_copy_does_not_have_or_that_became_personal(self):
        self.patched(Person, "gdpr_sensitive_fields", ["email"])
        _pk, log = self.deleted(self.person())
        self.assertEqual(self.row(log)["record_name"], "Mario Rossi")
        with patch.object(Person, "gdpr_sensitive_fields", ["name"]):
            self.assertIsNone(self.row(log)["record_name"])
        for data in ({"id": 1}, None, "text", [1]):
            Log.objects.filter(pk=log.pk).update(detail={**log.detail, "data": data})
            with self.subTest(data=data):
                self.assertIsNone(self.row(log)["record_name"])

    def test_a_record_whose_str_is_personal_has_no_name_once_deleted(self):
        self.patched(Folder, "gdpr_str_is_personal", True)
        pk, log = self.deleted(Folder.objects.create(name="Rossi S.n.c."))
        self.assertEqual(log.detail["data"]["name"], "Rossi S.n.c.")
        self.assertEqual(self.named(log), (None, f"Deletion · folder #{pk}"))

    def test_values_of_other_types_are_rebuilt_from_the_copy(self):
        self.patched(Document, "gdpr_sensitive_fields", ["notes"])
        document = Document.objects.create(title="Offer", status="sent")
        year = document.updated_at.year
        _pk, log = self.deleted(document)
        with patch.object(Document, "__str__", lambda d: f"{d.title} {d.updated_at:%Y} {d.get_status_display()}"):
            self.assertEqual(self.row(log)["record_name"], f"Offer {year} Sent")

    def test_a_deleted_record_never_queries(self):
        self.patched(Document, "gdpr_sensitive_fields", ["notes"])
        folder = Folder.objects.create(name="Clients")
        _pk, log = self.deleted(Document.objects.create(title="Offer", folder=folder))
        without, _rows = self.queries(action="delete")
        for related in ((), ("folder",)):
            with self.subTest(related=related):
                with patch.object(Document, "__str__", lambda d: d.folder.name):
                    with patch.object(Document, "log_name_related", related, create=True):
                        queries, rows = self.queries(action="delete")
                self.assertEqual((queries, [row["record_name"] for row in rows]), (without, [None]))


class RelationTests(NamesTestCase):
    def setUp(self):
        super().setUp()
        self.patched(Document, "__str__", lambda d: f"{d.title} ({d.folder.name})")
        self.folder = Folder.objects.create(name="Clients")
        for title in ("One", "Two"):
            Document.objects.create(title=title, folder=self.folder)
        Folder.objects.filter(pk=self.folder.pk).update(name="Customers")

    def names(self):
        return [row["record_name"] for row in self.rows(entity="tests.Document")]

    def test_a_declared_relation_is_read_with_the_records(self):
        with patch.object(Document, "__str__", lambda d: d.title):
            plain, _rows = self.queries(entity="tests.Document")
        self.patched(Document, "log_name_related", ("folder",))
        queries, rows = self.queries(entity="tests.Document")
        self.assertEqual([row["record_name"] for row in rows], ["Two (Customers)", "One (Customers)"])
        self.assertEqual(queries, plain)

    def test_an_undeclared_relation_gives_no_name_and_one_warning(self):
        with patch.object(Document, "__str__", lambda d: d.title):
            plain, _rows = self.queries(entity="tests.Document")
        with self.assertLogs(NAMES_LOGGER, "WARNING") as logs:
            queries, _rows = self.queries(entity="tests.Document")
            names = self.names()
        # The saved names, never the current one: no query for the relation.
        self.assertEqual(names, ["Two (Clients)", "One (Clients)"])
        self.assertEqual(queries, plain)
        self.assertEqual(len(logs.output), 1, logs.output)
        self.assertIn("tests.Document", logs.output[0])
        self.assertIn("log_name_related", logs.output[0])
        for secret in ("Clients", "Customers", "One", "Two"):
            self.assertNotIn(secret, logs.output[0])

    def test_a_str_that_hides_the_blocked_query_gives_no_name_either(self):
        def careful(document):
            try:
                return f"{document.title} {document.folder.name}"
            except Exception:
                return "partial"

        with patch.object(Document, "__str__", careful):
            self.assertEqual(self.names(), ["Two (Clients)", "One (Clients)"])

    def test_a_personal_model_with_an_undeclared_relation(self):
        self.patched(Document, "gdpr_sensitive_fields", ["notes"])
        self.assertEqual(self.names(), [None, None])

    def test_an_invalid_declaration_never_breaks_the_page(self):
        for related in (("nope",), ("title",), ("tags",), 5, (5,), "nope"):
            with self.subTest(related=related):
                with patch.object(Document, "log_name_related", related, create=True):
                    self.assertEqual(self.names(), ["Two (Clients)", "One (Clients)"])

    def test_one_relation_written_as_a_text(self):
        self.patched(Document, "log_name_related", "folder")
        self.assertEqual(self.names(), ["Two (Customers)", "One (Customers)"])


class QueryCountTests(NamesTestCase):
    def setUp(self):
        super().setUp()
        patcher = patch.object(PageNumberPagination, "page_size", 500)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_one_query_per_model_whatever_the_rows(self):
        Document.objects.create(title="One")
        one, _rows = self.queries()
        for number in range(49):
            Document.objects.create(title=f"Doc {number}")
        fifty, rows = self.queries()
        self.assertEqual((fifty, len(rows)), (one, 50))
        self.assertEqual(rows[0]["record_name"], "Doc 48")

    def test_each_model_adds_the_same_queries(self):
        Document.objects.create(title="One")
        one_model, _rows = self.queries()
        Folder.objects.create(name="F")
        two_models, _rows = self.queries()
        Person.objects.create(name="P")
        three_models, _rows = self.queries()
        self.assertGreater(two_models, one_model)
        self.assertEqual(three_models - two_models, two_models - one_model)
        for number in range(10):
            Document.objects.create(title=f"Doc {number}")
            Folder.objects.create(name=f"F{number}")
            Person.objects.create(name=f"P{number}")
        many, rows = self.queries()
        self.assertEqual((many, len(rows)), (three_models, 33))

    def test_a_subclass_like_the_one_of_a_site(self):
        class SiteLogSerializer(LogSerializer):
            user = serializers.SerializerMethodField()
            type_display = serializers.SerializerMethodField()

            class Meta(LogSerializer.Meta):
                fields = [*LogSerializer.Meta.fields, "user"]
                read_only_fields = fields

            def get_user(self, obj):
                return obj.created_by_name or None

            def get_type_display(self, obj):
                return "custom"

        class SiteLogViewSet(LogViewSet):
            serializer_class = SiteLogSerializer
            permission_classes = [AllowAny]

            def get_queryset(self):
                return Log.objects.select_related("created_by")

        for number in range(5):
            Document.objects.create(title=f"Doc {number}")
        package, _rows = self.queries()
        view = SiteLogViewSet.as_view({"get": "list"})
        with CaptureQueriesContext(connection) as queries, translation.override("en"):
            response = view(APIRequestFactory().get(URL))
            response.render()
        rows = response.data["results"]
        self.assertEqual(set(rows[0]), ROW_KEYS | {"user"})
        self.assertEqual([row["record_name"] for row in rows], [f"Doc {number}" for number in (4, 3, 2, 1, 0)])
        self.assertEqual(rows[0]["type_display"], "custom")
        # The same queries as the package, without the check of the forced password change of an anonymous.
        self.assertLessEqual(len(queries), package)
        serializer = SiteLogSerializer(Log.objects.first())
        with CaptureQueriesContext(connection) as single:
            self.assertEqual(serializer.data["record_name"], "Doc 4")
        self.assertEqual(sum("tests_document" in query["sql"] for query in single), 1)


class RowOutputTests(NamesTestCase):
    def test_the_keys_of_a_row_and_of_its_detail(self):
        Folder.objects.create(name="F")
        for row in (self.rows()[0], self.row(self.last())):
            self.assertEqual(set(row), ROW_KEYS)
            self.assertEqual(set(row["detail"]), DETAIL_KEYS)

    def test_the_readable_names_of_the_codes(self):
        Folder.objects.create(name="F")
        row = self.row(self.last())
        self.assertEqual(
            (row["domain_display"], row["object_display"], row["severity_display"], row["entity_display"]),
            ("tests", "folder", "Information", "folder"),
        )
        self.assertEqual(self.row(self.last(), "it")["severity_display"], "Info")
        for object_code, expected in (
            ("ML", "mail"),
            ("RQ", "request to a view without a table"),
            ("DB", "database writes"),
            ("LG", "log entry"),
            ("ZZ", "ZZ"),
            ("", ""),
        ):
            log = make_row(object_code=object_code, domain="ZZZ", severity="X", entity="")
            with self.subTest(object_code=object_code):
                row = self.row(log)
                self.assertEqual(row["object_display"], expected)
                self.assertEqual(
                    (row["domain_display"], row["severity_display"], row["entity_display"]), ("ZZZ", "X", "")
                )
        row = self.row(make_row(domain="", severity="", object_code="", entity=""))
        self.assertEqual((row["domain_display"], row["severity_display"]), ("", ""))

    @override_settings(FMC_LOG_SUBSYSTEMS={"XF": "Old xml files"})
    def test_an_area_of_the_project(self):
        self.assertEqual(self.row(make_row(object_code="XF"))["object_display"], "Old xml files")

    @skipIf(not translated("log area", "files"), "waiting for the .po: context 'log area'")
    def test_the_areas_in_italian(self):
        log = make_row(object_code="ML", entity="")
        self.assertEqual(self.row(log, "it")["object_display"], "posta")

    def test_log_codes_prints_the_areas_in_english(self):
        out = StringIO()
        with translation.override("it"):
            call_command("log_codes", stdout=out)
        for text in ("FL  files", "ML  mail", "AU  access", "EX  external services"):
            self.assertIn(text, out.getvalue())

    def test_the_author(self):
        anonymous, command = AnonymousUser(), "cleanup_old_logs"
        code = LogCode("TST", "ML", 4, "I")
        cases = (
            (lambda: log_context(user=self.staff), "user", "staff"),
            (lambda: log_context(user=anonymous), "anonymous", "Anonymous"),
            (lambda: log_context(command=command), "command", "Command: cleanup_old_logs"),
            (lambda: log_context(), "system", "System"),
        )
        for context, kind, display in cases:
            with context():
                log_event(code, "bulk", info="x")
            with self.subTest(kind=kind):
                row = self.row(self.last())
                self.assertEqual((row["author_kind"], row["author_display"]), (kind, display))

    def test_the_author_of_the_rows_written_before(self):
        for fields, expected in (
            ({"created_by": self.staff, "created_by_name": "staff"}, ("user", "staff")),
            ({"created_by_name": "gone"}, ("user", "gone")),
            ({}, ("system", "")),
        ):
            for detail in ({"info": "x"}, {"author_kind": "nobody"}, {"author_kind": ["user"]}, "text"):
                log = make_row(detail=detail, **fields)
                with self.subTest(fields=fields, detail=detail):
                    row = self.row(log)
                    self.assertEqual((row["author_kind"], row["author_display"]), expected)

    @skipIf(not translated("log author", "Anonymous"), "waiting for the .po: context 'log author'")
    def test_the_author_in_italian(self):
        for kind, name, expected in (
            ("anonymous", "anonymous", "Anonimo"),
            ("system", "system", "Sistema"),
            ("command", "import", "Comando: import"),
        ):
            log = make_row(created_by_name=name, detail={"author_kind": kind})
            with self.subTest(kind=kind):
                self.assertEqual(self.row(log, "it")["author_display"], expected)

    def test_changes_without_the_automatic_fields_with_the_labels_of_today(self):
        changes = [
            {"field": "title", "label": "Old label", "old": "a", "new": "b", "extra": 1},
            {"field": "updated_at", "label": "updated at", "old": "x", "new": "y"},
            {"field": "created_by", "old": 1, "new": 2},
            {"field": "created_by_name", "old": 1, "new": 2},
            {"field": "updated_by_id", "old": 1, "new": 2},
            {"field": "removed", "label": "Removed field", "old": 1, "new": 2},
            {"field": "unnamed", "old": None, "new": [1]},
        ]
        log = make_row(detail={"info": "A", "changes": changes})
        row = self.row(log)
        self.assertEqual(
            row["detail"]["changes"],
            [
                {"field": "title", "label": "Title", "old": "a", "new": "b"},
                {"field": "removed", "label": "Removed field", "old": 1, "new": 2},
                {"field": "unnamed", "label": "unnamed", "old": None, "new": [1]},
            ],
        )
        self.assertEqual(row["message"], "Edit · document «A» · title, removed field, unnamed")
        self.assertEqual(Log.objects.get(pk=log.pk).detail["changes"], changes)

    def test_changes_of_automatic_fields_only_are_null(self):
        log = make_row(detail={"info": "A", "changes": [{"field": "updated_at", "old": 1, "new": 2}]})
        row = self.row(log)
        self.assertIsNone(row["detail"]["changes"])
        self.assertEqual(row["message"], "Edit · document «A»")

    def test_the_label_of_a_reverse_relation_is_the_saved_one(self):
        change = {"field": "documents", "label": "Documents", "old": None, "new": [1]}
        log = make_row(entity="tests.Tag", action="m2m_add", detail={"info": "t", "changes": [change]})
        row = self.row(log)
        self.assertEqual(row["detail"]["changes"], [change])
        self.assertEqual(row["message"], "Edit · tag «t» · documents")

    def test_the_copy_of_a_deleted_record(self):
        document = Document.objects.create(title="Offer", created_by=self.staff, created_by_name="staff")
        document.delete()
        log = self.last()
        row = self.row(log)
        automatic = {"created_by", "created_by_name", "updated_at"}
        self.assertEqual(automatic - set(log.detail["data"]), set())
        self.assertEqual(set(row["detail"]["data"]), set(log.detail["data"]) - automatic)
        self.assertEqual(set(row["detail"]["data_labels"]), set(row["detail"]["data"]))
        labels = row["detail"]["data_labels"]
        self.assertEqual((labels["title"], labels["id"], labels["api_key"]), ("Title", "ID", "api key"))

    def test_data_without_a_model_field_or_without_anything(self):
        log = make_row(detail={"data": {"created": 2, "created_at": "x"}, "data_labels": {"created": "Created"}})
        detail = self.row(log)["detail"]
        self.assertEqual((detail["data"], detail["data_labels"]), ({"created": 2}, {"created": "Created"}))
        for data in (None, {}, {"updated_at": "x"}, "text", [1]):
            with self.subTest(data=data):
                detail = self.row(make_row(detail={"data": data}))["detail"]
                self.assertEqual((detail["data"], detail["data_labels"]), (None, {}))

    def test_only_the_keys_of_the_reasons(self):
        reasons = [{"field": "title", "label": "Title", "code": "required", "message": "m", "value": "secret"}, "x", {}]
        detail = self.row(make_row(detail={"reasons": reasons}))["detail"]
        self.assertEqual(detail["reasons"], [{"field": "title", "label": "Title", "code": "required", "message": "m"}])

    def test_malformed_rows(self):
        details = [
            "a text",
            [1, 2],
            5,
            {},
            {"info": 5, "changes": 7, "data": 3, "reasons": "r", "data_labels": "l", "action": 4},
            {"changes": [1, "x", None, {"field": 3}, {"field": ["a"]}, {}], "reasons": [1, None]},
            {"data": {"title": 1}, "data_labels": {"title": 5}},
        ]
        for detail in details:
            for action in ("create", "update", "delete", "rejected"):
                for entity in ("tests.Document", "tests.Person", "gone.Thing", ""):
                    make_row(entity=entity, action=action, detail=detail, code="TSTDC90W")
        with patch.object(PageNumberPagination, "page_size", 500):
            rows = self.rows()
        self.assertEqual(len(rows), len(details) * 16)
        for row in rows:
            self.assertEqual(set(row["detail"]), DETAIL_KEYS)
            self.assertIsInstance(row["detail"]["info"], str)
            self.assertIsInstance(row["detail"]["action"], str)
            for change in row["detail"]["changes"] or []:
                self.assertEqual(set(change), {"field", "label", "old", "new"})
                self.assertIsInstance(change["field"], str)
                self.assertIsInstance(change["label"], str)


class RefusedRowTests(NamesTestCase):
    def refuse(self, entity, object_id, reasons=None):
        code = reserved("TST", "FD", 92, REJECTION_MESSAGES[92])
        log_event(
            code,
            "rejected",
            entity=entity,
            object_id=object_id,
            info="400 DELETE ProtectedError",
            params={"method": "DELETE"},
            reasons=reasons,
        )
        return self.last()

    REASONS = [{"field": "entries", "label": "entries", "code": "protected", "count": 3}]

    def test_the_record_is_named(self):
        folder = Folder.objects.create(name="Contracts")
        log = self.refuse("tests.Folder", folder.pk, self.REASONS)
        sentence = "Deletion blocked by related records (DELETE) · folder «Contracts» · entries: 3"
        self.assertEqual(self.named(log), ("Contracts", sentence))
        self.assertEqual(
            self.named(log, "it")[1],
            "Eliminazione bloccata da record collegati (DELETE) · folder «Contracts» · entries: 3",
        )
        self.assertNotIn("Contracts", log.summary + str(log.detail))

    def test_without_a_name_the_id(self):
        log = self.refuse("tests.Folder", 999)
        self.assertEqual(self.named(log), (None, "Deletion blocked by related records (DELETE) · folder #999"))
        with translation.override("en"):
            self.assertEqual(describe_row(log), "Deletion blocked by related records (DELETE) · folder #999")

    def test_a_personal_record(self):
        person = Person.objects.create(name="Mario Rossi")
        log = self.refuse("tests.Person", person.pk)
        self.assertEqual(self.named(log)[1], "Deletion blocked by related records (DELETE) · person «Mario Rossi»")
        with translation.override("en"):
            self.assertEqual(describe_row(log), f"Deletion blocked by related records (DELETE) · person #{person.pk}")

    def test_without_an_id_no_record(self):
        log = self.refuse("tests.Folder", None, self.REASONS)
        self.assertEqual(self.named(log), (None, "Deletion blocked by related records (DELETE) · entries: 3"))


class RecordPlaceholderTests(NamesTestCase):
    REMINDER = LogCode("TST", "FD", 4, "I", message="Reminder for %(record)s")

    def test_the_record_of_the_row(self):
        folder = Folder.objects.create(name="Contracts")
        log_event(self.REMINDER, "bulk", instance=folder)
        self.assertEqual(self.named(self.last()), ("Contracts", "Reminder for «Contracts»"))
        log_event(self.REMINDER, "delete", instance=folder)
        self.assertEqual(self.row(self.last())["message"], f"Reminder for «Contracts» (#{folder.pk})")

    def test_a_personal_record_is_named_only_when_read(self):
        person = Person.objects.create(name="Mario Rossi")
        log_event(self.REMINDER, "bulk", instance=person)
        log = self.last()
        self.assertEqual(self.row(log)["message"], "Reminder for «Mario Rossi»")
        with translation.override("en"):
            self.assertEqual(describe_row(log), f"Reminder for #{person.pk}")
            self.assertEqual(describe_row(log, name="Given"), "Reminder for «Given»")
            self.assertEqual(describe_row(log, name=None), f"Reminder for #{person.pk}")
        self.assertNotIn("Mario", self.saved())

    def test_a_param_of_the_project_wins(self):
        folder = Folder.objects.create(name="Contracts")
        log_event(self.REMINDER, "bulk", instance=folder, params={"record": "n. 12"})
        self.assertEqual(self.row(self.last())["message"], "Reminder for n. 12")

    def test_a_row_without_a_record_falls_back(self):
        log_event(self.REMINDER, "bulk", info="Reminders sent")
        self.assertEqual(self.row(self.last())["message"], "Reminders sent")


class ChoicesTests(NamesTestCase):
    def choices(self, language="en"):
        with translation.override(language):
            response = self.api.get(CHOICES_URL)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def values(self, items):
        return {item["value"]: item["label"] for item in items}

    def test_who_reads(self):
        client = get_user_model().objects.create_user("client", password="x-long-password")
        self.api.force_authenticate(client)
        self.assertEqual(self.api.get(CHOICES_URL).status_code, 403)
        self.assertIn(APIClient().get(CHOICES_URL).status_code, (401, 403))

    @override_settings(FMC_LOG_SUBSYSTEMS={"XF": "xml files"})
    def test_the_vocabulary_and_the_values_of_the_rows(self):
        other = get_user_model().objects.create_user("other", password="x-long-password")
        get_user_model().objects.create_user("silent", password="x-long-password")
        make_row(domain="OLD", object_code="DB", severity="E", entity="gone.Thing")
        make_row(domain="TST", created_by=other, created_by_name="old name")
        make_row(domain="TST", created_by=self.staff, created_by_name="staff")
        make_row(domain="TST", created_by=self.staff, created_by_name="staff", entity="")
        data = self.choices()
        self.assertEqual(set(data), {"domains", "objects", "severities", "entities", "users"})
        self.assertEqual(self.values(data["domains"]), {"TST": "tests", "SYS": "system", "OLD": "OLD"})
        objects = self.values(data["objects"])
        self.assertEqual(
            (objects["DB"], objects["ML"], objects["XF"], objects["FD"], objects["LG"]),
            ("database writes", "mail", "xml files", "folder", "log entry"),
        )
        self.assertEqual(set(self.values(data["severities"])), {"I", "W", "E", "S", "F"})
        entities = self.values(data["entities"])
        self.assertEqual((entities["gone.Thing"], entities["tests.Person"]), ("gone.Thing", "person"))
        self.assertEqual(
            data["users"], [{"value": other.pk, "label": "other"}, {"value": self.staff.pk, "label": "staff"}]
        )
        for items in data.values():
            self.assertEqual([set(item) for item in items], [{"value", "label"}] * len(items))
            labels = [item["label"] for item in items]
            self.assertEqual(labels, sorted(labels, key=str.casefold))
            self.assertNotIn("none", [item["value"] for item in items])
            self.assertNotIn("", [item["value"] for item in items])
        self.assertEqual(self.values(self.choices("it")["severities"])["I"], "Info")

    def test_every_offered_severity_is_accepted_by_the_filter(self):
        make_row(domain="TST", severity="X")
        offered = self.values(self.choices()["severities"])
        self.assertEqual(set(offered), {"I", "W", "E", "S", "F"})
        for value in offered:
            with self.subTest(value=value):
                self.assertEqual(self.api.get(URL, {"severity": value}).status_code, 200)

    def test_a_constant_number_of_queries(self):
        def count():
            with CaptureQueriesContext(connection) as queries:
                self.choices()
            return len(queries)

        make_row(created_by=self.staff)
        few = count()
        for number in range(10):
            user = get_user_model().objects.create_user(f"user{number}", password="x-long-password")
            make_row(domain=f"D{number:02d}", object_code="DB", entity=f"gone.T{number}", created_by=user)
        self.assertEqual(count(), few)

    def test_a_site_overrides_one_list(self):
        class SiteLogViewSet(LogViewSet):
            permission_classes = [AllowAny]

            def get_user_choices(self):
                return [{"value": 1, "label": "someone"}]

        response = SiteLogViewSet.as_view({"get": "choices"})(APIRequestFactory().get(CHOICES_URL))
        self.assertEqual(response.data["users"], [{"value": 1, "label": "someone"}])
        self.assertIn("domains", response.data)

    def test_the_filter_by_an_old_value_still_works(self):
        log = make_row(object_code="DB")
        self.assertEqual([row["id"] for row in self.rows(object_code="DB")], [log.pk])
