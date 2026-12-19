"""The forced password change inside DRF: the bases of the package, the fail-closed rule and the check E005.

Written before the code. The middleware stops the user of the session on every route; the bases of the views
(`perform_authentication` of `fmc_django.common.views.ForcedChangeMixin`) stop the user found by any other
authentication, and the session when the middleware is missing. Covered here:
- every base of `fmc_django.common.views` has the mixin before the DRF class, and every view the package mounts
  inherits from it;
- an `APIView`, a `ViewSet` and an `api_view` function of the package refuse a blocked user with 403 and the code,
  before permissions, throttles and the choice of the method; an ordinary user and an anonymous one enter;
- any error while checking stops the request (fail closed), in DRF and in a page that is not DRF;
- the authentication errors stay those of DRF (401, 403, 415) and the method of the view never runs;
- the middleware blocks pages, unknown paths and DRF views with or without the mixin, and the authenticator of a
  DRF view runs once per request;
- the answer is remembered on the request, tied to the user: session and token of two users are two questions;
- `fmc_auth.E005` (an Error) names every DRF view without the protection and stays quiet for the others;
- without `fmc_django.auth` installed the mixin checks nothing and does not fail.

The views and the URLconf are built inside the tests (`package_views`, `mount`): the package modules that do not
exist yet fail the single test and not the import of this file.
"""

import functools
import itertools
import os
import subprocess
import sys
import types
from contextlib import ExitStack, contextmanager
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core import checks
from django.core.cache import cache
from django.core.checks import run_checks
from django.db import DatabaseError
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import URLResolver, include, path
from django.views import View
from django.views.generic import RedirectView
from rest_framework import generics, viewsets
from rest_framework import views as drf_views
from rest_framework.authentication import BaseAuthentication, SessionAuthentication
from rest_framework.decorators import api_view as drf_api_view
from rest_framework.decorators import authentication_classes, permission_classes, throttle_classes
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import AllowAny, BasePermission
from rest_framework.response import Response
from rest_framework.routers import DefaultRouter, SimpleRouter
from rest_framework.test import APIClient
from rest_framework.throttling import BaseThrottle
from rest_framework.views import APIView

import fmc_django
from fmc_django.auth import passwords
from fmc_django.auth.models import PasswordChangeRequired

from .test_temporary_password import make_user

CODE = "password_change_required"
DETAIL = "Change the temporary password before going on."
HEADER = "HTTP_X_DRF_USER"
PLAIN_PAGE = "/page/"
# Le tre forme di vista che il pacchetto offre: classe, viewset e funzione con `api_view`.
PROBES = ("/probe/api/", "/probe-set/", "/probe-function/")
SOURCE = str(Path(fmc_django.__file__).resolve().parent.parent)


class Trace:
    """What the views of the tests saw during a request; each test starts from nothing."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.executed = []
        self.authentications = []
        self.permissions = []
        self.throttles = []


TRACE = Trace()


# --- Autenticazioni, permessi e limiti finti ------------------------------------------------------------------


class TokenAuthentication(BaseAuthentication):
    """The header carries the id of the user, as a token authentication of a project reduced to its core."""

    def authenticate(self, request):
        TRACE.authentications.append("token")
        value = request.META.get(HEADER)
        if value in (None, ""):
            return None
        user = get_user_model().objects.filter(pk=value if value.isdigit() else 0).first()
        if user is None:
            raise AuthenticationFailed("Unknown token.")
        return user, "token"


class BodyTokenAuthentication(TokenAuthentication):
    """The token travels in the JSON body: reading it makes DRF parse the body inside the authentication."""

    def authenticate(self, request):
        TRACE.authentications.append("body")
        data = request.data
        value = data.get("token") if hasattr(data, "get") else None
        if value in (None, ""):
            return None
        user = get_user_model().objects.filter(pk=value if str(value).isdigit() else 0).first()
        if user is None:
            raise AuthenticationFailed("Unknown token.")
        return user, "token"


class RefusingAuthentication(BaseAuthentication):
    def authenticate(self, request):
        TRACE.authentications.append("refusing")
        raise AuthenticationFailed("Always refused.")


class CountingSessionAuthentication(SessionAuthentication):
    def authenticate(self, request):
        TRACE.authentications.append("session")
        return super().authenticate(request)


class RecordingPermission(BasePermission):
    def has_permission(self, request, view):
        TRACE.permissions.append(type(view).__name__)
        return True


class RecordingThrottle(BaseThrottle):
    def allow_request(self, request, view):
        TRACE.throttles.append(type(view).__name__)
        return True


# --- Viste senza la protezione, a livello di modulo (nessuna importazione del pacchetto) -----------------------


class UnprotectedAPIView(APIView):
    authentication_classes = [TokenAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        TRACE.executed.append("unprotected")
        return Response({"user": request.user.pk})


class WrappedUnprotectedView(UnprotectedAPIView):
    """Mounted behind a decorator written without functools.wraps."""


class TwiceMountedView(UnprotectedAPIView):
    """Mounted on two routes: one error, not two."""


class UnprotectedViewSet(viewsets.ViewSet):
    permission_classes = [AllowAny]

    def list(self, request):
        return Response([])


@drf_api_view(["GET"])
@authentication_classes([TokenAuthentication])
@permission_classes([AllowAny])
def unprotected_function(request):
    return Response({"user": request.user.pk})


class PlainSessionView(APIView):
    """A DRF view of a project that did not use the bases: the middleware is its only protection."""

    authentication_classes = [CountingSessionAuthentication]
    permission_classes = [AllowAny]

    def get(self, request):
        TRACE.executed.append("plain-session")
        return Response({"user": request.user.pk})


def without_wraps(view):
    """A decorator of a project written without functools.wraps: the attributes of the view are lost."""

    def wrapped(request, *args, **kwargs):
        return view(request, *args, **kwargs)

    return wrapped


def plain_page(request):
    TRACE.executed.append("page")
    return HttpResponse("page")


class PlainClassView(View):
    def get(self, request):
        return HttpResponse("plain")


def probe_body(request):
    """Body of a function view, decorated twice to compare the package's `api_view` with the one of DRF."""
    return Response({"user": request.user.pk})


