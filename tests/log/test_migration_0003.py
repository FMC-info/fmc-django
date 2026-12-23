"""fmc_log.0003 renames fields, never columns: rows, indexes and the writers of 0001 survive (L19, P11)."""

import warnings
from datetime import UTC, datetime
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection, migrations
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, skipUnlessDBFeature

from fmc_django.system.log.models import Log

BEFORE = "0002_db_comments"
AFTER = "0003_new_field_names"
TABLE = "fmc_log_log"
OLD_COMMENTS = {
    "subsystem": "Technical area, two letters, such as DB for the database.",
    "code": "Full code of the event: domain, subsystem, number and severity.",
    "created_by_name": "Login name of the author, kept after the user is deleted.",
}


def migrate(target=None):
    """Bring fmc_log to `target`; without it every app goes back to its latest migration."""
    executor = MigrationExecutor(connection)
    targets = [("fmc_log", target)] if target else executor.loader.graph.leaf_nodes()
    executor.migrate(targets)


def historical_log(migration):
    """The Log model as a data migration of a site sees it at that point (its RunPython `apps`)."""
    loader = MigrationExecutor(connection).loader
    return loader.project_state(("fmc_log", migration)).apps.get_model("fmc_log", "Log")


def raw_rows():
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT * FROM {TABLE} ORDER BY id")
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def indexes():
    with connection.cursor() as cursor:
        constraints = connection.introspection.get_constraints(cursor, TABLE)
    return {name: tuple(item["columns"]) for name, item in constraints.items() if item["index"]}


def column_comments():
    with connection.cursor() as cursor:
        return {column.name: column.comment for column in connection.introspection.get_table_description(cursor, TABLE)}


class MigrationTestCase(TransactionTestCase):
    def setUp(self):
        # Anche se il test fallisce a metà, il database resta all'ultima migrazione.
        self.addCleanup(migrate)


class RenameFieldsMigrationTests(MigrationTestCase):
    def test_rows_keep_every_value_forward_back_and_forward(self):
        user = get_user_model().objects.create_user("staff", password="x-long-password")
        migrate(BEFORE)
        old_model = historical_log(BEFORE)
        old_model.objects.create(
            service="CRM",
            subsystem="ML",
            code="CRMML04E",
            type="E",
            entity="tests.Document",
            object_id="7",
            action="error",
            summary="ERROR | 'x'\nsecond line",
            detail={"info": "x", "changes": [{"field": "title", "old": "a", "new": "b"}]},
            created_by_id=user.pk,
            created_by_name="staff",
            created_at=datetime(2025, 3, 4, 5, 6, 7, 123456, tzinfo=UTC),
        )
        old_model.objects.create(service="ACC", subsystem="DB", code="ACCDB01I", type="I", action="create")
        rows, before_indexes = raw_rows(), indexes()
        self.assertEqual([row["service"] for row in rows], ["CRM", "ACC"])

        for target in (AFTER, BEFORE, AFTER):
            with self.subTest(target=target):
                migrate(target)
                self.assertEqual(raw_rows(), rows)
                self.assertEqual(indexes(), before_indexes)

        first, second = Log.objects.order_by("id")
        self.assertEqual(
            (first.domain, first.object_code, first.severity, first.code, first.entity, first.object_id),
            ("CRM", "ML", "E", "CRMML04E", "tests.Document", "7"),
        )
        self.assertEqual((first.action, first.summary), ("error", "ERROR | 'x'\nsecond line"))
        self.assertEqual(first.detail["changes"], [{"field": "title", "old": "a", "new": "b"}])
        self.assertEqual((first.created_by_id, first.created_by_name), (user.pk, "staff"))
        self.assertEqual(first.created_at, datetime(2025, 3, 4, 5, 6, 7, 123456, tzinfo=UTC))
        self.assertEqual((second.domain, second.object_code, second.severity), ("ACC", "DB", "I"))

    @skipUnlessDBFeature("supports_comments")
    def test_comments_follow_the_migration(self):
        migrate(BEFORE)
        self.assertEqual({name: column_comments()[name] for name in OLD_COMMENTS}, OLD_COMMENTS)
        migrate(AFTER)
        self.assertEqual(
            {name: column_comments()[name] for name in OLD_COMMENTS},
            {
                "subsystem": Log._meta.get_field("object_code").db_comment,
                "code": Log._meta.get_field("code").db_comment,
                "created_by_name": Log._meta.get_field("created_by_name").db_comment,
            },
        )

    def test_the_model_of_0001_still_writes_with_the_database_at_0003(self):
        migrate()
        # La copia dei log di un sito dipende solo da 0001: scrive con i nomi di allora.
        old_model = historical_log("0001_initial")
        self.assertIn("service", {field.name for field in old_model._meta.fields})
        old_model.objects.create(
            service="CMP", subsystem="DB", code="CMPDB02W", type="W", action="delete", summary="DELETE | 'x'"
        )
        row = Log.objects.get()
        self.assertEqual(
            (row.domain, row.object_code, row.severity, row.code, row.action, row.summary),
            ("CMP", "DB", "W", "CMPDB02W", "delete", "DELETE | 'x'"),
        )

    def test_a_copy_that_runs_with_0003_applied_still_writes_the_old_names(self):
        """A RunPython gets the state of every applied migration, not the one of its dependencies: a site that goes
        back and forward over its copy runs it with 0003 in the state."""
        migrate()
        old_names = {"service": "CMP", "subsystem": "DB", "type": "W", "code": "CMPDB02W", "action": "legacy"}
        seen = []

        def copy(apps, schema_editor):
            log = apps.get_model("fmc_log", "Log")
            log.objects.bulk_create([log(**old_names, summary="one")])
            row = log.objects.create(**old_names, summary="two")
            row.service = "REG"
            row.save()
            seen.extend((row.service, row.subsystem, row.type) for row in log.objects.order_by("pk"))

        class Copy(migrations.Migration):
            operations = [migrations.RunPython(copy, copy)]

        executor = MigrationExecutor(connection)
        state = executor._create_project_state(with_applied_migrations=True)
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            with connection.schema_editor(atomic=True) as editor:
                Copy("0001_copy", "tests").apply(state, editor)
        self.assertEqual(seen, [("CMP", "DB", "W"), ("REG", "DB", "W")])
        self.assertEqual(
            list(Log.objects.order_by("pk").values_list("domain", "object_code", "severity", "summary")),
            [("CMP", "DB", "W", "one"), ("REG", "DB", "W", "two")],
        )


class RenameFieldsSqlTests(MigrationTestCase):
    def statements(self, **options):
        out = StringIO()
        call_command("sqlmigrate", "fmc_log", "0003", stdout=out, no_color=True, **options)
        lines = [line.strip() for line in out.getvalue().splitlines()]
        return [line for line in lines if line and not line.startswith("--") and line not in ("BEGIN;", "COMMIT;")]

    def test_only_comments_reach_the_database_in_both_directions(self):
        for backwards in (False, True):
            with self.subTest(backwards=backwards):
                statements = self.statements(backwards=backwards)
                if connection.vendor != "postgresql":
                    self.assertEqual(statements, [])
                    continue
                self.assertEqual(len(statements), len(OLD_COMMENTS), statements)
                for statement in statements:
                    self.assertTrue(statement.startswith("COMMENT ON COLUMN "), statement)

    def test_no_change_is_left_for_makemigrations(self):
        out = StringIO()
        call_command("makemigrations", "fmc_log", check=True, dry_run=True, stdout=out)
        self.assertIn("No changes detected", out.getvalue())
