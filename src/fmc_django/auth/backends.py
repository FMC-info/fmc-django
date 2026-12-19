"""Backend di autenticazione che rifiuta chi ha la password provvisoria scaduta (AU06, D23).

La scadenza non può stare solo nella vista di accesso del pacchetto: la pagina di accesso di Django
(anche quella dell'admin), l'autenticazione Basic di DRF e una sessione aperta prima della scadenza
passano da `authenticate()` e da `get_user()` senza toccarla, e una provvisoria scaduta diventerebbe
la password definitiva. Django chiama `user_can_authenticate()` in tutte e due le strade, quindi un
controllo lì le copre tutte: `authenticate()` restituisce `None` come per una password sbagliata e
`get_user()` restituisce `None`, cioè la sessione già aperta diventa anonima alla richiesta dopo la
scadenza.

Costo: una query in più per ogni richiesta autenticata con la sessione (la lettura di
`PasswordChangeRequired` per quell'utente, su chiave unica).
"""

from django.contrib.auth.backends import ModelBackend as DjangoModelBackend

from .passwords import temporary_password_expired


class ModelBackend(DjangoModelBackend):
    """The backend of Django, with the expiry of the temporary password.

    Set it in the project: `AUTHENTICATION_BACKENDS = ["fmc_django.auth.backends.ModelBackend"]`
    (the check `fmc_auth.W004` warns when it is missing).
    """

    def user_can_authenticate(self, user):
        # Prima il controllo di Django (utente attivo): per un utente disattivato non serve la query.
        return super().user_can_authenticate(user) and not temporary_password_expired(user)
