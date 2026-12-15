"""Amounts and dates in the Italian format (common.formats)."""

from datetime import UTC, date, datetime
from decimal import Decimal

from django.test import SimpleTestCase
from django.utils import timezone

from fmc_django.common.formats import CENTS, ZERO, end_of_month, format_amount, format_date, quantize


class QuantizeTests(SimpleTestCase):
    def test_constants(self):
        self.assertEqual(CENTS, Decimal("0.01"))
        self.assertEqual(ZERO, Decimal("0.00"))

    def test_half_a_cent_goes_up(self):
        for value, expected in (
            ("2.345", "2.35"),
            (Decimal("2.344"), "2.34"),
            ("2.355", "2.36"),
            (1.005, "1.01"),  # il float si legge come testo: 1.005, non 1.00499999...
            (Decimal("-2.345"), "-2.35"),
            (3, "3.00"),
        ):
            with self.subTest(value=value):
                self.assertEqual(quantize(value), Decimal(expected))

    def test_none_and_empty_values_are_zero(self):
        for value in (None, "", 0):
            with self.subTest(value=value):
                self.assertEqual(quantize(value), ZERO)

    def test_the_result_has_two_decimals(self):
        self.assertEqual(str(quantize("7")), "7.00")


class FormatAmountTests(SimpleTestCase):
    def test_thousands_dot_and_decimal_comma(self):
        self.assertEqual(format_amount(1234.5), "1.234,50 €")
        self.assertEqual(format_amount(Decimal("1234567.891")), "1.234.567,89 €")
        self.assertEqual(format_amount("12"), "12,00 €")
        self.assertEqual(format_amount(999), "999,00 €")

    def test_negative_amounts_keep_the_minus_sign(self):
        self.assertEqual(format_amount(Decimal("-1234.5")), "-1.234,50 €")
        self.assertEqual(format_amount(-0.5), "-0,50 €")

    def test_a_negative_amount_that_rounds_to_zero_has_no_sign(self):
        self.assertEqual(format_amount(Decimal("-0.001")), "0,00 €")

    def test_without_the_symbol(self):
        self.assertEqual(format_amount(1234.5, symbol=False), "1.234,50")
        self.assertEqual(format_amount(None, symbol=False), "0,00")

    def test_none_is_zero(self):
        self.assertEqual(format_amount(None), "0,00 €")

    def test_the_text_shows_the_rounded_amount_of_quantize(self):
        # Format() di un Decimal arrotonda al pari (2.34): il testo deve mostrare 2,35 come l'importo salvato.
        self.assertEqual(format_amount(Decimal("2.345")), "2,35 €")
        self.assertEqual(format_amount(Decimal("0.125")), "0,13 €")


class FormatDateTests(SimpleTestCase):
    def test_dates_and_naive_datetimes(self):
        self.assertEqual(format_date(date(2026, 3, 12)), "12/03/2026")
        self.assertEqual(format_date(datetime(2026, 3, 12, 23, 59)), "12/03/2026")
        self.assertEqual(format_date(date(999, 1, 5)), "05/01/0999")

    def test_iso_texts(self):
        self.assertEqual(format_date("2026-03-12"), "12/03/2026")
        self.assertEqual(format_date(" 2026-03-12 "), "12/03/2026")
        self.assertEqual(format_date("2026-03-12T10:30:00"), "12/03/2026")

    def test_empty_values_are_empty(self):
        for value in (None, "", 0):
            with self.subTest(value=value):
                self.assertEqual(format_date(value), "")

    def test_a_text_that_is_not_a_date_comes_back_as_written(self):
        for value in ("n/a", "2026-13-45", "12/03/2026"):
            with self.subTest(value=value):
                self.assertEqual(format_date(value), value)

    def test_an_aware_datetime_near_midnight_is_read_in_the_local_zone(self):
        # 23:30 UTC del 31 marzo sono le 01:30 del 1 aprile in Italia (ora legale).
        moment = datetime(2026, 3, 31, 23, 30, tzinfo=UTC)
        with timezone.override("Europe/Rome"):
            self.assertEqual(format_date(moment), "01/04/2026")
            self.assertEqual(format_date("2026-03-31T23:30:00+00:00"), "01/04/2026")
        with timezone.override("UTC"):
            self.assertEqual(format_date(moment), "31/03/2026")

    def test_a_naive_datetime_is_not_shifted(self):
        with timezone.override("Europe/Rome"):
            self.assertEqual(format_date(datetime(2026, 3, 31, 23, 30)), "31/03/2026")

    def test_something_else_is_shown_as_text(self):
        self.assertEqual(format_date(12345), "12345")


class EndOfMonthTests(SimpleTestCase):
    def test_the_last_day_of_every_kind_of_month(self):
        for day, expected in (
            (date(2026, 1, 10), date(2026, 1, 31)),
            (date(2026, 2, 1), date(2026, 2, 28)),
            (date(2024, 2, 10), date(2024, 2, 29)),
            (date(2026, 4, 30), date(2026, 4, 30)),
            (date(2026, 12, 31), date(2026, 12, 31)),
        ):
            with self.subTest(day=day):
                self.assertEqual(end_of_month(day), expected)

    def test_a_datetime_keeps_its_time(self):
        self.assertEqual(end_of_month(datetime(2026, 6, 3, 8, 15)), datetime(2026, 6, 30, 8, 15))
