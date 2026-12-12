"""The comparison of the typed address with the results of the service: pure functions, no network."""

from decimal import Decimal

from django.test import SimpleTestCase

from fmc_django.common.integrations.geocoding import matching
from fmc_django.common.integrations.geocoding.base import (
    HOUSE,
    PRECISION_NUMBER,
    PRECISION_STREET,
    STREET,
    Candidate,
)
from fmc_django.common.integrations.geocoding.matching import ParsedStreet, street_score


def candidate(
    kind=STREET, street="Via Roma", number="", postcode="20832", places=("Desio",), country="IT", localities=(), **point
):
    return Candidate(
        kind=kind,
        street=street,
        house_number=number,
        postcode=postcode,
        places=tuple(places),
        localities=tuple(localities),
        country=country,
        latitude=point.get("lat", 45.6),
        longitude=point.get("lon", 9.2),
    )


def score(typed, found):
    return street_score(ParsedStreet(typed), ParsedStreet(found))


class NormalizeTests(SimpleTestCase):
    def test_accents_case_apostrophes_and_spaces_are_ignored(self):
        for text in ("Cantù", "CANTU", "  cantu'  ", "Cantù'", "cantu’"):
            self.assertEqual(matching.normalize(text), "cantu", text)

    def test_apostrophe_and_hyphen_become_a_space(self):
        self.assertEqual(matching.normalize("Reggio  nell'Emilia"), "reggio nell emilia")
        self.assertEqual(matching.normalize("Reggio nell Emilia"), "reggio nell emilia")
        self.assertEqual(matching.normalize("Cernusco sul-Naviglio"), "cernusco sul naviglio")

    def test_empty_values(self):
        self.assertEqual(matching.normalize(None), "")
        self.assertEqual(matching.normalize(" . "), "")


