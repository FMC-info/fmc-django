"""Row lock on the user (D39): password reset and deletion against a request running at the same time.

Only on a database with `select_for_update` (PostgreSQL): on SQLite the lock does nothing and the
whole class is skipped with that reason. Each thread has its own connection, closed at the end.

The interleaving is forced: where the code does not hold the lock the two threads meet in the middle
of the critical section; where it holds the lock one of them stays stopped on the row, and the
expiry of the wait is the proof that it was stopped (a wait that expires is never an error).
"""

import threading
from unittest import mock

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.contrib.auth.models import update_last_login
from django.core.cache import cache
from django.db import DatabaseError, connection, transaction
from django.test import TransactionTestCase, override_settings, skipUnlessDBFeature
from rest_framework.exceptions import PermissionDenied
from rest_framework.test import APIClient

from fmc_django.auth import mfa, passwords, signals, users
from fmc_django.auth.models import BackupCode, PasswordChangeRequired, TotpDevice, WebAuthnCredential
from tests.models import Document

from .fake_passkey import FakePasskey
from .test_mfa import current_code
from .test_temporary_password import PASSWORD, make_user

URL = "/api/manage/accounts/users/"
# Quanto aspetta chi deve incontrare l'altro thread: scaduto, l'altro era fermo sul blocco.
WAIT = 2
# Tetto per non restare appesi se un thread si blocca davvero.
JOIN = 30


class Worker(threading.Thread):
    """A thread that keeps its result or its exception and closes its own connection.

    It opens the connection and waits for `release()` before it works: opening a connection from a
    new thread can take seconds and would spoil the timing the tests force.
    """

    def __init__(self, work, name):
        super().__init__(name=name)
        self.work = work
        self.result = None
        self.error = None
        self.ready = threading.Event()
        self.go = threading.Event()

    def run(self):
        try:
            connection.ensure_connection()
            self.ready.set()
            self.go.wait(JOIN)
            self.result = self.work()
        except BaseException as error:  # noqa: BLE001 - the test looks at it afterwards
            self.error = error
        finally:
            self.ready.set()
            connection.close()

    def release(self):
        self.go.set()


def launch(*workers):
    """Start the threads and wait until each has its connection."""
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.ready.wait(JOIN)


def finish(test, *workers):
    for worker in workers:
        worker.join(JOIN)
        test.assertFalse(worker.is_alive(), f"{worker.name} is stuck")


@skipUnlessDBFeature("has_select_for_update")
class SimultaneousTemporaryPasswordTests(TransactionTestCase):
    def setUp(self):
        self.first = make_user("first", is_staff=True)
        self.second = make_user("second", is_staff=True)
        self.target = make_user("target")

    def issue(self, actor):
        return lambda: passwords.issue_temporary_password(actor, self.target, confirmed=True)

    def test_two_resets_leave_one_valid_password_the_one_shown_last(self):
        # Non dipende dal blocco: il database serializza già i due UPDATE della stessa riga, quindi
        # anche senza `select_for_update` l'esito è coerente. Qui si controlla che i due reset
        # contemporanei non vadano in stallo né lascino due righe o due password valide.
        meeting = threading.Barrier(2)
        generated = {}
        order = []
        real = passwords.generate_temporary_password

        def meet_then_generate(user=None):
            # Senza blocco i due thread arrivano qui insieme; con il blocco il secondo è fermo
            # sulla riga e la barriera scade.
            try:
                meeting.wait(timeout=WAIT)
            except threading.BrokenBarrierError:
                pass
            password = real(user)
            generated[threading.current_thread().name] = password
            return password

        def on_issued(sender, **kwargs):
            order.append(threading.current_thread().name)

        signals.temporary_password_issued.connect(on_issued, weak=False)
        self.addCleanup(signals.temporary_password_issued.disconnect, on_issued)
        workers = [Worker(self.issue(self.first), "first"), Worker(self.issue(self.second), "second")]
        with mock.patch.object(passwords, "generate_temporary_password", side_effect=meet_then_generate):
            launch(*workers)
            for worker in workers:
                worker.release()
            finish(self, *workers)

        self.assertEqual([worker.error for worker in workers], [None, None])
        self.assertEqual(sorted(order), ["first", "second"])
        # Vale l'ultimo reset registrato: è la password che lo staff vede per ultima.
        last, earlier = order[-1], order[0]
        target = get_user_model().objects.get(pk=self.target.pk)
        self.assertEqual(
            [worker.result for worker in workers if worker.name == last],
            [generated[last]],
        )
        self.assertTrue(target.check_password(generated[last]))
        self.assertFalse(target.check_password(generated[earlier]))
        self.assertFalse(target.check_password(PASSWORD))
        self.assertEqual(PasswordChangeRequired.objects.filter(user=self.target).count(), 1)

    def test_a_promotion_to_superuser_in_flight_is_seen_by_the_reset(self):
        promoted = threading.Event()
        checked = threading.Event()
        real = passwords.generate_temporary_password

        def note_then_generate(user=None):
            # Si arriva qui solo dopo i controlli di gerarchia, fatti sulla riga letta.
            checked.set()
            return real(user)

        def promote():
            with transaction.atomic():
                get_user_model().objects.filter(pk=self.target.pk).update(is_superuser=True)
                promoted.set()
                # Con il blocco il reset resta fermo sulla riga e `checked` non scatta: scade l'attesa.
                checked.wait(timeout=WAIT)

        promoter = Worker(promote, "promoter")
        resetter = Worker(self.issue(self.first), "resetter")
        with mock.patch.object(passwords, "generate_temporary_password", side_effect=note_then_generate):
            launch(promoter, resetter)
            promoter.release()
            self.assertTrue(promoted.wait(JOIN))
            resetter.release()
            finish(self, promoter, resetter)

        self.assertIsNone(promoter.error)
        # Il reset parte dopo la promozione: lo staff non può dare una password a un superuser.
        self.assertIsInstance(resetter.error, PermissionDenied)
        target = get_user_model().objects.get(pk=self.target.pk)
        self.assertTrue(target.is_superuser)
        self.assertTrue(target.check_password(PASSWORD))
        self.assertFalse(PasswordChangeRequired.objects.filter(user=self.target).exists())


