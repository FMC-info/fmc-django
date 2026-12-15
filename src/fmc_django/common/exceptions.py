"""
Common exception handler of the API (D20) and log of every refused request (L12).

Set it in the project: `REST_FRAMEWORK = {"EXCEPTION_HANDLER": "fmc_django.common.exceptions.exception_handler"}`.

- ValidationError of Django, IntegrityError and ProtectedError become 400 with a readable message.
- Every outcome is logged with the reserved numbers of audit-log.md, in the domain of the app that
  served the request: 90 validation, 91 database constraint, 92 delete blocked, 93 access denied,
  94 not found, 95 other 4xx, 99 unhandled exception. The domain is the `log_domain` attribute of the
  view, otherwise the one of the module prefix in FMC_LOG_APP_DOMAINS, otherwise FMC_LOG_SYSTEM_DOMAIN.
- 401, 403, 404 and 429 of anonymous users go only to the console, with every method: scanners and
  bots would fill the log (L12). So does every other 4xx of an anonymous read (GET, HEAD, OPTIONS):
  the public lists have no rate limit. An anonymous 4xx on a write (400, 405, 409...) keeps its row
  only when the view has a rate limit of its own, read from the code of the view at the moment of the
  error: the ceiling is then known (e.g. contacts 10/min, about 14,400 rows per IP per day). Without a
  limit anyone could fill the log, e.g. with a 405 on a `PublicReadOnly` endpoint, `/api/health/` or
  `/api/auth/csrf/`, so those go to the console too. What counts as the limit of the view:
    - the project has no global limit (`DEFAULT_THROTTLE_CLASSES` empty in REST_FRAMEWORK): the view has
      throttles (`get_throttles()` not empty, so `throttle_classes` not empty);
    - the project has a global limit (e.g. `AnonRateThrottle`): every view has it, from the settings, so it
      tells nothing. Only a limit declared by the view counts: `throttle_classes` not empty or
      `throttle_scope`, written in the class of the view, in a base of the project (not one of
      `rest_framework.*`) or passed to `as_view()`; never the one inherited from the settings.
  `DEFAULT_THROTTLE_CLASSES` is read at the moment of the error (DRF reloads it with `override_settings`).
  A view whose anonymous refusals are noise of the browsers (the CSP
  reports) declares `anonymous_rejections_in_console = True` and sends its anonymous 4xx to the
  console even with a limit, so they are not counted in the ceiling. Every 4xx of a logged user and
  every 5xx keep their row.
- Known limit: when a 4xx is caused by a signal receiver that fails (D42), the traceback in the console
  (L12) is not written by this handler: it is written by whoever calls `send_robust()`.
- The row is written with the connection as the view left it, so the projects do not set ATOMIC_REQUESTS:
  the 400 of a database error calls `set_rollback()`, and with that setting the request transaction would
  be marked for rollback and the row would not be saved (only the console would have it).
- Of a rejected request only field names and error codes, never the values sent (personal data);
  of an exception only its type, never its text (it can contain data and paths). The names of the
  records that block a deletion are in the answer for the staff only, never in the log.
"""

import logging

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
from rest_framework.views import exception_handler as drf_exception_handler
from rest_framework.views import set_rollback

from fmc_django.common.settings import fmc_setting
from fmc_django.system.log import REJECTION_MESSAGES, log_event, reserved

logger = logging.getLogger(__name__)

# Numeri riservati del log per le richieste rifiutate (audit-log.md, L05).
VALIDATION, CONSTRAINT, PROTECTED, DENIED, NOT_FOUND, REFUSED, UNHANDLED = 90, 91, 92, 93, 94, 95, 99
ANONYMOUS_CONSOLE_ONLY = frozenset({401, 403, 404, 429})
# Record collegati che si nominano nel messaggio, e lunghezza massima di ogni nome.
DESCRIBE_LIMIT = 5
NAME_MAX_LENGTH = 80


class ConfirmationRequired(APIException):
    """409: operation on hold, it needs an explicit confirmation (e.g. overlap
    of activities between different clients). The detail also carries the list of conflicts."""

    status_code = status.HTTP_409_CONFLICT
    default_detail = _("Confirmation required.")
    default_code = "confirm_required"


def _record_name(obj) -> str:
    try:
        name = " ".join(str(obj).split())
    except Exception:
        # Un __str__ che fallisce non deve far fallire la risposta: ripiega sull'id.
        name = f"#{obj.pk}"
    return name if len(name) <= NAME_MAX_LENGTH else name[: NAME_MAX_LENGTH - 1] + "…"


def describe_records(records, limit=DESCRIBE_LIMIT) -> str:
    """
    The records by entity and name, `customer «Rossi», vehicle «Digger», +3`: at most `limit` of them,
    then `+N` for the rest. Without names ("1 linked record") nobody knows where to act. The order is
    fixed (table, then id), so the same records give the same text. Only for people allowed to read the
    records: never for the log.
    """
    ordered = sorted(records, key=lambda obj: (obj._meta.label, obj.pk))
    labels = [f"{obj._meta.verbose_name} «{_record_name(obj)}»" for obj in ordered[:limit]]
    if len(ordered) > len(labels):
        # Solo il numero: una parola qui finirebbe in una lingua sola.
        labels.append(f"+{len(ordered) - len(labels)}")
    return ", ".join(labels)


def _is_staff(request) -> bool:
    user = getattr(request, "user", None)
    return bool(
        user and getattr(user, "is_authenticated", False) and (user.is_staff or getattr(user, "is_superuser", False))
    )


