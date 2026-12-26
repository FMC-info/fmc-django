"""API delle Impostazioni, solo staff: GET e PATCH dell'oggetto unico (D38).

I segreti si scrivono e non si rileggono mai: in uscita solo `<campo>_set`. Un segreto inviato
vuoto lascia quello salvato. Senza `SETTINGS_ENCRYPTION_KEY` un segreto nuovo risponde 400.
Le durate del log vuote (`null`) valgono quelle dei settings, date in `log_retention_defaults`;
le cambia solo un superuser (L21, AU06), mai sotto `log_retention_minimums`.
"""

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import validate_email
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied

from fmc_django.common.fields import encryption_available
from fmc_django.common.permissions import IsStaff
from fmc_django.common.views import RetrieveUpdateAPIView
from fmc_django.system.log.retention import RETENTION_SETTINGS, log_retention_defaults

from .models import LOG_RETENTION_MINIMUMS, AppSettings, get_settings

SECRET_FIELDS = ("mail_password",)


class AppSettingsSerializer(serializers.ModelSerializer):
    mail_password = serializers.CharField(
        write_only=True, required=False, allow_blank=True, trim_whitespace=False, max_length=500
    )
    mail_password_set = serializers.SerializerMethodField()
    log_retention_defaults = serializers.SerializerMethodField()
    log_retention_minimums = serializers.SerializerMethodField()
    can_edit_log_retention = serializers.SerializerMethodField()

    class Meta:
        model = AppSettings
        fields = (
            "mail_host",
            "mail_port",
            "mail_username",
            "mail_password",
            "mail_password_set",
            "mail_use_tls",
            "mail_use_ssl",
            "mail_from_email",
            "notify_recipients",
            "simulate_send",
            "log_retention_days",
            "log_error_retention_days",
            "log_system_retention_days",
            "log_retention_defaults",
            "log_retention_minimums",
            "can_edit_log_retention",
            "updated_at",
        )
        read_only_fields = ("updated_at",)

    def get_mail_password_set(self, obj):
        return bool(obj.mail_password)

    def get_log_retention_defaults(self, obj):
        return log_retention_defaults()

    def get_log_retention_minimums(self, obj):
        return dict(LOG_RETENTION_MINIMUMS)

    def get_can_edit_log_retention(self, obj):
        request = self.context.get("request")
        return bool(request and request.user.is_superuser)

    def validate_mail_password(self, value):
        if value and not encryption_available():
            raise serializers.ValidationError(
                _("The encryption key of the site is not configured: secrets cannot be saved.")
            )
        return value

    def validate_notify_recipients(self, value):
        for address in AppSettings(notify_recipients=value).recipients:
            try:
                validate_email(address)
            except DjangoValidationError as exc:
                raise serializers.ValidationError(_("Enter one valid email address per line.")) from exc
        return value

    def validate(self, attrs):
        # L21, AU06: the staff must not shorten the audit; the value that changes is compared, not the one sent.
        if not self.get_can_edit_log_retention(self.instance) and any(
            name in attrs and attrs[name] != getattr(self.instance, name, None) for name in RETENTION_SETTINGS
        ):
            raise PermissionDenied(_("Only a superuser can change how long the log is kept."))
        if attrs.get("mail_use_tls", getattr(self.instance, "mail_use_tls", False)) and attrs.get(
            "mail_use_ssl", getattr(self.instance, "mail_use_ssl", False)
        ):
            raise serializers.ValidationError({"mail_use_ssl": [_("Use either STARTTLS or SSL, not both.")]})
        return attrs

    def update(self, instance, validated_data):
        # Segreto vuoto o assente: resta quello salvato.
        for name in SECRET_FIELDS:
            if not validated_data.get(name):
                validated_data.pop(name, None)
        return super().update(instance, validated_data)


class AppSettingsView(RetrieveUpdateAPIView):
    """GET and PATCH of the single settings row (staff only)."""

    # L32: the table named by the log of a refused request; the row comes from get_object().
    queryset = AppSettings.objects.all()
    serializer_class = AppSettingsSerializer
    permission_classes = [IsStaff]
    http_method_names = ["get", "patch", "head", "options"]

    def get_object(self):
        return get_settings()