# --- Viste costruite con le basi del pacchetto, solo quando servono ----------------------------------------------


@functools.cache
def package_views():
    """The views built on the package bases; imported here so that a missing module fails the test using it."""
    from fmc_django.common import views as bases

    class ProbeView(bases.APIView):
        authentication_classes = [TokenAuthentication]
        permission_classes = [RecordingPermission]
        throttle_classes = [RecordingThrottle]

        def get(self, request):
            TRACE.executed.append("view")
            return Response({"user": request.user.pk})

    class ProbeViewSet(bases.ViewSet):
        authentication_classes = [TokenAuthentication]
        permission_classes = [RecordingPermission]
        throttle_classes = [RecordingThrottle]

        def list(self, request):
            TRACE.executed.append("viewset")
            return Response({"user": request.user.pk})

    @bases.api_view(["GET"])
    @authentication_classes([TokenAuthentication])
    @permission_classes([RecordingPermission])
    @throttle_classes([RecordingThrottle])
    def probe_function(request):
        """Answers with the id of the user."""
        TRACE.executed.append("function")
        return Response({"user": request.user.pk})

    class BodyView(bases.APIView):
        authentication_classes = [BodyTokenAuthentication]
        permission_classes = [AllowAny]

        def post(self, request):
            TRACE.executed.append("body")
            return Response({"user": request.user.pk})

    class RefusedView(bases.APIView):
        authentication_classes = [RefusingAuthentication]
        permission_classes = [AllowAny]

        def get(self, request):
            TRACE.executed.append("refused")
            return Response({})

    class SessionView(bases.APIView):
        authentication_classes = [CountingSessionAuthentication]
        permission_classes = [AllowAny]

        def get(self, request):
            TRACE.executed.append("session")
            return Response({"user": request.user.pk})

    class ThirdPartyProtectedView(bases.ForcedChangeMixin, APIView):
        """A view with the mixin put in front of the APIView of DRF by a project."""

        authentication_classes = [TokenAuthentication]
        permission_classes = [AllowAny]

        def get(self, request):
            return Response({})

    class MixinAfterView(APIView, bases.ForcedChangeMixin):
        """The mixin written after APIView: it comes later in the MRO and does nothing."""

        authentication_classes = [TokenAuthentication]
        permission_classes = [AllowAny]

        def get(self, request):
            return Response({})

    return SimpleNamespace(
        bases=bases,
        ProbeView=ProbeView,
        ProbeViewSet=ProbeViewSet,
        probe_function=probe_function,
        BodyView=BodyView,
        RefusedView=RefusedView,
        SessionView=SessionView,
        ThirdPartyProtectedView=ThirdPartyProtectedView,
        MixinAfterView=MixinAfterView,
    )


def probe_patterns():
    views = package_views()
    router = SimpleRouter()
    router.register("probe-set", views.ProbeViewSet, basename="drfbases-probe-set")
    return [
        path("probe/api/", views.ProbeView.as_view()),
        path("probe-function/", views.probe_function),
        path("body/", views.BodyView.as_view()),
        path("refused/", views.RefusedView.as_view()),
        path("session/", views.SessionView.as_view()),
        path("plain-session/", PlainSessionView.as_view()),
        path("page/", plain_page),
        *router.urls,
    ]


# --- Base delle prove ----------------------------------------------------------------------------------------------

_urlconf_numbers = itertools.count()


class UrlconfTestCase(TestCase):
    """Mounts a URLconf made of the given routes under a module name that exists only for the test."""

    def mount(self, *patterns):
        name = f"fmc_drf_bases_urlconf_{next(_urlconf_numbers)}"
        module = types.ModuleType(name)
        module.urlpatterns = list(patterns)
        sys.modules[name] = module
        self.addCleanup(sys.modules.pop, name, None)
        override = override_settings(ROOT_URLCONF=name)
        override.enable()
        self.addCleanup(override.disable)
        return name


class BlockedTestCase(UrlconfTestCase):
    """A staff member with a temporary password not yet changed, and ordinary users for the controls."""

    def setUp(self):
        cache.clear()
        TRACE.reset()
        self.root = make_user("root", is_staff=True, is_superuser=True)
        self.blocked = make_user("blocked", email="blocked@example.it", is_staff=True)
        self.plain = make_user("plain", email="plain@example.it")
        passwords.issue_temporary_password(self.root, self.blocked, confirmed=True)

    @staticmethod
    def token(user=None, **extra):
        headers = {HEADER: str(user.pk)} if user is not None else {}
        return APIClient(**headers, **extra)

    @staticmethod
    def session(user, **extra):
        client = APIClient(**extra)
        # L'utente va riletto: la password provvisoria ha cambiato l'hash e una sessione con l'hash vecchio cade.
        client.force_login(get_user_model().objects.get(pk=user.pk))
        return client

    def assert_blocked(self, response):
        self.assertEqual(response.status_code, 403, getattr(response, "content", b""))
        # Il corpo è uno solo, quello del middleware: né più né meno dei due campi.
        self.assertEqual(response.json(), {"detail": DETAIL, "code": CODE})


@contextmanager
def broken_check(error=None):
    """The question 'must this user change the password?' fails, wherever the code asks it."""
    error = error or RuntimeError("boom")
    with ExitStack() as stack:
        # Il nome si patcha in ogni modulo che può averlo importato; `create` evita di dipendere da dove sta.
        for module in ("fmc_django.auth.passwords", "fmc_django.auth.forced_change", "fmc_django.auth.middleware"):
            stack.enter_context(mock.patch(f"{module}.requires_password_change", side_effect=error, create=True))
        yield


