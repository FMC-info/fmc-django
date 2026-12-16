"""Amounts and dates in the Italian format, and the commercial rounding of amounts.

They live here because several domains that do not import each other need them (a report and the
accounting that hands it the open invoices): two copies of the same formatting end up different on the
first amount with thousands.
"""

import calendar
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

CENTS = Decimal("0.01")
ZERO = Decimal("0.00")


def quantize(value) -> Decimal:
    """Round to the cent with the commercial rule (half a cent goes up).

    `None` (and any empty value) counts as zero: amounts come from fields that can be empty (a new
    line has no totals yet), and an error in the middle of a sum helps nobody.
    """
    if not isinstance(value, Decimal):
        value = Decimal(str(value or 0))
    return value.quantize(CENTS, rounding=ROUND_HALF_UP)


def format_amount(value, symbol=True) -> str:
    """1234.5 -> '1.234,50 €'; -1234.5 -> '-1.234,50 €'; `symbol=False` drops the euro sign.

    Dot for thousands and comma for decimals, the opposite of Python: the swap goes through a service
    character because two plain replacements would undo each other. The amount is rounded like
    `quantize()`, so the text shows the amount that is saved.
    """
    amount = quantize(value)
    if not amount:
        amount = ZERO  # niente «-0,00» per un importo negativo che arrotonda a zero
    text = f"{amount:,.2f}".replace(",", "§").replace(".", ",").replace("§", ".")
    return f"{text} €" if symbol else text


def _to_date(value):
    """The date of a date, a datetime (in the current time zone if aware) or an ISO text; None if not a date."""
    if isinstance(value, str):
        try:
            value = parse_datetime(value.strip()) or parse_date(value.strip())
        except ValueError:
            return None
    if isinstance(value, datetime):
        # Il database restituisce le ore in UTC: il giorno è quello dell'ora locale.
        return (timezone.localtime(value) if timezone.is_aware(value) else value).date()
    return value if isinstance(value, date) else None


def format_date(value) -> str:
    """A date as `dd/mm/yyyy`; empty values give ''.

    It takes a date, a datetime (an aware one is read in the current time zone, so 23:30 UTC of the 31st
    is the 1st in Italy) or the ISO text found in JSON copies of records. A text that is not a date comes
    back as it was written.
    """
    if not value:
        return ""
    day = _to_date(value)
    if day is None:
        return str(value)
    return f"{day.day:02d}/{day.month:02d}/{day.year:04d}"


def end_of_month(day: date) -> date:
    """The last day of the month of `day`: 28, 29, 30 or 31 by month and leap year."""
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])
