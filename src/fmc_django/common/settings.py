"""Lettura delle impostazioni FMC_* con il loro default.

Unico punto in cui il pacchetto legge i settings del progetto: così i default stanno in un posto solo.
"""

from django.conf import settings

DEFAULTS = {
    # Domini del log del progetto, {sigla di 3 lettere: descrizione} (K06, L02).
    "FMC_LOG_DOMAINS": {},
    # Sottosistemi propri del progetto, oltre a quelli comuni di codes.SUBSYSTEMS: {sigla di 2 lettere: descrizione}.
    "FMC_LOG_SUBSYSTEMS": {},
    # Verbi propri del progetto, oltre a quelli comuni di writing.ACTIONS (L18).
    "FMC_LOG_ACTIONS": (),
}


def fmc_setting(name):
    """Valore di un'impostazione FMC_*: quello del progetto se c'è, altrimenti il default."""
    if name not in DEFAULTS:
        raise KeyError(f"Unknown fmc-django setting: {name}")
    return getattr(settings, name, DEFAULTS[name])
