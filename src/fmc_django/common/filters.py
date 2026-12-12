"""Declarative filters of a list from the query string: `filter_map` (D16, D41).

    class ContractViewSet(FilterMapMixin, viewsets.ModelViewSet):
        filter_map = {
            "company": "company_id",                       # ?company=7
            "year": "year",                                # ?year=2026
            "active": "is_active",                         # ?active=1
            "started_from": "started_at__date__gte",       # ?started_from=2026-01-31
            "search": ("title__icontains", "company__name__icontains"),   # OR between the lookups
            "code": "code__ilike",                         # ?code=ACC*01I (see lookups.py)
        }

Each key is a query parameter, each value an ORM lookup or a tuple/list of lookups (OR).

What the filter does with a parameter
- missing or empty: ignored. Repeated: the last one counts (`QueryDict.get`).
- the text is converted BEFORE it reaches the query, by the type of the field (or of the transform)
  and by the lookup. A value that does not convert answers 400 on the parameter, never ignored:
    booleans and `isnull`    only `1` and `0`;
    integers, pk, FK         ASCII digits (`5.0` is a 400), inside the column range, the same on SQLite and PostgreSQL
                             (the range table of Django, not the one of the connection); an id
                             that does not exist is simply an empty list;
    `year`, `iso_year`       an integer from YEAR_MIN to YEAR_MAX: Django builds `date(year, 1, 1)`
                             while compiling and a year outside 1..9999, or too near to the ends once
                             moved to the time zone, would fail only when the query runs;
    dates                    ISO `YYYY-MM-DD` only, whatever DATE_INPUT_FORMATS says;
    datetimes                ISO 8601; without an offset the current time zone is used; a value that
                             does not fit in UTC is a 400; of a time that the change of daylight
                             saving repeats, the first one counts;
    times                    ISO 8601 (an offset is dropped by Django's parser);
    decimals                 with `max_digits` and `decimal_places` of the field; NaN and infinities
                             are a 400, like the non finite floats;
    UUID, IP addresses       as the DRF fields of the same name;
    durations                `HH:MM` (see durations.py);
    fields with `choices`    with the lookup `exact` the value must be one of the choices (groups
                             included). An integer text is converted first: `01` is the choice 1;
    text lookups (`iexact`, `contains`, `icontains`, `startswith`, `istartswith`, `endswith`,
    `iendswith`, `ilike`) and text fields: the text as it is, spaces included, on any type of field;
    any other type or lookup: the text; a ValueError, TypeError, OverflowError or Django
    ValidationError raised while the filter is built is a 400. A FieldError is not: it is a wrong
    declaration and goes up.
- a text with a NUL byte is a 400 in any filter, also in a search with OR (PostgreSQL would refuse
  it only when the query runs).

Several lookups in a tuple (OR): the ones whose field accepts the value are used, the others
leave the OR. Searching `rossi` in a text name and in an integer number filters the name only, instead
of failing the whole search. It is a 400 only when no field accepts the value or the text has a NUL.

Declaration errors: every declared lookup is resolved at EVERY request, also when its parameter is
missing, so a wrong name is seen at once. It raises ImproperlyConfigured (parameter, lookup and
model), never a 400. `regex`, `iregex`, `in` and `range` are refused: the rule of a regex is the
database's and not verifiable before, a regex given by the user is a ReDoS, and a single text has
no meaning for a list or a range. `contains` on a JSON or array field is refused too: there it is
not a search in a text.

The filters work in the detail too (`get_object()` calls `filter_queryset()`), and no `distinct()` is
added: a lookup across a to-many relation can repeat rows, as in plain Django.

`FilterMapMixin` adds nothing but the filters: a base of the project puts after it the total order
of the list (D19) with `total_order(super().filter_queryset(queryset))`.
"""

import math
import re
from dataclasses import dataclass

