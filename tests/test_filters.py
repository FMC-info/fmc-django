"""Filters of a list from the query string (common.filters): `filter_map` on a real DRF view (D16, D41).

Every request runs the query for real: the late errors of a value that converts but the database
refuses (an integer out of range, a date at the end of the calendar) come out only when it runs.
"""

import uuid
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.apps import apps
from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldError, ImproperlyConfigured
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import models
from django.db.models import Count, ExpressionWrapper, F, Func
from django.db.models.functions import Upper
from django.http import QueryDict
from django.test import TestCase, override_settings
from django.test.utils import register_lookup
from django.urls import path
from django.utils.translation import override
from rest_framework import serializers, viewsets
from rest_framework.exceptions import ValidationError
from rest_framework.test import APIClient

from fmc_django.common.filters import YEAR_MAX, YEAR_MIN, FilterMapMixin, apply_filter_map
from tests.models import Document, Folder, Parcel, SmallRef, Tag, UuidRef

UID_1 = uuid.UUID("12345678-1234-5678-1234-567812345678")
UID_2 = uuid.UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
MAX_BIG = 9223372036854775807
MIN_BIG = -9223372036854775808

FILTER_MAP = {
    "label": "label",
    "label_contains": "label__icontains",
    "label_like": "label__ilike",
    "note": "note__icontains",
    "flag": "flag",
    "small": "small",
    "positive_small": "positive_small",
    "number": "number",
    "positive": "positive",
    "big": "big",
    "positive_big": "positive_big",
    "year": "year",
    "moment_year": "moment__year",
    "moment_iso_year": "moment__iso_year",
    "day_year": "day__year",
    "moment_month": "moment__month",
    "amount": "amount",
    "ratio": "ratio",
    "day": "day",
    "day_from": "day__gte",
    "moment": "moment",
    "moment_from": "moment__gte",
    "moment_date_from": "moment__date__gte",
    "clock": "clock",
    "span": "span",
    "span_from": "span__gte",
    "uid": "uid",
    "address": "address",
    "address_v4": "address_v4",
    "kind": "kind",
    "grouped": "grouped",
    "rating": "rating",
    "folder": "folder",
    "folder_id": "folder_id",
    "folder_name": "folder__name__icontains",
    "small_ref": "small_ref",
    "uuid_ref": "uuid_ref",
    "parent": "parent",
    "parent_ref": "parent__small_ref",
    "pk": "pk",
    "id_from": "pk__gte",
    "tag": "tags",
    "tag_name": "tags__name__icontains",
    "has_folder": "folder__isnull",
    "has_moment": "moment__isnull",
    "search": ("label__icontains", "note__icontains", "number"),
}


class IdSerializer(serializers.ModelSerializer):
    class Meta:
        model = Parcel
        fields = ["id"]


class ParcelView(FilterMapMixin, viewsets.ReadOnlyModelViewSet):
    authentication_classes = []
    permission_classes = []
    pagination_class = None
    queryset = Parcel.objects.order_by("pk")
    serializer_class = IdSerializer
    filter_map = FILTER_MAP


class AnnotatedView(ParcelView):
    queryset = Parcel.objects.annotate(
        tag_count=Count("tags", distinct=True),
        shout=Upper("label"),
        double=ExpressionWrapper(F("amount") * 2, output_field=models.DecimalField(max_digits=10, decimal_places=2)),
    ).order_by("pk")
    filter_map = {
        "tag_count": "tag_count",
        "tags_from": "tag_count__gte",
        "shout": "shout__startswith",
        "double_over": "double__gt",
    }


def total_order(queryset):
    return queryset.order_by("-pk")


class ProjectBase(FilterMapMixin, viewsets.ReadOnlyModelViewSet):
    """The base of a project: the total order of the list after the filters (D19)."""

    authentication_classes = []
    permission_classes = []
    pagination_class = None
    serializer_class = IdSerializer

    def filter_queryset(self, queryset):
        return total_order(super().filter_queryset(queryset))


class OrderedView(ProjectBase):
    queryset = Parcel.objects.all()
    filter_map = {"flag": "flag", "number": "number"}


class RestrictedView(ParcelView):
    """A view whose own queryset already leaves some rows out."""

    queryset = Parcel.objects.filter(flag=False).order_by("pk")
    filter_map = {"number": "number"}


urlpatterns = [
    path("parcels/", ParcelView.as_view({"get": "list"})),
    path("parcels/<int:pk>/", ParcelView.as_view({"get": "retrieve"})),
    path("annotated/", AnnotatedView.as_view({"get": "list"})),
    path("ordered/", OrderedView.as_view({"get": "list"})),
    path("restricted/", RestrictedView.as_view({"get": "list"})),
    path("restricted/<int:pk>/", RestrictedView.as_view({"get": "retrieve"})),
]


class ParcelData(TestCase):
    """The rows and the helpers every filter test uses."""

    @classmethod
    def setUpTestData(cls):
        cls.folder = Folder.objects.create(name="Docs 2026")
        cls.tag_a = Tag.objects.create(name="tag-a")
        cls.tag_b = Tag.objects.create(name="tag-b")
        cls.small_ref = SmallRef.objects.create(name="small")
        cls.uuid_ref = UuidRef.objects.create(name="uuid")
        cls.p1 = Parcel.objects.create(
            label="Rossi Mario",
            note="first note",
            flag=True,
            small=32767,
            positive_small=32767,
            number=2147483647,
            positive=2147483647,
            big=MAX_BIG,
            positive_big=MAX_BIG,
            year=2026,
            amount=Decimal("123456.78"),
            ratio=1.5,
            day=date(2026, 1, 31),
            moment=datetime(2026, 1, 31, 10, 0, tzinfo=UTC),
            clock=time(10, 30),
            span=timedelta(hours=2, minutes=30),
            uid=UID_1,
            address="192.168.0.1",
            address_v4="10.0.0.1",
            kind="a",
            grouped="x",
            rating=1,
            folder=cls.folder,
            small_ref=cls.small_ref,
            uuid_ref=cls.uuid_ref,
        )
        cls.p1.tags.set([cls.tag_a, cls.tag_b])
        cls.p2 = Parcel.objects.create(
            label="Bianchi",
            small=-32768,
            positive_small=0,
            number=-2147483648,
            positive=0,
            big=MIN_BIG,
            positive_big=0,
            year=1000,
            amount=Decimal("0.00"),
            ratio=-2.5,
            day=date(1, 1, 1),
            moment=datetime(1, 1, 2, 12, 0, tzinfo=UTC),
            address="::1",
            address_v4="10.0.0.2",
            kind="b",
            grouped="z",
            rating=2,
            parent=cls.p1,
        )
        cls.p2.tags.set([cls.tag_a])
        cls.p3 = Parcel.objects.create(
            label="x12y",
            number=7,
            day=date(9999, 12, 31),
            moment=datetime(9999, 12, 30, 12, 0, tzinfo=UTC),
            clock=time(0, 0),
            span=timedelta(hours=99999, minutes=59),
            uid=UID_2,
            address="2001:db8::1",
            grouped="y",
            parent=cls.p1,
        )
        cls.p4 = Parcel.objects.create(number=12)

    def pks(self, *names):
        return [getattr(self, name).pk for name in names]


class ViewTestCase(ParcelData):
    url = "/parcels/"

    def setUp(self):
        self.api = APIClient(raise_request_exception=False)

    def get(self, url=None, **params):
        return self.api.get(url or self.url, params)

    def ids(self, url=None, **params):
        response = self.get(url, **params)
        self.assertEqual(response.status_code, 200, response.content)
        return [row["id"] for row in response.json()]

    def refused(self, url=None, **params):
        """The 400 of a parameter: the answer holds that parameter and nothing else."""
        response = self.get(url, **params)
        self.assertEqual(response.status_code, 400, (params, response.content))
        self.assertEqual(sorted(response.json()), sorted(params), response.content)
        return response.json()

    def everything(self):
        return self.pks("p1", "p2", "p3", "p4")


