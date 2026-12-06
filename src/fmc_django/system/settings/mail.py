"""Posta dell'applicazione (D37): la casella delle Impostazioni, o la mail sistemistica se non è compilata.

Le email di lavoro (notifiche, report) passano da `app_mail().prepare(message)`; quelle dell'account
(reset, conferme) usano sempre la mail sistemistica del .env e non passano di qui.
- Il mittente va in copia: resta la prova dell'invio nella casella.
- Con "simula invio" le email partono davvero ma arrivano solo al mittente.
- Se la casella delle Impostazioni non funziona, chi invia riprova con `app_mail(system=True)`.
"""

from dataclasses import dataclass, field

from django.conf import settings
from django.core.mail import get_connection

from fmc_django.common.settings import fmc_setting

from .models import get_settings


@dataclass
class AppMail:
    sender: str
    connection: object
    simulate: bool = False
    default_recipients: list = field(default_factory=list)
    # Vero quando si usa la casella delle Impostazioni: chi invia può ripiegare su app_mail(system=True).
    from_settings: bool = False

    def prepare(self, message, to=None):
        """Set sender, recipients, copy and connection of an EmailMessage; return it."""
        recipients = list(to) if to else list(self.default_recipients)
        message.from_email = self.sender
        message.connection = self.connection
        if self.simulate:
            message.to, message.cc, message.bcc = [self.sender], [], []
        else:
            message.to = recipients
            message.cc = [*message.cc, self.sender] if self.sender not in recipients else list(message.cc)
        return message


def app_mail(system=False):
    """AppMail of the current settings: their mailbox when filled in, otherwise the system one.

    `system=True` forces the system mailbox, keeping recipients and simulated sending: it is the
    fallback when the Settings mailbox fails (wrong password, lost key, unreachable host)."""
    row = get_settings()
    system_sender = settings.DEFAULT_FROM_EMAIL
    if row.mail_configured and not system:
        # Stringhe vuote, mai None: con None il backend SMTP userebbe utente e password della mail
        # sistemistica e li manderebbe al server delle Impostazioni.
        connection = get_connection(
            fmc_setting("FMC_APP_EMAIL_BACKEND"),
            host=row.mail_host,
            port=row.mail_port,
            username=row.mail_username or "",
            password=str(row.mail_password or ""),
            use_tls=row.mail_use_tls,
            use_ssl=row.mail_use_ssl,
            timeout=getattr(settings, "EMAIL_TIMEOUT", None),
        )
        sender = row.mail_from_email
    else:
        connection = get_connection()
        sender = system_sender
    return AppMail(
        sender=sender,
        connection=connection,
        simulate=row.simulate_send,
        default_recipients=row.recipients or [system_sender],
        from_settings=row.mail_configured and not system,
    )
