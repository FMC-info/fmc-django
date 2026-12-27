"""Password provvisoria data dallo staff e cambio obbligato al primo accesso (AU06, D23).

Per chi non ha l'email (o come ultima risorsa per chi ce l'ha) lo staff genera una password casuale,
mostrata una volta sola da chi chiama, mai scritta nel log, nei messaggi o nelle email: nel database
resta solo il suo hash, come per ogni password. Finché l'utente non la cambia, `PasswordChangeRequired`
dice al middleware di bloccare tutto il resto; dopo `PASSWORD_RESET_TIMEOUT` l'accesso con quella
password è rifiutato con il messaggio generico.

Indice: `generate_temporary_password`, `issue_temporary_password` (con gerarchia, conferma e log),
`set_temporary_password` (senza controlli, per un utente appena creato), `requires_password_change`,
`temporary_password_expired`, `clear_password_change`.
"""

import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import get_default_password_validators, validate_password
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import NotFound, PermissionDenied

from fmc_django.common.exceptions import ConfirmationRequired

from . import signals
from .hierarchy import can_manage, is_self
from .models import PasswordChangeRequired

# Senza i caratteri che si confondono a occhio o a voce (0 e O, 1, l e I): la password si detta.
LOWER = "abcdefghijkmnpqrstuvwxyz"
UPPER = "ABCDEFGHJKLMNPQRSTUVWXYZ"
DIGITS = "23456789"
ALPHABET = LOWER + UPPER + DIGITS
# AU14: four groups of four, 16 random characters (about 90 bits); more groups when a validator asks.
GROUPS, GROUP_LENGTH = 4, 4
# D23: one of the characters of SpecialCharactersPasswordValidator ("-" is not), easy to dictate.
SEPARATOR = "."
ATTEMPTS = 20

NOT_STAFF = _("Only the staff can give a temporary password.")
ON_ONESELF = _("You cannot give yourself a temporary password: use the password change.")
ON_SUPERUSER = _("Only a superuser can give a temporary password to a superuser.")
HAS_EMAIL = _("This user has an email and can recover the password alone: confirm to give a temporary password anyway.")


def _groups():
    """How many groups reach the longest `min_length` of the active validators, never fewer than GROUPS."""
    # Duck typing: a validator of the project with its own `min_length` counts too.
    lengths = [getattr(v, "min_length", None) or 0 for v in get_default_password_validators()]
    minimum = max((length for length in lengths if isinstance(length, int)), default=0)
    # Each group adds its characters and one separator, except the first.
    return max(GROUPS, -(-(minimum + 1) // (GROUP_LENGTH + 1)))


def generate_temporary_password(user=None):
    """A random password accepted by AUTH_PASSWORD_VALIDATORS, with lower and upper case letters and digits."""
    rng = secrets.SystemRandom()
    groups = _groups()
    for _attempt in range(ATTEMPTS):
        chars = [secrets.choice(LOWER), secrets.choice(UPPER), secrets.choice(DIGITS)]
        chars += [secrets.choice(ALPHABET) for _ in range(groups * GROUP_LENGTH - len(chars))]
        rng.shuffle(chars)
        password = SEPARATOR.join("".join(chars[i : i + GROUP_LENGTH]) for i in range(0, len(chars), GROUP_LENGTH))
        try:
            validate_password(password, user)
        except ValidationError as exc:
            reasons = " ".join(exc.messages)
            continue
        return password
    raise ImproperlyConfigured(
        f"AUTH_PASSWORD_VALIDATORS refused every temporary password in {ATTEMPTS} attempts "
        f"({groups * GROUP_LENGTH} letters and digits in {groups} groups separated by "
        f'"{SEPARATOR}"). Last refusal: {reasons}'
    )


def set_temporary_password(user):
    """Give `user` a new temporary password and require the change; no check. Returns the password.

    For a user just created by the staff, inside the transaction of the creation. The open sessions of
    the user stop working: Django ties them to the hash of the password.
    """
    password = generate_temporary_password(user)
    user.set_password(password)
    user.save(update_fields=["password"])
    PasswordChangeRequired.objects.update_or_create(user=user, defaults={"created_at": timezone.now()})
    return password


def issue_temporary_password(actor, user, confirmed=False, request=None):
    """The staff gives `user` a temporary password: returns it, to be shown once and never stored.

    Hierarchy (AU06): only the staff, never on oneself, a superuser only from another superuser
    (PermissionDenied, 403). A user with an email recovers the password alone: without `confirmed`
    the answer is ConfirmationRequired (409). A user who is gone meanwhile gives NotFound (404). The
    `temporary_password_issued` signal goes inside the transaction (L01): if the log row is not written, the
    password does not change.
    """
    user_model = get_user_model()
    with transaction.atomic():
        # Riga bloccata (D39): due reset contemporanei non lasciano due password valide in successione.
        # `_base_manager` come `lock_object`: un manager di default filtrato non cambia l'esito.
        try:
            target = user_model._base_manager.select_for_update().get(pk=user.pk)
        except user_model.DoesNotExist:
            raise NotFound from None
        # Le tre condizioni di can_reset_password, una per volta per dire il motivo.
        if not (actor.is_staff or actor.is_superuser):
            raise PermissionDenied(NOT_STAFF)
        if is_self(actor, target):
            raise PermissionDenied(ON_ONESELF)
        if not can_manage(actor, target):
            raise PermissionDenied(ON_SUPERUSER)
        with_email = bool(getattr(target, user_model.get_email_field_name(), None))
        if with_email and not confirmed:
            raise ConfirmationRequired(HAS_EMAIL)
        password = set_temporary_password(target)
        signals.temporary_password_issued.send(
            issue_temporary_password, request=request, actor=actor, user=target, with_email=with_email
        )
    return password


def requires_password_change(user):
    """True while the user has to change the temporary password."""
    return bool(user.pk) and PasswordChangeRequired.objects.filter(user_id=user.pk).exists()


def temporary_password_expired(user):
    """True when the user still has the temporary password and PASSWORD_RESET_TIMEOUT has passed."""
    row = PasswordChangeRequired.objects.filter(user_id=user.pk).only("created_at").first()
    if row is None:
        return False
    return timezone.now() - row.created_at > timedelta(seconds=settings.PASSWORD_RESET_TIMEOUT)


def clear_password_change(user):
    """The user has chosen a password: nothing is blocked any more."""
    PasswordChangeRequired.objects.filter(user_id=user.pk).delete()
