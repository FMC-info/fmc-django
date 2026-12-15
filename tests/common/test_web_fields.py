"""
Serializer fields with a form of their own (common.serializers): the web address typed by a person,
the Google Maps embed address and the list of names edited as text.
"""

from unittest.mock import patch

from django.db import models
from django.test import SimpleTestCase
from django.utils import translation
from rest_framework import serializers

from fmc_django.common.metadata import RelationalMetadata
from fmc_django.common.serializers import GoogleMapsEmbedField, LinesField, WebAddressField, WebAddressFieldsMixin
from fmc_django.common.text import fold_text
from fmc_django.common.validators import GOOGLE_MAPS_EMBED_PREFIX
from tests.models import Entry


class AddressSerializer(serializers.Serializer):
    url = WebAddressField(max_length=30, allow_blank=True, required=False)


def clean(value):
    serializer = AddressSerializer(data={"url": value})
    return serializer.validated_data["url"] if serializer.is_valid() else None


class WebAddressFieldTests(SimpleTestCase):
    """The address typed by a person, with or without scheme. Only http and https are kept, everything
    else (javascript:, ftp:, mailto:...) is refused, and the length is checked on the value that will be
    saved, after `https://` is added."""

    def test_a_missing_scheme_becomes_https(self):
        for raw, expected in (
            ("www.example.com", "https://www.example.com"),
            ("example.com", "https://example.com"),
            ("instagram.com/example", "https://instagram.com/example"),
            ("example.com/a?b=1#c", "https://example.com/a?b=1#c"),
            ("//example.com/x", "https://example.com/x"),
        ):
            with self.subTest(raw):
                self.assertEqual(clean(raw), expected)

    def test_http_and_https_are_kept(self):
        for raw in ("http://example.com", "https://example.com", "https://www.example.com/a"):
            with self.subTest(raw):
                self.assertEqual(clean(raw), raw)

    def test_the_spaces_at_the_sides_are_removed(self):
        self.assertEqual(clean("  example.com/a  "), "https://example.com/a")

    def test_domain_with_port_is_not_taken_for_a_scheme(self):
        self.assertEqual(clean("example.com:8080/path"), "https://example.com:8080/path")
        self.assertEqual(clean("example.com:8080"), "https://example.com:8080")

    def test_other_schemes_are_refused(self):
        for raw in (
            "javascript:alert(1)",
            "JavaScript:alert(1)",
            "ftp://example.com",
            "mailto:info@example.com",
            "tel:+390212345",
            "data:text/html,<b>x</b>",
            "file:///etc/passwd",
        ):
            with self.subTest(raw):
                self.assertIsNone(clean(raw))

    def test_spaces_inside_and_domains_without_a_dot_are_refused(self):
        for raw in (
            "exa mple.com",
            "example.com/a b",
            "localhost",
            "https://localhost",
            "abc",
            "https://",
            "//",
            "tel:123",
        ):
            with self.subTest(raw):
                self.assertIsNone(clean(raw))

    def test_control_characters_hide_no_scheme(self):
        for raw in ("ja\tvascript:alert(1)", "java\nscript:alert(1)", "\x00javascript:alert(1)", "java\rscript:x"):
            with self.subTest(repr(raw)):
                self.assertIsNone(clean(raw))

    def test_user_and_password_in_the_address_are_refused(self):
        for raw in (
            "info@example.com",
            "user@example.com",
            "https://u:p@example.com",
            "https://user:password@example.com",
            "https://example.com\\@evil.example",
            "https://example.com\\evil.example",
        ):
            with self.subTest(raw):
                self.assertIsNone(clean(raw))

    def test_an_at_sign_after_the_domain_is_fine(self):
        self.assertEqual(clean("example.com/@mario"), "https://example.com/@mario")
        self.assertEqual(clean("https://example.com/in?x=a@b"), "https://example.com/in?x=a@b")

    def test_the_scheme_is_lowercased_and_the_rest_kept(self):
        self.assertEqual(clean("HTTPS://Example.com/A"), "https://Example.com/A")

    def test_ipv6_and_idn_domains(self):
        class Wide(serializers.Serializer):
            url = WebAddressField()

        for raw, expected in (
            ("https://[2001:db8::1]/x", "https://[2001:db8::1]/x"),
            ("münchen.de/café", "https://münchen.de/café"),
        ):
            with self.subTest(raw):
                serializer = Wide(data={"url": raw})
                self.assertTrue(serializer.is_valid(), serializer.errors)
                self.assertEqual(serializer.validated_data["url"], expected)

    def test_blank_is_allowed_where_the_field_allows_it(self):
        self.assertEqual(clean(""), "")
        self.assertEqual(clean("   "), "")

    def test_blank_is_refused_when_the_field_does_not_allow_it(self):
        class Strict(serializers.Serializer):
            url = WebAddressField()

        self.assertFalse(Strict(data={"url": ""}).is_valid())

    def test_the_length_is_checked_after_the_scheme_is_added(self):
        # 22 caratteri scritti, 30 con "https://" ma il limite è 30: passa; con 23 caratteri no.
        self.assertEqual(clean("example.com/1234567890"), "https://example.com/1234567890")
        self.assertIsNone(clean("example.com/12345678901"))
        # con lo schema già scritto il conto è lo stesso
        self.assertIsNone(clean("https://example.com/12345678901"))

    def test_the_metadata_type_stays_url_and_keeps_label_and_help(self):
        class Labelled(serializers.Serializer):
            url = WebAddressField(label="Site", help_text="Help text", max_length=50)

        info = RelationalMetadata().get_field_info(Labelled().fields["url"])
        self.assertEqual(
            (info["type"], info["label"], info["help_text"], info["max_length"]), ("url", "Site", "Help text", 50)
        )

    def test_the_messages_are_translated(self):
        with translation.override("it"):
            serializer = AddressSerializer(data={"url": "ftp://example.com"})
            self.assertFalse(serializer.is_valid())
            self.assertEqual(serializer.errors["url"], ["Sono ammessi solo indirizzi http:// e https://."])


