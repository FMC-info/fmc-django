"""Receiver of audit_event: saves the row sent by log_event() in the same transaction (L01, D02).

Collegato da FmcLogConfig.ready(). Nessun try/except: se la riga non si salva l'errore risale e
la transazione della richiesta si annulla, come con una scrittura diretta.
"""

from .models import Log


def save_row(sender, row, **kwargs):
    Log.objects.create(**row)
