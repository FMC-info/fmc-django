"""
The base viewsets (common.viewsets): total order, management, client, public and the reorder action,
with the permissions of every audience (anonymous, client of the company, client of another company, staff).
"""

from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.db.models import Case, Count, Value, When
from django.test import TestCase, override_settings
from django.utils import translation
from rest_framework.test import APIClient

from fmc_django.common.pagination import CustomPagination
from fmc_django.common.viewsets import (
    ClientReadViewSet,
    FilterByMapMixin,
    ManageReadViewSet,
    ManageViewSet,
    PublicReadViewSet,
    ReorderMixin,
    client_company_id,
    total_order,
)
from fmc_django.system.log.models import Log
from tests.models import Entry, Folder

# Le viste di prova stanno in tests/common/urls.py; la riga di riordino si scrive nel dominio TST.
URLS = {"ROOT_URLCONF": "tests.common.urls"}
# Niente FMC_LOG_ACTIONS: `reorder` è un'azione del pacchetto.
LOG_SETTINGS = {"FMC_LOG_DOMAINS": {"TST": "tests"}}


def final_order(queryset):
    order = list(queryset.query.order_by)
    if not order and queryset.query.default_ordering:
        order = list(queryset.model._meta.ordering)
    return order


class TotalOrderTests(TestCase):
    def test_pk_is_appended_to_meta_ordering(self):
        self.assertEqual(final_order(total_order(Entry.objects.all())), [*Entry._meta.ordering, "pk"])

    def test_an_order_that_already_ends_with_pk_is_kept(self):
        for order in (["-title", "-pk"], ["title", "pk"], ["title", "id"], ["-id"]):
            with self.subTest(order=order):
                self.assertEqual(final_order(total_order(Entry.objects.order_by(*order))), order)

    def test_pk_is_appended_to_an_explicit_order(self):
        self.assertEqual(final_order(total_order(Entry.objects.order_by("-title"))), ["-title", "pk"])

    def test_without_any_order_the_total_order_is_pk(self):
        self.assertEqual(final_order(total_order(Entry.objects.order_by())), ["pk"])

    def test_two_rows_with_the_same_value_keep_a_stable_order(self):
        first = Entry.objects.create(title="a", order=1)
        second = Entry.objects.create(title="b", order=1)
        by_order = total_order(Entry.objects.order_by("order"))
        self.assertEqual(list(by_order.values_list("pk", flat=True)), [first.pk, second.pk])

    def test_translated_columns_go_back_to_the_field_name(self):
        # modeltranslation fissa le colonne nella lingua dell'import: a ogni richiesta si risolvono di nuovo.
        translator = SimpleNamespace(get_options_for_model=lambda model: SimpleNamespace(fields={"title": ()}))
        with patch("fmc_django.common.viewsets.translator", translator):
            from fmc_django.common.viewsets import _language_neutral

            self.assertEqual(
                _language_neutral(Entry, ["title_en", "-title_it", "order", "-pk"]),
                ["title", "-title", "order", "-pk"],
            )

    def test_without_modeltranslation_the_order_is_untouched(self):
        with patch("fmc_django.common.viewsets.translator", None):
            from fmc_django.common.viewsets import _language_neutral

            self.assertEqual(_language_neutral(Entry, ["title_en"]), ["title_en"])


class ViewsetBases(TestCase):
    def test_the_bases_have_the_permissions_of_their_audience(self):
        from fmc_django.common.permissions import IsClient, IsStaff, PublicReadOnly

        self.assertEqual(ManageViewSet.permission_classes, [IsStaff])
        self.assertEqual(ManageReadViewSet.permission_classes, [IsStaff])
        self.assertEqual(ClientReadViewSet.permission_classes, [IsClient])
        self.assertEqual(PublicReadViewSet.permission_classes, [PublicReadOnly])
        self.assertIs(PublicReadViewSet.pagination_class, CustomPagination)

    def test_the_management_and_client_bases_paginate_with_the_class_of_the_project(self):
        # Come dicono i docstring: nessuna classe del pacchetto, vale DEFAULT_PAGINATION_CLASS del progetto.
        from rest_framework.generics import GenericAPIView

        for base in (ManageViewSet, ManageReadViewSet, ClientReadViewSet):
            self.assertIs(base.pagination_class, GenericAPIView.pagination_class, base)
            self.assertNotIn("pagination_class", vars(base), base)

    def test_every_base_has_the_filters_and_the_total_order(self):
        for base in (ManageViewSet, ManageReadViewSet, ClientReadViewSet):
            self.assertTrue(issubclass(base, FilterByMapMixin), base)


