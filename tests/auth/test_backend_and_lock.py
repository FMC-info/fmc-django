"""Backend of the package (order, chain, async) and the locked row of the users viewset.

- `fmc_auth.W004`: the backend of the package must be the first of AUTHENTICATION_BACKENDS (or a subclass of it),
  not only present: behind the one of Django it never decides.
- Expiry of the temporary password: with `[package, Django]` the package stops the chain, so the backend of Django
  after it cannot accept the expired password; `aauthenticate` and `aget_user` work and apply the expiry.
- `UserManageViewSetBase.lock_object`: the row is locked by id on the users table (PostgreSQL refuses FOR UPDATE with
  GROUP BY), then read again from the `get_queryset()` of the project, whose annotations stay on the object and whose
  filters decide whether the user is one of those the project shows.
"""

from datetime import timedelta
from unittest import mock

from asgiref.sync import async_to_sync
from django.contrib.auth import aauthenticate, aget_user, authenticate, get_user_model, login
from django.contrib.auth.backends import BaseBackend
from django.contrib.auth.models import Group
from django.contrib.sessions.backends.db import SessionStore
from django.core.cache import cache
from django.core.checks import run_checks
from django.core.exceptions import PermissionDenied
from django.db.models import Count, QuerySet
from django.http import Http404
from django.test import RequestFactory, TestCase, override_settings
from django.urls import include, path
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import NotFound
from rest_framework.routers import SimpleRouter
from rest_framework.test import APIClient

from fmc_django.auth import passwords, signals
from fmc_django.auth.backends import ModelBackend as PackageBackend
from fmc_django.auth.models import BackupCode, PasswordChangeRequired
from tests.auth.users_api import UserSerializer, UserViewSet
from tests.urls import urlpatterns as test_urlpatterns

from .modes import EMAIL_LOGIN, LOGIN

User = get_user_model()

PASSWORD = "x-long-password-1"
PACKAGE_BACKEND = "fmc_django.auth.backends.ModelBackend"
DJANGO_BACKEND = "django.contrib.auth.backends.ModelBackend"
CHILD_BACKEND = f"{__name__}.ChildBackend"
RECORDING_BACKEND = f"{__name__}.RecordingBackend"
W004 = "fmc_auth.W004"


def make_user(name, **extra):
    """A user of the run; with the email login the login is `<name>@example.it`."""
    if EMAIL_LOGIN:
        return User.objects.create_user(f"{name}@example.it", password=PASSWORD, **extra)
    return User.objects.create_user(name, password=PASSWORD, **extra)


def credentials(user, password=PASSWORD):
    return {LOGIN: user.get_username(), "password": password}


class ChildBackend(PackageBackend):
    """A backend of a project that extends the one of the package."""


class RecordingBackend(BaseBackend):
    """A backend after the others that records every attempt that reaches it and accepts nobody."""

    calls = []

    def authenticate(self, request, **kwargs):
        type(self).calls.append(kwargs)
        return None


def warned(backends):
    with override_settings(AUTHENTICATION_BACKENDS=backends):
        return [message.id for message in run_checks()]


# --- fmc_auth.W004: the backend of the package decides only from the first place ----------------------------------


class BackendOrderCheckTests(TestCase):
    def test_django_before_the_package_warns(self):
        ids = warned([DJANGO_BACKEND, PACKAGE_BACKEND])
        self.assertEqual(ids.count(W004), 1, "the backend of the package behind that of Django does not warn")

    def test_the_package_alone_or_before_django_does_not_warn(self):
        for backends in ([PACKAGE_BACKEND], [PACKAGE_BACKEND, DJANGO_BACKEND]):
            with self.subTest(backends=backends):
                self.assertNotIn(W004, warned(backends))

    def test_a_subclass_in_the_first_place_does_not_warn(self):
        self.assertNotIn(W004, warned([CHILD_BACKEND, DJANGO_BACKEND]))

    def test_a_subclass_in_the_second_place_warns(self):
        self.assertIn(W004, warned([DJANGO_BACKEND, CHILD_BACKEND]))

    def test_another_backend_of_the_project_before_the_package_warns(self):
        self.assertIn(W004, warned([RECORDING_BACKEND, PACKAGE_BACKEND]))

    def test_without_the_package_it_still_warns(self):
        self.assertIn(W004, warned([DJANGO_BACKEND]))
        self.assertIn(W004, warned([]))


