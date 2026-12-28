"""Queue of the system emails (D14): enqueue, first attempt, command, retries, expiry and what a row holds."""

import threading
from contextlib import nullcontext
from datetime import timedelta
from io import StringIO
from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.checks.registry import registry as registry_of_checks
from django.core.exceptions import ImproperlyConfigured
from django.core.mail import send_mail
from django.core.mail.backends.base import BaseEmailBackend
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.db.models import QuerySet
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone, translation

from fmc_django.system.mail import SkipEmail, email_delivery_failed, enqueue, register_email, registry
from fmc_django.system.mail import delivery as queue
from fmc_django.system.mail.checks import check_email_timeout, check_retry_hours, check_unknown_kinds
from fmc_django.system.mail.models import OutgoingEmail
from tests.auth.test_temporary_password import make_user
from tests.auth.test_views import Recorder

RESET = "test.reset"
COMMAND = "send_outgoing_emails"
# Messages that the mail server refused, in the order they were tried.
attempted = []


class DownBackend(BaseEmailBackend):
    def send_messages(self, messages):
        attempted.extend(messages)
        raise ConnectionRefusedError("mx.internal.example:25 refused mario@example.it")


def mail_down():
    return override_settings(EMAIL_BACKEND=f"{__name__}.DownBackend")


def send_reset(params):
    """A handler as a site writes it: the user, the address and the link are found when it sends."""
    user = get_user_model().objects.filter(pk=params["user_id"], is_active=True).first()
    if user is None or not user.email:
        raise SkipEmail
    link = f"https://example.it/reset-password#uid={user.pk}&token={default_token_generator.make_token(user)}"
    send_mail("Password reset", link, None, [user.email])


def at(moment):
    return nullcontext() if moment is None else mock.patch("django.utils.timezone.now", return_value=moment)


class QueueTestCase(TestCase):
    def setUp(self):
        attempted.clear()
        self.patch(mock.patch.dict(registry._handlers, {RESET: send_reset}, clear=True))
        # The thread would not see the transaction of the test: the first attempt runs in place.
        self.patch(mock.patch.object(queue, "spawn", lambda task: task()))
        self.console = self.patch(mock.patch.object(queue.logger, "error"))
        self.failed = Recorder(self, email_delivery_failed)
        self.user = make_user("mario", email="mario@example.it")

    def patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def ask(self, kind=RESET, params=None, **kwargs):
        with self.captureOnCommitCallbacks(execute=True):
            enqueue(kind, {"user_id": self.user.pk} if params is None else params, **kwargs)

    def run_command(self, moment=None, *args):
        out = StringIO()
        with at(moment):
            call_command(COMMAND, *args, stdout=out)
        return out.getvalue().strip()

    def row(self):
        return OutgoingEmail.objects.get()

    def age(self):
        """Seconds from the enqueue to the next attempt, in whole minutes."""
        row = self.row()
        return round((row.next_attempt_at - row.created_at).total_seconds() / 60)


