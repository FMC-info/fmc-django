"""fmc_geocoding.E001-E005: with the service on, its settings must be usable, or the startup stops."""

from io import StringIO
from unittest.mock import patch

from django.core.checks import run_checks
from django.core.management import call_command
from django.core.management.base import SystemCheckError
from django.test import SimpleTestCase, TestCase, override_settings


def found():
    return {m.id: m for m in run_checks() if m.id.startswith("fmc_geocoding.")}


class GeocoderChecksTests(SimpleTestCase):
    def test_off_asks_nothing(self):
        self.assertEqual(found(), {})
        with override_settings(GEOCODER_URL="", GEOCODER_DRIVER="x", GEOCODER_TIMEOUT=0):
            self.assertEqual(found(), {})

    @override_settings(GEOCODER_ACT=True, GEOCODER_URL="http://photon:2322")
    def test_on_with_an_address_is_fine(self):
        self.assertEqual(found(), {})

    @override_settings(GEOCODER_ACT=True, GEOCODER_URL="https://geo.example.org/photon/")
    def test_https_with_a_path_is_fine(self):
        self.assertEqual(found(), {})

    def test_on_without_an_address_is_an_error(self):
        for url in ("", "   ", None, "photon:2322", "ftp://photon", "file:///etc/passwd", "http://", "/api", "photon"):
            with override_settings(GEOCODER_ACT=True, GEOCODER_URL=url):
                errors = found()
                self.assertEqual(list(errors), ["fmc_geocoding.E001"], url)
                self.assertEqual(errors["fmc_geocoding.E001"].level, 40, url)  # Error: ferma l'avvio

    @override_settings(GEOCODER_ACT=True, GEOCODER_URL="http://photon:2322", GEOCODER_DRIVER="google")
    def test_unknown_driver(self):
        self.assertEqual(list(found()), ["fmc_geocoding.E002"])

    def test_timeout_must_be_above_zero(self):
        for timeout in (0, -1, "3", None, True):
            with override_settings(GEOCODER_ACT=True, GEOCODER_URL="http://photon:2322", GEOCODER_TIMEOUT=timeout):
                self.assertEqual(list(found()), ["fmc_geocoding.E003"], timeout)
        with override_settings(GEOCODER_ACT=True, GEOCODER_URL="http://photon:2322", GEOCODER_TIMEOUT=0.5):
            self.assertEqual(found(), {})


PROD = "config.settings.prod"
DEV = "config.settings.dev"


