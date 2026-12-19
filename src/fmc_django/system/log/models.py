"""Model of the audit log (audit-log.md, L19, L22): one row per event, written only by log_event()."""

from django.conf import settings
from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .writing import SUMMARY_MAX_LENGTH


class Severity(models.TextChoices):
    INFO = "I", _("Information")
    WARNING = "W", _("Warning")
    ERROR = "E", _("Error")
    SEVERE = "S", _("Severe")
    FATAL = "F", _("Fatal")


class Log(models.Model):
    service = models.CharField(_("domain"), max_length=3, db_comment="Domain of the project, three letters.")
    subsystem = models.CharField(
        _("subsystem"), max_length=2, db_comment="Technical area, two letters, such as DB for the database."
    )
    code = models.CharField(
        _("code"), max_length=8, db_comment="Full code of the event: domain, subsystem, number and severity."
    )
    type = models.CharField(
        _("severity"), max_length=1, choices=Severity.choices, db_comment="Severity of the event, one letter."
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
        db_comment="Login name of the author, kept after the user is deleted.",
    )
    # default e non auto_now_add: la copia dei log vecchi conserva la data originale.
    created_at = models.DateTimeField(_("created at"), default=timezone.now, db_comment="When the event happened.")

    class Meta:
        db_table_comment = "Audit log of the site, one row per event."
        verbose_name = _("log entry")
        verbose_name_plural = _("log entries")
        # pk in coda: ordine totale, due righe nello stesso istante non si scambiano fra le pagine.
        ordering = ["-created_at", "-pk"]
        indexes = [
            models.Index(fields=["-created_at"], name="fmc_log_created_at_idx"),
            models.Index(fields=["service"], name="fmc_log_service_idx"),
            models.Index(fields=["subsystem"], name="fmc_log_subsystem_idx"),
            models.Index(fields=["code"], name="fmc_log_code_idx"),
            models.Index(fields=["entity"], name="fmc_log_entity_idx"),
        ]

    def __str__(self):
        return f"{self.code} {self.summary.splitlines()[0] if self.summary else ''}"[:80]
