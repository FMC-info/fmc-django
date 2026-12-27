"""Attack tests of a fourth reviewer on the forced change inside DRF, the expiry backend and the locked row.

The reference is a project that uses only the session and inherits its views from the bases of the package, as the
real projects do: the blocked user enters with the real login view and keeps the cookie. The tests try:
- views that override the hooks of DRF (`initial`, `dispatch`, `perform_authentication`, `check_permissions`,
  `initialize_request`, `handle_exception`), other classes in the MRO, decorators, `as_view()` arguments, `@action`;
- routers, namespaces, `i18n_patterns`, format suffixes, methods, 404, 405 and 406;
- what a blocked request consumes and writes: permissions, throttles, log row, browsable API, queries;
- the check `fmc_auth.E005` on URLconfs written in other ways;
- the chain of the authentication backends around an expired temporary password;
- `lock_object` with a user out of the queryset, odd ids and a user who goes away meanwhile.

The classes with "InFlight" in the name run only on PostgreSQL (`select_for_update`).
"""

import functools
import threading
from datetime import timedelta

from django.contrib import admin
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.backends import BaseBackend
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core.checks import run_checks
from django.db import transaction
from django.db.models import F
from django.http import HttpResponse, JsonResponse
from django.test import TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import include, path, re_path
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from rest_framework import generics, mixins, serializers
from rest_framework import views as drf_views
from rest_framework.authentication import SessionAuthentication
from rest_framework.decorators import action, permission_classes
from rest_framework.exceptions import APIException
from rest_framework.permissions import AllowAny, BasePermission, IsAuthenticated
from rest_framework.renderers import BrowsableAPIRenderer, JSONRenderer
from rest_framework.response import Response
from rest_framework.routers import DefaultRouter, SimpleRouter
from rest_framework.schemas import get_schema_view
from rest_framework.test import APIClient
from rest_framework.throttling import BaseThrottle
from rest_framework.urlpatterns import format_suffix_patterns

from fmc_django.auth import passwords
from fmc_django.auth.models import PasswordChangeRequired
from fmc_django.common import views as package
from fmc_django.common.permissions import IsStaff
from fmc_django.common.viewsets import ManageViewSet, ReorderMixin
from fmc_django.system.log.models import Log
from tests.auth.users_api import UserViewSet
from tests.models import Entry, Folder
from tests.urls import urlpatterns as test_urlpatterns

from .modes import LOGIN
from .test_attacks_independent import (
    CODE,
    HANDLER,
    JOIN,
    ME,
    NEW_PASSWORD,
    PASSWORD,
    URL,
    WAIT,
    Worker,
    detail,
    login,
    make_user,
)
from .test_drf_bases import UrlconfTestCase

SET_PASSWORD = "/api/auth/users/set_password/"
PACKAGE_BACKEND = "fmc_django.auth.backends.ModelBackend"
DJANGO_BACKEND = "django.contrib.auth.backends.ModelBackend"
SECRET = "reserved-data"

# Cosa è stato eseguito durante la richiesta: se il blocco regge resta vuoto.
RAN = []


# --- Viste di un progetto a sessione ----------------------------------------------------------------------------


class Page(package.APIView):
    """A reserved view of a project: whoever is logged in reads it."""

    permission_classes = [IsAuthenticated]

    def get(self, request, *args, **kwargs):
        RAN.append("get")
        return Response({"data": SECRET})

    def post(self, request, *args, **kwargs):
        RAN.append("post")
        return Response({"data": SECRET})


class InitialWithSuper(Page):
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        RAN.append("after initial")


class InitialWithoutSuper(Page):
    """`initial()` written again: the steps of DRF that the view wants, without `super()`."""

    def initial(self, request, *args, **kwargs):
        self.format_kwarg = None
        request.accepted_renderer, request.accepted_media_type = self.perform_content_negotiation(request)
        self.check_permissions(request)


class DispatchAnswers(Page):
    """A view that answers some requests from `dispatch()`, before DRF starts (a file, a stream)."""

    def dispatch(self, request, *args, **kwargs):
        if request.GET.get("export") and request.user.is_authenticated:
            RAN.append("dispatch")
            return HttpResponse(SECRET)
        return super().dispatch(request, *args, **kwargs)


def answers_alone(view):
    """A decorator of a project, with `functools.wraps`, that sometimes answers without calling the view."""

    @functools.wraps(view)
    def wrapped(request, *args, **kwargs):
        if request.GET.get("export") and request.user.is_authenticated:
            RAN.append("decorator")
            return HttpResponse(SECRET)
        return view(request, *args, **kwargs)

    return wrapped


class LazyAuthentication(Page):
    def perform_authentication(self, request):
        pass


