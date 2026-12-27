"""Attack tests on the four fixes: expiry in the backend, block inside DRF, locked row, update_fields.

Written by a reviewer who did not write the fixes nor the other tests, to go around them:
- expiry of the temporary password: other doors (Basic, the backend of Django next to the package's,
  async authentication, recovery by email), the exact limit of the expiry;
- forced change inside DRF: authentications the middleware cannot see the same way as the view (token in
  the body, view wrapped without `functools.wraps`, authenticators chosen with the state of the viewset),
  `@api_view`, `@action` with its own authentication, order of the middleware, signals sent twice;
- hierarchy on the locked row: `mfa-reset` with a promotion in flight, a project queryset with an
  aggregate (PostgreSQL refuses FOR UPDATE with GROUP BY), PUT and null values with `update_fields`.

The classes with "InFlight" in the name run only on PostgreSQL (`select_for_update`).
"""

import base64
import threading
from datetime import timedelta
from unittest import mock

from asgiref.sync import async_to_sync
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth import signals as django_auth_signals
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.core.checks import run_checks
from django.db import transaction
from django.db.models import Count
from django.test import TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import include, path
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework.authentication import BaseAuthentication, BasicAuthentication, SessionAuthentication
from rest_framework.decorators import action, authentication_classes, permission_classes
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.routers import SimpleRouter
from rest_framework.test import APIClient
from rest_framework.views import APIView

from fmc_django.auth import passwords
from fmc_django.auth.backends import ModelBackend as PackageBackend
from fmc_django.auth.models import BackupCode, PasswordChangeRequired
from fmc_django.common.views import APIView as PackageAPIView
from fmc_django.common.views import ViewSet, api_view
from tests.auth.users_api import UserViewSet
from tests.urls import urlpatterns as test_urlpatterns

from .modes import LOGIN
from .test_attacks_independent import (
    CODE,
    JOIN,
    NEW_PASSWORD,
    PASSWORD,
    WAIT,
    Worker,
    detail,
    login,
    make_user,
    session_client,
)

HEADER = "HTTP_X_ATTACK_USER"
MFA = "/api/auth/mfa/"
SET_PASSWORD = "/api/auth/users/set_password/"
RESET_CONFIRM = "/api/auth/users/reset_password_confirm/"
PACKAGE_BACKEND = "fmc_django.auth.backends.ModelBackend"
DJANGO_BACKEND = "django.contrib.auth.backends.ModelBackend"
SESSION = "django.contrib.sessions.middleware.SessionMiddleware"
CSRF = "django.middleware.csrf.CsrfViewMiddleware"
AUTHENTICATION = "django.contrib.auth.middleware.AuthenticationMiddleware"
FORCED_CHANGE = "fmc_django.auth.middleware.PasswordChangeRequiredMiddleware"


# --- Autenticazioni e viste di un progetto ---------------------------------------------------------------


def user_of(value):
    """The user of a token (its id), None without a token; an unknown token is an authentication error."""
    if value in (None, ""):
        return None
    value = str(value)
    user = get_user_model().objects.filter(pk=value if value.isdigit() else 0).first()
    if user is None:
        raise AuthenticationFailed("Unknown token.")
    return user, "token"


class HeaderToken(BaseAuthentication):
    """Token in a header, as most token authentications."""

    def authenticate(self, request):
        return user_of(request.META.get(HEADER))


class BodyToken(BaseAuthentication):
    """Token in the JSON body (`{"token": "<id>"}`), as some API clients send it."""

    def authenticate(self, request):
        data = request.data
        return user_of(data.get("token") if hasattr(data, "get") else None)


class Echo(PackageAPIView):
    """Answers with the id of the user the view authenticated."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response({"user": request.user.pk})

    def post(self, request):
        return Response({"user": request.user.pk})


class HeaderTokenEcho(Echo):
    authentication_classes = [HeaderToken]


class BodyTokenEcho(Echo):
    authentication_classes = [BodyToken]


class BasicEcho(Echo):
    authentication_classes = [BasicAuthentication]


@api_view(["GET", "POST"])
@authentication_classes([HeaderToken])
@permission_classes([IsAuthenticated])
def function_echo(request):
    return Response({"user": request.user.pk})


def without_wraps(view):
    """A decorator of a project written without functools.wraps: the attributes of the view are lost."""

    def wrapped(request, *args, **kwargs):
        return view(request, *args, **kwargs)

    return wrapped


class OpenViewSet(ViewSet):
    """No authentication on the viewset, a token on one action only."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def list(self, request):
        return Response({"user": request.user.pk})

    @action(detail=False, methods=["post"], authentication_classes=[HeaderToken], permission_classes=[IsAuthenticated])
    def act(self, request):
        return Response({"user": request.user.pk})


