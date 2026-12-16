"""`fold_text`: the key to compare names without case, accents and doubled spaces."""

from django.test import SimpleTestCase

from fmc_django.common.text import fold_text


class FoldTextTests(SimpleTestCase):
    def test_the_comparison_key_ignores_case_accents_and_spaces(self):
        self.assertEqual(fold_text("  Cantù   Nord "), fold_text("CANTU nord"))
        self.assertNotEqual(fold_text("Meda"), fold_text("Mede"))
        self.assertEqual(fold_text(None), "")

    def test_the_key_is_lowercase_text_without_accents(self):
        self.assertEqual(fold_text("Forlì"), "forli")
        self.assertEqual(fold_text("STRASSE"), fold_text("straße"))

    def test_values_that_are_not_text_are_read_as_text(self):
        self.assertEqual(fold_text(12), "12")
        self.assertEqual(fold_text(""), "")