class GoogleMapsEmbedFieldTests(SimpleTestCase):
    class Form(serializers.Serializer):
        map = GoogleMapsEmbedField(allow_blank=True, required=False)

    def read(self, value):
        form = self.Form(data={"map": value})
        return form.validated_data["map"] if form.is_valid() else None

    def test_an_embed_address_is_kept(self):
        address = f"{GOOGLE_MAPS_EMBED_PREFIX}?pb=!1m18!1m12"
        self.assertEqual(self.read(address), address)

    def test_the_whole_iframe_gives_its_src(self):
        iframe = f'<iframe src="{GOOGLE_MAPS_EMBED_PREFIX}?pb=a&amp;b=1" width="600" loading="lazy"></iframe>'
        self.assertEqual(self.read(iframe), f"{GOOGLE_MAPS_EMBED_PREFIX}?pb=a&b=1")
        single = f"<IFRAME width='600' src='{GOOGLE_MAPS_EMBED_PREFIX}?pb=a'>"
        self.assertEqual(self.read(single), f"{GOOGLE_MAPS_EMBED_PREFIX}?pb=a")

    def test_other_html_is_refused_with_the_message_of_the_map_validator(self):
        for value in ("<script>alert(1)</script>", "<iframe>no src</iframe>", "<b>x</b>"):
            with self.subTest(value):
                form = self.Form(data={"map": value})
                self.assertFalse(form.is_valid())
                self.assertIn("Google Maps embed address", form.errors["map"][0])

    def test_an_iframe_with_a_script_scheme_is_refused_by_the_web_address_checks(self):
        form = self.Form(data={"map": '<iframe src="javascript:alert(1)"></iframe>'})
        self.assertFalse(form.is_valid())

    def test_an_address_of_another_site_is_refused_with_or_without_the_iframe(self):
        # Il dominio si controlla sempre sul valore finale: l'indirizzo vale con o senza iframe.
        for value in (
            "https://example.org/maps/embed",
            "example.org/maps/embed",
            '<iframe src="https://example.org/x"></iframe>',
            f'<iframe src="https://example.org/{GOOGLE_MAPS_EMBED_PREFIX}"></iframe>',
            "https://www.google.com/maps/embedded",
            "https://www.google.com/maps/other?x=1",
        ):
            with self.subTest(value):
                form = self.Form(data={"map": value})
                self.assertFalse(form.is_valid())
                self.assertIn("Google Maps embed address", form.errors["map"][0])

    def test_the_google_address_is_accepted_with_and_without_the_iframe(self):
        address = f"{GOOGLE_MAPS_EMBED_PREFIX}?pb=!1m18!1m12"
        self.assertEqual(self.read(address), address)
        self.assertEqual(self.read(f'<iframe src="{address}"></iframe>'), address)
        # Senza lo schema: lo aggiunge il campo, poi si giudica l'indirizzo finale.
        self.assertEqual(self.read("www.google.com/maps/embed?pb=1"), f"{GOOGLE_MAPS_EMBED_PREFIX}?pb=1")

    def test_a_blank_map_is_still_allowed_where_the_model_allows_it(self):
        self.assertEqual(self.read(""), "")


class LinesForm(serializers.Serializer):
    names = LinesField(max_lines=3, max_line_length=10)


