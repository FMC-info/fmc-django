"""Days the log rows are kept (L21): the Settings edited by the staff first, then the Django settings."""

from django.apps import apps
from django.db import connection

from fmc_django.common.settings import fmc_setting

# Field of the Settings -> Django setting that applies when the field is empty.
RETENTION_SETTINGS = {
    "log_retention_days": "FMC_LOG_RETENTION_DAYS",
    "log_error_retention_days": "FMC_LOG_ERROR_RETENTION_DAYS",
    "log_system_retention_days": "FMC_LOG_SYSTEM_RETENTION_DAYS",
}


def log_retention_defaults():
    """The durations of the Django settings, by field name; None for system rows kept forever."""
    days = {field: fmc_setting(name) for field, name in RETENTION_SETTINGS.items()}
    system = days["log_system_retention_days"]
    days["log_system_retention_days"] = system if system and system > 0 else None
    return days


def log_retention_days():
    """The durations in force, by field name: the value of the Settings, or the default when it is empty."""
    stored = _stored_days()
    return {field: stored.get(field, default) for field, default in log_retention_defaults().items()}


def _stored_days():
    """The durations filled in the Settings, without the empty ones and those under their minimum."""
    if not apps.is_installed("fmc_django.system.settings"):
        return {}
    from fmc_django.system.settings.models import LOG_RETENTION_MINIMUMS, SINGLETON_PK, AppSettings

    table = AppSettings._meta.db_table
    with connection.cursor() as cursor:
        # L21: the schema is asked, errors are not caught: a failed read must never shorten a duration.
        if table not in connection.introspection.table_names(cursor):
            return {}
        columns = {column.name for column in connection.introspection.get_table_description(cursor, table)}
    if not columns.issuperset(RETENTION_SETTINGS):
        return {}
    row = AppSettings.objects.filter(pk=SINGLETON_PK).values(*RETENTION_SETTINGS).first() or {}
    # L21: a value under the minimum skipped the validators and counts as empty.
    return {field: days for field, days in row.items() if days is not None and days >= LOG_RETENTION_MINIMUMS[field]}