# --- Expiry: the package stops the chain -------------------------------------------------------------------------


@override_settings(PASSWORD_RESET_TIMEOUT=60)
class ExpiryBackendTestCase(TestCase):
    def setUp(self):
        cache.clear()
        RecordingBackend.calls = []
        self.root = make_user("root", is_staff=True, is_superuser=True)
        self.target = make_user("mario")
        self.temporary = passwords.issue_temporary_password(self.root, self.target, confirmed=True)
        self.plain = make_user("plain")

    def age(self, seconds):
        created = timezone.now() - timedelta(seconds=seconds)
        PasswordChangeRequired.objects.filter(user=self.target).update(created_at=created)

    def temporary_credentials(self):
        return credentials(self.target, self.temporary)


@override_settings(AUTHENTICATION_BACKENDS=[PACKAGE_BACKEND, DJANGO_BACKEND])
class ExpiryChainTests(ExpiryBackendTestCase):
    def test_an_expired_temporary_password_is_refused_even_with_the_backend_of_django_after(self):
        self.age(61)
        self.assertIsNone(authenticate(None, **self.temporary_credentials()))

    def test_a_temporary_password_not_yet_expired_enters(self):
        self.age(59)
        self.assertEqual(authenticate(None, **self.temporary_credentials()), self.target)

    def test_a_plain_user_enters(self):
        self.assertEqual(authenticate(None, **credentials(self.plain)), self.plain)

    def test_the_backend_itself_says_no_to_the_expired_one_by_stopping_the_chain(self):
        self.age(61)
        with self.assertRaises(PermissionDenied):
            PackageBackend().authenticate(None, **self.temporary_credentials())

    def test_the_backend_does_not_stop_the_chain_for_a_plain_user_with_a_wrong_password(self):
        self.assertIsNone(PackageBackend().authenticate(None, **credentials(self.plain, "wrong-password-123")))

    def test_the_login_api_answers_400_and_not_an_error_for_the_expired_one(self):
        self.age(61)
        client = APIClient(raise_request_exception=False)
        self.assertEqual(client.post("/api/auth/login/", self.temporary_credentials(), format="json").status_code, 400)

    def test_the_login_api_lets_the_temporary_password_in_before_the_expiry(self):
        self.age(59)
        client = APIClient(raise_request_exception=False)
        self.assertEqual(client.post("/api/auth/login/", self.temporary_credentials(), format="json").status_code, 204)


@override_settings(AUTHENTICATION_BACKENDS=[PACKAGE_BACKEND, RECORDING_BACKEND])
class ExpiryChainStopTests(ExpiryBackendTestCase):
    def test_the_backends_after_the_package_are_not_tried_for_the_expired_one(self):
        self.age(61)
        self.assertIsNone(authenticate(None, **self.temporary_credentials()))
        self.assertEqual(RecordingBackend.calls, [], "the chain went on after the expired temporary password")

    def test_the_backends_after_the_package_are_tried_for_a_wrong_password_of_a_plain_user(self):
        self.assertIsNone(authenticate(None, **credentials(self.plain, "wrong-password-123")))
        self.assertEqual(len(RecordingBackend.calls), 1)

    def test_a_plain_user_with_the_right_password_does_not_reach_the_backends_after(self):
        self.assertEqual(authenticate(None, **credentials(self.plain)), self.plain)
        self.assertEqual(RecordingBackend.calls, [])

    def test_the_async_chain_stops_too(self):
        self.age(61)
        self.assertIsNone(async_to_sync(aauthenticate)(None, **self.temporary_credentials()))
        self.assertEqual(RecordingBackend.calls, [], "the async chain went on after the expired temporary password")


# --- Expiry: the async doors -----------------------------------------------------------------------------------


