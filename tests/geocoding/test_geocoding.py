"""locate_address, classify_area and the log of the failures, with the answers of Photon faked (no network)."""

from decimal import Decimal
from unittest import mock

from django.db import IntegrityError, connection, transaction
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import translation

from fmc_django.common.integrations import geocoding
from fmc_django.common.integrations.geocoding import (
    AddressNotFound,
    GeocoderDisabled,
    GeocoderError,
    GeocoderUnavailable,
    classify_area,
    is_enabled,
    is_municipality,
    locate_address,
    photon,
)
from fmc_django.common.settings import fmc_setting
from fmc_django.system.log.messages import describe_row
from fmc_django.system.log.models import Log

from . import samples

ON = {"GEOCODER_ACT": True, "GEOCODER_URL": "http://photon.internal:2322", "FMC_LOG_DOMAINS": {"SYS": "system"}}


class FakePhoton:
    """Replaces the HTTP call: answers by the layers asked, and keeps the requests."""

    def __init__(self, mixed=(), streets=(), cities=(), error=None):
        self.mixed, self.streets, self.cities, self.error = mixed, streets, cities, error
        self.requests = []

    def __call__(self, path, params):
        self.requests.append((path, params))
        if self.error is not None:
            raise self.error
        layers = [value for key, value in params if key == "layer"]
        if layers == ["city"]:
            return samples.collection(*self.cities)
        return samples.collection(*(self.streets if layers == ["street"] else self.mixed))

    def queries(self):
        return [dict(params)["q"] for _path, params in self.requests]


def patched(fake):
    return mock.patch.object(photon, "get_json", fake)


class DisabledTests(SimpleTestCase):
    def test_off_by_default(self):
        self.assertFalse(is_enabled())
        self.assertEqual(
            [fmc_setting(name) for name in ("GEOCODER_DRIVER", "GEOCODER_URL", "GEOCODER_TIMEOUT")], ["photon", "", 3]
        )

    def test_calls_are_refused_without_going_on_the_network(self):
        fake = FakePhoton()
        with patched(fake):
            with self.assertRaises(GeocoderDisabled):
                locate_address("Via Roma 1", "20832", "Desio")
            with self.assertRaises(GeocoderDisabled):
                is_municipality("Desio")
        self.assertEqual(fake.requests, [])

    def test_disabled_is_neither_unavailable_nor_not_found(self):
        self.assertTrue(issubclass(GeocoderDisabled, GeocoderError))
        self.assertFalse(issubclass(GeocoderDisabled, (GeocoderUnavailable, AddressNotFound)))

    @override_settings(GEOCODER_ACT=True)
    def test_on(self):
        self.assertTrue(is_enabled())


