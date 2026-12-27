"""Names of the records of the log rows, read when the log is shown and never saved (L10, L31).

page_names() takes a whole page and runs one query per model in it, never one per row, for the records of
the rows (record_names()) and for those their foreign keys point to, in the changes and in the copy of a
record (create, delete). A foreign key that holds personal data or a secret gets no name; a record that no
longer exists, or without a name, is `#id` (display_name()). The names of the records of the rows:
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

from django.core.exceptions import FieldDoesNotExist
from django.db import connections, models, transaction
from django.db.backends.base.operations import BaseDatabaseOperations

from .messages import is_personal_model, model_of, saved_name, short_name
from .redaction import REDACTED, is_automatic_field, redact_text
from .writing import is_hidden_field

logger = logging.getLogger(__name__)

# L10: private-use character, never in real data; in a rebuilt name it means __str__ read a redacted field.
_MARKER = "\ue000"
# L10: the marker as it is, as repr(), a URL or bytes write it, and the text of a redacted value.
_UNUSABLE = (_MARKER, "\\ue000", "%ee%80%80", "\\xee\\x80\\x80", REDACTED.lower())
_INTEGER = re.compile(r"-?[0-9]+")
# The actions whose `data` is the copy of a record: only there a key is a field of the model.
DATA_COPY_ACTIONS = ("create", "delete")
# (model, message) already sent to the console: once per process.
_warned: set = set()


class _BlockedQueryError(Exception):
    pass


def record_names(logs) -> dict:
    """{pk of the row: the name of its record, or None} for a page of rows; it never raises."""
    return page_names(logs)[0]


def page_names(logs) -> tuple[dict, dict]:
    """
    (record_names() of the page, {(model, attname, key): name} of the records its foreign keys point to),
    with one query per model for the two together; it never raises.
    """
    names, rows_of, wanted = {}, {}, {}
    for log in logs:
        names[log.pk] = None
        model = model_of(log.entity) if log.entity else None
        if model is None:
            continue
        try:
            for field, value in _references(model, log):
                key = _reference_key(field, value)
                if key is not None:
                    wanted.setdefault((field.related_model, field.target_field.attname), set()).add(key)
        except Exception:
            pass  # L31: a malformed value has no name, the row keeps the rest.
        try:
            if log.action == "delete":
                names[log.pk] = _deleted_name(model, log)
                continue
            names[log.pk] = saved_name(model, log)
            key = _key(model._meta.pk, log.object_id)
            if key is not None:
                target = (model, model._meta.pk.attname)
                wanted.setdefault(target, set()).add(key)
                rows_of.setdefault((*target, key), []).append(log.pk)
        except Exception:
            # L31: a malformed row has no name, it never takes the page down.
            continue
    found = {}
    for (model, attname), keys in wanted.items():
        try:
            for key, name in _live_names(model, attname, list(keys)).items():
                found[model, attname, key] = name
        except Exception as error:
            _warn(model, "Log page: the records of %s have no name (%s)", type(error).__name__)
    for target, rows in rows_of.items():
        if target in found:
            names.update(dict.fromkeys(rows, found[target]))
    return names, found


def reference(model, name):
    """The foreign key `name` of `model` whose values may be shown with a name, None otherwise."""
    if model is None or not isinstance(name, str) or is_automatic_field(name):
        return None
    try:
        field = model._meta.get_field(name)
    except FieldDoesNotExist:
        return None
    # many_to_one and one_to_one only: a many-to-many holds a list, a generic key has no single model.
    if not (field.concrete and (field.many_to_one or field.one_to_one)) or field.remote_field.parent_link:
        return None
    # L10: never for personal data or a secret, also when the field became one after the row.
    if is_hidden_field(model, field) or field.attname in getattr(model, "gdpr_sensitive_fields", ()):
        return None
    return field


def display_name(field, value, found) -> str | None:
    """Name of the record a saved `value` of reference() points to, `#id` without one, None if it is no key."""
    key = _reference_key(field, value)
    if key is None:
        return None
    return found.get((field.related_model, field.target_field.attname, key)) or f"#{value}"


def _reference_key(field, value):
    # A hand-written change may hold a text, a list or a redacted value: those are no keys.
    if isinstance(value, bool) or not isinstance(value, int | str) or value == REDACTED:
        return None
    return _key(field.target_field, str(value))


def _references(model, log):
    """(field, saved value) of every foreign key in the changes and in the copy of a row."""
    detail = log.detail if isinstance(log.detail, dict) else {}
    changes, data = detail.get("changes"), detail.get("data")
    for change in changes if isinstance(changes, list) else ():
        if isinstance(change, dict):
            field = reference(model, change.get("field"))
            if field is not None:
                yield field, change.get("old")
                yield field, change.get("new")
    if log.action in DATA_COPY_ACTIONS and isinstance(data, dict):
        for name, value in data.items():
            field = reference(model, name)
            if field is not None:
                yield field, value


def _warn(model, message, *args):
    # L10: only names of models and of error classes reach the console, never data.
    if (model, message) not in _warned:
        _warned.add((model, message))
        logger.warning(message, model._meta.label, *args)


def _key(field, object_id):
    """A saved id as a value of the column `field` (a primary key or the target of a foreign key), or None."""
    if not object_id or "\x00" in object_id:
        return None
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


def _read(model, attname, keys, related):
    """The records with those ids, one query; None when it fails, leaving the transaction usable."""
    try:
        queryset = model._base_manager.all()
        if related:
            queryset = queryset.select_related(*((related,) if isinstance(related, str) else related))
        # D39: inside a transaction PostgreSQL stays usable after a failed query only with a savepoint.
        in_transaction = connections[queryset.db].in_atomic_block
        with transaction.atomic(using=queryset.db) if in_transaction else nullcontext():
            return list(queryset.filter(**{f"{attname}__in": keys}))
    except Exception as error:
        _warn(model, "Log page: reading %s failed (%s), check log_name_related and the table", type(error).__name__)
        return None


def _live_names(model, attname, keys) -> dict:
    """{value of `attname`: name} of the records that still exist and have a name."""
    related = getattr(model, "log_name_related", ())
    records = _read(model, attname, keys, related)
    if records is None and related:
        # L31: a wrong declaration must not take away the names that do not need it.
        records = _read(model, attname, keys, ())
    names = {}
    for record in records or ():
        name, queried = _without_queries(lambda record=record: str(record))
        if queried:
            _warn(model, "Log page: %s.__str__ reads the database, declare its relations in log_name_related")
        name = _clean(name)
        if name:
            names[getattr(record, attname)] = name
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