@override_settings(AUTHENTICATION_BACKENDS=[PACKAGE_BACKEND, DJANGO_BACKEND])
class AsyncExpiryTests(ExpiryBackendTestCase):
    def test_aauthenticate_refuses_the_expired_temporary_password(self):
        self.age(61)
        self.assertIsNone(async_to_sync(aauthenticate)(None, **self.temporary_credentials()))

    def test_aauthenticate_lets_in_the_temporary_password_not_yet_expired(self):
        self.age(59)
        self.assertEqual(async_to_sync(aauthenticate)(None, **self.temporary_credentials()), self.target)

    def test_aauthenticate_lets_in_a_plain_user(self):
        self.assertEqual(async_to_sync(aauthenticate)(None, **credentials(self.plain)), self.plain)

    def test_aauthenticate_refuses_a_wrong_password(self):
        self.assertIsNone(async_to_sync(aauthenticate)(None, **credentials(self.plain, "wrong-password-123")))

    def test_aget_user_is_none_for_the_expired_one(self):
        self.age(61)
        self.assertIsNone(async_to_sync(PackageBackend().aget_user)(self.target.pk))

    def test_aget_user_returns_the_temporary_password_user_not_yet_expired(self):
        self.age(59)
        self.assertEqual(async_to_sync(PackageBackend().aget_user)(self.target.pk), self.target)

    def test_aget_user_returns_a_plain_user(self):
        self.assertEqual(async_to_sync(PackageBackend().aget_user)(self.plain.pk), self.plain)

    def test_aget_user_is_none_for_a_deactivated_user(self):
        User.objects.filter(pk=self.plain.pk).update(is_active=False)
        self.assertIsNone(async_to_sync(PackageBackend().aget_user)(self.plain.pk))

    def test_aget_user_is_none_for_an_id_that_does_not_exist(self):
        missing = User.objects.order_by("-pk").values_list("pk", flat=True).first() + 100
        self.assertIsNone(async_to_sync(PackageBackend().aget_user)(missing))


@override_settings(AUTHENTICATION_BACKENDS=[PACKAGE_BACKEND, DJANGO_BACKEND])
class AsyncSessionTests(ExpiryBackendTestCase):
    """The session of an async view (`request.auser()`) goes through `aget_user` of Django and the backend."""

    def session_request(self, user):
        # La sessione è legata all'hash della password nuova, che l'oggetto di setUp non ha ancora.
        user.refresh_from_db()
        request = RequestFactory().get("/")
        request.session = SessionStore()
        login(request, user, backend=PACKAGE_BACKEND)
        return request

    def test_the_session_of_a_temporary_password_not_yet_expired_is_the_user(self):
        request = self.session_request(self.target)
        self.age(59)
        user = async_to_sync(aget_user)(request)
        self.assertEqual(user, self.target)

    def test_the_session_of_an_expired_temporary_password_is_anonymous(self):
        request = self.session_request(self.target)
        self.age(61)
        user = async_to_sync(aget_user)(request)
        self.assertFalse(user.is_authenticated)


# --- Locked row: by id on the users table, then the queryset of the project ------------------------------------------


class CountedUserSerializer(UserSerializer):
    """The users of a project with a count that comes from its queryset."""

    group_count = serializers.IntegerField(read_only=True)

    class Meta(UserSerializer.Meta):
        fields = [*UserSerializer.Meta.fields, "group_count"]


class CountedUserViewSet(UserViewSet):
    """An aggregate in `get_queryset()`: PostgreSQL refuses FOR UPDATE with GROUP BY."""

    serializer_class = CountedUserSerializer

    def get_queryset(self):
        return super().get_queryset().annotate(group_count=Count("groups"))


class ActiveOnlyUserViewSet(UserViewSet):
    """The project shows only the active users."""

    def get_queryset(self):
        return super().get_queryset().filter(is_active=True)


class ChangesAfterTheRead:
    """Between `get_object()` and the lock another request changes the user: simulated after the read."""

    def get_object(self):
        found = super().get_object()
        self.change(found)
        return found


class DeactivatedMeanwhileViewSet(ChangesAfterTheRead, ActiveOnlyUserViewSet):
    def change(self, found):
        User.objects.filter(pk=found.pk).update(is_active=False)


class DeletedMeanwhileViewSet(ChangesAfterTheRead, UserViewSet):
    def change(self, found):
        User.objects.filter(pk=found.pk).delete()