from django.core.exceptions import FieldDoesNotExist, FieldError, ImproperlyConfigured
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import ProhibitNullCharactersValidator
from django.db import models
from django.db.backends.base.operations import BaseDatabaseOperations
from django.db.models import Q
from django.db.models.constants import LOOKUP_SEP
from django.db.models.expressions import Col
from django.db.models.functions import ExtractIsoYear, ExtractYear
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers
from rest_framework.exceptions import ErrorDetail, ValidationError

from fmc_django.common.lookups import install_ilike
from fmc_django.common.serializers import HoursMinutesField

install_ilike()  # chi usa solo i filtri ha comunque `ilike`

# Anni accettati da `year` e `iso_year`: dentro 1..9999 con un margine per il cambio di fuso.
YEAR_MIN = 1000
YEAR_MAX = 9000

TEXT_LOOKUPS = frozenset(
    {"iexact", "contains", "icontains", "startswith", "istartswith", "endswith", "iendswith", "ilike"}
)
REFUSED_LOOKUPS = {
    "regex": "the rule of a regular expression belongs to the database and cannot be checked beforehand",
    "iregex": "the rule of a regular expression belongs to the database and cannot be checked beforehand",
    "in": "a single text has no meaning for a list of values",
    "range": "a single text has no meaning for a range of values",
}
_BIGINT_RANGE = BaseDatabaseOperations.integer_field_ranges["BigIntegerField"]
# IntegerField di DRF accetterebbe anche `5.0`, `1_0` e le cifre non ASCII. Gli spazi attorno sì, come int().
_INTEGER = re.compile(r" *-?[0-9]+ *")
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# Errori che il filtro può sollevare mentre si costruisce con un valore che il database non digerisce.
_BUILD_ERRORS = (ValueError, TypeError, OverflowError, DjangoValidationError)

_MESSAGES = {
    "bool": _("Enter 1 or 0."),
    "choice": _('"{input}" is not a valid choice.'),
    "value": _("Enter a valid value."),
}


class _Rejected(Exception):
    """The text does not convert for a field; `detail` is the list of errors of the parameter."""

    def __init__(self, detail):
        super().__init__(detail)
        self.detail = detail


def _rejected(key, **values):
    return _Rejected([ErrorDetail(str(_MESSAGES[key]).format(**values), code=key)])


@dataclass(frozen=True)
class _Target:
    """What a declared lookup points at, found once per request."""

    lookup: str
    lookup_name: str
    field: models.Field  # il campo che dà il tipo del valore: dopo relazione e transform
    year: bool = False
    choices: tuple = ()


# --- Risoluzione di un lookup dichiarato -------------------------------------------------------


def _has_field(model, name):
    if name == "pk":
        return True
    try:
        model._meta.get_field(name)
    except FieldDoesNotExist:
        return False
    return True


def _is_relation(field):
    return bool(getattr(field, "is_relation", False)) and getattr(field, "related_model", None) is not None


def _walk_fields(model, parts):
    """The last field named by the first parts of the lookup (relations followed) and how many parts it used."""
    field, used = None, 0
    while used < len(parts):
        name = parts[used]
        try:
            candidate = model._meta.pk if name == "pk" else model._meta.get_field(name)
        except FieldDoesNotExist:
            break
        field, used = candidate, used + 1
        if _is_relation(field) and used < len(parts) and _has_field(field.related_model, parts[used]):
            model = field.related_model
            continue
        break
    return field, used


def _base_field(field):
    """The field that gives the type of a value compared with a relation (FK to FK included)."""
    while _is_relation(field):
        field = field.target_field
    return field


