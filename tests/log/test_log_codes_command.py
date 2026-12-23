"""The `log_codes` command: vocabulary, reserved codes and the codes of the project, on stdout only (L26)."""

import os
import sys
from io import StringIO
from types import ModuleType
from unittest.mock import patch

from django.conf import settings
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, override_settings
from django.utils.translation import override

from fmc_django.common.settings import DEFAULTS
from fmc_django.system.log import LogCode
from fmc_django.system.log.codes import RESERVED

SAMPLE = "tests.log.sample_codes"
PACKAGE_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def run():
    out, err = StringIO(), StringIO()
    call_command("log_codes", stdout=out, stderr=err)
    return out.getvalue(), err.getvalue()


def files_under(*roots):
    """Name, size and time of every file below the roots (and of the files in the current folder)."""
    seen = {}
    for root in roots:
        for folder, folders, names in os.walk(root):
            folders[:] = [name for name in folders if name not in ("__pycache__", ".git", ".venv", "build")]
            for name in names:
                path = os.path.join(folder, name)
                info = os.stat(path)
                seen[path] = (info.st_size, info.st_mtime_ns)
    for name in os.listdir(os.getcwd()):
        path = os.path.join(os.getcwd(), name)
        if os.path.isfile(path):
            info = os.stat(path)
            seen[path] = (info.st_size, info.st_mtime_ns)
    return seen


@override_settings(
    FMC_LOG_DOMAINS={"PLN": "planning", "ACC": "accounts"},
    FMC_LOG_SUBSYSTEMS={"PD": "pdf"},
    FMC_LOG_OBJECTS={"tests.Folder": "FD", "tests.Document": "DC"},
    FMC_LOG_CODES_MODULE=SAMPLE,
)
class OutputTests(SimpleTestCase):
    def test_sections_come_in_order(self):
        out, _err = run()
        headings = ["Domains", "Objects", "Severities", "Reserved codes", "Codes of the project"]
        positions = [out.index(heading) for heading in headings]
        self.assertEqual(positions, sorted(positions))

    def test_domains_are_sorted(self):
        lines = run()[0].splitlines()
        self.assertLess(lines.index("  ACC  accounts"), lines.index("  PLN  planning"))
        for line in ("  I  information", "  W  warning", "  E  error", "  S  severe", "  F  fatal"):
            with self.subTest(line=line):
                self.assertIn(line, lines)

    def test_objects_are_the_areas_and_the_tables_sorted_by_code(self):
        lines = run()[0].splitlines()
        start = lines.index("Objects") + 1
        self.assertEqual(
            lines[start : lines.index("", start)],
            [
                "  AU  access",
                "  DC  tests.Document",
                "  EX  external services",
                "  FD  tests.Folder",
                "  FL  files",
                "  IS  fmc_settings.AppSettings",
                "  LG  fmc_log.Log",
                "  ML  mail",
                "  PD  pdf",
                "  RQ  request to a view without a table",
            ],
        )

    @override_settings(FMC_LOG_OBJECTS=None, FMC_LOG_SUBSYSTEMS=None)
    def test_malformed_settings_of_the_objects_do_not_stop_the_command(self):
        self.assertIn("  LG  fmc_log.Log", run()[0].splitlines())

    @override_settings(FMC_LOG_DOMAINS={})
    def test_no_domains_declared(self):
        self.assertIn("  (none declared in FMC_LOG_DOMAINS)", run()[0].splitlines())

    def test_reserved_codes_have_a_star_in_place_of_domain_and_object(self):
        lines = run()[0].splitlines()
        expected = {
            "  *01I  record created",
            "  *02I  record updated",
            "  *03I  record deleted",
            "  *90W  data rejected by validation (400)",
            "  *91W  database constraint violated",
            "  *92W  delete blocked by related records",
            "  *93W  access denied (401, 403)",
            "  *94W  resource not found (404)",
            "  *95W  request not allowed (405, 409, 429, other 4xx)",
            "  *99E  unhandled exception (500)",
        }
        reserved = [line for line in lines if line.startswith("  *")]
        self.assertEqual(set(reserved), expected)
        self.assertEqual(len(reserved), len(RESERVED))
        self.assertEqual(reserved, sorted(reserved, key=lambda line: int(line[3:5])))  # per numero

    def test_codes_of_the_project_sorted_by_code_then_by_name(self):
        lines = run()[0].splitlines()
        expected = [
            "  PLNML04I  I information  SENT  -",
            "  PLNML04I  I information  SENT_AGAIN  Mail sent again",
            "  PLNML04I  I information  SENT_ALIAS  -",
            "  PLNML05E  E error        SENT_FAILED  Request with invalid data (%(method)s, %(status)s)",
            "  PLNPD04I  I information  PDF_READY  PDF ready for %(name)s",
            "  XXXZZ04X  X ?            WRONG  -",
        ]
        heading = lines.index(next(line for line in lines if "Codes of the project" in line))
        self.assertEqual(lines[heading + 1 :], expected)

    def test_things_that_are_not_codes_are_skipped(self):
        out = run()[0]
        for name in ("NUMBER", "TEXT", "CODE_PARTS", "helper"):
            with self.subTest(name=name):
                self.assertNotIn(f"  {name}  ", out)

    def test_the_sentence_is_english_even_when_the_language_is_italian(self):
        with override("it"):
            out = run()[0]
        self.assertIn("Request with invalid data (%(method)s, %(status)s)", out)
        self.assertNotIn("Richiesta con dati non validi", out)
        self.assertIn("Mail sent again", out)

    def test_nothing_goes_to_stderr(self):
        self.assertEqual(run()[1], "")

    def test_no_file_is_written(self):
        before = files_under(os.path.join(PACKAGE_ROOT, "src"), os.path.join(PACKAGE_ROOT, "tests"))
        run()
        with override("it"):
            run()
        self.assertEqual(files_under(os.path.join(PACKAGE_ROOT, "src"), os.path.join(PACKAGE_ROOT, "tests")), before)

    def test_the_codes_are_not_checked(self):
        # XXX non è un dominio dichiarato: il comando lo stampa lo stesso (lo controlla registry_errors).
        self.assertIn("  XXXZZ04X  X ?            WRONG  -", run()[0].splitlines())

    def test_a_module_with_no_code_says_so(self):
        with override_settings(FMC_LOG_CODES_MODULE="tests.log.sample_codes_empty"):
            out = run()[0]
        self.assertTrue(out.rstrip().endswith("(no LogCode in tests.log.sample_codes_empty)"), out)

    def test_two_constants_with_the_same_code_are_both_listed(self):
        out = run()[0]
        self.assertEqual(out.count("PLNML04I"), 3)  # SENT, SENT_AGAIN e l'alias


