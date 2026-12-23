"""The decision of the forced password change: which routes stay open and who is blocked.

One list and one question for both places that block: the middleware, which stops the user of the session on
every request, and the bases of the DRF views (`fmc_django.common.views.ForcedChangeMixin`), which stop the user
that their authenticators find (Basic, token) and the session when the middleware is missing. The answer of the
question is kept on the request, so the second place does not ask the database again.

Ammesse con ogni metodo: cambio della password, uscita, cookie CSRF e configurazione pubblica del campo di
accesso (`ALLOWED_URL_NAMES`), più i nomi di `FMC_AUTH_PASSWORD_CHANGE_ALLOWED` del progetto. Ammessa solo in
lettura (GET, HEAD, OPTIONS) la lettura del profilo, `auth-me` (`READ_ONLY_URL_NAMES`): il frontend ne ha
bisogno per sapere che il cambio è obbligato, mentre la modifica del profilo resta bloccata.

Chiuso in caso di errore: se la domanda «questo utente deve cambiare la password?» fallisce (database giù,
un bug), la richiesta si ferma. Aprire in quel caso lascerebbe passare proprio chi deve essere fermato.
"""

import logging

from django.http import JsonResponse
from django.urls import Resolver404, resolve
from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import PermissionDenied

from fmc_django.common.exceptions import _traceback_without_text
from fmc_django.common.settings import fmc_setting

from .passwords import requires_password_change

logger = logging.getLogger(__name__)

# Un nome sbagliato qui bloccherebbe ogni utente con la password provvisoria, e un nome in più apre una
# breccia nel blocco: un test elenca ogni rotta e fallisce se l'elenco cambia senza aggiornarlo.
ALLOWED_URL_NAMES = ("auth-set-password", "auth-logout", "auth-csrf", "auth-config")
# Rotte del progetto (il profilo) ammesse solo con metodi che non scrivono.
READ_ONLY_URL_NAMES = ("auth-me",)
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
CODE = "password_change_required"
# Attributo privato della HttpRequest: (pk dell'utente, risposta di requires_password_change).
REMEMBERED = "_fmc_password_change_asked"
PASSWORD_CHANGE_REQUIRED = _("Change the temporary password before going on.")


class PasswordChangeRequiredError(PermissionDenied):
    """403 with `code: "password_change_required"`, the same body as the one of the middleware."""

    # The code that ends up in the reasons of the log row.
    default_code = CODE

    def __init__(self):
        super().__init__({"detail": str(PASSWORD_CHANGE_REQUIRED), "code": CODE})


def allowed(request):
    """True when the route of the request is in the list (by name, with or without namespace)."""
    try:
        match = resolve(request.path_info)
    except Resolver404:
        return False
    extra = fmc_setting("FMC_AUTH_PASSWORD_CHANGE_ALLOWED")
    # Un nome solo scritto come testo ("auth-me") non diventa un insieme di lettere.
    names = {*ALLOWED_URL_NAMES, *((extra,) if isinstance(extra, str) else extra)}
    if request.method in SAFE_METHODS:
        names.update(READ_ONLY_URL_NAMES)
    # Il nome senza namespace vale per ogni app che lo usa: i nomi dell'elenco devono essere unici nel progetto.
    return match.url_name in names or match.view_name in names


def blocked_response():
    return JsonResponse({"detail": str(PASSWORD_CHANGE_REQUIRED), "code": CODE}, status=403)


def _must_change(request, user):
    """The answer of `requires_password_change(user)`, asked once per request and user."""
    # La Request di DRF avvolge quella di Django: la memoria sta su quest'ultima, la stessa che vede il middleware.
    http_request = getattr(request, "_request", request)
    remembered = getattr(http_request, REMEMBERED, None)
    # Legata all'utente: se la vista ne autentica un altro, la risposta della sessione non vale per lui.
    if remembered is not None and remembered[0] == user.pk:
        return remembered[1]
    answer = bool(requires_password_change(user))
    # Un errore sale prima di qui: non si ricorda mai.
    setattr(http_request, REMEMBERED, (user.pk, answer))
    return answer


def is_blocked(request, user):
    """True when `user` must change the temporary password and the route is not in the list.

    False for an anonymous user or None (the question is never asked). The answer of the database is kept on the
    request for that user: the middleware and the view of DRF ask once. Any error while checking counts as
    blocked and is written in the console, without personal data.
    """
    try:
        if user is None or not user.is_authenticated:
            return False
        # Prima il controllo sulla rotta, poi la query: le rotte ammesse non leggono la tabella.
        return not allowed(request) and _must_change(request, user)
    except Exception as error:
        # Solo frame e tipo: il testo di un errore può contenere dati dell'utente o del database.
        logger.error("Forced password change check failed, the request is stopped:\n%s", _traceback_without_text(error))
        return True
