"""Writing of the audit log: the only way to write a row (L01).

Index:
- log_event(): validates code and action, hides secrets, builds the summary and sends the row
  with audit_event; the readable sentence is not written here but composed at reading (messages.py);
- log_created(), log_updated(), log_deleted(): reserved numbers 01-03 for one record, with the object
  code of its table (FMC_LOG_OBJECTS);
- track_model(): create, update and delete of a model from its signals (L17);
- log_m2m(), m2m_receiver(): additions, removals and clears of many-to-many fields (L15);
- bulk_operation(): one summary row with the counts instead of one row per record (L16);
- diff_instances(), record_snapshot(): changes of an update and copy of a deleted record;
- record_label(), record_name(): how a record is named in the summary.

Personal data (gdpr_sensitive_fields of the model) and secrets become [REDACTED] in changes and
copies: the log says which field changed, never what it contained (L10). Audit fields never enter the
changes, however they are passed, and an update of those alone writes nothing (L07, L31); the copy of
a deleted record stays whole (L09). Foreign keys are kept as ids and fields with choices as their
readable label (L14). Datetimes with a time zone are written in the one of the site, so the old and
the new value of a change have the same one; naive datetimes stay as they are.
"""

from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime

from django.core.exceptions import ImproperlyConfigured
from django.db.models import CharField, FileField, TextField
from django.db.models.fields.files import FieldFile
from django.db.models.signals import post_delete, post_save, pre_save
from django.utils import timezone

from fmc_django.common.settings import fmc_setting

from .authors import author_of
from .codes import (
    RECORD_CREATED,
    RECORD_DELETED,
    RECORD_UPDATED,
    LogCode,
    object_for,
    register_tracked,
    reserved,
)
from .context import current_context
from .messages import LogMessages, clean_params, is_personal_model, register_messages, source_text
from .redaction import (
    AUDIT_FIELDS,
    REDACTED,
    is_automatic_field,
    is_secret_field,
    is_secret_name,
    redact_secrets,
    redact_text,
)
from .signals import audit_event

ACTIONS = (
    "create",
    "update",
    "delete",
    "m2m_add",
    "m2m_remove",
    "m2m_clear",
    "bulk",
    # Riordino di una lista (ReorderMixin di fmc_django.common.viewsets, L27).
    "reorder",
    "login",
    "login_failed",
    "logout",
    "rejected",
    "error",
)

# Contengono il nome o l'email dell'autore: nella copia alla cancellazione restano solo gli id.
AUTHOR_NAME_FIELDS = frozenset({"created_by_name", "updated_by_name"})

SUMMARY_MAX_LENGTH = 2000

# Numeri riservati per singolo record -> chiave del conteggio di bulk_operation().
_BULK_KEYS = {RECORD_CREATED: "created", RECORD_UPDATED: "updated", RECORD_DELETED: "deleted"}
_bulk: ContextVar[Counter | None] = ContextVar("fmc_log_bulk", default=None)


def actions() -> tuple[str, ...]:
    return (*ACTIONS, *fmc_setting("FMC_LOG_ACTIONS"))


def _sensitive(model) -> set[str]:
    return set(getattr(model, "gdpr_sensitive_fields", ()))


def record_label(instance) -> str:
    """Model and id, never names or emails (L08, L10)."""
    # __class__ e non type(): request.user è un SimpleLazyObject, che inoltra solo __class__.
    return f"{instance.__class__.__name__} #{instance.pk}"


def record_name(instance) -> str:
    """
    Name in the summary: `Model #id` for records with personal data, str() for the others (L08).
    A model whose str() shows a name, an email or a phone must list them in gdpr_sensitive_fields,
    otherwise they reach the summary. A model whose str() shows personal data of another record
    (e.g. the name of the client company) sets `gdpr_str_is_personal = True` (L10, derived data).
    A str() that fails gives `Model #id` too: the row is written anyway (L28).
    """
    if is_personal_model(instance.__class__):
        return record_label(instance)
    try:
        return str(instance)
    except Exception:
        return record_label(instance)


def is_hidden_field(model, field) -> bool:
    """True when the value of a field never enters the log: personal data, a secret or an author's name."""
    return field.name in _sensitive(model) or field.name in AUTHOR_NAME_FIELDS or is_secret_field(field)