# --- 1. Le basi del pacchetto ----------------------------------------------------------------------------------


def drf_classes():
    """Name -> DRF class that each base of the package extends."""
    generic_names = (
        "GenericAPIView",
        "CreateAPIView",
        "ListAPIView",
        "RetrieveAPIView",
        "DestroyAPIView",
        "UpdateAPIView",
        "ListCreateAPIView",
        "RetrieveUpdateAPIView",
        "RetrieveDestroyAPIView",
        "RetrieveUpdateDestroyAPIView",
    )
    viewset_names = ("ViewSet", "GenericViewSet", "ReadOnlyModelViewSet", "ModelViewSet")
    return {
        "APIView": drf_views.APIView,
        **{name: getattr(generics, name) for name in generic_names},
        **{name: getattr(viewsets, name) for name in viewset_names},
    }


def routes(patterns):
    for pattern in patterns:
        if isinstance(pattern, URLResolver):
            yield from routes(pattern.url_patterns)
        else:
            yield pattern


class BasesOfThePackageTests(SimpleTestCase):
    def assert_mixin_first(self, cls, drf_class):
        from fmc_django.common.views import ForcedChangeMixin

        mro = cls.__mro__
        self.assertIn(ForcedChangeMixin, mro, cls)
        self.assertIn(drf_class, mro, cls)
        self.assertLess(mro.index(ForcedChangeMixin), mro.index(drf_class), f"{cls} has the mixin after DRF")

    def test_every_base_has_the_mixin_before_the_class_of_drf(self):
        from fmc_django.common import views as bases

        for name, drf_class in drf_classes().items():
            with self.subTest(base=name):
                base = getattr(bases, name)
                self.assertIsNot(base, drf_class)
                self.assertEqual(base.__name__, name)
                self.assertTrue(issubclass(base, drf_class))
                self.assert_mixin_first(base, drf_class)

    def test_the_views_mounted_by_the_package_inherit_from_the_mixin(self):
        from fmc_django.common.views import ForcedChangeMixin

        seen = 0
        for module in (
            "fmc_django.auth.urls",
            "fmc_django.system.log.urls",
            "fmc_django.system.settings.urls",
            "fmc_django.system.health.urls",
        ):
            for route in routes(import_module(module).urlpatterns):
                cls = getattr(route.callback, "cls", None)
                with self.subTest(module=module, route=str(route.pattern)):
                    self.assertIsNotNone(cls, "a route of the package without a DRF view")
                    self.assertTrue(issubclass(cls, ForcedChangeMixin), f"{cls} does not inherit from the mixin")
                    self.assert_mixin_first(cls, drf_views.APIView)
                    seen += 1
        # Un percorso che non trova più nessuna vista non deve passare per vuoto.
        self.assertGreaterEqual(seen, 15)

    def test_the_bases_of_the_viewsets_and_of_the_users_have_the_mixin(self):
        from fmc_django.auth.users import UserManageViewSetBase
        from fmc_django.common.viewsets import ClientReadViewSet, ManageReadViewSet, ManageViewSet, PublicReadViewSet
        from fmc_django.system.settings.api import AppSettingsView

        for cls in (
            ManageViewSet,
            ManageReadViewSet,
            ClientReadViewSet,
            PublicReadViewSet,
            UserManageViewSetBase,
            AppSettingsView,
        ):
            with self.subTest(view=cls.__name__):
                self.assert_mixin_first(cls, drf_views.APIView)


# --- 2. Utente bloccato, utente normale, anonimo ---------------------------------------------------------------


class BlockedUserInDrfTests(BlockedTestCase):
    def setUp(self):
        super().setUp()
        self.mount(*probe_patterns())

    def test_a_blocked_user_gets_403_with_the_code_on_every_kind_of_view(self):
        for url in PROBES:
            with self.subTest(url=url):
                TRACE.reset()
                self.assert_blocked(self.token(self.blocked).get(url))
                self.assertEqual(TRACE.executed, [])

    def test_an_ordinary_user_and_an_anonymous_one_enter(self):
        for url in PROBES:
            with self.subTest(url=url):
                response = self.token(self.plain).get(url)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(response.json(), {"user": self.plain.pk})
                anonymous = self.token().get(url)
                self.assertEqual(anonymous.status_code, 200, anonymous.content)
                self.assertEqual(anonymous.json(), {"user": None})

    def test_the_block_comes_before_permissions_throttles_and_the_method(self):
        for url in PROBES:
            with self.subTest(url=url):
                # La prova di controllo: per l'utente normale permessi e limiti girano davvero.
                TRACE.reset()
                self.assertEqual(self.token(self.plain).get(url).status_code, 200)
                self.assertEqual(len(TRACE.permissions), 1)
                self.assertEqual(len(TRACE.throttles), 1)
                self.assertEqual(self.token(self.plain).delete(url).status_code, 405)
                # Lo stesso per l'utente bloccato: né permessi né limite (nessun tentativo contato).
                TRACE.reset()
                self.assert_blocked(self.token(self.blocked).get(url))
                self.assertEqual(TRACE.permissions, [])
                self.assertEqual(TRACE.throttles, [])
                self.assertEqual(TRACE.executed, [])
                # 403 e non 405: anche un metodo che la vista non ha trova prima il blocco.
                self.assert_blocked(self.token(self.blocked).delete(url))
                self.assertEqual(TRACE.permissions, [])
                self.assertEqual(TRACE.throttles, [])

    def test_a_write_by_a_blocked_user_runs_nothing(self):
        for method in ("post", "put", "patch", "delete"):
            for url in PROBES:
                with self.subTest(method=method, url=url):
                    TRACE.reset()
                    self.assert_blocked(getattr(self.token(self.blocked), method)(url, {}, format="json"))
                    self.assertEqual((TRACE.executed, TRACE.permissions, TRACE.throttles), ([], [], []))

    def test_the_body_is_the_same_as_the_one_of_the_middleware(self):
        drf = self.token(self.blocked).get(PROBES[0])
        page = self.session(self.blocked).get(PLAIN_PAGE)
        self.assert_blocked(drf)
        self.assert_blocked(page)
        self.assertEqual(drf.json(), page.json())

    def test_the_body_is_the_same_with_the_exception_handler_of_the_package(self):
        handler = {**settings.REST_FRAMEWORK, "EXCEPTION_HANDLER": "fmc_django.common.exceptions.exception_handler"}
        with override_settings(REST_FRAMEWORK=handler):
            for url in PROBES:
                with self.subTest(url=url):
                    self.assert_blocked(self.token(self.blocked).get(url))

    def test_a_token_in_the_body_is_blocked_by_a_view_of_the_package(self):
        entered = self.token().post("/body/", {"token": self.plain.pk}, format="json")
        self.assertEqual(entered.status_code, 200, entered.content)
        self.assert_blocked(self.token().post("/body/", {"token": self.blocked.pk}, format="json"))


