"""The queue of the system emails (D14). A technical table: not tracked in the audit log."""

from django.db import models
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from .registry import KIND_MAX_LENGTH


class OutgoingEmail(models.Model):
    """A system email still to send: how to compose it, never its text, address, link or token (D38, AU05)."""

    kind = models.CharField(
        _("type"), max_length=KIND_MAX_LENGTH, db_comment="Kind of email, which says who composes it."
    )
    params = models.JSONField(
        _("parameters"),
        default=dict,
        blank=True,
        db_comment="What is needed to compose the email when it is sent; never its text, a link or a token.",
    )
    attempts = models.PositiveSmallIntegerField(
        _("attempts"), default=0, db_comment="How many times the sending has failed."
    )
    next_attempt_at = models.DateTimeField(
        _("next attempt"), default=timezone.now, db_comment="Not tried before; moved ahead while a process sends it."
    )
    expires_at = models.DateTimeField(
        _("expires at"),
        null=True,
        blank=True,
        db_comment="After this the email is not sent, empty if it never expires.",
    )
    failed_at = models.DateTimeField(
        _("failed at"), null=True, blank=True, db_comment="When the sending was given up, empty while it is retried."
    )
    last_error = models.CharField(
        _("last error"),
        max_length=100,
        blank=True,
        default="",
        db_comment="Type of the last error, never its message.",
    )
    created_at = models.DateTimeField(_("created at"), default=timezone.now, db_comment="When the email was asked.")

    class Meta:
        db_table_comment = "System emails waiting to be sent, or given up in the last 30 days."
        verbose_name = _("outgoing email")
        verbose_name_plural = _("outgoing emails")
        indexes = [
            models.Index(
                fields=["next_attempt_at"], condition=models.Q(failed_at__isnull=True), name="fmc_mail_due_idx"
            ),
        ]

    def __str__(self):
        return f"OutgoingEmail #{self.pk}"
