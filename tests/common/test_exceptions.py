"""
The common exception handler (common.exceptions): the answers of the database errors and of the blocked
deletions, and the log of the refused requests (L12): reserved numbers 90-95 and 99 in the domain of the app;
every 4xx of an anonymous request with a safe method (GET, HEAD, OPTIONS) and every anonymous 401, 403, 404
and 429 go only to the console; so does every 4xx of an anonymous write on a view without a rate limit; the
4xx of anonymous writes on a view with a limit, every 4xx of a logged user and every 5xx stay in the log;
never the values sent, the text of an exception or the names of the records.
"""

from functools import partial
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
from rest_framework.exceptions import ErrorDetail, NotAuthenticated, Throttled, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.routers import SimpleRouter
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate
from rest_framework.throttling import AnonRateThrottle, ScopedRateThrottle
from rest_framework.views import APIView

from fmc_django.common.exceptions import (
    ANONYMOUS_CONSOLE_ONLY,
    CONSTRAINT,
    DENIED,
    NOT_FOUND,
    PROTECTED,
    REFUSED,
    UNHANDLED,
    VALIDATION,
    ConfirmationRequired,
    _domain,
    _field_codes,
    describe_records,
    exception_handler,
)
from fmc_django.common.permissions import IsStaff
from fmc_django.common.viewsets import FilterByMapMixin
from fmc_django.system.log.models import Log
from tests.models import Entry, Folder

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


