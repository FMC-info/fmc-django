"""
The common exception handler (common.exceptions): the answers of the database errors and of the blocked
deletions, and the log of the refused requests (L12): reserved numbers 90-95 and 99 in the domain of the app;
every 4xx of an anonymous request with a safe method (GET, HEAD, OPTIONS) and every anonymous 401, 403, 404,
406 and 429 go only to the console; so does every anonymous 4xx raised while DRF checks the request (before the
rate limit) and every 4xx of an anonymous write on a view without a rate limit of its own; the 4xx of anonymous
writes refused by a view with a limit, every 4xx of a logged user and every 5xx stay in the log; never the values
sent, the text of an exception or the names of the records. A ScopedRateThrottle without its scope is not a limit;
an authentication that refuses while the handler reads the user leaves the original answer; the console has the
path without the query string.
"""

from functools import partial
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.http import Http404
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import path
from django.utils import translation
from rest_framework import serializers, viewsets
from rest_framework.authentication import BaseAuthentication
from rest_framework.decorators import action, api_view, throttle_classes
from rest_framework.exceptions import (
    AuthenticationFailed,
    ErrorDetail,
    NotAuthenticated,
    NotFound,
    PermissionDenied,
    Throttled,
    ValidationError,
)
from rest_framework.permissions import AllowAny, BasePermission, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.routers import SimpleRouter
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate
from rest_framework.throttling import AnonRateThrottle, ScopedRateThrottle
from rest_framework.views import APIView

from fmc_django.auth.views import LoginView
from fmc_django.common.exceptions import (
    ANONYMOUS_CONSOLE_ONLY,
    CONSTRAINT,
    DENIED,
    FIELD_NAME_MAX_LENGTH,
    FIELDS_MAX_DEPTH,
    FIELDS_MAX_ITEMS,
    NOT_FOUND,
    PROTECTED,
    REFUSED,
    UNHANDLED,
    VALIDATION,
    ConfirmationRequired,
    _domain,
    describe_records,
    exception_handler,
)
from fmc_django.common.permissions import IsStaff
from fmc_django.common.reasons import validation_reasons
from fmc_django.common.viewsets import FilterByMapMixin
from fmc_django.system.log.models import Log
from tests.models import Entry, Folder, Memo

HANDLER = {**settings.REST_FRAMEWORK, "EXCEPTION_HANDLER": "fmc_django.common.exceptions.exception_handler"}
DOMAINS = {"SYS": "system", "TST": "tests", "APP": "application"}
# Un formato che nessuna vista serve: la negoziazione risponde 406 prima dei permessi.
UNSERVABLE = {"HTTP_ACCEPT": "application/xml"}
DATABASE_TEXT = "UNIQUE constraint failed: tests_entry.title secret-column"


class EntrySerializer(serializers.ModelSerializer):
    class Meta:
        model = Entry
        fields = ["id", "title", "folder"]
        # Senza il controllo del serializer l'errore arriva dal database, come per una gara fra due richieste.
        extra_kwargs = {"title": {"validators": []}}


class FolderSerializer(serializers.ModelSerializer):
    class Meta:
        model = Folder
        fields = ["id", "name"]


class EntryViewSet(viewsets.ModelViewSet):
    queryset = Entry.objects.all()
    serializer_class = EntrySerializer
    permission_classes = [IsAuthenticated]

    def perform_create(self, serializer):
        with transaction.atomic():  # un errore del database annulla solo questa scrittura
            serializer.save()


class FolderViewSet(FilterByMapMixin, viewsets.ModelViewSet):
    """Any user may try to delete: the answer for each of them is what is tested."""

    queryset = Folder.objects.all()
    serializer_class = FolderSerializer
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "folders_test"
    filter_map = {"name": "name"}


class StaffFolderViewSet(FolderViewSet):
    permission_classes = [IsStaff]


class DeclaredDomainViewSet(EntryViewSet):
    log_domain = "TST"


class RefusingView(APIView):
    """Anonymous write that always answers 400 and has no rate limit."""

    permission_classes = [AllowAny]
    throttle_classes = []

    def post(self, request):
        raise ValidationError({"name": "Wrong."})

    def get(self, request):
        raise RuntimeError("path /srv/secret")


