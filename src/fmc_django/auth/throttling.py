"""Throttles of login and password flows: per client IP, per submitted login, per user (D22).

Gli scope (`login_ip`, `login_user`, `password_reset_ip`, `password_reset_email`,
`password_change`, `password_reset_confirm`, `mfa_verify`) hanno il rate nei settings del progetto.
"""
# Il limite per IP ferma chi prova molte richieste da un computer solo; quello per nome inviato
# (l'email o il nome utente, secondo il campo di accesso) ferma chi prova un account da tanti
# indirizzi (botnet) o riempie di link di reset la casella di un altro. Il contatore conta il nome
# inviato anche se l'utente non esiste, senza query: la risposta non rivela quali account esistono.
# La chiave è un hash, così nella cache non resta il nome. Nomi di classe e scope sono gli stessi con
# l'email e con il nome utente (`LoginUserThrottle`, `PasswordResetEmailThrottle`).
# Quello per utente limita il cambio password di chi ha rubato una sessione.

import hashlib

from rest_framework.throttling import SimpleRateThrottle

from .login_field import login_field, normalize_login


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


class _LoginThrottle(SimpleRateThrottle):
    """Per submitted login: the value under the login field of the user (email or username)."""

    def get_cache_key(self, request, view):
        data = request.data
        if not isinstance(data, dict):
            return None  # il serializer risponderà 400
        value = data.get(login_field())
        if not isinstance(value, str) or not value.strip():
            return None
        ident = hashlib.sha256(normalize_login(value).encode("utf-8")).hexdigest()
        return self.cache_format % {"scope": self.scope, "ident": ident}


class LoginIpThrottle(_IpThrottle):
    scope = "login_ip"


class LoginUserThrottle(_LoginThrottle):
    scope = "login_user"


class PasswordResetIpThrottle(_IpThrottle):
    scope = "password_reset_ip"


class PasswordResetEmailThrottle(_LoginThrottle):
    """Per submitted login of the reset request (the email, or the username with that base)."""

    scope = "password_reset_email"


class MfaVerifyThrottle(_IpThrottle):
    """Second step of the login and setup through the ticket, per IP."""

    scope = "mfa_verify"


WRONG_PASSWORD = "_fmc_wrong_password"


def count_wrong_password(request):
    """Mark the request: the password of who acts was wrong, so it keeps its slot of `PasswordChangeThrottle`."""
    setattr(request, WRONG_PASSWORD, True)


class PasswordChangeThrottle(SimpleRateThrottle):
    """Per authenticated user: the view requires the login, so the user is always known.

    With `WrongPasswordsOnlyMixin` on the view only a wrong password keeps the slot, as the login of the projects.
    """

    scope = "password_change"
    taken = False

    def get_cache_key(self, request, view):
        if not request.user.is_authenticated:
            return None
        return self.cache_format % {"scope": self.scope, "ident": request.user.pk}

    def throttle_success(self):
        self.taken = True
        return super().throttle_success()

    def give_back(self):
        """Remove from the history the instant this request added; the instants of the others stay."""
        if not self.taken:
            return
        self.taken = False
        # D22: like the counter of DRF this is not atomic; at worst a parallel request keeps one slot less.
        history = self.cache.get(self.key, [])
        if self.now not in history:
            return
        history.remove(self.now)
        if history:
            self.cache.set(self.key, history, self.duration)
        else:
            self.cache.delete(self.key)


class WrongPasswordsOnlyMixin:
    """The view counts in `PasswordChangeThrottle` only the requests with a wrong password.

    The slot is taken before the answer, so the requests still running count; at the end it goes back unless
    `count_wrong_password()` marked the request.
    """

    def get_throttles(self):
        # The same instances that `check_throttles` asked: they know the instant they added.
        if not hasattr(self, "_fmc_throttles"):
            self._fmc_throttles = self.password_throttles()
        return self._fmc_throttles

    def password_throttles(self):
        return super().get_throttles()

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        if not getattr(request, WRONG_PASSWORD, False):
            for throttle in getattr(self, "_fmc_throttles", ()):
                if isinstance(throttle, PasswordChangeThrottle):
                    throttle.give_back()
        return response