def _resolve(queryset, param, lookup):
    model = queryset.model

    def wrong(problem):
        return ImproperlyConfigured(f"filter_map[{param!r}] = {lookup!r} on {model._meta.label}: {problem}")

    if not isinstance(lookup, str) or not lookup:
        raise wrong("a lookup must be a non-empty string")
    parts = lookup.split(LOOKUP_SEP)
    if "" in parts:
        raise wrong("it has an empty part (a triple underscore?)")

    annotations = queryset.query.annotations
    if parts[0] in annotations:
        # Le annotazioni per prime: il nome è quello che il queryset espone.
        lhs, used = annotations[parts[0]], 1
        try:
            field = lhs.output_field
        except (FieldError, AttributeError) as exc:
            raise wrong(f"the type of the annotation is not known ({exc})") from None
    else:
        field, used = _walk_fields(model, parts)
        if field is None:
            raise wrong(f"{parts[0]!r} is not a field of the model")
        if getattr(field, "is_relation", False) and not _is_relation(field):
            raise wrong(f"{field.name!r} is a generic relation, it cannot be filtered")  # GenericForeignKey
        lhs = field if _is_relation(field) else Col(model._meta.db_table, field)

    def transform(current, name):
        factory = current.get_transform(name) if hasattr(current, "get_transform") else None
        if factory is None or not hasattr(current, "resolve_expression"):
            raise wrong(f"{name!r} is not a field, a transform or a lookup there")
        try:
            return factory(current)
        except (FieldError, TypeError, ValueError) as exc:
            raise wrong(f"the transform {name!r} cannot be used ({exc})") from None

    rest = parts[used:]
    transformed = False
    if not rest:
        lookup_name = "exact"
    else:
        *names, last = rest
        for name in names:
            lhs, transformed = transform(lhs, name), True
        if lhs.get_lookup(last) is not None:
            lookup_name = last
        else:
            lhs, transformed, lookup_name = transform(lhs, last), True, "exact"
    if lookup_name in REFUSED_LOOKUPS:
        raise wrong(f"the lookup {lookup_name!r} is refused: {REFUSED_LOOKUPS[lookup_name]}")
    if lhs.get_lookup(lookup_name) is None:
        raise wrong(f"the lookup {lookup_name!r} is not supported there")

    try:
        value_field = lhs.output_field if transformed else field
        value_field = _base_field(value_field)
    except (FieldError, AttributeError) as exc:
        raise wrong(f"the type of the value is not known ({exc})") from None
    if lookup_name == "contains" and value_field.get_internal_type() in ("JSONField", "ArrayField"):
        raise wrong("'contains' is not a search in a text on this type of field")
    choices = ()
    if lookup_name == "exact" and not transformed and getattr(value_field, "choices", None):
        choices = tuple(key for key, _label in value_field.flatchoices)
    return _Target(
        lookup=lookup,
        lookup_name=lookup_name,
        field=value_field,
        year=isinstance(lhs, ExtractYear | ExtractIsoYear),
        choices=choices,
    )


# --- Conversione del testo ---------------------------------------------------------------------


class _FiniteFloatField(serializers.FloatField):
    """DRF refuses NaN and infinities by itself only from 3.18."""

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        if not math.isfinite(value):
            self.fail("invalid")
        return value


def _run(field, text, *, shape=None):
    """Run a DRF field on the text; its errors become a _Rejected with the translated messages and codes."""
    try:
        if shape is not None and not shape.fullmatch(text):
            field.fail("invalid", format="YYYY-MM-DD")
        try:
            return field.run_validation(text)
        except OverflowError:
            # Data e ora senza fuso agli estremi del calendario: DRF la porta in UTC fuori dal suo try.
            field.fail("overflow")
    except serializers.ValidationError as exc:
        raise _Rejected(exc.detail) from None


def _boolean(text):
    if text not in ("1", "0"):
        raise _rejected("bool")
    return text == "1"


def _integer(target, text):
    low, high = (YEAR_MIN, YEAR_MAX) if target.year else _integer_range(target.field)
    return _run(serializers.IntegerField(min_value=low, max_value=high), text, shape=_INTEGER)


def _integer_range(field):
    # La tabella base di Django e non quella della connessione: SQLite sarebbe più largo di PostgreSQL.
    return BaseDatabaseOperations.integer_field_ranges.get(field.get_internal_type(), _BIGINT_RANGE)


