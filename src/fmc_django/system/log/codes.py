"""Codes of the audit log (audit-log.md, L02-L05, L11, L20, L33).

A code has eight characters, `APP OG NN S`: application (3, a domain declared in FMC_LOG_DOMAINS), object
(2, a table or a common area), number (2, which operation) and severity (1, how it went). The same number is
the same operation: `PLNML04I` sent, `PLNML04E` failed.

Index: common areas, table codes and reserved numbers; the object code of a model; LogCode and reserved();
the codes the settings give to the package commands; vocabulary and integrity of a registry.

- A table has its code in PACKAGE_OBJECTS (the package ones) or in FMC_LOG_OBJECTS ({"app_label.Model": "CL"}).
- A common area is what is not a table: SUBSYSTEMS plus the project's own ones in FMC_LOG_SUBSYSTEMS.
- `DB` (the writes of the format before, `DOM DB NN S`) is forbidden, so that an old code never means a new one.
  The rows already written with it are never converted: they are still read and filtered.
- The numbers 01-03 (a record created, updated, deleted) go only with the code of a table.

Projects declare their own codes (numbers 04-89) as LogCode constants in one module and check it with
`registry_errors()` in a test. Reserved numbers come from `reserved()`. The check of the settings never
crashes on a malformed one: it reports it (fmc_log.E001 and E002).
"""

import re
import warnings
import weakref
from types import ModuleType
from typing import NamedTuple

from django.apps import apps
from django.db.models.signals import m2m_changed
from django.utils.translation import pgettext_lazy

from fmc_django.common.settings import fmc_setting

SUBSYSTEMS = {
    "FL": pgettext_lazy("log area", "files"),
    "ML": pgettext_lazy("log area", "mail"),
    "AU": pgettext_lazy("log area", "access"),
    "EX": pgettext_lazy("log area", "external services"),
    "RQ": pgettext_lazy("log area", "request to a view without a table"),
}
FORBIDDEN_OBJECT = "DB"
# L33: codes of the format before, never in a new code but still read in the old rows.
OLD_OBJECTS = {FORBIDDEN_OBJECT: pgettext_lazy("log area", "database writes")}
PACKAGE_OBJECTS = {"fmc_log.Log": "LG", "fmc_settings.AppSettings": "IS"}

SEVERITIES = {
    "I": "information",
    "W": "warning",
    "E": "error",
    "S": "severe",
    "F": "fatal",
}

# Reserved numbers, the same for every domain and object (L05, L12): number -> (severity, operation).
RESERVED = {
    1: ("I", "record created"),
    2: ("I", "record updated"),
    3: ("I", "record deleted"),
    90: ("W", "data rejected by validation (400)"),
    91: ("W", "database constraint violated"),
    92: ("W", "delete blocked by related records"),
    93: ("W", "access denied (401, 403)"),
    94: ("W", "resource not found (404)"),
    95: ("W", "request not allowed (405, 409, 429, other 4xx)"),
    99: ("E", "unhandled exception (500)"),
}
OWN_NUMBERS = range(4, 90)

RECORD_CREATED = 1
RECORD_UPDATED = 2
RECORD_DELETED = 3
RECORD_NUMBERS = (RECORD_CREATED, RECORD_UPDATED, RECORD_DELETED)

# Settings that give a package command (or the geocoding) the code of its row.
SETTINGS_CODES = ("FMC_LOG_CLEANUP_CODE", "FMC_SETTINGS_ROTATE_CODE", "FMC_GEOCODER_LOG_CODE")

_CODE = re.compile(r"(?P<domain>[A-Z]{3})(?P<object_code>[A-Z]{2})(?P<number>[0-9]{2})(?P<severity>[A-Z])")
_OBJECT = re.compile(r"[A-Z]{2}")

# Tables registered with track_model(), label -> model: each of them needs a code.
_tracked: dict[str, type] = {}


def _setting_dict(name) -> dict:
    """A setting that must be a dict; empty when it is something else (vocabulary_errors() says so)."""
    value = fmc_setting(name)
    return value if isinstance(value, dict) else {}


def _is_object_code(code) -> bool:
    return isinstance(code, str) and _OBJECT.fullmatch(code) is not None and code != FORBIDDEN_OBJECT


def domains() -> dict:
    try:
        return dict(fmc_setting("FMC_LOG_DOMAINS"))
    except (TypeError, ValueError):
        return {}


def subsystems() -> dict:
    """The common areas and those of the project, with their description."""
    project = _setting_dict("FMC_LOG_SUBSYSTEMS")
    return {**SUBSYSTEMS, **{code: text for code, text in project.items() if _is_object_code(code)}}


