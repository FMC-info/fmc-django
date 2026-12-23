"""Controlli all'avvio del log: ATOMIC_REQUESTS (fmc_log.W001), vocabolario (E001) e codici nei settings (E002).

Con ATOMIC_REQUESTS ogni richiesta sta in una transazione. Il gestore delle eccezioni comune la segna da annullare
(`set_rollback()`, come fa DRF per i suoi errori) e un'eccezione non gestita la annulla comunque: con lei si perde
la riga di log della richiesta rifiutata o dell'errore, che resta solo nella console. Le scritture si annullano con
`transaction.atomic()` nella vista (D39). Avviso e non errore: il sito parte lo stesso.

E001 and E002 are errors: with a wrong vocabulary or a wrong code in the settings, the rows fail when written.
"""

from django.core.checks import Error, Warning, register
from django.db import connections

from .codes import settings_codes, vocabulary_errors


@register()
def check_log_vocabulary(app_configs, **kwargs):
    hint = "Give every tracked table its own two letters in FMC_LOG_OBJECTS; common areas and DB are taken."
    return [Error(problem, hint=hint, id="fmc_log.E001") for problem in vocabulary_errors()]


@register()
def check_log_settings_codes(app_configs, **kwargs):
    hint = "Use a code of the vocabulary with an own number (04-89), for example SYSLG10I, or unset the setting."
    return [Error(problem, hint=hint, id="fmc_log.E002") for problem in settings_codes()]


@register()
def check_atomic_requests(app_configs, **kwargs):
    warnings = []
    for alias in connections:
        if connections[alias].settings_dict.get("ATOMIC_REQUESTS"):
            warnings.append(
                Warning(
                    f"ATOMIC_REQUESTS is on for the database '{alias}': the rows of the log of refused requests "
                    "and of errors are undone with the request transaction.",
                    hint="Switch ATOMIC_REQUESTS off and wrap the writes of the views in transaction.atomic() (D39).",
                    id="fmc_log.W001",
                )
            )
    return warnings
