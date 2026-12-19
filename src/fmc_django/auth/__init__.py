"""Autenticazione comune dei progetti FMC (AU01, AU08): basi dell'Utente, viste di accesso, doppia chiave.

Il modello Utente resta nel progetto (K03): eredita da `AbstractEmailUser` (accesso con l'email) o da
`AbstractUsernameUser` (accesso con il nome utente, email facoltativa) e aggiunge i suoi campi.
"""
