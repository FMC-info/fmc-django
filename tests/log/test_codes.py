"""Codes of the log: format, object codes, vocabulary and integrity of a registry (L02-L05, L11, L20, L33)."""

import warnings
from types import ModuleType
from unittest.mock import patch

from django.conf import settings
from django.db.models.signals import m2m_changed
from django.test import SimpleTestCase, override_settings
from django.test.utils import isolate_apps

from fmc_django.system.log import (
    RECORD_CREATED,
    RECORD_DELETED,
    RECORD_UPDATED,
    LogCode,
    codes,
    m2m_receiver,
    registry_errors,
    reserved,
)
from fmc_django.system.log.codes import RESERVED
from fmc_django.system.log.models import Log
from tests.models import Document, Folder, Tag

COMMON_AREAS = ("FL", "ML", "AU", "EX", "RQ")


def registry(**values):
    module = ModuleType("codes")
    vars(module).update(values)
    return module


@override_settings(FMC_LOG_DOMAINS={"PLN": "planning", "SYS": "system"})
class LogCodeTests(SimpleTestCase):
    def test_code_has_eight_characters(self):
        code = LogCode("PLN", "ML", 1, "E")
        self.assertEqual(code.code, "PLNML01E")
        self.assertEqual(str(code), "PLNML01E")

    def test_parse_round_trip(self):
        self.assertEqual(LogCode.parse("PLNML04I"), LogCode("PLN", "ML", 4, "I"))
        self.assertEqual(LogCode.parse("PLNML04I").object_code, "ML")
        for wrong in ("PLNML4I", "plnml04i", "PLNML04", "PLNML04I\n", "PLNML٠٤I", "", None):
            with self.subTest(code=wrong), self.assertRaises(ValueError):
                LogCode.parse(wrong)

    def test_the_old_name_of_the_object_is_a_deprecated_property(self):
        code = LogCode("PLN", "ML", 4, "I")
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", DeprecationWarning)
            self.assertEqual(code.subsystem, "ML")
        [warning] = caught
        self.assertIs(warning.category, DeprecationWarning)
        self.assertEqual(warning.filename, __file__)
        self.assertIn("LogCode.object_code", str(warning.message))
        with self.assertRaises(AttributeError):
            code.subsystem = "FL"

    def test_reserved_numbers(self):
        self.assertEqual(reserved("PLN", "DC", RECORD_CREATED).code, "PLNDC01I")
        self.assertEqual(reserved("PLN", "DC", RECORD_UPDATED).code, "PLNDC02I")
        self.assertEqual(reserved("PLN", "DC", RECORD_DELETED).code, "PLNDC03I")
        self.assertEqual(reserved("PLN", "AU", 93).code, "PLNAU93W")
        self.assertEqual(reserved("PLN", "DC", 99).code, "PLNDC99E")
        self.assertEqual(reserved("PLN", "DC", 93, "Denied").message, "Denied")
        self.assertEqual(sorted(RESERVED), [1, 2, 3, 90, 91, 92, 93, 94, 95, 99])
        for number in RESERVED:
            with self.subTest(number=number):
                self.assertEqual(reserved("SYS", "DC", number).errors(), [])

    def test_the_old_call_of_reserved_says_what_changed(self):
        calls = (
            lambda: reserved("PLN", 93),
            lambda: reserved("PLN", RECORD_CREATED, "Created"),
            lambda: reserved("PLN", 93, message="Denied"),
        )
        for call in calls:
            with self.assertRaisesMessage(TypeError, "reserved(domain, object_code, number"):
                call()
        with self.assertRaisesMessage(TypeError, "number"):
            reserved("PLN", "DC")

    def test_records_only_for_tables_and_anomalies_for_every_object(self):
        for area in COMMON_AREAS:
            for number in (1, 2, 3):
                with self.subTest(area=area, number=number):
                    self.assertIn("table", " ".join(reserved("PLN", area, number).errors()))
        for object_code in (*COMMON_AREAS, "DC", "FD", "LG", "IS"):
            for number in (90, 91, 92, 93, 94, 95, 99):
                with self.subTest(object_code=object_code, number=number):
                    self.assertEqual(reserved("PLN", object_code, number).errors(), [])

    def test_valid_own_code(self):
        for object_code in (*COMMON_AREAS, "DC", "LG", "IS"):
            with self.subTest(object_code=object_code):
                code = LogCode("PLN", object_code, 4, "S")
                self.assertEqual(code.validate(), code)

    def test_wrong_parts_are_reported(self):
        cases = {
            LogCode("XXX", "DC", 4, "I"): "domain 'XXX'",
            LogCode("PLN", "ZZ", 4, "I"): "unknown object 'ZZ'",
            LogCode("PLN", "DB", 4, "I"): "'DB' is forbidden",
            LogCode("PLN", "DC", 4, "X"): "unknown severity 'X'",
            LogCode("PLN", "DC", 1, "W"): "number 01 is reserved and has severity I",
            LogCode("PLN", "DC", 93, "E"): "number 93 is reserved and has severity W",
            LogCode("PLN", "ML", 1, "I"): "01-03",
            LogCode("PLN", "DC", 96, "W"): "neither reserved nor in 04-89",
            LogCode("PLN", "DC", 0, "I"): "neither reserved nor in 04-89",
        }
        for code, message in cases.items():
            with self.subTest(code=code.code):
                self.assertIn(message, " ".join(code.errors()))
                with self.assertRaises(ValueError):
                    code.validate()

    @override_settings(FMC_LOG_SUBSYSTEMS={"PD": "pdf"})
    def test_project_areas(self):
        self.assertEqual(LogCode("PLN", "PD", 4, "E").errors(), [])

    @override_settings(FMC_LOG_SUBSYSTEMS={"DB": "database"})
    def test_db_is_forbidden_even_as_a_project_area(self):
        self.assertIn("'DB' is forbidden", " ".join(LogCode("PLN", "DB", 4, "I").errors()))
        self.assertNotIn("DB", codes.object_codes())


