"""
Reasons of a refused request (L32): what its row of the log says about why, never what was sent (L10).

The exception handler and the forced password middleware save them in `detail["reasons"]`, a list of
`{field?, label?, code?, message?, count?}`:
- validation (90), `validation_reasons()`: one item per error; `field` is the dotted path ("contacts.0.phone"),
  `label` the labels of the path ("Contacts › #1 › Phone"). `non_field_errors`, `__all__` and `detail` add no field;
- database constraint (91), `constraint_reasons()`: the fields of the constraint with its kind as code (unique,
  check, not_null, foreign_key, exclusion, else constraint); its name, when known, goes in `detail["data"]`;
- blocked deletion (92), `blocked_reasons()`: one item per linked table with the count, never the names;
- 93, 94, 95, `refusal_reasons()`: the code of the exception.
At most `FIELDS_MAX_ITEMS` items, then `{"code": "more", "count": N}`; a path keeps `FIELDS_MAX_DEPTH` names.
`record_id()` is the key of the record of a detail view.

The most closed version:
- the received text is never stored. A code proves nothing (a project may raise its own text with code
  "invalid"), so a message is stored only when the whole text matches a template of DRF or Django for that code,
  and it is written again from the template: numeric limits with their number, every other placeholder as "…".
  A message written by a project or by this package leaves only its code.
- a personal or secret field (gdpr_sensitive_fields of the model, by source, and of the model that raised an
  error of Django; secret names and types; anything under such a parent) never has a message.
- names come from the serializer or its model; what the client may choose (keys of a DictField, a number that is
  not the index of a list) is "?". Without a serializer the keys were written by the view: identifiers stay.
  Labels come from the classes, never from an instance, where a project may write the name of a record.
- an id is stored only for the primary key of the queryset of a detail view, integer or UUID, written again.
- of a database error only the names of the constraint and of the columns that the model has, never its values.
"""

import re
import uuid
from collections import Counter
from functools import lru_cache
from typing import NamedTuple

from django.apps import apps
from django.core.exceptions import FieldDoesNotExist
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.db import connections, models, router
from django.db.backends.utils import split_identifier
from django.db.models import F, ProtectedError
from django.http import Http404
from django.utils import translation
from django.utils.text import capfirst

# Aliased on purpose: makemessages must not copy a msgid of Django into the package catalog (see _templates).
from django.utils.translation import gettext_lazy as django_text
from rest_framework import mixins
from rest_framework.exceptions import APIException, NotFound, PermissionDenied
from rest_framework.fields import get_error_detail
from rest_framework.settings import api_settings
from rest_framework.viewsets import ViewSetMixin

from fmc_django.system.log.redaction import is_secret_field, is_secret_name

FIELDS_MAX_DEPTH, FIELDS_MAX_ITEMS, FIELD_NAME_MAX_LENGTH = 4, 20, 50
LABEL_MAX_LENGTH, PATH_LABEL_MAX_LENGTH, MESSAGE_MAX_LENGTH = 80, 200, 300
# A longer text is not compared: no standard message gets this long.
MESSAGE_MATCH_MAX_LENGTH = 2000
# Errors nested deeper than this are not explored and count as one.
_WALK_MAX_SEGMENTS = 4 * FIELDS_MAX_DEPTH
# Without a serializer a number key from this value on is not the index of a row.
_FREE_INDEX_LIMIT = 10_000

IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def _cut(text, length) -> str:
    return text if len(text) <= length else text[: length - 1] + "…"


def view_model(view):
    """The model of the `queryset` of the view, or None (no view, no queryset, a queryset that cannot be read)."""
    try:
        return getattr(getattr(view, "queryset", None), "model", None)
    except Exception:
        return None


def _bounded(items):
    if len(items) <= FIELDS_MAX_ITEMS:
        return items
    return [*items[:FIELDS_MAX_ITEMS], {"code": "more", "count": len(items) - FIELDS_MAX_ITEMS}]


def _code(code) -> str:
    """A code as it is when it looks like an identifier (cut), else "invalid"."""
    if isinstance(code, str) and IDENTIFIER.match(code):
        return _cut(str(code), FIELD_NAME_MAX_LENGTH)
    return "invalid"


