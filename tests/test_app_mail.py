"""Application mail (D37): settings mailbox or system mailbox, sender in copy, simulated sending."""

from cryptography.fernet import Fernet
from django.core import mail
from django.core.mail import EmailMessage
from django.db import IntegrityError
from django.test import TestCase, override_settings

from fmc_django.system.settings.mail import app_mail
from fmc_django.system.settings.models import get_settings

LOCMEM = "django.core.mail.backends.locmem.EmailBackend"


@override_settings(
    EMAIL_BACKEND=LOCMEM,
    FMC_APP_EMAIL_BACKEND=LOCMEM,
    DEFAULT_FROM_EMAIL="system@example.it",
    FMC_LOG_DOMAINS={"SYS": "system"},
    SETTINGS_ENCRYPTION_KEY=Fernet.generate_key().decode(),
)
class AppMailTests(TestCase):
    def configure(self, **values):
        row = get_settings()
        for name, value in values.items():
            setattr(row, name, value)
        row.save()

    def send(self, to=None):
        message = app_mail().prepare(EmailMessage("Subject", "Body"), to=to)
        message.send()
        return mail.outbox[-1]

    def test_without_mailbox_the_system_mailbox_sends_to_itself(self):
        sent = self.send()
        self.assertEqual(sent.from_email, "system@example.it")
        self.assertEqual(sent.to, ["system@example.it"])
        self.assertEqual(sent.cc, [])

    def test_settings_mailbox_sends_to_the_recipients_with_the_sender_in_copy(self):
        self.configure(
            mail_host="smtp.example.it",
            mail_from_email="office@example.it",
            mail_password="s3cret-pass",
            notify_recipients="a@example.it\nb@example.it",
        )
        mailbox = app_mail()
        self.assertEqual(mailbox.connection.__class__.__module__, "django.core.mail.backends.locmem")
        sent = self.send()
        self.assertEqual(sent.from_email, "office@example.it")
        self.assertEqual(sent.to, ["a@example.it", "b@example.it"])
        self.assertEqual(sent.cc, ["office@example.it"])

    def test_explicit_recipients_win_over_the_settings(self):
        self.configure(notify_recipients="a@example.it")
        self.assertEqual(self.send(to=["c@example.it"]).to, ["c@example.it"])

    def test_simulated_sending_reaches_only_the_sender(self):
        self.configure(
            mail_host="smtp.example.it",
            mail_from_email="office@example.it",
            notify_recipients="a@example.it",
            simulate_send=True,
        )
        sent = self.send(to=["customer@example.it"])
        self.assertEqual((sent.to, sent.cc, sent.bcc), (["office@example.it"], [], []))

    def test_the_connection_gets_the_settings_mailbox(self):
        self.configure(
            mail_host="smtp.example.it",
            mail_port=465,
            mail_username="office",
            mail_password="s3cret-pass",
            mail_use_tls=False,
            mail_use_ssl=True,
            mail_from_email="office@example.it",
        )
        with override_settings(FMC_APP_EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend"):
            connection = app_mail().connection
        self.assertEqual(
            (connection.host, connection.port, connection.username, connection.password, connection.use_ssl),
            ("smtp.example.it", 465, "office", "s3cret-pass", True),
        )

    def test_sender_already_among_the_recipients_gets_no_copy(self):
        self.configure(mail_host="smtp.example.it", mail_from_email="office@example.it")
        sent = self.send(to=["office@example.it", "a@example.it"])
        self.assertEqual((sent.to, sent.cc), (["office@example.it", "a@example.it"], []))

    def test_simulated_sending_with_the_system_mailbox(self):
        self.configure(notify_recipients="a@example.it", simulate_send=True)
        sent = self.send()
        self.assertEqual((sent.from_email, sent.to, sent.cc), ("system@example.it", ["system@example.it"], []))

    def test_forced_system_mailbox_keeps_recipients_and_simulation(self):
        self.configure(
            mail_host="smtp.example.it",
            mail_from_email="office@example.it",
            notify_recipients="a@example.it",
        )
        self.assertTrue(app_mail().from_settings)
        fallback = app_mail(system=True)
        self.assertFalse(fallback.from_settings)
        message = fallback.prepare(EmailMessage("Subject", "Body"))
        self.assertEqual(
            (message.from_email, message.to, message.cc), ("system@example.it", ["a@example.it"], ["system@example.it"])
        )

    @override_settings(
        FMC_APP_EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend",
        EMAIL_HOST_USER="system-user",
        EMAIL_HOST_PASSWORD="system-secret",
    )
    def test_system_credentials_never_reach_the_settings_server(self):
        self.configure(mail_host="smtp.example.it", mail_from_email="office@example.it")
        connection = app_mail().connection
        self.assertEqual((connection.username, connection.password), ("", ""))

    @override_settings(
        FMC_APP_EMAIL_BACKEND="django.core.mail.backends.smtp.EmailBackend", EMAIL_HOST_PASSWORD="system-secret"
    )
    def test_unreadable_password_is_sent_as_empty(self):
        self.configure(mail_host="smtp.example.it", mail_from_email="office@example.it", mail_password="s3cret-pass")
        # Chiave diversa: il segreto salvato non si legge più.
        with (
            override_settings(SETTINGS_ENCRYPTION_KEY=Fernet.generate_key().decode()),
            self.assertLogs("fmc_django.common.fields", "WARNING"),
        ):
            connection = app_mail().connection
        self.assertEqual(connection.password, "")

    def test_starttls_and_ssl_together_are_refused_by_the_database(self):
        with self.assertRaises(IntegrityError):
            self.configure(mail_use_tls=True, mail_use_ssl=True)