class ObjectCodeTests(SimpleTestCase):
    def test_the_tables_of_the_package_and_of_the_project(self):
        self.assertEqual(codes.objects()["fmc_log.Log"], "LG")
        self.assertEqual(codes.objects()["fmc_settings.AppSettings"], "IS")
        self.assertEqual(codes.objects()["tests.Folder"], "FD")
        self.assertEqual(codes.object_for(Folder), "FD")
        self.assertEqual(codes.object_for("tests.Document"), "DC")
        self.assertEqual(codes.object_for(Log), "LG")

    @override_settings(FMC_LOG_OBJECTS={})
    def test_none_without_a_code(self):
        self.assertIsNone(codes.object_for(Folder))
        for label in ("tests.Folder", "no_such_app.Model", "nonsense", ""):
            with self.subTest(label=label):
                self.assertIsNone(codes.object_for(label))
        self.assertEqual(codes.object_for(Log), "LG")

    @isolate_apps("tests")
    def test_a_proxy_takes_the_code_of_its_concrete_model(self):
        class FolderProxy(Folder):
            class Meta:
                proxy = True

        self.assertEqual(codes.object_for(FolderProxy), "FD")
        with patch.object(codes.apps, "get_model", return_value=FolderProxy):
            self.assertEqual(codes.object_for("tests.FolderProxy"), "FD")
        with self.settings(FMC_LOG_OBJECTS={**settings.FMC_LOG_OBJECTS, "tests.FolderProxy": "FP"}):
            self.assertEqual(codes.object_for(FolderProxy), "FP")

    @override_settings(FMC_LOG_OBJECTS={"tests.Folder": "FD"}, FMC_LOG_SUBSYSTEMS={"PD": "pdf"})
    def test_every_object_code_with_its_description(self):
        self.assertEqual(
            codes.object_codes(),
            {
                "FL": "files",
                "ML": "mail",
                "AU": "access",
                "EX": "external services",
                "RQ": "request to a view without a table",
                "PD": "pdf",
                "LG": "fmc_log.Log",
                "IS": "fmc_settings.AppSettings",
                "FD": "tests.Folder",
            },
        )

    def test_malformed_settings_never_crash(self):
        for value in (None, 5, "x", ["tests.Folder"], {Folder: "FD"}, {"tests.Folder": ["FD"]}):
            with self.subTest(value=value), self.settings(FMC_LOG_OBJECTS=value, FMC_LOG_SUBSYSTEMS=value):
                self.assertIsNone(codes.object_for(Tag))
                self.assertIn("LG", codes.object_codes())
                codes.vocabulary_errors()
        with self.settings(FMC_LOG_DOMAINS=5):
            self.assertIn("domain", " ".join(LogCode("PLN", "ML", 4, "I").errors()))


