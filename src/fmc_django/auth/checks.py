"""Controlli all'avvio delle impostazioni MFA_* (E05): valori ammessi e chiavi dei metodi accesi.

Un metodo spento non chiede niente; acceso, si ferma con un errore chiaro se manca ciò che gli
serve: il codice da app la chiave di cifratura (D38), la passkey dominio e indirizzi.
"""

from django.core.checks import Error, Warning, register
from django.core.exceptions import ImproperlyConfigured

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
