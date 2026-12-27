"""The reasons of a refused request in the row of the log (L32) and what must never be in it (L10).

Every test reads the whole row (all columns and the sentence): a sent value or a personal datum in any of them is
a failure. A message is stored only for the standard errors of DRF and Django, written again from their template.
"""

import re
import uuid
from decimal import Decimal
from functools import partial
from string import Formatter
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import (
    DecimalValidator,
    MaxLengthValidator,
    MaxValueValidator,
    MinLengthValidator,
    RegexValidator,
)
from django.db import IntegrityError, connection, models, transaction
from django.db.models import F, ProtectedError, RestrictedError
from django.db.models.lookups import GreaterThan
from django.http import Http404
from django.test import TestCase, override_settings, skipUnlessDBFeature
from django.test.utils import isolate_apps
from django.utils import translation
from rest_framework import generics, serializers, viewsets
from rest_framework.exceptions import (
    APIException,
    ErrorDetail,
    MethodNotAllowed,
    NotFound,
    PermissionDenied,
    Throttled,
    ValidationError,
)
from rest_framework.permissions import AllowAny
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate
from rest_framework.views import APIView

from fmc_django.common.exceptions import ConfirmationRequired
from fmc_django.common.reasons import _fields_of_constraint, record_id
from fmc_django.system.log import log_event, reserved
from fmc_django.system.log.messages import describe_row
from fmc_django.system.log.models import Log
from tests.models import Entry, UuidRef
from tests.reasons_app.models import Box, Clip, Code, Contact, Item
from tests.settings import REST_FRAMEWORK

HANDLER = {**REST_FRAMEWORK, "EXCEPTION_HANDLER": "fmc_django.common.exceptions.exception_handler"}
# The datum that must appear nowhere: not in the row, the summary or the sentence.
SENT = "Zelinda Quaglia"


class ProbeSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=5, label="Title")
    status = serializers.ChoiceField(choices=["open", "closed"], label="Status")
    count = serializers.IntegerField(max_value=10, min_value=1, required=False)
    day = serializers.DateField(required=False)
    box = serializers.PrimaryKeyRelatedField(queryset=Box.objects.all(), required=False)
    extra = serializers.DictField(child=serializers.IntegerField(), required=False)
    tags = serializers.ListField(child=serializers.CharField(max_length=3), required=False)
    maps = serializers.ListField(child=serializers.DictField(child=serializers.IntegerField()), required=False)
    password = serializers.CharField(min_length=8, required=False)
    pin = serializers.CharField(max_length=4, required=False, style={"input_type": "password"})


class ContactSerializer(serializers.ModelSerializer):
    # A personal field renamed with source: the column of the model counts, not the name in the API.
    name = serializers.CharField(source="full_name", max_length=5)
    age = serializers.IntegerField(min_value=18, required=False)

    class Meta:
        model = Contact
        fields = ["name", "email", "nickname", "age", "api_token"]


class LineSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=5)
    qty = serializers.IntegerField()


class OrderSerializer(serializers.Serializer):
    lines = LineSerializer(many=True, required=False)
    credentials = LineSerializer(required=False)
    contact = ContactSerializer(required=False)


class ProfileSerializer(serializers.Serializer):
    """A plain serializer of the personal model: its nested part is a personal column."""

    email = LineSerializer(required=False)

    class Meta:
        model = Contact


class HostileKeysSerializer(serializers.Serializer):
    title = serializers.CharField()

    def validate(self, attrs):
        raise serializers.ValidationError({"Zelinda_Quaglia": "Wrong.", "title": "Wrong."})


class ValidateView(APIView):
    """Validates the body with `serializer` and raises through is_valid()."""

    permission_classes = [AllowAny]
    throttle_classes = []
    serializer = ProbeSerializer
    many = False

    def post(self, request):
        self.serializer(data=request.data, many=self.many).is_valid(raise_exception=True)


class RaiseErrorsView(ValidateView):
    """Raises the errors of the serializer by itself, outside is_valid()."""

    def post(self, request):
        serializer = self.serializer(data=request.data, many=self.many)
        serializer.is_valid()
        raise ValidationError(serializer.errors)


class RaisingView(APIView):
    """Raises what the test says through `raised` (a callable: the exception is built in the request)."""

    permission_classes = [AllowAny]
    throttle_classes = []
    raised = None

    def post(self, request):
        with transaction.atomic():
            type(self).raised()

    delete = post


class BoxRaisingView(RaisingView):
    queryset = Box.objects.all()


class ContactRaisingView(RaisingView):
    queryset = Contact.objects.all()


class DetailView(generics.GenericAPIView):
    queryset = Box.objects.all()
    permission_classes = [AllowAny]
    throttle_classes = []

    def post(self, request, **kwargs):
        raise ValidationError({"name": "Wrong."})


class BrokenGetSerializerView(DetailView):
    def get_serializer(self, *args, **kwargs):
        raise RuntimeError(SENT)


class NoneQuerysetView(DetailView):
    queryset = None


