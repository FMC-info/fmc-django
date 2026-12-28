# fmc-django

Codice comune dei progetti Django di FMC-info (regole K03-K09 di fmc-standards). Pubblico: dentro solo codice generico, mai dati dei clienti, segreti o indirizzi.

## Installazione in un progetto

Dalla release, a versione fissata (K04), in `requirements.txt`:

```
fmc-django[exports,images] @ https://github.com/FMC-info/fmc-django/releases/download/v0.9.0/fmc_django-0.9.0-py3-none-any.whl
```

Gli extra sono facoltativi: `exports` (openpyxl e reportlab) per gli elenchi in xlsx e PDF, `images` (pillow) per `AspectRatioValidator`. Senza extra: `fmc-django @ <stesso indirizzo>`.

Senza `--hash`: una sola riga con l'hash obbliga pip a volerlo su tutte le dipendenze. Una release pubblicata non si sostituisce mai: una correzione è una versione nuova.

In sviluppo, dalla cartella accanto al progetto (K08): `pip install -e ../fmc-django`. Prima del commit il progetto torna alla riga della release.

## Passare alla 0.9.0

Per un sito su 0.8.4, in quest'ordine. Il pacchetto non chiede migrazioni ai modelli del progetto.

0. **Partita IVA, prima di installare la 0.9.0**: i nomi e i codici vecchi non esistono più. Si cercano nel codice, nelle migrazioni, nel frontend e nei test del sito (`partita_iva`) e si cambiano:

   | Prima | Dalla 0.9.0 |
   |---|---|
   | `validate_partita_iva` | `validate_italian_vat_number` |
   | `partita_iva_check_digit` (funzione) | `italian_vat_check_digit` |
   | codice `invalid_partita_iva` | `invalid_vat_number` |
   | codice `partita_iva_check_digit` | `vat_number_check_digit` |

   Una migrazione che importa il nome vecchio va sistemata **prima** di adottare la 0.9.0: con il pacchetto nuovo non si carica.

1. **Requisiti insieme**: la riga della release `v0.9.0` in `requirements.txt` e, nello stesso lavoro, `@fmc/ui` 0.9.0. Con la doppia chiave o con il pannello Utenti di `@fmc/ui` i due pacchetti si aggiornano **insieme**: con un frontend precedente attivazione, rimozione, codici di riserva e sblocco (il pulsante del pannello Utenti, anche a doppia chiave spenta) rispondono 400.
2. **Doppia chiave** (dettagli in «Doppia chiave: password richiesta e tempi»):
   - un frontend proprio, o un test del progetto, che chiama quelle richieste da utente collegato, `mfa-reset` compreso, aggiunge `current_password`;
   - una gestione utenti propria chiede la password nel suo sblocco, con `check_current_password` **e** il limite dei tentativi (`WrongPasswordsOnlyMixin` e `PasswordChangeThrottle`).
3. **Password** (facoltativo, D23): nei settings, al posto dell'elenco scritto a mano,

   ```python
   from fmc_django.common.passwords import password_validators

   AUTH_PASSWORD_VALIDATORS = password_validators(
       min_length=config("PASSWORD_MIN_LENGTH", default=12, cast=int),
       composition=config("PASSWORD_COMPOSITION_ACT", default=False, cast=bool),
   )
   ```

   Si tolgono dall'elenco i quattro validatori di Django (compreso il suo `MinimumLengthValidator`) e i quattro di composizione del pacchetto, che tornano solo con `composition=True`: chi li vuole tenere lo accende. Un validatore proprio del progetto si aggiunge in coda (`password_validators(...) + [{"NAME": "..."}]`). Un elenco di requisiti scritto nel frontend si può leggere da `password_rules` di `GET config/`.
4. **Email di sistema in coda** (facoltativo; esempio completo in «Email in uscita»):
   - `"fmc_django.system.mail"` in `INSTALLED_APPS`, poi `python manage.py migrate`;
   - nei settings `EMAIL_TIMEOUT = 30` (per esempio) e, se serve dal `.env`, `EMAIL_RETRY_HOURS`;
   - in `AppConfig.ready()` un gestore per ogni tipo, con `register_email()`;
   - nei ricevitori dei segnali di `fmc_django.auth.signals` `enqueue()` al posto dell'invio di prima (thread o `on_commit` del progetto, che si tolgono);
   - un ricevitore di `email_delivery_failed` che scrive la riga di Log;
   - un comando del sito che lancia `send_outgoing_emails`, e la sua riga in `deploy/schedule.yml`.
5. **Log**: nelle chiamate a `log_event()` e `bulk_operation()` le chiavi di `data` che non sono campi del modello prendono il nome con `data_labels`. Il frontend mostra `old_display ?? old` e `data_display[chiave] ?? data[chiave]`; un test che confronta per intero `detail` aggiunge `data_display` e `data_labels`.
6. **Impostazioni nuove** (con default: si scrivono, con la riga in `.env.example`, solo se il sito le legge dal `.env`, con `cast=int`):

   | Setting | Default | Cosa dice |
   |---|---|---|
   | `MFA_SETUP_TICKET_SECONDS` | `900` | secondi del ticket della prima configurazione della doppia chiave |
   | `EMAIL_RETRY_HOURS` | `24` | ore per cui un'email in coda si riprova |

7. `python manage.py check` e `python manage.py check --database default`:

   | Controllo | Cosa dice |
   |---|---|
   | `fmc_auth.E008` (errore) | un validatore di `AUTH_PASSWORD_VALIDATORS` non si crea o non ha `validate` o `get_help_text` |
   | `fmc_auth.W006` (avviso) | un validatore legge il database e non lo trova pronto: non si può controllare |
   | `fmc_auth.E004` (errore) | ora anche `MFA_SETUP_TICKET_SECONDS` sotto 1 |
   | `fmc_mail.E001` (errore) | `EMAIL_RETRY_HOURS` non è un intero di almeno 1 |
   | `fmc_mail.W001` (avviso, con il database) | righe in coda di un tipo che nessuno registra |
   | `fmc_mail.W002` (avviso) | `EMAIL_TIMEOUT` vuoto o non fra 1 e 599 secondi |

   I controlli `fmc_mail.*` ci sono solo con l'app delle email installata.

## Log di audit

In `INSTALLED_APPS` `"fmc_django.system.log"`; in `MIDDLEWARE`, dopo `AuthenticationMiddleware`, `"fmc_django.system.log.middleware.LogContextMiddleware"`. Nei settings i domini (`FMC_LOG_DOMAINS = {"ACC": "account", ...}`) e, dal `.env`, le durate di conservazione. Le app scrivono solo con `from fmc_django.system.log import log_event` (e gli aiuti `log_created`, `log_updated`, `log_deleted`, `m2m_receiver`, `bulk_operation`); `cleanup_old_logs` va schedulato. Durate (L21), in giorni: `FMC_LOG_RETENTION_DAYS` (righe I, default 365), `FMC_LOG_ERROR_RETENTION_DAYS` (W, E, S, F, default 730), `FMC_LOG_SYSTEM_RETENTION_DAYS` (dalla 0.8.2: tutte le righe del dominio `FMC_LOG_SYSTEM_DOMAIN`, qualunque severità, default 1825; `0`, `None` o un valore negativo: mai); `--dry-run` conta senza cancellare. Dalla 0.8.4, con `fmc_django.system.settings` installata, un superuser può cambiare le tre durate dalle Impostazioni (vedi «Impostazioni»): un campo compilato vince sul setting, un campo vuoto lo lascia valere; chi le vuole leggere usa `fmc_django.system.log.retention.log_retention_days()`. Le date e ore con fuso entrano nel log nel fuso del sito (`TIME_ZONE`). Un codice è `APP OG NN S`: dominio, oggetto, numero e severità (`REGCL02I`). L'oggetto è una tabella o un'area comune (`FL` file, `ML` posta, `AU` accesso, `EX` servizi esterni, `RQ` richiesta a una vista senza tabella, più quelle del progetto in `FMC_LOG_SUBSYSTEMS`; `DB`, del formato di prima, è vietata). Le sigle delle tabelle del progetto stanno in `FMC_LOG_OBJECTS = {"registry.Client": "CL", ...}` (quelle del pacchetto: `LG` i log, `IS` le Impostazioni): senza sigla gli aiuti di un record sollevano `ValueError`, e una tabella tracciata senza sigla, o una sigla usata due volte, è l'errore `fmc_log.E001`. Un codice messo in `FMC_LOG_CLEANUP_CODE`, `FMC_SETTINGS_ROTATE_CODE` o `FMC_GEOCODER_LOG_CODE` è valido e ha un numero proprio (04-89), per esempio `SYSLG10I`: altrimenti `fmc_log.E002`, e i due comandi si fermano prima di toccare i dati. `reserved(dominio, oggetto, numero)` compone i codici riservati; `01`-`03` solo con la sigla di una tabella. Le righe scritte con il formato di prima (`SYSDB01I`) non si convertono e si leggono e filtrano come le altre. Frase leggibile di ogni riga (campo `message` dell'API, composto alla lettura nella lingua della richiesta): `track_model("CMP", Service, messages=LogMessages(created=_("Created the service %(name)s"), updated=_("Edited the service %(name)s: %(fields)s"), deleted=_("Deleted the service %(name)s")))` (`%(name)s` è il record come in «Nomi dei record», qui sotto); per i codici propri `LogCode(..., message=_("Login failed for user %(record)s from %(ip)s"))` e `log_event(code, action, instance=user, params={"ip": "93.40.12.8"})` (in `params` solo numeri, id, indirizzi e scelte, mai dati personali); testi pronti in `fmc_django.auth.log_messages` e `REJECTION_MESSAGES`. Il testo inglese salvato fa da chiave della traduzione (se cambia, le righe vecchie restano in inglese); il frontend mostra `message` come testo, mai come HTML; i `LogCode` si confrontano con `.code`, non si usano come chiavi di dizionario o in un insieme. L'API di sola lettura (staff e superuser) si monta sotto il prefisso di gestione: `path("api/manage/system/", include("fmc_django.system.log.urls"))`.