class ApiViewOfThePackageTests(BlockedTestCase):
    def setUp(self):
        super().setUp()
        self.mount(*probe_patterns())

    def test_it_keeps_name_documentation_attributes_and_methods(self):
        views = package_views()
        function = views.probe_function
        # Il nome e la documentazione stanno sulla classe che DRF genera; la funzione vista li confronta il test sotto.
        self.assertEqual(function.cls.__name__, "probe_function")
        self.assertEqual(function.cls.__doc__, "Answers with the id of the user.")
        self.assertEqual(function.cls.__module__, __name__)
        self.assertEqual(function.cls.authentication_classes, [TokenAuthentication])
        self.assertEqual(function.cls.permission_classes, [RecordingPermission])
        self.assertEqual(function.cls.throttle_classes, [RecordingThrottle])
        self.assertEqual({*function.cls.http_method_names}, {"get", "options"})
        self.assertTrue(issubclass(function.cls, views.bases.ForcedChangeMixin))
        mro = function.cls.__mro__
        self.assertLess(mro.index(views.bases.ForcedChangeMixin), mro.index(drf_views.APIView))

    def test_it_matches_the_one_of_drf_on_everything_else(self):
        from fmc_django.common.views import api_view

        ours = api_view(["GET", "POST"])(authentication_classes([TokenAuthentication])(probe_body))
        theirs = drf_api_view(["GET", "POST"])(authentication_classes([TokenAuthentication])(probe_body))
        for attribute in ("__name__", "__doc__", "__module__"):
            self.assertEqual(getattr(ours, attribute), getattr(theirs, attribute), attribute)
        for attribute in (
            "authentication_classes",
            "permission_classes",
            "throttle_classes",
            "renderer_classes",
            "parser_classes",
            "content_negotiation_class",
            "versioning_class",
            "metadata_class",
        ):
            self.assertEqual(getattr(ours.cls, attribute), getattr(theirs.cls, attribute), attribute)
        self.assertEqual({*ours.cls.http_method_names}, {*theirs.cls.http_method_names})

    def test_without_arguments_it_answers_to_get_only(self):
        from fmc_django.common.views import api_view

        view = api_view()(probe_body)
        self.assertEqual({*view.cls.http_method_names}, {"get", "options"})

    def test_the_other_methods_answer_405_with_the_allowed_ones(self):
        response = self.token(self.plain).post("/probe-function/", {}, format="json")
        self.assertEqual(response.status_code, 405)
        self.assertEqual({part.strip() for part in response["Allow"].split(",")}, {"GET", "OPTIONS"})


# --- 3. Chiuso in caso di errore --------------------------------------------------------------------------------


class FailClosedTests(BlockedTestCase):
    def setUp(self):
        super().setUp()
        self.mount(*probe_patterns())
        # Un utente con un nome riconoscibile: non deve finire nella console.
        self.marked = make_user("marker-4821", email="marker-4821@example.it")

    def assert_logged_without_personal_data(self, logs):
        self.assertNotIn("marker-4821", "\n".join(logs.output))

    def test_an_error_in_the_check_stops_a_drf_request(self):
        for error in (RuntimeError("boom"), DatabaseError("the database is gone")):
            for url in PROBES:
                with self.subTest(error=type(error).__name__, url=url):
                    TRACE.reset()
                    client = self.token(self.marked, raise_request_exception=False)
                    with self.assertLogs("fmc_django", level="ERROR") as logs, broken_check(error):
                        response = client.get(url)
                    self.assert_blocked(response)
                    self.assertEqual(TRACE.executed, [], "the view ran although the check failed")
                    self.assert_logged_without_personal_data(logs)

    def test_an_error_in_the_check_stops_a_page_that_is_not_drf(self):
        for path_ in (PLAIN_PAGE, "/nowhere/"):
            with self.subTest(path=path_):
                TRACE.reset()
                client = self.session(self.marked, raise_request_exception=False)
                with self.assertLogs("fmc_django", level="ERROR") as logs, broken_check():
                    response = client.get(path_)
                self.assert_blocked(response)
                self.assertEqual(TRACE.executed, [])
                self.assert_logged_without_personal_data(logs)

    def test_an_error_in_the_check_stops_a_drf_view_without_the_mixin_too(self):
        client = self.session(self.marked, raise_request_exception=False)
        with self.assertLogs("fmc_django", level="ERROR"), broken_check():
            response = client.get("/plain-session/")
        self.assert_blocked(response)
        self.assertEqual(TRACE.executed, [])

    def test_an_anonymous_request_never_asks_the_question(self):
        # Chiuso in caso di errore vale per chi è collegato: l'anonimo non deve trovare un 403 in più.
        with broken_check():
            for url in PROBES:
                with self.subTest(url=url):
                    response = self.token(raise_request_exception=False).get(url)
                    self.assertEqual(response.status_code, 200, response.content)
            page = APIClient(raise_request_exception=False).get(PLAIN_PAGE)
            self.assertEqual(page.status_code, 200)

    def test_without_the_failure_the_same_user_enters(self):
        # La prova di controllo dei test sopra: senza l'errore l'utente entra, quindi il 403 viene dall'errore.
        self.assertEqual(self.token(self.marked).get(PROBES[0]).status_code, 200)
        self.assertEqual(self.session(self.marked).get(PLAIN_PAGE).status_code, 200)


