# Changelog

## 0.6.0 (2026-12-16)
Le basi comuni delle API passano nel pacchetto (dalle copie di website_fmcinfo, con le parti migliori di website_bartolomeo), con validatori italiani, esportazioni a tabella, suggerimenti di indirizzo e due controlli nuovi del geocoding. Tutto con i test; traduzioni italiane dei testi nuovi.

### Moduli e nomi nuovi
- `fmc_django.common.metadata`: `RelationalMetadata`, `PartialUpdateMetadata`, `form_fields_info(serializer)`, `STYLE_KEYS`, `DURATION_TEXT_MAX_LENGTH`.
- `fmc_django.common.viewsets`: `total_order(queryset)`, `FilterByMapMixin`, `ManageViewSet`, `ManageReadViewSet`, `ReorderSerializer`, `ReorderMixin` (`reorder_group`, `reorder_log_code`, `reorder_message`), `client_company_id(user)`, `ClientReadViewSet` (`company_lookup`), `PublicReadViewSet` (`active_lookups`).
- `fmc_django.common.paginations`: `CustomPagination`.
- `fmc_django.common.exceptions`: `exception_handler(exc, context)`, `ConfirmationRequired` (409, codice `confirm_required`), `describe_records(records, limit=5)`, costanti `VALIDATION` (90), `CONSTRAINT` (91), `PROTECTED` (92), `DENIED` (93), `NOT_FOUND` (94), `REFUSED` (95), `UNHANDLED` (99), `ANONYMOUS_CONSOLE_ONLY`.
- `fmc_django.common.serializers`: `WebAddressField`, `GoogleMapsEmbedField`, `LinesField(max_lines=100, max_line_length=100)`, `WebAddressFieldsMixin`.
- `fmc_django.common.validators`: `MaxUploadSizeValidator` (`limit_bytes()`, `limit_mb()`), `AspectRatioValidator(width, height, tolerance=0.01)`, `SpecialCharactersPasswordValidator`, `UppercasePasswordValidator`, `LowercasePasswordValidator`, `NumericPasswordValidator` (`min_count=1`), `validate_sdi`, `validate_vat`, `validate_digits_only`, `validate_latitude`, `validate_longitude`, `validate_country_code`, `validate_province_code`, `GOOGLE_MAPS_EMBED_PREFIX`, `validate_google_maps_embed_url`, `validate_phone_international`; nuovi: `validate_italian_phone`, `validate_postal_code`, `validate_partita_iva`, `partita_iva_check_digit(first_ten)`, `validate_italian_province`, `validate_date_not_future`.
- `fmc_django.common.provinces`: `PROVINCES`, `PROVINCE_CHOICES`, `PROVINCE_CODES`, `province_name(code)`, `province_code(name)` (le 107 sigle storiche; le nuove province sarde del 2025 non ci sono).
- `fmc_django.common.formats`: `CENTS`, `ZERO`, `quantize(value)`, `format_amount(value, symbol=True)`, `format_date(value)`, `end_of_month(day)`.
- `fmc_django.common.text`: `fold_text(value)`.
- `fmc_django.common.exports`: `workbook_bytes(sheets)`, `csv_bytes(headers, rows)`, `table_pdf_bytes(title, subtitle, headers, rows, totals=None, widths=None, landscape_page=True, empty_text=None, header_color="#2f4858")`, `MONEY_FORMAT`, `MAX_COLUMN_WIDTH`, `DATE_FORMAT`, `DATETIME_FORMAT`, `PDF_HEADER_COLOR`.
- `fmc_django.common.integrations.geocoding`: `suggest(text, limit=8, *, country="IT", max_lengths=None, log=True)`, `bias_point()`, `SUGGEST_MIN_LENGTH` (3), `SUGGEST_MAX_LIMIT` (20), `SUGGEST_FAILURE_LOG_SECONDS` (60); `base.Suggestion`, `base.SUGGESTION_FIELDS`; driver `photon.find_suggestions(text, limit, country, bias=None)` e `photon.LANGUAGE`. Un driver ha ora tre funzioni: `find_addresses`, `find_cities`, `find_suggestions`.
- Log: `reorder` è un'azione del pacchetto (`writing.ACTIONS`); non serve più in `FMC_LOG_ACTIONS`.
- Extra facoltativi in `pyproject.toml`: `exports` (openpyxl >=3.1,<4; reportlab >=4.5,<6) e `images` (pillow >=13,<14). Licenze lette nelle versioni installate: openpyxl e et_xmlfile MIT, reportlab BSD, charset-normalizer MIT, pillow MIT-CMU.

### Impostazioni nuove (tutte con default, lette con `fmc_setting`)
- `FMC_LOG_APP_DOMAINS` (`{}`): prefisso del modulo della vista → dominio del log del gestore delle eccezioni.
- `DEFAULT_PAGE_SIZE` (50), `DEFAULT_MIN_PAGE_SIZE` (10), `DEFAULT_MAX_PAGE_SIZE` (500): stessi nomi di prima nei progetti, ora con un default e letti a ogni richiesta.
- `UPLOAD_MAX_SIZE_MB` (5): stesso nome di prima, ora con un default.
- `GEOCODER_BIAS_LAT`, `GEOCODER_BIAS_LON` (`None`: nessuna preferenza di zona).
- `FMC_PRODUCTION_SETTINGS_MODULE` (`"config.settings.prod"`): modulo dei settings di produzione, per i controlli che valgono solo lì.