def objects() -> dict:
    """The tables with a code, {"app_label.Model": code}: the package ones and FMC_LOG_OBJECTS."""
    project = _setting_dict("FMC_LOG_OBJECTS")
    # Le tabelle del pacchetto per ultime: il progetto non ne cambia la sigla.
    return {**{label: code for label, code in project.items() if isinstance(label, str)}, **PACKAGE_OBJECTS}


def object_for(model_or_label) -> str | None:
    """The object code of a model, given as a class or as "app_label.Model"; None without one.

    A proxy without an entry of its own has the code of its concrete model.
    """
    tables = objects()
    model = None if isinstance(model_or_label, str) else model_or_label
    label = model_or_label if model is None else model._meta.label
    code = tables.get(label)
    if code is None and model is None:
        try:
            model = apps.get_model(label)
        except (LookupError, ValueError):
            return None
    if code is None and model._meta.proxy:
        code = tables.get(model._meta.concrete_model._meta.label)
    return code if isinstance(code, str) and code else None


def object_codes() -> dict:
    """Every valid object code with its English description: the common areas and the tables (their label)."""
    tables = {code: label for label, code in objects().items() if _is_object_code(code)}
    return {**tables, **subsystems()}


def object_label(object_code: str) -> str:
    """The readable name of an object code in the active language: its area or table, else the code."""
    text = {**subsystems(), **OLD_OBJECTS}.get(object_code)
    if text is not None:
        return str(text)
    label = object_codes().get(object_code)
    if label is None:
        return object_code
    try:
        return str(apps.get_model(label)._meta.verbose_name)
    except (LookupError, ValueError):
        return str(label)


def register_tracked(model) -> None:
    """Remember a table logged by track_model(), for vocabulary_errors()."""
    _tracked[model._meta.label] = model


def _many_to_many_tables() -> dict:
    """The tables on the two sides of the many-to-many fields logged by m2m_receiver(), label -> model: the change
    is written on the side that starts it, so both need a code."""
    models = apps.get_models(include_auto_created=True)
    through_of = {id(model): model for model in models}
    logged = set()
    for entry in m2m_changed.receivers:
        receiver = entry[1]() if isinstance(entry[1], weakref.ReferenceType) else entry[1]
        if hasattr(receiver, "fmc_log_m2m"):
            logged.add(through_of.get(entry[0][1]))
    fields = [field for model in models for field in model._meta.local_many_to_many]
    sides = [side for f in fields if f.remote_field.through in logged for side in (f.model, f.related_model)]
    return {side._meta.label: side for side in sides}


class LogCode(NamedTuple):
    """
    One code of the log. The parts are kept apart because the model stores them in their own fields.
    `message` is the optional sentence of the rows with this code, a translatable text with the
    values of `log_event(params=...)` as `%(name)s` placeholders; `%(record)s` is the record of
    `log_event(instance=...)`:
        LogCode("ACC", "AU", 4, "W", message=_("Login failed for user %(record)s from %(ip)s"))
    Compare codes by `.code`, not with `==`, and do not use a LogCode as a dict key or in a set:
    the message is part of the tuple, so two constants of the same code with different messages differ.
    """

    domain: str
    object_code: str
    number: int
    severity: str
    message: str = ""

    @property
    def subsystem(self) -> str:
        """Old name of `object_code`, for one version."""
        warnings.warn("LogCode.subsystem is deprecated, use LogCode.object_code", DeprecationWarning, stacklevel=2)
        return self.object_code

    @property
    def code(self) -> str:
        return f"{self.domain}{self.object_code}{self.number:02d}{self.severity}"

    def __str__(self) -> str:
        return self.code

    @classmethod
    def parse(cls, code: str, message: str = "") -> "LogCode":
        match = _CODE.fullmatch(code or "")
        if not match:
            raise ValueError(f"Not a log code: {code!r}")
        return cls(match["domain"], match["object_code"], int(match["number"]), match["severity"], message)

    def errors(self) -> list[str]:
        """What is wrong with this code against the vocabulary; empty when it is valid."""
        problems = []
        if self.domain not in domains():
            problems.append(f"{self.code}: domain {self.domain!r} is not in FMC_LOG_DOMAINS")
        if self.object_code == FORBIDDEN_OBJECT:
            problems.append(
                f"{self.code}: object 'DB' is forbidden (the writes of the format before): use the code of the "
                "table (FMC_LOG_OBJECTS) or of a common area"
            )
        elif self.object_code not in object_codes():
            problems.append(
                f"{self.code}: unknown object {self.object_code!r}, neither a common area nor a table of "
                "FMC_LOG_OBJECTS"
            )
        if self.severity not in SEVERITIES:
            problems.append(f"{self.code}: unknown severity {self.severity!r}")
        if self.number in RESERVED:
            severity, _operation = RESERVED[self.number]
            if self.severity != severity:
                problems.append(f"{self.code}: number {self.number:02d} is reserved and has severity {severity}")
            if self.number in RECORD_NUMBERS and self.object_code not in objects().values():
                problems.append(
                    f"{self.code}: the numbers 01-03 are a record created, updated or deleted, so the object must "
                    f"be the code of a table, not {self.object_code!r}"
                )
        elif self.number not in OWN_NUMBERS:
            problems.append(f"{self.code}: number {self.number} is neither reserved nor in 04-89")
        return problems

    def validate(self) -> "LogCode":
        problems = self.errors()
        if problems:
            raise ValueError("; ".join(problems))
        return self


