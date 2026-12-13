"""Codes of a sample project for the `log_codes` command tests (the module a project keeps in common/log_codes.py)."""

from django.utils.translation import gettext_lazy as _

from fmc_django.system.log import LogCode
from fmc_django.system.log.messages import REJECTION_MESSAGES

# Volutamente fuori ordine: il comando li ordina per codice e poi per nome della costante.
SENT_FAILED = LogCode("PLN", "ML", 5, "E", message=REJECTION_MESSAGES[90])  # ha una traduzione italiana
SENT = LogCode("PLN", "ML", 4, "I")
SENT_AGAIN = LogCode("PLN", "ML", 4, "I", message=_("Mail sent again"))  # stesso codice di SENT
SENT_ALIAS = SENT
PDF_READY = LogCode("PLN", "PD", 4, "I", message=_("PDF ready for %(name)s"))
WRONG = LogCode("XXX", "ZZ", 4, "X")  # codice sbagliato: il comando non lo controlla

# Non sono codici: il comando li salta.
NUMBER = 4
TEXT = "PLNML04I"
CODE_PARTS = ("PLN", "ML", 4, "I")


def helper():
    return SENT