class MissingModuleTests(SimpleTestCase):
    def test_the_default_is_the_place_of_the_rule(self):
        self.assertEqual(DEFAULTS["FMC_LOG_CODES_MODULE"], "common.log_codes")

    def test_missing_default_module_is_a_warning_and_not_an_error(self):
        self.assertFalse(hasattr(settings, "FMC_LOG_CODES_MODULE"))
        out, err = run()
        lines = out.splitlines()
        self.assertEqual(lines[-1], "  Warning: the module 'common.log_codes' does not exist.")
        self.assertEqual(lines[-2], "Codes of the project")
        self.assertIn("  *01I  record created", lines)  # il resto dell'elenco c'è
        self.assertEqual(err, "")

    def test_the_default_module_is_read_when_it_exists(self):
        common, module = ModuleType("common"), ModuleType("common.log_codes")
        common.__path__ = []
        module.LATE = LogCode("PLN", "ML", 7, "W")
        with patch.dict(sys.modules, {"common": common, "common.log_codes": module}):
            out = run()[0]
        self.assertIn("  PLNML07W  W warning      LATE  -", out.splitlines())
        self.assertNotIn("Warning", out)

    def test_a_module_that_is_set_and_missing_is_an_error(self):
        for path in ("tests.log.nothing_here", "no_such_package.codes", "no_such_package"):
            with self.subTest(path=path), override_settings(FMC_LOG_CODES_MODULE=path):
                with self.assertRaisesMessage(CommandError, f"FMC_LOG_CODES_MODULE is set to {path!r}"):
                    run()

    def test_an_error_prints_nothing(self):
        out, err = StringIO(), StringIO()
        with override_settings(FMC_LOG_CODES_MODULE="tests.log.nothing_here"):
            with self.assertRaises(CommandError):
                call_command("log_codes", stdout=out, stderr=err)
        self.assertEqual(out.getvalue(), "")

    def test_a_setting_that_is_not_a_path_is_an_error(self):
        for value in ("", None, 5, ["tests.log.sample_codes"]):
            with self.subTest(value=value), override_settings(FMC_LOG_CODES_MODULE=value):
                with self.assertRaisesMessage(CommandError, "must be the dotted path of a module"):
                    run()

    def test_an_import_that_fails_inside_the_module_is_not_hidden(self):
        cases = {
            "tests.log.sample_codes_broken_module": ModuleNotFoundError,
            "tests.log.sample_codes_broken_name": ImportError,
        }
        for path, error in cases.items():
            with self.subTest(path=path), override_settings(FMC_LOG_CODES_MODULE=path):
                with self.assertRaises(error) as caught:
                    run()
                self.assertNotIsInstance(caught.exception, CommandError)
