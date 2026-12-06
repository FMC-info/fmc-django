"""Campo per i segreti salvati nel database, cifrati con Fernet (D38).

La chiave è `SETTINGS_ENCRYPTION_KEY` dei settings: una o più chiavi separate da virgola, la
prima cifra e tutte decifrano (`nuova,vecchia` durante la rotazione, poi `rotate_encryption_key`).
La chiave è facoltativa: senza, un segreto non si salva (chi scrive deve prima chiamare
`encryption_available()` e rispondere 400) e uno già salvato si legge vuoto. Un segreto
illeggibile (chiave cambiata o persa) si legge vuoto, mai un errore 500, e un salvataggio del
record lo lascia com'era: torna leggibile quando torna la chiave giusta. Una chiave scritta male
ferma l'avvio (controllo di sistema `fmc_settings.E001`).
"""

import logging

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import models

logger = logging.getLogger(__name__)


def _keys():
    raw = getattr(settings, "SETTINGS_ENCRYPTION_KEY", "") or ""
    items = raw if isinstance(raw, list | tuple) else raw.split(",")
    return [item.strip() for item in items if item and item.strip()]


def get_fernet():
    """MultiFernet of the configured keys, or None when there is no key."""
    keys = _keys()
    if not keys:
        return None
    try:
        return MultiFernet([Fernet(key) for key in keys])
    except (ValueError, TypeError) as exc:
        # Il messaggio non riporta mai la chiave.
        raise ImproperlyConfigured("SETTINGS_ENCRYPTION_KEY is not a valid Fernet key list.") from exc


def encryption_available():
    """True when a secret can be saved."""
    return get_fernet() is not None


def encrypt(value):
    fernet = get_fernet()
    if fernet is None:
        raise ImproperlyConfigured("SETTINGS_ENCRYPTION_KEY is missing: secrets cannot be saved.")
    return fernet.encrypt(value.encode("utf-8")).decode("ascii")


class UnreadableSecret(str):
    """Empty value that remembers the token it could not open.

    Si legge come "" (vuoto, da reinserire), ma un salvataggio del record riscrive il token
    com'era: una chiave mancante o sbagliata dopo un riavvio non cancella i segreti salvati.
    """

    def __new__(cls, token):
        obj = super().__new__(cls, "")
        obj.token = token
        return obj


def decrypt(token):
    """Plain value, or an empty UnreadableSecret when the key is missing or does not open the token."""
    fernet = get_fernet()
    if fernet is None:
        return UnreadableSecret(token)
    try:
        return fernet.decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        logger.warning("Encrypted value not readable with the configured keys.")
        return UnreadableSecret(token)


def rotate(token):
    """Token encrypted again with the first key (it must be readable with one of the keys)."""
    fernet = get_fernet()
    if fernet is None:
        raise ImproperlyConfigured("SETTINGS_ENCRYPTION_KEY is missing.")
    return fernet.rotate(token.encode("ascii")).decode("ascii")


class EncryptedTextField(models.TextField):
    """Text stored encrypted; empty stays empty. Never readable through the API (write-only, D38)."""

    def from_db_value(self, value, expression, connection):
        if not value:
            return value
        return decrypt(value)

    def get_prep_value(self, value):
        if isinstance(value, UnreadableSecret):
            return value.token  # non letto, quindi non cambiato: resta il token salvato
        value = super().get_prep_value(value)
        if not value:
            return value
        return encrypt(value)