@override_settings(ROOT_URLCONF="tests.test_filters")
class BasicsTests(ViewTestCase):
    def test_without_parameters_nothing_is_filtered(self):
        self.assertEqual(self.ids(), self.everything())

    def test_missing_empty_and_unknown_parameters_are_ignored(self):
        for params in ({"label": ""}, {"number": ""}, {"flag": ""}, {"search": ""}, {"nothing": "1"}, {"page": "2"}):
            with self.subTest(params=params):
                self.assertEqual(self.ids(**params), self.everything())

    def test_a_parameter_without_a_value_is_empty(self):
        response = self.api.get("/parcels/?number&flag=")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()), 4)

    def test_a_repeated_parameter_counts_for_the_last(self):
        self.assertEqual(self.ids(number=["7", "12"]), self.pks("p4"))
        self.assertEqual(self.ids(number=["7", ""]), self.everything())
        self.assertEqual(self.refused(number=["7", "abc"])["number"][0].startswith("A valid integer"), True)

    def test_a_text_with_spaces_is_taken_as_it_is(self):
        blank = Parcel.objects.create(label=" ")
        padded = Parcel.objects.create(label=" Rossi Mario ")
        self.assertEqual(self.ids(label=" "), [blank.pk])
        self.assertEqual(self.ids(label=" Rossi Mario "), [padded.pk])
        self.assertEqual(self.ids(label="Rossi Mario"), self.pks("p1"))
        self.assertEqual(self.ids(label_contains=" "), sorted([self.p1.pk, blank.pk, padded.pk]))

    def test_all_the_parameters_together_are_one_query(self):
        params = {
            "flag": "1",
            "small": "32767",
            "number": "2147483647",
            "year": "2026",
            "moment_year": "2026",
            "amount": "123456.78",
            "day": "2026-01-31",
            "moment": "2026-01-31T10:00:00Z",
            "span": "02:30",
            "uid": str(UID_1),
            "address": "192.168.0.1",
            "kind": "a",
            "rating": "1",
            "folder": str(self.folder.pk),
            "tag": str(self.tag_a.pk),
            "has_folder": "0",
        }
        with self.assertNumQueries(1):
            response = self.get(**params)
        self.assertEqual([row["id"] for row in response.json()], self.pks("p1"))

    def test_the_detail_is_filtered_too(self):
        with self.assertNumQueries(1):
            response = self.api.get(f"/parcels/{self.p1.pk}/", {"flag": "1"})
        self.assertEqual(response.json(), {"id": self.p1.pk})
        self.assertEqual(self.api.get(f"/parcels/{self.p2.pk}/", {"flag": "1"}).status_code, 404)
        self.assertEqual(self.api.get(f"/parcels/{self.p2.pk}/", {"flag": "0"}).status_code, 200)
        self.assertEqual(self.api.get(f"/parcels/{self.p2.pk}/").status_code, 200)

    def test_the_detail_answers_400_for_a_bad_value(self):
        response = self.api.get(f"/parcels/{self.p1.pk}/", {"flag": "true"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["flag"])

    def test_the_filters_stay_inside_the_queryset_of_the_view(self):
        flagged = self.ids("/restricted/", number="2147483647")
        self.assertEqual(flagged, [])  # p1 ha number 2147483647 ma flag=True: la vista lo esclude già
        self.assertEqual(self.ids("/restricted/", number="12"), self.pks("p4"))
        self.assertEqual(self.api.get(f"/restricted/{self.p1.pk}/").status_code, 404)
        self.assertEqual(self.api.get(f"/restricted/{self.p4.pk}/", {"number": "12"}).status_code, 200)
        self.assertEqual(self.api.get(f"/restricted/{self.p4.pk}/", {"number": "13"}).status_code, 404)

    def test_the_total_order_of_the_project_comes_after_the_filters(self):
        self.assertEqual(self.ids("/ordered/"), sorted(self.everything(), reverse=True))
        self.assertEqual(self.ids("/ordered/", flag="0"), sorted(self.pks("p2", "p3", "p4"), reverse=True))
        self.assertEqual(self.ids("/ordered/", number="12"), self.pks("p4"))
        response = self.get("/ordered/", flag="maybe")
        self.assertEqual(response.status_code, 400)

    def test_the_mixin_alone_does_not_order(self):
        # Niente `order_by` aggiunto dal mixin: l'ordine resta quello del queryset della vista.
        self.assertEqual(self.ids(flag="0"), self.pks("p2", "p3", "p4"))


# parametro -> [(valore, [righe che trova])]
MATCHES = {
    "flag": [("1", ["p1"]), ("0", ["p2", "p3", "p4"])],
    "small": [("32767", ["p1"]), ("-32768", ["p2"])],
    "positive_small": [("32767", ["p1"]), ("0", ["p2"])],
    "number": [("2147483647", ["p1"]), ("-2147483648", ["p2"]), ("7", ["p3"]), ("12", ["p4"]), (" 12 ", ["p4"])],
    "positive": [("2147483647", ["p1"]), ("0", ["p2"])],
    "big": [(str(MAX_BIG), ["p1"]), (str(MIN_BIG), ["p2"])],
    "positive_big": [(str(MAX_BIG), ["p1"]), ("0", ["p2"])],
    "year": [("2026", ["p1"]), ("1000", ["p2"]), ("0", []), ("999", []), ("9001", []), ("99999", []), ("-5", [])],
    "moment_year": [("2026", ["p1"]), ("2025", []), ("1000", []), ("9000", [])],
    "moment_iso_year": [("2026", ["p1"]), ("1000", []), ("9000", [])],
    "day_year": [("2026", ["p1"]), ("1000", []), ("9000", [])],
    "moment_month": [("1", ["p1", "p2"]), ("12", ["p3"]), ("13", []), ("0", []), ("-1", [])],
    "amount": [("123456.78", ["p1"]), ("0", ["p2"]), ("0.00", ["p2"]), ("1e3", []), ("-0.5", [])],
    "ratio": [("1.5", ["p1"]), ("-2.5", ["p2"]), ("1e3", []), ("0", [])],
    "day": [("2026-01-31", ["p1"]), ("0001-01-01", ["p2"]), ("9999-12-31", ["p3"]), ("2024-02-29", [])],
    "day_from": [("9999-12-31", ["p3"]), ("2026-01-31", ["p1", "p3"]), ("0001-01-01", ["p1", "p2", "p3"])],
    "moment": [
        ("2026-01-31T10:00:00Z", ["p1"]),
        ("2026-01-31T10:00:00.000Z", ["p1"]),
        ("2026-01-31T11:00:00+01:00", ["p1"]),
        ("2026-01-31T04:00:00-06:00", ["p1"]),
        ("2026-01-31T10:00:01Z", []),
    ],
    "moment_from": [("9999-12-30T12:00:00Z", ["p3"]), ("2026-01-31T10:00:00Z", ["p1", "p3"])],
    "moment_date_from": [("9999-12-30", ["p3"]), ("9999-12-31", []), ("0001-01-01", ["p1", "p2", "p3"])],
    "clock": [("10:30", ["p1"]), ("10:30:00", ["p1"]), ("10:30:00+02:00", ["p1"]), ("00:00", ["p3"])],
    "span": [("02:30", ["p1"]), ("2:30", ["p1"]), ("99999:59", ["p3"]), ("00:00", [])],
    "span_from": [("99999:59", ["p3"]), ("02:30", ["p1", "p3"])],
    "uid": [
        (str(UID_1), ["p1"]),
        (UID_1.hex, ["p1"]),
        (str(UID_1).upper(), ["p1"]),
        (str(UID_2), ["p3"]),
    ],
    "address": [
        ("192.168.0.1", ["p1"]),
        ("::1", ["p2"]),
        ("2001:db8::1", ["p3"]),
        ("2001:0DB8:0000:0000:0000:0000:0000:0001", ["p3"]),
    ],
    "address_v4": [("10.0.0.1", ["p1"]), ("10.0.0.2", ["p2"])],
    "kind": [("a", ["p1"]), ("b", ["p2"])],
    "grouped": [("x", ["p1"]), ("y", ["p3"]), ("z", ["p2"])],
    "rating": [("1", ["p1"]), ("01", ["p1"]), ("2", ["p2"])],
    "label": [("Rossi Mario", ["p1"]), ("rossi mario", []), ("Rossi", [])],
    "label_contains": [("rossi", ["p1"]), ("ROSSI M", ["p1"]), ("12", ["p3"])],
    "label_like": [("ROSSI*", ["p1"]), ("x*y", ["p3"]), ("x1%y", ["p3"]), ("x_y", [])],
    "note": [("FIRST", ["p1"])],
    "folder_name": [("docs", ["p1"])],
    "has_folder": [("1", ["p2", "p3", "p4"]), ("0", ["p1"])],
    "has_moment": [("1", ["p4"]), ("0", ["p1", "p2", "p3"])],
    "search": [("rossi", ["p1"]), ("12", ["p3", "p4"]), ("7", ["p3"]), ("first", ["p1"]), ("zzz", [])],
}


@override_settings(ROOT_URLCONF="tests.test_filters")
class MatchTests(ViewTestCase):
    def test_every_type_finds_its_rows(self):
        for param, cases in MATCHES.items():
            for value, names in cases:
                with self.subTest(param=param, value=value):
                    self.assertEqual(self.ids(**{param: value}), self.pks(*names))

    def test_relations(self):
        cases = [
            ("folder", str(self.folder.pk), ["p1"]),
            ("folder_id", str(self.folder.pk), ["p1"]),
            ("folder", "999999", []),
            ("small_ref", str(self.small_ref.pk), ["p1"]),
            ("uuid_ref", str(self.uuid_ref.pk), ["p1"]),
            ("uuid_ref", self.uuid_ref.pk.hex, ["p1"]),
            ("uuid_ref", str(uuid.uuid4()), []),
            ("parent", str(self.p1.pk), ["p2", "p3"]),
            ("parent", "999999", []),
            ("parent_ref", str(self.small_ref.pk), ["p2", "p3"]),
            ("pk", str(self.p1.pk), ["p1"]),
            ("id_from", str(self.p3.pk), ["p3", "p4"]),
            ("tag", str(self.tag_b.pk), ["p1"]),
            ("tag_name", "tag-b", ["p1"]),
        ]
        for param, value, names in cases:
            with self.subTest(param=param, value=value):
                self.assertEqual(self.ids(**{param: value}), self.pks(*names))

    def test_an_id_that_does_not_exist_is_an_empty_list_for_every_key(self):
        for param in ("folder", "folder_id", "small_ref", "parent", "pk", "tag"):
            with self.subTest(param=param):
                self.assertEqual(self.ids(**{param: "30000"}), [])

    def test_a_lookup_across_a_to_many_relation_can_repeat_the_row(self):
        # Nessun `distinct`: come in Django. p1 ha due tag che contengono "tag".
        self.assertEqual(self.ids(tag_name="tag"), self.pks("p1", "p1", "p2"))
        self.assertEqual(self.ids(tag_name="tag-b"), self.pks("p1"))

    def test_text_with_special_characters_in_icontains(self):
        rows = {
            "100% sure": Parcel.objects.create(label="100% sure"),
            "a_b": Parcel.objects.create(label="a_b"),
            "axb": Parcel.objects.create(label="axb"),
            "back\\slash": Parcel.objects.create(label="back\\slash"),
            "O'Brien": Parcel.objects.create(label="O'Brien"),
            "smile \U0001f600": Parcel.objects.create(label="smile \U0001f600"),
            "two  spaces": Parcel.objects.create(label="two  spaces"),
        }
        cases = {
            "%": ["100% sure"],
            "_": ["a_b"],
            "a_b": ["a_b"],
            "\\": ["back\\slash"],
            "k\\s": ["back\\slash"],
            "'": ["O'Brien"],
            "o'b": ["O'Brien"],
            "\U0001f600": ["smile \U0001f600"],
            "  ": ["two  spaces"],
            "0% s": ["100% sure"],
            "x'; DROP TABLE tests_parcel; --": [],
            "😀😀": [],
        }
        for text, names in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.ids(label_contains=text), sorted(rows[name].pk for name in names))
        self.assertEqual(self.ids(label_contains="axb"), [rows["axb"].pk])

    def test_text_lookups_take_the_text_on_any_type_of_field(self):
        # Il lookup di testo non converte: icontains su un intero, una data, un UUID cerca nel testo.
        queryset = Parcel.objects.all()
        cases = {
            "number__icontains": "12",
            "number__startswith": "2",
            "day__icontains": "2026-01",
            "flag__iexact": "a b",
            "amount__icontains": "a b %",
            "uid__icontains": "a b _",
            "address__icontains": "a b",
            "span__icontains": "zz\\",
            "clock__icontains": "'",
            "moment__icontains": "😀",
        }
        for lookup, text in cases.items():
            with self.subTest(lookup=lookup):
                found = apply_filter_map(queryset, {"x": text}, {"x": lookup})
                self.assertIsInstance(list(found), list)  # si esegue: nessun errore, qualunque sia il risultato
        found = apply_filter_map(queryset, {"x": "12"}, {"x": "number__icontains"})
        self.assertEqual(sorted(found.values_list("pk", flat=True)), self.pks("p4"))
        found = apply_filter_map(queryset, {"x": "2026-01"}, {"x": "day__icontains"})
        self.assertEqual(list(found.values_list("pk", flat=True)), self.pks("p1"))


