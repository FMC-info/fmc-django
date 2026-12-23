"""
The checks of the log app. ATOMIC_REQUESTS (fmc_log.W001): with it the request transaction is undone together
with the row of the log of a refused request or of an error, so the project would lose them. The vocabulary of
the objects (fmc_log.E001) and the codes the settings give to the package commands (fmc_log.E002).
"""

from unittest.mock import patch

from django.conf import settings
from django.core.checks import Error, Warning, run_checks
from django.db import connections
from django.test import SimpleTestCase, override_settings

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


@override_settings(FMC_LOG_DOMAINS={"SYS": "system"})
class CodeCheckTests(SimpleTestCase):
    def messages(self, check_id):
        return [message for message in run_checks() if message.id == check_id]

    def test_nothing_for_a_clean_project(self):
        self.assertEqual(self.messages("fmc_log.E001"), [])
        self.assertEqual(self.messages("fmc_log.E002"), [])

    def test_an_error_of_the_vocabulary_is_e001(self):
        with self.settings(FMC_LOG_OBJECTS={**settings.FMC_LOG_OBJECTS, "tests.Tag": "DB"}):
            [error] = self.messages("fmc_log.E001")
        self.assertIsInstance(error, Error)
        self.assertIn("tests.Tag", error.msg)
        self.assertIn("FMC_LOG_OBJECTS", error.hint)

    def test_a_wrong_code_in_the_settings_is_e002(self):
        with self.settings(FMC_LOG_CLEANUP_CODE="SYSDB04I"):
            [error] = self.messages("fmc_log.E002")
        self.assertIsInstance(error, Error)
        self.assertIn("FMC_LOG_CLEANUP_CODE", error.msg)
        self.assertIn("04-89", error.hint)
