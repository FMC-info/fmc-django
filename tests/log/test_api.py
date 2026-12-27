"""Read-only API of the log: who reads, filters, no writing (L24)."""

import warnings
from datetime import UTC, datetime, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from fmc_django.system.log.models import Log

URL = "/api/manage/system/logs/"


def make_log(**fields):
    days = fields.pop("days", 0)
    values = {
        "domain": "ACC",
        "object_code": "US",
        "code": "ACCUS01I",
        "severity": "I",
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
        self.staff = users.create_user("staff", password="x-long-password", is_staff=True)
        self.superuser = users.create_user("root", password="x-long-password", is_superuser=True)
        self.client_user = users.create_user("client", password="x-long-password")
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
                "code": "ACCUS01I",
                "type": "I",
                "type_display": "Information",
                "created_by": self.staff.pk,
                "created_by_name": "staff",
            },
        )
        self.assertEqual(
            row["detail"],
            {
                "action": "create",
                "info": "",
                "changes": None,
                "data": None,
                "data_display": {},
                "data_labels": {},
                "reasons": None,
            },
        )
        log.refresh_from_db()
        self.assertEqual(log.detail, {"action": "create"})

    def test_row_has_the_new_names_and_the_old_ones(self):
        make_log(domain="CRM", object_code="ML", severity="W", code="CRMML04W")
        expected = {
            "domain": "CRM",
            "object_code": "ML",
            "severity": "W",
            "severity_display": "Warning",
            "service": "CRM",
            "subsystem": "ML",
            "type": "W",
            "type_display": "Warning",
        }
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", DeprecationWarning)
            row = self.get().json()["results"][0]
        self.assertEqual({key: row.get(key) for key in expected}, expected)
        self.assertEqual([str(item.message) for item in caught], [])

    def test_newest_first_and_paginated(self):
        old, new = make_log(days=2), make_log()
        response = self.get()
        self.assertEqual(self.ids(response), [new.pk, old.pk])
        self.assertEqual(response.json()["count"], 2)

    def test_filters(self):
        account = make_log()
        crm = make_log(
            domain="CRM", object_code="ML", code="CRMML04E", severity="E", entity="", object_id="7", action="error"
        )
        mine = make_log(created_by=self.staff, created_by_name="staff")
        old = make_log(days=10)
        cases = {
            "domain": ("CRM", [crm.pk]),
            "object_code": ("ML", [crm.pk]),
            "severity": ("E", [crm.pk]),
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
        make_log(domain="CRM")
        make_log(severity="W", code="ACCUS90W")
        both = make_log(domain="CRM", object_code="CL", severity="W", code="CRMCL90W")
        self.assertEqual(self.ids(self.get(service="CRM", type="W")), [both.pk])
        self.assertEqual(self.ids(self.get(domain="CRM", severity="W")), [both.pk])
        self.assertEqual(self.ids(self.get(domain="CRM", type="W")), [both.pk])
        # Nome nuovo e vecchio insieme sono due filtri in AND.
        self.assertEqual(self.ids(self.get(domain="CRM", service="ACC")), [])

    def test_created_by_none_is_the_rows_without_a_user(self):
        system = make_log()
        deleted = make_log(created_by=None, created_by_name="gone")
        make_log(created_by=self.staff, created_by_name="staff")
        self.assertEqual(sorted(self.ids(self.get(created_by="none"))), sorted([system.pk, deleted.pk]))
        for value in ("None", "null", "nonee"):
            with self.subTest(value=value):
                response = self.get(created_by=value)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(list(response.json()), ["created_by"])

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


class LogApiWildcardTests(TestCase):
    """The filter `code` with `*` and `%`, and the values that used to be a 500 (fmc-django 0.5.0)."""

    def setUp(self):
        self.staff = get_user_model().objects.create_user("staff", password="x-long-password", is_staff=True)
        self.api = APIClient(raise_request_exception=False)
        self.api.force_authenticate(self.staff)
        self.acc_us01 = make_log()
        self.acc_ft01 = make_log(object_code="FT", code="ACCFT01I")
        self.acc_us90 = make_log(code="ACCUS90W", severity="W")
        self.reg_cl01 = make_log(domain="REG", object_code="CL", code="REGCL01I")
        self.reg_cl02 = make_log(domain="REG", object_code="CL", code="REGCL02I")

    def get(self, **params):
        return self.api.get(URL, params)

    def ids(self, **params):
        response = self.get(**params)
        self.assertEqual(response.status_code, 200, response.content)
        return sorted(row["id"] for row in response.json()["results"])

    def pks(self, *logs):
        return sorted(log.pk for log in logs)

    def test_a_trailing_asterisk_finds_the_code(self):
        # Prima del 0.5.0 `*` era un carattere come gli altri e qui non usciva niente.
        self.assertEqual(self.ids(code="REGCL01*"), self.pks(self.reg_cl01))

    def test_a_leading_asterisk_finds_the_reserved_code_of_every_domain_and_object(self):
        self.assertEqual(self.ids(code="*01I"), self.pks(self.acc_us01, self.acc_ft01, self.reg_cl01))
        self.assertEqual(self.ids(code="*CL01I"), self.pks(self.reg_cl01))

    def test_the_percent_is_one_character(self):
        self.assertEqual(self.ids(code="REGCL0%I"), self.pks(self.reg_cl01, self.reg_cl02))
        self.assertEqual(self.ids(code="REGCL%I"), [])
        self.assertEqual(self.ids(code="%"), [])

    def test_the_asterisk_in_the_middle_and_the_case(self):
        self.assertEqual(self.ids(code="ACC*01I"), self.pks(self.acc_us01, self.acc_ft01))
        self.assertEqual(self.ids(code="acc*01i"), self.pks(self.acc_us01, self.acc_ft01))
        self.assertEqual(self.ids(code="ACC*"), self.pks(self.acc_us01, self.acc_ft01, self.acc_us90))

    def test_only_the_asterisk_finds_everything(self):
        everything = self.pks(self.acc_us01, self.acc_ft01, self.acc_us90, self.reg_cl01, self.reg_cl02)
        self.assertEqual(self.ids(code="*"), everything)
        self.assertEqual(self.ids(code="**"), everything)

    def test_the_pattern_covers_the_whole_code(self):
        self.assertEqual(self.ids(code="ACCUS01*I*"), self.pks(self.acc_us01))
        self.assertEqual(self.ids(code="CUS01*"), [])
        self.assertEqual(self.ids(code="*US01"), [])

    def test_the_underscore_is_a_plain_underscore(self):
        underscore = make_log(code="ACC_D05I")
        make_log(code="ACCXD05I")
        self.assertEqual(self.ids(code="ACC_D*"), self.pks(underscore))
        self.assertEqual(self.ids(code="ACC_D05I"), self.pks(underscore))  # senza jolly è esatto
        self.assertEqual(self.ids(code="ACC_D05"), [])

    def test_without_wildcards_the_code_is_exact_and_ignores_the_case(self):
        self.assertEqual(self.ids(code="ACCUS01I"), self.pks(self.acc_us01))
        self.assertEqual(self.ids(code="accus01i"), self.pks(self.acc_us01))
        self.assertEqual(self.ids(code="AccUs01i"), self.pks(self.acc_us01))
        self.assertEqual(self.ids(code="ACCUS01"), [])
        self.assertEqual(self.ids(code="ACCUS01I "), [])

    def test_an_unknown_severity_answers_400(self):
        for param in ("severity", "type"):
            self.assertEqual(self.ids(**{param: "W"}), self.pks(self.acc_us90))
            for value in ("X", "w", "*", "Warning"):
                with self.subTest(param=param, value=value):
                    response = self.get(**{param: value})
                    self.assertEqual(response.status_code, 400, response.content)
                    self.assertEqual(list(response.json()), [param])
        self.assertEqual(len(self.ids(severity="")), 5)

    def test_the_wildcards_work_with_the_other_filters(self):
        self.assertEqual(self.ids(code="*US*", type="W"), self.pks(self.acc_us90))
        self.assertEqual(self.ids(code="*01I", service="REG"), self.pks(self.reg_cl01))
        self.assertEqual(self.ids(code="ACC*", service="REG"), [])
        self.assertEqual(self.ids(code="*01I", search="reg"), self.pks(self.reg_cl01))
        self.assertEqual(self.ids(code="*", subsystem="FT"), self.pks(self.acc_ft01))

    def test_the_other_filters_do_not_take_wildcards(self):
        for param, value in (
            ("entity", "account.*"),
            ("action", "cr%"),
            ("service", "A*"),
            ("domain", "A*"),
            ("object_code", "U%"),
            ("object_id", "*"),
        ):
            with self.subTest(param=param):
                self.assertEqual(self.ids(**{param: value}), [])

    def test_the_search_takes_the_wildcards_on_the_code(self):
        self.assertEqual(self.ids(search="REGCL0*"), self.pks(self.reg_cl01, self.reg_cl02))
        self.assertEqual(self.ids(search="regcl0*"), self.pks(self.reg_cl01, self.reg_cl02))
        self.assertEqual(self.ids(search="*90W"), self.pks(self.acc_us90))
        self.assertEqual(self.ids(search="REGCL0%I"), self.pks(self.reg_cl01, self.reg_cl02))
        # Come nel filtro `code`: con un jolly il pattern copre tutto il codice.
        self.assertEqual(self.ids(search="CL0*"), [])

    def test_the_search_without_wildcards_is_a_part_of_the_text(self):
        self.assertEqual(self.ids(search="ACCFT"), self.pks(self.acc_ft01))
        self.assertEqual(self.ids(search="cl02"), self.pks(self.reg_cl02))

    def test_in_the_other_fields_of_the_search_the_wildcards_are_plain_text(self):
        starred = make_log(summary="Rate 50% and *bold*")
        named = make_log(created_by_name="star*name", entity="tests.Fol%der")
        self.assertEqual(self.ids(search="50%"), self.pks(starred))
        self.assertEqual(self.ids(search="*bold*"), self.pks(starred))
        self.assertEqual(self.ids(search="star*na"), self.pks(named))
        self.assertEqual(self.ids(search="Fol%de"), self.pks(named))
        self.assertEqual(self.ids(search="Rate*bold"), [])

    def test_odd_characters_in_the_pattern_do_not_break_the_query(self):
        for value in ("O'*", 'a"*', "a\\*", "*\\", "😀*", "é*", "; DROP TABLE x;--*", "A" * 5000 + "*"):
            with self.subTest(value=value[:20]):
                self.assertEqual(self.ids(code=value), [])
        self.assertEqual(len(self.ids(code="*" * 3000)), 5)

    def test_a_null_character_answers_400_on_every_text_filter(self):
        params = ("service", "subsystem", "type", "code", "entity", "object_id", "action", "search")
        params += ("domain", "object_code", "severity")
        for param in params:
            for value in ("\x00", "a\x00b", "ACC\x00", "\x00*"):
                with self.subTest(param=param, value=value):
                    response = self.get(**{param: value})
                    self.assertEqual(response.status_code, 400, response.content)
                    self.assertEqual(list(response.json()), [param])

    def test_a_null_character_answers_400_on_the_numbers_and_dates_too(self):
        for param in ("created_by", "date_from", "date_to"):
            with self.subTest(param=param):
                response = self.get(**{param: "1\x00"})
                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn(param, response.json())

    def test_a_null_character_with_wildcards_and_other_valid_filters(self):
        response = self.get(code="ACC*\x00", service="ACC")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(list(response.json()), ["code"])

    def test_dates_at_the_ends_of_the_calendar(self):
        # Etc/GMT-14 è UTC+14, Etc/GMT+12 è UTC-12 (il segno è quello dei nomi Etc): senza ore legali né LMT.
        cases = {
            # (fuso, date_from, date_to): stato
            "UTC": {("date_from", "0001-01-01"): 200, ("date_to", "9999-12-31"): 400},
            "Etc/GMT-14": {("date_from", "0001-01-01"): 400, ("date_to", "9999-12-31"): 400},
            "Etc/GMT+12": {("date_from", "0001-01-01"): 200, ("date_to", "9999-12-31"): 400},
        }
        for zone, expected in cases.items():
            for (param, value), status in expected.items():
                with self.subTest(zone=zone, param=param, value=value), self.settings(TIME_ZONE=zone):
                    response = self.get(**{param: value})
                    self.assertEqual(response.status_code, status, response.content)
                    if status == 400:
                        self.assertEqual(list(response.json()), [param])

    def test_dates_just_inside_the_calendar_work_in_every_zone(self):
        for zone in ("UTC", "Etc/GMT-14", "Etc/GMT+12"):
            for param, value in (
                ("date_from", "9999-12-31"),
                ("date_to", "9999-12-30"),
                ("date_from", "0001-01-02"),
                ("date_to", "0001-01-01"),
            ):
                with self.subTest(zone=zone, param=param, value=value), self.settings(TIME_ZONE=zone):
                    self.assertEqual(self.get(**{param: value}).status_code, 200)

    def test_a_period_from_the_first_to_the_last_day_when_the_zone_allows_it(self):
        with self.settings(TIME_ZONE="UTC"):
            response = self.get(date_from="0001-01-01", date_to="9999-12-30")
            self.assertEqual(response.status_code, 200, response.content)
            self.assertEqual(len(response.json()["results"]), 5)

    def test_dates_that_do_not_exist_answer_400(self):
        for param, value in (("date_from", "0000-01-01"), ("date_to", "10000-01-01"), ("date_from", "2026-02-30")):
            with self.subTest(param=param, value=value):
                response = self.get(**{param: value})
                self.assertEqual(response.status_code, 400, response.content)
                self.assertIn(param, response.json())

    def test_options_describe_the_syntax_of_the_code(self):
        response = self.api.options(URL)
        self.assertEqual(response.status_code, 200, response.content)
        description = response.json()["description"]
        for text in ("`*` is any sequence", "`%` exactly one", "ACC*01I", "ACCCL0%I", "`*01I`", "null character"):
            with self.subTest(text=text):
                self.assertIn(text, description)


class OldFormatRowTests(TestCase):
    """Rows written before the object codes (`DOM DB NN S`) are never converted: still read and filtered."""

    def setUp(self):
        staff = get_user_model().objects.create_user("staff", password="x-long-password", is_staff=True)
        self.api = APIClient()
        self.api.force_authenticate(staff)
        client = {"domain": "REG", "entity": "registry.Client"}
        self.created = make_log(**client, object_code="DB", code="REGDB01I")
        self.updated = make_log(**client, object_code="DB", code="REGDB02I", action="update")
        self.new = make_log(**client, object_code="CL", code="REGCL01I")

    def ids(self, **params):
        response = self.api.get(URL, params)
        self.assertEqual(response.status_code, 200, response.content)
        return sorted(row["id"] for row in response.json()["results"])

    def test_filtered_by_code_object_and_table(self):
        old = sorted([self.created.pk, self.updated.pk])
        for params in ({"code": "REGDB*"}, {"object_code": "DB"}, {"subsystem": "DB"}):
            with self.subTest(params=params):
                self.assertEqual(self.ids(**params), old)
        self.assertEqual(self.ids(code="REGDB01I"), [self.created.pk])
        self.assertEqual(self.ids(entity="registry.Client"), sorted([*old, self.new.pk]))

    def test_read_as_it_was_written(self):
        response = self.api.get(f"{URL}{self.created.pk}/")
        row = response.json()
        self.assertEqual((row["code"], row["object_code"], row["entity"]), ("REGDB01I", "DB", "registry.Client"))
        self.assertTrue(row["message"])


class LogApiDateTimeTests(TestCase):
    """`date_from` and `date_to` with a time: both bounds included, the written unit counts whole."""

    def setUp(self):
        self.staff = get_user_model().objects.create_user("staff", password="x-long-password", is_staff=True)
        self.api = APIClient(raise_request_exception=False)
        self.api.force_authenticate(self.staff)

    def at(self, *parts):
        """A row written at that UTC instant."""
        log = make_log()
        Log.objects.filter(pk=log.pk).update(created_at=datetime(*parts, tzinfo=UTC))
        return log.pk

    def ids(self, **params):
        response = self.api.get(URL, params)
        self.assertEqual(response.status_code, 200, response.content)
        return sorted(row["id"] for row in response.json()["results"])

    def assert_400(self, param, value):
        response = self.api.get(URL, {param: value})
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(list(response.json()), [param])

    @override_settings(TIME_ZONE="UTC")
    def test_date_from_is_included(self):
        before, exact = self.at(2026, 3, 10, 10, 29, 59, 999999), self.at(2026, 3, 10, 10, 30)
        for value in ("2026-03-10T10:30", "2026-03-10T10:30:00", "2026-03-10 10:30:00.000000"):
            with self.subTest(value=value):
                self.assertEqual(self.ids(date_from=value), [exact])
        self.assertEqual(self.ids(date_from="2026-03-10T10:29:59.999999"), sorted([before, exact]))
        self.assertEqual(self.ids(date_from="2026-03-10T10:30:00.000001"), [])

    @override_settings(TIME_ZONE="UTC")
    def test_date_to_to_the_minute_includes_the_whole_minute(self):
        inside = [self.at(2026, 3, 10, 10, 30), self.at(2026, 3, 10, 10, 30, 59, 999999)]
        self.at(2026, 3, 10, 10, 31)
        self.assertEqual(self.ids(date_to="2026-03-10T10:30"), sorted(inside))

    @override_settings(TIME_ZONE="UTC")
    def test_date_to_to_the_second_includes_the_whole_second(self):
        inside = [self.at(2026, 3, 10, 10, 30, 15), self.at(2026, 3, 10, 10, 30, 15, 999999)]
        self.at(2026, 3, 10, 10, 30, 16)
        self.assertEqual(self.ids(date_to="2026-03-10T10:30:15"), sorted(inside))

    @override_settings(TIME_ZONE="UTC")
    def test_date_to_with_a_fraction_is_exact(self):
        first, exact = self.at(2026, 3, 10, 10, 30, 15), self.at(2026, 3, 10, 10, 30, 15, 250000)
        later = self.at(2026, 3, 10, 10, 30, 15, 250001)
        for value in ("2026-03-10T10:30:15.25", "2026-03-10T10:30:15.250", "2026-03-10T10:30:15,250000"):
            with self.subTest(value=value):
                self.assertEqual(self.ids(date_to=value), sorted([first, exact]))
        self.assertEqual(self.ids(date_to="2026-03-10T10:30:15.250001"), sorted([first, exact, later]))
        self.assertEqual(self.ids(date_to="2026-03-10T10:30:15.000000"), [first])

    @override_settings(TIME_ZONE="Europe/Rome")
    def test_naive_is_the_current_zone_and_an_offset_is_respected(self):
        # Marzo, prima dell'ora legale: Roma è a UTC+1.
        early, late = self.at(2026, 3, 10, 9, 30), self.at(2026, 3, 10, 10, 30)
        self.assertEqual(self.ids(date_from="2026-03-10T10:31"), [late])
        self.assertEqual(self.ids(date_to="2026-03-10T10:30"), [early])
        for value in ("2026-03-10T09:30Z", "2026-03-10T09:30+00:00", "2026-03-10T11:30+02:00", "2026-03-10T08:30-0100"):
            with self.subTest(value=value):
                self.assertEqual(self.ids(date_from=value, date_to=value), [early])

    @override_settings(TIME_ZONE="Europe/Rome")
    def test_a_minute_of_the_repeated_hour_lasts_one_minute(self):
        # 25 ottobre 2026: alle 03:00 si torna alle 02:00; senza offset vale la prima volta.
        first = self.at(2026, 10, 25, 0, 59, 30)
        self.at(2026, 10, 25, 1, 30)
        self.assertEqual(self.ids(date_from="2026-10-25T02:59", date_to="2026-10-25T02:59"), [first])

    @override_settings(TIME_ZONE="UTC")
    def test_a_day_and_a_time_together(self):
        inside = self.at(2026, 3, 10, 23, 59, 59, 999999)
        self.at(2026, 3, 11, 0, 0)
        self.assertEqual(self.ids(date_from="2026-03-10T12:00", date_to="2026-03-10"), [inside])

    def test_malformed_date_times_answer_400(self):
        values = (
            "2026-03-10T",
            "2026-03-10T10",
            "2026-03-10T25:00",
            "2026-03-10T10:60",
            "2026-03-10T10:30:60",
            "2026-02-30T10:00",
            "2026-03-10x10:30",
            "2026-03-10T10:30 01:00",  # un + non codificato nella query diventa uno spazio
            "2026-03-10T10:30+25:00",
            "2026-03-10T10:30+",
            "2026-03-10T10:30:00.1234567",
            "2026-03-10T10:30.5",
            "20260310T1030",
            "2026-03-10T10:30\x00",
            "2026-03-10T10:30\n",
            "0000-01-01T00:00",
            "10000-01-01T00:00",
            "٢٠٢٦-03-10T10:30",
        )
        for param in ("date_from", "date_to"):
            for value in values:
                with self.subTest(param=param, value=value):
                    self.assert_400(param, value)

    def test_date_times_at_the_ends_of_the_calendar_never_answer_500(self):
        refused = {
            "UTC": (
                ("date_from", "0001-01-01T00:00+01:00"),
                ("date_to", "0001-01-01T00:00+01:00"),
                ("date_from", "9999-12-31T23:59-01:00"),
                ("date_to", "9999-12-31T23:59-01:00"),
                # Il limite esclusivo (minuto o secondo dopo) non esiste nel calendario.
                ("date_to", "9999-12-31T23:59"),
                ("date_to", "9999-12-31T23:59:59Z"),
            ),
            "Etc/GMT-14": (("date_from", "0001-01-01T00:00"), ("date_to", "0001-01-01T00:00")),
            "Etc/GMT+12": (("date_from", "9999-12-31T23:00"), ("date_to", "9999-12-31T23:00")),
        }
        for zone, cases in refused.items():
            for param, value in cases:
                with self.subTest(zone=zone, param=param, value=value), self.settings(TIME_ZONE=zone):
                    self.assert_400(param, value)

    def test_date_times_just_inside_the_calendar_work(self):
        make_log()
        accepted = {
            "UTC": (
                ("date_from", "0001-01-01T00:00"),
                ("date_to", "9999-12-31T23:58"),
                ("date_to", "9999-12-31T23:59:59.999999Z"),
                ("date_from", "9999-12-31T23:59:59.999999Z"),
            ),
            "Etc/GMT-14": (("date_from", "0001-01-01T14:00"), ("date_to", "9999-12-31T23:00")),
            "Etc/GMT+12": (("date_from", "0001-01-01T00:00"), ("date_to", "9999-12-31T11:00")),
        }
        for zone, cases in accepted.items():
            for param, value in cases:
                with self.subTest(zone=zone, param=param, value=value), self.settings(TIME_ZONE=zone):
                    self.assertEqual(self.api.get(URL, {param: value}).status_code, 200)
