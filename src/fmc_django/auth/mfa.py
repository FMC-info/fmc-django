"""Doppia chiave (AU02, AU03): regole per gruppo, codice da app, codici di riserva, ticket, passkey.

Indice:
- regole: `allowed_methods()`, `is_required()`, `registered_methods()`, `login_step()`, `can_remove()`;
- codice da app (TOTP): `start_totp()`, `verify_totp()`, `totp_secret()`, `totp_uri()`;
- codici di riserva: `new_backup_codes()`, `use_backup_code()`, `drop_backup_codes_if_unused()`,
  e `remove_all()` per lo sblocco dello staff;
- ticket del secondo passo: `issue_ticket()`, `read_ticket()`, `locked_ticket_user()`,
  `consume_ticket()`, `count_failure()`, `ticket_ident()`; limite per utente su tutti i ticket:
  `user_blocked()`, `clear_user_failures()`;
- passkey: `passkey_config()`, `passkey_register_options()`, `register_passkey()`,
  `passkey_login_options()`, `verify_passkey()`, con le sfide di `remember_challenge()`/`pop_challenge()`.

Le viste stanno in `mfa_views.py` (secondo passo del login) e `mfa_manage_views.py` (gestione). Di django-otp si usa solo il calcolo del codice
(`django_otp.oath.TOTP`): i suoi modelli salverebbero il segreto in chiaro (D38).
"""

import base64
import hashlib
import secrets
import time
from urllib.parse import quote, urlencode

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.translation import gettext_lazy as _
from django_otp.oath import TOTP as OathTotp
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url, options_to_json_dict
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from fmc_django.common.settings import fmc_setting

from .models import BackupCode, TotpDevice, WebAuthnCredential

TOTP = "totp"
PASSKEY = "passkey"
METHODS = (TOTP, PASSKEY)

# Il ticket vale 3 minuti e per pochi tentativi: chi ha la password non prova i codici all'infinito.
# Quello della prima configurazione dura MFA_SETUP_TICKET_SECONDS: c'è un'app da installare.
TICKET_SECONDS = 180
TICKET_MAX_FAILURES = 5
TOO_MANY_ATTEMPTS = _("Too many attempts: try again later.")
CHALLENGE_SECONDS = 300
BACKUP_CODES = 10
# Telefono, PC, chiave fisica e qualche riserva: oltre, solo righe inutili nella tabella.
MAX_PASSKEYS = 10
# 12 caratteri da 32 simboli = 60 bit casuali: basta un hash veloce, la ricerca è per hash.
_BACKUP_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_BACKUP_LENGTH = 12

VERIFY = "verify"
SETUP = "setup"

# Una risposta del browser malformata può far sollevare alla libreria anche errori generici.
WEBAUTHN_ERRORS = (WebAuthnException, ValueError, KeyError, TypeError)


# --- Regole per gruppo ---


def _group(user):
    if user.is_superuser:
        return "SUPERUSER"
    return "STAFF" if user.is_staff else "USERS"


def _switch_on(method):
    return bool(fmc_setting("MFA_TOTP_ACT" if method == TOTP else "MFA_PASSKEY_ACT"))


def split_setting(value):
    """Items of a setting written as "a,b" (from the .env) or as a sequence."""
    if isinstance(value, str):
        value = value.split(",")
    return tuple(item.strip() for item in value if item and item.strip())


def allowed_methods(user):
    """Methods the user may use: those of the group whose site switch is on (AU03)."""
    configured = split_setting(fmc_setting(f"MFA_METHODS_{_group(user)}"))
    return [method for method in METHODS if method in configured and _switch_on(method)]


def is_required(user):
    """True when the group must use a second factor and at least one method is allowed."""
    return bool(fmc_setting(f"MFA_REQUIRED_{_group(user)}")) and bool(allowed_methods(user))


def registered_methods(user):
    """Allowed methods the user has set up; a method switched off counts as absent."""
    allowed = allowed_methods(user)
    found = []
    if TOTP in allowed and TotpDevice.objects.filter(user=user, confirmed=True).exists():
        found.append(TOTP)
    if PASSKEY in allowed and WebAuthnCredential.objects.filter(user=user).exists():
        found.append(PASSKEY)
    return found


def login_step(user):
    """After the right password: VERIFY (ask a method), SETUP (must register one) or None."""
    if registered_methods(user):
        return VERIFY
    return SETUP if is_required(user) else None


def can_remove(user, method):
    """False when the method is the last allowed one of a user who must have one (AU03)."""
    # AU02: a method off or not allowed counts as absent, so removing what is stored never leaves the user uncovered.
    if method not in allowed_methods(user) or not is_required(user):
        return True
    others = [m for m in registered_methods(user) if m != method]
    if method == PASSKEY and WebAuthnCredential.objects.filter(user=user).count() > 1:
        others.append(PASSKEY)
    return bool(others)