def _protected_detail(exc, request) -> str:
    # RestrictedError ha un attributo diverso ma lo stesso significato: la cancellazione è bloccata.
    blocking = exc.protected_objects if isinstance(exc, ProtectedError) else exc.restricted_objects
    count = len(blocking)
    detail = ngettext(
        "This record cannot be deleted: %(count)d linked record depends on it.",
        "This record cannot be deleted: %(count)d linked records depend on it.",
        count,
    ) % {"count": count}
    # I nomi dei record collegati solo allo staff: un cliente non deve leggere i record di altri.
    if count and _is_staff(request):
        detail = f"{detail} " + gettext("Linked records: %(records)s.") % {"records": describe_records(blocking)}
    return detail


def exception_handler(exc, context):
    """
    Convert Django ValidationErrors (e.g. raised by model.full_clean() inside save()), IntegrityErrors and
    ProtectedErrors into 400 responses, then log the outcome. Without this, DRF does not catch them
    and they become 500s. Returns None (DRF re-raises, 500) for the exceptions it does not handle.

    - ValidationError: the errors per field, or `detail` for the errors of the whole record.
    - ProtectedError (and RestrictedError): how many records block the deletion; their names too, but
      only when the user of the request is staff or superuser.
    - IntegrityError: a generic message in `detail`, never the text of the database (it names tables,
      columns and values).
    """
    if isinstance(exc, ProtectedError | RestrictedError):
        # Prima di IntegrityError: ne è una sottoclasse.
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
    anonymous = not getattr(getattr(request, "user", None), "is_authenticated", False)
    method = getattr(request, "method", "")
    info = f"{status_code} {method} {type(exc).__name__}".strip()
    view = context.get("view")
    domain = _domain(view)
    if anonymous and (
        status_code in ANONYMOUS_CONSOLE_ONLY
        or _refused_anonymous_read(status_code, method)
        or _refused_anonymous_without_limit(status_code, view)
        or _refused_anonymous_always_in_console(status_code, view)
    ):
        # Il percorso con %r: un "%0A" decodificato spezzerebbe la riga e permetterebbe di falsificare il log.
        logger.info("Refused anonymous request: %s %r", info, getattr(request, "path", ""))
        return
    try:
        log_event(
            reserved(domain, number, REJECTION_MESSAGES.get(number, "")),
            "error" if status_code >= 500 else "rejected",
            entity=_entity(view),
            info=info,
            # Solo metodo e stato: mai il percorso, i dati inviati né i nomi dei record.
            params={"method": method, "status": status_code},
            data={"fields": _field_codes(exc)} if number == VALIDATION else None,
        )
    # Il log non deve mai cambiare la risposta (né nascondere l'eccezione originale).
    except Exception:
        logger.exception("Could not log the outcome of the request: %s", info)


def _refused_anonymous_read(status_code, method):
    """Any 4xx of an anonymous read (wrong filter, method or format): without a rate limit on the
    public lists, it would let anyone fill the log. The other anonymous 4xx stay in the log."""
    return 400 <= status_code < 500 and method in SAFE_METHODS


def _refused_anonymous_without_limit(status_code, view):
    """Any 4xx of an anonymous write on a view without a rate limit: nothing caps how many rows
    anyone could write (405 on a read-only endpoint, health, csrf). The limit is read from the view,
    never from a list of views; a missing view counts as without a limit."""
    if not 400 <= status_code < 500:
        return False
    if view is None:
        return True
    return not _has_own_limit(view)


def _has_own_limit(view):
    """True when the view has a rate limit that tells it from the others.

    Without a global limit (`DEFAULT_THROTTLE_CLASSES` empty) any throttle of the view is its own. With one,
    every view has it (inherited from the settings), so it tells nothing: only a limit written in the view
    class, or in a base of the project that is not DRF's, counts."""
    if not api_settings.DEFAULT_THROTTLE_CLASSES:
        get_throttles = getattr(view, "get_throttles", None)
        return bool(get_throttles()) if get_throttles is not None else False
    return bool(_declared(view, "throttle_classes") or _declared(view, "throttle_scope"))


def _declared(view, name):
    """The value of an attribute as the view or a base of the project declares it; None when it comes from DRF
    (and so from the settings). The first declaration wins, as in the real lookup: a subclass that sets
    `throttle_classes = []` switches off the limit of its base."""
    # L'istanza prima: as_view(throttle_classes=...) e @action(throttle_classes=...) scrivono lì.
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
    otherwise the one of FMC_LOG_APP_DOMAINS for the module of the view, otherwise the system domain."""
    declared = getattr(view, "log_domain", None)
    if declared:
        return declared
    module = type(view).__module__ if view is not None else ""
    for prefix, domain in fmc_setting("FMC_LOG_APP_DOMAINS").items():
        if module == prefix or module.startswith(f"{prefix}."):
            return domain
    return fmc_setting("FMC_LOG_SYSTEM_DOMAIN")


def _entity(view):
    """Table of the view ("app.Model"), so the row can be filtered by table (L05); empty when unknown."""
    queryset = getattr(view, "queryset", None)
    model = getattr(queryset, "model", None)
    return model._meta.label if model is not None else ""


def _field_codes(exc):
    """{field: [codes]} of a validation error: names and codes, never the values sent."""
    if isinstance(exc, exceptions.ValidationError):
        codes = exc.get_codes()
    elif hasattr(exc, "error_dict"):
        codes = {field: [error.code or "invalid" for error in errors] for field, errors in exc.error_dict.items()}
    else:
        codes = [error.code or "invalid" for error in exc.error_list]
    return codes if isinstance(codes, dict) else {"non_field_errors": codes}
