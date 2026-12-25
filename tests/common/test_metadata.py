"""
The OPTIONS metadata for the generic forms (common.metadata): texts of the field `style`, limits of the
validators, relations with their choices, file limits, the groups of a long form and `form_fields_info`.
"""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.validators import FileExtensionValidator, MaxLengthValidator, MinLengthValidator
from django.test import SimpleTestCase, TestCase
from django.utils import translation
from django.utils.translation import gettext_lazy as _
from rest_framework import generics, permissions, serializers
from rest_framework.test import APIRequestFactory, force_authenticate

from fmc_django.common.metadata import PartialUpdateMetadata, RelationalMetadata, form_fields_info
from fmc_django.common.serializers import HoursMinutesField, LinesField
from fmc_django.common.validators import AspectRatioValidator, FileTypeValidator, MaxUploadSizeValidator
from tests.models import Entry, Folder


class ContactLikeSerializer(serializers.Serializer):
    name = serializers.CharField(
        label=_("Name"),
        min_length=2,
        max_length=50,
        style={"placeholder": "Mario", "autocomplete": "given-name"},
    )
    message = serializers.CharField(
        label=_("Message"),
        help_text=_("Optional"),
        style={"base_template": "textarea.html", "tooltip": _("Optional")},
    )
    secret = serializers.CharField(write_only=True, required=False)
    created = serializers.DateTimeField(read_only=True)


class StyleTextsTests(SimpleTestCase):
    def test_placeholder_tooltip_and_autocomplete_come_from_the_style(self):
        info = RelationalMetadata().get_field_info(ContactLikeSerializer().fields["name"])
        self.assertEqual(info["placeholder"], "Mario")
        self.assertEqual(info["autocomplete"], "given-name")
        self.assertNotIn("tooltip", info)
        self.assertEqual((info["min_length"], info["max_length"]), (2, 50))

    def test_translated_texts_are_plain_strings_in_the_active_language(self):
        field = serializers.CharField(style={"tooltip": _("Minutes must be between 00 and 59.")})
        with translation.override("it"):
            info = RelationalMetadata().get_field_info(field)
        self.assertIsInstance(info["tooltip"], str)
        self.assertEqual(info["tooltip"], "I minuti devono essere compresi tra 00 e 59.")
        with translation.override("en"):
            self.assertEqual(
                RelationalMetadata().get_field_info(field)["tooltip"], "Minutes must be between 00 and 59."
            )

    def test_base_template_of_the_style_is_not_exposed(self):
        info = RelationalMetadata().get_field_info(ContactLikeSerializer().fields["message"])
        self.assertNotIn("base_template", info)

    def test_the_input_type_of_the_style_reaches_the_metadata(self):
        info = RelationalMetadata().get_field_info(serializers.CharField(style={"input_type": "time"}))
        self.assertEqual(info["input_type"], "time")

    def test_the_minimum_of_a_validator_reaches_the_metadata(self):
        # Come un TextField del modello con MinLengthValidator: DRF non lo passa come min_length
        field = serializers.CharField(validators=[MinLengthValidator(20), MaxLengthValidator(5000)])
        info = RelationalMetadata().get_field_info(field)
        self.assertEqual((info["min_length"], info["max_length"]), (20, 5000))

    def test_a_field_without_style_has_none_of_the_keys(self):
        info = RelationalMetadata().get_field_info(serializers.CharField())
        for key in ("placeholder", "tooltip", "autocomplete", "input_type", "width"):
            self.assertNotIn(key, info)

    def test_the_width_of_the_style_reaches_the_metadata(self):
        info = RelationalMetadata().get_field_info(serializers.CharField(style={"width": "full"}))
        self.assertEqual(info["width"], "full")