router = SimpleRouter()
router.register("entries", EntryViewSet, basename="entry")
router.register("declared", DeclaredDomainViewSet, basename="declared")
router.register("folders", FolderViewSet, basename="folder")
router.register("staff-folders", StaffFolderViewSet, basename="staff-folder")
urlpatterns = [
    *router.urls,
    path("refusing/", RefusingView.as_view()),
    path("raising/", RaisingView.as_view()),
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
        rates = patch.dict(ScopedRateThrottle.THROTTLE_RATES, {"folders_test": "1000/min", "refusing_test": "1000/min"})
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
        self.assertEqual((row.code, row.action), ("SYSDB91W", "rejected"))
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

    def test_the_transaction_is_marked_for_rollback(self):
        self.api.force_authenticate(self.staff)
        with patch("tests.common.test_exceptions.EntryViewSet.list", side_effect=IntegrityError(DATABASE_TEXT)):
            with patch("fmc_django.common.exceptions.set_rollback") as set_rollback:
                self.api.get("/entries/")
        set_rollback.assert_called_once_with()

    def test_the_log_row_of_a_real_constraint_has_the_table(self):
        Entry.objects.create(title="taken")
        self.api.force_authenticate(self.staff)
        before = self.last_pk()
        self.api.post("/entries/", {"title": "taken"}, format="json")
        [row] = self.new_rows(before)
        self.assertEqual((row.code, row.type, row.entity), ("SYSDB91W", "W", "tests.Entry"))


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
            with self.subTest(user=user.username):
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
            self.assertEqual((row.code, row.action), ("SYSDB92W", "rejected"))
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
        self.assertEqual((row.code, row.action), ("SYSDB90W", "rejected"))
        self.assertIn("title", row.detail["data"]["fields"])
        self.assertIn("folder", row.detail["data"]["fields"])
        self.assertNotIn("secret-value-123", f"{row.summary} {row.detail}")

    def test_access_denied_of_a_logged_user_is_logged(self):
        before = self.last_pk()
        self.api.force_authenticate(self.plain)
        self.assertEqual(self.api.get("/staff-folders/").status_code, 403)
        self.assertEqual([row.code for row in self.new_rows(before)], ["SYSAU93W"])

    def test_not_found_is_logged_only_for_logged_users(self):
        before = self.last_pk()
        self.api.force_authenticate(self.plain)
        self.assertEqual(self.api.get("/entries/999999/").status_code, 404)
        self.assertEqual([row.code for row in self.new_rows(before)], ["SYSDB94W"])

    def test_method_not_allowed_is_refused(self):
        self.api.force_authenticate(self.staff)
        before = self.last_pk()
        self.assertEqual(self.api.delete("/entries/").status_code, 405)
        self.assertEqual([row.code for row in self.new_rows(before)], ["SYSDB95W"])

    def test_confirmation_and_authenticated_throttle_are_refused(self):
        self.api.force_authenticate(self.staff)
        for exc, status_code in ((ConfirmationRequired(), 409), (Throttled(), 429)):
            with self.subTest(status=status_code):
                before = self.last_pk()
                with patch("tests.common.test_exceptions.EntryViewSet.list", side_effect=exc):
                    self.assertEqual(self.api.get("/entries/").status_code, status_code)
                self.assertEqual([row.code for row in self.new_rows(before)], ["SYSDB95W"])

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
        self.assertEqual((row.code, row.type, row.action), ("SYSDB99E", "E", "error"))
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
        self.assertEqual((row.code, row.detail["data"]["fields"]), ("SYSDB90W", {"title": ["bad"]}))

    def test_a_django_validation_error_without_fields_answers_in_detail(self):
        self.api.force_authenticate(self.staff)
        with patch.object(RaisingView, "raised", DjangoValidationError("Wrong state")):
            response = self.api.get("/raising/")
        self.assertEqual((response.status_code, response.data), (400, {"detail": ["Wrong state"]}))

    def test_django_permission_denied_and_404_are_handled_by_drf(self):
        self.api.force_authenticate(self.staff)
        for exc, status_code, code in (
            (DjangoPermissionDenied(), 403, "SYSAU93W"),
            (Http404(), 404, "SYSDB94W"),
        ):
            with self.subTest(status=status_code):
                before = self.last_pk()
                with patch.object(RaisingView, "raised", exc):
                    self.assertEqual(self.api.get("/raising/").status_code, status_code)
                self.assertEqual([row.code for row in self.new_rows(before)], [code])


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
        self.assertEqual([row.code for row in self.new_rows(before)], ["SYSDB95W"])

    def test_406_of_a_user_logged_with_the_session_is_logged(self):
        # Il 406 nasce prima dell'autenticazione: l'utente si legge dopo, dalla sessione vera.
        self.api.force_login(self.staff)
        before = self.last_pk()
        self.assertEqual(self.api.get("/staff-folders/", **UNSERVABLE).status_code, 406)
        self.assertEqual([row.code for row in self.new_rows(before)], ["SYSDB95W"])

    def test_anonymous_unhandled_exception_on_a_read_is_logged(self):
        # Solo i 4xx anonimi in lettura vanno in console: un 500 resta nel log anche da anonimo.
        self.api.raise_request_exception = False
        before = self.last_pk()
        self.assertEqual(self.api.get("/refusing/").status_code, 500)
        self.assertEqual([(row.code, row.action) for row in self.new_rows(before)], [("SYSDB99E", "error")])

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
        self.assertEqual([row.code for row in self.new_rows(before)], ["SYSDB95W"])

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
        self.assertEqual([(row.code, row.action) for row in self.new_rows(before)], [("SYSDB99E", "error")])

    def test_400_of_a_logged_user_on_a_view_always_in_console_is_logged(self):
        # L'attributo vale solo per gli anonimi: un utente autenticato lascia sempre la sua riga.
        before = self.last_pk()
        request = APIRequestFactory().post("/refusing/", {"name": "x"}, format="json")
        force_authenticate(request, user=self.staff)
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {"refusing_test": "100/min"}):
            response = RefusingViewAlwaysInConsole.as_view()(request)
        self.assertEqual(response.status_code, 400)
        self.assertEqual([row.action for row in self.new_rows(before)], ["rejected"])

    def test_the_numbers_and_the_console_statuses(self):
        self.assertEqual(
            (VALIDATION, CONSTRAINT, PROTECTED, DENIED, NOT_FOUND, REFUSED, UNHANDLED), (90, 91, 92, 93, 94, 95, 99)
        )
        self.assertEqual(ANONYMOUS_CONSOLE_ONLY, frozenset({401, 403, 404, 429}))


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

    def test_a_view_with_its_own_throttle_scope_stays_in_the_log(self):
        self.assert_one_row(ScopeOnlyView, 400)

    def test_a_view_that_inherits_the_limit_from_a_base_of_the_project_stays_in_the_log(self):
        self.assert_one_row(InheritingFromLimitedBaseView, 400)

    def test_a_view_that_switches_off_the_limit_of_its_base_goes_only_to_the_console(self):
        self.assert_console_only(UnlimitedOverrideView, 400)

    def test_a_limit_passed_to_as_view_counts_as_declared(self):
        before = self.last_pk()
        request = APIRequestFactory().post("/refusing/", {"name": "x"}, format="json")
        response = InheritingView.as_view(throttle_classes=[ScopedRateThrottle])(request)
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
        self.assertEqual((row.code, row.service), ("TSTDB95W", "TST"))

    @override_settings(**settings_for_tests, FMC_LOG_APP_DOMAINS={"tests.common": "APP"})
    def test_the_row_is_written_in_the_domain_of_the_app_setting(self):
        api = APIClient()
        api.force_authenticate(get_user_model().objects.create_user("plain"))
        api.get("/staff-folders/")
        self.assertEqual(Log.objects.order_by("-pk").first().code, "APPAU93W")

    @override_settings(**settings_for_tests, FMC_LOG_APP_DOMAINS={"tests.common": "APP"})
    def test_the_domain_of_the_view_wins_over_the_setting_in_the_row(self):
        api = APIClient()
        api.force_authenticate(get_user_model().objects.create_user("plain"))
        with patch("tests.common.test_exceptions.DeclaredDomainViewSet.list", side_effect=Throttled()):
            api.get("/declared/")
        self.assertEqual(Log.objects.order_by("-pk").first().code, "TSTDB95W")

    @override_settings(**settings_for_tests, FMC_LOG_SYSTEM_DOMAIN="TST")
    def test_the_row_falls_back_to_the_system_domain_setting(self):
        api = APIClient()
        api.force_authenticate(get_user_model().objects.create_user("plain"))
        api.get("/staff-folders/")
        self.assertEqual(Log.objects.order_by("-pk").first().code, "TSTAU93W")


class FieldCodesTests(SimpleTestCase):
    def test_django_validation_error_by_field_and_as_list(self):
        by_field = DjangoValidationError({"year": [DjangoValidationError("Bad 2026", code="invalid_year")]})
        self.assertEqual(_field_codes(by_field), {"year": ["invalid_year"]})
        as_list = DjangoValidationError(["Value 'x' wrong", DjangoValidationError("y", code="required")])
        self.assertEqual(_field_codes(as_list), {"non_field_errors": ["invalid", "required"]})

    def test_drf_validation_error_codes(self):
        self.assertEqual(
            _field_codes(ValidationError({"name": [ErrorDetail("Wrong.", code="blank")]})), {"name": ["blank"]}
        )
        self.assertEqual(_field_codes(ValidationError("x", code="oops")), {"non_field_errors": ["oops"]})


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
        self.assertEqual((code.code, action), ("SYSDB99E", "error"))
