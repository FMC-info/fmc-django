"""Base viewsets of the API, one per audience (B03, D15): management, client and public.

- `ManageViewSet`, `ManageReadViewSet`: staff only, filterable, with a total order.
- `ordering_map` of these two and of `ClientReadViewSet`: the orderings the client can ask for.
- `ClientReadViewSet`: read only, always limited to the company of the user.
- `PublicReadViewSet`: read only, anonymous users included, only the active records.
- `ReorderMixin`: the `reorder` action of a model with an `order` field.
"""

from django.conf import settings
from django.core.exceptions import FieldError, ImproperlyConfigured
from django.db import transaction
from django.db.models import F
from django.db.models.expressions import OrderBy
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers
from rest_framework.decorators import action
from rest_framework.exceptions import ErrorDetail, ValidationError
from rest_framework.response import Response

from fmc_django.common.filters import FilterMapMixin
from fmc_django.common.pagination import CustomPagination
from fmc_django.common.permissions import IsClient, IsStaff, PublicReadOnly
from fmc_django.common.views import ModelViewSet, ReadOnlyModelViewSet
from fmc_django.system.log import log_event

# Facoltativo: i siti senza contenuti tradotti non hanno modeltranslation.
try:
    from modeltranslation.manager import rewrite_lookup_key
    from modeltranslation.translator import NotRegistered, translator
except ImportError:
    rewrite_lookup_key = translator = None

PK_NAMES = ("pk", "-pk", "id", "-id")
# L29: the keys of `data` in the row of a reorder; the field of the group has the label of the model.
_REORDER_LABELS = {"before": _("Previous order"), "after": _("New order")}


def _language_neutral(model, order):
    """Translated columns (`title_en`) back to the field name (`title`), to be resolved again."""
    # Solo i campi del modello stesso: un percorso come `team__name` resterebbe nella lingua dell'import.
    if translator is None:
        return order
    try:
        fields = translator.get_options_for_model(model).fields
    except NotRegistered:
        return order
    columns = {f"{name}_{code.replace('-', '_')}": name for name in fields for code, _label in settings.LANGUAGES}
    neutral = []
    for item in order:
        if isinstance(item, str):
            sign, name = ("-", item[1:]) if item.startswith("-") else ("", item)
            item = sign + columns.get(name, name)
        neutral.append(item)
    return neutral


def total_order(queryset):
    """
    The ordering of `queryset` (its order_by, otherwise Meta.ordering) with `pk` at the end (D19).
    Called at every request: the translated fields are resolved again in the active language,
    because modeltranslation fixes them in the language of the import in the class queryset.
    """
    order = list(queryset.query.order_by)
    if not order and queryset.query.default_ordering:
        order = list(queryset.model._meta.ordering)
    order = _language_neutral(queryset.model, order)
    if not order or str(order[-1]) not in PK_NAMES:
        order.append("pk")
    return queryset.order_by(*order)


def _asked_order(model, item, reverse):
    """One entry of `ordering_map` as an OrderBy with the empty values last; `reverse` flips its direction."""
    descending = False
    if isinstance(item, str):
        item, descending = item.removeprefix("-"), item.startswith("-")
        # modeltranslation riscrive le stringhe di order_by ma non le espressioni: la lingua si risolve qui.
        if rewrite_lookup_key is not None:
            item = rewrite_lookup_key(model, item)
        item = F(item)
    elif isinstance(item, OrderBy):
        item, descending = item.expression, item.descending
    # nulls_last in tutti e due i versi: senza, SQLite e PostgreSQL mettono i NULL in punti opposti.
    return OrderBy(item, descending=descending != reverse, nulls_last=True)


