"""Viste di accesso e password a sessione Django + CSRF (D21, AU01), con gli URL di `urls.py`.

Il profilo dell'utente (`users/me/`) resta nel progetto: espone i suoi campi (società...).
Email e log li collega il progetto ai segnali di `signals.py`.
"""

from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.tokens import default_token_generator
from django.db import transaction
from django.utils import timezone
from django.utils.cache import add_never_cache_headers
from django.utils.decorators import method_decorator
from django.utils.translation import get_language
from django.utils.translation import gettext_lazy as _
from django.views.decorators.csrf import ensure_csrf_cookie
from rest_framework import status
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from fmc_django.common.permissions import IsClient, PublicReadOnly
from fmc_django.common.views import APIView
from fmc_django.system.log.context import log_context

from . import mfa, passwords, signals
from .login_field import email_login, login_field, signal_arguments
from .password_rules import password_rules
from .serializers import (
    ResetPasswordConfirmSerializer,
    SetPasswordSerializer,
    field_refusal,
    login_serializer_class,
    reset_password_serializer_class,
)
from .throttling import (
    FailedLoginsOnlyMixin,
    LoginIpThrottle,
    LoginUserThrottle,
    PasswordChangeThrottle,
    PasswordResetEmailThrottle,
    PasswordResetIpThrottle,
    SequentialThrottlesMixin,
    WrongPasswordsOnlyMixin,
    count_wrong_password,
)

INVALID_EMAIL_LOGIN = _("Invalid email or password.")
INVALID_USERNAME_LOGIN = _("Invalid username or password.")


def invalid_login_message():
    """The one generic answer of a failed login, naming the login field of the base of the user."""
    return INVALID_EMAIL_LOGIN if email_login() else INVALID_USERNAME_LOGIN


def refuse_the_temporary_password(user, new_password):
    """400 on `new_password` when the user must leave the temporary password and sends it back.

    Only with the change required: otherwise the same password is accepted, as it always was.
    """
    if passwords.requires_password_change(user) and user.check_password(new_password):
        message = _("Choose a password different from the temporary one.")
        raise field_refusal(SetPasswordSerializer(), "new_password", message)


def email_context(request):
    """Language and protocol of the request: the email is rendered later, without the request."""
    return {"lang": get_language(), "protocol": "https" if request.is_secure() else "http"}


def without_cache(response):
    """The answer carries a secret shown once: no browser or proxy keeps it."""
    add_never_cache_headers(response)
    return response


class CsrfEnforcedSessionAuthentication(SessionAuthentication):
    """
    SessionAuthentication that enforces CSRF on anonymous requests too.
    DRF only checks it for already authenticated users: the (anonymous) login would stay
    unprotected (login CSRF). The error stays JSON (403 `detail`) like in the rest of the API.
    """

    def authenticate(self, request):
        self.enforce_csrf(request)
        return super().authenticate(request)


@method_decorator(ensure_csrf_cookie, name="dispatch")
class CsrfCookieView(APIView):
    """GET: set the XSRF-TOKEN cookie read by the frontend (to call before the login)."""

    authentication_classes = []
    permission_classes = [PublicReadOnly]

    def get(self, request):
        return Response(status=status.HTTP_204_NO_CONTENT)


class LoginConfigView(APIView):
    """GET: `{"login_field": "email" | "username", "password_rules": [{"rule", "value"?, "text"}, ...]}`.

    Public and read-only. The frontend reads it to show «Email» or «Username» on the login page, the
    requirements of a new password (D23) and, for a user who must change a temporary password, to open
    the page of the change instead of going back to the login (the middleware lets this route through).
    """

    authentication_classes = []
    permission_classes = [PublicReadOnly]

    def get(self, request):
        return Response({"login_field": login_field(), "password_rules": password_rules()})


