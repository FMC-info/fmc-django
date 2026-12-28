"""Management of the users by the staff (AU13): the bases of fmc_django.auth.users on a test viewset.

Creation with a temporary password shown once and the change required; deactivation; deletion only
without traces, otherwise 409 `user_has_traces` that proposes the deactivation; hierarchy (AU06);
temporary password and unlock of the second factor.
"""

from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from fmc_django.auth import passwords, signals
from fmc_django.auth.models import BackupCode, PasswordChangeRequired
from fmc_django.auth.throttling import PasswordChangeThrottle
from fmc_django.auth.users import has_traces
from fmc_django.system.log.models import Log
from tests.models import Document, Folder

from .modes import EMAIL_LOGIN, LOGIN, username_login_only
from .test_temporary_password import NEW_PASSWORD, PASSWORD, make_user, stored_texts
from .test_views import Recorder
from .users_api import UserSerializer, UserViewSet

URL = "/api/manage/accounts/users/"
# The password of the staff who acts (every user of `make_user` has the same one).
OWN = {"current_password": PASSWORD}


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
            # The password of who acts, asked when the email changes.
            response = self.as_user(self.staff).patch(self.detail(self.plain), {**body, **OWN}, format="json")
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
            domain="SYS",
            object_code="US",
            code="SYSUS01I",
            severity="I",
            action="created",
            summary="x",
            created_by=self.staff,
            entity=get_user_model()._meta.label,
            object_id=str(user.pk),
        )
        passwords.set_temporary_password(user)
        BackupCode.objects.create(user=user, code_hash="0" * 64)
        self.assertFalse(has_traces(user))
        response = self.as_user(self.staff).delete(self.detail(user), OWN, format="json")
        self.assertEqual(response.status_code, 204)
        self.assertFalse(get_user_model().objects.filter(pk=user.pk).exists())

    def test_traces_answer_409_and_propose_the_deactivation(self):
        logged = make_user("logged")
        logged.last_login = timezone.now()
        logged.save()
        author = make_user("author")
        Log.objects.create(
            domain="SYS", object_code="US", code="SYSUS01I", severity="I", action="x", summary="x", created_by=author
        )
        owner = make_user("owner")
        Document.objects.create(title="Doc", created_by=owner)
        for user in (logged, author, owner):
            with self.subTest(user=user.get_username()):
                self.assertTrue(has_traces(user))
                response = self.as_user(self.staff).delete(self.detail(user), OWN, format="json")
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["code"], "user_has_traces")
                self.assertIn("deactivate", response.json()["detail"])
                self.assertTrue(get_user_model().objects.filter(pk=user.pk).exists())

    def test_hierarchy(self):
        for actor, target in ((self.staff, self.root), (self.staff, self.staff), (self.root, self.root)):
            with self.subTest(actor=actor.pk, target=target.pk):
                response = self.as_user(actor).delete(self.detail(target), OWN, format="json")
                self.assertEqual(response.status_code, 403)


