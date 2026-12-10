"""Models used only by the package tests: one record with every kind of field the log handles."""

from django.conf import settings
from django.contrib.auth.models import Group, Permission
from django.db import models

from fmc_django.auth.models import AbstractEmailUser
from fmc_django.common.fields import EncryptedTextField as RealEncryptedTextField


class EncryptedTextField(models.TextField):
    """Stand-in with the same class name as the EncryptedTextField of the projects."""


class Status(models.TextChoices):
    DRAFT = "draft", "Draft"
    SENT = "sent", "Sent"


class Folder(models.Model):
    name = models.CharField(max_length=50)

    def __str__(self):
        return self.name


class Tag(models.Model):
    name = models.CharField(max_length=50)

    def __str__(self):
        return self.name


class Document(models.Model):
    title = models.CharField("Title", max_length=100)
    status = models.CharField("Status", max_length=10, choices=Status.choices, default=Status.DRAFT)
    folder = models.ForeignKey(Folder, null=True, blank=True, on_delete=models.SET_NULL)
    attachment = models.FileField(upload_to="docs/", blank=True)
    api_key = models.CharField(max_length=50, blank=True)
    token = models.CharField(max_length=50, blank=True)
    private_notes = EncryptedTextField(blank=True)
    notes = models.TextField(blank=True)
    extra = models.JSONField(default=dict, blank=True)
    tags = models.ManyToManyField(Tag, verbose_name="Tags", blank=True, related_name="documents")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_by_name = models.CharField(max_length=150, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.title


class Person(models.Model):
    """A record with personal data: named `Person #id` in the summary."""

    name = models.CharField(max_length=100)
    email = models.EmailField(blank=True)

    gdpr_sensitive_fields = ["name", "email"]

    def __str__(self):
        return self.name


class Credential(models.Model):
    """A record with a real encrypted secret (fmc_django.common.fields)."""

    name = models.CharField(max_length=50)
    secret = RealEncryptedTextField(blank=True)

    def __str__(self):
        return self.name


class EmailUser(AbstractEmailUser):
    """Concrete user on the package base, beside auth.User (the log tests log in with a username)."""

    # Senza related_name propri i due molti-a-molti si scontrerebbero con quelli di auth.User.
    groups = models.ManyToManyField(Group, blank=True, related_name="+")
    user_permissions = models.ManyToManyField(Permission, blank=True, related_name="+")

    class Meta(AbstractEmailUser.Meta):
        pass