# --- Standard messages -----------------------------------------------------------------------------------------------

# `%(name)s` of Django, `{name}` of DRF and the literal `%%`.
_PLACEHOLDER = re.compile(r"%\((\w+)\)[-#0 +]*\d*(?:\.\d+)?[a-zA-Z]|\{(\w*)(?:![rsa])?(?::[^{}]*)?\}|%%")
_NUMBER = re.compile(r"-?[0-9]{1,18}(?:\.[0-9]{1,18})?")
# The only placeholders that stay, and only with a number: the limits written in the code.
_LIMITS = frozenset(
    {
        "max_length",
        "min_length",
        "limit_value",
        "max_value",
        "min_value",
        "max_digits",
        "max_decimal_places",
        "decimal_places",
        "max_whole_digits",
        "max",
        "min_days",
        "max_days",
    }
)
# Keys of default_error_messages that Django and DRF raise with the code "invalid".
_RAISED_AS_INVALID = ("invalid_nullable", "invalid_unicode")


class _Template(NamedTuple):
    literals: tuple
    names: tuple


def _parse(raw):
    """The literal parts and the placeholder names of a template; None when it could match almost anything."""
    literals, names, pending, last = [], [], "", 0
    for match in _PLACEHOLDER.finditer(raw):
        pending += raw[last : match.start()]
        last = match.end()
        if match.group() == "%%":
            pending += "%"
            continue
        literals.append(pending)
        names.append(match[1] or match[2] or "")
        pending = ""
    literals.append(pending + raw[last:])
    if sum(character.isalpha() for character in "".join(literals)) < 4 or "" in literals[1:-1]:
        return None
    return _Template(tuple(literals), tuple(names))


def _match(template, text):
    """The values of the placeholders when the whole text is the template, else None. No regex: one forward scan."""
    first, last = template.literals[0], template.literals[-1]
    if not template.names:
        return [] if text == first else None
    if len(text) < len(first) + len(last) or not text.startswith(first) or not text.endswith(last):
        return None
    position, end = len(first), len(text) - len(last)
    values = []
    for literal in template.literals[1:-1]:
        found = text.find(literal, position, end)
        if found < 0:
            return None
        values.append(text[position:found])
        position = found + len(literal)
    values.append(text[position:end])
    return values


def _rebuild(template, values) -> str:
    parts = [template.literals[0]]
    free_before = False
    for name, value, literal in zip(template.names, values, template.literals[1:], strict=True):
        # After a free placeholder a "number" may come from the sent text: not kept.
        if not free_before and name in _LIMITS and _NUMBER.fullmatch(value):
            parts.append(value)
        else:
            parts.append("…")
            free_before = True
        parts.append(literal)
    return "".join(parts)


def _classes_of(module):
    return [value for value in vars(module).values() if isinstance(value, type) and value.__module__ == module.__name__]


def _templates():
    """(code, lazy message) of every standard error. Only modules of Django and DRF: never a project's text."""
    from django.core import validators as django_validators
    from django.db.models import fields as model_fields
    from django.db.models.fields import files, json, related
    from rest_framework import exceptions, fields, relations, serializers, validators

    for module in (fields, relations, serializers, model_fields, files, json, related):
        for cls in _classes_of(module):
            for code, message in vars(cls).get("default_error_messages", {}).items():
                yield code, message
                if code in _RAISED_AS_INVALID:
                    yield "invalid", message
    # Written inside a method of Model: there is no attribute to read it from.
    yield "unique_together", django_text("%(model_name)s with this %(field_labels)s already exists.")
    for cls in _classes_of(validators):
        if getattr(cls, "message", None):
            yield getattr(cls, "code", "unique"), cls.message
        if getattr(cls, "missing_message", None):
            yield "required", cls.missing_message
    for cls in _classes_of(exceptions):
        if issubclass(cls, APIException):
            yield cls.default_code, cls.default_detail
    for value in list(vars(django_validators).values()):
        if isinstance(value, type):
            if value.__module__ != django_validators.__name__:
                continue
            if "message" in vars(value):
                yield value.code, value.message
            yield from vars(value).get("messages", {}).items()
        elif type(value).__module__ == django_validators.__name__ and getattr(value, "message", None):
            yield value.code, value.message
    # The message with `offset` is only assigned in the constructor.
    stepped = django_validators.StepValueValidator(1, offset=0)
    yield stepped.code, stepped.message


