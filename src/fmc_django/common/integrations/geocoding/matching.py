"""Does a result of the service describe the address that was typed? Pure functions, no network.

Index:
- normalize(): text without accents, case, apostrophes, punctuation and double spaces;
- ParsedStreet: type («Via», «V.le», «P.za»), significant words and house number of a street line
  («snc» and «int. 3», «scala B», «piano 2» after the number are not part of it);
- street_score(), same_city(), same_postcode(), same_number(): the single comparisons;
- choose(): the best of the results of the service for an address, or None.

Rules (all of them must hold for a result to count):
- same country, same postcode if the service gives one, same city; the hamlet or the district (locality,
  district) counts as the city only when the service gives a postcode and it is the typed one;
- the street of the result has the same significant words as the typed one (the type of street, the
  articles and the house number do not count; initials and abbreviated saints, «G.» and «S.», do), or
  the same words with others BEFORE the last one («Via Garibaldi» is «Via Giuseppe Garibaldi») unless
  they are qualifiers (QUALIFIERS: «Via Roma» is not «Via Nuova Roma»); words AFTER are accepted only
  after a person's name used alone (ALONE_NAMES: «Via Dante» is «Via Dante Alighieri», «Via Roma» is
  never «Via Roma Antica»); if both have a type of street it must be the same («Via Roma» is not «Piazza Roma»);
- the street with the typed name wins over any other; among those, a house with the typed number wins over
  the street; a street counts when OSM does not know the number (the centre of the street is the position);
- a result that is neither a house with a number nor a street (a station, a shop with a similar name)
  never reaches this module: the driver drops it.
"""

import re
import unicodedata
from decimal import ROUND_HALF_UP, Decimal

from .base import HOUSE, PRECISION_NUMBER, PRECISION_STREET, STREET, Location

