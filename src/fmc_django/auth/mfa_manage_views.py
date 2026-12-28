"""Gestione della doppia chiave dell'utente (AU02, AU03): stato, codice da app, passkey, codici di riserva.

Indice:
- `MfaStatusView` (GET `mfa/`), `BackupCodesView`, `TotpDeleteView`, `PasskeyDeleteView`: solo
  l'utente collegato, sui propri metodi;
- `TotpSetupView`, `TotpConfirmView`, `PasskeyRegisterOptionsView`, `PasskeyRegisterView`: l'utente
  collegato, oppure chi ha il ticket di configurazione del login (obbligo senza metodi). Con il
  ticket la conferma del primo metodo apre la sessione, come il secondo passo.

L'utente collegato dà in `current_password` la sua password (AU13): per rifare i codici, per togliere un
metodo e al primo passo di un metodo nuovo (`totp/setup/`, `passkey/register-options/`). Il secondo passo
non la richiede: vuole il codice del segreto o la sfida che solo il primo passo ha dato. Con il ticket non
si chiede: la password è appena stata data al login.

Lo sblocco da parte dello staff è l'azione `mfa-reset` di `users.UserManageViewSetBase` (o, in un
progetto con la sua gestione utenti, `mfa.remove_all()` e il segnale `mfa_reset` nella stessa transazione). Il log lo scrive il progetto dai segnali: per
questo i segnali di una modifica partono dentro la sua transazione (L01), e se il log fallisce la
modifica non resta senza la sua riga.
"""

from django.contrib.auth import get_user_model, login
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from fmc_django.common.permissions import IsClient
from fmc_django.common.views import APIView

from . import mfa, signals
from .mfa_views import CODE_ERROR, expired, ticket_user, too_many
from .models import TotpDevice, WebAuthnCredential
from .serializers import check_current_password
from .throttling import MfaVerifyThrottle, PasswordChangeThrottle, WrongPasswordsOnlyMixin
from .views import CsrfEnforcedSessionAuthentication, without_cache

NOT_ALLOWED = _("This method is not available for your account.")
ALREADY_ACTIVE = _("The authenticator app is already active: remove it first.")
LAST_METHOD = _("Your account requires a second factor: add another method before removing this one.")
NO_METHOD = _("Set up an authenticator app or a passkey first.")
PASSKEY_ERROR = _("The passkey could not be registered.")
TOO_MANY = _("You have reached the maximum number of passkeys.")


def bad(message):
    return Response({"detail": message}, status=status.HTTP_400_BAD_REQUEST)


class OptionalTicketSerializer(serializers.Serializer):
    ticket = serializers.CharField(label=_("Sign-in ticket"), max_length=100, required=False)


class TotpConfirmSerializer(OptionalTicketSerializer):
    code = serializers.CharField(label=_("App code"), max_length=32)


class PasskeyRegisterSerializer(OptionalTicketSerializer):
    credential = serializers.JSONField(label=_("Passkey"))
    name = serializers.CharField(label=_("Passkey name"), max_length=100, required=False, allow_blank=True, default="")


class _PasswordView(WrongPasswordsOnlyMixin, APIView):
    """A view where the user of the session gives their password before touching the second factor."""

    asks_password = True

    def password_throttles(self):
        # D22: added to the limits of the view; only the wrong passwords keep their slot.
        throttles = super().password_throttles()
        return [*throttles, PasswordChangeThrottle()] if self.asks_password else throttles


