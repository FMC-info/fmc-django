"""Check of the GEOCODER_* settings (E05): with the service on, its address must be usable.

- `fmc_geocoding.E001`: GEOCODER_URL is empty or not an http or https address;
- `fmc_geocoding.E002`: GEOCODER_DRIVER is not a driver of the package;
- `fmc_geocoding.E003`: GEOCODER_TIMEOUT is not a number of seconds above 0;
- `fmc_geocoding.E004`: the production settings point GEOCODER_URL at the machine itself (`localhost`,
  `*.localhost`, an address of 127.0.0.0/8 or `::1`, an unspecified address such as `0.0.0.0` or `::`, and the
  short IPv4 forms that resolve to them: `127.1`, `2130706433`, `0x7f.1`). In a container that is the backend, not the
  service: without this check the mistake shows up only when the first address is saved. Production is
  `settings.SETTINGS_MODULE == FMC_PRODUCTION_SETTINGS_MODULE` (default `config.settings.prod`, the module
  of wsgi, asgi and the Dockerfile of the projects), never the value of DEBUG. The message names only the
  host, never the whole address (it may carry a user or a path);
- `fmc_geocoding.E005`: GEOCODER_BIAS_LAT and GEOCODER_BIAS_LON must be both unset or both numbers within
  the limits (latitude -90..90, longitude -180..180).

All of them are asked only when GEOCODER_ACT is on. It runs with `manage.py check`, `migrate`,
`runserver` and the tests, so the entrypoint of an image that starts with `migrate` stops before
serving; gunicorn or daphne alone do not run the checks.
"""

import ipaddress
import re
import socket
from urllib.parse import urlsplit

from django.conf import settings
from django.core.checks import Error, register

from fmc_django.common.settings import fmc_setting

from . import DRIVERS, bias_point


def _settings_module():
    """Dotted name of the settings module in use (DJANGO_SETTINGS_MODULE)."""
    return getattr(settings, "SETTINGS_MODULE", None)


# Un host fatto solo di cifre, punti e "0x": per getaddrinfo è un indirizzo IPv4 in forma abbreviata
# (127.1, 2130706433, 0x7f.1), anche se ipaddress non lo riconosce.
_IPV4_SHORT_FORM = re.compile(r"(?:0x[0-9a-f]+|[0-9]+)(?:\.(?:0x[0-9a-f]+|[0-9]+)){0,3}", re.IGNORECASE)


def _points_at_this_machine(ip):
    """True for a loopback address or the unspecified one (0.0.0.0, ::), which connect to the machine itself."""
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped  # ::ffff:127.0.0.1 è lo stesso indirizzo di 127.0.0.1
    return ip.is_loopback or ip.is_unspecified


def _is_loopback(host):
    """True when the host is the machine itself: `localhost`, `*.localhost`, a loopback IP (127.0.0.0/8, ::1),
    an unspecified one (`0.0.0.0`, `::`) or a short IPv4 form that resolves to one (`127.1`, `2130706433`,
    `0x7f.1`). Only the text is read: no name is ever resolved."""
    host = host.rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return _points_at_this_machine(ipaddress.ip_address(host))
    except ValueError:
        pass
    if _IPV4_SHORT_FORM.fullmatch(host):
        try:
            # inet_aton accetta le forme abbreviate come getaddrinfo, e non fa risoluzioni DNS.
            return _points_at_this_machine(ipaddress.IPv4Address(socket.inet_aton(host)))
        except OSError:
            return False
    return False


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
    elif _settings_module() == fmc_setting("FMC_PRODUCTION_SETTINGS_MODULE") and _is_loopback(parts.hostname):
        # Nel container localhost è il backend stesso: nel messaggio solo l'host, mai l'indirizzo intero.
        errors.append(
            Error(
                f"GEOCODER_URL points at {parts.hostname}, which in a container is the backend itself, not the service.",
                hint="Use the name of the service in the container network (e.g. http://photon:2322).",
                id="fmc_geocoding.E004",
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
    if (fmc_setting("GEOCODER_BIAS_LAT") is not None or fmc_setting("GEOCODER_BIAS_LON") is not None) and (
        bias_point() is None
    ):
        errors.append(
            Error(
                "GEOCODER_BIAS_LAT and GEOCODER_BIAS_LON must be set together, as numbers: "
                "latitude between -90 and 90, longitude between -180 and 180.",
                hint="Set both or neither: without them the suggestions have no preferred area.",
                id="fmc_geocoding.E005",
            )
        )
    return errors