router = SimpleRouter()
router.register("counted", CountedUserViewSet, basename="lock-counted-user")
router.register("deactivated", DeactivatedMeanwhileViewSet, basename="lock-deactivated-user")
router.register("deleted", DeletedMeanwhileViewSet, basename="lock-deleted-user")

urlpatterns = [path("lock/", include(router.urls)), *test_urlpatterns]


@override_settings(ROOT_URLCONF=__name__)
class LockedRowTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.staff = make_user("staff", is_staff=True)
        self.api = APIClient(raise_request_exception=False)
        self.api.force_authenticate(self.staff)

    def url(self, prefix, user, suffix=""):
        return f"/lock/{prefix}/{user.pk}/{suffix}"

    def delete(self, prefix, user):
        return self.api.delete(self.url(prefix, user), {"current_password": PASSWORD}, format="json")

    def unlock(self, prefix, user):
        return self.api.post(self.url(prefix, user, "mfa-reset/"), {"current_password": PASSWORD}, format="json")

    def groups_of(self, user, count):
        user.groups.add(*[Group.objects.create(name=f"group-{user.pk}-{number}") for number in range(count)])


class LockWithAnAggregateTests(LockedRowTestCase):
    def test_the_patch_answers_with_the_count_of_the_project(self):
        target = make_user("target")
        self.groups_of(target, 2)
        response = self.api.patch(self.url("counted", target), {"is_active": False}, format="json")
        self.assertEqual(response.status_code, 200, "an edit breaks with a count in the project queryset")
        self.assertEqual(response.json()["group_count"], 2)
        self.assertFalse(User.objects.get(pk=target.pk).is_active)

    def test_the_count_is_zero_and_not_missing_without_groups(self):
        target = make_user("target")
        response = self.api.patch(self.url("counted", target), {"is_active": False}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["group_count"], 0)

    def test_a_user_without_traces_is_deleted(self):
        target = make_user("target")
        self.groups_of(target, 1)
        response = self.delete("counted", target)
        self.assertEqual(response.status_code, 204, getattr(response, "content", b""))
        self.assertFalse(User.objects.filter(pk=target.pk).exists())

    def test_the_second_factor_is_reset(self):
        target = make_user("target")
        self.groups_of(target, 1)
        BackupCode.objects.create(user=target, code_hash="a" * 64)
        response = self.unlock("counted", target)
        self.assertEqual(response.status_code, 204, getattr(response, "content", b""))
        self.assertFalse(BackupCode.objects.filter(user=target).exists())

    def test_the_lock_is_never_taken_on_a_query_with_group_by(self):
        # SQLite ignora FOR UPDATE e non rivela l'errore che PostgreSQL dà con GROUP BY: qui si guarda cosa si blocca.
        original = QuerySet.select_for_update
        grouped = []
        calls = []

        def spy(queryset, *args, **kwargs):
            calls.append(queryset.query.group_by)
            if queryset.query.group_by:
                grouped.append(queryset.query.group_by)
            return original(queryset, *args, **kwargs)

        for operation in ("patch", "delete", "mfa-reset"):
            with self.subTest(operation=operation):
                calls.clear()
                grouped.clear()
                target = make_user(f"target-{operation}")
                with mock.patch.object(QuerySet, "select_for_update", spy):
                    if operation == "patch":
                        self.api.patch(self.url("counted", target), {"is_active": False}, format="json")
                    elif operation == "delete":
                        self.delete("counted", target)
                    else:
                        self.unlock("counted", target)
                self.assertTrue(calls, "the row is not locked")
                self.assertEqual(grouped, [], "the lock is taken on the queryset of the project, with GROUP BY")


