"""Read-only API of the log: who reads, filters, no writing (L24)."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from fmc_django.system.log.models import Log

URL = "/api/manage/system/logs/"


def make_log(**fields):
    days = fields.pop("days", 0)
    values = {
        "service": "ACC",
        "subsystem": "DB",
        "code": "ACCDB01I",
        "type": "I",
        "entity": "account.User",
        "object_id": "1",
        "action": "create",
        "summary": "CREATE | 'User #1' | User",
        **fields,
    }
    log = Log.objects.create(**values)
    if days:
        Log.objects.filter(pk=log.pk).update(created_at=timezone.now() - timedelta(days=days))
    return log


class LogApiTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.staff = users.create_user(username="staff", password="x-long-password", is_staff=True)
        self.superuser = users.create_user(username="root", password="x-long-password", is_superuser=True)
        self.client_user = users.create_user(username="client", password="x-long-password")
        self.api = APIClient()

    def get(self, user=None, **params):
        self.api.force_authenticate(user or self.staff)
        return self.api.get(URL, params)

    def ids(self, response):
        self.assertEqual(response.status_code, 200, response.content)
        return [row["id"] for row in response.json()["results"]]

    def test_who_reads(self):
        make_log()
        self.assertEqual(self.get().status_code, 200)
        self.assertEqual(self.get(self.superuser).status_code, 200)
        self.assertEqual(self.get(self.client_user).status_code, 403)
        self.assertIn(APIClient().get(URL).status_code, (401, 403))

    def test_read_only(self):
        log = make_log()
        self.api.force_authenticate(self.superuser)
        self.assertEqual(self.api.post(URL, {}).status_code, 405)
        self.assertEqual(self.api.patch(f"{URL}{log.pk}/", {"summary": "x"}).status_code, 405)
        self.assertEqual(self.api.delete(f"{URL}{log.pk}/").status_code, 405)
        self.assertTrue(Log.objects.filter(pk=log.pk, summary=log.summary).exists())

    def test_row_fields(self):
        log = make_log(created_by=self.staff, created_by_name="staff", detail={"action": "create"})
        row = self.get().json()["results"][0]
        self.assertEqual(
            {key: row[key] for key in ("id", "code", "type", "type_display", "created_by", "created_by_name")},
            {
                "id": log.pk,
                "code": "ACCDB01I",
                "type": "I",
                "type_display": "Information",
                "created_by": self.staff.pk,
                "created_by_name": "staff",
            },
        )
        self.assertEqual(row["detail"], {"action": "create"})

    def test_newest_first_and_paginated(self):
        old, new = make_log(days=2), make_log()
        response = self.get()
        self.assertEqual(self.ids(response), [new.pk, old.pk])
        self.assertEqual(response.json()["count"], 2)

    def test_filters(self):
        account = make_log()
        crm = make_log(
            service="CRM", subsystem="ML", code="CRMML04E", type="E", entity="", object_id="7", action="error"
        )
        mine = make_log(created_by=self.staff, created_by_name="staff")
        old = make_log(days=10)
        cases = {
            "service": ("CRM", [crm.pk]),
            "subsystem": ("ML", [crm.pk]),
            "type": ("E", [crm.pk]),
            "code": ("CRMML04E", [crm.pk]),
            "entity": ("account.User", [mine.pk, account.pk, old.pk]),
            "object_id": ("7", [crm.pk]),
            "action": ("error", [crm.pk]),
            "created_by": (str(self.staff.pk), [mine.pk]),
            "search": ("ml04", [crm.pk]),
        }
        for param, (value, expected) in cases.items():
            with self.subTest(param=param):
                self.api.force_authenticate(self.staff)
                response = self.api.get(URL, {param: value})
                self.assertEqual(sorted(self.ids(response)), sorted(expected))

    def test_detail(self):
        log = make_log()
        self.api.force_authenticate(self.staff)
        self.assertEqual(self.api.get(f"{URL}{log.pk}/").json()["id"], log.pk)
        self.api.force_authenticate(self.client_user)
        self.assertEqual(self.api.get(f"{URL}{log.pk}/").status_code, 403)

    def test_pages_beyond_the_page_size(self):
        logs = [make_log() for _ in range(12)]
        first, second = self.get(), self.get(page=2)
        self.assertEqual(first.json()["count"], 12)
        self.assertEqual(len(self.ids(first)), 10)
        self.assertEqual(sorted(self.ids(first) + self.ids(second)), sorted(log.pk for log in logs))

    def test_filters_together(self):
        make_log(service="CRM")
        make_log(type="W", code="ACCDB90W")
        both = make_log(service="CRM", type="W", code="CRMDB90W")
        self.assertEqual(self.ids(self.get(service="CRM", type="W")), [both.pk])

    def test_period(self):
        recent, old = make_log(), make_log(days=10)
        today = timezone.localdate()
        since = (today - timedelta(days=1)).isoformat()
        until = (today - timedelta(days=5)).isoformat()
        self.assertEqual(self.ids(self.get(date_from=since)), [recent.pk])
        self.assertEqual(self.ids(self.get(date_to=until)), [old.pk])

    def test_malformed_values_answer_400(self):
        for params in (
            {"date_from": "yesterday"},
            {"date_to": "2026-13-45"},
            {"created_by": "abc"},
            {"created_by": "²"},
            {"created_by": "99999999999999999999"},
            {"created_by": "0"},
        ):
            with self.subTest(params=params):
                response = self.get(**params)
                self.assertEqual(response.status_code, 400)
                self.assertIn(next(iter(params)), response.json())
