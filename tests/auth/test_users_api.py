"""Management of the users by the staff (AU13): the bases of fmc_django.auth.users on a test viewset.

Creation with a temporary password shown once and the change required; deactivation; deletion only
without traces, otherwise 409 `user_has_traces` that proposes the deactivation; hierarchy (AU06);
temporary password and unlock of the second factor.
"""

from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from fmc_django.auth import passwords, signals
from fmc_django.auth.models import BackupCode, PasswordChangeRequired
from fmc_django.auth.users import has_traces
from fmc_django.system.log.models import Log
from tests.models import Document, Folder

from .modes import EMAIL_LOGIN, LOGIN, username_login_only
from .test_temporary_password import make_user, stored_texts
from .test_views import Recorder
from .users_api import UserViewSet

URL = "/api/manage/accounts/users/"


def new_user_data(name, **extra):
    """Body of a creation: the login field and, with the username login, the optional email."""
    data = {LOGIN: f"{name}@example.it" if EMAIL_LOGIN else name, **extra}
    return data


class UsersApiTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.root = make_user("root", is_staff=True, is_superuser=True)
        self.staff = make_user("staff", is_staff=True)
        self.plain = make_user("plain")
        self.api = APIClient()

    def as_user(self, user):
        self.api.force_authenticate(user)
        return self.api

    def detail(self, user):
        return f"{URL}{user.pk}/"


class PermissionTests(UsersApiTestCase):
    def test_staff_only(self):
        self.assertEqual(APIClient().get(URL).status_code, 403)
        self.assertEqual(self.as_user(self.plain).get(URL).status_code, 403)
        self.assertEqual(self.as_user(self.staff).get(URL).status_code, 200)

    def test_the_password_is_never_a_field(self):
        body = self.as_user(self.staff).get(self.detail(self.plain)).json()
        self.assertNotIn("password", body)
        created = self.as_user(self.root).post(URL, {**new_user_data("nuovo"), "password": "Chosen-by-staff-1"})
        self.assertEqual(created.status_code, 201)
        user = get_user_model().objects.get(pk=created.json()["id"])
        self.assertFalse(user.check_password("Chosen-by-staff-1"))


class CreationTests(UsersApiTestCase):
    def test_a_new_user_gets_a_temporary_password_once(self):
        response = self.as_user(self.staff).post(URL, new_user_data("nuovo"), format="json")
        self.assertEqual(response.status_code, 201)
        self.assertIn("no-store", response["Cache-Control"])
        password = response.json()["temporary_password"]
        user = get_user_model().objects.get(pk=response.json()["id"])
        self.assertTrue(user.check_password(password))
        self.assertTrue(passwords.requires_password_change(user))
        self.assertTrue(all(password not in text for text in stored_texts()))
        # Letto dopo, l'utente non porta più la password.
        self.assertNotIn("temporary_password", self.as_user(self.staff).get(self.detail(user)).json())

    def test_the_creation_goes_through_perform_create(self):
        # Un progetto ridefinisce perform_create (es. per l'autore): la base non lo deve saltare.
        with mock.patch.object(
            UserViewSet, "perform_create", autospec=True, side_effect=lambda view, serializer: serializer.save()
        ) as perform_create:
            response = self.as_user(self.staff).post(URL, new_user_data("nuovo"), format="json")
        self.assertEqual(response.status_code, 201)
        perform_create.assert_called_once()
        self.assertIn("temporary_password", response.json())

    @username_login_only
    def test_the_email_is_optional_and_unique_without_capitals(self):
        api = self.as_user(self.staff)
        without = api.post(URL, {"username": "senza", "email": ""}, format="json")
        self.assertEqual(without.status_code, 201)
        self.assertIsNone(without.json()["email"])
        also_without = api.post(URL, {"username": "senza2"}, format="json")
        self.assertEqual(also_without.status_code, 201)
        first = api.post(URL, {"username": "con", "email": "Con@Example.it"}, format="json")
        self.assertEqual(first.json()["email"], "con@example.it")
        twin = api.post(URL, {"username": "con2", "email": "CON@example.it"}, format="json")
        self.assertEqual(twin.status_code, 400)
        self.assertIn("email", twin.json())

    def test_staff_cannot_create_staff_or_superusers(self):
        api = self.as_user(self.staff)
        for flags in ({"is_staff": True}, {"is_superuser": True}):
            with self.subTest(flags=flags):
                self.assertEqual(api.post(URL, {**new_user_data("x"), **flags}, format="json").status_code, 403)
        self.assertEqual(
            self.as_user(self.root).post(URL, {**new_user_data("y"), "is_staff": True}, format="json").status_code,
            201,
        )