# --- 4. Gli errori di autenticazione restano quelli di DRF ---------------------------------------------------


class LazyAuthenticationTests(BlockedTestCase):
    """A view that skips `perform_authentication`, as the documentation of DRF suggests for a lazy one."""

    def setUp(self):
        super().setUp()
        from fmc_django.common.views import APIView as PackageAPIView

        class LazyView(PackageAPIView):
            authentication_classes = [TokenAuthentication]
            permission_classes = [AllowAny]

            def perform_authentication(self, request):
                pass

            def get(self, request):
                TRACE.executed.append("lazy")
                return Response({"user": request.user.pk})

        self.mount(path("lazy/", LazyView.as_view()))

    def test_the_block_holds_without_perform_authentication(self):
        self.assert_blocked(self.token(self.blocked).get("/lazy/"))
        self.assertEqual(TRACE.executed, [])

    def test_the_others_enter(self):
        self.assertEqual(self.token(self.plain).get("/lazy/").json(), {"user": self.plain.pk})


class AuthenticationErrorsTests(BlockedTestCase):
    def setUp(self):
        super().setUp()
        self.mount(*probe_patterns())

    def assert_without_the_code(self, response):
        body = response.json() if response.content else {}
        self.assertNotEqual(body.get("code"), CODE)

    def test_an_authentication_failed_stays_401_or_403_without_the_code(self):
        response = self.token().get("/refused/")
        self.assertIn(response.status_code, (401, 403), response.content)
        self.assert_without_the_code(response)
        self.assertEqual(TRACE.executed, [])

    def test_an_unknown_token_stays_401_or_403_without_the_code(self):
        for value in ("999999", "not-a-number"):
            with self.subTest(token=value):
                response = APIClient(**{HEADER: value}).get(PROBES[0])
                self.assertIn(response.status_code, (401, 403), response.content)
                self.assert_without_the_code(response)
        self.assertEqual(TRACE.executed, [])

    def test_a_body_with_an_unsupported_content_type_read_by_the_authentication_is_415(self):
        response = self.token().generic("POST", "/body/", data="a body", content_type="application/x-unsupported")
        self.assertEqual(response.status_code, 415, response.content)
        self.assert_without_the_code(response)
        self.assertEqual(TRACE.executed, [], "the method of the view ran after the error of the authentication")


# --- 5. Il middleware ferma la sessione su ogni rotta --------------------------------------------------------------


class MiddlewareTests(BlockedTestCase):
    def setUp(self):
        super().setUp()
        self.mount(*probe_patterns())

    def test_a_plain_django_page_stays_blocked_for_a_blocked_session(self):
        self.assert_blocked(self.session(self.blocked).get(PLAIN_PAGE))
        self.assertEqual(TRACE.executed, [])
        # La prova di controllo: la stessa pagina per chi non è bloccato.
        self.assertEqual(self.session(self.plain).get(PLAIN_PAGE).status_code, 200)

    def test_a_path_that_does_not_exist_stays_blocked_for_a_blocked_session(self):
        self.assert_blocked(self.session(self.blocked).get("/nowhere/"))
        self.assertEqual(self.session(self.plain).get("/nowhere/").status_code, 404)

    def test_a_drf_view_without_the_mixin_stays_blocked_by_the_middleware(self):
        self.assert_blocked(self.session(self.blocked).get("/plain-session/"))
        self.assertEqual(TRACE.executed, [])
        self.assertEqual(self.session(self.plain).get("/plain-session/").status_code, 200)

    def test_a_drf_view_of_the_package_is_blocked_for_a_blocked_session(self):
        self.assert_blocked(self.session(self.blocked).get("/session/"))
        self.assertEqual(TRACE.executed, [])
        self.assertEqual(self.session(self.plain).get("/session/").status_code, 200)

    def test_the_authenticator_of_a_drf_view_runs_once_per_request(self):
        cases = (
            ("/session/", self.session(self.plain)),
            ("/plain-session/", self.session(self.plain)),
            (PROBES[0], self.token(self.plain)),
            (PROBES[1], self.token(self.plain)),
            (PROBES[2], self.token(self.plain)),
        )
        for url, client in cases:
            with self.subTest(url=url):
                TRACE.reset()
                self.assertEqual(client.get(url).status_code, 200)
                self.assertEqual(len(TRACE.authentications), 1, TRACE.authentications)

    def test_the_authenticator_of_a_blocked_request_does_not_run_twice(self):
        # Chi blocca è il mixin (una volta) o, al limite, il middleware prima di autenticare (zero): mai due.
        cases = (
            ("/session/", self.session(self.blocked)),
            (PROBES[0], self.token(self.blocked)),
            (PROBES[1], self.token(self.blocked)),
            (PROBES[2], self.token(self.blocked)),
        )
        for url, client in cases:
            with self.subTest(url=url):
                TRACE.reset()
                self.assert_blocked(client.get(url))
                self.assertLessEqual(len(TRACE.authentications), 1, TRACE.authentications)


