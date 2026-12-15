# Lavori futuri

Lavori decisi ma rinviati a una prossima versione 0.x del pacchetto, con il motivo. Quando un lavoro entra in una versione, la voce passa nel `CHANGELOG.md` e si toglie da qui.

| Lavoro | Dove | Motivo del rinvio | Deciso il |
|---|---|---|---|
| Province sarde del 2025 | `fmc_django.common.provinces` (`PROVINCES`, `province_code`, `validate_italian_province`) | La 0.6.0 ha le 107 sigle storiche. Le nuove province della Sardegna vanno aggiunte con le loro sigle e i nomi che usano OSM e Photon, tenendo valide le sigle soppresse per i dati già salvati. | 2026-12-16 |
| Archivio per la migrazione (D52) | `fmc_django.common.exports` o un modulo nuovo | La 0.6.0 ha solo le esportazioni a tabella (D44). Manca l'altra metà del lavoro 43: l'esportazione completa dei dati di un progetto per la migrazione. | 2026-12-16 |