class SwallowedAuthentication(Page):
    """An optional authentication: any refusal leaves the request going on."""

    permission_classes = [AllowAny]

    def perform_authentication(self, request):
        try:
            super().perform_authentication(request)
        except APIException:
            RAN.append("swallowed")


class OpenPermissions(Page):
    def check_permissions(self, request):
        RAN.append("permissions")


class OpenThrottles(Page):
    def check_throttles(self, request):
        RAN.append("throttles")


class OtherRequest(Page):
    def initialize_request(self, request, *args, **kwargs):
        request = super().initialize_request(request, *args, **kwargs)
        request.project = "x"
        return request


class ErrorsAreFine(Page):
    """Any error becomes a 200: the body of the method must not run anyway."""

    def handle_exception(self, exc):
        return Response({"handled": type(exc).__name__})


class ThirdPartyBase(drf_views.APIView):
    """A base of a library, on the APIView of DRF."""

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        self.library = True


class LibraryFirst(ThirdPartyBase, Page):
    pass


class LibraryLast(Page, ThirdPartyBase):
    pass


class GenericDrfFirst(generics.GenericAPIView, Page):
    pass


class TwoBases(package.ListAPIView, package.CreateAPIView):
    permission_classes = [IsAuthenticated]

    def list(self, request, *args, **kwargs):
        RAN.append("list")
        return Response({"data": SECRET})


class EntrySerializer(serializers.ModelSerializer):
    class Meta:
        model = Entry
        fields = ["id", "title", "folder"]


class EntryViewSet(ReorderMixin, ManageViewSet):
    queryset = Entry.objects.all()
    serializer_class = EntrySerializer

    @action(detail=False, permission_classes=[AllowAny])
    def open(self, request):
        RAN.append("open")
        return Response({"data": SECRET})

    @action(detail=False, authentication_classes=[], permission_classes=[AllowAny])
    def anonymous(self, request):
        RAN.append("anonymous")
        return Response({"data": SECRET})

    @action(detail=True, methods=["get", "post"], permission_classes=[IsAuthenticated])
    def own(self, request, pk=None):
        RAN.append("own")
        return Response({"data": SECRET})


class CreateOnly(mixins.CreateModelMixin, package.GenericViewSet):
    queryset = Entry.objects.all()
    serializer_class = EntrySerializer
    permission_classes = [AllowAny]


class CountingPermission(BasePermission):
    def has_permission(self, request, view):
        RAN.append("permission")
        return True


class CountingThrottle(BaseThrottle):
    def allow_request(self, request, view):
        RAN.append("throttle")
        return True


class Counted(Page):
    permission_classes = [CountingPermission]
    throttle_classes = [CountingThrottle]


@method_decorator(never_cache, name="dispatch")
class DecoratedClass(Page):
    pass


@package.api_view(["GET", "POST"])
@permission_classes([IsAuthenticated])
def function_page(request):
    RAN.append("function")
    return Response({"data": SECRET})


def generated(name):
    """A view class made by a function, a new one at every call."""

    class Generated(Page):
        pass

    Generated.__name__ = name
    return Generated.as_view()


default_router = DefaultRouter()
default_router.include_root_view = False
default_router.register("entries", EntryViewSet, basename="entry")
simple_router = SimpleRouter()
simple_router.register("entries", EntryViewSet, basename="entry")
simple_router.register("create", CreateOnly, basename="create")

HOOKS = {
    "initial-with-super": InitialWithSuper,
    "lazy": LazyAuthentication,
    "swallowed": SwallowedAuthentication,
    "permissions": OpenPermissions,
    "throttles": OpenThrottles,
    "request": OtherRequest,
    "library-first": LibraryFirst,
    "library-last": LibraryLast,
    "generic-first": GenericDrfFirst,
    "two-bases": TwoBases,
    "decorated": DecoratedClass,
}


class SessionTestCase(UrlconfTestCase):
    """A staff member who entered with the temporary password, through the real login, and a plain staff member."""

    routes = ()

    def setUp(self):
        cache.clear()
        RAN.clear()
        self.root = make_user("root", is_staff=True, is_superuser=True)
        self.blocked = make_user("blocked", email="b@example.it", is_staff=True)
        self.staff = make_user("staff", is_staff=True)
        self.temporary = passwords.issue_temporary_password(self.root, self.blocked, confirmed=True)
        if self.routes:
            self.mount(*self.routes, *test_urlpatterns)
        self.client = self.entered(self.blocked, self.temporary)
        self.other = self.entered(self.staff, PASSWORD)

    def entered(self, user, password, **options):
        client = APIClient(**options)
        self.assertEqual(login(client, user, password).status_code, 204)
        return client

    def assert_blocked(self, response):
        self.assertEqual(response.status_code, 403, getattr(response, "content", b""))
        self.assertEqual(response.json().get("code"), CODE)
        self.assertNotIn(SECRET.encode(), response.content)