# --- 5b. Sessione e autenticatori della vista: due utenti, una risposta per utente ------------------------------------

PACKAGE_MIDDLEWARE = "fmc_django.auth.middleware.PasswordChangeRequiredMiddleware"


class SessionAndTokenOfTwoUsersTests(BlockedTestCase):
    """The middleware stops the user of the session, the view stops the one its authenticators find."""

    def setUp(self):
        super().setUp()
        self.free = make_user("free", email="free@example.it")
        self.mount(*probe_patterns())

    def both(self, session_user, token_user):
        """A client with the cookie of one user and the token of another."""
        return self.session(session_user, **{HEADER: str(token_user.pk)})

    @staticmethod
    def questions():
        """Counts the calls of the question 'must this user change the password?' made by the decision."""
        return mock.patch(
            "fmc_django.auth.forced_change.requires_password_change", wraps=passwords.requires_password_change
        )

    def test_a_blocked_token_user_is_stopped_although_the_session_user_is_free(self):
        for url in PROBES:
            with self.subTest(url=url):
                # La prova di controllo: stessa sessione, token di un utente libero, la vista risponde.
                TRACE.reset()
                entered = self.both(self.plain, self.free).get(url)
                self.assertEqual(entered.status_code, 200, entered.content)
                self.assertEqual(entered.json(), {"user": self.free.pk})
                self.assertEqual(len(TRACE.executed), 1)
                # Il token di un utente bloccato: la risposta ricordata della sessione non vale per lui.
                for method in ("get", "delete"):
                    TRACE.reset()
                    self.assert_blocked(getattr(self.both(self.plain, self.blocked), method)(url))
                    self.assertEqual((TRACE.executed, TRACE.permissions, TRACE.throttles), ([], [], []))

    def test_a_blocked_session_stops_whatever_token_comes_with_it(self):
        for url in PROBES:
            with self.subTest(url=url):
                # La prova di controllo: lo stesso token con una sessione libera entra.
                TRACE.reset()
                self.assertEqual(self.both(self.plain, self.free).get(url).status_code, 200)
                TRACE.reset()
                self.assert_blocked(self.both(self.blocked, self.free).get(url))
                # Ferma il middleware prima di DRF: nessun autenticatore, nessun permesso, nessun metodo.
                self.assertEqual(TRACE.authentications, [])
                self.assertEqual((TRACE.executed, TRACE.permissions, TRACE.throttles), ([], [], []))

    def test_the_question_is_asked_once_when_the_user_is_the_same(self):
        for url in PROBES:
            with self.subTest(url=url), self.questions() as question:
                self.assertEqual(self.both(self.plain, self.plain).get(url).status_code, 200)
                self.assertEqual(question.call_count, 1)

    def test_the_question_is_asked_twice_when_the_user_is_another(self):
        cases = ((self.plain, self.free, 200), (self.plain, self.blocked, 403))
        for url in PROBES:
            for session_user, token_user, expected in cases:
                with self.subTest(url=url, token=token_user.get_username()), self.questions() as question:
                    self.assertEqual(self.both(session_user, token_user).get(url).status_code, expected)
                    self.assertEqual(question.call_count, 2)

    def test_a_blocked_session_is_asked_about_once_and_never_reaches_the_view(self):
        with self.questions() as question:
            self.assert_blocked(self.both(self.blocked, self.free).get(PROBES[0]))
        self.assertEqual(question.call_count, 1)

    def test_the_middleware_asks_about_the_session_user_even_if_the_view_authenticates_nobody(self):
        with self.questions() as question:
            response = self.session(self.plain).get(PROBES[0])
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(question.call_count, 1)

    def test_an_anonymous_request_asks_nothing(self):
        with self.questions() as question:
            self.assertEqual(self.token().get(PROBES[0]).status_code, 200)
        self.assertEqual(question.call_count, 0)

    def test_two_requests_in_a_row_do_not_share_the_answer(self):
        for url in PROBES:
            with self.subTest(url=url):
                client = self.both(self.plain, self.free)
                self.assertEqual(client.get(url).status_code, 200)
                # Il blocco arriva fra una richiesta e l'altra: la seconda lo vede.
                passwords.issue_temporary_password(self.root, self.free, confirmed=True)
                self.assert_blocked(client.get(url))
                # E al contrario: tolto il blocco, la terza entra.
                passwords.clear_password_change(self.free)
                self.assertEqual(client.get(url).status_code, 200)

    def test_two_requests_in_a_row_of_the_same_user_do_not_share_the_answer(self):
        client = self.both(self.plain, self.plain)
        self.assertEqual(client.get(PROBES[0]).status_code, 200)
        # La riga si crea senza toccare la password: la sessione resta valida e la domanda va rifatta.
        PasswordChangeRequired.objects.create(user=self.plain)
        self.assert_blocked(client.get(PROBES[0]))
        PasswordChangeRequired.objects.filter(user=self.plain).delete()
        self.assertEqual(client.get(PROBES[0]).status_code, 200)