class UpdateTests(UsersApiTestCase):
    def test_deactivation(self):
        response = self.as_user(self.staff).patch(self.detail(self.plain), {"is_active": False}, format="json")
        self.assertEqual(response.status_code, 200)
        self.plain.refresh_from_db()
        self.assertFalse(self.plain.is_active)

    def test_hierarchy(self):
        staff, root = self.as_user(self.staff), None
        self.assertEqual(staff.patch(self.detail(self.root), {"is_active": False}, format="json").status_code, 403)
        self.assertEqual(staff.patch(self.detail(self.staff), {"is_active": False}, format="json").status_code, 403)
        self.assertEqual(staff.patch(self.detail(self.plain), {"is_staff": True}, format="json").status_code, 403)
        self.assertEqual(staff.patch(self.detail(self.plain), {"is_superuser": True}, format="json").status_code, 403)
        root = self.as_user(self.root)
        self.assertEqual(root.patch(self.detail(self.root), {"is_active": False}, format="json").status_code, 403)
        self.assertEqual(root.patch(self.detail(self.root), {"is_superuser": False}, format="json").status_code, 403)
        self.assertEqual(root.patch(self.detail(self.plain), {"is_staff": True}, format="json").status_code, 200)

    def test_a_form_sending_back_the_same_values_passes(self):
        api = self.as_user(self.staff)
        body = api.get(self.detail(self.staff)).json()
        body.pop("last_login", None)
        self.assertEqual(api.put(self.detail(self.staff), body, format="json").status_code, 200)

    def test_nobody_changes_their_own_login_or_email_here(self):
        api = self.as_user(self.staff)
        response = api.patch(self.detail(self.staff), {LOGIN: "other@example.it"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn(LOGIN, response.json())

    def patch_spying_on_save(self, body):
        """PATCH `body` on the plain user and return the `update_fields` of each save of that user."""
        model = get_user_model()
        original = model.save
        with mock.patch.object(model, "save", autospec=True, side_effect=original) as save:
            response = self.as_user(self.staff).patch(self.detail(self.plain), body, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        return [call.kwargs.get("update_fields") for call in save.call_args_list if call.args[0].pk == self.plain.pk]

    def test_the_edit_saves_only_the_fields_of_the_body(self):
        for body in ({"is_active": False}, {"email": "nuova@example.it"}):
            with self.subTest(body=body):
                saved = self.patch_spying_on_save(body)
                self.assertEqual(len(saved), 1, saved)
                self.assertIsNotNone(saved[0], "the edit saved every field of the row")
                self.assertEqual(set(saved[0]), set(body))
                self.plain.refresh_from_db()
                self.assertEqual(self.plain.email, body.get("email", self.plain.email))

    def test_a_field_changed_meanwhile_is_not_written_back(self):
        model = get_user_model()
        original = UserViewSet.get_object

        def read_then_change(view):
            user = original(view)
            # Un altro processo cambia la riga fra la lettura e il salvataggio.
            model.objects.filter(pk=user.pk).update(is_staff=True, email="changed@example.it")
            return user

        with mock.patch.object(UserViewSet, "get_object", autospec=True, side_effect=read_then_change):
            response = self.as_user(self.staff).patch(self.detail(self.plain), {"is_active": False}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.plain.refresh_from_db()
        self.assertFalse(self.plain.is_active)
        self.assertTrue(self.plain.is_staff, "the edit wrote back the old value of a field it did not change")
        self.assertEqual(self.plain.email, "changed@example.it")


@username_login_only
class UsernameCaseTests(UsersApiTestCase):
    """The username is unique without capitals: a clash is a 400 on the field, never an IntegrityError."""

    def test_creating_a_case_variant_is_refused(self):
        make_user("mario")
        before = get_user_model().objects.count()
        response = self.as_user(self.staff).post(URL, {"username": "MARIO"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("username", response.json())
        self.assertEqual(get_user_model().objects.count(), before)

    def test_renaming_to_a_case_variant_is_refused(self):
        make_user("mario")
        response = self.as_user(self.staff).patch(self.detail(self.plain), {"username": "Mario"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("username", response.json())
        self.plain.refresh_from_db()
        self.assertEqual(self.plain.username, "plain")


class DeletionTests(UsersApiTestCase):
    def test_a_user_without_traces_is_deleted(self):
        user = make_user("fresh")
        # Le righe dello staff sul suo account e le tabelle del pacchetto non contano.
        Log.objects.create(
            service="SYS",
            subsystem="US",
            code="SYSUS01I",
            type="I",
            action="created",
            summary="x",
            created_by=self.staff,
            entity=get_user_model()._meta.label,
            object_id=str(user.pk),
        )
        passwords.set_temporary_password(user)
        BackupCode.objects.create(user=user, code_hash="0" * 64)
        self.assertFalse(has_traces(user))
        response = self.as_user(self.staff).delete(self.detail(user))
        self.assertEqual(response.status_code, 204)
        self.assertFalse(get_user_model().objects.filter(pk=user.pk).exists())

    def test_traces_answer_409_and_propose_the_deactivation(self):
        logged = make_user("logged")
        logged.last_login = timezone.now()
        logged.save()
        author = make_user("author")
        Log.objects.create(
            service="SYS", subsystem="US", code="SYSUS01I", type="I", action="x", summary="x", created_by=author
        )
        owner = make_user("owner")
        Document.objects.create(title="Doc", created_by=owner)
        for user in (logged, author, owner):
            with self.subTest(user=user.get_username()):
                self.assertTrue(has_traces(user))
                response = self.as_user(self.staff).delete(self.detail(user))
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["code"], "user_has_traces")
                self.assertIn("deactivate", response.json()["detail"])
                self.assertTrue(get_user_model().objects.filter(pk=user.pk).exists())

    def test_hierarchy(self):
        self.assertEqual(self.as_user(self.staff).delete(self.detail(self.root)).status_code, 403)
        self.assertEqual(self.as_user(self.staff).delete(self.detail(self.staff)).status_code, 403)
        self.assertEqual(self.as_user(self.root).delete(self.detail(self.root)).status_code, 403)


class ResetPasswordTests(UsersApiTestCase):
    def url(self, user):
        return f"{self.detail(user)}reset-password/"

    def test_a_user_with_email_needs_the_confirmation(self):
        target = make_user("mario", email="m@example.it")
        recorder = Recorder(self, signals.temporary_password_issued)
        api = self.as_user(self.staff)
        first = api.post(self.url(target), {}, format="json")
        self.assertEqual(first.status_code, 409)
        self.assertNotIn("temporary_password", first.json())
        confirmed = api.post(self.url(target), {"confirm": True}, format="json")
        self.assertEqual(confirmed.status_code, 200)
        self.assertIn("no-store", confirmed["Cache-Control"])
        target.refresh_from_db()
        self.assertTrue(target.check_password(confirmed.json()["temporary_password"]))
        self.assertEqual(len(recorder.calls), 1)
        self.assertEqual(recorder.calls[0]["request"].path, self.url(target))

    @username_login_only
    def test_a_user_without_email_gets_it_at_once(self):
        target = make_user("luigi")
        response = self.as_user(self.staff).post(self.url(target), {}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(PasswordChangeRequired.objects.filter(user=target).exists())

    def test_hierarchy(self):
        other_root = make_user("other", is_staff=True, is_superuser=True)
        self.assertEqual(self.as_user(self.staff).post(self.url(self.root), {"confirm": True}).status_code, 403)
        self.assertEqual(self.as_user(self.staff).post(self.url(self.staff), {"confirm": True}).status_code, 403)
        self.assertEqual(self.as_user(self.root).post(self.url(self.root), {"confirm": True}).status_code, 403)
        self.assertEqual(self.as_user(self.root).post(self.url(other_root), {"confirm": True}).status_code, 200)


class MfaResetTests(UsersApiTestCase):
    def url(self, user):
        return f"{self.detail(user)}mfa-reset/"

    def test_the_staff_unlocks_with_the_hierarchy(self):
        BackupCode.objects.create(user=self.plain, code_hash="1" * 64)
        recorder = Recorder(self, signals.mfa_reset)
        self.assertEqual(self.as_user(self.staff).post(self.url(self.plain)).status_code, 204)
        self.assertFalse(BackupCode.objects.filter(user=self.plain).exists())
        self.assertEqual((recorder.calls[0]["actor"], recorder.calls[0]["user"]), (self.staff, self.plain))
        self.assertEqual(self.as_user(self.staff).post(self.url(self.root)).status_code, 403)
        self.assertEqual(self.as_user(self.staff).post(self.url(self.staff)).status_code, 403)


class TracesTests(TestCase):
    def test_a_link_from_any_model_counts(self):
        user = make_user("mario")
        self.assertFalse(has_traces(user))
        Folder.objects.create(name="nothing to do with the user")
        self.assertFalse(has_traces(user))
        Document.objects.create(title="Doc", created_by=user)
        self.assertTrue(has_traces(user))

    def test_a_project_can_ignore_its_models(self):
        user = make_user("mario")
        Document.objects.create(title="Doc", created_by=user)
        self.assertFalse(has_traces(user, ignore=(Document,)))
