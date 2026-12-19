"""Il cambio obbligato della password vale anche dentro DRF, con qualunque autenticazione.

Un progetto può aggiungere alla sessione un'altra autenticazione (token, Basic): l'utente con la password
provvisoria che entra da lì non deve poter usare le API prima del cambio. L'elenco di rotte e metodi
ammessi è lo stesso della sessione, e un errore di autenticazione resta quello di DRF.
"""

import base64
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.checks import run_checks
from django.test import TestCase, override_settings
from rest_framework.authentication import BaseAuthentication, BasicAuthentication, SessionAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.test import APIClient
from rest_framework.views import APIView

from fmc_django.auth import passwords
from fmc_django.auth.models import PasswordChangeRequired

from .modes import LOGIN
from .test_temporary_password import AUTHENTICATION, MIDDLEWARE, NEW_PASSWORD, PASSWORD, make_user

CODE = "password_change_required"
MFA = "/api/auth/mfa/"
LOGS = "/api/manage/system/logs/"
CONFIG = "/api/auth/config/"
ME = "/api/auth/users/me/"
SET_PASSWORD = "/api/auth/users/set_password/"
USERS = "/api/manage/accounts/users/"
HEADER = "HTTP_X_TEST_USER"


class HeaderTokenAuthentication(BaseAuthentication):
    """A token authentication of a project, reduced to its core: the header carries the id of the user."""

    def authenticate(self, request):
        value = request.META.get(HEADER)
        if value is None:
            return None
        user = get_user_model().objects.filter(pk=value if value.isdigit() else 0).first()
        if user is None:
            raise AuthenticationFailed("Unknown token.")
        return user, None


