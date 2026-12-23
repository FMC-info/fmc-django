"""Readable sentence of a log row, composed when the row is read, in the language of the request (L08, L24).

The saved rows stay as they are (summary, search, model): the sentence is never stored, only what
it needs. Three sources, in this order:
- an own code with a message (`LogCode(..., message=_("..."))`): the English text is saved in
  `detail["message"]`, the values in `detail["params"]`; at reading the text is translated and the
  values are put in it, and `%(record)s` is the record of the row unless a param has that name. The
  sentence of a refused request (action rejected) then names the record of the row (numbers 90-95) and
  what `detail["reasons"]` say: the labels of the fields, or of the linked tables with their count;
- a row of a table with action create, update (also m2m_*) or delete (the kind comes from the action,
  never from the code number: copied rows have other numbers): the three sentences of `LogMessages` given to
  `track_model()` (found again by table, so also the rows written before the sentences existed) or,
  without them, a generic form without gender: `Edit · service «X» · title`;
- anything else, or a row that cannot be composed: `detail["info"]`, then the first line of the summary
  (for a model with personal data or a model that no longer exists, `Model #id` and the action: old
  rows may carry a name).
Only simple `%(name)s` / `%(name)d` placeholders are formatted, and the sentence is cut at 1,000 characters.

Names (L10, L28, L31): this module runs no query. The name of the record comes from the caller
(`names.record_names()`, which reads it when the log is shown) and is `«name»`, or `#id` without one; a
deletion with a name shows the id too, `«Rossi 2026» (#128)`. Called without a name, describe_row() uses
the one saved in the row, only for models without `gdpr_sensitive_fields` and `gdpr_str_is_personal`;
for those and for a model that no longer exists it says `#id`, and the saved info is shown only if it
already has the form `Model #id`. Values of fields and copies of records never enter the sentence, only
the labels of the changed fields, without the automatic ones.
"""

import math
import re
from dataclasses import dataclass

from django.apps import apps
from django.core.exceptions import FieldDoesNotExist
from django.utils.translation import gettext, override, pgettext_lazy
from django.utils.translation import gettext_lazy as _

from .redaction import REDACTED, is_automatic_field, is_secret_name, redact_text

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
# L32: the refused requests that name their record; 99 is a server error.
_REFUSED_NUMBERS = frozenset({"90", "91", "92", "93", "94", "95"})
# L31: describe_row() without a name is not "no name": it uses the one saved in the row.
_UNREAD = object()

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


def model_of(entity):
    """The model of `entity` ("app_label.Model"), None when there is none any more."""
    try:
        return apps.get_model(entity)
    except (LookupError, ValueError, AttributeError):
        return None


def short_name(text: str) -> str:
    """A name on one line, at most NAME_MAX_LENGTH characters."""
    text = " ".join(text.split())
    return text if len(text) <= NAME_MAX_LENGTH else text[: NAME_MAX_LENGTH - 1] + "…"


def field_label(model, name) -> str | None:
    """verbose_name of a field of the model in the active language; None when the model has no such field."""
    if model is None or not isinstance(name, str):
        return None
    try:
        # L29: a reverse relation exists but has no verbose_name.
        return str(model._meta.get_field(name).verbose_name)
    except (FieldDoesNotExist, AttributeError):
        return None


def saved_name(model, log) -> str | None:
    """The name written in the row of a record, only for a model without personal data that still exists."""
    # L10: without the model the name may be a person's; outside the rows of a record info is not a name.
    if model is None or is_personal_model(model) or log.action not in _KINDS:
        return None
    detail = log.detail if isinstance(log.detail, dict) else {}
    info = detail.get("info")
    # L31: `Model #id` is not a name, a deletion would show the id twice.
    if not isinstance(info, str) or info.strip() in ("", f"{model.__name__} #{log.object_id}"):
        return None
    return short_name(info)


def _subject(log, name) -> str:
    """`«name»`, or `#id` without one; a deletion with a name shows the id too (L31)."""
    identifier = f"#{log.object_id}" if log.object_id else ""
    if not isinstance(name, str) or not name.strip():
        return identifier
    text = f"«{short_name(name)}»"
    return f"{text} ({identifier})" if identifier and log.action == "delete" else text


def _lower_first(text: str) -> str:
    """«Title» -> «title», but acronyms stay as they are («P.IVA», «PEC», «SDI code»): only in the sentence."""
    if len(text) > 1 and text[0].isupper() and text[1].islower():
        return text[0].lower() + text[1:]
    return text


def _field_labels(model, changes) -> str:
    labels = []
    for change in changes if isinstance(changes, list) else ():
        if not isinstance(change, dict) or is_automatic_field(change.get("field")):
            continue
        name = change.get("field")
        # L'etichetta di oggi nella lingua attiva: quella salvata è nella lingua di chi scriveva.
        label = field_label(model, name) or change.get("label") or name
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


