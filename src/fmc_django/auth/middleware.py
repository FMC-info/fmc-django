"""Cambio obbligato della password provvisoria: finché non c'è, per l'utente della sessione rispondono solo le rotte dell'elenco.

Va in MIDDLEWARE dopo `AuthenticationMiddleware` (controllo `fmc_auth.W003`). Per un utente collegato
che deve cambiare la password ogni altra richiesta riceve 403 JSON con `code: "password_change_required"`:
il frontend lo riconosce e apre la pagina del cambio. L'elenco delle rotte ammesse e la decisione stanno in
`forced_change`; i nomi si importano anche da qui.

Ferma ogni richiesta della sessione, qualunque sia la risorsa e senza guardare cosa fa la vista: pagine non DRF,
percorsi che non esistono, viste DRF con o senza il mixin. Le basi delle viste
(`fmc_django.common.views.ForcedChangeMixin`) restano per le altre autenticazioni (Basic, token) e per la
sessione quando il middleware manca. Qualunque errore nel controllo ferma la richiesta.

Log (L12): the exception handler never sees a request stopped here, so the middleware writes its own row for the
logged-in user: system domain, object `AU`, number 93. A row that cannot be written leaves the 403 as it is and
goes to the console without the text of the error. The log context is set here too, because the log middleware
may come later.
"""

import logging

from fmc_django.common.exceptions import _traceback_without_text
from fmc_django.common.reasons import refusal_reasons
from fmc_django.common.settings import fmc_setting
from fmc_django.system.log import REJECTION_MESSAGES, log_context, log_event, reserved

from .forced_change import (
    ALLOWED_URL_NAMES,
    CODE,
    PASSWORD_CHANGE_REQUIRED,
    READ_ONLY_URL_NAMES,
    SAFE_METHODS,
    PasswordChangeRequiredError,
    allowed,
    blocked_response,
    is_blocked,
    requires_password_change,
)

logger = logging.getLogger(__name__)

__all__ = [
    "ALLOWED_URL_NAMES",
    "CODE",
    "PASSWORD_CHANGE_REQUIRED",
    "READ_ONLY_URL_NAMES",
    "SAFE_METHODS",
    "PasswordChangeRequiredMiddleware",
    "allowed",
    "blocked_response",
    "requires_password_change",
]


class PasswordChangeRequiredMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if is_blocked(request, getattr(request, "user", None)):
            _log_refusal(request)
            return blocked_response()
        return self.get_response(request)


def _log_refusal(request):
    """The row of a logged-in user stopped by the middleware, in the form of the rows of the exception handler."""
    # Il nome dell'eccezione che le basi di DRF sollevano: le due strade si leggono e si filtrano allo stesso modo.
    info = f"403 {request.method} {PasswordChangeRequiredError.__name__}"
    try:
        # Anche la lettura dell'utente sta qui dentro: può essere proprio lei il guasto che ferma la richiesta.
        if not request.user.is_authenticated:
            return
        code = reserved(fmc_setting("FMC_LOG_SYSTEM_DOMAIN"), "AU", 93, REJECTION_MESSAGES[93])
        with log_context(request=request, path=request.path):
            params = {"method": request.method, "status": 403}
            reasons = refusal_reasons(PasswordChangeRequiredError())
            log_event(code, "rejected", info=info, params=params, reasons=reasons)
    except Exception as failure:
        logger.error("Could not log the outcome of the request: %s\n%s", info, _traceback_without_text(failure))
