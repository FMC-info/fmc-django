"""The one HTTP call of the address service, with the standard library (no new dependency).

Choices that matter, all on purpose:
- `http.client` and not `urllib.request`: it never follows a redirect (an answer that sends elsewhere
  is a failure, never a second request to another host: SSRF) and never reads HTTP_PROXY from the
  environment (the addresses typed by people must not go through a proxy nobody chose for this);
- the whole call after the connection is open has a real time limit of twice GEOCODER_TIMEOUT: a timer
  shuts the socket down, so a server that sends one byte at a time, in the headers or in the body, cannot
  keep the call open. GEOCODER_TIMEOUT is also the limit of each single operation. The only parts that
  the limit does not reach are the DNS lookup (`getaddrinfo` cannot be interrupted) and each connection
  attempt beyond GEOCODER_TIMEOUT; with an address that is an IP or a name in the container network the
  lookup takes no time;
- the answer is read up to MAX_BYTES: a bigger one is refused, never kept in memory;
- generic User-Agent, nothing about the project or the site;
- the failure is raised after the `except` blocks, so the original error (that carries the URL) is not
  kept in `__context__` or `__cause__` of the exception that goes up.
"""

import json
import socket
import ssl
import threading
import time
import urllib.parse
from http.client import HTTPConnection, HTTPException, HTTPSConnection

from fmc_django.common.settings import fmc_setting

from .exceptions import GeocoderUnavailable

MAX_BYTES = 1024 * 1024
USER_AGENT = "fmc-geocoder/1"
_CHUNK = 64 * 1024


class _TooLarge(Exception):
    pass


_context = None


def _tls_context():
    """Default context (certificates and host name verified), created on first use: loading the CA store is slow."""
    global _context
    if _context is None:
        _context = ssl.create_default_context()
    return _context


def _expire(connection, state):
    state["expired"] = True
    sock = connection.sock
    if sock is not None:
        try:
            # Sveglia la recv bloccata nell'altro thread, su Windows e su Linux.
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def _read(response, deadline):
    chunks, size = [], 0
    while True:
        chunk = response.read1(_CHUNK)
        if not chunk:
            return b"".join(chunks)
        size += len(chunk)
        if size > MAX_BYTES:
            raise _TooLarge
        chunks.append(chunk)
        # Oltre al timer: se il server continua a mandare un byte alla volta il giro si ferma da solo.
        if time.monotonic() > deadline:
            raise TimeoutError


def _fetch(base, target, timeout):
    """(body, None, 0) or (None, reason, status): never raises, so the caller can raise with no context."""
    state = {"expired": False}
    started = time.monotonic()
    connection = timer = None
    body, reason, status = None, None, 0
    try:
        # La porta è sempre esplicita: senza, http.client riscompone «::1» di un host IPv6 e sbaglia.
        if base.scheme == "https":
            connection = HTTPSConnection(base.hostname, base.port or 443, timeout=timeout, context=_tls_context())
        elif base.scheme == "http":
            connection = HTTPConnection(base.hostname, base.port or 80, timeout=timeout)
        else:
            raise ValueError("scheme")
        timer = threading.Timer(2 * timeout, _expire, (connection, state))
        timer.daemon = True
        timer.start()
        connection.connect()
        if state["expired"]:
            raise TimeoutError
        connection.request("GET", target, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        response = connection.getresponse()
        if 200 <= response.status < 300:
            body = _read(response, started + 2 * timeout)
        else:
            reason, status = "http_error", response.status
    except _TooLarge:
        reason = "too_large"
    except TimeoutError:
        reason = "timeout"
    except (OSError, HTTPException, ValueError):
        # Connessione rifiutata o interrotta, risposta malformata; ValueError: indirizzo non valido.
        reason = "connection"
    finally:
        if timer is not None:
            timer.cancel()
        if connection is not None:
            connection.close()
    if state["expired"]:
        # Il socket è stato chiuso dal timer: una risposta troncata non è una risposta.
        return None, "timeout", 0
    return body, reason, status


def get_json(path, params):
    """GET `GEOCODER_URL` + path with `params` (list of pairs) and the JSON answer; GeocoderUnavailable on any failure."""
    base = _parse(str(fmc_setting("GEOCODER_URL")).strip())
    if base is None:
        raise GeocoderUnavailable("connection")
    timeout = float(fmc_setting("GEOCODER_TIMEOUT"))
    query = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
    body, reason, status = _fetch(base, f"{base.path.rstrip('/')}{path}?{query}", timeout)
    if reason:
        raise GeocoderUnavailable(reason, status)
    try:
        return json.loads(body)
    except (ValueError, RecursionError):  # anche UnicodeDecodeError; RecursionError: JSON annidato
        pass
    raise GeocoderUnavailable("invalid_json")


def _parse(url):
    try:
        parts = urllib.parse.urlsplit(url)
        parts.port  # noqa: B018  (una porta non valida solleva ValueError)
    except ValueError:
        return None
    return parts if parts.hostname else None
