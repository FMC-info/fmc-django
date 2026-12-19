"""Backend di autenticazione che rifiuta chi ha la password provvisoria scaduta (AU06, D23).

La scadenza non può stare solo nella vista di accesso del pacchetto: la pagina di accesso di Django
(anche quella dell'admin), l'autenticazione Basic di DRF e una sessione aperta prima della scadenza
passano da `authenticate()` e da `get_user()` senza toccarla, e una provvisoria scaduta diventerebbe
la password definitiva. Django chiama `user_can_authenticate()` in tutte e due le strade, quindi un
controllo lì le copre tutte: `get_user()` restituisce `None`, cioè la sessione già aperta diventa
anonima alla richiesta dopo la scadenza.

In `authenticate()` il solo `None` non basta: con un altro backend dopo il pacchetto (il `ModelBackend`
di Django) la catena andrebbe avanti e quello accetterebbe la password scaduta. Per questo chi ha la
provvisoria scaduta ferma la catena con `PermissionDenied`, che Django trasforma in `None` senza provare
i backend successivi. Una password sbagliata, invece, lascia provare gli altri.

Le strade asincrone (`aauthenticate`, `aget_user`) girano sui metodi sincroni con `sync_to_async`: la
regola sta in un posto solo e vale anche per le sottoclassi dei progetti.

Costo: una query in più per ogni richiesta autenticata con la sessione (la lettura di
`PasswordChangeRequired` per quell'utente, su chiave unica).
"""

from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend as DjangoModelBackend
from django.core.exceptions import PermissionDenied

from .passwords import temporary_password_expired


class ModelBackend(DjangoModelBackend):
    """The backend of Django, with the expiry of the temporary password.

    Set it first in the project: `AUTHENTICATION_BACKENDS = ["fmc_django.auth.backends.ModelBackend"]`
    (the check `fmc_auth.W004` warns when it is missing or not the first).

    `authenticate()` raises `PermissionDenied` for a user with the right password whose temporary password
    has expired: Django answers `None` and does not try the backends after this one. `user_can_authenticate()`
    returns a bool and `get_user()` `None` for the same user.
    """

    def authenticate(self, request, username=None, password=None, **kwargs):
        user_model = get_user_model()
        if username is None:
            username = kwargs.get(user_model.USERNAME_FIELD)
        if username is None or password is None:
            return None
        try:
            user = user_model._default_manager.get_by_natural_key(username)
        except user_model.DoesNotExist:
            # Come Django: un solo hash a vuoto per non distinguere un utente inesistente dal tempo di risposta.
            user_model().set_password(password)
            return None
        if not user.check_password(password):
            return None
        if self.user_can_authenticate(user):
            return user
        # Password giusta ma rifiutata: se è la provvisoria scaduta la catena si ferma qui. La seconda
        # lettura costa solo a chi è già rifiutato (utente disattivato o provvisoria scaduta).
        if temporary_password_expired(user):
            raise PermissionDenied("The temporary password has expired.")
        return None

    async def aauthenticate(self, request, username=None, password=None, **kwargs):
        return await sync_to_async(self.authenticate)(request, username=username, password=password, **kwargs)

    async def aget_user(self, user_id):
        return await sync_to_async(self.get_user)(user_id)

    def user_can_authenticate(self, user):
        # Prima il controllo di Django (utente attivo): per un utente disattivato non serve la query.
        return super().user_can_authenticate(user) and not temporary_password_expired(user)
