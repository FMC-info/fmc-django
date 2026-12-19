"""The decision of the forced password change: which routes stay open and who is blocked.

One list and one question for both places that block: the bases of the DRF views
(`fmc_django.common.views.ForcedChangeMixin`, inside DRF, with any authentication) and the middleware (the pages
that are not DRF).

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
from fmc_django.common.views import is_protected

from .passwords import requires_password_change

logger = logging.getLogger(__name__)

# Un nome sbagliato qui bloccherebbe ogni utente con la password provvisoria, e un nome in più apre una
# breccia nel blocco: un test elenca ogni rotta e fallisce se l'elenco cambia senza aggiornarlo.
ALLOWED_URL_NAMES = ("auth-set-password", "auth-logout", "auth-csrf", "auth-config")
# Rotte del progetto (il profilo) ammesse solo con metodi che non scrivono.
READ_ONLY_URL_NAMES = ("auth-me",)
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
CODE = "password_change_required"
PASSWORD_CHANGE_REQUIRED = _("Change the temporary password before going on.")


class PasswordChangeRequiredError(PermissionDenied):
    """403 with `code: "password_change_required"`, the same body as the one of the middleware."""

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


def decided_by_the_view(request):
    """True when the route leads to a DRF view that has the mixin and authenticates: it decides, with its user."""
    try:
        match = resolve(request.path_info)
    except Resolver404:
        return False
    view_class = getattr(match.func, "cls", None)
    if not (isinstance(view_class, type) and is_protected(view_class)):
        return False
    # Come DRF: gli argomenti di as_view() e di @action vincono sulla classe.
    initkwargs = getattr(match.func, "initkwargs", None) or {}
    return bool(initkwargs.get("authentication_classes", view_class.authentication_classes))


def is_blocked(request, user, *, leave_to_the_view=False):
    """True when `user` must change the temporary password and the route is not in the list.

    False for an anonymous user or None (the question is never asked). With `leave_to_the_view` a DRF view that
    has the mixin and authenticates is left to it: it sees the user its authenticators give, not only the session.
    Any error while checking counts as blocked and is written in the console, without personal data.
    """
    try:
        if user is None or not user.is_authenticated:
            return False
        if leave_to_the_view and decided_by_the_view(request):
            return False
        # Prima il controllo sulla rotta, poi la query: le rotte ammesse non leggono la tabella.
        return not allowed(request) and bool(requires_password_change(user))
    except Exception as error:
        # Solo frame e tipo: il testo di un errore può contenere dati dell'utente o del database.
        logger.error("Forced password change check failed, the request is stopped:\n%s", _traceback_without_text(error))
        return True