def _renderings(message):
    """The raw strings of a lazy message in the active language: singular and plural for the plural ones."""
    text = str(message)
    if text:
        return {text}
    # A lazy plural keyed on a placeholder: str() is empty, `% number` gives the raw template of that form.
    return {str(message % number) for number in (0, 1, 2, 5, 1_000_000)}


@lru_cache(maxsize=16)
def _catalog(language):
    """{code: templates} in `language` and untranslated (English)."""
    messages = list(_templates())
    catalog = {}
    for active in (language, None):
        with translation.override(active):
            for code, message in messages:
                for raw in _renderings(message):
                    template = _parse(raw)
                    if template is not None:
                        catalog.setdefault(code, set()).add(template)
    return catalog


def standard_message(text, code):
    """The standard message of DRF or Django that `text` is, without what was filled in it; None for any other."""
    text = str(text)
    if not text or len(text) > MESSAGE_MATCH_MAX_LENGTH:
        return None
    found = []
    for template in _catalog(translation.get_language()).get(code, ()):
        values = _match(template, text)
        if values is not None:
            found.append((len("".join(template.literals)), _rebuild(template, values)))
    # The template with more fixed text is the most precise one.
    return _cut(max(found)[1], MESSAGE_MAX_LENGTH) if found else None


# --- Validation (90) -------------------------------------------------------------------------------------------------

# The schema is unknown: no name of the levels below can be trusted.
_UNKNOWN = object()


def _humanized(name) -> str:
    return capfirst(name.replace("_", " "))


def _label_of(model_field):
    label = getattr(model_field, "verbose_name", None)
    return capfirst(str(label)) if label else None


def _model_of(serializer, default):
    """The model of a serializer (of its child, for a list or a dict of serializers), else `default`."""
    while getattr(serializer, "child", None) is not None:
        serializer = serializer.child
    return getattr(getattr(serializer, "Meta", None), "model", None) or default


def _follow(model, attrs):
    """Walk the source of a field: (personal or secret, model field of the last step, related model)."""
    personal, model_field = False, None
    for attr in attrs:
        model_field = None
        personal = personal or is_secret_name(attr)
        if model is None:
            continue
        sensitive = set(getattr(model, "gdpr_sensitive_fields", ()))
        personal = personal or attr in sensitive
        try:
            model_field = model._meta.get_field(attr)
        except FieldDoesNotExist:
            # A property or a method may hand out a personal datum under another name (L10, derived data).
            personal = personal or bool(sensitive)
            model = None
            continue
        personal = personal or model_field.name in sensitive
        if getattr(model_field, "concrete", False):
            personal = personal or is_secret_field(model_field)
        model = model_field.related_model if model_field.is_relation else None
    return personal, model_field, model


