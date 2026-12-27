"""System checks of the outgoing email queue.

`fmc_mail.E001`: EMAIL_RETRY_HOURS is not a whole number of at least 1.
`fmc_mail.W001`: rows wait with a kind that no handler is registered for (tag `database`).
`fmc_mail.W002`: EMAIL_TIMEOUT is empty, or not shorter than the time a row belongs to who sends it.
"""

from django.conf import settings
from django.core.checks import Error, Tags, Warning, register

from fmc_django.common.settings import fmc_setting

from .delivery import CLAIM_TIME
from .registry import registered_kinds


@register()
def check_retry_hours(app_configs, **kwargs):
    hours = fmc_setting("EMAIL_RETRY_HOURS")
    if isinstance(hours, int) and hours >= 1:
        return []
    return [
        Error(
            "EMAIL_RETRY_HOURS must be a whole number of at least 1.",
            hint="Read it with cast=int; the default is 24.",
            id="fmc_mail.E001",
        )
    ]


@register()
def check_email_timeout(app_configs, **kwargs):
    """W002: a sending that hangs blocks the command, and past the claim another process sends it again."""
    timeout = getattr(settings, "EMAIL_TIMEOUT", None)
    claim = int(CLAIM_TIME.total_seconds())
    if isinstance(timeout, int | float) and 0 < timeout < claim:
        return []
    return [
        Warning(
            f"EMAIL_TIMEOUT must be a number of seconds between 1 and {claim - 1}.",
            hint="Django has no timeout by default: set for example EMAIL_TIMEOUT = 30.",
            id="fmc_mail.W002",
        )
    ]


@register(Tags.database)
def check_unknown_kinds(app_configs, databases=None, **kwargs):
    """W001: a kind renamed or no longer registered leaves rows that can only fail."""
    if not databases:
        return []
    from django.db import connections

    from .models import OutgoingEmail

    warnings = []
    for alias in databases:
        # `migrate` runs the checks before the table exists.
        if OutgoingEmail._meta.db_table not in connections[alias].introspection.table_names():
            continue
        waiting = OutgoingEmail.objects.using(alias).filter(failed_at__isnull=True)
        unknown = sorted(set(waiting.values_list("kind", flat=True).distinct()) - registered_kinds())
        if unknown:
            warnings.append(
                Warning(
                    f"Emails wait in the queue with a kind that no handler is registered for: {', '.join(unknown)}.",
                    hint="Register the kind with register_email() in AppConfig.ready(), or delete the rows.",
                    id="fmc_mail.W001",
                )
            )
    return warnings
