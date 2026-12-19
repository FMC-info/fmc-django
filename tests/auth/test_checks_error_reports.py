"""E006 and E007: in production no error report may show the local variables (a temporary password is one)."""

import logging

from django.core.checks import run_checks
from django.test import SimpleTestCase, override_settings
from django.utils.log import AdminEmailHandler

PROD = "config.settings.prod"
DEV = "config.settings.dev"
DJANGO_HANDLER = "django.utils.log.AdminEmailHandler"


class ProjectHandler(AdminEmailHandler):
    """Handler of a project that starts from the one of Django."""


def other_handler(**options):
    """Factory of a handler that has nothing to do with the one of Django."""
    return logging.NullHandler()


def logging_with(**handler):
    return {"version": 1, "handlers": {"mail_admins": handler}}


def found(check_id):
    return [message for message in run_checks() if message.id == check_id]


class DebugInProductionTests(SimpleTestCase):
    def test_debug_on_in_production_is_an_error(self):
        with override_settings(SETTINGS_MODULE=PROD, DEBUG=True):
            (message,) = found("fmc_auth.E006")
        self.assertGreaterEqual(message.level, logging.ERROR)

    def test_debug_off_in_production_is_fine(self):
        with override_settings(SETTINGS_MODULE=PROD, DEBUG=False):
            self.assertEqual(found("fmc_auth.E006"), [])

    def test_debug_on_in_development_is_fine(self):
        with override_settings(SETTINGS_MODULE=DEV, DEBUG=True):
            self.assertEqual(found("fmc_auth.E006"), [])

    def test_the_production_module_is_the_one_of_the_project(self):
        name = "myproject.settings.live"
        with override_settings(SETTINGS_MODULE=name, FMC_PRODUCTION_SETTINGS_MODULE=name, DEBUG=True):
            self.assertEqual(len(found("fmc_auth.E006")), 1)


class HtmlErrorMailTests(SimpleTestCase):
    def check(self, module, **handler):
        # From Django 6.1 override_settings configures the logging again: the handlers must be real.
        with override_settings(SETTINGS_MODULE=module, LOGGING=logging_with(**handler)):
            return found("fmc_auth.E007")

    def test_html_error_mails_in_production_are_an_error(self):
        (message,) = self.check(PROD, **{"class": DJANGO_HANDLER, "include_html": True})
        self.assertGreaterEqual(message.level, logging.ERROR)
        self.assertIn("mail_admins", message.msg)

    def test_a_handler_of_the_project_is_seen_too(self):
        path = f"{__name__}.ProjectHandler"
        self.assertEqual(len(self.check(PROD, **{"class": path, "include_html": True})), 1)
        self.assertEqual(len(self.check(PROD, **{"()": path, "include_html": True})), 1)
        self.assertEqual(len(self.check(PROD, **{"()": ProjectHandler, "include_html": True})), 1)

    def test_text_error_mails_are_fine(self):
        self.assertEqual(self.check(PROD, **{"class": DJANGO_HANDLER, "include_html": False}), [])
        self.assertEqual(self.check(PROD, **{"class": DJANGO_HANDLER}), [])

    def test_other_handlers_are_not_looked_at(self):
        self.assertEqual(self.check(PROD, **{"class": "logging.StreamHandler"}), [])
        self.assertEqual(self.check(PROD, **{"()": other_handler, "include_html": True}), [])

    def test_development_is_free(self):
        self.assertEqual(self.check(DEV, **{"class": DJANGO_HANDLER, "include_html": True}), [])

    def test_without_logging_settings_there_is_nothing_to_say(self):
        for value in ({}, None, {"version": 1}):
            with self.subTest(value=value), override_settings(SETTINGS_MODULE=PROD, LOGGING=value):
                self.assertEqual(found("fmc_auth.E007"), [])