# --- Codice da app (TOTP) ---


def start_totp(user):
    """New unconfirmed secret (replaces an unconfirmed one); None when the user has a confirmed one."""
    key = secrets.token_hex(20)
    with transaction.atomic():
        device, created = TotpDevice.objects.select_for_update().get_or_create(user=user, defaults={"key": key})
        if not created:
            # Quello confermato si toglie prima, con le regole di can_remove(): qui non si sostituisce.
            if device.confirmed:
                return None
            device.key, device.last_t = key, -1
            device.save()
    return device


def totp_secret(device):
    """Base32 secret typed into the app when the QR code cannot be scanned."""
    return base64.b32encode(bytes.fromhex(device.key)).decode().rstrip("=")


def totp_uri(device):
    """otpauth:// URI drawn as a QR code by the frontend."""
    issuer = fmc_setting("MFA_TOTP_ISSUER")
    username = device.user.get_username()
    label = quote(f"{issuer}:{username}" if issuer else username, safe="")
    params = {"secret": totp_secret(device), "algorithm": "SHA1", "digits": 6, "period": 30}
    if issuer:
        params["issuer"] = issuer
    # %20 come nell'etichetta: alcune app mostrano il "+" di quote_plus così com'è.
    return f"otpauth://totp/{label}?{urlencode(params, quote_via=quote)}"


def verify_totp(user, code, confirmed=True):
    """True when the code is right for the user's device; the same time step never twice."""
    code = code.strip().replace(" ", "") if isinstance(code, str) else ""
    # Solo cifre ASCII: "²" è isdigit() ma int() lo rifiuta.
    if not (code.isascii() and code.isdigit() and len(code) == 6):
        return False
    with transaction.atomic():
        device = TotpDevice.objects.select_for_update().filter(user=user, confirmed=confirmed).first()
        if device is None or not device.key:
            return False  # nessun dispositivo, o segreto illeggibile senza la chiave giusta
        totp = OathTotp(bytes.fromhex(device.key))
        totp.time = time.time()
        # Un passo di tolleranza per parte: l'orologio del telefono può essere un po' avanti o indietro.
        if not totp.verify(int(code), tolerance=1, min_t=device.last_t + 1):
            return False
        device.last_t = totp.t()
        device.confirmed = True
        # Senza riscrivere il segreto cifrato a ogni login.
        device.save(update_fields=["last_t", "confirmed"])
    return True


# --- Codici di riserva ---


def _hash_code(code):
    normalized = "".join(char for char in (code or "").upper() if char.isalnum())
    return hashlib.sha256(normalized.encode()).hexdigest()


def new_backup_codes(user):
    """Replace the user's codes with new ones; return them in clear, the only time they are shown."""
    codes = ["".join(secrets.choice(_BACKUP_ALPHABET) for _ in range(_BACKUP_LENGTH)) for _ in range(BACKUP_CODES)]
    with transaction.atomic():
        BackupCode.objects.filter(user=user).delete()
        BackupCode.objects.bulk_create(BackupCode(user=user, code_hash=_hash_code(code)) for code in codes)
    return [f"{code[:4]}-{code[4:8]}-{code[8:]}" for code in codes]


def backup_codes_left(user):
    return BackupCode.objects.filter(user=user, used_at__isnull=True).count()


def use_backup_code(user, code):
    """True when the code is one of the user's unused codes; it is then spent."""
    if not isinstance(code, str):
        return False
    # Un UPDATE condizionato è atomico su ogni database: di due richieste con lo stesso codice ne passa una.
    spent = BackupCode.objects.filter(user=user, code_hash=_hash_code(code), used_at__isnull=True).update(
        used_at=timezone.now()
    )
    return spent == 1


def drop_backup_codes_if_unused(user):
    """Remove the backup codes when the user has no method left: they would open nothing."""
    if not TotpDevice.objects.filter(user=user, confirmed=True).exists() and not (
        WebAuthnCredential.objects.filter(user=user).exists()
    ):
        BackupCode.objects.filter(user=user).delete()


def remove_all(user):
    """Remove every method and code of the user (staff unlock); returns how many rows went."""
    with transaction.atomic():
        removed = TotpDevice.objects.filter(user=user).delete()[0]
        removed += WebAuthnCredential.objects.filter(user=user).delete()[0]
        removed += BackupCode.objects.filter(user=user).delete()[0]
        # Dopo lo sblocco lo staff non lascia l'utente bloccato un'ora dal limite dei codici sbagliati.
        clear_user_failures(user)
    return removed


# --- Ticket del secondo passo ---
# Nella cache (DatabaseCache del sito) c'è solo l'hash del ticket: chi legge la tabella non lo usa.


