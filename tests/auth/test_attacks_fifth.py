"""Attack tests of a fifth reviewer on two fixes: the session always stopped by the middleware, the locked reset.

The reference is a project that uses only the session and inherits its views from the bases of the package. The
tests try what the files before this one did not:
- the answer kept on the request when the user changes inside the request (login, logout and login, a copy of the
  request, a user without id, a temporary password issued halfway);
- the way out of the block: a free user who enters as a blocked one, the pages of the admin, the ASGI handler, a
  database error that goes away, the sessions left open after the change;
- `reset-password` when it is refused or fails halfway: nothing changes, nothing leaks, the sessions stay open;
- `reset-password` against a promotion, a login and a change of the password made meanwhile, two resets together,
  two staff members who reset each other, a deletion that waits for the reset.

The classes with "InFlight" in the name run only on PostgreSQL (`select_for_update`).
"""

import copy
import logging
import threading
from unittest import mock

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth import login as django_login
from django.contrib.auth import logout as django_logout
from django.core.cache import cache
from django.db import DatabaseError, transaction
from django.http import HttpResponse
from django.test import AsyncClient, RequestFactory, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import include, path
from rest_framework.response import Response
from rest_framework.routers import SimpleRouter
from rest_framework.test import APIClient

from fmc_django.auth import passwords, signals
from fmc_django.auth import views as auth_views
from fmc_django.auth.forced_change import is_blocked
from fmc_django.auth.models import PasswordChangeRequired
from fmc_django.common import views as package
from fmc_django.common.permissions import IsClient
from tests.auth.users_api import UserViewSet
from tests.models import Document
from tests.urls import urlpatterns as test_urlpatterns

from .modes import EMAIL_LOGIN, LOGIN
from .test_attacks_fourth import SessionTestCase
from .test_attacks_independent import (
    CODE,
    HANDLER,
    JOIN,
    ME,
    NEW_PASSWORD,
    PASSWORD,
    WAIT,
    Leaks,
    Worker,
    detail,
    login,
    make_user,
    session_client,
    snapshot,
)

SET_PASSWORD = "/api/auth/users/set_password/"
SECRET = "reserved-data"
BACKEND = "fmc_django.auth.backends.ModelBackend"
QUESTION = "fmc_django.auth.forced_change.requires_password_change"

# Cosa è stato eseguito durante la richiesta: se il blocco regge resta vuoto.
RAN = []


class Inner(package.APIView):
    permission_classes = [IsClient]

    def get(self, request):
        RAN.append(request.user.pk)
        return Response({"data": SECRET, "user": request.user.pk})


inner = Inner.as_view()


def plain_page(request):
    RAN.append("page")
    return HttpResponse(SECRET)


async def async_page(request):
    RAN.append("async")
    return HttpResponse(SECRET)


def target_of(request):
    return get_user_model().objects.get(pk=request.GET["user"])


def enter_then_call(request):
    """A page that opens the session of a user and answers with a protected view, in the same request."""
    django_login(request, target_of(request), backend=BACKEND)
    return inner(request)


def leave_enter_then_call(request):
    django_logout(request)
    return enter_then_call(request)


def call_with_a_copy(request):
    """A page that calls a protected view on a copy of the request, for another user (a batch, an export)."""
    copied = copy.copy(request)
    copied.user = target_of(request)
    return inner(copied)


def ask_then_issue(request):
    """The protected view runs twice: before and after the user of the request gets a temporary password."""
    first = inner(request)
    passwords.set_temporary_password(get_user_model().objects.get(pk=request.user.pk))
    return HttpResponse(f"{first.status_code}")


def hold(event, seconds=WAIT):
    """Waits for something that the lock must prevent: with the lock the wait expires, and it is not an error."""
    event.wait(timeout=seconds)


# --- 1. La risposta ricordata sulla richiesta ----------------------------------------------------------------------------


