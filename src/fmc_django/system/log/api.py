"""Read-only API of the audit log (L24): staff and superuser only, with the filters of the log page.

The project mounts `fmc_django.system.log.urls` under its management prefix (e.g.
`/api/manage/system/`). Pagination and authentication come from the project's REST_FRAMEWORK
(set DEFAULT_PAGINATION_CLASS, D19); a project that needs more subclasses LogViewSet.
Each row also has `message`, a readable sentence in the language of the request (see messages.py).
The old names `service`, `subsystem`, `type` and `type_display` are still in the output and in the filters
for one version, next to `domain`, `object_code`, `severity` and `severity_display` (L19).
"""

import re
from datetime import UTC, datetime, time, timedelta

from django.core.validators import ProhibitNullCharactersValidator
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers
from rest_framework.exceptions import ErrorDetail, ValidationError
from rest_framework.permissions import BasePermission

from fmc_django.common.lookups import has_wildcards
from fmc_django.common.views import ReadOnlyModelViewSet

from .messages import describe_row
from .models import Log


class IsStaffOrSuperuser(BasePermission):
    """Staff users; the superuser always passes, even without is_staff."""

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and (user.is_staff or user.is_superuser))


class LogSerializer(serializers.ModelSerializer):
    severity_display = serializers.CharField(source="get_severity_display", read_only=True)
    # L19: nomi vecchi per una versione, letti dai campi nuovi (le proprietà del modello avviserebbero).
    service = serializers.CharField(source="domain", read_only=True)
    subsystem = serializers.CharField(source="object_code", read_only=True)
    type = serializers.CharField(source="severity", read_only=True)
    type_display = serializers.CharField(source="get_severity_display", read_only=True)
    # Frase composta alla lettura nella lingua attiva: non è salvata e non cambia summary.
    message = serializers.SerializerMethodField()

    class Meta:
        model = Log
        fields = [
            "id",
            "code",
            "domain",
            "object_code",
            "severity",
            "severity_display",
            "service",
            "subsystem",
            "type",
            "type_display",
            "entity",
            "object_id",
            "action",
            "summary",
            "message",
            "detail",
            "created_by",
            "created_by_name",
            "created_at",
        ]
        read_only_fields = fields

    def get_message(self, obj) -> str:
        return describe_row(obj)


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
    and author name). The old names service, subsystem and type still work, for one version.

    date_from and date_to take a day (YYYY-MM-DD) or an ISO date and time (YYYY-MM-DDTHH:MM, with
    optional seconds, microseconds and offset); without an offset it is the time zone of the site. Both
    bounds are included: a date_to written to the minute takes that whole minute, to the second that
    whole second, with a fraction it is exact. A malformed value, a date out of range, a malformed user
    id or a text with a null character answers 400.

    The code accepts wildcards: `*` is any sequence of characters (also empty), `%` exactly one
    character, `_` an underscore. The pattern covers the whole code and does not tell upper from
    lower case: `ACC*01I` finds ACCCL01I and ACCFT01I, `ACCCL0%I` finds ACCCL01I. A code without
    `*` or `%` is compared as it is. `*01I` is also how the reserved codes are written by
    `manage.py log_codes`, for every domain and object at once. The search is plain text, without wildcards.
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
            if param == "code" and has_wildcards(value):
                # Con i jolly il confronto è un LIKE; senza resta uguale a prima e usa l'indice.
                queryset = queryset.filter(code__ilike=value)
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
        if params.get("search"):
            _no_null_characters("search", params["search"])
            condition = Q()
            for field in SEARCH_FIELDS:
                condition |= Q(**{f"{field}__icontains": params["search"]})
            queryset = queryset.filter(condition)
        return queryset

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
