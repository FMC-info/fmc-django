"""Read-only API of the audit log (L24): staff and superuser only, with the filters of the log page.

The project mounts `fmc_django.system.log.urls` under its management prefix (e.g.
`/api/manage/system/`). Pagination and authentication come from the project's REST_FRAMEWORK
(set DEFAULT_PAGINATION_CLASS, D19); a project that needs more subclasses LogViewSet.

A row has, besides the saved columns, what is composed when it is read, in the language of the request:
the readable names of its codes, `record_name` (names.py, one query per model of the page), `message`
(messages.py), the author (`author_kind`, `author_display`) and `detail` with exactly action, info,
changes, data, data_display, data_labels and reasons, without the automatic fields. A change of a foreign
key has `old_display` and `new_display`, the names of the linked records; `data_display` has the same for
the copy of a record. The saved row is never changed. `choices/` gives the options of the filters.
The old names `service`, `subsystem`, `type` and `type_display` are still in the output and in the filters
for one version, next to `domain`, `object_code`, `severity` and `severity_display` (L19).
"""

import re
from datetime import UTC, datetime, time, timedelta

from django.contrib.auth import get_user_model
from django.core.validators import ProhibitNullCharactersValidator
from django.db.models import Manager, Q
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.translation import gettext, pgettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.exceptions import ErrorDetail, ValidationError
from rest_framework.permissions import BasePermission
from rest_framework.response import Response

from fmc_django.common.filters import apply_filter_map
from fmc_django.common.lookups import has_wildcards
from fmc_django.common.views import ReadOnlyModelViewSet

from .authors import AUTHOR_ANONYMOUS, AUTHOR_COMMAND, AUTHOR_SYSTEM, AUTHOR_USER
from .codes import PACKAGE_OBJECTS, domains, object_codes, object_label, objects
from .messages import describe_row, field_label, model_of
from .models import Log, Severity
from .names import DATA_COPY_ACTIONS, display_name, page_names, reference
from .redaction import REDACTED, is_automatic_field

_AUTHOR_TEXTS = {
    AUTHOR_ANONYMOUS: pgettext_lazy("log author", "Anonymous"),
    AUTHOR_SYSTEM: pgettext_lazy("log author", "System"),
}
_REASON_KEYS = ("field", "label", "code", "message", "count")
# L16: the counts of bulk_operation(), labelled also in the rows written before `data_labels`.
_BULK_LABELS = {"created": _("Created records"), "updated": _("Updated records"), "deleted": _("Deleted records")}


class IsStaffOrSuperuser(BasePermission):
    """Staff users; the superuser always passes, even without is_staff."""

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and (user.is_staff or user.is_superuser))


def _entity_label(entity: str) -> str:
    """The verbose_name of the table, the entity itself when the model no longer exists."""
    model = model_of(entity) if entity else None
    return str(model._meta.verbose_name) if model is not None else entity


def _domain_label(domain: str) -> str:
    return str(domains().get(domain, domain))


def _author(log) -> tuple[str, str]:
    """(author_kind, author_display); a row written before the kinds has a user or nobody known."""
    detail = log.detail if isinstance(log.detail, dict) else {}
    kind = detail.get("author_kind")
    if kind not in (AUTHOR_USER, AUTHOR_ANONYMOUS, AUTHOR_COMMAND, AUTHOR_SYSTEM):
        # L32: rows written before the kinds; without a user the author is unknown, none is invented.
        if log.created_by_id is None and not log.created_by_name:
            return AUTHOR_SYSTEM, ""
        kind = AUTHOR_USER
    if kind == AUTHOR_USER:
        return kind, log.created_by_name
    if kind == AUTHOR_COMMAND:
        return kind, pgettext("log author", "Command: %(name)s") % {"name": log.created_by_name}
    return kind, str(_AUTHOR_TEXTS[kind])