class LinesFieldTests(SimpleTestCase):
    """A list of names edited as text, one per line."""

    def read(self, text):
        form = LinesForm(data={"names": text})
        self.assertTrue(form.is_valid(), form.errors)
        return form.validated_data["names"]

    def test_lines_are_cleaned_and_the_order_is_kept(self):
        self.assertEqual(self.read(" b \r\n\r\n a\n  \nB\nA  a"), ["b", "a", "A a"])
        self.assertEqual(self.read(""), [])

    def test_the_same_name_without_case_accents_and_spaces_is_one(self):
        self.assertEqual(self.read("Cantù\ncantu\nCANTÙ"), ["Cantù"])

    def test_limits(self):
        for text in ("a\nb\nc\nd", "x" * 11):
            with self.subTest(text=text):
                self.assertFalse(LinesForm(data={"names": text}).is_valid())
        self.assertEqual(self.read("a\nb\nc"), ["a", "b", "c"])
        self.assertEqual(self.read("x" * 10), ["x" * 10])

    def test_control_characters_are_refused(self):
        for text in ("a\x00b", "ok\n\x00", "bell\x07", "a\ud800b", "x\x7fy"):
            with self.subTest(text=repr(text)):
                self.assertFalse(LinesForm(data={"names": text}).is_valid())
        # tabulazione e spazi strani sono spazi, non caratteri di controllo da rifiutare
        self.assertEqual(self.read("a\tb\x0bc"), ["a b", "c"])

    def test_a_text_too_long_to_fit_is_refused_without_reading_it_line_by_line(self):
        form = LinesForm(data={"names": "\n" * 100_000})
        self.assertFalse(form.is_valid())
        self.assertEqual(self.read("\n" * 20 + "a" + " " * 20), ["a"])

    def test_it_stops_at_the_first_entry_over_the_limit(self):
        with patch("fmc_django.common.serializers.fold_text", wraps=fold_text) as fold:
            self.assertFalse(LinesForm(data={"names": "a\nb\nc\nd\ne\nf\ng"}).is_valid())
        self.assertEqual(fold.call_count, 4)  # tre voci accettate e la quarta che supera il limite

    def test_only_text_is_accepted(self):
        for value in (["a"], 5, {"a": 1}):
            with self.subTest(value=value):
                self.assertFalse(LinesForm(data={"names": value}).is_valid())

    def test_the_value_is_shown_as_text_from_strings_or_objects(self):
        field = LinesField()
        self.assertEqual(field.to_representation(["a", "b"]), "a\nb")
        self.assertEqual(
            field.to_representation([{"name": "a", "type": "City"}, {"name": "b", "type": "Place"}]), "a\nb"
        )
        self.assertEqual(field.to_representation([]), "")
        self.assertEqual(field.to_representation(None), "")

    def test_not_required_and_the_metadata_says_lines(self):
        info = RelationalMetadata().get_serializer_info(LinesForm())["names"]
        self.assertEqual(
            (info["type"], info["required"], info["max_lines"], info["max_line_length"]), ("lines", False, 3, 10)
        )
        self.assertTrue(LinesForm(data={}).is_valid())

    def test_the_messages_are_translated(self):
        with translation.override("it"):
            form = LinesForm(data={"names": "a\nb\nc\nd"})
            self.assertFalse(form.is_valid())
            self.assertEqual(form.errors["names"], ["Troppe voci: al massimo 3."])


class WebAddressFieldsMixinTests(SimpleTestCase):
    def test_every_url_field_of_a_model_becomes_a_web_address_field(self):
        class EntrySerializer(WebAddressFieldsMixin, serializers.ModelSerializer):
            class Meta:
                model = Entry
                fields = ["order", "link"]

        fields = EntrySerializer().fields
        self.assertIsInstance(fields["link"], WebAddressField)
        self.assertNotIsInstance(fields["order"], WebAddressField)
        self.assertEqual((fields["link"].label, fields["link"].help_text), ("Link", "The site"))
        self.assertFalse(fields["link"].required)  # blank=True nel modello

        serializer = EntrySerializer(data={"link": "www.example.com"})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data["link"], "https://www.example.com")

    def test_without_the_mixin_the_plain_url_field_asks_for_the_scheme(self):
        class EntrySerializer(serializers.ModelSerializer):
            class Meta:
                model = Entry
                fields = ["order", "link"]

        self.assertFalse(EntrySerializer(data={"link": "www.example.com"}).is_valid())

    def test_the_mapping_is_computed_at_every_use(self):
        # Il mapping di ModelSerializer cambia in ready(): una copia fatta all'import lo perderebbe.
        class Plain(WebAddressFieldsMixin, serializers.ModelSerializer):
            pass

        with patch.dict(
            serializers.ModelSerializer.serializer_field_mapping, {models.IPAddressField: serializers.CharField}
        ):
            self.assertIs(Plain().serializer_field_mapping[models.IPAddressField], serializers.CharField)
        self.assertIs(Plain().serializer_field_mapping[models.URLField], WebAddressField)