class ParsedStreetTests(SimpleTestCase):
    def test_number_is_taken_from_the_end(self):
        for text, number in (
            ("Via Roma 10", "10"),
            ("Via Roma, 10", "10"),
            ("Via Roma n. 10", "10"),
            ("Via Roma 10/A", "10/a"),
            ("Via Roma 10 A", "10 a"),
            ("Via Roma 10bis", "10bis"),
            ("Via Alberto Gabellini, 15", "15"),
            ("Via Roma 10 int. 3", "10"),
            ("Via Roma 10 interno 3", "10"),
            ("Via Roma 10, scala B", "10"),
            ("Via Roma 10 piano 2", "10"),
            ("Via Roma 10 pal. C", "10"),
            ("Via Roma 10/A scala B int. 12", "10/a"),
            ("Via Roma 10 A int 3", "10 a"),
        ):
            parsed = ParsedStreet(text)
            self.assertEqual(parsed.number, number, text)
            self.assertNotIn(number.split()[0], parsed.words, text)

    def test_streets_named_like_a_unit_keep_their_name(self):
        # «torre», «piano», «scala», «interna» sono nomi di vie; l'interno vale solo dopo il civico.
        for text, words, number in (
            ("Via Torre 5", ["torre"], "5"),
            ("Via Piano 3", ["piano"], "3"),
            ("Via Scala 4", ["scala"], "4"),
            ("Via Interna 2", ["interna"], "2"),
            ("Via Torre", ["torre"], ""),
            ("Via Scala 4 scala B", ["scala"], "4"),
            ("Via Piano 3 piano 2", ["piano"], "3"),
        ):
            parsed = ParsedStreet(text)
            self.assertEqual((parsed.words, parsed.number), (words, number), text)

    def test_number_ranges_and_suffixes(self):
        for text, number in (
            ("Via Roma 10-12", "10-12"),
            ("Via Roma 10/12", "10/12"),
            ("Via Roma 10 - 12", "10 - 12"),
            ("Via Roma 10 bis", "10 bis"),
            ("Via Roma 10 A", "10 a"),
            ("Via Roma 10-12 int. 3", "10-12"),
        ):
            parsed = ParsedStreet(text)
            self.assertEqual((parsed.number, parsed.words), (number, ["roma"]), text)

    def test_missing_number_is_not_a_number(self):
        for text in (
            "Via Roma snc",
            "Via Roma, SNC",
            "Via Roma s.n.c.",
            "Via Roma sn",
            "Via Roma s.n.",
            "Via Roma S.N.C",
        ):
            parsed = ParsedStreet(text)
            self.assertEqual((parsed.number, parsed.words, parsed.text), ("", ["roma"], "via roma"), text)
        # «S. Nicola» è un nome, non «senza numero».
        self.assertEqual(ParsedStreet("Via S. Nicola").words, ["s", "nicola"])

    def test_number_inside_the_name_is_not_a_house_number(self):
        parsed = ParsedStreet("Via 4 Novembre")
        self.assertEqual(parsed.number, "")
        self.assertEqual(parsed.words, ["4", "novembre"])
        self.assertEqual(ParsedStreet("Via XX Settembre 5").number, "5")

    def test_numbered_roads_keep_their_number(self):
        parsed = ParsedStreet("Strada Statale 36")
        self.assertEqual(parsed.number, "")
        self.assertEqual(parsed.words, ["statale", "36"])

    def test_types_and_abbreviations(self):
        for text, kind in (
            ("Via Roma", "via"),
            ("V.le Monza", "viale"),
            ("Vle Monza", "viale"),
            ("P.za Duomo", "piazza"),
            ("P.zza Duomo", "piazza"),
            ("C.so Italia", "corso"),
            ("L.go Gaslini", "largo"),
            ("V. Roma", "via"),
            ("Roma", None),
            ("Piazzetta Roma", "piazzetta"),
            ("Vico Roma", "vico"),
            ("Vicoletto Roma", "vicoletto"),
            ("Viuzza Roma", "viuzza"),
            ("Lungotevere Roma", "lungotevere"),
            ("Lungarno Roma", "lungarno"),
            ("Discesa Roma", "discesa"),
        ):
            self.assertEqual(ParsedStreet(text).type, kind, text)

    def test_ss_is_the_state_road_before_a_number_and_santissima_before_a_word(self):
        self.assertEqual(ParsedStreet("SS. 36").words, ["statale", "36"])
        self.assertEqual(ParsedStreet("S.S. 36 km 5").type, "strada")
        self.assertEqual(ParsedStreet("SS 36").text, "strada statale 36")
        self.assertEqual(ParsedStreet("Via SS. Annunziata 5").words, ["santissima", "annunziata"])
        self.assertEqual(ParsedStreet("Piazza SS. Annunziata").words, ["santissima", "annunziata"])
        self.assertTrue(score("Via SS. Annunziata", "Via Santissima Annunziata"))

    def test_articles_and_elisions_do_not_count(self):
        self.assertEqual(ParsedStreet("Piazza del Duomo").words, ["duomo"])
        self.assertEqual(ParsedStreet("Via Massimo d'Azeglio").words, ["massimo", "azeglio"])
        self.assertEqual(ParsedStreet("Via dell'Industria").words, ["industria"])

    def test_street_without_number_for_the_service(self):
        self.assertEqual(ParsedStreet("V.le Monza, 100").text, "viale monza")


