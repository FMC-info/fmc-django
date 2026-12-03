"""Signal that carries a log row from log_event() to the receiver that saves it (L01, D02).

The writing side does not know the model: it validates the row and sends it. The receiver of the
log app saves it in the same transaction. It is sent with send(), not send_robust(): if the row
cannot be saved the error goes up, as with a direct write.
"""

from django.dispatch import Signal

# Argomento: row, dizionario con i campi della riga (service, subsystem, code, type, entity,
# object_id, action, summary, detail, created_by, created_by_name).
audit_event = Signal()
