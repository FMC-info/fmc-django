"""SMTP backend of the package (D37): a refused recipient is an error, against a local fake SMTP server."""

import socketserver
import threading
from smtplib import SMTP, SMTP_SSL, SMTPRecipientsRefused
from unittest import mock

from django.core.mail import EmailMessage, get_connection
from django.test import TestCase, override_settings

from fmc_django.system.settings.backends import SMTPBackend
from fmc_django.system.settings.mail import app_mail
from fmc_django.system.settings.models import get_settings

BACKEND = "fmc_django.system.settings.backends.SMTPBackend"
SENDER = "site@example.it"
RECIPIENT = "customer@example.it"


class Session(socketserver.StreamRequestHandler):
    """Just enough SMTP for one message; the addresses in `server.refused` get a 550."""

    def reply(self, line):
        self.wfile.write(f"{line}\r\n".encode())

    def handle(self):
        self.reply("220 fake")
        for raw in self.rfile:
            line = raw.decode().strip()
            command = line[:4].upper()
            if command == "RCPT":
                address = line.split("<")[1].split(">")[0]
                if address in self.server.refused:
                    self.reply("550 unknown")
                else:
                    self.server.accepted.append(address)
                    self.reply("250 ok")
            elif command == "DATA":
                self.reply("354 go on")
                for body in self.rfile:
                    if body == b".\r\n":
                        break
                self.server.delivered += 1
                self.reply("250 queued")
            elif command == "QUIT":
                self.reply("221 bye")
                return
            else:
                self.reply("250 ok")


class FakeServerTestCase(TestCase):
    def setUp(self):
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Session)
        self.server.daemon_threads = True
        self.server.refused, self.server.accepted, self.server.delivered = set(), [], 0
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        smtp = override_settings(
            EMAIL_BACKEND=BACKEND,
            EMAIL_HOST="127.0.0.1",
            EMAIL_PORT=self.server.server_address[1],
            EMAIL_HOST_USER="",
            EMAIL_HOST_PASSWORD="",
            EMAIL_USE_TLS=False,
            EMAIL_USE_SSL=False,
            EMAIL_TIMEOUT=5,
            DEFAULT_FROM_EMAIL=SENDER,
        )
        smtp.enable()
        self.addCleanup(smtp.disable)


class RefusedRecipientTests(FakeServerTestCase):
    def send(self, *refused, to=(RECIPIENT,), fail_silently=False):
        self.server.refused = set(refused)
        return EmailMessage("Subject", "Body", SENDER, list(to), cc=[SENDER]).send(fail_silently=fail_silently)

    def test_a_refused_recipient_is_an_error_even_with_the_copy_accepted(self):
        with self.assertRaises(SMTPRecipientsRefused) as failure:
            self.send(RECIPIENT)
        self.assertEqual(list(failure.exception.recipients), [RECIPIENT])
        self.assertEqual(self.server.accepted, [SENDER])

    def test_one_refused_recipient_among_accepted_ones_is_an_error(self):
        with self.assertRaises(SMTPRecipientsRefused) as failure:
            self.send("gone@example.it", to=(RECIPIENT, "gone@example.it"))
        self.assertEqual(list(failure.exception.recipients), ["gone@example.it"])
        self.assertEqual(self.server.accepted, [RECIPIENT, SENDER])

    def test_the_error_of_a_partial_refusal_comes_after_the_delivery_and_names_who_is_missing(self):
        with self.assertRaises(SMTPRecipientsRefused) as failure:
            self.send("gone@example.it", to=(RECIPIENT, "gone@example.it"))
        # The others already have the email: `recipients` is what a caller sends again to.
        self.assertEqual(self.server.delivered, 1)
        self.assertEqual(failure.exception.recipients, {"gone@example.it": (550, b"unknown")})

    def test_the_ssl_connection_raises_for_a_refused_recipient_too(self):
        connection_class = SMTPBackend(use_ssl=True, use_tls=False).connection_class
        self.assertTrue(issubclass(connection_class, SMTP_SSL))
        refused = {RECIPIENT: (550, b"unknown")}
        # No host: nothing connects; only what `sendmail` of smtplib returns is faked.
        with mock.patch.object(SMTP, "sendmail", return_value=refused), self.assertRaises(SMTPRecipientsRefused):
            connection_class(local_hostname="localhost").sendmail(SENDER, [RECIPIENT, SENDER], b"")

    def test_a_refused_copy_does_not_fail_a_delivered_email(self):
        # An error here would send the email again to who already has it.
        self.assertEqual(self.send(SENDER), 1)
        self.assertEqual(self.server.accepted, [RECIPIENT])

    def test_an_accepted_email_reaches_recipient_and_copy(self):
        self.assertEqual(self.send(), 1)
        self.assertEqual(self.server.accepted, [RECIPIENT, SENDER])

    def test_fail_silently_counts_the_email_as_not_sent(self):
        self.assertEqual(self.send(RECIPIENT, fail_silently=True), 0)

    def test_the_system_mailbox_uses_it_through_email_backend(self):
        self.assertIsInstance(get_connection(), SMTPBackend)


@override_settings(FMC_LOG_DOMAINS={"SYS": "system"})
class ApplicationMailboxTests(FakeServerTestCase):
    """The mailbox of the Settings uses the backend of the package without any setting of the project."""

    def test_a_refused_recipient_of_the_settings_mailbox_is_an_error(self):
        row = get_settings()
        row.mail_host, row.mail_port = "127.0.0.1", self.server.server_address[1]
        row.mail_use_tls, row.mail_from_email = False, "office@example.it"
        row.save()
        self.server.refused = {RECIPIENT}
        mailbox = app_mail()
        self.assertIsInstance(mailbox.connection, SMTPBackend)
        with self.assertRaises(SMTPRecipientsRefused):
            mailbox.prepare(EmailMessage("Subject", "Body"), to=[RECIPIENT]).send()
        self.assertEqual(self.server.accepted, ["office@example.it"])
