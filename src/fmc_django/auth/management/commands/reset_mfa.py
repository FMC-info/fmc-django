"""Remove the second factor of one user from the command line (AU02).

For the case the API cannot cover: the only superuser lost app, passkeys and backup codes, and
nobody above them can unlock the account (AU06). Usage: `python manage.py reset_mfa <login>`.
It sends the `mfa_reset` signal with `actor=None`, so the project writes its log row.
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from fmc_django.auth import mfa, signals
from fmc_django.auth.login_field import email_login
from fmc_django.system.log.context import log_context


class Command(BaseCommand):
    help = "Remove authenticator app, passkeys and backup codes of a user."

    def add_arguments(self, parser):
        parser.add_argument("login", help="Value of the login field of the user (the email or the username).")

    def handle(self, *args, **options):
        user_model = get_user_model()
        # Neither the email (AU07) nor the username tells capitals apart; the username is searched in NFKC form.
        login = options["login"]
        if not email_login():
            login = user_model.normalize_username(login)
        user = user_model.objects.filter(**{f"{user_model.USERNAME_FIELD}__iexact": login}).first()
        if user is None:
            raise CommandError("No user with that login.")
        # Sblocco e riga del log insieme (L01): se il log fallisce, i metodi restano.
        with log_context(command="reset_mfa"), transaction.atomic():
            removed = mfa.remove_all(user)
            signals.mfa_reset.send(type(self), request=None, actor=None, user=user, removed=removed)
        self.stdout.write(f"Second factor removed: {removed} rows.")