class FilterByMapMixin(FilterMapMixin):
    """
    The declarative filters of `filter_map` (query param -> ORM lookup, a tuple is an OR) from
    FilterMapMixin: a value that does not convert answers 400 on the param, a wrong lookup raises
    ImproperlyConfigured. The result has a total ordering: without it two rows with the same value can
    swap between two pages (D19).

    `ordering_map` declares what `?ordering=` accepts: name -> a field name (or path, or annotation of the
    queryset), an expression, or a list of them, e.g. `{"name": ["name"], "status": [Case(...)]}`.
    `?ordering=name` follows them, `?ordering=-name` reverses every one; `pk` ascending closes the order and
    the empty values (NULL) are last in both directions. Any other value answers 400 on `ordering`, also
    on a view without the map. Without the parameter the order is the one of the queryset (`total_order`).
    Write a translated field as a string: inside an expression it is not moved to the active language.
    A path towards a to-many relation repeats the rows and breaks the pagination: use an annotation there.
    Every entry is resolved at EVERY request, as in `filter_map`: a wrong name or an empty list raises
    ImproperlyConfigured, also when nobody asks for that ordering.
    """

    ordering_map: dict = {}

    def filter_queryset(self, queryset):
        queryset = super().filter_queryset(queryset)
        entries = self._ordering_entries(queryset)
        ordering = self.request.query_params.get("ordering")
        if not ordering:
            return total_order(queryset)
        name = ordering.removeprefix("-")
        if name not in entries:
            message = _("This list cannot be ordered by this value.")
            raise ValidationError({"ordering": [ErrorDetail(str(message), code="invalid_ordering")]})
        reverse = ordering.startswith("-")
        return queryset.order_by(*(_asked_order(queryset.model, item, reverse) for item in entries[name]), "pk")

    def _ordering_entries(self, queryset):
        """`ordering_map` with every value as a list, each entry resolved against the queryset."""
        entries = {}
        for name, declared in self.ordering_map.items():
            items = declared if isinstance(declared, list | tuple) else (declared,)
            where = f"{type(self).__name__}.ordering_map[{name!r}]"
            if not items:
                raise ImproperlyConfigured(f"{where} has no expression")
            # Risolvere un percorso aggiunge i join alla query: si prova su una copia, non su quella dell'elenco.
            query = queryset.query.chain()
            try:
                orders = [_asked_order(queryset.model, item, False) for item in items]
                # order_by rifiuta da sé un aggregato non annotato; nessuna delle due prove interroga il database.
                queryset.order_by(*orders)
                for order in orders:
                    order.resolve_expression(query)
            except (FieldError, TypeError, ValueError) as exc:
                raise ImproperlyConfigured(f"{where} on {queryset.model._meta.label}: {exc}") from None
            entries[name] = items
        return entries


class ManageViewSet(FilterByMapMixin, ModelViewSet):
    """
    Management (admin) base: full CRUD for staff only, filterable and orderable. The lists are paginated with the
    `DEFAULT_PAGINATION_CLASS` of the project (REST_FRAMEWORK), not with a class of the package: without
    one the list is not paginated. A viewset sets `pagination_class` only for an exception.
    """

    permission_classes = [IsStaff]


class ReorderSerializer(serializers.Serializer):
    """Body of the reorder action: the ids in the new order and, for grouped lists, the group."""

    # Tetto alla lunghezza: la lista arriva da un client e si confronta con le righe del gruppo.
    ids = serializers.ListField(child=serializers.IntegerField(min_value=1), allow_empty=True, max_length=1000)

    def __init__(self, *args, group_field=None, group_queryset=None, **kwargs):
        super().__init__(*args, **kwargs)
        if group_field:
            # Il gruppo (es. il dipendente) è obbligatorio e deve esistere.
            self.fields[group_field] = serializers.PrimaryKeyRelatedField(queryset=group_queryset)


