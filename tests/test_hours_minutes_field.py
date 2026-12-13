"""HoursMinutesField (common.serializers): a model DurationField as text HH:MM in and out (D48)."""

from datetime import timedelta
from types import SimpleNamespace

from django.conf import settings
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import path
from django.utils.translation import override
from rest_framework import serializers, viewsets
from rest_framework.test import APIClient

from fmc_django.common.durations import DurationParseError
from fmc_django.common.serializers import HoursMinutesField
from tests.models import Parcel

SECONDS = timedelta(hours=1, minutes=19, seconds=48)  # mostrata come 01:20


def validate(field, data=None, **serializer_kwargs):
    """The serializer after is_valid() on {"span": data}; a missing key when data is the string 'MISSING'."""

    class Plain(serializers.Serializer):
        span = field

    payload = {} if data == "MISSING" else {"span": data}
    serializer = Plain(data=payload, **serializer_kwargs)
    serializer.is_valid()
    return serializer


def code_of(serializer):
    return serializer.errors["span"][0].code


class ParcelSerializer(serializers.ModelSerializer):
    span = HoursMinutesField(
        required=False, allow_null=True, max_value=timedelta(hours=100), label="Duration", help_text="HH:MM"
    )

    class Meta:
        model = Parcel
        fields = ["id", "label", "span"]


class DefaultSpanSerializer(serializers.ModelSerializer):
    span = HoursMinutesField(required=False, default="00:00")

    class Meta:
        model = Parcel
        fields = ["id", "span"]


class RenamedSpanSerializer(serializers.ModelSerializer):
    duration = HoursMinutesField(source="span")

    class Meta:
        model = Parcel
        fields = ["id", "duration"]


class ParcelViewSet(viewsets.ModelViewSet):
    authentication_classes = []
    permission_classes = []
    pagination_class = None
    queryset = Parcel.objects.order_by("pk")
    serializer_class = ParcelSerializer


class DefaultSpanViewSet(ParcelViewSet):
    serializer_class = DefaultSpanSerializer


class RenamedSpanViewSet(ParcelViewSet):
    serializer_class = RenamedSpanSerializer


def routes(prefix, view):
    return [
        path(f"{prefix}/", view.as_view({"get": "list", "post": "create"})),
        path(f"{prefix}/<int:pk>/", view.as_view({"get": "retrieve", "patch": "partial_update", "put": "update"})),
    ]


urlpatterns = [
    *routes("parcels", ParcelViewSet),
    *routes("defaults", DefaultSpanViewSet),
    *routes("renamed", RenamedSpanViewSet),
]


class DeclarationTests(SimpleTestCase):
    def test_is_a_char_field(self):
        self.assertIsInstance(HoursMinutesField(), serializers.CharField)

    def test_length_and_blank_options_are_refused(self):
        for kwargs in ({"max_length": 5}, {"min_length": 1}, {"allow_blank": True}, {"allow_blank": False}):
            with self.subTest(kwargs=kwargs), self.assertRaises(TypeError):
                HoursMinutesField(**kwargs)

    def test_limits_must_be_timedeltas(self):
        for name in ("min_value", "max_value"):
            for wrong in (5, 1.5, "01:00", True):
                with self.subTest(name=name, wrong=wrong), self.assertRaises(TypeError):
                    HoursMinutesField(**{name: wrong})
        HoursMinutesField(min_value=timedelta(0), max_value=timedelta(hours=1))
        HoursMinutesField(min_value=None, max_value=None)

    def test_a_wrong_text_default_is_seen_at_once(self):
        for wrong in ("9:99", "abc", "-01:00", ""):
            with self.subTest(default=wrong), self.assertRaises(DurationParseError):
                HoursMinutesField(default=wrong)

    def test_default_text_is_converted_by_get_default_and_stays_text(self):
        field = HoursMinutesField(default="02:30")
        self.assertEqual(field.default, "02:30")
        self.assertEqual(field.get_default(), timedelta(hours=2, minutes=30))
        self.assertEqual(HoursMinutesField(default=timedelta(hours=1)).get_default(), timedelta(hours=1))
        self.assertIsNone(HoursMinutesField(default=None, allow_null=True).get_default())