# --- Viste che ridefiniscono i passi di DRF -----------------------------------------------------------------------


class OverriddenHooksTests(SessionTestCase):
    routes = tuple(path(f"page/{name}/", view.as_view()) for name, view in HOOKS.items())

    def test_no_override_that_still_calls_drf_opens_the_view(self):
        for name in HOOKS:
            with self.subTest(view=name):
                self.assertEqual(self.other.get(f"/page/{name}/").status_code, 200, "the control does not enter")
                RAN.clear()
                self.assert_blocked(self.client.get(f"/page/{name}/"))
                self.assertFalse({"get", "list", "after initial"} & set(RAN), RAN)

    def test_every_one_of_these_views_passes_the_check(self):
        self.assertNotIn("fmc_auth.E005", [message.id for message in run_checks()])


class InitialWithoutSuperTests(SessionTestCase):
    routes = (path("page/", InitialWithoutSuper.as_view()),)

    def test_a_view_with_its_own_initial_is_blocked(self):
        # Solo sessione: questa vista salta il controllo delle basi, la ferma il middleware.
        self.assertEqual(APIClient().get("/page/").status_code, 403)
        self.assertEqual(self.other.get("/page/").status_code, 200)
        self.assert_blocked(self.client.get("/page/"))


class DispatchAnswersTests(SessionTestCase):
    routes = (path("page/", DispatchAnswers.as_view()),)

    def test_a_view_that_answers_from_dispatch_is_blocked(self):
        self.assertEqual(self.other.get("/page/?export=1").status_code, 200)
        self.assert_blocked(self.client.get("/page/"))
        self.assert_blocked(self.client.get("/page/?export=1"))


class DecoratorAnswersTests(SessionTestCase):
    routes = (path("page/", answers_alone(Page.as_view())),)

    def test_a_decorator_that_answers_alone_is_blocked(self):
        self.assertEqual(self.other.get("/page/?export=1").status_code, 200)
        self.assert_blocked(self.client.get("/page/"))
        self.assert_blocked(self.client.get("/page/?export=1"))


class HandledErrorsTests(SessionTestCase):
    routes = (path("page/", ErrorsAreFine.as_view()),)

    def test_the_method_does_not_run_even_when_the_view_hides_the_error(self):
        self.assertNotIn(SECRET.encode(), self.client.get("/page/").content)
        self.assertEqual(RAN, [])


# --- Rotte, router e metodi ------------------------------------------------------------------------------------------


class RoutesTests(SessionTestCase):
    routes = (
        path("nested/", include(([path("deep/", include(default_router.urls))], "project"), namespace="space")),
        path("simple/", include(simple_router.urls)),
        path("never-cache/", never_cache(Page.as_view())),
        path("csrf-exempt/", csrf_exempt(Page.as_view())),
        path("csrf-protect/", csrf_protect(Page.as_view())),
        path("twice/", csrf_exempt(never_cache(Page.as_view()))),
        path("open/", Page.as_view(permission_classes=[AllowAny])),
        path("no-authentication/", Page.as_view(authentication_classes=[], permission_classes=[AllowAny])),
        path("function/", function_page),
        path("generated/", generated("First")),
        re_path(r"^regular/(?P<pk>\d+)/$", Page.as_view()),
        *format_suffix_patterns([path("suffix/", Page.as_view())]),
    )

    def test_every_way_to_mount_a_view_is_blocked(self):
        entry = Entry.objects.create(title="one")
        urls = [
            "/nested/deep/entries/",
            "/nested/deep/entries.json",
            f"/nested/deep/entries/{entry.pk}/",
            "/nested/deep/entries/open/",
            "/nested/deep/entries/anonymous/",
            f"/nested/deep/entries/{entry.pk}/own/",
            "/simple/entries/",
            f"/simple/entries/{entry.pk}/own/",
            "/never-cache/",
            "/csrf-exempt/",
            "/csrf-protect/",
            "/twice/",
            "/open/",
            "/no-authentication/",
            "/function/",
            "/generated/",
            "/regular/3/",
            "/suffix/",
            "/suffix.json",
        ]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(self.other.get(url).status_code, 200, "the control does not enter")
                RAN.clear()
                self.assert_blocked(self.client.get(url))
                self.assertEqual(RAN, [])

    def test_the_methods_and_the_errors_do_not_tell_the_routes_apart(self):
        for method in ("get", "post", "put", "patch", "delete", "options", "trace", "purge"):
            for url in ("/function/", "/simple/entries/", "/simple/entries/999999/", "/simple/entries/abc/", "/no/"):
                with self.subTest(method=method, url=url):
                    self.assert_blocked(self.client.generic(method.upper(), url))
        self.assertEqual(self.client.head("/function/").status_code, 403)
        self.assertEqual(RAN, [])
        # 406 e formato sconosciuto arrivano da DRF prima dell'autenticazione: nessun dato e nessun metodo eseguito.
        for response in (
            self.client.get("/function/", HTTP_ACCEPT="image/png"),
            self.client.get("/function/?format=xml"),
        ):
            self.assertIn(response.status_code, (403, 404, 406))
            self.assertNotIn(SECRET.encode(), response.content)
        self.assertEqual(RAN, [])

    def test_a_write_changes_nothing(self):
        entry = Entry.objects.create(title="one")
        self.assert_blocked(self.client.post("/simple/entries/", {"title": "two"}, format="json"))
        self.assert_blocked(self.client.post("/simple/create/", {"title": "two"}, format="json"))
        self.assert_blocked(self.client.post("/simple/entries/reorder/", {"ids": [entry.pk]}, format="json"))
        self.assert_blocked(self.client.delete(f"/simple/entries/{entry.pk}/"))
        self.assertEqual(list(Entry.objects.values_list("title", flat=True)), ["one"])

    def test_the_same_view_serves_one_after_the_other_without_mixing_the_users(self):
        for _turn in range(3):
            self.assertEqual(self.other.get("/function/").status_code, 200)
            self.assert_blocked(self.client.get("/function/"))
            self.assertIn(APIClient().get("/function/").status_code, (401, 403))