**Autore di ogni riga** (L32): mai vuoto. `detail["author_kind"]` dice il tipo e `created_by_name` il nome, nell'ordine: `user` (l'utente autenticato della richiesta o di `log_context(user=...)`: `created_by` e nome utente), `anonymous` (una richiesta, o un utente esplicito, non autenticato: nome `anonymous`), `command` (`log_context(command="...")`, poi il comando di `manage.py`, `django-admin` o `python -m django` che ha avviato il processo: il nome del comando), `system` (tutto il resto, `runserver` compreso: nome `system`). `created_by` resta vuoto salvo che per gli utenti. Un comando o un task lanciato da un altro processo si nomina con `with log_context(command="import_clients"):`; dentro il contesto di un utente l'autore resta l'utente.

**Campi automatici** (L07, L31): `created_by`, `created_at`, `updated_by`, `updated_at` e le copie `created_by_name`/`updated_by_name` non entrano mai fra le modifiche, nemmeno se nominati in `fields=` o passati a mano a `log_updated`/`log_event`; un `update` di soli quelli non scrive righe (né si conta in `bulk_operation`). La copia del record cancellato resta intera. Nella sintesi una cancellazione ha nome e id, `DELETE | 'Rossi 2026' (#128) | Client` (un modello con dati personali resta `'Person #5'`).

**Nomi dei record** (L31): il nome si legge quando il log si mostra (`record_name` e `message`), con una query per modello presente nella pagina, e non si salva mai. Un record che esiste ha il nome di oggi (`str()`), anche per i modelli con dati personali. Se `__str__` legge una relazione, il modello la dichiara con `log_name_related = ("customer",)` (FK e uno-a-uno, passate a `select_related`): mentre `str()` gira il database è chiuso, quindi senza dichiarazione non c'è nessun N+1 ma nemmeno il nome nuovo, e la console avvisa una volta per modello. Una cancellazione non guarda mai il record con lo stesso id: senza dati personali vale il nome salvato; con `gdpr_sensitive_fields` `str()` gira sulla copia salvata e il nome c'è solo se non usa campi oscurati o mancanti; con `gdpr_str_is_personal` mai. Senza nome la frase dice `#id`; le cancellazioni con nome dicono `«Rossi 2026» (#128)`; le richieste rifiutate (90-95) con un record lo nominano (`Deletion blocked by related records (DELETE) · folder «Contracts» · entries: 3`).

**`%(record)s`**: nel messaggio di un codice proprio è il record della riga (la sua `entity` e il suo `object_id`), composto alla lettura: `LogCode("REG", "CL", 4, "I", message=_("Reminder sent for %(record)s"))` con `log_event(code, action, instance=client)`. Usatelo al posto di testi come `#%(customer)s`. Un `params` di nome `record` vince; senza record la riga ripiega su `info`. `LogMessages` continua con `%(name)s`. `describe_row(riga)` senza `name` non fa query (nome salvato, o `#id` per i dati personali).

**Filtri dell'API**: `domain`, `object_code`, `severity`, `code`, `entity`, `object_id`, `action`, `created_by` (id, o `none`), `date_from`, `date_to`, `search`. Una `severity` (o `type`) sconosciuta risponde 400. `code` non distingue le maiuscole, con o senza jolly (vedi «Ricerca con jolly»). `search` cerca il testo in `summary`, `code`, `entity` e nome dell'autore; con un jolly il codice si confronta per intero con il pattern (`search=REGCL0*` trova i codici che iniziano per `REGCL0`), mentre negli altri campi `*` e `%` restano caratteri da cercare.

**Risposta dell'API**: `id, code, domain, domain_display, object_code, object_display, severity, severity_display, entity, entity_display, object_id, record_name, action, summary, message, author_kind, author_display, created_by, created_by_name, created_at, detail` (più, per una versione, `service, subsystem, type, type_display`). `detail` ha sempre `action, info, changes, data, data_display, data_labels, reasons`, senza i campi automatici, con le etichette dei campi nella lingua della richiesta; la riga salvata non cambia (nomi ed etichette: «Dettaglio di una riga», qui sotto). Una sottoclasse di `LogSerializer` che eredita la sua `Meta` ha i nomi per pagina senza altro codice. `GET logs/choices/` (stesso permesso dell'elenco) dà `{domains, objects, severities, entities, users}`, ognuno una lista di `{value, label}` ordinata per etichetta: vocabolario più valori presenti nelle righe (anche quelle vecchie), salvo le severità, solo quelle del vocabolario perché il filtro rifiuta le altre, e utenti con almeno una riga; per cambiarne una si ridefinisce `get_domain_choices()`, `get_object_choices()`, `get_severity_choices()`, `get_entity_choices()` o `get_user_choices()`.

### Dettaglio di una riga (dalla 0.9.0)

```json
{
  "action": "update",
  "info": "Rossi 2026",
  "changes": [
    {"field": "folder", "label": "Cartella", "old": 3, "new": 12, "old_display": "Contratti", "new_display": "#12"},
    {"field": "title", "label": "Titolo", "old": "a", "new": "b"}
  ],
  "data": null,
  "data_display": {},
  "data_labels": {},
  "reasons": null
}
```

**Nomi delle chiavi esterne** (L31). `old` e `new` restano gli id. Una modifica di un campo chiave esterna (o uno a uno) ha in più `old_display` e `new_display`; la copia di un record (`data` di una creazione o cancellazione) ha gli stessi nomi in `data_display`, `{"folder": "Contratti"}`. Il nome si legge quando il log si mostra, con una query per modello nella pagina (la stessa dei nomi dei record), e non si salva mai (L10): è quello di oggi, con le regole di «Nomi dei record» (`log_name_related` compreso). Un record che non esiste più, o senza nome, è `#12`; `null` se quel lato è vuoto o non è un id. Un campo elencato in `gdpr_sensitive_fields`, segreto o con un valore oscurato non ha mai un nome (le due chiavi mancano). Un molti-a-molti resta un elenco di id. Il frontend mostra `old_display ?? old` e `data_display[chiave] ?? data[chiave]`, come testo.

I campi `*_display` portano lo `str()` del record collegato, che per l'utente con accesso per email è l'email: l'API del Log è solo per lo staff, e chi allarga quel permesso espone quei nomi.

**Etichette dei dettagli** (L29). Le chiavi di `data` che non sono campi del modello prendono il nome da chi scrive la riga:

```python
log_event(code, "bulk", data={"ids": [1, 2], "documents": [{"type": "A"}]},
          data_labels={"ids": _("Activity ids"), "documents": _("Removed documents"), "documents.type": _("Type")})

with bulk_operation(code, data_labels={"created": _("Invoices issued")}):
    ...
```

`gettext_lazy` senza contesto e senza segnaposto: in `detail["data_labels"]` della riga si salva il testo inglese, tradotto alla lettura nella lingua della richiesta. Con il punto si nomina una chiave annidata (in un dizionario o negli elementi di una lista). Nella risposta `data_labels` ha una voce per ogni chiave di `data`, più quelle annidate date: vale l'etichetta data con la riga, poi, per le righe `bulk`, quelle del pacchetto per i conteggi (`created`, `updated`, `deleted`, anche sulle righe già scritte), poi il `verbose_name` del campo, infine la chiave stessa. Le righe scritte dal pacchetto (svecchiamento, rotazione della chiave, riordino, vincolo del database) hanno le loro.

**Valori oscurati**: `old`, `new` e `data` contengono il testo fisso `[REDACTED]` (`from fmc_django.system.log import REDACTED`), che non si salva tradotto. Il frontend lo riconosce per uguaglianza e mostra il suo testo; può comparire anche dentro una frase (`message`, `record_name`, `summary`), al posto del solo valore.

### Passare alla 0.8.0

Cosa deve fare un progetto, in quest'ordine:

