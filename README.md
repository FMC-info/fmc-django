# fmc-django

Codice comune dei progetti Django di FMC-info (regole K03-K09 di fmc-standards). Pubblico: dentro solo codice generico, mai dati dei clienti, segreti o indirizzi.

## Installazione in un progetto

Dalla release, a versione fissata (K04), in `requirements.txt`:

```
fmc-django @ https://github.com/FMC-info/fmc-django/releases/download/v0.5.0/fmc_django-0.5.0-py3-none-any.whl
```

Senza `--hash`: una sola riga con l'hash obbliga pip a volerlo su tutte le dipendenze. Una release pubblicata non si sostituisce mai: una correzione è una versione nuova.

In sviluppo, dalla cartella accanto al progetto (K08): `pip install -e ../fmc-django`. Prima del commit il progetto torna alla riga della release.

## Log di audit

In `INSTALLED_APPS` `"fmc_django.system.log"`; in `MIDDLEWARE`, dopo `AuthenticationMiddleware`, `"fmc_django.system.log.middleware.LogContextMiddleware"`. Nei settings i domini (`FMC_LOG_DOMAINS = {"ACC": "account", ...}`) e, dal `.env`, le durate di conservazione. Le app scrivono solo con `from fmc_django.system.log import log_event` (e gli aiuti `log_created`, `log_updated`, `log_deleted`, `m2m_receiver`, `bulk_operation`); `cleanup_old_logs` va schedulato. Frase leggibile di ogni riga (campo `message` dell'API, composto alla lettura nella lingua della richiesta): `track_model("CMP", Service, messages=LogMessages(created=_("Created the service %(name)s"), updated=_("Edited the service %(name)s: %(fields)s"), deleted=_("Deleted the service %(name)s")))` (`%(name)s` è `«Nome»` o `#id` per i modelli con dati personali); per i codici propri `LogCode(..., message=_("Login failed for user #%(user)s from %(ip)s"))` e `log_event(code, action, params={"user": 7, "ip": "93.40.12.8"})` (solo numeri, id, indirizzi e scelte, mai dati personali); testi pronti in `fmc_django.auth.log_messages` e `REJECTION_MESSAGES`. Il testo inglese salvato fa da chiave della traduzione (se cambia, le righe vecchie restano in inglese); il frontend mostra `message` come testo, mai come HTML; i `LogCode` si confrontano con `.code`, non si usano come chiavi di dizionario o in un insieme. L'API di sola lettura (staff e superuser) si monta sotto il prefisso di gestione: `path("api/manage/system/", include("fmc_django.system.log.urls"))`.

## Filtri delle liste (`filter_map`)

`fmc_django.common.filters.FilterMapMixin` applica alla lista (e al dettaglio) i parametri della query dichiarati in `filter_map`: parametro → lookup dell'ORM, o una tupla di lookup in OR. Il mixin non ordina: la base del progetto aggiunge l'ordinamento totale dopo di lui.

```python
from fmc_django.common.filters import FilterMapMixin, apply_filter_map

class ContractViewSet(FilterMapMixin, viewsets.ModelViewSet):
    filter_map = {
        "company": "company_id",                     # ?company=7
        "active": "is_active",                       # ?active=1 (solo 1 e 0)
        "from": "started_at__date__gte",             # ?from=2026-01-31 (solo ISO)
        "search": ("title__icontains", "company__name__icontains"),   # OR
        "code": "code__ilike",                       # ?code=ACC*01I
    }
```

Parametro assente o vuoto: ignorato; ripetuto: vale l'ultimo. Il testo si converte secondo il campo prima di filtrare e un valore che non si converte risponde `400` sul parametro (interi dentro l'intervallo della colonna, date ISO, decimali con le cifre del campo, durate `HH:MM`, valori delle `choices`, byte nullo sempre rifiutato...). In una tupla in OR escono i campi a cui il valore non si adatta; `400` solo se nessuno lo accetta. Un lookup dichiarato male (campo inesistente, `regex`, `in`, `range`) solleva `ImproperlyConfigured` a ogni richiesta, anche senza il parametro. Le regole complete sono nel docstring di `filters.py`; `apply_filter_map(queryset, params, filter_map)` lo fa fuori da una vista.

