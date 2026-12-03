"""Lettura delle impostazioni FMC_* con il loro default.

Unico punto in cui il pacchetto legge i settings del progetto: così i default stanno in un posto solo.
"""

from django.conf import settings

DEFAULTS = {
    # Esempio: domini del log dichiarati dal progetto (K06, L02).
    "FMC_LOG_DOMAINS": {},
}


def fmc_setting(name):
    """Valore di un'impostazione FMC_*: quello del progetto se c'è, altrimenti il default."""
    if name not in DEFAULTS:
        raise KeyError(f"Unknown fmc-django setting: {name}")
    return getattr(settings, name, DEFAULTS[name])
