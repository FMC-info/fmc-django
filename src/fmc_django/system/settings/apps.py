"""App of the settings edited by the staff: label fmc_settings (Q25)."""

from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class FmcSettingsConfig(AppConfig):
    name = "fmc_django.system.settings"
    label = "fmc_settings"
    verbose_name = _("Settings")
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from fmc_django.common.lookups import install_ilike
        from fmc_django.common.serializers import install_text_normalization
        from fmc_django.common.settings import fmc_setting
        from fmc_django.system.log import track_model

        from . import checks  # noqa: F401 (registra il controllo della chiave)
        from .models import AppSettings

        install_text_normalization()  # anche per chi usa solo le Impostazioni
        install_ilike()
        # Modifiche nel log (L17); il campo cifrato compare solo come nome, il valore è oscurato.
        track_model(fmc_setting("FMC_SETTINGS_LOG_DOMAIN"), AppSettings)