class UserChangedInsideTheRequestTests(SessionTestCase):
    routes = (
        path("enter/", enter_then_call),
        path("switch/", leave_enter_then_call),
        path("copy/", call_with_a_copy),
        path("issue/", ask_then_issue),
        path("inner/", inner),
    )

    def setUp(self):
        super().setUp()
        RAN.clear()

    def test_whoever_becomes_the_user_of_the_request_is_asked_about(self):
        # `self.other` è già passato dal middleware come libero: la sua risposta non vale per chi arriva dopo.
        cases = [
            ("enter", APIClient()),
            ("enter", self.other),
            ("switch", self.entered(self.staff, PASSWORD)),
            ("copy", self.entered(self.staff, PASSWORD)),
        ]
        for name, client in cases:
            with self.subTest(page=name):
                self.assert_blocked(client.get(f"/{name}/", {"user": self.blocked.pk}))
                self.assertEqual(RAN, [])

    def test_the_control_a_free_user_enters_by_the_same_pages(self):
        for name in ("enter", "switch", "copy"):
            with self.subTest(page=name):
                response = self.entered(self.staff, PASSWORD).get(f"/{name}/", {"user": self.root.pk})
                self.assertEqual((response.status_code, response.json()["user"]), (200, self.root.pk))

    def test_a_password_issued_halfway_closes_the_next_request(self):
        self.assertEqual(self.other.get("/issue/").content, b"200")
        RAN.clear()
        for url in ("/inner/", ME):
            self.assertIn(self.other.get(url).status_code, (401, 403))
        self.assertEqual(RAN, [])

    def test_a_user_without_id_is_free_and_does_not_lend_the_answer(self):
        request = RequestFactory().get("/inner/")
        blocked = get_user_model().objects.get(pk=self.blocked.pk)
        self.assertFalse(is_blocked(request, get_user_model()()))
        self.assertTrue(is_blocked(request, blocked))
        self.assertFalse(is_blocked(request, get_user_model()()))
        self.assertTrue(is_blocked(request, blocked))

    def test_a_free_session_that_enters_as_a_blocked_user_is_blocked(self):
        body = {LOGIN: self.blocked.get_username(), "password": self.temporary}
        self.assertEqual(self.other.post("/api/auth/login/", body, format="json").status_code, 204)
        self.assert_blocked(self.other.get("/inner/"))
        self.assertEqual(self.other.get(ME).json()["id"], self.blocked.pk)

    def test_a_row_written_after_the_answer_holds_from_the_next_request(self):
        self.assertEqual(self.other.get("/inner/").status_code, 200)
        PasswordChangeRequired.objects.create(user=self.staff)
        self.assert_blocked(self.other.get("/inner/"))
        PasswordChangeRequired.objects.filter(user=self.staff).delete()
        self.assertEqual(self.other.get("/inner/").status_code, 200)


# --- 2. Le altre porte e la via d'uscita ------------------------------------------------------------------------------------


