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
    # Conservazione (L21): giorni per le righe I e per quelle W, E, S, F; il progetto li passa dal .env.
    "FMC_LOG_RETENTION_DAYS": 365,
    "FMC_LOG_ERROR_RETENTION_DAYS": 730,
    # Dominio di sistema: le sue righe non si cancellano mai.
    "FMC_LOG_SYSTEM_DOMAIN": "SYS",
    # Codice (es. "SYSDB10I") della riga di riepilogo di cleanup_old_logs; None: nessuna riga.
    "FMC_LOG_CLEANUP_CODE": None,
    # Dominio del log delle modifiche alle Impostazioni (fmc_django.system.settings).
    "FMC_SETTINGS_LOG_DOMAIN": "SYS",
    # Codice (es. "SYSDB11I") della riga di riepilogo di rotate_encryption_key; None: nessuna riga.
    "FMC_SETTINGS_ROTATE_CODE": None,
    # Backend della casella delle Impostazioni; i test lo cambiano per non aprire connessioni SMTP.
    "FMC_APP_EMAIL_BACKEND": "django.core.mail.backends.smtp.EmailBackend",
}


def fmc_setting(name):
    """Valore di un'impostazione FMC_*: quello del progetto se c'è, altrimenti il default."""
    if name not in DEFAULTS:
        raise KeyError(f"Unknown fmc-django setting: {name}")
    return getattr(settings, name, DEFAULTS[name])
