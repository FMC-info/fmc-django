"""Model of the audit log (audit-log.md, L19, L22): one row per event, written only by log_event().

`domain`, `object_code` and `severity` were `service`, `subsystem` and `type`: the columns keep the old
names (db_column) and the old attributes stay as deprecated properties for one version.
"""

import os
import warnings

import django
from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .writing import SUMMARY_MAX_LENGTH

# L'avviso deve indicare la riga del sito, non django.db.models.base che assegna i kwargs.
_DJANGO_DIRECTORY = os.path.dirname(django.__file__) + os.sep


def _warn_old_name(old: str, new: str) -> None:
    warnings.warn(
        f"Log.{old} is deprecated, use Log.{new}",
        DeprecationWarning,
        stacklevel=3,
        skip_file_prefixes=(_DJANGO_DIRECTORY,),
    )


def _old_name(old: str, new: str) -> property:
    def read(self):
        _warn_old_name(old, new)
        return getattr(self, new)

    def write(self, value):
        _warn_old_name(old, new)
        setattr(self, new, value)

    return property(read, write)


class Severity(models.TextChoices):
    INFO = "I", _("Information")
    WARNING = "W", _("Warning")
    ERROR = "E", _("Error")
    SEVERE = "S", _("Severe")
    FATAL = "F", _("Fatal")


class Log(models.Model):
    # db_column: le colonne non si rinominano, il codice e le copie scritte per 0001 continuano a girare (P11).
    domain = models.CharField(
        _("domain"), db_column="service", max_length=3, db_comment="Domain of the project, three letters."
    )
    object_code = models.CharField(
        _("object"),
        db_column="subsystem",
        max_length=2,
        db_comment="What the event is about, two letters: a table or a common area such as ML for mail.",
    )
    code = models.CharField(
        _("code"), max_length=8, db_comment="Full code of the event: domain, object, number and severity."
    )
    severity = models.CharField(
        _("severity"),
        db_column="type",
        max_length=1,
        choices=Severity.choices,
        db_comment="Severity of the event, one letter.",
    )
    entity = models.CharField(
        _("table"), max_length=100, blank=True, db_comment="Model the event is about, empty if none."
    )
    object_id = models.CharField(
        _("record id"), max_length=64, blank=True, db_comment="Id of the record the event is about, empty if none."
    )
    action = models.CharField(_("action"), max_length=30, db_comment="What was done, such as create or delete.")
    summary = models.CharField(
        _("summary"), max_length=SUMMARY_MAX_LENGTH, db_comment="Readable description of the event."
    )
    detail = models.JSONField(_("detail"), default=dict, db_comment="Structured data, such as the changed fields.")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("created by"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        db_comment="Author of the event, empty for the system or a deleted user.",
    )
    # Il nome resta anche quando l'utente viene cancellato (L22).
    created_by_name = models.CharField(
        _("created by (name)"),
        max_length=150,
        blank=True,
        db_comment="Who did it: login name of the user, name of the command, anonymous or system.",
    )
    # default e non auto_now_add: la copia dei log vecchi conserva la data originale.
    created_at = models.DateTimeField(_("created at"), default=timezone.now, db_comment="When the event happened.")

    service = _old_name("service", "domain")
    subsystem = _old_name("subsystem", "object_code")
    type = _old_name("type", "severity")

    class Meta:
        db_table_comment = "Audit log of the site, one row per event."
        verbose_name = _("log entry")
        verbose_name_plural = _("log entries")
        # pk in coda: ordine totale, due righe nello stesso istante non si scambiano fra le pagine.
        ordering = ["-created_at", "-pk"]
        indexes = [
            models.Index(fields=["-created_at"], name="fmc_log_created_at_idx"),
            models.Index(fields=["domain"], name="fmc_log_service_idx"),
            models.Index(fields=["object_code"], name="fmc_log_subsystem_idx"),
            models.Index(fields=["code"], name="fmc_log_code_idx"),
            models.Index(fields=["entity"], name="fmc_log_entity_idx"),
        ]

    def __str__(self):
        return f"{self.code} {self.summary.splitlines()[0] if self.summary else ''}"[:80]

    def get_type_display(self):
        _warn_old_name("get_type_display()", "get_severity_display()")
        return self.get_severity_display()