@override_settings(**URLS)
class ManageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user_model = get_user_model()
        cls.staff = user_model.objects.create_user("staff", is_staff=True)
        cls.superuser = user_model.objects.create_user("root", is_superuser=True)
        cls.plain = user_model.objects.create_user("plain")
        cls.folder = Folder.objects.create(name="Alpha")

    def setUp(self):
        self.api = APIClient()

    def as_user(self, user):
        self.api.force_authenticate(user)

    def test_permissions_of_the_management_endpoint(self):
        Entry.objects.create(title="a")
        self.assertEqual(self.api.get("/manage/").status_code, 403)  # anonimo
        self.as_user(self.plain)
        self.assertEqual(self.api.get("/manage/").status_code, 403)
        self.assertEqual(self.api.post("/manage/", {"title": "x"}, format="json").status_code, 403)
        for user in (self.staff, self.superuser):
            self.as_user(user)
            self.assertEqual(self.api.get("/manage/").status_code, 200)

    def test_staff_has_the_full_crud(self):
        self.as_user(self.staff)
        created = self.api.post("/manage/", {"title": "Alpha", "folder": self.folder.pk}, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        pk = created.data["id"]
        self.assertEqual(self.api.patch(f"/manage/{pk}/", {"order": 4}, format="json").data["order"], 4)
        self.assertEqual(self.api.get(f"/manage/{pk}/").data["title"], "Alpha")
        self.assertEqual(self.api.delete(f"/manage/{pk}/").status_code, 204)

    def test_the_filters_of_the_map_work_and_a_bad_value_is_a_400_on_the_param(self):
        Entry.objects.create(title="red", folder=self.folder)
        Entry.objects.create(title="green")
        Entry.objects.create(title="reddish", is_active=False)
        self.as_user(self.staff)
        self.assertEqual(
            {row["title"] for row in self.api.get("/manage/?title=red").data["results"]}, {"red", "reddish"}
        )
        self.assertEqual(
            [row["title"] for row in self.api.get(f"/manage/?folder={self.folder.pk}").data["results"]], ["red"]
        )
        self.assertEqual({row["title"] for row in self.api.get("/manage/?active=0").data["results"]}, {"reddish"})
        response = self.api.get("/manage/?folder=abc")
        self.assertEqual(response.status_code, 400)
        self.assertIn("folder", response.data)

    def test_a_list_has_a_total_order_whatever_the_filters(self):
        for index in range(5):
            Entry.objects.create(title=f"same-{index}", order=1)
        self.as_user(self.staff)
        view_order = [row["title"] for row in self.api.get("/manage/").data["results"]]
        self.assertEqual(view_order, sorted(view_order))

    def test_the_read_only_variant_does_not_write(self):
        self.as_user(self.staff)
        self.assertEqual(self.api.get("/manage-read/").status_code, 200)
        self.assertEqual(self.api.post("/manage-read/", {"title": "x"}, format="json").status_code, 405)
        self.as_user(self.plain)
        self.assertEqual(self.api.get("/manage-read/").status_code, 403)


@override_settings(**URLS, DEFAULT_MIN_PAGE_SIZE=1)
class OrderingTests(TestCase):
    """`?ordering=` of the list, only with the names of `ordering_map`."""

    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user("staff", is_staff=True)
        cls.alpha = Folder.objects.create(name="Alpha")
        cls.beta = Folder.objects.create(name="Beta")

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.staff)

    def titles(self, **params):
        response = self.api.get("/ordered/", params)
        self.assertEqual(response.status_code, 200, response.data)
        return [row["title"] for row in response.data["results"]]

    def assert_refused(self, response):
        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(list(response.data), ["ordering"])
        self.assertEqual(response.data["ordering"][0].code, "invalid_ordering")

    def test_ascending_and_descending(self):
        for title in ("b", "c", "a"):
            Entry.objects.create(title=title)
        self.assertEqual(self.titles(ordering="title"), ["a", "b", "c"])
        self.assertEqual(self.titles(ordering="-title"), ["c", "b", "a"])

    def test_equal_values_keep_a_total_order_across_the_pages(self):
        # Titoli al contrario dell'ordine di creazione: con Meta.ordering (order, title) l'elenco sarebbe diverso.
        for title, order in (("f", 2), ("e", 1), ("d", 2), ("c", 1), ("b", 2), ("a", 1)):
            Entry.objects.create(title=title, order=order)
        expected = {"order": ["e", "c", "a", "f", "d", "b"], "-order": ["f", "d", "b", "e", "c", "a"]}
        for ordering, titles in expected.items():
            with self.subTest(ordering=ordering):
                pages = [self.titles(ordering=ordering, page_size=2, page=page) for page in (1, 2, 3)]
                self.assertEqual([title for page in pages for title in page], titles)

    def test_the_primary_key_closes_every_ordering(self):
        from tests.common.urls import OrderedEntryViewSet

        for name in OrderedEntryViewSet.ordering_map:
            for ordering in (name, f"-{name}"):
                with self.subTest(ordering=ordering):
                    view = OrderedEntryViewSet()
                    view.request = SimpleNamespace(query_params={"ordering": ordering})
                    queryset = view.filter_queryset(OrderedEntryViewSet.queryset.all())
                    self.assertEqual(queryset.query.order_by[-1], "pk")

    def test_the_empty_values_are_last_in_both_directions(self):
        Entry.objects.create(title="none")
        Entry.objects.create(title="in-beta", folder=self.beta)
        Entry.objects.create(title="in-alpha", folder=self.alpha)
        self.assertEqual(self.titles(ordering="folder"), ["in-alpha", "in-beta", "none"])
        self.assertEqual(self.titles(ordering="-folder"), ["in-beta", "in-alpha", "none"])
        # Anche un'espressione che chiede i vuoti in testa li ha in fondo; il suo verso si ribalta con `-`.
        self.assertEqual(self.titles(ordering="folder_expression"), ["in-beta", "in-alpha", "none"])
        self.assertEqual(self.titles(ordering="-folder_expression"), ["in-alpha", "in-beta", "none"])

    def test_an_annotation_and_an_expression(self):
        Entry.objects.create(title="open", folder=self.alpha)
        Entry.objects.create(title="done", folder=self.alpha)
        Entry.objects.create(title="waiting", folder=self.beta)
        self.assertEqual(self.titles(ordering="state"), ["open", "waiting", "done"])
        self.assertEqual(self.titles(ordering="-state"), ["done", "waiting", "open"])
        self.assertEqual(self.titles(ordering="neighbours"), ["waiting", "open", "done"])
        self.assertEqual(self.titles(ordering="-neighbours"), ["open", "done", "waiting"])

    def test_the_descending_order_reverses_every_entry_of_the_list(self):
        Entry.objects.create(title="a", is_active=True)
        Entry.objects.create(title="b", is_active=False)
        Entry.objects.create(title="c", is_active=True)
        self.assertEqual(self.titles(ordering="active_title"), ["b", "c", "a"])
        self.assertEqual(self.titles(ordering="-active_title"), ["a", "c", "b"])

    def test_the_ordering_works_with_the_filters(self):
        for title in ("red-b", "green", "red-a"):
            Entry.objects.create(title=title)
        self.assertEqual(self.titles(ordering="-title", title="red"), ["red-b", "red-a"])

    def test_a_value_that_is_not_declared_is_a_400(self):
        entry = Entry.objects.create(title="a")
        for value in ("zzz", "pk", "-id", "--title", "title,order", "Title", " title", "-", "folder__name", "a\x00"):
            with self.subTest(value=value):
                self.assert_refused(self.api.get("/ordered/", {"ordering": value}))
        # Come un filtro sbagliato, vale anche sul dettaglio.
        self.assert_refused(self.api.get(f"/ordered/{entry.pk}/", {"ordering": "zzz"}))
        self.assertEqual(self.api.get(f"/ordered/{entry.pk}/", {"ordering": "folder"}).status_code, 200)

    def test_the_message_is_translated(self):
        with translation.override("it"):
            response = self.api.get("/ordered/", {"ordering": "zzz"})
        self.assertEqual(str(response.data["ordering"][0]), "Questo elenco non si può ordinare per questo valore.")

    def test_without_the_parameter_the_order_is_the_one_of_before(self):
        for title, order in (("b", 1), ("a", 2), ("c", 1)):
            Entry.objects.create(title=title, order=order)
        self.assertEqual(self.titles(), ["b", "c", "a"])
        self.assertEqual(self.titles(ordering=""), ["b", "c", "a"])

    def test_a_view_without_the_map_refuses_the_parameter(self):
        Entry.objects.create(title="a")
        self.assert_refused(self.api.get("/manage-read/", {"ordering": "title"}))
        self.assertEqual(self.api.get("/manage-read/", {"ordering": ""}).status_code, 200)

    def test_the_client_base_orders_only_its_company(self):
        Entry.objects.create(title="b", folder=self.alpha)
        Entry.objects.create(title="a", folder=self.alpha)
        Entry.objects.create(title="other", folder=self.beta)
        user = get_user_model().objects.create_user("client")
        user.company_id = self.alpha.pk
        self.api.force_authenticate(user)
        response = self.api.get("/client/", {"ordering": "-title"})
        self.assertEqual([row["title"] for row in response.data["results"]], ["b", "a"])

    def test_a_wrong_entry_is_a_configuration_error_also_when_nobody_asks_for_it(self):
        from tests.common.urls import OrderedEntryViewSet

        wrong = {
            "empty": [],
            "name": ["titel"],
            "path": "folder__nope",
            "lookup": ["title__nope"],
            "inside": [Case(When(nope="x", then=Value(1)))],
            "second": ["title", "nope"],
            "number": [5],
            # Si risolve ma order_by lo rifiuta: un aggregato va annotato nel queryset.
            "aggregate": [Count("folder__entries")],
        }
        for name, declared in wrong.items():
            ordering_map = {"title": "title", name: declared}
            with self.subTest(name=name), patch.object(OrderedEntryViewSet, "ordering_map", ordering_map):
                for params in ({}, {"ordering": "title"}):
                    with self.assertRaisesMessage(ImproperlyConfigured, f"ordering_map[{name!r}]"):
                        self.api.get("/ordered/", params)

    def test_checking_the_entries_does_not_touch_the_query_of_the_list(self):
        from tests.common.urls import OrderedEntryViewSet

        view = OrderedEntryViewSet()
        view.request = SimpleNamespace(query_params={})
        # Un queryset senza join: se la verifica lavorasse su di lui, resterebbe quello verso la cartella.
        with patch.object(OrderedEntryViewSet, "ordering_map", {"folder": "folder__name"}):
            queryset = view.filter_queryset(Entry.objects.all())
        self.assertEqual(str(queryset.query), str(total_order(Entry.objects.all()).query))

    def test_the_names_of_translated_fields_are_those_of_the_active_language(self):
        # Il finto modeltranslation fa di `title` la colonna `order`.
        Entry.objects.create(title="a", order=2)
        Entry.objects.create(title="b", order=1)

        def rewrite(model, name):
            # Come la funzione vera, lascia i nomi che non sono tradotti.
            return {"title": "order"}.get(name, name)

        with patch("fmc_django.common.viewsets.rewrite_lookup_key", rewrite):
            self.assertEqual(self.titles(ordering="title"), ["b", "a"])
        with patch("fmc_django.common.viewsets.rewrite_lookup_key", None):
            self.assertEqual(self.titles(ordering="title"), ["a", "b"])