### Controlli nuovi
- `fmc_geocoding.E004`: ferma l'avvio con `GEOCODER_ACT` acceso, `settings.SETTINGS_MODULE` uguale a `FMC_PRODUCTION_SETTINGS_MODULE` e l'host di `GEOCODER_URL` che indica la macchina stessa: `localhost`, `*.localhost`, 127.0.0.0/8, `::1`, `0.0.0.0`, `::`, `::ffff:127.0.0.1` e le forme IPv4 abbreviate (`127.1`, `2130706433`, `0x7f.1`), lette dal testo senza risoluzioni DNS. Il messaggio riporta solo l'host.
- `fmc_geocoding.E005`: con `GEOCODER_ACT` acceso, una sola delle due `GEOCODER_BIAS_*`, o valori che non sono numeri nei limiti (±90, ±180).

### Nomi e comportamenti che cambiano rispetto alle copie dei progetti
Gestore delle eccezioni (da `common/exceptions.py` di fmcinfo e di bartolomeo):
- `custom_exception_handler` (fmcinfo) ed `exception_handler` (bartolomeo) diventano `fmc_django.common.exceptions.exception_handler`.
- Il dominio della riga viene dall'attributo `log_domain` della vista, poi da `FMC_LOG_APP_DOMAINS` (in fmcinfo `settings.LOG_APP_DOMAINS`), poi da `FMC_LOG_SYSTEM_DOMAIN` (in fmcinfo `"SYS"` fisso; la costante `DEFAULT_DOMAIN` non c'è più).
- `IntegrityError`: `400` con `{"detail": <messaggio generico tradotto>}`, rollback, numero 91, riga `rejected`. Prima: 500 in fmcinfo; in bartolomeo `400` con `{"error": ...}` e **il testo del database nella risposta e nel log**, che ora non escono più.
- `ProtectedError`: messaggio con il conteggio come fmcinfo; per lo staff e il superuser in più «Linked records: …» con al massimo 5 record (`verbose_name «nome»`, ordinati per tabella e pk, nomi tagliati a 80 caratteri, `+N` per gli altri). Agli altri utenti solo il conteggio. I nomi non vanno mai nel log. Bartolomeo rispondeva `{"error": ...}` con i nomi a tutti e li scriveva nel log; ora la chiave è `detail`.
- `RestrictedError` trattato come `ProtectedError` (numero 92); prima era un 500.
- `describe_records`: formato `verbose_name «nome»` (bartolomeo: `'nome'`), limite di default 5 (era 10), ordine stabile, un `__str__` che fallisce diventa `#pk`.
- La forma degli errori di bartolomeo cambia: `{"error": [...]}` di una `ValidationError` di Django senza campi diventa `{"detail": [...]}` (come fmcinfo); la riga di log non contiene più nomi di campi con i valori inviati né il nome del record, solo metodo, stato e codici d'errore per campo (L12). Il caso speciale del login fallito di bartolomeo non c'è: lo scrive `fmc_django.auth`.
- Progetti con `ATOMIC_REQUESTS`: non supportati (la riga di log si perde con il rollback).
- Limite di richieste dei 4xx anonimi in scrittura (L12): senza un limite globale conta `get_throttles()` non vuoto (come fmcinfo); **con un limite globale** (`DEFAULT_THROTTLE_CLASSES` non vuoto, come bartolomeo con `AnonRateThrottle`) conta solo un limite dichiarato nella vista: `throttle_classes` non vuoto o `throttle_scope` scritti nella classe, in una sua base che non sia di DRF, o passati a `as_view()`/`@action`; vale la prima dichiarazione lungo l'MRO (una sottoclasse con `throttle_classes = []` spegne il limite della base). Senza, il 4xx va solo in console.
- Riga di console dei rifiuti anonimi: il percorso è scritto con `%r` (un a capo codificato non spezza più la riga).
- Limite noto: il traceback in console di un 4xx causato da un ricevente di segnale che fallisce (L12, D42) non lo scrive il gestore, ma chi chiama `send_robust()`.

