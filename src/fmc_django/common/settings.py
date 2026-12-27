"""Lettura delle impostazioni del pacchetto (FMC_* e MFA_* di auth.md) con il loro default.

Unico punto in cui il pacchetto legge i settings del progetto: così i default stanno in un posto solo.
"""

from django.conf import settings

DEFAULTS = {
    # Domini del log del progetto, {sigla di 3 lettere: descrizione} (K06, L02).
    "FMC_LOG_DOMAINS": {},
    # Project areas that are not tables, besides codes.SUBSYSTEMS: {two capital letters: description}; never DB.
    "FMC_LOG_SUBSYSTEMS": {},
    # Object codes of the project's tables (L33), {"app_label.Model": "CL"}: needed by every tracked table.
    "FMC_LOG_OBJECTS": {},
    # Dominio del log di ogni app che serve una richiesta rifiutata (gestore delle eccezioni, L12):
    # {prefisso del modulo della vista: dominio}, es. {"apps.registry": "REG"}. Una vista può dichiarare
    # il suo con l'attributo `log_domain`; senza né l'uno né l'altro vale FMC_LOG_SYSTEM_DOMAIN.
    "FMC_LOG_APP_DOMAINS": {},
    # Verbi propri del progetto, oltre a quelli comuni di writing.ACTIONS (L18).
    "FMC_LOG_ACTIONS": (),
    # Modulo dei codici propri (L01) che il comando log_codes stampa: il posto fissato dalla regola.
    "FMC_LOG_CODES_MODULE": "common.log_codes",
    # Conservazione (L21): giorni per le righe I e per quelle W, E, S, F; il progetto li passa dal .env.
    "FMC_LOG_RETENTION_DAYS": 365,
    "FMC_LOG_ERROR_RETENTION_DAYS": 730,
    # L21: days for every row of the system domain, any severity; 0, None or a negative value keeps them forever.
    "FMC_LOG_SYSTEM_RETENTION_DAYS": 1825,
    # Dominio di sistema: le sue righe hanno la durata qui sopra, non le altre due.
    "FMC_LOG_SYSTEM_DOMAIN": "SYS",
    # Codice (es. "SYSLG10I") della riga di riepilogo di cleanup_old_logs; None: nessuna riga.
    "FMC_LOG_CLEANUP_CODE": None,
    # Dominio del log delle modifiche alle Impostazioni (fmc_django.system.settings).
    "FMC_SETTINGS_LOG_DOMAIN": "SYS",
    # Codice (es. "SYSIS11I") della riga di riepilogo di rotate_encryption_key; None: nessuna riga.
    "FMC_SETTINGS_ROTATE_CODE": None,
    # Backend della casella delle Impostazioni; i test lo cambiano per non aprire connessioni SMTP.
    # D37: the package's SMTP backend, where a recipient refused by the server is an error.
    "FMC_APP_EMAIL_BACKEND": "fmc_django.system.settings.backends.SMTPBackend",
    # Doppia chiave (AU02, AU03): interruttori dei metodi, spenti di default (E05).
    "MFA_TOTP_ACT": False,
    "MFA_PASSKEY_ACT": False,
    # Per gruppo: obbligatoria o no, e metodi ammessi ("totp", "passkey" o tutti e due).
    "MFA_REQUIRED_SUPERUSER": False,
    "MFA_REQUIRED_STAFF": False,
    "MFA_REQUIRED_USERS": False,
    "MFA_METHODS_SUPERUSER": ("totp", "passkey"),
    "MFA_METHODS_STAFF": ("totp", "passkey"),
    "MFA_METHODS_USERS": ("totp", "passkey"),
    # Passkey: dominio (senza porta) e indirizzi completi da cui arrivano le richieste.
    "MFA_PASSKEY_RP_ID": "",
    "MFA_PASSKEY_RP_NAME": "",
    "MFA_PASSKEY_ORIGINS": (),
    # Errori di codice per utente, su tutti i ticket: oltre il limite il secondo passo si rifiuta
    # fino alla fine della finestra (fissa dal primo errore, in secondi).
    "MFA_USER_MAX_FAILURES": 10,
    "MFA_USER_FAILURE_SECONDS": 3600,
    # Seconds of the ticket of the first setup at login; the one of the second step stays at 180.
    "MFA_SETUP_TICKET_SECONDS": 900,
    # Nome mostrato nell'app del codice (issuer dell'URI otpauth://).
    "MFA_TOTP_ISSUER": "",
    # Nomi di rotta del progetto in più, con ogni metodo, che chi ha la password provvisoria può chiamare prima
    # del cambio. Il middleware ammette già da solo cambio della password, uscita, cookie CSRF, configurazione
    # dell'accesso e la sola lettura del profilo "auth-me" (PasswordChangeRequiredMiddleware).
    "FMC_AUTH_PASSWORD_CHANGE_ALLOWED": (),
    # Indirizzi e coordinate (fmc_django.common.integrations.geocoding): interruttore spento di default (E05);
    # il progetto lo accende dal .env. Il fornitore è `photon`, l'unico che c'è.
    "GEOCODER_ACT": False,
    "GEOCODER_DRIVER": "photon",
    "GEOCODER_URL": "",
    # Secondi di attesa per la connessione e per ogni lettura.
    "GEOCODER_TIMEOUT": 3,
    # Punto (latitudine e longitudine, due numeri) intorno a cui ordinare i suggerimenti di indirizzo: le
    # coordinate sono del progetto, il pacchetto non ne ha. None: nessuna preferenza.
    "GEOCODER_BIAS_LAT": None,
    "GEOCODER_BIAS_LON": None,
    # Modulo dei settings di produzione: i controlli che valgono solo lì si accendono quando
    # DJANGO_SETTINGS_MODULE è questo (mai dal valore di DEBUG).
    "FMC_PRODUCTION_SETTINGS_MODULE": "config.settings.prod",
    # Codice (es. "SYSEX04S") della riga che scrive un guasto del servizio; None: SYS + EX + 04 + S.
    "FMC_GEOCODER_LOG_CODE": None,
    # Paginazione delle liste (CustomPagination), letta a ogni richiesta: dimensione di default, minimo
    # e massimo che il client può chiedere con `page_size`.
    "DEFAULT_PAGE_SIZE": 50,
    "DEFAULT_MIN_PAGE_SIZE": 10,
    "DEFAULT_MAX_PAGE_SIZE": 500,
    # Peso massimo di un file caricato, in MB (MaxUploadSizeValidator).
    "UPLOAD_MAX_SIZE_MB": 5,
    # D14: hours a queued system email is retried (fmc_django.system.mail), unless it expires before.
    "EMAIL_RETRY_HOURS": 24,
}


def fmc_setting(name):
    """Value of a package setting: the project's one if set, otherwise the default."""
    if name not in DEFAULTS:
        raise KeyError(f"Unknown fmc-django setting: {name}")
    return getattr(settings, name, DEFAULTS[name])