@override_settings(**URLS)
class ClientTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.mine = Folder.objects.create(name="Mine")
        cls.other = Folder.objects.create(name="Other")
        cls.own_entry = Entry.objects.create(title="own", folder=cls.mine)
        cls.foreign_entry = Entry.objects.create(title="foreign", folder=cls.other)
        Entry.objects.create(title="orphan")
        user_model = get_user_model()
        cls.client_user = user_model.objects.create_user("client")
        cls.client_user.company_id = cls.mine.pk  # nei progetti è la FK alla società dell'utente
        cls.staff = user_model.objects.create_user("staff", is_staff=True)
        cls.staff.company_id = cls.other.pk
        cls.no_company = user_model.objects.create_user("nobody")

    def setUp(self):
        self.api = APIClient()

    def titles(self, user, url="/client/"):
        self.api.force_authenticate(user)
        response = self.api.get(url)
        self.assertEqual(response.status_code, 200)
        return [row["title"] for row in response.data["results"]]

    def test_the_client_reads_only_the_entries_of_the_own_company(self):
        self.assertEqual(self.titles(self.client_user), ["own"])

    def test_staff_too_is_limited_to_the_own_company(self):
        self.assertEqual(self.titles(self.staff), ["foreign"])

    def test_a_user_without_a_company_gets_an_empty_list(self):
        self.assertEqual(self.titles(self.no_company), [])

    def test_the_record_of_another_company_is_a_404(self):
        self.api.force_authenticate(self.client_user)
        self.assertEqual(self.api.get(f"/client/{self.own_entry.pk}/").status_code, 200)
        self.assertEqual(self.api.get(f"/client/{self.foreign_entry.pk}/").status_code, 404)

    def test_anonymous_users_are_refused(self):
        self.assertEqual(self.api.get("/client/").status_code, 403)

    def test_the_client_base_does_not_write(self):
        self.api.force_authenticate(self.client_user)
        self.assertEqual(self.api.post("/client/", {"title": "x"}, format="json").status_code, 405)
        self.assertEqual(self.api.delete(f"/client/{self.own_entry.pk}/").status_code, 405)

    def test_filters_do_not_widen_the_company(self):
        self.api.force_authenticate(self.client_user)
        # Il filtro dell'utente si somma a quello della società, non lo sostituisce.
        self.assertEqual(self.api.get("/client/?title=foreign").data["count"], 0)
        self.assertEqual(self.api.get("/client/?title=own").data["count"], 1)

    def test_company_id_of_the_user(self):
        self.assertEqual(client_company_id(self.client_user), self.mine.pk)
        self.assertIsNone(client_company_id(self.no_company))

    def test_a_base_without_the_path_to_the_company_is_a_configuration_error(self):
        self.api.force_authenticate(self.client_user)
        with self.assertRaisesMessage(ImproperlyConfigured, "company_lookup"):
            self.api.get("/nolookup/")


