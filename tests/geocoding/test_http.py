"""The HTTP call of the address service, against a local socket server on 127.0.0.1 (no external network)."""

import json
import os
import socket
import ssl
import threading
import time
from unittest import mock

from django.test import SimpleTestCase, override_settings

from fmc_django.common.integrations.geocoding import http
from fmc_django.common.integrations.geocoding.exceptions import GeocoderUnavailable


class Server:
    """Accepts connections and gives each one to `handler(conn, request)`, in its own thread."""

    def __init__(self, handler, family=socket.AF_INET):
        self.handler, self.requests = handler, []
        self.listener = socket.socket(family)
        self.listener.bind(("::1" if family == socket.AF_INET6 else "127.0.0.1", 0))
        self.listener.listen(8)
        port = self.listener.getsockname()[1]
        self.url = f"http://[::1]:{port}" if family == socket.AF_INET6 else f"http://127.0.0.1:{port}"
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                conn, _address = self.listener.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        try:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                data += chunk
            self.requests.append(data.decode("latin-1"))
            self.handler(conn)
        except OSError:
            pass  # il client ha chiuso: è quello che ci si aspetta dai casi lenti
        finally:
            conn.close()

    def close(self):
        try:
            # Su Linux close() da sola non basta: la accept() bloccata nell'altro thread tiene aperta
            # la porta e accetterebbe ancora una connessione.
            self.listener.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass  # su Windows un socket in ascolto non si può chiudere così, e non serve
        self.listener.close()


def reply(status, body=b"", headers=()):
    head = [f"HTTP/1.1 {status} X", f"Content-Length: {len(body)}", "Connection: close", *headers, "", ""]
    return "\r\n".join(head).encode() + body


def answer(payload, status=200, headers=()):
    return lambda conn: conn.sendall(reply(status, payload, headers))


def drip(prefix, count=10_000, pause=0.05):
    """Sends `prefix` and then one byte at a time: every single read is fast, the call never ends."""

    def handler(conn):
        conn.sendall(prefix)
        for _ in range(count):
            time.sleep(pause)
            conn.sendall(b" ")

    return handler


