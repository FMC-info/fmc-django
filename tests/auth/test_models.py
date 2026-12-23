"""Bases of the user (AU07, AU08) and hierarchy helpers (AU06)."""

from io import StringIO
from types import SimpleNamespace

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.db.models.functions import Lower
from django.test import TestCase
from django.utils import translation
from django.utils.translation import gettext as _

from fmc_django.auth.hierarchy import can_grant_superuser, can_manage, is_self
from fmc_django.auth.models import AbstractEmailUser, AbstractUsernameUser, EmailUserManager, UsernameUserManager
from tests.models import EmailUser
from tests.username_app.models import User as UsernameUser

PASSWORD = "x-long-password-1"


class EmailUserTests(TestCase):
    def test_email_is_stored_in_lower_case(self):
        user = EmailUser.objects.create_user(" Mario.Rossi@Example.IT ", "x-long-password-1")
        self.assertEqual(user.email, "mario.rossi@example.it")
        user.email = "OTHER@Example.it"
        user.save()
        user.refresh_from_db()
        self.assertEqual(user.email, "other@example.it")

    def test_natural_key_ignores_case(self):
        user = EmailUser.objects.create_user("a@example.it", "x-long-password-1")
        self.assertEqual(EmailUser.objects.get_by_natural_key("A@EXAMPLE.it"), user)

    def test_case_variant_is_refused_by_the_database(self):
        EmailUser.objects.create_user("a@example.it", "x-long-password-1")
        # update() salta save(): resta solo il vincolo su Lower('email').
        other = EmailUser.objects.create_user("b@example.it", "x-long-password-1")
        with self.assertRaises(IntegrityError):
            EmailUser.objects.filter(pk=other.pk).update(email="A@example.it")

    def test_create_user_without_email_fails(self):
        with self.assertRaises(ValueError):
            EmailUser.objects.create_user("", "x-long-password-1")

    def test_create_superuser_sets_the_flags(self):
        user = EmailUser.objects.create_superuser("root@example.it", "x-long-password-1")
        self.assertTrue(user.is_staff)
        self.assertTrue(user.is_superuser)

    def test_constraint_name_uses_app_and_class(self):
        names = [c.name for c in EmailUser._meta.constraints]
        self.assertEqual(names, ["tests_emailuser_email_ci_unique"])


class AbstractEmailUserFrozenTests(TestCase):
    """The email base is the one of website_fmcinfo: fields, Meta, manager and constraint as in 0.6.0.

    Only the database comments (D62) are new: they are left out here and checked in test_db_comments.
    """

    def test_fields_are_those_of_0_6_0(self):
        fields = {f.name: f.deconstruct()[1:] for f in AbstractEmailUser._meta.local_fields}
        for _path, _args, options in fields.values():
            options.pop("db_comment")
        self.assertEqual(
            fields["email"],
            (
                "django.db.models.EmailField",
                [],
                {
                    "verbose_name": "Email",
                    "max_length": 100,
                    "unique": True,
                    "help_text": "Email address used for login. Must be unique.",
                },
            ),
        )
        self.assertEqual(
            fields["is_staff"],
            (
                "django.db.models.BooleanField",
                [],
                {"verbose_name": "Staff", "default": False, "help_text": "Grants access to the admin interface."},
            ),
        )
        self.assertEqual(
            fields["is_active"],
            (
                "django.db.models.BooleanField",
                [],
                {"verbose_name": "Active", "default": True, "help_text": "Inactive users cannot log in."},
            ),
        )
        self.assertEqual(list(fields), ["password", "last_login", "is_superuser", "email", "is_staff", "is_active"])
        self.assertEqual([f.name for f in AbstractEmailUser._meta.local_many_to_many], ["groups", "user_permissions"])

    def test_meta_manager_and_login_fields_are_those_of_0_6_0(self):
        attrs = dict(AbstractEmailUser._meta.original_attrs)
        constraints = attrs.pop("constraints")
        attrs.pop("db_table_comment")
        self.assertEqual(
            attrs, {"verbose_name": "User", "verbose_name_plural": "Users", "ordering": ["email"], "abstract": True}
        )
        self.assertEqual(
            [c.deconstruct() for c in constraints],
            [
                (
                    "django.db.models.UniqueConstraint",
                    (Lower("email"),),
                    {"name": "%(app_label)s_%(class)s_email_ci_unique"},
                )
            ],
        )
        self.assertIs(type(AbstractEmailUser._meta.managers[0]), EmailUserManager)
        self.assertEqual(
            (AbstractEmailUser.USERNAME_FIELD, AbstractEmailUser.EMAIL_FIELD, AbstractEmailUser.REQUIRED_FIELDS),
            ("email", "email", []),
        )

    def test_the_users_of_the_tests_need_no_migration(self):
        # Una base cambiata farebbe nascere una migrazione nei progetti: qui la vedrebbe makemigrations.
        out = StringIO()
        call_command("makemigrations", "tests", "email_app", "username_app", check=True, dry_run=True, stdout=out)
        self.assertIn("No changes detected", out.getvalue())


