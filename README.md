# fmc-django

Codice comune dei progetti Django di FMC-info (regole K03-K09 di fmc-standards). Pubblico: dentro solo codice generico, mai dati dei clienti, segreti o indirizzi.

## Installazione in un progetto

Dalla release, a versione fissata (K04), in `requirements.txt`:

```
fmc-django @ https://github.com/FMC-info/fmc-django/releases/download/v0.3.1/fmc_django-0.3.1-py3-none-any.whl
```

Senza `--hash`: una sola riga con l'hash obbliga pip a volerlo su tutte le dipendenze. Una release pubblicata non si sostituisce mai: una correzione è una versione nuova.

In sviluppo, dalla cartella accanto al progetto (K08): `pip install -e ../fmc-django`. Prima del commit il progetto torna alla riga della release.

## Log di audit

In `INSTALLED_APPS` `"fmc_django.system.log"`; in `MIDDLEWARE`, dopo `AuthenticationMiddleware`, `"fmc_django.system.log.middleware.LogContextMiddleware"`. Nei settings i domini (`FMC_LOG_DOMAINS = {"ACC": "account", ...}`) e, dal `.env`, le durate di conservazione. Le app scrivono solo con `from fmc_django.system.log import log_event` (e gli aiuti `log_created`, `log_updated`, `log_deleted`, `m2m_receiver`, `bulk_operation`); `cleanup_old_logs` va schedulato. Frase leggibile di ogni riga (campo `message` dell'API, composto alla lettura nella lingua della richiesta): `track_model("CMP", Service, messages=LogMessages(created=_("Created the service %(name)s"), updated=_("Edited the service %(name)s: %(fields)s"), deleted=_("Deleted the service %(name)s")))` (`%(name)s` è `«Nome»` o `#id` per i modelli con dati personali); per i codici propri `LogCode(..., message=_("Login failed for user #%(user)s from %(ip)s"))` e `log_event(code, action, params={"user": 7, "ip": "93.40.12.8"})` (solo numeri, id, indirizzi e scelte, mai dati personali); testi pronti in `fmc_django.auth.log_messages` e `REJECTION_MESSAGES`. Il testo inglese salvato fa da chiave della traduzione (se cambia, le righe vecchie restano in inglese); il frontend mostra `message` come testo, mai come HTML; i `LogCode` si confrontano con `.code`, non si usano come chiavi di dizionario o in un insieme. L'API di sola lettura (staff e superuser) si monta sotto il prefisso di gestione: `path("api/manage/system/", include("fmc_django.system.log.urls"))`.

## Accesso e doppia chiave

In `INSTALLED_APPS` `"fmc_django.auth"`; il modello Utente del progetto eredita dalla base astratta di `fmc_django.auth.models`. Gli URL si includono sotto `/api/auth/`: `path("api/auth/", include("fmc_django.auth.urls"))`. Nei `DEFAULT_THROTTLE_RATES` servono gli scope `login_ip`, `login_user`, `password_reset_ip`, `password_reset_email`, `password_reset_confirm`, `password_change` e `mfa_verify`. Log ed email li collega il progetto ai segnali di `fmc_django.auth.signals`.

La doppia chiave è spenta finché il `.env` non accende `MFA_TOTP_ACT` (serve anche `SETTINGS_ENCRYPTION_KEY`) o `MFA_PASSKEY_ACT` (servono `MFA_PASSKEY_RP_ID` e `MFA_PASSKEY_ORIGINS`); obbligo e metodi per gruppo con `MFA_REQUIRED_*` e `MFA_METHODS_*`. I codici sbagliati hanno un limite per ticket (5) e uno per utente su tutti i ticket: `MFA_USER_MAX_FAILURES` errori (default 10) in `MFA_USER_FAILURE_SECONDS` secondi (default 3600), poi 429 fino alla fine della finestra; valori minori di 1 fermano l'avvio con `fmc_auth.E004`. Spegnere un metodo (`MFA_TOTP_ACT` o `MFA_PASSKEY_ACT`) fa entrare con la sola password chi aveva solo quel metodo: è voluto, e il controllo `fmc_auth.W002` (tag `database`, quindi con `check --database default` o all'avvio dei test e di `migrate`) lo segnala con il numero di utenti coinvolti. Lo sblocco dello staff si monta sulla gestione utenti del progetto con `mfa.remove_all(user)` e il segnale `mfa_reset`.

## Compatibilità (K09)

| fmc-django | Python | Django | Django REST framework |
|---|---|---|---|
| 0.x | 3.13 - 3.14 | 6.0 | 3.17 - 3.18 (dalla 0.3.4) |

## Sviluppo

```
pip install -e . "ruff==0.14.5"
python runtests.py
ruff check . && ruff format --check .
```

Per i test su PostgreSQL (come il job `test-postgres` della CI, l'unico dove girano i test di concorrenza): `FMC_TEST_DB=postgres` con `FMC_TEST_DB_NAME`, `FMC_TEST_DB_USER`, `FMC_TEST_DB_PASSWORD`, `FMC_TEST_DB_HOST`, `FMC_TEST_DB_PORT` (default `fmc_django`, `postgres`, vuota, `localhost`, `5432`) e `psycopg` installato.

I comandi sono uguali su Windows e su Linux. Cambia solo l'attivazione del virtualenv: `.venv\Scripts\activate` (cmd), `.venv\Scripts\Activate.ps1` (PowerShell) o `source .venv/bin/activate` (Linux, Git Bash: `source .venv/Scripts/activate`). Le migrazioni delle app del pacchetto si generano con `DJANGO_SETTINGS_MODULE=tests.settings python -m django makemigrations <etichetta>` (su cmd: `set DJANGO_SETTINGS_MODULE=tests.settings` prima).

## Rilascio

1. Versione in `pyproject.toml` e sezione `## X.Y.Z (data)` in `CHANGELOG.md`, sul ramo `main`.
2. Tag `vX.Y.Z` su `main` e push del tag: `release.yml` prova, costruisce e pubblica wheel, sorgente e `SHA256SUMS` nella release.
3. Nei progetti la versione si cambia con `/fmc:aggiorna-standard` (K07).

Versioni `MAJOR.MINOR.PATCH`: MAJOR quando un progetto deve cambiare il suo codice (compreso alzare la versione minima di Django o Python), MINOR per funzioni nuove, PATCH per correzioni.

Una release già pubblicata non si sostituisce: `release.yml` si ferma se esiste già. Il classificatore `Private :: Do Not Upload` impedisce di caricare il pacchetto su PyPI per errore.

## Licenza

Tutti i diritti riservati (vedi `LICENSE`): il repository è pubblico solo perché le build non abbiano bisogno di credenziali.