@skipUnlessDBFeature("has_select_for_update")
class MfaResetWhileAPromotionIsInFlightTests(TransactionTestCase):
    """A superuser promotes a user while a staff member unlocks their second factor: the unlock must refuse.

    The promotion is written and held open for WAIT seconds; the staff request starts right after the
    write, reads the user as it was and then meets the row: it must see the superuser and stop.
    """

    def setUp(self):
        self.staff = make_user("staff", is_staff=True)
        self.target = make_user("target", email="t@example.it")
        BackupCode.objects.create(user=self.target, code_hash="2" * 64)

    def test_the_unlock_does_not_remove_the_methods_of_a_user_promoted_meanwhile(self):
        promoted = threading.Event()
        never = threading.Event()

        def promote():
            with transaction.atomic():
                get_user_model().objects.filter(pk=self.target.pk).update(is_superuser=True, is_staff=True)
                promoted.set()
                # Con il blocco lo sblocco resta fermo sulla riga fino alla fine di questa attesa.
                never.wait(timeout=WAIT)

        def unlock():
            api = APIClient()
            api.force_authenticate(get_user_model().objects.get(pk=self.staff.pk))
            return api.post(f"{URL}{self.target.pk}/mfa-reset/", {"current_password": PASSWORD}, format="json")

        promoter, unlocker = Worker(promote, "promoter"), Worker(unlock, "unlocker")
        launch(promoter, unlocker)
        promoter.release()
        self.assertTrue(promoted.wait(JOIN))
        unlocker.release()
        finish(self, promoter, unlocker)

        self.assertIsNone(promoter.error)
        self.assertIsNone(unlocker.error)
        self.assertTrue(get_user_model().objects.get(pk=self.target.pk).is_superuser)
        self.assertTrue(
            BackupCode.objects.filter(user=self.target).exists(),
            f"a staff member unlocked a superuser (answer {unlocker.result.status_code})",
        )
        self.assertEqual(unlocker.result.status_code, 403)


@skipUnlessDBFeature("has_select_for_update")
class EmailChangeInFlightTests(TransactionTestCase):
    """An edit meets a row another request is changing: the password is decided on the row as it ends up."""

    def setUp(self):
        self.staff = make_user("staff", is_staff=True)
        self.target = make_user("target", email="old@example.it")

    def patch_during(self, change, body):
        """Send the PATCH while `change` is written but not committed yet, and return its answer."""
        written = threading.Event()
        never = threading.Event()

        def write():
            with transaction.atomic():
                get_user_model().objects.filter(pk=self.target.pk).update(**change)
                written.set()
                never.wait(timeout=WAIT)

        def edit():
            api = APIClient()
            api.force_authenticate(get_user_model().objects.get(pk=self.staff.pk))
            return api.patch(f"{URL}{self.target.pk}/", body, format="json")

        writer, editor = Worker(write, "writer"), Worker(edit, "editor")
        launch(writer, editor)
        writer.release()
        self.assertTrue(written.wait(JOIN))
        editor.release()
        finish(self, writer, editor)
        self.assertEqual((writer.error, editor.error), (None, None))
        self.target.refresh_from_db()
        return editor.result

    def test_the_email_read_before_the_change_does_not_pass_without_the_password(self):
        response = self.patch_during({"email": "new@example.it"}, {"email": "old@example.it"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["current_password"])
        self.assertEqual(self.target.email, "new@example.it")

    def test_a_user_promoted_meanwhile_keeps_the_email(self):
        body = {"email": "thief@example.it", "current_password": PASSWORD}
        response = self.patch_during({"is_superuser": True, "is_staff": True}, body)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.target.email, "old@example.it")


