"""Controllo di sistema: una SETTINGS_ENCRYPTION_KEY scritta male ferma l'avvio (migrate compreso).

Senza, l'errore arriverebbe solo alla prima lettura di un segreto, come risposta 500.
"""

from django.core.checks import Error, register
from django.core.exceptions import ImproperlyConfigured

from fmc_django.common.fields import get_fernet


@register()
def check_encryption_key(app_configs=None, **kwargs):
    try:
        get_fernet()
    except ImproperlyConfigured:
        return [
            Error(
                "SETTINGS_ENCRYPTION_KEY is not a valid list of Fernet keys.",
                hint="Generate one with Fernet.generate_key() or leave it empty.",
                id="fmc_settings.E001",
            )
        ]
    return []
