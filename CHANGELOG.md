# Changelog

## 0.4.0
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
