"""Cambio obbligato della password provvisoria: finché non c'è, per l'utente della sessione rispondono solo le rotte dell'elenco.

Va in MIDDLEWARE dopo `AuthenticationMiddleware` (controllo `fmc_auth.W003`). Per un utente collegato
che deve cambiare la password ogni altra richiesta riceve 403 JSON con `code: "password_change_required"`:
il frontend lo riconosce e apre la pagina del cambio. L'elenco delle rotte ammesse e la decisione stanno in
`forced_change`; i nomi si importano anche da qui.

Ferma ogni richiesta della sessione, qualunque sia la risorsa e senza guardare cosa fa la vista: pagine non DRF,
percorsi che non esistono, viste DRF con o senza il mixin. Le basi delle viste
(`fmc_django.common.views.ForcedChangeMixin`) restano per le altre autenticazioni (Basic, token) e per la
sessione quando il middleware manca. Qualunque errore nel controllo ferma la richiesta.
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
        if is_blocked(request, getattr(request, "user", None)):
            return blocked_response()
        return self.get_response(request)