@override_settings(FMC_LOG_OBJECTS={"tests.Folder": "FD", "tests.Tag": "TG"}, FMC_LOG_SUBSYSTEMS={})
class VocabularyTests(SimpleTestCase):
    """Each error of the vocabulary of the objects (L11, L33)."""

    def setUp(self):
        tracked = patch.dict(codes._tracked, {"tests.Folder": Folder}, clear=True)
        tracked.start()
        self.addCleanup(tracked.stop)

    def assert_one_error(self, *fragments, **overrides):
        with self.settings(**overrides):
            problems = codes.vocabulary_errors()
        self.assertEqual(len(problems), 1, problems)
        for fragment in fragments:
            self.assertIn(fragment, problems[0])

    def project(self, **tables):
        return {"tests.Folder": "FD", **{f"tests.{name}": code for name, code in tables.items()}}

    def test_a_clean_vocabulary(self):
        self.assertEqual(codes.vocabulary_errors(), [])

    def test_a_tracked_table_without_a_code(self):
        self.assert_one_error("tests.Folder", "FMC_LOG_OBJECTS", FMC_LOG_OBJECTS={"tests.Tag": "TG"})

    def test_both_tables_of_a_logged_many_to_many_need_a_code(self):
        # tag.documents.add(document) writes a row of Tag: without a code it would fail in the middle of a request.
        def other(sender, **kwargs):
            pass

        for receiver, uid in ((m2m_receiver("PLN"), "tests.vocabulary"), (other, "tests.other")):
            m2m_changed.connect(receiver, sender=Document.tags.through, weak=False, dispatch_uid=uid)
            self.addCleanup(m2m_changed.disconnect, sender=Document.tags.through, dispatch_uid=uid)
        with self.settings(FMC_LOG_OBJECTS={"tests.Folder": "FD", "tests.Tag": "TG", "tests.Document": "DC"}):
            self.assertEqual(codes.vocabulary_errors(), [])
        self.assert_one_error("tests.Tag", FMC_LOG_OBJECTS={"tests.Folder": "FD", "tests.Document": "DC"})
        self.assert_one_error("tests.Document", FMC_LOG_OBJECTS={"tests.Folder": "FD", "tests.Tag": "TG"})

    def test_a_many_to_many_receiver_connected_with_a_weak_reference(self):
        receiver = m2m_receiver("PLN")
        m2m_changed.connect(receiver, sender=Document.tags.through)
        self.addCleanup(m2m_changed.disconnect, receiver, sender=Document.tags.through)
        self.assert_one_error("tests.Tag", FMC_LOG_OBJECTS={"tests.Folder": "FD", "tests.Document": "DC"})

    def test_a_tracked_package_table_has_its_code(self):
        with patch.dict(codes._tracked, {"fmc_log.Log": Log}):
            self.assertEqual(codes.vocabulary_errors(), [])

    def test_the_same_code_for_two_tables(self):
        self.assert_one_error("'FD'", "tests.Folder", "tests.Tag", FMC_LOG_OBJECTS=self.project(Tag="FD"))

    def test_the_code_of_a_package_table_used_again(self):
        self.assert_one_error("'LG'", "fmc_log.Log", "tests.Tag", FMC_LOG_OBJECTS=self.project(Tag="LG"))

    def test_a_code_that_is_not_two_capital_letters(self):
        for code in ("fd", "F", "FDX", "F1", "ÀB", "", 5, None, ["FD"]):
            with self.subTest(code=code):
                self.assert_one_error("tests.Tag", "two capital letters", FMC_LOG_OBJECTS=self.project(Tag=code))

    def test_a_table_that_reuses_a_common_area(self):
        for code in COMMON_AREAS:
            with self.subTest(code=code):
                self.assert_one_error("tests.Tag", "common area", FMC_LOG_OBJECTS=self.project(Tag=code))

    def test_a_table_that_reuses_a_project_area(self):
        self.assert_one_error(
            "tests.Tag", "'PD'", FMC_LOG_SUBSYSTEMS={"PD": "pdf"}, FMC_LOG_OBJECTS=self.project(Tag="PD")
        )

    def test_a_table_that_uses_db(self):
        self.assert_one_error("tests.Tag", "'DB' is forbidden", FMC_LOG_OBJECTS=self.project(Tag="DB"))

    def test_db_or_a_wrong_form_among_the_project_areas(self):
        self.assert_one_error("FMC_LOG_SUBSYSTEMS", "'DB' is forbidden", FMC_LOG_SUBSYSTEMS={"DB": "database"})
        for code in ("pd", "PDF", "P1", 1):
            with self.subTest(code=code):
                self.assert_one_error("FMC_LOG_SUBSYSTEMS", "two capital letters", FMC_LOG_SUBSYSTEMS={code: "pdf"})
        for value in (None, ["PD"], "PD"):
            with self.subTest(value=value):
                self.assert_one_error("FMC_LOG_SUBSYSTEMS", "dict", FMC_LOG_SUBSYSTEMS=value)

    def test_a_setting_of_the_tables_that_is_not_a_dict(self):
        for value in (None, 5, ["tests.Folder"], "tests.Folder"):
            with self.subTest(value=value), self.settings(FMC_LOG_OBJECTS=value):
                problems = codes.vocabulary_errors()
                self.assertIn("FMC_LOG_OBJECTS must be a dict", problems[0])

    def test_a_key_that_is_not_a_label(self):
        self.assert_one_error("FMC_LOG_OBJECTS", "app_label.Model", FMC_LOG_OBJECTS={**self.project(), Tag: "TG"})

    def test_a_package_table_with_another_code(self):
        tables = {**self.project(), "fmc_log.Log": "LX"}
        self.assert_one_error("fmc_log.Log", "'LG'", FMC_LOG_OBJECTS=tables)
        with self.settings(FMC_LOG_OBJECTS=tables):
            self.assertEqual(codes.object_for(Log), "LG")
        with self.settings(FMC_LOG_OBJECTS={**self.project(), "fmc_log.Log": "LG"}):
            self.assertEqual(codes.vocabulary_errors(), [])