def _changes(model, changes, found) -> list[dict] | None:
    """
    [{field, label, old, new}] without the automatic fields; None when nothing is left. A foreign key has
    old_display and new_display too, unless a side is redacted or the field holds personal data (L10).
    """
    rows = []
    for change in changes if isinstance(changes, list) else ():
        if not isinstance(change, dict) or is_automatic_field(change.get("field")):
            continue
        name, saved = change.get("field"), change.get("label")
        name = name if isinstance(name, str) else ""
        label = field_label(model, name) or (saved if isinstance(saved, str) and saved else name)
        old, new = change.get("old"), change.get("new")
        row = {"field": name, "label": label, "old": old, "new": new}
        field = reference(model, name)
        if field is not None and REDACTED not in (old, new):
            row["old_display"] = display_name(field, old, found)
            row["new_display"] = display_name(field, new, found)
        rows.append(row)
    return rows or None


def _data_display(action, model, data, found) -> dict:
    """{key of the copy of a record: name of the record its foreign key points to}."""
    if action not in DATA_COPY_ACTIONS:
        return {}
    texts = {}
    for key, value in (data or {}).items():
        field = reference(model, key)
        text = None if field is None else display_name(field, value, found)
        if text is not None:
            texts[key] = text
    return texts


def _data_labels(action, model, data, saved) -> dict:
    """
    {key of data: label in the active language}, plus the dotted keys (`days.total`) given with the row.
    In order: the label saved with the row (English, translated here), the counts of a bulk row, the
    verbose_name of the field, the key itself.
    """
    data = data or {}
    own = {}
    for key, label in (saved if isinstance(saved, dict) else {}).items():
        # An empty msgid would give the header of the catalogue.
        if isinstance(label, str) and label:
            own[key] = gettext(label)
    standard = _BULK_LABELS if action == "bulk" else {}
    labels = {}
    for key in data:
        text = own.get(key) or (str(standard[key]) if key in standard else None)
        labels[key] = text or field_label(model, key) or key
    for key, text in own.items():
        if "." in key and key.split(".", 1)[0] in data:
            labels[key] = text
    return labels


def _detail(log, found) -> dict:
    """The detail of a row as the API gives it, whatever was saved; the saved one is not touched."""
    saved = log.detail if isinstance(log.detail, dict) else {}
    model = model_of(log.entity) if log.entity else None
    name, info, data = saved.get("action"), saved.get("info"), saved.get("data")
    reasons = saved.get("reasons")
    if isinstance(data, dict):
        data = {key: value for key, value in data.items() if not is_automatic_field(key)} or None
    else:
        data = None
    reasons = [
        {key: reason[key] for key in _REASON_KEYS if key in reason}
        for reason in (reasons if isinstance(reasons, list) else ())
        if isinstance(reason, dict)
    ]
    return {
        "action": name if isinstance(name, str) else log.action,
        "info": info if isinstance(info, str) else "",
        "changes": _changes(model, saved.get("changes"), found),
        "data": data,
        "data_display": _data_display(log.action, model, data, found),
        "data_labels": _data_labels(log.action, model, data, saved.get("data_labels")),
        "reasons": [reason for reason in reasons if reason] or None,
    }


class LogListSerializer(serializers.ListSerializer):
    """A page of rows: the names of their records are read together, not one row at a time (no N+1)."""

    def to_representation(self, data):
        rows = list(data.all() if isinstance(data, Manager) else data)
        self.child._record_names, self.child._linked_names = page_names(rows)
        return super().to_representation(rows)