1. **Sigle delle tabelle**: nei settings, accanto a `FMC_LOG_DOMAINS`, `FMC_LOG_OBJECTS = {"registry.Customer": "CL", ...}`: due lettere maiuscole diverse per ogni tabella tracciata con `track_model()`, per le due tabelle di ogni molti-a-molti collegato con `m2m_receiver()` (la riga è della parte che fa la modifica), per ogni modello passato a mano a `log_created`, `log_updated`, `log_deleted` (questi il controllo non li vede) e per ogni tabella nominata nei codici propri. Vietate `DB`, le aree comuni (`FL`, `ML`, `AU`, `EX`, `RQ`), quelle di `FMC_LOG_SUBSYSTEMS` e le sigle del pacchetto (`LG`, `IS`). `DB` esce anche da `FMC_LOG_SUBSYSTEMS`.
2. **Codici propri** (`common/log_codes.py`): al posto di `"DB"` la sigla della tabella, `LogCode("REG", "DB", 4, "I")` diventa `LogCode("REG", "CL", 4, "I")`. `FL`, `ML`, `AU`, `EX` restano. Un codice usato solo da una migrazione già committata esce dal registro; la migrazione non si tocca (D29). `manage.py check` non trova un codice proprio rimasto nel formato vecchio: lo trova solo `registry_errors()`, che il progetto chiama da un suo test; senza quel test la prima scrittura con quel codice solleva `ValueError`. Vale anche per `reorder_log_code` (il test lo vede solo se è una costante del modulo dei codici).
3. **Codici nei settings**: `FMC_LOG_CLEANUP_CODE` (es. `SYSLG04I`), `FMC_SETTINGS_ROTATE_CODE` (es. `SYSIS04I`), `FMC_GEOCODER_LOG_CODE` (`SYSEX04S` resta).
4. **`reserved()`**: `reserved(dominio, numero, messaggio)` diventa `reserved(dominio, oggetto, numero, messaggio)`, con `object_for(Modello)` o un'area comune. `LogCode(subsystem=...)` diventa `object_code=`.
5. **ORM**: `filter`, `exclude`, `values`, `order_by`, `only` e `update` su `Log` con `domain`, `object_code`, `severity` al posto di `service`, `subsystem`, `type`. Un ricevente proprio di `audit_event` legge le stesse chiavi nuove in `row`. Le migrazioni già committate che copiano righe nel modello storico `Log` non si toccano: vi scrivono e leggono ancora `service`, `subsystem`, `type`, anche quando girano con la `0003` applicata (non `filter()` con quei nomi).
6. **Paginazione**: `fmc_django.common.pagination.CustomPagination` (era `paginations`).
7. **`__str__` che legge una relazione**: il modello dichiara `log_name_related = ("customer",)`, altrimenti nella pagina dei log manca il nome di oggi e la console avvisa.
8. **Frasi con `#%(customer)s`**: `%(record)s` e `instance=` in `log_event()`. Vale anche per le frasi di `fmc_django.auth.log_messages`: ogni riga che ne usa una passa l'utente con `instance=user`, o mostra `info`. Il modello Utente del progetto deve elencare in `gdpr_sensitive_fields` il campo di accesso e l'email, altrimenti il suo `__str__` (email o nome utente) finisce in `summary` e in `detail.info` della riga. Una riga di `bulk_operation()` su una tabella con dati personali non mostra `info`: al codice serve una frase (`message=`), con `object_id=` per `%(record)s`, i conteggi `%(created)s`, `%(updated)s`, `%(deleted)s` e i valori di `params=`.
9. **API dei log**: chi legge dal `detail` della risposta chiavi diverse da `action, info, changes, data, data_labels, reasons` non le trova più; i motivi di un rifiuto stanno in `reasons`, non in `data.fields`.
10. `python manage.py migrate` (`fmc_log.0003`: solo nomi Django e commenti, nessuna colonna rinominata; si torna indietro), poi `python manage.py check`:

    | Controllo | Cosa dice |
    |---|---|
    | `fmc_log.E001` (errore) | una tabella tracciata senza sigla, una sigla doppia, malfatta, comune o `DB` |
    | `fmc_log.E002` (errore) | un codice dei settings non valido: lo svecchiamento e la rotazione della chiave si fermano prima di toccare i dati |

11. **Test**: codici con `DB`, autore vuoto (ora `anonymous`, il comando o `system`), `detail["data"]["fields"]`, sintesi delle cancellazioni (`'Nome' (#id)`).

Facoltativi: `PhoneFieldsMixin` e `AuditFieldsMixin` (vedi «Basi delle API»). I nomi vecchi (`service`, `subsystem`, `type`, `type_display` nell'API e nei filtri, gli attributi del modello, `paginations`) valgono solo per questa versione; attributi e modulo avvisano con `DeprecationWarning`.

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
Log.objects.filter(code__ilike="ACC*01I")   # ACCCL01I, ACCFT01I
Log.objects.filter(code__ilike="ACCCL0%I")  # un solo carattere al posto del %
```

Il SQL è `UPPER(colonna) LIKE UPPER(pattern) ESCAPE '\'`, uguale su SQLite e PostgreSQL. SQLite mette maiuscole solo le lettere ASCII: lì `é` e `É` non coincidono. Il valore deve essere un testo, non un'espressione. `has_wildcards(testo)` dice se c'è un jolly. Il filtro `code` e la ricerca `search` dell'API dei log lo usano sul codice quando il valore ha `*` o `%`; senza, `code` è un confronto del codice intero (senza distinguere le maiuscole) e `search` cerca una parte del testo.

## Elenco dei codici del log

`python manage.py log_codes` stampa su stdout domini, oggetti (aree comuni e tabelle con la loro etichetta), severità, codici riservati (con `*` al posto di dominio e oggetto, `*01I`, che vale anche come filtro) e codici del progetto con severità, nome della costante e frase inglese. I codici del progetto sono le costanti `LogCode` del modulo `FMC_LOG_CODES_MODULE` (default `"common.log_codes"`): se manca con il default il comando stampa tutto il resto e avvisa che non ci sono codici del progetto; se è impostato a mano e manca, errore.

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

In `INSTALLED_APPS` `"fmc_django.auth"`; il modello Utente del progetto eredita da una delle due basi astratte di `fmc_django.auth.models`, con `class Meta(<Base>.Meta)`: `AbstractEmailUser` (si entra con l'email) o `AbstractUsernameUser` (si entra con il nome utente; nome utente ed email facoltativa unici senza distinguere le maiuscole, con i vincoli `Lower("username")` e `Lower("email")`; l'email serve solo al recupero della password). Con il nome utente accesso, recupero della password e `reset_mfa` non distinguono le maiuscole («MARIO» trova «Mario»), e la gestione degli utenti risponde 400 sul campo `username` a un nome che differisce da un altro solo per le maiuscole. Il campo di accesso delle viste lo decide la base (`USERNAME_FIELD`): con il nome utente login e richiesta del reset chiedono `username` e i segnali `login_failed` e `password_reset_requested` portano `login` (il nome inviato) più `email` (`None` se l'utente non c'è o non ha l'email; per il reset è l'email a cui mandare il link, da `login_field.reset_recipient(valore)`, che restituisce `None` per chi non ha l'email o è disattivato) (la risposta della vista resta la stessa). Gli URL si includono sotto `/api/auth/`: `path("api/auth/", include("fmc_django.auth.urls"))`. `GET config/` (`LoginConfigView`, pubblica, sola lettura) risponde con il campo di accesso e i requisiti della password: vedi «Password» qui sotto. Nei `DEFAULT_THROTTLE_RATES` servono gli scope `login_ip`, `login_user`, `password_reset_ip`, `password_reset_email`, `password_reset_confirm`, `password_change` e `mfa_verify`. `login_ip`, `login_user` (dalla 0.8.2) e `password_change` contano solo i tentativi falliti: la richiesta prende il posto prima della risposta e lo restituisce se la password era giusta (nell'accesso solo una `POST` con risposta sotto 400); nell'accesso restano contati anche il corpo non valido, il metodo non ammesso, `OPTIONS` e il 429. `mfa_verify`, per IP, dalla 0.8.3 restituisce il posto solo alla verifica riuscita del secondo passo (`mfa/verify/`, 204); contano ogni richiesta le opzioni della passkey (`mfa/passkey/login-options/`) e la configurazione di un metodo (con il ticket o da utente collegato), che usano lo stesso contatore. Una vista propria con i limiti dell'accesso mette `FailedLoginsOnlyMixin` (di `fmc_django.auth.throttling`) per primo, altrimenti conta ogni richiesta. Log ed email li collega il progetto ai segnali di `fmc_django.auth.signals`.

Cambio obbligato della password provvisoria: chi entra con una password provvisoria data dallo staff riceve `403` con `code: "password_change_required"` su ogni rotta tranne cambio della password, uscita, cookie CSRF e configurazione `auth-config` (sempre, con ogni metodo) e la lettura del profilo `auth-me` (solo GET, HEAD e OPTIONS: la modifica resta bloccata), finché non la cambia. Il frontend legge così il profilo e la configurazione per aprire la pagina del cambio invece di tornare all'accesso: il serializer del profilo del progetto dichiara `password_change_required = PasswordChangeRequiredField()` (di `fmc_django.auth.serializers`, sola lettura, `true` finché il cambio è obbligato) e la rotta del profilo si chiama `auth-me`. Altre rotte del progetto, con ogni metodo, in `FMC_AUTH_PASSWORD_CHANGE_ALLOWED`, per nome (senza namespace: nomi unici nel progetto); un test elenca le rotte ammesse e fallisce se l'elenco cambia senza aggiornarlo. Il blocco sta in due posti, con lo stesso elenco di rotte:

- **Sessione**: il middleware `"fmc_django.auth.middleware.PasswordChangeRequiredMiddleware"` in `MIDDLEWARE`, subito dopo `AuthenticationMiddleware`, ferma l'utente della sessione su ogni rotta, prima della vista e qualunque cosa la vista faccia: API DRF, admin di Django, viste semplici, percorsi che non esistono. Senza, o messo prima, il controllo `fmc_auth.W003` avvisa; `fmc_auth.W005` avvisa quando in più `DEFAULT_AUTHENTICATION_CLASSES` ha un'autenticazione diversa dalla sessione. La richiesta fermata dal middleware ha la sua riga di log «accesso negato» (dominio di sistema, `AU`, 93), con autore e percorso; una riga che non si può scrivere va in console e il 403 resta.
- **Altre autenticazioni** (Basic, token, una propria): le basi delle viste DRF, quando DRF ha già autenticato l'utente con gli autenticatori della vista; fermano anche la sessione se il middleware manca. Una vista che ridefinisce `initial()` chiama `super()`, altrimenti salta questo controllo. Ogni vista DRF del progetto eredita dalle basi di `fmc_django.common.views` (`APIView`, `GenericAPIView`, le viste generiche, `ViewSet`, `GenericViewSet`, `ReadOnlyModelViewSet`, `ModelViewSet`, e `api_view` per le funzioni) o da quelle di `fmc_django.common.viewsets`; a una vista di terzi si mette davanti il mixin: `class SchemaView(ForcedChangeMixin, SpectacularAPIView)`. Una vista raggiungibile dalle URL che non lo fa è un **errore** (`fmc_auth.E005`): `check`, `runserver`, `migrate` e i test si fermano. Gunicorn da solo non lancia i controlli di Django: `manage.py check` va nella CI e nel rilascio. I router hanno `include_root_view = False` (la vista radice di `DefaultRouter` è di DRF).

Un errore durante il controllo ferma la richiesta con lo stesso 403 e va in console senza dati personali; un errore di autenticazione resta quello di DRF. Costa una query per ogni richiesta di un utente collegato a una rotta non ammessa: la risposta resta sulla richiesta, legata all'utente, e la vista non la richiede (una seconda query solo se la vista autentica un utente diverso da quello della sessione). La password provvisoria scade dopo `PASSWORD_RESET_TIMEOUT`.

La scadenza la fa rispettare il backend di autenticazione, **primo** dell'elenco: `AUTHENTICATION_BACKENDS = ["fmc_django.auth.backends.ModelBackend"]` (è il `ModelBackend` di Django, che in più rifiuta chi ha la provvisoria scaduta e non lascia provare i backend dopo; vale anche per `aauthenticate()` e `request.auser()`). Va nel backend e non solo nella vista di accesso del pacchetto perché la pagina di accesso di Django (anche quella dell'admin), l'autenticazione Basic di DRF e una sessione aperta prima della scadenza passano da `authenticate()` e da `get_user()`: così una provvisoria scaduta non diventa definitiva da nessuna strada, e una sessione già aperta torna anonima alla richiesta dopo la scadenza. Costa una query in più per ogni richiesta con la sessione. Il cambio della password rifiuta la provvisoria scaduta come password attuale. Senza il backend, o con un altro davanti, il controllo `fmc_auth.W004` avvisa che le pagine di accesso diverse da quella del pacchetto la lasciano ancora entrare.