class HttpTests(SimpleTestCase):
    def serve(self, handler):
        server = Server(handler)
        self.addCleanup(server.close)
        return server

    def call(self, server, path="/api", params=(("q", "Via Roma"),), **settings):
        values = {"GEOCODER_URL": server.url, "GEOCODER_TIMEOUT": 3, **settings}
        with override_settings(**values):
            return http.get_json(path, list(params))

    def failure(self, server, **settings):
        started = time.monotonic()
        with self.assertRaises(GeocoderUnavailable) as caught:
            self.call(server, **settings)
        error = caught.exception
        # Né l'indirizzo né l'URL stanno nell'eccezione o nella sua catena: __context__ trascinerebbe l'URL.
        self.assertIsNone(error.__context__)
        self.assertIsNone(error.__cause__)
        for text in (str(error), repr(error), *map(str, error.args)):
            self.assertNotIn("127.0.0.1", text)
            self.assertNotIn("Roma", text)
        return error, time.monotonic() - started

    def test_reads_the_json_and_sends_the_request(self):
        server = self.serve(answer(json.dumps({"features": []}).encode()))
        found = self.call(server, params=[("q", "Cantù, 22063"), ("layer", "house"), ("layer", "street")])
        self.assertEqual(found, {"features": []})
        first_line, *headers = server.requests[0].split("\r\n")
        self.assertEqual(first_line, "GET /api?q=Cant%C3%B9%2C%2022063&layer=house&layer=street HTTP/1.1")
        self.assertIn("User-Agent: fmc-geocoder/1", headers)

    def test_a_path_in_the_address_is_kept(self):
        server = self.serve(answer(b"{}"))
        self.call(server, GEOCODER_URL=f"{server.url}/photon/")
        self.assertTrue(server.requests[0].startswith("GET /photon/api?"))

    def test_no_proxy_from_the_environment(self):
        server = self.serve(answer(b"{}"))
        environment = {"HTTP_PROXY": "http://proxy.invalid:3128", "http_proxy": "http://proxy.invalid:3128"}
        with mock.patch.dict(os.environ, environment):
            self.assertEqual(self.call(server), {})
        self.assertEqual(len(server.requests), 1)

    def test_a_redirect_is_not_followed(self):
        other = self.serve(answer(b"{}"))
        server = self.serve(answer(b"", 302, [f"Location: {other.url}/api"]))
        error, _elapsed = self.failure(server)
        self.assertEqual((error.reason, error.status), ("http_error", 302))
        self.assertEqual(other.requests, [])

    def test_http_errors_carry_only_the_status(self):
        for code in (404, 500, 503):
            error, _elapsed = self.failure(self.serve(answer(b"Via Roma secret", code)))
            self.assertEqual((error.reason, error.status), ("http_error", code))

    def test_invalid_json(self):
        for body in (b"<html>", b"", b"\xff\xfe"):
            error, _elapsed = self.failure(self.serve(answer(body)))
            self.assertEqual(error.reason, "invalid_json")

    def test_deeply_nested_json_is_invalid_json(self):
        body = b"[" * 200_000 + b"]" * 200_000
        error, _elapsed = self.failure(self.serve(answer(body)))
        self.assertEqual(error.reason, "invalid_json")

    def test_answer_too_large_is_refused(self):
        body = b'"' + b"a" * http.MAX_BYTES + b'"'
        error, _elapsed = self.failure(self.serve(answer(body)))
        self.assertEqual(error.reason, "too_large")

    def test_answer_at_the_limit_is_read(self):
        body = b'"' + b"a" * (http.MAX_BYTES - 2) + b'"'
        self.assertEqual(len(self.call(self.serve(answer(body)))), http.MAX_BYTES - 2)

    def test_ipv6_host_with_a_port(self):
        try:
            server = Server(answer(b"{}"), family=socket.AF_INET6)
        except OSError:
            self.skipTest("no IPv6 loopback")
        self.addCleanup(server.close)
        self.assertEqual(self.call(server), {})
        self.assertIn("Host: [::1]:", server.requests[0])

    def test_ipv6_host_without_a_port_gets_the_default_port(self):
        # Senza la porta esplicita http.client riscompone «::1» e sbaglia host e porta.
        for url, port, secure in (
            ("http://[::1]/", 80, False),
            ("https://[::1]", 443, True),
            ("http://[::1]:8080", 8080, False),
        ):
            name = "HTTPSConnection" if secure else "HTTPConnection"
            with mock.patch.object(http, name) as connection, override_settings(GEOCODER_URL=url):
                connection.return_value.getresponse.return_value.status = 500
                with self.assertRaises(GeocoderUnavailable):
                    http.get_json("/api", [("q", "x")])
            self.assertEqual(connection.call_args.args[:2], ("::1", port), url)

    def test_the_tls_context_is_created_once_at_first_use(self):
        self.addCleanup(setattr, http, "_context", http._context)
        http._context = None
        with mock.patch.object(http, "ssl") as fake_ssl:
            first, second = http._tls_context(), http._tls_context()
        self.assertIs(first, second)
        fake_ssl.create_default_context.assert_called_once_with()

    def test_https_verifies_the_certificate_and_the_host_name(self):
        self.addCleanup(setattr, http, "_context", http._context)
        http._context = None
        with (
            mock.patch.object(http, "HTTPSConnection") as connection,
            override_settings(GEOCODER_URL="https://geo.example.org"),
        ):
            connection.return_value.getresponse.return_value.status = 500
            with self.assertRaises(GeocoderUnavailable):
                http.get_json("/api", [("q", "x")])
        context = connection.call_args.kwargs["context"]
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)

    def test_the_timer_is_cancelled_on_every_path(self):
        started = []

        class Recorded(threading.Timer):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.cancelled = False
                started.append(self)

            def cancel(self):
                self.cancelled = True
                super().cancel()

        refused = Server(answer(b"{}"))
        refused.close()
        cases = (
            (answer(b"{}"), {}),
            (answer(b"x", 500), {}),
            (answer(b"nope"), {}),
            (answer(b'"' + b"a" * http.MAX_BYTES + b'"'), {}),
            (lambda conn: None, {}),
            (lambda conn: time.sleep(2), {"GEOCODER_TIMEOUT": 0.2}),
        )
        with mock.patch.object(http, "threading", mock.Mock(Timer=Recorded)):
            for handler, settings in cases:
                try:
                    self.call(self.serve(handler), **settings)
                except GeocoderUnavailable:
                    pass
            with self.assertRaises(GeocoderUnavailable):
                self.call(refused)
        self.assertEqual(len(started), len(cases) + 1)
        self.assertTrue(all(timer.cancelled for timer in started))

    def test_connection_refused(self):
        server = Server(answer(b"{}"))
        server.close()
        error, _elapsed = self.failure(server)
        self.assertEqual((error.reason, error.status), ("connection", 0))

    def test_connection_dropped(self):
        error, _elapsed = self.failure(self.serve(lambda conn: None))
        self.assertEqual(error.reason, "connection")

    def test_not_an_http_address(self):
        for url in ("ftp://127.0.0.1", "", "http://127.0.0.1:99999", "http://", "nonsense"):
            with self.assertRaises(GeocoderUnavailable) as caught, override_settings(GEOCODER_URL=url):
                http.get_json("/api", [("q", "x")])
            self.assertEqual(caught.exception.reason, "connection", url)
            self.assertIsNone(caught.exception.__context__)

    def test_silent_server_times_out(self):
        error, elapsed = self.failure(self.serve(lambda conn: time.sleep(5)), GEOCODER_TIMEOUT=0.3)
        self.assertEqual(error.reason, "timeout")
        self.assertLess(elapsed, 2)

    def test_headers_sent_one_byte_at_a_time_hit_the_total_limit(self):
        # Ogni lettura ha un byte entro il timeout: senza un limite sul totale la chiamata non finirebbe.
        server = self.serve(drip(b"HTTP/1.1 200 OK\r\nX-Slow: "))
        error, elapsed = self.failure(server, GEOCODER_TIMEOUT=0.3)
        self.assertEqual(error.reason, "timeout")
        self.assertLess(elapsed, 2)

    def test_body_sent_one_byte_at_a_time_hits_the_total_limit(self):
        server = self.serve(drip(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n["))
        error, elapsed = self.failure(server, GEOCODER_TIMEOUT=0.3)
        self.assertEqual(error.reason, "timeout")
        self.assertLess(elapsed, 2)

    def test_truncated_by_the_timer_is_never_returned_as_an_answer(self):
        # Senza Content-Length il corpo finisce con la chiusura: il timer non deve farlo passare per completo.
        server = self.serve(drip(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n{}"))
        error, _elapsed = self.failure(server, GEOCODER_TIMEOUT=0.3)
        self.assertEqual(error.reason, "timeout")
