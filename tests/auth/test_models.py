"""Base of the user (AU07, AU08) and hierarchy helpers (AU06)."""

from types import SimpleNamespace

from django.db import IntegrityError
from django.test import TestCase
from django.utils import translation
from django.utils.translation import gettext as _

from fmc_django.auth.hierarchy import can_grant_superuser, can_manage, is_self
from tests.models import EmailUser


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


class TranslationTests(TestCase):
    def test_italian_catalog_of_the_app_is_found(self):
        # Il .mo viaggia nel pacchetto (package-data): senza, i nomi tornerebbero in inglese.
        with translation.override("it"):
            help_text = str(EmailUser._meta.get_field("is_staff").help_text)
            self.assertEqual(help_text, "Permette l'accesso all'interfaccia di amministrazione.")
            self.assertEqual(str(EmailUser._meta.verbose_name_plural), "Utenti")
            self.assertEqual(str(_("Authentication")), "Autenticazione")
            self.assertEqual(str(_("Invalid email or password.")), "Email o password non corretti.")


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
