"""App of the queue of the system emails: label fmc_mail (D14, Q25)."""

from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class FmcMailConfig(AppConfig):
    name = "fmc_django.system.mail"
    label = "fmc_mail"
    verbose_name = _("Outgoing email")
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from . import checks  # noqa: F401 (registers the checks)
