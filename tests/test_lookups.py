"""Lookup `ilike` (common.lookups): wildcards, escaping and the same answers on SQLite and PostgreSQL."""

import subprocess
import sys
from unittest import skipUnless

from django.core.exceptions import FieldError
from django.db import connection, models
from django.db.models import F, OuterRef, Subquery
from django.db.models.functions import Upper
from django.test import SimpleTestCase, TestCase

from fmc_django.common.lookups import ILike, has_wildcards, install_ilike, like_pattern
from tests.models import Folder, Parcel

ROWS = [
    "ACCCL01I",
    "ACCAU01I",
    "acccl02i",
    "ACC_DB",
    "ACCXDB",
    "A*C",
    "100%",
    "1000",
    "a\\b",
    "\\start",
    "back\\",
    "",
    "Z",
    "O'Brien",
    "x y",
]
NOT_EMPTY = [row for row in ROWS if row]

# pattern -> valori che trova. `*` qualsiasi sequenza, `%` un carattere, `_` e `\` letterali.
CASES = {
    "ACC*01I": ["ACCAU01I", "ACCCL01I"],
    "acc*01i": ["ACCAU01I", "ACCCL01I"],
    "*CL01I": ["ACCCL01I"],
    "ACCCL0%I": ["ACCCL01I", "acccl02i"],
    "ACC_DB": ["ACC_DB"],
    "ACC*DB": ["ACCXDB", "ACC_DB"],
    "ACCCL01i": ["ACCCL01I"],
    # ancorato a tutto il valore
    "ACCCL": [],
    "ACCCL01": [],
    "CCL01I": [],
    "*": sorted(ROWS),
    "**": sorted(ROWS),
    "***": sorted(ROWS),
    "": [""],
    "100%": ["1000", "100%"],
    "100*": ["1000", "100%"],
    "100_": [],
    "a\\b": ["a\\b"],
    "a*b": ["ACCXDB", "ACC_DB", "a\\b"],
    "\\*": ["\\start"],
    "back\\": ["back\\"],
    "*\\": ["back\\"],
    "\\": [],
    "A*C": ["A*C"],
    "%": ["Z"],
    "_": [],
    "*_*": ["ACC_DB"],
    "*%*": sorted(NOT_EMPTY),
    "O'B*": ["O'Brien"],
    "x' OR '1'='1": [],
    "X*Y": ["x y"],
}