def _typed(target, text):
    field = target.field
    if isinstance(field, models.BooleanField):
        return _boolean(text)
    if isinstance(field, models.IntegerField):
        return _integer(target, text)
    if isinstance(field, models.DecimalField):
        decimal_field = serializers.DecimalField(
            max_digits=field.max_digits, decimal_places=field.decimal_places, coerce_to_string=False
        )
        return _run(decimal_field, text)
    if isinstance(field, models.FloatField):
        return _run(_FiniteFloatField(), text)
    if isinstance(field, models.DateTimeField):  # prima di DateField, di cui è sottoclasse
        return _run(serializers.DateTimeField(input_formats=["iso-8601"]), text)
    if isinstance(field, models.DateField):
        return _run(serializers.DateField(input_formats=["iso-8601"]), text, shape=_ISO_DATE)
    if isinstance(field, models.TimeField):
        return _run(serializers.TimeField(input_formats=["iso-8601"]), text)
    if isinstance(field, models.DurationField):
        return _run(HoursMinutesField(), text)
    if isinstance(field, models.UUIDField):
        return _run(serializers.UUIDField(), text)
    if isinstance(field, models.GenericIPAddressField):
        return _run(serializers.IPAddressField(protocol=field.protocol), text)
    return text


def _convert(target, text):
    """The value for the lookup, or _Rejected."""
    if target.lookup_name == "isnull":
        return _boolean(text)
    if target.lookup_name in TEXT_LOOKUPS or isinstance(target.field, models.CharField | models.TextField):
        value = text
    else:
        value = _typed(target, text)
    if target.choices and not any(value == key for key in target.choices):
        raise _rejected("choice", input=text)
    return value


def _bad_value(param):
    return ValidationError({param: [ErrorDetail(str(_MESSAGES["value"]), code="value")]})


def _apply(queryset, param, text, targets):
    if "\x00" in text:
        message = ProhibitNullCharactersValidator.message
        raise ValidationError({param: [ErrorDetail(str(message), code=ProhibitNullCharactersValidator.code)]})
    accepted, first_error = [], None
    for target in targets:
        try:
            accepted.append((target.lookup, _convert(target, text)))
        except _Rejected as exc:
            first_error = first_error or exc
    if not accepted:
        raise ValidationError({param: first_error.detail})

    def build(pairs):
        condition = Q()
        for lookup, value in pairs:
            condition |= Q(**{lookup: value})
        return queryset.filter(condition)

    try:
        return build(accepted)
    except _BUILD_ERRORS:
        # Il valore passa i nostri controlli ma non il filtro: fuori solo i lookup che non lo reggono.
        usable = []
        for pair in accepted if len(accepted) > 1 else ():
            try:
                build([pair])
            except _BUILD_ERRORS:
                continue
            usable.append(pair)
        if not usable:
            raise _bad_value(param) from None
        return build(usable)


def apply_filter_map(queryset, params, filter_map):
    """
    Filter `queryset` with the query parameters `params` (a QueryDict or a dict) as `filter_map` says:
    parameter -> lookup, or tuple/list of lookups in OR. See the module docstring for the rules.
    """
    for param, declared in filter_map.items():
        if isinstance(declared, list | tuple):
            lookups = tuple(declared)
        else:
            lookups = (declared,)
        if not lookups:
            raise ImproperlyConfigured(f"filter_map[{param!r}] has no lookup")
        # Tutti i lookup si risolvono a ogni richiesta, anche senza parametro: un errore si vede subito.
        targets = [_resolve(queryset, param, lookup) for lookup in lookups]
        text = params.get(param)
        if text is None or text == "":
            continue
        queryset = _apply(queryset, param, str(text), targets)
    return queryset


class FilterMapMixin:
    """
    View mixin: applies `filter_map` (parameter -> ORM lookup, or tuple of lookups in OR) to the list
    and to the detail. Put it before the DRF view class; the rules are in the module docstring.
    """

    filter_map: dict = {}

    def filter_queryset(self, queryset):
        queryset = super().filter_queryset(queryset)
        return apply_filter_map(queryset, self.request.query_params, self.filter_map)