## Ricerca con jolly (`ilike`)

Il lookup `ilike` è registrato su `CharField` e `TextField` (lo fanno i `ready()` delle app del pacchetto; si registra anche importando `fmc_django.common.filters`): `*` qualsiasi sequenza anche vuota, `%` esattamente un carattere, `_` un trattino basso letterale; il pattern copre tutto il valore e non distingue le maiuscole.

```python
Log.objects.filter(code__ilike="ACC*01I")   # ACCDB01I, ACCAU01I
Log.objects.filter(code__ilike="ACCDB0%I")  # un solo carattere al posto del %
```

Il SQL è `UPPER(colonna) LIKE UPPER(pattern) ESCAPE '\'`, uguale su SQLite e PostgreSQL. SQLite mette maiuscole solo le lettere ASCII: lì `é` e `É` non coincidono. Il valore deve essere un testo, non un'espressione. `has_wildcards(testo)` dice se c'è un jolly. Il filtro `code` dell'API dei log lo usa quando il valore ha `*` o `%`; senza resta un confronto esatto.

## Elenco dei codici del log

`python manage.py log_codes` stampa su stdout domini, sottosistemi, severità, codici riservati (con `*` al posto del dominio) e codici del progetto con severità, nome della costante e frase inglese. I codici del progetto sono le costanti `LogCode` del modulo `FMC_LOG_CODES_MODULE` (default `"common.log_codes"`): se manca con il default il comando stampa tutto il resto e avvisa che non ci sono codici del progetto; se è impostato a mano e manca, errore.

## Durate `HH:MM`

```python
from fmc_django.common.durations import format_duration, parse_duration
from fmc_django.common.serializers import HoursMinutesField

format_duration(timedelta(hours=125, minutes=30))   # "125:30"; arrotonda al minuto; None -> "00:00"
parse_duration("02:30")                              # timedelta; ValueError se il formato è sbagliato

class HourlySerializer(serializers.ModelSerializer):
    time_taken = HoursMinutesField(label=_("Duration"), help_text="HH:MM", max_value=timedelta(hours=24))
    overtime = HoursMinutesField(required=False, default="00:00", min_value=timedelta(0))
```

`HoursMinutesField` è un `CharField` (OPTIONS dice `string`) che legge e scrive `HH:MM` e salva un `timedelta`; non accetta `max_length`, `min_length` né `allow_blank` (con `allow_null=True` il testo vuoto è `None`). Se il testo ricevuto è quello che si mostra per il valore già salvato (secondi compresi), il valore resta intatto: salvare un form senza toccare la durata non cambia il dato né scrive righe nel log. Si dichiara a mano: i `DurationField` dei modelli non sono mappati in automatico.

## Accesso e doppia chiave

In `INSTALLED_APPS` `"fmc_django.auth"`; il modello Utente del progetto eredita dalla base astratta di `fmc_django.auth.models`. Gli URL si includono sotto `/api/auth/`: `path("api/auth/", include("fmc_django.auth.urls"))`. Nei `DEFAULT_THROTTLE_RATES` servono gli scope `login_ip`, `login_user`, `password_reset_ip`, `password_reset_email`, `password_reset_confirm`, `password_change` e `mfa_verify`. Log ed email li collega il progetto ai segnali di `fmc_django.auth.signals`.