class _SetupView(_PasswordView):
    """Logged user, or the setup ticket of the login when nobody is logged in."""

    authentication_classes = [CsrfEnforcedSessionAuthentication]
    permission_classes = [AllowAny]
    throttle_classes = [MfaVerifyThrottle]
    serializer_class = OptionalTicketSerializer
    asks_password = False  # D22: only the first step of a method asks it, so only there is the limit
    ticket_data = None  # dati del ticket letti da locked(), per il backend di login()

    def values(self, request):
        serializer = self.serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        return serializer.validated_data

    def who(self, request, values):
        """(user, ticket): ticket is None for a logged user; user is None when neither is valid."""
        if request.user.is_authenticated:
            return request.user, None
        ticket = values.get("ticket")
        return ticket_user(ticket, mfa.SETUP), ticket

    @staticmethod
    def first_codes(user):
        """Backup codes for the first method (inside the method's transaction, D39)."""
        return [] if mfa.backup_codes_left(user) else mfa.new_backup_codes(user)

    def added(self, request, user, method):
        """The new method and its backup codes: send inside their transaction (L01)."""
        signals.mfa_method_added.send(type(self), request=request, user=user, method=method)

    def finish(self, request, user, ticket, method, backup_codes, codes_status=status.HTTP_200_OK):
        """After a new confirmed method: the backup codes, and the session when by ticket."""
        if ticket is not None:
            login(request, user, backend=self.ticket_data["backend"])
            signals.login_succeeded.send(type(self), request=request, user=user, method=method)
        return without_cache(Response({"backup_codes": backup_codes}, status=codes_status))

    def locked(self, request, values):
        """Like who(), with the user's row locked (call inside transaction.atomic())."""
        if request.user.is_authenticated:
            # D39: the same lock of the ticket path, so a method added here is seen by a setup ticket used meanwhile.
            get_user_model().objects.select_for_update().filter(pk=request.user.pk).first()
            return request.user, None
        ticket = values.get("ticket")
        user, self.ticket_data = mfa.locked_ticket_user(ticket, mfa.SETUP)
        return user, ticket

    def close_ticket(self, request, user, ticket, ok):
        """Inside the lock: a wrong answer counts; a right one uses the ticket (False if already used)."""
        if ticket is None:
            return True
        if not ok:
            if mfa.count_failure(ticket, user):
                signals.mfa_user_locked.send(type(self), request=request, user=user)
            return True
        if not mfa.consume_ticket(ticket):
            return False
        mfa.clear_user_failures(user)
        return True


class TotpSetupView(_SetupView):
    """POST current_password or ticket: new secret, shown as a QR code (`uri`) and as text (`secret`)."""

    asks_password = True

    def post(self, request):
        user, ticket = self.who(request, self.values(request))
        if user is None:
            return expired()
        if ticket is None:
            check_current_password(request)
        if mfa.TOTP not in mfa.allowed_methods(user):
            return bad(NOT_ALLOWED)
        device = mfa.start_totp(user)
        if device is None:
            return bad(ALREADY_ACTIVE)
        return without_cache(Response({"secret": mfa.totp_secret(device), "uri": mfa.totp_uri(device)}))


class TotpConfirmView(_SetupView):
    """POST code [+ ticket]: confirm the app with its first code."""

    serializer_class = TotpConfirmSerializer

    def post(self, request):
        values = self.values(request)
        with transaction.atomic():
            user, ticket = self.locked(request, values)
            if user is None:
                return expired()
            if ticket is not None and mfa.user_blocked(user):
                return too_many()
            ok = mfa.TOTP in mfa.allowed_methods(user) and mfa.verify_totp(user, values["code"], confirmed=False)
            if not self.close_ticket(request, user, ticket, ok):
                return expired()
            # Metodo e codici insieme: se i codici falliscono, il metodo non resta senza recupero.
            codes = self.first_codes(user) if ok else []
            if ok:
                self.added(request, user, mfa.TOTP)
        if not ok:
            return bad(CODE_ERROR)
        return self.finish(request, user, ticket, mfa.TOTP, codes)


class PasskeyRegisterOptionsView(_SetupView):
    """POST current_password or ticket: options for navigator.credentials.create()."""

    asks_password = True

    def post(self, request):
        values = self.values(request)
        user, ticket = self.who(request, values)
        if user is None:
            return expired()
        # Asked here, before the device creates the key: a typo at the last step would leave it orphan.
        if ticket is None:
            check_current_password(request)
        if mfa.PASSKEY not in mfa.allowed_methods(user):
            return bad(NOT_ALLOWED)
        if WebAuthnCredential.objects.filter(user=user).count() >= mfa.MAX_PASSKEYS:
            return bad(TOO_MANY)
        return Response(mfa.passkey_register_options(user, mfa.register_ident(user, ticket)))