@override_settings(**ON)
class LocateAddressTests(TestCase):
    def test_street_of_an_address_without_number_in_osm(self):
        # Il civico 15 non c'è in OSM: vale il centro della via.
        fake = FakePhoton(mixed=[samples.GABELLINI])
        with patched(fake):
            found = locate_address("Via Alberto Gabellini, 15", "20832", "Desio")
        self.assertEqual(found.precision, "street")
        self.assertEqual((found.latitude, found.longitude), (Decimal("45.6227166"), Decimal("9.2075388")))
        self.assertEqual(fake.queries(), ["via alberto gabellini 15, 20832 Desio"])
        self.assertEqual(fake.requests[0][0], "/api")

    def test_house_with_the_number_wins(self):
        mixed = [samples.GABELLINI, samples.SANT_APOLLINARE_10]
        with patched(FakePhoton(mixed=mixed)):
            found = locate_address("Via Sant'Apollinare 10", "20832", "Desio")
        self.assertEqual((found.precision, found.latitude), ("number", Decimal("45.6206036")))

    def test_street_of_another_city_is_not_found(self):
        # Photon risponde Cambiago anche se si cerca a Milano: non coincide.
        fake = FakePhoton(mixed=[samples.GABELLINI_CAMBIAGO], streets=[samples.GABELLINI_CAMBIAGO])
        with patched(fake), self.assertRaises(AddressNotFound):
            locate_address("Via Alberto Gabellini, 15", "20100", "Milano")

    def test_wrong_postcode_is_not_found(self):
        with patched(FakePhoton(mixed=[samples.GABELLINI], streets=[samples.GABELLINI])):
            with self.assertRaises(AddressNotFound):
                locate_address("Via Alberto Gabellini", "20100", "Desio")

    def test_church_with_a_similar_name_is_not_a_street(self):
        fake = FakePhoton(mixed=[samples.DUOMO_CHURCH])
        with patched(fake), self.assertRaises(AddressNotFound):
            locate_address("Piazza del Duomo 1", "20122", "Milano")

    def test_second_query_asks_only_for_streets(self):
        # Il primo risultato è un negozio; la via c'è solo nella ricerca per sole vie.
        fake = FakePhoton(mixed=[samples.DUOMO_CHURCH], streets=[samples.PIAZZA_DUOMO])
        with patched(fake):
            found = locate_address("P.za Duomo 1", "20122", "Milano")
        self.assertEqual(found.precision, "street")
        self.assertEqual(fake.queries(), ["piazza duomo 1, 20122 Milano", "piazza duomo, 20122 Milano"])
        layers = [[v for k, v in params if k == "layer"] for _path, params in fake.requests]
        self.assertEqual(layers, [["house", "street"], ["street"]])

    def test_missing_number_and_unit_are_not_sent_to_the_service(self):
        fake = FakePhoton(mixed=[samples.SANT_APOLLINARE_10], streets=[samples.GABELLINI])
        with patched(fake):
            found = locate_address("Via Sant'Apollinare 10 int. 3 scala B", "20832", "Desio")
            self.assertEqual((found.precision, fake.queries()), ("number", ["via sant'apollinare 10, 20832 Desio"]))
            locate_address("Via Alberto Gabellini snc", "20832", "Desio")
        self.assertEqual(fake.queries()[1], "via alberto gabellini, 20832 Desio")

    def test_no_second_query_when_the_first_is_enough(self):
        fake = FakePhoton(mixed=[samples.GABELLINI])
        with patched(fake):
            locate_address("Via Alberto Gabellini", "20832", "Desio")
        self.assertEqual(len(fake.requests), 1)

    def test_not_found_is_not_a_failure_and_writes_no_log(self):
        with patched(FakePhoton()), self.assertRaises(AddressNotFound) as caught:
            locate_address("Via Inesistente", "20832", "Desio")
        self.assertEqual(Log.objects.count(), 0)
        # Né l'indirizzo né l'indirizzo del servizio nel testo dell'eccezione.
        self.assertEqual(str(caught.exception), "no_match")

    def test_empty_street_or_city_does_not_call_the_service(self):
        fake = FakePhoton()
        with patched(fake):
            for street, city in (("", "Desio"), ("Via Roma", ""), ("  ", "Desio"), ("Via", "Desio"), ("12", "Desio")):
                with self.assertRaises(AddressNotFound):
                    locate_address(street, "20832", city)
        self.assertEqual(fake.requests, [])

    def test_country(self):
        with patched(FakePhoton(mixed=[samples.GABELLINI])):
            with self.assertRaises(AddressNotFound):
                locate_address("Via Alberto Gabellini", "20832", "Desio", "CH")
            self.assertTrue(locate_address("Via Alberto Gabellini", "20832", "Desio", "it"))
        for bad in ("", "ITA", "1", None):
            with self.assertRaises(ValueError):
                locate_address("Via Roma", "20832", "Desio", bad)

    def test_long_values_are_cut(self):
        fake = FakePhoton()
        with patched(fake), self.assertRaises(AddressNotFound):
            locate_address("Via Roma " + "x" * 1000, "20832", "Desio")
        self.assertLess(len(fake.queries()[0]), 300)


