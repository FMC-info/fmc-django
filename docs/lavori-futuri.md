# Lavori futuri

Lavori decisi ma rinviati a una prossima versione 0.x del pacchetto, con il motivo. Quando un lavoro entra in una versione, la voce passa nel `CHANGELOG.md` e si toglie da qui.

| Lavoro | Dove | Motivo del rinvio | Deciso il |
|---|---|---|---|
| Province sarde del 2025 | `fmc_django.common.provinces` (`PROVINCES`, `province_code`, `validate_italian_province`) | La 0.6.0 ha le 107 sigle storiche. Le nuove province della Sardegna vanno aggiunte con le loro sigle e i nomi che usano OSM e Photon, tenendo valide le sigle soppresse per i dati già salvati. | 2026-12-16 |
| Chiavi dei `DictField` nei codici per campo (L10, L12) | `fmc_django.common.exceptions` (`_field_codes`, `_field_name`) | Una chiave scelta dal client che ha la forma di un identificatore (es. `mario_rossi`) arriva ancora nella riga di log, tagliata a 50 caratteri: può essere un dato personale. Soluzione possibile: tenere solo i nomi dei campi dichiarati nel serializer della vista e scrivere `?` per tutto il resto; serve il serializer nel contesto del gestore, che oggi non lo legge. | 2026-12-16 |
| Traceback in console dei 4xx causati da un ricevente di segnale (L12, D42) | `fmc_django.common.exceptions` | L12 assegna al gestore comune il traceback completo in console quando un 4xx nasce da un ricevente di segnale che fallisce; oggi lo scrive chi chiama `send_robust()`, e il gestore non sa che l'errore viene da lì. Serve un modo per passare al gestore l'errore del ricevente (es. un attributo sull'eccezione o sulla richiesta). | 2026-12-16 |
| Archivio per la migrazione (D52) | `fmc_django.common.exports` o un modulo nuovo | La 0.6.0 ha solo le esportazioni a tabella (D44). Manca l'altra metà del lavoro 43: l'esportazione completa dei dati di un progetto per la migrazione. | 2026-12-16 |
