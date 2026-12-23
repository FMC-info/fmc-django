"""
Common exception handler of the API (D20) and log of every refused request (L12).

Set it in the project: `REST_FRAMEWORK = {"EXCEPTION_HANDLER": "fmc_django.common.exceptions.exception_handler"}`.

Index: answers of the Django and database errors; the row of the log; the user of the request; anonymous refusals
in the console; the rate limit of a view; database errors and transactions; what the log and the console contain.

- ValidationError of Django, IntegrityError, ProtectedError and RestrictedError become 400 with a readable message.
- Every outcome is logged with the reserved numbers of audit-log.md, in the domain of the app that
  served the request: 90 validation, 91 database constraint, 92 delete blocked, 93 access denied,
  94 not found, 95 other 4xx (405, 409, 429, a body that cannot be parsed...), 99 unhandled exception. The domain
  is the `log_domain` attribute of the view, otherwise the one of the longest module prefix of FMC_LOG_APP_DOMAINS
  that contains the module of the view (`apps.contacts.public` wins over `apps.contacts`, whatever the order of the
  setting), otherwise FMC_LOG_SYSTEM_DOMAIN.
- The object of the code is the one of the table of the view (the model of its `queryset`, FMC_LOG_OBJECTS). A view
  without a table, or whose table has no code, uses `RQ` (the table, if there is one, stays in `entity`); an access
  denied before any view uses `AU`.
- The user of the request is read after the error. When the error comes before the authentication (406, version)
  reading it runs the authentication: an authenticator that refuses (the CSRF check of the login, a wrong token)
  makes the request anonymous, and the answer stays the one of the original error. That request is also the
  author of the row (L32) where the log middleware is missing.
- An anonymous 4xx goes only to the console (L12), never to the database, when:
    - it is a 401, 403, 404, 406 or 429, with every method: scanners and bots would fill the log;
    - the request is a read (GET, HEAD, OPTIONS): the public lists have no rate limit;
    - it was raised while DRF checks the request, before the method of the view: inside the `initial()` of the
      view (content negotiation, version, authentication, permissions, the rate limit itself). DRF checks the
      rate limit last there, so such a request has not consumed it and nothing caps how many rows it could
      write. It is recognised from the traceback of the exception, which passes through the `initial()` of that
      view (the one of DRF or an override): no list of exception types, so a permission that refuses with a 400
      is covered too. An override of `initial()` that raises after calling DRF's counts the same way (console);
    - the request is a write and the view has no rate limit of its own (below): nothing caps how many rows
      anyone could write, e.g. with a 405 on a `PublicReadOnly` endpoint, `/api/health/` or `/api/auth/csrf/`;
    - the view declares its refusals as noise of the browsers (`anonymous_rejections_in_console = True`, the CSP
      reports), even with a limit, so they are not counted in the ceiling.
  An anonymous 4xx raised by the method of a view with its own limit keeps its row: the ceiling is then known
  (e.g. contacts 10/min, about 14,400 rows per IP per day). Every 4xx of a logged user and every 5xx keep their row.
  A request stopped by the middleware of the forced password change never reaches this handler: the middleware
  writes the row (93) of that logged user itself.
- The console line of an anonymous refusal is an INFO of the logger `fmc_django.common.exceptions`: status, method,
  type of the exception and the path without the query string (`request.path`: filters and tokens of the query can
  carry personal data). The project shows it with its LOGGING (README).
- The rate limit of the view, read from its code at the moment of the error (`DEFAULT_THROTTLE_CLASSES` too: DRF
  reloads it with `override_settings`):
    - no global limit (`DEFAULT_THROTTLE_CLASSES` empty in REST_FRAMEWORK): the throttles of `get_throttles()`.
      If it raises (e.g. ImproperlyConfigured for a missing rate) the view counts as without a limit: the handler
      never replaces the original exception;
    - a global limit (e.g. `AnonRateThrottle`): every view has it, from the settings, so it tells nothing. Only a
      limit declared by the view counts, read from the classes and never built:
        - `throttle_classes` not empty and different from the global classes, written in the class of the view,
          in a base of the project (not one of `rest_framework.*`) or passed to `as_view()` or `@action`. The
          first declaration wins, as in the real lookup: `throttle_classes = []` switches off the limit of a base.
          A copy of the global classes is not a limit of the view: `@api_view` copies them into its class when the
          function has no `@throttle_classes`;
        - `throttle_scope`, when a `ScopedRateThrottle` (or a subclass) is among the global classes;
    - with or without a global limit, a `ScopedRateThrottle` (or a subclass) counts only when the view has its scope
      (`throttle_scope`, or the `scope_attr` of the class): without it DRF lets every request through.
- Database errors and transactions: the writes of the view are undone by its `transaction.atomic()` (D39), which
  the error leaves; the row of the log is written after, outside that block, and stays. Without it the writes made
  before the error stay. For the database errors the handler also calls `set_rollback()`, as DRF does for its own
  errors: it acts only with ATOMIC_REQUESTS, where the request transaction would be undone with the row of the log
  (only the console would have it). The projects do not use ATOMIC_REQUESTS: the check `fmc_log.W001` warns.
- An IntegrityError that is not a blocked deletion is often a bug (or two requests in a race): the user gets a 400,
  the console gets a warning with the traceback, frames and type only.
- The row of the log has method, status, type of the exception and, for a validation, the codes per field; never
  the path. A log that cannot be written never changes the answer: the console gets its traceback.
- Never in the log nor in the console: the values sent (personal data) and the text of an exception (it can
  contain data, names of tables and columns, paths). Of a rejected request only field names and error codes,
  bounded: `FIELDS_MAX_DEPTH` levels, `FIELDS_MAX_ITEMS` entries per level (then `+N`), names and codes cut to
  `FIELD_NAME_MAX_LENGTH`; a name that is not an identifier or an index (the keys of a DictField are chosen by the
  client) becomes `?`. A traceback written in the console (database error, row of the log not written) has the
  frames and the type of each exception of the chain, not their text. The names of the records that block a
  deletion are in the answer for the staff only, never in the log.
- Known limit: when a 4xx is caused by a signal receiver that fails (D42), the traceback in the console
  (L12) is not written by this handler: it is written by whoever calls `send_robust()`.
"""