class StreetScoreTests(SimpleTestCase):
    def test_same_street_written_in_other_ways(self):
        for typed, found in (
            ("Via Roma", "Via Roma"),
            ("Piazza Duomo", "Piazza del Duomo"),
            ("V.le Monza", "Viale Monza"),
            ("P.za Duomo", "Piazza del Duomo"),
            ("C.so Matteotti", "Corso Giacomo Matteotti"),
            ("Via G. Garibaldi", "Via Giuseppe Garibaldi"),
            ("Via S. Pietro", "Via San Pietro"),
            ("Via San Pietro", "Via S. Pietro"),
            ("Via Sant'Apollinare", "Via Santo Apollinare"),
            ("Via XX Settembre", "Via Venti Settembre"),
            ("Via 20 Settembre", "Via XX Settembre"),
            ("Via IV Novembre", "Via Quattro Novembre"),
            ("Corso Vittorio Emanuele II", "Corso Vittorio Emanuele Secondo"),
            ("Via Cantù", "Via CANTU"),
            ("Via Roma", "Roma"),
        ):
            self.assertTrue(score(typed, found), f"{typed} / {found}")

    def test_different_streets(self):
        for typed, found in (
            ("Via Roma", "Piazza Roma"),
            ("Viale Monza", "Via Monza"),
            ("Via Roma", "Via Milano"),
            ("Via Garibaldi", "Via Mazzini"),
            ("Via Roma 10", "Via Romagna"),
            ("Via", "Via Roma"),
            # Parole in più che non sono un nome di persona davanti al cognome: un'altra via.
            ("Via Roma", "Via Roma Antica"),
            ("Via Roma", "Via Roma Vecchia"),
            ("Via Roma", "Via Nuova Roma"),
            ("Via Garibaldi", "Via Garibaldi Giuseppe"),
            # L'iniziale vale solo fra lettere: un numero non è l'iniziale di un altro.
            ("SP 5", "Strada Provinciale 52"),
            ("Via 1 Maggio", "Via 10 Maggio"),
            ("Via 10 Maggio", "Via 1 Maggio"),
        ):
            self.assertFalse(score(typed, found), f"{typed} / {found}")

    def test_words_before_the_surname_are_accepted(self):
        # Qualsiasi nome o titolo davanti al cognome, anche quelli che nessun elenco conterrebbe.
        for typed, found in (
            ("Via Garibaldi", "Via Giuseppe Garibaldi"),
            ("Via Manzoni", "Via Alessandro Manzoni"),
            ("Via Cervi", "Via Fratelli Cervi"),
            ("Via Don Sturzo", "Via Don Luigi Sturzo"),
            ("Via Mameli", "Via Goffredo Mameli"),
            ("Via Cavour", "Via Camillo Benso di Cavour"),
            ("Via Carducci", "Via Giosue Carducci"),
            ("Via Foscolo", "Via Ugo Foscolo"),
            ("Via Galilei", "Via Galileo Galilei"),
            ("Via Moro", "Via Aldo Moro"),
            ("Via Tasso", "Via Torquato Tasso"),
        ):
            self.assertEqual(score(typed, found), 1, f"{typed} / {found}")

    def test_a_number_after_a_sovereign_or_a_pope_is_part_of_the_name(self):
        for typed, found in (
            ("Corso Vittorio Emanuele", "Corso Vittorio Emanuele II"),
            ("Corso Vittorio Emanuele", "Corso Vittorio Emanuele Secondo"),
            ("Via Umberto", "Via Umberto Primo"),
            ("Via Papa Giovanni", "Via Papa Giovanni XXIII"),
            ("Via Pio", "Via Pio X"),
            ("Via Pio", "Via Pio IX"),
            ("Via Emanuele", "Via Vittorio Emanuele III"),
        ):
            self.assertEqual(score(typed, found), 1, f"{typed} / {found}")
        for typed, found in (
            ("Via Roma", "Via Roma II"),
            ("Via Garibaldi", "Via Garibaldi III"),
            ("Via Umberto", "Via Umberto Secondo Nuova"),
            ("Via Pio", "Via Pio X Nuova"),
        ):
            self.assertFalse(score(typed, found), f"{typed} / {found}")

    def test_more_words_typed_than_in_the_result_score_less_than_the_identical_name(self):
        for typed, found in (
            ("Via Giuseppe Mazzini", "Via Mazzini"),
            ("Via Giuseppe Garibaldi", "Via Garibaldi"),
            ("Via G. Mazzini", "Via Mazzini"),
            ("Via Camillo Benso di Cavour", "Via Cavour"),
        ):
            self.assertEqual(score(typed, found), 0.5, f"{typed} / {found}")
        self.assertGreater(score("Via Mazzini", "Via Mazzini"), score("Via Giuseppe Mazzini", "Via Mazzini"))
        for typed, found in (
            ("Via Nuova Roma", "Via Roma"),
            ("Via Santa Roma", "Via Roma"),
            ("Via Roma Antica", "Via Roma"),
            ("Via Monte Grappa", "Via Grappa"),
            ("Via Giuseppe Mazzini", "Via Giuseppe Verdi"),
        ):
            self.assertFalse(score(typed, found), f"{typed} / {found}")

    def test_qualifiers_make_another_street(self):
        for typed, found in (
            ("Via Roma", "Via Cascina Roma"),
            ("Via Roma", "Via Monte Roma"),
            ("Via Roma", "Via Colle Roma"),
            ("Via Roma", "Via Fiume Roma"),
            ("Via Roma", "Via Lago Roma"),
            ("Via Roma", "Via Castello Roma"),
            ("Via Roma", "Via Madonna Roma"),
            ("Via Roma", "Via Chiesa Roma"),
            ("Via Roma", "Via Mercato Roma"),
            ("Via Roma", "Via Stazione Roma"),
            ("Via Roma", "Via Nazionale Roma"),
            ("Via Roma", "Via Case Roma"),
            ("Via Roma", "Via Torre Roma"),
            ("Via Grappa", "Via Monte Grappa"),
            ("Via Roma", "Via Nuova Roma"),
            ("Via Roma", "Via Vecchia Roma"),
            ("Via Roma", "Via Antica Roma"),
            ("Via Roma", "Via Alta Roma"),
            ("Via Roma", "Via Bassa Roma"),
            ("Via Roma", "Via Vetus Roma"),
            ("Via Roma", "Via Santa Roma"),
            ("Via Pietro", "Via San Pietro"),
            ("Via Roma", "Via Privata Roma"),
            ("Via Roma", "Via Provinciale Roma"),
            ("Via Roma", "Via Villa Roma"),
            ("Via Roma", "Via Ponte Roma"),
            ("Via Roma", "Via Porta Roma"),
            ("Via Roma", "Via Nord Roma"),
            ("Via Roma", "Via Inferiore Roma"),
            ("Via Roma", "Via Seconda Roma"),
            ("Via Roma", "Via Roma bis"),
            ("Via Roma", "Via Roma Antica"),
            ("Via Mazzini", "Via Giuseppe Mazzini Nuova"),
        ):
            self.assertFalse(score(typed, found), f"{typed} / {found}")

    def test_words_after_are_accepted_only_for_a_name_used_alone(self):
        for typed, found in (
            ("Via Dante", "Via Dante Alighieri"),
            ("Via Leonardo", "Via Leonardo da Vinci"),
            ("Via Michelangelo", "Via Michelangelo Buonarroti"),
            ("Via Raffaello", "Via Raffaello Sanzio"),
            ("Via Cristoforo", "Via Cristoforo Colombo"),
            ("Via Galileo", "Via Galileo Galilei"),
        ):
            self.assertEqual(score(typed, found), 1, f"{typed} / {found}")
        for typed, found in (
            ("Via Garibaldi", "Via Garibaldi Giuseppe"),
            ("Via Roma", "Via Roma Capitale"),
            ("Via Dante", "Via Dante Nuova"),
            ("Via Galilei", "Via Galilei Galileo"),
        ):
            self.assertFalse(score(typed, found), f"{typed} / {found}")

    def test_identical_name_scores_more_than_any_longer_one(self):
        self.assertEqual(score("Via Dante", "Via Dante"), 2)
        self.assertGreater(score("Via Dante", "Via Dante"), score("Via Dante", "Via Dante Alighieri"))
        self.assertGreater(score("Via Mameli", "Via Mameli"), score("Via Mameli", "Via Goffredo Mameli"))

    def test_roman_numeral_before_a_month_is_not_an_article(self):
        typed = "Via I Maggio"
        for found in ("Via I Maggio", "Via 1 Maggio", "Via Primo Maggio", "Via 1° Maggio"):
            self.assertTrue(score(typed, found), found)
        for text, found in (
            ("Via 1 Maggio", "Via I Maggio"),
            ("Via Primo Maggio", "Via I Maggio"),
            ("Via XXV Aprile", "Via 25 Aprile"),
            ("Via 25 Aprile", "Via XXV Aprile"),
            ("Via XX Settembre", "Via 20 Settembre"),
            ("Via V Novembre", "Via 5 Novembre"),
            ("Via X Giugno", "Via 10 Giugno"),
        ):
            self.assertTrue(score(text, found), f"{text} / {found}")
        self.assertEqual(ParsedStreet("Via I Maggio").words, ["1", "maggio"])
        self.assertFalse(score("Via I Maggio", "Via 10 Maggio"))
        # Fuori da un mese «i» resta un articolo.
        self.assertEqual(ParsedStreet("Via i Tigli").words, ["tigli"])

    def test_numbered_road_may_have_a_long_name_after_the_number(self):
        self.assertEqual(score("SS 36", "Strada Statale 36 del Lago di Como e dello Spluga"), 1)
        self.assertFalse(score("SS 36", "Strada Statale 38 dello Stelvio"))
        self.assertTrue(score("Strada Provinciale 5", "Strada Provinciale 5"))
        self.assertFalse(score("Strada Provinciale 5", "Strada Provinciale 52"))

    def test_initial_matches_a_letter_only(self):
        self.assertTrue(score("Via G. Garibaldi", "Via Giuseppe Garibaldi"))
        self.assertFalse(matching._word_matches("1", "10"))
        self.assertFalse(matching._word_matches("5", "52"))
        self.assertFalse(matching._word_matches("52", "5"))

    def test_same_words_score_more_than_a_longer_name(self):
        self.assertGreater(score("Via Garibaldi", "Via Garibaldi"), score("Via Garibaldi", "Via Giuseppe Garibaldi"))

    def test_words_that_look_like_roman_numerals_are_not_changed(self):
        # «di», «mi», «li», «c» sono parole, non numeri romani.
        self.assertEqual(ParsedStreet("Via Mi Li C").words, ["mi", "li", "c"])