def ticket_ident(token):
    """Hash of the ticket: the only form kept in the cache and used for the passkey challenge."""
    return hashlib.sha256(token.encode()).hexdigest()


def _ticket_key(token):
    return "fmc_mfa_ticket:" + ticket_ident(token)


def issue_ticket(user, purpose):
    """Random single-use ticket for the second step of the login."""
    token = secrets.token_urlsafe(32)
    seconds = fmc_setting("MFA_SETUP_TICKET_SECONDS") if purpose == SETUP else TICKET_SECONDS
    # Il backend che ha controllato la password: login() lo vuole quando i backend sono più d'uno.
    data = {
        "user_id": user.pk,
        "purpose": purpose,
        "failures": 0,
        "backend": getattr(user, "backend", None),
        "expires": time.time() + seconds,
        "auth_hash": user.get_session_auth_hash(),
    }
    cache.set(_ticket_key(token), data, seconds)
    return token


def read_ticket(token, purpose=None):
    """The ticket data, or None when unknown, expired or of another purpose."""
    if not isinstance(token, str) or not token:
        return None
    data = cache.get(_ticket_key(token))
    if data is None or (purpose is not None and data["purpose"] != purpose):
        return None
    return data


def ticket_holds(user, data):
    """True while the reason of the ticket stands: same password and, for the setup, still no method."""
    # AU13: a password change or a staff reset ends the ticket, as it ends the other sessions.
    if not constant_time_compare(data.get("auth_hash", ""), user.get_session_auth_hash()):
        return False
    # AU02: once a method exists, a setup ticket would add a second one and sign in with the password alone.
    return data["purpose"] != SETUP or not registered_methods(user)


def consume_ticket(token):
    """True only for the first caller: the ticket is used once even with two requests together."""
    return bool(cache.delete(_ticket_key(token)))


def user_failures_key(user):
    # Solo l'id: l'email non deve finire nella tabella della cache.
    return f"fmc_mfa_user_failures:{user.pk}"


def _user_failures(user):
    """(count, expires) of the user's window, or (0, 0) when none is open."""
    data = cache.get(user_failures_key(user))
    if data is None or data["expires"] <= time.time():
        return 0, 0
    return data["count"], data["expires"]


def user_blocked(user):
    """True when the user reached MFA_USER_MAX_FAILURES wrong codes in the current window."""
    return _user_failures(user)[0] >= fmc_setting("MFA_USER_MAX_FAILURES")


def clear_user_failures(user):
    """A successful second step starts the user's count over."""
    cache.delete(user_failures_key(user))


def _count_user_failure(user):
    """Count a wrong code on the user; True when this error has just reached the limit."""
    count, expires = _user_failures(user)
    if not count:
        expires = time.time() + fmc_setting("MFA_USER_FAILURE_SECONDS")
    left = int(expires - time.time())
    if left < 1:
        return False
    # La scadenza resta quella del primo errore: gli errori non allungano la finestra.
    cache.set(user_failures_key(user), {"count": count + 1, "expires": expires}, left)
    return count + 1 == fmc_setting("MFA_USER_MAX_FAILURES")


def count_failure(token, user):
    """Count a wrong code on the ticket and on the user; after TICKET_MAX_FAILURES the ticket is gone.

    Returns True when the error has just reached the per-user limit: the caller sends
    `mfa_user_locked`, inside its transaction."""
    # Leggi e riscrivi non è atomico: chi chiama tiene bloccata la riga dell'utente del ticket
    # (`locked_ticket_user`), così due richieste insieme non contano un errore solo.
    locked = _count_user_failure(user)
    key = _ticket_key(token)
    data = cache.get(key)
    if data is None:
        return locked
    data["failures"] += 1
    left = int(data["expires"] - time.time())
    if data["failures"] >= TICKET_MAX_FAILURES or left < 1:
        cache.delete(key)
    else:
        cache.set(key, data, left)  # gli errori non allungano la vita del ticket
    return locked


def locked_ticket_user(token, purpose):
    """(user, data) of a valid ticket with the user's row locked; call inside transaction.atomic()."""
    data = read_ticket(token, purpose)
    if data is None:
        return None, None
    user_model = get_user_model()
    user = user_model.objects.select_for_update().filter(pk=data["user_id"], is_active=True).first()
    # Riletto dopo il blocco: un'altra richiesta può averlo usato o chiuso mentre si aspettava.
    data = read_ticket(token, purpose) if user is not None else None
    if data is None or not ticket_holds(user, data):
        return None, None
    return user, data


# --- Passkey ---


