"""Photon driver (https://github.com/komoot/photon, tried on 1.3.0): the only module that knows its answers.

It uses `/api` with free text and the `layer` filter. `/structured` was tried and left: with a city
or a postcode that does not fit it forgets the street and answers with other streets of the right
city, while `/api` with "street number, postcode city" puts the right street first and, with a wrong
city, answers with nothing useful that the comparison then refuses.

What it keeps from a feature (a GeoJSON point `[longitude, latitude]`):
- `type=house` with a `housenumber`: a house; the street is in `street`. A `house` without a number
  (a shop or a church with a name) is not an address and is dropped;
- `type=street`: a street, the name is in `name`;
- everything else (stations, shops, bus stops) is dropped, whatever its name looks like.
The town is `city`, `town`, `village` or `municipality`; `locality` and `district` are kept apart: a
street of a hamlet can have only the hamlet there, different from the postal city, and the comparison
accepts it only when the postcode confirms it.

Suggestions while typing (`find_suggestions`) ask for the same two layers but are less strict than the
comparison of an address: the point is to propose, the user then confirms. A feature with a street gives a
suggestion (a house without a number gives just its street) and no postcode is needed, but the country
must be the one asked. The street is `name` on a street (`osm_key` `highway`) and `street` on a house; the
town is `city`, `town` or `village`; the province is `county`, or `state` where there is no province
(Valle d'Aosta). The position of the project (`bias`) goes to the service as `lat` and `lon`.
"""

import math

from .base import HOUSE, STREET, Candidate, Place, Suggestion
from .exceptions import GeocoderUnavailable
from .http import get_json

# Lingua dei nomi che il servizio restituisce.
LANGUAGE = "it"

_PLACE_KEYS = ("city", "town", "village", "municipality")
_LOCALITY_KEYS = ("locality", "district")


def _features(data):
    """The list of features of an answer; unexpected_shape if it is not one."""
    features = data.get("features") if isinstance(data, dict) else None
    if not isinstance(features, list):
        raise GeocoderUnavailable("unexpected_shape")
    return features


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _coordinates(feature):
    """(latitude, longitude) of a GeoJSON point, or None when the geometry is not one."""
    geometry = feature.get("geometry")
    coordinates = geometry.get("coordinates") if isinstance(geometry, dict) else None
    if not isinstance(coordinates, list) or len(coordinates) < 2:
        return None
    longitude, latitude = coordinates[0], coordinates[1]
    for value in (longitude, latitude):
        if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
            return None
    return float(latitude), float(longitude)


def find_addresses(query, limit, streets_only=False):
    # Solo vie: con il civico e i nomi di negozi in mezzo, una via dal nome corto può restare fuori dai primi risultati.
    layers = [("layer", "street")] if streets_only else [("layer", "house"), ("layer", "street")]
    params = [("q", query), ("lang", LANGUAGE), ("limit", limit), *layers]
    features = _features(get_json("/api", params))
    candidates, malformed = [], 0
    for feature in features:
        properties = feature.get("properties") if isinstance(feature, dict) else None
        if not isinstance(properties, dict):
            malformed += 1
            continue
        kind_type, number = properties.get("type"), _text(properties.get("housenumber"))
        if kind_type == "house" and number:
            kind, street = HOUSE, _text(properties.get("street"))
        elif kind_type == "street":
            kind, street, number = STREET, _text(properties.get("name")), ""
        else:
            continue
        point = _coordinates(feature)
        if point is None:
            malformed += 1
            continue
        if not street:
            continue
        places = [_text(properties.get(key)) for key in _PLACE_KEYS]
        localities = [_text(properties.get(key)) for key in _LOCALITY_KEYS]
        candidates.append(
            Candidate(
                kind=kind,
                street=street,
                house_number=number,
                postcode=_text(properties.get("postcode")),
                places=tuple(name for name in places if name),
                localities=tuple(name for name in localities if name),
                country=_text(properties.get("countrycode")).upper(),
                latitude=point[0],
                longitude=point[1],
            )
        )
    # Se nessuna feature è leggibile la risposta non è quella di Photon: guasto, non «non trovato».
    if features and malformed == len(features):
        raise GeocoderUnavailable("unexpected_shape")
    return candidates


def find_cities(name, limit):
    params = [("q", name), ("lang", LANGUAGE), ("limit", limit), ("layer", "city")]
    features = _features(get_json("/api", params))
    places, malformed = [], 0
    for feature in features:
        properties = feature.get("properties") if isinstance(feature, dict) else None
        if not isinstance(properties, dict):
            malformed += 1
            continue
        if _text(properties.get("name")):
            places.append(
                Place(name=_text(properties.get("name")), country=_text(properties.get("countrycode")).upper())
            )
    if features and malformed == len(features):
        raise GeocoderUnavailable("unexpected_shape")
    return places


def find_suggestions(text, limit, country, bias=None):
    """Addresses of `country` for the text typed so far, in the order of the service, not merged and not cut."""
    params = [("q", text), ("lang", LANGUAGE), ("limit", limit), ("layer", "street"), ("layer", "house")]
    if bias is not None:
        params += [("lat", bias[0]), ("lon", bias[1])]
    suggestions = []
    for feature in _features(get_json("/api", params)):
        properties = feature.get("properties") if isinstance(feature, dict) else None
        # Una voce illeggibile non rende inutilizzabile la risposta: mancano solo i campi, si salta.
        if not isinstance(properties, dict) or _text(properties.get("countrycode")).upper() != country:
            continue
        # Su una via il nome è la via stessa; su un civico la via sta in `street`.
        street = _text(properties.get("street")) or (
            _text(properties.get("name")) if properties.get("osm_key") == "highway" else ""
        )
        if not street:
            continue
        suggestions.append(
            Suggestion(
                street=street,
                street_number=_text(properties.get("housenumber")),
                city=_text(properties.get("city")) or _text(properties.get("town")) or _text(properties.get("village")),
                postal_code=_text(properties.get("postcode")),
                # Dove non c'è la provincia (Valle d'Aosta) il servizio dà solo la regione: meglio quella,
                # che chi chiama sa riconoscere, che niente.
                province_name=_text(properties.get("county")) or _text(properties.get("state")),
            )
        )
    return suggestions
