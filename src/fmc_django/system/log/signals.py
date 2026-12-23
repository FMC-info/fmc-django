"""Signal that carries a log row from log_event() to the receiver that saves it (L01, D02).

The writing side does not know the model: it validates the row and sends it. The receiver of the
log app saves it in the same transaction. It is sent with send(), not send_robust(): if the row
cannot be saved the error goes up, as with a direct write.
"""

from django.dispatch import Signal

# Sent by log_event(), received by receivers.save_row; `row` keys are the Log fields: domain, object_code,
# code, severity, entity, object_id, action, summary, detail, created_by, created_by_name (L19).
audit_event = Signal()
