"""Enqueue, claim, send and retry the outgoing emails (D14).

A row is claimed before it is sent: its `next_attempt_at` moves CLAIM_TIME ahead, so no other process
takes it. A sent row is deleted. A failed one waits longer each time until its deadline (`expires_at`,
at most EMAIL_RETRY_HOURS after the enqueue), then it stays `failed_at` for FAILED_KEPT.
"""

import copy
import logging
import threading
import traceback
from collections import Counter
from contextlib import nullcontext
from datetime import datetime, timedelta

from django.db import connection, connections, transaction
from django.utils import timezone

from fmc_django.common.settings import fmc_setting

from .recipe import check_params
from .registry import SkipEmail, handler_for
from .signals import email_delivery_failed

logger = logging.getLogger(__name__)

# Waits after the first, second, third... failed attempt; the last one repeats.
RETRY_WAITS = tuple(timedelta(minutes=minutes) for minutes in (1, 5, 15, 60, 360))
# How long a row belongs to who is sending it: longer than any SMTP timeout.
CLAIM_TIME = timedelta(minutes=10)
# The attempt before the deadline comes this early, so a command that runs every 5 minutes still makes it.
LAST_ATTEMPT_MARGIN = timedelta(minutes=5)
FAILED_KEPT = timedelta(days=30)
# D14: OSError too, but a missing or unreadable file (attachment, logo) is a bug of the site, not the mail down.
FILE_ERRORS = (FileNotFoundError, PermissionError, IsADirectoryError, NotADirectoryError)
# The `error` of the signal for a row that expired before anybody tried it.
NEVER_TRIED = "Expired"

SENT, POSTPONED, FAILED, EXPIRED, SKIPPED, DELETED = "sent", "postponed", "failed", "expired", "skipped", "deleted"
OUTCOMES = (SENT, POSTPONED, FAILED, EXPIRED, SKIPPED, DELETED)


class UnknownEmailKind(Exception):
    """A row of a kind that no handler is registered for."""


def _model():
    # Imported late: `fmc_django.system.mail` can be imported before the apps are ready.
    from .models import OutgoingEmail

    return OutgoingEmail


def enqueue(kind, params, expires=None):
    """Write the email in the current transaction and try to send it right after the commit (D14).

    `expires`: a timedelta from now or an aware datetime, after which the email is not sent any more.
    """
    if handler_for(kind) is None:
        raise ValueError(
            f"No handler is registered for the email kind {kind!r}: call register_email() in AppConfig.ready()."
        )
    check_params(params)
    now = timezone.now()
    if isinstance(expires, timedelta):
        expires = now + expires
    elif expires is not None and not (isinstance(expires, datetime) and timezone.is_aware(expires)):
        raise ValueError("`expires` is a timedelta or an aware datetime.")
    pk = _model().objects.create(kind=kind, params=params, expires_at=expires, next_attempt_at=now, created_at=now).pk
    # robust: the row is saved, a thread that cannot start must not fail the request.
    transaction.on_commit(lambda: spawn(lambda: send_now(pk, now)), robust=True)


def spawn(task):
    """Run `task` in a thread, out of the request: the time of the answer says nothing (D14). Tests replace it."""

    def run():
        try:
            task()
        finally:
            # The thread opened its own database connection.
            connections.close_all()

    threading.Thread(target=run, daemon=True).start()


def send_now(pk, due_at):
    """First attempt, right after the commit: whatever happens here, the command sees the row again."""
    try:
        process(pk, due_at)
    except Exception as failure:
        _report(f"#{pk}", failure)


def claim(pk, due_by):
    """Take a row for this process: None when it is not due, or another process has it."""
    due = _model().objects.filter(pk=pk, failed_at__isnull=True, next_attempt_at__lte=due_by)
    lock = connection.features.has_select_for_update_skip_locked
    # No transaction without the lock: on SQLite two readers that then write fail with "database is locked".
    with transaction.atomic() if lock else nullcontext():
        row = (due.select_for_update(skip_locked=True) if lock else due).first()
        if row is None:
            return None
        # D39: a conditional update, the guarantee also where the database has no row lock.
        taken = due.filter(next_attempt_at=row.next_attempt_at).update(next_attempt_at=timezone.now() + CLAIM_TIME)
    return row if taken else None


def _mail_is_down(failure):
    # OSError covers SMTP, sockets and timeouts. Anything else is a bug to fix.
    if not isinstance(failure, OSError):
        return False
    # D14: a PermissionError with no file name is a firewall, antivirus or SELinux blocking the connection.
    if isinstance(failure, PermissionError) and failure.filename is None:
        return True
    return not isinstance(failure, FILE_ERRORS)