class LoopbackInProductionTests(SimpleTestCase):
    """fmc_geocoding.E004: in the container `localhost` is the backend itself, not the service."""

    def test_localhost_in_production_is_an_error(self):
        for url in (
            "http://localhost:2322",
            "http://LOCALHOST:2322/",
            "http://localhost.:2322",
            "http://foo.localhost:2322",
            "http://127.0.0.1:2322",
            "http://127.1.2.3:2322",
            "http://[::1]:2322",
            "https://localhost/photon",
        ):
            with override_settings(GEOCODER_ACT=True, GEOCODER_URL=url, SETTINGS_MODULE=PROD):
                errors = found()
                self.assertEqual(list(errors), ["fmc_geocoding.E004"], url)
                self.assertEqual(errors["fmc_geocoding.E004"].level, 40, url)  # Error: ferma l'avvio

    def test_unspecified_and_short_forms_of_the_machine_itself_are_an_error(self):
        for url in (
            "http://0.0.0.0:2322",
            "http://[::]:2322",
            "http://0:2322",
            "http://[::ffff:127.0.0.1]:2322",
            "http://127.1:2322",
            "http://127.0.1:2322",
            "http://2130706433:2322",
            "http://0x7f.1:2322",
            "http://0x7f000001:2322",
            "http://0177.0.0.1:2322",
        ):
            with override_settings(GEOCODER_ACT=True, GEOCODER_URL=url, SETTINGS_MODULE=PROD):
                self.assertEqual(list(found()), ["fmc_geocoding.E004"], url)

    def test_the_check_reads_the_text_and_never_resolves_a_name(self):
        with (
            patch("socket.getaddrinfo", side_effect=AssertionError("DNS")),
            patch("socket.gethostbyname", side_effect=AssertionError("DNS")),
        ):
            for url in ("http://127.1:2322", "http://photon:2322", "http://geo.example.org"):
                with override_settings(GEOCODER_ACT=True, GEOCODER_URL=url, SETTINGS_MODULE=PROD):
                    found()

    def test_other_addresses_in_the_short_forms_are_fine(self):
        for url in (
            "http://10.1:2322",  # 10.0.0.1
            "http://3232235777:2322",  # 192.168.1.1
            "http://0x0a.1:2322",
            "http://256.1.1.1:2322",  # non è un indirizzo
            "http://[2001:db8::1]:2322",
            "http://[::ffff:10.0.0.5]:2322",
        ):
            with override_settings(GEOCODER_ACT=True, GEOCODER_URL=url, SETTINGS_MODULE=PROD):
                self.assertEqual(found(), {}, url)

    def test_message_names_the_host_only_and_suggests_the_service_name(self):
        with override_settings(
            GEOCODER_ACT=True, GEOCODER_URL="http://user:secret@localhost:2322/private/path?k=v", SETTINGS_MODULE=PROD
        ):
            error = found()["fmc_geocoding.E004"]
        text = f"{error.msg} {error.hint}"
        self.assertIn("localhost", text)
        self.assertIn("http://photon:2322", text)
        for part in ("secret", "user", "private", "k=v", "2322/"):
            self.assertNotIn(part, error.msg)
        self.assertNotIn("secret", error.hint)

    def test_the_name_of_a_service_is_fine_in_production(self):
        for url in (
            "http://photon:2322",
            "http://10.0.0.5:2322",
            "http://localhost-proxy:2322",
            "https://geo.example.org",
        ):
            with override_settings(GEOCODER_ACT=True, GEOCODER_URL=url, SETTINGS_MODULE=PROD):
                self.assertEqual(found(), {}, url)

    def test_localhost_in_development_is_fine(self):
        with override_settings(GEOCODER_ACT=True, GEOCODER_URL="http://localhost:2322", SETTINGS_MODULE=DEV):
            self.assertEqual(found(), {})

    def test_off_asks_nothing_even_in_production(self):
        with override_settings(GEOCODER_ACT=False, GEOCODER_URL="http://localhost:2322", SETTINGS_MODULE=PROD):
            self.assertEqual(found(), {})

    def test_an_empty_address_is_only_e001(self):
        with override_settings(GEOCODER_ACT=True, GEOCODER_URL="", SETTINGS_MODULE=PROD):
            self.assertEqual(list(found()), ["fmc_geocoding.E001"])

    def test_the_production_module_is_a_setting(self):
        with override_settings(
            GEOCODER_ACT=True,
            GEOCODER_URL="http://localhost:2322",
            SETTINGS_MODULE="myproject.settings.live",
            FMC_PRODUCTION_SETTINGS_MODULE="myproject.settings.live",
        ):
            self.assertEqual(list(found()), ["fmc_geocoding.E004"])
        with override_settings(
            GEOCODER_ACT=True, GEOCODER_URL="http://localhost:2322", SETTINGS_MODULE="myproject.settings.live"
        ):
            self.assertEqual(found(), {})  # il default è config.settings.prod


class BiasChecksTests(SimpleTestCase):
    """fmc_geocoding.E005: the position of the suggestions is both coordinates or none."""

    def test_both_numbers_or_none_are_fine(self):
        for lat, lon in ((None, None), (45.74, 9.13), (0, 0), (-90, 180), (90.0, -180.0)):
            with override_settings(GEOCODER_ACT=True, GEOCODER_URL="http://photon:2322"):
                with override_settings(GEOCODER_BIAS_LAT=lat, GEOCODER_BIAS_LON=lon):
                    self.assertEqual(found(), {}, (lat, lon))

    def test_one_alone_or_not_numbers_or_out_of_limits_is_an_error(self):
        for lat, lon in (
            (45.74, None),
            (None, 9.13),
            ("45.74", "9.13"),
            ("", ""),
            (91, 9),
            (45, 181),
            (-90.1, 0),
            (True, False),
            (float("nan"), 9),
            (float("inf"), 9),
        ):
            with override_settings(GEOCODER_ACT=True, GEOCODER_URL="http://photon:2322"):
                with override_settings(GEOCODER_BIAS_LAT=lat, GEOCODER_BIAS_LON=lon):
                    errors = found()
                    self.assertEqual(list(errors), ["fmc_geocoding.E005"], (lat, lon))
                    self.assertEqual(errors["fmc_geocoding.E005"].level, 40, (lat, lon))

    def test_off_asks_nothing(self):
        with override_settings(GEOCODER_BIAS_LAT=45.74, GEOCODER_BIAS_LON=None):
            self.assertEqual(found(), {})


class GeocoderChecksStopTheStartupTests(TestCase):
    """Like fmc_auth.E002: the checks run before `migrate`, so an image that starts with it does not start."""

    @override_settings(GEOCODER_ACT=True, GEOCODER_URL="")
    def test_migrate_stops_before_touching_the_database(self):
        with self.assertRaises(SystemCheckError) as caught:
            # call_command salta i controlli di suo; da riga di comando girano.
            call_command("migrate", verbosity=0, stdout=StringIO(), skip_checks=False)
        self.assertIn("fmc_geocoding.E001", str(caught.exception))

    @override_settings(GEOCODER_ACT=True, GEOCODER_URL="")
    def test_check_command_fails(self):
        with self.assertRaises(SystemCheckError):
            call_command("check", stdout=StringIO())