class _Scope(NamedTuple):
    """What validates a level of the errors: a serializer field, None (the view chose the keys) or _UNKNOWN."""

    field: object
    model: object
    personal: bool

    def read_by(self, serializer):
        return _Scope(serializer, _model_of(serializer, self.model), self.personal)

    def declares(self, key) -> bool:
        from rest_framework.serializers import Serializer

        if not isinstance(self.field, Serializer):
            return False
        try:
            return key in self.field.fields
        except Exception:
            return False

    def row(self, index):
        """(segment, label, scope) of a row of a list."""
        from rest_framework.serializers import ListField, ListSerializer

        inner, model = _UNKNOWN, self.model
        if isinstance(self.field, ListSerializer | ListField):
            inner, model = self.field.child, _model_of(self.field.child, self.model)
        elif self.field is None:
            inner = None
        return str(index), f"#{index + 1}", _Scope(inner, model, self.personal)

    def member(self, key):
        """(segment, label, scope) of a key of a dict of errors: "?" for a name the client may choose."""
        from rest_framework.serializers import DictField, ListField, ListSerializer, Serializer

        field = self.field
        if isinstance(field, DictField):
            return "?", "?", _Scope(field.child, _model_of(field.child, self.model), self.personal)
        if isinstance(key, int):
            # An index only under a list, or small without a serializer: elsewhere a number key may be a phone.
            if isinstance(field, ListField | ListSerializer) or (field is None and 0 <= key < _FREE_INDEX_LIMIT):
                return self.row(key)
            return "?", "?", _Scope(_UNKNOWN, self.model, self.personal)
        name = str(key)
        if IDENTIFIER.match(name):
            if field is None:
                personal, model_field, related = _follow(self.model, [name])
                label = _label_of(model_field) or _humanized(name)
                return self._named(name, label, _Scope(None, related, self.personal or personal))
            if isinstance(field, Serializer):
                try:
                    member = self._declared(name)
                except Exception:
                    member = None
                if member is not None:
                    return member
        return "?", "?", _Scope(_UNKNOWN, self.model, self.personal)

    def _declared(self, name):
        """A field of the serializer or, for an error of Django, of its model; None for any other name."""
        from rest_framework.serializers import BaseSerializer

        serializer = self.field
        field = serializer.fields.get(name)
        if field is None:
            personal, model_field, related = _follow(self.model, [name])
            if model_field is None:
                return None
            label = _label_of(model_field) or _humanized(name)
            return self._named(name, label, _Scope(_UNKNOWN, related, self.personal or personal))
        attrs = field.source_attrs
        personal, model_field, related = _follow(self.model, attrs)
        sensitive = set(getattr(self.model, "gdpr_sensitive_fields", ()))
        personal = personal or is_secret_name(name) or name in sensitive
        personal = personal or getattr(field, "style", {}).get("input_type") == "password"
        # `source="*"`: the field writes the whole object, personal columns included.
        if not attrs and not isinstance(field, BaseSerializer):
            personal = personal or bool(sensitive)
        declared = getattr(type(serializer), "_declared_fields", {}).get(name)
        extra = getattr(getattr(serializer, "Meta", None), "extra_kwargs", None) or {}
        label = getattr(declared, "label", None) or extra.get(name, {}).get("label")
        label = str(label or _label_of(model_field) or _humanized(name))
        model = _model_of(field, related if attrs else self.model)
        return self._named(name, label, _Scope(field, model, self.personal or personal))

    @staticmethod
    def _named(name, label, scope):
        return _cut(name, FIELD_NAME_MAX_LENGTH), _cut(" ".join(label.split()), LABEL_MAX_LENGTH), scope


def _within_depth(path, labels):
    """The path with at most FIELDS_MAX_DEPTH names (the indexes of the lists do not count), then "…"."""
    names = 0
    for position, segment in enumerate(path):
        names += not segment.isdigit()
        if names > FIELDS_MAX_DEPTH or position >= 2 * FIELDS_MAX_DEPTH:
            return (*path[:position], "…"), (*labels[:position], "…")
    return path, labels