@override_settings(**URLS)
class PublicTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.folder = Folder.objects.create(name="Alpha")
        cls.second = Entry.objects.create(title="b-second", order=2)
        cls.first = Entry.objects.create(title="z-first", order=1)
        cls.hidden = Entry.objects.create(title="hidden", order=0, is_active=False)
        cls.filed = Entry.objects.create(title="filed", order=3, folder=cls.folder)

    def setUp(self):
        self.api = APIClient()

    def test_anyone_reads_only_the_active_records_in_meta_ordering(self):
        response = self.api.get("/public/")
        self.assertEqual(response.status_code, 200)
        # La sottoclasse ordina per -title, ma vale Meta.ordering (order, title).
        self.assertEqual([row["title"] for row in response.data["results"]], ["z-first", "b-second", "filed"])
        self.assertEqual(set(response.data), {"count", "next", "previous", "results"})

    def test_a_hidden_record_is_a_404(self):
        self.assertEqual(self.api.get(f"/public/{self.hidden.pk}/").status_code, 404)
        self.assertEqual(self.api.get(f"/public/{self.first.pk}/").status_code, 200)

    def test_every_lookup_must_be_true(self):
        titles = [row["title"] for row in self.api.get("/unfiled/").data["results"]]
        self.assertEqual(titles, ["z-first", "b-second"])  # niente nascosti, niente in una cartella

    def test_the_public_base_is_read_only(self):
        for method in ("post", "put", "patch", "delete"):
            with self.subTest(method=method):
                response = getattr(self.api, method)(f"/public/{self.first.pk}/", {"title": "x"}, format="json")
                self.assertEqual(response.status_code, 405)
        self.assertEqual(self.api.post("/public/", {"title": "x"}, format="json").status_code, 405)

    def test_the_list_is_paginated_with_the_page_size_of_the_pagination(self):
        with override_settings(DEFAULT_MIN_PAGE_SIZE=1, DEFAULT_PAGE_SIZE=2):
            response = self.api.get("/public/")
        self.assertEqual(len(response.data["results"]), 2)
        self.assertEqual(response.data["count"], 3)
        self.assertIsNotNone(response.data["next"])


