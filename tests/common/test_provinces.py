"""The list of the Italian provinces and the lookups by code and by name (common.provinces)."""

from django.db import models
from django.test import SimpleTestCase

from fmc_django.common.provinces import PROVINCE_CHOICES, PROVINCE_CODES, PROVINCES, province_code, province_name


class ProvincesListTests(SimpleTestCase):
    def test_the_list_has_the_107_provinces_sorted_by_code(self):
        self.assertEqual(len(PROVINCES), 107)
        codes = [code for code, _name in PROVINCES]
        self.assertEqual(codes, sorted(codes))
        self.assertEqual(len(set(codes)), 107)
        self.assertEqual(PROVINCE_CODES, frozenset(codes))

    def test_codes_are_two_ascii_capitals_and_names_are_unique(self):
        for code, name in PROVINCES:
            with self.subTest(code=code):
                self.assertTrue(len(code) == 2 and code.isascii() and code.isalpha() and code.isupper())
                self.assertTrue(name.strip() and name == " ".join(name.split()))
        names = [name for _code, name in PROVINCES]
        self.assertEqual(len(set(names)), len(names))

    def test_some_known_provinces(self):
        listed = dict(PROVINCES)
        for code, name in (
            ("MI", "Milano"),
            ("MB", "Monza e della Brianza"),
            ("RM", "Roma"),
            ("AO", "Aosta"),
            ("BT", "Barletta-Andria-Trani"),
            ("SU", "Sud Sardegna"),
            ("VB", "Verbano-Cusio-Ossola"),
        ):
            with self.subTest(code=code):
                self.assertEqual(listed[code], name)

    def test_choices_are_usable_by_a_model_field(self):
        self.assertEqual(PROVINCE_CHOICES, PROVINCES)
        field = models.CharField(max_length=2, choices=PROVINCE_CHOICES)
        self.assertEqual(field.check(), [])
        self.assertEqual(field.flatchoices[0], ("AG", "Agrigento"))


class ProvinceNameTests(SimpleTestCase):
    def test_name_from_the_code_in_any_case(self):
        self.assertEqual(province_name("MI"), "Milano")
        self.assertEqual(province_name("mi"), "Milano")
        self.assertEqual(province_name(" Bz "), "Bolzano")

    def test_unknown_codes_are_none(self):
        for value in ("XX", "", None, "MIL", "M", 12):
            with self.subTest(value=value):
                self.assertIsNone(province_name(value))


class ProvinceCodeTests(SimpleTestCase):
    def test_every_name_gives_back_its_code(self):
        for code, name in PROVINCES:
            with self.subTest(name=name):
                self.assertEqual(province_code(name), code)

    def test_case_accents_and_spaces_do_not_matter(self):
        self.assertEqual(province_code("milano"), "MI")
        self.assertEqual(province_code("  MILANO  "), "MI")
        self.assertEqual(province_code("forlì-cesena"), "FC")
        self.assertEqual(province_code("FORLI-CESENA"), "FC")
        self.assertEqual(province_code("Ascoli   Piceno"), "AP")
        self.assertEqual(province_code("l'aquila"), "AQ")
        self.assertEqual(province_code("L’Aquila"), "AQ")

    def test_official_forms_are_accepted(self):
        self.assertEqual(province_code("Reggio di Calabria"), "RC")
        self.assertEqual(province_code("Reggio nell'Emilia"), "RE")
        self.assertEqual(province_code("Reggio nell’Emilia"), "RE")
        self.assertEqual(province_code("Bolzano/Bozen"), "BZ")
        self.assertEqual(province_code("Massa Carrara"), "MS")

    def test_the_administrative_prefix_of_osm_and_photon_is_dropped(self):
        for value, code in (
            ("Città metropolitana di Milano", "MI"),
            ("Città metropolitana di Roma Capitale", "RM"),
            ("Città Metropolitana di Milano", "MI"),
            ("CITTA METROPOLITANA DI MILANO", "MI"),
            ("citta metropolitana di  Reggio Calabria", "RC"),
            ("Città metropolitana di Reggio di Calabria", "RC"),
            ("Provincia di Como", "CO"),
            ("provincia di L'Aquila", "AQ"),
            ("Provincia di Forlì-Cesena", "FC"),
            ("Provincia autonoma di Bolzano", "BZ"),
            ("Provincia autonoma di Trento", "TN"),
            ("Libero consorzio comunale di Ragusa", "RG"),
            ("Libero Consorzio Comunale di Siracusa", "SR"),
        ):
            with self.subTest(value=value):
                self.assertEqual(province_code(value), code)

    def test_a_prefix_without_a_name_or_with_an_unknown_one_is_none(self):
        for value in ("Provincia di", "Provincia di ", "Città metropolitana di", "Provincia di Atlantide"):
            with self.subTest(value=value):
                self.assertIsNone(province_code(value))

    def test_a_name_that_only_looks_like_a_prefix_is_not_cut(self):
        # Il prefisso vale come parole intere e una volta sola.
        for value in ("Provincia dicomo", "Provincia di Provincia di Como"):
            with self.subTest(value=value):
                self.assertIsNone(province_code(value))

    def test_unknown_names_are_none(self):
        for value in ("Atlantide", "", None, "Mil", "MI"):
            with self.subTest(value=value):
                self.assertIsNone(province_code(value))
