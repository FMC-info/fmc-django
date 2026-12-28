"""Viste della doppia chiave (AU02, AU03): secondo passo del login con il ticket di `LoginView`.

Il ticket arriva dalla risposta del login quando la password è giusta e serve un secondo fattore;
vale 3 minuti (`MFA_SETUP_TICKET_SECONDS` se serve a configurare il primo metodo), una volta sola e
per pochi errori (`mfa.TICKET_*`). La sessione del secondo passo si apre solo qui, dopo il codice da
app, un codice di riserva o la passkey.
"""

from django.contrib.auth import get_user_model, login
from django.db import transaction
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from fmc_django.common.views import APIView

from . import mfa, signals
from .login_field import email_login
from .throttling import FailedSecondStepsOnlyMixin, MfaVerifyThrottle
from .views import CsrfEnforcedSessionAuthentication

BACKUP = "backup"
TICKET_ERROR = _("The sign-in has expired: enter email and password again.")
TICKET_ERROR_USERNAME = _("The sign-in has expired: enter username and password again.")
CODE_ERROR = _("Invalid code.")


def ticket_error():
    """Message of an expired or used ticket, naming the login field of the base of the user."""
    return TICKET_ERROR if email_login() else TICKET_ERROR_USERNAME


class TicketSerializer(serializers.Serializer):
    ticket = serializers.CharField(label=_("Sign-in ticket"), max_length=100)


class MfaVerifySerializer(TicketSerializer):
    method = serializers.ChoiceField(label=_("Verification method"), choices=[mfa.TOTP, BACKUP, mfa.PASSKEY])
    code = serializers.CharField(
        label=_("Verification code"), max_length=32, required=False, allow_blank=True, default=""
    )
    credential = serializers.JSONField(label=_("Passkey"), required=False)


def ticket_user(ticket, purpose):
    """Active user of a valid ticket, or None: expired, used, or no longer holding (`mfa.ticket_holds`)."""
    data = mfa.read_ticket(ticket, purpose)
    if data is None:
        return None
    user = get_user_model().objects.filter(pk=data["user_id"], is_active=True).first()
    return user if user is not None and mfa.ticket_holds(user, data) else None


def expired():
    return Response({"detail": ticket_error()}, status=status.HTTP_400_BAD_REQUEST)


def too_many():
    """The per-user limit of wrong codes is reached (429: the frontend shows `detail` for any error)."""
    return Response({"detail": mfa.TOO_MANY_ATTEMPTS}, status=status.HTTP_429_TOO_MANY_REQUESTS)


class _TicketView(APIView):
    authentication_classes = [CsrfEnforcedSessionAuthentication]
    permission_classes = [AllowAny]
    # Per IP: il ticket limita già gli errori, questo ferma chi chiede ticket e sfide in serie.
    throttle_classes = [MfaVerifyThrottle]


class MfaPasskeyLoginOptionsView(_TicketView):
    """POST ticket: options for navigator.credentials.get() with the user's passkeys."""

    def post(self, request):
        serializer = TicketSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        ticket = serializer.validated_data["ticket"]
        user = ticket_user(ticket, mfa.VERIFY)
        if user is None or mfa.PASSKEY not in mfa.registered_methods(user):
            return expired()
        return Response(mfa.passkey_login_options(user, ticket))


class MfaVerifyView(FailedSecondStepsOnlyMixin, _TicketView):
    """POST ticket + method (totp, backup, passkey) + code or credential: open the session."""

    def post(self, request):
        serializer = MfaVerifySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        ticket, method = values["ticket"], values["method"]
        # Riga dell'utente bloccata fino alla fine (D39): le richieste con lo stesso ticket passano una
        # alla volta, quindi ogni errore conta e un ticket usato non torna valido.
        with transaction.atomic():
            user, data = mfa.locked_ticket_user(ticket, mfa.VERIFY)
            if user is None:
                return expired()
            # Oltre il limite per utente anche il codice giusto si rifiuta, senza consumare il ticket
            # né contare un errore in più.
            if mfa.user_blocked(user):
                return too_many()
            ok = self.check(user, method, values, ticket)
            if ok and not mfa.consume_ticket(ticket):
                return expired()
            if ok:
                mfa.clear_user_failures(user)
            elif mfa.count_failure(ticket, user):
                signals.mfa_user_locked.send(type(self), request=request, user=user)
        if not ok:
            signals.mfa_failed.send(type(self), request=request, user=user, method=method)
            return Response({"detail": CODE_ERROR}, status=status.HTTP_400_BAD_REQUEST)
        login(request, user, backend=data["backend"])
        signals.login_succeeded.send(type(self), request=request, user=user, method=method)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @staticmethod
    def check(user, method, values, ticket):
        registered = mfa.registered_methods(user)
        if method == mfa.TOTP:
            return mfa.TOTP in registered and mfa.verify_totp(user, values["code"])
        if method == BACKUP:
            # I codici di riserva valgono finché l'utente ha un metodo acceso: sono il suo recupero.
            return bool(registered) and mfa.use_backup_code(user, values["code"])
        return mfa.PASSKEY in registered and mfa.verify_passkey(user, values.get("credential"), ticket)
