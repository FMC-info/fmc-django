"""Address service: coordinates of an address and classification of an area, with a driver per provider.

    from fmc_django.common.integrations.geocoding import (
        AddressNotFound, GeocoderUnavailable, is_enabled, is_municipality, locate_address,
    )

    if is_enabled():
        try:
            location = locate_address("Via Alberto Gabellini, 15", "20832", "Desio")  # latitude, longitude, precision
        except AddressNotFound as exc:
            raise ValidationError(str(exc.user_message))
        except GeocoderUnavailable as exc:
            raise ValidationError(str(exc.user_message))

Settings (all optional, see fmc_django.common.settings): GEOCODER_ACT (off by default), GEOCODER_DRIVER
(`photon`), GEOCODER_URL, GEOCODER_TIMEOUT (3 seconds for the connection and for each read).
Add `fmc_django.common.integrations.geocoding` to INSTALLED_APPS: it registers the check of the settings
(`fmc_geocoding.E001`) and brings the Italian translations.

Same names as the geocoding of the projects (`GeocoderUnavailable`, `GEOCODER_DRIVER`, one module per
driver), so that a project that already has its own can move to the package. Suggestions while typing
are not here.

Call it outside a transaction when you can (see `failures`); it makes a network call of up to a few seconds.
"""

from importlib import import_module

from fmc_django.common.settings import fmc_setting

from . import matching
from .base import PRECISION_NUMBER as PRECISION_NUMBER
from .base import PRECISION_STREET as PRECISION_STREET
from .base import Location as Location
from .exceptions import AddressNotFound as AddressNotFound
from .exceptions import GeocoderDisabled as GeocoderDisabled
from .exceptions import GeocoderError as GeocoderError
from .exceptions import GeocoderUnavailable as GeocoderUnavailable
from .failures import log_failure as log_failure

DRIVERS = ("photon",)

AREA_CITY = "city"
AREA_PLACE = "place"

# Quanti risultati chiedere: abbastanza perché la via giusta ci sia anche se il servizio ne mette altre davanti.
ADDRESS_RESULTS = 10
CITY_RESULTS = 10
_MAX_TEXT = 200


def is_enabled():
    """True when GEOCODER_ACT is on. Off: the calls raise GeocoderDisabled and nothing goes on the network."""
    return bool(fmc_setting("GEOCODER_ACT"))


def _driver():
    name = fmc_setting("GEOCODER_DRIVER")
    if name not in DRIVERS:
        raise GeocoderDisabled("bad_driver")
    return import_module(f"{__name__}.{name}")


def _search(function, *args, log):
    """Calls a driver function; a GeocoderUnavailable is written to the log and goes up."""
    if not is_enabled():
        raise GeocoderDisabled("disabled")
    try:
        return getattr(_driver(), function)(*args)
    except GeocoderUnavailable as error:
        if log:
            log_failure(error)
        raise


def _text(value):
    return " ".join(str(value or "").split())[:_MAX_TEXT]


def _country(country):
    country = str(country or "").strip().upper()
    if len(country) != 2 or not country.isalpha():
        raise ValueError("country must be a two-letter code, e.g. 'IT'")
    return country


def locate_address(street, zip_code, city, country="IT", *, log=True):
    """
    Coordinates of an address as a `Location` (latitude and longitude as Decimal with 7 decimals, within
    the limits, and `precision`: `PRECISION_NUMBER` when the house number was found, `PRECISION_STREET`
    when OSM does not know it and the position is the centre of the street).

    `street` may include the house number («Via Roma 10», «Via Roma, 10/A»). The address counts as found
    only if the result has the same city (normalized: no accents, case or apostrophes), the same postcode
    if the service gives one, the same street and the same country. A street of the same name in another
    city is NOT a match. A hamlet or district typed as the city counts only when the service gives a postcode
    and it is the typed one. The street has the same significant words (type of street, articles and house
    number apart), or more words BEFORE the last one that are not qualifiers («Via Cavour» is «Via Camillo
    Benso di Cavour», «Via Roma» is not «Via Nuova Roma»), or words after only for a person's name used
    alone («Via Dante» is «Via Dante Alighieri»; «Via Roma» is never «Via Roma Antica»). The street with the
    identical name wins. «snc», «int. 3», «scala B»: not part of the number; a range «10-12» matches either end.

    Raises AddressNotFound (no result matches, or street or city are empty), GeocoderUnavailable
    (timeout, connection, HTTP error, unusable answer; written to the log unless `log=False`) and
    GeocoderDisabled (GEOCODER_ACT off). None of them carries the address or the URL.
    """
    country = _country(country)
    street, zip_code, city = _text(street), _text(zip_code), _text(city)
    if not is_enabled():
        raise GeocoderDisabled("disabled")
    if not street or not city:
        raise AddressNotFound("incomplete")
    place = " ".join(part for part in (zip_code, city) if part)
    typed = matching.ParsedStreet(street)
    if not typed.words:
        raise AddressNotFound("incomplete")  # solo «Via» o un numero: niente da cercare
    # Prima la via con il civico (case e vie insieme); se non basta, solo le vie: con tanti negozi e
    # case in mezzo il servizio può lasciare fuori dai primi risultati una via dal nome corto.
    with_number = f"{typed.text} {typed.number}".strip()
    queries = ((f"{with_number}, {place}", False), (f"{typed.text}, {place}", True))
    for query, streets_only in queries:
        candidates = _search("find_addresses", query, ADDRESS_RESULTS, streets_only, log=log)
        location = matching.choose(candidates, street, zip_code, city, country)
        if location is not None:
            return location
    raise AddressNotFound("no_match")


def classify_area(name, country="IT", *, log=True):
    """
    `AREA_CITY` when a result of the cities has exactly this name (normalized, among all the results,
    not only the first), `AREA_PLACE` otherwise. «Meda» is a city (the service also answers «Mede»),
    «Milano Nord» is a place («Zona Omogenea Milano Nord» is not the same name).

    Raises GeocoderUnavailable and GeocoderDisabled like `locate_address`.
    """
    country = _country(country)
    name = _text(name)
    if not is_enabled():
        raise GeocoderDisabled("disabled")
    wanted = matching.normalize(name)
    if not wanted:
        return AREA_PLACE
    for place in _search("find_cities", name, CITY_RESULTS, log=log):
        if place.country == country and matching.normalize(place.name) == wanted:
            return AREA_CITY
    return AREA_PLACE


def is_municipality(name, country="IT", *, log=True):
    """True when `classify_area` says city."""
    return classify_area(name, country, log=log) == AREA_CITY
