"""Who and when of a record in the API (U40): AuditFieldsMixin of common.serializers."""

from django.contrib.auth import get_user_model
from django.db import models
from django.test import TestCase
from django.test.utils import isolate_apps
from rest_framework import serializers

from fmc_django.common.metadata import RelationalMetadata
from fmc_django.common.serializers import AuditFieldsMixin
from tests.models import Document

NAMES = ["created_by", "created_at", "updated_by", "updated_at"]


@isolate_apps("tests")
def note_serializer():
    class Note(models.Model):
        text = models.CharField(max_length=20)
        created_by = models.ForeignKey(
            get_user_model(), verbose_name="Author", null=True, on_delete=models.SET_NULL, related_name="+"
        )
        created_at = models.DateTimeField("Created", auto_now_add=True)
        updated_by = models.ForeignKey(get_user_model(), null=True, on_delete=models.SET_NULL, related_name="+")
        updated_at = models.DateTimeField(auto_now=True)

        class Meta:
            app_label = "tests"

        def __str__(self):
            return self.text

    class NoteSerializer(AuditFieldsMixin, serializers.ModelSerializer):
        class Meta:
            model = Note
            fields = ["text", *NAMES]

    return NoteSerializer


class AuditFieldsMixinTests(TestCase):
    def test_the_users_are_text_and_the_dates_iso(self):
        user = get_user_model().objects.create_user("staff1", password="x-long-password")
        serializer = note_serializer()
        note = serializer.Meta.model(text="x", created_by=user, created_at="2026-03-10T10:30:00Z")
        data = serializer(note).data
        self.assertEqual(data["created_by"], str(user))
        self.assertIsNone(data["updated_by"])
        self.assertEqual(data["created_at"], "2026-03-10T10:30:00Z")
        self.assertIsNone(data["updated_at"])

    def test_the_fields_are_read_only_with_the_labels_of_the_model(self):
        user = get_user_model().objects.create_user("staff1", password="x-long-password")
        built = note_serializer()(data={"text": "x", "created_by": user.pk, "updated_at": "2020-01-01T00:00:00Z"})
        self.assertTrue(built.is_valid(), built.errors)
        self.assertEqual(dict(built.validated_data), {"text": "x"})
        for name in NAMES:
            with self.subTest(name=name):
                info = RelationalMetadata().get_field_info(built.fields[name])
                self.assertTrue(info["read_only"])
                self.assertNotIn("choices", info)
        self.assertEqual(built.fields["created_by"].label, "Author")
        self.assertEqual(built.fields["created_at"].label, "Created")

    def test_only_the_fields_the_serializer_lists(self):
        # Document ha created_by e updated_at ma non gli altri due: il mixin non li pretende.
        class DocumentSerializer(AuditFieldsMixin, serializers.ModelSerializer):
            class Meta:
                model = Document
                fields = ["title", "created_by", "updated_at"]

        self.assertEqual(list(DocumentSerializer().fields), ["title", "created_by", "updated_at"])
        self.assertTrue(DocumentSerializer().fields["updated_at"].read_only)

    def test_a_field_declared_by_hand_wins(self):
        class DocumentSerializer(AuditFieldsMixin, serializers.ModelSerializer):
            created_by = serializers.CharField(source="created_by_name", read_only=True)

            class Meta:
                model = Document
                fields = ["created_by"]

        self.assertEqual(DocumentSerializer(Document(created_by_name="gone")).data["created_by"], "gone")
