"""Who is acting and on which path, for the rows written during a request (L08, L22).

The middleware of the log app sets it for every request; commands and tasks can set it with
log_context(). A ContextVar keeps requests served at the same time apart.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class LogContext:
    user: Any = None
    path: str = ""


EMPTY = LogContext()
_current: ContextVar[LogContext | None] = ContextVar("fmc_log_context", default=None)


def current_context() -> LogContext:
    return _current.get() or EMPTY


@contextmanager
def log_context(user=None, path: str = ""):
    """Rows written inside the block get this user and path."""
    token = _current.set(LogContext(user=user, path=path))
    try:
        yield
    finally:
        _current.reset(token)