def passkey_config():
    """Relying party of the passkeys: id (domain), name and accepted origins."""
    return {
        "rp_id": fmc_setting("MFA_PASSKEY_RP_ID"),
        "rp_name": fmc_setting("MFA_PASSKEY_RP_NAME") or fmc_setting("MFA_PASSKEY_RP_ID"),
        "origins": list(split_setting(fmc_setting("MFA_PASSKEY_ORIGINS"))),
    }


def remember_challenge(kind, ident, challenge):
    cache.set(f"fmc_mfa_challenge:{kind}:{ident}", challenge, CHALLENGE_SECONDS)


def pop_challenge(kind, ident):
    """The challenge, usable once: only the request that deletes it gets it."""
    key = f"fmc_mfa_challenge:{kind}:{ident}"
    challenge = cache.get(key)
    if challenge is None or not cache.delete(key):
        return None
    return challenge


def _descriptor(row):
    transports = []
    for value in row.transports or []:
        try:
            transports.append(AuthenticatorTransport(value))
        except ValueError:
            continue  # canale sconosciuto alla libreria: il browser fa da sé
    return PublicKeyCredentialDescriptor(id=base64url_to_bytes(row.credential_id), transports=transports or None)


def register_ident(user, ticket):
    """Key of the registration challenge: the ticket during the login setup, else the user."""
    return ticket_ident(ticket) if ticket else f"user:{user.pk}"


def passkey_register_options(user, ident):
    """Options for navigator.credentials.create(); the user's passkeys are excluded."""
    config = passkey_config()
    options = generate_registration_options(
        rp_id=config["rp_id"],
        rp_name=config["rp_name"],
        user_name=user.get_username(),
        # Identificativo opaco e stabile: niente email dentro l'autenticatore.
        user_id=hashlib.sha256(f"fmc-user:{user.pk}".encode()).digest()[:16],
        exclude_credentials=[_descriptor(row) for row in WebAuthnCredential.objects.filter(user=user)],
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.PREFERRED,
            user_verification=UserVerificationRequirement.PREFERRED,
        ),
    )
    remember_challenge("register", ident, options.challenge)
    return options_to_json_dict(options)


def register_passkey(user, credential, name, ident):
    """Verify the browser answer and save the passkey; None when it is not valid or already saved."""
    challenge = pop_challenge("register", ident)
    if challenge is None or not isinstance(credential, dict):
        return None
    config = passkey_config()
    try:
        verified = verify_registration_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=config["rp_id"],
            expected_origin=config["origins"],
        )
    except WEBAUTHN_ERRORS:
        return None
    credential_id = bytes_to_base64url(verified.credential_id)
    if WebAuthnCredential.objects.filter(credential_id=credential_id).exists():
        return None  # la stessa chiave non si registra due volte, né su due account
    response = credential.get("response")
    transports = response.get("transports") if isinstance(response, dict) else None
    transports = [t[:30] for t in transports if isinstance(t, str)][:10] if isinstance(transports, list) else []
    try:
        with transaction.atomic():
            return WebAuthnCredential.objects.create(
                user=user,
                name=name.strip()[:100],
                credential_id=credential_id,
                public_key=bytes_to_base64url(verified.credential_public_key),
                sign_count=verified.sign_count,
                transports=transports,
            )
    except IntegrityError:
        return None  # registrata nello stesso momento da un'altra richiesta


def passkey_login_options(user, ticket):
    """Options for navigator.credentials.get(), limited to the user's passkeys."""
    config = passkey_config()
    options = generate_authentication_options(
        rp_id=config["rp_id"],
        allow_credentials=[_descriptor(row) for row in WebAuthnCredential.objects.filter(user=user)],
        user_verification=UserVerificationRequirement.PREFERRED,
    )
    remember_challenge("login", ticket_ident(ticket), options.challenge)
    return options_to_json_dict(options)


def verify_passkey(user, credential, ticket):
    """True when the browser answer is signed by one of the user's passkeys for this challenge."""
    challenge = pop_challenge("login", ticket_ident(ticket))
    if challenge is None or not isinstance(credential, dict) or not isinstance(credential.get("id"), str):
        return False
    config = passkey_config()
    with transaction.atomic():
        row = WebAuthnCredential.objects.select_for_update().filter(user=user, credential_id=credential["id"]).first()
        if row is None:
            return False
        try:
            verified = verify_authentication_response(
                credential=credential,
                expected_challenge=challenge,
                expected_rp_id=config["rp_id"],
                expected_origin=config["origins"],
                credential_public_key=base64url_to_bytes(row.public_key),
                credential_current_sign_count=row.sign_count,
            )
        except WEBAUTHN_ERRORS:
            # Firma, sfida, origine o contatore sbagliati, o risposta malformata: stesso rifiuto.
            return False
        row.sign_count = verified.new_sign_count
        row.last_used_at = timezone.now()
        row.save(update_fields=["sign_count", "last_used_at"])
    return True