class EnqueueTests(QueueTestCase):
    def test_a_rolled_back_transaction_leaves_nothing(self):
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            try:
                with transaction.atomic():
                    enqueue(RESET, {"user_id": self.user.pk})
                    raise RuntimeError("the change failed")
            except RuntimeError:
                pass
        self.assertEqual((callbacks, OutgoingEmail.objects.count(), mail.outbox), ([], 0, []))

    def test_the_first_attempt_comes_after_the_commit_and_removes_the_row(self):
        with self.captureOnCommitCallbacks(execute=True):
            enqueue(RESET, {"user_id": self.user.pk})
            self.assertEqual((OutgoingEmail.objects.count(), mail.outbox), (1, []))
        self.assertEqual([message.to for message in mail.outbox], [["mario@example.it"]])
        self.assertFalse(OutgoingEmail.objects.exists())

    def test_the_request_only_starts_a_task(self):
        started = []
        self.patch(mock.patch.object(queue, "spawn", started.append))
        self.ask()
        self.assertEqual((len(started), mail.outbox, OutgoingEmail.objects.count()), (1, [], 1))
        started[0]()
        self.assertEqual(len(mail.outbox), 1)

    def test_an_unregistered_kind_is_a_clear_error(self):
        with self.assertRaisesMessage(ValueError, "No handler is registered for the email kind 'test.other'"):
            enqueue("test.other", {})
        self.assertFalse(OutgoingEmail.objects.exists())

    def test_params_with_a_suspicious_name_or_not_plain_json_are_refused(self):
        refused = {
            "token": {"token": "x"},
            "reset link": {"reset_link": "x"},
            "password": {"newPassword": "x"},
            "secret": {"totp_secret": "x"},
            "url": {"url": "x"},
            "body": {"body": "x"},
            "subject": {"subject": "x"},
            "html": {"html_message": "x"},
            "nested": {"extra": [{"token": "x"}]},
            "long value": {"login": "x" * 256},
            "too much": {"ids": list(range(2000))},
            "not json": {"when": timezone.now()},
            "tuple": {"ids": (1, 2)},
            "infinite": {"amount": float("inf")},
            "key": {1: "x"},
            "not a dict": ["x"],
            "pwd": {"new_pwd": "x"},
            "passwd": {"userPasswd": "x"},
            "otp": {"otp": "x"},
            "otp word": {"user_otp_2": "x"},
            "totp": {"totpCode": "x"},
            "pin": {"pin": "x"},
            "pin word": {"newPin": "x"},
        }
        for case, params in refused.items():
            with self.subTest(case=case), self.assertRaises(ValueError):
                enqueue(RESET, params)
        self.assertFalse(OutgoingEmail.objects.exists())

    def test_keys_that_only_contain_the_letters_of_a_secret_are_accepted(self):
        self.patch(mock.patch.object(queue, "spawn", lambda task: None))
        params = dict.fromkeys(("shipping_id", "footprint", "opinion", "country_code", "statusCode", "hotpot"), 1)
        self.ask(params=params)
        self.assertEqual(self.row().params, params)

    def test_plain_json_is_accepted(self):
        self.patch(mock.patch.object(queue, "spawn", lambda task: None))
        params = {"user_id": 1, "lang": "it", "by_staff": True, "method": None, "events": ["a"], "n": {"m": 1.5}}
        self.ask(params=params)
        self.assertEqual(self.row().params, params)

    def test_expires_is_a_duration_or_an_aware_moment(self):
        self.patch(mock.patch.object(queue, "spawn", lambda task: None))
        with self.assertRaises(ValueError):
            enqueue(RESET, {}, expires=timezone.now().replace(tzinfo=None))
        with self.assertRaises(ValueError):
            enqueue(RESET, {}, expires=60)
        moment = timezone.now() + timedelta(hours=3)
        self.ask(expires=moment)
        self.assertEqual(self.row().expires_at, moment)

    def test_a_kind_is_registered_once(self):
        register_email(RESET, send_reset)
        with self.assertRaises(ImproperlyConfigured):
            register_email(RESET, lambda params: None)
        for wrong in ("", "x" * 51):
            with self.assertRaises(ValueError):
                register_email(wrong, send_reset)
        with self.assertRaises(TypeError):
            register_email("test.other", "not a function")


class SpawnTests(TestCase):
    def test_the_task_runs_in_another_thread(self):
        done = threading.Event()
        threads = []

        def task():
            threads.append(threading.current_thread())
            done.set()

        queue.spawn(task)
        self.assertTrue(done.wait(10))
        self.assertIsNot(threads[0], threading.current_thread())


class RealThreadTests(TransactionTestCase):
    """The path of production, `spawn` untouched: row, commit, thread with its own connection, send, no row."""

    def test_the_email_leaves_from_the_thread_and_the_row_goes(self):
        started = []

        class Recorded(threading.Thread):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                started.append(self)

        user = make_user("mario", email="mario@example.it")
        seen = []

        def handler(params):
            seen.append((threading.current_thread(), OutgoingEmail.objects.count()))
            send_reset(params)

        with (
            mock.patch.dict(registry._handlers, {RESET: handler}, clear=True),
            mock.patch.object(queue, "threading", SimpleNamespace(Thread=Recorded)),
        ):
            with transaction.atomic():
                enqueue(RESET, {"user_id": user.pk})
                # Nothing runs before the commit.
                self.assertEqual(started, [])
            self.assertEqual(len(started), 1)
            started[0].join(10)

        self.assertFalse(started[0].is_alive())
        # The thread saw the committed row and sent its email, out of the caller's thread.
        self.assertEqual(seen, [(started[0], 1)])
        self.assertEqual([message.to for message in mail.outbox], [["mario@example.it"]])
        self.assertFalse(OutgoingEmail.objects.exists())