def _model_label(model, entity) -> str:
    return _lower_first(str(model._meta.verbose_name)) if model is not None else entity


def _generic(model, log, kind, subject, fields) -> str:
    parts = [str(_GENERIC_VERBS[kind]), f"{_model_label(model, log.entity)} {subject}".strip()]
    if fields:
        parts.append(fields)
    return " · ".join(parts)


def _record_sentence(log, detail, kind, name) -> str:
    model = model_of(log.entity)
    subject = _subject(log, name)
    fields = _field_labels(model, detail.get("changes")) if kind == "updated" else ""
    messages = _registry.get(log.entity)
    if messages is not None:
        text = _fill(getattr(messages, kind), {"name": subject, "fields": fields})
        # Senza campi non resta un «:» pendente.
        return text.rstrip(" :,;") if kind == "updated" and not fields else text
    return _generic(model, log, kind, subject, fields)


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


def _reason_labels(reasons) -> list[str]:
    """The labels of the reasons of a refused request (`Title`, `Status`, `entries: 3`)."""
    parts = []
    for reason in reasons if isinstance(reasons, list) else ():
        if not isinstance(reason, dict):
            continue
        label, count = reason.get("label"), reason.get("count")
        if reason.get("code") == "more":
            label = "…" if parts else ""
        if not isinstance(label, str) or not label.strip():
            continue
        label = short_name(label)
        if isinstance(count, int) and not isinstance(count, bool):
            label = f"{label}: {count}"
        if label not in parts:
            parts.append(label)
    if len(parts) > FIELDS_MAX:
        parts = [*parts[:FIELDS_MAX], "…"]
    return parts


def _refused(log, detail, name, text, source) -> str:
    """The sentence of a refused request, then its record and its reasons (`· folder «X» · entries: 3`)."""
    parts = [text]
    if log.entity and log.object_id and log.code[5:7] in _REFUSED_NUMBERS and "%(record)s" not in source:
        parts.append(f"{_model_label(model_of(log.entity), log.entity)} {_subject(log, name)}")
    reasons = _reason_labels(detail.get("reasons"))
    if reasons:
        parts.append(", ".join(reasons))
    sentence = " · ".join(parts)
    return sentence if len(sentence) <= SENTENCE_MAX_LENGTH else sentence[: SENTENCE_MAX_LENGTH - 1] + "…"


def _compose(log, name) -> str:
    detail = log.detail if isinstance(log.detail, dict) else {}
    source = detail.get("message")
    if isinstance(source, str) and source:
        params = detail.get("params")
        values = _read_params(params)
        subject = _subject(log, name)
        # L29: a param of the project with the same name wins over the record of the row.
        if subject and not (isinstance(params, dict) and "record" in params):
            values["record"] = subject
        text = _fill(gettext(source), values)
        return _refused(log, detail, name, text, source) if text and log.action == "rejected" else text
    kind = _KINDS.get(log.action)
    if kind and log.entity:
        return _record_sentence(log, detail, kind, name)
    return ""


def _fallback(log, name) -> str:
    detail = log.detail if isinstance(log.detail, dict) else {}
    info = detail.get("info")
    model = model_of(log.entity) if log.entity else None
    if log.entity and (model is None or is_personal_model(model)):
        # Per un modello personale o scomparso info e sintesi possono avere un nome (righe vecchie):
        # solo il nome letto o `#id`, e l'azione in coda perché le righe restino distinguibili.
        subject = _subject(log, name)
        kind = _KINDS.get(log.action)
        if kind:
            fields = _field_labels(model, detail.get("changes")) if kind == "updated" else ""
            return _generic(model, log, kind, subject, fields)
        if model is None and isinstance(info, str) and _PERSONAL_INFO.fullmatch(info):
            base = info
        else:
            base = f"{_model_label(model, log.entity)} {subject}".strip()
        return " · ".join([base, str(log.action)[:30]] if log.action else [base])
    if isinstance(info, str) and info.strip():
        return info
    lines = str(log.summary or "").splitlines()
    return lines[0] if lines else ""


def describe_row(log, name=_UNREAD) -> str:
    """The sentence of a Log row in the active language; never raises, so a bad row cannot break a list.

    `name` is the record's name from names.record_names(), None when it has none; without the argument the
    name saved in the row is used, when it may be shown.
    """
    if name is _UNREAD:
        try:
            name = saved_name(model_of(log.entity), log)
        except Exception:
            name = None
    try:
        text = _compose(log, name)
    except Exception:
        # Una riga malformata non deve far fallire l'elenco: si ripiega su info o sintesi.
        text = ""
    if text:
        return text
    try:
        return _fallback(log, name)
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
