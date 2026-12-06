"""Serializer delle viste di accesso e della password."""

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils.encoding import force_str
from django.utils.http import urlsafe_base64_decode
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers


class LoginSerializer(serializers.Serializer):
    """Credentials of the session login (USERNAME_FIELD = email)."""

    email = serializers.EmailField()
    # Password mai restituita e mai ritagliata (gli spazi fanno parte della password).
    password = serializers.CharField(write_only=True, trim_whitespace=False)


def check_new_password(value, user):
    """Django password validators (AUTH_PASSWORD_VALIDATORS), errors under `new_password`."""
    try:
        validate_password(value, user)
    except DjangoValidationError as exc:
        raise serializers.ValidationError(list(exc.messages)) from exc
    return value


class SetPasswordSerializer(serializers.Serializer):
    """Password change of the logged user: current password + new one."""

    current_password = serializers.CharField(write_only=True, trim_whitespace=False)
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate_current_password(self, value):
        if not self.context["request"].user.check_password(value):
            raise serializers.ValidationError(_("Invalid password."))
        return value

    def validate_new_password(self, value):
        return check_new_password(value, self.context["request"].user)


class ResetPasswordSerializer(serializers.Serializer):
    """Request of the reset link: only the email."""

    email = serializers.EmailField(max_length=254)


class ResetPasswordConfirmSerializer(serializers.Serializer):
    """New password from the link received by email (uid + token)."""

    uid = serializers.CharField()
    token = serializers.CharField()
    new_password = serializers.CharField(write_only=True, trim_whitespace=False)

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