class ActionMapViewSet(ViewSet):
    """Authenticators chosen with the action of the request, read where DRF sets it before get_authenticators()."""

    permission_classes = [IsAuthenticated]

    def get_authenticators(self):
        if self.action_map.get(self.request.method.lower()) == "list":
            return [HeaderToken()]
        return super().get_authenticators()

    def list(self, request):
        return Response({"user": request.user.pk})


class AnnotatedUserViewSet(UserViewSet):
    """The users of a project with a count in the list: an aggregate in get_queryset()."""

    def get_queryset(self):
        return super().get_queryset().annotate(group_count=Count("groups"))


router = SimpleRouter()
router.register("open", OpenViewSet, basename="atk-open")
router.register("by-action", ActionMapViewSet, basename="atk-by-action")
router.register("annotated-users", AnnotatedUserViewSet, basename="atk-annotated-user")

urlpatterns = [
    # Senza nome: il blocco non può dipendere dal nome della rotta.
    path("atk/header/", HeaderTokenEcho.as_view()),
    path("atk/body/", BodyTokenEcho.as_view()),
    path("atk/basic/", BasicEcho.as_view()),
    path("atk/function/", function_echo),
    path("atk/wrapped/", without_wraps(HeaderTokenEcho.as_view())),
    path("atk/", include(router.urls)),
    *test_urlpatterns,
]
THIS_URLCONF = __name__


def basic(user, password):
    raw = f"{user.get_username()}:{password}".encode()
    return {"HTTP_AUTHORIZATION": "Basic " + base64.b64encode(raw).decode()}


class BlockedTokenTestCase(TestCase):
    """A staff member with a temporary password not yet changed, and a plain user for the controls."""

    def setUp(self):
        cache.clear()
        self.root = make_user("root", is_staff=True, is_superuser=True)
        self.blocked = make_user("blocked", email="b@example.it", is_staff=True)
        self.plain = make_user("plain", email="p@example.it")
        self.temporary = passwords.issue_temporary_password(self.root, self.blocked, confirmed=True)

    def assert_blocked(self, response):
        self.assertEqual(response.status_code, 403, getattr(response, "content", b""))
        self.assertEqual(response.json().get("code"), CODE)

    def assert_entered(self, response, user):
        self.assertEqual(response.status_code, 200, getattr(response, "content", b""))
        self.assertEqual(response.json()["user"], user.pk)


# --- Blocco del cambio obbligato dentro DRF -------------------------------------------------------------


