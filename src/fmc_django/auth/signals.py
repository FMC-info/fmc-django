"""Segnali delle viste di accesso: il progetto collega email e log con i suoi codici (K06).

Sono segnali propri e non quelli di Django (`user_logged_in`...): quelli partono anche da
`client.login()` dei test e da ogni `login()`, qui partono solo dalle viste dell'API.

Argomenti:
- `login_succeeded`, `logged_out`: `request`, `user` (`login_succeeded` anche `method` quando
  il login ha chiesto il secondo fattore: `totp`, `backup`, `passkey`);
- `mfa_failed`: `request`, `user`, `method` (codice o passkey sbagliati al secondo passo);
- `mfa_user_locked`: `request`, `user`; l'errore appena contato ha raggiunto il limite per utente
  (`MFA_USER_MAX_FAILURES`): parte una volta per finestra, con `send()` dentro la transazione
  (L01), per il log e per avvisare l'utente che qualcuno ha la sua password;
- `mfa_method_added`, `mfa_method_removed`: `request`, `user`, `method` (`totp` o `passkey`);
- `mfa_backup_codes_renewed`: `request`, `user`;
- `mfa_reset`: `request`, `actor` (lo staff che sblocca), `user`, `removed` (righe tolte);
  `request` e `actor` valgono None dal comando `reset_mfa`;
- `login_failed`: `request`, `email` (quella inviata: va cercata, mai scritta nel log); con l'accesso
  per nome utente (`AbstractUsernameUser`) `login`, il nome inviato, ed `email`, quella dell'utente con
  quel nome (attivo o no) o None;
- `password_reset_requested`: `email`, `lang`, `protocol`; con l'accesso per nome utente `login`, il
  nome inviato, ed `email`, quella a cui mandare il link (`login_field.reset_recipient`: utente attivo,
  con password usabile ed email) o None: con None non parte niente, e la risposta è la stessa;
- `password_changed_log`: `user`; per il log del cambio o del reset della password. Parte con
  `send()` dentro la transazione del cambio (L01): se il receiver fallisce, la password non cambia;
- `password_changed`: `user`, `lang`, `protocol`; per l'email di conferma. Parte dopo il commit,
  con `send_robust()`: un errore della posta non annulla il cambio. Il log non va collegato qui. Con
  `by_staff=True` la password l'ha reimpostata lo staff, a un utente che ha l'email: mai la password;
- `email_changed`: `user` (con l'email nuova, o senza), `old_email` (quella di prima, None se non c'era),
  `actor` (lo staff), `lang`, `protocol`; per l'avviso al **vecchio** indirizzo, quando c'era: chi ha rubato
  una sessione dello staff cambia l'email e poi chiede il link di recupero. Parte dalla gestione utenti
  quando lo staff mette, sostituisce o toglie l'email di un altro utente, dopo il commit e con
  `send_robust()`, come `password_changed`. Il pacchetto non manda email. Il log non va collegato qui:
  la modifica la registra il tracciamento del modello del progetto;
- `temporary_password_issued`: `request` (None fuori da una richiesta), `actor` (lo staff), `user`,
  `with_email` (True: l'utente ha l'email e lo staff ha confermato); per il log. Parte con `send()`
  dentro la transazione (L01): se il receiver fallisce, la password non cambia. Non porta mai la
  password, che non va scritta da nessuna parte.
`lang` e `protocol` servono ai link delle email, che si scrivono più tardi, senza la richiesta.

`logged_out` parte dopo il logout, con `send_robust()`: se il log fallisce la sessione è comunque
chiusa (eccezione voluta a L01). `request.user` è già anonimo: la vista invia il segnale dentro
`log_context(user=user)`, così le righe del log hanno come autore chi è uscito.
"""

from django.dispatch import Signal

login_succeeded = Signal()
login_failed = Signal()
logged_out = Signal()
password_reset_requested = Signal()
password_changed = Signal()
password_changed_log = Signal()
email_changed = Signal()
temporary_password_issued = Signal()
mfa_failed = Signal()
mfa_user_locked = Signal()
mfa_method_added = Signal()
mfa_method_removed = Signal()
mfa_backup_codes_renewed = Signal()
mfa_reset = Signal()