import logging
import re
import traceback
from contextlib import nullcontext

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError
from django.db.models import ProtectedError, RestrictedError
from django.http import Http404
from django.utils.translation import gettext, ngettext
from django.utils.translation import gettext_lazy as _
from rest_framework import exceptions, status
from rest_framework.exceptions import APIException
from rest_framework.permissions import SAFE_METHODS
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView, set_rollback
from rest_framework.views import exception_handler as drf_exception_handler

from fmc_django.common.settings import fmc_setting
from fmc_django.system.log import REJECTION_MESSAGES, log_context, log_event, object_for, reserved
from fmc_django.system.log.context import current_context

logger = logging.getLogger(__name__)

VALIDATION, CONSTRAINT, PROTECTED, DENIED, NOT_FOUND, REFUSED, UNHANDLED = 90, 91, 92, 93, 94, 95, 99
ANONYMOUS_CONSOLE_ONLY = frozenset({401, 403, 404, 406, 429})
DESCRIBE_LIMIT = 5
NAME_MAX_LENGTH = 80
FIELDS_MAX_DEPTH, FIELDS_MAX_ITEMS, FIELD_NAME_MAX_LENGTH = 4, 20, 50
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


class ConfirmationRequired(APIException):
    """409: operation on hold, it needs an explicit confirmation (e.g. overlap
    of activities between different clients). The detail also carries the list of conflicts."""

    status_code = status.HTTP_409_CONFLICT
    default_detail = _("Confirmation required.")
    default_code = "confirm_required"


def _cut(text, length) -> str:
    return text if len(text) <= length else text[: length - 1] + "…"


def _record_name(obj) -> str:
    """The name of a record on one line, cut to NAME_MAX_LENGTH; `#pk` when its `__str__` fails, so that the
    answer does not fail with it."""
    try:
        name = " ".join(str(obj).split())
    except Exception:
        name = f"#{obj.pk}"
    return _cut(name, NAME_MAX_LENGTH)


def describe_records(records, limit=DESCRIBE_LIMIT) -> str:
    """
    The records by entity and name, `customer «Rossi», vehicle «Digger», +3`: at most `limit` of them,
    then `+N` for the rest (only the number, so that no word stays in a single language). Without names
    ("1 linked record") nobody knows where to act. The order is fixed (table, then id), so the same records give
    the same text. The handler puts it in the answer only for the staff (`is_staff` or superuser), whatever model
    the records belong to; never in the log.
    """
    ordered = sorted(records, key=lambda obj: (obj._meta.label, obj.pk))
    labels = [f"{obj._meta.verbose_name} «{_record_name(obj)}»" for obj in ordered[:limit]]
    if len(ordered) > len(labels):
        labels.append(f"+{len(ordered) - len(labels)}")
    return ", ".join(labels)


