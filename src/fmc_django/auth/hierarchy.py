"""Gerarchia degli utenti (AU06), uguale in ogni progetto.

Solo un superuser tocca un superuser o dà `is_superuser`; nessuno disattiva o elimina sé stesso né
si dà una password provvisoria.
Le funzioni dicono solo sì o no: il messaggio e il codice di risposta li sceglie chi le chiama.
"""


def can_manage(actor, target):
    """True when the actor may change, deactivate or delete the target user."""
    return actor.is_superuser or not target.is_superuser


def can_grant_superuser(actor):
    """True when the actor may give someone is_superuser."""
    return bool(actor.is_superuser)


def is_self(actor, target):
    """True when the actor acts on their own account (deactivation or deletion are refused)."""
    return actor.pk is not None and actor.pk == target.pk


def can_reset_password(actor, target):
    """True when the actor may give the target a temporary password.

    Only the staff; never on oneself (one's own password changes with the current one); a superuser
    only from another superuser.
    """
    return bool(actor.is_staff or actor.is_superuser) and not is_self(actor, target) and can_manage(actor, target)