class PartsTests(SimpleTestCase):
    def test_city_is_compared_without_accents_or_case(self):
        self.assertTrue(matching.same_city("CANTU'", ["Cantù"]))
        self.assertTrue(matching.same_city("Desio", ["Bobbiate", "desio"]))
        self.assertFalse(matching.same_city("Milano", ["Cambiago"]))
        self.assertFalse(matching.same_city("", ["Cambiago"]))

    def test_postcode_is_compared_when_both_sides_have_one(self):
        self.assertTrue(matching.same_postcode("20832", "20832"))
        self.assertTrue(matching.same_postcode("20832", "20833;20832"))
        self.assertTrue(matching.same_postcode("20832", ""))
        self.assertTrue(matching.same_postcode("", "20832"))
        self.assertFalse(matching.same_postcode("20832", "20100"))

    def test_house_number(self):
        for typed, found in (
            ("10/a", "10A"),
            ("10 a", "10/A"),
            ("12", "12"),
            ("12", "10;12"),
            ("10 bis", "10bis"),
            # Intervalli: vale uno dei due estremi, da una parte o dall'altra.
            ("10-12", "10"),
            ("10-12", "12"),
            ("10/12", "12"),
            ("10", "10-12"),
            ("12", "10-12"),
            ("10-12", "12-14"),
        ):
            self.assertTrue(matching.same_number(typed, found), f"{typed} / {found}")
        for typed, found in (
            ("12", "120"),
            ("12", ""),
            ("", "12"),
            ("12", "21"),
            ("10-12", "11"),
            ("10-12", "1012"),
            ("10", "100-102"),
            ("10/a", "10"),
        ):
            self.assertFalse(matching.same_number(typed, found), f"{typed} / {found}")