class LockOnAUserOutOfTheQuerysetTests(LockedRowTestCase):
    def test_a_user_deactivated_after_the_read_is_not_changed(self):
        target = make_user("target")
        before = User.objects.get(pk=target.pk).email
        response = self.api.patch(self.url("deactivated", target), {"email": "moved@example.it"}, format="json")
        self.assertEqual(response.status_code, 404, getattr(response, "content", b""))
        self.assertEqual(User.objects.get(pk=target.pk).email, before)

    def test_a_user_deactivated_after_the_read_is_not_deleted(self):
        target = make_user("target")
        response = self.delete("deactivated", target)
        self.assertEqual(response.status_code, 404, getattr(response, "content", b""))
        self.assertTrue(User.objects.filter(pk=target.pk).exists())

    def test_the_second_factor_of_a_user_deactivated_after_the_read_stays(self):
        target = make_user("target")
        BackupCode.objects.create(user=target, code_hash="a" * 64)
        response = self.unlock("deactivated", target)
        self.assertEqual(response.status_code, 404, getattr(response, "content", b""))
        self.assertTrue(BackupCode.objects.filter(user=target).exists())

    def test_a_user_deleted_after_the_read_answers_404_on_every_write(self):
        for operation in ("patch", "delete", "mfa-reset"):
            with self.subTest(operation=operation):
                target = make_user(f"target-{operation}")
                if operation == "patch":
                    response = self.api.patch(self.url("deleted", target), {"email": "moved@example.it"}, format="json")
                elif operation == "delete":
                    response = self.delete("deleted", target)
                else:
                    response = self.unlock("deleted", target)
                self.assertEqual(response.status_code, 404, getattr(response, "content", b""))


class LockOnTheTemporaryPasswordTests(LockedRowTestCase):
    """`reset-password` locks the row like the other writes: by id, then from the queryset of the project."""

    def setUp(self):
        super().setUp()
        self.issued = []
        self.addCleanup(signals.temporary_password_issued.disconnect, self.record, dispatch_uid=f"{__name__}.record")
        signals.temporary_password_issued.connect(self.record, weak=False, dispatch_uid=f"{__name__}.record")

    def record(self, sender, **kwargs):
        self.issued.append(kwargs["user"].pk)

    def reset(self, prefix, target):
        body = {"confirm": True, "current_password": PASSWORD}
        return self.api.post(self.url(prefix, target, "reset-password/"), body, format="json")

    def test_a_user_deactivated_after_the_read_gets_no_temporary_password(self):
        target = make_user("target")
        before = User.objects.get(pk=target.pk).password
        response = self.reset("deactivated", target)
        self.assertEqual(response.status_code, 404, getattr(response, "content", b""))
        self.assertEqual(User.objects.get(pk=target.pk).password, before)
        self.assertFalse(PasswordChangeRequired.objects.filter(user=target).exists())
        self.assertEqual(self.issued, [], "the signal went out for a user the project does not show")

    def test_it_works_with_a_count_in_the_queryset_of_the_project(self):
        target = make_user("target")
        self.groups_of(target, 2)
        before = User.objects.get(pk=target.pk).password
        response = self.reset("counted", target)
        self.assertEqual(response.status_code, 200, getattr(response, "content", b""))
        temporary = response.json()["temporary_password"]
        changed = User.objects.get(pk=target.pk)
        self.assertNotEqual(changed.password, before)
        self.assertTrue(changed.check_password(temporary), "the new password does not work")
        self.assertFalse(changed.check_password(PASSWORD))
        self.assertTrue(PasswordChangeRequired.objects.filter(user=target).exists())
        self.assertEqual(self.issued, [target.pk])

    def test_the_lock_of_the_reset_is_never_taken_on_a_query_with_group_by(self):
        # Come per le altre scritture: SQLite non rivela l'errore di PostgreSQL, si guarda cosa si blocca.
        original = QuerySet.select_for_update
        calls = []

        def spy(queryset, *args, **kwargs):
            calls.append(queryset.query.group_by)
            return original(queryset, *args, **kwargs)

        target = make_user("target")
        with mock.patch.object(QuerySet, "select_for_update", spy):
            self.assertEqual(self.reset("counted", target).status_code, 200)
        self.assertTrue(calls, "the row is not locked")
        self.assertEqual([group for group in calls if group], [], "the lock is taken with GROUP BY")

    def test_a_package_function_called_for_a_user_already_deleted_is_a_404(self):
        ghost = make_user("ghost")
        User.objects.filter(pk=ghost.pk).delete()
        with self.assertRaises((Http404, NotFound)):
            passwords.issue_temporary_password(self.staff, ghost, confirmed=True)
        self.assertFalse(PasswordChangeRequired.objects.filter(user_id=ghost.pk).exists())
        self.assertEqual(self.issued, [])