# parametro -> valori che rispondono 400 sul parametro
INTEGER_JUNK = ["abc", "1.5", "1e3", "0x10", "--1", "1 2", "two", "1,5", "1/2", "NaN", "inf", "∞"]
REFUSED = {
    "flag": ["true", "false", "True", "TRUE", "2", "-1", "01", "00", " 1", "1 ", "yes", "on", "1.0", "٠", "١", "x"],
    "has_folder": ["true", "2", "-1", "yes", "01", "x"],
    "has_moment": ["false", "x"],
    "small": [*INTEGER_JUNK, "32768", "-32769", "99999999999999999999"],
    "positive_small": [*INTEGER_JUNK, "-1", "32768"],
    "number": [*INTEGER_JUNK, "2147483648", "-2147483649", "9223372036854775808"],
    "positive": [*INTEGER_JUNK, "-1", "2147483648"],
    "big": [*INTEGER_JUNK, str(MAX_BIG + 1), str(MIN_BIG - 1), "1" + "0" * 40],
    "positive_big": [*INTEGER_JUNK, "-1", str(MAX_BIG + 1)],
    "year": [*INTEGER_JUNK, "2147483648"],
    "moment_year": [*INTEGER_JUNK, "999", "9001", "0", "99999", "-1", "-2026", "2147483648"],
    "moment_iso_year": [*INTEGER_JUNK, "999", "9001", "0", "99999", "-1"],
    "day_year": [*INTEGER_JUNK, "999", "9001", "0", "99999", "-1"],
    "moment_month": [*INTEGER_JUNK, "2147483648"],
    "amount": [
        "abc",
        "1.234",
        "1.230",
        "1234567.89",
        "1e8",
        "1e400",
        "NaN",
        "nan",
        "sNaN",
        "Infinity",
        "-Infinity",
        "inf",
        "1,5",
        "1 2",
        "0x10",
    ],
    "ratio": ["abc", "NaN", "nan", "inf", "-inf", "Infinity", "-Infinity", "1e400", "-1e400", "1,5", "1 2"],
    "day": [
        "2026-02-30",
        "2025-02-29",
        "2026-1-5",
        "20260131",
        "2026-W05-1",
        "31/01/2026",
        "01/31/2026",
        "2026-01-31 ",
        " 2026-01-31",
        "2026-01-31\n",
        "2026-01-31T10:00:00",
        "0000-01-01",
        "10000-01-01",
        "2026-13-01",
        "2026-00-10",
        "٢٠٢٦-٠١-٣١",
        "abc",
    ],
    "day_from": ["2026-02-30", "31/01/2026", "abc"],
    "moment": [
        "abc",
        "2026-01-31T25:00:00",
        "2026-02-30T10:00:00Z",
        "31/01/2026 10:00",
        "2026-01-31T10:00:00+25:00",
        "0000-01-01T00:00:00Z",
        "10000-01-01T00:00:00Z",
        "10:00",
    ],
    "moment_from": ["abc", "2026-02-30T10:00:00Z"],
    "moment_date_from": ["2026-02-30", "31/01/2026", "2026-01-31T10:00:00", "abc"],
    "clock": ["25:00", "10:60", "abc", "10:30 PM", "10:30:61", "1030x"],
    "span": ["02:60", "-01:00", "+01:00", "abc", "100000:00", "02:30:00", "1.5", "2", " 02:30x", "٠٢:٣٠", "02:3"],
    "span_from": ["abc", "02:60"],
    "uid": ["abc", "1234", str(UID_1) + "0", str(UID_1)[:-1], "g" * 32, "12345678-1234-5678-1234-56781234567z"],
    "address": ["999.1.1.1", "abc", "1.2.3", "::g", "192.168.0.1/24", "1.2.3.4.5", "12345::"],
    "address_v4": ["::1", "2001:db8::1", "999.1.1.1", "abc", "::ffff:1.2.3.4x"],
    "kind": ["c", "A", "a ", " a", "ab", "draft", "0"],
    "grouped": ["Group", "w", "X", "x ", "xy"],
    "rating": ["3", "0", "-1", "abc", "1.5", "1e0", "2147483648", "9223372036854775808"],
    "folder": [*INTEGER_JUNK, str(MAX_BIG + 1), str(MIN_BIG - 1)],
    "folder_id": [*INTEGER_JUNK, str(MAX_BIG + 1)],
    "small_ref": [*INTEGER_JUNK, "32768", "-32769", str(MAX_BIG + 1)],
    "uuid_ref": ["abc", "1234", str(UID_1) + "0"],
    "parent": [*INTEGER_JUNK, str(MAX_BIG + 1)],
    "parent_ref": [*INTEGER_JUNK, "32768", "-32769"],
    "pk": [*INTEGER_JUNK, str(MAX_BIG + 1), str(MIN_BIG - 1)],
    "id_from": [*INTEGER_JUNK, str(MAX_BIG + 1)],
    "tag": [*INTEGER_JUNK, str(MAX_BIG + 1)],
    "search": [],
}


