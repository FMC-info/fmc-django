# Changelog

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