### Password

Nei settings (D23), al posto dell'elenco scritto a mano:

```python
from fmc_django.common.passwords import password_validators

AUTH_PASSWORD_VALIDATORS = password_validators(
    min_length=config("PASSWORD_MIN_LENGTH", default=12, cast=int),
    composition=config("PASSWORD_COMPOSITION_ACT", default=False, cast=bool),
)
```

Sono i quattro validatori di Django (somiglianza con i dati dell'utente, lunghezza minima, password comuni, solo numeri), con la lunghezza di `fmc_django.common.validators.MinimumLengthValidator`: è quello di Django con il messaggio di errore che i suoi cataloghi traducono (con quello di Django «password troppo corta» esce in inglese). `composition=True` aggiunge i quattro di composizione del pacchetto (caratteri speciali, maiuscole, minuscole, numeri). La password provvisoria dello staff è di 19 caratteri, di più quando il minimo li supera (24 con minimo 20-24).

**`GET /api/auth/config/`** (anonima, sola lettura, senza query né righe di log):

```json
{
  "login_field": "username",
  "password_rules": [
    {"rule": "similarity", "text": "La tua password non può essere troppo simile alle altre tue informazioni personali."},
    {"rule": "minlength", "value": 12, "text": "La tua password deve contenere almeno 12 caratteri."},
    {"rule": "common", "text": "La tua password non può essere una password comunemente usata."},
    {"rule": "numeric", "text": "La tua password non può essere interamente numerica."}
  ]
}
```

`login_field` (`email` o `username`) dice al frontend se scrivere «Email» o «Nome utente». `password_rules` segue i validatori attivi, nel loro ordine, con `text` (il testo di aiuto del validatore) nella lingua della richiesta:

| `rule` | Validatore | `value` |
|---|---|---|
| `similarity` | somiglianza con i dati dell'utente (Django) | |
| `minlength` | lunghezza minima (Django o pacchetto) | il minimo, sempre |
| `common` | password comuni (Django) | |
| `numeric` | non solo numeri (Django) | |
| `uppercase`, `lowercase`, `digit` | maiuscole, minuscole, numeri (pacchetto) | `min_count`, solo se diverso da 1 |
| `special` | caratteri speciali (pacchetto) | |
| `text` | ogni altro validatore, sottoclassi di quelli sopra comprese: si mostra solo `text` | |

I requisiti nel frontend sono un'indicazione: decide il backend, con `400` su `new_password`.

### Passare alla 0.7.0

Cosa deve fare un progetto, in quest'ordine:

1. **Viste DRF sulle basi del pacchetto.** Al posto di `from rest_framework.views import APIView`, `from rest_framework import generics, viewsets` e `from rest_framework.decorators import api_view` si importa da `fmc_django.common.views` (stessi nomi); `@action`, `@permission_classes` e gli altri decoratori restano quelli di DRF. Vale anche per le basi copiate nel progetto (es. `common/viewsets.py`). Nei router `include_root_view = False`. Finché manca una vista, `manage.py check` dà l'errore `fmc_auth.E005` con percorso e classe.
2. **Backend**: `AUTHENTICATION_BACKENDS = ["fmc_django.auth.backends.ModelBackend"]`, primo se ce ne sono altri. Le sessioni aperte con il backend di Django cadono: gli utenti rientrano una volta.
3. **Middleware**: `"fmc_django.auth.middleware.PasswordChangeRequiredMiddleware"` subito dopo `"django.contrib.auth.middleware.AuthenticationMiddleware"`.
4. **Migrazioni**: `python manage.py makemigrations <app dell'Utente>` (solo i commenti delle colonne della base, D62), poi `python manage.py migrate` (la tabella del cambio obbligato e i commenti delle tabelle del pacchetto). SQLite non salva i commenti e Django avvisa per ogni colonna: nei settings di sviluppo e dei test con SQLite `SILENCED_SYSTEM_CHECKS = ["fields.W163", "models.W046"]`, mai in quelli di produzione.
5. `python manage.py check` senza errori né avvisi `fmc_auth`:

   | Controllo | Cosa dice |
   |---|---|
   | `fmc_auth.E005` (errore) | una vista DRF delle URL non eredita dalle basi del pacchetto: lì chi ha la password provvisoria non è bloccato con un'autenticazione diversa dalla sessione |
   | `fmc_auth.E006` (errore) | solo con i settings di produzione (`FMC_PRODUCTION_SETTINGS_MODULE`): `DEBUG` è acceso, quindi le pagine d'errore mostrano le variabili locali, dove può esserci una password provvisoria valida |
   | `fmc_auth.E007` (errore) | solo con i settings di produzione: un handler di `LOGGING` manda le email d'errore in HTML (`include_html`), con le stesse variabili |
   | `fmc_auth.W003` (avviso) | il middleware manca o sta prima di `AuthenticationMiddleware`: le pagine non DRF, e le viste DRF che rispondono prima del controllo delle basi, restano aperte a chi ha la password provvisoria |
   | `fmc_auth.W004` (avviso) | il backend del pacchetto manca o non è il primo: una password provvisoria scaduta apre ancora la sessione |
   | `fmc_auth.W005` (avviso) | come W003, con un'autenticazione DRF di default diversa dalla sessione |
   | `fmc_auth.E008` (errore, dalla 0.9.0) | un validatore di `AUTH_PASSWORD_VALIDATORS` non si crea (`NAME` o `OPTIONS` sbagliati) o non ha `validate` o `get_help_text`: `GET config/`, letta dalla pagina di accesso, risponderebbe 500, e il cambio password fallirebbe |
   | `fmc_auth.W006` (avviso, dalla 0.9.0) | un validatore legge il database e non lo trova pronto (per esempio vuoto, prima di `migrate`): non si può controllare, e l'avvio non si ferma |

6. **Solo per passare all'accesso con il nome utente**: prima della migrazione si cercano nel database i nomi che differiscono solo per le maiuscole (`SELECT lower(username), count(*) FROM <tabella degli utenti> GROUP BY 1 HAVING count(*) > 1`) e si correggono uno per uno: il vincolo li rifiuterebbe.

Gestione degli utenti dello staff (AU13): un viewset che eredita `fmc_django.auth.users.UserManageViewSetBase` (con il `queryset` del progetto e, se servono, i modelli da non contare come tracce in `traces_ignore`) e un serializer che eredita `UserManageSerializerBase` con `Meta.model` e `Meta.fields`, mai `password`. La creazione e l'azione `reset-password` restituiscono una volta sola `temporary_password` (`Cache-Control: no-store`); eliminazione, `reset-password` e, dalla 0.9.0, `mfa-reset` vogliono nel corpo `current_password`, la password di chi agisce (senza, o sbagliata: 400 sul campo; tentativi limitati da `password_change`, lo stesso contatore del cambio password, che conta solo le password sbagliate); la modifica la vuole, allo stesso modo, solo quando cambia l'email di un altro utente (messa, sostituita o tolta; le maiuscole non contano), e a modifica fatta parte il segnale `email_changed` (`user`, `old_email`, `actor`, `lang`, `protocol`), che il progetto collega a un avviso al vecchio indirizzo quando c'era; per chi ha l'email il reset risponde poi 409 finché non arriva anche `{"confirm": true}`, e a reset fatto parte il segnale `password_changed` con `by_staff=True`, per l'avviso via email senza la password; ogni scrittura su un utente sparito nel frattempo, o non più nel `queryset` del progetto, risponde 404; l'eliminazione di chi ha lasciato tracce risponde 409 con `code: "user_has_traces"` (si disattiva con `is_active: false`); `mfa-reset` toglie la doppia chiave. Il log del reset lo scrive il progetto dal segnale `temporary_password_issued` (frasi in `log_messages`).

### Doppia chiave: password richiesta e tempi (dalla 0.9.0)

**Chi usa i componenti della doppia chiave o il pannello Utenti di `@fmc/ui` aggiorna `fmc-django` e `@fmc/ui` insieme alla 0.9.0**: con un frontend precedente attivazione, rimozione, codici di riserva e sblocco rispondono 400.

L'utente collegato con la sessione dà la sua password nel campo `current_password` del corpo (anche delle `DELETE`, in JSON):

| Richiesta | `current_password` |
|---|---|
| `POST mfa/totp/setup/` | sì |
| `POST mfa/totp/confirm/` | no: vuole il codice del segreto dato da `setup` |
| `POST mfa/passkey/register-options/` | sì |
| `POST mfa/passkey/register/` | no: vuole la sfida data da `register-options` (vale 5 minuti, una volta) |
| `DELETE mfa/totp/`, `DELETE mfa/passkeys/<pk>/` | sì |
| `POST mfa/backup-codes/` | sì |
| `POST <utenti>/<pk>/mfa-reset/` (sblocco dello staff) | sì, la password dello staff che agisce |

Senza, o sbagliata: `400` `{"current_password": ["..."]}` e non cambia niente. Contano nel limite `password_change` (lo stesso del cambio password) solo le password sbagliate; oltre, `429`; non parte il segnale `login_failed`. Con il ticket della prima configurazione (`ticket` nel corpo, senza sessione) la password non si chiede: è appena stata data al login. Un progetto con la sua gestione degli utenti chiede la password anche nel suo sblocco.

`check_current_password(request)` controlla la password ma **non limita i tentativi**: la vista aggiunge anche `WrongPasswordsOnlyMixin`, per primo, e `PasswordChangeThrottle` (D22), altrimenti chi ha rubato una sessione prova password all'infinito.

```python
from fmc_django.auth.serializers import check_current_password
from fmc_django.auth.throttling import PasswordChangeThrottle, WrongPasswordsOnlyMixin
from fmc_django.common.views import APIView


class UnlockSecondFactorView(WrongPasswordsOnlyMixin, APIView):
    permission_classes = [IsStaff]
    throttle_classes = [PasswordChangeThrottle]  # conta solo le password sbagliate

    def post(self, request, pk):
        check_current_password(request)  # 400 su current_password
        ...
```

`MFA_SETUP_TICKET_SECONDS` (default `900`) è la durata del ticket della prima configurazione, il tempo per installare un'app; il ticket del secondo passo resta di 180 secondi. Sotto 1 l'avvio si ferma con `fmc_auth.E004`. Un ticket (dell'uno o dell'altro tipo) vale solo finché la password con cui è stato dato resta quella: dopo un cambio o un reset dello staff è rifiutato come un ticket scaduto. Il ticket della prima configurazione vale anche solo finché l'utente non ha metodi accesi e ammessi: appena uno è confermato, ogni altro ticket è rifiutato allo stesso modo (chi ha solo la password non ne aggiunge un secondo). La risposta del login che contiene il ticket ha `Cache-Control: no-store`.

Le risposte con il segreto TOTP, i codici di riserva o una password provvisoria hanno `Cache-Control: no-store`.

La doppia chiave è spenta finché il `.env` non accende `MFA_TOTP_ACT` (serve anche `SETTINGS_ENCRYPTION_KEY`) o `MFA_PASSKEY_ACT` (servono `MFA_PASSKEY_RP_ID` e `MFA_PASSKEY_ORIGINS`); obbligo e metodi per gruppo con `MFA_REQUIRED_*` e `MFA_METHODS_*`. I codici sbagliati hanno un limite per ticket (5) e uno per utente su tutti i ticket: `MFA_USER_MAX_FAILURES` errori (default 10) in `MFA_USER_FAILURE_SECONDS` secondi (default 3600), poi 429 fino alla fine della finestra; valori minori di 1 fermano l'avvio con `fmc_auth.E004`. Lo sblocco dello staff è l'azione `mfa-reset` della gestione utenti; un progetto con la sua gestione lo monta con `mfa.remove_all(user)` e il segnale `mfa_reset`.

**Metodi spenti o non ammessi** (AU02, voluto). Un metodo spento dal `.env` (`MFA_TOTP_ACT`, `MFA_PASSKEY_ACT`) o non ammesso per il gruppo dell'utente (`MFA_METHODS_*`) **conta come assente**: i suoi dati restano in tabella e tornano validi se si riaccende. Chi resta senza metodi ammessi, se il suo gruppo ha la doppia chiave obbligatoria e resta un metodo ammesso, al prossimo accesso ne configura uno con il ticket (quindi con la sola password, come alla prima configurazione); altrimenti entra con la sola password. Il controllo `fmc_auth.W002` (tag `database`, quindi con `check --database default` o all'avvio dei test e di `migrate`) segnala quanti utenti hanno solo metodi spenti.