class _Walk:
    """Visits the errors and builds one item per error, up to FIELDS_MAX_ITEMS."""

    def __init__(self, sensitive=frozenset()):
        self.sensitive = sensitive
        self.items = []
        self.total = 0

    def walk(self, detail, scope, path=(), labels=()):
        # ReturnDict and ReturnList know their serializer, also when nested in a dict written by the view.
        serializer = getattr(detail, "serializer", None)
        if serializer is not None:
            scope = scope.read_by(serializer)
        if isinstance(detail, dict | list | tuple) and len(path) >= _WALK_MAX_SEGMENTS:
            self.add("invalid", None, True, path, labels)
        elif isinstance(detail, dict):
            whole_record = (api_settings.NON_FIELD_ERRORS_KEY, "__all__", "detail")
            for key, child in detail.items():
                if key in whole_record and not scope.declares(key):
                    self.walk(child, scope, path, labels)
                    continue
                segment, label, inner = scope.member(key)
                if key in self.sensitive:
                    inner = inner._replace(personal=True)
                self.walk(child, inner, (*path, segment), (*labels, label))
        elif isinstance(detail, list | tuple):
            for index, child in enumerate(detail):
                if not isinstance(child, dict | list | tuple):
                    self.walk(child, scope, path, labels)
                elif child:
                    segment, label, inner = scope.row(index)
                    self.walk(child, inner, (*path, segment), (*labels, label))
        else:
            self.add(getattr(detail, "code", None), str(detail), scope.personal, path, labels)

    def add(self, code, text, personal, path, labels):
        self.total += 1
        if len(self.items) >= FIELDS_MAX_ITEMS:
            return
        item = {}
        if path:
            path, labels = _within_depth(path, labels)
            item = {"field": ".".join(path), "label": _cut(" › ".join(labels), PATH_LABEL_MAX_LENGTH)}
        item["code"] = _code(code)
        message = None if personal else standard_message(text, item["code"])
        if message:
            item["message"] = message
        self.items.append(item)

    def result(self):
        if self.total > len(self.items):
            return [*self.items, {"code": "more", "count": self.total - len(self.items)}]
        return self.items


def _serializer_of(exc):
    """The serializer of an error: the one of its ReturnDict, else the one whose is_valid() or save() raised it."""
    from rest_framework.serializers import BaseSerializer

    serializer = getattr(getattr(exc, "detail", None), "serializer", None)
    if serializer is not None:
        return serializer
    tb = exc.__traceback__
    while tb is not None:
        frame = tb.tb_frame
        if frame.f_code.co_name in ("is_valid", "save"):
            candidate = frame.f_locals.get("self")
            if isinstance(candidate, BaseSerializer):
                return candidate
        tb = tb.tb_next
    return None


def _sensitive_of_the_validated(exc):
    """gdpr_sensitive_fields of the models whose methods raised an error of Django: it does not carry its model."""
    names = set()
    tb = exc.__traceback__
    while tb is not None:
        instance = tb.tb_frame.f_locals.get("self")
        if isinstance(instance, models.Model):
            names.update(getattr(instance, "gdpr_sensitive_fields", ()))
        tb = tb.tb_next
    return names


def validation_reasons(exc, view=None) -> list[dict]:
    """The reasons of a ValidationError of DRF or Django raised in `view`."""
    model = view_model(view)
    try:
        serializer = _serializer_of(exc)
        if serializer is not None:
            model = _model_of(serializer, model)
    except Exception:
        serializer = _UNKNOWN
    if isinstance(exc, APIException):
        detail, walk = exc.detail, _Walk()
    else:
        detail, walk = get_error_detail(exc), _Walk(_sensitive_of_the_validated(exc))
    walk.walk(detail, _Scope(serializer, model, False))
    return walk.result()


# --- Database constraint (91) ----------------------------------------------------------------------------------------

_POSTGRES_KINDS = {
    "23505": "unique",
    "23514": "check",
    "23502": "not_null",
    "23503": "foreign_key",
    "23001": "foreign_key",
    "23P01": "exclusion",
}
# Only the list of columns of "Key (a, b)=(...)": the values come after and are not read.
_POSTGRES_KEY = re.compile(r'[^(=]*\(("?\w+"?(?:, "?\w+"?)*)\)=\(')
_SQLITE = re.compile(r"(UNIQUE|CHECK|NOT NULL|FOREIGN KEY) constraint failed(?:: (.*))?")
_SQLITE_KINDS = {"UNIQUE": "unique", "CHECK": "check", "NOT NULL": "not_null", "FOREIGN KEY": "foreign_key"}
_SQLITE_COLUMNS = re.compile(r"\w+\.\w+(?:, \w+\.\w+)*")
_SQLITE_INDEX = re.compile(r"index '(\w+)'")
_CONSTRAINT_NAME = re.compile(r"\w{1,63}")


def _model_of_table(table, preferred):
    if not table:
        return None
    candidates = [preferred] if preferred is not None else []
    candidates += apps.get_models(include_auto_created=True)
    return next((model for model in candidates if model._meta.db_table == table and not model._meta.proxy), None)


