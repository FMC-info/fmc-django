"""`email_delivery_failed`: a queued email will never leave; the project writes its log row from it.

Sender: `OutgoingEmail`. Arguments: `kind`, `params` (the recipe, dropped from the row right after) and
`error` (the type name of the last failure, never its message, L10; "Expired" for a row that expired before
anybody tried it). Sent with `send()` inside the transaction that marks or deletes the row (L01): a receiver
that fails leaves the row as it was.
"""

from django.dispatch import Signal

email_delivery_failed = Signal()
