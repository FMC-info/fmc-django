"""Deletes the log rows past their retention (L21).

- I: FMC_LOG_RETENTION_DAYS (default 365);
- W, E, S, F: FMC_LOG_ERROR_RETENTION_DAYS (default 730);
- rows of FMC_LOG_SYSTEM_DOMAIN (default SYS): never.

With FMC_LOG_CLEANUP_CODE set, one summary row with the counts (action bulk).
Usage: python manage.py cleanup_old_logs [--dry-run]
"""

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from fmc_django.common.settings import fmc_setting
from fmc_django.system.log.codes import LogCode
from fmc_django.system.log.models import Log, Severity
from fmc_django.system.log.writing import log_event

# Frase della riga di riepilogo: i conteggi sono i params.
MESSAGE = _("Old log rows deleted: %(info)s information, %(warnings_and_errors)s warnings and errors")


class Command(BaseCommand):
    help = "Delete log rows older than their retention. System rows are never deleted."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Count the rows without deleting them.")

    def handle(self, *args, **options):
        now = timezone.now()
        rows = Log.objects.exclude(domain=fmc_setting("FMC_LOG_SYSTEM_DOMAIN"))
        info_limit = now - timedelta(days=fmc_setting("FMC_LOG_RETENTION_DAYS"))
        error_limit = now - timedelta(days=fmc_setting("FMC_LOG_ERROR_RETENTION_DAYS"))
        groups = {
            "info": rows.filter(severity=Severity.INFO, created_at__lt=info_limit),
            "warnings_and_errors": rows.exclude(severity=Severity.INFO).filter(created_at__lt=error_limit),
        }
        if options["dry_run"]:
            counts = {name: queryset.count() for name, queryset in groups.items()}
            self.stdout.write(f"[dry-run] cleanup_old_logs would delete: {self._text(counts)}")
            return
        counts = {name: queryset.delete()[0] for name, queryset in groups.items()}
        self.stdout.write(self.style.SUCCESS(f"cleanup_old_logs deleted: {self._text(counts)}"))
        code = fmc_setting("FMC_LOG_CLEANUP_CODE")
        if code:
            log_event(
                LogCode.parse(code, MESSAGE),
                "bulk",
                entity=Log._meta.label,
                info=self._text(counts),
                data=counts,
                params=counts,
            )

    @staticmethod
    def _text(counts):
        return ", ".join(f"{name}={value}" for name, value in counts.items())