@override_settings(ROOT_URLCONF="tests.test_filters")
class RefusedTests(ViewTestCase):
    def test_a_value_that_does_not_convert_answers_400_on_the_parameter(self):
        for param, values in REFUSED.items():
            for value in values:
                with self.subTest(param=param, value=value):
                    self.refused(**{param: value})

    def test_a_decimal_text_is_not_an_integer(self):
        # `5.0` non è un intero scritto: il docstring ammette solo interi (DRF toglie in silenzio `.0`).
        for param in ("small", "number", "year", "moment_month", "folder", "pk"):
            for value in ("5.0", "5.00", "1.0", "1_0", "+5", "5\n", "٥"):
                with self.subTest(param=param, value=value):
                    self.refused(**{param: value})

    def test_the_boundary_values_are_valid(self):
        edges = {
            "small": ["32767", "-32768"],
            "positive_small": ["0", "32767"],
            "number": ["2147483647", "-2147483648"],
            "positive": ["0", "2147483647"],
            "big": [str(MAX_BIG), str(MIN_BIG)],
            "positive_big": ["0", str(MAX_BIG)],
            "folder": [str(MAX_BIG), str(MIN_BIG)],
            "small_ref": ["32767", "-32768"],
            "parent_ref": ["32767", "-32768"],
            "pk": [str(MAX_BIG), str(MIN_BIG)],
            "tag": [str(MAX_BIG), str(MIN_BIG)],
            "amount": ["999999.99", "-999999.99", "0", "0.1", "1e3"],
            "moment_year": [str(YEAR_MIN), str(YEAR_MAX)],
            "moment_iso_year": [str(YEAR_MIN), str(YEAR_MAX)],
            "day_year": [str(YEAR_MIN), str(YEAR_MAX)],
        }
        for param, values in edges.items():
            for value in values:
                with self.subTest(param=param, value=value):
                    self.assertEqual(self.get(**{param: value}).status_code, 200)

    def test_the_message_of_the_error_is_the_one_of_the_field(self):
        cases = {
            ("flag", "true"): "Enter 1 or 0.",
            ("has_folder", "yes"): "Enter 1 or 0.",
            ("kind", "c"): '"c" is not a valid choice.',
            ("rating", "3"): '"3" is not a valid choice.',
            ("number", "abc"): "A valid integer is required.",
            ("number", "2147483648"): "Ensure this value is less than or equal to 2147483647.",
            ("number", "-2147483649"): "Ensure this value is greater than or equal to -2147483648.",
            ("positive", "-1"): "Ensure this value is greater than or equal to 0.",
            ("moment_year", "9001"): "Ensure this value is less than or equal to 9000.",
            ("moment_year", "999"): "Ensure this value is greater than or equal to 1000.",
        }
        for (param, value), message in cases.items():
            with self.subTest(param=param, value=value):
                self.assertEqual(self.refused(**{param: value}), {param: [message]})

    def test_the_codes_of_the_errors(self):
        cases = {
            ("flag", "true"): "bool",
            ("kind", "c"): "choice",
            ("number", "abc"): "invalid",
            ("number", "2147483648"): "max_value",
            ("positive", "-1"): "min_value",
            ("day", "2026-02-30"): "invalid",
            ("amount", "NaN"): "invalid",
            ("amount", "1234567.89"): "max_digits",
            ("amount", "10000000"): "max_whole_digits",
            ("amount", "1.234"): "max_decimal_places",
            ("uid", "abc"): "invalid",
            ("address", "abc"): "invalid",
            ("span", "abc"): "format",
            ("span", "02:60"): "minutes",
        }
        for (param, value), code in cases.items():
            with self.subTest(param=param, value=value), self.assertRaises(ValidationError) as caught:
                apply_filter_map(Parcel.objects.all(), {param: value}, FILTER_MAP)
            self.assertEqual([error.code for error in caught.exception.detail[param]], [code])

    def test_a_null_character_is_refused_in_every_filter(self):
        for param in FILTER_MAP:
            for value in ("\x00", "1\x00", "\x00 ", "abc\x00def", "2026-01-31\x00"):
                with self.subTest(param=param, value=value):
                    body = self.refused(**{param: value})
                    self.assertIn("null", body[param][0].lower())

    def test_a_null_character_has_its_own_code(self):
        with self.assertRaises(ValidationError) as caught:
            apply_filter_map(Parcel.objects.all(), {"number": "1\x00"}, {"number": "number"})
        self.assertEqual(caught.exception.detail["number"][0].code, "null_characters_not_allowed")

    def test_the_decimal_places_of_the_field_count(self):
        # `amount` ha 8 cifre e 2 decimali: 6 cifre intere.
        self.assertEqual(self.get(amount="999999.99").status_code, 200)
        self.assertEqual(self.get(amount="1000000").status_code, 400)
        self.assertEqual(self.get(amount="0.001").status_code, 400)

    def test_an_integer_the_database_could_not_hold_is_a_400_and_never_a_500(self):
        for param in ("small", "positive_small", "number", "positive", "big", "positive_big", "folder", "small_ref"):
            for value in ("1" + "0" * 60, "-" + "9" * 60, "18446744073709551616"):
                with self.subTest(param=param, value=value):
                    self.assertEqual(self.get(**{param: value}).status_code, 400, (param, value))


