"""App of the audit log: label fmc_log, its own tables (Q25)."""

from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class FmcLogConfig(AppConfig):
    name = "fmc_django.system.log"
    label = "fmc_log"
    verbose_name = _("Audit log")
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from .receivers import save_row
        from .signals import audit_event

        # dispatch_uid: un secondo ready() (test, ricarica) non collega il receiver due volte.
        audit_event.connect(save_row, dispatch_uid="fmc_log.save_row")