**Stato e rimozione** (dalla 0.9.0). `GET mfa/` (utente collegato) risponde:

| Campo | Cosa dice |
|---|---|
| `required` | la doppia chiave è obbligatoria per il gruppo (e almeno un metodo è ammesso) |
| `allowed` | metodi ammessi e accesi (`totp`, `passkey`) |
| `registered` | quelli fra `allowed` che l'utente ha configurato |
| `passkeys` | tutte le passkey salvate, anche a metodo spento: `{id, name, created_at, last_used_at}` |
| `backup_codes_left` | codici di riserva non usati |
| `stored` | ciò che è salvato a prescindere da interruttori e gruppo: `{"totp": true, "passkeys": 2}` (codice da app confermato, numero di passkey) |

Di un metodo spento o non ammesso non si aggiunge niente, ma ciò che è salvato **si toglie sempre** (`DELETE mfa/totp/`, `DELETE mfa/passkeys/<pk>/`, con `current_password`): non contando come metodo, la sua rimozione non lascia mai l'utente scoperto. Il rifiuto dell'ultimo metodo, con la doppia chiave obbligatoria, vale solo per i metodi ammessi e accesi.

## Impostazioni

In `INSTALLED_APPS` `"fmc_django.system.settings"` e nelle URL, sotto il prefisso di gestione, `path("api/manage/system/", include("fmc_django.system.settings.urls"))`: `GET` e `PATCH` di `settings/`, solo staff. La riga è una sola e ogni modifica entra nel log.

**Durate del log** (dalla 0.8.4): `log_retention_days` (righe I, minimo 30), `log_error_retention_days` (W, E, S, F, minimo 90) e `log_system_retention_days` (dominio di sistema, minimo 90), interi fino a 36500 o `null`. `null`: vale il setting del progetto (`FMC_LOG_RETENTION_DAYS`, `FMC_LOG_ERROR_RETENTION_DAYS`, `FMC_LOG_SYSTEM_RETENTION_DAYS`).

- **Le cambia solo un superuser** (L21, AU06): lo staff le legge e salva il resto, anche rimandando i tre valori invariati; un valore diverso risponde `403` e non salva niente.
- I minimi valgono per le Impostazioni, non per i settings. Un valore sotto il minimo scritto nel database saltando i validatori conta come vuoto.
- «Per sempre» (`FMC_LOG_SYSTEM_RETENTION_DAYS = 0` o `None`) si sceglie solo dai settings, da chi gestisce il server; un superuser può scavalcarlo scrivendo una durata nelle Impostazioni, e per tornare a «per sempre» svuota il campo.
- In sola lettura: `log_retention_defaults` (le tre durate dei settings, da mostrare come segnaposto; `log_system_retention_days: null` vuol dire per sempre), `log_retention_minimums` (i tre minimi) e `can_edit_log_retention` (`true` per un superuser). Le prime due hanno come chiavi i nomi dei tre campi.
- La riga di riepilogo di `cleanup_old_logs` registra in `data.days` le durate usate.

