"""Readable sentence of a log row, composed when the row is read, in the language of the request (L08, L24).

The saved rows stay as they are (summary, search, model): the sentence is never stored, only what
it needs. Three sources, in this order:
- an own code with a message (`LogCode(..., message=_("..."))`): the English text is saved in
  `detail["message"]`, the values in `detail["params"]`; at reading the text is translated and the
  values are put in it. The sentence of a refused request (action rejected) then names what
  `detail["reasons"]` say: the labels of the fields, or of the linked tables with their count;
- a row of a table with action create, update (also m2m_*) or delete (the kind comes from the action,
  never from the code number: copied rows have other numbers): the three sentences of `LogMessages` given to
  `track_model()` (found again by table, so also the rows written before the sentences existed) or,
  without them, a generic form without gender: `Edit · service «X» · title`;
- anything else, or a row that cannot be composed: `detail["info"]`, then the first line of the summary
  (for a model with personal data or a model that no longer exists, `Model #id` and the action: old
  rows may carry a name).
Only simple `%(name)s` / `%(name)d` placeholders are formatted, and the sentence is cut at 1,000 characters.

Privacy (L10, L28): the name of a record is `«name»` only for models whose str() is safe; for the
models with `gdpr_sensitive_fields` or `gdpr_str_is_personal` it is `#id`, always. When the model no
longer exists the name could be a person's: the sentence says `<table> #id`, and the saved info is
shown only if it already has the form `Model #id`. Values of fields and copies of records never enter
the sentence, only the labels of the changed fields. Reading runs no query: model, fields and
labels come from the loaded apps, never from the linked record (no N+1).
"""

import math
import re
from dataclasses import dataclass

from django.apps import apps
from django.core.exceptions import FieldDoesNotExist
from django.utils.translation import gettext, override, pgettext_lazy
from django.utils.translation import gettext_lazy as _

from .redaction import REDACTED, is_secret_name, redact_text

PARAM_MAX_LENGTH = 200
NAME_MAX_LENGTH = 80
FIELDS_MAX = 10

# Azione della riga -> chiave di LogMessages. Mai dal numero del codice: nelle righe copiate da altre
# tabelle il numero non dice l'operazione (CMP0002W può essere una cancellazione).
_KINDS = {
    "create": "created",
    "update": "updated",
    "m2m_add": "updated",
    "m2m_remove": "updated",
    "m2m_clear": "updated",
    "delete": "deleted",
}
# Solo segnaposto semplici %(nome)s e %(nome)d, più %%: niente larghezza, precisione né `*`.
_PLACEHOLDER = re.compile(r"%%|%\(\w+\)[sd]")
SENTENCE_MAX_LENGTH = 1000
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+")
# Come record_name() scrive i record personali: `Model #id`.
_PERSONAL_INFO = re.compile(r"\w+ #\S+")

_GENERIC_VERBS = {
    "created": pgettext_lazy("log sentence", "Creation"),
    "updated": pgettext_lazy("log sentence", "Edit"),
    "deleted": pgettext_lazy("log sentence", "Deletion"),
}


@dataclass(frozen=True)
class LogMessages:
    """
    The three sentences of a table, translated, with the gender right for its name:
        LogMessages(
            created=_("Created the service %(name)s"),
            updated=_("Edited the service %(name)s: %(fields)s"),
            deleted=_("Deleted the service %(name)s"),
        )
    `%(name)s` is `«Name»` or, for the models with personal data, `#id`. `%(fields)s` is the list of the
    changed fields (only in `updated`). Pass lazy strings (`gettext_lazy`).
    """

    created: str
    updated: str
    deleted: str


# Tabella (app_label.Model) -> frasi, riempito da track_model() quando l'app carica i suoi signal.
_registry: dict[str, LogMessages] = {}


def register_messages(model, messages: LogMessages) -> None:
    """Set the sentences of a model's rows; track_model() calls it, use it only for models logged by hand."""
    _registry[model._meta.label] = messages


def source_text(text) -> str:
    """The text as written in the code (English), whatever the active language."""
    with override(None):
        return str(text)