@override_settings(REST_FRAMEWORK=HANDLER, FMC_LOG_DOMAINS={"SYS": "system"})
class ReasonsTestCase(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("staff", is_staff=True)

    def refuse(self, view_class, data=None, method="post", initkwargs=None, **kwargs):
        before = Log.objects.order_by("-pk").values_list("pk", flat=True).first() or 0
        request = getattr(APIRequestFactory(), method)("/probe/", data or {}, format="json")
        force_authenticate(request, user=self.user)
        response = view_class.as_view(**(initkwargs or {}))(request, **kwargs)
        [row] = Log.objects.filter(pk__gt=before)
        return row, response

    def validate(self, data, serializer=ProbeSerializer, many=False, view=ValidateView):
        row, response = self.refuse(view, data, initkwargs={"serializer": serializer, "many": many})
        self.assertEqual(response.status_code, 400)
        return row

    def raising(self, factory, view=RaisingView, method="post"):
        with patch.object(view, "raised", factory, create=False):
            return self.refuse(view, method=method)

    def raise_it(self, exc_factory, view=RaisingView):
        def raised():
            raise exc_factory()

        return self.raising(raised, view)[0]

    def whole(self, row):
        return repr(Log.objects.filter(pk=row.pk).values().get()) + describe_row(row)

    def assert_never(self, row, *values):
        text = self.whole(row).lower()
        for value in values or ("Zelinda", "Quaglia"):
            self.assertNotIn(str(value).lower(), text)

    def reasons(self, row):
        return row.detail.get("reasons", [])

    def by_field(self, row):
        return {reason.get("field"): reason for reason in self.reasons(row)}


class StandardMessageTests(ReasonsTestCase):
    def test_a_standard_error_has_field_label_code_and_message(self):
        row = self.validate({"status": "open"})
        self.assertEqual(
            self.reasons(row),
            [{"field": "title", "label": "Title", "code": "required", "message": "This field is required."}],
        )
        self.assertIsNone(row.detail["data"])

    def test_the_input_in_a_standard_message_is_never_stored(self):
        row = self.validate({"title": "ok", "status": SENT, "box": SENT, "count": SENT, "day": SENT})
        reasons = self.by_field(row)
        self.assertEqual(reasons["status"]["message"], '"…" is not a valid choice.')
        self.assertEqual(reasons["box"]["message"], "Incorrect type. Expected pk value, received ….")
        self.assertEqual(reasons["count"]["message"], "A valid integer is required.")
        self.assertEqual(reasons["day"]["message"], "Date has wrong format. Use one of these formats instead: ….")
        self.assert_never(row)

    def test_the_missing_pk_is_never_stored(self):
        row = self.validate({"title": "ok", "status": "open", "box": 987654321})
        self.assertEqual(self.by_field(row)["box"]["message"], 'Invalid pk "…" - object does not exist.')
        self.assert_never(row, "987654321")

    def test_the_limits_are_kept_with_their_number(self):
        row = self.validate({"title": SENT, "status": "open", "count": 74185296, "tags": [SENT]})
        reasons = self.by_field(row)
        self.assertEqual(reasons["title"]["message"], "Ensure this field has no more than 5 characters.")
        self.assertEqual(reasons["count"]["message"], "Ensure this value is less than or equal to 10.")
        self.assertEqual(reasons["tags.0"]["message"], "Ensure this field has no more than 3 characters.")
        self.assert_never(row, "Zelinda", "74185296")

    def test_the_message_is_in_the_active_language(self):
        with translation.override("it"):
            row = self.validate({"title": SENT, "status": SENT})
            choice = str(serializers.ChoiceField.default_error_messages["invalid_choice"]).format(input="…")
            length = str(serializers.CharField.default_error_messages["max_length"]).format(max_length=5)
        reasons = self.by_field(row)
        self.assertEqual((reasons["status"]["message"], reasons["title"]["message"]), (choice, length))
        self.assertNotEqual(choice, '"…" is not a valid choice.')
        self.assert_never(row)

    def test_an_english_message_raised_with_italian_active_is_recognised(self):
        with translation.override("it"):
            row = self.raise_it(
                lambda: ValidationError({"title": [ErrorDetail("This field is required.", "required")]})
            )
        self.assertEqual(self.reasons(row)[0]["message"], "This field is required.")

    def test_a_message_of_the_project_leaves_only_its_code(self):
        # "invalid" is the standard code: alone it does not prove that the text is standard.
        for factory in (
            lambda: ValidationError({"title": f"{SENT} owes 500 euros."}),
            lambda: DjangoValidationError({"title": f"{SENT} owes 500 euros."}),
            lambda: DjangoValidationError({"title": DjangoValidationError("%(who)s again", params={"who": SENT})}),
            lambda: ValidationError(f"Enter a valid value. {SENT}"),
            lambda: ValidationError(f"{SENT} Enter a valid value."),
        ):
            row = self.raise_it(factory)
            with self.subTest(reasons=self.reasons(row)):
                [reason] = self.reasons(row)
                self.assertEqual(reason["code"], "invalid")
                self.assertNotIn("message", reason)
                self.assert_never(row, "Zelinda", "Quaglia", "500 euros")

    def test_a_limit_filled_with_text_is_hidden(self):
        cases = {
            "max_length": f"Ensure this field has no more than {SENT} characters.",
            "max_value": f"Ensure this value is less than or equal to {SENT}.",
            "min_value": "Ensure this value is greater than or equal to 12 and Zelinda.",
        }
        for code, text in cases.items():
            row = self.raise_it(partial(ValidationError, {"title": [ErrorDetail(text, code)]}))
            with self.subTest(code=code):
                self.assertIn("…", self.reasons(row)[0]["message"])
                self.assert_never(row, "Zelinda", "Quaglia")

    def test_the_plural_validators_of_django(self):
        for validator, value, expected in (
            (MaxLengthValidator(3), SENT, "Ensure this value has at most 3 characters (it has …)."),
            (MaxLengthValidator(1), SENT, "Ensure this value has at most 1 character (it has …)."),
            (MinLengthValidator(99), SENT, "Ensure this value has at least 99 characters (it has …)."),
            (MaxValueValidator(5), 432187659, "Ensure this value is less than or equal to 5."),
            (RegexValidator(r"^\d+$"), SENT, "Enter a valid value."),
        ):
            row = self.raising(partial(validator, value))[0]
            with self.subTest(expected=expected):
                self.assertEqual(self.reasons(row)[0]["message"], expected)
                self.assert_never(row, "Zelinda", "432187659")

    def test_the_plural_validators_of_django_in_italian(self):
        with translation.override("it"):
            row = self.raising(lambda: MaxLengthValidator(3)(SENT))[0]
            template = str(MaxLengthValidator.message % 3)
        expected = template.replace("%(limit_value)d", "3").replace("%(show_value)d", "…")
        self.assertEqual(self.reasons(row)[0]["message"], expected)
        self.assert_never(row)

    def test_the_decimal_validator(self):
        row = self.raising(lambda: DecimalValidator(4, 2)(Decimal("987654321.4321")))[0]
        self.assertEqual(self.reasons(row)[0]["message"], "Ensure that there are no more than 4 digits in total.")
        self.assert_never(row, "987654321")

    def test_the_errors_of_the_model_fields_of_django(self):
        for factory, expected in (
            (lambda: models.IntegerField().clean(SENT, None), "“…” value must be an integer."),
            (
                lambda: models.BooleanField(null=True).clean(SENT, None),
                "“…” value must be either True, False, or None.",
            ),
            (lambda: models.CharField(choices=[("a", "A")]).clean(SENT, None), "Value … is not a valid choice."),
            (lambda: models.UUIDField().clean(SENT, None), "“…” is not a valid UUID."),
        ):
            row = self.raising(factory)[0]
            with self.subTest(expected=expected):
                self.assertEqual(self.reasons(row)[0]["message"], expected)
                self.assert_never(row)

    def test_the_unique_messages_of_django(self):
        Box.objects.create(code=SENT, shelf=SENT, slot="1")
        row = self.raising(lambda: Box(code=SENT, shelf=SENT, slot="1").full_clean(), BoxRaisingView)[0]
        messages = {reason["code"]: reason["message"] for reason in self.reasons(row) if "message" in reason}
        self.assertEqual(messages["unique"], "… with this … already exists.")
        self.assertEqual(messages["unique_together"], "… with this … already exists.")
        self.assert_never(row)

    def test_a_very_long_text_has_no_message(self):
        row = self.validate({"title": "ok", "status": "Zelinda " * 1000})
        self.assertEqual(self.reasons(row), [{"field": "status", "label": "Status", "code": "invalid_choice"}])
        self.assert_never(row)

    def test_every_standard_template_is_recognised_and_loses_its_values(self):
        from fmc_django.common.reasons import standard_message

        classes = [serializers.Field]
        for cls in classes:
            classes.extend(sub for sub in cls.__subclasses__() if sub not in classes)
        checked = 0
        for language in ("en", "it"):
            with translation.override(language):
                for cls in classes:
                    if not cls.__module__.startswith("rest_framework."):
                        continue
                    for code, template in vars(cls).get("default_error_messages", {}).items():
                        names = [name for _, name, _, _ in Formatter().parse(str(template)) if name is not None]
                        text = str(template).format(**dict.fromkeys(names, "Zelinda"))
                        with self.subTest(language=language, cls=cls.__name__, code=code):
                            code = "invalid" if code == "invalid_unicode" else code
                            message = standard_message(text, code)
                            self.assertIsNotNone(message)
                            self.assertNotIn("Zelinda", message)
                            checked += 1
                for cls in (models.Field, *models.Field.__subclasses__()):
                    if not cls.__module__.startswith("django.db.models."):
                        continue
                    for code, template in vars(cls).get("default_error_messages", {}).items():
                        text = re.sub(r"%\(\w+\)[a-z]", "Zelinda", str(template))
                        with self.subTest(language=language, cls=cls.__name__, code=code):
                            code = "invalid" if code == "invalid_nullable" else code
                            message = standard_message(text, code)
                            self.assertIsNotNone(message)
                            self.assertNotIn("Zelinda", message)
                            checked += 1
        self.assertGreater(checked, 100)

    def test_nothing_but_the_templates_matches(self):
        from fmc_django.common.reasons import standard_message

        for code in ("invalid", "required", "unique", "max_length", "permission_denied", "does_not_exist", "error"):
            with self.subTest(code=code):
                self.assertIsNone(standard_message(SENT, code))
                self.assertIsNone(standard_message("", code))
        self.assertIsNone(standard_message("Change the temporary password before going on.", "permission_denied"))
        self.assertIsNone(standard_message("Confirmation required.", "confirm_required"))


class PersonalFieldTests(ReasonsTestCase):
    def assert_no_message(self, row, *fields):
        reasons = self.by_field(row)
        for field in fields:
            with self.subTest(field=field):
                self.assertNotIn("message", reasons[field])
                self.assertEqual(set(reasons[field]), {"field", "label", "code"})

    def test_personal_and_secret_fields_never_have_a_message(self):
        data = {"name": SENT, "email": SENT, "nickname": SENT, "age": 3, "api_token": "x" * 41}
        row = self.validate(data, ContactSerializer)
        self.assert_no_message(row, "name", "email", "api_token")
        reasons = self.by_field(row)
        self.assertEqual(reasons["name"]["code"], "max_length")
        self.assertIn("message", reasons["nickname"])
        self.assertEqual(reasons["age"]["message"], "Ensure this value is greater than or equal to 18.")
        self.assert_never(row, "Zelinda", "x" * 10)

    def test_a_secret_name_or_a_password_style(self):
        row = self.validate({"title": "ok", "status": "open", "password": "Zel", "pin": "Zelinda"})
        self.assert_no_message(row, "password", "pin")
        self.assert_never(row, "Zelinda")

    def test_everything_under_a_personal_or_secret_parent(self):
        data = {"credentials": {"title": SENT, "qty": SENT}, "contact": {"name": SENT}}
        row = self.validate(data, OrderSerializer)
        self.assert_no_message(row, "credentials.title", "credentials.qty", "contact.name")
        self.assertEqual(self.by_field(row)["contact.name"]["label"], "Contact › Full name")
        self.assert_never(row)
        row = self.validate({"email": {"title": SENT}}, ProfileSerializer)
        self.assert_no_message(row, "email.title", "email.qty")
        self.assert_never(row)

    def test_a_django_error_on_a_personal_field(self):
        row = self.raising(lambda: Contact(full_name="x" * 41, email=SENT).full_clean(), ContactRaisingView)[0]
        self.assert_no_message(row, "full_name", "email")
        self.assert_never(row, "Zelinda", "x" * 10)

    def test_a_django_error_of_another_personal_model(self):
        # The model that validates is not the one of view or serializer: its personal fields count all the same.
        row = self.raising(lambda: Contact(full_name="ok", email=SENT).full_clean(), BoxRaisingView)[0]
        self.assert_no_message(row, "email")
        self.assert_never(row)

    def test_a_source_through_a_relation_or_a_property(self):
        class ItemSerializer(serializers.Serializer):
            mail = serializers.CharField(source="contact.email", max_length=3)
            shown = serializers.CharField(source="contact.display", max_length=3)
            code = serializers.CharField(source="box.code", max_length=3)

            class Meta:
                model = Item

        row = self.validate({"mail": SENT, "shown": SENT, "code": SENT}, ItemSerializer)
        self.assert_no_message(row, "mail", "shown")
        self.assertIn("message", self.by_field(row)["code"])
        self.assert_never(row)

    def test_a_plain_serializer_in_the_view_of_a_personal_model(self):
        class ReasonSerializer(serializers.Serializer):
            full_name = serializers.CharField(max_length=3)

        class View(ValidateView):
            queryset = Contact.objects.all()
            serializer = ReasonSerializer

        row, _ = self.refuse(View, {"full_name": SENT})
        self.assert_no_message(row, "full_name")


class FieldNameTests(ReasonsTestCase):
    def test_the_keys_of_a_dict_field_are_hidden_even_when_they_look_like_identifiers(self):
        data = {"title": "ok", "status": "open", "extra": {"Zelinda_Quaglia": "x", "zelinda": "y"}}
        data["maps"] = [{"Quaglia": "x"}]
        for view in (ValidateView, RaiseErrorsView):
            with self.subTest(view=view.__name__):
                row = self.validate(data, view=view)
                fields = sorted(reason["field"] for reason in self.reasons(row))
                self.assertEqual(fields, ["extra.?", "extra.?", "maps.0.?"])
                self.assert_never(row)

    def test_a_number_used_as_a_key_is_not_an_index(self):
        # A phone number used as a key is not the row of a list.
        class Numbers(serializers.Serializer):
            title = serializers.CharField()

            def validate(self, attrs):
                raise serializers.ValidationError({"title": {3331234567: "Wrong."}, 3339876543: "Wrong."})

        row = self.validate({"title": "x"}, Numbers)
        self.assertEqual(sorted(reason["field"] for reason in self.reasons(row)), ["?", "title.?"])
        self.assert_never(row, "3331234567", "3339876543")
        row = self.raise_it(lambda: ValidationError({"title": {3331234567: "Wrong."}}))
        self.assertEqual(self.reasons(row)[0]["field"], "title.?")
        self.assert_never(row, "3331234567")

    def test_keys_added_by_validate_that_the_serializer_does_not_declare(self):
        row = self.validate({"title": "x"}, HostileKeysSerializer)
        self.assertEqual(sorted(reason["field"] for reason in self.reasons(row)), ["?", "title"])
        self.assert_never(row)

    def test_many_true_keeps_the_index_and_the_labels(self):
        data = [{"title": "ok", "qty": 1}, {"title": SENT, "qty": 2}]
        for view in (ValidateView, RaiseErrorsView):
            with self.subTest(view=view.__name__):
                row = self.validate(data, LineSerializer, many=True, view=view)
                [reason] = self.reasons(row)
                self.assertEqual(
                    (reason["field"], reason["label"], reason["code"]), ("1.title", "#2 › Title", "max_length")
                )
                self.assert_never(row)

    def test_nested_serializers(self):
        row = self.validate({"lines": [{"title": "ok", "qty": 1}, {"qty": SENT}]}, OrderSerializer)
        reasons = self.by_field(row)
        self.assertEqual(sorted(reasons), ["lines.1.qty", "lines.1.title"])
        self.assertEqual(reasons["lines.1.qty"]["label"], "Lines › #2 › Qty")
        self.assert_never(row)

    def test_the_errors_of_a_serializer_inside_a_dict_of_the_view(self):
        def raised():
            serializer = ProbeSerializer(data={"status": "open", "extra": {"Zelinda_Quaglia": "x"}})
            serializer.is_valid()
            raise ValidationError({"items": serializer.errors})

        row = self.raising(raised)[0]
        self.assertEqual(sorted(reason["field"] for reason in self.reasons(row)), ["items.extra.?", "items.title"])
        self.assert_never(row)

    def test_non_field_errors_have_no_field(self):
        for key in ("non_field_errors", "__all__", "detail"):
            row = self.raise_it(partial(ValidationError, {key: ["Wrong."]}))
            with self.subTest(key=key):
                self.assertEqual(self.reasons(row), [{"code": "invalid"}])

    def test_without_a_serializer_the_identifiers_of_the_view_stay(self):
        row = self.raise_it(lambda: ValidationError({"title": "Wrong.", "zelinda.quaglia@example.com": "Wrong."}))
        self.assertEqual([reason["field"] for reason in self.reasons(row)], ["title", "?"])
        self.assert_never(row)

    def test_a_django_error_raised_by_save_uses_the_names_of_serializer_and_model(self):
        class SavingSerializer(serializers.Serializer):
            title = serializers.CharField()

            def create(self, validated_data):
                raise DjangoValidationError({"title": "Wrong.", "size": "Wrong.", "Zelinda_Quaglia": "Wrong."})

            class Meta:
                model = Box

        class View(ValidateView):
            serializer = SavingSerializer

            def post(self, request):
                serializer = self.serializer(data=request.data)
                serializer.is_valid(raise_exception=True)
                serializer.save()

        row, _ = self.refuse(View, {"title": "x"})
        self.assertEqual([reason["field"] for reason in self.reasons(row)], ["title", "size", "?"])
        self.assertEqual(self.reasons(row)[1]["label"], "Size")
        self.assert_never(row)

    def test_a_label_set_on_the_instance_never_enters(self):
        # A label composed at run time may carry the name of a record: only the one of the class is used.
        class Dynamic(serializers.Serializer):
            title = serializers.CharField(label="Title")

            def get_fields(self):
                fields = super().get_fields()
                fields["title"].label = f"Title of {SENT}"
                return fields

        row = self.validate({}, Dynamic)
        self.assertEqual(self.reasons(row)[0]["label"], "Title")
        self.assert_never(row)

    def test_a_failing_search_of_the_serializer_hides_the_names(self):
        with patch("fmc_django.common.reasons._serializer_of", side_effect=RuntimeError(SENT)):
            row = self.raise_it(lambda: ValidationError({"title": "Wrong.", "Zelinda_Quaglia": "Wrong."}))
        self.assertEqual([reason["field"] for reason in self.reasons(row)], ["?", "?"])
        self.assert_never(row)

    def test_a_serializer_that_cannot_be_read_hides_the_names(self):
        def raised():
            serializer = ProbeSerializer(data={"status": "open"})
            serializer.is_valid()
            errors = serializer.errors
            serializer.__dict__["fields"] = None
            raise ValidationError(errors)

        row = self.raising(raised)[0]
        self.assertEqual([reason["field"] for reason in self.reasons(row)], ["?"])

    def test_reasons_that_cannot_be_read_never_lose_the_row_nor_change_the_answer(self):
        with patch("fmc_django.common.reasons._Walk.walk", side_effect=RuntimeError(SENT)):
            with self.assertLogs("fmc_django.common.exceptions", level="ERROR") as console:
                row, response = self.refuse(ValidateView, {"status": "open"})
        self.assertEqual((response.status_code, response.data), (400, {"title": ["This field is required."]}))
        self.assertEqual(row.code, "SYSRQ90W")
        self.assertNotIn("reasons", row.detail)
        self.assertNotIn("Zelinda", console.output[0])

    def test_a_broken_get_serializer_or_no_queryset(self):
        for view in (BrokenGetSerializerView, NoneQuerysetView):
            with self.subTest(view=view.__name__):
                row, response = self.refuse(view, pk=3)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(self.reasons(row), [{"field": "name", "label": "Name", "code": "invalid"}])
                self.assert_never(row)


class BoundTests(ReasonsTestCase):
    def test_the_items_beyond_the_limit_are_only_counted(self):
        row = self.raise_it(lambda: ValidationError({f"field_{index}": ["x"] for index in range(27)}))
        self.assertEqual(len(self.reasons(row)), 21)
        self.assertEqual(self.reasons(row)[-1], {"code": "more", "count": 7})
        self.assertLessEqual(len(row.summary), 2000)

    def test_the_depth_is_limited(self):
        nested = ["x"]
        for _ in range(12):
            nested = {"inner": nested}
        row = self.raise_it(lambda: ValidationError({"outer": nested}))
        [reason] = self.reasons(row)
        self.assertEqual(reason["field"], "outer.inner.inner.inner.…")

    def test_errors_nested_beyond_the_walk_count_as_one(self):
        nested = [SENT]
        for _ in range(40):
            nested = {"inner": nested}
        row = self.raise_it(lambda: ValidationError({"outer": nested}))
        self.assertEqual([reason["code"] for reason in self.reasons(row)], ["invalid"])
        self.assert_never(row)

    def test_names_and_codes_are_cut_and_a_strange_code_is_invalid(self):
        row = self.raise_it(
            lambda: ValidationError(
                {"n" * 200: [ErrorDetail("x", "c" * 200)], "title": [ErrorDetail("x", "Zelinda Quaglia")]}
            )
        )
        first, second = self.reasons(row)
        self.assertEqual((first["field"], first["code"]), ("n" * 49 + "…", "c" * 49 + "…"))
        self.assertEqual(second["code"], "invalid")
        self.assert_never(row)


class ConstraintTests(ReasonsTestCase):
    def setUp(self):
        super().setUp()
        Box.objects.create(code="Zelinda", shelf="Quaglia", slot="one", label="Zelinda Label", size=3)

    def violate(self, **values):
        box = {"code": "other", "shelf": "other", "slot": "other", **values}
        row, response = self.raising(lambda: Box.objects.create(**box), BoxRaisingView)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(row.code, "SYSRQ91W")
        self.assert_never(row)
        return row

    def test_the_log_api_labels_the_constraint_in_italian(self):
        row = self.violate(size=0)
        api = APIClient()
        api.force_authenticate(self.user)
        with translation.override("it"):
            detail = api.get(f"/api/manage/system/logs/{row.pk}/").json()["detail"]
        self.assertEqual(detail["data"], {"constraint": "reasons_box_size_positive"})
        self.assertEqual(detail["data_labels"], {"constraint": "Vincolo del database"})

    def assert_constraint(self, row, name):
        if connection.vendor == "postgresql":
            self.assertEqual(row.detail["data"], {"constraint": name})

    def test_unique(self):
        row = self.violate(code="Zelinda")
        self.assertEqual(self.reasons(row), [{"field": "code", "label": "Code", "code": "unique"}])
        if connection.vendor == "postgresql":
            self.assertIn("code", row.detail["data"]["constraint"])

    def test_unique_together(self):
        row = self.violate(shelf="Quaglia", slot="one")
        self.assertEqual(
            self.reasons(row),
            [
                {"field": "shelf", "label": "Shelf", "code": "unique"},
                {"field": "slot", "label": "Slot", "code": "unique"},
            ],
        )

    def test_functional_unique(self):
        row = self.violate(label="ZELINDA LABEL")
        self.assertEqual(self.reasons(row), [{"field": "label", "label": "Label", "code": "unique"}])
        self.assertEqual(row.detail["data"], {"constraint": "reasons_box_label_ci"})

    def test_check(self):
        row = self.violate(size=-424242424)
        self.assertEqual(self.reasons(row), [{"field": "size", "label": "Size", "code": "check"}])
        self.assertEqual(row.detail["data"], {"constraint": "reasons_box_size_positive"})
        self.assert_never(row, "424242424")

    @isolate_apps("tests")
    def test_a_check_written_as_an_expression(self):
        class Crate(models.Model):
            size = models.IntegerField()
            weight = models.IntegerField()

            class Meta:
                app_label = "tests"
                constraints = [
                    models.CheckConstraint(condition=GreaterThan(F("size"), F("weight")), name="crate_expression")
                ]

            def __str__(self):
                return str(self.size)

        self.assertEqual([field.name for field in _fields_of_constraint(Crate, "crate_expression")], ["size", "weight"])

    def test_not_null(self):
        row = self.violate(needed=None)
        self.assertEqual(self.reasons(row), [{"field": "needed", "label": "Needed", "code": "not_null"}])

    def test_foreign_key(self):
        def raised():
            Item.objects.create(title="Zelinda", box_id=987654321)
            connection.check_constraints()

        row, response = self.raising(raised, BoxRaisingView)
        self.assertEqual((response.status_code, row.code), (400, "SYSRQ91W"))
        self.assert_never(row, "Zelinda", "987654321")
        if connection.vendor == "postgresql":
            self.assertEqual(self.reasons(row), [{"field": "box", "label": "Box", "code": "foreign_key"}])
            self.assertIn("box", row.detail["data"]["constraint"])
        else:
            # SQLite with check_constraints() writes its own text, with the values: only the kind stays.
            self.assertEqual(self.reasons(row), [{"code": "constraint"}])

    def test_the_check_of_a_positive_column(self):
        row = self.raising(lambda: Entry.objects.create(title="Zelinda", order=-424242424), BoxRaisingView)[0]
        self.assert_never(row, "Zelinda", "424242424")
        # The check of a PositiveIntegerField: PostgreSQL names it after the column, SQLite after its expression.
        expected = {"field": "order", "label": "Order", "code": "check"}
        self.assertEqual(self.reasons(row), [expected if connection.vendor == "postgresql" else {"code": "check"}])

    def test_the_known_texts_of_sqlite(self):
        cases = {
            "UNIQUE constraint failed: reasons_app_box.code": [{"field": "code", "label": "Code", "code": "unique"}],
            "FOREIGN KEY constraint failed": [{"code": "foreign_key"}],
            "UNIQUE constraint failed: reasons_app_box.Zelinda": [{"code": "unique"}],
            "UNIQUE constraint failed: Zelinda.code": [{"code": "unique"}],
            "UNIQUE constraint failed: reasons_app_box.code Zelinda": [{"code": "unique"}],
            "UNIQUE constraint failed: index 'Zelinda'": [{"code": "unique"}],
            "CHECK constraint failed: Zelinda": [{"code": "check"}],
            "NOT NULL constraint failed: reasons_app_box.needed": [
                {"field": "needed", "label": "Needed", "code": "not_null"}
            ],
            "Zelinda Quaglia": [{"code": "constraint"}],
        }
        for text, expected in cases.items():
            row = self.raise_it(partial(IntegrityError, text), BoxRaisingView)
            with self.subTest(text=text):
                self.assertEqual(self.reasons(row), expected)
                self.assertIsNone(row.detail["data"])
                self.assert_never(row)

    def test_the_diagnostics_of_postgresql_that_cannot_be_resolved(self):
        class Diagnostics:
            def __init__(self, **values):
                self.sqlstate = values.get("sqlstate")
                self.table_name = values.get("table_name")
                self.constraint_name = values.get("constraint_name")
                self.column_name = values.get("column_name")
                self.message_detail = values.get("message_detail")

        class Cause(Exception):
            def __init__(self, diag):
                super().__init__(SENT)
                self.diag = diag

        def error(**values):
            exc = IntegrityError(SENT)
            exc.__cause__ = Cause(Diagnostics(**values))
            return exc

        box = "reasons_app_box"
        cases = [
            # "is still referenced": the columns of Key belong to the other table, not to the one of the diagnostics.
            (
                {
                    "sqlstate": "23503",
                    "table_name": "reasons_app_item",
                    "constraint_name": "renamed_fk",
                    "message_detail": 'Key (id)=(1) is still referenced from table "reasons_app_item".',
                },
                [{"code": "foreign_key"}],
                {"constraint": "renamed_fk"},
            ),
            (
                {"sqlstate": "23505", "table_name": box, "message_detail": "Key (Zelinda)=(Quaglia) already exists."},
                [{"code": "unique"}],
                None,
            ),
            (
                {
                    "sqlstate": "23505",
                    "table_name": box,
                    "message_detail": "Key (lower(code))=(Zelinda) already exists.",
                },
                [{"code": "unique"}],
                None,
            ),
            (
                {"sqlstate": "23514", "table_name": box, "message_detail": "Failing row contains (Zelinda, Quaglia)."},
                [{"code": "check"}],
                None,
            ),
            ({"sqlstate": "23999", "constraint_name": "Zelinda Quaglia"}, [{"code": "constraint"}], None),
            ({"sqlstate": "23P01", "table_name": "Zelinda"}, [{"code": "exclusion"}], None),
            # PostgreSQL translates the sentence after lc_messages: only the list of columns counts.
            (
                {"sqlstate": "23505", "table_name": box, "message_detail": "La chiave (code)=(Zelinda) esiste già."},
                [{"field": "code", "label": "Code", "code": "unique"}],
                None,
            ),
            (
                {
                    "sqlstate": "23P01",
                    "table_name": box,
                    "message_detail": "Key (shelf, slot)=(Zelinda, Quaglia) conflicts with existing key (shelf, slot)=(a, b).",
                },
                [
                    {"field": "shelf", "label": "Shelf", "code": "exclusion"},
                    {"field": "slot", "label": "Slot", "code": "exclusion"},
                ],
                None,
            ),
        ]
        for values, expected, data in cases:
            row = self.raise_it(partial(error, **values), BoxRaisingView)
            with self.subTest(values=values):
                self.assertEqual((self.reasons(row), row.detail["data"]), (expected, data))
                self.assert_never(row)

    def test_a_personal_field_keeps_only_field_and_label(self):
        row = self.raise_it(lambda: IntegrityError("UNIQUE constraint failed: reasons_app_contact.email"))
        self.assertEqual(self.reasons(row), [{"field": "email", "label": "Email", "code": "unique"}])


class BlockedDeletionReasonTests(ReasonsTestCase):
    def setUp(self):
        super().setUp()
        self.box = Box.objects.create(code="c", shelf="s", slot="1")

    def delete(self):
        row, response = self.raising(self.box.delete, BoxRaisingView, method="delete")
        self.assertEqual(response.status_code, 400)
        self.assert_never(row)
        return row

    def test_protect_counts_each_linked_table(self):
        for _ in range(3):
            Item.objects.create(title=SENT, box=self.box)
        row = self.delete()
        self.assertEqual(self.reasons(row), [{"label": "items", "code": "protected", "count": 3}])
        self.assertEqual(row.summary.splitlines()[1], "items: 3")

    def test_restrict_uses_the_singular_for_one(self):
        Clip.objects.create(title=SENT, box=self.box)
        row = self.delete()
        self.assertEqual(self.reasons(row), [{"label": "clip", "code": "restricted", "count": 1}])

    def test_several_tables(self):
        objects = [Item.objects.create(title=SENT, box=self.box), Clip.objects.create(title=SENT, box=self.box)]
        row = self.raise_it(lambda: ProtectedError(SENT, set(objects)))
        self.assertEqual(
            self.reasons(row),
            [{"label": "clip", "code": "protected", "count": 1}, {"label": "item", "code": "protected", "count": 1}],
        )
        self.assert_never(row)

    def test_no_objects(self):
        for factory in (lambda: ProtectedError(SENT, None), lambda: RestrictedError(SENT, None)):
            row = self.raise_it(factory)
            self.assertNotIn("reasons", row.detail)
            self.assert_never(row)


class OtherRefusalTests(ReasonsTestCase):
    def test_the_code_of_the_exception_and_only_standard_messages(self):
        cases = [
            (PermissionDenied, "permission_denied", "You do not have permission to perform this action."),
            (lambda: PermissionDenied(f"{SENT} cannot."), "permission_denied", None),
            (lambda: PermissionDenied("Nope.", code="not_the_owner"), "not_the_owner", None),
            (DjangoPermissionDenied, "permission_denied", "You do not have permission to perform this action."),
            (lambda: DjangoPermissionDenied(SENT), "permission_denied", None),
            (NotFound, "not_found", "Not found."),
            (lambda: Http404(SENT), "not_found", None),
            (lambda: MethodNotAllowed("ZELINDA"), "method_not_allowed", 'Method "…" not allowed.'),
            (lambda: Throttled(wait=30), "throttled", None),
            (lambda: ConfirmationRequired({"conflicts": [SENT]}), "confirm_required", None),
            (lambda: PermissionDenied({"detail": SENT, "code": SENT}), "permission_denied", None),
        ]
        for factory, code, message in cases:
            row = self.raise_it(factory)
            with self.subTest(code=code, message=message):
                expected = {"code": code} if message is None else {"code": code, "message": message}
                self.assertEqual(self.reasons(row), [expected])
                self.assert_never(row)

    def test_a_server_error_has_no_reasons(self):
        class Broken(APIException):
            default_detail = SENT

        row, response = self.raising(lambda: (_ for _ in ()).throw(Broken()))
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("reasons", row.detail)
        self.assert_never(row)


class ObjectIdTests(ReasonsTestCase):
    def object_id(self, view=DetailView, initkwargs=None, **kwargs):
        return self.refuse(view, initkwargs=initkwargs, **kwargs)[0].object_id

    def test_the_primary_key_of_a_detail_view(self):
        self.assertEqual(self.object_id(pk="12"), "12")
        self.assertEqual(self.object_id(pk=12), "12")
        self.assertEqual(self.object_id(initkwargs={"lookup_field": "id"}, id="7"), "7")
        self.assertEqual(self.object_id(initkwargs={"lookup_url_kwarg": "box"}, box="9"), "9")

    def test_text_chosen_by_the_client_never_enters(self):
        for value in ("Zelinda", "12 Zelinda", "-1", "1.5", "١٢", "9" * 30, ""):
            with self.subTest(value=value):
                row = self.refuse(DetailView, pk=value)[0]
                self.assertEqual(row.object_id, "")
        self.assertEqual(self.object_id(initkwargs={"lookup_field": "code"}, code="12"), "")
        self.assertEqual(self.object_id(), "")
        self.assertEqual(self.object_id(view=NoneQuerysetView, pk="12"), "")
        self.assertEqual(self.object_id(initkwargs={"queryset": Code.objects.all()}, pk="12"), "")

    def test_the_key_of_a_parent_in_a_list_route_is_not_the_record(self):
        # parents/<int:pk>/boxes/: pk is the parent, not a box.
        class BoxViewSet(viewsets.ModelViewSet):
            queryset = Box.objects.all()

        listed = generics.ListCreateAPIView(queryset=Box.objects.all())
        detail = generics.RetrieveUpdateDestroyAPIView(queryset=Box.objects.all())
        collection, one = BoxViewSet(detail=False, action="create"), BoxViewSet(detail=True, action="update")
        by_hand, by_hand_list = BoxViewSet(action="partial_update"), BoxViewSet(action="list")
        for view in (listed, detail, collection, one, by_hand, by_hand_list):
            view.kwargs = {"pk": 12}
        self.assertEqual([record_id(view) for view in (listed, collection, by_hand_list)], ["", "", ""])
        self.assertEqual([record_id(view) for view in (detail, one, by_hand)], ["12", "12", "12"])

    def test_a_uuid_key_is_written_again(self):
        key = uuid.uuid4()
        queryset = {"queryset": UuidRef.objects.all()}
        self.assertEqual(self.object_id(initkwargs=queryset, pk=str(key).upper()), str(key))
        self.assertEqual(self.object_id(initkwargs=queryset, pk=key), str(key))
        self.assertEqual(self.object_id(initkwargs=queryset, pk="Zelinda"), "")


class SummaryAndSentenceTests(ReasonsTestCase):
    def test_one_line_per_reason_in_the_summary(self):
        row = self.validate({"status": SENT})
        self.assertEqual(row.summary.splitlines()[1:], ["Title: required", "Status: invalid_choice"])

    def test_the_sentence_says_the_fields(self):
        row = self.validate({"status": SENT})
        with translation.override("en"):
            self.assertEqual(describe_row(row), "Request with invalid data (POST, 400) · Title, Status")

    def test_the_sentence_of_a_blocked_deletion(self):
        box = Box.objects.create(code="c", shelf="s", slot="1")
        for _ in range(3):
            Item.objects.create(title=SENT, box=box)
        row = self.raising(box.delete, BoxRaisingView, method="delete")[0]
        with translation.override("en"):
            self.assertEqual(describe_row(row), "Deletion blocked by related records (DELETE) · items: 3")

    def test_the_sentence_is_bounded(self):
        row = self.raise_it(lambda: ValidationError({f"field_{index}": ["x"] for index in range(30)}))
        with translation.override("en"):
            sentence = describe_row(row)
        self.assertTrue(sentence.endswith("Field 9, …"), sentence)
        self.assertLessEqual(len(sentence), 1000)

    def test_old_and_malformed_rows_read_as_before(self):
        row = self.validate({})
        plain = "Request with invalid data (POST, 400)"
        for reasons in (None, "Title", 3, [None, 3, "x"], [{"label": 5}], [{"label": ""}], {"label": "Title"}, []):
            row.detail = {**row.detail, "reasons": reasons}
            with self.subTest(reasons=reasons), translation.override("en"):
                self.assertEqual(describe_row(row), plain)
        del row.detail["reasons"]
        with translation.override("en"):
            self.assertEqual(describe_row(row), plain)

    def test_log_event_redacts_the_reasons_and_leaves_no_empty_key(self):
        reasons = [{"field": "title", "code": "invalid", "message": "password=Zelinda"}]
        log_event(reserved("SYS", "RQ", 90), "rejected", info="x", reasons=reasons)
        row = Log.objects.order_by("-pk").first()
        self.assert_never(row, "Zelinda")
        log_event(reserved("SYS", "RQ", 90), "rejected", info="x", reasons=[])
        self.assertNotIn("reasons", Log.objects.order_by("-pk").first().detail)

    @skipUnlessDBFeature("supports_transactions")
    def test_the_answer_never_changes(self):
        row, response = self.refuse(ValidateView, {"status": "open"})
        self.assertEqual(response.data, {"title": [ErrorDetail("This field is required.", "required")]})