@skipUnlessDBFeature("has_select_for_update")
@override_settings(
    MFA_TOTP_ACT=True,
    MFA_PASSKEY_ACT=True,
    MFA_PASSKEY_RP_ID="example.it",
    MFA_PASSKEY_ORIGINS="https://example.it",
    MFA_REQUIRED_USERS=True,
    SETTINGS_ENCRYPTION_KEY=Fernet.generate_key().decode(),
)
class TwoSetupTicketsUsedTogetherTests(TransactionTestCase):
    """Two setup tickets of one user confirmed at the same time, an app and a passkey: only one adds a method."""

    def test_only_one_of_the_two_sets_up_a_method(self):
        cache.clear()
        user = make_user("target")
        tickets = [mfa.issue_ticket(user, mfa.SETUP) for _ in range(2)]
        device = mfa.start_totp(user)
        options = mfa.passkey_register_options(user, mfa.register_ident(user, tickets[1]))
        answer = FakePasskey().register(options)
        meeting = threading.Barrier(2)
        real = mfa.new_backup_codes

        def meet_then_create(target):
            # Without the lock the two requests meet here, both past the check; with it one waits on the row.
            try:
                meeting.wait(timeout=WAIT)
            except threading.BrokenBarrierError:
                pass
            return real(target)

        def send(path, body):
            return lambda: APIClient().post(f"/api/auth/mfa/{path}", body, format="json")

        workers = [
            Worker(send("totp/confirm/", {"ticket": tickets[0], "code": current_code(device)}), "app"),
            Worker(send("passkey/register/", {"ticket": tickets[1], "credential": answer}), "passkey"),
        ]
        with mock.patch.object(mfa, "new_backup_codes", side_effect=meet_then_create):
            launch(*workers)
            for worker in workers:
                worker.release()
            finish(self, *workers)

        self.assertEqual([worker.error for worker in workers], [None, None])
        statuses = sorted(worker.result.status_code for worker in workers)
        self.assertIn(statuses, ([200, 400], [201, 400]))
        methods = TotpDevice.objects.filter(confirmed=True).count() + WebAuthnCredential.objects.count()
        self.assertEqual(methods, 1)


def create_document(target):
    Document.objects.create(title="Doc", created_by=target)


def record_login(target):
    update_last_login(None, target)


@skipUnlessDBFeature("has_select_for_update")
class DeletionAgainstATraceTests(TransactionTestCase):
    """The deletion reads `has_traces` and a trace is written right after: never a deleted user with the trace."""

    def setUp(self):
        self.staff = make_user("staff", is_staff=True)
        self.target = make_user("target")

    def delete_while(self, write):
        """Delete the user from the API while another thread runs `write(user)` after the check of the traces.

        Returns the answer of the deletion and whether the write happened (a write refused by the
        database, because the user is gone, does not count).
        """
        checked = threading.Event()
        written = threading.Event()
        real = users.has_traces

        def check_then_wait(user, ignore=()):
            found = real(user, ignore=ignore)
            checked.set()
            # Senza blocco la scrittura passa subito e la cancellazione la trova già fatta;
            # con il blocco la scrittura è ferma sulla riga e l'attesa scade.
            written.wait(timeout=WAIT)
            return found

        def delete():
            api = APIClient()
            api.force_authenticate(self.staff)
            return api.delete(f"{URL}{self.target.pk}/", {"current_password": PASSWORD}, format="json")

        def trace():
            checked.wait(timeout=JOIN)
            try:
                write(self.target)
            except DatabaseError:
                return False
            finally:
                written.set()
            return True

        deleting, tracing = Worker(delete, "deleting"), Worker(trace, "tracing")
        with mock.patch.object(users, "has_traces", side_effect=check_then_wait):
            launch(deleting, tracing)
            deleting.release()
            tracing.release()
            finish(self, deleting, tracing)
        self.assertIsNone(deleting.error)
        self.assertIsNone(tracing.error)
        return deleting.result, tracing.result

    def user_exists(self):
        return get_user_model().objects.filter(pk=self.target.pk).exists()

    def test_a_document_created_during_the_deletion_never_outlives_the_user(self):
        response, wrote = self.delete_while(create_document)
        if self.user_exists():
            self.assertEqual(response.status_code, 409)
            self.assertEqual(list(Document.objects.values_list("created_by", flat=True)), [self.target.pk])
        else:
            self.assertEqual(response.status_code, 204)
            # Né un documento orfano (autore a NULL) né uno scritto prima dell'eliminazione.
            self.assertFalse(Document.objects.exists())
            self.assertFalse(wrote)

    def test_a_login_during_the_deletion_never_deletes_a_user_who_has_entered(self):
        response, wrote = self.delete_while(record_login)
        if self.user_exists():
            self.assertEqual(response.status_code, 409)
            self.assertTrue(wrote)
            self.assertIsNotNone(get_user_model().objects.get(pk=self.target.pk).last_login)
        else:
            self.assertEqual(response.status_code, 204)
            self.assertFalse(wrote)