## Posta

La casella delle Impostazioni (`fmc_django.system.settings.mail.app_mail()`) usa per default `fmc_django.system.settings.backends.SMTPBackend` (`FMC_APP_EMAIL_BACKEND`): un destinatario rifiutato dal server solleva `SMTPRecipientsRefused`, anche se la copia al mittente è stata accettata (Django segnala solo il rifiuto di tutti gli indirizzi). Con un rifiuto parziale l'errore arriva dopo la consegna: gli altri destinatari l'hanno già ricevuta, non rimandare a tutti; `exc.recipients` (`{indirizzo: (codice, risposta)}`) dice a chi manca. Per la mail sistemistica il progetto scrive `EMAIL_BACKEND = "fmc_django.system.settings.backends.SMTPBackend"`. L'eccezione contiene gli indirizzi: nel log e nei messaggi solo il suo tipo (L10).

## Email in uscita

Dalla 0.9.0. Le email di sistema (reset della password, avvisi di password, email e doppia chiave) passano da una tabella: una volta scritta la riga, l'email non si perde se il processo si riavvia o la posta è giù (D14). Quando la riga nasce, in «Limiti accettati».

**Installazione**: in `INSTALLED_APPS` `"fmc_django.system.mail"`, poi `python manage.py migrate` (tabella `fmc_mail_outgoingemail`). Chi non installa l'app continua come prima: il pacchetto non spedisce email e i segnali di `auth/signals.py` non cambiano.

**Cosa sta nella riga**: il tipo (`kind`) e la ricetta (`params`), mai oggetto, testo, destinatario, link o token (D38, AU05). L'email si compone **al momento dell'invio**: il gestore cerca l'utente e il suo indirizzo di allora, quindi dopo un cambio di email il vecchio indirizzo non riceve niente.

```python
from fmc_django.system.mail import SkipEmail, enqueue, register_email

register_email(kind, handler)          # in AppConfig.ready(); handler(params) compone e invia
enqueue(kind, params, expires=None)    # expires: timedelta da adesso o datetime con fuso
```

- `enqueue` scrive la riga **nella transazione corrente** e dopo il commit fa subito un primo tentativo in un thread, fuori dalla richiesta. Se la transazione si annulla non resta niente. Un `kind` non registrato è un `ValueError`.
- Il gestore solleva un'eccezione quando l'invio fallisce (mai `fail_silently=True`), e `SkipEmail` quando non c'è più niente da inviare: la riga si cancella senza errore.
- `params` è un dict di JSON semplice (testi, numeri, booleani, `None`, liste, dict), al massimo 2000 caratteri e 255 per valore. Sono rifiutate (`ValueError`) le chiavi il cui nome contiene `token`, `password`, `passwd`, `pwd`, `secret`, `link`, `url`, `body`, `subject` o `html`, e quelle con una parola intera `pin`, `pincode`, `otp`, `otpcode` o `totp` (`pin`, `newPin`, `user_otp`; non `shipping_id` né `footprint`). `code` è ammessa (`country_code`): un codice monouso non va comunque messo in `params`.
- Il gestore gira fuori dalla richiesta: lingua e protocollo stanno in `params` (`translation.override`).
- **Un gestore può girare più di una volta**: ciò che deve succedere una volta sola (una riga di log) va dopo l'invio riuscito.

Esempio per le email dell'account:

```python
# apps/account/emails.py
def password_reset(params):
    user = reset_recipient(params["login"])          # cercato adesso: l'indirizzo di oggi
    if user is None:
        raise SkipEmail
    send_reset_email(user, params["lang"], params["protocol"])   # link e token nascono qui
    log_event(...)                                   # dopo l'invio


def password_changed(params):
    user = get_user_model().objects.filter(pk=params["user_id"]).first()
    if user is None or not user.email:
        raise SkipEmail
    send_changed_email(user, params["lang"])


# apps/account/apps.py, in ready()
register_email("password_reset", emails.password_reset)
register_email("password_changed", emails.password_changed)


# apps/account/signals.py
@receiver(password_reset_requested)
def queue_password_reset(sender, lang, protocol, login=None, email=None, **kwargs):
    # Con l'accesso per nome utente vale `login`; con l'email `email`, l'unico argomento.
    params = {"login": login or email, "lang": lang, "protocol": protocol}
    enqueue("password_reset", params, expires=timedelta(hours=2))


@receiver(password_changed)
def queue_password_changed(sender, user, lang, protocol, **kwargs):
    enqueue("password_changed", {"user_id": user.pk, "lang": lang}, expires=timedelta(hours=24))
```

La riga del reset contiene ciò che il visitatore ha scritto (con l'accesso per email, un indirizzo): se ne va con l'invio, o viene svuotata quando si rinuncia. L'avviso di cambio email va al **vecchio** indirizzo, che non si può più ricavare dall'utente: è l'unico caso in cui un indirizzo sta in `params` (`{"user_id": 5, "old_email": ...}`).

**Il comando.** `python manage.py send_outgoing_emails [--dry-run]` invia le righe dovute. Il progetto lo avvolge in un comando suo (P20: `deploy/schedule.yml` elenca solo comandi del sito):

```python
class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        call_command("send_outgoing_emails", dry_run=options["dry_run"], stdout=self.stdout)
```

```yaml
  # System emails that could not leave at once (password reset, account warnings).
  - name: send-outgoing-emails
    command: send_emails
    cron: "*/5 0,3-23 * * *"    # ogni 5 minuti, fuori dalla finestra dei backup
    timeout: 30m
```

Senza il lavoro pianificato i secondi tentativi non partono.

- **Tentativi**: dopo 1, 5, 15, 60 minuti, poi ogni 6 ore, fino alla scadenza della riga: `expires_at`, e comunque `EMAIL_RETRY_HOURS` ore dall'`enqueue` (setting, default `24`; il progetto lo legge dal `.env` con `cast=int`; meno di 1 è l'errore `fmc_mail.E001`). L'ultimo tentativo è anticipato a 5 minuti dalla scadenza.
- **Rinuncia**: quando non c'è più tempo la riga prende `failed_at`, perde `params` e parte il segnale `email_delivery_failed(sender, kind, params, error)`, con `error` il solo nome del tipo di errore (L10). Parte con `send()` nella stessa transazione: da lì il progetto scrive la riga di Log (mai dati personali). Parte anche per una riga trovata scaduta, che si cancella senza inviare: `error` è quello dell'ultimo invio fallito, o `"Expired"` se nessuno l'aveva mai tentata. Le righe abbandonate si cancellano dopo 30 giorni.
- **Riga finale**: `send_outgoing_emails: sent=1, postponed=0, failed=0, expired=0, skipped=0, deleted=0`. Con `--dry-run`: `[dry-run] send_outgoing_emails: due=1, expired=0, deleted=0`, senza toccare niente.
- **Esito**: `0` anche con la posta giù (`OSError`: SMTP, rete, tempo scaduto), così il lavoro pianificato non risulta rotto; errore, con i nomi dei tipi nel messaggio, per un difetto del sito: un file che manca o non si legge (`FileNotFoundError`, `PermissionError`, `IsADirectoryError`, `NotADirectoryError`: un allegato, il logo; un `PermissionError` senza nome di file, cioè una connessione bloccata da firewall, antivirus o SELinux, conta invece come posta giù), un'altra eccezione del gestore o di un ricevente del segnale, un `kind` non più registrato. La riga si riprova come le altre.
- **Controlli**: `fmc_mail.W001` (con `check --database default`, `migrate` e i test) avvisa delle righe con un `kind` che nessuno registra; `fmc_mail.W002` avvisa se `EMAIL_TIMEOUT` è vuoto (il default di Django) o non è fra 1 e 599 secondi: un invio appeso bloccherebbe il comando e, finita la prenotazione, un altro processo rimanderebbe la stessa email. Nei settings, per esempio `EMAIL_TIMEOUT = 30`.
- **Due processi** non inviano la stessa email: prima dell'invio la riga si prenota per 10 minuti (su PostgreSQL con `select_for_update(skip_locked=True)`; su SQLite con un aggiornamento condizionato).

**Limiti accettati.**

- **Quando nasce la riga.** Nella transazione del chiamante, se ce n'è una: gli avvisi della doppia chiave (segnali `mfa_*`, inviati dentro la transazione) stanno con la modifica. `password_changed` ed `email_changed` partono **dopo** il commit: la riga nasce in una transazione sua, e un riavvio fra il commit della modifica e il ricevitore perde quell'avviso. Il reset chiesto dal visitatore non modifica niente nel database: la riga si scrive durante la richiesta, fuori da ogni transazione, prima della risposta.
- **Doppio invio**: se il processo muore fra l'invio riuscito e la cancellazione della riga, o se la cancellazione fallisce (database non raggiungibile), quell'email parte due volte; lo stesso se un invio dura più di 10 minuti (`EMAIL_TIMEOUT`). Se il processo muore durante un invio, la riga torna disponibile dopo 10 minuti.
- **Primo tentativo**: gira in un thread daemon. Un comando breve che accoda può uscire prima che parta: l'email la manda il lavoro pianificato.
- **Ricevitore che solleva**: se un ricevitore di `email_delivery_failed` fallisce, la riga resta com'era e dopo la prenotazione si riprova (l'invio compreso, se non è scaduta): il ricevitore scrive il suo log e non fa altro che possa fallire.

