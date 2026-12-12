"""Check of the GEOCODER_* settings (E05): with the service on, its address must be usable.

It runs with `manage.py check`, `migrate`, `runserver` and the tests, so the entrypoint of an image
that starts with `migrate` stops before serving; gunicorn or daphne alone do not run the checks.
"""

from urllib.parse import urlsplit

from django.core.checks import Error, register

from fmc_django.common.settings import fmc_setting

from . import DRIVERS


@register()
def check_geocoder_settings(app_configs, **kwargs):
    # Spento non chiede niente: un sito senza il servizio funziona (D31).
    if not fmc_setting("GEOCODER_ACT"):
        return []
    errors = []
    parts = urlsplit(str(fmc_setting("GEOCODER_URL") or "").strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        errors.append(
            Error(
                "GEOCODER_ACT is on but GEOCODER_URL is empty or not an http or https address.",
                hint="Set the address of the service (e.g. http://photon:2322) or switch GEOCODER_ACT off.",
                id="fmc_geocoding.E001",
            )
        )
    if fmc_setting("GEOCODER_DRIVER") not in DRIVERS:
        errors.append(
            Error(
                f"GEOCODER_DRIVER {fmc_setting('GEOCODER_DRIVER')!r} is not a driver of the package.",
                hint=f"Available: {', '.join(DRIVERS)}.",
                id="fmc_geocoding.E002",
            )
        )
    timeout = fmc_setting("GEOCODER_TIMEOUT")
    if isinstance(timeout, bool) or not isinstance(timeout, int | float) or timeout <= 0:
        errors.append(
            Error(
                "GEOCODER_TIMEOUT must be a number of seconds above 0.",
                hint="3 is the default.",
                id="fmc_geocoding.E003",
            )
        )
    return errors