class UsernameUserTests(TestCase):
    """Base with the username login (AU08): optional email, unique without capitals when present."""

    def test_login_fields_and_meta(self):
        self.assertEqual(
            (UsernameUser.USERNAME_FIELD, UsernameUser.EMAIL_FIELD, UsernameUser.REQUIRED_FIELDS),
            ("username", "email", []),
        )
        self.assertEqual(UsernameUser._meta.ordering, ["username"])
        self.assertEqual(
            [c.name for c in UsernameUser._meta.constraints],
            ["username_app_user_email_ci_unique", "username_app_user_username_ci_unique"],
        )
        self.assertIs(type(AbstractUsernameUser._meta.managers[0]), UsernameUserManager)
        email = UsernameUser._meta.get_field("email")
        self.assertEqual((email.max_length, email.null, email.blank, email.unique), (100, True, True, True))
        username = UsernameUser._meta.get_field("username")
        self.assertEqual((username.max_length, username.unique), (150, True))

    def test_the_email_is_optional_and_empty_means_none(self):
        first = UsernameUser.objects.create_user("mario", password=PASSWORD)
        second = UsernameUser.objects.create_user("luigi", email="  ", password=PASSWORD)
        self.assertIsNone(first.email)
        self.assertIsNone(second.email)
        second.email = ""
        second.save()
        second.refresh_from_db()
        self.assertIsNone(second.email)

    def test_the_email_is_stored_in_lower_case(self):
        user = UsernameUser.objects.create_user("mario", email=" Mario.Rossi@Example.IT ", password=PASSWORD)
        self.assertEqual(user.email, "mario.rossi@example.it")
        user.email = "OTHER@Example.it"
        user.save()
        user.refresh_from_db()
        self.assertEqual(user.email, "other@example.it")

    def test_a_case_variant_of_the_email_is_refused_by_the_database(self):
        UsernameUser.objects.create_user("mario", email="a@example.it", password=PASSWORD)
        other = UsernameUser.objects.create_user("luigi", email="b@example.it", password=PASSWORD)
        # update() salta save(): resta solo il vincolo su Lower('email').
        with self.assertRaises(IntegrityError), transaction.atomic():
            UsernameUser.objects.filter(pk=other.pk).update(email="A@example.it")

    def test_the_username_is_unique(self):
        UsernameUser.objects.create_user("mario", password=PASSWORD)
        with self.assertRaises(IntegrityError), transaction.atomic():
            UsernameUser.objects.create_user("mario", password=PASSWORD)

    def test_a_case_variant_of_the_username_is_refused_by_the_database(self):
        UsernameUser.objects.create_user("Mario", password=PASSWORD)
        with self.assertRaises(IntegrityError), transaction.atomic():
            UsernameUser.objects.create_user("mario", password=PASSWORD)
        other = UsernameUser.objects.create_user("luigi", password=PASSWORD)
        # update() salta save(): resta solo il vincolo su Lower('username').
        with self.assertRaises(IntegrityError), transaction.atomic():
            UsernameUser.objects.filter(pk=other.pk).update(username="MARIO")
        self.assertEqual(UsernameUser.objects.count(), 2)

    def test_the_username_is_stored_as_written(self):
        UsernameUser.objects.create_user("Mario", password=PASSWORD)
        self.assertEqual(UsernameUser.objects.get().username, "Mario")

    def test_the_username_is_normalized_nfkc(self):
        # "ｍ" a larghezza piena diventa "m": due nomi che si leggono uguali non sono due account.
        user = UsernameUser.objects.create_user("\uff4dario", password=PASSWORD)
        self.assertEqual(user.username, "mario")
        user.username = "\uff4duigi"
        user.save()
        user.refresh_from_db()
        self.assertEqual(user.username, "muigi")

    def test_the_username_validator_refuses_spaces(self):
        user = UsernameUser(username="mario rossi")
        user.set_password(PASSWORD)
        with self.assertRaises(ValidationError) as caught:
            user.full_clean()
        self.assertIn("username", caught.exception.message_dict)

    def test_the_natural_key_is_the_username(self):
        user = UsernameUser.objects.create_user("mario", email="m@example.it", password=PASSWORD)
        self.assertEqual(UsernameUser.objects.get_by_natural_key("mario"), user)
        # Il nome utente non distingue le maiuscole, come l'email; l'email non è una chiave di accesso.
        self.assertEqual(UsernameUser.objects.get_by_natural_key("MARIO"), user)
        with self.assertRaises(UsernameUser.DoesNotExist):
            UsernameUser.objects.get_by_natural_key("m@example.it")

    def test_the_natural_key_finds_the_name_written_with_capitals(self):
        user = UsernameUser.objects.create_user("Mario", password=PASSWORD)
        self.assertEqual(UsernameUser.objects.get_by_natural_key("MARIO"), user)
        self.assertEqual(UsernameUser.objects.get_by_natural_key("mario").username, "Mario")

    def test_create_user_without_username_fails(self):
        with self.assertRaises(ValueError):
            UsernameUser.objects.create_user("", password=PASSWORD)

    def test_create_superuser_sets_the_flags(self):
        user = UsernameUser.objects.create_superuser("root", password=PASSWORD)
        self.assertTrue(user.is_staff)
        self.assertTrue(user.is_superuser)
        self.assertIsNone(user.email)

    def test_the_name_is_the_username(self):
        self.assertEqual(str(UsernameUser(username="mario", email="m@example.it")), "mario")


