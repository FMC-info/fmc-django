"""App of the authentication: label fmc_auth, tables of the second factor (Q25)."""

from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class FmcAuthConfig(AppConfig):
    name = "fmc_django.auth"
    label = "fmc_auth"
    verbose_name = _("Authentication")
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from fmc_django.common.lookups import install_ilike
        from fmc_django.common.serializers import install_text_normalization

        from . import checks  # noqa: F401  (registra i controlli MFA_*)

        install_text_normalization()  # anche per chi usa solo l'autenticazione
        install_ilike()