# Tipo di via, scritto per esteso: chiave = forma senza punti né accenti.
STREET_TYPES = frozenset(
    {
        "via",
        "viale",
        "piazza",
        "piazzale",
        "corso",
        "largo",
        "vicolo",
        "strada",
        "stradone",
        "borgo",
        "contrada",
        "localita",
        "frazione",
        "lungomare",
        "lungolago",
        "salita",
        "traversa",
        "circonvallazione",
        "galleria",
        "passaggio",
        "rampa",
        "calle",
        "campo",
        "riva",
        "ponte",
        "sentiero",
        "piazzetta",
        "vico",
        "vicoletto",
        "viuzza",
        "lungotevere",
        "lungarno",
        "discesa",
    }
)
# Parole che fanno di una via un'altra via: «Via Roma» non è «Via Nuova Roma», «Via Roma Antica» né «Via San Roma».
# Qualsiasi altra parola in più DAVANTI al cognome (il nome di battesimo, un titolo: «Via Goffredo Mameli»,
# «Via Camillo Benso di Cavour») non cambia la via. Anche i numeri («Via Roma 2») sono qualificatori.
QUALIFIERS = frozenset(
    (
        "nuova nuovo nuove nuovi vecchia vecchio vecchie vecchi antica antico antiche antichi vetus alta alto "
        "bassa basso nord sud est ovest centrale inferiore superiore interna interno esterna esterno prima "
        "seconda terza quarta quinta bis ter quater santo santa san sant sta sto privata privato comunale "
        "provinciale statale regionale vicinale ponte villa porta borgo piccola piccolo grande maggiore "
        "minore laterale cascina cascine monte colle fiume lago castello madonna chiesa mercato stazione "
        "nazionale case torre"
    ).split()
)
# Regnanti e papi: il numero dopo il nome fa parte del nome della via («Corso Vittorio Emanuele II»).
SOVEREIGNS = frozenset("emanuele umberto pio giovanni leone paolo benedetto clemente gregorio urbano".split())
# Un nome di persona usato da solo come via: «Via Dante» è «Via Dante Alighieri», «Via Leonardo» è
# «Via Leonardo da Vinci». Solo così le parole in più DIETRO l'ultima scritta sono ammesse: «Via Garibaldi»
# non è «Via Garibaldi Giuseppe».
ALONE_NAMES = frozenset(
    "dante leonardo michelangelo raffaello cristoforo galileo giotto tiziano donatello caravaggio".split()
)
MONTHS = frozenset(
    "gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre dicembre".split()
)
# Lettera sola che è un numero romano davanti a un mese («Via I Maggio», «Via V Novembre»), non un articolo.
_ROMAN_LETTERS = {"i": "1", "v": "5", "x": "10"}
# Abbreviazioni (senza punti) -> parole intere. «S.P.» e «S.S.» sono strade provinciali e statali.
ABBREVIATIONS = {
    "vl": ("viale",),
    "vle": ("viale",),
    "pza": ("piazza",),
    "pzza": ("piazza",),
    "ple": ("piazzale",),
    "pzle": ("piazzale",),
    "cso": ("corso",),
    "lgo": ("largo",),
    "str": ("strada",),
    "vlo": ("vicolo",),
    "vic": ("vicolo",),
    "bgo": ("borgo",),
    "cda": ("contrada",),
    "fraz": ("frazione",),
    "loc": ("localita",),
    "sp": ("strada", "provinciale"),
    "ss": ("strada", "statale"),
    "sr": ("strada", "regionale"),
    "sc": ("strada", "comunale"),
}
# Articoli, preposizioni ed elisioni: non distinguono una via dall'altra («Piazza Duomo» = «Piazza del Duomo»).
FILLERS = frozenset(
    {
        "di",
        "de",
        "del",
        "della",
        "dello",
        "dei",
        "degli",
        "delle",
        "da",
        "dal",
        "dalla",
        "dai",
        "dall",
        "dell",
        "d",
        "il",
        "lo",
        "la",
        "i",
        "gli",
        "le",
        "l",
        "al",
        "alla",
        "allo",
        "ai",
        "all",
        "in",
        "sul",
        "sulla",
        "su",
        "nel",
        "nella",
        "nell",
    }
)
SAINTS = frozenset({"s", "san", "santa", "santo", "sant", "sta", "sto"})
# Dopo questi nomi un numero fa parte del nome («Strada Statale 36»), non è un civico.
_NUMBERED_ROADS = frozenset({"statale", "provinciale", "regionale", "comunale", "vicinale"})

# Dopo il civico: interno, scala, piano, palazzo... («10 int. 3», «10 scala B piano 2»): non fanno parte del civico.
_UNIT = (
    r"(?:[\s,]+(?:interno|int|scala|sc|piano|palazzo|pal|edificio|ed|lotto|appartamento|app|blocco|torre|corpo)"
    r"\.?\s*[a-z0-9]{1,4})"
)
_NUMBER = re.compile(
    r"(?:^|[\s,]+)(?:n\.?|nr\.?|n°|num\.?|civico)?\s*"
    r"(?P<number>\d+(?:\s*[/-]?\s*(?:bis|ter|quater|[a-z])(?![a-z]))?(?:\s*[/-]\s*\d+)?)" + _UNIT + r"*\s*$"
)
# «snc», «s.n.c.», «sn», «s.n.», «senza numero»: il civico non c'è.
_NO_NUMBER = re.compile(r"[\s,]+(?:snc|sn|s\.n\.c\.?|s\.n\.?|s/n|senza\s+(?:numero|civico))\s*$")
_WORD = re.compile(r"[^\W_]+")
_NUMBER_PARTS = re.compile(r"[;,]")
_MICRO = Decimal("0.0000001")


def _plain(text):
    """Lowercase without accents; the rest of the characters stay."""
    text = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(char for char in text if not unicodedata.combining(char)).casefold()


