"""Codes of the log: format, vocabulary and integrity of a registry (L02-L05, L11, L20)."""

from types import ModuleType

from django.test import SimpleTestCase, override_settings

from fmc_django.system.log import RECORD_CREATED, RECORD_DELETED, RECORD_UPDATED, LogCode, registry_errors, reserved
from fmc_django.system.log.codes import RESERVED


def registry(**codes):
    module = ModuleType("codes")
    vars(module).update(codes)
    return module


@override_settings(FMC_LOG_DOMAINS={"PLN": "planning", "SYS": "system"})
class LogCodeTests(SimpleTestCase):
    def test_code_has_eight_characters(self):
        code = LogCode("PLN", "ML", 1, "E")
        self.assertEqual(code.code, "PLNML01E")
        self.assertEqual(str(code), "PLNML01E")

    def test_parse_round_trip(self):
        self.assertEqual(LogCode.parse("PLNML04I"), LogCode("PLN", "ML", 4, "I"))
        for wrong in ("PLNML4I", "plnml04i", "PLNML04", "PLNML04I\n", "PLNML٠٤I", "", None):
            with self.subTest(code=wrong), self.assertRaises(ValueError):
                LogCode.parse(wrong)

    def test_reserved_numbers(self):
        self.assertEqual(reserved("PLN", RECORD_CREATED).code, "PLNDB01I")
        self.assertEqual(reserved("PLN", RECORD_UPDATED).code, "PLNDB02I")
        self.assertEqual(reserved("PLN", RECORD_DELETED).code, "PLNDB03I")
        self.assertEqual(reserved("PLN", 93).code, "PLNAU93W")
        self.assertEqual(reserved("PLN", 99).code, "PLNDB99E")
        self.assertEqual(sorted(RESERVED), [1, 2, 3, 90, 91, 92, 93, 94, 95, 99])
        for number in RESERVED:
            with self.subTest(number=number):
                self.assertEqual(reserved("SYS", number).errors(), [])

    def test_valid_own_code(self):
        self.assertEqual(LogCode("PLN", "EX", 4, "S").validate(), LogCode("PLN", "EX", 4, "S"))

    def test_wrong_parts_are_reported(self):
        cases = {
            LogCode("XXX", "DB", 4, "I"): "domain 'XXX'",
            LogCode("PLN", "ZZ", 4, "I"): "unknown subsystem 'ZZ'",
            LogCode("PLN", "DB", 4, "X"): "unknown severity 'X'",
            LogCode("PLN", "ML", 1, "I"): "reserved for DB..I",
            LogCode("PLN", "DB", 93, "W"): "reserved for AU..W",
            LogCode("PLN", "DB", 96, "W"): "neither reserved nor in 04-89",
            LogCode("PLN", "DB", 0, "I"): "neither reserved nor in 04-89",
        }
        for code, message in cases.items():
            with self.subTest(code=code.code):
                self.assertIn(message, " ".join(code.errors()))
                with self.assertRaises(ValueError):
                    code.validate()

    @override_settings(FMC_LOG_SUBSYSTEMS={"PD": "pdf"})
    def test_project_subsystems(self):
        self.assertEqual(LogCode("PLN", "PD", 4, "E").errors(), [])


@override_settings(FMC_LOG_DOMAINS={"PLN": "planning"})
class RegistryTests(SimpleTestCase):
    def test_clean_registry(self):
        module = registry(PLN_SENT=LogCode("PLN", "ML", 4, "I"), PLN_FAILED=LogCode("PLN", "ML", 4, "E"), OTHER=1)
        self.assertEqual(registry_errors(module), [])

    def test_duplicate_codes(self):
        module = registry(A_SENT=LogCode("PLN", "ML", 4, "I"), B_SENT=LogCode("PLN", "ML", 4, "I"))
        self.assertEqual(registry_errors(module), ["B_SENT: same code PLNML04I as A_SENT"])

    def test_reserved_number_in_the_registry(self):
        module = registry(PLN_CREATED=LogCode("PLN", "DB", 1, "I"))
        self.assertEqual(
            registry_errors(module), ["PLN_CREATED: PLNDB01I uses a reserved number, take it from reserved()"]
        )

    def test_invalid_code_in_the_registry(self):
        module = registry(BAD=LogCode("ZZZ", "ML", 4, "I"))
        self.assertEqual(registry_errors(module), ["BAD: ZZZML04I: domain 'ZZZ' is not in FMC_LOG_DOMAINS"])