def is_personal_model(model) -> bool:
    return bool(getattr(model, "gdpr_sensitive_fields", ()) or getattr(model, "gdpr_str_is_personal", False))


def clean_params(params) -> dict:
    """
    Values of a sentence, ready for the JSON of the row. Only simple values (numbers, ids, addresses,
    choices as text); anything else raises, because a model, a user or a list could carry personal data.
    The value of a secret key and a text that looks like an email address become [REDACTED].
    """
    if not isinstance(params, dict):
        raise TypeError("Log params must be a dict")
    cleaned = {}
    for key, value in params.items():
        if not isinstance(key, str) or not key.isidentifier():
            raise ValueError(f"Log param name {key!r} must be a plain identifier")
        if value is None or isinstance(value, bool | int):
            cleaned[key] = value
        elif isinstance(value, float):
            if not math.isfinite(value):
                raise ValueError(f"Log param {key!r} is not a finite number")
            cleaned[key] = value
        elif isinstance(value, str):
            text = redact_text(value)
            cleaned[key] = REDACTED if _EMAIL.search(text) else text[:PARAM_MAX_LENGTH]
        else:
            raise TypeError(f"Log param {key!r} must be a number or a short text, not {type(value).__name__}")
        if is_secret_name(key):
            cleaned[key] = REDACTED
    return cleaned


def _model(entity):
    try:
        return apps.get_model(entity)
    except (LookupError, ValueError):
        return None


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= NAME_MAX_LENGTH else text[: NAME_MAX_LENGTH - 1] + "…"


def _subject(model, object_id, info) -> str:
    """`«name»`, or `#id` for a record with personal data and for a model that no longer exists."""
    # Senza il modello non si sa se il nome sia di una persona: solo l'id.
    if model is None or is_personal_model(model) or not info:
        return f"#{object_id}" if object_id else ""
    return f"«{_short(info)}»"


def _lower_first(text: str) -> str:
    """«Title» -> «title», but acronyms stay as they are («P.IVA», «PEC», «SDI code»): only in the sentence."""
    if len(text) > 1 and text[0].isupper() and text[1].islower():
        return text[0].lower() + text[1:]
    return text


def _field_labels(model, changes) -> str:
    labels = []
    for change in changes if isinstance(changes, list) else ():
        if not isinstance(change, dict):
            continue
        name, label = change.get("field"), None
        if model is not None and isinstance(name, str):
            try:
                # L'etichetta di oggi nella lingua attiva: quella salvata è nella lingua di chi scriveva.
                label = str(model._meta.get_field(name).verbose_name)
            except FieldDoesNotExist:
                pass
        label = label or change.get("label") or name
        label = _lower_first(label) if isinstance(label, str) else label
        if isinstance(label, str) and label and label not in labels:
            labels.append(label)
    if len(labels) > FIELDS_MAX:
        labels = [*labels[:FIELDS_MAX], "…"]
    return ", ".join(labels)


def _fill(template, values) -> str:
    text = str(template)
    # Un `%` che non sia un segnaposto semplice (es. `%(a)999999999s`) non si formatta mai.
    if len(text) > SENTENCE_MAX_LENGTH or "%" in _PLACEHOLDER.sub("", text):
        return ""
    try:
        return (text % values)[:SENTENCE_MAX_LENGTH]
    except (KeyError, ValueError, TypeError):
        return ""


def _generic(model, log, kind, name, fields) -> str:
    model_name = _lower_first(str(model._meta.verbose_name)) if model is not None else log.entity
    parts = [str(_GENERIC_VERBS[kind]), f"{model_name} {name}".strip()]
    if fields:
        parts.append(fields)
    return " · ".join(parts)


def _record_sentence(log, detail, kind) -> str:
    model = _model(log.entity)
    info = detail.get("info")
    info = info if isinstance(info, str) else ""
    name = _subject(model, log.object_id, info)
    fields = _field_labels(model, detail.get("changes")) if kind == "updated" else ""
    messages = _registry.get(log.entity)
    if messages is not None:
        text = _fill(getattr(messages, kind), {"name": name, "fields": fields})
        # Senza campi non resta un «:» pendente.
        return text.rstrip(" :,;") if kind == "updated" and not fields else text
    return _generic(model, log, kind, name, fields)