def normalize(text):
    """«Cantù'», «CANTU» and «  Cantù » are the same: no accents, case, apostrophes, punctuation or double spaces."""
    return " ".join(_WORD.findall(_plain(text)))


class ParsedStreet:
    """
    A street line taken apart. `type` is None when it has none; `number` is the house number as typed;
    `words` are the significant words; `text` is the street without the number, to ask the service.
    """

    def __init__(self, text):
        text = _NO_NUMBER.sub("", _plain(text).strip()).strip()
        self.number = ""
        # `numbered`: strada con il numero nel nome («Strada Statale 36»), che ha nomi lunghi dietro.
        self.numbered = False
        match = _NUMBER.search(text)
        if match:
            self.number, rest = match.group("number"), text[: match.start()]
        else:
            rest = text
        tail_number = bool(self.number)
        words = self._words(rest, tail_number)
        if self.number and words and words[-1] in _NUMBERED_ROADS:
            digits = re.sub(r"\D.*", "", self.number)
            words.append(digits)
            rest, self.number, self.numbered = f"{rest} {digits}", "", True
            tail_number = False
        # La via senza il civico, con il tipo scritto per esteso: serve a chiedere solo la via al servizio.
        self.text = expand_abbreviations(rest, tail_number).strip(" ,")
        self.type = None
        if words and words[0] in STREET_TYPES:
            self.type = words.pop(0)
        if len(words) > 1 and words[0] in _ROMAN_LETTERS and words[1] in MONTHS:
            # «I Maggio»: la «i» non è l'articolo, è il numero romano.
            words[0] = _ROMAN_LETTERS[words[0]]
        self.words = [word for word in words if word not in FILLERS]

    @staticmethod
    def _words(text, tail_number=False):
        words = []
        tokens = [token for token in re.split(r"[\s,]+", text) if token]
        for token, expanded in zip(tokens, _expand_all(tokens, tail_number), strict=True):
            if expanded:
                words.extend(expanded)
            else:
                words.extend(_canonical_word(word) for word in _WORD.findall(token))
        return words


def _key(token):
    return token.replace(".", "").strip("'’`´,").casefold()


def _expand_all(tokens, tail_number=False):
    """
    For each token the words of its abbreviation, or None. The dots inside («v.le», «p.za») are
    recognized before splitting. «SS» followed by a number is the state road, followed by a word it is
    «Santissima» («SS. Annunziata»); `tail_number` says that a number came after the last token.
    """
    result = []
    for index, token in enumerate(tokens):
        key = _key(token)
        if key == "ss":
            following = _key(tokens[index + 1]) if index + 1 < len(tokens) else ""
            numeric = following[:1].isdigit() if following else tail_number
            result.append(("strada", "statale") if numeric else ("santissima",))
        elif key in ABBREVIATIONS:
            result.append(ABBREVIATIONS[key])
        elif key == "v" and index == 0:
            # «V.» in testa è «Via»; altrove è l'iniziale di un nome.
            result.append(("via",))
        else:
            result.append(None)
    return result


def expand_abbreviations(text, tail_number=False):
    """
    The street line with the abbreviations of the type written out («V.le Monza 100» -> «viale Monza 100»):
    the service does not know them, so the query is made with this text.
    """
    tokens = str(text or "").split()
    return " ".join(
        " ".join(words or (token,)) for token, words in zip(tokens, _expand_all(tokens, tail_number), strict=True)
    )