class ResetPasswordTests(UsersApiTestCase):
    def url(self, user):
        return f"{self.detail(user)}reset-password/"

    def test_a_user_with_email_needs_the_confirmation(self):
        target = make_user("mario", email="m@example.it")
        recorder = Recorder(self, signals.temporary_password_issued)
        api = self.as_user(self.staff)
        first = api.post(self.url(target), OWN, format="json")
        self.assertEqual(first.status_code, 409)
        self.assertNotIn("temporary_password", first.json())
        confirmed = api.post(self.url(target), {"confirm": True, **OWN}, format="json")
        self.assertEqual(confirmed.status_code, 200)
        self.assertIn("no-store", confirmed["Cache-Control"])
        target.refresh_from_db()
        self.assertTrue(target.check_password(confirmed.json()["temporary_password"]))
        self.assertEqual(len(recorder.calls), 1)
        self.assertEqual(recorder.calls[0]["request"].path, self.url(target))

    @username_login_only
    def test_a_user_without_email_gets_it_at_once(self):
        target = make_user("luigi")
        response = self.as_user(self.staff).post(self.url(target), OWN, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(PasswordChangeRequired.objects.filter(user=target).exists())

    def test_hierarchy(self):
        other_root = make_user("other", is_staff=True, is_superuser=True)
        body = {"confirm": True, **OWN}
        self.assertEqual(self.as_user(self.staff).post(self.url(self.root), body).status_code, 403)
        self.assertEqual(self.as_user(self.staff).post(self.url(self.staff), body).status_code, 403)
        self.assertEqual(self.as_user(self.root).post(self.url(self.root), body).status_code, 403)
        self.assertEqual(self.as_user(self.root).post(self.url(other_root), body).status_code, 200)


class OwnPasswordTests(UsersApiTestCase):
    """Deletion and temporary password ask the password of the staff who acts: a stolen session is not enough."""

    def setUp(self):
        super().setUp()
        self.target = make_user("mario", email="m@example.it")
        self.reset = f"{self.detail(self.target)}reset-password/"

    def assert_nothing_changed(self):
        self.assertTrue(get_user_model().objects.get(pk=self.target.pk).check_password(PASSWORD))
        self.assertFalse(PasswordChangeRequired.objects.filter(user=self.target).exists())

    def test_without_the_right_password_nothing_happens(self):
        api = self.as_user(self.staff)
        issued = Recorder(self, signals.temporary_password_issued)
        notice = Recorder(self, signals.password_changed)
        for body in ({}, {"current_password": ""}, {"current_password": NEW_PASSWORD}):
            with self.subTest(body=body):
                deletion = api.delete(self.detail(self.target), body, format="json")
                reset = api.post(self.reset, {"confirm": True, **body}, format="json")
                for response in (deletion, reset):
                    self.assertEqual(response.status_code, 400, response.content)
                    self.assertEqual(list(response.json()), ["current_password"])
                self.assert_nothing_changed()
        self.assertEqual((issued.calls, notice.calls), ([], []))

    def test_the_password_is_the_one_of_who_acts_not_of_the_target(self):
        self.target.set_password(NEW_PASSWORD)
        self.target.save()
        api = self.as_user(self.staff)
        body = {"current_password": NEW_PASSWORD, "confirm": True}
        self.assertEqual(api.delete(self.detail(self.target), body, format="json").status_code, 400)
        self.assertEqual(api.post(self.reset, body, format="json").status_code, 400)

    def test_the_last_resort_is_asked_only_after_the_password(self):
        api = self.as_user(self.staff)
        self.assertEqual(api.post(self.reset, {}, format="json").status_code, 400)
        response = api.post(self.reset, {"current_password": PASSWORD}, format="json")
        self.assertEqual(response.status_code, 409)
        self.assert_nothing_changed()

    def test_the_attempts_are_limited_per_staff_member(self):
        with mock.patch.object(PasswordChangeThrottle, "THROTTLE_RATES", {"password_change": "2/min"}):
            api = self.as_user(self.staff)
            wrong = {"current_password": NEW_PASSWORD}
            self.assertEqual(api.delete(self.detail(self.target), wrong, format="json").status_code, 400)
            self.assertEqual(api.post(self.reset, wrong, format="json").status_code, 400)
            # One counter for both, so even the right password waits.
            right = {"current_password": PASSWORD, "confirm": True}
            self.assertEqual(api.delete(self.detail(self.target), right, format="json").status_code, 429)
            self.assertEqual(api.post(self.reset, right, format="json").status_code, 429)
            self.assertEqual(api.get(URL).status_code, 200)
            self.assertEqual(self.as_user(self.root).post(self.reset, right, format="json").status_code, 200)

    def test_only_a_wrong_password_uses_up_the_limit(self):
        with mock.patch.object(PasswordChangeThrottle, "THROTTLE_RATES", {"password_change": "1/min"}):
            api = self.as_user(self.staff)
            # The right password: the question of the last resort, resets, deletions, a refused action.
            self.assertEqual(api.post(self.reset, OWN, format="json").status_code, 409)
            right = {"confirm": True, **OWN}
            self.assertEqual(api.post(self.reset, right, format="json").status_code, 200)
            self.assertEqual(api.post(self.reset, right, format="json").status_code, 200)
            for name in ("fresh1", "fresh2"):
                self.assertEqual(api.delete(self.detail(make_user(name)), OWN, format="json").status_code, 204)
            self.assertEqual(api.delete(self.detail(self.root), OWN, format="json").status_code, 403)
            self.assertEqual(api.post(self.reset, {"confirm": True}, format="json").status_code, 400)
            # The first wrong password takes the only slot.
            self.assertEqual(api.post(self.reset, {"current_password": NEW_PASSWORD}, format="json").status_code, 400)
            self.assertEqual(api.post(self.reset, right, format="json").status_code, 429)


class EmailChangeTests(UsersApiTestCase):
    """The email receives the recovery link: changing the one of another user asks the password of who acts."""

    def setUp(self):
        super().setUp()
        self.target = make_user("mario", email="mario@example.it")
        self.api = self.as_user(self.staff)

    def patch(self, body, target=None):
        return self.api.patch(self.detail(target or self.target), body, format="json")

    def put(self, body):
        """The whole form as the frontend sends it back, with the fields of `body` changed."""
        whole = self.api.get(self.detail(self.target)).json()
        whole.pop("last_login")
        return self.api.put(self.detail(self.target), {**whole, **body}, format="json")

    def email_of(self, user):
        return get_user_model().objects.get(pk=user.pk).email

    def test_without_the_right_password_nothing_happens(self):
        notice = Recorder(self, signals.email_changed)
        for send in (self.patch, self.put):
            for password in ({}, {"current_password": ""}, {"current_password": NEW_PASSWORD}):
                with self.subTest(method=send.__name__, password=password):
                    response = send({"email": "thief@example.it", "is_active": False, **password})
                    self.assertEqual(response.status_code, 400, response.content)
                    self.assertEqual(list(response.json()), ["current_password"])
                    self.assertEqual(self.email_of(self.target), "mario@example.it")
                    self.assertTrue(get_user_model().objects.get(pk=self.target.pk).is_active)
        self.assertEqual(notice.calls, [])

    def test_with_the_password_the_email_changes(self):
        for send, email in ((self.patch, "one@example.it"), (self.put, "two@example.it")):
            with self.subTest(method=send.__name__):
                response = send({"email": email, **OWN})
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(self.email_of(self.target), email)
                self.assertNotIn("current_password", response.json())

    @username_login_only
    def test_adding_and_removing_an_email_ask_it_too(self):
        without = make_user("luigi")
        for target, email, saved in ((without, "luigi@example.it", "luigi@example.it"), (self.target, "", None)):
            with self.subTest(email=email):
                before = self.email_of(target)
                self.assertEqual(list(self.patch({"email": email}, target).json()), ["current_password"])
                self.assertEqual(self.email_of(target), before)
                self.assertEqual(self.patch({"email": email, **OWN}, target).status_code, 200)
                self.assertEqual(self.email_of(target), saved)

    @username_login_only
    def test_no_email_before_and_after_asks_nothing(self):
        without = make_user("luigi")
        for email in ("", None):
            with self.subTest(email=email):
                self.assertEqual(self.patch({"email": email, "is_active": False}, without).status_code, 200)

    def test_the_same_email_asks_nothing(self):
        notice = Recorder(self, signals.email_changed)
        for email in ("mario@example.it", "MARIO@Example.IT", " mario@example.it "):
            for send in (self.patch, self.put):
                with self.subTest(email=email, method=send.__name__):
                    self.assertEqual(send({"email": email}).status_code, 200)
        # A wrong password next to an email that does not change is not looked at.
        self.assertEqual(self.patch({"email": "mario@example.it", "current_password": "x"}).status_code, 200)
        self.assertEqual(self.patch({"is_active": False}).status_code, 200)
        self.assertEqual(notice.calls, [])

    def test_an_email_saved_with_capitals_is_the_same(self):
        get_user_model().objects.filter(pk=self.target.pk).update(email="Mario@Example.it")
        self.assertEqual(self.patch({"email": "mario@example.it"}).status_code, 200)

    def test_the_password_is_the_one_of_who_acts_not_of_the_target(self):
        self.target.set_password(NEW_PASSWORD)
        self.target.save()
        response = self.patch({"email": "new@example.it", "current_password": NEW_PASSWORD})
        self.assertEqual(list(response.json()), ["current_password"])

    def test_the_decision_is_taken_on_the_locked_row(self):
        original = UserViewSet.get_object

        def read_then_change(view):
            user = original(view)
            get_user_model().objects.filter(pk=user.pk).update(email="changed@example.it")
            return user

        # The body carries the email read by the view, that another request has replaced meanwhile.
        with mock.patch.object(UserViewSet, "get_object", autospec=True, side_effect=read_then_change):
            response = self.patch({"email": "mario@example.it"})
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(list(response.json()), ["current_password"])
        self.assertEqual(self.email_of(self.target), "changed@example.it")

    def test_a_missing_permission_answers_403_without_spending_guesses(self):
        wrong = {"email": "new@example.it", "current_password": NEW_PASSWORD}
        with mock.patch.object(PasswordChangeThrottle, "THROTTLE_RATES", {"password_change": "1/min"}):
            for body in ({"email": "new@example.it"}, wrong, {"email": "new@example.it", **OWN}):
                self.assertEqual(self.patch(body, self.root).status_code, 403)
            self.assertEqual(self.patch({**wrong, "is_staff": True}).status_code, 403)
            self.assertEqual(self.patch({"email": "new@example.it", **OWN}).status_code, 200)
        self.assertNotEqual(self.email_of(self.root), "new@example.it")

    def test_a_refused_email_is_told_before_the_password(self):
        with mock.patch.object(PasswordChangeThrottle, "THROTTLE_RATES", {"password_change": "1/min"}):
            for email in ("not an email", self.taken_email()):
                with self.subTest(email=email):
                    response = self.patch({"email": email, "current_password": NEW_PASSWORD})
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(list(response.json()), ["email"])
            self.assertEqual(self.patch({"email": "new@example.it", **OWN}).status_code, 200)

    def taken_email(self):
        return make_user("luigi", email="luigi@example.it").email

    def test_on_oneself_the_email_stays_refused(self):
        response = self.patch({"email": "new@example.it", **OWN}, self.staff)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["email"])

    def test_only_wrong_passwords_use_up_the_limit_shared_with_the_deletion(self):
        wrong = {"current_password": NEW_PASSWORD}
        with mock.patch.object(PasswordChangeThrottle, "THROTTLE_RATES", {"password_change": "2/min"}):
            for number in range(3):
                self.assertEqual(self.patch({"email": f"n{number}@example.it", **OWN}).status_code, 200)
                self.assertEqual(self.patch({"email": "other@example.it"}).status_code, 400)
            self.assertEqual(self.patch({"email": "other@example.it", **wrong}).status_code, 400)
            self.assertEqual(self.api.delete(self.detail(self.target), wrong, format="json").status_code, 400)
            blocked = self.patch({"email": "other@example.it", **OWN})
            self.assertEqual(blocked.status_code, 429)
            self.assertIn("Retry-After", blocked)
            self.assertEqual(self.api.delete(self.detail(self.target), OWN, format="json").status_code, 429)
            # The edits that do not ask the password keep working.
            self.assertEqual(self.patch({"is_active": False}).status_code, 200)
        self.assertEqual(self.email_of(self.target), "n2@example.it")

    def test_the_password_never_reaches_the_fields_or_the_database(self):
        saved = []
        original = UserSerializer.update

        def spy(serializer, instance, validated_data):
            saved.append(dict(validated_data))
            return original(serializer, instance, validated_data)

        with mock.patch.object(UserSerializer, "update", autospec=True, side_effect=spy):
            self.assertEqual(self.patch({"email": "x@example.it", "current_password": NEW_PASSWORD}).status_code, 400)
            self.assertEqual(self.patch({"email": "new@example.it", **OWN}).status_code, 200)
        self.assertEqual(saved, [{"email": "new@example.it"}])
        for text in stored_texts():
            self.assertNotIn(PASSWORD, text)
            self.assertNotIn(NEW_PASSWORD, text)

    def test_options_describe_the_form_as_before(self):
        for url in (URL, self.detail(self.target)):
            with self.subTest(url=url):
                response = self.api.options(url)
                self.assertEqual(response.status_code, 200)
                (fields,) = response.json()["actions"].values()
                self.assertIn("email", fields)
                self.assertNotIn("current_password", fields)

    def test_the_creation_asks_nothing(self):
        body = {**new_user_data("nuovo"), "email": "nuovo@example.it"}
        self.assertEqual(self.api.post(URL, body, format="json").status_code, 201)