class RetryTests(QueueTestCase):
    def fail_the_first_attempt(self, **kwargs):
        with mail_down():
            self.ask(**kwargs)

    def retry_until_it_stops(self):
        """Run the command at every due time with the mail down; the minutes of the attempts after the first."""
        minutes = [self.age()]
        with mail_down():
            while OutgoingEmail.objects.filter(failed_at=None).exists():
                self.run_command(self.row().next_attempt_at)
                if OutgoingEmail.objects.filter(failed_at=None).exists():
                    minutes.append(self.age())
        return minutes

    def test_mail_down_then_up_the_next_run_sends_it(self):
        self.fail_the_first_attempt()
        row = self.row()
        self.assertEqual((row.attempts, row.last_error, row.failed_at), (1, "ConnectionRefusedError", None))
        self.assertEqual(self.age(), 1)
        self.assertIn("sent=0, postponed=0", self.run_command(row.next_attempt_at - timedelta(seconds=1)))
        line = self.run_command(row.next_attempt_at)
        self.assertEqual(line, "send_outgoing_emails: sent=1, postponed=0, failed=0, expired=0, skipped=0, deleted=0")
        self.assertEqual([message.to for message in mail.outbox], [["mario@example.it"]])
        self.assertFalse(OutgoingEmail.objects.exists())

    def test_the_waits_grow_and_stop_at_the_hours_of_the_setting(self):
        self.fail_the_first_attempt()
        # 1, then 5, 15, 60 and 360 more; the last one comes five minutes before the 24 hours.
        self.assertEqual(self.retry_until_it_stops(), [1, 6, 21, 81, 441, 801, 1161, 1435])
        self.assertIsNotNone(self.row().failed_at)

    @override_settings(EMAIL_RETRY_HOURS=1)
    def test_past_the_hours_it_is_failed_once_with_the_signal(self):
        self.fail_the_first_attempt()
        self.assertEqual(self.retry_until_it_stops(), [1, 6, 21, 55])
        row = self.row()
        self.assertEqual((row.attempts, row.params, row.last_error), (5, {}, "ConnectionRefusedError"))
        self.assertEqual(
            [(call["kind"], call["params"], call["error"]) for call in self.failed.calls],
            [(RESET, {"user_id": self.user.pk}, "ConnectionRefusedError")],
        )
        # Never tried again, kept 30 days, then removed by the same command.
        self.assertIn("sent=0, postponed=0, failed=0", self.run_command(row.failed_at + timedelta(days=29)))
        self.assertEqual(mail.outbox, [])
        self.assertIn("deleted=1", self.run_command(row.failed_at + timedelta(days=30, seconds=1)))
        self.assertFalse(OutgoingEmail.objects.exists())

    def test_the_last_attempt_comes_before_the_expiry(self):
        self.fail_the_first_attempt(expires=timedelta(hours=2))
        self.assertEqual(self.retry_until_it_stops(), [1, 6, 21, 81, 115])
        self.assertEqual(len(self.failed.calls), 1)

    def test_an_expired_email_is_not_sent_and_the_project_learns_that_it_never_left(self):
        self.fail_the_first_attempt(expires=timedelta(hours=2))
        line = self.run_command(self.row().created_at + timedelta(hours=3))
        self.assertIn("sent=0, postponed=0, failed=0, expired=1", line)
        self.assertEqual((mail.outbox, OutgoingEmail.objects.count(), len(self.failed.calls)), ([], 0, 1))

    def test_an_expired_email_never_tried_reaches_the_project_too(self):
        # The first attempt never ran and the command came too late: without the signal the email would
        # disappear with no trace, and the site could not write it in its log.
        with mock.patch.object(queue, "spawn", lambda task: None):
            self.ask(expires=timedelta(hours=2))
        line = self.run_command(self.row().created_at + timedelta(hours=3))
        self.assertIn("expired=1", line)
        self.assertEqual((mail.outbox, OutgoingEmail.objects.count()), ([], 0))
        self.assertEqual(
            [(call["kind"], call["params"], call["error"]) for call in self.failed.calls],
            [(RESET, {"user_id": self.user.pk}, "Expired")],
        )

    def test_a_missing_or_unreadable_file_is_a_bug_of_the_site_not_the_mail_down(self):
        for error in (FileNotFoundError, PermissionError, IsADirectoryError, NotADirectoryError):
            with self.subTest(error=error.__name__):
                self.console.reset_mock()

                def broken(params, error=error):
                    raise error(13, "denied", "/srv/private/mario.pdf")

                registry._handlers["test.file"] = broken
                with mock.patch.object(queue, "spawn", lambda task: None):
                    self.ask(kind="test.file")
                with self.assertRaisesMessage(CommandError, f"({error.__name__})"):
                    self.run_command()
                self.assertEqual((self.row().last_error, self.row().failed_at), (error.__name__, None))
                printed = " ".join(str(call) for call in self.console.call_args_list)
                # The line of the handler is shown, as for the other bugs; never the path (L10).
                self.assertIn("test_mail.py", printed)
                self.assertNotIn("mario.pdf", printed)
                OutgoingEmail.objects.all().delete()

    def test_a_permission_error_without_a_file_is_the_mail_down(self):
        # A firewall, antivirus or SELinux that blocks the connection to the mail server.
        def blocked(params):
            raise PermissionError(13, "denied")

        registry._handlers["test.blocked"] = blocked
        with mock.patch.object(queue, "spawn", lambda task: None):
            self.ask(kind="test.blocked")
        self.assertIn("sent=0, postponed=1, failed=0", self.run_command())
        self.assertEqual((self.row().last_error, self.row().failed_at), ("PermissionError", None))
        # No line of the code, as for the other network errors.
        self.assertNotIn("test_mail.py", " ".join(str(call) for call in self.console.call_args_list))

    def test_the_email_timeout_is_checked_against_the_claim(self):
        claim = int(queue.CLAIM_TIME.total_seconds())
        for timeout in (1, 30, claim - 1):
            with self.subTest(timeout=timeout), override_settings(EMAIL_TIMEOUT=timeout):
                self.assertEqual(check_email_timeout(None), [])
        for timeout in (None, 0, "30", claim, claim + 1):
            with self.subTest(timeout=timeout), override_settings(EMAIL_TIMEOUT=timeout):
                found = check_email_timeout(None)
                self.assertEqual([(message.id, message.is_serious()) for message in found], [("fmc_mail.W002", False)])
        self.assertIn(check_email_timeout, registry_of_checks.get_checks())

    def test_an_email_nobody_tried_is_sent_by_the_command(self):
        # The process died between the commit and the first attempt.
        with mock.patch.object(queue, "spawn", lambda task: None):
            self.ask()
        self.assertIn("sent=1", self.run_command())
        self.assertEqual(len(mail.outbox), 1)

    def test_skip_email_removes_the_row_without_an_error(self):
        self.user.is_active = False
        self.user.save()
        with mock.patch.object(queue, "spawn", lambda task: None):
            self.ask()
        self.assertIn("skipped=1", self.run_command())
        self.assertEqual((mail.outbox, OutgoingEmail.objects.count(), self.failed.calls), ([], 0, []))

    def test_the_dry_run_counts_and_touches_nothing(self):
        with mock.patch.object(queue, "spawn", lambda task: None):
            self.ask()
            self.ask(expires=timedelta(hours=1))
        later = timezone.now() + timedelta(hours=2)
        OutgoingEmail.objects.create(kind=RESET, failed_at=later - timedelta(days=31))
        before = list(OutgoingEmail.objects.order_by("pk").values())
        line = self.run_command(later, "--dry-run")
        self.assertEqual(line, "[dry-run] send_outgoing_emails: due=1, expired=1, deleted=1")
        self.assertEqual((list(OutgoingEmail.objects.order_by("pk").values()), mail.outbox), (before, []))

    def test_the_mail_down_is_not_an_error_of_the_command(self):
        with mock.patch.object(queue, "spawn", lambda task: None):
            self.ask()
        with mail_down():
            # No CommandError: the scheduled job is not broken because the mail server is.
            self.assertIn("sent=0, postponed=1", self.run_command())

    def test_a_bug_makes_the_command_fail_after_the_other_emails(self):
        def broken(params):
            raise KeyError("mario@example.it")

        registry._handlers["test.broken"] = broken
        with mock.patch.object(queue, "spawn", lambda task: None):
            self.ask(kind="test.broken")
            self.ask()
        out = StringIO()
        with self.assertRaisesMessage(CommandError, "1 email(s) failed for a bug"):
            call_command(COMMAND, stdout=out)
        # The others go on, the broken one is retried as the others.
        self.assertIn("sent=1, postponed=1", out.getvalue())
        self.assertEqual((self.row().kind, self.row().last_error, len(mail.outbox)), ("test.broken", "KeyError", 1))

    def test_a_row_whose_kind_is_gone_is_reported(self):
        OutgoingEmail.objects.create(kind="test.renamed")
        found = check_unknown_kinds(None, databases=["default"])
        self.assertEqual([(message.id, message.is_serious()) for message in found], [("fmc_mail.W001", False)])
        self.assertIn("test.renamed", found[0].msg)
        self.assertEqual(check_unknown_kinds(None), [])
        with self.assertRaises(CommandError):
            self.run_command()
        self.assertEqual(self.row().last_error, "UnknownEmailKind")

    def test_a_receiver_that_fails_leaves_the_row_as_it_was(self):
        def refuse(sender, **kwargs):
            raise RuntimeError("the log row could not be written")

        email_delivery_failed.connect(refuse)
        self.addCleanup(email_delivery_failed.disconnect, refuse)
        with override_settings(EMAIL_RETRY_HOURS=1), mail_down():
            self.ask(expires=timedelta(minutes=2))
            moment = self.row().next_attempt_at
            with self.assertRaises(CommandError):
                self.run_command(moment)
        row = self.row()
        self.assertEqual((row.failed_at, row.attempts, row.params), (None, 1, {"user_id": self.user.pk}))

    def test_only_the_type_of_the_error_is_kept_and_printed(self):
        self.fail_the_first_attempt()
        self.assertEqual(self.row().last_error, "ConnectionRefusedError")
        printed = " ".join(str(call) for call in self.console.call_args_list)
        self.assertIn("ConnectionRefusedError", printed)
        self.assertNotIn("mx.internal", printed)
        self.assertNotIn("mario@example.it", printed)

    def test_the_retry_hours_are_checked_at_the_start(self):
        self.assertEqual(check_retry_hours(None), [])
        for wrong in (0, "24"):
            with self.subTest(hours=wrong), override_settings(EMAIL_RETRY_HOURS=wrong):
                self.assertEqual([message.id for message in check_retry_hours(None)], ["fmc_mail.E001"])


