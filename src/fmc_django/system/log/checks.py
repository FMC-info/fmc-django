"""Controllo all'avvio del log: ATOMIC_REQUESTS (fmc_log.W001).

Con ATOMIC_REQUESTS ogni richiesta sta in una transazione. Il gestore delle eccezioni comune la segna da annullare
(`set_rollback()`, come fa DRF per i suoi errori) e un'eccezione non gestita la annulla comunque: con lei si perde
la riga di log della richiesta rifiutata o dell'errore, che resta solo nella console. Le scritture si annullano con
`transaction.atomic()` nella vista (D39). Avviso e non errore: il sito parte lo stesso.
"""

from django.core.checks import Warning, register
from django.db import connections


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
