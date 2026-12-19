"""Cambio obbligato della password provvisoria per le pagine che non sono DRF: finché non c'è, solo le rotte dell'elenco rispondono.

Va in MIDDLEWARE dopo `AuthenticationMiddleware` (controllo `fmc_auth.W003`). Per un utente collegato
che deve cambiare la password ogni altra richiesta riceve 403 JSON con `code: "password_change_required"`:
il frontend lo riconosce e apre la pagina del cambio. L'elenco delle rotte ammesse e la decisione stanno in
`forced_change`; i nomi si importano anche da qui.

Dentro DRF il blocco lo fa la vista (`fmc_django.common.views.ForcedChangeMixin`), con l'utente che i suoi
autenticatori hanno davvero trovato (Basic, token, uno per azione): il middleware lascia a lei le viste che
hanno il mixin e autenticano. Decide invece il middleware per le pagine che non sono DRF, i percorsi che non
esistono, le viste DRF senza il mixin e quelle senza autenticatori (come `health/`), con l'utente della sessione.
Qualunque errore nel controllo ferma la richiesta.
"""

from .forced_change import (
    ALLOWED_URL_NAMES,
    CODE,
    PASSWORD_CHANGE_REQUIRED,
    READ_ONLY_URL_NAMES,
    SAFE_METHODS,
    allowed,
    blocked_response,
    is_blocked,
    requires_password_change,
)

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
        if is_blocked(request, getattr(request, "user", None), leave_to_the_view=True):
            return blocked_response()
        return self.get_response(request)