class FileLimitsTests(SimpleTestCase):
    def test_clearable_only_for_an_optional_nullable_file_that_asks_for_it(self):
        def info(**kwargs):
            return RelationalMetadata().get_field_info(serializers.ImageField(**kwargs))

        clearable = {"required": False, "allow_null": True, "style": {"clearable": True}}
        self.assertIs(info(**clearable)["clearable"], True)
        # null ammesso ma il serializer non chiede il pulsante: nessun «Rimuovi»
        self.assertNotIn("clearable", info(required=False, allow_null=True))
        # obbligatorio, o senza null, o in sola lettura: il file non si toglie
        self.assertNotIn("clearable", info(**{**clearable, "required": True}))
        self.assertNotIn("clearable", info(**{**clearable, "allow_null": False}))
        self.assertNotIn("clearable", info(read_only=True, style={"clearable": True}))
        # un campo che non è un file non lo prende
        text = serializers.CharField(required=False, allow_null=True, style={"clearable": True})
        self.assertNotIn("clearable", RelationalMetadata().get_field_info(text))

    def test_size_ratio_and_accepted_formats_come_from_the_validators(self):
        photo = serializers.ImageField(validators=[MaxUploadSizeValidator(), AspectRatioValidator(16, 9)])
        info = RelationalMetadata().get_field_info(photo)
        self.assertEqual(info["max_size"], 5 * 1024 * 1024)
        self.assertEqual(info["aspect_ratio"], 16 / 9)
        self.assertEqual(info["accept"], "image/*")

        document = serializers.FileField(validators=[FileExtensionValidator(["pdf", "docx"])])
        self.assertEqual(RelationalMetadata().get_field_info(document)["accept"], ".pdf,.docx")
        self.assertNotIn("max_size", RelationalMetadata().get_field_info(document))

        scan = serializers.FileField(validators=[FileExtensionValidator(["pdf"]), FileTypeValidator(["pdf", "jpeg"])])
        self.assertEqual(RelationalMetadata().get_field_info(scan)["accept"], ".pdf,.jpg,.jpeg")


class FieldKindsTests(SimpleTestCase):
    def test_a_field_with_its_own_form_declares_the_type_and_its_limits(self):
        info = RelationalMetadata().get_serializer_info(
            type("S", (serializers.Serializer,), {"names": LinesField(max_lines=3, max_line_length=10)})()
        )["names"]
        self.assertEqual(
            (info["type"], info["required"], info["max_lines"], info["max_line_length"]), ("lines", False, 3, 10)
        )

    def test_a_duration_is_a_short_text(self):
        info = RelationalMetadata().get_field_info(HoursMinutesField(max_value=timedelta(hours=24)))
        self.assertEqual(info["max_length"], len("99999:59"))

    def test_the_default_of_the_field_is_the_initial_value_and_null_is_declared(self):
        info = RelationalMetadata().get_field_info(serializers.CharField(default="x", allow_null=True))
        self.assertEqual((info["initial"], info["allow_null"]), ("x", True))
        self.assertNotIn("initial", RelationalMetadata().get_field_info(serializers.CharField(default=lambda: "x")))

    def test_multiple_choice_is_marked_multiple(self):
        info = RelationalMetadata().get_field_info(serializers.MultipleChoiceField(choices=["a", "b"]))
        self.assertTrue(info["multiple"])


class EntrySerializer(serializers.ModelSerializer):
    class Meta:
        model = Entry
        fields = ["id", "title", "order", "is_active", "folder"]


class RelationTests(TestCase):
    def test_relations_get_their_choices_and_the_model_default_as_initial(self):
        Folder.objects.create(name="Alpha")
        beta = Folder.objects.create(name="Beta")
        info = RelationalMetadata().get_serializer_info(EntrySerializer())
        self.assertEqual(
            [choice["display_name"] for choice in info["folder"]["choices"]],
            ["Alpha", "Beta"],
        )
        self.assertIn({"value": beta.pk, "display_name": "Beta"}, info["folder"]["choices"])
        self.assertIs(info["is_active"]["initial"], True)
        self.assertNotIn("initial", info["title"])

    def test_read_only_fields_have_no_choices_nor_initial(self):
        info = RelationalMetadata().get_serializer_info(EntrySerializer())
        self.assertNotIn("initial", info["id"])
        self.assertNotIn("allow_null", info["id"])

    def test_a_many_to_many_relation_is_multiple_with_choices(self):
        class ParcelLike(serializers.Serializer):
            folders = serializers.PrimaryKeyRelatedField(queryset=Folder.objects.all(), many=True)

        Folder.objects.create(name="Alpha")
        info = RelationalMetadata().get_serializer_info(ParcelLike())["folders"]
        self.assertTrue(info["multiple"])
        self.assertEqual([choice["display_name"] for choice in info["choices"]], ["Alpha"])