def _user(request):
    """The user of the request, or None. Reading it may run the authentication (an error raised before it): an
    authenticator that refuses makes the request anonymous instead of replacing the answer."""
    try:
        return getattr(request, "user", None)
    except Exception:
        return None


def _is_authenticated(request) -> bool:
    return bool(getattr(_user(request), "is_authenticated", False))


def _is_staff(request) -> bool:
    user = _user(request)
    return bool(
        user and getattr(user, "is_authenticated", False) and (user.is_staff or getattr(user, "is_superuser", False))
    )


def _protected_detail(exc, request) -> str:
    """How many records block the deletion (`protected_objects` of a ProtectedError, `restricted_objects` of a
    RestrictedError); their names only for the staff, so a client never reads the records of others."""
    blocking = exc.protected_objects if isinstance(exc, ProtectedError) else exc.restricted_objects
    count = len(blocking)
    detail = ngettext(
        "This record cannot be deleted: %(count)d linked record depends on it.",
        "This record cannot be deleted: %(count)d linked records depend on it.",
        count,
    ) % {"count": count}
    if count and _is_staff(request):
        detail = f"{detail} " + gettext("Linked records: %(records)s.") % {"records": describe_records(blocking)}
    return detail


def exception_handler(exc, context):
    """
    Convert Django ValidationErrors (e.g. raised by model.full_clean() inside save()), IntegrityErrors,
    ProtectedErrors and RestrictedErrors into 400 responses, then log the outcome. Without this, DRF does not
    catch them and they become 500s. Returns None (DRF re-raises, 500) for the exceptions it does not handle.

    - ValidationError: the errors per field, or `detail` for the errors of the whole record.
    - ProtectedError and RestrictedError: how many records block the deletion; their names too, but
      only when the user of the request is staff or superuser.
    - IntegrityError: a generic message in `detail`, never the text of the database (it names tables,
      columns and values); its traceback, without that text, goes to the console.

    The writes of the view are undone by its `transaction.atomic()` (D39), not here. The database errors also call
    `set_rollback()`, which acts only with ATOMIC_REQUESTS (not used by the projects, see the module).
    """
    if isinstance(exc, ProtectedError | RestrictedError):
        # Prima di IntegrityError, di cui sono sottoclassi: altrimenti diventerebbero un vincolo violato (91).
        set_rollback()
        response = Response({"detail": _protected_detail(exc, context.get("request"))}, status=400)
    elif isinstance(exc, IntegrityError):
        set_rollback()
        detail = _("The database refused the operation: the data conflict with another record or a rule.")
        response = Response({"detail": str(detail)}, status=status.HTTP_400_BAD_REQUEST)
    elif isinstance(exc, DjangoValidationError):
        detail = exc.message_dict if hasattr(exc, "message_dict") else {"detail": exc.messages}
        response = Response(detail, status=status.HTTP_400_BAD_REQUEST)
    else:
        response = drf_exception_handler(exc, context)
    _log_outcome(exc, context, response)
    return response


def _log_outcome(exc, context, response):
    request = context.get("request")
    status_code = response.status_code if response is not None else 500
    number = _number(exc, status_code)
    method = getattr(request, "method", "")
    info = f"{status_code} {method} {type(exc).__name__}".strip()
    view = context.get("view")
    if number == CONSTRAINT:
        logger.warning("Database constraint refused the request: %s\n%s", info, _traceback_without_text(exc))
    if not _is_authenticated(request) and (
        status_code in ANONYMOUS_CONSOLE_ONLY
        or _refused_anonymous_read(status_code, method)
        or _refused_before_the_view_method(status_code, exc, view)
        or _refused_anonymous_always_in_console(status_code, view)
        or _refused_anonymous_without_limit(status_code, view)
    ):
        # %r: un "%0A" arriva decodificato in request.path, e senza %r spezzerebbe la riga falsificando il log.
        logger.info("Refused anonymous request: %s %r", info, getattr(request, "path", ""))
        return
    try:
        with _as_request(request):
            log_event(
                reserved(_domain(view), _object_code(view, number), number, REJECTION_MESSAGES.get(number, "")),
                "error" if status_code >= 500 else "rejected",
                entity=_entity(view),
                info=info,
                params={"method": method, "status": status_code},
                data={"fields": _field_codes(exc)} if number == VALIDATION else None,
            )
    except Exception as failure:
        logger.error("Could not log the outcome of the request: %s\n%s", info, _traceback_without_text(failure))