_ROMAN = re.compile(r"(?=[ivx]{2})(x{0,3})(ix|iv|v?i{0,3})")
_ROMAN_VALUES = {"i": 1, "v": 5, "x": 10}
# Le date e i numeri delle vie in lettere: «Vittorio Emanuele II» è «... Secondo», «IV Novembre» è «Quattro Novembre»,
# «Primo Maggio» è «1 Maggio». Le parole di un nome proprio («Sei», «Tre») valgono uguale da una parte e dall'altra.
_NUMBER_WORDS = {
    **{
        word: str(number)
        for number, word in enumerate(
            (
                "uno due tre quattro cinque sei sette otto nove dieci undici dodici tredici quattordici quindici "
                "sedici diciassette diciotto diciannove venti ventuno ventidue ventitre ventiquattro venticinque "
                "ventisei ventisette ventotto ventinove trenta trentuno"
            ).split(),
            start=1,
        )
    },
    "primo": "1",
    "secondo": "2",
    "terzo": "3",
    "ventitreesimo": "23",
}


def _canonical_word(word):
    """«xx» -> «20», «ii» -> «2», «secondo» -> «2»: the same street written in the two ways is the same."""
    if word in _NUMBER_WORDS:
        return _NUMBER_WORDS[word]
    # Solo numeri romani fino a 39 con almeno due lettere: «di», «mi», «li», «c» sono parole, non numeri.
    match = _ROMAN.fullmatch(word)
    if not match:
        return word
    total = 0
    for char, following in zip(word, [*word[1:], ""], strict=True):
        value = _ROMAN_VALUES[char]
        total += -value if following and _ROMAN_VALUES[following] > value else value
    return str(total)


def _word_matches(typed, found):
    if typed == found:
        return True
    # Iniziale («G. Garibaldi», «S. Pietro») contro la parola intera: solo lettere, «5» non è «52» né «1» è «10».
    if len(typed) == 1 and typed.isalpha() and found.startswith(typed):
        return True
    if len(found) == 1 and found.isalpha() and typed.startswith(found):
        return True
    return typed in SAINTS and found in SAINTS


def street_score(typed, found):
    """
    How well the street of a result fits the typed one: 2 the same words, 1 the result has more words, 0
    not a match. More words are accepted when they come before the last typed word and are not
    qualifiers («Via Garibaldi» is «Via Giuseppe Garibaldi», «Via Cavour» is «Via Camillo Benso di
    Cavour»), after it only if the last typed word is a person's name used alone («Via Dante» is «Via
    Dante Alighieri»); a numbered road, «Strada Statale 36», may have any name after. «Via Roma» is not
    «Via Roma Antica» nor «Via Nuova Roma»: a wrong point is worse than a not found.
    Both arguments are ParsedStreet.
    """
    if not typed.words:
        return 0
    if typed.type and found.type and typed.type != found.type:
        return 0
    if len(found.words) < len(typed.words):
        # Il contrario: scritto «Via Giuseppe Mazzini», in OSM solo «Via Mazzini». Vale meno del nome identico.
        aligned = _align(found.words, typed.words)
        if aligned is None or aligned[1] or _qualified(aligned[0]):
            return 0
        return 0.5
    if len(found.words) == len(typed.words):
        matched = all(any(_word_matches(word, other) for other in found.words) for word in typed.words)
        return 2 if matched else 0
    if typed.numbered:
        tail_ok = all(_word_matches(word, other) for word, other in zip(typed.words, found.words, strict=False))
        return 1 if tail_ok else 0
    aligned = _align(typed.words, found.words)
    if aligned is None:
        return 0
    before, after = aligned
    last = typed.words[-1]
    # Un solo numero dietro il nome di un regnante o di un papa: «Vittorio Emanuele» è «Vittorio Emanuele II»,
    # «Papa Giovanni» è «Papa Giovanni XXIII». «Via Roma» non è «Via Roma 2».
    if len(after) == 1 and last in SOVEREIGNS and (after[0].isdigit() or after[0] in _ROMAN_LETTERS):
        after = []
    if _qualified((*before, *after)):
        return 0
    if after and (before or last not in ALONE_NAMES or len(after) > 2):
        return 0
    return 1


def _qualified(words):
    return any(word in QUALIFIERS or word.isdigit() for word in words)