class ParsingTests(SimpleTestCase):
    def test_valid_texts_become_timedeltas(self):
        cases = {
            "02:30": timedelta(hours=2, minutes=30),
            "2:30": timedelta(hours=2, minutes=30),
            "00:00": timedelta(0),
            "125:30": timedelta(hours=125, minutes=30),
            "99999:59": timedelta(hours=99999, minutes=59),
            " 02:30 ": timedelta(hours=2, minutes=30),
            "02:30\n": timedelta(hours=2, minutes=30),  # lo spazio finale lo toglie il CharField
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                serializer = validate(HoursMinutesField(), text)
                self.assertTrue(serializer.is_valid(), serializer.errors)
                self.assertEqual(serializer.validated_data["span"], expected)

    def test_wrong_texts_are_refused_with_their_code(self):
        cases = {
            "02:60": "minutes",
            "00:99": "minutes",
            "-02:30": "format",
            "+02:30": "format",
            "-00:00": "format",
            "abc": "format",
            "02:30:00": "format",
            "2.5": "format",
            "100000:00": "format",
            "٠٢:٣٠": "format",
            "02:٣٠": "format",
            "02 :30": "format",
            "": "blank",
            "   ": "blank",
        }
        for text, code in cases.items():
            with self.subTest(text=text):
                serializer = validate(HoursMinutesField(), text)
                self.assertFalse(serializer.is_valid())
                self.assertEqual(code_of(serializer), code)

    def test_numbers_booleans_lists_and_objects_are_refused(self):
        for value in (150, 0, 2.5, True, False, ["02:30"], ["02:30", "01:00"], {"hours": 2}, [], {}):
            with self.subTest(value=value):
                serializer = validate(HoursMinutesField(), value)
                self.assertFalse(serializer.is_valid())
                self.assertEqual(code_of(serializer), "format")

    def test_null_and_missing(self):
        self.assertEqual(code_of(validate(HoursMinutesField(), None)), "null")
        self.assertEqual(code_of(validate(HoursMinutesField(), "MISSING")), "required")
        serializer = validate(HoursMinutesField(required=False), "MISSING")
        self.assertTrue(serializer.is_valid())
        self.assertEqual(serializer.validated_data, {})

    def test_allow_null_takes_null_and_empty_text(self):
        for value in (None, "", "   "):
            with self.subTest(value=value):
                serializer = validate(HoursMinutesField(allow_null=True), value)
                self.assertTrue(serializer.is_valid(), serializer.errors)
                self.assertIsNone(serializer.validated_data["span"])

    def test_without_trimming_the_spaces_are_an_error(self):
        field_kwargs = {"trim_whitespace": False}
        for text in (" 02:30", "02:30 ", "02:30\n", "  "):
            with self.subTest(text=text):
                serializer = validate(HoursMinutesField(allow_null=True, **field_kwargs), text)
                self.assertFalse(serializer.is_valid())
                self.assertEqual(code_of(serializer), "format")
        self.assertTrue(validate(HoursMinutesField(**field_kwargs), "02:30").is_valid())

    def test_default_is_used_when_the_key_is_missing(self):
        serializer = validate(HoursMinutesField(required=False, default="01:30"), "MISSING")
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data["span"], timedelta(hours=1, minutes=30))

    def test_default_is_not_used_in_a_partial_update(self):
        serializer = validate(HoursMinutesField(required=False, default="01:30"), "MISSING", partial=True)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data, {})