@override_settings(ROOT_URLCONF="tests.test_filters")
class ZoneTests(ViewTestCase):
    """Dates and datetimes at the ends of the calendar, with the time zone ahead and behind of UTC."""

    # Etc/GMT-14 è UTC+14 e Etc/GMT+12 è UTC-12 (il segno dei nomi Etc è invertito): fissi, senza LMT.
    EAST, WEST = "Etc/GMT-14", "Etc/GMT+12"

    def status(self, zone, **params):
        with self.settings(TIME_ZONE=zone):
            return self.get(**params).status_code

    def test_years_of_the_transforms_work_in_every_zone(self):
        for zone in ("UTC", self.EAST, self.WEST, "Europe/Rome", "America/Los_Angeles"):
            for param in ("moment_year", "moment_iso_year", "day_year"):
                for value in (YEAR_MIN, YEAR_MAX, 2026):
                    with self.subTest(zone=zone, param=param, value=value):
                        self.assertEqual(self.status(zone, **{param: str(value)}), 200)

    def test_naive_datetime_at_the_ends_of_the_calendar(self):
        # naive = nel fuso corrente. Nel fuso a est 0001-01-01T00:00 è prima di UTC 0001-01-01: trabocca.
        cases = [
            ("UTC", "0001-01-01T00:00:00", 200),
            ("UTC", "9999-12-31T23:59:59", 200),
            (self.EAST, "0001-01-01T00:00:00", 400),
            (self.EAST, "0001-01-01T13:59:59", 400),
            (self.EAST, "0001-01-01T14:00:00", 200),
            (self.EAST, "9999-12-31T23:59:59", 200),
            (self.WEST, "0001-01-01T00:00:00", 200),
            (self.WEST, "9999-12-31T23:59:59", 400),
            (self.WEST, "9999-12-31T11:59:59", 200),
            (self.WEST, "9999-12-31T12:00:00", 400),
        ]
        for zone, text, status in cases:
            for param in ("moment", "moment_from"):
                with self.subTest(zone=zone, text=text, param=param):
                    self.assertEqual(self.status(zone, **{param: text}), status)

    def test_datetime_with_offset_at_the_ends_of_the_calendar(self):
        cases = [
            ("UTC", "0001-01-01T00:00:00Z", 200),
            ("UTC", "9999-12-31T23:59:59Z", 200),
            ("UTC", "0001-01-01T00:00:00+01:00", 400),
            ("UTC", "9999-12-31T23:59:59-01:00", 400),
            ("UTC", "0001-01-01T00:00:00-01:00", 200),
            (self.EAST, "0001-01-01T00:00:00Z", 200),
            (self.EAST, "9999-12-31T23:59:59Z", 400),
            (self.WEST, "0001-01-01T00:00:00Z", 400),
            (self.WEST, "9999-12-31T23:59:59Z", 200),
            # stesso offset del fuso: la conversione al fuso riesce, quella a UTC (che fa il database) no
            (self.EAST, "0001-01-01T00:00:00+14:00", 400),
            (self.EAST, "0001-01-01T14:00:00+14:00", 200),
            (self.WEST, "9999-12-31T23:59:59-12:00", 400),
            (self.WEST, "9999-12-31T11:59:59-12:00", 200),
        ]
        for zone, text, status in cases:
            for param in ("moment", "moment_from"):
                with self.subTest(zone=zone, text=text, param=param):
                    self.assertEqual(self.status(zone, **{param: text}), status)

    def test_naive_datetime_at_the_ends_in_the_zones_of_real_projects(self):
        cases = [
            ("Europe/Rome", "0001-01-01T00:00:00", 400),
            ("Europe/Rome", "0001-01-01", 400),
            ("Europe/Rome", "9999-12-31T23:59:59", 200),
            ("America/Chicago", "9999-12-31T23:59:59", 400),
            ("America/Chicago", "9999-12-31", 200),
            ("America/Chicago", "0001-01-01T00:00:00", 200),
        ]
        for zone, text, status in cases:
            with self.subTest(zone=zone, text=text):
                self.assertEqual(self.status(zone, moment=text), status)

    def test_the_error_of_an_overflow_is_on_the_parameter(self):
        with self.settings(TIME_ZONE=self.EAST):
            self.assertEqual(self.refused(moment="0001-01-01T00:00:00"), {"moment": ["Datetime value out of range."]})

    def test_a_naive_datetime_uses_the_current_time_zone(self):
        with self.settings(TIME_ZONE="Europe/Rome"):
            self.assertEqual(self.ids(moment="2026-01-31T11:00:00"), self.pks("p1"))
            self.assertEqual(self.ids(moment="2026-01-31T10:00:00"), [])
            self.assertEqual(self.ids(moment="2026-01-31T10:00:00Z"), self.pks("p1"))
        with self.settings(TIME_ZONE="America/Los_Angeles"):
            self.assertEqual(self.ids(moment="2026-01-31T02:00:00"), self.pks("p1"))

    def test_a_naive_time_that_the_zone_skips_or_repeats(self):
        # Europe/Rome nel 2026: il 29 marzo le 02:30 non esistono e valgono con lo scarto di prima (+01:00);
        # il 25 ottobre ci sono due volte e vale la prima (+02:00).
        cases = {
            "2026-03-29T02:30:00": datetime(2026, 3, 29, 1, 30, tzinfo=UTC),
            "2026-10-25T02:30:00": datetime(2026, 10, 25, 0, 30, tzinfo=UTC),
        }
        with self.settings(TIME_ZONE="Europe/Rome"):
            for text, moment in cases.items():
                with self.subTest(text=text):
                    row = Parcel.objects.create(label="edge", moment=moment)
                    self.assertEqual(self.ids(moment=text), [row.pk])

    def test_dates_at_the_ends_of_the_calendar_in_every_zone(self):
        for zone in ("UTC", self.EAST, self.WEST):
            for param in ("day", "day_from", "moment_date_from"):
                for text in ("0001-01-01", "9999-12-31", "0001-01-02", "9999-12-30"):
                    with self.subTest(zone=zone, param=param, text=text):
                        self.assertEqual(self.status(zone, **{param: text}), 200)

    def test_the_rows_at_the_ends_are_found_in_every_zone(self):
        for zone in ("UTC", self.EAST, self.WEST):
            with self.subTest(zone=zone), self.settings(TIME_ZONE=zone):
                self.assertEqual(self.ids(day="0001-01-01"), self.pks("p2"))
                self.assertEqual(self.ids(day="9999-12-31"), self.pks("p3"))
                self.assertEqual(self.ids(moment_from="9999-12-30T12:00:00Z"), self.pks("p3"))
                self.assertEqual(self.ids(moment_month="12"), self.pks("p3"))

    def test_year_of_a_datetime_in_a_zone_far_from_utc(self):
        # 2026-12-31T23:00Z è già 2027 a est e ancora 2026 a ovest.
        edge = Parcel.objects.create(label="edge", moment=datetime(2026, 12, 31, 23, 0, tzinfo=UTC))
        with self.settings(TIME_ZONE=self.EAST):
            self.assertEqual(self.ids(moment_year="2027"), [edge.pk])
        with self.settings(TIME_ZONE=self.WEST):
            self.assertEqual(self.ids(moment_year="2026"), sorted([self.p1.pk, edge.pk]))
            self.assertEqual(self.ids(moment_year="2027"), [])