def _align(short, long):
    """
    (words of `long` before the last matched one, words after it) when the words of `short` are in `long`
    in the same order, else None. The words in between count as before.
    """
    position, before, after = 0, [], []
    for other in long:
        if position < len(short) and _word_matches(short[position], other):
            position += 1
        elif position < len(short):
            before.append(other)
        else:
            after.append(other)
    return (before, after) if position == len(short) else None


def same_city(city, places):
    wanted = normalize(city)
    return bool(wanted) and any(normalize(place) == wanted for place in places)


def _postcode_key(value):
    return "".join(char for char in str(value or "") if char.isalnum()).casefold()


def confirmed_postcode(postcode, found):
    """True only when both sides have a postcode and it is the same: the service must say it, not be silent."""
    return bool(_postcode_key(postcode)) and bool(found) and same_postcode(postcode, found)


def same_postcode(postcode, found):
    """True without a postcode on one side: the service does not always give it."""
    postcode = "".join(char for char in str(postcode or "") if char.isalnum()).casefold()
    codes = {"".join(char for char in part if char.isalnum()).casefold() for part in re.split(r"[;,\s]+", found or "")}
    codes.discard("")
    return not postcode or not codes or postcode in codes


def _number_key(value):
    return "".join(char for char in _plain(value) if char.isalnum())


_RANGE = re.compile(r"\s*(\d+)\s*[/-]\s*(\d+)\s*")


def _number_keys(value):
    """The keys of a house number: «10/A» -> {10a}; a range «10-12» or «10/12» -> its two ends {10, 12}."""
    keys = set()
    for part in _NUMBER_PARTS.split(value or ""):
        match = _RANGE.fullmatch(part)
        keys.update(match.groups() if match else (_number_key(part),))
    keys.discard("")
    return keys


def same_number(typed, found):
    """
    «10/A», «10 a» and «10A» are the same; OSM may list more numbers separated by «;». With a range on
    either side («10-12», «10/12») one end that is also an end or a number of the other side is enough.
    """
    return bool(_number_keys(typed) & _number_keys(found))


def _location(candidate, precision):
    latitude = Decimal(repr(candidate.latitude)).quantize(_MICRO, rounding=ROUND_HALF_UP)
    longitude = Decimal(repr(candidate.longitude)).quantize(_MICRO, rounding=ROUND_HALF_UP)
    if not (Decimal(-90) <= latitude <= Decimal(90) and Decimal(-180) <= longitude <= Decimal(180)):
        return None
    return Location(latitude, longitude, precision)


def choose(candidates, street, postal_code, city, country):
    """
    The position of the best result that matches the address, or None. The street whose name is the typed
    one wins over any other; among results with the same name a house with the typed number wins over a street.
    A result with the right postcode wins simply because those with another one are not candidates.
    """
    typed = ParsedStreet(street)
    country = (country or "").upper()
    best_key, best = None, None
    for candidate in candidates:
        if candidate.country != country:
            continue
        if not same_postcode(postal_code, candidate.postcode):
            continue
        # La frazione o il quartiere vale come città solo se il CAP del servizio lo conferma.
        if not same_city(city, candidate.places) and not (
            same_city(city, candidate.localities) and confirmed_postcode(postal_code, candidate.postcode)
        ):
            continue
        score = street_score(typed, ParsedStreet(candidate.street))
        if not score:
            continue
        if candidate.kind == HOUSE:
            if not same_number(typed.number, candidate.house_number):
                continue
            tier, precision = 2, PRECISION_NUMBER
        elif candidate.kind == STREET:
            tier, precision = 1, PRECISION_STREET
        else:
            continue
        location = _location(candidate, precision)
        if location is None:
            continue
        # Prima il nome più somigliante (la via «Via Roma» batte la casa di un'altra via), poi la casa sulla via;
        # a parità il primo risultato del servizio, che li ordina per pertinenza.
        if best_key is None or (score, tier) > best_key:
            best_key, best = (score, tier), location
    return best
