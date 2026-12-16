"""Exports of a list as a table: .xlsx, CSV and PDF, built in memory (nothing on disk, nothing archived).

    from fmc_django.common.exports import csv_bytes, table_pdf_bytes, workbook_bytes

    workbook_bytes([{"name": _("Fees"), "headers": [...], "rows": [[...]], "totals": [...]}])  # .xlsx
    csv_bytes(headers, rows)                                                                 # CSV for Excel
    table_pdf_bytes(title, subtitle, headers, rows, totals=totals)                           # PDF

A report is the picture of a moment: it is made again when needed, and keeping a copy of every download
would fill the archive with almost equal versions. The view answers with the bytes (`FileResponse` on a
`BytesIO`) after its own permission check and its row of the log.

The .xlsx and the PDF need the extra `exports` (`pip install fmc-django[exports]`: openpyxl and reportlab),
imported only when called: without it they raise ImproperlyConfigured. The CSV needs nothing.

What goes in a cell:
- amounts as `Decimal` (or a number), never as an already formatted string: a number written as text
  cannot be summed. A `Decimal` is a number with `MONEY_FORMAT` in the sheet, and «1234,50» (comma, two
  decimals) in the CSV, where a `float` has the comma too (not rounded) and an `int` stays as it is;
- a `date` or a `datetime` is a real date of Excel in the sheet (`dd/mm/yyyy`, with `hh:mm` for a
  datetime) and `dd/mm/yyyy` or `dd/mm/yyyy HH:MM` in the CSV. An aware datetime is converted to the local
  time first (`timezone.localtime`): the database gives UTC, and near midnight the day would be wrong;
- everything else is text through `str()`, so the translated labels (lazy) can be passed as they are.

Formula injection: a text that begins with `=`, `+`, `-`, `@`, a tab or a line break is run as a formula
by a spreadsheet, so a name typed by a user like `=HYPERLINK(...)` would be a way in. In the sheet it is
written as text (the cell is a string, with the quote prefix of Excel, so editing it does not turn it into
a formula); in the CSV, that has no types, it gets an apostrophe in front. Numbers are never touched: a
negative amount is a number, a text «-5» is not (pass the number). The PDF has no formulas, but its texts
go through `xml.sax.saxutils.escape`, because ReportLab reads them as markup.
"""

import csv
import re
from datetime import date, datetime
from decimal import Decimal
from importlib import import_module
from io import BytesIO, StringIO

from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone
from django.utils.translation import gettext as _

from fmc_django.common.formats import quantize

# Formato numerico italiano per gli importi: separatore di migliaia e due decimali.
MONEY_FORMAT = "#,##0.00"
# Oltre questa larghezza la colonna non cresce più: una nota lunga renderebbe il foglio
# illeggibile spingendo tutto il resto fuori schermo.
MAX_COLUMN_WIDTH = 50

DATE_FORMAT = "dd/mm/yyyy"
DATETIME_FORMAT = "dd/mm/yyyy hh:mm"
# Colore di sfondo dell'intestazione del PDF, se il progetto non ne sceglie un altro.
PDF_HEADER_COLOR = "#2f4858"

# Il nome di un foglio: al più 31 caratteri, senza questi (limiti di Excel).
SHEET_NAME_MAX_LENGTH = 31
_SHEET_FORBIDDEN = re.compile(r"[\[\]:*?/\\]")

# Un testo che comincia così un foglio di calcolo lo esegue come formula.
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r", "\n")


def _require(module, purpose):
    """Imports an optional library (the package is imported first, so a missing one is seen even if a submodule is loaded)."""
    try:
        return import_module(module)
    except ImportError:
        raise ImproperlyConfigured(f"{purpose} needs {module}: install fmc-django[exports].") from None


def _is_formula(text):
    return text.startswith(_FORMULA_STARTS)


def _local(value):
    """A datetime without time zone: the aware ones go to the local time first."""
    if timezone.is_aware(value):
        value = timezone.localtime(value)
    return value.replace(tzinfo=None)


# ---------------------------------------------------------------------------------------------------
# .xlsx
# ---------------------------------------------------------------------------------------------------


