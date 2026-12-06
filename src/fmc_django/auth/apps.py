"""App of the authentication: label fmc_auth, tables of the second factor (Q25)."""

from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class FmcAuthConfig(AppConfig):
    name = "fmc_django.auth"
    label = "fmc_auth"
    verbose_name = _("Authentication")
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from . import checks  # noqa: F401  (registra i controlli MFA_*)