**Cosa non mettere in coda**: le email di lavoro il cui esito serve subito a schermo (invio di un documento, un avviso a un cliente dal gestionale): si spediscono nella richiesta, con `app_mail()`.

**Nei test** del progetto il primo tentativo è in un thread, che non vede la transazione del test: `mock.patch("fmc_django.system.mail.delivery.spawn", lambda task: task())` con `captureOnCommitCallbacks(execute=True)`.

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
- Limiti noti: il CAP deve coincidere con quello che OSM ha sul tratto di via (un CAP generico come «20100» a Milano, o uno che nessun tratto ha, come «20125» per Viale Monza, non coincide: non trovato); «Via» scritto per un «Corso» non coincide; una via con parole in più dopo il nome («Via Roma» contro «Via Roma Antica») o con un qualificatore davanti («Via Nuova Roma») è un'altra via e non vale; le parole dietro valgono solo dopo uno dei nomi da solo di `ALONE_NAMES` (dante, leonardo, michelangelo, raffaello, cristoforo, galileo, giotto, tiziano, donatello, caravaggio: altri casi, come «Via Marco» per «Via Marco Polo», danno non trovato); i numeri in lettere sono capiti fino a 31 e i romani fino a 39.
- **Suggerimenti mentre si scrive**: `suggest(text, limit=8, *, country="IT", max_lengths=None, log=True)` restituisce al massimo `limit` (1-20) indirizzi come dict `street`, `street_number`, `city`, `postal_code`, `province_name`, `label` («Via Roma 10, 20100 Città (Provincia)»), solo del paese chiesto, senza doppioni; sotto 3 caratteri `[]` senza rete. La provincia esce per nome (dove manca, la regione): la sigla la ricava il progetto (`fmc_django.common.provinces.province_code`). `max_lengths={"street": 50, ...}` taglia i campi alle colonne del progetto (di default nessun taglio). Stessi esiti delle altre funzioni (`GeocoderDisabled`, `GeocoderUnavailable`); il guasto si scrive nel log al massimo una volta al minuto per motivo, perché la funzione si chiama a ogni tasto. La vista che la chiama ha il suo limite di richieste. Preferenza per una zona: `GEOCODER_BIAS_LAT` e `GEOCODER_BIAS_LON` (tutti e due, numeri nei limiti; default nessuna). Ogni driver ha `find_addresses`, `find_cities` e `find_suggestions`.
- **Controlli all'avvio**: `E004` ferma l'avvio quando `GEOCODER_ACT` è acceso, i settings sono quelli di produzione (`DJANGO_SETTINGS_MODULE` uguale a `FMC_PRODUCTION_SETTINGS_MODULE`, default `config.settings.prod`; mai deciso da `DEBUG`) e l'host di `GEOCODER_URL` è la macchina stessa (`localhost`, `*.localhost`, `127.x.x.x`, `::1`, `0.0.0.0` e le forme abbreviate come `127.1`): nel container è il backend stesso, si usa il nome del servizio (`http://shared-photon:2322`). `E005`: una sola delle due coordinate di `GEOCODER_BIAS_*`, o non numeri nei limiti.

## Basi delle API

```python
REST_FRAMEWORK = {
    "DEFAULT_PAGINATION_CLASS": "fmc_django.common.pagination.CustomPagination",
    "DEFAULT_METADATA_CLASS": "fmc_django.common.metadata.RelationalMetadata",
    "EXCEPTION_HANDLER": "fmc_django.common.exceptions.exception_handler",
}
FMC_LOG_APP_DOMAINS = {"apps.registry": "REG", "apps.accounting": "ACC"}   # prefisso del modulo della vista -> dominio
```