class LimitTests(SimpleTestCase):
    def test_max_value(self):
        field_kwargs = {"max_value": timedelta(hours=24)}
        for text, ok in {"24:00": True, "23:59": True, "24:01": False, "100:00": False}.items():
            with self.subTest(text=text):
                serializer = validate(HoursMinutesField(**field_kwargs), text)
                self.assertEqual(serializer.is_valid(), ok)
                if not ok:
                    self.assertEqual(code_of(serializer), "max_value")
                    self.assertEqual(
                        str(serializer.errors["span"][0]), "Ensure this duration is not longer than 24:00."
                    )

    def test_min_value(self):
        field_kwargs = {"min_value": timedelta(minutes=30)}
        for text, ok in {"00:30": True, "01:00": True, "00:29": False, "00:00": False}.items():
            with self.subTest(text=text):
                serializer = validate(HoursMinutesField(**field_kwargs), text)
                self.assertEqual(serializer.is_valid(), ok)
                if not ok:
                    self.assertEqual(code_of(serializer), "min_value")
                    self.assertEqual(
                        str(serializer.errors["span"][0]), "Ensure this duration is not shorter than 00:30."
                    )

    def test_zero_is_a_limit_like_any_other(self):
        field = HoursMinutesField(min_value=timedelta(0))
        self.assertTrue(validate(field, "00:00").is_valid())
        self.assertEqual(code_of(validate(HoursMinutesField(min_value=timedelta(minutes=1)), "00:00")), "min_value")

    def test_a_negative_limit_is_written_with_its_sign(self):
        serializer = validate(HoursMinutesField(max_value=timedelta(hours=-2)), "00:00")
        self.assertEqual(str(serializer.errors["span"][0]), "Ensure this duration is not longer than -02:00.")

    def test_the_format_error_comes_before_the_limits(self):
        serializer = validate(HoursMinutesField(max_value=timedelta(hours=1)), "abc")
        self.assertEqual(code_of(serializer), "format")