class RefusingViewWithLimit(RefusingView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "refusing_test"


class RefusingViewAlwaysInConsole(RefusingViewWithLimit):
    """Same view with a limit, declared as noise of the browsers (like the CSP reports)."""

    anonymous_rejections_in_console = True


class InheritingView(APIView):
    """No throttle attribute at all: what it has comes from the settings (the global limit, if any)."""

    permission_classes = [AllowAny]

    def post(self, request):
        raise ValidationError({"name": "Wrong."})


class LimitedProjectBase(APIView):
    """A base of the project with a limit: its subclasses declare it too, by inheritance."""

    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "base_test"


class InheritingFromLimitedBaseView(LimitedProjectBase):
    def post(self, request):
        raise ValidationError({"name": "Wrong."})


class UnlimitedOverrideView(LimitedProjectBase):
    """Switches off the limit of its base: nothing of its own is left."""

    throttle_classes = []
    throttle_scope = None

    def post(self, request):
        raise ValidationError({"name": "Wrong."})


class ScopeOnlyView(InheritingView):
    """Only a `throttle_scope`, with the classes of the settings."""

    throttle_scope = "scope_only_test"


class RaisingView(APIView):
    """Raises what the test says through the `raised` attribute, for a logged user or anonymous."""

    permission_classes = [AllowAny]
    throttle_classes = []
    raised = None

    def get(self, request):
        raise self.raised

    post = get


class PartialWriteEntryViewSet(EntryViewSet):
    """Two writes in the transaction of the view (D39): a folder, then the entry that the database refuses."""

    def perform_create(self, serializer):
        with transaction.atomic():
            Folder.objects.create(name="Partial")
            serializer.save()


class RefusingPermission(BasePermission):
    """Refuses with a 400 while DRF checks the request, before the rate limit."""

    def has_permission(self, request, view):
        raise ValidationError({"name": "Refused by the permission."})


class RefusedByPermissionView(RefusingViewWithLimit):
    permission_classes = [RefusingPermission]


class RefusedByInitialView(RefusingViewWithLimit):
    """An override of initial() that refuses before calling the one of DRF: the limit is not checked either."""

    def initial(self, request, *args, **kwargs):
        raise ValidationError({"name": "Refused before the checks."})


class MissingRateThrottle(AnonRateThrottle):
    """A throttle whose rate is not in the settings: building it raises ImproperlyConfigured."""

    scope = "missing_rate_test"


class BrokenThrottleView(RefusingView):
    throttle_classes = [MissingRateThrottle]


class BurstThrottle(AnonRateThrottle):
    """A limit of its own for the function views."""

    scope = "burst_test"


@api_view(["GET"])
def plain_function_view(request):
    raise ValidationError({"name": "Wrong."})


@api_view(["GET", "POST"])
@throttle_classes([BurstThrottle])
def limited_function_view(request):
    raise ValidationError({"name": "Wrong."})


class ActionViewSet(viewsets.ViewSet):
    """Two anonymous actions that always answer 400: one with a limit of its own (@action), one without."""

    permission_classes = [AllowAny]
    # as_view() accetta solo attributi che la classe ha già: serve per throttle_scope di @action.
    throttle_scope = None

    @action(detail=False, methods=["post"], throttle_classes=[ScopedRateThrottle], throttle_scope="refusing_test")
    def limited(self, request):
        raise ValidationError({"name": "Wrong."})

    @action(detail=False, methods=["post"])
    def unlimited(self, request):
        raise ValidationError({"name": "Wrong."})


class ScopedWithoutScopeView(RefusingView):
    """A ScopedRateThrottle without `throttle_scope`: DRF lets every request through, nothing is limited."""

    throttle_classes = [ScopedRateThrottle]


class OwnScopedThrottle(ScopedRateThrottle):
    """A subclass of the project: it reads the scope from the view like its base."""


class OwnScopedWithoutScopeView(RefusingView):
    throttle_classes = [OwnScopedThrottle]


class OwnScopedWithScopeView(OwnScopedWithoutScopeView):
    throttle_scope = "refusing_test"


class ParsingViewWithLimit(RefusingViewWithLimit):
    """Reads the body in the method of the view: a body that is not JSON is a ParseError (400)."""

    def post(self, request):
        return Response(request.data)


class FailingAuthentication(BaseAuthentication):
    """An authenticator that refuses every request (a wrong token)."""

    def authenticate(self, request):
        raise AuthenticationFailed("Wrong token.")


class FailingAuthenticationView(APIView):
    authentication_classes = [FailingAuthentication]
    permission_classes = [AllowAny]
    throttle_classes = []

    def get(self, request):
        return Response({})


class ExtraSerializer(serializers.Serializer):
    extra = serializers.DictField(child=serializers.IntegerField())


class DictView(APIView):
    """The keys of a DictField are chosen by the client."""

    permission_classes = [AllowAny]
    throttle_classes = []

    def post(self, request):
        ExtraSerializer(data=request.data).is_valid(raise_exception=True)


router = SimpleRouter()
router.register("entries", EntryViewSet, basename="entry")
router.register("partial-entries", PartialWriteEntryViewSet, basename="partial-entry")
router.register("declared", DeclaredDomainViewSet, basename="declared")
router.register("folders", FolderViewSet, basename="folder")
router.register("staff-folders", StaffFolderViewSet, basename="staff-folder")
router.register("actions", ActionViewSet, basename="action")
urlpatterns = [
    *router.urls,
    path("refusing/", RefusingView.as_view()),
    path("raising/", RaisingView.as_view()),
    path("dict/", DictView.as_view()),
]

settings_for_tests = {
    "ROOT_URLCONF": "tests.common.test_exceptions",
    "REST_FRAMEWORK": HANDLER,
    "FMC_LOG_DOMAINS": DOMAINS,
}


class RefusedRequestTestCase(TestCase):
    """Helpers to read the rows written by the handler."""

    def setUp(self):
        cache.clear()
        # Le viste di prova hanno uno scope di throttling: senza un rate il limite non si può calcolare.
        rates = patch.dict(
            ScopedRateThrottle.THROTTLE_RATES,
            dict.fromkeys(("folders_test", "refusing_test", "base_test", "burst_test"), "1000/min"),
        )
        rates.start()
        self.addCleanup(rates.stop)
        self.api = APIClient()
        user_model = get_user_model()
        self.staff = user_model.objects.create_user("staff", is_staff=True)
        self.superuser = user_model.objects.create_user("root", is_superuser=True)
        self.plain = user_model.objects.create_user("plain")

    def last_pk(self):
        last = Log.objects.order_by("-pk").first()
        return last.pk if last else 0

    def new_rows(self, before):
        return list(Log.objects.filter(pk__gt=before).order_by("pk"))

    def assert_only_in_the_console(self, call, expected_status):
        before = self.last_pk()
        with self.assertLogs("fmc_django.common.exceptions", level="INFO") as console:
            self.assertEqual(call().status_code, expected_status)
        self.assertIn("Refused anonymous request", console.output[0])
        self.assertEqual(self.new_rows(before), [])

    def assert_one_new_row(self, call, expected_status):
        before = self.last_pk()
        self.assertEqual(call().status_code, expected_status)
        self.assertEqual(len(self.new_rows(before)), 1)

    def anonymous_post(self, view):
        """An anonymous POST straight to a view function, as an endpoint would receive it."""
        return view(APIRequestFactory().post("/refusing/", {"name": "x"}, format="json"))


@override_settings(**settings_for_tests)
class DatabaseErrorTests(RefusedRequestTestCase):
    def test_a_database_error_is_a_400_with_a_generic_message(self):
        Entry.objects.create(title="taken")
        self.api.force_authenticate(self.staff)
        response = self.api.post("/entries/", {"title": "taken"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data,
            {"detail": "The database refused the operation: the data conflict with another record or a rule."},
        )
        self.assertEqual(Entry.objects.filter(title="taken").count(), 1)

    def test_the_text_of_the_database_is_never_in_the_answer_nor_in_the_log(self):
        self.api.force_authenticate(self.staff)
        before = self.last_pk()
        with patch("tests.common.test_exceptions.EntryViewSet.list", side_effect=IntegrityError(DATABASE_TEXT)):
            response = self.api.get("/entries/")
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("secret-column", str(response.data))
        self.assertNotIn("tests_entry", str(response.data))
        [row] = self.new_rows(before)
        self.assertEqual((row.code, row.action), ("SYSEN91W", "rejected"))
        self.assertNotIn("secret-column", f"{row.summary} {row.detail}")
        self.assertEqual(row.detail["info"], "400 GET IntegrityError")

    def test_the_message_is_in_the_language_of_the_request(self):
        self.api.force_authenticate(self.staff)
        with patch("tests.common.test_exceptions.EntryViewSet.list", side_effect=IntegrityError(DATABASE_TEXT)):
            with translation.override("it"):
                response = self.api.get("/entries/")
        self.assertEqual(
            response.data["detail"],
            "Il database ha rifiutato l'operazione: i dati sono in conflitto con un altro record o con una regola.",
        )

    def test_the_writes_are_undone_by_the_transaction_of_the_view_and_the_row_stays(self):
        # Il gestore non annulla niente: lo fa il transaction.atomic() della vista (D39), da cui l'errore esce.
        Entry.objects.create(title="taken")
        self.api.force_authenticate(self.staff)
        before = self.last_pk()
        response = self.api.post("/partial-entries/", {"title": "taken"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Folder.objects.filter(name="Partial").exists())
        self.assertEqual(Entry.objects.filter(title="taken").count(), 1)
        self.assertEqual([row.code for row in self.new_rows(before)], ["SYSEN91W"])

    def test_a_database_error_writes_its_traceback_in_the_console_without_the_text(self):
        # Spesso è un errore del codice: il traceback serve, il testo del database no (nomi, colonne, valori).
        self.api.force_authenticate(self.staff)
        with patch("tests.common.test_exceptions.EntryViewSet.list", side_effect=IntegrityError(DATABASE_TEXT)):
            with self.assertLogs("fmc_django.common.exceptions", level="WARNING") as console:
                self.assertEqual(self.api.get("/entries/").status_code, 400)
        [line] = console.output
        self.assertIn("Traceback (most recent call last)", line)
        self.assertIn("IntegrityError", line)
        self.assertIn("400 GET IntegrityError", line)
        self.assertNotIn("secret-column", line)
        self.assertNotIn("tests_entry", line)

    def test_a_real_constraint_writes_no_text_of_the_database_in_the_console(self):
        Entry.objects.create(title="taken")
        self.api.force_authenticate(self.staff)
        with self.assertLogs("fmc_django.common.exceptions", level="WARNING") as console:
            self.api.post("/entries/", {"title": "taken"}, format="json")
        self.assertIn("IntegrityError", console.output[0])
        # Il testo di SQLite («tests_entry.title») e di PostgreSQL («tests_entry_title_key», chiave e valore).
        self.assertNotIn("tests_entry", console.output[0])
        self.assertNotIn("(taken)", console.output[0])

    def test_the_log_row_of_a_real_constraint_has_the_table(self):
        Entry.objects.create(title="taken")
        self.api.force_authenticate(self.staff)
        before = self.last_pk()
        self.api.post("/entries/", {"title": "taken"}, format="json")
        [row] = self.new_rows(before)
        self.assertEqual((row.code, row.severity, row.entity), ("SYSEN91W", "W", "tests.Entry"))


@override_settings(**settings_for_tests)
class BlockedDeletionTests(RefusedRequestTestCase):
    def setUp(self):
        super().setUp()
        self.folder = Folder.objects.create(name="Folder of Alpha")
        for title in ("Zeta", "Alpha", "Beta"):
            Entry.objects.create(title=title, folder=self.folder)

    def delete(self, user, url=None):
        self.api.force_authenticate(user)
        return self.api.delete(url or f"/folders/{self.folder.pk}/")

    def test_staff_reads_the_names_of_the_linked_records(self):
        for user in (self.staff, self.superuser):
            with self.subTest(user=user.get_username()):
                response = self.delete(user)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(
                    response.data["detail"],
                    "This record cannot be deleted: 3 linked records depend on it. "
                    "Linked records: entry «Zeta», entry «Alpha», entry «Beta».",
                )
        self.assertTrue(Folder.objects.filter(pk=self.folder.pk).exists())

    def test_a_user_who_is_not_staff_gets_only_the_count(self):
        response = self.delete(self.plain)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["detail"], "This record cannot be deleted: 3 linked records depend on it.")
        for name in ("Alpha", "Beta", "Zeta", "Linked records"):
            self.assertNotIn(name, str(response.data))

    def test_an_anonymous_user_gets_only_the_count(self):
        response = self.delete(None)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["detail"], "This record cannot be deleted: 3 linked records depend on it.")

    def test_a_single_record_uses_the_singular(self):
        Entry.objects.exclude(title="Beta").delete()
        self.assertEqual(
            self.delete(self.plain).data["detail"], "This record cannot be deleted: 1 linked record depends on it."
        )

    def test_the_message_is_translated(self):
        with translation.override("it"):
            staff = self.delete(self.staff).data["detail"]
            plain = self.delete(self.plain).data["detail"]
        self.assertEqual(
            staff,
            "Questo record non può essere eliminato: 3 record collegati dipendono da esso. "
            "Record collegati: entry «Zeta», entry «Alpha», entry «Beta».",
        )
        self.assertEqual(plain, "Questo record non può essere eliminato: 3 record collegati dipendono da esso.")

    def test_no_name_ever_reaches_the_log(self):
        for user in (self.staff, self.plain):
            before = self.last_pk()
            self.delete(user)
            [row] = self.new_rows(before)
            self.assertEqual((row.code, row.action), ("SYSFD92W", "rejected"))
            text = f"{row.summary} {row.detail}"
            for name in ("Alpha", "Beta", "Zeta", "Folder of Alpha"):
                self.assertNotIn(name, text)
            self.assertEqual(row.detail["params"], {"method": "DELETE", "status": 400})
            self.assertEqual(row.detail["info"], "400 DELETE ProtectedError")

    def test_only_five_names_and_the_number_of_the_others(self):
        for index in range(4):
            Entry.objects.create(title=f"Extra {index}", folder=self.folder)
        detail = self.delete(self.staff).data["detail"]
        self.assertIn("7 linked records", detail)
        self.assertEqual(detail.count("entry «"), 5)
        self.assertTrue(detail.endswith(", +2."))

    def test_staff_endpoint_refuses_the_others_before_the_deletion(self):
        self.assertEqual(self.delete(self.plain, f"/staff-folders/{self.folder.pk}/").status_code, 403)
        self.assertEqual(self.delete(self.staff, f"/staff-folders/{self.folder.pk}/").status_code, 400)

    def test_a_deletion_that_is_not_blocked_works(self):
        free = Folder.objects.create(name="Free")
        self.assertEqual(self.delete(self.staff, f"/folders/{free.pk}/").status_code, 204)

    def test_a_blocked_deletion_is_not_a_bug_and_writes_no_traceback(self):
        with self.assertNoLogs("fmc_django.common.exceptions", level="WARNING"):
            self.assertEqual(self.delete(self.staff).status_code, 400)


@override_settings(**settings_for_tests)
class RestrictedDeletionTests(RefusedRequestTestCase):
    """RESTRICT blocks the deletion like PROTECT, with RestrictedError: same answer and same row."""

    def setUp(self):
        super().setUp()
        self.folder = Folder.objects.create(name="Folder of the memos")
        for title in ("Memo B", "Memo A"):
            Memo.objects.create(title=title, folder=self.folder)

    def delete(self, user):
        self.api.force_authenticate(user)
        return self.api.delete(f"/folders/{self.folder.pk}/")

    def test_staff_reads_the_names_of_the_linked_records(self):
        response = self.delete(self.staff)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data["detail"],
            "This record cannot be deleted: 2 linked records depend on it. Linked records: memo «Memo B», memo «Memo A».",
        )
        self.assertTrue(Folder.objects.filter(pk=self.folder.pk).exists())
        self.assertEqual(Memo.objects.count(), 2)

    def test_a_user_who_is_not_staff_gets_only_the_count(self):
        response = self.delete(self.plain)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["detail"], "This record cannot be deleted: 2 linked records depend on it.")

    def test_the_row_has_the_number_of_a_blocked_deletion_and_no_name(self):
        before = self.last_pk()
        self.delete(self.staff)
        [row] = self.new_rows(before)
        self.assertEqual((row.code, row.action, row.entity), ("SYSFD92W", "rejected", "tests.Folder"))
        self.assertEqual(row.detail["info"], "400 DELETE RestrictedError")
        text = f"{row.summary} {row.detail}"
        for name in ("Memo A", "Memo B", "Folder of the memos"):
            self.assertNotIn(name, text)