LANGUAGES = [("it", "Italian"), ("en", "English")]
WITH_LOCALE = [
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "fmc_django.auth.middleware.PasswordChangeRequiredMiddleware",
    "fmc_django.system.log.middleware.LogContextMiddleware",
]


@override_settings(MIDDLEWARE=WITH_LOCALE, LANGUAGES=LANGUAGES, LANGUAGE_CODE="it", USE_I18N=True)
class LanguagePrefixTests(UrlconfTestCase):
    """The URLs of a multilingual project: `/it/api/...` and `/en/api/...`, with `i18n_patterns`."""

    def setUp(self):
        from django.conf.urls.i18n import i18n_patterns

        cache.clear()
        RAN.clear()
        root = make_user("root", is_staff=True, is_superuser=True)
        self.blocked = make_user("blocked", email="b@example.it", is_staff=True)
        self.temporary = passwords.issue_temporary_password(root, self.blocked, confirmed=True)
        self.mount(*i18n_patterns(path("page/", Page.as_view()), *test_urlpatterns, prefix_default_language=True))

    def test_the_block_and_the_list_hold_in_every_language(self):
        for language in ("it", "en"):
            for accepted in ("it", "en", "de"):
                with self.subTest(language=language, accepted=accepted):
                    client = APIClient(HTTP_ACCEPT_LANGUAGE=accepted)
                    body = {LOGIN: self.blocked.get_username(), "password": self.temporary}
                    self.assertEqual(client.post(f"/{language}/api/auth/login/", body, format="json").status_code, 204)
                    response = client.get(f"/{language}/page/")
                    self.assertEqual((response.status_code, response.json().get("code")), (403, CODE))
                    self.assertEqual(client.get(f"/{language}{ME}").status_code, 200)
                    wrong = {"current_password": "wrong", "new_password": NEW_PASSWORD}
                    answer = client.post(f"/{language}{SET_PASSWORD}", wrong, format="json")
                    self.assertEqual(answer.status_code, 400, "the change itself is blocked")
        self.assertEqual(RAN, [])


# --- Cosa consuma e cosa scrive una richiesta bloccata -----------------------------------------------------------------


