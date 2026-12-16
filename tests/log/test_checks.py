"""
The check of the log app on ATOMIC_REQUESTS (fmc_log.W001): with it the request transaction is undone together
with the row of the log of a refused request or of an error, so the project would lose them.
"""

from unittest.mock import patch

from django.core.checks import Warning, run_checks
from django.db import connections
from django.test import SimpleTestCase

from fmc_django.system.log.checks import check_atomic_requests


class AtomicRequestsCheckTests(SimpleTestCase):
    def switched_on(self):
        return patch.dict(connections["default"].settings_dict, {"ATOMIC_REQUESTS": True})

    def test_nothing_without_atomic_requests(self):
        self.assertEqual(check_atomic_requests(None), [])

    def test_a_warning_for_each_database_with_atomic_requests(self):
        with self.switched_on():
            [warning] = check_atomic_requests(None)
        self.assertIsInstance(warning, Warning)
        self.assertEqual(warning.id, "fmc_log.W001")
        self.assertIn("'default'", warning.msg)
        self.assertIn("transaction.atomic()", warning.hint)

    def test_the_check_is_registered(self):
        with self.switched_on():
            ids = [message.id for message in run_checks()]
        self.assertIn("fmc_log.W001", ids)