class RememberedAnswerTests(BlockedTestCase):
    """`is_blocked` keeps the answer on the request, tied to the user it was asked for."""

    def setUp(self):
        super().setUp()
        self.mount(*probe_patterns())
        self.current_blocked = get_user_model().objects.get(pk=self.blocked.pk)

    def test_the_answer_of_a_user_is_not_the_answer_of_another(self):
        from fmc_django.auth.forced_change import is_blocked

        for first, second in ((self.current_blocked, self.plain), (self.plain, self.current_blocked)):
            with self.subTest(first=first.get_username()):
                request = RequestFactory().get(PLAIN_PAGE)
                self.assertEqual(is_blocked(request, first), first is self.current_blocked)
                self.assertEqual(is_blocked(request, second), second is self.current_blocked)

    def test_the_same_user_on_the_same_request_asks_once_and_a_new_request_asks_again(self):
        from fmc_django.auth.forced_change import is_blocked

        with mock.patch(
            "fmc_django.auth.forced_change.requires_password_change", wraps=passwords.requires_password_change
        ) as question:
            request = RequestFactory().get(PLAIN_PAGE)
            self.assertTrue(is_blocked(request, self.current_blocked))
            self.assertTrue(is_blocked(request, self.current_blocked))
            self.assertEqual(question.call_count, 1)
            self.assertTrue(is_blocked(RequestFactory().get(PLAIN_PAGE), self.current_blocked))
            self.assertEqual(question.call_count, 2)

    def test_it_does_not_remember_a_failure_as_an_answer(self):
        from fmc_django.auth.forced_change import is_blocked

        request = RequestFactory().get(PLAIN_PAGE)
        with self.assertLogs("fmc_django", level="ERROR"), broken_check():
            self.assertTrue(is_blocked(request, self.plain))
        # Senza l'errore lo stesso utente libero, sulla stessa richiesta, non resta bloccato.
        self.assertFalse(is_blocked(request, self.plain))


class WithoutTheMiddlewareTests(BlockedTestCase):
    """Without the middleware the bases of the views stop the blocked session by themselves."""

    def setUp(self):
        super().setUp()
        self.mount(*probe_patterns())
        names = [name for name in settings.MIDDLEWARE if name != PACKAGE_MIDDLEWARE]
        override = override_settings(MIDDLEWARE=names)
        override.enable()
        self.addCleanup(override.disable)

    def test_a_blocked_session_is_stopped_by_the_view_of_the_package(self):
        # La prova di controllo: la stessa vista per chi non è bloccato.
        self.assertEqual(self.session(self.plain).get("/session/").status_code, 200)
        TRACE.reset()
        self.assert_blocked(self.session(self.blocked).get("/session/"))
        self.assertEqual(TRACE.executed, [])
        # L'autenticatore gira una volta sola: la domanda sta dopo di lui, nella vista.
        self.assertEqual(TRACE.authentications, ["session"])

    def test_the_question_is_asked_once(self):
        with mock.patch(
            "fmc_django.auth.forced_change.requires_password_change", wraps=passwords.requires_password_change
        ) as question:
            self.assert_blocked(self.session(self.blocked).get("/session/"))
        self.assertEqual(question.call_count, 1)


# --- 6. fmc_auth.E005 ----------------------------------------------------------------------------------------------


def e005():
    return [message for message in run_checks() if message.id == "fmc_auth.E005"]


def text(message):
    return f"{message.msg} {message.hint or ''}"


class UnprotectedViewsCheckTests(UrlconfTestCase):
    def assert_one_error_naming(self, name, *patterns):
        self.mount(*patterns)
        found = e005()
        self.assertEqual(len(found), 1, [text(message) for message in found])
        self.assertIsInstance(found[0], checks.Error)
        self.assertEqual(found[0].level, checks.ERROR)
        self.assertIn(name, text(found[0]))
        return found[0]

    def test_it_is_an_error_of_the_urls_checks(self):
        self.mount(path("unprotected/", UnprotectedAPIView.as_view()))
        found = [message for message in run_checks(tags=["urls"]) if message.id == "fmc_auth.E005"]
        self.assertEqual(len(found), 1)
        self.assertIsInstance(found[0], checks.Error)
        self.assertEqual(found[0].level, checks.ERROR)

    def test_an_apiview_of_drf(self):
        error = self.assert_one_error_naming(
            "UnprotectedAPIView", path("unprotected-view/", UnprotectedAPIView.as_view())
        )
        # Il messaggio dice dove cercarla: percorso, modulo e come correggerla.
        self.assertIn("unprotected-view", text(error))
        self.assertIn(__name__, text(error))
        self.assertIn("fmc_django.common.views", text(error))

    def test_a_viewset_of_drf(self):
        router = SimpleRouter()
        router.register("unprotected-set", UnprotectedViewSet, basename="e005-set")
        self.assert_one_error_naming("UnprotectedViewSet", *router.urls)

    def test_a_function_with_the_api_view_of_drf(self):
        # La classe che DRF genera porta il nome della funzione solo in `__name__`: il percorso dice dove cercare.
        self.mount(path("unprotected-function/", unprotected_function))
        found = e005()
        self.assertEqual(len(found), 1, [text(message) for message in found])
        self.assertIsInstance(found[0], checks.Error)
        self.assertIn("unprotected-function", text(found[0]))
        self.assertIn(__name__, text(found[0]))

    def test_a_drf_view_wrapped_without_functools_wraps(self):
        self.assert_one_error_naming(
            "WrappedUnprotectedView", path("wrapped/", without_wraps(WrappedUnprotectedView.as_view()))
        )

    def test_a_drf_view_behind_a_decorator_of_django(self):
        self.assert_one_error_naming("UnprotectedAPIView", path("login/", login_required(UnprotectedAPIView.as_view())))

    def test_a_drf_view_behind_a_partial(self):
        view = functools.partial(UnprotectedAPIView.as_view())
        self.assert_one_error_naming("UnprotectedAPIView", path("partial/", view))

    def test_a_drf_view_behind_two_decorators_without_wraps(self):
        view = without_wraps(without_wraps(UnprotectedAPIView.as_view()))
        self.assert_one_error_naming("UnprotectedAPIView", path("twice/", view))

    def test_the_mixin_after_apiview_does_nothing_and_is_an_error(self):
        views = package_views()
        self.assert_one_error_naming("MixinAfterView", path("after/", views.MixinAfterView.as_view()))

    def test_the_root_of_the_default_router(self):
        error = self.assert_one_error_naming("APIRootView", path("api/", include(DefaultRouter().urls)))
        self.assertIn("include_root_view", text(error))

    def test_the_root_of_the_default_router_without_the_root_view_is_fine(self):
        router = DefaultRouter()
        router.include_root_view = False
        router.register("ok", package_views().ProbeViewSet, basename="e005-ok")
        self.mount(path("api/", include(router.urls)))
        self.assertEqual(e005(), [])

    def test_a_view_inside_an_include(self):
        inner = [path("inner/", UnprotectedAPIView.as_view())]
        self.assert_one_error_naming("UnprotectedAPIView", path("outer/", include(inner)))

    def test_a_view_inside_two_includes(self):
        innermost = [path("deep/", UnprotectedAPIView.as_view())]
        middle = [path("middle/", include(innermost))]
        self.assert_one_error_naming("UnprotectedAPIView", path("outer/", include(middle)))

    def test_a_class_mounted_twice_gives_one_error(self):
        self.assert_one_error_naming(
            "TwiceMountedView",
            path("one/", TwiceMountedView.as_view()),
            path("two/", TwiceMountedView.as_view()),
            path("three/", include([path("four/", TwiceMountedView.as_view())])),
        )

    def test_two_classes_give_two_errors_and_the_good_ones_none(self):
        views = package_views()
        self.mount(
            path("one/", UnprotectedAPIView.as_view()),
            path("two/", WrappedUnprotectedView.as_view()),
            path("good/", views.ProbeView.as_view()),
        )
        found = e005()
        self.assertEqual(len(found), 2, [text(message) for message in found])
        everything = " ".join(text(message) for message in found)
        self.assertIn("UnprotectedAPIView", everything)
        self.assertIn("WrappedUnprotectedView", everything)
        self.assertNotIn("ProbeView", everything)