@override_settings(**URLS, **LOG_SETTINGS)
class ReorderTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user_model = get_user_model()
        cls.staff = user_model.objects.create_user("staff", is_staff=True)
        cls.plain = user_model.objects.create_user("plain")
        cls.a = Entry.objects.create(title="a", order=1)
        cls.b = Entry.objects.create(title="b", order=2)
        cls.c = Entry.objects.create(title="c", order=3)

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.staff)

    def orders(self):
        return dict(Entry.objects.values_list("title", "order"))

    def reorder(self, ids, url="/manage/reorder/", **extra):
        return self.api.post(url, {"ids": ids, **extra}, format="json")

    def test_the_new_order_is_written_and_answered(self):
        response = self.reorder([self.c.pk, self.a.pk, self.b.pk])
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(
            response.data,
            [{"id": self.c.pk, "order": 1}, {"id": self.a.pk, "order": 2}, {"id": self.b.pk, "order": 3}],
        )
        self.assertEqual(self.orders(), {"c": 1, "a": 2, "b": 3})

    def test_one_log_row_with_before_and_after(self):
        before = list(Log.objects.values_list("pk", flat=True))
        self.reorder([self.c.pk, self.a.pk, self.b.pk])
        [row] = Log.objects.exclude(pk__in=before)
        self.assertEqual((row.code, row.action, row.entity), ("TSTEN04I", "reorder", "tests.Entry"))
        self.assertEqual(row.detail["data"]["before"], [self.a.pk, self.b.pk, self.c.pk])
        self.assertEqual(row.detail["data"]["after"], [self.c.pk, self.a.pk, self.b.pk])
        self.assertEqual(row.detail["params"], {"count": 3})

    def test_the_log_api_labels_the_two_orders_in_italian(self):
        self.reorder([self.c.pk, self.a.pk, self.b.pk])
        row = Log.objects.get(action="reorder")
        # The URLs of the test views have no log API.
        with override_settings(ROOT_URLCONF="tests.urls"), translation.override("it"):
            detail = self.api.get(f"/api/manage/system/logs/{row.pk}/").json()["detail"]
        self.assertEqual(detail["data_labels"], {"before": "Ordine precedente", "after": "Nuovo ordine"})

    def test_the_same_visible_order_is_renumbered_without_a_log_row(self):
        Entry.objects.update(order=0)  # pari merito: l'ordine visibile è per titolo
        before = Log.objects.count()
        response = self.reorder([self.a.pk, self.b.pk, self.c.pk])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.orders(), {"a": 1, "b": 2, "c": 3})
        self.assertEqual(Log.objects.count(), before)

    def test_a_list_that_is_not_the_whole_group_changes_nothing(self):
        before = Log.objects.count()
        for ids in ([self.a.pk, self.b.pk], [self.a.pk, self.a.pk, self.b.pk], [self.a.pk, self.b.pk, 999999], []):
            with self.subTest(ids=ids):
                response = self.reorder(ids)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.data["ids"][0].code, "reorder_mismatch")
                self.assertEqual(self.orders(), {"a": 1, "b": 2, "c": 3})
        self.assertEqual(Log.objects.count(), before)

    def test_the_body_is_checked(self):
        for body in ({}, {"ids": "x"}, {"ids": [0, 1]}, {"ids": ["a"]}, {"ids": list(range(1, 1002))}):
            with self.subTest(body=body):
                self.assertEqual(self.api.post("/manage/reorder/", body, format="json").status_code, 400)

    def test_only_staff_reorders(self):
        self.api.force_authenticate(None)
        self.assertEqual(self.reorder([self.a.pk, self.b.pk, self.c.pk]).status_code, 403)
        self.api.force_authenticate(self.plain)
        self.assertEqual(self.reorder([self.c.pk, self.b.pk, self.a.pk]).status_code, 403)
        self.assertEqual(self.orders(), {"a": 1, "b": 2, "c": 3})

    def test_a_failing_log_rolls_the_numbers_back(self):
        with patch("fmc_django.common.viewsets.log_event", side_effect=RuntimeError("log down")):
            with self.assertRaises(RuntimeError):
                self.reorder([self.c.pk, self.b.pk, self.a.pk])
        self.assertEqual(self.orders(), {"a": 1, "b": 2, "c": 3})

    def test_without_the_log_code_it_is_a_clear_configuration_error(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "reorder_log_code"):
            self.reorder([self.a.pk, self.b.pk, self.c.pk], url="/nocode/reorder/")
        self.assertEqual(self.orders(), {"a": 1, "b": 2, "c": 3})

    def test_the_mixin_is_only_the_action(self):
        self.assertIsNone(ReorderMixin.reorder_log_code)
        self.assertIsNone(ReorderMixin.reorder_group)