class RowContentTests(QueueTestCase):
    def test_a_queued_reset_holds_no_token_no_link_and_no_address(self):
        with mail_down():
            self.ask(params={"user_id": self.user.pk, "lang": "it", "protocol": "https"}, expires=timedelta(hours=2))
        sent_body = attempted[0].body
        token = sent_body.split("token=")[1]
        self.assertTrue(default_token_generator.check_token(self.user, token))
        stored = str(list(OutgoingEmail.objects.values()))
        for secret in (token, "http://", "https://", "reset-password", "token", "mario@example.it", "Password reset"):
            with self.subTest(secret=secret):
                self.assertNotIn(secret, stored)

    def test_the_address_is_the_one_of_the_moment_of_sending(self):
        with mail_down():
            self.ask()
        self.user.email = "new@example.it"
        self.user.save()
        self.run_command(self.row().next_attempt_at)
        self.assertEqual([message.to for message in mail.outbox], [["new@example.it"]])


class ReservationTests(QueueTestCase):
    def queue_without_a_first_attempt(self, **kwargs):
        with mock.patch.object(queue, "spawn", lambda task: None):
            self.ask(**kwargs)

    def test_a_run_during_a_sending_does_not_send_the_same_email(self):
        inner = []

        def send_while_another_run_passes(params):
            inner.append(self.run_command())
            send_reset(params)

        registry._handlers["test.slow"] = send_while_another_run_passes
        self.queue_without_a_first_attempt(kind="test.slow")
        self.assertIn("sent=1", self.run_command())
        self.assertIn("sent=0, postponed=0", inner[0])
        self.assertEqual((len(inner), len(mail.outbox)), (1, 1))

    def test_a_claimed_row_is_not_claimed_again(self):
        self.queue_without_a_first_attempt()
        row = self.row()
        now = timezone.now()
        self.assertIsNotNone(queue.claim(row.pk, now))
        self.assertIsNone(queue.claim(row.pk, now))
        # The claim ends by itself: the email of a process that died is taken again.
        self.assertIsNotNone(queue.claim(row.pk, now + queue.CLAIM_TIME + timedelta(minutes=1)))

    def test_a_row_taken_between_the_read_and_the_update_is_not_ours(self):
        # What can happen where there is no row lock (SQLite): the conditional update decides.
        self.queue_without_a_first_attempt()
        pk = self.row().pk
        read = QuerySet.first

        def read_then_another_takes_it(queryset):
            row = read(queryset)
            OutgoingEmail.objects.filter(pk=pk).update(next_attempt_at=timezone.now() + queue.CLAIM_TIME)
            return row

        with mock.patch.object(QuerySet, "first", read_then_another_takes_it):
            self.assertIsNone(queue.claim(pk, timezone.now()))


class CatalogTests(TestCase):
    def test_the_italian_catalog_of_the_app_is_found(self):
        with translation.override("it"):
            self.assertEqual(str(OutgoingEmail._meta.verbose_name), "email in uscita")
            self.assertEqual(str(OutgoingEmail._meta.get_field("next_attempt_at").verbose_name), "prossimo tentativo")
