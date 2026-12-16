"""Models used only by the package tests: one record with every kind of field the log handles."""

import uuid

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


class Rating(models.IntegerChoices):
    LOW = 1, "Low"
    HIGH = 2, "High"


class SmallRef(models.Model):
    """A model with a SmallAutoField key: its column is narrower than the default one."""

    id = models.SmallAutoField(primary_key=True)
    name = models.CharField(max_length=40, blank=True)

    def __str__(self):
        return self.name


class UuidRef(models.Model):
    """A model with a UUID key."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    name = models.CharField(max_length=40, blank=True)

    def __str__(self):
        return self.name


class Parcel(models.Model):
    """One column of every type the list filters (common.filters) convert: the tests filter this model."""

    label = models.CharField(max_length=40, blank=True)
    note = models.TextField(blank=True)
    flag = models.BooleanField(default=False)
    small = models.SmallIntegerField(null=True, blank=True)
    positive_small = models.PositiveSmallIntegerField(null=True, blank=True)
    number = models.IntegerField(null=True, blank=True)
    positive = models.PositiveIntegerField(null=True, blank=True)
    big = models.BigIntegerField(null=True, blank=True)
    positive_big = models.PositiveBigIntegerField(null=True, blank=True)
    year = models.IntegerField(null=True, blank=True)
    amount = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    ratio = models.FloatField(null=True, blank=True)
    day = models.DateField(null=True, blank=True)
    moment = models.DateTimeField(null=True, blank=True)
    clock = models.TimeField(null=True, blank=True)
    span = models.DurationField(null=True, blank=True)
    uid = models.UUIDField(null=True, blank=True)
    address = models.GenericIPAddressField(null=True, blank=True)
    address_v4 = models.GenericIPAddressField(protocol="IPv4", null=True, blank=True)
    kind = models.CharField(max_length=10, choices=[("a", "A"), ("b", "B")], blank=True)
    grouped = models.CharField(max_length=10, choices=[("Group", [("x", "X"), ("y", "Y")]), ("z", "Z")], blank=True)
    rating = models.IntegerField(choices=Rating.choices, null=True, blank=True)
    folder = models.ForeignKey(Folder, null=True, blank=True, on_delete=models.SET_NULL, related_name="parcels")
    small_ref = models.ForeignKey(SmallRef, null=True, blank=True, on_delete=models.SET_NULL, related_name="parcels")
    uuid_ref = models.ForeignKey(UuidRef, null=True, blank=True, on_delete=models.SET_NULL, related_name="parcels")
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="children")
    tags = models.ManyToManyField(Tag, blank=True, related_name="parcels")

    def __str__(self):
        return self.label


class Entry(models.Model):
    """A list entry with a display order, an active flag and a protected link to a folder.

    The tests of the base viewsets and of the exception handler use it: `order` for the reorder action,
    `is_active` for the public base, `folder` as the owner of the client base and as the record that
    cannot be deleted while entries point to it.
    """

    title = models.CharField(max_length=50, unique=True)
    order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    link = models.URLField("Link", blank=True, help_text="The site")
    folder = models.ForeignKey(Folder, null=True, blank=True, on_delete=models.PROTECT, related_name="entries")

    class Meta:
        ordering = ("order", "title")
        verbose_name_plural = "entries"

    def __str__(self):
        return self.title


class Memo(models.Model):
    """A note that keeps its folder: RESTRICT, so the deletion of the folder raises RestrictedError.

    The tests of the exception handler use it beside Entry (PROTECT, ProtectedError).
    """

    title = models.CharField(max_length=50)
    folder = models.ForeignKey(Folder, null=True, blank=True, on_delete=models.RESTRICT, related_name="memos")

    def __str__(self):
        return self.title


class EmailUser(AbstractEmailUser):
    """Concrete user on the package base, beside auth.User (the log tests log in with a username)."""

    # Senza related_name propri i due molti-a-molti si scontrerebbero con quelli di auth.User.
    groups = models.ManyToManyField(Group, blank=True, related_name="+")
    user_permissions = models.ManyToManyField(Permission, blank=True, related_name="+")

    class Meta(AbstractEmailUser.Meta):
        pass