class WaysInAndOutTests(SessionTestCase):
    routes = (
        path("site-admin/", admin.AdminSite(name="fifth").urls),
        path("plain/", plain_page),
        path("async/", async_page),
        path("inner/", inner),
    )

    def setUp(self):
        super().setUp()
        RAN.clear()

    def test_the_pages_of_the_admin_are_blocked_and_the_exit_of_the_api_works(self):
        for url in ("", "login/", "logout/", "password_change/", "jsi18n/", "anything/else/"):
            for method in ("get", "post"):
                with self.subTest(url=url, method=method):
                    self.assert_blocked(getattr(self.client, method)(f"/site-admin/{url}"))
        self.assertEqual(self.client.post("/api/auth/logout/").status_code, 204)
        self.assertEqual(self.client.get("/plain/").status_code, 200)

    async def _through_asgi(self, session_key, url):
        client = AsyncClient()
        client.cookies["sessionid"] = session_key
        return await client.get(url)

    async def test_the_asgi_handler_blocks_the_session_too(self):
        blocked, free = self.client.cookies["sessionid"].value, self.other.cookies["sessionid"].value
        for url in ("/plain/", "/async/", "/inner/", "/nothing/"):
            with self.subTest(url=url):
                response = await self._through_asgi(blocked, url)
                self.assertEqual((response.status_code, response.json().get("code")), (403, CODE))
        self.assertEqual(RAN, [])
        for url in ("/plain/", "/async/", "/inner/"):
            with self.subTest(free=url):
                self.assertEqual((await self._through_asgi(free, url)).status_code, 200)

    def test_the_change_closes_the_other_blocked_sessions_and_frees_the_user(self):
        second = self.entered(self.blocked, self.temporary)
        body = {"current_password": self.temporary, "new_password": NEW_PASSWORD}
        self.assertEqual(self.client.post(SET_PASSWORD, body, format="json").status_code, 204)
        for client in (self.client, second):
            self.assertIn(client.get(ME).status_code, (401, 403))
            self.assertIn(client.get("/inner/").status_code, (401, 403))
        self.assertEqual(RAN, [])
        fresh = self.entered(self.blocked, NEW_PASSWORD)
        self.assertEqual(fresh.get("/inner/").status_code, 200)
        self.assertIs(fresh.get(ME).json()["password_change_required"], False)
        self.assertEqual(login(APIClient(), self.blocked, self.temporary).status_code, 400)

    def test_an_error_of_the_database_stops_the_request_and_leaves_nobody_out(self):
        with self.assertLogs("fmc_django", level="ERROR") as logs:
            with mock.patch(QUESTION, side_effect=DatabaseError("value-of-a-user")):
                for client in (self.client, self.other):
                    for url in ("/plain/", "/inner/", "/nothing/"):
                        self.assertEqual(client.get(url).status_code, 403)
                # Chi è bloccato esce anche così: le rotte ammesse non fanno la domanda.
                leaving = self.entered(self.blocked, self.temporary)
                self.assertEqual(leaving.post("/api/auth/logout/").status_code, 204)
                self.assertEqual(APIClient().get("/plain/").status_code, 200)
        self.assertNotIn("value-of-a-user", "".join(logs.output))
        RAN.clear()
        self.assertEqual(self.other.get("/inner/").status_code, 200)
        self.assert_blocked(self.client.get("/inner/"))
        self.assertEqual(RAN, [self.staff.pk])

    def test_an_error_while_reading_the_user_does_not_let_the_request_go_on(self):
        with self.assertLogs("fmc_django", level="ERROR"):
            with mock.patch(f"{BACKEND}.get_user", side_effect=DatabaseError("down")):
                for client in (self.client, self.other):
                    for url in ("/plain/", "/inner/", ME):
                        self.assertEqual(client.get(url).status_code, 403)
        self.assertEqual(RAN, [])
        # La sessione non si è persa: finito il guasto tutto torna come prima.
        self.assertEqual(self.other.get("/plain/").status_code, 200)
        self.assertEqual(self.client.get(ME).status_code, 200)

    @override_settings(REST_FRAMEWORK=HANDLER)
    def test_a_blocked_write_runs_nothing_whatever_the_body(self):
        for body, kind in ((b"{", "application/json"), (b"\xff\xfe", "text/plain"), (b"a=1", "x/y")):
            with self.subTest(kind=kind):
                self.assert_blocked(self.client.generic("POST", "/inner/", body, content_type=kind))
        self.assertEqual(RAN, [])


# --- 3. `reset-password` rifiutato o interrotto a metà ---------------------------------------------------------------------------


class NoSuperusers(UserViewSet):
    """The project does not show the superusers to the staff."""

    def get_queryset(self):
        return super().get_queryset().filter(is_superuser=False)


class PromotedMeanwhile:
    """The user becomes a superuser between the read and the lock."""

    def get_object(self):
        found = super().get_object()
        get_user_model().objects.filter(pk=found.pk).update(is_superuser=True)
        return found


class PromotedAndHidden(PromotedMeanwhile, NoSuperusers):
    pass