@override_settings(ROOT_URLCONF="tests.test_filters")
class OrTests(ViewTestCase):
    """A tuple of lookups is an OR; the lookups that do not accept the value leave it."""

    def test_the_text_searches_the_name_and_the_number_alike(self):
        self.assertEqual(self.ids(search="rossi"), self.pks("p1"))  # il numero non lo accetta: resta il nome
        self.assertEqual(self.ids(search="12"), self.pks("p3", "p4"))  # il nome di p3 e il numero di p4
        self.assertEqual(self.ids(search="7"), self.pks("p3"))

    def test_no_field_accepts_the_value(self):
        for declared in (("number", "positive_small"), ["number", "positive_small"]):
            with self.subTest(declared=type(declared).__name__):
                with self.assertRaises(ValidationError) as caught:
                    apply_filter_map(Parcel.objects.all(), {"q": "abc"}, {"q": declared})
                self.assertEqual(list(caught.exception.detail), ["q"])
                self.assertEqual(caught.exception.detail["q"][0].code, "invalid")

    def test_the_fields_that_do_not_accept_the_value_leave_the_or(self):
        declared = {"q": ("number", "positive_small", "positive")}
        found = apply_filter_map(Parcel.objects.all(), {"q": "40000"}, declared)  # solo number e positive lo accettano
        self.assertEqual(list(found.values_list("pk", flat=True)), [])
        found = apply_filter_map(Parcel.objects.all(), {"q": "32767"}, declared)
        self.assertEqual(sorted(found.values_list("pk", flat=True)), self.pks("p1"))
        found = apply_filter_map(Parcel.objects.all(), {"q": "0"}, declared)
        self.assertEqual(sorted(found.values_list("pk", flat=True)), self.pks("p2"))

    def test_a_text_and_other_types(self):
        declared = {"q": ("label__icontains", "day", "flag", "uid")}
        cases = {
            "rossi": ["p1"],
            "2026-01-31": ["p1"],  # data, anche testo: label non contiene
            "1": ["p1", "p3"],  # flag=1 (p1) e label__icontains "1" (x12y)
            str(UID_2): ["p3"],
            "zzz": [],
        }
        for text, names in cases.items():
            with self.subTest(text=text):
                found = apply_filter_map(Parcel.objects.all(), {"q": text}, declared)
                self.assertEqual(sorted(found.values_list("pk", flat=True)), sorted(self.pks(*names)))

    def test_a_null_character_in_an_or_is_a_400(self):
        for text in ("\x00", "ro\x00ssi", "1\x00"):
            with self.subTest(text=text):
                self.assertEqual(self.refused(search=text)["search"][0], "Null characters are not allowed.")

    def test_the_first_error_is_the_one_answered(self):
        declared = {"q": ("flag", "number")}
        with self.assertRaises(ValidationError) as caught:
            apply_filter_map(Parcel.objects.all(), {"q": "x"}, declared)
        self.assertEqual(caught.exception.detail["q"][0].code, "bool")

    def test_a_lookup_that_fails_while_the_filter_is_built_leaves_the_or(self):
        class Boom(models.lookups.Exact):
            lookup_name = "boom"

            def get_prep_lookup(self):
                if self.rhs == "boom":
                    raise ValueError("boom")
                return super().get_prep_lookup()

        with register_lookup(models.CharField, Boom):
            declared = {"q": ("label__boom", "note__icontains")}
            Parcel.objects.create(label="x", note="a boom here")
            found = apply_filter_map(Parcel.objects.all(), {"q": "boom"}, declared)
            self.assertEqual(found.count(), 1)  # solo note: label__boom non regge il valore
            with self.assertRaises(ValidationError) as caught:
                apply_filter_map(Parcel.objects.all(), {"q": "boom"}, {"q": "label__boom"})
            self.assertEqual(caught.exception.detail["q"][0].code, "value")
            self.assertEqual(str(caught.exception.detail["q"][0]), "Enter a valid value.")
            with self.assertRaises(ValidationError):
                apply_filter_map(Parcel.objects.all(), {"q": "boom"}, {"q": ("label__boom", "label__boom")})

    def test_every_error_of_the_build_is_a_400_and_a_field_error_is_not(self):
        errors = {
            "value": ValueError("x"),
            "type": TypeError("x"),
            "overflow": OverflowError("x"),
            "django": DjangoValidationError("x"),
        }
        for name, error in errors.items():

            class Boom(models.lookups.Exact):
                lookup_name = "boom"

                def get_prep_lookup(self, error=error):
                    raise error

            with self.subTest(error=name), register_lookup(models.CharField, Boom):
                with self.assertRaises(ValidationError) as caught:
                    apply_filter_map(Parcel.objects.all(), {"q": "a"}, {"q": "label__boom"})
                self.assertEqual(list(caught.exception.detail), ["q"])

        class Wrong(models.lookups.Exact):
            lookup_name = "wrong"

            def get_prep_lookup(self):
                raise FieldError("a wrong declaration")

        with register_lookup(models.CharField, Wrong):
            with self.assertRaises(FieldError):
                apply_filter_map(Parcel.objects.all(), {"q": "a"}, {"q": "label__wrong"})


class DeclarationTests(ParcelData):
    """A wrong declaration is an ImproperlyConfigured at every request, never a 400."""

    WRONG = [
        "nope",
        "label__nope",
        "label__year",
        "number__year",
        "clock__year",
        "flag__date",
        "moment__time__year",
        "",
        5,
        None,
        ("label", ["label"]),
        "label____exact",
        "__label",
        "label__",
        "label___exact",
        "label__regex",
        "label__iregex",
        "number__in",
        "number__range",
        "tags__in",
        "folder__in",
        "tags__name__regex",
        "tags__name__iregex",
        "day__range",
        "folder__nope",
        "folder__name__nope",
        "pk__nope",
        "tags__nope",
        "parcels",
        "number__ilike",
        "day__ilike",
        "folder__ilike",
        "tag_count__year",
        "bad",
        "label__upper__nope",
        "label__exact__nope",
    ]

    def queryset(self):
        # `bad` mescola un testo e un intero: Django non sa che tipo dargli.
        return Parcel.objects.annotate(tag_count=Count("tags"), bad=Func(F("label"), F("number"), function="COALESCE"))

    def test_the_declaration_is_resolved_with_and_without_the_parameter(self):
        for lookup in self.WRONG:
            for params in ({}, {"x": ""}, {"x": "1"}, {"x": "abc"}, {"x": "\x00"}):
                with self.subTest(lookup=lookup, params=params):
                    with self.assertRaises(ImproperlyConfigured) as caught:
                        apply_filter_map(self.queryset(), params, {"x": lookup})
                    self.assertNotIsInstance(caught.exception, ValidationError)

    def test_contains_on_a_json_field_is_refused(self):
        # Lì `contains` è il contenimento: con un testo SQLite e PostgreSQL darebbero un errore nella query.
        for params in ({}, {"x": "abc"}):
            with self.subTest(params=params), self.assertRaises(ImproperlyConfigured):
                apply_filter_map(Document.objects.all(), params, {"x": "extra__contains"})

    def test_a_generic_foreign_key_is_refused(self):
        class Note(models.Model):
            content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE, related_name="+")
            object_id = models.PositiveIntegerField()
            target = GenericForeignKey("content_type", "object_id")

            class Meta:
                app_label = "tests"

            def __str__(self):
                return str(self.object_id)

        # Il modello è solo di questo test: via dal registro, o i test successivi lo vedrebbero.
        self.addCleanup(apps.clear_cache)
        self.addCleanup(apps.all_models["tests"].pop, "note")
        with self.assertRaises(ImproperlyConfigured):
            apply_filter_map(Note.objects.all(), {}, {"x": "target"})

    def test_the_message_names_the_parameter_the_lookup_and_the_model(self):
        for lookup in ("nope", "label__regex", "number__ilike", "folder__nope"):
            with self.subTest(lookup=lookup):
                with self.assertRaises(ImproperlyConfigured) as caught:
                    apply_filter_map(Parcel.objects.all(), {}, {"param_x": lookup})
                message = str(caught.exception)
                self.assertIn("filter_map['param_x']", message)
                self.assertIn(repr(lookup), message)
                self.assertIn("tests.Parcel", message)

    def test_the_refused_lookups_say_why(self):
        for lookup, reason in {
            "label__regex": "regular expression",
            "label__iregex": "regular expression",
            "number__in": "list of values",
            "number__range": "range",
        }.items():
            with self.subTest(lookup=lookup):
                with self.assertRaises(ImproperlyConfigured) as caught:
                    apply_filter_map(Parcel.objects.all(), {"x": "1"}, {"x": lookup})
                self.assertIn("refused", str(caught.exception))
                self.assertIn(reason, str(caught.exception))

    def test_no_lookup_at_all(self):
        for declared in ((), []):
            with self.subTest(declared=declared):
                with self.assertRaises(ImproperlyConfigured) as caught:
                    apply_filter_map(Parcel.objects.all(), {}, {"x": declared})
                self.assertIn("has no lookup", str(caught.exception))

    def test_a_wrong_lookup_in_a_tuple_spoils_the_whole_declaration(self):
        with self.assertRaises(ImproperlyConfigured):
            apply_filter_map(Parcel.objects.all(), {"x": "1"}, {"x": ("label__icontains", "nope")})
        with self.assertRaises(ImproperlyConfigured):
            apply_filter_map(Parcel.objects.all(), {"x": "1"}, {"x": ("label__icontains", "label__regex")})

    def test_a_wrong_declaration_of_another_parameter_is_seen_even_if_it_comes_last(self):
        with self.assertRaises(ImproperlyConfigured):
            apply_filter_map(Parcel.objects.all(), {"label": "a"}, {"label": "label", "other": "nope"})

    def test_the_right_declarations_are_not_refused(self):
        right = [
            "label",
            "label__exact",
            "label__iexact",
            "label__icontains",
            "label__ilike",
            ["label"],
            ("label", "label__icontains"),
            "number",
            "number__gte",
            "number__lt",
            "moment__year",
            "moment__year__gte",
            "moment__date",
            "moment__date__gte",
            "moment__date__year",
            "moment__iso_year",
            "moment__month",
            "moment__isnull",
            "folder",
            "folder_id",
            "folder__id",
            "folder__pk",
            "folder__name",
            "folder__isnull",
            "parent__parent__label",
            "parent__small_ref",
            "parent__small_ref__name__icontains",
            "tags",
            "tags__name",
            "tags__isnull",
            "pk",
            "id",
            "pk__gte",
            "tag_count",
            "tag_count__gte",
        ]
        queryset = Parcel.objects.annotate(tag_count=Count("tags"))
        for lookup in right:
            with self.subTest(lookup=lookup):
                found = apply_filter_map(queryset, {}, {"x": lookup})
                self.assertGreaterEqual(len(list(found.values_list("pk", flat=True))), 0)

    def test_the_default_filter_map_is_empty(self):
        self.assertEqual(FilterMapMixin.filter_map, {})
        self.assertEqual(apply_filter_map(Parcel.objects.all(), {"label": "x"}, {}).count(), 4)

    def test_a_dict_and_a_querydict_are_both_taken(self):
        mapped = {"number": "number"}
        self.assertEqual(apply_filter_map(Parcel.objects.all(), {"number": "12"}, mapped).count(), 1)
        self.assertEqual(apply_filter_map(Parcel.objects.all(), QueryDict("number=12"), mapped).count(), 1)
        self.assertEqual(apply_filter_map(Parcel.objects.all(), QueryDict("number=7&number=12"), mapped).count(), 1)
        self.assertEqual(apply_filter_map(Parcel.objects.all(), {"number": 12}, mapped).count(), 1)  # non testo
        with self.assertRaises(ValidationError):
            apply_filter_map(Parcel.objects.all(), {"number": 1.5}, mapped)

    def test_building_the_filter_runs_no_query(self):
        with self.assertNumQueries(0):
            apply_filter_map(Parcel.objects.all(), {"number": "12", "tag": "1", "search": "x"}, FILTER_MAP)
            apply_filter_map(Parcel.objects.all(), {}, FILTER_MAP)

    def test_the_filter_map_is_not_changed(self):
        before = dict(FILTER_MAP)
        apply_filter_map(Parcel.objects.all(), {"number": "12"}, FILTER_MAP)
        self.assertEqual(FILTER_MAP, before)


