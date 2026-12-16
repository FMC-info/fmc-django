"""Italian provinces: code (sigla) and name, for validators, choices and lookups.

`PROVINCES` is the list of the 107 provinces and metropolitan cities of the ISTAT list in force before the
reorganisation of the Sardinian provinces (2025), with `SU` (Sud Sardegna) as the only Sardinian province
beside `CA`, `NU`, `OR` and `SS`. The codes of the new Sardinian provinces are not in it: they are added
when the national list settles. The names are the common ones (`Reggio Calabria`, `Bolzano`); the official
forms (`Reggio di Calabria`, `Bolzano/Bozen`) are accepted by `province_code()`.
"""

from fmc_django.common.text import fold_text

PROVINCES = (
    ("AG", "Agrigento"),
    ("AL", "Alessandria"),
    ("AN", "Ancona"),
    ("AO", "Aosta"),
    ("AP", "Ascoli Piceno"),
    ("AQ", "L'Aquila"),
    ("AR", "Arezzo"),
    ("AT", "Asti"),
    ("AV", "Avellino"),
    ("BA", "Bari"),
    ("BG", "Bergamo"),
    ("BI", "Biella"),
    ("BL", "Belluno"),
    ("BN", "Benevento"),
    ("BO", "Bologna"),
    ("BR", "Brindisi"),
    ("BS", "Brescia"),
    ("BT", "Barletta-Andria-Trani"),
    ("BZ", "Bolzano"),
    ("CA", "Cagliari"),
    ("CB", "Campobasso"),
    ("CE", "Caserta"),
    ("CH", "Chieti"),
    ("CL", "Caltanissetta"),
    ("CN", "Cuneo"),
    ("CO", "Como"),
    ("CR", "Cremona"),
    ("CS", "Cosenza"),
    ("CT", "Catania"),
    ("CZ", "Catanzaro"),
    ("EN", "Enna"),
    ("FC", "Forlì-Cesena"),
    ("FE", "Ferrara"),
    ("FG", "Foggia"),
    ("FI", "Firenze"),
    ("FM", "Fermo"),
    ("FR", "Frosinone"),
    ("GE", "Genova"),
    ("GO", "Gorizia"),
    ("GR", "Grosseto"),
    ("IM", "Imperia"),
    ("IS", "Isernia"),
    ("KR", "Crotone"),
    ("LC", "Lecco"),
    ("LE", "Lecce"),
    ("LI", "Livorno"),
    ("LO", "Lodi"),
    ("LT", "Latina"),
    ("LU", "Lucca"),
    ("MB", "Monza e della Brianza"),
    ("MC", "Macerata"),
    ("ME", "Messina"),
    ("MI", "Milano"),
    ("MN", "Mantova"),
    ("MO", "Modena"),
    ("MS", "Massa-Carrara"),
    ("MT", "Matera"),
    ("NA", "Napoli"),
    ("NO", "Novara"),
    ("NU", "Nuoro"),
    ("OR", "Oristano"),
    ("PA", "Palermo"),
    ("PC", "Piacenza"),
    ("PD", "Padova"),
    ("PE", "Pescara"),
    ("PG", "Perugia"),
    ("PI", "Pisa"),
    ("PN", "Pordenone"),
    ("PO", "Prato"),
    ("PR", "Parma"),
    ("PT", "Pistoia"),
    ("PU", "Pesaro e Urbino"),
    ("PV", "Pavia"),
    ("PZ", "Potenza"),
    ("RA", "Ravenna"),
    ("RC", "Reggio Calabria"),
    ("RE", "Reggio Emilia"),
    ("RG", "Ragusa"),
    ("RI", "Rieti"),
    ("RM", "Roma"),
    ("RN", "Rimini"),
    ("RO", "Rovigo"),
    ("SA", "Salerno"),
    ("SI", "Siena"),
    ("SO", "Sondrio"),
    ("SP", "La Spezia"),
    ("SR", "Siracusa"),
    ("SS", "Sassari"),
    ("SU", "Sud Sardegna"),
    ("SV", "Savona"),
    ("TA", "Taranto"),
    ("TE", "Teramo"),
    ("TN", "Trento"),
    ("TO", "Torino"),
    ("TP", "Trapani"),
    ("TR", "Terni"),
    ("TS", "Trieste"),
    ("TV", "Treviso"),
    ("UD", "Udine"),
    ("VA", "Varese"),
    ("VB", "Verbano-Cusio-Ossola"),
    ("VC", "Vercelli"),
    ("VE", "Venezia"),
    ("VI", "Vicenza"),
    ("VR", "Verona"),
    ("VT", "Viterbo"),
    ("VV", "Vibo Valentia"),
)

# Per `choices=` di un campo del modello o di un serializer: (sigla, nome).
PROVINCE_CHOICES = PROVINCES

# Forme ufficiali o alternative di qualche nome, accettate da province_code() ma mai mostrate.
_ALIASES = {
    # Nome della città metropolitana in OSM («Città metropolitana di Roma Capitale»).
    "Roma Capitale": "RM",
    "Aosta/Aoste": "AO",
    "Valle d'Aosta": "AO",
    "Bolzano/Bozen": "BZ",
    "Forlì Cesena": "FC",
    "Massa Carrara": "MS",
    "Monza Brianza": "MB",
    "Monza e Brianza": "MB",
    "Reggio di Calabria": "RC",
    "Reggio nell'Emilia": "RE",
    "Verbano Cusio Ossola": "VB",
}

# Prefissi amministrativi del `county` di OSM e Photon, nella forma di confronto (senza maiuscole né accenti)
# e con lo spazio finale: valgono solo come parole intere.
_PREFIXES = tuple(
    fold_text(prefix) + " "
    for prefix in (
        "Città metropolitana di",
        "Provincia autonoma di",
        "Provincia di",
        "Libero consorzio comunale di",
    )
)

PROVINCE_CODES = frozenset(code for code, _name in PROVINCES)
_NAMES = dict(PROVINCES)


def _name_key(name) -> str:
    # L'apostrofo tipografico (’) si scrive spesso al posto di quello dritto.
    return fold_text(str(name).replace("’", "'"))


_CODES_BY_NAME = {_name_key(name): code for code, name in PROVINCES} | {
    _name_key(alias): code for alias, code in _ALIASES.items()
}


def province_name(code) -> str | None:
    """The name of a province from its code (`MI` or `mi`), None when the code is unknown."""
    return _NAMES.get(str(code or "").strip().upper())


def province_code(name) -> str | None:
    """The code of a province from its name, without regard to case, accents and doubled spaces
    (`forli-cesena`, `  MASSA-carrara `); None when the name is unknown.

    The administrative prefix that OpenStreetMap and Photon put in the `county` is dropped: `Città
    metropolitana di Milano` gives `MI`, `Provincia di Como` gives `CO`, and so do `Provincia autonoma di`
    and `Libero consorzio comunale di`."""
    key = _name_key(name or "")
    for prefix in _PREFIXES:
        if key.startswith(prefix):
            key = key[len(prefix) :]
            break
    return _CODES_BY_NAME.get(key)