class PromotedAndShown(PromotedMeanwhile, UserViewSet):
    pass


class FewColumns(UserViewSet):
    def get_queryset(self):
        return super().get_queryset().only("id")


router = SimpleRouter()
router.register("hidden", PromotedAndHidden, basename="fifth-hidden")
router.register("shown", PromotedAndShown, basename="fifth-shown")
router.register("few", FewColumns, basename="fifth-few")
router.register("no-superusers", NoSuperusers, basename="fifth-no-superusers")


class ResetTestCase(SessionTestCase):
    routes = (path("fifth/", include(router.urls)),)

    def setUp(self):
        super().setUp()
        self.target = make_user("target", email="t@example.it")
        self.open = self.entered(self.target, PASSWORD)
        self.api = APIClient(raise_request_exception=False)
        self.assertEqual(login(self.api, self.staff, PASSWORD).status_code, 204)
        self.issued = []
        signals.temporary_password_issued.connect(self.record, weak=False)
        self.addCleanup(signals.temporary_password_issued.disconnect, self.record)

    def record(self, sender, **kwargs):
        self.issued.append(kwargs["user"].pk)

    def reset(self, url, client=None, **body):
        body["current_password"] = PASSWORD
        return (client or self.api).post(f"{url}reset-password/", body, format="json")

    def assert_untouched(self, user, before):
        self.assertEqual(snapshot(user), before)
        self.assertEqual(self.issued, [])


class RefusedResetTests(ResetTestCase):
    def test_without_the_confirmation_nothing_happens(self):
        before = snapshot(self.target)
        with mock.patch.object(passwords, "generate_temporary_password") as generated:
            response = self.reset(detail(self.target))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(generated.call_count, 0)
        self.assertNotIn("temporary_password", response.json())
        self.assert_untouched(self.target, before)
        self.assertEqual(self.open.get(ME).status_code, 200, "the refused reset closed the session of the user")
        # Dopo la conferma la sessione si chiude e la password nuova funziona.
        response = self.reset(detail(self.target), confirm=True)
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.open.get(ME).status_code, (401, 403))
        self.assert_blocked(self.entered(self.target, response.json()["temporary_password"]).get("/api/auth/mfa/"))

    def test_the_hierarchy_comes_before_the_confirmation(self):
        boss = make_user("boss", email="boss@example.it", is_superuser=True)
        before = snapshot(boss)
        for body in ({}, {"confirm": False}, {"confirm": True}):
            with self.subTest(body=body):
                self.assertEqual(self.reset(detail(boss), **body).status_code, 403)
                self.assertEqual(self.reset(detail(self.staff), **body).status_code, 403)
                self.assertEqual(self.reset(detail(self.root), session_client(self.root), **body).status_code, 403)
        self.assert_untouched(boss, before)

    def test_a_user_promoted_meanwhile_keeps_the_password(self):
        missing = self.reset("/fifth/hidden/99999999/", confirm=True)
        self.assertEqual(missing.status_code, 404)
        for name, expected in (("hidden", 404), ("shown", 403)):
            for body in ({}, {"confirm": True}):
                with self.subTest(view=name, body=body):
                    get_user_model().objects.filter(pk=self.target.pk).update(is_superuser=False)
                    response = self.reset(f"/fifth/{name}/{self.target.pk}/", **body)
                    self.assertEqual(response.status_code, expected, response.content)
                    if expected == 404:
                        self.assertEqual(response.content, missing.content, "the answer tells a hidden user")
                    self.assertTrue(get_user_model().objects.get(pk=self.target.pk).check_password(PASSWORD))
                    self.assertFalse(PasswordChangeRequired.objects.filter(user=self.target).exists())
        self.assertEqual(self.issued, [])

    def test_a_wrong_body_does_not_tell_a_hidden_user_from_a_missing_one(self):
        for body in ({"confirm": "perhaps"}, {"confirm": None}, {"confirm": []}, {}):
            with self.subTest(body=body):
                hidden = self.reset(f"/fifth/no-superusers/{self.root.pk}/", **body)
                missing = self.reset("/fifth/no-superusers/99999999/", **body)
                self.assertEqual((hidden.status_code, hidden.content), (404, missing.content))

    def test_a_queryset_with_few_columns_gives_a_password_that_works(self):
        response = self.reset(f"/fifth/few/{self.target.pk}/", confirm=True)
        self.assertEqual(response.status_code, 200, response.content)
        stored = get_user_model().objects.get(pk=self.target.pk)
        self.assertTrue(stored.check_password(response.json()["temporary_password"]))
        self.assertEqual(stored.email, "t@example.it")
        self.assertEqual(self.issued, [self.target.pk])

    def test_a_new_reset_closes_the_blocked_session_of_the_one_before(self):
        fresh = self.reset(detail(self.blocked), confirm=True).json()["temporary_password"]
        for url in (ME, "/api/auth/mfa/"):
            response = self.client.get(url)
            self.assertIn(response.status_code, (401, 403))
            self.assertNotEqual(response.json().get("code"), CODE)
        body = {"current_password": self.temporary, "new_password": NEW_PASSWORD}
        self.assertIn(self.client.post(SET_PASSWORD, body, format="json").status_code, (401, 403))
        self.assertEqual(login(APIClient(), self.blocked, self.temporary).status_code, 400)
        self.assertEqual(login(APIClient(), self.blocked, fresh).status_code, 204)
        self.assertEqual(PasswordChangeRequired.objects.filter(user=self.blocked).count(), 1)


