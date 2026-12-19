"""Controlli all'avvio delle impostazioni MFA_* (E05): valori ammessi e chiavi dei metodi accesi.

Un metodo spento non chiede niente; acceso, si ferma con un errore chiaro se manca ciò che gli
serve: il codice da app la chiave di cifratura (D38), la passkey dominio e indirizzi.
`fmc_auth.W003`: manca il middleware del cambio obbligato della password provvisoria.
`fmc_auth.W004`: il backend che fa rispettare la scadenza della password provvisoria manca o non è il primo.
`fmc_auth.W005`: un'autenticazione DRF diversa dalla sessione e il middleware del cambio obbligato manca.
"""

from django.conf import settings
from django.core.checks import Error, Tags, Warning, register
from django.core.exceptions import ImproperlyConfigured
from django.utils.module_loading import import_string

from fmc_django.common.fields import encryption_available
from fmc_django.common.settings import fmc_setting

from .mfa import METHODS, PASSKEY, TOTP, split_setting


def _key_set():
    # Una chiave non valida la segnala già fmc_settings.E001: qui conta solo che ci sia.
    try:
        return encryption_available()
    except ImproperlyConfigured:
        return True


@register()
def check_mfa_settings(app_configs, **kwargs):
    errors = []
    switched_on = {TOTP: fmc_setting("MFA_TOTP_ACT"), PASSKEY: fmc_setting("MFA_PASSKEY_ACT")}
    for group in ("SUPERUSER", "STAFF", "USERS"):
        name = f"MFA_METHODS_{group}"
        configured = set(split_setting(fmc_setting(name)))
        unknown = configured - set(METHODS)
        if unknown:
            errors.append(
                Error(
                    f"{name} contains unknown methods: {', '.join(sorted(unknown))}.",
                    hint="Allowed values: totp, passkey or totp,passkey.",
                    id="fmc_auth.E001",
                )
            )
        # Obbligo acceso senza un metodo usabile: is_required() lo spegne, e il sito resta senza
        # secondo fattore. Avviso e non errore: il sito deve poter partire anche così.
        if fmc_setting(f"MFA_REQUIRED_{group}") and not any(switched_on.get(m) for m in configured):
            errors.append(
                Warning(
                    f"MFA_REQUIRED_{group} is on but no method of {name} is switched on: "
                    "the second factor is not asked.",
                    hint="Switch on MFA_TOTP_ACT or MFA_PASSKEY_ACT for a method of the group.",
                    id="fmc_auth.W001",
                )
            )
    # Con 0 il limite per utente si spegne in silenzio (mai raggiunto, o finestra già scaduta).
    for name in ("MFA_USER_MAX_FAILURES", "MFA_USER_FAILURE_SECONDS"):
        if fmc_setting(name) < 1:
            errors.append(
                Error(
                    f"{name} must be at least 1.",
                    hint="A value below 1 switches the per-user limit on wrong codes off.",
                    id="fmc_auth.E004",
                )
            )
    if fmc_setting("MFA_TOTP_ACT") and not _key_set():
        errors.append(
            Error(
                "MFA_TOTP_ACT is on but SETTINGS_ENCRYPTION_KEY is empty.",
                hint="The authenticator secrets are stored encrypted: set the key or switch TOTP off.",
                id="fmc_auth.E002",
            )
        )
    if fmc_setting("MFA_PASSKEY_ACT") and not (
        fmc_setting("MFA_PASSKEY_RP_ID") and split_setting(fmc_setting("MFA_PASSKEY_ORIGINS"))
    ):
        errors.append(
            Error(
                "MFA_PASSKEY_ACT is on but MFA_PASSKEY_RP_ID or MFA_PASSKEY_ORIGINS is empty.",
                hint="Set the domain of the site and its full https address.",
                id="fmc_auth.E003",
            )
        )
    return errors


FORCED_CHANGE_MIDDLEWARE = "fmc_django.auth.middleware.PasswordChangeRequiredMiddleware"
AUTHENTICATION_MIDDLEWARE = "django.contrib.auth.middleware.AuthenticationMiddleware"


def _forced_change_middleware_in_place():
    """True when the middleware is in MIDDLEWARE and not before the authentication one."""
    middleware = list(settings.MIDDLEWARE)
    present = FORCED_CHANGE_MIDDLEWARE in middleware
    after_authentication = AUTHENTICATION_MIDDLEWARE not in middleware or (
        present and middleware.index(FORCED_CHANGE_MIDDLEWARE) > middleware.index(AUTHENTICATION_MIDDLEWARE)
    )
    return present and after_authentication


