"""SMTP backend of the package: a recipient refused by the server is an error (D37).

Django raises only when every address is refused: an email accepted for the copy to the sender and refused
for the real recipient would count as sent. It is the default of the application mailbox
(FMC_APP_EMAIL_BACKEND); for the system mailbox a project sets
EMAIL_BACKEND = "fmc_django.system.settings.backends.SMTPBackend".

With a partial refusal the exception comes after the delivery to the others, who already have the email: do
not send it to all again, `exc.recipients` ({address: (code, reply)}) says who is missing.
"""

from smtplib import SMTP, SMTP_SSL, SMTPRecipientsRefused

from django.core.mail.backends import smtp


class _RefusalsRaised:
    """`sendmail` that raises for a refused recipient even when the server took the copy to the sender."""

    def sendmail(self, from_addr, to_addrs, msg, mail_options=(), rcpt_options=()):
        # D37: smtplib raises only when every address is refused and Django drops the ones it returns.
        refused = super().sendmail(from_addr, to_addrs, msg, mail_options, rcpt_options)
        # The copy to the sender does not count: an error would send again to who already has the email.
        missed = {address: reply for address, reply in refused.items() if address != from_addr}
        if missed:
            raise SMTPRecipientsRefused(missed)
        return refused


class _Connection(_RefusalsRaised, SMTP):
    pass


class _SSLConnection(_RefusalsRaised, SMTP_SSL):
    pass


class SMTPBackend(smtp.EmailBackend):
    """Django's SMTP backend, where a recipient refused by the server raises SMTPRecipientsRefused."""

    @property
    def connection_class(self):
        return _SSLConnection if self.use_ssl else _Connection
