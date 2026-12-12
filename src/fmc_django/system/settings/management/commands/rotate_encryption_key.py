"""Re-encrypt every secret with the first key of SETTINGS_ENCRYPTION_KEY (D38).

Usage: put the new key first (SETTINGS_ENCRYPTION_KEY=new,old), restart, run
`python manage.py rotate_encryption_key`, then keep only the new key. A value that no key
opens is left as it is and counted: it has to be entered again from the management area.
Tokens are read and written with plain SQL: through the model the field would decrypt and
encrypt them again, and an unreadable value would be skipped without being counted.
With FMC_SETTINGS_ROTATE_CODE set, one summary row with the counts only (never values).
"""

from cryptography.fernet import InvalidToken
from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils.translation import gettext_lazy as _

from fmc_django.common.fields import EncryptedTextField, encryption_available, rotate
from fmc_django.common.settings import fmc_setting
from fmc_django.system.log.codes import LogCode
from fmc_django.system.log.writing import log_event

# Frase della riga di riepilogo: i conteggi sono i params.
MESSAGE = _("Encryption key rotated: %(rotated)s secrets re-encrypted, %(unreadable)s unreadable")


class Command(BaseCommand):
    help = "Re-encrypt the secrets stored in the database with the first configured key."

    def handle(self, *args, **options):
        if not encryption_available():
            raise CommandError("SETTINGS_ENCRYPTION_KEY is missing.")
        counts = {"rotated": 0, "unreadable": 0}
        for model in apps.get_models():
            columns = [f.column for f in model._meta.concrete_fields if isinstance(f, EncryptedTextField)]
            if not columns:
                continue
            with transaction.atomic():
                for pk, *tokens in _rows(model, columns):
                    updates = {}
                    for column, token in zip(columns, tokens, strict=True):
                        if not token:
                            continue
                        try:
                            updates[column] = rotate(token)
                        except InvalidToken:
                            counts["unreadable"] += 1
                    if updates:
                        _update(model, pk, updates)
                        counts["rotated"] += len(updates)
        self.stdout.write(f"Rotated: {counts['rotated']}. Unreadable (to be entered again): {counts['unreadable']}.")
        code = fmc_setting("FMC_SETTINGS_ROTATE_CODE")
        if code:
            info = ", ".join(f"{name}={value}" for name, value in counts.items())
            log_event(LogCode.parse(code, MESSAGE), "bulk", info=info, data=counts, params=counts)


def _q(name):
    return connection.ops.quote_name(name)


def _rows(model, columns):
    # Table and column names come from the model, never from submitted data.
    selected = ", ".join(_q(c) for c in [model._meta.pk.column, *columns])
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {selected} FROM {_q(model._meta.db_table)}")
        return cursor.fetchall()


def _update(model, pk, updates):
    sets = ", ".join(f"{_q(column)} = %s" for column in updates)
    with connection.cursor() as cursor:
        cursor.execute(
            f"UPDATE {_q(model._meta.db_table)} SET {sets} WHERE {_q(model._meta.pk.column)} = %s",
            [*updates.values(), pk],
        )
