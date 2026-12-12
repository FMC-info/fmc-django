"""fmc_geocoding.E001-E003: with the service on, its settings must be usable, or the startup stops."""

from io import StringIO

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
