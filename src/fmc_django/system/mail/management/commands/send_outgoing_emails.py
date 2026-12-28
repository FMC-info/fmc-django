"""Sends the system emails still in the queue and tries the failed ones again (D14).

To be scheduled every 5 minutes. It exits with 0 also while the mail is down, so the scheduled job is not
reported as broken; it exits with an error, which names the types, only for a bug (a handler or a receiver
that fails, a missing file of an email).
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
        counts, bugs = send_due()
        self.stdout.write(f"send_outgoing_emails: {self._text({name: counts[name] for name in OUTCOMES})}")
        if bugs:
            raise CommandError(
                f"{len(bugs)} email(s) failed for a bug of the site, not of the mail "
                f"({', '.join(sorted(set(bugs)))}): see the messages."
            )

    @staticmethod
    def _text(counts):
        return ", ".join(f"{name}={value}" for name, value in counts.items())