class RepresentationTests(SimpleTestCase):
    def test_to_representation(self):
        field = HoursMinutesField()
        cases = {
            timedelta(hours=2, minutes=30): "02:30",
            timedelta(hours=125, minutes=30): "125:30",
            timedelta(minutes=-90): "-01:30",
            SECONDS: "01:20",
            timedelta(seconds=-29): "00:00",
            timedelta(seconds=30): "00:01",
            timedelta(0): "00:00",
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(field.to_representation(value), expected)

    def test_null_stays_null(self):
        class Plain(serializers.Serializer):
            span = HoursMinutesField(allow_null=True)

        self.assertEqual(Plain(SimpleNamespace(span=None)).data, {"span": None})
        self.assertEqual(Plain(SimpleNamespace(span=SECONDS)).data, {"span": "01:20"})

    def test_a_read_only_field_shows_and_ignores_the_input(self):
        class Plain(serializers.Serializer):
            span = HoursMinutesField(read_only=True)

        self.assertEqual(Plain(SimpleNamespace(span=timedelta(hours=3))).data, {"span": "03:00"})
        serializer = Plain(data={"span": "99:00"})
        self.assertTrue(serializer.is_valid())
        self.assertEqual(serializer.validated_data, {})


class SavedValueTests(SimpleTestCase):
    """A saved value with seconds is kept when the text sent is the one shown for it."""

    def update(self, stored, text, field=None, **field_kwargs):
        class Plain(serializers.Serializer):
            span = field or HoursMinutesField(**field_kwargs)

        serializer = Plain(SimpleNamespace(span=stored), data={"span": text}, partial=True)
        serializer.is_valid()
        return serializer

    def test_the_shown_text_keeps_the_seconds(self):
        serializer = self.update(SECONDS, "01:20")
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data["span"], SECONDS)

    def test_the_shown_text_with_spaces_keeps_the_seconds(self):
        self.assertEqual(self.update(SECONDS, " 01:20 ").validated_data["span"], SECONDS)

    def test_another_text_replaces_the_value_and_drops_the_seconds(self):
        for text, expected in {
            "01:19": timedelta(hours=1, minutes=19),
            "01:21": timedelta(hours=1, minutes=21),
        }.items():
            with self.subTest(text=text):
                self.assertEqual(self.update(SECONDS, text).validated_data["span"], expected)

    def test_a_saved_value_longer_than_the_accepted_texts(self):
        # 100000 ore non si possono scrivere a mano (5 cifre), ma chi le ha già salvate può risalvare il record.
        stored = timedelta(hours=100_000, seconds=5)
        self.assertEqual(self.update(stored, "100000:00").validated_data["span"], stored)

    def test_microseconds_are_kept_too(self):
        stored = timedelta(hours=2, minutes=29, seconds=40, microseconds=123_456)
        self.assertEqual(self.update(stored, "02:30").validated_data["span"], stored)

    def test_a_negative_value(self):
        stored = timedelta(minutes=-90, seconds=-10)
        self.assertEqual(self.update(stored, "-01:30").validated_data["span"], stored)
        serializer = self.update(stored, "-01:31")
        self.assertFalse(serializer.is_valid())
        self.assertEqual(code_of(serializer), "format")

    def test_a_value_that_shows_as_zero_never_as_minus_zero(self):
        stored = timedelta(seconds=-10)
        self.assertEqual(self.update(stored, "00:00").validated_data["span"], stored)
        self.assertEqual(code_of(self.update(stored, "-00:00")), "format")

    def test_the_limits_count_for_what_is_shown(self):
        stored = timedelta(hours=1, minutes=20, seconds=29)  # mostrata 01:20
        self.assertEqual(
            self.update(stored, "01:20", max_value=timedelta(hours=1, minutes=20)).validated_data["span"], stored
        )
        serializer = self.update(stored, "01:20", max_value=timedelta(hours=1, minutes=19))
        self.assertEqual(code_of(serializer), "max_value")
        negative = timedelta(minutes=-90, seconds=-10)
        serializer = self.update(negative, "-01:30", min_value=timedelta(hours=-1))
        self.assertEqual(code_of(serializer), "min_value")

    def test_nothing_saved_means_always_parse(self):
        for stored in (None, "01:20", 4800, SimpleNamespace()):
            with self.subTest(stored=stored):
                self.assertEqual(self.update(stored, "01:20").validated_data["span"], timedelta(hours=1, minutes=20))

    def test_a_missing_attribute_means_always_parse(self):
        class Plain(serializers.Serializer):
            span = HoursMinutesField(source="nothing_here")

        serializer = Plain(SimpleNamespace(), data={"span": "01:20"})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data["nothing_here"], timedelta(hours=1, minutes=20))

    def test_a_dotted_source(self):
        class Plain(serializers.Serializer):
            span = HoursMinutesField(source="detail.span")

        instance = SimpleNamespace(detail=SimpleNamespace(span=SECONDS))
        serializer = Plain(instance, data={"span": "01:20"})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data, {"detail": {"span": SECONDS}})
        other = Plain(instance, data={"span": "02:00"})
        self.assertTrue(other.is_valid())
        self.assertEqual(other.validated_data, {"detail": {"span": timedelta(hours=2)}})

    def test_with_many_the_text_is_always_parsed(self):
        class Plain(serializers.Serializer):
            span = HoursMinutesField()

        row = SimpleNamespace(span=SECONDS)
        for instance in ([row], (row,)):
            with self.subTest(instance=type(instance).__name__):
                serializer = Plain(instance, data=[{"span": "01:20"}], many=True)
                self.assertTrue(serializer.is_valid(), serializer.errors)
                self.assertEqual(serializer.validated_data, [{"span": timedelta(hours=1, minutes=20)}])

    def test_a_list_as_the_instance_of_a_single_serializer(self):
        class Plain(serializers.Serializer):
            span = HoursMinutesField()

        serializer = Plain([SimpleNamespace(span=SECONDS)], data={"span": "01:20"})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data["span"], timedelta(hours=1, minutes=20))

    def test_in_a_nested_serializer_the_text_is_always_parsed(self):
        class Inner(serializers.Serializer):
            span = HoursMinutesField()

        class Outer(serializers.Serializer):
            inner = Inner()

        instance = SimpleNamespace(inner=SimpleNamespace(span=SECONDS))
        serializer = Outer(instance, data={"inner": {"span": "01:20"}})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data["inner"]["span"], timedelta(hours=1, minutes=20))