class FormFieldsInfoTests(SimpleTestCase):
    def test_lists_only_the_writable_fields_in_order(self):
        fields = form_fields_info(ContactLikeSerializer())
        self.assertEqual(list(fields), ["name", "message", "secret"])
        self.assertTrue(fields["name"]["required"])
        self.assertFalse(fields["secret"]["required"])
        self.assertEqual(fields["name"]["placeholder"], "Mario")

    def test_the_texts_come_in_the_active_language(self):
        class Labelled(serializers.Serializer):
            name = serializers.CharField(label=_("Minutes must be between 00 and 59."))

        with translation.override("it"):
            self.assertEqual(
                form_fields_info(Labelled())["name"]["label"], "I minuti devono essere compresi tra 00 e 59."
            )


# Gruppi del form (Meta.form_groups)


class Plain(serializers.Serializer):
    name = serializers.CharField()
    city = serializers.CharField(required=False)


class Grouped(Plain):
    class Meta:
        form_groups = (
            ("main", "Main data", ("name",)),
            ("place", "Place", ("city",)),
        )


def view_for(serializer, metadata_class=RelationalMetadata):
    class View(generics.GenericAPIView):
        permission_classes = [permissions.AllowAny]
        serializer_class = serializer

        def post(self, request):  # solo perché OPTIONS descriva i campi
            raise NotImplementedError

    View.metadata_class = metadata_class
    return View.as_view()


def options(view):
    return view(APIRequestFactory().options("/x/")).data


class FormGroupsTests(SimpleTestCase):
    def test_the_groups_come_next_to_the_actions_in_the_declared_order(self):
        data = options(view_for(Grouped))
        self.assertEqual(
            data["form_groups"],
            [
                {"key": "main", "label": "Main data", "fields": ["name"]},
                {"key": "place", "label": "Place", "fields": ["city"]},
            ],
        )
        self.assertIn("POST", data["actions"])
        self.assertEqual(list(data)[-2:], ["actions", "form_groups"])

    def test_without_groups_the_answer_is_the_one_of_before(self):
        data = options(view_for(Plain))
        self.assertEqual(set(data), {"name", "description", "renders", "parses", "actions"})
        self.assertNotIn("form_groups", data)

    def test_the_labels_are_text_in_the_language_of_the_request(self):
        class Translated(Plain):
            class Meta:
                form_groups = (("main", _("Minutes must be between 00 and 59."), ("name",)),)

        with translation.override("it"):
            self.assertEqual(
                options(view_for(Translated))["form_groups"][0]["label"], "I minuti devono essere compresi tra 00 e 59."
            )
        with translation.override("en"):
            self.assertEqual(
                options(view_for(Translated))["form_groups"][0]["label"], "Minutes must be between 00 and 59."
            )

    def test_a_view_without_actions_does_not_show_the_groups(self):
        class NoActions(generics.GenericAPIView):
            permission_classes = [permissions.IsAdminUser]
            metadata_class = RelationalMetadata
            serializer_class = Grouped

            def post(self, request):
                raise NotImplementedError

        data = options(NoActions.as_view())
        self.assertNotIn("actions", data)
        self.assertNotIn("form_groups", data)

    def test_a_view_without_a_serializer_is_not_a_problem(self):
        from rest_framework.views import APIView

        class Bare(APIView):
            permission_classes = [permissions.AllowAny]
            metadata_class = RelationalMetadata

        self.assertNotIn("form_groups", options(Bare.as_view()))


class PartialUpdateOnlyView(generics.RetrieveUpdateAPIView):
    """A view that only edits a record: no POST and no PUT."""

    permission_classes = [permissions.IsAdminUser]
    serializer_class = Plain
    metadata_class = PartialUpdateMetadata
    http_method_names = ["get", "patch", "options"]

    def get_object(self):
        raise NotImplementedError


class PartialUpdateMetadataTests(TestCase):
    def options_for(self, user):
        request = APIRequestFactory().options("/x/")
        if user is not None:
            force_authenticate(request, user=user)
        return PartialUpdateOnlyView.as_view()(request)

    def test_the_fields_are_described_under_put_for_who_can_patch(self):
        staff = get_user_model().objects.create_user("staff", is_staff=True)
        data = self.options_for(staff).data
        self.assertEqual(list(data["actions"]), ["PUT"])
        self.assertEqual(list(data["actions"]["PUT"]), ["name", "city"])

    def test_without_the_permission_there_are_no_actions(self):
        user = get_user_model().objects.create_user("plain")
        self.assertNotIn("actions", self.options_for(user).data)
        self.assertNotIn("actions", self.options_for(None).data)