class LoginView(FailedLoginsOnlyMixin, SequentialThrottlesMixin, APIView):
    """
    POST login field (email or username, from the base of the user) + password: create the Django
    session (HttpOnly cookie), answering 204.
    With a second factor to ask or to set up it answers 200 with `mfa_required`, `setup_required`,
    `methods` and `ticket`, and the session opens in `mfa_views`.
    """

    authentication_classes = [CsrfEnforcedSessionAuthentication]
    permission_classes = [AllowAny]
    # Due limiti (D22): per IP e per nome inviato (email o nome utente), contro brute-force e botnet.
    # Contano solo gli accessi falliti (FailedLoginsOnlyMixin): chi entra restituisce il posto.
    throttle_classes = [LoginIpThrottle, LoginUserThrottle]

    def post(self, request):
        serializer = login_serializer_class()(data=request.data)
        serializer.is_valid(raise_exception=True)
        login_value = serializer.validated_data[login_field()]
        # authenticate() restituisce None per utente inesistente, password errata o
        # utente disattivato: un unico messaggio generico che non distingue i casi.
        # `username` è il nome generico: il backend lo cerca nel USERNAME_FIELD del modello.
        user = authenticate(request, username=login_value, password=serializer.validated_data["password"])
        # Una password provvisoria scaduta vale come una password sbagliata: stesso messaggio, stesso segnale.
        # Lo fa già `fmc_django.auth.backends.ModelBackend`; qui resta per il progetto che non l'ha messo
        # in AUTHENTICATION_BACKENDS (W004), così almeno questa pagina di accesso è sempre protetta.
        if user is not None and passwords.temporary_password_expired(user):
            user = None
        if user is None:
            signals.login_failed.send(type(self), request=request, **signal_arguments(login_value))
            return Response({"detail": invalid_login_message()}, status=status.HTTP_400_BAD_REQUEST)
        # Doppia chiave (AU02, AU03): password giusta ma niente sessione, solo un ticket per il passo dopo.
        step = mfa.login_step(user)
        if step is not None:
            methods = mfa.registered_methods(user) if step == mfa.VERIFY else mfa.allowed_methods(user)
            return without_cache(
                Response(
                    {
                        "mfa_required": True,
                        "setup_required": step == mfa.SETUP,
                        "methods": methods,
                        "ticket": mfa.issue_ticket(user, step),
                    }
                )
            )
        # login() ruota la chiave di sessione e il token CSRF (anti session fixation).
        login(request, user)
        signals.login_succeeded.send(type(self), request=request, user=user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class LogoutView(APIView):
    """POST: delete the current session (CSRF checked by SessionAuthentication)."""

    permission_classes = [IsClient]

    def post(self, request):
        # Eccezione a L01, voluta: chiudere la sessione conta più della riga di log. Prima il logout,
        # sempre; poi il log con send_robust, che scrive in console l'errore di un receiver
        # (logger django.dispatch) senza riaprire niente. Dopo il logout request.user è anonimo:
        # le righe scritte dai receiver prendono come autore chi è uscito (L08).
        user = request.user
        logout(request)
        with log_context(user=user, path=request.path):
            signals.logged_out.send_robust(type(self), request=request, user=user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class SetPasswordView(WrongPasswordsOnlyMixin, APIView):
    """
    POST current_password + new_password. After the change: confirmation email and logout.
    The current session is deleted; the other sessions of the user expire because the
    password hash has changed (Django checks it on every request).
    """

    permission_classes = [IsClient]
    # Chi ha rubato una sessione non prova la password attuale all'infinito (D22): contano solo quelle sbagliate.
    throttle_classes = [PasswordChangeThrottle]

    def post(self, request):
        serializer = SetPasswordSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        # Riga dell'utente bloccata e password attuale ricontrollata (D39): di due cambi contemporanei
        # con la stessa password attuale passa solo il primo.
        with transaction.atomic():
            user = get_user_model().objects.select_for_update().get(pk=request.user.pk)
            # Una provvisoria scaduta non vale come password attuale, qualunque autenticazione abbia aperto
            # la richiesta (il controllo sulla riga bloccata copre anche la scadenza avvenuta nel frattempo).
            if passwords.temporary_password_expired(user) or not user.check_password(
                serializer.validated_data["current_password"]
            ):
                count_wrong_password(request)
                # Sollevata e non restituita: il gestore delle eccezioni la scrive nel log (D20).
                raise field_refusal(serializer, "current_password", _("Invalid password."))
            refuse_the_temporary_password(user, serializer.validated_data["new_password"])
            user.set_password(serializer.validated_data["new_password"])
            user.save()
            passwords.clear_password_change(user)
            # Il log nella stessa transazione (L01): se non si scrive, la password non cambia.
            signals.password_changed_log.send(type(self), user=user)
        # L'email dopo il commit, da send_robust: un suo errore non annulla il cambio.
        # Prima il logout: nessun problema di posta deve lasciare aperta la sessione.
        logout(request)
        signals.password_changed.send_robust(type(self), user=user, **email_context(request))
        return Response(status=status.HTTP_204_NO_CONTENT)


class ResetPasswordView(SequentialThrottlesMixin, APIView):
    """
    POST login field (email or username): send the reset link. Always answers 204, even if the
    user does not exist or has no email (no user enumeration). Only active users with a usable
    password and an email (`login_field.reset_recipient`).
    """

    authentication_classes = [CsrfEnforcedSessionAuthentication]
    permission_classes = [AllowAny]
    # Due limiti (D22): per IP e per nome inviato, che conta anche i nomi inesistenti.
    throttle_classes = [PasswordResetIpThrottle, PasswordResetEmailThrottle]

    def post(self, request):
        serializer = reset_password_serializer_class()(data=request.data)
        serializer.is_valid(raise_exception=True)
        # Stesso lavoro per ogni nome: con l'email la ricerca la fa il progetto dopo la risposta; con il nome
        # utente una ricerca sola, sempre, che dà al segnale l'email a cui mandare il link (o None).
        arguments = signal_arguments(serializer.validated_data[login_field()], reset=True)
        signals.password_reset_requested.send(type(self), **arguments, **email_context(request))
        return Response(status=status.HTTP_204_NO_CONTENT)


class ResetPasswordConfirmView(APIView):
    """POST uid + token + new_password: set the new password from the link received by email."""

    authentication_classes = [CsrfEnforcedSessionAuthentication]
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "password_reset_confirm"

    def post(self, request):
        serializer = ResetPasswordConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        # Riga bloccata e token ricontrollato (D39): due richieste contemporanee con lo stesso link
        # non cambiano la password due volte.
        with transaction.atomic():
            user = get_user_model().objects.select_for_update().filter(pk=serializer.validated_data["user"].pk).first()
            # Utente eliminato nel frattempo o link già usato: lo stesso errore del link non valido.
            if user is None or not default_token_generator.check_token(user, serializer.validated_data["token"]):
                raise field_refusal(serializer, "token", _("Invalid or expired link."))
            refuse_the_temporary_password(user, serializer.validated_data["new_password"])
            user.set_password(serializer.validated_data["new_password"])
            # Anche last_login entra nel token: il link diventa inutilizzabile una seconda volta.
            user.last_login = timezone.now()
            user.save()
            passwords.clear_password_change(user)
            # Come nel cambio: log nella transazione (L01), email dopo il commit.
            signals.password_changed_log.send(type(self), user=user)
        signals.password_changed.send_robust(type(self), user=user, **email_context(request))
        return Response(status=status.HTTP_204_NO_CONTENT)
