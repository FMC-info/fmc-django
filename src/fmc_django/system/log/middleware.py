"""Middleware of the log context: the rows written during a request get its user and path (L08, L22).

Va dopo AuthenticationMiddleware. Salva solo request.path, mai get_full_path(): la query può
contenere un token (link di reset, OAuth) e finirebbe nella sintesi.
"""

from .context import log_context


class LogContextMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # La richiesta e non request.user: l'utente si legge quando si scrive la riga (dopo un login
        # o l'autenticazione di DRF è un altro oggetto).
        with log_context(request=request, path=request.path):
            return self.get_response(request)