class DescribeRecordsTests(TestCase):
    def test_entity_and_name_with_the_rest_as_a_number(self):
        entries = [Entry.objects.create(title=f"E{index}") for index in range(7)]
        self.assertEqual(
            describe_records(entries),
            "entry «E0», entry «E1», entry «E2», entry «E3», entry «E4», +2",
        )
        self.assertEqual(describe_records(entries, limit=2), "entry «E0», entry «E1», +5")
        self.assertEqual(describe_records(entries[:5]), "entry «E0», entry «E1», entry «E2», entry «E3», entry «E4»")
        self.assertEqual(describe_records([]), "")

    def test_a_set_gives_always_the_same_text(self):
        # protected_objects è un insieme: l'ordine è per tabella e id, non quello dell'interprete.
        folder = Folder.objects.create(name="F")
        entry = Entry.objects.create(title="E")
        self.assertEqual(describe_records({entry, folder}), "entry «E», folder «F»")

    def test_long_names_are_cut_and_a_failing_str_does_not_break_the_answer(self):
        entry = Entry.objects.create(title="x" * 50)
        with patch.object(Entry, "__str__", lambda self: "y" * 200):
            self.assertEqual(describe_records([entry]), f"entry «{'y' * 79}…»")
        with patch.object(Entry, "__str__", side_effect=RuntimeError("boom")):
            self.assertEqual(describe_records([entry]), f"entry «#{entry.pk}»")