class PasskeyRegisterView(_SetupView):
    """POST credential + name [+ ticket]: save the new passkey (only its public key)."""

    serializer_class = PasskeyRegisterSerializer

    def post(self, request):
        values = self.values(request)
        with transaction.atomic():
            user, ticket = self.locked(request, values)
            if user is None:
                return expired()
            if ticket is not None and mfa.user_blocked(user):
                return too_many()
            row = None
            if mfa.PASSKEY in mfa.allowed_methods(user):
                row = mfa.register_passkey(user, values["credential"], values["name"], mfa.register_ident(user, ticket))
            if not self.close_ticket(request, user, ticket, row is not None):
                return expired()
            codes = self.first_codes(user) if row is not None else []
            if row is not None:
                self.added(request, user, mfa.PASSKEY)
        if row is None:
            return bad(PASSKEY_ERROR)
        return self.finish(request, user, ticket, mfa.PASSKEY, codes, codes_status=status.HTTP_201_CREATED)


class MfaStatusView(APIView):
    """GET: rules of the account, methods set up, passkeys, backup codes left and what is stored."""

    permission_classes = [IsClient]

    def get(self, request):
        user = request.user
        passkeys = WebAuthnCredential.objects.filter(user=user).order_by("created_at", "pk")
        return Response(
            {
                "required": mfa.is_required(user),
                "allowed": mfa.allowed_methods(user),
                "registered": mfa.registered_methods(user),
                "passkeys": [
                    {"id": p.pk, "name": p.name, "created_at": p.created_at, "last_used_at": p.last_used_at}
                    for p in passkeys
                ],
                "backup_codes_left": mfa.backup_codes_left(user),
                # AU02: whatever the switches and the group say, so the user can remove it.
                "stored": {
                    "totp": TotpDevice.objects.filter(user=user, confirmed=True).exists(),
                    "passkeys": len(passkeys),
                },
            }
        )


class BackupCodesView(_PasswordView):
    """POST current_password: new backup codes, shown once; the old ones stop working."""

    permission_classes = [IsClient]

    def post(self, request):
        # D39: the slow hash of the password runs before the row is locked.
        check_current_password(request)
        # Bloccata come nella rimozione: niente codici nuovi mentre si toglie l'ultimo metodo.
        with transaction.atomic():
            get_user_model().objects.select_for_update().filter(pk=request.user.pk).first()
            if not mfa.registered_methods(request.user):
                return bad(NO_METHOD)
            codes = mfa.new_backup_codes(request.user)
            signals.mfa_backup_codes_renewed.send(type(self), request=request, user=request.user)
        return without_cache(Response({"backup_codes": codes}))


class _RemoveView(_PasswordView):
    permission_classes = [IsClient]
    method = None

    def remove(self, request, queryset):
        user = request.user
        check_current_password(request)
        # Riga dell'utente bloccata (D39): due rimozioni insieme non tolgono anche l'ultimo metodo.
        with transaction.atomic():
            get_user_model().objects.select_for_update().filter(pk=user.pk).first()
            row = get_object_or_404(queryset.filter(user=user))
            if not mfa.can_remove(user, self.method):
                return bad(LAST_METHOD)
            row.delete()
            mfa.drop_backup_codes_if_unused(user)
            signals.mfa_method_removed.send(type(self), request=request, user=user, method=self.method)
        return Response(status=status.HTTP_204_NO_CONTENT)


class TotpDeleteView(_RemoveView):
    """DELETE current_password: remove the authenticator app."""

    method = mfa.TOTP

    def delete(self, request):
        return self.remove(request, TotpDevice.objects.filter(confirmed=True))


class PasskeyDeleteView(_RemoveView):
    """DELETE current_password: remove one of the user's passkeys."""

    method = mfa.PASSKEY

    def delete(self, request, pk):
        return self.remove(request, WebAuthnCredential.objects.filter(pk=pk))
