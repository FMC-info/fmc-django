"""Segnali delle viste di accesso: il progetto collega email e log con i suoi codici (K06).

Sono segnali propri e non quelli di Django (`user_logged_in`...): quelli partono anche da
`client.login()` dei test e da ogni `login()`, qui partono solo dalle viste dell'API.

Argomenti:
- `login_succeeded`, `logged_out`: `request`, `user` (`login_succeeded` anche `method` quando
  il login ha chiesto il secondo fattore: `totp`, `backup`, `passkey`);
- `mfa_failed`: `request`, `user`, `method` (codice o passkey sbagliati al secondo passo);
- `mfa_method_added`, `mfa_method_removed`: `request`, `user`, `method` (`totp` o `passkey`);
- `mfa_backup_codes_renewed`: `request`, `user`;
- `mfa_reset`: `request`, `actor` (lo staff che sblocca), `user`, `removed` (righe tolte);
  `request` e `actor` valgono None dal comando `reset_mfa`;
- `login_failed`: `request`, `email` (quella inviata: va cercata, mai scritta nel log);
- `password_reset_requested`: `email`, `lang`, `protocol`;
- `password_changed`: `user`, `lang`, `protocol`.
`lang` e `protocol` servono ai link delle email, che si scrivono più tardi, senza la richiesta.
"""

from django.dispatch import Signal

login_succeeded = Signal()
login_failed = Signal()
logged_out = Signal()
password_reset_requested = Signal()
password_changed = Signal()
mfa_failed = Signal()
mfa_method_added = Signal()
mfa_method_removed = Signal()
mfa_backup_codes_renewed = Signal()
mfa_reset = Signal()
