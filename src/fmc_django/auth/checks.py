"""Controlli all'avvio delle impostazioni MFA_* (E05): valori ammessi e chiavi dei metodi accesi.

Un metodo spento non chiede niente; acceso, si ferma con un errore chiaro se manca ciò che gli
serve: il codice da app la chiave di cifratura (D38), la passkey dominio e indirizzi.
`fmc_auth.W003`: manca il middleware del cambio obbligato della password provvisoria.
`fmc_auth.W004`: il backend che fa rispettare la scadenza della password provvisoria manca o non è il primo.
`fmc_auth.W005`: un'autenticazione DRF diversa dalla sessione e il middleware del cambio obbligato manca.
`fmc_auth.E005`: una vista DRF dell'URLconf non ha il blocco del cambio obbligato (basi di `common.views`).
`fmc_auth.E006`, `fmc_auth.E007`: in produzione `DEBUG` acceso o email d'errore in HTML (variabili locali visibili).
`fmc_auth.E008`: un validatore di `AUTH_PASSWORD_VALIDATORS` non si crea o non si descrive (`config/` darebbe 500).
`fmc_auth.W006`: un validatore legge il database e non lo trova pronto: non si può controllare.
"""

import functools

from django.conf import settings
from django.contrib.auth import password_validation
from django.core.checks import Error, Tags, Warning, register
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError
from django.urls import get_resolver
from django.utils.log import AdminEmailHandler
from django.utils.module_loading import import_string

from fmc_django.common.fields import encryption_available
from fmc_django.common.settings import fmc_setting

from .mfa import METHODS, PASSKEY, TOTP, split_setting
from .password_rules import password_rules


@register()
def check_password_validators(app_configs, **kwargs):
    """E008: a validator that cannot be built or described breaks `config/`, read by the login page."""
    errors = []
    for entry in settings.AUTH_PASSWORD_VALIDATORS:
        name = entry.get("NAME") if isinstance(entry, dict) else entry
        try:
            # One at a time, to name the broken one.
            built = password_validation.get_password_validators([entry])
            if not all(callable(getattr(validator, "validate", None)) for validator in built):
                raise TypeError("validate() is missing")
            password_rules(built)
        except DatabaseError as failure:
            # D23: a project validator may read a table that `migrate` has still to create: never an error.
            errors.append(
                Warning(
                    f"The password validator {name!r} could not be checked: the database is not ready "
                    f"({type(failure).__name__}).",
                    hint="Run migrate, then check again.",
                    id="fmc_auth.W006",
                )
            )
        except Exception as failure:
            errors.append(
                Error(
                    f"The password validator {name!r} of AUTH_PASSWORD_VALIDATORS cannot be used "
                    f"({type(failure).__name__}: {failure}).",
                    hint="Check NAME and OPTIONS; a validator needs validate() and get_help_text().",
                    id="fmc_auth.E008",
                )
            )
    return errors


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
    if fmc_setting("MFA_SETUP_TICKET_SECONDS") < 1:
        errors.append(
            Error(
                "MFA_SETUP_TICKET_SECONDS must be at least 1.",
                hint="Below 1 the ticket is born expired: who must set up a second factor cannot enter.",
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
            "the DRF views are stopped by the bases of fmc_django.common.views (error fmc_auth.E005 for the "
            "views that do not use them), but the pages that are not DRF stay open to who has a temporary "
            "password.",
            hint="Add the middleware to MIDDLEWARE right after AuthenticationMiddleware.",
            id="fmc_auth.W005",
        )
    ]


# Quanto si scende nei decoratori e nei partial per ritrovare la classe di una vista.
MAX_WRAPPING_DEPTH = 8


