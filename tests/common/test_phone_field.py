"""Phone numbers without spaces (D65): PhoneField and PhoneFieldsMixin of common.serializers."""

from django.core.validators import RegexValidator
from django.db import models
from django.test import SimpleTestCase, TestCase
from django.test.utils import isolate_apps
from rest_framework import serializers

from fmc_django.common.metadata import RelationalMetadata
from fmc_django.common.serializers import NormalizedCharField, PhoneField, PhoneFieldsMixin
from fmc_django.common.validators import validate_italian_phone
from tests.models import Document

digits_only = RegexValidator(r"^\+?\d{6,15}$", "Digits only.", code="digits")


class PhoneSerializer(serializers.Serializer):
    phone = PhoneField(max_length=13, validators=[digits_only], required=False, allow_blank=True, allow_null=True)


def clean(value):
    serializer = PhoneSerializer(data={"phone": value})
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data["phone"]


class PhoneFieldTests(SimpleTestCase):
    def test_every_space_is_removed_before_the_validators(self):
        for raw in (
            "+39 02 1234567",
            "  +39021234567  ",
            "+39\u00a002\u00a01234567",  # spazio unificatore, da un numero copiato da una pagina
            "+39\u202f02\u20091234567",
            "+39\t02\n1234567",
            "+39 0 2 1 2 3 4 5 6 7",  # con gli spazi supererebbe max_length
        ):
            with self.subTest(raw=raw):
                self.assertEqual(clean(raw), "+39021234567")

    def test_the_invisible_marks_of_a_copied_number_are_removed(self):
        self.assertEqual(clean("\u202a+39 02 1234567\u202c"), "+39021234567")
        self.assertEqual(clean("+39\u200b021234567\ufeff"), "+39021234567")

    def test_the_other_characters_are_left_to_the_validators(self):
        for raw in ("02-1234567", "(02) 1234567", "02.1234567", "tel 02 12345"):
            with self.subTest(raw=raw), self.assertRaises(serializers.ValidationError) as raised:
                clean(raw)
            self.assertEqual(raised.exception.get_codes(), {"phone": ["digits"]})

    def test_the_length_is_the_one_of_the_saved_number(self):
        with self.assertRaises(serializers.ValidationError) as raised:
            clean("+39 02 1234567890")
        self.assertEqual(raised.exception.get_codes(), {"phone": ["max_length"]})

    def test_empty_values(self):
        self.assertEqual(clean(""), "")
        self.assertEqual(clean("   "), "")
        self.assertEqual(clean("\u200b"), "")
        self.assertIsNone(clean(None))

    def test_only_spaces_in_a_required_field_is_blank(self):
        for raw in ("  \u00a0 ", "\u200b"):
            with self.subTest(raw=raw), self.assertRaises(serializers.ValidationError) as raised:
                PhoneField().run_validation(raw)
            self.assertEqual([error.code for error in raised.exception.detail], ["blank"])

    def test_a_number_that_is_not_text_is_handled_as_a_char_field(self):
        self.assertEqual(clean(391234567), "391234567")
        with self.assertRaises(serializers.ValidationError):
            clean(["+39"])


class PhoneFieldsMixinTests(TestCase):
    @isolate_apps("tests")
    def serializer(self, **meta):
        class Contact(models.Model):
            phone = models.CharField(  # noqa: DJ001 (null come il telefono di website_bartolomeo)
                "Phone", max_length=16, null=True, blank=True, help_text="With prefix", validators=[digits_only]
            )
            name = models.CharField("Name", max_length=20)

            class Meta:
                app_label = "tests"

            def __str__(self):
                return self.name

        class ContactSerializer(PhoneFieldsMixin, serializers.ModelSerializer):
            Meta = type("Meta", (), {"model": Contact, "fields": ["phone", "name"], **meta})

        return ContactSerializer

    def test_the_declared_fields_keep_what_the_model_says(self):
        serializer = self.serializer(phone_fields=("phone",))(data={"phone": "+39 02 1234567", "name": "A B"})
        field = serializer.fields["phone"]
        self.assertIsInstance(field, PhoneField)
        self.assertEqual((field.label, field.help_text, field.max_length), ("Phone", "With prefix", 16))
        self.assertTrue(field.allow_null and field.allow_blank and not field.required)
        self.assertIn(digits_only, field.validators)
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(dict(serializer.validated_data), {"phone": "+39021234567", "name": "A B"})

    def test_the_other_fields_and_a_serializer_without_the_list_do_not_change(self):
        self.assertIs(type(self.serializer(phone_fields=("phone",))().fields["name"]), NormalizedCharField)
        self.assertIs(type(self.serializer()().fields["phone"]), NormalizedCharField)

    def test_extra_kwargs_and_read_only_still_work(self):
        built = self.serializer(phone_fields=("phone",), extra_kwargs={"phone": {"label": "Mobile"}})()
        self.assertEqual(built.fields["phone"].label, "Mobile")
        read_only = self.serializer(phone_fields=("phone",), read_only_fields=("phone",))()
        self.assertTrue(read_only.fields["phone"].read_only)

    def test_a_name_that_is_not_a_text_field_of_the_serializer_is_an_error(self):
        # Un nome sbagliato lascerebbe gli spazi nel database senza dirlo.
        with self.assertRaisesMessage(AssertionError, "phone_fields"):
            _ = self.serializer(phone_fields=("telephone",))().fields

        class DocumentSerializer(PhoneFieldsMixin, serializers.ModelSerializer):
            class Meta:
                model = Document
                fields = ["folder"]
                phone_fields = ("folder",)

        with self.assertRaisesMessage(AssertionError, "phone_fields"):
            _ = DocumentSerializer().fields

        class RenamedSerializer(PhoneFieldsMixin, serializers.ModelSerializer):
            name = serializers.CharField(source="title")

            class Meta:
                model = Document
                fields = ["name"]
                phone_fields = ("title",)

        with self.assertRaisesMessage(AssertionError, "phone_fields"):
            _ = RenamedSerializer().fields

    def test_a_subclass_with_fewer_fields_inherits_the_list(self):
        serializer = self.serializer(phone_fields=("phone",), fields=["name"])
        self.assertEqual(list(serializer().fields), ["name"])

    def test_options_describe_a_text(self):
        field = self.serializer(phone_fields=("phone",))().fields["phone"]
        info = RelationalMetadata().get_field_info(field)
        self.assertEqual((info["type"], info["label"], info["max_length"]), ("string", "Phone", 16))


class ItalianPhoneAfterTheFieldTests(SimpleTestCase):
    def test_a_number_with_spaces_passes_the_italian_validator(self):
        field = PhoneField(validators=[validate_italian_phone])
        self.assertEqual(field.run_validation("+39 02 1234 5678"), "+390212345678")
