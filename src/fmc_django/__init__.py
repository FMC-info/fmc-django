"""Codice comune dei progetti Django di FMC-info.

Le app si aggiungono a INSTALLED_APPS una per una (fmc_django.system.log, fmc_django.auth...):
il progetto prende solo quelle che usa. Il pacchetto non legge mai il .env (E03):
le impostazioni FMC_* hanno un default e il progetto le passa dai suoi settings.
"""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("fmc-django")
except PackageNotFoundError:  # sorgente non installato (es. test lanciati dalla cartella)
    __version__ = "0.0.0"