class Tracebacks(logging.Handler):
    """The console as it is really written, with the text of the exceptions."""

    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.texts = []

    def emit(self, record):
        self.texts.append(logging.Formatter("%(message)s").format(record))


@override_settings(REST_FRAMEWORK=HANDLER, FMC_LOG_DOMAINS={"SYS": "system"})
class FailedResetTests(ResetTestCase):
    """The row of the log cannot be written: the whole reset goes back, the generated password is never shown."""

    def fail_with(self, error):
        def fail(sender, **kwargs):
            raise error

        signals.temporary_password_issued.connect(fail, weak=False)
        self.addCleanup(signals.temporary_password_issued.disconnect, fail)
        return fail

    def test_nothing_changes_and_nothing_leaks(self):
        before = snapshot(self.target)
        self.fail_with(DatabaseError("log down"))
        leaks, console = Leaks(self), Tracebacks()
        logging.getLogger().addHandler(console)
        self.addCleanup(logging.getLogger().removeHandler, console)
        generated = []
        real = passwords.generate_temporary_password

        def keep(user=None):
            generated.append(real(user))
            return generated[-1]

        with mock.patch.object(passwords, "generate_temporary_password", side_effect=keep):
            response = self.reset(detail(self.target), confirm=True)
        self.assertEqual(response.status_code, 500)
        self.assertEqual(len(generated), 1)
        self.assertEqual(snapshot(self.target), before)
        self.assertEqual(self.open.get(ME).status_code, 200)
        self.assertEqual(login(APIClient(), self.target, generated[0]).status_code, 400)
        self.assertNotIn(generated[0].encode(), response.content)
        self.assertTrue(console.texts)
        self.assertTrue(all(generated[0] not in text for text in console.texts))
        leaks.assert_nowhere(self, generated[0])

    def test_a_failed_new_reset_leaves_the_temporary_password_before_it(self):
        row = PasswordChangeRequired.objects.get(user=self.blocked)
        fail = self.fail_with(RuntimeError("log down"))
        self.assertEqual(self.reset(detail(self.blocked), confirm=True).status_code, 500)
        self.assertEqual(PasswordChangeRequired.objects.get(user=self.blocked).created_at, row.created_at)
        self.assertEqual(self.client.get(ME).status_code, 200)
        self.assert_blocked(self.client.get("/api/auth/mfa/"))
        signals.temporary_password_issued.disconnect(fail)
        self.assertEqual(self.reset(detail(self.blocked), confirm=True).status_code, 200)