class ChooseTests(SimpleTestCase):
    def choose(self, candidates, street="Via Roma 10", postal_code="20832", city="Desio", country="IT"):
        return matching.choose(candidates, street, postal_code, city, country)

    def test_street_gives_the_centre_of_the_street_when_the_number_is_missing(self):
        found = self.choose([candidate(lat=45.1234567891, lon=9.5)])
        self.assertEqual(found.precision, PRECISION_STREET)
        self.assertEqual(found.latitude, Decimal("45.1234568"))
        self.assertEqual(found.longitude, Decimal("9.5000000"))

    def test_house_with_the_number_wins_over_the_street(self):
        found = self.choose(
            [
                candidate(lat=1.0),
                candidate(kind=HOUSE, number="10", lat=2.0),
                candidate(kind=HOUSE, number="10", lat=3.0),
            ]
        )
        self.assertEqual((found.precision, found.latitude), (PRECISION_NUMBER, Decimal("2.0000000")))

    def test_house_with_another_number_is_not_used(self):
        found = self.choose([candidate(kind=HOUSE, number="12", lat=2.0), candidate(lat=1.0)])
        self.assertEqual((found.precision, found.latitude), (PRECISION_STREET, Decimal("1.0000000")))
        self.assertIsNone(self.choose([candidate(kind=HOUSE, number="12")]))

    def test_range_uses_a_house_with_one_end_otherwise_the_centre_of_the_street(self):
        houses = [candidate(kind=HOUSE, number="12", lat=2.0), candidate(lat=1.0)]
        found = self.choose(houses, street="Via Roma 10-12")
        self.assertEqual((found.precision, found.latitude), (PRECISION_NUMBER, Decimal("2.0000000")))
        found = self.choose([candidate(kind=HOUSE, number="14", lat=2.0), candidate(lat=1.0)], street="Via Roma 10-12")
        self.assertEqual((found.precision, found.latitude), (PRECISION_STREET, Decimal("1.0000000")))

    def test_house_is_not_used_without_a_typed_number(self):
        self.assertIsNone(self.choose([candidate(kind=HOUSE, number="10")], street="Via Roma"))

    def test_exact_name_wins_over_a_longer_one(self):
        found = self.choose([candidate(street="Via Roma Vecchia", lat=1.0), candidate(street="Via Roma", lat=2.0)])
        self.assertEqual(found.latitude, Decimal("2.0000000"))

    def test_the_street_with_the_typed_name_wins_over_the_house_of_a_longer_name(self):
        found = self.choose([candidate(kind=HOUSE, street="Via Roma Antica", number="10", lat=1.0), candidate(lat=2.0)])
        self.assertEqual((found.precision, found.latitude), (PRECISION_STREET, Decimal("2.0000000")))

    def test_exact_street_wins_over_the_house_of_a_street_with_a_longer_name(self):
        # Il nome identico vince sempre: la casa «Via Giuseppe Garibaldi 10» è su un'altra via.
        found = self.choose(
            [
                candidate(kind=HOUSE, street="Via Giuseppe Garibaldi", number="10", lat=1.0),
                candidate(street="Via Garibaldi", lat=2.0),
            ],
            street="Via Garibaldi 10",
        )
        self.assertEqual((found.precision, found.latitude), (PRECISION_STREET, Decimal("2.0000000")))
        # Senza la via identica la casa sulla via più lunga vale.
        found = self.choose(
            [candidate(kind=HOUSE, street="Via Giuseppe Garibaldi", number="10", lat=1.0)], street="Via Garibaldi 10"
        )
        self.assertEqual((found.precision, found.latitude), (PRECISION_NUMBER, Decimal("1.0000000")))

    def test_the_street_typed_with_a_first_name_is_found_in_a_result_without_it(self):
        found = self.choose([candidate(street="Via Mazzini", lat=2.0)], street="Via Giuseppe Mazzini 5")
        self.assertEqual(found.latitude, Decimal("2.0000000"))
        # Il nome identico vince anche se la casa è sulla via senza il nome di battesimo.
        found = self.choose(
            [
                candidate(kind=HOUSE, street="Via Mazzini", number="5", lat=1.0),
                candidate(street="Via Giuseppe Mazzini", lat=2.0),
            ],
            street="Via Giuseppe Mazzini 5",
        )
        self.assertEqual((found.precision, found.latitude), (PRECISION_STREET, Decimal("2.0000000")))
        self.assertIsNone(self.choose([candidate(street="Via Roma")], street="Via Nuova Roma 5"))

    def test_a_longer_name_alone_is_not_found(self):
        self.assertIsNone(self.choose([candidate(kind=HOUSE, street="Via Roma Antica", number="10")]))
        self.assertIsNone(self.choose([candidate(street="Via Nuova Roma")]))

    def test_a_person_name_before_the_surname_is_found_when_it_is_the_only_one(self):
        found = self.choose([candidate(street="Via Giuseppe Garibaldi", lat=2.0)], street="Via Garibaldi 5")
        self.assertEqual(found.latitude, Decimal("2.0000000"))

    def test_result_with_the_right_postcode_wins_among_streets_of_the_same_name(self):
        found = self.choose(
            [
                candidate(street="Viale Monza", postcode="20125", places=("Milano",), lat=1.0),
                candidate(street="Viale Monza", postcode="20128", places=("Milano",), lat=2.0),
            ],
            street="Viale Monza 200",
            postal_code="20128",
            city="Milano",
        )
        self.assertEqual(found.latitude, Decimal("2.0000000"))

    def test_first_result_wins_on_a_tie(self):
        found = self.choose([candidate(lat=1.0), candidate(lat=2.0)])
        self.assertEqual(found.latitude, Decimal("1.0000000"))

    def test_same_street_in_another_city_is_not_found(self):
        self.assertIsNone(self.choose([candidate(places=("Cambiago",), postcode="20040")]))

    def test_the_hamlet_counts_as_the_city_when_the_postcode_confirms_it(self):
        found = self.choose(
            [candidate(places=("Varese",), localities=("Bobbiate", "Molino Gaggio"), postcode="21100")],
            city="Bobbiate",
            postal_code="21100",
        )
        self.assertIsNotNone(found)

    def test_the_hamlet_is_not_the_city_without_a_confirmed_postcode(self):
        hamlet = {"places": ("Varese",), "localities": ("Bobbiate",)}
        # CAP non dato dal servizio, CAP non scritto, CAP diverso: la frazione da sola non basta.
        self.assertIsNone(self.choose([candidate(postcode="", **hamlet)], city="Bobbiate", postal_code="21100"))
        self.assertIsNone(self.choose([candidate(postcode="21100", **hamlet)], city="Bobbiate", postal_code=""))
        self.assertIsNone(self.choose([candidate(postcode="21100", **hamlet)], city="Bobbiate", postal_code="21101"))
        # Il comune vero resta valido anche senza CAP.
        self.assertIsNotNone(self.choose([candidate(postcode="", **hamlet)], city="Varese", postal_code="21100"))

    def test_wrong_postcode_is_not_found(self):
        self.assertIsNone(self.choose([candidate(postcode="20100")]))

    def test_postcode_not_given_by_the_service_is_not_checked(self):
        self.assertIsNotNone(self.choose([candidate(postcode="")]))

    def test_other_country_is_not_found(self):
        self.assertIsNone(self.choose([candidate(country="CH")]))
        self.assertIsNotNone(self.choose([candidate(country="CH")], country="ch"))

    def test_another_kind_of_result_is_never_a_street(self):
        self.assertIsNone(self.choose([candidate(kind="shop")]))

    def test_coordinates_out_of_limits_are_skipped(self):
        self.assertIsNone(self.choose([candidate(lat=91.0)]))
        self.assertIsNone(self.choose([candidate(lon=-180.5)]))
        self.assertIsNotNone(self.choose([candidate(lat=90.0, lon=-180.0)]))

    def test_street_without_significant_words_is_not_found(self):
        self.assertIsNone(self.choose([candidate()], street="Via"))
