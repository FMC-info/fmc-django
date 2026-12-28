"""The kinds of email a project sends through the queue (D14)."""

from django.core.exceptions import ImproperlyConfigured

KIND_MAX_LENGTH = 50
_handlers = {}


class SkipEmail(Exception):
    """Raised by a handler when there is nothing left to send: the row goes away without an error."""


def register_email(kind, handler):
    """`handler(params)` composes and sends the email of `kind`, and raises when the sending fails.

    To be called in `AppConfig.ready()`, so that every process (the command too) knows the kind.
    """
    if not isinstance(kind, str) or not kind.strip() or len(kind) > KIND_MAX_LENGTH:
        raise ValueError(f"An email kind is a text of 1 to {KIND_MAX_LENGTH} characters.")
    if not callable(handler):
        raise TypeError("The handler of an email kind must be callable.")
    if _handlers.get(kind, handler) != handler:
        raise ImproperlyConfigured(f"The email kind {kind!r} already has another handler.")
    _handlers[kind] = handler


def handler_for(kind):
    return _handlers.get(kind)


def registered_kinds():
    return set(_handlers)
