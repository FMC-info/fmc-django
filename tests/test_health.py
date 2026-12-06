"""State of the site (P10): 200 when database and cache answer, 503 otherwise, no other data."""

from unittest.mock import patch

from django.db import OperationalError
from django.test import TestCase
from rest_framework.test import APIClient

URL = "/api/health/"


class HealthTests(TestCase):
    def test_healthy_site(self):
        res = APIClient().get(URL)
        self.assertEqual((res.status_code, res.json()), (200, {"status": "ok"}))

    def test_broken_database_or_cache_gives_503_without_details(self):
        for target in ("connection.cursor", "cache.get"):
            with self.subTest(target), patch(f"fmc_django.system.health.views.{target}") as broken:
                broken.side_effect = OperationalError("secret-host refused")
                with self.assertLogs("fmc_django.system.health.views", "ERROR") as logs:
                    res = APIClient().get(URL)
                self.assertEqual((res.status_code, res.json()), (503, {"status": "error"}))
                self.assertNotIn("secret-host", " ".join(logs.output))

    def test_only_reads(self):
        for method in ("post", "put", "patch", "delete", "options"):
            with self.subTest(method):
                self.assertEqual(getattr(APIClient(), method)(URL).status_code, 405)
