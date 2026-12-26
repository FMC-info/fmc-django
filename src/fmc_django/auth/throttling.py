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
# D22: login, password change and second step verify count failed attempts only: the slot is taken before
# the answer, so the requests still running count, and goes back when the password or the code is right.

import hashlib

from rest_framework import status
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


class _GiveBackMixin:
    """A throttle that can return the slot the current request took."""

    taken = False

    def throttle_success(self):
        self.taken = True
        return super().throttle_success()

    def give_back(self):
        """Remove from the history the instant this request added; the instants of the others stay."""
        if not self.taken:
            return
        self.taken = False
        # D22: like the counter of DRF this is not atomic; a parallel failed attempt may drop from the count.
        history = self.cache.get(self.key, [])
        if self.now not in history:
            return
        history.remove(self.now)
        if history:
            self.cache.set(self.key, history, self.duration)
        else:
            self.cache.delete(self.key)


class LoginIpThrottle(_GiveBackMixin, _IpThrottle):
    """Failed logins per client IP: `FailedLoginsOnlyMixin` on the view gives back the successful ones."""

    scope = "login_ip"


class LoginUserThrottle(_GiveBackMixin, _LoginThrottle):
    """Failed logins per submitted login, as `LoginIpThrottle`."""

    scope = "login_user"


class FailedLoginsOnlyMixin:
    """The view counts in the two login limits every request but a successful login.

    Only a POST answered below 400 had the right password (204, or 200 with the second factor to ask) and
    gives its slot back; a refused password, an invalid body, a method not allowed, an OPTIONS and a 429
    stay counted (L12).
    """

    def get_throttles(self):
        # The same instances that `check_throttles` asked: they know the instant they added.
        if not hasattr(self, "_fmc_throttles"):
            self._fmc_throttles = super().get_throttles()
        return self._fmc_throttles

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        # D22: an anonymous OPTIONS answers 200 without any password, also with the name of another in the body.
        if request.method == "POST" and response.status_code < status.HTTP_400_BAD_REQUEST:
            for throttle in getattr(self, "_fmc_throttles", ()):
                if isinstance(throttle, LoginIpThrottle | LoginUserThrottle):
                    throttle.give_back()
        return response


class PasswordResetIpThrottle(_IpThrottle):
    scope = "password_reset_ip"


class PasswordResetEmailThrottle(_LoginThrottle):
    """Per submitted login of the reset request (the email, or the username with that base)."""

    scope = "password_reset_email"


class MfaVerifyThrottle(_GiveBackMixin, _IpThrottle):
    """Second step of the login and setup through the ticket, per IP."""

    scope = "mfa_verify"


class FailedSecondStepsOnlyMixin:
    """The view counts in `MfaVerifyThrottle` every request but a successful second step (a POST answered 204).

    The other views of the same scope (passkey options, setup through the ticket) do not use it and count
    every request.
    """

    def get_throttles(self):
        # The same instances that `check_throttles` asked: they know the instant they added.
        if not hasattr(self, "_fmc_throttles"):
            self._fmc_throttles = super().get_throttles()
        return self._fmc_throttles

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        # D22: only 204 means the second factor was right; an anonymous OPTIONS answers 200 and stays counted.
        if request.method == "POST" and response.status_code == status.HTTP_204_NO_CONTENT:
            for throttle in getattr(self, "_fmc_throttles", ()):
                if isinstance(throttle, MfaVerifyThrottle):
                    throttle.give_back()
        return response


WRONG_PASSWORD = "_fmc_wrong_password"


def count_wrong_password(request):
    """Mark the request: the password of who acts was wrong, so it keeps its slot of `PasswordChangeThrottle`."""
    setattr(request, WRONG_PASSWORD, True)


class PasswordChangeThrottle(_GiveBackMixin, SimpleRateThrottle):
    """Per authenticated user: the view requires the login, so the user is always known.

    With `WrongPasswordsOnlyMixin` on the view only a wrong password keeps the slot, as in the login.
    """

    scope = "password_change"

    def get_cache_key(self, request, view):
        if not request.user.is_authenticated:
            return None
        return self.cache_format % {"scope": self.scope, "ident": request.user.pk}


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