def reserved(domain: str, object_code: str, number: int | None = None, message: str = "") -> LogCode:
    """
    The reserved code of a domain and an object, e.g. reserved("REG", "CL", RECORD_CREATED) is REGCL01I.
    `message` is the sentence of the rows (for the rejections 90-99 see REJECTION_MESSAGES in `messages`).
    """
    # La chiamata di prima era reserved(domain, number, message): va detta, non interpretata.
    if isinstance(object_code, int):
        raise TypeError(
            "reserved(domain, object_code, number, message) takes the object code before the number: "
            "the code of the table (object_for(model)) or of a common area such as AU"
        )
    if number is None:
        raise TypeError("reserved(domain, object_code, number, message) needs the number")
    severity, _operation = RESERVED[number]
    return LogCode(domain, object_code, number, severity, message)


def setting_code(name: str, message: str = "") -> LogCode | None:
    """The code the setting `name` gives to a package command, None when unset; ValueError when it is wrong."""
    value = fmc_setting(name)
    if not value:
        return None
    try:
        code = LogCode.parse(value, message)
    except (TypeError, ValueError):
        raise ValueError(f"{name}: not a log code: {value!r}") from None
    problems = code.errors()
    if code.number not in OWN_NUMBERS:
        problems.append(f"{code}: the row of a command takes an own number (04-89)")
    if problems:
        raise ValueError(f"{name}: " + "; ".join(problems))
    return code


def settings_codes() -> list[str]:
    """What is wrong with the codes of SETTINGS_CODES; empty when those that are set are valid."""
    problems = []
    for name in SETTINGS_CODES:
        try:
            setting_code(name)
        except ValueError as error:
            problems.append(str(error))
    return problems


def vocabulary_errors() -> list[str]:
    """What is wrong with the vocabulary of the objects (L11, L33); empty when it is valid."""
    problems = []
    areas = fmc_setting("FMC_LOG_SUBSYSTEMS")
    if not isinstance(areas, dict):
        problems.append("FMC_LOG_SUBSYSTEMS must be a dict {two letters: description}")
        areas = {}
    for code in areas:
        if code == FORBIDDEN_OBJECT:
            problems.append("FMC_LOG_SUBSYSTEMS: 'DB' is forbidden")
        elif not _is_object_code(code):
            problems.append(f"FMC_LOG_SUBSYSTEMS: {code!r} is not two capital letters A-Z")

    project = fmc_setting("FMC_LOG_OBJECTS")
    if not isinstance(project, dict):
        problems.append('FMC_LOG_OBJECTS must be a dict {"app_label.Model": "CL"}')
        project = {}
    for label, code in project.items():
        if not isinstance(label, str):
            problems.append(f'FMC_LOG_OBJECTS: the key {label!r} must be the text "app_label.Model"')
        elif label in PACKAGE_OBJECTS and code != PACKAGE_OBJECTS[label]:
            problems.append(
                f"FMC_LOG_OBJECTS: {label} is a table of the package with the code {PACKAGE_OBJECTS[label]!r}, "
                f"not {code!r}"
            )

    owners = {}
    for label, code in sorted(objects().items()):
        if code == FORBIDDEN_OBJECT:
            problems.append(f"{label}: the object code 'DB' is forbidden")
        elif not _is_object_code(code):
            problems.append(f"{label}: the object code {code!r} is not two capital letters A-Z")
        elif code in SUBSYSTEMS or code in areas:
            problems.append(f"{label}: {code!r} is already the code of a common area")
        else:
            owners.setdefault(code, []).append(label)
    for code, labels in owners.items():
        if len(labels) > 1:
            problems.append(f"the object code {code!r} is used by more than one table: {', '.join(labels)}")

    for label, model in sorted({**_many_to_many_tables(), **_tracked}.items()):
        if object_for(model) is None:
            problems.append(f"{label}: logged table without an object code, add it to FMC_LOG_OBJECTS")
    return problems


def registry_errors(module: ModuleType) -> list[str]:
    """
    Integrity of a module of codes (L11, L20): every LogCode constant must be valid, must not use a
    reserved number (those come from reserved()) and no two constants may share the same code. The errors
    of the vocabulary and of the codes in the settings follow. A project calls it from a test, so a wrong
    code stops the CI.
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
    return [*problems, *vocabulary_errors(), *settings_codes()]