class LogSerializer(serializers.ModelSerializer):
    """One row of the log. A subclass whose Meta inherits this one keeps the names read by page."""

    domain_display = serializers.SerializerMethodField()
    object_display = serializers.SerializerMethodField()
    severity_display = serializers.CharField(source="get_severity_display", read_only=True)
    entity_display = serializers.SerializerMethodField()
    record_name = serializers.SerializerMethodField()
    # L19: nomi vecchi per una versione, letti dai campi nuovi (le proprietà del modello avviserebbero).
    service = serializers.CharField(source="domain", read_only=True)
    subsystem = serializers.CharField(source="object_code", read_only=True)
    type = serializers.CharField(source="severity", read_only=True)
    type_display = serializers.CharField(source="get_severity_display", read_only=True)
    # Frase composta alla lettura nella lingua attiva: non è salvata e non cambia summary.
    message = serializers.SerializerMethodField()
    author_kind = serializers.SerializerMethodField()
    author_display = serializers.SerializerMethodField()
    detail = serializers.SerializerMethodField()

    class Meta:
        model = Log
        list_serializer_class = LogListSerializer
        fields = [
            "id",
            "code",
            "domain",
            "domain_display",
            "object_code",
            "object_display",
            "severity",
            "severity_display",
            "service",
            "subsystem",
            "type",
            "type_display",
            "entity",
            "entity_display",
            "object_id",
            "record_name",
            "action",
            "summary",
            "message",
            "author_kind",
            "author_display",
            "created_by",
            "created_by_name",
            "created_at",
            "detail",
        ]
        read_only_fields = fields

    def _read_names(self, obj) -> tuple[dict, dict]:
        names = self.__dict__.setdefault("_record_names", {})
        linked = self.__dict__.setdefault("_linked_names", {})
        # L31: one row alone (the detail) reads its own names, once.
        if obj.pk not in names:
            own, others = page_names([obj])
            names.update(own)
            linked.update(others)
        return names, linked

    def _name_of(self, obj) -> str | None:
        return self._read_names(obj)[0][obj.pk]

    def get_domain_display(self, obj) -> str:
        return _domain_label(obj.domain)

    def get_object_display(self, obj) -> str:
        return object_label(obj.object_code)

    def get_entity_display(self, obj) -> str:
        return _entity_label(obj.entity)

    def get_record_name(self, obj) -> str | None:
        return self._name_of(obj)

    def get_message(self, obj) -> str:
        return describe_row(obj, name=self._name_of(obj))

    def get_author_kind(self, obj) -> str:
        return _author(obj)[0]

    def get_author_display(self, obj) -> str:
        return _author(obj)[1]

    def get_detail(self, obj) -> dict:
        return _detail(obj, self._read_names(obj)[1])


# Parametro della query -> campo; valori uguali, vuoto = nessun filtro.
EXACT_FILTERS = {
    "domain": "domain",
    "object_code": "object_code",
    "severity": "severity",
    "code": "code",
    "entity": "entity",
    "object_id": "object_id",
    "action": "action",
    # L19: nomi vecchi per una versione.
    "service": "domain",
    "subsystem": "object_code",
    "type": "severity",
}
SEARCH_FIELDS = ("summary", "code", "entity", "created_by_name")
# Il valore di created_by che cerca le righe senza utente.
NO_USER = "none"
# Data e ora ISO in forma estesa, almeno fino ai minuti: serve sapere quale unità è stata scritta.
_DATE_TIME = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?P<second>:\d{2}(?P<fraction>[.,]\d{1,6})?)?(?:Z|[+-]\d{2}(?::?\d{2})?)?",
    re.ASCII,
)


def _no_null_characters(param, value):
    # PostgreSQL rifiuta il byte nullo solo quando la query gira: sarebbe un 500.
    if "\x00" in value:
        message = ProhibitNullCharactersValidator.message
        raise ValidationError({param: [ErrorDetail(str(message), code=ProhibitNullCharactersValidator.code)]})