def process(pk, due_by):
    """Claim a row and try it once, outside any transaction: `(outcome, name of the bug or None)`.

    The outcome is None when the row is not ours to try.
    """
    row = claim(pk, due_by)
    if row is None:
        return None, None
    if row.expires_at is not None and row.expires_at <= timezone.now():
        _drop_expired(row)
        return EXPIRED, None
    try:
        handler = handler_for(row.kind)
        if handler is None:
            raise UnknownEmailKind(row.kind)
        handler(copy.deepcopy(row.params))
    except SkipEmail:
        _model().objects.filter(pk=row.pk).delete()
        return SKIPPED, None
    except Exception as failure:
        return _postpone(row, failure), None if _mail_is_down(failure) else type(failure).__name__
    _model().objects.filter(pk=row.pk).delete()
    return SENT, None


def send_due():
    """Try every due row once and drop the old failed ones: `(counts by outcome, names of the bugs)`."""
    started = timezone.now()
    rows = _model().objects.filter(failed_at__isnull=True, next_attempt_at__lte=started)
    counts, bugs = Counter(), []
    for pk in list(rows.order_by("next_attempt_at", "pk").values_list("pk", flat=True)):
        try:
            outcome, bug = process(pk, started)
        except Exception as failure:
            # A receiver of the signal or the database: the other emails go on.
            _report(f"#{pk}", failure)
            bugs.append(type(failure).__name__)
            continue
        if outcome:
            counts[outcome] += 1
        if bug:
            bugs.append(bug)
    counts[DELETED] = _model().objects.filter(failed_at__lt=started - FAILED_KEPT).delete()[0]
    return counts, bugs


def count_due():
    """What `send_due()` would find now, without touching anything."""
    now = timezone.now()
    waiting = _model().objects.filter(failed_at__isnull=True, next_attempt_at__lte=now)
    expired = waiting.filter(expires_at__lte=now).count()
    return {
        "due": waiting.count() - expired,
        EXPIRED: expired,
        DELETED: _model().objects.filter(failed_at__lt=now - FAILED_KEPT).count(),
    }


def _deadline(row):
    cap = row.created_at + timedelta(hours=fmc_setting("EMAIL_RETRY_HOURS"))
    return min(cap, row.expires_at) if row.expires_at else cap


def _next_attempt(row, now):
    """When to try again after `row.attempts` failures, or None: there is no time left."""
    deadline = _deadline(row)
    when = now + RETRY_WAITS[min(row.attempts, len(RETRY_WAITS)) - 1]
    if when >= deadline:
        when = deadline - LAST_ATTEMPT_MARGIN
    return when if when > now else None


def _postpone(row, failure):
    now = timezone.now()
    row.attempts += 1
    row.last_error = type(failure).__name__[:100]
    _report(f"{row.kind!r} #{row.pk}", failure)
    when = _next_attempt(row, now)
    if when is None:
        _give_up(row, now)
        return FAILED
    _model().objects.filter(pk=row.pk).update(attempts=row.attempts, last_error=row.last_error, next_attempt_at=when)
    return POSTPONED


def _give_up(row, now):
    """Mark the row failed for good and tell the project, together (L01)."""
    with transaction.atomic():
        # D38: a row that will not be sent keeps no recipe, only what happened.
        marked = (
            _model()
            .objects.filter(pk=row.pk, failed_at__isnull=True)
            .update(attempts=row.attempts, last_error=row.last_error, failed_at=now, params={})
        )
        if marked:
            _tell_the_project(row, row.last_error)


def _drop_expired(row):
    """An expired email is not sent; the project is told that it never left, also if nobody tried it."""
    with transaction.atomic():
        deleted = _model().objects.filter(pk=row.pk).delete()[0]
        if deleted:
            _tell_the_project(row, row.last_error if row.attempts else NEVER_TRIED)


def _tell_the_project(row, error):
    email_delivery_failed.send(_model(), kind=row.kind, params=row.params, error=error)


def _report(what, failure):
    # L10: the type and, for a bug, the line: the message may hold an address or the internal network.
    where = ""
    if not _mail_is_down(failure) and failure.__traceback__ is not None:
        frame = traceback.extract_tb(failure.__traceback__)[-1]
        where = f" at {frame.filename}:{frame.lineno}"
    logger.error("Outgoing email %s not sent: %s%s", what, type(failure).__name__, where)