SETTINGS_WITH_A_CODE = ("FMC_LOG_CLEANUP_CODE", "FMC_SETTINGS_ROTATE_CODE", "FMC_GEOCODER_LOG_CODE")


@override_settings(FMC_LOG_DOMAINS={"SYS": "system"})
class SettingsCodesTests(SimpleTestCase):
    def test_nothing_when_unset(self):
        self.assertEqual(codes.settings_codes(), [])

    @override_settings(
        FMC_LOG_CLEANUP_CODE="SYSLG10I", FMC_SETTINGS_ROTATE_CODE="SYSIS11I", FMC_GEOCODER_LOG_CODE="SYSEX09S"
    )
    def test_nothing_for_valid_own_codes(self):
        self.assertEqual(codes.settings_codes(), [])

    def test_each_setting_must_give_a_valid_own_code(self):
        cases = (
            ("SYSDB04I", "'DB' is forbidden"),
            ("SYSLG01I", "04-89"),
            ("SYSEX93W", "04-89"),
            ("SYSZZ10I", "unknown object"),
            ("ZZZLG10I", "domain 'ZZZ'"),
            ("nonsense", "not a log code"),
            (5, "not a log code"),
            (["SYSLG10I"], "not a log code"),
        )
        for name in SETTINGS_WITH_A_CODE:
            for value, message in cases:
                with self.subTest(name=name, value=value), self.settings(**{name: value}):
                    problems = codes.settings_codes()
                    self.assertTrue(problems)
                    self.assertTrue(all(problem.startswith(f"{name}: ") for problem in problems), problems)
                    self.assertIn(message, " ".join(problems))

    def test_malformed_vocabulary_settings_do_not_crash(self):
        with self.settings(
            FMC_LOG_CLEANUP_CODE="SYSLG10I", FMC_LOG_DOMAINS=5, FMC_LOG_OBJECTS=None, FMC_LOG_SUBSYSTEMS=5
        ):
            self.assertIn("domain", " ".join(codes.settings_codes()))


@override_settings(FMC_LOG_DOMAINS={"PLN": "planning"})
class RegistryTests(SimpleTestCase):
    def test_clean_registry(self):
        module = registry(PLN_SENT=LogCode("PLN", "ML", 4, "I"), PLN_FAILED=LogCode("PLN", "ML", 4, "E"), OTHER=1)
        self.assertEqual(registry_errors(module), [])

    def test_duplicate_codes(self):
        module = registry(A_SENT=LogCode("PLN", "ML", 4, "I"), B_SENT=LogCode("PLN", "ML", 4, "I"))
        self.assertEqual(registry_errors(module), ["B_SENT: same code PLNML04I as A_SENT"])

    def test_reserved_number_in_the_registry(self):
        module = registry(PLN_CREATED=LogCode("PLN", "DC", 1, "I"))
        self.assertEqual(
            registry_errors(module), ["PLN_CREATED: PLNDC01I uses a reserved number, take it from reserved()"]
        )

    def test_invalid_code_in_the_registry(self):
        module = registry(BAD=LogCode("ZZZ", "ML", 4, "I"))
        self.assertEqual(registry_errors(module), ["BAD: ZZZML04I: domain 'ZZZ' is not in FMC_LOG_DOMAINS"])

    @override_settings(
        FMC_LOG_OBJECTS={**settings.FMC_LOG_OBJECTS, "tests.Document": "ML"}, FMC_LOG_CLEANUP_CODE="PLNDB04I"
    )
    def test_the_vocabulary_and_the_settings_come_after_the_module(self):
        self.assertEqual(codes.object_for(Document), "ML")
        module = registry(BAD=LogCode("ZZZ", "ML", 4, "I"))
        problems = registry_errors(module)
        self.assertEqual(problems[0], "BAD: ZZZML04I: domain 'ZZZ' is not in FMC_LOG_DOMAINS")
        self.assertEqual(problems[1:], [*codes.vocabulary_errors(), *codes.settings_codes()])
        self.assertEqual(len(problems), 3, problems)
