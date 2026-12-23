"""Who started a row (L22, L32): a user, an anonymous visitor, a command or the system, never an empty author.

The first that applies: the authenticated user (of the request when the row is written, or explicit), a
request or an explicit anonymous user, `log_context(command=...)`, the command of manage.py, django-admin or
`python -m django`, the system. The kind goes in `detail["author_kind"]`; `created_by_name` is the login name
of the user, the name of the command, or the English constant of the kind, to be translated when it is read.
"""

import os
import re
import sys

import django
from django.contrib.auth import get_user_model

AUTHOR_USER = "user"
AUTHOR_ANONYMOUS = "anonymous"
AUTHOR_COMMAND = "command"
AUTHOR_SYSTEM = "system"
AUTHOR_NAME_MAX_LENGTH = 150

# Processi che servono richieste: ciò che scrivono fuori da una richiesta non l'ha chiesto nessuno.
_SERVERS = frozenset({"runserver", "testserver", "runserver_plus", "runsslserver"})
# Solo un nome semplice: argv[1] è testo libero della riga di comando.
_COMMAND = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*")


def process_command() -> str:
    """The management command that started the process, "" for any other process and for the servers."""
    program, name = sys.argv[0], sys.argv[1]
    base = os.path.normcase(os.path.basename(program))
    started_by_django = base in ("manage.py", "django-admin", "django-admin.py", "django-admin.exe") or (
        # `python -m django`: argv[0] è il __main__.py del pacchetto django.
        base == "__main__.py"
        and os.path.normcase(os.path.dirname(os.path.abspath(program)))
        == os.path.normcase(os.path.dirname(os.path.abspath(django.__file__)))
    )
    if not started_by_django or name in _SERVERS or _COMMAND.fullmatch(name) is None:
        return ""
    return name


def _user_name(user) -> str:
    try:
        name = str(user.get_username())
    except Exception:
        name = ""
    # Il campo ha 150 caratteri: uno username più lungo (un'email) non deve far fallire la riga.
    return (name or f"#{user.pk}")[:AUTHOR_NAME_MAX_LENGTH]


def author_of(context) -> tuple:
    """(created_by, created_by_name, kind) of a row written in `context`; it never raises."""
    try:
        try:
            actor = context.actor
            authenticated = bool(getattr(actor, "is_authenticated", False))
        except Exception:
            actor, authenticated = None, False
        if authenticated:
            # Un utente che non è una riga del modello (o non salvato) non può stare nella FK: resta il nome.
            stored = actor if isinstance(actor, get_user_model()) and actor.pk is not None else None
            return stored, _user_name(actor), AUTHOR_USER
        if context.request is not None or actor is not None:
            return None, AUTHOR_ANONYMOUS, AUTHOR_ANONYMOUS
        command = context.command or process_command()
        if command:
            return None, str(command)[:AUTHOR_NAME_MAX_LENGTH], AUTHOR_COMMAND
    except Exception:
        # La riga conta più del suo autore: qualunque guasto (argv mancante, utente rotto) vale "system".
        pass
    return None, AUTHOR_SYSTEM, AUTHOR_SYSTEM