def _view_classes(callback, seen, depth=0):
    """The DRF view classes behind a route callback, through decorators, `functools.partial` and closures.

    DRF puts `cls` on the view; a decorator written with `functools.wraps` carries it along (`__wrapped__`), one
    written without it hides it in the cells of its closure.
    """
    from rest_framework.views import APIView

    if depth > MAX_WRAPPING_DEPTH or id(callback) in seen:
        return
    seen.add(id(callback))
    view_class = getattr(callback, "cls", None)
    if isinstance(view_class, type) and issubclass(view_class, APIView):
        yield view_class
        return
    inner = []
    if isinstance(callback, functools.partial):
        inner.append(callback.func)
    inner.append(getattr(callback, "__wrapped__", None))
    for cell in getattr(callback, "__closure__", None) or ():
        try:
            inner.append(cell.cell_contents)
        except ValueError:  # cella ancora vuota
            continue
    for item in inner:
        if callable(item) and not isinstance(item, type):
            yield from _view_classes(item, seen, depth + 1)


def _routes(patterns, prefix=""):
    """(path, callback) of every route of the URLconf, walking the includes."""
    for entry in patterns:
        route = f"{prefix}{entry.pattern}"
        if hasattr(entry, "url_patterns"):
            yield from _routes(entry.url_patterns, route)
        else:
            yield route, entry.callback


@register(Tags.urls)
def check_unprotected_drf_views(app_configs, **kwargs):
    """E005: a DRF view of the URLconf without the block of the forced change inside it.

    The block is in the bases of `fmc_django.common.views`, so a view that does not inherit from them lets a user
    with a temporary password use the API with an authentication other than the session. The mixin must come
    before `APIView` in the MRO: written after it, it does nothing. Django runs the checks with `check`,
    `runserver` and the tests, not when gunicorn starts alone: the error stops the work before the release.
    """
    from fmc_django.common.views import is_protected

    if not getattr(settings, "ROOT_URLCONF", None):
        return []
    try:
        routes = list(_routes(get_resolver().url_patterns))
    except Exception:
        # Un URLconf che non si importa lo segnalano già i controlli di Django.
        return []
    errors = []
    seen_classes = set()
    seen_callbacks = set()
    for route, callback in routes:
        for view_class in _view_classes(callback, seen_callbacks):
            if view_class in seen_classes or is_protected(view_class):
                continue
            seen_classes.add(view_class)
            name = f"{view_class.__module__}.{view_class.__name__}"
            hint = (
                "Inherit from the bases of fmc_django.common.views (APIView, ModelViewSet, api_view...), or put "
                "fmc_django.common.views.ForcedChangeMixin before the DRF class for a view of a third party."
            )
            if view_class.__name__ == "APIRootView" and view_class.__module__ == "rest_framework.routers":
                hint = "Set include_root_view = False on the router, or use a root view that has ForcedChangeMixin."
            errors.append(
                Error(
                    f"The DRF view {name} (route {route!r}) does not stop a user who must change the temporary "
                    "password: with an authentication other than the session the user can use the API.",
                    hint=hint,
                    id="fmc_auth.E005",
                )
            )
    return errors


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


def _sends_html_error_mails(handler):
    """True for a logging handler that mails the HTML report of Django, with the local variables."""
    if not isinstance(handler, dict) or not handler.get("include_html"):
        return False
    target = handler.get("()") or handler.get("class")
    if isinstance(target, str):
        try:
            target = import_string(target)
        except ImportError:
            return False
    return isinstance(target, type) and issubclass(target, AdminEmailHandler)


@register()
def check_error_reports(app_configs, **kwargs):
    """E006, E007: in production no error report shows the local variables, where a temporary password may be."""
    if getattr(settings, "SETTINGS_MODULE", None) != fmc_setting("FMC_PRODUCTION_SETTINGS_MODULE"):
        return []
    errors = []
    if settings.DEBUG:
        errors.append(
            Error(
                "DEBUG is on in the production settings: the error pages show the local variables, "
                "where a valid temporary password may be.",
                hint="Set DEBUG = False in the production settings.",
                id="fmc_auth.E006",
            )
        )
    handlers = (getattr(settings, "LOGGING", None) or {}).get("handlers") or {}
    for name, handler in handlers.items():
        if _sends_html_error_mails(handler):
            errors.append(
                Error(
                    f"The logging handler {name!r} mails the HTML error report, which shows the local variables: "
                    "a valid temporary password may be among them.",
                    hint='Remove "include_html" from the handler, or set it to False.',
                    id="fmc_auth.E007",
                )
            )
    return errors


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
