"""Names of the records of the log rows, read when the log is shown and never saved (L10, L31).

record_names() takes a whole page and runs one query per model in it, never one per row:
- a row of any action but delete: str() of the current record, also for a model with personal data;
- a deletion never looks at the record with the same id. A model without personal data keeps the saved
  name; for one with `gdpr_sensitive_fields` str() runs on the record rebuilt from the copy of the row,
  and there is no name when it used a redacted or missing field; with `gdpr_str_is_personal`, never a name;
- without a record or a name, a model without personal data keeps the saved name.

str() runs with every database connection blocked. A __str__ that reads a relation the model does not
declare (`log_name_related = ("customer",)`, given to select_related) gives no name instead of one query
per row, and one warning per model in the console.
"""

import logging
import re
from contextlib import ExitStack, nullcontext

from django.db import connections, models, transaction
from django.db.backends.base.operations import BaseDatabaseOperations

from .messages import is_personal_model, model_of, saved_name, short_name
from .redaction import REDACTED, redact_text
from .writing import is_hidden_field

logger = logging.getLogger(__name__)

# L10: private-use character, never in real data; in a rebuilt name it means __str__ read a redacted field.
_MARKER = "\ue000"
# L10: the marker as it is, as repr(), a URL or bytes write it, and the text of a redacted value.
_UNUSABLE = (_MARKER, "\\ue000", "%ee%80%80", "\\xee\\x80\\x80", REDACTED.lower())
_INTEGER = re.compile(r"-?[0-9]+")
# (model, message) already sent to the console: once per process.
_warned: set = set()


class _BlockedQueryError(Exception):
    pass


def record_names(logs) -> dict:
    """{pk of the row: the name of its record, or None} for a page of rows; it never raises."""
    names, wanted = {}, {}
    for log in logs:
        names[log.pk] = None
        try:
            model = model_of(log.entity)
            if model is None:
                continue
            if log.action == "delete":
                names[log.pk] = _deleted_name(model, log)
                continue
            names[log.pk] = saved_name(model, log)
            key = _key(model, log.object_id)
            if key is not None:
                wanted.setdefault(model, {}).setdefault(key, []).append(log.pk)
        except Exception:
            # L31: a malformed row has no name, it never takes the page down.
            continue
    for model, rows_of_key in wanted.items():
        try:
            for key, name in _live_names(model, list(rows_of_key)).items():
                for pk in rows_of_key.get(key, ()):
                    names[pk] = name
        except Exception as error:
            _warn(model, "Log page: the records of %s have no name (%s)", type(error).__name__)
    return names


def _warn(model, message, *args):
    # L10: only names of models and of error classes reach the console, never data.
    if (model, message) not in _warned:
        _warned.add((model, message))
        logger.warning(message, model._meta.label, *args)


def _key(model, object_id):
    """The id of a row as a value of the primary key, None when it cannot be one."""
    if not object_id or "\x00" in object_id:
        return None
    field = model._meta.pk
    while field.is_relation:  # L31: multi-table inheritance, the key is the one of the parent
        field = field.target_field
    try:
        if isinstance(field, models.IntegerField):
            ranges = BaseDatabaseOperations.integer_field_ranges
            low, high = ranges.get(field.get_internal_type(), ranges["BigIntegerField"])
            # L31: a number outside the column would fail the query of the whole page.
            return int(object_id) if _INTEGER.fullmatch(object_id) and low <= int(object_id) <= high else None
        return field.to_python(object_id)
    except Exception:
        return None


def _read(model, keys, related):
    """The records with those ids, one query; None when it fails, leaving the transaction usable."""
    try:
        queryset = model._base_manager.all()
        if related:
            queryset = queryset.select_related(*((related,) if isinstance(related, str) else related))
        # D39: inside a transaction PostgreSQL stays usable after a failed query only with a savepoint.
        in_transaction = connections[queryset.db].in_atomic_block
        with transaction.atomic(using=queryset.db) if in_transaction else nullcontext():
            return list(queryset.filter(pk__in=keys))
    except Exception as error:
        _warn(model, "Log page: reading %s failed (%s), check log_name_related and the table", type(error).__name__)
        return None


def _live_names(model, keys) -> dict:
    """{id: name} of the records that still exist and have a name."""
    related = getattr(model, "log_name_related", ())
    records = _read(model, keys, related)
    if records is None and related:
        # L31: a wrong declaration must not take away the names that do not need it.
        records = _read(model, keys, ())
    names = {}
    for record in records or ():
        name, queried = _without_queries(lambda record=record: str(record))
        if queried:
            _warn(model, "Log page: %s.__str__ reads the database, declare its relations in log_name_related")
        name = _clean(name)
        if name:
            names[record.pk] = name
    return names


def _deleted_name(model, log) -> str | None:
    if not is_personal_model(model):
        return saved_name(model, log)
    detail = log.detail if isinstance(log.detail, dict) else {}
    data = detail.get("data")
    if getattr(model, "gdpr_str_is_personal", False) or not isinstance(data, dict):
        return None
    fields = model._meta.concrete_fields

    def rebuilt_name():
        # L31: built like a record read from the database and never saved, only to call __str__.
        values = [_copied(model, field, data) for field in fields]
        return str(model.from_db(model._base_manager.db, [field.attname for field in fields], values))

    name, _queried = _without_queries(rebuilt_name)
    if not isinstance(name, str) or any(mark in name.lower() for mark in _UNUSABLE):
        return None
    return _clean(name)


def _copied(model, field, data):
    """The value of a field in the copy of a deleted record; the marker when the copy cannot give it."""
    # L10: redacted also when the field became personal after the deletion.
    if field.name not in data or is_hidden_field(model, field):
        return _MARKER
    value = data[field.name]
    if value is None:
        return None
    if isinstance(value, str) and REDACTED in value:
        return _MARKER
    try:
        return field.to_python(value)
    except Exception:
        return _MARKER


def _without_queries(call):
    """(result of `call`, or None when it fails or queries; whether it tried to query the database)."""
    attempted = []

    def refuse(execute, sql, params, many, context):
        attempted.append(True)
        raise _BlockedQueryError

    try:
        with ExitStack() as stack:
            for alias in connections:
                stack.enter_context(connections[alias].execute_wrapper(refuse))
            result = call()
    except Exception:
        # L10: the text of the error may hold personal data, it goes nowhere.
        result = None
    # L31: a __str__ that swallows the refused query would give half a name.
    return (None if attempted else result), bool(attempted)


def _clean(name) -> str | None:
    if not isinstance(name, str) or not name.strip():
        return None
    return short_name(redact_text(name))