def workbook_bytes(sheets):
    """
    An .xlsx with one sheet for each list. `sheets` is a list of dicts:

        {"name": str, "headers": [str], "rows": [[value, ...]], "totals": [value, ...] | None}

    The name is cleaned of the characters that Excel forbids in it (`[ ] : * ? / \\`, each one becomes a
    space) and cut to 31 characters (its limit); with no name, or nothing left of it, it is the translated
    «Sheet».
    The header is bold and frozen: a report of three hundred rows scrolls, and without it halfway down you
    no longer know what each column is. `totals`, if present, is the last row, bold with a line above: it
    is how it is found in a long list, without adding it up again by hand. With no sheet at all the file
    has one empty sheet (a workbook with none cannot be opened).
    """
    _require("openpyxl", "The .xlsx export")
    from openpyxl import Workbook

    workbook = Workbook()
    workbook.remove(workbook.active)  # il foglio vuoto di partenza non serve a nessuno
    for sheet in sheets:
        _write_sheet(workbook, sheet)
    if not workbook.worksheets:
        workbook.create_sheet(_("Sheet"))
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _sheet_name(name):
    """A name that Excel accepts: without `[ ] : * ? / \\` (each one becomes a space), without apostrophes at the
    ends, at most 31 characters; the translated «Sheet» when nothing is left."""
    # Excel rifiuta questi caratteri e i 31 caratteri sono il suo limite: un nome sbagliato farebbe
    # fallire il salvataggio a fine generazione, quando il lavoro è già tutto fatto (openpyxl solleva).
    cleaned = " ".join(_SHEET_FORBIDDEN.sub(" ", str(name or "")).split()).strip("'")
    return (cleaned or str(_("Sheet")))[:SHEET_NAME_MAX_LENGTH].strip().strip("'") or str(_("Sheet"))


