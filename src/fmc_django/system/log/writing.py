"""Writing of the audit log: the only way to write a row (L01).

Index:
- log_event(): validates code and action, hides secrets, builds the summary and sends the row
  with audit_event;
- log_created(), log_updated(), log_deleted(): reserved numbers 01-03 for one record;
- diff_instances(), record_snapshot(): changes of an update and copy of a deleted record;
- record_label(), record_name(): how a record is named in the summary.

Personal data (gdpr_sensitive_fields of the model) and secrets become [REDACTED] in changes and
copies: the log says which field changed, never what it contained (L10). Audit fields are left out
of the changes, foreign keys are kept as ids and fields with choices as their readable label (L14).
"""

from django.core.exceptions import ImproperlyConfigured
from django.db.models import FileField
from django.db.models.fields.files import FieldFile

from fmc_django.common.settings import fmc_setting

from .codes import RECORD_CREATED, RECORD_DELETED, RECORD_UPDATED, LogCode, reserved
from .context import current_context
from .redaction import REDACTED, is_secret_field, is_secret_name, redact_secrets, redact_text
from .signals import audit_event

ACTIONS = (
    "create",
    "update",
    "delete",
    "m2m_add",
    "m2m_remove",
    "m2m_clear",
    "bulk",
    "login",
    "login_failed",
    "logout",
    "rejected",
    "error",
)

# Campi di audit (chi e quando): non sono modifiche del record (L22).
AUDIT_FIELDS = frozenset({"created_by", "created_by_name", "created_at", "updated_by", "updated_by_name", "updated_at"})
# Contengono il nome o l'email dell'autore: nella copia alla cancellazione restano solo gli id.
AUTHOR_NAME_FIELDS = frozenset({"created_by_name", "updated_by_name"})

SUMMARY_MAX_LENGTH = 2000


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
    otherwise they reach the summary.
    """
    return record_label(instance) if _sensitive(instance.__class__) else str(instance)


def _hidden(model, field) -> bool:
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
    concrete = [field for field in model._meta.concrete_fields if not field.primary_key]
    if fields is not None:
        wanted = set(fields)
        return [field for field in concrete if field.name in wanted or field.attname in wanted]
    return [field for field in concrete if field.name not in AUDIT_FIELDS]


def diff_instances(previous, instance, fields=None) -> list[dict]:
    """
    [{field, label, old, new}] for the fields whose value changed between two instances of a model.
    By default all concrete fields except the primary key and the audit fields. The comparison uses
    the real values, then personal data and secrets are replaced by REDACTED.
    """
    model = instance.__class__
    changes = []
    for field in _tracked_fields(model, fields):
        old, new = _raw(previous, field), _raw(instance, field)
        if old == new:
            continue
        change = {"field": field.name, "label": str(field.verbose_name)}
        if _hidden(model, field):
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
        if _hidden(model, field) or field.name in AUTHOR_NAME_FIELDS:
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


def build_summary(action: str, name: str = "", entity: str = "", path: str = "", changes=None) -> str:
    """
    `VERB | 'name' | Table | path`, then one line per change, at most 2,000 characters (L08).
    Secrets are hidden before cutting: [REDACTED] is longer than what it replaces.
    """
    parts = [action.upper()]
    if name:
        parts.append(f"'{name}'")
    if entity:
        parts.append(entity.rsplit(".", 1)[-1])
    if path:
        parts.append(path)
    lines = [" | ".join(parts)]
    for change in changes or ():
        if isinstance(change, dict):
            label = change.get("label") or change.get("field")
            lines.append(f"{label}: {change.get('old')} → {change.get('new')}")
    summary = redact_text("\n".join(lines))
    if len(summary) > SUMMARY_MAX_LENGTH:
        summary = summary[: SUMMARY_MAX_LENGTH - 1] + "…"
    return summary


def _author(user):
    if user is None or not getattr(user, "is_authenticated", False):
        return None, ""
    return user, user.get_username()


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
) -> None:
    """
    Write one row. `code` is a LogCode of the project's registry or from reserved(); `action` one of
    actions(). With `instance` the table, the id and the name come from the record. Without
    `instance`, `info` takes the place of the name in the summary. `name` is written as given: never
    pass a person's name or email. Raises ValueError for a code or an action outside the vocabulary
    and ImproperlyConfigured if no receiver saves the rows.
    """
    code.validate()
    if action not in actions():
        raise ValueError(f"Unknown log action {action!r}: add it to FMC_LOG_ACTIONS")
    if instance is not None:
        entity = entity or instance._meta.label
        object_id = instance.pk if object_id is None else object_id
        name = name or record_name(instance)
    # Ultimo filtro (L10): anche un chiamante che dimentica di oscurare non scrive segreti.
    info = redact_text(str(info) if info else "")
    changes = [_redact_change(_jsonify(change)) for change in changes] if changes else None
    data = redact_secrets(_jsonify(data)) if data else None
    context = current_context()
    user, user_name = _author(context.user)
    row = {
        "service": code.domain,
        "subsystem": code.subsystem,
        "code": code.code,
        "type": code.severity,
        "entity": entity,
        "object_id": "" if object_id is None else str(object_id),
        "action": action,
        "summary": build_summary(action, name or info, entity, context.path, changes),
        "detail": {"action": action, "info": info, "changes": changes, "data": data},
        "created_by": user,
        "created_by_name": user_name,
    }
    if not audit_event.has_listeners():
        raise ImproperlyConfigured("No receiver saves the log rows: add fmc_django.system.log to INSTALLED_APPS.")
    audit_event.send(sender=LogCode, row=row)


def log_created(domain: str, instance, info: str = "") -> None:
    log_event(reserved(domain, RECORD_CREATED), "create", instance=instance, info=info)


def log_updated(domain: str, instance, changes: list, info: str = "") -> None:
    """Writes nothing when nothing changed (L07)."""
    if changes:
        log_event(reserved(domain, RECORD_UPDATED), "update", instance=instance, info=info, changes=changes)


def log_deleted(domain: str, instance, info: str = "") -> None:
    """Call it from post_delete, where the instance still has its pk."""
    log_event(reserved(domain, RECORD_DELETED), "delete", instance=instance, info=info, data=record_snapshot(instance))