def _as_request(request):
    """The request of the error as the author of its row (L32) when no context has one (log middleware missing)."""
    context = current_context()
    if request is None or context.request is not None or context.user is not None:
        return nullcontext()
    return log_context(request=request, path=context.path, command=context.command)


def _traceback_without_text(exc) -> str:
    """The traceback of an exception and of its causes, with the frames and the types but not the text: the text
    of a database error carries tables, columns and values. The cause comes first, as Python writes it."""
    parts = []
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        frames = "".join(traceback.format_tb(exc.__traceback__))
        parts.append(f"Traceback (most recent call last):\n{frames}{type(exc).__module__}.{type(exc).__qualname__}")
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    return "\n\nThe above exception led to the following one:\n\n".join(reversed(parts))


def _refused_anonymous_read(status_code, method):
    """Any 4xx of an anonymous read (wrong filter, method or format): without a rate limit on the
    public lists, it would let anyone fill the log. The other anonymous 4xx stay in the log."""
    return 400 <= status_code < 500 and method in SAFE_METHODS


def _refused_before_the_view_method(status_code, exc, view):
    """Any 4xx raised inside the `initial()` of the view, where DRF checks negotiation, version, authentication and
    permissions before the rate limit: the request has not consumed the limit, so nothing caps it. The traceback
    of the exception tells it: one of its frames runs `initial` on this very view."""
    if not 400 <= status_code < 500 or view is None:
        return False
    tb = getattr(exc, "__traceback__", None)
    while tb is not None:
        frame = tb.tb_frame
        if frame.f_code.co_name == "initial" and frame.f_locals.get("self") is view:
            return True
        tb = tb.tb_next
    return False


def _refused_anonymous_without_limit(status_code, view):
    """Any 4xx of an anonymous write on a view without a rate limit: nothing caps how many rows
    anyone could write (405 on a read-only endpoint, health, csrf). The limit is read from the view,
    never from a list of views; a missing view, or a limit that cannot be read (a wrong configuration must not
    replace the original exception), counts as without a limit."""
    if not 400 <= status_code < 500:
        return False
    if view is None:
        return True
    try:
        return not _has_own_limit(view)
    except Exception:
        return True


def _has_own_limit(view):
    """True when the view has a rate limit that tells it from the others.

    Without a global limit (`DEFAULT_THROTTLE_CLASSES` empty) any throttle of the view that limits is its own. With
    one, every view has it (inherited from the settings), so it tells nothing: only a limit declared by the view, or
    by a base of the project that is not DRF's, counts; the classes are read, never built. `@api_view` copies the
    global classes (those read by APIView at import) into the class it creates: that copy is not declared."""
    global_classes = api_settings.DEFAULT_THROTTLE_CLASSES
    if not global_classes:
        get_throttles = getattr(view, "get_throttles", None)
        throttles = get_throttles() if get_throttles is not None else []
        return any(_limits(type(throttle), view) for throttle in throttles)
    declared = _declared(view, "throttle_classes")
    if declared and {*declared} not in ({*global_classes}, {*APIView.throttle_classes}):
        return any(_limits(cls, view) for cls in declared)
    effective = getattr(view, "throttle_classes", None) or ()
    return any(_is_scoped(cls) and _limits(cls, view) for cls in effective)


def _is_scoped(cls):
    return isinstance(cls, type) and issubclass(cls, ScopedRateThrottle)


def _limits(cls, view):
    """False for a ScopedRateThrottle (or a subclass) when the view has no scope for it: DRF reads the scope from
    the view (`scope_attr`, `throttle_scope`) and without one lets every request through."""
    return not _is_scoped(cls) or bool(getattr(view, cls.scope_attr, None))


def _declared(view, name):
    """The value of an attribute as the view or a base of the project declares it; None when it comes from DRF
    (and so from the settings). The instance first: `as_view(throttle_classes=...)` and `@action(...)` write there.
    Then the first declaration wins, as in the real lookup: a subclass that sets `throttle_classes = []` switches
    off the limit of its base."""
    if name in vars(view):
        return vars(view)[name]
    for cls in type(view).__mro__:
        if not cls.__module__.startswith("rest_framework.") and name in vars(cls):
            return vars(cls)[name]
    return None


