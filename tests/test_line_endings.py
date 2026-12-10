"""Line endings of the texts sent to the API: a form with a file goes in multipart, and the browser
turns every new line into CRLF; saved as it is, the log would show changes that are not there."""

from django.test import TestCase
from rest_framework import serializers
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.test import APIRequestFactory
from rest_framework.views import APIView

from fmc_django.common.fields import EncryptedTextField
from tests.models import Credential, Document


class DocumentSerializer(serializers.ModelSerializer):
    """A plain project serializer: nothing declared for the new lines."""

    class Meta:
        model = Document
        fields = ("title", "notes")


class CredentialSerializer(serializers.ModelSerializer):
    class Meta:
        model = Credential
        fields = ("name", "secret")


class EchoView(APIView):
    authentication_classes = ()
    permission_classes = ()
    parser_classes = (JSONParser, MultiPartParser)

    def post(self, request):
        serializer = DocumentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(serializer.validated_data)


class LineEndingTests(TestCase):
    def post(self, data, format):
        request = APIRequestFactory().post("/", data, format=format)
        return EchoView.as_view()(request).data

    def test_multipart_and_json_texts_get_unix_line_endings(self):
        for format in ("multipart", "json"):
            with self.subTest(format=format):
                data = self.post({"title": "One\r\nTwo", "notes": "Mon 9-12\r\nTue 9-12\rWed\n"}, format)
                self.assertEqual(data["title"], "One\nTwo")
                self.assertEqual(data["notes"], "Mon 9-12\nTue 9-12\nWed")  # trim di DRF come prima

    def test_length_is_checked_on_the_normalized_text(self):
        # max_length 100: con CRLF sono 121 caratteri, normalizzati 81.
        serializer = DocumentSerializer(data={"title": "a\r\n" * 40 + "b"})
        self.assertTrue(serializer.is_valid(), serializer.errors)

    def test_encrypted_secrets_are_kept_as_sent(self):
        self.assertTrue(issubclass(EncryptedTextField, type(Credential._meta.get_field("secret"))))
        serializer = CredentialSerializer(data={"name": "a", "secret": "x\r\ny"})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        self.assertEqual(serializer.validated_data["secret"], "x\r\ny")
