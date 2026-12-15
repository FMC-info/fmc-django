"""Table exports (xlsx, CSV, PDF): built in memory, read back with the same libraries."""

import csv
import sys
import zipfile
from datetime import UTC, date, datetime
from decimal import Decimal
from io import BytesIO, StringIO
from unittest import mock
from xml.sax.saxutils import escape

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings
from django.utils import translation
from django.utils.translation import gettext_lazy
from openpyxl import load_workbook
from reportlab.platypus import Paragraph, TableStyle

from fmc_django.common.exports import MAX_COLUMN_WIDTH, MONEY_FORMAT, csv_bytes, table_pdf_bytes, workbook_bytes

ATTACKS = ['=HYPERLINK("http://example.org","click")', "+1+1", "-2+3", "@SUM(A1:A2)", "\t=1+1", "\n=1+1", "\r=1+1"]


def read(sheets):
    return load_workbook(BytesIO(workbook_bytes(sheets)))


def parse_csv(data):
    return list(csv.reader(StringIO(data.decode("utf-8-sig")), delimiter=";"))


class WorkbookTests(SimpleTestCase):
    def test_sheets_headers_rows_and_totals(self):
        workbook = read(
            [
                {
                    "name": "Fees",
                    "headers": ["Name", "Amount"],
                    "rows": [["Rossi", 10], ["Bianchi", 20]],
                    "totals": ["Total", 30],
                },
                {"name": "Empty", "headers": ["Name"], "rows": []},
            ]
        )
        self.assertEqual(workbook.sheetnames, ["Fees", "Empty"])
        sheet = workbook["Fees"]
        self.assertEqual(
            [[c.value for c in row] for row in sheet.iter_rows()],
            [["Name", "Amount"], ["Rossi", 10], ["Bianchi", 20], ["Total", 30]],
        )
        self.assertEqual(workbook["Empty"].max_row, 1)

    def test_header_and_totals_are_bold_and_the_header_is_frozen(self):
        sheet = read([{"name": "S", "headers": ["A", "B"], "rows": [[1, 2], [3, 4]], "totals": ["x", 6]}])["S"]
        self.assertTrue(all(cell.font.bold for cell in sheet[1]))
        self.assertFalse(any(cell.font.bold for cell in sheet[2]))
        self.assertTrue(all(cell.font.bold for cell in sheet[4]))
        self.assertEqual(sheet[4][0].border.top.style, "thin")
        self.assertEqual(sheet.freeze_panes, "A2")

    def test_decimal_stays_a_number_with_the_money_format(self):
        sheet = read(
            [{"name": "S", "headers": ["Amount", "Count"], "rows": [[Decimal("1234.50"), 3], [Decimal("-5"), None]]}]
        )["S"]
        cell = sheet["A2"]
        self.assertEqual((cell.value, cell.data_type, cell.number_format), (1234.5, "n", MONEY_FORMAT))
        self.assertEqual((sheet["A3"].value, sheet["A3"].data_type), (-5, "n"))  # un importo negativo non è un attacco
        self.assertEqual(sheet["B2"].number_format, "General")
        self.assertIsNone(sheet["B3"].value)

    def test_the_name_of_the_sheet_is_cut_to_31_characters(self):
        workbook = read([{"name": "N" * 80, "headers": ["A"], "rows": []}])
        self.assertEqual(workbook.sheetnames, ["N" * 31])

    def test_the_characters_that_excel_forbids_are_taken_out_of_the_name(self):
        # Con "/" o ":" nel nome openpyxl solleva ValueError e il file non si genera.
        for name, expected in (
            ("Q1/Q2: totals", "Q1 Q2 totals"),
            ("Fees [2026]", "Fees 2026"),
            ("a\\b*c?d", "a b c d"),
            ("'Fees'", "Fees"),
            ("  Fees   2026  ", "Fees 2026"),
        ):
            with self.subTest(name=name):
                self.assertEqual(read([{"name": name, "headers": ["A"], "rows": []}]).sheetnames, [expected])

    def test_the_name_is_cleaned_before_it_is_cut(self):
        workbook = read([{"name": "/" * 5 + "N" * 40, "headers": ["A"], "rows": []}])
        self.assertEqual(workbook.sheetnames, ["N" * 31])
        # Il taglio non lascia uno spazio in fondo.
        self.assertEqual(read([{"name": "A" * 30 + " B", "headers": ["A"], "rows": []}]).sheetnames, ["A" * 30])

    def test_a_name_with_nothing_left_is_the_default(self):
        for name in ("/", "[]:*?\\", " / ", "''", "", None):
            with self.subTest(name=name):
                with translation.override("en"):
                    self.assertEqual(read([{"name": name, "headers": ["A"], "rows": []}]).sheetnames, ["Sheet"])

    def test_the_default_name_is_translated(self):
        for language, expected in (("en", "Sheet"), ("it", "Foglio")):
            with translation.override(language):
                self.assertEqual(read([{"headers": ["A"], "rows": []}]).sheetnames, [expected])

    def test_no_sheet_gives_a_file_that_opens(self):
        self.assertEqual(len(read([]).sheetnames), 1)

    def test_lazy_labels_become_text(self):
        sheet = read(
            [{"name": gettext_lazy("Fees"), "headers": [gettext_lazy("Name")], "rows": [[gettext_lazy("Open")]]}]
        )["Fees"]
        self.assertEqual([[c.value for c in row] for row in sheet.iter_rows()], [["Name"], ["Open"]])

    def test_columns_grow_with_the_text_up_to_the_limit(self):
        sheet = read([{"name": "S", "headers": ["A", "B"], "rows": [["x" * 20, "y" * 500]]}])["S"]
        self.assertEqual(sheet.column_dimensions["A"].width, 22)
        self.assertEqual(sheet.column_dimensions["B"].width, MAX_COLUMN_WIDTH)

    def test_formulas_in_the_data_are_written_as_text(self):
        sheets = [{"name": "S", "headers": ATTACKS, "rows": [ATTACKS], "totals": ATTACKS}]
        data = workbook_bytes(sheets)
        with zipfile.ZipFile(BytesIO(data)) as archive:
            xml = archive.read("xl/worksheets/sheet1.xml").decode()
        self.assertNotIn("<f>", xml)  # nessuna cella è una formula
        sheet = load_workbook(BytesIO(data))["S"]
        for row in sheet.iter_rows():
            for cell, attack in zip(row, ATTACKS, strict=True):
                # Un a capo `\r` torna `\n`: lo normalizza la lettura dell'XML, non il codice.
                self.assertEqual((cell.value, cell.data_type), (attack.replace("\r", "\n"), "s"))
                self.assertTrue(cell.quotePrefix)

    def test_ordinary_text_is_left_alone(self):
        sheet = read([{"name": "S", "headers": ["A"], "rows": [["Rossi = Bianchi"], ["a-b"], ["x@y.it"]]}])["S"]
        self.assertEqual([sheet.cell(row=r, column=1).value for r in (2, 3, 4)], ["Rossi = Bianchi", "a-b", "x@y.it"])
        self.assertFalse(sheet["A2"].quotePrefix)

    def test_control_characters_do_not_break_the_file(self):
        sheet = read([{"name": "S", "headers": ["A"], "rows": [["a\x00b\x07c"]]}])["S"]
        self.assertEqual(sheet["A2"].value, "abc")

    def test_dates_are_real_dates(self):
        sheet = read([{"name": "S", "headers": ["D"], "rows": [[date(2026, 3, 5)], [datetime(2026, 3, 5, 14, 30)]]}])[
            "S"
        ]
        self.assertEqual((sheet["A2"].value, sheet["A2"].number_format), (datetime(2026, 3, 5), "dd/mm/yyyy"))
        self.assertEqual(
            (sheet["A3"].value, sheet["A3"].number_format), (datetime(2026, 3, 5, 14, 30), "dd/mm/yyyy hh:mm")
        )

    @override_settings(TIME_ZONE="Europe/Rome")
    def test_an_aware_datetime_near_midnight_is_written_in_local_time(self):
        # 22:30 UTC di giugno sono le 00:30 del giorno dopo a Roma (UTC+2).
        late = datetime(2026, 6, 30, 22, 30, tzinfo=UTC)
        sheet = read([{"name": "S", "headers": ["D"], "rows": [[late]]}])["S"]
        self.assertEqual(sheet["A2"].value, datetime(2026, 7, 1, 0, 30))