def _fields_of_columns(model, columns):
    """The fields of the columns, only when the model has all of them."""
    by_column = {field.column: field for field in model._meta.local_concrete_fields}
    if not columns or any(column not in by_column for column in columns):
        return []
    return [by_column[column] for column in columns]


def _referenced(expression):
    """The field names an expression of a constraint refers to."""
    if isinstance(expression, tuple):  # ExclusionConstraint: (expression, operator)
        expression = expression[0]
    if isinstance(expression, str):
        return [expression.split("__")[0]]
    if isinstance(expression, F):
        return [expression.name.split("__")[0]]
    sources = list(getattr(expression, "get_source_expressions", list)())
    # A comparison not yet resolved does not count an F on its right among its sources.
    if isinstance(getattr(expression, "rhs", None), F):
        sources.append(expression.rhs)
    return [name for source in sources if source is not None for name in _referenced(source)]


def _fields_of_constraint(model, name):
    """The fields of a constraint of Meta.constraints, in the order of the model."""
    for constraint in model._meta.constraints:
        if constraint.name != name:
            continue
        if isinstance(constraint, models.CheckConstraint):
            # A Q knows its fields; any other boolean expression is read like those of an index.
            condition = constraint.condition
            names = set(getattr(condition, "referenced_base_fields", None) or _referenced(condition))
        else:
            names = set(getattr(constraint, "fields", ()))
            for expression in getattr(constraint, "expressions", ()):
                names.update(_referenced(expression))
        if "pk" in names:
            names.add(model._meta.pk.name)
        return [field for field in model._meta.concrete_fields if field.name in names or field.attname in names]
    return []


def _field_of_automatic_name(model, name, kind):
    """The column of a check or foreign key that Django or PostgreSQL named after it."""
    table = model._meta.db_table
    for field in model._meta.local_concrete_fields:
        if kind == "check" and name == f"{table}_{field.column}_check":
            return [field]
        if kind == "foreign_key" and field.is_relation:
            connection = connections[router.db_for_write(model)]
            # Never entered: only to compute again the name Django gave to the constraint, with no query.
            editor = connection.SchemaEditorClass(connection, collect_sql=True)
            to_table = split_identifier(field.target_field.model._meta.db_table)[1]
            suffix = f"_fk_{to_table}_{field.target_field.column}"
            if name == editor._create_index_name(table, [field.column], suffix=suffix):
                return [field]
    return []


def _from_postgres(diag, preferred):
    kind = _POSTGRES_KINDS.get(diag.sqlstate, "constraint")
    name = diag.constraint_name
    name = name if name and _CONSTRAINT_NAME.fullmatch(name) else None
    model = _model_of_table(diag.table_name, preferred)
    if model is None:
        return kind, [], name
    fields = _fields_of_constraint(model, name) if name else []
    if not fields and kind == "not_null":
        fields = _fields_of_columns(model, [diag.column_name])
    elif not fields and kind in ("unique", "exclusion"):
        key = _POSTGRES_KEY.match(diag.message_detail or "")
        fields = _fields_of_columns(model, [column.strip('"') for column in key[1].split(", ")]) if key else []
    elif not fields and name:
        # Never from "Key (...)": for a record still referenced those columns belong to the other table.
        fields = _field_of_automatic_name(model, name, kind)
    return kind, fields, name


def _from_sqlite(text, preferred):
    match = _SQLITE.fullmatch(text)
    if not match:
        return "constraint", [], None
    kind, rest = _SQLITE_KINDS[match[1]], match[2] or ""
    if kind in ("unique", "not_null") and _SQLITE_COLUMNS.fullmatch(rest):
        pairs = [part.split(".") for part in rest.split(", ")]
        model = _model_of_table(pairs[0][0], preferred) if len({table for table, _ in pairs}) == 1 else None
        return kind, _fields_of_columns(model, [column for _, column in pairs]) if model else [], None
    named = None
    if kind == "unique":
        named = _SQLITE_INDEX.fullmatch(rest)
    elif kind == "check":
        named = re.fullmatch(r"(\w+)", rest)
    if named:
        # The name is kept only for a declared constraint: a trigger may write anything here.
        for model in apps.get_models():
            if any(constraint.name == named[1] for constraint in model._meta.constraints):
                return kind, _fields_of_constraint(model, named[1]), named[1]
    return kind, [], None


