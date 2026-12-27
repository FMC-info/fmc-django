"""Sends the system emails still in the queue and tries the failed ones again (D14).

To be scheduled every 5 minutes. It exits with 0 also while the mail is down, so the scheduled job is not
reported as broken; it exits with an error only for a bug (a handler or a receiver that fails).
Usage: python manage.py send_outgoing_emails [--dry-run]
"""

from django.core.management.base import BaseCommand, CommandError

from fmc_django.system.mail.delivery import OUTCOMES, count_due, send_due


class Command(BaseCommand):
    help = "Send the queued system emails that are due."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Count the rows without touching them.")

    def handle(self, *args, **options):
        if options["dry_run"]:
            self.stdout.write(f"[dry-run] send_outgoing_emails: {self._text(count_due())}")
            return
        counts, errors = send_due()
        self.stdout.write(f"send_outgoing_emails: {self._text({name: counts[name] for name in OUTCOMES})}")
        if errors:
            raise CommandError(f"{errors} email(s) failed for a bug of the site, not of the mail: see the messages.")

    @staticmethod
    def _text(counts):
        return ", ".join(f"{name}={value}" for name, value in counts.items())