Basi dei viewset, paginazione, metadati, campi:
- `ReorderMixin` senza `reorder_log_code` e `ClientReadViewSet` senza `company_lookup` sollevano `ImproperlyConfigured` (prima `AttributeError` o `FieldError` alla prima richiesta).
- `CustomPagination` legge le dimensioni a ogni richiesta (prima all'import: un `override_settings` nei test ora vale).
- `ClientReportView` di fmcinfo non entra nel pacchetto: resta nel progetto.
- La `FilterByMapMixin` di bartolomeo (con `apply_filters` di `common/utils/query.py`) è sostituita da quella del pacchetto, che usa `FilterMapMixin` (parametri errati → 400) e aggiunge l'ordinamento totale.
- `RelationalMetadata` di bartolomeo: i metadati si arricchiscono (`min_length`/`max_length` dai validatori, `max_size`, `accept`, `aspect_ratio`, `clearable`, `placeholder`, `tooltip`, `autocomplete`, `width`, `type`, `form_groups`); `input_type` resta com'era.
- Metadati, campi dei serializer e `fold_text` di fmcinfo: invariati, cambia solo l'import, salvo `GoogleMapsEmbedField`, che ora controlla da solo il dominio del valore finale con `validate_google_maps_embed_url` (anche fuori da un `ModelSerializer`): un indirizzo o un iframe di un altro sito è rifiutato con il messaggio del validatore.
- `ManageViewSet`, `ManageReadViewSet` e `ClientReadViewSet` paginano con il `DEFAULT_PAGINATION_CLASS` del progetto (come in fmcinfo); `PublicReadViewSet` con `CustomPagination`.

Validatori e formati:
- `MaxUploadSizeValidator` legge `UPLOAD_MAX_SIZE_MB` con un default; `limit_bytes()` è un `classmethod`, nuovo `limit_mb()`.
- Validatori della password di bartolomeo: testi di fmcinfo («This password does not contain…» al posto di «This password not contain…», numero con `%(count)s` e non dentro una f-string): le traduzioni del progetto per i testi vecchi non servono più.
- `validate_phone` di bartolomeo diventa `validate_italian_phone`: stesso messaggio, codice `invalid_italian_phone`, solo cifre ASCII, uno spazio facoltativo dopo `+39`, niente a capo finale.
- `validate_date_le_today` di bartolomeo diventa `validate_date_not_future`: data locale (`timezone.localdate()`), accetta anche datetime, codice `date_in_future`.
- `validate_vat`: stessa forma, ma le due lettere e le 11 cifre devono essere ASCII (prima `isdigit()` accettava cifre di altri alfabeti); `validate_partita_iva` è nuovo e controlla la cifra di controllo.
- `province_code(name)` toglie i prefissi di OSM e Photon («Città metropolitana di», «Provincia di», «Provincia autonoma di», «Libero consorzio comunale di»; «Roma Capitale» è Roma) e conosce i nomi ufficiali e bilingui (`Reggio di Calabria`, `Bolzano/Bozen`…).
- Codici nuovi: `invalid_postal_code`, `invalid_partita_iva`, `partita_iva_check_digit`, `invalid_italian_province`.
- `eu_amount` di bartolomeo diventa `format_amount`: arrotonda prima con `quantize` (mezzo centesimo verso l'alto: 2,345 dà 2,35, prima 2,34); un negativo che si arrotonda a zero scrive `0,00`.
- `eu_date` di bartolomeo diventa `format_date`: ora locale per le date con fuso (anche nelle stringhe ISO con l'ora), anno sempre a quattro cifre, un testo che non è una data torna com'è.
- `quantize`, `end_of_month`: invariati.

Esportazioni (da `common/utils/spreadsheet.py` e `pdf.py` di bartolomeo):
- `render_table_pdf` diventa `table_pdf_bytes`, con `empty_text` (default tradotto «No data for the chosen filters.», «Nessun dato per i filtri scelti.», prima «Nessun dato nel periodo scelto.» fisso) e `header_color`.
- openpyxl e reportlab si importano dentro le funzioni: senza l'extra `exports`, `ImproperlyConfigured`.
- Nome di default del foglio tradotto («Sheet», «Foglio»); `sheets=[]` dà un file con un foglio vuoto invece di un errore.
- Date e datetime: date vere di Excel nel foglio (prima testo o errore), `dd/mm/yyyy [HH:MM]` nel CSV; ora locale per quelle con fuso.
- Testi che cominciano con `=`, `+`, `-`, `@`, tab o a capo: nel foglio cella di testo con il prefisso di Excel, nel CSV un apostrofo davanti (prima diventavano formule). Vale anche per intestazioni e totali.
- Caratteri di controllo non ammessi in XML tolti dal foglio (prima errore di openpyxl).
- Decimal nel CSV arrotondati a mezzo centesimo verso l'alto (prima al pari); `float` con la virgola decimale (prima con il punto, che l'Excel italiano non legge come numero), senza arrotondare.
- Nome del foglio: i caratteri vietati da Excel (`[ ] : * ? / \`) diventano spazi prima del taglio a 31 caratteri (prima openpyxl sollevava `ValueError`).
- `table_pdf_bytes`: `widths` con un numero di valori diverso dalle intestazioni o con un peso 0 o negativo → `ValueError` chiaro (prima un errore di ReportLab a metà generazione).

Suggerimenti di indirizzo (da `common/integrations/geocoding` di bartolomeo):
- Client HTTP del pacchetto al posto di `requests` (limiti di tempo e di dimensione, nessun redirect).
- `GeocoderSwitchedOff` diventa `GeocoderDisabled` del pacchetto, che **non** deriva da `GeocoderUnavailable`: chi intercettava solo `GeocoderUnavailable` per coprire anche la funzione spenta deve intercettare tutte e due (o `GeocoderError`).
- Un guasto si scrive nel log (`SYSEX04S` o `FMC_GEOCODER_LOG_CODE`) salvo `log=False`, al massimo una volta ogni `SUGGEST_FAILURE_LOG_SECONDS` (60) per motivo (`cache.add`: la funzione si chiama a ogni tasto); l'eccezione sale sempre; mai il testo cercato.
- Testo sotto 3 caratteri → `[]` anche con la funzione spenta; spazi uniti e testo tagliato a 200 caratteri.
- `limit` intero fra 1 e 20 (fuori: `ValueError`).
- Paese dal parametro `country` (prima `IT` fisso).
- Nessun taglio dei campi di default: le lunghezze 50/8/50/5/50 di bartolomeo si passano con `max_lengths` (chiavi sconosciute o lunghezze sotto 1: `ValueError`).
- `lat`/`lon` mandati solo se `GEOCODER_BIAS_LAT` e `GEOCODER_BIAS_LON` sono tutti e due validi (prima sempre, con default nei settings del progetto).
- Risposte malformate: proprietà non testuali lette come vuote, feature senza proprietà saltate, risposta senza `features` → `GeocoderUnavailable` (`unexpected_shape`).

### Cosa devono fare i progetti
- **Nessun obbligo** per chi aggiorna senza adottare: i nomi nuovi non toccano il codice esistente. Unica eccezione: con `GEOCODER_ACT` acceso in produzione e `GEOCODER_URL` su localhost l'avvio ora si ferma (`E004`): **prima di aggiornare** controllare `GEOCODER_URL` nel `.env` del server (deve essere il nome del servizio, es. `http://shared-photon:2322`). Un progetto con il modulo di produzione diverso da `config.settings.prod` imposta `FMC_PRODUCTION_SETTINGS_MODULE`.
- Per adottare (togliendo le copie locali di `common/`):
  - `REST_FRAMEWORK`: `DEFAULT_PAGINATION_CLASS` = `fmc_django.common.paginations.CustomPagination`, `DEFAULT_METADATA_CLASS` = `fmc_django.common.metadata.RelationalMetadata`, `EXCEPTION_HANDLER` = `fmc_django.common.exceptions.exception_handler`.
  - `LOG_APP_DOMAINS` → `FMC_LOG_APP_DOMAINS` (stessa forma); `"reorder"` si può togliere da `FMC_LOG_ACTIONS`.
  - Import da cambiare: `common.metadata`, `common.viewsets`, `common.paginations`, `common.exceptions`, `common.validators`, `common.fields` (campi dei serializer → `fmc_django.common.serializers`), `common.utils.text` → `fmc_django.common.*`; i validatori usati nelle migrazioni cambiano percorso solo con una nuova `makemigrations` (le migrazioni già scritte restano come sono, finché la copia del progetto c'è: tenere un modulo che reimporta dal pacchetto, o lasciare la copia fino a una migrazione che aggiorna i riferimenti).
  - Frontend: un 400 di `ProtectedError`, `IntegrityError` o `ValidationError` di Django ha il testo in `detail` (bartolomeo leggeva `error`).
  - Requisiti: la riga del wheel con gli extra che servono (`fmc-django[exports,images] @ …`) e, per chi usa `suggest`, `GEOCODER_BIAS_LAT`/`GEOCODER_BIAS_LON` nei settings e in `.env.example`.

## 0.5.0 (2026-12-12)
- Filtri delle liste (D16, D41), nuovo `fmc_django.common.filters`: `FilterMapMixin` (`filter_map`: parametro → lookup, o tupla di lookup in OR) e `apply_filter_map(queryset, params, filter_map)`. Il testo si converte secondo il campo prima di filtrare e un valore che non si converte risponde `400` sul parametro: booleani solo `1` e `0`, interi e id in sole cifre (`5.0` è un errore) dentro l'intervallo della colonna (uguale su SQLite e PostgreSQL), `year`/`iso_year` fra 1000 e 9000, date ISO, datetime con fuso senza overflow in UTC, decimali con le cifre del campo, NaN e infiniti, UUID, IP, durate `HH:MM`, valori delle `choices` (gruppi compresi), byte nullo ovunque; i lookup di testo e i campi di testo prendono il testo com'è. In una tupla in OR escono i campi a cui il valore non si adatta (`400` solo se nessuno lo accetta). Ogni lookup dichiarato si risolve a ogni richiesta: un nome sbagliato, `regex`, `iregex`, `in` e `range` sollevano `ImproperlyConfigured`. I filtri valgono anche nel dettaglio; nessun `distinct`; nessuna query in più. Non ordina: la base del progetto aggiunge l'ordinamento totale dopo.
- Ricerca con jolly: lookup `ilike` (`fmc_django.common.lookups`) su `CharField` e `TextField`: `*` qualsiasi sequenza, `%` un carattere, `_` letterale, pattern su tutto il valore senza distinguere le maiuscole; `UPPER(colonna) LIKE UPPER(pattern) ESCAPE '\'` uguale su SQLite e PostgreSQL (SQLite mette maiuscole solo le lettere ASCII). Si registra dai `ready()` delle app del pacchetto e importando `filters`. Aiuto `has_wildcards(testo)`.
- API dei log: il filtro `code` con `*` o `%` usa `ilike` (la sintassi è nel docstring di `LogViewSet`, che DRF pubblica in OPTIONS); senza resta esatto come prima. Corretti due 500: byte nullo in un filtro di testo o in `search` e date agli estremi (`9999-12-31`, `0001-01-01`) ora rispondono 400 sul parametro.
- Comando `log_codes` (L26): domini, sottosistemi, severità, codici riservati (con `*` al posto del dominio) e codici del progetto con severità, costante e frase inglese, solo su stdout. Il modulo dei codici propri è la nuova impostazione `FMC_LOG_CODES_MODULE` (default `common.log_codes`).
- Durate `HH:MM` (D48): `fmc_django.common.durations` (`format_duration(value, signed=False)`, `parse_duration(text)`) e `HoursMinutesField` in `fmc_django.common.serializers`, un `CharField` (OPTIONS dice `string`) con `min_value`/`max_value` come `timedelta`. Un valore salvato con i secondi resta intatto se il testo ricevuto è quello mostrato per lui: salvare un form senza toccare la durata non scrive righe nel log. I `DurationField` dei modelli non si mappano in automatico.
- Traduzioni italiane dei nuovi testi nel catalogo di `fmc_django.system.log`.
- Per aggiornare (compatibile, 0.x MINOR): niente è obbligatorio. Cambia da solo il filtro `code` dei log: prima `*` e `%` erano caratteri letterali e ora sono jolly; i due 500 diventano 400. Per adottare le novità: `FilterMapMixin` al posto della copia del progetto (attenzione: i parametri sbagliati, prima ignorati in silenzio, ora rispondono 400, e un lookup dichiarato male solleva `ImproperlyConfigured`); `code__ilike` dove l'utente cerca codici; `FMC_LOG_CODES_MODULE` solo se i codici propri non stanno in `common/log_codes.py`; `HoursMinutesField` al posto dei `CharField` con funzioni di conversione proprie (attenzione: `validated_data` contiene già un `timedelta`; il tetto si dà con `max_value`, non con `max_length`, che sparisce anche da OPTIONS; minuti oltre 59 e segno meno sono errori; i secondi si arrotondano al minuto invece di troncarsi).

## 0.4.0 (2026-12-12)
- Indirizzi e coordinate (I07), nuovo modulo `fmc_django.common.integrations.geocoding` (app `fmc_geocoding`, senza tabelle; da aggiungere a `INSTALLED_APPS`), con il driver Photon:
  - `locate_address(street, zip_code, city, country="IT", *, log=True)` restituisce `Location(latitude, longitude, precision)` (Decimal a 7 decimali, dentro i limiti; `precision` `number` o `street`) solo se il risultato coincide per città (senza accenti, maiuscole, apostrofi; anche frazione o quartiere), CAP (se il servizio lo dà), parole della via (tipo, articoli e civico esclusi; abbreviazioni, iniziali, santi abbreviati, numeri romani e in lettere) e paese; `classify_area(name, country="IT")` e `is_municipality()` dicono se un nome è esattamente un comune («Meda» sì, «Milano Nord» no); `is_enabled()`. Esiti distinti: `AddressNotFound`, `GeocoderUnavailable`, `GeocoderDisabled` (tutte `GeocoderError`, con `user_message` tradotto, `reason` e `status`; mai l'indirizzo o l'URL).
  - Impostazioni `GEOCODER_ACT` (spento), `GEOCODER_DRIVER` (`photon`), `GEOCODER_URL`, `GEOCODER_TIMEOUT` (3) e `FMC_GEOCODER_LOG_CODE` (default `SYSEX04S`); controlli `fmc_geocoding.E001` (acceso senza un `GEOCODER_URL` http o https, ferma `migrate`, `check`, `runserver` e i test), `E002` (driver), `E003` (timeout).
  - Il guasto del servizio si scrive nel log (categoria S, frase leggibile it/en, solo `reason` e `status`) senza mai far fallire il chiamante; la riga sta nella transazione del chiamante e con un rollback si perde (`log=False` e `log_failure()` per scriverla dopo). Un indirizzo non trovato non scrive niente.
  - Solo libreria standard (`http.client`): nessuna dipendenza nuova, nessun redirect seguito, nessun proxy dell'ambiente, risposta limitata a 1 MiB, tempo totale dopo la connessione limitato a 2 volte `GEOCODER_TIMEOUT` (un timer chiude il socket; DNS e tentativi di connessione restano fuori). L'eccezione che sale non ha `__context__` né `__cause__` (l'originale porterebbe l'URL). Traduzione italiana.
  - Confronto prudente: la via con il nome scritto vince su qualsiasi altra, anche se la casa di un'altra via ha il civico; parole in più nel risultato valgono se stanno davanti all'ultima e non sono qualificatori (nuova, vecchia, antica, nord, san, privata, ponte, villa, numeri...): «Via Cavour» = «Via Camillo Benso di Cavour», «Via Roma» ≠ «Via Nuova Roma»; dietro solo dopo un nome di persona da solo («Via Dante» = «Via Dante Alighieri») o un solo numero dopo regnanti e papi («Vittorio Emanuele» = «… Emanuele II»), mai «Via Roma Antica»; nel verso opposto («Via Giuseppe Mazzini» scritta, «Via Mazzini» in OSM) vale con punteggio più basso del nome identico; qualificatori anche cascina, monte, colle, fiume, lago, castello, madonna, chiesa, mercato, stazione, nazionale, case, torre; contesto TLS creato al primo uso e riusato; «I Maggio» è un numero romano e non un articolo; civici con intervallo («10-12»: vale un estremo) e «10 bis», «10 A»; host IPv6 senza porta e certificati https verificati; l'iniziale vale solo fra lettere; «snc» e «int. 3», «scala B», «piano 2» dopo il civico non sono il civico; frazione e quartiere valgono come città solo con il CAP del servizio uguale a quello scritto; tipi di via in più (piazzetta, vico, vicoletto, viuzza, lungotevere, lungarno, discesa); «SS.» è la strada statale prima di un numero e «Santissima» prima di una parola.
- Per aggiornare (compatibile, 0.x MINOR): chi non usa l'integrazione non cambia niente. Per usarla: app in `INSTALLED_APPS`, variabili `GEOCODER_*` nel `.env`, un controllo che chiama `is_enabled()` prima di `locate_address()`. Un progetto che ha già `common/integrations/geocoding` con `suggest()` tiene i suoi suggerimenti (non sono nel pacchetto) e passa a `GeocoderUnavailable` e ai settings del pacchetto.
- Log: una frase leggibile per ogni riga, composta alla lettura nella lingua della richiesta. L'API `logs/` ha il nuovo campo di sola lettura `message`; `summary`, la ricerca, il modello `Log` e le righe già salvate non cambiano, nessuna migrazione.
  - `track_model(domain, model, messages=LogMessages(created=_("..."), updated=_("..."), deleted=_("...")))`: tre frasi tradotte per tabella (così il genere è giusto) con `%(name)s` (`«Nome»`, oppure `#id` per i modelli con `gdpr_sensitive_fields` o `gdpr_str_is_personal`: mai email, nomi di persone o testi dei visitatori) e `%(fields)s` (le etichette dei campi cambiati, da `verbose_name` di oggi; mai i valori). Le frasi si ritrovano per tabella, quindi valgono anche per le righe vecchie. Senza `messages` la frase è generica e senza genere: `Modifica · servizio «X» · titolo`. `register_messages(model, messages)` per i modelli loggati a mano.
  - `LogCode(..., message=_("..."))` facoltativo per i codici propri e `log_event(..., params={...})`: i `params` (solo numeri, id, indirizzi IP e scelte come testo; altri tipi sollevano `TypeError`; il valore di una chiave segreta e un testo che sembra un indirizzo email diventano `[REDACTED]`) si salvano in `detail["params"]`, il testo inglese della frase in `detail["message"]`. Le due chiavi ci sono solo quando servono. `reserved(domain, number, message="")` e `LogCode.parse(code, message="")` accettano la frase.
  - Il tipo di frase (creato, modificato, eliminato) si ricava da `action` (`create`; `update` e `m2m_*`; `delete`), mai dal numero del codice: nelle righe copiate da altre tabelle il numero non dice l'operazione. In lettura si formattano solo segnaposto semplici `%(nome)s` e `%(nome)d` (e `%%`), i valori di `params` si tagliano a 200 caratteri e la frase a 1.000. Per un modello con dati personali, o che non esiste più, la frase e il ripiego non mostrano `info` né `summary` (nelle righe vecchie potrebbero avere un nome) ma `modello #id`, con l'azione in coda se non è creazione, modifica o eliminazione (`contact message #12 · email_sent`); per un modello scomparso `info` si mostra solo se ha già la forma `Model #id`. I `params` non semplici si scartano anche in lettura.
  - Nella frase (non in `summary` né in `changes`) la prima lettera delle etichette dei campi e del nome del modello diventa minuscola quando la seconda è minuscola («Titolo» → «titolo»); le sigle restano come sono («P.IVA», «PEC», «IBAN», «SDI code»).
  - Il testo inglese salvato in `detail["message"]` fa da chiave della traduzione: se lo si cambia nel codice, le righe vecchie restano in inglese. Il frontend mostra `message` come testo, mai come HTML.
  - Righe senza dati sufficienti o malformate: la frase ripiega su `detail["info"]`, poi sulla prima riga di `summary`; una riga rotta non fa fallire l'elenco. Nessuna query in più per riga.
  - Frasi pronte: `fmc_django.auth.log_messages` (accesso riuscito e non riuscito, uscita, password, doppia chiave: params `user`, `ip`, `method`, `removed`) e `fmc_django.system.log.REJECTION_MESSAGES` (richieste rifiutate 90-99: params `method`, `status`). Il pacchetto non scrive i log di accesso né del gestore delle eccezioni: li scrive il progetto, che le sceglie come `message` dei suoi codici. Le righe di riepilogo di `cleanup_old_logs` e `rotate_encryption_key` hanno la loro frase e i conteggi come `params`. Traduzioni italiane nei tre cataloghi.
- Per aggiornare (compatibile, 0.x MINOR): niente è obbligatorio, i progetti che non passano `messages` continuano a funzionare. Per avere le frasi giuste: in `signals.py` passare `messages=` a `track_model()` (una terna per tabella, con `_()` e i segnaposto), dare un `message` ai codici propri e i `params` a `log_event()`, poi `makemessages`. Il frontend legge `message` dall'API. `LogCode` ha un quinto campo con default: rompe anche lo spacchettamento (`domain, subsystem, number, severity = code`) e `len(code)` (ora 5); confrontare i codici con `.code`, non con `==`, e non usarli come chiavi di dizionario o in un insieme, se si usa `message`.

  ```python
  track_model(
      "CMP", Service,
      messages=LogMessages(
          created=_("Created the service %(name)s"),
          updated=_("Edited the service %(name)s: %(fields)s"),
          deleted=_("Deleted the service %(name)s"),
      ),
  )
  LOGIN_FAILED = LogCode("ACC", "AU", 4, "W", message=log_messages.LOGIN_FAILED)
  log_event(LOGIN_FAILED, "login_failed", params={"user": user.pk, "ip": get_client_ip(request)})
  ```

## 0.3.4 (2026-12-11)
- Dipendenze: Django REST framework ammesso fino alla 3.18 (`djangorestframework>=3.17,<3.19`), per le correzioni di sicurezza della 3.18.2 (header `Accept` grandi, charset non testuali, cancellazione di `TokenProxy`). La CI prova DRF 3.17.0 con Django 6.0.0 e DRF 3.18 con l'ultima 6.0. Il pacchetto non legge la forma degli errori: nessuna modifica al codice.
- Da sapere per i progetti che passano a DRF 3.18: gli errori di un serializer annidato con `many=True` arrivano come dizionario con l'indice della riga (`{"items": {"1": {"quantity": [...]}}}`), non più come lista con un elemento per riga; il frontend che li legge va adeguato.

## 0.3.3 (2026-12-10)
- API: i testi in ingresso hanno gli a capo `\r\n` e `\r` portati a `\n` prima della validazione, per tutti i `ModelSerializer` del progetto senza cambiarli: i campi `CharField` e `TextField` dei modelli (anche quelli tradotti di modeltranslation) si mappano su `NormalizedCharField` (`fmc_django.common.serializers`). Un form con un file parte in multipart e il browser trasforma ogni a capo in `\r\n`: salvato così, il testo cambiava a ogni salvataggio e il log segnalava modifiche che non c'erano. Si attiva dal `ready()` di `fmc_django.system.log`, `fmc_django.auth` o `fmc_django.system.settings`. Restano come inviati i segreti di `EncryptedTextField` e i campi dichiarati a mano nel serializer. I testi già salvati con `\r\n` li normalizza il progetto, con una migrazione di dati.
- Doppia chiave: nuovo segnale `mfa_user_locked` (`request`, `user`), inviato con `send()` dentro la transazione (L01) quando l'errore appena contato raggiunge il limite per utente, una volta per finestra, dal secondo passo e dalla conferma con il ticket. Serve al progetto per scrivere il log e avvisare l'utente. `count_failure` ora restituisce `True` in quel caso. Se il receiver fallisce, l'errore arriva alla vista; il contatore torna indietro con la transazione solo con una cache sul database (`DatabaseCache`), con una cache in memoria resta al limite e il segnale di quella finestra si perde.

## 0.3.2 (2026-12-10)
- Sicurezza, doppia chiave: limite per utente sui codici sbagliati, che somma gli errori di tutti i ticket (prima il limite era solo per ticket, e chi aveva la password poteva provare circa 50 codici all'ora). Contatore nella cache con l'id dell'utente (mai l'email), finestra fissa dal primo errore: `MFA_USER_MAX_FAILURES` (default 10) e `MFA_USER_FAILURE_SECONDS` (default 3600). Oltre il limite il secondo passo e la conferma della configurazione con il ticket rispondono 429 «Too many attempts: try again later.» anche con il codice giusto, senza consumare il ticket; un accesso riuscito, lo sblocco dello staff e `reset_mfa` (`mfa.remove_all`) azzerano il contatore. Un errore di configurazione (`fmc_auth.E004`) se una delle due impostazioni è minore di 1. Il contatore è letto e riscritto sotto il blocco della riga dell'utente: serve un database con `select_for_update` reale (PostgreSQL).
- **Incompatibile** per chi chiama a mano `mfa.count_failure`: ora è `count_failure(token, user)`, perché conta anche l'errore dell'utente. Le viste del pacchetto sono già aggiornate; nessun progetto noto la chiama.
- Nuovo controllo `fmc_auth.W002` (tag `database`): avvisa quando `MFA_TOTP_ACT` o `MFA_PASSKEY_ACT` è spento ma ci sono utenti con quel metodo, con il numero di utenti (entrano con la sola password). Salta i database dove le tabelle della doppia chiave non esistono ancora (prima di `migrate`).
- Impostazioni: porta SMTP ammessa solo fra 25, 465, 587 e 2525 (modello e API, errore sotto `mail_port`); migrazione `0004_smtp_port_choices`, solo `AlterField`. Una riga già salvata con un'altra porta resta leggibile, ma non si salva finché non si cambia la porta.
- README: impostazioni del limite per utente, W002 e comandi di sviluppo uguali su Windows e Linux.

## 0.3.1 (2026-12-08)
- Doppia chiave: i segnali del log (`mfa_method_added`, `mfa_method_removed`, `mfa_backup_codes_renewed`, `mfa_reset` del comando `reset_mfa`) partono dentro la transazione della modifica (L01). Se il receiver del progetto che scrive il log fallisce, metodo, codici di riserva o sblocco tornano come prima, invece di restare senza la loro riga. Chi monta lo sblocco dello staff con `mfa.remove_all()` mette anche il segnale `mfa_reset` nella stessa `transaction.atomic()`.
- Password: nuovo segnale `password_changed_log` (`user`), inviato con `send()` dentro la transazione del cambio e del reset (L01): se il log fallisce, la password non cambia. `password_changed` resta per l'email, dopo il commit con `send_robust()`. Compatibile: un progetto che non cambia continua a loggare da `password_changed`, fuori dalla transazione come prima; per avere L01 sposta il receiver del log su `password_changed_log`.
- Logout: prima `logout()`, poi `logged_out` con `send_robust()`. Se il log fallisce la sessione è comunque chiusa e l'errore va in console (eccezione voluta a L01). Il segnale parte dentro `log_context(user=user, path=...)`: le righe hanno ancora come autore chi è uscito, senza cambi nei progetti.

## 0.3.0 (2026-12-06)
- `fmc_django.auth` (etichetta `fmc_auth`): base astratta dell'Utente con login per email, email unica senza distinguere maiuscole (AU07, AU08), aiuti della gerarchia `can_manage()`, `can_grant_superuser()`, `is_self()` (AU06).
- Viste di accesso a sessione + CSRF sotto `/api/auth/` (`csrf/`, `login/`, `logout/`, cambio e recupero password), con limiti per IP, per email e per utente (D22) e segnali `login_succeeded`, `login_failed`, `logged_out`, `password_reset_requested`, `password_changed`: log ed email li collega il progetto.
- Doppia chiave (AU02, AU03), spenta di default:
  - codice da app (TOTP) con segreto cifrato in `TotpDevice` (di django-otp solo il calcolo del codice) e passkey (WebAuthn, libreria `webauthn`) in `WebAuthnCredential`, solo chiave pubblica;
  - codici di riserva monouso salvati solo come hash (`BackupCode`);
  - regole per gruppo da `MFA_TOTP_ACT`, `MFA_PASSKEY_ACT`, `MFA_REQUIRED_{SUPERUSER,STAFF,USERS}`, `MFA_METHODS_*`, `MFA_PASSKEY_RP_ID`, `MFA_PASSKEY_RP_NAME`, `MFA_PASSKEY_ORIGINS`, `MFA_TOTP_ISSUER`; controlli `fmc_auth.E001`-`E003` e `W001`;
  - il login risponde con un ticket (3 minuti, una volta sola, 5 errori) quando serve il secondo passo (`mfa/verify/`, `mfa/passkey/login-options/`) o la prima configurazione; scope di throttling `mfa_verify`;
  - gestione dell'utente sotto `/api/auth/mfa/`: stato, codice da app, passkey, codici di riserva; l'ultimo metodo di chi è obbligato non si toglie;
  - `mfa.remove_all()` per lo sblocco dello staff, che il progetto monta sulla sua gestione utenti; comando `reset_mfa <login>` per il superuser unico, che nessuno può sbloccare dall'API (AU06);
  - segnali `mfa_failed`, `mfa_method_added`, `mfa_method_removed`, `mfa_backup_codes_renewed`, `mfa_reset`; `login_succeeded` riceve `method` dopo il secondo passo.
- `fmc_django.common`: permessi `PublicReadOnly`, `IsClient`, `IsStaff`, IP del client, `EncryptedTextField` con `SETTINGS_ENCRYPTION_KEY` (D38).
- `fmc_django.system.settings` (etichetta `fmc_settings`): Impostazioni dal gestionale in una riga sola, segreti solo in scrittura, comando `rotate_encryption_key`, posta dell'applicazione `app_mail()` (D37).
- `fmc_django.system.health`: `/api/health/` (P10).
- Nuove dipendenze: `django-otp`, `webauthn`.

## 0.2.0 (2026-12-03)
- `fmc_django.system.log`: codici (`LogCode`, `reserved()`, `registry_errors()`), oscuramento dei segreti, `log_event()` con sintesi, `log_created/updated/deleted`, `diff_instances()`, `record_snapshot()`, contesto della richiesta e segnale `audit_event`.
- Impostazioni `FMC_LOG_SUBSYSTEMS` e `FMC_LOG_ACTIONS`.
- `track_model()`: creazione, modifica e cancellazione di un modello dai suoi signal (L17), una riga sola in `post_save`. Con `save(update_fields=...)` confronta solo quei campi; senza campi seguiti fra quelli salvati non legge la riga precedente.
- Nome nella sintesi: `Model #id` anche per i modelli con `gdpr_str_is_personal = True`, il cui `str()` mostra dati personali di un altro record (L10).
- App `fmc_django.system.log` (etichetta `fmc_log`): modello `Log` con migrazione `0001`, receiver che salva le righe nella stessa transazione, `LogContextMiddleware` (utente e solo `request.path`), molti-a-molti (`m2m_receiver()`, `log_m2m()`), operazioni in blocco (`bulk_operation()`), comando `cleanup_old_logs`, traduzione italiana.
- API di sola lettura `logs/` (`fmc_django.system.log.urls`), solo staff e superuser, con filtri per dominio, sottosistema, severità, codice, tabella, record, azione, utente, periodo e ricerca.
- Impostazioni `FMC_LOG_RETENTION_DAYS`, `FMC_LOG_ERROR_RETENTION_DAYS`, `FMC_LOG_SYSTEM_DOMAIN`, `FMC_LOG_CLEANUP_CODE`.

## 0.1.0 (2026-12-03)
- Prima versione di prova: struttura del pacchetto, CI e rilascio.
