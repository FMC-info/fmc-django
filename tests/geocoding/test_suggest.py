"""suggest(): addresses while typing, with the answers of Photon faked (no network)."""

from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings

from fmc_django.common.integrations import geocoding
from fmc_django.common.integrations.geocoding import (
    SUGGEST_FAILURE_LOG_SECONDS,
    GeocoderDisabled,
    GeocoderUnavailable,
    photon,
    suggest,
)
from fmc_django.system.log.models import Log

from . import samples

ON = {"GEOCODER_ACT": True, "GEOCODER_URL": "http://photon.internal:2322", "FMC_LOG_DOMAINS": {"SYS": "system"}}


class FakeService:
    """Replaces the HTTP call: answers with the features given and keeps the requests."""

    def __init__(self, *features, error=None):
        self.features, self.error = features, error
        self.requests = []

    def __call__(self, path, params):
        self.requests.append((path, params))
        if self.error is not None:
            raise self.error
        return samples.collection(*self.features)

    def params(self):
        return self.requests[0][1]


def patched(fake):
    return mock.patch.object(photon, "get_json", fake)


def via_milano(name="Via Milano", city="Cantù", postcode="22063", **extra):
    """A street of Cantù as Photon gives it: the name of the street is `name`."""
    return samples.street(name, city, postcode, 9.13, 45.74, **{"county": "Como", **extra})


def via_roma(number="12/A", city="Como", postcode="22100", **extra):
    """A house with a number: the street is in `street`."""
    return samples.house("Via Roma", number, city, postcode, 9.08, 45.81, **{"county": "Como", **extra})