class CostOfABlockedRequestTests(SessionTestCase):
    routes = (
        path("counted/", Counted.as_view()),
        path("page/", Page.as_view()),
        path("simple/", include(simple_router.urls)),
    )

    def test_permissions_and_throttles_come_after_the_block(self):
        self.assert_blocked(self.client.get("/counted/"))
        self.assertEqual(RAN, [])
        self.other.get("/counted/")
        self.assertEqual(RAN, ["permission", "throttle", "get"])

    @override_settings(FMC_LOG_DOMAINS={"SYS": "system"})
    def test_the_queries_of_a_request(self):
        # Sessione, utente, scadenza della provvisoria, cambio obbligato: le ultime due sono del pacchetto.
        with self.assertNumQueries(4):
            self.assertEqual(self.other.get("/page/").status_code, 200)
        # La richiesta fermata ne fa una in più: la riga del log.
        with self.assertNumQueries(5):
            self.assert_blocked(self.client.get("/page/"))
        with self.assertNumQueries(0):
            self.assertIn(APIClient().get("/page/").status_code, (401, 403))
        # Una rotta ammessa non chiede se il cambio è obbligato (il profilo lo chiede per il suo campo).
        with self.assertNumQueries(3):
            self.assertEqual(self.client.post("/api/auth/config/").status_code, 405)

    @override_settings(REST_FRAMEWORK=HANDLER, FMC_LOG_DOMAINS={"SYS": "system"})
    def test_the_log_row_of_the_block_carries_no_data(self):
        Log.objects.all().delete()
        self.assert_blocked(
            self.client.post("/page/?token=query-secret", {"password": "body-secret", "title": "x"}, format="json")
        )
        rows = list(Log.objects.values())
        # Una riga sola, di chi ferma: qui il middleware.
        self.assertEqual(len(rows), 1, rows)
        text = repr(rows)
        for secret in ("query-secret", "body-secret", self.temporary, SECRET):
            self.assertNotIn(secret, text)
        self.assertIn("403 POST PasswordChangeRequiredError", text)

    @override_settings(
        REST_FRAMEWORK={
            **HANDLER,
            "DEFAULT_RENDERER_CLASSES": [
                "rest_framework.renderers.JSONRenderer",
                "rest_framework.renderers.BrowsableAPIRenderer",
            ],
        },
        TEMPLATES=[{"BACKEND": "django.template.backends.django.DjangoTemplates", "APP_DIRS": True}],
        STATIC_URL="/static/",
    )
    def test_the_browsable_api_shows_nothing_of_the_records(self):
        # Interfaccia navigabile di DRF (accesa in sviluppo): la pagina del 403 non mostra i record nei form.
        class BrowsableEntries(EntryViewSet):
            renderer_classes = [JSONRenderer, BrowsableAPIRenderer]

        router = SimpleRouter()
        router.register("browsable", BrowsableEntries, basename="browsable")
        self.mount(path("x/", include(router.urls)), *test_urlpatterns)
        Folder.objects.create(name=SECRET)
        self.assertIn(SECRET, self.other.get("/x/browsable/", HTTP_ACCEPT="text/html").content.decode())
        response = self.client.get("/x/browsable/", HTTP_ACCEPT="text/html")
        self.assertEqual(response.status_code, 403)
        self.assertIn(CODE, response.content.decode())
        self.assertNotIn(SECRET, response.content.decode())


class WholeFlowTests(SessionTestCase):
    """From the temporary password to the change, with the CSRF check on, as the browser does."""

    routes = (path("page/", Page.as_view()),)

    def test_the_change_opens_everything_and_only_after_a_new_login(self):
        client = APIClient(enforce_csrf_checks=True)

        def headers():
            return {"HTTP_X_CSRFTOKEN": client.cookies["csrftoken"].value}

        client.get("/api/auth/csrf/")
        body = {LOGIN: self.blocked.get_username(), "password": self.temporary}
        self.assertEqual(client.post("/api/auth/login/", body, format="json", **headers()).status_code, 204)
        self.assert_blocked(client.get("/page/"))
        # Senza il token CSRF nessuna delle due risposte fa passare la scrittura.
        self.assertEqual(client.post("/page/").status_code, 403)
        change = {"current_password": self.temporary, "new_password": NEW_PASSWORD}
        self.assertEqual(client.post(SET_PASSWORD, change, format="json").status_code, 403)
        self.assertEqual(client.post(SET_PASSWORD, change, format="json", **headers()).status_code, 204)
        self.assertEqual(RAN, [])
        self.assertIn(client.get("/page/").status_code, (401, 403))
        self.assertEqual(self.entered(self.blocked, NEW_PASSWORD).get("/page/").status_code, 200)

    def test_a_session_opened_before_the_temporary_password_does_not_enter(self):
        passwords.issue_temporary_password(self.root, self.staff, confirmed=True)
        self.assertIn(self.other.get("/page/").status_code, (401, 403))
        self.assertEqual(RAN, [])


# --- Controllo E005 --------------------------------------------------------------------------------------------------


