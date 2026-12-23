"""Who is acting and on which path, for the rows written during a request (L08, L22).

The middleware of the log app sets it for every request; commands and tasks can set it with
log_context(), and name themselves with `command` (L32, see authors.py). A ContextVar keeps requests served
at the same time apart.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class LogContext:
    user: Any = None
    path: str = ""
    request: Any = None
    command: str = ""

    @property
    def actor(self):
        # Con la richiesta l'utente si legge al momento della scrittura: login() e DRF sostituiscono
        # request.user durante la richiesta, e l'oggetto preso all'ingresso resterebbe anonimo.
        if self.request is not None:
            return getattr(self.request, "user", None)
        return self.user


EMPTY = LogContext()
_current: ContextVar[LogContext | None] = ContextVar("fmc_log_context", default=None)


def current_context() -> LogContext:
    return _current.get() or EMPTY


@contextmanager
def log_context(user=None, path: str = "", request=None, command: str = ""):
    """Rows written inside the block get this user (or the user of `request` when written) and path.

    `command` names the command or the task that runs the block: it is the author of the rows that have neither
    a user nor a request. A block with a command and without user and request keeps those around it.
    """
    outer = current_context()
    # call_command() da una vista: chi l'ha chiesto resta l'utente della richiesta.
    if command and user is None and request is None:
        user, request, path = outer.user, outer.request, path or outer.path
    token = _current.set(LogContext(user=user, path=path, request=request, command=command or outer.command))
    try:
        yield
    finally:
        _current.reset(token)