def _write_sheet(workbook, sheet):
    from openpyxl.styles import Alignment, Border, Font, Side
    from openpyxl.utils import get_column_letter

    worksheet = workbook.create_sheet(_sheet_name(sheet.get("name")))
    headers = list(sheet.get("headers") or [])
    rows = [list(row) for row in sheet.get("rows") or []]
    totals = list(sheet["totals"]) if sheet.get("totals") else None

    for row_number, values in enumerate([headers, *rows, *([totals] if totals else [])], start=1):
        for column, value in enumerate(values, start=1):
            _write_cell(worksheet.cell(row=row_number, column=column), value)

    for cell in worksheet[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(vertical="center")
    if totals:
        top = Border(top=Side(style="thin"))
        for cell in worksheet[worksheet.max_row]:
            cell.font = Font(bold=True)
            cell.border = top

    for index, header in enumerate(headers, start=1):
        longest = max(
            [len(str(header))]
            + [
                len(str(row[index - 1]))
                for row in [*rows, *([totals] if totals else [])]
                if len(row) >= index and row[index - 1] is not None
            ]
        )
        worksheet.column_dimensions[get_column_letter(index)].width = min(longest + 2, MAX_COLUMN_WIDTH)
    # Intestazione bloccata: vedi il docstring di workbook_bytes.
    worksheet.freeze_panes = "A2"


def _write_cell(cell, value):
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

    if value is None:
        return
    if isinstance(value, bool | int | float):
        cell.value = value
    elif isinstance(value, Decimal):
        # openpyxl non sa scrivere un Decimal: diventa float **solo qui**, dopo che
        # tutti i conti (e i totali) sono stati fatti in Decimal.
        cell.value = float(value)
        cell.number_format = MONEY_FORMAT
    elif isinstance(value, datetime):
        # openpyxl non accetta un datetime con il fuso.
        cell.value = _local(value)
        cell.number_format = DATETIME_FORMAT
    elif isinstance(value, date):
        cell.value = value
        cell.number_format = DATE_FORMAT
    else:
        # I caratteri di controllo fanno fallire il salvataggio: via, il resto del testo resta.
        text = ILLEGAL_CHARACTERS_RE.sub("", str(value))
        cell.value = text
        if _is_formula(text):
            # Una stringa «=...» per openpyxl è una formula: la si rifà testo, con il prefisso di Excel.
            cell.data_type = "s"
            cell.quotePrefix = True


# ---------------------------------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------------------------------


def csv_bytes(headers, rows):
    """
    A CSV that Excel opens with a double click: separator `;` and comma as the decimal mark, as the
    Italian version wants (with the comma as the field separator everything would open in one column).
    Lines end with CRLF. A `Decimal` is written with two decimals («1234,50»); a `float` has the comma too
    but is not rounded (`repr`: «1,5», «0,1»); an `int` and a `bool` stay as they are.

    UTF-8 with BOM: without it Excel reads the accents as strange characters.
    """
    buffer = StringIO()
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow([_csv_value(header) for header in headers])
    for row in rows:
        writer.writerow([_csv_value(value) for value in row])
    return buffer.getvalue().encode("utf-8-sig")


def _csv_value(value):
    if value is None:
        return ""
    if isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        # Con la virgola come i Decimal (Excel italiano non legge "1.5" come numero), ma senza arrotondare.
        return repr(float(value)).replace(".", ",")
    if isinstance(value, Decimal):
        # Arrotondamento commerciale (mezzo centesimo verso l'alto), come gli importi a video.
        return f"{quantize(value):.2f}".replace(".", ",")
    if isinstance(value, datetime):
        return _local(value).strftime("%d/%m/%Y %H:%M")
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    text = str(value)
    return f"'{text}" if _is_formula(text) else text


# ---------------------------------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------------------------------


def table_pdf_bytes(
    title,
    subtitle,
    headers,
    rows,
    totals=None,
    widths=None,
    landscape_page=True,
    empty_text=None,
    header_color=PDF_HEADER_COLOR,
):
    """
    A list on a page: title, subtitle, header, rows and, at the bottom, the row of the totals.

    A generic renderer, not the layout of a document: it serves the reports, where the content changes with
    the filters and the only fixed thing is the shape, a table with totals below. Values go through `str()`
    (None is empty): format amounts and dates before, as you want to read them on paper.

    `widths` are relative weights, normalized to the usable width of the page, so adding a column does not
    mean redoing the sums in millimetres. Landscape by default: a report has a dozen columns, and upright
    they are cut or unreadable. With no rows the page says `empty_text` (default «No data for the chosen
    filters.», translated). `header_color` is the background of the header, a hexadecimal string.

    Raises ValueError when `widths` has not one weight for each header, or a weight is 0 or negative (a
    column with no width cannot be drawn, and weights that add up to 0 or less have nothing to divide).
    """
    headers = list(headers)
    if widths is not None:
        widths = list(widths)
        if len(widths) != len(headers):
            raise ValueError(f"widths has {len(widths)} values for {len(headers)} headers: one for each column.")
        # Un peso a 0 darebbe una colonna larga 0, che ReportLab non sa disegnare (solleva a metà generazione).
        if any(weight <= 0 for weight in widths):
            raise ValueError("widths must be weights above 0, one for each column.")
    _require("reportlab", "The PDF export")
    from xml.sax.saxutils import escape

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    def text(value):
        # ReportLab legge i testi come marcatura: < e & dei dati devono essere testo.
        return escape("" if value is None else str(value))

    buffer = BytesIO()
    pagesize = landscape(A4) if landscape_page else A4
    margin = 12 * mm
    document = SimpleDocTemplate(
        buffer, pagesize=pagesize, topMargin=margin, bottomMargin=margin, leftMargin=margin, rightMargin=margin
    )

    styles = getSampleStyleSheet()
    head_style = ParagraphStyle(
        "ReportHead",
        parent=styles["Normal"],
        fontName="Helvetica-Bold",
        fontSize=7.5,
        leading=9.5,
        textColor=colors.white,
    )
    cell_style = ParagraphStyle("ReportCell", parent=styles["Normal"], fontName="Helvetica", fontSize=7.5, leading=9.5)
    cell_bold = ParagraphStyle("ReportCellBold", parent=cell_style, fontName="Helvetica-Bold")

    flowables = [Paragraph(text(title), styles["Heading2"])]
    if subtitle:
        flowables.append(Paragraph(text(subtitle), styles["Normal"]))
    flowables.append(Spacer(1, 4 * mm))

    rows = list(rows)
    if not rows:
        flowables.append(Paragraph(text(empty_text or _("No data for the chosen filters.")), styles["Normal"]))
        document.build(flowables)
        return buffer.getvalue()

    data = [[Paragraph(text(header), head_style) for header in headers]]
    data += [[Paragraph(text(value), cell_style) for value in row] for row in rows]
    if totals:
        data.append([Paragraph(text(value), cell_bold) for value in totals])

    usable = pagesize[0] - 2 * margin
    weights = widths or [1] * len(headers)
    col_widths = [usable * weight / sum(weights) for weight in weights]

    table = Table(data, colWidths=col_widths, repeatRows=1)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(header_color)),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#c8c8c8")),
        ("LEFTPADDING", (0, 0), (-1, -1), 3),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        # Righe alternate: con una dozzina di colonne l'occhio perde la riga a metà strada.
        ("ROWBACKGROUNDS", (0, 1), (-1, -2 if totals else -1), [colors.white, colors.HexColor("#f2f4f6")]),
    ]
    if totals:
        style += [
            ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#e6e9ec")),
            ("LINEABOVE", (0, -1), (-1, -1), 0.8, colors.black),
        ]
    table.setStyle(TableStyle(style))
    flowables.append(table)

    document.build(flowables)
    return buffer.getvalue()
