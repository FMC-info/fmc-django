"""Views of the base viewsets on the test models (Entry, Folder): the URLs of the viewset and pagination tests."""

from django.db import transaction
from django.db.models import Case, Count, F, Value, When
from rest_framework import serializers
from rest_framework.routers import SimpleRouter

from fmc_django.common.pagination import CustomPagination
from fmc_django.common.viewsets import (
    ClientReadViewSet,
    ManageReadViewSet,
    ManageViewSet,
    PublicReadViewSet,
    ReorderMixin,
)
from fmc_django.system.log import LogCode
from tests.models import Entry

REORDER_CODE = LogCode("TST", "EN", 4, "I")


class EntrySerializer(serializers.ModelSerializer):
    class Meta:
        model = Entry
        fields = ["id", "title", "order", "is_active", "folder"]


class ManageEntryViewSet(ReorderMixin, ManageViewSet):
    """Staff only, every entry, reorder of the whole list."""

    queryset = Entry.objects.all()
    serializer_class = EntrySerializer
    filter_map = {"folder": "folder_id", "title": "title__icontains", "active": "is_active"}
    reorder_log_code = REORDER_CODE

    def perform_create(self, serializer):
        # Come nei progetti (D39): un errore del database annulla solo questa scrittura.
        with transaction.atomic():
            serializer.save()


class OrderedEntryViewSet(ManageViewSet):
    """Entries that the client can order: names, lists, an annotation and expressions."""

    queryset = Entry.objects.annotate(neighbours=Count("folder__entries"))
    serializer_class = EntrySerializer
    pagination_class = CustomPagination
    filter_map = {"title": "title__icontains"}
    ordering_map = {
        "title": ["title"],
        "order": "order",
        "folder": ["folder__name"],
        "neighbours": ["neighbours"],
        "state": [Case(When(title="open", then=Value(1)), When(title="done", then=Value(3)), default=Value(2))],
        "active_title": ["is_active", "-title"],
        "folder_expression": [F("folder__name").desc(nulls_first=True)],
    }


class GroupedEntryViewSet(ReorderMixin, ManageViewSet):
    """Staff only, reorder of the entries of one folder."""

    queryset = Entry.objects.all()
    serializer_class = EntrySerializer
    reorder_log_code = REORDER_CODE
    reorder_group = "folder"
    reorder_message = "Reordered %(count)d entries"


class NoCodeEntryViewSet(ReorderMixin, ManageViewSet):
    """Wrong on purpose: the reorder action without the code of the log."""

    queryset = Entry.objects.all()
    serializer_class = EntrySerializer


class ManageReadEntryViewSet(ManageReadViewSet):
    queryset = Entry.objects.all()
    serializer_class = EntrySerializer


class ClientEntryViewSet(ClientReadViewSet):
    """The folder plays the company of the user."""

    queryset = Entry.objects.all()
    serializer_class = EntrySerializer
    company_lookup = "folder_id"
    filter_map = {"title": "title__icontains"}
    ordering_map = {"title": "title"}


class NoLookupClientEntryViewSet(ClientReadViewSet):
    """Wrong on purpose: no path to the company."""

    queryset = Entry.objects.all()
    serializer_class = EntrySerializer


class PublicEntryViewSet(PublicReadViewSet):
    # L'ordine della sottoclasse non conta: vale Meta.ordering.
    queryset = Entry.objects.order_by("-title")
    serializer_class = EntrySerializer


class PublicUnfiledEntryViewSet(PublicReadViewSet):
    """Active, and only the entries that are in no folder (two lookups that must be true)."""

    queryset = Entry.objects.all()
    serializer_class = EntrySerializer
    active_lookups = ("is_active", "folder__isnull")


router = SimpleRouter()
router.register("manage", ManageEntryViewSet, basename="manage-entry")
router.register("ordered", OrderedEntryViewSet, basename="ordered-entry")
router.register("grouped", GroupedEntryViewSet, basename="grouped-entry")
router.register("nocode", NoCodeEntryViewSet, basename="nocode-entry")
router.register("manage-read", ManageReadEntryViewSet, basename="manage-read-entry")
router.register("client", ClientEntryViewSet, basename="client-entry")
router.register("nolookup", NoLookupClientEntryViewSet, basename="nolookup-entry")
router.register("public", PublicEntryViewSet, basename="public-entry")
router.register("unfiled", PublicUnfiledEntryViewSet, basename="unfiled-entry")

urlpatterns = router.urls
