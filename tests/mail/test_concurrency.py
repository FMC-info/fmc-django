"""Two runs of `send_outgoing_emails` at the same time send every email once (D14, D39).

Only on a database that can skip locked rows (PostgreSQL): on SQLite the class is skipped with that reason,
and the reservation is covered by `ReservationTests`.
"""

import threading
from unittest import mock

from django.test import TransactionTestCase, skipUnlessDBFeature

from fmc_django.system.mail import delivery as queue
from fmc_django.system.mail import registry
from fmc_django.system.mail.models import OutgoingEmail
from tests.auth.test_concurrency import WAIT, Worker, finish, launch


@skipUnlessDBFeature("has_select_for_update_skip_locked")
class TwoRunsAtOnceTests(TransactionTestCase):
    def test_two_runs_send_every_email_once(self):
        sent = []
        meeting = threading.Barrier(2)

        def slow(params):
            # Both runs are inside a sending at the same time: each one must have a different row.
            try:
                meeting.wait(timeout=WAIT)
            except threading.BrokenBarrierError:
                pass
            sent.append(params["number"])

        with mock.patch.dict(registry._handlers, {"test.slow": slow}):
            for number in range(4):
                OutgoingEmail.objects.create(kind="test.slow", params={"number": number})
            workers = [Worker(queue.send_due, "one"), Worker(queue.send_due, "two")]
            launch(*workers)
            for worker in workers:
                worker.release()
            finish(self, *workers)

        self.assertEqual([worker.error for worker in workers], [None, None])
        self.assertEqual(sorted(sent), [0, 1, 2, 3])
        self.assertEqual(sum(worker.result[0][queue.SENT] for worker in workers), 4)
        self.assertEqual([worker.result[1] for worker in workers], [[], []])
        self.assertFalse(OutgoingEmail.objects.exists())