def constraint_reasons(exc, view=None) -> tuple[list[dict], dict | None]:
    """(reasons, data) of an IntegrityError: the fields and the kind, the name of the constraint in data."""
    cause = exc.__cause__
    diag = getattr(cause, "diag", None)
    if diag is not None:
        kind, fields, name = _from_postgres(diag, view_model(view))
    else:
        kind, fields, name = _from_sqlite(str(cause if cause is not None else exc), view_model(view))
    items = [
        {"field": field.name, "label": _cut(_label_of(field) or field.name, LABEL_MAX_LENGTH), "code": kind}
        for field in fields
    ]
    return _bounded(items or [{"code": kind}]), {"constraint": name} if name else None


# --- Blocked deletion (92), other refusals (93-95) and the record ----------------------------------------------------


def blocked_reasons(exc) -> list[dict]:
    """One item per linked table of a ProtectedError or RestrictedError: its name and how many records."""
    if isinstance(exc, ProtectedError):
        code, records = "protected", exc.protected_objects
    else:
        code, records = "restricted", exc.restricted_objects
    counts = Counter(record._meta.model for record in records or ())
    items = []
    for model, count in sorted(counts.items(), key=lambda pair: pair[0]._meta.label):
        name = model._meta.verbose_name if count == 1 else model._meta.verbose_name_plural
        items.append({"label": _cut(str(name), LABEL_MAX_LENGTH), "code": code, "count": count})
    return _bounded(items)


def refusal_reasons(exc) -> list[dict]:
    """The code of an exception (default_code when its detail is composed) and its message when standard."""
    # As the handler of DRF does with the exceptions of Django.
    if isinstance(exc, Http404):
        exc = NotFound(*exc.args[:1])
    elif isinstance(exc, DjangoPermissionDenied):
        exc = PermissionDenied(*exc.args[:1])
    if not isinstance(exc, APIException):
        return []
    detail = exc.detail
    single = isinstance(detail, str)
    item = {"code": _code(getattr(detail, "code", None) if single else exc.default_code)}
    message = standard_message(detail, item["code"]) if single else None
    if message:
        item["message"] = message
    return [item]


_DIGITS = re.compile(r"[0-9]{1,19}")


def _is_collection(view) -> bool:
    """True for a list or a creation: a key in its URL is the one of a parent (`parents/<int:pk>/children/`)."""
    detail = getattr(view, "detail", None)
    if detail is not None:
        return not detail
    if isinstance(view, ViewSetMixin):
        return getattr(view, "action", None) in ("list", "create")
    on_one = (mixins.RetrieveModelMixin, mixins.UpdateModelMixin, mixins.DestroyModelMixin)
    return isinstance(view, mixins.ListModelMixin | mixins.CreateModelMixin) and not isinstance(view, on_one)


def record_id(view) -> str:
    """The primary key asked to a detail view, only when it is an integer or a UUID; "" otherwise."""
    model = view_model(view)
    lookup = getattr(view, "lookup_field", None)
    if model is None or not isinstance(lookup, str) or _is_collection(view):
        return ""
    value = (getattr(view, "kwargs", None) or {}).get(getattr(view, "lookup_url_kwarg", None) or lookup)
    key = model._meta.pk
    if value is None or lookup not in ("pk", key.name, key.attname):
        return ""
    while key.is_relation:  # multi-table inheritance: the key is the one of the parent
        key = key.target_field
    if isinstance(key, models.IntegerField):
        text = str(value)
        return str(int(text)) if _DIGITS.fullmatch(text) and int(text) < 2**63 else ""
    if isinstance(key, models.UUIDField):
        try:
            return str(uuid.UUID(str(value)))
        except ValueError:
            return ""
    return ""