class ProtectedViewsCheckTests(UrlconfTestCase):
    def test_the_bases_of_the_package(self):
        views = package_views()
        router = SimpleRouter()
        router.register("probe-set", views.ProbeViewSet, basename="e005-probe")
        self.mount(
            path("view/", views.ProbeView.as_view()),
            path("session/", views.SessionView.as_view()),
            *router.urls,
        )
        self.assertEqual(e005(), [])

    def test_the_api_view_of_the_package(self):
        self.mount(path("function/", package_views().probe_function))
        self.assertEqual(e005(), [])

    def test_a_view_of_a_third_party_with_the_mixin_in_front(self):
        self.mount(path("third/", package_views().ThirdPartyProtectedView.as_view()))
        self.assertEqual(e005(), [])

    def test_a_protected_view_behind_a_decorator_without_wraps(self):
        self.mount(path("wrapped/", without_wraps(package_views().ProbeView.as_view())))
        self.assertEqual(e005(), [])

    def test_the_views_of_django(self):
        self.mount(
            path("page/", plain_page),
            path("class/", PlainClassView.as_view()),
            path("redirect/", RedirectView.as_view(url="/")),
            path("decorated/", login_required(plain_page)),
        )
        self.assertEqual(e005(), [])

    def test_the_urlconf_of_the_tests(self):
        # `tests.urls` monta la vista del profilo e l'API di prova: dopo la correzione ereditano dalle basi.
        with override_settings(ROOT_URLCONF="tests.urls"):
            self.assertEqual([text(message) for message in e005()], [])

    def test_without_a_root_urlconf_it_does_nothing(self):
        with override_settings():
            del settings.ROOT_URLCONF
            self.assertEqual(e005(), [])


# --- 7. Senza fmc_django.auth ---------------------------------------------------------------------------------------


class WithoutTheAuthAppTests(BlockedTestCase):
    def setUp(self):
        super().setUp()
        self.mount(*probe_patterns())

    def test_the_mixin_checks_nothing_and_does_not_fail(self):
        real = apps.is_installed

        def installed(name):
            return False if name == "fmc_django.auth" else real(name)

        failure = AssertionError("the check must not run without fmc_django.auth")
        with mock.patch.object(apps, "is_installed", side_effect=installed), broken_check(failure):
            for url in PROBES:
                with self.subTest(url=url):
                    # L'utente è bloccato, ma senza l'app non c'è niente da bloccare: la vista risponde.
                    response = self.token(self.blocked, raise_request_exception=False).get(url)
                    self.assertEqual(response.status_code, 200, response.content)
                    self.assertEqual(response.json(), {"user": self.blocked.pk})

    def test_the_bases_work_in_a_project_that_does_not_install_the_app(self):
        # Importare la base e rispondere non carica i modelli di `fmc_django.auth`: in un processo vero senza l'app.
        code = "\n".join(
            [
                "import django",
                "from django.conf import settings",
                "settings.configure(",
                "    INSTALLED_APPS=['rest_framework'],",
                "    REST_FRAMEWORK={'UNAUTHENTICATED_USER': None},",
                "    USE_TZ=True,",
                ")",
                "django.setup()",
                "from rest_framework.permissions import AllowAny",
                "from rest_framework.response import Response",
                "from rest_framework.test import APIRequestFactory",
                "from fmc_django.common import views",
                "class Probe(views.APIView):",
                "    authentication_classes = []",
                "    permission_classes = [AllowAny]",
                "    def get(self, request):",
                "        return Response({'ok': True})",
                "print(Probe.as_view()(APIRequestFactory().get('/')).status_code)",
            ]
        )
        environment = {key: value for key, value in os.environ.items() if key != "DJANGO_SETTINGS_MODULE"}
        environment["PYTHONPATH"] = SOURCE
        result = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, env=environment, timeout=120, check=False
        )
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        self.assertEqual(result.stdout.strip(), "200")
