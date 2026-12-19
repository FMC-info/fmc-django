"""Campo di accesso: lo decide la base dell'Utente del progetto (`USERNAME_FIELD`, AU08), senza impostazioni.

- `AbstractEmailUser`: si entra con l'email; le viste chiedono `email`, i segnali portano `email`.
- `AbstractUsernameUser` (o un altro `USERNAME_FIELD`): si entra con il nome utente; le viste lo chiedono
  sotto il nome del campo (`username`) e i segnali portano il valore inviato come `login`, mai `email`.

Il recupero della password parte dal campo di accesso; il link va solo a chi ha un'email (`reset_recipient`).
"""

import unicodedata

from django.contrib.auth import get_user_model


def login_field():
    """Name of the login field of the user model: `email` or, e.g., `username`."""
    return get_user_model().USERNAME_FIELD


def email_login():
    """True when the users log in with the email (the login field is the email field)."""
    user_model = get_user_model()
    return user_model.USERNAME_FIELD == user_model.get_email_field_name()


def normalize_login(value):
    """Key form of a submitted login: Unicode NFKC, no spaces around, lower case (limits, never the lookup)."""
    return unicodedata.normalize("NFKC", value).strip().lower()


def signal_arguments(value, reset=False):
    """Arguments of the signals for the submitted login.

    With the email login only `email`, the value sent. With the username login `login`, the value sent,
    and `email`: for a failed login the email of the user with that name (active or not, for the log),
    for a reset request the email of `reset_recipient` (where the link goes); None when there is none.
    """
    if email_login():
        return {"email": value}
    user = reset_recipient(value) if reset else _user_of(value)
    email = getattr(user, get_user_model().get_email_field_name(), None) if user is not None else None
    return {"login": value, "email": email or None}


def _user_of(value):
    """The user with the submitted username (NFKC, without capitals, active or not), or None."""
    user_model = get_user_model()
    value = (value or "").strip()
    if not value:
        return None
    lookup = {f"{login_field()}__iexact": user_model.normalize_username(value)}
    return user_model._default_manager.filter(**lookup).first()


def reset_recipient(value):
    """Active user with a usable password and an email for the submitted login, or None.

    For the receiver of `password_reset_requested`: with the email login the email without capitals
    (AU07), with the username login the username in NFKC form, also without capitals (as the login). A
    user without an email gets None: the reset link has nowhere to go, and the answer of the view is the
    same anyway.
    """
    user_model = get_user_model()
    field = login_field()
    value = (value or "").strip()
    if not value:
        return None
    if not email_login():
        value = user_model.normalize_username(value)
    # Il nome utente è unico senza distinguere le maiuscole (vincolo del database): `.first()` trova l'unico.
    lookup = {f"{field}__iexact": value}
    user = user_model._default_manager.filter(is_active=True, **lookup).first()
    if user is None or not user.has_usable_password():
        return None
    return user if getattr(user, user_model.get_email_field_name(), None) else None
