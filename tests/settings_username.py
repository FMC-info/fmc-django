"""Stesso progetto di prova con l'accesso per nome utente (`AbstractUsernameUser`, come bartolomeo).

La CI lancia `runtests.py` due volte, con `DJANGO_SETTINGS_MODULE` a `tests.settings` e a questo modulo.
"""

from tests.settings import *  # noqa: F403

AUTH_USER_MODEL = "username_app.User"
