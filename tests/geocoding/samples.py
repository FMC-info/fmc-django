"""Answers of Photon 1.3.0 as they really come (copied from a local instance), trimmed to what the code reads.

No test goes to the network: they feed these through the fake `get_json` of the helpers.
"""


def collection(*features):
    return {"type": "FeatureCollection", "features": list(features)}


def street(name, city, postcode, lon, lat, **extra):
    properties = {
        "osm_type": "W",
        "osm_id": 104670705,
        "osm_key": "highway",
        "osm_value": "residential",
        "type": "street",
        "name": name,
        "city": city,
        "county": "Monza e Brianza",
        "state": "Lombardia",
        "country": "Italia",
        "postcode": postcode,
        "countrycode": "IT",
        "extent": [lon, lat, lon, lat],
        **extra,
    }
    return {"type": "Feature", "properties": properties, "geometry": {"type": "Point", "coordinates": [lon, lat]}}


def house(road, number, city, postcode, lon, lat, **extra):
    properties = {
        "osm_type": "N",
        "osm_id": 5469381765,
        "osm_key": "place",
        "osm_value": "house",
        "type": "house",
        "street": road,
        "city": city,
        "county": "Monza e della Brianza",
        "state": "Lombardia",
        "country": "Italia",
        "postcode": postcode,
        "countrycode": "IT",
        **({"housenumber": number} if number else {}),
        **extra,
    }
    return {"type": "Feature", "properties": properties, "geometry": {"type": "Point", "coordinates": [lon, lat]}}


def city(name, kind="town", key="place", country="IT"):
    properties = {
        "osm_type": "N",
        "osm_id": 1,
        "osm_key": key,
        "osm_value": kind,
        "type": "city",
        "name": name,
        "countrycode": country,
    }
    return {"type": "Feature", "properties": properties, "geometry": {"type": "Point", "coordinates": [9.2, 45.6]}}


# «Via Alberto Gabellini, 15, 20832 Desio»: OSM non ha il civico, risponde il centro della via.
GABELLINI = street(
    "Via Alberto Gabellini",
    "Desio",
    "20832",
    9.2075388,
    45.6227166,
    locality="San Pietro",
    district="San Pietro al dosso",
)
# Stessa via in un altro comune: Photon la dà anche se la città scritta è Milano.
GABELLINI_CAMBIAGO = street("Via Alberto Gabellini", "Cambiago", "20040", 9.4269454, 45.5732254, county="Milano")
# Un negozio e una chiesa con un nome simile: tipo `house` senza civico.
DUOMO_CHURCH = {
    "type": "Feature",
    "properties": {
        "osm_key": "amenity",
        "osm_value": "place_of_worship",
        "type": "house",
        "name": "Duomo di Milano",
        "street": "Piazza del Duomo",
        "city": "Milano",
        "postcode": "20122",
        "countrycode": "IT",
    },
    "geometry": {"type": "Point", "coordinates": [9.1916121, 45.4641669]},
}
PIAZZA_DUOMO = street("Piazza del Duomo", "Milano", "20122", 9.189263, 45.4637225, locality="Cinque Vie")
SANT_APOLLINARE_10 = house("Via Sant'Apollinare", "10", "Desio", "20832", 9.2308786, 45.6206036, district="San Giorgio")
