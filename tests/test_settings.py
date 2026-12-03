from django.test import SimpleTestCase, override_settings

import fmc_django
from fmc_django.common.settings import fmc_setting


class FmcSettingTests(SimpleTestCase):
    def test_default_when_project_does_not_set_it(self):
        self.assertEqual(fmc_setting("FMC_LOG_DOMAINS"), {})

    @override_settings(FMC_LOG_DOMAINS={"ACC": "account"})
    def test_project_value_wins(self):
        self.assertEqual(fmc_setting("FMC_LOG_DOMAINS"), {"ACC": "account"})

    def test_unknown_setting_is_an_error(self):
        with self.assertRaises(KeyError):
            fmc_setting("FMC_DOES_NOT_EXIST")

    def test_version_is_set(self):
        self.assertRegex(fmc_django.__version__, r"^\d+\.\d+\.\d+")