class ReorderMixin:
    """
    `POST .../reorder/` for a management viewset of a model with an `order` field: the body is
    `{"ids": [...]}`, the whole list of the group in the new order (`reorder_group` names the FK
    of a grouped list, and the body then carries it too). The list must be exactly the rows of
    the group: otherwise 400 on `ids` (code `reorder_mismatch`) and nothing changes. The rows are
    locked and renumbered 1..N in one transaction with a single log row (D39). The permission is
    the one of the viewset (staff only).

    `reorder_log_code` is the LogCode of the domain, required: without it the action raises
    ImproperlyConfigured. The row is written with the action `reorder`, one of the actions of the
    package.
    """

    reorder_group: str | None = None
    reorder_log_code = None
    # Frase del log con `%(count)d`, nome plurale della lista incluso; vuota: quella generica del codice.
    reorder_message = ""

    @action(detail=False, methods=["post"], url_path="reorder")
    def reorder(self, request, *args, **kwargs):
        if self.reorder_log_code is None:
            raise ImproperlyConfigured(
                f"{type(self).__name__} uses ReorderMixin without `reorder_log_code`: "
                "set the LogCode that the reorder writes in the log."
            )
        model = self.queryset.model
        group_field = self.reorder_group
        group_queryset = (
            model._meta.get_field(group_field).related_model._default_manager.all() if group_field else None
        )
        serializer = ReorderSerializer(data=request.data, group_field=group_field, group_queryset=group_queryset)
        serializer.is_valid(raise_exception=True)
        ids = serializer.validated_data["ids"]
        group = serializer.validated_data.get(group_field) if group_field else None

        with transaction.atomic():
            siblings = model._base_manager.all()
            if group_field:
                siblings = siblings.filter(**{group_field: group})
            # Blocco sempre in ordine di pk, così due riordini insieme non vanno in stallo.
            rows = {row.pk: row for row in siblings.select_for_update().order_by("pk").only("pk", "order")}
            if len(ids) != len(set(ids)) or set(ids) != set(rows):
                detail = _("The list must contain every element of the group exactly once.")
                raise ValidationError({"ids": [ErrorDetail(detail, code="reorder_mismatch")]})
            # L'ordine visibile prima, nella lingua attiva, per il log.
            before = list(total_order(model._default_manager.filter(pk__in=rows)).values_list("pk", flat=True))
            changed = []
            for position, pk in enumerate(ids, start=1):
                if rows[pk].order != position:
                    rows[pk].order = position
                    changed.append(rows[pk])
            if changed:
                model._base_manager.bulk_update(changed, ["order"])
            # I numeri si riscrivono sempre 1..N (anche se l'ordine visibile è lo stesso: ripulisce
            # buchi e pari merito); si salta solo il log quando l'ordine visibile non cambia (L07).
            # Il log sta nella stessa transazione: se non si scrive, i numeri tornano come prima.
            if before != ids:
                data = {"before": before, "after": ids}
                if group_field:
                    data[group_field] = group.pk
                # La frase della lista (nome plurale giusto) sostituisce quella generica del codice.
                code = self.reorder_log_code
                if self.reorder_message:
                    code = code._replace(message=self.reorder_message)
                log_event(
                    code,
                    "reorder",
                    entity=model._meta.label,
                    info=f"{len(ids)} items",
                    data=data,
                    params={"count": len(ids)},
                    data_labels=_REORDER_LABELS,
                )
        return Response([{"id": pk, "order": position} for position, pk in enumerate(ids, start=1)])


class ManageReadViewSet(FilterByMapMixin, ReadOnlyModelViewSet):
    """
    Read-only variant for management data that cannot be edited (e.g. logs). Pagination is the
    `DEFAULT_PAGINATION_CLASS` of the project, as in `ManageViewSet`.
    """

    permission_classes = [IsStaff]


def client_company_id(user):
    """Id of the company of the user, None without one."""
    return getattr(user, "company_id", None)


class ClientReadViewSet(FilterByMapMixin, ReadOnlyModelViewSet):
    """
    Client base: read only, ALWAYS limited to the company of the user (staff and
    superuser included: they use the management endpoints). `company_lookup` is the ORM path from
    the model to the Company. A user without a company gets an empty list. The lists are paginated with
    the `DEFAULT_PAGINATION_CLASS` of the project, like `ManageViewSet`.
    """

    permission_classes = [IsClient]
    company_lookup: str = ""

    def get_queryset(self):
        if not self.company_lookup:
            raise ImproperlyConfigured(f"{type(self).__name__} must set `company_lookup`, the path to the company.")
        qs = super().get_queryset()
        company_id = client_company_id(self.request.user)
        if not company_id:
            return qs.none()
        return qs.filter(**{self.company_lookup: company_id})


class PublicReadViewSet(ReadOnlyModelViewSet):
    """
    Public base: read only, paginated, only the active records. `active_lookups` are the
    paths that must be true (the record and, if hidden by a parent, the parents). The order is
    Meta.ordering: an order_by() in the queryset of a subclass is replaced.
    """

    permission_classes = [PublicReadOnly]
    pagination_class = CustomPagination
    active_lookups: tuple = ("is_active",)

    def get_queryset(self):
        qs = super().get_queryset().filter(**dict.fromkeys(self.active_lookups, True))
        # Meta.ordering e non quello della sottoclasse; total_order aggiunge pk in coda.
        return total_order(qs.order_by(*qs.model._meta.ordering))