def _jsonify(value):
    """A value the JSON field of the log can store: dicts and lists stay structured (L09)."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(key): _jsonify(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonify(item) for item in value]
    if isinstance(value, (bytes, bytearray, memoryview)):
        # Il contenuto binario non entra mai nel log: solo la sua lunghezza.
        return f"<{len(value)} bytes>"
    if isinstance(value, datetime) and timezone.is_aware(value):
        # D07: read from the database a value is in UTC, assigned by a form it may not be.
        try:
            # TIME_ZONE, not the time zone a request may have activated: every row has the same one.
            value = timezone.localtime(value, timezone.get_default_timezone())
        except (OverflowError, ValueError):
            pass  # L28: at the ends of the calendar there is no local time, the row is written anyway.
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _raw(instance, field):
    value = getattr(instance, field.attname)
    # Un file vuoto è "" sul database e None sull'istanza appena creata: non è una modifica.
    if isinstance(value, FieldFile) or isinstance(field, FileField):
        return (value.name if value else "") or ""
    return value


def _readable(field, raw):
    if field.choices:
        return str(dict(field.flatchoices).get(raw, raw)) if raw is not None else None
    return _jsonify(raw)


def _tracked_fields(model, fields=None):
    # L31: the audit fields stay out also when `fields` names them.
    concrete = [f for f in model._meta.concrete_fields if not f.primary_key and f.name not in AUDIT_FIELDS]
    if fields is None:
        return concrete
    wanted = set(fields)
    return [field for field in concrete if field.name in wanted or field.attname in wanted]


def _without_automatic(changes) -> list:
    """The changes passed by hand, without those of the automatic fields."""
    return [c for c in changes if not (isinstance(c, dict) and is_automatic_field(c.get("field")))]


def _same_value(field, old, new) -> bool:
    # L07: in a text field NULL and "" are both «empty»; for the other types 0, False and [] are values.
    if isinstance(field, (CharField, TextField)) and old in (None, "") and new in (None, ""):
        return True
    return old == new


def diff_instances(previous, instance, fields=None) -> list[dict]:
    """
    [{field, label, old, new}] for the fields whose value changed between two instances of a model.
    By default all concrete fields except the primary key and the audit fields, which are left out also
    when `fields` names them. The comparison uses the real values (in a text field NULL and the empty
    text are the same), then personal data and secrets are replaced by REDACTED.
    """
    model = instance.__class__
    changes = []
    for field in _tracked_fields(model, fields):
        old, new = _raw(previous, field), _raw(instance, field)
        if _same_value(field, old, new):
            continue
        change = {"field": field.name, "label": str(field.verbose_name)}
        if is_hidden_field(model, field):
            change.update(old=REDACTED, new=REDACTED)
        else:
            change.update(old=_readable(field, old), new=_readable(field, new))
        changes.append(change)
    return changes


def record_snapshot(instance) -> dict:
    """
    Copy of all concrete fields of a record, for the row of its deletion (L09). Foreign keys as ids,
    files as their path; personal data, secrets and the authors' names become REDACTED.
    """
    model = instance.__class__
    data = {}
    for field in model._meta.concrete_fields:
        if is_hidden_field(model, field):
            data[field.name] = REDACTED
        elif isinstance(field, FileField):
            data[field.name] = _raw(instance, field) or None
        else:
            data[field.name] = _jsonify(getattr(instance, field.attname))
    return data


def _redact_change(change):
    # Un elemento che non è un dict non si interpreta: passa solo dal filtro dei valori.
    if not isinstance(change, dict):
        return redact_secrets(change)
    if is_secret_name(change.get("field")):
        return {**change, "old": REDACTED, "new": REDACTED}
    return {**change, **{key: redact_secrets(change[key]) for key in ("old", "new") if key in change}}


def _reason_line(reason) -> str:
    """`Title: required`, `entries: 3`, or the code alone when the reason has no field (L32)."""
    if not isinstance(reason, dict):
        return ""
    count = reason.get("count")
    if reason.get("code") == "more":
        return f"+{count}"
    name = reason.get("label") or reason.get("field")
    value = reason.get("code") if count is None else count
    return f"{name}: {value}" if name else str(value or "")


def build_summary(
    action: str, name: str = "", entity: str = "", path: str = "", changes=None, reasons=None, object_id: str = ""
) -> str:
    """
    `VERB | 'name' | Table | path`, then one line per change and per reason, at most 2,000 characters (L08).
    A deletion names the id too, `'name' (#128)`, unless the name already ends with it (L31).
    Secrets are hidden before cutting: [REDACTED] is longer than what it replaces.
    """
    parts = [action.upper()]
    if name:
        quoted = f"'{name}'"
        if action == "delete" and object_id and not str(name).endswith(f"#{object_id}"):
            quoted = f"{quoted} (#{object_id})"
        parts.append(quoted)
    if entity:
        parts.append(entity.rsplit(".", 1)[-1])
    if path:
        parts.append(path)
    lines = [" | ".join(parts)]
    for change in changes or ():
        if isinstance(change, dict):
            label = change.get("label") or change.get("field")
            lines.append(f"{label}: {change.get('old')} → {change.get('new')}")
    lines.extend(line for line in map(_reason_line, reasons or ()) if line)
    summary = redact_text("\n".join(lines))
    if len(summary) > SUMMARY_MAX_LENGTH:
        summary = summary[: SUMMARY_MAX_LENGTH - 1] + "…"
    return summary


def _labels_to_save(data_labels, data) -> dict:
    """The English texts of `data_labels` for the keys of `data` (`a.b` belongs to `a`)."""
    if not isinstance(data_labels, dict):
        raise TypeError("data_labels must be a dict")
    keys = {str(key) for key in data or ()}
    return {
        str(key): redact_text(source_text(label))
        for key, label in data_labels.items()
        if label and (str(key) in keys or str(key).split(".", 1)[0] in keys)
    }


def log_event(
    code: LogCode,
    action: str,
    *,
    instance=None,
    entity: str = "",
    object_id=None,
    name: str = "",
    info: str = "",
    changes: list | None = None,
    data: dict | None = None,
    params: dict | None = None,
    reasons: list | None = None,
    data_labels: dict | None = None,
) -> None:
    """
    Write one row. `code` is a LogCode of the project's registry or from reserved(); `action` one of
    actions(). With `instance` the table, the id and the name come from the record. Without
    `instance`, `info` takes the place of the name in the summary. `name` is written as given: never
    pass a person's name or email. Raises ValueError for a code or an action outside the vocabulary
    and ImproperlyConfigured if no receiver saves the rows.

    `params` are the values of the sentence of `code.message` (saved in `detail["params"]`, with the
    English text of the message in `detail["message"]`): only numbers, ids, addresses and short
    choices as text, never names, emails or free text of people (L10, L28). Other types raise
    TypeError; the value of a secret key and a text that looks like an email address are hidden.
    The summary does not change.

    `reasons` are why a request was refused (L32), saved in `detail["reasons"]` with one line each in the
    summary; common.reasons builds them without values or personal data, here they only pass the secret filter.

    `data_labels` names the keys of `data` on the log page: {key: gettext_lazy("...")}, with `a.b` for a key
    nested in `a` (in a dict or in the items of a list). The English text is saved in `detail["data_labels"]`
    and translated when the row is read, so use gettext_lazy without a context and without placeholders.
    TypeError when it is not a dict.
    """
    code.validate()
    if action not in actions():
        raise ValueError(f"Unknown log action {action!r}: add it to FMC_LOG_ACTIONS")
    params = clean_params(params) if params else None
    if changes:
        changes = _without_automatic(changes)
        # L07: an update of automatic fields only is no update, not even in the count of bulk_operation().
        if not changes and action == "update":
            return
    counts = _bulk.get()
    if counts is not None and code.number in _BULK_KEYS:
        counts[_BULK_KEYS[code.number]] += 1
        return
    if instance is not None:
        entity = entity or instance._meta.label
        object_id = instance.pk if object_id is None else object_id
        name = name or record_name(instance)
    # Senza info il dettaglio dice comunque di quale record si tratta (L08: "Contract 'Rossi 2026'").
    info = info or name
    # Ultimo filtro (L10): anche un chiamante che dimentica di oscurare non scrive segreti.
    info = redact_text(str(info) if info else "")
    changes = [_redact_change(_jsonify(change)) for change in changes] if changes else None
    data = redact_secrets(_jsonify(data)) if data else None
    data_labels = _labels_to_save(data_labels, data) if data_labels else None
    reasons = redact_secrets(_jsonify(reasons)) if reasons else None
    detail = {"action": action, "info": info, "changes": changes, "data": data}
    # Le chiavi nuove entrano solo quando servono: le righe senza frase restano identiche a prima.
    if data_labels:
        detail["data_labels"] = data_labels
    if reasons:
        detail["reasons"] = reasons
    if code.message:
        detail["message"] = source_text(code.message)
    if params:
        detail["params"] = params
    context = current_context()
    # L'autore (L32) si legge quando si scrive; il tipo sta nel dettaglio, per tradurre il nome alla lettura.
    user, user_name, detail["author_kind"] = author_of(context)
    object_id = "" if object_id is None else str(object_id)
    row = {
        "domain": code.domain,
        "object_code": code.object_code,
        "code": code.code,
        "severity": code.severity,
        "entity": entity,
        "object_id": object_id,
        "action": action,
        "summary": build_summary(action, name or info, entity, context.path, changes, reasons, object_id),
        "detail": detail,
        "created_by": user,
        "created_by_name": user_name,
    }
    if not audit_event.has_listeners():
        raise ImproperlyConfigured("No receiver saves the log rows: add fmc_django.system.log to INSTALLED_APPS.")
    audit_event.send(sender=LogCode, row=row)


def _record_code(domain: str, instance, number: int) -> LogCode:
    """The reserved code of the table of a record; ValueError when the table has no object code (L33)."""
    model = instance.__class__
    object_code = object_for(model)
    if object_code is None:
        raise ValueError(f"The table {model._meta.label} has no object code: add it to FMC_LOG_OBJECTS")
    return reserved(domain, object_code, number)


def log_created(domain: str, instance, info: str = "") -> None:
    log_event(_record_code(domain, instance, RECORD_CREATED), "create", instance=instance, info=info)


def log_updated(domain: str, instance, changes: list, info: str = "") -> None:
    """Writes nothing when nothing changed, the automatic fields apart (L07)."""
    changes = _without_automatic(changes or ())
    if changes:
        code = _record_code(domain, instance, RECORD_UPDATED)
        log_event(code, "update", instance=instance, info=info, changes=changes)


def log_deleted(domain: str, instance, info: str = "") -> None:
    """Call it from post_delete, where the instance still has its pk."""
    code = _record_code(domain, instance, RECORD_DELETED)
    log_event(code, "delete", instance=instance, info=info, data=record_snapshot(instance))


def track_model(domain: str, model, *, fields=None, messages: LogMessages | None = None) -> None:
    """
    Log create (01), update (02) and delete (03) of `model` (L17): the changes are read in pre_save
    and one row is written in post_save, so a failed save leaves no row; an update that changes
    nothing writes nothing (L07). `fields` limits the compared fields (default: all but the audit
    ones). A save with `update_fields` compares only those fields, and with none of the tracked
    fields among them it does not even read the previous row (e.g. the last_login of a login).
    Call it once, from the app's signals.py; fixtures (raw saves) are not logged.

    `messages` are the three sentences of the table (see LogMessages), composed when the log is read,
    also for the rows already written. Without them the API uses a generic form.
    """
    uid = f"fmc_log.{model._meta.label}"
    register_tracked(model)
    if messages is not None:
        register_messages(model, messages)

    def capture(sender, instance, raw=False, update_fields=None, **kwargs):
        changes = None
        if not raw and not instance._state.adding and instance.pk is not None:
            compared = [field.name for field in _tracked_fields(sender, fields)]
            if update_fields is not None:
                saved_names = set()
                for name in update_fields:
                    field = sender._meta.get_field(name)
                    saved_names |= {field.name, field.attname}
                compared = [name for name in compared if name in saved_names]
            if compared:
                previous = sender._default_manager.filter(pk=instance.pk).first()
                changes = diff_instances(previous, instance, compared) if previous is not None else None
        instance.__dict__["_fmc_log_changes"] = changes

    def saved(sender, instance, created, raw=False, **kwargs):
        changes = instance.__dict__.pop("_fmc_log_changes", None)
        if raw:
            return
        if created:
            log_created(domain, instance)
        else:
            log_updated(domain, instance, changes or [])

    def deleted(sender, instance, **kwargs):
        log_deleted(domain, instance)

    pre_save.connect(capture, sender=model, weak=False, dispatch_uid=f"{uid}.pre_save")
    post_save.connect(saved, sender=model, weak=False, dispatch_uid=f"{uid}.post_save")
    post_delete.connect(deleted, sender=model, weak=False, dispatch_uid=f"{uid}.post_delete")


_M2M_ACTIONS = {"post_add": "m2m_add", "post_remove": "m2m_remove", "post_clear": "m2m_clear"}


def log_m2m(domain: str, instance, action: str, field: str, label: str, ids) -> None:
    """
    One row (code 02, record updated) for an addition, removal or clear on a many-to-many field
    (L15). Only the ids of the related records, never their names; nothing when no id changed (L07).
    """
    ids = list(ids or ())
    try:
        ids.sort()
    except TypeError:  # tipi misti: ordine come testo
        ids.sort(key=str)
    if not ids:
        return
    if field in _sensitive(instance.__class__):
        ids = REDACTED
    old, new = (None, ids) if action == "m2m_add" else (ids, None)
    change = {"field": field, "label": label, "old": old, "new": new}
    log_event(_record_code(domain, instance, RECORD_UPDATED), action, instance=instance, changes=[change])


def _m2m_field(instance, through):
    """Name and label of the many-to-many field of `instance` that uses `through`, on either side."""
    for field in instance._meta.many_to_many:
        if field.remote_field.through is through:
            return field.name, str(field.verbose_name)
    for relation in instance._meta.related_objects:
        if relation.many_to_many and relation.through is through:
            return relation.get_accessor_name(), str(relation.related_model._meta.verbose_name_plural)
    raise LookupError(f"{instance.__class__.__name__} has no many-to-many field through {through.__name__}")


def m2m_receiver(domain: str):
    """
    Receiver for m2m_changed (L15). Connect it in the app's signals.py, with weak=False because it
    is a closure:
        m2m_changed.connect(m2m_receiver("CRM"), sender=Quote.tags.through, weak=False,
                            dispatch_uid="crm.quote_tags")
    The ids of a clear (absent in post_clear) and of a removal (Django sends also the ids that were
    not linked) are read in pre_clear and pre_remove and kept on the instance.
    """

    def receiver(sender, instance, action, pk_set=None, **kwargs):
        if action not in (*_M2M_ACTIONS, "pre_clear", "pre_remove"):
            return
        field, label = _m2m_field(instance, sender)
        pending = instance.__dict__.setdefault("_fmc_log_m2m_pending", {})
        linked = getattr(instance, field)
        if action == "pre_clear":
            pending[field] = list(linked.values_list("pk", flat=True))
        elif action == "pre_remove":
            pending[field] = list(linked.filter(pk__in=pk_set or ()).values_list("pk", flat=True))
        elif action == "post_add":
            log_m2m(domain, instance, "m2m_add", field, label, pk_set)
        else:
            log_m2m(domain, instance, _M2M_ACTIONS[action], field, label, pending.pop(field, ()))

    # The check of the vocabulary finds the logged fields by this mark (fmc_log.E001).
    receiver.fmc_log_m2m = True
    return receiver


@contextmanager
def bulk_operation(
    code: LogCode,
    *,
    entity: str = "",
    object_id=None,
    info: str = "",
    params: dict | None = None,
    data_labels: dict | None = None,
):
    """
    Bulk operation (L16): inside the block the rows of single records (numbers 01-03) are counted,
    not written; at the end, only if the block ended without errors, one row with action `bulk`
    and the counts in `data`. Many-to-many changes (number 02) count as updated. Other rows (errors,
    own operations) are written as usual. A nested block adds its counts to the outer one.
    Wrap it in transaction.atomic(): a block that fails outside a transaction leaves the records it
    wrote without any row, since their rows were only counted.

    Give the code a `message`: for a table with personal data the page never shows `info`. The sentence has
    `%(record)s` with `entity` and `object_id` (the record the operation is about, L31), the counts `created`,
    `updated` and `deleted`, and `params`, a dict read at the end: the block may fill it.
    No names or other personal data in `info` and `params`, only counts and ids (L10).

    The counts are labelled by the page ("Created records"...); `data_labels`, as in log_event(), gives
    them the words of the operation ({"created": _("Invoices issued")}).
    """
    code.validate()
    if _bulk.get() is not None:
        yield _bulk.get()
        return
    counts = Counter()
    token = _bulk.set(counts)
    try:
        yield counts
    finally:
        _bulk.reset(token)
    totals = {key: counts[key] for key in _BULK_KEYS.values()}
    text = ", ".join(f"{key} {value}" for key, value in totals.items())
    log_event(
        code,
        "bulk",
        entity=entity,
        object_id=object_id,
        info=f"{info}: {text}" if info else text,
        data=totals,
        params={**totals, **(params or {})} if code.message else None,
        data_labels=data_labels,
    )