class CsvTests(SimpleTestCase):
    def test_bom_semicolon_and_crlf(self):
        data = csv_bytes(["Name", "Note"], [["Rossi", "a;b"], ["Bianchi", 'say "hi"']])
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))
        text = data.decode("utf-8-sig")
        self.assertEqual(text, 'Name;Note\r\nRossi;"a;b"\r\nBianchi;"say ""hi"""\r\n')

    def test_decimal_has_a_comma_and_two_decimals(self):
        rows = parse_csv(csv_bytes(["A"], [[Decimal("1234.5")], [Decimal("-5")], [Decimal("0.5")], [None], [7]]))
        self.assertEqual([row[0] for row in rows[1:]], ["1234,50", "-5,00", "0,50", "", "7"])

    def test_float_has_a_comma_like_decimal_but_is_not_rounded(self):
        rows = parse_csv(csv_bytes(["A"], [[1.5], [0.1], [-2.0], [1234.5678], [1e-07], [3.0]]))
        self.assertEqual([row[0] for row in rows[1:]], ["1,5", "0,1", "-2,0", "1234,5678", "1e-07", "3,0"])

    def test_int_and_bool_stay_as_they_are(self):
        rows = parse_csv(csv_bytes(["A"], [[7], [-3], [0], [True], [False]]))
        self.assertEqual([row[0] for row in rows[1:]], ["7", "-3", "0", "True", "False"])

    def test_decimal_rounds_half_up(self):
        # Come gli importi a video (formats.quantize): mezzo centesimo verso l'alto, non al pari.
        rows = parse_csv(csv_bytes(["A"], [[Decimal("0.125")], [Decimal("2.345")]]))
        self.assertEqual([row[0] for row in rows[1:]], ["0,13", "2,35"])

    def test_accents_survive(self):
        self.assertEqual(parse_csv(csv_bytes(["Città"], [["Cantù"]])), [["Città"], ["Cantù"]])

    def test_dates(self):
        rows = parse_csv(csv_bytes(["D"], [[date(2026, 3, 5)], [datetime(2026, 3, 5, 14, 30)]]))
        self.assertEqual([row[0] for row in rows[1:]], ["05/03/2026", "05/03/2026 14:30"])

    @override_settings(TIME_ZONE="Europe/Rome")
    def test_an_aware_datetime_near_midnight_is_written_in_local_time(self):
        late = datetime(2026, 6, 30, 22, 30, tzinfo=UTC)
        self.assertEqual(parse_csv(csv_bytes(["D"], [[late]]))[1], ["01/07/2026 00:30"])

    def test_formulas_in_the_data_get_an_apostrophe(self):
        rows = parse_csv(csv_bytes(ATTACKS, [ATTACKS]))
        expected = ["'" + attack for attack in ATTACKS]
        self.assertEqual(rows[0], expected)
        self.assertEqual(rows[1], expected)

    def test_ordinary_text_is_left_alone(self):
        self.assertEqual(
            parse_csv(csv_bytes(["A"], [["Rossi = Bianchi"], ["a-b"]]))[1:], [["Rossi = Bianchi"], ["a-b"]]
        )

    def test_lazy_labels_become_text(self):
        self.assertEqual(parse_csv(csv_bytes([gettext_lazy("Name")], [[gettext_lazy("Open")]])), [["Name"], ["Open"]])

    def test_it_needs_no_extra(self):
        with mock.patch.dict(sys.modules, {"openpyxl": None, "reportlab": None}):
            self.assertTrue(csv_bytes(["A"], [[1]]).startswith(b"\xef\xbb\xbf"))