@override_settings(**settings_for_tests)
class RefusedRequestLogTests(RefusedRequestTestCase):
    def test_validation_error_logs_field_codes_but_not_the_values(self):
        self.api.force_authenticate(self.staff)
        before = self.last_pk()
        response = self.api.post("/entries/", {"title": "", "folder": "secret-value-123"}, format="json")
        self.assertEqual(response.status_code, 400)
        [row] = self.new_rows(before)
        self.assertEqual((row.code, row.action), ("SYSEN90W", "rejected"))
        self.assertEqual(
            [(reason["field"], reason["code"]) for reason in row.detail["reasons"]],
            [("title", "blank"), ("folder", "incorrect_type")],
        )
        self.assertIsNone(row.detail["data"])
        self.assertNotIn("secret-value-123", f"{row.summary} {row.detail}")

    def test_access_denied_of_a_logged_user_is_logged(self):
        before = self.last_pk()
        self.api.force_authenticate(self.plain)
        self.assertEqual(self.api.get("/staff-folders/").status_code, 403)
        self.assertEqual([row.code for row in self.new_rows(before)], ["SYSFD93W"])

    def test_not_found_is_logged_only_for_logged_users(self):
        before = self.last_pk()
        self.api.force_authenticate(self.plain)
        self.assertEqual(self.api.get("/entries/999999/").status_code, 404)
        self.assertEqual([row.code for row in self.new_rows(before)], ["SYSEN94W"])

    def test_method_not_allowed_is_refused(self):
        self.api.force_authenticate(self.staff)
        before = self.last_pk()
        self.assertEqual(self.api.delete("/entries/").status_code, 405)
        self.assertEqual([row.code for row in self.new_rows(before)], ["SYSEN95W"])

    def test_confirmation_and_authenticated_throttle_are_refused(self):
        self.api.force_authenticate(self.staff)
        for exc, status_code in ((ConfirmationRequired(), 409), (Throttled(), 429)):
            with self.subTest(status=status_code):
                before = self.last_pk()
                with patch("tests.common.test_exceptions.EntryViewSet.list", side_effect=exc):
                    self.assertEqual(self.api.get("/entries/").status_code, status_code)
                self.assertEqual([row.code for row in self.new_rows(before)], ["SYSEN95W"])

    def test_confirmation_required_is_a_409_with_its_own_code(self):
        exc = ConfirmationRequired({"conflicts": ["a", "b"]})
        self.assertEqual((exc.status_code, exc.default_code), (409, "confirm_required"))
        self.assertEqual(exc.detail["conflicts"], ["a", "b"])
        self.assertEqual(str(ConfirmationRequired().detail), "Confirmation required.")

    def test_unhandled_exception_logs_only_its_type(self):
        self.api.force_authenticate(self.staff)
        self.api.raise_request_exception = False
        before = self.last_pk()
        with patch("tests.common.test_exceptions.EntryViewSet.list", side_effect=RuntimeError("path /srv/secret")):
            self.assertEqual(self.api.get("/entries/").status_code, 500)
        [row] = self.new_rows(before)
        self.assertEqual((row.code, row.severity, row.action), ("SYSEN99E", "E", "error"))
        self.assertIn("RuntimeError", row.detail["info"])
        self.assertNotIn("secret", f"{row.summary} {row.detail}")

    def test_the_unhandled_exception_goes_up_to_django(self):
        self.api.force_authenticate(self.staff)
        with patch("tests.common.test_exceptions.EntryViewSet.list", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.api.get("/entries/")

    def test_rows_carry_the_table(self):
        self.api.force_authenticate(self.plain)
        before = self.last_pk()
        self.api.get("/staff-folders/")
        [row] = self.new_rows(before)
        self.assertEqual(row.entity, "tests.Folder")

    def test_a_failing_log_does_not_change_the_response(self):
        self.api.force_authenticate(self.plain)
        with patch("fmc_django.common.exceptions.log_event", side_effect=RuntimeError("log down")):
            with self.assertLogs("fmc_django.common.exceptions", level="ERROR"):
                self.assertEqual(self.api.get("/staff-folders/").status_code, 403)

    def test_a_failing_log_writes_its_traceback_in_the_console_without_the_text(self):
        # Il testo dell'errore del database può contenere i dati della riga: in console solo tipo e righe di codice.
        self.api.force_authenticate(self.plain)
        failure = IntegrityError("value too long: secret-value-123")
        with patch("fmc_django.common.exceptions.log_event", side_effect=failure):
            with self.assertLogs("fmc_django.common.exceptions", level="ERROR") as console:
                self.api.get("/staff-folders/")
        [line] = console.output
        self.assertIn("Could not log the outcome of the request: 403 GET PermissionDenied", line)
        self.assertIn("Traceback (most recent call last)", line)
        self.assertIn("IntegrityError", line)
        self.assertNotIn("secret-value-123", line)

    def test_the_keys_of_a_dict_field_never_reach_the_log(self):
        # The client chooses the keys of a DictField, also when they look like identifiers.
        self.api.force_authenticate(self.staff)
        before = self.last_pk()
        sent = {"mario.rossi@example.com": "x", "mario_rossi": "y"}
        response = self.api.post("/dict/", {"extra": sent}, format="json")
        self.assertEqual(response.status_code, 400)
        [row] = self.new_rows(before)
        self.assertEqual(
            [(reason["field"], reason["code"]) for reason in row.detail["reasons"]],
            [("extra.?", "invalid"), ("extra.?", "invalid")],
        )
        self.assertNotIn("mario", f"{row.summary} {row.detail}")
        self.assertNotIn("rossi", f"{row.summary} {row.detail}")

    def test_django_validation_errors_are_a_400(self):
        raising = patch.object(
            RaisingView, "raised", DjangoValidationError({"title": [DjangoValidationError("Bad", code="bad")]})
        )
        self.api.force_authenticate(self.staff)
        before = self.last_pk()
        with raising:
            response = self.api.get("/raising/")
        self.assertEqual((response.status_code, response.data), (400, {"title": ["Bad"]}))
        [row] = self.new_rows(before)
        self.assertEqual(
            (row.code, row.detail["reasons"]), ("SYSRQ90W", [{"field": "title", "label": "Title", "code": "bad"}])
        )

    def test_a_django_validation_error_without_fields_answers_in_detail(self):
        self.api.force_authenticate(self.staff)
        with patch.object(RaisingView, "raised", DjangoValidationError("Wrong state")):
            response = self.api.get("/raising/")
        self.assertEqual((response.status_code, response.data), (400, {"detail": ["Wrong state"]}))

    def test_django_permission_denied_and_404_are_handled_by_drf(self):
        self.api.force_authenticate(self.staff)
        for exc, status_code, code in (
            (DjangoPermissionDenied(), 403, "SYSRQ93W"),
            (Http404(), 404, "SYSRQ94W"),
        ):
            with self.subTest(status=status_code):
                before = self.last_pk()
                with patch.object(RaisingView, "raised", exc):
                    self.assertEqual(self.api.get("/raising/").status_code, status_code)
                self.assertEqual([row.code for row in self.new_rows(before)], [code])


@override_settings(**settings_for_tests)
class ObjectCodeOfARefusalTests(RefusedRequestTestCase):
    """The object of a refusal: the table of the view, `RQ` without one, `AU` for an access denied before any view."""

    def test_a_view_without_a_table_uses_rq(self):
        self.api.force_authenticate(self.staff)
        before = self.last_pk()
        self.assertEqual(self.api.post("/refusing/", {"name": "x"}, format="json").status_code, 400)
        [row] = self.new_rows(before)
        self.assertEqual((row.code, row.object_code, row.entity), ("SYSRQ90W", "RQ", ""))

    @override_settings(FMC_LOG_OBJECTS={"tests.Folder": "FD"})
    def test_a_table_without_a_code_uses_rq_and_keeps_the_table(self):
        self.api.force_authenticate(self.staff)
        before = self.last_pk()
        self.assertEqual(self.api.delete("/entries/").status_code, 405)
        [row] = self.new_rows(before)
        self.assertEqual((row.code, row.entity), ("SYSRQ95W", "tests.Entry"))

    def handle_without_a_view(self, exc):
        request = SimpleNamespace(user=self.plain, method="GET", path="/x/")
        before = self.last_pk()
        exception_handler(exc, {"request": request})
        [row] = self.new_rows(before)
        return row.code, row.entity

    def test_an_access_denied_before_any_view_uses_au(self):
        for exc in (NotAuthenticated(), AuthenticationFailed(), PermissionDenied(), DjangoPermissionDenied()):
            with self.subTest(exc=type(exc).__name__):
                self.assertEqual(self.handle_without_a_view(exc), ("SYSAU93W", ""))

    def test_another_refusal_without_a_view_uses_rq(self):
        self.assertEqual(self.handle_without_a_view(NotFound()), ("SYSRQ94W", ""))


@override_settings(**settings_for_tests)
class AnonymousRefusalTests(RefusedRequestTestCase):
    """Criteria of the rows of the anonymous 4xx (L12)."""

    def call_the_view(self, view_class, method="post"):
        request = getattr(APIRequestFactory(), method)("/refusing/", {"name": "x"}, format="json")
        return view_class.as_view()(request)

    def test_anonymous_access_denied_goes_only_to_the_console(self):
        for url in ("/staff-folders/", "/entries/"):
            with self.subTest(url=url):
                self.assert_only_in_the_console(partial(self.api.get, url), 403)

    def test_anonymous_not_authenticated_raised_by_a_view_goes_only_to_the_console(self):
        with patch.object(RaisingView, "raised", NotAuthenticated()):
            self.assert_only_in_the_console(partial(self.api.post, "/raising/"), 403)

    def test_anonymous_not_found_goes_only_to_the_console(self):
        self.assert_only_in_the_console(partial(self.api.get, "/folders/999999/"), 404)

    def test_anonymous_throttled_request_goes_only_to_the_console(self):
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {"folders_test": "1/min"}):
            self.api.get("/folders/")
            self.assert_only_in_the_console(partial(self.api.get, "/folders/"), 429)

    def test_anonymous_4xx_on_a_read_goes_only_to_the_console_whatever_the_status(self):
        # 400: un filtro che non si converte; 404: il record non c'è; 405: scrittura non prevista; 406: formato.
        cases = {
            400: lambda: self.api.get("/folders/?name=%00"),
            404: lambda: self.api.get("/folders/999999/"),
            406: lambda: self.api.get("/folders/", **UNSERVABLE),
        }
        for status_code, call in cases.items():
            with self.subTest(status=status_code):
                cache.clear()
                self.assert_only_in_the_console(call, status_code)

    def test_a_control_character_in_the_path_does_not_split_the_console_line(self):
        # "%0A" arriva decodificato in request.path: senza %r chiunque potrebbe scrivere una riga falsa nel log.
        with self.assertLogs("fmc_django.common.exceptions", level="INFO") as console:
            self.assertEqual(self.api.get("/folders/x%0AWARNING:forged:line/").status_code, 404)
        self.assertEqual(len(console.records), 1)
        self.assertNotIn("\n", console.output[0])
        self.assertIn(r"\n", console.output[0])

    def test_anonymous_4xx_on_head_and_options_goes_only_to_the_console(self):
        cases = {
            "HEAD 404": (lambda: self.api.head("/folders/999999/"), 404),
            "OPTIONS 406": (lambda: self.api.options("/folders/", **UNSERVABLE), 406),
        }
        for label, (call, status_code) in cases.items():
            with self.subTest(case=label):
                cache.clear()
                self.assert_only_in_the_console(call, status_code)

    def test_4xx_on_a_read_of_a_logged_user_is_logged(self):
        self.api.force_authenticate(self.plain)
        before = self.last_pk()
        self.assertEqual(self.api.get("/folders/", **UNSERVABLE).status_code, 406)
        self.assertEqual([row.code for row in self.new_rows(before)], ["SYSFD95W"])

    def test_406_of_a_user_logged_with_the_session_is_logged(self):
        # Il 406 nasce prima dell'autenticazione: l'utente si legge dopo, dalla sessione vera.
        self.api.force_login(self.staff)
        before = self.last_pk()
        self.assertEqual(self.api.get("/staff-folders/", **UNSERVABLE).status_code, 406)
        self.assertEqual([row.code for row in self.new_rows(before)], ["SYSFD95W"])

    def test_anonymous_unhandled_exception_on_a_read_is_logged(self):
        # Solo i 4xx anonimi in lettura vanno in console: un 500 resta nel log anche da anonimo.
        self.api.raise_request_exception = False
        before = self.last_pk()
        self.assertEqual(self.api.get("/refusing/").status_code, 500)
        self.assertEqual([(row.code, row.action) for row in self.new_rows(before)], [("SYSRQ99E", "error")])

    def test_anonymous_405_on_a_write_without_a_limit_goes_only_to_the_console(self):
        # Una scrittura anonima rifiutata resta nel log solo se la vista ha un limite di richieste.
        for method in ("put", "delete"):
            with self.subTest(method=method):
                self.assert_only_in_the_console(partial(getattr(self.api, method), "/refusing/"), 405)

    def test_anonymous_400_on_a_write_goes_only_to_the_console_without_a_limit(self):
        before = self.last_pk()
        with self.assertLogs("fmc_django.common.exceptions", level="INFO") as console:
            response = self.call_the_view(RefusingView)
        self.assertEqual(response.status_code, 400)
        self.assertIn("Refused anonymous request", console.output[0])
        self.assertEqual(self.new_rows(before), [])

    def test_anonymous_400_on_a_write_with_a_limit_stays_in_the_log(self):
        # La stessa vista con uno scope di throttling: il tetto è noto e la riga resta.
        before = self.last_pk()
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {"refusing_test": "100/min"}):
            response = self.call_the_view(RefusingViewWithLimit)
        self.assertEqual(response.status_code, 400)
        self.assertEqual([row.action for row in self.new_rows(before)], ["rejected"])

    def test_anonymous_405_on_a_write_with_a_limit_stays_in_the_log(self):
        before = self.last_pk()
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {"refusing_test": "100/min"}):
            response = self.call_the_view(RefusingViewWithLimit, method="put")
        self.assertEqual(response.status_code, 405)
        self.assertEqual([row.code for row in self.new_rows(before)], ["SYSRQ95W"])

    def test_anonymous_400_on_a_view_always_in_console_goes_only_to_the_console_even_with_a_limit(self):
        before = self.last_pk()
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {"refusing_test": "100/min"}):
            with self.assertLogs("fmc_django.common.exceptions", level="INFO") as console:
                response = self.call_the_view(RefusingViewAlwaysInConsole)
        self.assertEqual(response.status_code, 400)
        self.assertIn("Refused anonymous request", console.output[0])
        self.assertEqual(self.new_rows(before), [])

    def test_anonymous_500_on_a_view_always_in_console_is_logged(self):
        # L'attributo riguarda solo i 4xx: un errore del server resta nel log anche da anonimo.
        before = self.last_pk()
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {"refusing_test": "100/min"}):
            with patch.object(RefusingViewAlwaysInConsole, "post", side_effect=RuntimeError("boom")):
                with self.assertRaises(RuntimeError):
                    self.call_the_view(RefusingViewAlwaysInConsole)
        self.assertEqual([(row.code, row.action) for row in self.new_rows(before)], [("SYSRQ99E", "error")])

    def test_400_of_a_logged_user_on_a_view_always_in_console_is_logged(self):
        # L'attributo vale solo per gli anonimi: un utente autenticato lascia sempre la sua riga.
        before = self.last_pk()
        request = APIRequestFactory().post("/refusing/", {"name": "x"}, format="json")
        force_authenticate(request, user=self.staff)
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {"refusing_test": "100/min"}):
            response = RefusingViewAlwaysInConsole.as_view()(request)
        self.assertEqual(response.status_code, 400)
        self.assertEqual([row.action for row in self.new_rows(before)], ["rejected"])

    def test_anonymous_406_on_a_write_with_a_limit_goes_only_to_the_console(self):
        # La negoziazione risponde 406 prima del controllo del limite: il contatore non scende e niente fa da tetto.
        self.assert_only_in_the_console(
            lambda: self.api.post("/folders/", {"name": "x"}, format="json", **UNSERVABLE), 406
        )

    def test_406_on_a_write_of_a_logged_user_is_logged(self):
        self.api.force_authenticate(self.staff)
        self.assert_one_new_row(lambda: self.api.post("/folders/", {"name": "x"}, format="json", **UNSERVABLE), 406)

    def test_anonymous_4xx_raised_while_drf_checks_the_request_goes_only_to_the_console(self):
        # Un permesso o un initial() che rifiutano con un 400 su una vista con limite: il limite non è stato contato.
        for view_class in (RefusedByPermissionView, RefusedByInitialView):
            with self.subTest(view=view_class.__name__):
                self.assert_only_in_the_console(partial(self.call_the_view, view_class), 400)

    def test_the_same_4xx_raised_by_the_method_of_the_view_stays_in_the_log(self):
        self.assert_one_new_row(partial(self.call_the_view, RefusingViewWithLimit), 400)

    def test_a_base_of_the_project_with_a_limit_counts_without_a_global_limit(self):
        self.assert_one_new_row(partial(self.call_the_view, InheritingFromLimitedBaseView), 400)
        self.assert_only_in_the_console(partial(self.call_the_view, UnlimitedOverrideView), 400)

    def test_the_limit_of_an_action_counts_without_a_global_limit(self):
        self.assert_one_new_row(lambda: self.api.post("/actions/limited/"), 400)
        self.assert_only_in_the_console(lambda: self.api.post("/actions/unlimited/"), 400)

    def test_a_function_view_counts_only_with_its_own_limit(self):
        self.assert_only_in_the_console(partial(self.anonymous_post, plain_function_view), 405)
        self.assert_one_new_row(partial(self.anonymous_post, limited_function_view), 400)

    def test_a_limit_that_cannot_be_built_sends_the_refusal_to_the_console(self):
        # get_throttles() solleva ImproperlyConfigured (rate mancante): il gestore non deve sostituire l'eccezione.
        request = Request(APIRequestFactory().post("/refusing/"))
        before = self.last_pk()
        with self.assertLogs("fmc_django.common.exceptions", level="INFO") as console:
            response = exception_handler(
                ValidationError({"name": "Wrong."}), {"request": request, "view": BrokenThrottleView()}
            )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Refused anonymous request", console.output[0])
        self.assertEqual(self.new_rows(before), [])

    def test_a_406_before_the_csrf_check_of_the_login_stays_a_406(self):
        # Il 406 nasce prima dell'autenticazione: leggere l'utente la avvia, e il CSRF rifiuta. Resta il 406.
        factory = APIRequestFactory(enforce_csrf_checks=True)
        request = factory.post("/api/auth/login/", {"email": "a@example.com"}, format="json", **UNSERVABLE)
        self.assert_only_in_the_console(lambda: LoginView.as_view()(request), 406)

    def test_an_authentication_that_fails_after_a_406_leaves_the_406(self):
        request = APIRequestFactory().get("/failing/", **UNSERVABLE)
        self.assert_only_in_the_console(lambda: FailingAuthenticationView.as_view()(request), 406)

    def test_the_console_has_the_path_without_the_query_string(self):
        with patch.object(RaisingView, "raised", NotFound()):
            with self.assertLogs("fmc_django.common.exceptions", level="INFO") as console:
                self.assertEqual(self.api.get("/raising/?email=mario.rossi@example.com").status_code, 404)
        [line] = console.output
        self.assertIn("404 GET NotFound '/raising/'", line)
        self.assertNotIn("mario", line)
        self.assertNotIn("?", line)

    def test_a_scoped_throttle_without_a_scope_is_not_a_limit(self):
        # DRF fa passare ogni richiesta quando la vista non ha lo scope: niente fa da tetto.
        for view_class in (ScopedWithoutScopeView, OwnScopedWithoutScopeView):
            with self.subTest(view=view_class.__name__):
                self.assert_only_in_the_console(partial(self.call_the_view, view_class), 400)
        self.assert_one_new_row(partial(self.call_the_view, OwnScopedWithScopeView), 400)

    def test_a_body_that_is_not_json_is_a_refused_request(self):
        # Un corpo illeggibile non è una validazione (90): è un altro 4xx (95), senza codici per campo.
        before = self.last_pk()
        request = APIRequestFactory().post("/parsing/", data="{not json", content_type="application/json")
        response = ParsingViewWithLimit.as_view()(request)
        self.assertEqual(response.status_code, 400)
        [row] = self.new_rows(before)
        self.assertEqual((row.code, row.action), ("SYSRQ95W", "rejected"))
        self.assertEqual(row.detail["info"], "400 POST ParseError")
        self.assertIsNone(row.detail["data"])
        self.assertNotIn("not json", f"{row.summary} {row.detail}")

    def test_the_numbers_and_the_console_statuses(self):
        self.assertEqual(
            (VALIDATION, CONSTRAINT, PROTECTED, DENIED, NOT_FOUND, REFUSED, UNHANDLED), (90, 91, 92, 93, 94, 95, 99)
        )
        self.assertEqual(ANONYMOUS_CONSOLE_ONLY, frozenset({401, 403, 404, 406, 429}))