class EmailChangedNoticeTests(TransactionTestCase):
    """`email_changed` lets the project tell the old address: after the commit, with who did it."""

    def setUp(self):
        cache.clear()
        self.staff = make_user("staff", is_staff=True)
        self.api = APIClient()
        self.api.force_authenticate(self.staff)

    def change(self, target, email):
        return self.api.patch(f"{URL}{target.pk}/", {"email": email, **OWN}, format="json")

    def connect(self, receiver):
        signals.email_changed.connect(receiver)
        self.addCleanup(signals.email_changed.disconnect, receiver)

    def test_sent_after_the_commit_with_the_old_address(self):
        target, in_transaction = make_user("mario", email="m@example.it"), []

        def receive(sender, **kwargs):
            in_transaction.append(connection.in_atomic_block)

        self.connect(receive)
        recorder = Recorder(self, signals.email_changed)
        self.assertEqual(self.change(target, "New@Example.it").status_code, 200)
        self.assertEqual(in_transaction, [False])
        (call,) = recorder.calls
        self.assertEqual(set(call), {"signal", "user", "old_email", "actor", "lang", "protocol"})
        self.assertEqual((call["user"], call["user"].email), (target, "new@example.it"))
        self.assertEqual((call["old_email"], call["actor"]), ("m@example.it", self.staff))
        self.assertEqual(call["protocol"], "http")
        self.assertNotIn(PASSWORD, repr(call))

    @username_login_only
    def test_an_added_email_has_no_old_address_and_a_removed_one_has_it(self):
        target = make_user("luigi")
        recorder = Recorder(self, signals.email_changed)
        self.assertEqual(self.change(target, "l@example.it").status_code, 200)
        self.assertEqual(self.change(target, "").status_code, 200)
        self.assertEqual([call["old_email"] for call in recorder.calls], [None, "l@example.it"])
        self.assertIsNone(recorder.calls[1]["user"].email)

    def test_a_failing_mail_does_not_undo_the_change(self):
        target = make_user("mario", email="m@example.it")

        def fail(sender, **kwargs):
            raise RuntimeError("mail down")

        self.connect(fail)
        self.assertEqual(self.change(target, "new@example.it").status_code, 200)
        self.assertEqual(get_user_model().objects.get(pk=target.pk).email, "new@example.it")

    def test_the_slow_hash_runs_outside_the_transaction(self):
        target, in_transaction = make_user("mario", email="m@example.it"), []
        model = get_user_model()
        original = model.check_password

        def spy(user, password):
            in_transaction.append(connection.in_atomic_block)
            return original(user, password)

        with mock.patch.object(model, "check_password", autospec=True, side_effect=spy):
            self.assertEqual(self.change(target, "new@example.it").status_code, 200)
        self.assertEqual(in_transaction, [False])