- **Viewset** (`fmc_django.common.viewsets`): `ManageViewSet` e `ManageReadViewSet` (`IsStaff`), `ClientReadViewSet` (`IsClient`, sempre limitata alla società dell'utente con `company_lookup`, obbligatorio), `PublicReadViewSet` (`PublicReadOnly`, solo i record con `active_lookups` veri, ordine di `Meta.ordering`). Filtri con `filter_map` (`FilterMapMixin`) e ordinamento totale che finisce con `pk` (`total_order(queryset)`, D19; con modeltranslation i campi tradotti si risolvono nella lingua della richiesta). `ReorderMixin`: `POST .../reorder/` con `{"ids": [...]}` (tutta la lista del gruppo, `reorder_group` per le liste raggruppate), posizioni riscritte 1..N in una transazione con una riga di log (azione `reorder`, codice `reorder_log_code` obbligatorio, frase `reorder_message`).
- **Ordinamento scelto dal client** (`ordering_map`, in `ManageViewSet`, `ManageReadViewSet` e `ClientReadViewSet`): nome accettato in `?ordering=` → nome di campo (anche un percorso o un'annotazione del `queryset`), espressione, o lista di più voci.

  ```python
  ordering_map = {
      "name": ["name"],
      "customer_count": ["customer_count"],                          # annotazione del queryset
      "status": [Case(When(status="D", then=Value(1)), When(status="C", then=Value(2)), default=Value(3))],
      "person": ["last_name", "first_name"],
      "nickname": [NullIf("nickname", Value(""))],                   # anche il testo vuoto va in fondo
  }
  ```

  `?ordering=name` segue le voci, `?ordering=-name` le ribalta tutte; `pk` crescente chiude sempre l'ordine (D19) e i valori NULL stanno in fondo in tutti e due i versi, su SQLite come su PostgreSQL (`nulls_last`, che vince su un `nulls_first` scritto nell'espressione). Un solo valore per volta. Qualunque altro valore risponde `400` sul campo `ordering` (codice `invalid_ordering`), anche sul dettaglio e anche su una vista senza `ordering_map`; vuoto o assente, resta l'ordine di `total_order`. Con modeltranslation un campo tradotto si scrive come stringa: dentro un'espressione non passa alla lingua attiva. Una chiave esterna scritta come stringa (es. `"administrator"`) ordina per il suo id, non per il `Meta.ordering` del modello collegato come farebbe `order_by()` di Django: si scrive il percorso (`"administrator__office"`). Un percorso verso una relazione a-molti ripete le righe e rompe la paginazione: per quelle si usa un'annotazione. Come in `filter_map`, tutte le voci si risolvono a ogni richiesta: un nome sbagliato o una lista vuota sollevano `ImproperlyConfigured` anche se nessuno chiede quell'ordine, e un'annotazione citata deve stare nel `queryset` di ogni richiesta, dettaglio compreso.
- **Paginazione** `CustomPagination`: `DEFAULT_PAGE_SIZE` (50), `DEFAULT_MIN_PAGE_SIZE` (10), `DEFAULT_MAX_PAGE_SIZE` (500) dai settings, letti a ogni richiesta; il client sceglie con `page_size`.
- **Metadati OPTIONS** `RelationalMetadata`: `choices` anche delle FK, `initial`, `allow_null`, `multiple`, `min_length`/`max_length` dai validatori, `max_size`, `accept`, `aspect_ratio` e `clearable` dei file, `input_type`, `placeholder`, `tooltip`, `autocomplete`, `width` dallo `style` del campo, `type` dei campi con un form proprio (`metadata_type`), `form_groups` dal `Meta` del serializer. `PartialUpdateMetadata` per le viste di sola modifica (PATCH descritto sotto `actions.PUT`); `form_fields_info(serializer)` fuori da una richiesta.
- **Gestore delle eccezioni** `exception_handler` (D20, L12): `400` per `ValidationError` di Django, `ProtectedError`/`RestrictedError` (conteggio dei record collegati; allo staff e al superuser anche i nomi, al massimo 5, con `describe_records`) e `IntegrityError` (messaggio generico, mai il testo del database; in console il traceback senza testo); `409` con `ConfirmationRequired`. Ogni esito ha la sua riga di log con i numeri riservati (90 validazione, 91 vincolo, 92 cancellazione bloccata, 93 accesso negato, 94 non trovato, 95 altro 4xx, 99 eccezione), nel dominio della vista (`log_domain`, poi il prefisso più lungo di `FMC_LOG_APP_DOMAINS`, poi `FMC_LOG_SYSTEM_DOMAIN`), con l'oggetto della tabella della vista (il modello del suo `queryset`): `RQ` se la vista non ha una tabella o la tabella non ha sigla (la tabella resta in `entity`), `AU` per un accesso negato prima di arrivare a una vista. Vanno solo in console: 401, 403, 404, 406 e 429 anonimi; ogni 4xx anonimo in lettura; ogni 4xx anonimo sollevato mentre DRF controlla la richiesta prima del limite (negoziazione, versione, autenticazione, permessi); ogni 4xx anonimo in scrittura su una vista senza limite di richieste suo. Con un limite globale in `DEFAULT_THROTTLE_CLASSES` conta solo il limite dichiarato nella vista: `throttle_classes` diverso dalle classi globali (la copia che `@api_view` fa delle classi globali non conta), scritto nella classe, in una sua base del progetto, in `as_view()` o `@action`; `throttle_scope` con uno `ScopedRateThrottle` fra le classi globali. Con o senza limite globale, uno `ScopedRateThrottle` (o una sua sottoclasse) conta solo se la vista ha il suo scope: senza, DRF non limita niente. Una vista con `anonymous_rejections_in_console = True` manda in console tutti i suoi 4xx anonimi. L'utente si legge dopo l'errore: se l'errore nasce prima dell'autenticazione (406, versione) e un autenticatore rifiuta (il CSRF del login, un token sbagliato), la richiesta conta come anonima e la risposta resta quella dell'errore. Mai valori inviati né testo delle eccezioni nel log o in console. La riga di log ha metodo, stato e tipo dell'eccezione, e nella sintesi il percorso senza la query string quando c'è il middleware del log (filtri e token della query restano fuori, ma il percorso è quello chiesto: i percorsi delle API non devono portare token né dati personali); per la vista di dettaglio di un record con chiave intera o UUID ha anche il suo id (`object_id`). Dice perché la richiesta è stata rifiutata (L32) in `detail["reasons"]`, con una riga breve per motivo nella sintesi e i campi nella frase («… · Title, Status»): per la validazione campo, etichetta, codice e, solo per gli errori standard di DRF e Django, il messaggio riscritto dal suo modello (restano i limiti numerici, il resto diventa `…`; un messaggio scritto dal progetto lascia solo il codice; un campo personale o segreto non ha mai il messaggio); per un vincolo del database i campi, il genere (`unique`, `check`, `not_null`, `foreign_key`, `exclusion`) e il nome del vincolo in `detail["data"]`; per una cancellazione bloccata le tabelle collegate con il numero di record, mai i nomi; per 93, 94 e 95 il codice dell'eccezione. Al massimo 20 motivi (poi `{"code": "more", "count": N}`) e 4 nomi per percorso; le chiavi scelte dal client (quelle di un `DictField`) diventano `?`. Senza un serializer (un `ValidationError` con un dizionario scritto dalla vista) i nomi che sono identificatori restano come sono: una vista non usa come chiavi i dati ricevuti. Il gestore non annulla le scritture: lo fa il `transaction.atomic()` della vista (D39), e la riga di log resta. I progetti non usano `ATOMIC_REQUESTS`: con `set_rollback()` (chiamato come fa DRF) la transazione della richiesta si annullerebbe con la riga di log; il controllo `fmc_log.W001` avvisa se un database lo ha acceso.
- **Console dei rifiuti anonimi**: una riga di livello `INFO` sul logger `fmc_django.common.exceptions`, `Refused anonymous request: <stato> <metodo> <tipo dell'eccezione> '<percorso>'`, con il percorso senza la query string (filtri e token possono contenere dati personali) e scritto con `%r` (un a capo codificato non spezza la riga). Gli avvisi (`WARNING`, traceback di un vincolo del database) e gli errori (`ERROR`, riga di log non scritta) usano lo stesso logger. Senza configurazione Python mostra solo da `WARNING` in su: perché si vedano anche i rifiuti, nei settings del progetto

  ```python
  LOGGING = {
      "version": 1,
      "disable_existing_loggers": False,
      "handlers": {"console": {"class": "logging.StreamHandler"}},
      "loggers": {"fmc_django": {"handlers": ["console"], "level": "INFO", "propagate": False}},
  }
  ```

  (il logger `fmc_django` copre tutti i moduli del pacchetto; nei container la console finisce nei log di Docker).
- **Viewset e paginazione**: le basi di gestione e cliente paginano con il `DEFAULT_PAGINATION_CLASS` del progetto, quella pubblica con `CustomPagination`.
- **Campi dei serializer** (`fmc_django.common.serializers`): `WebAddressField` (indirizzo con o senza `https://`, D54) e `WebAddressFieldsMixin` (tutti gli `URLField` del modello), `GoogleMapsEmbedField` (solo l'indirizzo di incorporamento di Google Maps, anche incollato con l'iframe), `LinesField` (elenco di nomi scritto una riga per voce, `metadata_type = "lines"`).
- **Telefono** (D65): `PhoneField` toglie ogni spazio e i segni invisibili di un numero copiato prima dei validatori, lunghezza compresa (`+39 02 1234567` diventa `+39021234567`). In un `ModelSerializer`: `class ContactSerializer(PhoneFieldsMixin, serializers.ModelSerializer)` con `Meta.phone_fields = ("phone",)`; etichetta, lunghezza e validatori restano quelli del modello, nessuna migrazione. Vale per il telefono scritto dalle API, non riscrive i numeri già salvati.
- **Chi e quando** (U40): `AuditFieldsMixin` dà `created_by`, `updated_by` come testo (`str()` dell'utente, o `null`) e `created_at`, `updated_at` ISO, in sola lettura, solo se elencati in `Meta.fields`. Un elenco vuole `select_related("created_by", "updated_by")`.

## Validatori, province, importi e date

- `fmc_django.common.validators`: `MaxUploadSizeValidator` (`UPLOAD_MAX_SIZE_MB`, default 5), `AspectRatioValidator(width, height, tolerance=0.01)` (extra `images`), `FileTypeValidator(["pdf", "png", "jpeg", "webp"])` (D59: primi byte del contenuto, con estensione e tipo dichiarato coerenti; HTML e SVG non si possono ammettere; un PDF con byte prima di `%PDF-` è rifiutato; un file già salvato non si ricontrolla; i metadati ne ricavano `accept`); password (D23) `SpecialCharactersPasswordValidator`, `UppercasePasswordValidator`, `LowercasePasswordValidator`, `NumericPasswordValidator`; italiani (D49) `validate_italian_vat_number` (partita IVA: 11 cifre con la cifra di controllo, `IT` facoltativo; codici `invalid_vat_number` e `vat_number_check_digit`), `validate_vat` (13 caratteri con le due lettere dello stato), `validate_sdi`, `validate_italian_phone` (`+39` e 10 cifre), `validate_phone_international`, `validate_postal_code`, `validate_italian_province`, `validate_province_code`, `validate_country_code`; inoltre `validate_digits_only`, `validate_latitude`, `validate_longitude`, `validate_date_not_future` (data locale), `validate_google_maps_embed_url`.
- `fmc_django.common.provinces`: `PROVINCES` ((sigla, nome) delle 107 province storiche), `PROVINCE_CHOICES`, `PROVINCE_CODES`, `province_name(code)`, `province_code(name)` (senza accenti, maiuscole e spazi doppi).
- `fmc_django.common.formats`: `quantize(value)` (centesimo, mezzo centesimo verso l'alto, `None` è zero), `format_amount(value, symbol=True)` (`1.234,50 €`), `format_date(value)` (`dd/mm/yyyy`, ora locale per le date con fuso), `end_of_month(day)`.
- `fmc_django.common.text.fold_text(value)`: chiave di confronto senza accenti, maiuscole e spazi doppi.

## Esportazioni a tabella (D44)

```python
from fmc_django.common.exports import csv_bytes, table_pdf_bytes, workbook_bytes

workbook_bytes([{"name": _("Fees"), "headers": [...], "rows": [[...]], "totals": [...]}])   # .xlsx, un foglio per elenco
csv_bytes(headers, rows)                                                                     # CSV per l'Excel italiano
table_pdf_bytes(title, subtitle, headers, rows, totals=None, widths=None, landscape_page=True, empty_text=None, header_color="#2f4858")
```

Tutto in memoria, niente su disco. Importi come `Decimal` (numeri veri con `MONEY_FORMAT` nel foglio, virgola decimale nel CSV), date e ore come date di Excel (ora locale per quelle con fuso), etichette tradotte passate così come sono. Un testo che comincia con `=`, `+`, `-`, `@`, tab o a capo non diventa una formula. xlsx e PDF vogliono l'extra `exports` (senza: `ImproperlyConfigured`); il CSV no. Il formato si sceglie nella vista con il parametro `output`, mai `format` (D43).

Le traduzioni italiane dei testi di `fmc_django.common` stanno nel catalogo di `fmc_django.system.log`.
- Il nome del servizio (`GEOCODER_*`, `GeocoderUnavailable`, un modulo per fornitore) è quello dell'integrazione dei progetti: chi ne ha una propria passa al pacchetto cambiando l'import.

## Compatibilità (K09)

| fmc-django | Python | Django | Django REST framework |
|---|---|---|---|
| 0.x | 3.13 - 3.14 | 6.0 - 6.1 (6.1 dalla 0.7.1) | 3.17 - 3.18 (dalla 0.3.4) |

Con Django 6.1 la posta si configura ancora con le impostazioni `EMAIL_*`, non con `MAILERS`: con `MAILERS` la posta applicativa (`app_mail()`) si ferma con un errore (vedi `docs/lavori-futuri.md`).

Extra facoltativi (dalla 0.6.0), provati nella CI alla versione minima e alla massima: `exports` con openpyxl 3.1 e reportlab 4.5 - 5.x, `images` con pillow 13.

## Sviluppo

```
pip install -e ".[exports,images]" "ruff==0.14.5"
python runtests.py
ruff check . && ruff format --check .
```

Le prove girano con l'utente della base con l'email (`tests.settings`, il default); la CI le rilancia con quello della base con il nome utente: `DJANGO_SETTINGS_MODULE=tests.settings_username python runtests.py` (su cmd `set DJANGO_SETTINGS_MODULE=tests.settings_username` prima; oppure `python -m django test tests --settings=tests.settings_username`).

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
