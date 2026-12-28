"""Deletes the log rows past their retention (L21).

Each duration is the one of the Settings (fmc_django.system.settings), or the Django setting when
the field is empty (see `system.log.retention`):

- I: log_retention_days, else FMC_LOG_RETENTION_DAYS (default 365);
- W, E, S, F: log_error_retention_days, else FMC_LOG_ERROR_RETENTION_DAYS (default 730);
- rows of FMC_LOG_SYSTEM_DOMAIN (default SYS), of any severity: log_system_retention_days, else
  FMC_LOG_SYSTEM_RETENTION_DAYS (default 1825, five years; 0, None or a negative value keeps them forever).

With FMC_LOG_CLEANUP_CODE set, one summary row (action bulk) with the counts and, in `days`, the
durations used; the count of the system rows is in it only when some were deleted. A wrong code stops the command before anything is deleted,
also with --dry-run.
Usage: python manage.py cleanup_old_logs [--dry-run]
"""

from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from fmc_django.common.settings import fmc_setting
from fmc_django.system.log.codes import setting_code
from fmc_django.system.log.context import log_context
from fmc_django.system.log.models import Log, Severity
from fmc_django.system.log.retention import log_retention_days
from fmc_django.system.log.writing import log_event

# Frase della riga di riepilogo: i conteggi sono i params.
MESSAGE = _("Old log rows deleted: %(info)s information, %(warnings_and_errors)s warnings and errors")
# L24: a second sentence, not a changed one: the rows already written keep their translation.
SYSTEM_MESSAGE = _(
    "Old log rows deleted: %(info)s information, %(warnings_and_errors)s warnings and errors, %(system)s system rows"
)
_INFO_ROWS = _("Information rows")
_WARNING_ROWS = _("Warnings and errors")
_SYSTEM_ROWS = _("System rows")
# L29: the keys of `data` in the summary row, with the three durations nested in `days`.
DATA_LABELS = {
    "info": _INFO_ROWS,
    "warnings_and_errors": _WARNING_ROWS,
    "system": _SYSTEM_ROWS,
    "days": _("Retention in days"),
    "days.log_retention_days": _INFO_ROWS,
    "days.log_error_retention_days": _WARNING_ROWS,
    "days.log_system_retention_days": _SYSTEM_ROWS,
}


class Command(BaseCommand):
    help = "Delete log rows older than their retention, system rows included."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Count the rows without deleting them.")

    def handle(self, *args, **options):
        # Prima di cancellare: con un codice sbagliato la riga di riepilogo fallirebbe a righe già tolte.
        try:
            code = setting_code("FMC_LOG_CLEANUP_CODE", MESSAGE)
        except ValueError as error:
            raise CommandError(str(error)) from error
        now = timezone.now()
        system_domain = fmc_setting("FMC_LOG_SYSTEM_DOMAIN")
        rows = Log.objects.exclude(domain=system_domain)
        days = log_retention_days()
        info_limit = now - timedelta(days=days["log_retention_days"])
        error_limit = now - timedelta(days=days["log_error_retention_days"])
        system_days = days["log_system_retention_days"]
        system_rows = Log.objects.none()
        if system_days:  # None means kept forever.
            system_rows = Log.objects.filter(domain=system_domain, created_at__lt=now - timedelta(days=system_days))
        groups = {
            "info": rows.filter(severity=Severity.INFO, created_at__lt=info_limit),
            "warnings_and_errors": rows.exclude(severity=Severity.INFO).filter(created_at__lt=error_limit),
            "system": system_rows,
        }
        if options["dry_run"]:
            counts = {name: queryset.count() for name, queryset in groups.items()}
            self.stdout.write(f"[dry-run] cleanup_old_logs would delete: {self._text(counts)}")
            return
        counts = {name: queryset.delete()[0] for name, queryset in groups.items()}
        self.stdout.write(self.style.SUCCESS(f"cleanup_old_logs deleted: {self._text(counts)}"))
        if code:
            if counts["system"]:
                code = code._replace(message=SYSTEM_MESSAGE)
            else:
                del counts["system"]
            with log_context(command="cleanup_old_logs"):
                log_event(
                    code,
                    "bulk",
                    entity=Log._meta.label,
                    info=self._text(counts),
                    data={**counts, "days": days},
                    params=counts,
                    data_labels=DATA_LABELS,
                )

    @staticmethod
    def _text(counts):
        return ", ".join(f"{name}={value}" for name, value in counts.items())