@register()
def check_forced_change_middleware(app_configs, **kwargs):
    """W003: without the middleware (or before the authentication) a temporary password opens everything."""
    if _forced_change_middleware_in_place():
        return []
    return [
        Warning(
            f"{FORCED_CHANGE_MIDDLEWARE} is not in MIDDLEWARE after {AUTHENTICATION_MIDDLEWARE}: "
            "who enters with a temporary password can use the site without changing it.",
            hint="Add it to MIDDLEWARE right after AuthenticationMiddleware.",
            id="fmc_auth.W003",
        )
    ]


@register()
def check_other_authentication(app_configs, **kwargs):
    """W005: another DRF authentication besides the session, and no middleware that blocks the forced change."""
    from rest_framework.authentication import SessionAuthentication
    from rest_framework.settings import api_settings

    # Vede solo le classi di default: una vista che dichiara le sue non si può leggere da qui.
    try:
        classes = api_settings.DEFAULT_AUTHENTICATION_CLASSES
    except ImportError:
        # Una classe che non si importa la segnala DRF alla prima richiesta.
        return []
    others = [cls for cls in classes if not issubclass(cls, SessionAuthentication)]
    if not others or _forced_change_middleware_in_place():
        return []
    names = ", ".join(sorted(f"{cls.__module__}.{cls.__qualname__}" for cls in others))
    return [
        Warning(
            f"DEFAULT_AUTHENTICATION_CLASSES has an authentication other than the session ({names}) "
            f"and {FORCED_CHANGE_MIDDLEWARE} is not in MIDDLEWARE after {AUTHENTICATION_MIDDLEWARE}: "
            "who has a temporary password can use the API with that authentication without changing it.",
            hint="Add the middleware to MIDDLEWARE right after AuthenticationMiddleware.",
            id="fmc_auth.W005",
        )
    ]


PACKAGE_BACKEND = "fmc_django.auth.backends.ModelBackend"


def _uses_package_backend(path):
    """True for the backend of the package or a subclass of it (a path that cannot be imported is not one)."""
    if path == PACKAGE_BACKEND:
        return True
    from .backends import ModelBackend

    try:
        return issubclass(import_string(path), ModelBackend)
    except (ImportError, TypeError):
        return False


@register()
def check_expiry_backend(app_configs, **kwargs):
    """W004: the backend of the package must be the first one, or an expired temporary password still opens a session."""
    backends = list(settings.AUTHENTICATION_BACKENDS)
    if backends and _uses_package_backend(backends[0]):
        return []
    # Dietro un altro backend non decide mai: quello prima accetta la password scaduta.
    if any(_uses_package_backend(path) for path in backends):
        message = (
            f"{PACKAGE_BACKEND} is in AUTHENTICATION_BACKENDS but it is not the first: the backends before it "
            "accept an expired temporary password and the package never decides."
        )
    else:
        message = (
            f"{PACKAGE_BACKEND} is not in AUTHENTICATION_BACKENDS: an expired temporary password "
            "still opens a session from the login pages other than the one of the package."
        )
    return [
        Warning(
            message,
            hint=f'Set AUTHENTICATION_BACKENDS = ["{PACKAGE_BACKEND}"], with the package backend in the first place.',
            id="fmc_auth.W004",
        )
    ]


@register(Tags.database)
def check_methods_switched_off(app_configs, databases=None, **kwargs):
    """W002: a method is off but users have it configured; they now enter with the password only."""
    # Gira solo con il tag database: interroga le tabelle, che all'avvio possono non esserci ancora.
    if not databases:
        return []
    from django.db import connections

    from .models import TotpDevice, WebAuthnCredential

    warnings = []
    for alias in databases:
        # migrate lancia i check prima di creare le tabelle: se mancano non c'è niente da contare.
        tables = set(connections[alias].introspection.table_names())
        off = []
        if not fmc_setting("MFA_TOTP_ACT") and TotpDevice._meta.db_table in tables:
            off.append(("MFA_TOTP_ACT", "authenticator app", TotpDevice.objects.using(alias).filter(confirmed=True)))
        if not fmc_setting("MFA_PASSKEY_ACT") and WebAuthnCredential._meta.db_table in tables:
            off.append(("MFA_PASSKEY_ACT", "passkey", WebAuthnCredential.objects.using(alias)))
        for setting, label, queryset in off:
            users = queryset.values("user").distinct().count()
            if users:
                warnings.append(
                    Warning(
                        f"{setting} is off but {users} user(s) have configured the {label}: "
                        "those who have only that method enter with the password alone.",
                        hint=f"Switch {setting} on again, or accept that they enter without the second factor.",
                        id="fmc_auth.W002",
                    )
                )
    return warnings
