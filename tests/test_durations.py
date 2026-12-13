"""Durations as HH:MM (common.durations): format, strict parsing and rounding (D48)."""

from datetime import timedelta

from django.test import SimpleTestCase

from fmc_django.common.durations import DurationParseError, format_duration, parse_duration


class FormatDurationTests(SimpleTestCase):
    def test_table(self):
        cases = {
            timedelta(0): "00:00",
            None: "00:00",
            timedelta(minutes=1): "00:01",
            timedelta(minutes=150): "02:30",
            timedelta(hours=23, minutes=59): "23:59",
            timedelta(hours=24): "24:00",
            timedelta(hours=125, minutes=30): "125:30",
            timedelta(hours=1000): "1000:00",
            timedelta(days=400, hours=3): "9603:00",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(format_duration(value), expected)

    def test_rounds_to_the_nearest_minute_half_away_from_zero(self):
        cases = {
            timedelta(seconds=29): "00:00",
            timedelta(seconds=29, microseconds=999_999): "00:00",
            timedelta(seconds=30): "00:01",
            timedelta(seconds=30, microseconds=1): "00:01",
            timedelta(seconds=89): "00:01",
            timedelta(seconds=90): "00:02",
            timedelta(minutes=59, seconds=30): "01:00",
            timedelta(hours=1, minutes=19, seconds=48): "01:20",
            timedelta(microseconds=1): "00:00",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(format_duration(value), expected)

    def test_negative_without_sign_is_the_absolute_value(self):
        self.assertEqual(format_duration(timedelta(minutes=-150)), "02:30")
        self.assertEqual(format_duration(timedelta(seconds=-30)), "00:01")
        self.assertEqual(format_duration(timedelta(seconds=-29)), "00:00")

    def test_negative_with_sign(self):
        cases = {
            timedelta(minutes=-150): "-02:30",
            timedelta(hours=-125, minutes=-30): "-125:30",
            timedelta(seconds=-30): "-00:01",
            timedelta(seconds=-89): "-00:01",
            timedelta(seconds=-90): "-00:02",
            timedelta(minutes=-1): "-00:01",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(format_duration(value, signed=True), expected)

    def test_never_minus_zero(self):
        for value in (
            timedelta(seconds=-29),
            timedelta(seconds=-29, microseconds=-999_999),
            timedelta(microseconds=-1),
        ):
            with self.subTest(value=value):
                self.assertEqual(format_duration(value, signed=True), "00:00")

    def test_positive_with_signed_has_no_plus(self):
        self.assertEqual(format_duration(timedelta(minutes=90), signed=True), "01:30")
        self.assertEqual(format_duration(None, signed=True), "00:00")

    def test_exact_arithmetic_with_big_values(self):
        # Un solo microsecondo di differenza decide l'arrotondamento: con un float non sarebbe affidabile.
        value = timedelta(days=3650, seconds=29, microseconds=999_999)
        self.assertEqual(format_duration(value), "87600:00")
        self.assertEqual(format_duration(value + timedelta(microseconds=1)), "87600:01")


class ParseDurationTests(SimpleTestCase):
    def test_valid(self):
        cases = {
            "00:00": timedelta(0),
            "02:30": timedelta(hours=2, minutes=30),
            "2:30": timedelta(hours=2, minutes=30),
            "0:05": timedelta(minutes=5),
            "23:59": timedelta(hours=23, minutes=59),
            "125:30": timedelta(hours=125, minutes=30),
            "1000:00": timedelta(hours=1000),
            "99999:59": timedelta(hours=99999, minutes=59),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_duration(text), expected)

    def test_wrong_format_is_a_value_error_without_the_minutes_flag(self):
        cases = [
            "",
            "0230",
            "2",
            "02:3",
            "02:300",
            ":30",
            "02:",
            "100000:00",
            "-02:30",
            "+02:30",
            "-00:00",
            " 02:30",
            "02:30 ",
            "02: 30",
            "02:30\n",
            "\n02:30",
            "02:30:00",
            "2.5",
            "02,30",
            "02-30",
            "ab:cd",
            "02:3a",
        ]
        for text in cases:
            with self.subTest(text=text), self.assertRaises(DurationParseError) as caught:
                parse_duration(text)
            self.assertFalse(caught.exception.minutes_out_of_range)
            self.assertIsInstance(caught.exception, ValueError)

    def test_digits_that_are_not_ascii_are_refused(self):
        cases = ["٠٢:٣٠", "02:٣٠", "０２:３０", "02:3０", "²:30", "02:3²", "०२:३०"]
        for text in cases:
            with self.subTest(text=text), self.assertRaises(DurationParseError):
                parse_duration(text)

    def test_minutes_out_of_range_say_so(self):
        for text in ("02:60", "00:99", "125:75"):
            with self.subTest(text=text), self.assertRaises(DurationParseError) as caught:
                parse_duration(text)
            self.assertTrue(caught.exception.minutes_out_of_range)

    def test_not_a_text(self):
        for value in (None, 150, 2.5, True, b"02:30", ["02:30"], timedelta(hours=2)):
            with self.subTest(value=repr(value)), self.assertRaises(DurationParseError):
                parse_duration(value)

    def test_round_trip_of_the_shown_text(self):
        for minutes in (0, 1, 59, 60, 61, 1439, 1440, 7530, 99999 * 60 + 59):
            text = format_duration(timedelta(minutes=minutes))
            with self.subTest(text=text):
                self.assertEqual(parse_duration(text), timedelta(minutes=minutes))