@override_settings(ROOT_URLCONF=THIS_URLCONF)
class ForcedChangeWithViewAuthenticationTests(BlockedTokenTestCase):
    def test_a_token_declared_on_an_unnamed_view_is_blocked(self):
        self.assert_entered(APIClient(**{HEADER: str(self.plain.pk)}).get("/atk/header/"), self.plain)
        self.assert_blocked(APIClient(**{HEADER: str(self.blocked.pk)}).get("/atk/header/"))

    def test_a_function_view_with_api_view_is_blocked(self):
        self.assert_entered(APIClient(**{HEADER: str(self.plain.pk)}).post("/atk/function/"), self.plain)
        self.assert_blocked(APIClient(**{HEADER: str(self.blocked.pk)}).post("/atk/function/"))

    def test_the_authentication_of_an_action_counts_and_not_that_of_the_viewset(self):
        self.assert_entered(APIClient(**{HEADER: str(self.plain.pk)}).post("/atk/open/act/"), self.plain)
        self.assert_blocked(APIClient(**{HEADER: str(self.blocked.pk)}).post("/atk/open/act/"))

    def test_a_viewset_without_authentication_sees_an_anonymous_and_is_not_blocked(self):
        # Nessun autenticatore: la vista vede un anonimo, niente da bloccare (e niente di aperto).
        response = APIClient(**{HEADER: str(self.blocked.pk)}).get("/atk/open/")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()["user"])

    def test_the_session_of_another_user_wins_when_it_comes_first(self):
        # [Sessione, token]: la vista usa l'utente della sessione, non quello bloccato del token.
        with mock.patch.object(APIView, "authentication_classes", [SessionAuthentication, HeaderToken]):
            client = session_client(self.plain)
            client.credentials(**{HEADER: str(self.blocked.pk)})
            self.assertEqual(client.get(MFA).status_code, 200)
        # [Token, sessione]: vince il token, e l'utente del token è bloccato.
        with mock.patch.object(APIView, "authentication_classes", [HeaderToken, SessionAuthentication]):
            client = session_client(self.plain)
            client.credentials(**{HEADER: str(self.blocked.pk)})
            self.assert_blocked(client.get(MFA))

    def test_a_token_in_the_body_is_blocked(self):
        # La vista legge il token dal corpo JSON: il middleware deve vedere lo stesso utente della vista.
        self.assert_entered(APIClient().post("/atk/body/", {"token": self.plain.pk}, format="json"), self.plain)
        response = APIClient().post("/atk/body/", {"token": self.blocked.pk}, format="json")
        self.assert_blocked(response)

    def test_a_view_wrapped_without_functools_wraps_is_blocked(self):
        self.assert_entered(APIClient(**{HEADER: str(self.plain.pk)}).get("/atk/wrapped/"), self.plain)
        self.assert_blocked(APIClient(**{HEADER: str(self.blocked.pk)}).get("/atk/wrapped/"))

    def test_authenticators_chosen_with_the_action_still_work(self):
        # DRF fissa `action_map` e `request` prima di get_authenticators(): il middleware non deve rompere la vista.
        client = APIClient(raise_request_exception=False, **{HEADER: str(self.plain.pk)})
        self.assert_entered(client.get("/atk/by-action/"), self.plain)
        blocked = APIClient(raise_request_exception=False, **{HEADER: str(self.blocked.pk)})
        self.assert_blocked(blocked.get("/atk/by-action/"))


@override_settings(ROOT_URLCONF=THIS_URLCONF)
class ForcedChangeWithBasicTests(BlockedTokenTestCase):
    def test_lowercase_or_odd_methods_change_nothing(self):
        for method in ("get", "post", "put", "patch", "delete"):
            with self.subTest(method=method):
                response = APIClient().generic(method, "/atk/basic/", **basic(self.blocked, self.temporary))
                self.assertEqual(response.status_code, 403, response.content)
                self.assertEqual(response.json().get("code"), CODE)

    def test_a_failed_basic_attempt_is_counted_once(self):
        # Chi conta i tentativi falliti dal segnale di Django (blocco dell'account, log) non deve vederne due.
        failures = []

        def receiver(sender, credentials, request=None, **kwargs):
            failures.append(credentials)

        django_auth_signals.user_login_failed.connect(receiver)
        self.addCleanup(django_auth_signals.user_login_failed.disconnect, receiver)
        response = APIClient().get("/atk/basic/", **basic(self.plain, "wrong-password-123"))
        self.assertIn(response.status_code, (401, 403))
        self.assertEqual(len(failures), 1, f"one wrong Basic request sent user_login_failed {len(failures)} times")


@override_settings(
    ROOT_URLCONF=THIS_URLCONF,
    MIDDLEWARE=[SESSION, CSRF, FORCED_CHANGE, AUTHENTICATION],
)
class MiddlewareBeforeTheAuthenticationTests(BlockedTokenTestCase):
    def test_the_check_warns(self):
        self.assertIn("fmc_auth.W003", [message.id for message in run_checks()])

    def test_the_block_holds_on_drf_views_all_the_same(self):
        # process_view arriva dopo AuthenticationMiddleware anche con il middleware messo prima: lì l'utente
        # della sessione c'è, e il blocco potrebbe valere lo stesso.
        client = APIClient()
        self.assertEqual(login(client, self.blocked, self.temporary).status_code, 204)
        response = client.get(MFA)
        self.assertEqual(response.status_code, 403, "a blocked session uses the API when the middleware is first")


# --- Scadenza della password provvisoria --------------------------------------------------------------------


class ExpiryTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.root = make_user("root", is_staff=True, is_superuser=True)
        self.target = make_user("mario", email="m@example.it")
        self.temporary = passwords.issue_temporary_password(self.root, self.target, confirmed=True)
        self.created = PasswordChangeRequired.objects.get(user=self.target).created_at

    def age(self, seconds):
        self.created = timezone.now() - timedelta(seconds=seconds)
        PasswordChangeRequired.objects.filter(user=self.target).update(created_at=self.created)

    def fresh(self):
        return get_user_model().objects.get(pk=self.target.pk)


@override_settings(PASSWORD_RESET_TIMEOUT=60, ROOT_URLCONF=THIS_URLCONF)
class ExpiryOtherDoorsTests(ExpiryTestCase):
    def test_the_exact_limit(self):
        backend = PackageBackend()
        with mock.patch("fmc_django.auth.passwords.timezone.now", return_value=self.created + timedelta(seconds=60)):
            self.assertTrue(backend.user_can_authenticate(self.fresh()))
        late = self.created + timedelta(seconds=60, microseconds=1)
        with mock.patch("fmc_django.auth.passwords.timezone.now", return_value=late):
            self.assertFalse(backend.user_can_authenticate(self.fresh()))

    def test_basic_with_an_expired_password_neither_enters_nor_changes_it(self):
        self.age(61)
        self.assertIn(APIClient().get("/atk/basic/", **basic(self.target, self.temporary)).status_code, (401, 403))
        with mock.patch.object(APIView, "authentication_classes", [SessionAuthentication, BasicAuthentication]):
            response = APIClient().post(
                SET_PASSWORD,
                {"current_password": self.temporary, "new_password": NEW_PASSWORD},
                format="json",
                **basic(self.target, self.temporary),
            )
        self.assertIn(response.status_code, (400, 401, 403), response.content)
        self.assertFalse(self.fresh().check_password(NEW_PASSWORD))
        self.assertTrue(PasswordChangeRequired.objects.filter(user=self.target).exists())

    def test_a_session_of_the_backend_of_django_does_not_survive_the_switch(self):
        # Sessione aperta quando il progetto usava ancora il backend di Django: non resta aperta.
        client = APIClient()
        client.force_login(self.target, backend=DJANGO_BACKEND)
        self.age(61)
        self.assertIn(client.get(MFA).status_code, (401, 403))

    def test_the_recovery_by_email_does_not_keep_the_expired_password(self):
        self.age(61)
        target = self.fresh()
        body = {
            "uid": urlsafe_base64_encode(force_bytes(target.pk)),
            "token": default_token_generator.make_token(target),
            "new_password": self.temporary,
        }
        response = APIClient().post(RESET_CONFIRM, body, format="json")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn("new_password", response.json())
        # Con una password nuova il recupero vale e toglie la provvisoria: l'accesso torna normale.
        body["new_password"] = NEW_PASSWORD
        self.assertEqual(APIClient().post(RESET_CONFIRM, body, format="json").status_code, 204)
        self.assertFalse(PasswordChangeRequired.objects.filter(user=self.target).exists())
        self.assertEqual(login(APIClient(), self.target, NEW_PASSWORD).status_code, 204)
        self.assertEqual(login(APIClient(), self.target, self.temporary).status_code, 400)

    @override_settings(AUTHENTICATION_BACKENDS=[DJANGO_BACKEND, PACKAGE_BACKEND])
    def test_the_backend_of_the_package_after_that_of_django(self):
        self.age(61)
        expired_opens = authenticate(None, **{LOGIN: self.target.get_username(), "password": self.temporary})
        warned = "fmc_auth.W004" in [message.id for message in run_checks()]
        # La protezione cade (vince il backend di Django): almeno il controllo lo deve dire.
        self.assertTrue(
            expired_opens is None or warned,
            "the expired temporary password opens a session and fmc_auth.W004 says nothing",
        )


class ExpiryAsyncTests(ExpiryTestCase):
    def test_the_async_authentication_works(self):
        # Le viste asincrone usano `request.auser()` e `aauthenticate()`: il backend non deve rompersi.
        backend = PackageBackend()
        self.assertEqual(async_to_sync(backend.aget_user)(self.root.pk), self.root)
        user = async_to_sync(backend.aauthenticate)(None, username=self.root.get_username(), password=PASSWORD)
        self.assertEqual(user, self.root)


