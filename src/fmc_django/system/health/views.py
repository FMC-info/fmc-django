"""State of the site, read by the release script after a restart (P10)."""
# Il controllo della cache solo legge: è una GET anonima senza limite, e con DatabaseCache ogni
# scrittura sarebbe una riga scritta nel database a ogni richiesta. Niente throttling per lo
# stesso motivo (il contatore scriverebbe); un eventuale limite va in nginx.

import logging

from django.core.cache import cache
from django.db import connection
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from fmc_django.common.views import APIView

logger = logging.getLogger(__name__)

CACHE_KEY = "health"


def check_database():
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")


def check_cache():
    # Con DatabaseCache la lettura fallisce se la tabella manca o il database non risponde.
    cache.get(CACHE_KEY)


class HealthView(APIView):
    """GET: 200 when the database and the cache answer, otherwise 503. No other data."""

    # Nessuna autenticazione: leggere la sessione fallirebbe proprio quando il database è giù.
    authentication_classes = []
    permission_classes = [AllowAny]
    http_method_names = ["get", "head"]

    def get(self, request):
        for check in (check_database, check_cache):
            try:
                check()
            except Exception as exc:
                # Solo il tipo: il testo può contenere host e utente del database.
                logger.error("health: %s failed: %s", check.__name__, type(exc).__name__)
                return Response({"status": "error"}, status=503)
        return Response({"status": "ok"})