class LoginAcrossTheResetTests(ResetTestCase):
    def test_a_login_checked_before_the_reset_opens_no_session_after_it(self):
        # Password vecchia giusta, poi il reset dello staff, poi l'apertura della sessione con l'utente già letto.
        issued = []

        def reset_then_login(request, user, *args, **kwargs):
            issued.append(passwords.issue_temporary_password(self.staff, user, confirmed=True))
            return django_login(request, user, *args, **kwargs)

        late = APIClient()
        with mock.patch.object(auth_views, "login", side_effect=reset_then_login):
            login(late, self.target, PASSWORD)
        for url in (ME, "/api/auth/mfa/"):
            self.assertIn(late.get(url).status_code, (401, 403))
        stored = get_user_model().objects.get(pk=self.target.pk)
        self.assertTrue(stored.check_password(issued[0]), "the login wrote the old password back")
        self.assertTrue(passwords.requires_password_change(stored))


# --- 4. Due richieste insieme, solo PostgreSQL --------------------------------------------------------------------------------------


@skipUnlessDBFeature("has_select_for_update")
@override_settings(ROOT_URLCONF=__name__)
class ResetInFlightTests(TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.first = make_user("first", is_staff=True)
        self.second = make_user("second", is_staff=True)
        self.target = make_user("target", email="t@example.it")

    def api(self, user):
        client = APIClient(raise_request_exception=False)
        client.force_authenticate(get_user_model().objects.get(pk=user.pk))
        return client

    def resetting(self, actor, target, url=None):
        body = {"confirm": True, "current_password": PASSWORD}
        return lambda: self.api(actor).post(f"{url or detail(target)}reset-password/", body, format="json")

    def run_together(self, *workers):
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.ready.wait(JOIN)
        for worker in workers:
            worker.release()
        for worker in workers:
            worker.join(JOIN)
            self.assertFalse(worker.is_alive(), f"{worker.name} is stuck")
            self.assertIsNone(worker.error, worker.name)
        return [worker.result for worker in workers]

    def when_issued(self, receiver):
        signals.temporary_password_issued.connect(receiver, weak=False)
        self.addCleanup(signals.temporary_password_issued.disconnect, receiver)

    def current(self, user):
        return get_user_model().objects.get(pk=user.pk)

    def test_two_resets_show_one_password_that_works(self):
        never = threading.Event()
        self.when_issued(lambda sender, **kwargs: hold(never, 0.5))
        answers = self.run_together(
            Worker(self.resetting(self.first, self.target), "first"),
            Worker(self.resetting(self.second, self.target), "second"),
        )
        self.assertEqual([answer.status_code for answer in answers], [200, 200])
        shown = [answer.json()["temporary_password"] for answer in answers]
        self.assertEqual(sum(self.current(self.target).check_password(value) for value in shown), 1)
        self.assertEqual(PasswordChangeRequired.objects.filter(user=self.target).count(), 1)

    def test_two_staff_members_who_reset_each_other_never_lose_a_password(self):
        # Ognuno blocca la riga dell'altro e scrive una riga con sé stesso come autore: PostgreSQL può annullarne
        # una (stallo). Chi riceve 200 ha una password che funziona, chi no non ha cambiato niente.
        meeting = threading.Barrier(2)

        def write_the_row(sender, **kwargs):
            try:
                meeting.wait(timeout=WAIT)
            except threading.BrokenBarrierError:
                pass
            Document.objects.create(title="reset", created_by=kwargs["actor"])

        self.when_issued(write_the_row)
        answers = self.run_together(
            Worker(self.resetting(self.first, self.second), "first"),
            Worker(self.resetting(self.second, self.first), "second"),
        )
        statuses = [answer.status_code for answer in answers]
        self.check_the_cross(statuses)
        for answer, user in zip(answers, (self.second, self.first), strict=True):
            if answer.status_code == 200:
                self.assertTrue(self.current(user).check_password(answer.json()["temporary_password"]))
                self.assertTrue(passwords.requires_password_change(user))
            else:
                self.assertTrue(self.current(user).check_password(PASSWORD))
                self.assertFalse(passwords.requires_password_change(user))
        self.assertEqual(Document.objects.count(), statuses.count(200))

    def check_the_cross(self, statuses):
        self.assertIn(200, statuses, "the two resets stopped each other")
        self.assertTrue(set(statuses) <= {200, 500}, statuses)

    def test_a_promotion_in_flight_hides_the_user_from_the_reset(self):
        promoted, never = threading.Event(), threading.Event()

        def promote():
            with transaction.atomic():
                get_user_model().objects.filter(pk=self.target.pk).update(is_superuser=True)
                promoted.set()
                hold(never)

        def reset():
            promoted.wait(JOIN)
            return self.resetting(self.first, self.target, f"/fifth/no-superusers/{self.target.pk}/")()

        _none, answer = self.run_together(Worker(promote, "promoter"), Worker(reset, "staff"))
        self.assertEqual(answer.status_code, 404, answer.content)
        self.assertTrue(self.current(self.target).check_password(PASSWORD))
        self.assertFalse(passwords.requires_password_change(self.target))

    def test_a_change_of_the_password_during_the_reset_does_not_win(self):
        locked, changed = threading.Event(), threading.Event()
        real = passwords.generate_temporary_password

        def generate(user=None):
            locked.set()
            hold(changed)
            return real(user)

        def change():
            api = self.api(self.target)
            locked.wait(JOIN)
            body = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
            response = api.post(SET_PASSWORD, body, format="json")
            changed.set()
            return response

        with mock.patch.object(passwords, "generate_temporary_password", side_effect=generate):
            reset, own = self.run_together(
                Worker(self.resetting(self.first, self.target), "staff"), Worker(change, "target")
            )
        self.assertEqual((reset.status_code, own.status_code), (200, 400), own.content)
        stored = self.current(self.target)
        self.assertTrue(stored.check_password(reset.json()["temporary_password"]))
        self.assertTrue(passwords.requires_password_change(stored))

    def test_a_deletion_waits_for_the_reset_and_leaves_no_row_behind(self):
        locked, never = threading.Event(), threading.Event()

        def wait(sender, **kwargs):
            locked.set()
            hold(never, 0.5)

        def delete():
            locked.wait(JOIN)
            return self.api(self.second).delete(detail(self.target), {"current_password": PASSWORD}, format="json")

        self.when_issued(wait)
        reset, deletion = self.run_together(
            Worker(self.resetting(self.first, self.target), "reset"), Worker(delete, "deletion")
        )
        self.assertEqual((reset.status_code, deletion.status_code), (200, 204), deletion.content)
        self.assertFalse(get_user_model().objects.filter(pk=self.target.pk).exists())
        self.assertFalse(PasswordChangeRequired.objects.filter(user_id=self.target.pk).exists())

    def test_an_edit_during_the_reset_keeps_the_password_and_the_edit(self):
        locked, never = threading.Event(), threading.Event()
        value = "new@example.it" if EMAIL_LOGIN else "new-name"

        def wait(sender, **kwargs):
            locked.set()
            hold(never, 0.5)

        def edit():
            locked.wait(JOIN)
            # With the email login the edit changes the email, so it carries the password of who acts.
            body = {LOGIN: value, "current_password": PASSWORD}
            return self.api(self.second).patch(detail(self.target), body, format="json")

        self.when_issued(wait)
        reset, edited = self.run_together(
            Worker(self.resetting(self.first, self.target), "reset"), Worker(edit, "edit")
        )
        self.assertEqual((reset.status_code, edited.status_code), (200, 200), edited.content)
        stored = self.current(self.target)
        self.assertEqual(stored.get_username(), value)
        self.assertTrue(stored.check_password(reset.json()["temporary_password"]))


urlpatterns = [path("fifth/", include(router.urls)), *test_urlpatterns]
