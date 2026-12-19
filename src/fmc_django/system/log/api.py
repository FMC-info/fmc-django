"""Read-only API of the audit log (L24): staff and superuser only, with the filters of the log page.

The project mounts `fmc_django.system.log.urls` under its management prefix (e.g.
`/api/manage/system/`). Pagination and authentication come from the project's REST_FRAMEWORK
(set DEFAULT_PAGINATION_CLASS, D19); a project that needs more subclasses LogViewSet.
Each row also has `message`, a readable sentence in the language of the request (see messages.py).
"""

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
    type_display = serializers.CharField(source="get_type_display", read_only=True)
    # Frase composta alla lettura nella lingua attiva: non è salvata e non cambia summary.
    message = serializers.SerializerMethodField()

    class Meta:
        model = Log
        fields = [
            "id",
            "code",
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
    "service": "service",
    "subsystem": "subsystem",
    "type": "type",
    "code": "code",
    "entity": "entity",
    "object_id": "object_id",
    "action": "action",
}
SEARCH_FIELDS = ("summary", "code", "entity", "created_by_name")


def _no_null_characters(param, value):
    # PostgreSQL rifiuta il byte nullo solo quando la query gira: sarebbe un 500.
    if "\x00" in value:
        message = ProhibitNullCharactersValidator.message
        raise ValidationError({param: [ErrorDetail(str(message), code=ProhibitNullCharactersValidator.code)]})


class LogViewSet(ReadOnlyModelViewSet):
    """
    Filters: service (domain), subsystem, type (severity), code, entity, object_id, action,
    created_by (user id), date_from and date_to (YYYY-MM-DD, included), search (text in summary,
    code, table and author name). A malformed date, a date out of range, a malformed user id or a
    text with a null character answers 400.

    The code accepts wildcards: `*` is any sequence of characters (also empty), `%` exactly one
    character, `_` an underscore. The pattern covers the whole code and does not tell upper from
    lower case: `ACC*01I` finds ACCDB01I and ACCAU01I, `ACCDB0%I` finds ACCDB01I. A code without
    `*` or `%` is compared as it is. `*DB01I` is also how the reserved codes are written by
    `manage.py log_codes`, for every domain at once. The search is plain text, without wildcards.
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
        if params.get("created_by"):
            queryset = queryset.filter(created_by_id=self._user_id(params["created_by"]))
        # Intervalli di datetime e non created_at__date: il cast sulla colonna non userebbe l'indice.
        if params.get("date_from"):
            day = self._date("date_from", params["date_from"])
            queryset = queryset.filter(created_at__gte=self._day_start("date_from", day))
        if params.get("date_to"):
            day = self._date("date_to", params["date_to"])
            queryset = queryset.filter(created_at__lt=self._day_start("date_to", day, days=1))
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

    @staticmethod
    def _day_start(param, day, days=0):
        try:
            moment = timezone.make_aware(datetime.combine(day + timedelta(days=days), time.min))
            # Il database lavora in UTC: agli estremi del calendario la conversione trabocca (0001-01-01,
            # 9999-12-31) e sarebbe un OverflowError mentre la query gira.
            moment.astimezone(UTC)
        except OverflowError:
            raise ValidationError({param: [_("Enter a valid date (YYYY-MM-DD).")]}) from None
        return moment

    @staticmethod
    def _date(param, value):
        try:
            date = parse_date(value)
        except ValueError:
            date = None
        if date is None:
            raise ValidationError({param: [_("Enter a valid date (YYYY-MM-DD).")]})
        return date