def _refused_anonymous_always_in_console(status_code, view):
    """Any anonymous 4xx of a view that declares its refusals as noise (`anonymous_rejections_in_console`,
    e.g. the CSP reports sent by every browser): console only, even when the view has a rate limit."""
    return 400 <= status_code < 500 and getattr(view, "anonymous_rejections_in_console", False) is True


def _number(exc, status_code):
    if isinstance(exc, ProtectedError | RestrictedError):
        return PROTECTED
    if isinstance(exc, IntegrityError):
        return CONSTRAINT
    if status_code >= 500:
        return UNHANDLED
    if isinstance(exc, exceptions.ValidationError | DjangoValidationError):
        return VALIDATION
    denied = (exceptions.NotAuthenticated, exceptions.AuthenticationFailed, exceptions.PermissionDenied)
    if isinstance(exc, (*denied, DjangoPermissionDenied)):
        return DENIED
    if isinstance(exc, exceptions.NotFound | Http404):
        return NOT_FOUND
    return REFUSED


def _domain(view):
    """Domain of the app that served the request: the `log_domain` of the view if it declares one,
    otherwise the one of the longest prefix of FMC_LOG_APP_DOMAINS for the module of the view, whatever the order
    of the setting (`apps.contacts.public` wins over `apps.contacts`), otherwise the system domain."""
    declared = getattr(view, "log_domain", None)
    if declared:
        return declared
    module = type(view).__module__ if view is not None else ""
    prefixes = sorted(fmc_setting("FMC_LOG_APP_DOMAINS").items(), key=lambda item: len(item[0]), reverse=True)
    for prefix, domain in prefixes:
        if module == prefix or module.startswith(f"{prefix}."):
            return domain
    return fmc_setting("FMC_LOG_SYSTEM_DOMAIN")


def _model(view):
    """The model of the `queryset` of the view, or None."""
    return getattr(getattr(view, "queryset", None), "model", None)


def _entity(view):
    """Table of the view ("app.Model"), so the row can be filtered by table (L05); empty when unknown."""
    model = _model(view)
    return model._meta.label if model is not None else ""


def _object_code(view, number):
    """The object of the code: the table of the view, `RQ` without one, `AU` for an access denied before any view."""
    if view is None and number == DENIED:
        return "AU"
    model = _model(view)
    return (object_for(model) if model is not None else None) or "RQ"


def _field_codes(exc):
    """{field: [codes]} of a validation error: names and codes, never the values sent; bounded in depth, number of
    entries and length of the names, because a DictField or a list with many=True lets the client choose them."""
    if isinstance(exc, exceptions.ValidationError):
        codes = exc.get_codes()
    elif hasattr(exc, "error_dict"):
        codes = {field: [error.code or "invalid" for error in errors] for field, errors in exc.error_dict.items()}
    else:
        codes = [error.code or "invalid" for error in exc.error_list]
    return _bounded(codes if isinstance(codes, dict) else {"non_field_errors": codes}, 0)


def _bounded(value, depth):
    """A copy of the codes within the limits; two names hidden as `?` stay a single entry."""
    if isinstance(value, dict | list | tuple) and depth >= FIELDS_MAX_DEPTH:
        return "…"
    if isinstance(value, dict):
        items = list(value.items())
        bounded = {}
        for key, item in items[:FIELDS_MAX_ITEMS]:
            bounded.setdefault(_field_name(key), _bounded(item, depth + 1))
        if len(items) > FIELDS_MAX_ITEMS:
            bounded["+"] = len(items) - FIELDS_MAX_ITEMS
        return bounded
    if isinstance(value, list | tuple):
        bounded = [_bounded(item, depth + 1) for item in value[:FIELDS_MAX_ITEMS]]
        if len(value) > FIELDS_MAX_ITEMS:
            bounded.append(f"+{len(value) - FIELDS_MAX_ITEMS}")
        return bounded
    return _cut(str(value), FIELD_NAME_MAX_LENGTH)


def _field_name(key):
    """A name of a field or an index of a list as it is (cut); anything else, chosen by the client, as `?`."""
    if isinstance(key, int):
        return str(key)
    key = str(key)
    return _cut(key, FIELD_NAME_MAX_LENGTH) if IDENTIFIER.match(key) else "?"