GLOBAL_LIMIT = {
    **HANDLER,
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.AnonRateThrottle"],
    "DEFAULT_THROTTLE_RATES": {**HANDLER["DEFAULT_THROTTLE_RATES"], "anon": "1000/min"},
}


@override_settings(**{**settings_for_tests, "REST_FRAMEWORK": GLOBAL_LIMIT})
class AnonymousRefusalWithGlobalLimitTests(RefusedRequestTestCase):
    """With a global limit (bartolomeo: AnonRateThrottle) every view has a throttle: only the one declared by the
    view itself tells it from the others (L12), otherwise every anonymous 4xx would fill the database."""

    def setUp(self):
        super().setUp()
        # Come in un progetto con il limite globale: APIView lo eredita dalle impostazioni all'import.
        for patcher in (
            patch.object(APIView, "throttle_classes", [AnonRateThrottle]),
            patch.dict(AnonRateThrottle.THROTTLE_RATES, {"anon": "1000/min", "base_test": "1000/min"}),
            patch.dict(ScopedRateThrottle.THROTTLE_RATES, {"scope_only_test": "1000/min"}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def call_the_view(self, view_class, method="post"):
        request = getattr(APIRequestFactory(), method)("/refusing/", {"name": "x"}, format="json")
        return view_class.as_view()(request)

    def assert_console_only(self, view_class, expected_status, method="post"):
        before = self.last_pk()
        with self.assertLogs("fmc_django.common.exceptions", level="INFO") as console:
            self.assertEqual(self.call_the_view(view_class, method).status_code, expected_status)
        self.assertIn("Refused anonymous request", console.output[0])
        self.assertEqual(self.new_rows(before), [])

    def assert_one_row(self, view_class, expected_status, method="post"):
        before = self.last_pk()
        self.assertEqual(self.call_the_view(view_class, method).status_code, expected_status)
        self.assertEqual(len(self.new_rows(before)), 1)

    def test_the_global_limit_is_in_the_views_that_inherit_it(self):
        # Il presupposto: con il limite globale get_throttles() non è mai vuoto, quindi non distingue niente.
        self.assertTrue(InheritingView().get_throttles())
        self.assertEqual(RefusingView().get_throttles(), [])

    def test_400_and_405_on_a_view_without_a_limit_of_its_own_go_only_to_the_console(self):
        self.assert_console_only(InheritingView, 400)
        self.assert_console_only(InheritingView, 405, method="put")
        self.assert_console_only(RefusingView, 400)

    def test_a_view_with_its_own_throttle_classes_stays_in_the_log(self):
        self.assert_one_row(RefusingViewWithLimit, 400)
        self.assert_one_row(RefusingViewWithLimit, 405, method="put")

    def test_a_throttle_scope_without_a_scoped_throttle_is_not_a_limit(self):
        # Fra i limiti della vista (quello globale, AnonRateThrottle) nessuno legge lo scope: non limita niente.
        self.assert_console_only(ScopeOnlyView, 400)

    def test_a_throttle_scope_with_a_scoped_throttle_among_the_global_ones_stays_in_the_log(self):
        both = [AnonRateThrottle, ScopedRateThrottle]
        global_limit = {
            **GLOBAL_LIMIT,
            "DEFAULT_THROTTLE_CLASSES": [f"{cls.__module__}.{cls.__name__}" for cls in both],
        }
        with override_settings(REST_FRAMEWORK=global_limit), patch.object(APIView, "throttle_classes", both):
            self.assert_one_row(ScopeOnlyView, 400)
            # Senza lo scope il limite resta quello globale: solo console.
            self.assert_console_only(InheritingView, 400)

    def test_a_function_view_with_the_global_limit_has_no_limit_of_its_own(self):
        # @api_view copia nella sua classe il limite globale: non è un limite della vista.
        @api_view(["GET"])
        def function_view(request):
            raise ValidationError({"name": "Wrong."})

        self.assertEqual(function_view.cls.throttle_classes, [AnonRateThrottle])
        self.assert_only_in_the_console(partial(self.anonymous_post, function_view), 405)

    def test_a_function_view_with_its_own_throttle_classes_stays_in_the_log(self):
        self.assert_one_new_row(partial(self.anonymous_post, limited_function_view), 400)

    def test_a_406_on_a_function_view_goes_only_to_the_console(self):
        # Anche con un limite suo: la negoziazione rifiuta prima del controllo del limite.
        def unservable_post(view):
            return view(APIRequestFactory().post("/refusing/", {"name": "x"}, format="json", **UNSERVABLE))

        self.assert_only_in_the_console(partial(unservable_post, limited_function_view), 406)
        self.assert_only_in_the_console(partial(unservable_post, plain_function_view), 406)

    def test_a_declared_scoped_throttle_without_a_scope_is_not_a_limit(self):
        self.assert_console_only(ScopedWithoutScopeView, 400)
        self.assert_console_only(OwnScopedWithoutScopeView, 400)
        self.assert_one_row(OwnScopedWithScopeView, 400)

    def test_the_limit_of_an_action_counts_as_declared(self):
        self.assert_one_new_row(lambda: self.api.post("/actions/limited/"), 400)
        self.assert_only_in_the_console(lambda: self.api.post("/actions/unlimited/"), 400)

    def test_the_declared_limits_are_not_built(self):
        # Con un limite globale si leggono solo le classi: una rate mancante non fa fallire il gestore.
        request = Request(APIRequestFactory().post("/refusing/"))
        before = self.last_pk()
        response = exception_handler(
            ValidationError({"name": "Wrong."}), {"request": request, "view": BrokenThrottleView()}
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(self.new_rows(before)), 1)

    def test_a_view_that_inherits_the_limit_from_a_base_of_the_project_stays_in_the_log(self):
        self.assert_one_row(InheritingFromLimitedBaseView, 400)

    def test_a_view_that_switches_off_the_limit_of_its_base_goes_only_to_the_console(self):
        self.assert_console_only(UnlimitedOverrideView, 400)

    def test_a_limit_passed_to_as_view_counts_as_declared(self):
        before = self.last_pk()
        request = APIRequestFactory().post("/refusing/", {"name": "x"}, format="json")
        response = InheritingView.as_view(throttle_classes=[BurstThrottle])(request)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(self.new_rows(before)), 1)

    def test_a_logged_user_keeps_the_row_whatever_the_limit(self):
        before = self.last_pk()
        request = APIRequestFactory().post("/refusing/", {"name": "x"}, format="json")
        force_authenticate(request, user=self.plain)
        self.assertEqual(InheritingView.as_view()(request).status_code, 400)
        self.assertEqual(len(self.new_rows(before)), 1)

    def test_the_global_limit_is_read_when_the_error_happens(self):
        # Senza limite globale lo stesso tipo di vista conta con le sue classi, comunque ereditate.
        with override_settings(REST_FRAMEWORK=HANDLER):
            self.assert_one_row(InheritingView, 400)


class DomainTests(TestCase):
    """The domain of a row: `log_domain` of the view, then FMC_LOG_APP_DOMAINS, then the system domain."""

    def view(self, module="apps.contacts.api.views", **attrs):
        return type("View", (), {"__module__": module, **attrs})()

    def test_the_system_domain_when_nothing_matches(self):
        self.assertEqual(_domain(self.view()), "SYS")
        self.assertEqual(_domain(None), "SYS")

    @override_settings(FMC_LOG_SYSTEM_DOMAIN="APP")
    def test_the_system_domain_is_a_setting(self):
        self.assertEqual(_domain(self.view()), "APP")
        self.assertEqual(_domain(None), "APP")

    @override_settings(FMC_LOG_APP_DOMAINS={"apps.contacts": "CNT", "apps.company": "CMP"})
    def test_domain_from_the_module_of_the_view(self):
        self.assertEqual(_domain(self.view("apps.contacts.api.views")), "CNT")
        self.assertEqual(_domain(self.view("apps.contacts")), "CNT")
        self.assertEqual(_domain(self.view("apps.company.views")), "CMP")
        # un prefisso è un percorso di moduli, non un inizio di parola
        self.assertEqual(_domain(self.view("apps.contactsx.views")), "SYS")
        self.assertEqual(_domain(self.view("other.apps.contacts")), "SYS")

    def test_the_longest_prefix_wins_whatever_the_order_of_the_setting(self):
        for domains in (
            {"apps": "APP", "apps.contacts": "CNT", "apps.contacts.public": "PUB"},
            {"apps.contacts.public": "PUB", "apps.contacts": "CNT", "apps": "APP"},
        ):
            with self.subTest(order=list(domains)), override_settings(FMC_LOG_APP_DOMAINS=domains):
                self.assertEqual(_domain(self.view("apps.contacts.public.views")), "PUB")
                self.assertEqual(_domain(self.view("apps.contacts.views")), "CNT")
                self.assertEqual(_domain(self.view("apps.company.views")), "APP")

    @override_settings(FMC_LOG_APP_DOMAINS={"apps.contacts": "CNT"})
    def test_the_domain_declared_by_the_view_wins(self):
        self.assertEqual(_domain(self.view("apps.contacts.views", log_domain="CMP")), "CMP")
        # Una dichiarazione vuota non conta: si ripiega sul modulo.
        self.assertEqual(_domain(self.view("apps.contacts.views", log_domain="")), "CNT")
        self.assertEqual(_domain(self.view("apps.contacts.views", log_domain=None)), "CNT")

    def test_the_default_of_the_setting_is_empty(self):
        from fmc_django.common.settings import fmc_setting

        self.assertEqual(fmc_setting("FMC_LOG_APP_DOMAINS"), {})

    @override_settings(**settings_for_tests)
    def test_the_row_is_written_in_the_domain_of_the_view_declaration(self):
        api = APIClient()
        api.force_authenticate(get_user_model().objects.create_user("plain"))
        before = Log.objects.count()
        with patch("tests.common.test_exceptions.DeclaredDomainViewSet.list", side_effect=Throttled()):
            api.get("/declared/")
        row = Log.objects.order_by("-pk").first()
        self.assertEqual(Log.objects.count(), before + 1)
        self.assertEqual((row.code, row.domain), ("TSTEN95W", "TST"))

    @override_settings(**settings_for_tests, FMC_LOG_APP_DOMAINS={"tests.common": "APP"})
    def test_the_row_is_written_in_the_domain_of_the_app_setting(self):
        api = APIClient()
        api.force_authenticate(get_user_model().objects.create_user("plain"))
        api.get("/staff-folders/")
        self.assertEqual(Log.objects.order_by("-pk").first().code, "APPFD93W")

    @override_settings(**settings_for_tests, FMC_LOG_APP_DOMAINS={"tests.common": "APP"})
    def test_the_domain_of_the_view_wins_over_the_setting_in_the_row(self):
        api = APIClient()
        api.force_authenticate(get_user_model().objects.create_user("plain"))
        with patch("tests.common.test_exceptions.DeclaredDomainViewSet.list", side_effect=Throttled()):
            api.get("/declared/")
        self.assertEqual(Log.objects.order_by("-pk").first().code, "TSTEN95W")

    @override_settings(**settings_for_tests, FMC_LOG_SYSTEM_DOMAIN="TST")
    def test_the_row_falls_back_to_the_system_domain_setting(self):
        api = APIClient()
        api.force_authenticate(get_user_model().objects.create_user("plain"))
        api.get("/staff-folders/")
        self.assertEqual(Log.objects.order_by("-pk").first().code, "TSTFD93W")


class FieldReasonsTests(SimpleTestCase):
    """The reasons of a validation error raised without a serializer: names chosen by the code of the view."""

    def fields(self, exc):
        return [(reason.get("field"), reason["code"]) for reason in validation_reasons(exc)]

    def test_django_validation_error_by_field_and_as_list(self):
        by_field = DjangoValidationError({"year": [DjangoValidationError("Bad 2026", code="invalid_year")]})
        self.assertEqual(self.fields(by_field), [("year", "invalid_year")])
        as_list = DjangoValidationError(["Value 'x' wrong", DjangoValidationError("y", code="required")])
        self.assertEqual(self.fields(as_list), [(None, "invalid"), (None, "required")])

    def test_drf_validation_error_codes(self):
        self.assertEqual(
            self.fields(ValidationError({"name": [ErrorDetail("Wrong.", code="blank")]})), [("name", "blank")]
        )
        self.assertEqual(self.fields(ValidationError("x", code="oops")), [(None, "oops")])

    def test_names_that_are_not_identifiers_are_hidden(self):
        exc = ValidationError({"extra": {"mario.rossi@example.com": ["x"], "Rossi Mario": ["x"], "count": ["x"]}})
        self.assertEqual(self.fields(exc), [("extra.?", "invalid"), ("extra.?", "invalid"), ("extra.count", "invalid")])
        self.assertEqual(
            self.fields(ValidationError({"tags": {0: ["x"], 3: ["x"]}})),
            [("tags.0", "invalid"), ("tags.3", "invalid")],
        )

    def test_long_names_and_codes_are_cut(self):
        long_name = "n" * 200
        [(name, code)] = self.fields(ValidationError({long_name: [ErrorDetail("x", code="c" * 200)]}))
        self.assertEqual(name, "n" * (FIELD_NAME_MAX_LENGTH - 1) + "…")
        self.assertEqual(code, "c" * (FIELD_NAME_MAX_LENGTH - 1) + "…")

    def test_the_entries_beyond_the_limit_are_only_counted(self):
        extra = FIELDS_MAX_ITEMS + 7
        reasons = validation_reasons(ValidationError({f"field_{index}": ["x"] for index in range(extra)}))
        self.assertEqual(len(reasons), FIELDS_MAX_ITEMS + 1)
        self.assertEqual(reasons[-1], {"code": "more", "count": 7})
        # many=True: the rows without errors make no item.
        rows = self.fields(ValidationError({"lines": [{"qty": ["x"]}] + [{}] * (extra - 1)}))
        self.assertEqual(rows, [("lines.0.qty", "invalid")])

    def test_the_depth_is_limited(self):
        nested = ["x"]
        for _ in range(FIELDS_MAX_DEPTH + 3):
            nested = {"inner": nested}
        [(name, _)] = self.fields(ValidationError({"outer": nested}))
        self.assertEqual(name.split("."), ["outer", *["inner"] * (FIELDS_MAX_DEPTH - 1), "…"])


class HandlerWithoutAViewTests(SimpleTestCase):
    def test_the_handler_is_usable_without_a_request_or_a_view(self):
        # Senza richiesta il chiamante conta come anonimo e senza vista non c'è un limite: solo console.
        with patch("fmc_django.common.exceptions.log_event") as log_event:
            with self.assertLogs("fmc_django.common.exceptions", level="INFO"):
                response = exception_handler(DjangoValidationError("Wrong"), {})
        self.assertEqual((response.status_code, response.data), (400, {"detail": ["Wrong"]}))
        log_event.assert_not_called()

    def test_an_exception_that_drf_does_not_handle_gives_none_and_is_logged(self):
        with patch("fmc_django.common.exceptions.log_event") as log_event:
            self.assertIsNone(exception_handler(RuntimeError("boom"), {}))
        code, action = log_event.call_args.args
        self.assertEqual((code.code, action), ("SYSRQ99E", "error"))
