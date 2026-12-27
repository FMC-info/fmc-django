"""Riga unica delle Impostazioni (D37, D38).

Qui sta ciò che lo staff cambia senza uno sviluppatore: la casella della posta dell'applicazione,
i destinatari delle notifiche, la simulazione degli invii. Ciò che serve per avviare il sito
(SECRET_KEY, database, mail sistemistica) resta nel .env.
"""

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.utils.translation import gettext_lazy as _

from fmc_django.common.fields import EncryptedTextField

SINGLETON_PK = 1
# Solo le porte di invio (SMTP, SMTPS, submission, alternativa): una porta qualsiasi
# farebbe aprire connessioni verso servizi che non sono posta.
SMTP_PORTS = (25, 465, 587, 2525)
# L21, AU06: minimum days of each duration, so that the audit cannot be emptied from the Settings.
LOG_RETENTION_MINIMUMS = {"log_retention_days": 30, "log_error_retention_days": 90, "log_system_retention_days": 90}
LOG_RETENTION_MAXIMUM = 36500  # A hundred years.


def _retention_validators(field):
    return [MinValueValidator(LOG_RETENTION_MINIMUMS[field]), MaxValueValidator(LOG_RETENTION_MAXIMUM)]


def validate_smtp_port(value):
    """Allow only the standard SMTP ports (checked when saving through forms and the API)."""
    if value not in SMTP_PORTS:
        raise ValidationError(
            _("Allowed SMTP ports: %(ports)s."),
            code="invalid_smtp_port",
            params={"ports": ", ".join(str(port) for port in SMTP_PORTS)},
        )


class AppSettings(models.Model):
    # Indirizzi e utente sono dati di persone: nel log delle modifiche solo oscurati (L10).
    gdpr_sensitive_fields = ["mail_username", "mail_from_email", "notify_recipients"]

    mail_host = models.CharField(
        _("SMTP host"), max_length=200, blank=True, default="", db_comment="Server that sends the application emails."
    )
    mail_port = models.PositiveIntegerField(
        _("SMTP port"), default=587, validators=[validate_smtp_port], db_comment="Port of the SMTP server."
    )
    mail_username = models.CharField(
        _("SMTP user"), max_length=200, blank=True, default="", db_comment="User of the application mailbox."
    )
    mail_password = EncryptedTextField(
        _("SMTP password"), blank=True, default="", db_comment="Password of the application mailbox, encrypted."
    )
    mail_use_tls = models.BooleanField(
        _("Use STARTTLS"), default=True, db_comment="True to secure the connection with STARTTLS."
    )
    mail_use_ssl = models.BooleanField(
        _("Use SSL"), default=False, db_comment="True to secure the connection with SSL from the start."
    )
    mail_from_email = models.EmailField(
        _("Sender"),
        max_length=254,
        blank=True,
        default="",
        help_text=_("Sender of the application emails. Empty: the system mailbox of the site."),
        db_comment="Sender of the application emails, empty to use the system mailbox.",
    )
    notify_recipients = models.TextField(
        _("Notification recipients"),
        blank=True,
        default="",
        help_text=_("One email address per line. Empty: the system mailbox of the site."),
        db_comment="Addresses that receive the notifications, one per line.",
    )
    simulate_send = models.BooleanField(
        _("Simulate sending"),
        default=False,
        help_text=_("The emails are really sent, but to the sender instead of the recipients."),
        db_comment="True to send the emails to the sender instead of the recipients.",
    )
    log_retention_days = models.PositiveIntegerField(
        _("Retention of information log rows (days)"),
        null=True,
        blank=True,
        validators=_retention_validators("log_retention_days"),
        help_text=_("Empty: the duration set for the site."),
        db_comment="Days the information log rows are kept, empty to use the site setting.",
    )
    log_error_retention_days = models.PositiveIntegerField(
        _("Retention of warnings and errors in the log (days)"),
        null=True,
        blank=True,
        validators=_retention_validators("log_error_retention_days"),
        help_text=_("Empty: the duration set for the site."),
        db_comment="Days the warning and error log rows are kept, empty to use the site setting.",
    )
    log_system_retention_days = models.PositiveIntegerField(
        _("Retention of system log rows (days)"),
        null=True,
        blank=True,
        validators=_retention_validators("log_system_retention_days"),
        help_text=_("Empty: the duration set for the site."),
        db_comment="Days the system log rows are kept, empty to use the site setting.",
    )
    updated_at = models.DateTimeField(_("updated at"), auto_now=True, db_comment="Last change of the settings.")

    class Meta:
        db_table_comment = "Settings the staff can change, always a single row."
        verbose_name = _("Settings")
        verbose_name_plural = _("Settings")
        # STARTTLS e SSL insieme fanno fallire la connessione SMTP: vietati anche fuori dall'API.
        constraints = [
            models.CheckConstraint(
                condition=~(models.Q(mail_use_tls=True) & models.Q(mail_use_ssl=True)),
                name="fmc_settings_not_tls_and_ssl",
            )
        ]

    def __str__(self):
        return str(_("Settings"))

    def save(self, *args, **kwargs):
        """Always the row 1, in a transaction with its log (L17)."""
        self.pk = SINGLETON_PK
        with transaction.atomic():
            super().save(*args, **kwargs)

    @property
    def mail_configured(self):
        """True when the application mailbox can send (host and sender filled in)."""
        return bool(self.mail_host and self.mail_from_email)

    @property
    def recipients(self):
        """Notification recipients as a list, without empty lines."""
        lines = self.notify_recipients.replace(",", "\n").splitlines()
        return [line.strip() for line in lines if line.strip()]


def get_settings():
    """The settings row; an unsaved row with the defaults when the migration has not created it yet."""
    return AppSettings.objects.filter(pk=SINGLETON_PK).first() or AppSettings(pk=SINGLETON_PK)