class DatabaseTests(TestCase):
    """Saving for real, on the database of the run: the seconds stay or go with the text."""

    def setUp(self):
        self.parcel = Parcel.objects.create(label="p", span=SECONDS)

    def patch(self, data, serializer_class=ParcelSerializer, **kwargs):
        serializer = serializer_class(self.parcel, data=data, partial=True, **kwargs)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        serializer.save()
        self.parcel.refresh_from_db()
        return serializer

    def test_the_shown_text_leaves_the_stored_value_untouched(self):
        self.patch({"span": "01:20"})
        self.assertEqual(self.parcel.span, SECONDS)

    def test_the_shown_text_with_microseconds(self):
        stored = timedelta(hours=1, minutes=19, seconds=48, microseconds=654_321)
        Parcel.objects.filter(pk=self.parcel.pk).update(span=stored)
        self.parcel.refresh_from_db()
        self.patch({"span": "01:20"})
        self.assertEqual(self.parcel.span, stored)

    def test_a_different_text_replaces_it(self):
        self.patch({"span": "01:21"})
        self.assertEqual(self.parcel.span, timedelta(hours=1, minutes=21))

    def test_another_field_does_not_touch_the_duration(self):
        self.patch({"label": "q"})
        self.assertEqual((self.parcel.label, self.parcel.span), ("q", SECONDS))

    def test_null_clears_it(self):
        self.patch({"span": None})
        self.assertIsNone(self.parcel.span)
        self.patch({"span": "01:20"})
        self.assertEqual(self.parcel.span, timedelta(hours=1, minutes=20))

    def test_a_value_with_seconds_in_a_renamed_field(self):
        self.patch({"duration": "01:20"}, RenamedSpanSerializer)
        self.assertEqual(self.parcel.span, SECONDS)
        self.patch({"duration": "02:00"}, RenamedSpanSerializer)
        self.assertEqual(self.parcel.span, timedelta(hours=2))

    def test_a_queryset_as_the_instance_of_many(self):
        serializer = ParcelSerializer(Parcel.objects.all(), data=[{"span": "01:20"}], many=True)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data, [{"span": timedelta(hours=1, minutes=20)}])

    def test_a_queryset_as_the_instance_of_a_single_serializer(self):
        serializer = ParcelSerializer(Parcel.objects.all(), data={"span": "01:20"})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data["span"], timedelta(hours=1, minutes=20))

    def test_create_with_the_default(self):
        serializer = DefaultSpanSerializer(data={})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.save().span, timedelta(0))

    def test_hundreds_of_hours_survive_the_round_trip(self):
        serializer = ParcelSerializer(data={"label": "long", "span": "99:59"})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        created = serializer.save()
        created.refresh_from_db()
        self.assertEqual(created.span, timedelta(hours=99, minutes=59))
        self.assertEqual(ParcelSerializer(created).data["span"], "99:59")