class PatternTests(SimpleTestCase):
    def test_like_pattern(self):
        cases = {
            "": "",
            "abc": "abc",
            "ACC*01I": "ACC%01I",
            "ACCCL0%I": "ACCCL0_I",
            "a_b": "a\\_b",
            "a\\b": "a\\\\b",
            "**": "%",
            "a***b": "a%b",
            "*%*": "%_%",
            "\\*": "\\\\%",
            "back\\": "back\\\\",
            "O'Brien": "O'Brien",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(like_pattern(text), expected)

    def test_has_wildcards(self):
        cases = {"ACC*": True, "a%": True, "*": True, "%": True, "a_b": False, "": False, "abc": False}
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertIs(has_wildcards(text), expected)
        for value in (None, 5, ["*"], b"*"):
            with self.subTest(value=value):
                self.assertIs(has_wildcards(value), False)


class IlikeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        for text in ROWS:
            Parcel.objects.create(label=text, note=text)

    def found(self, field, pattern):
        return sorted(Parcel.objects.filter(**{f"{field}__ilike": pattern}).values_list(field, flat=True))

    def test_table_of_cases_on_char_and_text_fields(self):
        for field in ("label", "note"):
            for pattern, expected in CASES.items():
                with self.subTest(field=field, pattern=pattern):
                    self.assertEqual(self.found(field, pattern), sorted(expected))

    def test_negated(self):
        rest = Parcel.objects.exclude(label__ilike="ACC*").values_list("label", flat=True)
        self.assertEqual(sorted(rest), sorted(row for row in ROWS if not row.upper().startswith("ACC")))

    def test_through_a_foreign_key(self):
        docs = Folder.objects.create(name="Docs 2026")
        Folder.objects.create(name="Other")
        parcel = Parcel.objects.create(label="in docs", folder=docs)
        self.assertEqual(list(Parcel.objects.filter(folder__name__ilike="docs*")), [parcel])
        self.assertEqual(list(Folder.objects.filter(parcels__label__ilike="IN D*")), [docs])
        self.assertEqual(list(Folder.objects.filter(parcels__label__ilike="in x*")), [])

    def test_on_an_annotation(self):
        queryset = Parcel.objects.annotate(shout=Upper("label")).filter(shout__ilike="acc_db")
        self.assertEqual(list(queryset.values_list("label", flat=True)), ["ACC_DB"])

    def test_pattern_up_to_20_thousand_characters(self):
        Parcel.objects.create(label="long", note="a" * 20_000)
        self.assertEqual(Parcel.objects.filter(note__ilike="A*A").count(), 1)
        self.assertEqual(Parcel.objects.filter(note__ilike="A" * 20_000).count(), 1)
        self.assertEqual(Parcel.objects.filter(note__ilike="A" * 20_001).count(), 0)

    def test_an_expression_is_an_error(self):
        for value in (F("note"), Subquery(Parcel.objects.filter(pk=OuterRef("pk")).values("note")[:1])):
            with self.subTest(value=type(value).__name__):
                with self.assertRaisesMessage(FieldError, "plain text"):
                    list(Parcel.objects.filter(label__ilike=value))

    def test_a_number_is_a_text_as_for_any_other_lookup(self):
        # Il campo di testo di Django converte il valore in str prima del lookup, come per `icontains`.
        Parcel.objects.create(label="5")
        self.assertEqual(self.found("label", 5), ["5"])

    def test_none_is_an_error(self):
        with self.assertRaisesMessage(FieldError, "takes a text"):
            list(Parcel.objects.filter(label__ilike=None))

    def test_not_available_on_other_types(self):
        with self.assertRaises(FieldError):
            Parcel.objects.filter(number__ilike="1*")

    def test_the_sql_is_the_same_on_every_database(self):
        sql, params = Parcel.objects.filter(label__ilike="A*b_").query.sql_with_params()
        self.assertIn("UPPER(", sql)
        self.assertIn("LIKE UPPER(", sql)
        self.assertIn("ESCAPE '\\'", sql)
        self.assertEqual(params, ("A%b\\_",))

    @skipUnless(connection.vendor == "postgresql", "PostgreSQL folds all the letters it knows")
    def test_accents_postgresql_folds_them(self):
        Parcel.objects.create(label="Élan")
        self.assertEqual(self.found("label", "élan"), ["Élan"])
        self.assertEqual(self.found("label", "ÉLAN"), ["Élan"])

    @skipUnless(connection.vendor == "sqlite", "SQLite upper-cases only the ASCII letters")
    def test_accents_sqlite_folds_only_ascii(self):
        Parcel.objects.create(label="Élan")
        self.assertEqual(self.found("label", "Élan"), ["Élan"])
        self.assertEqual(self.found("label", "élan"), [])  # É e é restano diverse
        self.assertEqual(self.found("label", "É*N"), ["Élan"])  # le lettere ASCII sì


class RegistrationTests(SimpleTestCase):
    def test_registered_on_char_and_text_fields_only(self):
        for field_class in (models.CharField, models.TextField):
            with self.subTest(field=field_class.__name__):
                self.assertIs(field_class.get_lookups()["ilike"], ILike)
        self.assertNotIn("ilike", models.IntegerField.get_lookups())
        self.assertNotIn("ilike", models.DateField.get_lookups())

    def test_installing_again_changes_nothing(self):
        before = {cls: dict(vars(cls)["class_lookups"]) for cls in (models.CharField, models.TextField)}
        install_ilike()
        install_ilike()
        for cls, lookups in before.items():
            with self.subTest(field=cls.__name__):
                self.assertEqual(vars(cls)["class_lookups"], lookups)

    def test_installing_registers_it_again_when_missing(self):
        models.CharField._unregister_class_lookup(ILike)
        try:
            self.assertNotIn("ilike", models.CharField.get_lookups())
            install_ilike()
            self.assertIs(models.CharField.get_lookups()["ilike"], ILike)
        finally:
            install_ilike()

    def test_importing_the_filters_is_enough(self):
        # Un progetto che usa solo i filtri non ha le app del pacchetto: `ilike` deve esserci lo stesso.
        code = (
            "import django\n"
            "from django.conf import settings\n"
            "settings.configure(INSTALLED_APPS=[], USE_TZ=True)\n"
            "django.setup()\n"
            "from django.db import models\n"
            "assert 'ilike' not in models.CharField.get_lookups()\n"
            "import fmc_django.common.filters\n"
            "print('ilike' in models.CharField.get_lookups(), 'ilike' in models.TextField.get_lookups())\n"
        )
        result = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "True True")