@override_settings(ROOT_URLCONF="tests.test_filters")
class WrongDeclarationOnAViewTests(ViewTestCase):
    """Seen from the view: a 500 (the exception), with and without the parameter, never a 400."""

    def test_the_view_answers_500_and_not_400(self):
        for lookup in ("nope", "label__regex", "number__in", "number__ilike", "", "label___"):
            for params in ({}, {"x": "1"}, {"x": "abc"}, {"x": "\x00"}):
                with self.subTest(lookup=lookup, params=params):
                    with patch.object(ParcelView, "filter_map", {"x": lookup}):
                        response = self.get(**params)
                    self.assertEqual(response.status_code, 500)

    def test_the_exception_reaches_the_caller(self):
        client = APIClient()  # raise_request_exception=True
        with patch.object(ParcelView, "filter_map", {"x": "nope"}):
            with self.assertRaises(ImproperlyConfigured):
                client.get("/parcels/")

    def test_the_detail_too(self):
        with patch.object(ParcelView, "filter_map", {"x": "nope"}):
            self.assertEqual(self.api.get(f"/parcels/{self.p1.pk}/").status_code, 500)


@override_settings(ROOT_URLCONF="tests.test_filters")
class AnnotationTests(ViewTestCase):
    url = "/annotated/"

    def test_a_count(self):
        self.assertEqual(self.ids(tag_count="2"), self.pks("p1"))
        self.assertEqual(self.ids(tag_count="1"), self.pks("p2"))
        self.assertEqual(self.ids(tag_count="0"), self.pks("p3", "p4"))
        self.assertEqual(self.ids(tags_from="1"), self.pks("p1", "p2"))

    def test_the_type_of_the_annotation_converts_the_value(self):
        for param, values in {
            "tag_count": ["abc", "1.5", "2147483648", "-2147483649", "NaN"],
            "tags_from": ["abc", "2147483648"],
            "double_over": ["abc", "NaN", "Infinity", "12345678901.00", "1.234", "1e400"],
        }.items():
            for value in values:
                with self.subTest(param=param, value=value):
                    self.refused(**{param: value})

    def test_a_text_expression(self):
        # Niente maiuscole/minuscole qui: `startswith` ne tiene conto su PostgreSQL ma non su SQLite.
        self.assertEqual(self.ids(shout="ROSSI"), self.pks("p1"))
        self.assertEqual(self.ids(shout="BIANCHI"), self.pks("p2"))
        self.assertEqual(self.ids(shout="ZZZ"), [])

    def test_a_decimal_expression(self):
        self.assertEqual(self.ids(double_over="100"), self.pks("p1"))
        self.assertEqual(self.ids(double_over="246913.55"), self.pks("p1"))
        self.assertEqual(self.ids(double_over="246913.57"), [])
        self.assertEqual(self.ids(double_over="-1"), self.pks("p1", "p2"))

    def test_annotations_come_before_the_fields_of_the_model(self):
        # Il nome dell'annotazione è quello che il queryset espone.
        queryset = Parcel.objects.annotate(tag_count=Count("tags"))
        found = apply_filter_map(queryset, {"x": "2"}, {"x": "tag_count"})
        self.assertEqual(list(found.values_list("pk", flat=True)), self.pks("p1"))


