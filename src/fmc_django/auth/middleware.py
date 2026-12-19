"""Cambio obbligato della password provvisoria: finché non c'è, solo le rotte dell'elenco rispondono.

Va in MIDDLEWARE dopo `AuthenticationMiddleware` (controllo `fmc_auth.W003`). Per un utente collegato
che deve cambiare la password ogni altra richiesta riceve 403 JSON con `code: "password_change_required"`:
il frontend lo riconosce e apre la pagina del cambio. Ammesse con ogni metodo: cambio della password,
uscita, cookie CSRF e configurazione pubblica del campo di accesso (`ALLOWED_URL_NAMES`), più i nomi di
`FMC_AUTH_PASSWORD_CHANGE_ALLOWED` del progetto. Ammessa solo in lettura (GET, HEAD, OPTIONS) la lettura
del profilo, `auth-me` (`READ_ONLY_URL_NAMES`): il frontend ne ha bisogno per sapere che il cambio è
obbligato, mentre la modifica del profilo resta bloccata.

Il blocco vale anche dentro DRF con qualunque autenticazione (Basic, token, una propria), con lo stesso
elenco: `process_view` autentica la richiesta con gli autenticatori della vista che sta per rispondere,
prima del suo dispatch, e guarda quell'utente e non solo quello della sessione. Un errore di
autenticazione si lascia alla vista, che lo ripete e risponde come sempre (401 o 403 di DRF, senza il
codice del cambio). Gli autenticatori girano quindi due volte: una qui, una nella vista (con Basic anche
la verifica della password). Il controllo `fmc_auth.W005` avvisa se il progetto usa un'altra
autenticazione senza il middleware.
"""

from django.http import JsonResponse
from django.urls import Resolver404, resolve
from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import APIException
from rest_framework.request import Request
from rest_framework.views import APIView

from fmc_django.common.settings import fmc_setting

from .passwords import requires_password_change

# Un nome sbagliato qui bloccherebbe ogni utente con la password provvisoria, e un nome in più apre una
# breccia nel blocco: un test elenca ogni rotta e fallisce se l'elenco cambia senza aggiornarlo.
ALLOWED_URL_NAMES = ("auth-set-password", "auth-logout", "auth-csrf", "auth-config")
# Rotte del progetto (il profilo) ammesse solo con metodi che non scrivono.
READ_ONLY_URL_NAMES = ("auth-me",)
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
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
    if request.method in SAFE_METHODS:
        names.update(READ_ONLY_URL_NAMES)
    # Il nome senza namespace vale per ogni app che lo usa: i nomi dell'elenco devono essere unici nel progetto.
    return match.url_name in names or match.view_name in names


def blocked_response():
    return JsonResponse({"detail": str(PASSWORD_CHANGE_REQUIRED), "code": CODE}, status=403)


def drf_user(request, view_func, view_args, view_kwargs):
    """The user that the DRF view would authenticate for the request, or None (anonymous or error)."""
    view_class = getattr(view_func, "cls", None)
    if not (isinstance(view_class, type) and issubclass(view_class, APIView)):
        return None
    # Come fa DRF: la vista nasce con gli argomenti di as_view() e di @action, così gli autenticatori
    # dichiarati dalla vista o dall'azione sono quelli veri e non quelli di default.
    view = view_class(**getattr(view_func, "initkwargs", {}))
    view.request, view.args, view.kwargs = request, view_args, view_kwargs
    drf_request = Request(request, authenticators=view.get_authenticators())
    # Il ciclo di DRF scritto qui e non `Request.user`: la proprietà riscriverebbe `request.user` di Django
    # (anche con `AnonymousUser` dopo un errore) prima che la vista l'abbia deciso lei.
    for authenticator in drf_request.authenticators:
        try:
            result = authenticator.authenticate(drf_request)
        except APIException:
            # L'errore lo ripete e lo risponde la vista, così resta quello di DRF (401 o 403 senza il codice).
            return None
        if result is not None:
            return result[0]
    return None


class PasswordChangeRequiredMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        # Prima il controllo sulla rotta, poi la query: le rotte ammesse non leggono la tabella.
        if user is not None and user.is_authenticated and not allowed(request) and requires_password_change(user):
            return blocked_response()
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        # Una vista di DRF può autenticare con altro dalla sessione (Basic, token): l'utente di Django non
        # basta e va guardato chi la vista userà davvero. Anche con la sessione collegata: un'autenticazione
        # messa prima della sessione vince su di lei.
        if allowed(request):
            return None
        user = drf_user(request, view_func, view_args, view_kwargs)
        if user is None or not user.is_authenticated:
            return None
        session_user = getattr(request, "user", None)
        # Lo stesso utente della sessione l'ha già controllato `__call__`: niente seconda query.
        if session_user is not None and session_user.is_authenticated and session_user.pk == user.pk:
            return None
        if requires_password_change(user):
            return blocked_response()
        return None