La doppia chiave è spenta finché il `.env` non accende `MFA_TOTP_ACT` (serve anche `SETTINGS_ENCRYPTION_KEY`) o `MFA_PASSKEY_ACT` (servono `MFA_PASSKEY_RP_ID` e `MFA_PASSKEY_ORIGINS`); obbligo e metodi per gruppo con `MFA_REQUIRED_*` e `MFA_METHODS_*`. I codici sbagliati hanno un limite per ticket (5) e uno per utente su tutti i ticket: `MFA_USER_MAX_FAILURES` errori (default 10) in `MFA_USER_FAILURE_SECONDS` secondi (default 3600), poi 429 fino alla fine della finestra; valori minori di 1 fermano l'avvio con `fmc_auth.E004`. Spegnere un metodo (`MFA_TOTP_ACT` o `MFA_PASSKEY_ACT`) fa entrare con la sola password chi aveva solo quel metodo: è voluto, e il controllo `fmc_auth.W002` (tag `database`, quindi con `check --database default` o all'avvio dei test e di `migrate`) lo segnala con il numero di utenti coinvolti. Lo sblocco dello staff si monta sulla gestione utenti del progetto con `mfa.remove_all(user)` e il segnale `mfa_reset`.

## Indirizzi e coordinate (Photon)

