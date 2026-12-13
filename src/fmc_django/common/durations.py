"""Durations written as HH:MM, the way the API shows them (D48).

    format_duration(timedelta(minutes=150))        # "02:30"
    format_duration(timedelta(hours=125, minutes=30))   # "125:30": hours are not cut at 24
    parse_duration("02:30")                         # timedelta(hours=2, minutes=30)

The text is rounded to the nearest minute like `formatDuration` of `@fmc/ui/format`: half a minute
goes away from zero. Parsing is strict on purpose (ASCII digits, no sign, no spaces).
"""

import re
from datetime import timedelta

# Una durata mostrata ha almeno due cifre di ore; in lettura bastano 1-5 cifre.
_PARSE = re.compile(r"([0-9]{1,5}):([0-9]{2})", re.ASCII)
_MICROSECONDS_PER_MINUTE = 60 * 1_000_000


class DurationParseError(ValueError):
    """Text that is not HH:MM. `minutes_out_of_range` is True when only the minutes are wrong (60 or more)."""

    def __init__(self, message: str, minutes_out_of_range: bool = False):
        super().__init__(message)
        self.minutes_out_of_range = minutes_out_of_range


def whole_minutes(value: timedelta) -> int:
    """Minutes of a duration, rounded to the nearest (half away from zero), negative for a negative one."""
    microseconds = value // timedelta(microseconds=1)  # intero esatto, senza float
    minutes = (abs(microseconds) + _MICROSECONDS_PER_MINUTE // 2) // _MICROSECONDS_PER_MINUTE
    return -minutes if microseconds < 0 else minutes


def format_duration(value: timedelta | None, signed: bool = False) -> str:
    """
    A timedelta as `HH:MM`, rounded to the nearest minute (half away from zero); None is `00:00`.
    The sign is written only with `signed=True` and never on `-00:00`; without it the absolute value is used.
    """
    total = whole_minutes(value or timedelta())
    sign = "-" if signed and total < 0 else ""
    hours, minutes = divmod(abs(total), 60)
    return f"{sign}{hours:02d}:{minutes:02d}"


def parse_duration(text: str) -> timedelta:
    """`HH:MM` (1-5 digits of hours, 2 of minutes 00-59, no sign) as a timedelta; ValueError otherwise."""
    match = _PARSE.fullmatch(text) if isinstance(text, str) else None
    if match is None:
        raise DurationParseError("Use the HH:MM format.")
    hours, minutes = int(match[1]), int(match[2])
    if minutes > 59:
        raise DurationParseError("Minutes must be between 00 and 59.", minutes_out_of_range=True)
    return timedelta(hours=hours, minutes=minutes)