class LogViewSet(ReadOnlyModelViewSet):
    """
    Filters: domain, object_code, severity, code, entity, object_id, action, created_by (user id, or
    `none` for the rows without a user), date_from and date_to, search (text in summary, code, table
    and author name). The old names service, subsystem and type still work, for one version. A severity
    that does not exist answers 400, on `severity` and on `type`.

    date_from and date_to take a day (YYYY-MM-DD) or an ISO date and time (YYYY-MM-DDTHH:MM, with
    optional seconds, microseconds and offset); without an offset it is the time zone of the site. Both
    bounds are included: a date_to written to the minute takes that whole minute, to the second that
    whole second, with a fraction it is exact. A malformed value, a date out of range, a malformed user
    id or a text with a null character answers 400.

    The code accepts wildcards: `*` is any sequence of characters (also empty), `%` exactly one
    character, `_` an underscore. The pattern covers the whole code and does not tell upper from
    lower case: `ACC*01I` finds ACCCL01I and ACCFT01I, `ACCCL0%I` finds ACCCL01I. A code without
    `*` or `%` is compared whole, ignoring the case too. `*01I` is also how the reserved codes are
    written by `manage.py log_codes`, for every domain and object at once. `search` with a wildcard
    matches the code with the same pattern; in the other fields `*` and `%` are plain text.

    `choices/` gives {domains, objects, severities, entities, users} for the filters, each a list of
    {value, label} sorted by label: the vocabulary plus the values found in the rows (also the old ones),
    except the severities, the vocabulary alone as the filter refuses any other, and the users with at
    least one row. A subclass changes one list with its `get_..._choices()`.
    """

    serializer_class = LogSerializer
    permission_classes = [IsStaffOrSuperuser]
    queryset = Log.objects.all()

    def filter_queryset(self, queryset):
        queryset = super().filter_queryset(queryset)
        params = self.request.query_params
        for param, field in EXACT_FILTERS.items():
            value = params.get(param)
            if not value:
                continue
            _no_null_characters(param, value)
            if field == "severity":
                # D41: a severity outside the choices is a 400, not an empty list.
                queryset = apply_filter_map(queryset, params, {param: field})
            elif field == "code" and has_wildcards(value):
                queryset = queryset.filter(code__ilike=value)
            elif field == "code":
                # D47: codes are saved in capitals, so capitals ignore the case and still use the index.
                queryset = queryset.filter(code=value.upper())
            else:
                queryset = queryset.filter(**{field: value})
        author = params.get("created_by")
        if author == NO_USER:
            queryset = queryset.filter(created_by__isnull=True)
        elif author:
            queryset = queryset.filter(created_by_id=self._user_id(author))
        # Intervalli di datetime e non created_at__date: il cast sulla colonna non userebbe l'indice.
        if params.get("date_from"):
            queryset = queryset.filter(**self._period_start(params["date_from"]))
        if params.get("date_to"):
            queryset = queryset.filter(**self._period_end(params["date_to"]))
        search = params.get("search")
        if search:
            _no_null_characters("search", search)
            condition = Q()
            for field in SEARCH_FIELDS:
                # Wildcards only on the code: in a free text `%` and `*` are characters to find.
                lookup = "ilike" if field == "code" and has_wildcards(search) else "icontains"
                condition |= Q(**{f"{field}__{lookup}": search})
            queryset = queryset.filter(condition)
        return queryset

    @action(detail=False, methods=["get"])
    def choices(self, request):
        """Options of the filters of the log page."""
        return Response(
            {
                "domains": self.get_domain_choices(),
                "objects": self.get_object_choices(),
                "severities": self.get_severity_choices(),
                "entities": self.get_entity_choices(),
                "users": self.get_user_choices(),
            }
        )

    def get_domain_choices(self) -> list[dict]:
        values = set(domains()) | self._values_in_the_rows("domain")
        return self._options({value: _domain_label(value) for value in values})

    def get_object_choices(self) -> list[dict]:
        # L25: the tables of the package whose app is not installed are no option of the filter.
        absent = {code for label, code in PACKAGE_OBJECTS.items() if model_of(label) is None}
        values = (set(object_codes()) - absent) | self._values_in_the_rows("object_code")
        return self._options({value: object_label(value) for value in values})

    def get_severity_choices(self) -> list[dict]:
        # Not the values of the rows: the filter answers 400 to a severity outside the vocabulary.
        return self._options({value: str(label) for value, label in Severity.choices})

    def get_entity_choices(self) -> list[dict]:
        absent = {label for label in PACKAGE_OBJECTS if model_of(label) is None}
        values = (set(objects()) - absent) | self._values_in_the_rows("entity")
        return self._options({value: _entity_label(value) for value in values})

    def get_user_choices(self) -> list[dict]:
        user_model = get_user_model()
        authors = self.get_queryset().order_by().filter(created_by__isnull=False).values("created_by")
        users = user_model._base_manager.filter(pk__in=authors).values_list("pk", user_model.USERNAME_FIELD)
        return self._options({pk: str(name) for pk, name in users})

    def _values_in_the_rows(self, field) -> set:
        # D07: without order_by() the ordering of the model enters the DISTINCT and every row comes back.
        values = self.get_queryset().order_by().values_list(field, flat=True).distinct()
        return {value for value in values if value}

    @staticmethod
    def _options(labels: dict) -> list[dict]:
        ordered = sorted(labels.items(), key=lambda item: (item[1].casefold(), str(item[0])))
        return [{"value": value, "label": label} for value, label in ordered]

    @staticmethod
    def _user_id(value):
        # isdigit() accetta anche "²" e numeri oltre il campo: sarebbero un 500.
        try:
            number = int(value) if value.isascii() else None
        except ValueError:
            number = None
        if number is None or not 1 <= number <= 2**63 - 1:
            raise ValidationError({"created_by": [_("Enter a valid user id.")]})
        return number

    def _period_start(self, value):
        """Lookup of `date_from`: a day starts at midnight, a date and time is the instant written."""
        day = self._day(value)
        if day is not None:
            return {"created_at__gte": self._day_start("date_from", day)}
        moment, _written = self._moment("date_from", value)
        return {"created_at__gte": moment}

    def _period_end(self, value):
        """Lookup of `date_to`: the whole day, minute or second written; exact with a fraction."""
        day = self._day(value)
        if day is not None:
            return {"created_at__lt": self._day_start("date_to", day, days=1)}
        moment, written = self._moment("date_to", value)
        if written["fraction"]:
            return {"created_at__lte": moment}
        step = timedelta(seconds=1) if written["second"] else timedelta(minutes=1)
        try:
            # Somma in UTC: nell'ora ripetuta del cambio dell'ora un minuto resta un minuto.
            return {"created_at__lt": moment + step}
        except OverflowError:
            raise self._invalid_date("date_to") from None

    @staticmethod
    def _invalid_date(param):
        message = _("Enter a valid date (YYYY-MM-DD) or date and time (YYYY-MM-DDTHH:MM).")
        return ValidationError({param: [message]})

    def _day_start(self, param, day, days=0):
        try:
            moment = timezone.make_aware(datetime.combine(day + timedelta(days=days), time.min))
            # Il database lavora in UTC: agli estremi del calendario la conversione trabocca (0001-01-01,
            # 9999-12-31) e sarebbe un OverflowError mentre la query gira.
            moment.astimezone(UTC)
        except OverflowError:
            raise self._invalid_date(param) from None
        return moment

    @staticmethod
    def _day(value):
        try:
            return parse_date(value)
        except ValueError:
            return None

    def _moment(self, param, value):
        """The instant of a date and time, in UTC, and the match that says which unit was written."""
        written = _DATE_TIME.fullmatch(value)
        if written is None:
            raise self._invalid_date(param)
        try:
            moment = datetime.fromisoformat(value)
            if timezone.is_naive(moment):
                moment = timezone.make_aware(moment)
            return moment.astimezone(UTC), written
        except (ValueError, OverflowError):
            raise self._invalid_date(param) from None