In `INSTALLED_APPS` `"fmc_django.common.integrations.geocoding"` (porta il controllo dei settings e le traduzioni; senza tabelle né migrazioni). Dal `.env`: `GEOCODER_ACT` (spento di default, E05), `GEOCODER_DRIVER` (`photon`, l'unico), `GEOCODER_URL` (indirizzo http o https del servizio) e `GEOCODER_TIMEOUT` (3 secondi per la connessione e per ogni lettura). Con `GEOCODER_ACT` acceso e `GEOCODER_URL` vuoto o non http/https il controllo `fmc_geocoding.E001` è un errore: ferma `migrate`, `check`, `runserver` e i test, quindi l'avvio di un'immagine che parte con `migrate` (gunicorn da solo non lancia i controlli). `E002`: driver sconosciuto; `E003`: timeout non positivo.

```python
from fmc_django.common.integrations.geocoding import (
    AddressNotFound, GeocoderUnavailable, classify_area, is_enabled, is_municipality, locate_address,
)

if is_enabled():
    try:
        location = locate_address("Via Alberto Gabellini, 15", "20832", "Desio")  # country="IT"
    except (AddressNotFound, GeocoderUnavailable) as exc:
        raise ValidationError(str(exc.user_message))   # testo tradotto, senza indirizzo né URL
    location.latitude, location.longitude, location.precision   # Decimal a 7 decimali; "number" o "street"
is_municipality("Meda")        # True: un risultato dei comuni ha esattamente quel nome
classify_area("Milano Nord")   # "place" (AREA_CITY / AREA_PLACE)
```

- `locate_address(street, zip_code, city, country="IT", *, log=True)` trova l'indirizzo solo se il risultato ha la stessa città (senza accenti, maiuscole, apostrofi), lo stesso CAP se il servizio lo dà, la stessa via e lo stesso paese. Una frazione o un quartiere scritti come città valgono **solo se Photon dà un CAP e coincide con quello scritto**. La via ha le stesse parole significative (tipo di via, articoli e civico esclusi; «V.le», «P.za», «C.so», «S.», «G.», «IV», «I Maggio» e «Quattro» si equivalgono; «Via» non è «Piazza»); sono ammesse parole in più **davanti** all'ultima (nome di battesimo o titolo: «Via Cavour» è «Via Camillo Benso di Cavour», «Via Mameli» è «Via Goffredo Mameli») a meno che siano qualificatori (`QUALIFIERS`: nuova, vecchia, antica, alta, bassa, nord, sud, inferiore, san, santa, privata, provinciale, ponte, villa, porta, borgo, bis, numeri...: «Via Roma» non è «Via Nuova Roma»); parole **dietro** solo se l'ultima scritta è un nome di persona da solo (`ALONE_NAMES`: «Via Dante» è «Via Dante Alighieri»; «Via Roma» non è mai «Via Roma Antica»), oppure un solo numero dopo il nome di un regnante o di un papa (`SOVEREIGNS`: «Corso Vittorio Emanuele» è «… Emanuele II», «Via Papa Giovanni» è «… Giovanni XXIII»; «Via Roma» non è «Via Roma II»). Nel verso opposto («Via Giuseppe Mazzini» scritta, «Via Mazzini» in OSM) vale se le parole scritte in più stanno davanti e non sono qualificatori, con punteggio più basso. A parità vince il nome identico («Via Monte Grappa» scritta «Via Grappa» è rifiutata: monte è un qualificatore). Il civico trovato vince; se OSM non lo conosce vale il centro della via (`precision="street"`). Negozi, chiese e fermate con un nome simile non contano come via.
- Esiti: `AddressNotFound` (non trovato o non coincidente: non è un guasto, non si scrive niente nel log), `GeocoderUnavailable` (timeout, connessione, errore o redirect HTTP, JSON non valido o di forma inattesa, risposta oltre 1 MiB; ha `reason` e `status`), `GeocoderDisabled` (`GEOCODER_ACT` spento: controllare prima `is_enabled()`). Tutte derivano da `GeocoderError`; nessuna contiene l'indirizzo o l'URL.
- Il guasto si scrive nel log (categoria S, `SYSEX04S`, dominio `FMC_LOG_SYSTEM_DOMAIN`, o il codice di `FMC_GEOCODER_LOG_CODE`; frase leggibile it/en) con solo `reason` e `status`; non fallisce mai se il log non si scrive. La riga sta nella transazione del chiamante, dentro un suo savepoint: se il chiamante fa rollback (un errore di validazione con `ATOMIC_REQUESTS`) la riga si perde. Chi la vuole sempre chiama con `log=False` e, fuori dalla transazione, `geocoding.log_failure(exc)`; meglio ancora chiamare il servizio fuori da `atomic`.
- Rete: libreria standard (`http.client`), nessuna dipendenza nuova. Nessun redirect seguito, nessun proxy dell'ambiente, User-Agent generico, risposta letta fino a 1 MiB. **Tempo**: dopo la connessione l'intera chiamata (intestazioni e corpo) dura al massimo 2 volte `GEOCODER_TIMEOUT`: un timer chiude il socket, quindi un server che manda un byte alla volta non la tiene aperta (provato con un server locale). **Non limitati dal totale**: la risoluzione DNS (`getaddrinfo` non si interrompe) e ogni tentativo di connessione, che dura al massimo `GEOCODER_TIMEOUT` per indirizzo; con un indirizzo IP o un nome della rete dei container il DNS non pesa. Con un indirizzo non trovato alla prima ricerca ne parte una seconda per sole vie (al massimo due chiamate, quindi fino a 4 volte il timeout).
- Il civico si toglie da «snc», «s.n.c.», «sn», «s.n.» (civico assente) e da interno, scala, piano, palazzo dopo il numero («Via Roma 10 int. 3» è il civico 10; «Via Torre 5», «Via Scala 4» restano vie). «10 bis» e «10 A» sono civici; di un intervallo («10-12», «10/12») vale uno dei due estremi trovato, altrimenti il centro della via. Con un host IPv6 la porta è sempre esplicita e con https i certificati e il nome dell'host sono verificati.
- Limiti noti: il CAP deve coincidere con quello che OSM ha sul tratto di via (un CAP generico come «20100» a Milano, o uno che nessun tratto ha, come «20125» per Viale Monza, non coincide: non trovato); «Via» scritto per un «Corso» non coincide; una via con parole in più dopo il nome («Via Roma» contro «Via Roma Antica») o con un qualificatore davanti («Via Nuova Roma») è un'altra via e non vale; le parole dietro valgono solo dopo uno dei nomi da solo di `ALONE_NAMES` (dante, leonardo, michelangelo, raffaello, cristoforo, galileo, giotto, tiziano, donatello, caravaggio: altri casi, come «Via Marco» per «Via Marco Polo», danno non trovato); i numeri in lettere sono capiti fino a 31 e i romani fino a 39. I suggerimenti mentre si scrive non ci sono ancora.
- Il nome del servizio (`GEOCODER_*`, `GeocoderUnavailable`, un modulo per fornitore) è quello dell'integrazione dei progetti: chi ne ha una propria passa al pacchetto cambiando l'import.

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
