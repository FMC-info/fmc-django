"""Texts received by the API with Unix line endings, for every ModelSerializer of the project.

A form with a file is sent in multipart, and the browser turns every new line of the texts into
CRLF (HTML standard); JSON keeps what the user wrote. Saved as they arrive, the same text would
change at every save and the audit log would show changes that are not there.
"""

from django.db import models
from rest_framework import serializers

from fmc_django.common.fields import EncryptedTextField


def normalize_newlines(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n")


class NormalizedCharField(serializers.CharField):
    """CharField that turns CRLF and CR into LF before the validators (max_length included)."""

    def to_internal_value(self, data):
        return normalize_newlines(super().to_internal_value(data))


def install_text_normalization():
    """Map the text model fields to NormalizedCharField in DRF's ModelSerializer.

    Called by the ready() of every app of the package: idempotent. The mapping follows the class
    hierarchy, so the translated fields of modeltranslation get it too. Secrets stay as sent: the
    encrypted field keeps DRF's plain CharField. Fields declared by hand in a serializer
    (`serializers.CharField(...)`) do not change.
    """
    mapping = serializers.ModelSerializer.serializer_field_mapping
    mapping[models.CharField] = NormalizedCharField
    mapping[models.TextField] = NormalizedCharField
    mapping[EncryptedTextField] = serializers.CharField