@override_settings(**ON)
class FailureTests(TestCase):
    def failing(self, error, **kwargs):
        with patched(FakePhoton(error=error)), self.assertRaises(GeocoderUnavailable) as caught:
            locate_address("Via Roma 10", "20832", "Desio", **kwargs)
        return caught.exception

    def test_failure_writes_one_row_with_reason_and_status_only(self):
        self.failing(GeocoderUnavailable("http_error", 503))
        row = Log.objects.get()
        self.assertEqual((row.domain, row.object_code, row.code, row.severity), ("SYS", "EX", "SYSEX04S", "S"))
        self.assertEqual(row.detail["params"], {"reason": "http_error", "status": 503})
        self.assertEqual(row.action, "error")
        text = f"{row.summary} {row.detail} {row.entity} {row.object_id}"
        for secret in ("Roma", "Desio", "20832", "photon", "internal"):
            self.assertNotIn(secret, text)

    def test_sentence_is_readable_in_both_languages(self):
        self.failing(GeocoderUnavailable("timeout"))
        row = Log.objects.get()
        with translation.override("en"):
            self.assertEqual(describe_row(row), "Address service failed: timeout (HTTP status 0, 0 means no answer)")
        with translation.override("it"):
            self.assertEqual(
                describe_row(row), "Servizio indirizzi in errore: timeout (stato HTTP 0, 0 se non ha risposto)"
            )

    def test_cities_log_too(self):
        with patched(FakePhoton(error=GeocoderUnavailable("connection"))), self.assertRaises(GeocoderUnavailable):
            classify_area("Desio")
        self.assertEqual(Log.objects.get().detail["params"], {"reason": "connection", "status": 0})

    def test_log_false_writes_nothing_and_log_failure_writes_later(self):
        error = self.failing(GeocoderUnavailable("timeout"), log=False)
        self.assertEqual(Log.objects.count(), 0)
        geocoding.log_failure(error)
        self.assertEqual(Log.objects.get().code, "SYSEX04S")

    @override_settings(FMC_GEOCODER_LOG_CODE="SYSEX09S")
    def test_code_can_be_set_by_the_project(self):
        self.failing(GeocoderUnavailable("timeout"))
        self.assertEqual(Log.objects.get().code, "SYSEX09S")

    @override_settings(FMC_LOG_SYSTEM_DOMAIN="SYS")
    def test_code_follows_the_system_domain(self):
        self.assertEqual(geocoding.failures.failure_code().code, "SYSEX04S")

    def test_a_log_that_cannot_be_written_never_breaks_the_caller(self):
        for broken in (RuntimeError("secret Via Roma"), ValueError("x"), IntegrityError("x")):
            with mock.patch.object(geocoding.failures, "log_event", side_effect=broken):
                with self.assertLogs("fmc_django.common.integrations.geocoding.failures", "WARNING") as logs:
                    error = self.failing(GeocoderUnavailable("timeout"))
            self.assertEqual(error.reason, "timeout")
            # Nel log di console solo il tipo dell'errore, mai il suo testo.
            self.assertNotIn("Roma", "".join(logs.output))
            self.assertIn(type(broken).__name__, "".join(logs.output))

    @override_settings(FMC_LOG_DOMAINS={})
    def test_domain_not_declared_does_not_break_the_caller(self):
        with self.assertLogs("fmc_django.common.integrations.geocoding.failures", "WARNING"):
            self.failing(GeocoderUnavailable("timeout"))
        self.assertEqual(Log.objects.count(), 0)

    def test_failed_log_write_leaves_the_transaction_of_the_caller_usable(self):
        def broken(*args, **kwargs):
            with connection.cursor() as cursor:  # errore del database dentro il savepoint
                cursor.execute("SELECT * FROM table_that_does_not_exist")

        with transaction.atomic():
            with mock.patch.object(geocoding.failures, "log_event", side_effect=broken):
                with self.assertLogs("fmc_django.common.integrations.geocoding.failures", "WARNING"):
                    self.failing(GeocoderUnavailable("timeout"))
            # Senza il savepoint la transazione del chiamante sarebbe da annullare (TransactionManagementError).
            self.assertEqual(Log.objects.count(), 0)

    def test_row_is_lost_when_the_caller_rolls_back(self):
        # Limite documentato: la riga sta nella transazione del chiamante.
        with transaction.atomic():
            self.failing(GeocoderUnavailable("timeout"))
            self.assertEqual(Log.objects.count(), 1)
            transaction.set_rollback(True)
        self.assertEqual(Log.objects.count(), 0)

    def test_every_kind_of_failure_is_unavailable_not_not_found(self):
        for payload in ({"foo": 1}, [], {"features": "x"}, {"features": [1, 2]}):
            with (
                mock.patch.object(photon, "get_json", return_value=payload),
                self.assertRaises(GeocoderUnavailable) as caught,
            ):
                locate_address("Via Roma", "20832", "Desio", log=False)
            self.assertEqual(caught.exception.reason, "unexpected_shape")


