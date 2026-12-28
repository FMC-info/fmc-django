"""Serializer delle viste di accesso e della password.

Accesso e richiesta del reset chiedono il campo di accesso della base dell'Utente (`login_field`):
con l'email `LoginSerializer` e `ResetPasswordSerializer`, con il campo `email`; con il nome utente
`LoginNameSerializer` e `ResetPasswordNameSerializer`, con il campo che si chiama come `USERNAME_FIELD`.
`PasswordChangeRequiredField` va nel serializer del profilo del progetto.
"""

import unicodedata
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode
from django.utils.text import capfirst
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers
from rest_framework.utils.serializer_helpers import ReturnDict

from .login_field import email_login, login_field
from .throttling import count_wrong_password


def field_refusal(serializer, field, message):
    """400 on `field` raised by a view: carrying the serializer, so that the log names the field by its label."""
    return serializers.ValidationError(ReturnDict({field: [message]}, serializer=serializer))


class LoginSerializer(serializers.Serializer):
    """Credentials of the session login (USERNAME_FIELD = email)."""

    email = serializers.EmailField(label=_("Email"))
    # Password mai restituita e mai ritagliata (gli spazi fanno parte della password).
    password = serializers.CharField(label=_("Password"), write_only=True, trim_whitespace=False)


class LoginNameField(serializers.CharField):
    """The username as sent, in Unicode NFKC form like the UsernameField of the Django forms."""

    def to_internal_value(self, data):
        # Solo testo: CharField accetterebbe anche un numero JSON, che il limite per nome non conta.
        if not isinstance(data, str):
            self.fail("invalid")
        return unicodedata.normalize("NFKC", super().to_internal_value(data))


def _login_name_field():
    field = get_user_model()._meta.get_field(login_field())
    return LoginNameField(label=capfirst(field.verbose_name), max_length=field.max_length)


class _UserModelMeta:
    """`Meta` of the serializers of the login name, built when read: its model is the user model."""

    def __get__(self, serializer, owner):
        # L29: the log ignores the label of a field built in get_fields() and reads the one of the model.
        return SimpleNamespace(model=get_user_model())


class LoginNameSerializer(serializers.Serializer):
    """Credentials when the login field is not the email: the field is named as USERNAME_FIELD."""

    Meta = _UserModelMeta()
    password = serializers.CharField(label=_("Password"), write_only=True, trim_whitespace=False)

    def get_fields(self):
        return {login_field(): _login_name_field(), **super().get_fields()}


def login_serializer_class():
    """Serializer of the login for the base of the user."""
    return LoginSerializer if email_login() else LoginNameSerializer


class PasswordChangeRequiredField(serializers.Field):
    """Read-only flag for the profile serializer: True while the user must change a temporary password.

    The frontend reads the profile during the forced change and opens the page of the change instead of
    going back to the login. Declare it in the profile serializer as `password_change_required`.
    """

    def __init__(self, **kwargs):
        # L'intero utente è la sorgente: il valore si ricava dalla tabella del cambio obbligato.
        kwargs["source"] = "*"
        kwargs["read_only"] = True
        super().__init__(**kwargs)

    def to_representation(self, user):
        # Import qui: `passwords` carica i modelli, e un serializer del progetto può essere importato
        # prima che le app siano pronte.
        from .passwords import requires_password_change

        return requires_password_change(user)


def check_new_password(value, user):
    """Django password validators (AUTH_PASSWORD_VALIDATORS), errors under `new_password`."""
    try:
        validate_password(value, user)
    except DjangoValidationError as exc:
        raise serializers.ValidationError(list(exc.messages)) from exc
    return value


class CurrentPasswordSerializer(serializers.Serializer):
    """The password of who makes the request, asked before an action a stolen session must not do."""

    current_password = serializers.CharField(label=_("Current password"), write_only=True, trim_whitespace=False)

    def validate_current_password(self, value):
        request = self.context["request"]
        if not request.user.check_password(value):
            count_wrong_password(request)
            raise serializers.ValidationError(_("Invalid password."))
        return value


def check_current_password(request):
    """400 on `current_password` without the password of who acts: a stolen session is not enough."""
    # D22: no limit here: the view also needs WrongPasswordsOnlyMixin and PasswordChangeThrottle (README).
    CurrentPasswordSerializer(data=request.data, context={"request": request}).is_valid(raise_exception=True)


class SetPasswordSerializer(CurrentPasswordSerializer):
    """Password change of the logged user: current password + new one."""

    new_password = serializers.CharField(label=_("New password"), write_only=True, trim_whitespace=False)

    def validate_new_password(self, value):
        return check_new_password(value, self.context["request"].user)


class ResetPasswordSerializer(serializers.Serializer):
    """Request of the reset link: only the email."""

    email = serializers.EmailField(label=_("Email"), max_length=254)


class ResetPasswordNameSerializer(serializers.Serializer):
    """Request of the reset link when the login field is not the email: only the username."""

    Meta = _UserModelMeta()

    def get_fields(self):
        return {login_field(): _login_name_field(), **super().get_fields()}


def reset_password_serializer_class():
    """Serializer of the reset request for the base of the user."""
    return ResetPasswordSerializer if email_login() else ResetPasswordNameSerializer


class ResetPasswordConfirmSerializer(serializers.Serializer):
    """New password from the link received by email (uid + token)."""

    uid = serializers.CharField(label=_("User of the link"))
    token = serializers.CharField(label=_("Link code"))
    new_password = serializers.CharField(label=_("New password"), write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        # uid o token non validi: stesso errore sotto `token` ("link non valido o scaduto"),
        # senza rivelare se l'utente esiste.
        user_model = get_user_model()
        try:
            pk = force_str(urlsafe_base64_decode(attrs["uid"]))
            user = user_model.objects.get(pk=pk)
        except (user_model.DoesNotExist, ValueError, TypeError, OverflowError):
            user = None
        if user is None or not default_token_generator.check_token(user, attrs["token"]):
            raise serializers.ValidationError({"token": [_("Invalid or expired link.")]})
        try:
            check_new_password(attrs["new_password"], user)
        except serializers.ValidationError as exc:
            raise serializers.ValidationError({"new_password": exc.detail}) from exc
        attrs["user"] = user
        return attrs
