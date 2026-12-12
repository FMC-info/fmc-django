"""Log of the failures of the address service (category S: the service is down, not a typo of the user).

An address that is not found is NOT a failure and writes nothing. A failure writes one row with the
kind of error and the HTTP status, nothing else: never the address, the URL or the text of the
exception (L10, L28).

Transactions: the row is written in the transaction of the caller, inside its own savepoint, so a log
that cannot be written never breaks the caller. If the caller then rolls back (a validation error with
ATOMIC_REQUESTS rolls the request back), the row goes with it. A project that wants the row in any case
calls the functions with `log=False` and, once outside the transaction, `log_failure(error)`.
"""

import logging

from django.db import transaction
from django.utils.translation import gettext_lazy as _

from fmc_django.common.settings import fmc_setting
from fmc_django.system.log import LogCode, log_event

logger = logging.getLogger(__name__)

# Frase della riga; reason e status sono i params (status 0: nessuna risposta HTTP).
MESSAGE = _("Address service failed: %(reason)s (HTTP status %(status)s, 0 means no answer)")
# Numero di default nel dominio di sistema: sottosistema EX (servizi esterni), severità S.
DEFAULT_NUMBER = 4


def failure_code():
    """The code of the row: FMC_GEOCODER_LOG_CODE, or the system domain + `EX04S`."""
    configured = fmc_setting("FMC_GEOCODER_LOG_CODE")
    if configured:
        return LogCode.parse(configured, MESSAGE)
    return LogCode(fmc_setting("FMC_LOG_SYSTEM_DOMAIN"), "EX", DEFAULT_NUMBER, "S", MESSAGE)


def log_failure(error):
    """Write the row of a GeocoderUnavailable; never raises, whatever goes wrong with the log."""
    try:
        with transaction.atomic():
            log_event(
                failure_code(),
                "error",
                info="Address service failure",
                params={"reason": str(error.reason), "status": int(error.status)},
            )
    except Exception as exc:
        # Solo il tipo dell'errore: il testo potrebbe contenere dati della riga.
        logger.warning("Address service failure not written to the log (%s)", type(exc).__name__)