@override_settings(**ON)
class ClassifyAreaTests(TestCase):
    def cities(self, *names, country="IT"):
        return FakePhoton(cities=[samples.city(name, country=country) for name in names])

    def test_meda_is_a_city_even_if_the_service_gives_mede_first(self):
        with patched(self.cities("Mede", "Meda", "Meta")):
            self.assertEqual(classify_area("Meda"), "city")
            self.assertTrue(is_municipality("Meda"))

    def test_mede_is_not_meda(self):
        with patched(self.cities("Mede", "Meta")):
            self.assertEqual(classify_area("Meda"), "place")
            self.assertFalse(is_municipality("Meda"))

    def test_milano_nord_is_a_place(self):
        with patched(self.cities("Zona Omogenea Milano Nord")):
            self.assertEqual(classify_area("Milano Nord"), "place")

    def test_accents_apostrophes_and_case(self):
        for typed, found in (
            ("Cantu'", "Cantù"),
            ("CANTÙ", "Cantù"),
            ("muggio", "Muggiò"),
            ("Reggio nell Emilia", "Reggio nell'Emilia"),
        ):
            with patched(self.cities(found)):
                self.assertEqual(classify_area(typed), "city", typed)

    def test_the_request_asks_the_city_layer(self):
        fake = self.cities("Desio")
        with patched(fake):
            classify_area("Desio")
        path, params = fake.requests[0]
        self.assertEqual(path, "/api")
        self.assertIn(("layer", "city"), params)
        self.assertEqual(dict(params)["q"], "Desio")

    def test_other_country_does_not_count(self):
        with patched(self.cities("Desio", country="CH")):
            self.assertEqual(classify_area("Desio"), "place")
            self.assertEqual(classify_area("Desio", "CH"), "city")

    def test_empty_name_is_a_place_without_a_call(self):
        fake = self.cities("Desio")
        with patched(fake):
            self.assertEqual(classify_area("  "), "place")
        self.assertEqual(fake.requests, [])

    def test_failure_goes_up(self):
        with patched(FakePhoton(error=GeocoderUnavailable("timeout"))), self.assertRaises(GeocoderUnavailable):
            is_municipality("Desio")


class UserMessageTests(SimpleTestCase):
    def test_texts_in_both_languages(self):
        with translation.override("en"):
            self.assertEqual(
                str(AddressNotFound.user_message),
                "Address not found: check street, postal code and city. In a large city use the exact postal "
                "code of the street, not the generic one (e.g. 20100 for Milan).",
            )
            self.assertEqual(str(GeocoderUnavailable.user_message), "Address service not available, try again.")
        with translation.override("it"):
            self.assertEqual(
                str(AddressNotFound.user_message),
                "Indirizzo non trovato: controlla via, CAP e città. Nelle grandi città serve il CAP esatto della "
                "via, non quello generico (es. 20100 per Milano).",
            )
            self.assertEqual(str(GeocoderUnavailable.user_message), "Servizio indirizzi non disponibile, riprova.")


class PhotonShapeTests(SimpleTestCase):
    def answer(self, *features):
        return mock.patch.object(photon, "get_json", return_value=samples.collection(*features))

    def test_keeps_only_houses_with_a_number_and_streets(self):
        shop = samples.house("Via Armando Diaz", "10", "Desio", "20832", 9.2, 45.6, name="Teste matte", osm_key="shop")
        station = {"properties": {"type": "other", "name": "Stazione", "countrycode": "IT"}, "geometry": {}}
        with self.answer(samples.DUOMO_CHURCH, samples.GABELLINI, samples.SANT_APOLLINARE_10, station, shop):
            found = photon.find_addresses("x", 10)
        self.assertEqual(
            [(c.kind, c.street, c.house_number) for c in found],
            [
                ("street", "Via Alberto Gabellini", ""),
                ("house", "Via Sant'Apollinare", "10"),
                ("house", "Via Armando Diaz", "10"),
            ],
        )
        # La frazione e il quartiere seguono la città.
        self.assertEqual(found[0].places, ("Desio",))
        self.assertEqual(found[0].localities, ("San Pietro", "San Pietro al dosso"))
        self.assertEqual((found[0].postcode, found[0].country), ("20832", "IT"))
        self.assertEqual((found[0].latitude, found[0].longitude), (45.6227166, 9.2075388))

    def test_a_feature_with_bad_coordinates_is_skipped_but_not_all_of_them(self):
        broken = samples.street("Via Rotta", "Desio", "20832", 9.2, 45.6)
        broken["geometry"]["coordinates"] = ["x", None]
        with self.answer(broken, samples.GABELLINI):
            self.assertEqual(len(photon.find_addresses("x", 10)), 1)
        with self.answer(broken), self.assertRaises(GeocoderUnavailable):
            photon.find_addresses("x", 10)

    def test_coordinates_that_are_not_numbers_are_refused(self):
        for coordinates in ([True, False], [float("nan"), 1.0], [9.2], "9.2,45.6", None):
            feature = samples.street("Via Rotta", "Desio", "20832", 9.2, 45.6)
            feature["geometry"]["coordinates"] = coordinates
            with self.answer(feature), self.assertRaises(GeocoderUnavailable):
                photon.find_addresses("x", 10)

    def test_empty_answer_is_not_a_failure(self):
        with self.answer():
            self.assertEqual(photon.find_addresses("x", 10), [])
            self.assertEqual(photon.find_cities("x", 10), [])
