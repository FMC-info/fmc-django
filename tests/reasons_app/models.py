"""One model with personal data and one with every kind of database constraint.

No foreign key to a migrated model: the app has no migrations and its tables are created before them.
"""

from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower


class Contact(models.Model):
    full_name = models.CharField("Full name", max_length=40)
    email = models.EmailField("Email", blank=True)
    nickname = models.CharField("Nickname", max_length=10, blank=True)
    age = models.IntegerField("Age", null=True, blank=True)
    api_token = models.CharField("Token", max_length=40, blank=True)

    gdpr_sensitive_fields = ["full_name", "email"]

    def __str__(self):
        return self.full_name

    @property
    def display(self):
        return self.full_name


class Box(models.Model):
    code = models.CharField("Code", max_length=40, unique=True)
    shelf = models.CharField("Shelf", max_length=40)
    slot = models.CharField("Slot", max_length=40)
    label = models.CharField("Label", max_length=40, blank=True)
    size = models.IntegerField("Size", default=1)
    needed = models.CharField("Needed", max_length=40, default="x")

    class Meta:
        verbose_name = "box"
        verbose_name_plural = "boxes"
        unique_together = [("shelf", "slot")]
        constraints = [
            models.UniqueConstraint(Lower("label"), condition=~Q(label=""), name="reasons_box_label_ci"),
            models.CheckConstraint(condition=Q(size__gte=1), name="reasons_box_size_positive"),
        ]

    def __str__(self):
        return self.code


class Item(models.Model):
    title = models.CharField("Title", max_length=40)
    box = models.ForeignKey(Box, verbose_name="Box", on_delete=models.PROTECT, related_name="items")
    contact = models.ForeignKey(Contact, null=True, blank=True, on_delete=models.SET_NULL, related_name="items")

    class Meta:
        verbose_name = "item"
        verbose_name_plural = "items"

    def __str__(self):
        return self.title


class Clip(models.Model):
    title = models.CharField("Title", max_length=40)
    box = models.ForeignKey(Box, on_delete=models.RESTRICT, related_name="clips")

    class Meta:
        verbose_name = "clip"
        verbose_name_plural = "clips"

    def __str__(self):
        return self.title


class Code(models.Model):
    """A primary key that is text: its value is never stored as the id of a refused request."""

    slug = models.CharField(max_length=40, primary_key=True)

    def __str__(self):
        return self.slug