class TranslationTests(TestCase):
    def test_italian_catalog_of_the_app_is_found(self):
        # Il .mo viaggia nel pacchetto (package-data): senza, i nomi tornerebbero in inglese.
        with translation.override("it"):
            help_text = str(EmailUser._meta.get_field("is_staff").help_text)
            self.assertEqual(help_text, "Permette l'accesso all'interfaccia di amministrazione.")
            self.assertEqual(str(EmailUser._meta.verbose_name_plural), "Utenti")
            self.assertEqual(str(_("Authentication")), "Autenticazione")
            self.assertEqual(str(_("Invalid email or password.")), "Email o password non corretti.")

    def test_the_texts_of_the_username_login_and_of_the_temporary_password_are_translated(self):
        with translation.override("it"):
            self.assertEqual(str(_("Invalid username or password.")), "Nome utente o password non corretti.")
            self.assertEqual(
                str(_("Change the temporary password before going on.")),
                "Cambia la password provvisoria prima di continuare.",
            )
            self.assertEqual(
                str(_("Temporary password given to user %(record)s")) % {"record": "#7"},
                "Password provvisoria data all'utente #7",
            )
            # Testi di AbstractUser: la traduzione è quella del catalogo di Django.
            self.assertEqual(str(UsernameUser._meta.get_field("username").verbose_name), "nome utente")


class HierarchyTests(TestCase):
    def user(self, pk, superuser=False):
        return SimpleNamespace(pk=pk, is_superuser=superuser)

    def test_only_a_superuser_manages_a_superuser(self):
        root, staff = self.user(1, True), self.user(2)
        self.assertTrue(can_manage(root, self.user(3, True)))
        self.assertFalse(can_manage(staff, self.user(3, True)))
        self.assertTrue(can_manage(staff, self.user(3)))

    def test_only_a_superuser_grants_superuser(self):
        self.assertTrue(can_grant_superuser(self.user(1, True)))
        self.assertFalse(can_grant_superuser(self.user(2)))

    def test_is_self(self):
        self.assertTrue(is_self(self.user(1), self.user(1)))
        self.assertFalse(is_self(self.user(1), self.user(2)))
        self.assertFalse(is_self(self.user(None), self.user(None)))
