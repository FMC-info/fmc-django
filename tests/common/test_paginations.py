"""CustomPagination: sizes read from the settings at every request, `page_size` of the client, envelope."""

import sys
from pathlib import Path

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import translation
from rest_framework.test import APIClient

import fmc_django
from fmc_django.common.pagination import CustomPagination
from tests.models import Entry

PUBLIC = "/public/"
OLD_MODULE = "fmc_django.common.paginations"


class OldModuleNameTests(SimpleTestCase):
    def test_the_old_module_still_works_and_warns_at_import(self):
        previous = sys.modules.pop(OLD_MODULE, None)
        if previous is not None:
            self.addCleanup(sys.modules.__setitem__, OLD_MODULE, previous)
        with self.assertWarns(DeprecationWarning) as caught:
            import fmc_django.common.paginations as old_module
        self.assertIs(old_module.CustomPagination, CustomPagination)
        # L'avviso indica la riga di chi importa, non il pacchetto.
        self.assertEqual(caught.filename, __file__)
        self.assertIn("fmc_django.common.pagination", str(caught.warning))

    def test_the_package_imports_only_the_new_name(self):
        root = Path(fmc_django.__file__).parent
        old = [
            str(path.relative_to(root))
            for path in root.rglob("*.py")
            if path.name != "paginations.py" and "paginations" in path.read_text(encoding="utf-8")
        ]
        self.assertEqual(old, [])


@override_settings(ROOT_URLCONF="tests.common.urls")
class CustomPaginationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        Entry.objects.bulk_create([Entry(title=f"entry-{index:03d}", order=index) for index in range(120)])

    def setUp(self):
        self.api = APIClient()

    def page(self, query="", **settings):
        with override_settings(**settings):
            response = self.api.get(f"{PUBLIC}{query}")
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def test_the_envelope_is_the_one_of_drf(self):
        data = self.page()
        self.assertEqual(list(data), ["count", "next", "previous", "results"])
        self.assertEqual(data["count"], 120)
        self.assertIsNone(data["previous"])
        self.assertTrue(data["next"].endswith("?page=2"))

    def test_the_default_sizes_are_50_10_and_500(self):
        self.assertEqual(len(self.page()["results"]), 50)
        self.assertEqual(len(self.page("?page_size=1")["results"]), 10)  # sotto il minimo: sale a 10
        self.assertEqual(len(self.page("?page_size=100")["results"]), 100)
        self.assertEqual(len(self.page("?page_size=100000")["results"]), 120)  # sopra il massimo: 500, ne ho 120

    def test_the_default_size_is_read_at_every_request(self):
        self.assertEqual(len(self.page(DEFAULT_PAGE_SIZE=25)["results"]), 25)
        self.assertEqual(len(self.page(DEFAULT_PAGE_SIZE=30)["results"]), 30)
        self.assertEqual(len(self.page()["results"]), 50)

    def test_the_minimum_is_read_at_every_request(self):
        self.assertEqual(len(self.page("?page_size=2", DEFAULT_MIN_PAGE_SIZE=2)["results"]), 2)
        self.assertEqual(len(self.page("?page_size=2", DEFAULT_MIN_PAGE_SIZE=20)["results"]), 20)

    def test_a_default_below_the_minimum_is_raised_to_it(self):
        self.assertEqual(len(self.page(DEFAULT_PAGE_SIZE=3, DEFAULT_MIN_PAGE_SIZE=15)["results"]), 15)

    def test_the_maximum_is_read_at_every_request(self):
        self.assertEqual(len(self.page("?page_size=100", DEFAULT_MAX_PAGE_SIZE=40)["results"]), 40)
        self.assertEqual(len(self.page("?page_size=100", DEFAULT_MAX_PAGE_SIZE=80)["results"]), 80)

    def test_a_page_size_that_is_not_a_positive_integer_is_the_default(self):
        for value in ("abc", "0", "-5", "2.5", ""):
            with self.subTest(value=value):
                self.assertEqual(len(self.page(f"?page_size={value}")["results"]), 50)

    def test_pages_follow_each_other_without_repeating_rows(self):
        titles = []
        query = "?page_size=50"
        while query:
            data = self.page(query)
            titles += [row["title"] for row in data["results"]]
            query = data["next"].split(PUBLIC)[1] if data["next"] else ""
        self.assertEqual(len(titles), 120)
        self.assertEqual(titles, sorted(titles))

    def test_an_invalid_page_is_a_404_with_its_message_in_the_active_language(self):
        response = self.api.get(f"{PUBLIC}?page=99")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data["detail"], "That page is not valid.")
        with translation.override("it"):
            response = self.api.get(f"{PUBLIC}?page=99")
        self.assertEqual(response.data["detail"], "Questa pagina non è valida.")

    def test_the_query_param_name(self):
        self.assertEqual(CustomPagination.page_size_query_param, "page_size")