@override_settings(ROOT_URLCONF="tests.test_hours_minutes_field")
class ApiTests(TestCase):
    def setUp(self):
        self.api = APIClient(raise_request_exception=False)
        self.parcel = Parcel.objects.create(label="p", span=SECONDS)

    def test_create_and_read(self):
        response = self.api.post("/parcels/", {"label": "n", "span": "02:30"}, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["span"], "02:30")
        self.assertEqual(Parcel.objects.get(pk=response.json()["id"]).span, timedelta(hours=2, minutes=30))
        self.assertEqual(self.api.get(f"/parcels/{self.parcel.pk}/").json()["span"], "01:20")

    def test_patch_the_shown_text_does_not_change_the_row(self):
        response = self.api.patch(f"/parcels/{self.parcel.pk}/", {"span": "01:20"}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["span"], "01:20")
        self.parcel.refresh_from_db()
        self.assertEqual(self.parcel.span, SECONDS)

    def test_patch_a_new_text(self):
        response = self.api.patch(f"/parcels/{self.parcel.pk}/", {"span": "01:21"}, format="json")
        self.assertEqual(response.json()["span"], "01:21")
        self.parcel.refresh_from_db()
        self.assertEqual(self.parcel.span, timedelta(hours=1, minutes=21))

    def test_put_with_the_shown_text(self):
        response = self.api.put(f"/parcels/{self.parcel.pk}/", {"label": "p", "span": "01:20"}, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.parcel.refresh_from_db()
        self.assertEqual(self.parcel.span, SECONDS)

    def test_wrong_values_answer_400_on_the_field(self):
        format_error = "Enter a duration as HH:MM"
        cases = [
            (150, format_error),
            (2.5, format_error),
            (True, format_error),
            (["02:30"], format_error),
            ({"h": 2}, format_error),
            ("abc", format_error),
            ("-01:00", format_error),
            ("02:60", "Minutes must be between 00 and 59."),
            ("100:01", "Ensure this duration is not longer than 100:00."),
        ]
        for value, message in cases:
            with self.subTest(value=value):
                response = self.api.patch(f"/parcels/{self.parcel.pk}/", {"span": value}, format="json")
                self.assertEqual(response.status_code, 400, response.content)
                self.assertTrue(response.json()["span"][0].startswith(message), response.json())
        self.parcel.refresh_from_db()
        self.assertEqual(self.parcel.span, SECONDS)

    def test_defaults(self):
        response = self.api.post("/defaults/", {}, format="json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["span"], "00:00")
        self.assertEqual(Parcel.objects.get(pk=response.json()["id"]).span, timedelta(0))

    def test_options_say_string_and_carry_no_timedelta(self):
        response = self.api.options("/parcels/")
        self.assertEqual(response.status_code, 200, response.content)
        info = response.json()["actions"]["POST"]["span"]
        self.assertEqual(info["type"], "string")
        self.assertEqual(info["label"], "Duration")
        self.assertEqual(info["help_text"], "HH:MM")
        self.assertFalse(info["required"])
        for key in ("min_value", "max_value", "min_length", "max_length"):
            self.assertNotIn(key, info)

    def test_options_of_the_default_field(self):
        info = self.api.options("/defaults/").json()["actions"]["POST"]["span"]
        self.assertEqual(info["type"], "string")


class ItalianTests(SimpleTestCase):
    """The texts live in the catalog of fmc_django.system.log; the projects do not list `fmc_django`."""

    def without_the_package_root(self):
        # LOCALE_PATHS dice a Django di ricostruire i cataloghi: da solo INSTALLED_APPS non li invalida.
        apps = [app for app in settings.INSTALLED_APPS if app != "fmc_django"]
        return override_settings(INSTALLED_APPS=apps, LOCALE_PATHS=[])

    def messages(self, field, text):
        with override("it"):
            serializer = validate(field, text)
            self.assertFalse(serializer.is_valid())
            return [str(error) for error in serializer.errors["span"]]

    def check_all(self):
        cases = [
            (HoursMinutesField(), "abc", "Inserisci una durata nel formato HH:MM, ad esempio 02:30."),
            (HoursMinutesField(), "02:75", "I minuti devono essere compresi tra 00 e 59."),
            (HoursMinutesField(max_value=timedelta(hours=24)), "24:01", "Assicurati che la durata non superi 24:00."),
            (
                HoursMinutesField(min_value=timedelta(minutes=30)),
                "00:10",
                "Assicurati che la durata non sia inferiore a 00:30.",
            ),
        ]
        for field, text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(self.messages(field, text), [expected])

    def test_italian(self):
        self.check_all()

    def test_italian_without_fmc_django_in_installed_apps(self):
        with self.without_the_package_root():
            self.assertNotIn("fmc_django", settings.INSTALLED_APPS)
            self.check_all()

    def test_english_is_the_source(self):
        with override("en"):
            serializer = validate(HoursMinutesField(), "abc")
            self.assertFalse(serializer.is_valid())
            self.assertEqual(
                [str(error) for error in serializer.errors["span"]], ["Enter a duration as HH:MM, for example 02:30."]
            )