class Unprotected(drf_views.APIView):
    """A view on the DRF class, as a project writes it before moving to the bases."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        RAN.append("unprotected")
        return Response({"data": SECRET})


class AnotherUnprotected(Unprotected):
    pass


def by_method(**handlers):
    """The method splitter of the Django book: the views are in a dictionary."""

    def view(request, *args, **kwargs):
        handler = handlers.get(request.method)
        return handler(request, *args, **kwargs) if handler else JsonResponse({}, status=405)

    return view


class CallableView:
    """A route served by an object with `__call__`, which keeps the view in an attribute."""

    def __init__(self, view):
        self.view = view

    def __call__(self, request, *args, **kwargs):
        return self.view(request, *args, **kwargs)


class UnprotectedRoutesCheckTests(SessionTestCase):
    def found(self, *routes):
        self.mount(*routes, *test_urlpatterns)
        return [message.msg for message in run_checks() if message.id == "fmc_auth.E005"]

    def test_the_check_sees_the_usual_ways_to_mount_a_view(self):
        from django.conf.urls.i18n import i18n_patterns

        view = Unprotected.as_view()
        router = DefaultRouter()
        router.register("entries", EntryViewSet, basename="entry")
        ways = {
            "never_cache": [path("a/", never_cache(view))],
            "csrf_exempt": [path("a/", csrf_exempt(view))],
            "three decorators": [path("a/", csrf_protect(never_cache(csrf_exempt(view))))],
            "namespace": [path("a/", include(([path("b/", include([path("c/", view)]))], "app"), namespace="n"))],
            "i18n_patterns": i18n_patterns(path("a/", include([path("b/", view)]))),
            "regular expression": [re_path(r"^a/(?P<pk>\d+)/$", view)],
            "suffix": format_suffix_patterns([path("a", view)]),
            "library": [path("schema/", get_schema_view(title="API"))],
            "router root": [path("a/", include(router.urls))],
            "answering decorator": [path("a/", answers_alone(view))],
        }
        for name, routes in ways.items():
            with self.subTest(way=name):
                self.assertEqual(len(self.found(*routes)), 1)

    def test_two_views_with_the_same_name_are_two_errors(self):
        def made():
            class Made(drf_views.APIView):
                pass

            return Made.as_view()

        self.assertEqual(len(self.found(path("a/", made()), path("b/", made()))), 2)

    def test_the_admin_of_django_gives_no_error_and_does_not_break_the_check(self):
        self.assertEqual(self.found(path("site-admin/", admin.AdminSite(name="x").urls)), [])

    def test_the_session_is_stopped_where_the_check_is_blind(self):
        # Viste in un dizionario o in un attributo: il controllo non le vede, il middleware ferma la sessione.
        split = by_method(GET=Unprotected.as_view())
        self.mount(path("split/", split), path("object/", CallableView(Unprotected.as_view())), *test_urlpatterns)
        for url in ("/split/", "/object/"):
            with self.subTest(url=url):
                self.assertEqual(self.other.get(url).status_code, 200)
                RAN.clear()
                self.assert_blocked(self.client.get(url))
                self.assertEqual(RAN, [])


# --- Backend e scadenza -------------------------------------------------------------------------------------------------


class DirectoryBackend(BaseBackend):
    """A second source of users (a company directory) with its own passwords."""

    accounts = {}
    asked = []

    def authenticate(self, request, username=None, password=None, **kwargs):
        self.asked.append(username)
        if username in self.accounts and self.accounts[username] == password:
            return get_user_model().objects.filter(**{LOGIN: username}).first()
        return None

    def get_user(self, user_id):
        return get_user_model().objects.filter(pk=user_id).first()


DIRECTORY = f"{__name__}.DirectoryBackend"


@override_settings(PASSWORD_RESET_TIMEOUT=60)
class BackendChainTests(SessionTestCase):
    routes = (path("page/", Page.as_view()),)

    def setUp(self):
        super().setUp()
        DirectoryBackend.accounts = {}
        DirectoryBackend.asked = []

    def age(self, user, seconds=61):
        PasswordChangeRequired.objects.filter(user=user).update(created_at=timezone.now() - timedelta(seconds=seconds))

    def enter(self, user, password):
        return authenticate(None, username=user.get_username(), password=password)

    @override_settings(AUTHENTICATION_BACKENDS=[PACKAGE_BACKEND, DIRECTORY])
    def test_the_stop_touches_only_the_right_expired_password(self):
        DirectoryBackend.accounts = {
            self.blocked.get_username(): "directory-password",
            self.staff.get_username(): "directory-password",
        }
        self.age(self.blocked)
        # Password provvisoria scaduta: nessun altro backend viene interrogato.
        self.assertIsNone(self.enter(self.blocked, self.temporary))
        self.assertEqual(DirectoryBackend.asked, [])
        # La password dell'altro backend resta un accesso legittimo, per lui e per chi non ha la provvisoria.
        self.assertEqual(self.enter(self.blocked, "directory-password"), self.blocked)
        self.assertEqual(self.enter(self.staff, "directory-password"), self.staff)
        # Un utente che non esiste qui prosegue nella catena, senza errori.
        self.assertIsNone(authenticate(None, username="nobody@example.it", password="x"))
        self.assertIn("nobody@example.it", DirectoryBackend.asked)

    def test_the_expired_session_becomes_anonymous_and_opens_no_allowed_route(self):
        self.assertEqual(self.client.get(ME).status_code, 200)
        self.age(self.blocked)
        for url in ("/page/", ME, "/api/auth/mfa/"):
            with self.subTest(url=url):
                self.assertIn(self.client.get(url).status_code, (401, 403))
        body = {"current_password": self.temporary, "new_password": NEW_PASSWORD}
        self.assertIn(self.client.post(SET_PASSWORD, body, format="json").status_code, (401, 403))
        self.assertFalse(get_user_model().objects.get(pk=self.blocked.pk).check_password(NEW_PASSWORD))
        self.assertEqual(RAN, [])

    def test_the_login_does_not_tell_an_expired_password_from_a_wrong_one(self):
        self.age(self.blocked)
        answers = [
            login(APIClient(), self.blocked, self.temporary),
            login(APIClient(), self.blocked, "wrong"),
            APIClient().post("/api/auth/login/", {LOGIN: "nobody@example.it", "password": "x"}, format="json"),
        ]
        self.assertEqual({(answer.status_code, answer.content) for answer in answers}, {(400, answers[0].content)})

    def test_a_new_temporary_password_opens_again(self):
        self.age(self.blocked)
        fresh = passwords.issue_temporary_password(self.root, self.blocked, confirmed=True)
        client = self.entered(self.blocked, fresh)
        self.assert_blocked(client.get("/page/"))
        self.assertEqual(login(APIClient(), self.blocked, self.temporary).status_code, 400)

    def test_empty_and_missing_credentials(self):
        for credentials in ({}, {"username": "x"}, {"password": "x"}, {"username": "", "password": ""}):
            with self.subTest(credentials=credentials):
                self.assertIsNone(authenticate(None, **credentials))
        self.assertEqual(authenticate(None, **{LOGIN: self.staff.get_username(), "password": PASSWORD}), self.staff)

    def test_a_deactivated_user_with_an_expired_password_does_not_enter(self):
        self.age(self.blocked)
        get_user_model().objects.filter(pk=self.blocked.pk).update(is_active=False)
        self.assertIsNone(self.enter(self.blocked, self.temporary))
        self.assertEqual(login(APIClient(), self.blocked, self.temporary).status_code, 400)


# --- Riga bloccata ---------------------------------------------------------------------------------------------------------


class PlainUsersViewSet(UserViewSet):
    """The project shows only the users who are not superusers, through a join that can be empty and DISTINCT."""

    def get_queryset(self):
        queryset = super().get_queryset().filter(is_superuser=False).select_related(None)
        return queryset.annotate(group_name=F("groups__name")).distinct()


class GoneMeanwhile(UserViewSet):
    """The user is deleted by somebody else right after `get_object()`."""

    def get_object(self):
        found = super().get_object()
        get_user_model().objects.filter(pk=found.pk).delete()
        return found


lock_router = SimpleRouter()
lock_router.register("plain-users", PlainUsersViewSet, basename="fourth-plain-user")
lock_router.register("gone", GoneMeanwhile, basename="fourth-gone")


class LockObjectTests(SessionTestCase):
    routes = (path("lock/", include(lock_router.urls)),)

    def writes(self, url):
        client = APIClient(raise_request_exception=False)
        self.assertEqual(login(client, self.staff, PASSWORD).status_code, 204)
        own = {"current_password": PASSWORD}
        return {
            "patch": client.patch(url, {"is_active": True}, format="json"),
            "put": client.put(url, {LOGIN: "other@example.it", "email": "other@example.it"}, format="json"),
            "mfa-reset": client.post(f"{url}mfa-reset/", own, format="json"),
            "reset-password": client.post(f"{url}reset-password/", {"confirm": True, **own}, format="json"),
            "delete": client.delete(url, own, format="json"),
        }

    def test_a_user_out_of_the_queryset_looks_like_one_that_does_not_exist(self):
        hidden = self.writes(f"/lock/plain-users/{self.root.pk}/")
        missing = self.writes("/lock/plain-users/99999999/")
        for name in hidden:
            with self.subTest(write=name):
                self.assertEqual(hidden[name].status_code, 404)
                self.assertEqual(hidden[name].content, missing[name].content)
        self.assertTrue(get_user_model().objects.filter(pk=self.root.pk, is_superuser=True).exists())

    def test_odd_ids_answer_404(self):
        for value in ("abc", "-1", "0", "1e3", "99999999999999999999999999", "%00", "1%20", "None"):
            for name, response in self.writes(f"/lock/plain-users/{value}/").items():
                with self.subTest(value=value, write=name):
                    self.assertEqual(response.status_code, 404, response.content[:200])

    def test_a_join_and_a_distinct_in_the_queryset_do_not_break_the_writes(self):
        target = make_user("target")
        target.groups.add(Group.objects.create(name="g"))
        url = f"/lock/plain-users/{target.pk}/"
        self.assertEqual(self.other.patch(url, {"is_active": False}, format="json").status_code, 200)
        self.assertFalse(get_user_model().objects.get(pk=target.pk).is_active)
        own = {"current_password": PASSWORD}
        self.assertEqual(self.other.post(f"{url}mfa-reset/", own, format="json").status_code, 204)
        self.assertEqual(self.other.delete(url, {"current_password": PASSWORD}, format="json").status_code, 204)

    def test_a_user_deleted_meanwhile_is_a_404_for_the_temporary_password_too(self):
        target = make_user("target")
        client = APIClient(raise_request_exception=False)
        self.assertEqual(login(client, self.staff, PASSWORD).status_code, 204)
        body = {"confirm": True, "current_password": PASSWORD}
        response = client.post(f"/lock/gone/{target.pk}/reset-password/", body, format="json")
        self.assertEqual(response.status_code, 404, response.content[:200])

    def test_the_queries_of_a_write(self):
        target = make_user("target")
        # 4 della richiesta, lettura, blocco, rilettura, scrittura; le altre 4 sono i savepoint delle due transazioni.
        with self.assertNumQueries(12):
            self.assertEqual(self.other.patch(detail(target), {"is_active": False}, format="json").status_code, 200)


@skipUnlessDBFeature("has_select_for_update")
class DeletionInFlightTests(TransactionTestCase):
    """A superuser deletes a user while a staff member writes on them: 404, never an error nor a row back."""

    def race(self, write):
        staff = make_user("staff", is_staff=True)
        target = make_user("target", email="t@example.it")
        deleted, never = threading.Event(), threading.Event()

        def delete():
            with transaction.atomic():
                get_user_model().objects.filter(pk=target.pk).delete()
                deleted.set()
                never.wait(timeout=WAIT)

        def act():
            api = APIClient(raise_request_exception=False)
            api.force_login(get_user_model().objects.get(pk=staff.pk))
            return write(api, target)

        deleter, actor = Worker(delete, "deleter"), Worker(act, "staff")
        for worker in (deleter, actor):
            worker.start()
        for worker in (deleter, actor):
            worker.ready.wait(JOIN)
        deleter.release()
        self.assertTrue(deleted.wait(JOIN))
        actor.release()
        for worker in (deleter, actor):
            worker.join(JOIN)
            self.assertFalse(worker.is_alive(), f"{worker.name} is stuck")
            self.assertIsNone(worker.error)
        self.assertFalse(get_user_model().objects.filter(pk=target.pk).exists())
        return actor.result

    def test_an_edit(self):
        response = self.race(lambda api, user: api.patch(detail(user), {"is_active": False}, format="json"))
        self.assertEqual(response.status_code, 404, response.content[:200])

    def test_a_deletion(self):
        own = {"current_password": PASSWORD}
        response = self.race(lambda api, user: api.delete(detail(user), own, format="json"))
        self.assertEqual(response.status_code, 404, response.content[:200])

    def test_a_reset_of_the_second_factor(self):
        own = {"current_password": PASSWORD}
        response = self.race(lambda api, user: api.post(f"{detail(user)}mfa-reset/", own, format="json"))
        self.assertEqual(response.status_code, 404, response.content[:200])

    def test_a_temporary_password(self):
        body = {"confirm": True, "current_password": PASSWORD}
        response = self.race(lambda api, user: api.post(f"{detail(user)}reset-password/", body, format="json"))
        self.assertEqual(response.status_code, 404, response.content[:200])


class ManagementOfTheUsersTests(SessionTestCase):
    """The blocked staff member against the real management of the users."""

    def test_the_blocked_staff_member_manages_nobody(self):
        target = make_user("target")
        for response in (
            self.client.get(URL),
            self.client.options(URL),
            self.client.post(URL, {LOGIN: "new@example.it"}, format="json"),
            self.client.patch(detail(target), {"is_active": False}, format="json"),
            self.client.post(f"{detail(target)}reset-password/", {"confirm": True}, format="json"),
            self.client.post(f"{detail(target)}mfa-reset/"),
            self.client.delete(detail(target)),
        ):
            self.assert_blocked(response)
        self.assertTrue(get_user_model().objects.get(pk=target.pk).is_active)
        self.assertFalse(PasswordChangeRequired.objects.filter(user=target).exists())
        self.assertEqual(IsStaff, UserViewSet.permission_classes[0])
        self.assertTrue(issubclass(SessionAuthentication, UserViewSet.authentication_classes[0]))
