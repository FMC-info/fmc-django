"""Throttles of login and password flows: per client IP, per submitted email, per user (D22).

Gli scope (`login_ip`, `login_user`, `password_reset_ip`, `password_reset_email`,
`password_change`, `password_reset_confirm`, `mfa_verify`) hanno il rate nei settings del progetto.
"""
# Il limite per IP ferma chi prova molte richieste da un computer solo; quello per email ferma chi
# prova un account da tanti indirizzi (botnet) o riempie di link di reset la casella di un altro.
# Il contatore per email conta il nome inviato anche se l'utente non esiste, senza query: la
# risposta non rivela quali account esistono. La chiave è un hash, così nella cache non resta
# l'indirizzo email. Quello per utente limita il cambio password di chi ha rubato una sessione.

import hashlib
import unicodedata

from rest_framework.throttling import SimpleRateThrottle


class SequentialThrottlesMixin:
    """Check the throttles one at a time: a refused one stops the counters after it."""

    # Chi è già bloccato dall'IP non consuma i tentativi dell'email dell'utente vero.
    def check_throttles(self, request):
        for throttle in self.get_throttles():
            if not throttle.allow_request(request, self):
                self.throttled(request, throttle.wait())


class _IpThrottle(SimpleRateThrottle):
    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class _EmailThrottle(SimpleRateThrottle):
    def get_cache_key(self, request, view):
        data = request.data
        if not isinstance(data, dict):
            return None  # il serializer risponderà 400
        email = data.get("email")
        if not isinstance(email, str) or not email.strip():
            return None
        normalized = unicodedata.normalize("NFKC", email).strip().lower()
        ident = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        return self.cache_format % {"scope": self.scope, "ident": ident}


class LoginIpThrottle(_IpThrottle):
    scope = "login_ip"


class LoginUserThrottle(_EmailThrottle):
    scope = "login_user"


class PasswordResetIpThrottle(_IpThrottle):
    scope = "password_reset_ip"


class PasswordResetEmailThrottle(_EmailThrottle):
    scope = "password_reset_email"


class MfaVerifyThrottle(_IpThrottle):
    """Second step of the login and setup through the ticket, per IP."""

    scope = "mfa_verify"


class PasswordChangeThrottle(SimpleRateThrottle):
    """Per authenticated user: the view requires the login, so the user is always known."""

    scope = "password_change"

    def get_cache_key(self, request, view):
        if not request.user.is_authenticated:
            return None
        return self.cache_format % {"scope": self.scope, "ident": request.user.pk}