class OtherAuthenticationTestCase(TestCase):
    """The views read their authentication classes at the import: the base of DRF is patched, as an attack would."""

    def setUp(self):
        cache.clear()
        self.root = make_user("root", is_staff=True, is_superuser=True)
        self.staff = make_user("blockedstaff", is_staff=True)
        self.plain = make_user("plain", email="p@example.it")
        # Chi deve cambiare la password è uno staff: le rotte di gestione sarebbero aperte per lui.
        self.temporary = passwords.issue_temporary_password(self.root, self.staff, confirmed=True)
        patcher = mock.patch.object(
            APIView, "authentication_classes", [SessionAuthentication, HeaderTokenAuthentication]
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.blocked = self.header_client(self.staff)

    @staticmethod
    def header_client(user):
        return APIClient(**{HEADER: str(user.pk)})

    def assert_blocked(self, response):
        self.assertEqual(response.status_code, 403, getattr(response, "content", b""))
        self.assertEqual(response.json().get("code"), CODE)


class ForcedChangeWithAnotherAuthenticationTests(OtherAuthenticationTestCase):
    def test_the_control_without_the_block_enters(self):
        # Senza provvisoria lo stesso header apre la stessa rotta: la prova che l'altra autenticazione funziona.
        self.assertEqual(self.header_client(self.plain).get(MFA).status_code, 200)

    def test_a_blocked_user_is_refused_on_every_route_outside_the_list(self):
        for url in (MFA, LOGS, USERS):
            with self.subTest(url=url):
                self.assert_blocked(self.blocked.get(url))
        self.assertTrue(passwords.requires_password_change(self.staff))

    def test_the_write_on_a_user_is_refused_and_changes_nothing(self):
        for method in ("patch", "put", "delete"):
            with self.subTest(method=method):
                self.assert_blocked(getattr(self.blocked, method)(f"{USERS}{self.plain.pk}/", {"is_active": False}))
        self.assert_blocked(self.blocked.post(f"{USERS}{self.plain.pk}/reset-password/", {"confirm": True}))
        plain = get_user_model().objects.get(pk=self.plain.pk)
        self.assertTrue(plain.is_active)
        self.assertTrue(plain.check_password(PASSWORD))
        self.assertFalse(PasswordChangeRequired.objects.filter(user=self.plain).exists())

    def test_the_routes_of_the_list_stay_open(self):
        self.assertEqual(self.blocked.get(CONFIG).status_code, 200)
        me = self.blocked.get(ME)
        self.assertEqual(me.status_code, 200)
        self.assertIs(me.json()["password_change_required"], True)

    def test_the_profile_is_only_readable(self):
        body = {LOGIN: self.staff.get_username()}
        for method in ("post", "put", "patch", "delete"):
            with self.subTest(method=method):
                self.assert_blocked(getattr(self.blocked, method)(ME, body, format="json"))

    def test_the_change_of_the_password_goes_through_and_ends_the_block(self):
        response = self.blocked.post(
            SET_PASSWORD, {"current_password": self.temporary, "new_password": NEW_PASSWORD}, format="json"
        )
        self.assertEqual(response.status_code, 204, getattr(response, "content", b""))
        staff = get_user_model().objects.get(pk=self.staff.pk)
        self.assertTrue(staff.check_password(NEW_PASSWORD))
        self.assertFalse(PasswordChangeRequired.objects.filter(user=self.staff).exists())
        self.assertEqual(self.blocked.get(MFA).status_code, 200)

    def test_a_refused_change_leaves_the_block(self):
        # La nuova password uguale alla provvisoria non vale: il blocco resta.
        response = self.blocked.post(
            SET_PASSWORD, {"current_password": self.temporary, "new_password": self.temporary}, format="json"
        )
        self.assertEqual(response.status_code, 400)
        self.assert_blocked(self.blocked.get(MFA))


class ForcedChangeWithBasicTests(TestCase):
    def setUp(self):
        cache.clear()
        self.root = make_user("root", is_staff=True, is_superuser=True)
        self.staff = make_user("blockedstaff", is_staff=True)
        self.temporary = passwords.issue_temporary_password(self.root, self.staff, confirmed=True)
        patcher = mock.patch.object(APIView, "authentication_classes", [SessionAuthentication, BasicAuthentication])
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def basic(user, password):
        credentials = base64.b64encode(f"{user.get_username()}:{password}".encode()).decode()
        return APIClient(HTTP_AUTHORIZATION=f"Basic {credentials}")

    def test_the_control_without_the_block_enters(self):
        other = make_user("other", is_staff=True)
        self.assertEqual(self.basic(other, PASSWORD).get(MFA).status_code, 200)

    def test_basic_does_not_skip_the_block(self):
        client = self.basic(self.staff, self.temporary)
        for url in (MFA, LOGS, USERS):
            with self.subTest(url=url):
                response = client.get(url)
                self.assertEqual(response.status_code, 403, response.content)
                self.assertEqual(response.json().get("code"), CODE)

    def test_basic_can_still_read_the_profile_and_change_the_password(self):
        client = self.basic(self.staff, self.temporary)
        self.assertIs(client.get(ME).json()["password_change_required"], True)
        response = client.post(
            SET_PASSWORD, {"current_password": self.temporary, "new_password": NEW_PASSWORD}, format="json"
        )
        self.assertEqual(response.status_code, 204, getattr(response, "content", b""))
        self.assertFalse(PasswordChangeRequired.objects.filter(user=self.staff).exists())


class AuthenticationErrorsStayTheOnesOfDrfTests(OtherAuthenticationTestCase):
    def assert_drf_error(self, response):
        self.assertIn(response.status_code, (401, 403), getattr(response, "content", b""))
        body = response.json() if response.content else {}
        self.assertNotEqual(body.get("code"), CODE)

    def test_an_unknown_token_gets_the_error_of_drf(self):
        self.assert_drf_error(APIClient(**{HEADER: "999999"}).get(MFA))
        self.assert_drf_error(APIClient(**{HEADER: "not-a-number"}).get(MFA))

    def test_wrong_basic_credentials_get_the_error_of_drf(self):
        with mock.patch.object(APIView, "authentication_classes", [SessionAuthentication, BasicAuthentication]):
            credentials = base64.b64encode(f"{self.staff.get_username()}:wrong-password-123".encode()).decode()
            self.assert_drf_error(APIClient(HTTP_AUTHORIZATION=f"Basic {credentials}").get(MFA))

    def test_a_request_without_credentials_is_not_blocked(self):
        self.assert_drf_error(APIClient().get(MFA))


class OtherAuthenticationCheckTests(TestCase):
    """W005: another authentication besides the session needs the middleware of the forced change."""

    BASIC = {
        "DEFAULT_AUTHENTICATION_CLASSES": (
            "rest_framework.authentication.SessionAuthentication",
            "rest_framework.authentication.BasicAuthentication",
        )
    }

    def warnings(self):
        return [m for m in run_checks() if m.id == "fmc_auth.W005"]

    @staticmethod
    def rest_framework(extra):
        from django.conf import settings

        return {**settings.REST_FRAMEWORK, **extra}

    @staticmethod
    def middleware(*, without=(), before=()):
        from django.conf import settings

        names = [name for name in settings.MIDDLEWARE if name not in {*without, *before}]
        return [*names, *before] if before else names

    def test_a_warning_with_another_authentication_and_without_the_middleware(self):
        with override_settings(
            REST_FRAMEWORK=self.rest_framework(self.BASIC), MIDDLEWARE=self.middleware(without=(MIDDLEWARE,))
        ):
            self.assertEqual(len(self.warnings()), 1)

    def test_a_warning_with_the_middleware_before_the_authentication(self):
        with override_settings(
            REST_FRAMEWORK=self.rest_framework(self.BASIC),
            MIDDLEWARE=self.middleware(without=(MIDDLEWARE, AUTHENTICATION), before=(MIDDLEWARE, AUTHENTICATION)),
        ):
            self.assertEqual(len(self.warnings()), 1)

    def test_no_warning_with_the_middleware_in_its_place(self):
        with override_settings(REST_FRAMEWORK=self.rest_framework(self.BASIC)):
            self.assertEqual(self.warnings(), [])

    def test_no_warning_with_only_the_session(self):
        only_session = {"DEFAULT_AUTHENTICATION_CLASSES": ("rest_framework.authentication.SessionAuthentication",)}
        with override_settings(
            REST_FRAMEWORK=self.rest_framework(only_session), MIDDLEWARE=self.middleware(without=(MIDDLEWARE,))
        ):
            self.assertEqual(self.warnings(), [])

    def test_a_subclass_of_the_session_is_not_another_authentication(self):
        subclass = {
            "DEFAULT_AUTHENTICATION_CLASSES": ("fmc_django.auth.views.CsrfEnforcedSessionAuthentication",),
        }
        with override_settings(
            REST_FRAMEWORK=self.rest_framework(subclass), MIDDLEWARE=self.middleware(without=(MIDDLEWARE,))
        ):
            self.assertEqual(self.warnings(), [])