def _read_params(params) -> dict:
    # Anche in lettura: una riga scritta altrove o a mano non porta testi lunghi nella frase.
    if not isinstance(params, dict):
        return {}
    values = {}
    for key, value in params.items():
        if isinstance(value, str):
            values[str(key)] = value[:PARAM_MAX_LENGTH]
        elif value is None or isinstance(value, bool | int) or (isinstance(value, float) and math.isfinite(value)):
            values[str(key)] = value
        # Liste, dizionari e altro non entrano mai nella frase: la chiave manca e la riga ripiega.
    return values


def _with_reasons(text, reasons) -> str:
    """The sentence of a refused request plus the labels of its reasons (`· Title, Status`, `· entries: 3`)."""
    parts = []
    for reason in reasons if isinstance(reasons, list) else ():
        if not isinstance(reason, dict):
            continue
        label, count = reason.get("label"), reason.get("count")
        if reason.get("code") == "more":
            label = "…" if parts else ""
        if not isinstance(label, str) or not label.strip():
            continue
        label = _short(label)
        if isinstance(count, int) and not isinstance(count, bool):
            label = f"{label}: {count}"
        if label not in parts:
            parts.append(label)
    if not parts:
        return text
    if len(parts) > FIELDS_MAX:
        parts = [*parts[:FIELDS_MAX], "…"]
    text = f"{text} · {', '.join(parts)}"
    return text if len(text) <= SENTENCE_MAX_LENGTH else text[: SENTENCE_MAX_LENGTH - 1] + "…"


def _compose(log) -> str:
    detail = log.detail if isinstance(log.detail, dict) else {}
    source = detail.get("message")
    if isinstance(source, str) and source:
        text = _fill(gettext(source), _read_params(detail.get("params")))
        return _with_reasons(text, detail.get("reasons")) if text and log.action == "rejected" else text
    kind = _KINDS.get(log.action)
    if kind and log.entity:
        return _record_sentence(log, detail, kind)
    return ""


def _fallback(log) -> str:
    detail = log.detail if isinstance(log.detail, dict) else {}
    info = detail.get("info")
    model = _model(log.entity) if log.entity else None
    if log.entity and (model is None or is_personal_model(model)):
        # Per un modello personale o scomparso info e sintesi possono avere un nome (righe vecchie):
        # solo `Model #id`, e l'azione in coda perché le righe restino distinguibili.
        name = _subject(model, log.object_id, "")
        kind = _KINDS.get(log.action)
        if kind:
            fields = _field_labels(model, detail.get("changes")) if kind == "updated" else ""
            return _generic(model, log, kind, name, fields)
        if model is None and isinstance(info, str) and _PERSONAL_INFO.fullmatch(info):
            base = info
        else:
            label = _lower_first(str(model._meta.verbose_name)) if model is not None else log.entity
            base = f"{label} {name}".strip()
        return " · ".join([base, str(log.action)[:30]] if log.action else [base])
    if isinstance(info, str) and info.strip():
        return info
    lines = str(log.summary or "").splitlines()
    return lines[0] if lines else ""


def describe_row(log) -> str:
    """The sentence of a Log row in the active language; never raises, so a bad row cannot break a list."""
    try:
        text = _compose(log)
    except Exception:
        # Una riga malformata non deve far fallire l'elenco: si ripiega su info o sintesi.
        text = ""
    if text:
        return text
    try:
        return _fallback(log)
    except Exception:
        return ""


# Frasi pronte per le richieste rifiutate (numeri 90-99), da passare a reserved(domain, object_code, number, message=...).
# Valori: method e status della richiesta; mai il percorso né i dati inviati.
REJECTION_MESSAGES = {
    90: _("Request with invalid data (%(method)s, %(status)s)"),
    91: _("Database constraint violated (%(method)s)"),
    92: _("Deletion blocked by related records (%(method)s)"),
    93: _("Access denied (%(method)s, %(status)s)"),
    94: _("Resource not found (%(method)s)"),
    95: _("Request not allowed (%(method)s, %(status)s)"),
    99: _("Unexpected error (%(method)s)"),
}