@override_settings(**ON)
class SuggestTests(TestCase):
    def suggest(self, *features, text="via milano cantù", **kwargs):
        fake = FakeService(*features)
        with patched(fake):
            return suggest(text, **kwargs), fake

    def test_a_street_becomes_address_fields(self):
        results, _fake = self.suggest(via_milano())
        self.assertEqual(
            results,
            [
                {
                    "street": "Via Milano",
                    "street_number": "",
                    "city": "Cantù",
                    "postal_code": "22063",
                    "province_name": "Como",
                    "label": "Via Milano, 22063 Cantù (Como)",
                }
            ],
        )

    def test_a_house_number_is_kept(self):
        results, _fake = self.suggest(via_roma())
        self.assertEqual(results[0]["street"], "Via Roma")
        self.assertEqual(results[0]["street_number"], "12/A")
        self.assertEqual(results[0]["label"], "Via Roma 12/A, 22100 Como (Como)")

    def test_town_and_village_count_as_the_city(self):
        results, _fake = self.suggest(
            via_milano(city=None, town="Cantù"), via_roma(city=None, village="Ronago"), text="via"
        )
        self.assertEqual([item["city"] for item in results], ["Cantù", "Ronago"])

    def test_without_a_province_the_region_is_given(self):
        results, _fake = self.suggest(via_milano(county=None, state="Valle d'Aosta"))
        self.assertEqual(results[0]["province_name"], "Valle d'Aosta")
        self.assertEqual(results[0]["label"], "Via Milano, 22063 Cantù (Valle d'Aosta)")

    def test_the_label_leaves_out_what_is_missing(self):
        results, _fake = self.suggest(via_milano(postcode=None, county=None, state=None))
        self.assertEqual(results[0]["label"], "Via Milano, Cantù")

    def test_the_same_street_in_pieces_appears_once_whatever_the_case(self):
        results, _fake = self.suggest(via_milano(), via_milano(), via_milano(name="VIA MILANO"))
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["street"], "Via Milano")

    def test_the_order_of_the_service_is_kept(self):
        results, _fake = self.suggest(
            via_milano(name="Via B"), via_milano(name="Via A"), via_milano(name="Via C"), text="via"
        )
        self.assertEqual([item["street"] for item in results], ["Via B", "Via A", "Via C"])

    def test_at_most_limit_results_and_twice_as_many_asked(self):
        features = [via_milano(name=f"Via {number}") for number in range(10)]
        results, fake = self.suggest(*features, text="via", limit=3)
        self.assertEqual([item["street"] for item in results], ["Via 0", "Via 1", "Via 2"])
        self.assertEqual(dict(fake.params())["limit"], 6)
        results, fake = self.suggest(*features, text="via")  # il default è 8
        self.assertEqual((len(results), dict(fake.params())["limit"]), (8, 16))

    def test_limit_is_between_1_and_20(self):
        for bad in (0, -1, 21, True, "8", None, 2.5):
            with self.assertRaises(ValueError, msg=repr(bad)):
                suggest("via milano", limit=bad)
        for good in (1, 20):
            self.assertEqual(self.suggest(via_milano(), limit=good)[0][0]["street"], "Via Milano")

    def test_foreign_streetless_and_not_address_results_are_dropped(self):
        city = samples.city("Cantù")  # niente via: è un comune
        city["properties"].update(city="Cantù")
        shop = {"properties": {"osm_key": "shop", "name": "Via Verde", "countrycode": "IT"}, "geometry": {}}
        results, _fake = self.suggest(via_milano(countrycode="CH"), city, shop, "x", {"properties": None})
        self.assertEqual(results, [])

    def test_only_the_country_asked_is_kept(self):
        mixed = [via_milano(countrycode="CH"), via_roma()]
        results, _fake = self.suggest(*mixed, country="CH")
        self.assertEqual([item["street"] for item in results], ["Via Milano"])
        results, _fake = self.suggest(*mixed, country="it")  # minuscolo va bene
        self.assertEqual([item["street"] for item in results], ["Via Roma"])
        results, _fake = self.suggest(*mixed)  # il default è IT
        self.assertEqual([item["street"] for item in results], ["Via Roma"])

    def test_the_country_must_be_a_two_letter_code(self):
        for bad in ("", "ITA", "1", None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                suggest("via milano", country=bad)

    def test_nothing_is_cut_by_default(self):
        results, _fake = self.suggest(via_milano(name="V" * 80, postcode="220630"))
        self.assertEqual(len(results[0]["street"]), 80)
        self.assertEqual(results[0]["postal_code"], "220630")

    def test_max_lengths_cut_the_fields_of_the_project(self):
        lengths = {"street": 50, "street_number": 8, "city": 50, "postal_code": 5, "province_name": 50}
        results, _fake = self.suggest(
            via_roma("12/A bis ter quater", name="x", city="C" * 80, postcode="220630"), max_lengths=lengths
        )
        item = results[0]
        self.assertEqual(item["street_number"], "12/A bis")
        self.assertEqual(len(item["city"]), 50)
        self.assertEqual(item["postal_code"], "22063")
        # L'etichetta si compone dopo il taglio: quello che si legge è quello che si salva.
        self.assertEqual(item["label"], f"Via Roma 12/A bis, 22063 {'C' * 50} (Como)")

    def test_a_field_that_is_not_listed_in_max_lengths_is_not_cut(self):
        results, _fake = self.suggest(via_milano(name="V" * 80), max_lengths={"city": 3})
        self.assertEqual((len(results[0]["street"]), results[0]["city"]), (80, "Can"))

    def test_entries_that_become_equal_after_the_cut_are_merged(self):
        results, _fake = self.suggest(via_milano(name="Via Lunga A"), via_milano(name="Via Lunga B"), text="via")
        self.assertEqual(len(results), 2)
        results, _fake = self.suggest(
            via_milano(name="Via Lunga A"), via_milano(name="Via Lunga B"), text="via", max_lengths={"street": 8}
        )
        self.assertEqual([item["street"] for item in results], ["Via Lung"])

    def test_max_lengths_must_name_fields_with_a_positive_length(self):
        for bad in ({"colour": 5}, {"street": 0}, {"street": "5"}, {"street": True}, {"street": -1}):
            with self.assertRaises(ValueError, msg=repr(bad)):
                suggest("via milano", max_lengths=bad)

    def test_the_request(self):
        _results, fake = self.suggest(via_milano(), text="  via   milano\ncantù ")
        path, params = fake.requests[0]
        self.assertEqual(path, "/api")
        self.assertEqual(dict(params)["q"], "via milano cantù")
        self.assertEqual(dict(params)["lang"], "it")
        self.assertEqual([value for key, value in params if key == "layer"], ["street", "house"])

    def test_long_text_is_cut(self):
        _results, fake = self.suggest(via_milano(), text="via " + "x" * 1000)
        self.assertEqual(len(dict(fake.params())["q"]), 200)


@override_settings(**ON)
class BiasTests(SimpleTestCase):
    """GEOCODER_BIAS_LAT and GEOCODER_BIAS_LON: the project's area, passed to the service as `lat` and `lon`."""

    def asked(self):
        fake = FakeService()
        with patched(fake):
            suggest("via milano")
        return dict(fake.params())

    def test_no_bias_by_default(self):
        params = self.asked()
        self.assertNotIn("lat", params)
        self.assertNotIn("lon", params)

    @override_settings(GEOCODER_BIAS_LAT=45.74, GEOCODER_BIAS_LON=9.13)
    def test_both_numbers_are_passed(self):
        params = self.asked()
        self.assertEqual((params["lat"], params["lon"]), (45.74, 9.13))

    @override_settings(GEOCODER_BIAS_LAT=0, GEOCODER_BIAS_LON=-9)
    def test_zero_is_a_coordinate(self):
        params = self.asked()
        self.assertEqual((params["lat"], params["lon"]), (0.0, -9.0))

    def test_one_alone_or_not_numbers_are_not_passed(self):
        for lat, lon in (
            (45.74, None),
            (None, 9.13),
            ("45.74", "9.13"),
            (91, 9),
            (45, 181),
            (True, True),
            (float("nan"), 9),
        ):
            with override_settings(GEOCODER_BIAS_LAT=lat, GEOCODER_BIAS_LON=lon):
                params = self.asked()
                self.assertNotIn("lat", params, (lat, lon))
                self.assertNotIn("lon", params, (lat, lon))


@override_settings(**ON)
class SuggestOutcomeTests(TestCase):
    def setUp(self):
        # Il turno della riga di guasto sta nella cache: un test non deve ereditare quello del precedente.
        cache.clear()
        self.addCleanup(cache.clear)

    def test_short_text_does_not_call_the_service(self):
        fake = FakeService()
        with patched(fake):
            for text in ("", "  ", "vi", " vi ", None):
                self.assertEqual(suggest(text), [], repr(text))
            suggest("via")  # tre caratteri bastano
        self.assertEqual(len(fake.requests), 1)

    @override_settings(GEOCODER_ACT=False)
    def test_short_text_is_empty_even_when_off(self):
        self.assertEqual(suggest("vi"), [])

    @override_settings(GEOCODER_ACT=False)
    def test_off_raises_disabled_and_never_calls_the_service(self):
        fake = FakeService(via_milano())
        with patched(fake), self.assertRaises(GeocoderDisabled):
            suggest("via milano")
        self.assertEqual(fake.requests, [])
        self.assertEqual(Log.objects.count(), 0)  # spento per scelta: non è un guasto

    def test_a_failure_is_unavailable_and_goes_in_the_log_without_the_text(self):
        with patched(FakeService(error=GeocoderUnavailable("http_error", 503))):
            with self.assertRaises(GeocoderUnavailable) as caught:
                suggest("via milano cantù")
        self.assertNotIn("milano", str(caught.exception))
        row = Log.objects.get()
        self.assertEqual((row.code, row.action), ("SYSEX04S", "error"))
        self.assertEqual(row.detail["params"], {"reason": "http_error", "status": 503})
        text = f"{row.summary} {row.detail} {row.entity} {row.object_id}"
        for secret in ("milano", "cantù", "photon", "internal"):
            self.assertNotIn(secret, text)

    def test_log_false_writes_nothing(self):
        with patched(FakeService(error=GeocoderUnavailable("timeout"))):
            with self.assertRaises(GeocoderUnavailable):
                suggest("via milano", log=False)
        self.assertEqual(Log.objects.count(), 0)

    def keystroke(self, reason="http_error", status=503, **kwargs):
        """One call of suggest() while the service is down: it must raise every time."""
        with patched(FakeService(error=GeocoderUnavailable(reason, status))):
            with self.assertRaises(GeocoderUnavailable):
                suggest("via milano cantù", **kwargs)

    def test_a_service_that_is_down_writes_one_row_a_minute_not_one_per_key(self):
        for _ in range(5):
            self.keystroke()
        self.assertEqual(Log.objects.count(), 1)

    def test_the_row_comes_again_when_the_minute_is_over(self):
        self.keystroke()
        self.keystroke()
        self.assertEqual(Log.objects.count(), 1)
        cache.clear()  # come se fossero passati 60 secondi
        self.keystroke()
        self.keystroke()
        self.assertEqual(Log.objects.count(), 2)

    def test_the_turn_lasts_sixty_seconds(self):
        self.assertEqual(SUGGEST_FAILURE_LOG_SECONDS, 60)
        with mock.patch.object(geocoding, "cache") as fake_cache:
            fake_cache.add.return_value = True
            self.keystroke()
        self.assertEqual(fake_cache.add.call_args.args[2], 60)

    def test_every_reason_has_its_own_turn(self):
        for reason, status in (("timeout", 0), ("http_error", 503), ("timeout", 0), ("http_error", 503)):
            self.keystroke(reason, status)
        self.assertEqual(sorted(row.detail["params"]["reason"] for row in Log.objects.all()), ["http_error", "timeout"])

    def test_log_false_does_not_take_the_turn(self):
        self.keystroke(log=False)
        self.assertEqual(Log.objects.count(), 0)
        self.keystroke()
        self.assertEqual(Log.objects.count(), 1)

    def test_a_failing_cache_never_stops_the_exception_and_the_row_is_written(self):
        with mock.patch.object(geocoding, "cache") as fake_cache:
            fake_cache.add.side_effect = RuntimeError("cache down")
            self.keystroke()
        self.assertEqual(Log.objects.count(), 1)

    def test_an_unusable_answer_is_a_failure(self):
        for payload in ({"foo": 1}, [], {"features": "x"}):
            with mock.patch.object(photon, "get_json", return_value=payload):
                with self.assertRaises(GeocoderUnavailable) as caught:
                    suggest("via milano", log=False)
            self.assertEqual(caught.exception.reason, "unexpected_shape")

    def test_an_empty_answer_is_an_empty_list(self):
        with patched(FakeService()):
            self.assertEqual(suggest("via inesistente"), [])