class RelationTests(ParcelData):
    """The filters on the other side of a relation: reverse foreign keys, many to many and other pk types."""

    def setUp(self):
        self.second = Parcel.objects.create(label="Rossi Anna", folder=self.folder)
        self.other_folder = Folder.objects.create(name="Empty")

    def folders(self, params, declared):
        found = apply_filter_map(Folder.objects.order_by("pk"), params, declared)
        return list(found.values_list("pk", flat=True))

    def test_a_reverse_foreign_key(self):
        declared = {"parcel": "parcels", "label": "parcels__label__icontains", "none": "parcels__isnull"}
        self.assertEqual(self.folders({"parcel": str(self.p1.pk)}, declared), [self.folder.pk])
        self.assertEqual(self.folders({"parcel": "999999"}, declared), [])
        self.assertEqual(self.folders({"none": "1"}, declared), [self.other_folder.pk])
        self.assertEqual(self.folders({"label": "anna"}, declared), [self.folder.pk])

    def test_a_reverse_lookup_can_repeat_the_row(self):
        declared = {"label": "parcels__label__icontains"}
        self.assertEqual(self.folders({"label": "rossi"}, declared), [self.folder.pk, self.folder.pk])

    def test_a_reverse_foreign_key_is_converted_as_the_pk_of_the_other_side(self):
        declared = {"parcel": "parcels"}
        for value in ("abc", "1.5", str(MAX_BIG + 1), str(MIN_BIG - 1)):
            with self.subTest(value=value), self.assertRaises(ValidationError) as caught:
                self.folders({"parcel": value}, declared)
            self.assertEqual(list(caught.exception.detail), ["parcel"])
        self.assertEqual(self.folders({"parcel": str(MAX_BIG)}, declared), [])

    def test_the_other_side_of_a_many_to_many(self):
        declared = {"parcel": "parcels", "label": "parcels__label__ilike"}
        found = apply_filter_map(Tag.objects.order_by("pk"), {"parcel": str(self.p2.pk)}, declared)
        self.assertEqual(list(found.values_list("pk", flat=True)), [self.tag_a.pk])
        found = apply_filter_map(Tag.objects.order_by("pk"), {"label": "ROSSI M*"}, declared)
        self.assertEqual(list(found.values_list("pk", flat=True)), [self.tag_a.pk, self.tag_b.pk])
        with self.assertRaises(ValidationError):
            apply_filter_map(Tag.objects.all(), {"parcel": "x"}, declared)

    def test_a_foreign_key_to_a_model_with_a_narrow_key(self):
        declared = {"ref": "small_ref", "name": "small_ref__name__icontains"}
        for value in ("32768", "-32769", "abc", str(MAX_BIG)):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                list(apply_filter_map(Parcel.objects.all(), {"ref": value}, declared))
        for value in ("32767", "-32768", "1"):
            with self.subTest(value=value):
                list(apply_filter_map(Parcel.objects.all(), {"ref": value}, declared))
        found = apply_filter_map(Parcel.objects.all(), {"name": "SMA"}, declared)
        self.assertEqual(list(found.values_list("pk", flat=True)), [self.p1.pk])

    def test_a_foreign_key_to_the_default_user_model_has_a_32_bit_key(self):
        declared = {"author": "created_by"}
        with self.assertRaises(ValidationError):
            list(apply_filter_map(Document.objects.all(), {"author": "2147483648"}, declared))
        self.assertEqual(list(apply_filter_map(Document.objects.all(), {"author": "2147483647"}, declared)), [])
        self.assertEqual(list(apply_filter_map(Document.objects.all(), {"author": "-2147483648"}, declared)), [])

    def test_a_foreign_key_to_a_uuid(self):
        declared = {"ref": "uuid_ref"}
        with self.assertRaises(ValidationError):
            list(apply_filter_map(Parcel.objects.all(), {"ref": "12"}, declared))
        found = apply_filter_map(Parcel.objects.all(), {"ref": str(self.uuid_ref.pk)}, declared)
        self.assertEqual(list(found.values_list("pk", flat=True)), [self.p1.pk])

    def test_a_many_to_many_with_a_wide_range_of_values(self):
        declared = {"tag": "tags", "name": "tags__name", "n": "tags__isnull"}
        found = apply_filter_map(Parcel.objects.all(), {"tag": str(self.tag_b.pk)}, declared)
        self.assertEqual(list(found.values_list("pk", flat=True)), [self.p1.pk])
        found = apply_filter_map(Parcel.objects.order_by("pk"), {"n": "1"}, declared)
        self.assertEqual(list(found.values_list("pk", flat=True)), [self.p3.pk, self.p4.pk, self.second.pk])
        found = apply_filter_map(Parcel.objects.all(), {"name": "tag-b"}, declared)
        self.assertEqual(list(found.values_list("pk", flat=True)), [self.p1.pk])


class OtherFieldTests(ParcelData):
    """Fields that have no conversion of their own: the text goes through as it is."""

    def test_the_key_of_a_json_field(self):
        match = Document.objects.create(title="a", extra={"kind": "a", "size": 3})
        Document.objects.create(title="b", extra={"kind": "b"})
        declared = {"kind": "extra__kind", "has": "extra__has_key"}
        found = apply_filter_map(Document.objects.all(), {"kind": "a"}, declared)
        self.assertEqual(list(found.values_list("pk", flat=True)), [match.pk])
        found = apply_filter_map(Document.objects.all(), {"has": "size"}, declared)
        self.assertEqual(list(found.values_list("pk", flat=True)), [match.pk])

    def test_a_file_field(self):
        match = Document.objects.create(title="a", attachment="docs/a.pdf")
        Document.objects.create(title="b")
        declared = {"file": "attachment", "like": "attachment__icontains"}
        for param, value in (("file", "docs/a.pdf"), ("like", "A.PDF")):
            with self.subTest(param=param):
                found = apply_filter_map(Document.objects.all(), {param: value}, declared)
                self.assertEqual(list(found.values_list("pk", flat=True)), [match.pk])
        # `ilike` è dei campi di testo: un campo file non ce l'ha.
        with self.assertRaises(ImproperlyConfigured):
            apply_filter_map(Document.objects.all(), {}, {"name": "attachment__ilike"})

    def test_a_model_with_a_uuid_key(self):
        declared = {"id": "pk", "name": "name__icontains"}
        found = apply_filter_map(UuidRef.objects.all(), {"id": str(self.uuid_ref.pk)}, declared)
        self.assertEqual(list(found.values_list("pk", flat=True)), [self.uuid_ref.pk])
        with self.assertRaises(ValidationError):
            apply_filter_map(UuidRef.objects.all(), {"id": "12"}, declared)

    def test_a_model_with_a_narrow_key(self):
        declared = {"id": "pk"}
        found = apply_filter_map(SmallRef.objects.all(), {"id": str(self.small_ref.pk)}, declared)
        self.assertEqual(list(found.values_list("pk", flat=True)), [self.small_ref.pk])
        for value in ("32768", "-32769"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                apply_filter_map(SmallRef.objects.all(), {"id": value}, declared)

    def test_a_time_transform(self):
        declared = {"from": "moment__time__gte", "hour": "moment__hour"}
        with self.settings(TIME_ZONE="UTC"):
            found = apply_filter_map(Parcel.objects.all(), {"from": "10:00"}, declared)
            self.assertEqual(sorted(found.values_list("pk", flat=True)), sorted([self.p1.pk, self.p2.pk, self.p3.pk]))
            found = apply_filter_map(Parcel.objects.all(), {"from": "10:30"}, declared)
            self.assertEqual(sorted(found.values_list("pk", flat=True)), sorted([self.p2.pk, self.p3.pk]))
            found = apply_filter_map(Parcel.objects.all(), {"hour": "10"}, declared)
            self.assertEqual(list(found.values_list("pk", flat=True)), [self.p1.pk])
        with self.assertRaises(ValidationError):
            apply_filter_map(Parcel.objects.all(), {"from": "25:00"}, declared)


@override_settings(ROOT_URLCONF="tests.test_filters")
class ItalianTests(ViewTestCase):
    """The texts of the filters live in the catalog of fmc_django.system.log, in the projects too."""

    def check(self):
        cases = [
            ({"flag": "true"}, "Inserisci 1 o 0."),
            ({"has_folder": "2"}, "Inserisci 1 o 0."),
            ({"kind": "c"}, '"c" non è una scelta valida.'),
            ({"rating": "9"}, '"9" non è una scelta valida.'),
        ]
        for params, message in cases:
            with self.subTest(params=params), override("it"):
                response = self.get(**params)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json(), {next(iter(params)): [message]})

    def test_italian(self):
        self.check()

    def test_italian_without_fmc_django_in_installed_apps(self):
        apps = [app for app in settings.INSTALLED_APPS if app != "fmc_django"]
        # LOCALE_PATHS dice a Django di ricostruire i cataloghi: da solo INSTALLED_APPS non li invalida.
        with self.settings(INSTALLED_APPS=apps, LOCALE_PATHS=[]):
            self.assertNotIn("fmc_django", settings.INSTALLED_APPS)
            self.check()

    def test_italian_text_of_a_value_the_filter_cannot_build(self):
        class Boom(models.lookups.Exact):
            lookup_name = "boom"

            def get_prep_lookup(self):
                raise ValueError("boom")

        with register_lookup(models.CharField, Boom), override("it"):
            with self.assertRaises(ValidationError) as caught:
                apply_filter_map(Parcel.objects.all(), {"q": "a"}, {"q": "label__boom"})
            self.assertEqual(str(caught.exception.detail["q"][0]), "Inserisci un valore valido.")

    def test_english_is_the_source(self):
        with override("en"):
            self.assertEqual(self.get(flag="true").json(), {"flag": ["Enter 1 or 0."]})