class ResetNoticeTests(TransactionTestCase):
    """A user with an email is told that the staff reset the password: `password_changed`, never with the password."""

    def setUp(self):
        cache.clear()
        self.api = APIClient()
        self.api.force_authenticate(make_user("staff", is_staff=True))

    def reset(self, target):
        body = {"confirm": True, "current_password": PASSWORD}
        return self.api.post(f"{URL}{target.pk}/reset-password/", body, format="json")

    def connect(self, receiver):
        signals.password_changed.connect(receiver)
        self.addCleanup(signals.password_changed.disconnect, receiver)

    def test_sent_after_the_commit_without_the_password(self):
        target, in_transaction = make_user("mario", email="m@example.it"), []

        def receive(sender, **kwargs):
            in_transaction.append(connection.in_atomic_block)

        self.connect(receive)
        recorder = Recorder(self, signals.password_changed)
        response = self.reset(target)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(in_transaction, [False])
        call = recorder.calls[0]
        self.assertEqual(call["user"], target)
        self.assertIs(call["by_staff"], True)
        self.assertEqual(call["protocol"], "http")
        self.assertIn("lang", call)
        self.assertNotIn(response.json()["temporary_password"], repr(call))

    def test_a_failing_mail_does_not_undo_the_reset(self):
        target = make_user("mario", email="m@example.it")

        def fail(sender, **kwargs):
            raise RuntimeError("mail down")

        self.connect(fail)
        response = self.reset(target)
        self.assertEqual(response.status_code, 200)
        stored = get_user_model().objects.get(pk=target.pk)
        self.assertTrue(stored.check_password(response.json()["temporary_password"]))

    @username_login_only
    def test_no_notice_without_an_email(self):
        recorder = Recorder(self, signals.password_changed)
        self.assertEqual(self.reset(make_user("luigi")).status_code, 200)
        self.assertEqual(recorder.calls, [])

    def test_no_notice_for_a_new_user(self):
        recorder = Recorder(self, signals.password_changed)
        self.assertEqual(self.api.post(URL, new_user_data("nuovo"), format="json").status_code, 201)
        self.assertEqual(recorder.calls, [])


class MfaResetTests(UsersApiTestCase):
    def url(self, user):
        return f"{self.detail(user)}mfa-reset/"

    def test_the_staff_unlocks_with_the_hierarchy(self):
        BackupCode.objects.create(user=self.plain, code_hash="1" * 64)
        recorder = Recorder(self, signals.mfa_reset)
        self.assertEqual(self.as_user(self.staff).post(self.url(self.plain), OWN, format="json").status_code, 204)
        self.assertFalse(BackupCode.objects.filter(user=self.plain).exists())
        self.assertEqual((recorder.calls[0]["actor"], recorder.calls[0]["user"]), (self.staff, self.plain))
        self.assertEqual(self.as_user(self.staff).post(self.url(self.root), OWN, format="json").status_code, 403)
        self.assertEqual(self.as_user(self.staff).post(self.url(self.staff), OWN, format="json").status_code, 403)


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
