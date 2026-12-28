"""Every table and column of the package describes itself in the database (D62)."""

from io import StringIO

from django.apps import apps
from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.models import PermissionsMixin
from django.core.management import call_command
from django.db import connection
from django.test import TestCase, skipUnlessDBFeature

from fmc_django.auth.models import AbstractEmailUser, AbstractUsernameUser

PACKAGE_APPS = ("fmc_auth", "fmc_log", "fmc_mail", "fmc_settings")
# The users of the tests add nothing to the two bases: what they miss, every project misses.
USER_APPS = ("email_app", "username_app")


def package_models():
    return [model for label in PACKAGE_APPS + USER_APPS for model in apps.get_app_config(label).get_models()]


def described_columns(model):
    """Columns that need a comment: all but the automatic id, which Django declares by itself."""
    return [field for field in model._meta.local_concrete_fields if field.name != "id"]


class DatabaseCommentTests(TestCase):
    def test_every_table_and_column_has_a_comment(self):
        missing = [model._meta.db_table for model in package_models() if not model._meta.db_table_comment]
        missing += [
            f"{model._meta.db_table}.{field.column}"
            for model in package_models()
            for field in described_columns(model)
            if not field.db_comment
        ]
        self.assertEqual(missing, [])

    def test_the_comments_are_short_plain_sentences(self):
        texts = [model._meta.db_table_comment for model in package_models()]
        texts += [field.db_comment for model in package_models() for field in described_columns(model)]
        for text in filter(None, texts):
            with self.subTest(text=text):
                self.assertTrue(text.isascii())
                self.assertTrue(text.endswith("."))
                self.assertLessEqual(len(text), 120)

    def test_the_bases_do_not_touch_the_fields_of_django(self):
        # password, last_login and is_superuser belong to Django: only the copies of the bases are described.
        for base in (AbstractBaseUser, PermissionsMixin):
            for field in base._meta.local_concrete_fields:
                self.assertIsNone(field.db_comment, field.name)
        for base in (AbstractEmailUser, AbstractUsernameUser):
            for name in ("password", "last_login", "is_superuser"):
                self.assertTrue(base._meta.get_field(name).db_comment, name)

    def test_no_migration_is_missing(self):
        out = StringIO()
        call_command("makemigrations", *PACKAGE_APPS, *USER_APPS, "tests", check=True, dry_run=True, stdout=out)
        self.assertIn("No changes detected", out.getvalue())

    @skipUnlessDBFeature("supports_comments")
    def test_the_comments_are_in_the_database(self):
        # The migrations wrote them: what the models declare is what COMMENT ON left in PostgreSQL.
        with connection.cursor() as cursor:
            tables = {table.name: table.comment for table in connection.introspection.get_table_list(cursor)}
            for model in package_models():
                table = model._meta.db_table
                self.assertEqual(tables[table], model._meta.db_table_comment)
                columns = {
                    column.name: column.comment
                    for column in connection.introspection.get_table_description(cursor, table)
                }
                for field in described_columns(model):
                    self.assertEqual(columns[field.column], field.db_comment, f"{table}.{field.column}")
