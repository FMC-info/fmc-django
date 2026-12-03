"""Rule L10: what counts as a secret and how it is hidden from the log."""

from django.db import models
from django.test import SimpleTestCase

from fmc_django.system.log.redaction import REDACTED, is_secret_field, is_secret_name, redact_secrets, redact_text

DJANGO_HASH = "pbkdf2_sha256$870000$salt1234$abcdefghijklmnopqrstuvwxyz0123456789ABCDEF="


class EncryptedTextField(models.TextField):
    """Stand-in with the same class name as the EncryptedTextField of the projects."""


class SecretNameTests(SimpleTestCase):
    def test_secret_names(self):
        for name in ("password", "api_key", "reset_token", "otp_secret", "Password", "new-password", "hash"):
            with self.subTest(name=name):
                self.assertTrue(is_secret_name(name))

    def test_camel_case_digits_and_two_factor_names(self):
        names = (
            "apiKey",
            "accessToken",
            "resetToken",
            "new_password1",
            "password2",
            "csrftoken",
            "sessionid",
            "totp_code",
            "backup_codes",
            "recovery_code",
            "mfa_code",
            "static_codes",
            "passkey",
            "jwt",
            "Authorization",
        )
        for name in names:
            with self.subTest(name=name):
                self.assertTrue(is_secret_name(name))

    def test_names_that_only_contain_the_word(self):
        names = ("monkey", "keyword", "tokenizer", "hashtag", "title", "email", "created_by_name")
        for name in (*names, "zip_code", "country_code", "postal_code", "code", "codes"):
            with self.subTest(name=name):
                self.assertFalse(is_secret_name(name))

    def test_secret_field_by_name_and_by_type(self):
        self.assertTrue(is_secret_field(models.CharField(name="password")))
        self.assertTrue(is_secret_field(EncryptedTextField(name="notes")))
        self.assertFalse(is_secret_field(models.TextField(name="notes")))


class RedactSecretsTests(SimpleTestCase):
    def test_nested_values_are_hidden_and_the_rest_is_kept(self):
        data = {"email": "a@example.com", "password": "x", "extra": {"api_key": "k", "items": [{"token": "t", "n": 1}]}}
        self.assertEqual(
            redact_secrets(data),
            {
                "email": "a@example.com",
                "password": REDACTED,
                "extra": {"api_key": REDACTED, "items": [{"token": REDACTED, "n": 1}]},
            },
        )

    def test_secrets_inside_string_values_of_other_keys(self):
        data = {"slogan": f"x {DJANGO_HASH}", "items": [f"password=abc {REDACTED}", {"note": "token=zzz"}], "n": 3}
        result = redact_secrets(data)
        self.assertEqual(result["slogan"], f"x {REDACTED}")
        self.assertEqual(result["items"][1], {"note": f"token={REDACTED}"})
        self.assertNotIn("abc", str(result))
        self.assertEqual(result["n"], 3)

    def test_the_input_is_not_modified(self):
        data = {"password": "x"}
        redact_secrets(data)
        self.assertEqual(data, {"password": "x"})


class RedactTextTests(SimpleTestCase):
    def test_assignments_of_secret_names(self):
        cases = {
            "password=abc123": f"password={REDACTED}",
            "login with token: abc.def next": f"login with token: {REDACTED} next",
            "api_key=K1&page=2": f"api_key={REDACTED}&page=2",
            '{"password": "p w"}': '{"password": ' + REDACTED + "}",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(redact_text(text), expected)

    def test_django_password_hashes(self):
        for hash_ in (
            DJANGO_HASH,
            "argon2$argon2id$v=19$m=102400,t=2,p=8$c2FsdA$aGFzaA",
            "bcrypt_sha256$$2b$12$abcdefghijklmnopqrstuuABCDEFGHIJKLMNOPQRSTUVWXYZ01234",
            "scrypt$16384$salt$8$1$abcdef",
            "md5$salt$0123456789abcdef",
            "unsalted_sha1$$0123456789abcdef",
        ):
            with self.subTest(hash=hash_):
                result = redact_text(f"deleted '{hash_}' ok")
                self.assertEqual(result, f"deleted '{REDACTED}' ok")

    def test_reset_link_token(self):
        text = "see https://example.com/it/reset-password/MQ/abc-123def now"
        self.assertEqual(redact_text(text), f"see https://example.com/it/reset-password/MQ/{REDACTED} now")

    def test_reset_link_in_the_fragment(self):
        text = "https://example.com/it/reset-password#uid=MQ&token=abc-123"
        self.assertEqual(redact_text(text), f"https://example.com/it/reset-password#uid=MQ&token={REDACTED}")

    def test_bearer_authorization_and_spaces(self):
        cases = {
            "token: Bearer xyz": f"token: {REDACTED}",
            "Authorization: Bearer xyz": f"Authorization: {REDACTED}",
            "sent Bearer abc ok": f"sent Bearer {REDACTED} ok",
            "password = x": f"password = {REDACTED}",
            '{"password": "a\\"b"}': '{"password": ' + REDACTED + "}",
            "csrftoken=abc; path=/": f"csrftoken={REDACTED}; path=/",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(redact_text(text), expected)

    def test_links_of_verification_flows(self):
        for flow in ("reset-password", "verify-email", "activate", "confirm"):
            with self.subTest(flow=flow):
                self.assertEqual(
                    redact_text(f"https://example.com/it/{flow}/MQ/tok-123?next=1"),
                    f"https://example.com/it/{flow}/MQ/{REDACTED}?next=1",
                )

    def test_an_invalid_token_sentence_is_hidden_on_purpose(self):
        # Documentato: il nome "token" subito prima di ":" basta; meglio un testo oscurato di troppo che un segreto in chiaro.
        self.assertEqual(redact_text("Invalid token: expired"), f"Invalid token: {REDACTED}")

    def test_recaptcha_texts_stay_as_they_are(self):
        reasons = ("EXPIRED", "DUPE", "MALFORMED", "MISSING", "BROWSER_ERROR", "UNKNOWN")
        texts = [f"token invalid: {reason}" for reason in reasons]
        texts += ["reCAPTCHA request error: HTTPError", "HTTP 500", "invalid JSON", "score too low: 0.10"]
        for text in texts:
            with self.subTest(text=text):
                self.assertEqual(redact_text(text), text)

    def test_texts_that_must_not_change(self):
        for text in (
            "token invalid: EXPIRED",
            "score too low: 0.30",
            "action mismatch: expected 'contact'",
            "'user@example.com' — Alpha",
            "keyword: monkey",
            "",
        ):
            with self.subTest(text=text):
                self.assertEqual(redact_text(text), text)
