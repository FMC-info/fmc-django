"""Secrets added in the package after the move from the project (L10): test_redaction.py stays as it was."""

from django.test import SimpleTestCase

from fmc_django.system.log.redaction import REDACTED, is_secret_name, redact_text


class JoinedNamesTests(SimpleTestCase):
    def test_names_written_together(self):
        names = (
            "accesstoken",
            "refreshtoken",
            "authtoken",
            "apitoken",
            "secretkey",
            "privatekey",
            "clientsecret",
            "sessionkey",
        )
        for name in names:
            with self.subTest(name=name):
                self.assertTrue(is_secret_name(name))


class TextTests(SimpleTestCase):
    def test_basic_authorization_is_hidden_whole(self):
        self.assertEqual(redact_text("Authorization: Basic dXNlcjpwYXNz"), f"Authorization: {REDACTED}")

    def test_basic_as_a_plain_word_stays(self):
        self.assertEqual(redact_text("basic plan: 3 users"), "basic plan: 3 users")

    def test_password_in_a_url(self):
        cases = {
            "connect postgres://app:s3cret@db:5432/site failed": f"connect postgres://app:{REDACTED}@db:5432/site failed",
            "smtp://mailer:pa55@smtp.example.com": f"smtp://mailer:{REDACTED}@smtp.example.com",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(redact_text(text), expected)

    def test_urls_without_credentials_stay(self):
        for text in ("https://example.com:8443/path", "mailto:user@example.com", "https://example.com/a@b"):
            with self.subTest(text=text):
                self.assertEqual(redact_text(text), text)
