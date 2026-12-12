"""Codes of the audit log (audit-log.md, L02-L05, L11, L20).

A code has eight characters, `DOM SS NN S`: domain (3, declared by the project in FMC_LOG_DOMAINS),
subsystem (2, the common ones below plus FMC_LOG_SUBSYSTEMS), number (2, which operation) and
severity (1, how it went). The same number is the same operation: `PLNML01I` sent, `PLNML01E` failed.

Projects declare their own codes (numbers 04-89) as LogCode constants in one module and check it
with `registry_errors()` in a test. Reserved numbers come from `reserved()`.
"""

import re
from types import ModuleType
from typing import NamedTuple

from fmc_django.common.settings import fmc_setting

SUBSYSTEMS = {
    "DB": "database writes",
    "FL": "files",
    "ML": "mail",
    "AU": "access",
    "EX": "external services",
}

SEVERITIES = {
    "I": "information",
    "W": "warning",
    "E": "error",
    "S": "severe",
    "F": "fatal",
}

# Numeri riservati, uguali in ogni dominio (L05, L12): numero -> (sottosistema, severità, operazione).
RESERVED = {
    1: ("DB", "I", "record created"),
    2: ("DB", "I", "record updated"),
    3: ("DB", "I", "record deleted"),
    90: ("DB", "W", "data rejected by validation (400)"),
    91: ("DB", "W", "database constraint violated"),
    92: ("DB", "W", "delete blocked by related records"),
    93: ("AU", "W", "access denied (401, 403)"),
    94: ("DB", "W", "resource not found (404)"),
    95: ("DB", "W", "request not allowed (405, 409, 429, other 4xx)"),
    99: ("DB", "E", "unhandled exception (500)"),
}
OWN_NUMBERS = range(4, 90)

RECORD_CREATED = 1
RECORD_UPDATED = 2
RECORD_DELETED = 3

_CODE = re.compile(r"(?P<domain>[A-Z]{3})(?P<subsystem>[A-Z]{2})(?P<number>[0-9]{2})(?P<severity>[A-Z])")


def domains() -> dict:
    return dict(fmc_setting("FMC_LOG_DOMAINS"))


def subsystems() -> dict:
    return {**SUBSYSTEMS, **fmc_setting("FMC_LOG_SUBSYSTEMS")}


class LogCode(NamedTuple):
    """
    One code of the log. The parts are kept apart because the model stores them in their own fields.
    `message` is the optional sentence of the rows with this code, a translatable text with the
    values of `log_event(params=...)` as `%(name)s` placeholders:
        LogCode("ACC", "AU", 4, "W", message=_("Login failed for user #%(user)s from %(ip)s"))
    Compare codes by `.code`, not with `==`, and do not use a LogCode as a dict key or in a set:
    the message is part of the tuple, so two constants of the same code with different messages differ.
    """

    domain: str
    subsystem: str
    number: int
    severity: str
    message: str = ""

    @property
    def code(self) -> str:
        return f"{self.domain}{self.subsystem}{self.number:02d}{self.severity}"

    def __str__(self) -> str:
        return self.code

    @classmethod
    def parse(cls, code: str, message: str = "") -> "LogCode":
        match = _CODE.fullmatch(code or "")
        if not match:
            raise ValueError(f"Not a log code: {code!r}")
        return cls(match["domain"], match["subsystem"], int(match["number"]), match["severity"], message)

    def errors(self) -> list[str]:
        """What is wrong with this code against the vocabulary; empty when it is valid."""
        problems = []
        if self.domain not in domains():
            problems.append(f"{self.code}: domain {self.domain!r} is not in FMC_LOG_DOMAINS")
        if self.subsystem not in subsystems():
            problems.append(f"{self.code}: unknown subsystem {self.subsystem!r}")
        if self.severity not in SEVERITIES:
            problems.append(f"{self.code}: unknown severity {self.severity!r}")
        if self.number in RESERVED:
            subsystem, severity, _operation = RESERVED[self.number]
            if (self.subsystem, self.severity) != (subsystem, severity):
                problems.append(f"{self.code}: number {self.number:02d} is reserved for {subsystem}..{severity}")
        elif self.number not in OWN_NUMBERS:
            problems.append(f"{self.code}: number {self.number} is neither reserved nor in 04-89")
        return problems

    def validate(self) -> "LogCode":
        problems = self.errors()
        if problems:
            raise ValueError("; ".join(problems))
        return self


def reserved(domain: str, number: int, message: str = "") -> LogCode:
    """
    The reserved code of a domain, e.g. reserved("ACC", RECORD_CREATED) is ACCDB01I. `message` is
    the sentence of the rows (for the rejections 90-99 see REJECTION_MESSAGES in `messages`).
    """
    subsystem, severity, _operation = RESERVED[number]
    return LogCode(domain, subsystem, number, severity, message)


def registry_errors(module: ModuleType) -> list[str]:
    """
    Integrity of a module of codes (L11, L20): every LogCode constant must be valid, must not use a
    reserved number (those come from reserved()) and no two constants may share the same code.
    A project calls it from a test, so a wrong code stops the CI.
    """
    problems = []
    seen = {}
    for name, value in sorted(vars(module).items()):
        if not isinstance(value, LogCode):
            continue
        problems += [f"{name}: {problem}" for problem in value.errors()]
        if value.number in RESERVED:
            problems.append(f"{name}: {value.code} uses a reserved number, take it from reserved()")
        if value.code in seen:
            problems.append(f"{name}: same code {value.code} as {seen[value.code]}")
        seen.setdefault(value.code, name)
    return problems