@override_settings(**URLS, **LOG_SETTINGS)
class GroupedReorderTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user("staff", is_staff=True)
        cls.one = Folder.objects.create(name="One")
        cls.two = Folder.objects.create(name="Two")
        cls.a = Entry.objects.create(title="a", order=1, folder=cls.one)
        cls.b = Entry.objects.create(title="b", order=2, folder=cls.one)
        cls.x = Entry.objects.create(title="x", order=1, folder=cls.two)
        cls.y = Entry.objects.create(title="y", order=2, folder=cls.two)

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.staff)

    def orders(self):
        return dict(Entry.objects.values_list("title", "order"))

    def test_only_the_rows_of_the_group_are_renumbered(self):
        response = self.api.post(
            "/grouped/reorder/", {"ids": [self.b.pk, self.a.pk], "folder": self.one.pk}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.orders(), {"a": 2, "b": 1, "x": 1, "y": 2})

    def test_the_log_carries_the_group_and_the_phrase_of_the_list(self):
        before = list(Log.objects.values_list("pk", flat=True))
        self.api.post("/grouped/reorder/", {"ids": [self.b.pk, self.a.pk], "folder": self.one.pk}, format="json")
        [row] = Log.objects.exclude(pk__in=before)
        self.assertEqual(row.detail["data"]["folder"], self.one.pk)
        self.assertEqual(row.detail["message"], "Reordered %(count)d entries")

    def test_ids_of_another_group_are_refused(self):
        response = self.api.post(
            "/grouped/reorder/", {"ids": [self.x.pk, self.y.pk], "folder": self.one.pk}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.orders(), {"a": 1, "b": 2, "x": 1, "y": 2})

    def test_the_group_is_required_and_must_exist(self):
        self.assertEqual(
            self.api.post("/grouped/reorder/", {"ids": [self.a.pk, self.b.pk]}, format="json").status_code, 400
        )
        self.assertEqual(
            self.api.post("/grouped/reorder/", {"ids": [], "folder": 999999}, format="json").status_code, 400
        )