# --- Gerarchia sulla riga bloccata e update_fields -------------------------------------------------------


@override_settings(ROOT_URLCONF=THIS_URLCONF)
class LockedRowTests(TestCase):
    def setUp(self):
        cache.clear()
        self.root = make_user("root", is_staff=True, is_superuser=True)
        self.staff = make_user("staff", is_staff=True)
        self.target = make_user("target", email="t@example.it")

    def api(self, user):
        api = APIClient()
        api.force_authenticate(user)
        return api

    def test_null_and_read_only_values_write_nothing_they_should_not(self):
        url = detail(self.target)
        before = get_user_model().objects.get(pk=self.target.pk)
        for body in ({"is_superuser": None}, {"is_staff": None}, {"is_active": None}):
            with self.subTest(body=body):
                self.assertEqual(self.api(self.staff).patch(url, body, format="json").status_code, 400)
        response = self.api(self.staff).patch(url, {"id": self.root.pk, "last_login": "2020-01-01T00:00:00Z"})
        self.assertEqual(response.status_code, 200)
        after = get_user_model().objects.get(pk=self.target.pk)
        self.assertEqual(
            (after.is_superuser, after.is_staff, after.is_active, after.last_login),
            (before.is_superuser, before.is_staff, before.is_active, before.last_login),
        )
        self.assertTrue(get_user_model().objects.filter(pk=self.root.pk, is_superuser=True).exists())

    def test_a_full_put_on_a_superuser_or_on_oneself_is_refused(self):
        body = {LOGIN: self.root.get_username(), "email": self.root.email, "is_active": True}
        body.update(is_staff=True, is_superuser=True)
        self.assertEqual(self.api(self.staff).put(detail(self.root), body, format="json").status_code, 403)
        own = {LOGIN: self.staff.get_username(), "email": self.staff.email, "is_active": True}
        own.update(is_staff=True, is_superuser=True)
        self.assertEqual(self.api(self.staff).put(detail(self.staff), own, format="json").status_code, 403)
        self.assertFalse(get_user_model().objects.get(pk=self.staff.pk).is_superuser)

    def test_an_aggregate_in_the_queryset_of_the_project_does_not_break_the_writes(self):
        url = f"/atk/annotated-users/{self.target.pk}/"
        api = APIClient(raise_request_exception=False)
        api.force_authenticate(self.staff)
        self.assertEqual(api.get(url).status_code, 200)
        response = api.patch(url, {"is_active": False}, format="json")
        self.assertEqual(response.status_code, 200, "an edit breaks with a count in the project queryset")
        self.assertFalse(get_user_model().objects.get(pk=self.target.pk).is_active)


@skipUnlessDBFeature("has_select_for_update")
class MfaResetWhileAPromotionIsInFlightTests(TransactionTestCase):
    """A superuser promotes a user while a staff member resets their second factor: the codes stay."""

    def setUp(self):
        self.staff = make_user("staff", is_staff=True)
        self.target = make_user("target", email="t@example.it")
        BackupCode.objects.create(user=self.target, code_hash="a" * 64)

    def test_the_second_factor_of_a_user_promoted_meanwhile_stays(self):
        promoted = threading.Event()
        never = threading.Event()

        def promote():
            with transaction.atomic():
                get_user_model().objects.filter(pk=self.target.pk).update(is_superuser=True, is_staff=True)
                promoted.set()
                never.wait(timeout=WAIT)

        def reset():
            api = APIClient()
            api.force_authenticate(get_user_model().objects.get(pk=self.staff.pk))
            return api.post(f"{detail(self.target)}mfa-reset/", {"current_password": PASSWORD}, format="json")

        promoter, actor = Worker(promote, "promoter"), Worker(reset, "staff")
        for worker in (promoter, actor):
            worker.start()
        for worker in (promoter, actor):
            worker.ready.wait(JOIN)
        promoter.release()
        self.assertTrue(promoted.wait(JOIN))
        actor.release()
        for worker in (promoter, actor):
            worker.join(JOIN)
            self.assertFalse(worker.is_alive(), f"{worker.name} is stuck")
        self.assertIsNone(promoter.error)
        self.assertIsNone(actor.error)
        self.assertEqual(actor.result.status_code, 403)
        self.assertTrue(BackupCode.objects.filter(user=self.target).exists(), "a staff member reset a superuser")