class TablePdfTests(SimpleTestCase):
    ROWS = [["Rossi", Decimal("10.5"), None], ["Bianchi", 20, date(2026, 3, 5)]]

    def texts(self, **kwargs):
        """The texts of every paragraph of a document."""
        with mock.patch("reportlab.platypus.Paragraph", wraps=Paragraph) as spy:
            table_pdf_bytes(**{"title": "T", "subtitle": "S", "headers": ["A", "B", "C"], "rows": [], **kwargs})
        return [call.args[0] for call in spy.call_args_list]

    def test_with_rows_and_totals(self):
        data = table_pdf_bytes("Fees", "March", ["A", "B", "C"], self.ROWS, totals=["Total", 30, ""], widths=[3, 1, 1])
        self.assertTrue(data.startswith(b"%PDF"))

    def test_portrait_without_subtitle_or_totals(self):
        data = table_pdf_bytes("Fees", "", ["A", "B", "C"], self.ROWS, landscape_page=False)
        self.assertTrue(data.startswith(b"%PDF"))

    def test_without_rows_the_text_is_translated(self):
        with translation.override("en"):
            self.assertIn("No data for the chosen filters.", self.texts())
        with translation.override("it"):
            self.assertIn("Nessun dato per i filtri scelti.", self.texts())
        self.assertTrue(table_pdf_bytes("Fees", "", ["A"], []).startswith(b"%PDF"))

    def test_the_empty_text_can_be_replaced(self):
        self.assertIn(escape("Nothing here <&>"), self.texts(empty_text="Nothing here <&>"))
        self.assertNotIn("No data for the chosen filters.", self.texts(empty_text="Nothing"))

    def test_markup_in_the_data_is_text_not_markup(self):
        nasty = "<b>unclosed & <i>x</para>"
        data = table_pdf_bytes(nasty, nasty, [nasty], [[nasty]], totals=[nasty])
        self.assertTrue(data.startswith(b"%PDF"))
        data = table_pdf_bytes(nasty, nasty, [nasty], [], empty_text=nasty)
        self.assertTrue(data.startswith(b"%PDF"))

    def test_lazy_labels_become_text(self):
        data = table_pdf_bytes(
            gettext_lazy("Fees"), gettext_lazy("March"), [gettext_lazy("Name")], [[gettext_lazy("Open")]]
        )
        self.assertTrue(data.startswith(b"%PDF"))

    def test_widths_must_be_one_for_each_header_and_add_up_to_something(self):
        for widths in ([1, 2], [1, 2, 3, 4], [], [0, 0, 0], [1, -2, 3], [1, 0, 1], [-1, -1, -1]):
            with self.subTest(widths=widths):
                with self.assertRaises(ValueError) as caught:
                    table_pdf_bytes("T", "", ["A", "B", "C"], self.ROWS, widths=widths)
                self.assertIn("widths", str(caught.exception))
        # Anche senza righe: l'errore è nella chiamata, non nei dati.
        with self.assertRaises(ValueError):
            table_pdf_bytes("T", "", ["A", "B", "C"], [], widths=[1])

    def test_the_message_says_what_is_wrong(self):
        with self.assertRaisesMessage(ValueError, "widths has 2 values for 3 headers"):
            table_pdf_bytes("T", "", ["A", "B", "C"], self.ROWS, widths=[1, 2])
        with self.assertRaisesMessage(ValueError, "widths must be weights above 0"):
            table_pdf_bytes("T", "", ["A", "B", "C"], self.ROWS, widths=[0, 0, 0])

    def test_valid_widths_and_no_widths_still_work(self):
        for widths in (None, [3, 1, 1], [0.5, 1, 2], (1, 1, 1)):
            with self.subTest(widths=widths):
                self.assertTrue(table_pdf_bytes("T", "", ["A", "B", "C"], self.ROWS, widths=widths).startswith(b"%PDF"))

    def test_the_header_color_is_a_parameter(self):
        def background(**kwargs):
            with mock.patch("reportlab.platypus.TableStyle", wraps=TableStyle) as spy:
                table_pdf_bytes("T", "", ["A"], [["x"]], **kwargs)
            commands = spy.call_args.args[0]
            return next(command[3] for command in commands if command[:3] == ("BACKGROUND", (0, 0), (-1, 0)))

        self.assertEqual(background().hexval(), "0x2f4858")
        self.assertEqual(background(header_color="#ff0000").hexval(), "0xff0000")


class ExtraMissingTests(SimpleTestCase):
    def test_workbook_without_openpyxl(self):
        with mock.patch.dict(sys.modules, {"openpyxl": None}):
            with self.assertRaises(ImproperlyConfigured) as caught:
                workbook_bytes([{"name": "S", "headers": ["A"], "rows": []}])
        self.assertIn("install fmc-django[exports]", str(caught.exception))

    def test_pdf_without_reportlab(self):
        with mock.patch.dict(sys.modules, {"reportlab": None}):
            with self.assertRaises(ImproperlyConfigured) as caught:
                table_pdf_bytes("T", "", ["A"], [["x"]])
        self.assertIn("install fmc-django[exports]", str(caught.exception))
