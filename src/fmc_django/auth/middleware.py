"""Cambio obbligato della password provvisoria: finché non c'è, solo le rotte dell'elenco rispondono.

Va in MIDDLEWARE dopo `AuthenticationMiddleware` (controllo `fmc_auth.W003`). Per un utente collegato
che deve cambiare la password ogni altra richiesta riceve 403 JSON con `code: "password_change_required"`:
il frontend lo riconosce e apre la pagina del cambio. Ammesse: cambio della password, uscita e cookie
CSRF (`ALLOWED_URL_NAMES`), più i nomi di `FMC_AUTH_PASSWORD_CHANGE_ALLOWED` del progetto (es. il profilo).
"""

from django.http import JsonResponse
from django.urls import Resolver404, resolve
from django.utils.translation import gettext_lazy as _

from fmc_django.common.settings import fmc_setting

from .passwords import requires_password_change

# Un nome sbagliato qui bloccherebbe ogni utente con la password provvisoria: lo controlla un test.
ALLOWED_URL_NAMES = ("auth-set-password", "auth-logout", "auth-csrf")
CODE = "password_change_required"
PASSWORD_CHANGE_REQUIRED = _("Change the temporary password before going on.")


def allowed(request):
    """True when the route of the request is in the list (by name, with or without namespace)."""
    try:
        match = resolve(request.path_info)
    except Resolver404:
        return False
    extra = fmc_setting("FMC_AUTH_PASSWORD_CHANGE_ALLOWED")
    # Un nome solo scritto come testo ("auth-me") non diventa un insieme di lettere.
    names = {*ALLOWED_URL_NAMES, *((extra,) if isinstance(extra, str) else extra)}
    # Il nome senza namespace vale per ogni app che lo usa: i nomi dell'elenco devono essere unici nel progetto.
    return match.url_name in names or match.view_name in names


class PasswordChangeRequiredMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        # Prima il controllo sulla rotta, poi la query: le rotte ammesse non leggono la tabella.
        if user is not None and user.is_authenticated and not allowed(request) and requires_password_change(user):
            return JsonResponse({"detail": str(PASSWORD_CHANGE_REQUIRED), "code": CODE}, status=403)
        return self.get_response(request)
