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

Suggestions while typing, in the fields of the address of the models:

    results = suggest("via milano cant")   # [{"street", "street_number", "city", "postal_code",
                                           #   "province_name", "label"}, ...]

`suggest(text, limit=8, *, country="IT", max_lengths=None, log=True)` answers `[]` without the network for a
text shorter than `SUGGEST_MIN_LENGTH` characters, raises GeocoderDisabled when GEOCODER_ACT is off and
GeocoderUnavailable on a failure (written to the log unless `log=False`, at most once a minute for each
reason: it is called at every key). Only the results of `country` are
kept; `max_lengths` ({"street": 50, ...}) cuts the fields to the columns of the project, otherwise nothing is
cut. The province comes by name («Como»), not as a code: who calls knows its own table of codes.

Settings (all optional, see fmc_django.common.settings): GEOCODER_ACT (off by default), GEOCODER_DRIVER
(`photon`), GEOCODER_URL, GEOCODER_TIMEOUT (3 seconds for the connection and for each read),
GEOCODER_BIAS_LAT and GEOCODER_BIAS_LON (the area the suggestions prefer: both numbers or none, the
coordinates belong to the project). Add `fmc_django.common.integrations.geocoding` to INSTALLED_APPS: it
registers the check of the settings (`fmc_geocoding.E001` to `E005`) and brings the Italian translations.

Same names as the geocoding of the projects (`GeocoderUnavailable`, `GEOCODER_DRIVER`, one module per
driver), so that a project that already has its own can move to the package; only the switched-off
exception has another name, `GeocoderDisabled` (the projects' `GeocoderSwitchedOff`).

Call it outside a transaction when you can (see `failures`); it makes a network call of up to a few seconds.
"""

import math
import re
from decimal import Decimal
from importlib import import_module

from django.core.cache import cache

from fmc_django.common.settings import fmc_setting

from . import matching
from .base import PRECISION_NUMBER as PRECISION_NUMBER
from .base import PRECISION_STREET as PRECISION_STREET
from .base import SUGGESTION_FIELDS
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
# Suggerimenti: sotto questa lunghezza non si chiede niente (ogni tasto sarebbe una chiamata inutile).
SUGGEST_MIN_LENGTH = 3
SUGGEST_MAX_LIMIT = 20
# Un servizio giù fa fallire ogni tasto: la riga del guasto si scrive al massimo una volta per questo tempo.
SUGGEST_FAILURE_LOG_SECONDS = 60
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


def _coordinate(value, limit):
    """The value as a float when it is a finite number within ±limit, otherwise None (a bool is not a number)."""
    if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
        return None
    number = float(value)
    return number if math.isfinite(number) and abs(number) <= limit else None


def bias_point():
    """(latitude, longitude) of GEOCODER_BIAS_LAT and GEOCODER_BIAS_LON, or None when they are not both valid numbers."""
    latitude = _coordinate(fmc_setting("GEOCODER_BIAS_LAT"), 90)
    longitude = _coordinate(fmc_setting("GEOCODER_BIAS_LON"), 180)
    return None if latitude is None or longitude is None else (latitude, longitude)


def _lengths(max_lengths):
    """`max_lengths` checked: only fields of a suggestion, each with a whole length above 0."""
    lengths = dict(max_lengths or {})
    for field, length in lengths.items():
        if field not in SUGGESTION_FIELDS or isinstance(length, bool) or not isinstance(length, int) or length < 1:
            raise ValueError(f"max_lengths: {field!r} must be one of {SUGGESTION_FIELDS} with a length above 0")
    return lengths


def _label(item):
    """«Via Roma 10, 20100 Città (Provincia)», leaving out what is missing."""
    street = " ".join(part for part in (item["street"], item["street_number"]) if part)
    place = " ".join(part for part in (item["postal_code"], item["city"]) if part)
    province = f"({item['province_name']})" if item["province_name"] else ""
    return ", ".join(part for part in (street, " ".join(part for part in (place, province) if part)) if part)


def _failure_not_logged_lately(error):
    """True when the row of this kind of failure (`reason`) was not written in the last
    `SUGGEST_FAILURE_LOG_SECONDS`, and takes the turn for the next ones. A cache that fails answers True: the
    failure of the service must not go unseen, and the error of the cache never stops the caller."""
    reason = re.sub(r"\W", "_", str(error.reason))[:60]
    try:
        return bool(cache.add(f"fmc_geocoding:suggest_failure:{reason}", 1, SUGGEST_FAILURE_LOG_SECONDS))
    except Exception:
        return True


def suggest(text, limit=8, *, country="IT", max_lengths=None, log=True):
    """
    Addresses that fit the text typed so far, as dicts with `street`, `street_number`, `city`, `postal_code`,
    `province_name` (the name, not the code) and `label` («Via Roma 10, 20100 Città (Provincia)»), in the order
    of the service, at most `limit` (1 to 20). The same entry twice (not counting case) is merged: the service
    gives a street once for each mapped stretch. A house number is there only where OSM knows it.

    Only the results of `country` count. `max_lengths` ({field: length}) cuts the fields to the columns of the
    project, before merging and before the label; without it nothing is cut. The position set in
    GEOCODER_BIAS_LAT and GEOCODER_BIAS_LON makes the near addresses come first.

    A text shorter than `SUGGEST_MIN_LENGTH` characters (spaces apart) gives `[]` with no call, even when the
    service is off. Raises ValueError for a wrong `limit`, `country` or `max_lengths`, GeocoderDisabled
    (GEOCODER_ACT off) and GeocoderUnavailable. None of them carries the text or the URL.

    It is called at every key, so with the service down it would write a row at every key: the failure goes
    to the log (unless `log=False`) at most once every `SUGGEST_FAILURE_LOG_SECONDS` (60) for each `reason`,
    which the Django cache decides (`cache.add`, so it is shared by the workers when the cache is). The
    exception is raised every time, logged or not; a failing cache does not stop it.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= SUGGEST_MAX_LIMIT:
        raise ValueError(f"limit must be a whole number from 1 to {SUGGEST_MAX_LIMIT}")
    country = _country(country)
    lengths = _lengths(max_lengths)
    text = _text(text)
    if len(text) < SUGGEST_MIN_LENGTH:
        return []
    try:
        # Si chiede il doppio: le voci uguali si fondono e quelle di altri paesi cadono, ne devono restare `limit`.
        # Il guasto si scrive qui sotto e non in _search: ci si trova a ogni tasto, la riga al massimo una al minuto.
        found = _search("find_suggestions", text, limit * 2, country, bias_point(), log=False)
    except GeocoderUnavailable as error:
        if log and _failure_not_logged_lately(error):
            log_failure(error)
        raise
    seen, results = set(), []
    for suggestion in found:
        item = {field: getattr(suggestion, field)[: lengths.get(field)].strip() for field in SUGGESTION_FIELDS}
        key = tuple(value.lower() for value in item.values())
        if key in seen:
            continue
        seen.add(key)
        results.append({**item, "label": _label(item)})
        if len(results) == limit:
            break
    return results
