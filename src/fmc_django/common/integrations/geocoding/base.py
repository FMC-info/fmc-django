"""Shapes shared by the drivers and the matching: what a driver returns, what the caller gets.

A driver (a module named as GEOCODER_DRIVER, e.g. `photon.py`) offers two functions and knows
nothing of the comparison rules:
    find_addresses(query, limit, streets_only=False) -> list[Candidate]
    find_cities(name, limit)     -> list[Place]
and raises GeocoderUnavailable for any failure of the service.
"""

from dataclasses import dataclass
from decimal import Decimal

HOUSE = "house"
STREET = "street"

# Precisione di una posizione: il civico trovato, oppure il centro della via.
PRECISION_NUMBER = "number"
PRECISION_STREET = "street"


@dataclass(frozen=True)
class Candidate:
    """One result of the service that is a house with a number or a street, in neutral fields."""

    kind: str  # HOUSE o STREET
    street: str  # nome della via, anche per un civico
    house_number: str  # vuoto per una via
    postcode: str
    places: tuple[str, ...]  # comune (città, paese, villaggio)
    country: str  # codice paese a due lettere, maiuscolo
    latitude: float
    longitude: float
    localities: tuple[str, ...] = ()  # frazione e quartiere: valgono come città solo con il CAP


@dataclass(frozen=True)
class Place:
    """One result of a search by name among the settlements (the layer of the cities)."""

    name: str
    country: str


@dataclass(frozen=True)
class Location:
    """Coordinates of an address: 7 decimals, within the limits, with how precise they are."""

    latitude: Decimal
    longitude: Decimal
    precision: str  # PRECISION_NUMBER o PRECISION_STREET
