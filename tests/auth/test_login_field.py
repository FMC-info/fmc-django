"""Login field decided by the base of the user (USERNAME_FIELD): email or username (AU08, D22).

With the email login everything is as in 0.6.0 (the tests of `test_views.py` are those of 0.6.0); with
the username login the views ask for the username, answer with the same generic message whatever the
case, and the signals carry `login` instead of `email`.
"""

from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase
from rest_framework import serializers
from rest_framework.settings import api_settings
from rest_framework.test import APIClient

from fmc_django.auth import login_field, signals
from fmc_django.auth.mfa_views import TICKET_ERROR, TICKET_ERROR_USERNAME, ticket_error
from fmc_django.auth.serializers import LoginSerializer, ResetPasswordSerializer, login_serializer_class
from fmc_django.auth.throttling import LoginUserThrottle, PasswordResetEmailThrottle

from .modes import EMAIL_LOGIN, email_login_only, username_login_only
from .test_views import Recorder

PASSWORD = "x-long-password-1"


class LoginFieldTests(TestCase):
    def test_the_login_field_follows_the_base_of_the_user(self):
        self.assertEqual(login_field.login_field(), "email" if EMAIL_LOGIN else "username")
        self.assertEqual(login_field.email_login(), EMAIL_LOGIN)


class ClientMixin:
    def setUp(self):
        cache.clear()
        self.client = APIClient(enforce_csrf_checks=True)
        self.client.get("/api/auth/csrf/")

    def post(self, url, data, **extra):
        csrf = self.client.cookies["csrftoken"].value
        return self.client.post(url, data, format="json", HTTP_X_CSRFTOKEN=csrf, **extra)


@email_login_only
class EmailLoginTests(ClientMixin, TestCase):
    """The email login of 0.6.0: same serializers, message and signal arguments."""

    def test_the_serializers_are_those_of_0_6_0(self):
        self.assertIs(login_serializer_class(), LoginSerializer)
        fields = LoginSerializer().fields
        self.assertEqual(list(fields), ["email", "password"])
        self.assertIsInstance(fields["email"], serializers.EmailField)
        self.assertIsInstance(ResetPasswordSerializer().fields["email"], serializers.EmailField)

    def test_the_failed_login_says_email(self):
        recorder = Recorder(self, signals.login_failed)
        response = self.post("/api/auth/login/", {"email": "nobody@example.it", "password": PASSWORD})
        self.assertEqual(response.json(), {"detail": "Invalid email or password."})
        self.assertEqual(set(recorder.calls[0]) - {"signal"}, {"request", "email"})

    def test_the_reset_signal_carries_only_the_email(self):
        recorder = Recorder(self, signals.password_reset_requested)
        self.assertEqual(self.post("/api/auth/users/reset_password/", {"email": "nobody@example.it"}).status_code, 204)
        self.assertEqual(set(recorder.calls[0]) - {"signal"}, {"email", "lang", "protocol"})
        self.assertEqual(recorder.calls[0]["email"], "nobody@example.it")

    def test_the_ticket_error_speaks_of_the_email(self):
        self.assertEqual(ticket_error(), TICKET_ERROR)

    def test_the_reset_recipient_is_found_by_email_without_capitals(self):
        user = get_user_model().objects.create_user("a@example.it", password=PASSWORD)
        self.assertEqual(login_field.reset_recipient(" A@Example.it "), user)
        self.assertIsNone(login_field.reset_recipient("nobody@example.it"))
        user.set_unusable_password()
        user.save()
        self.assertIsNone(login_field.reset_recipient("a@example.it"))


@username_login_only
class UsernameLoginTests(ClientMixin, TestCase):
    """The username login: the email is not a login, the answers do not tell the cases apart."""

    def setUp(self):
        super().setUp()
        users = get_user_model().objects
        self.mario = users.create_user("mario", email="m@example.it", password=PASSWORD)
        self.luigi = users.create_user("luigi", password=PASSWORD)

    def login(self, username, password=PASSWORD, **extra):
        return self.post("/api/auth/login/", {"username": username, "password": password}, **extra)

    def test_the_login_asks_for_the_username(self):
        self.assertEqual(self.login("mario").status_code, 204)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.mario.pk)

    def test_the_login_ignores_the_capitals_of_the_username(self):
        self.assertEqual(self.login("MARIO").status_code, 204)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.mario.pk)

    def test_the_username_is_normalized_like_in_django(self):
        # "ｍ" a larghezza piena: come UsernameField dei form di Django (NFKC).
        self.assertEqual(self.login("\uff4dario").status_code, 204)

    def test_the_email_is_not_a_login(self):
        by_email = self.login("m@example.it")
        self.assertEqual(by_email.status_code, 400)
        self.assertEqual(by_email.json(), {"detail": "Invalid username or password."})
        without_username = self.post("/api/auth/login/", {"email": "m@example.it", "password": PASSWORD})
        self.assertEqual(without_username.status_code, 400)
        self.assertIn("username", without_username.json())

    def test_wrong_password_and_unknown_user_give_one_generic_answer(self):
        recorder = Recorder(self, signals.login_failed)
        wrong = self.login("mario", "nope-nope-nope")
        unknown = self.login("nobody")
        inactive_user = get_user_model().objects.create_user("bruno", password=PASSWORD, is_active=False)
        inactive = self.login(inactive_user.username)
        self.assertEqual({wrong.status_code, unknown.status_code, inactive.status_code}, {400})
        self.assertEqual(wrong.json(), {"detail": "Invalid username or password."})
        self.assertEqual(wrong.json(), unknown.json())
        self.assertEqual(wrong.json(), inactive.json())
        # Il segnale porta il nome inviato sotto `login` e l'email di chi ha quel nome sotto `email`
        # (None se l'utente non c'è o non ha l'email).
        self.assertEqual([set(call) - {"signal"} for call in recorder.calls], [{"request", "login", "email"}] * 3)
        self.assertEqual([call["login"] for call in recorder.calls], ["mario", "nobody", "bruno"])
        self.assertEqual([call["email"] for call in recorder.calls], ["m@example.it", None, None])

    def test_the_failed_login_of_a_deactivated_user_carries_their_email(self):
        # Per il log serve sapere chi era, anche se l'utente è disattivato.
        get_user_model().objects.create_user("carla", email="c@example.it", password=PASSWORD, is_active=False)
        recorder = Recorder(self, signals.login_failed)
        self.assertEqual(self.login("carla").status_code, 400)
        self.assertEqual(self.login("CARLA").status_code, 400)
        self.assertEqual([call["login"] for call in recorder.calls], ["carla", "CARLA"])
        self.assertEqual([call["email"] for call in recorder.calls], ["c@example.it"] * 2)

    def test_the_failed_login_finds_the_email_without_capitals_and_in_nfkc_form(self):
        recorder = Recorder(self, signals.login_failed)
        self.login("MARIO", "nope-nope-nope")
        self.login("\uff4dario", "nope-nope-nope")
        self.assertEqual([call["email"] for call in recorder.calls], ["m@example.it"] * 2)

    def test_the_login_is_limited_per_submitted_username(self):
        rates = {**api_settings.DEFAULT_THROTTLE_RATES, "login_user": "2/hour"}
        with mock.patch.object(LoginUserThrottle, "THROTTLE_RATES", rates):
            # Il contatore non distingue le maiuscole: "Mario" e "mario" sono lo stesso bersaglio.
            codes = [self.login(name, "nope-nope-nope").status_code for name in ("mario", "Mario", "MARIO")]
        self.assertEqual(codes, [400, 400, 429])

    def test_a_number_is_not_a_username(self):
        # Un numero JSON non avrebbe la chiave del limite per nome: si rifiuta come valore non valido.
        rates = {**api_settings.DEFAULT_THROTTLE_RATES, "login_user": "1/hour", "password_reset_email": "1/hour"}
        with (
            mock.patch.object(LoginUserThrottle, "THROTTLE_RATES", rates),
            mock.patch.object(PasswordResetEmailThrottle, "THROTTLE_RATES", rates),
        ):
            login = self.post("/api/auth/login/", {"username": 12345, "password": PASSWORD})
            reset = self.post("/api/auth/users/reset_password/", {"username": 12345})
        self.assertEqual((login.status_code, reset.status_code), (400, 400))
        self.assertIn("username", login.json())
        self.assertIn("username", reset.json())

    def test_the_reset_request_asks_for_the_username(self):
        recorder = Recorder(self, signals.password_reset_requested)
        self.assertEqual(self.post("/api/auth/users/reset_password/", {"username": "mario"}).status_code, 204)
        self.assertEqual(set(recorder.calls[0]) - {"signal"}, {"login", "email", "lang", "protocol"})
        self.assertEqual(recorder.calls[0]["login"], "mario")
        self.assertEqual(recorder.calls[0]["email"], "m@example.it")
        by_email = self.post("/api/auth/users/reset_password/", {"email": "m@example.it"})
        self.assertEqual(by_email.status_code, 400)
        self.assertIn("username", by_email.json())

    def test_the_reset_answers_the_same_with_email_without_email_and_unknown(self):
        recorder = Recorder(self, signals.password_reset_requested)
        answers = [
            self.post("/api/auth/users/reset_password/", {"username": name}) for name in ("mario", "luigi", "nobody")
        ]
        self.assertEqual([(a.status_code, a.content) for a in answers], [(204, b"")] * 3)
        self.assertEqual([call["login"] for call in recorder.calls], ["mario", "luigi", "nobody"])
        # `email` è quella a cui va il link: None per chi non ha l'email e per chi non esiste.
        self.assertEqual([call["email"] for call in recorder.calls], ["m@example.it", None, None])

    def test_the_reset_of_a_deactivated_user_carries_no_email(self):
        get_user_model().objects.create_user("carla", email="c@example.it", password=PASSWORD, is_active=False)
        recorder = Recorder(self, signals.password_reset_requested)
        answer = self.post("/api/auth/users/reset_password/", {"username": "carla"})
        self.assertEqual((answer.status_code, answer.content), (204, b""))
        self.assertEqual(recorder.calls[0]["login"], "carla")
        self.assertIsNone(recorder.calls[0]["email"])

    def test_the_reset_finds_the_user_without_capitals(self):
        recorder = Recorder(self, signals.password_reset_requested)
        self.assertEqual(self.post("/api/auth/users/reset_password/", {"username": "MARIO"}).status_code, 204)
        self.assertEqual(recorder.calls[0]["login"], "MARIO")
        self.assertEqual(recorder.calls[0]["email"], "m@example.it")

    def test_the_reset_link_goes_only_to_a_user_with_an_email(self):
        self.assertEqual(login_field.reset_recipient("mario"), self.mario)
        self.assertEqual(login_field.reset_recipient(" \uff4dario "), self.mario)
        self.assertIsNone(login_field.reset_recipient("luigi"))
        self.assertIsNone(login_field.reset_recipient("nobody"))
        # L'email non trova l'utente; il nome utente non distingue le maiuscole.
        self.assertIsNone(login_field.reset_recipient("m@example.it"))
        self.assertEqual(login_field.reset_recipient("MARIO"), self.mario)
        self.assertEqual(login_field.reset_recipient("Mario"), self.mario)
        self.mario.is_active = False
        self.mario.save()
        self.assertIsNone(login_field.reset_recipient("mario"))

    def test_an_email_added_later_makes_the_link_go(self):
        self.luigi.email = "L@example.it"
        self.luigi.save()
        self.assertEqual(login_field.reset_recipient("luigi"), self.luigi)

    def test_the_reset_is_limited_per_submitted_username(self):
        rates = {**api_settings.DEFAULT_THROTTLE_RATES, "password_reset_email": "1/hour"}
        with mock.patch.object(PasswordResetEmailThrottle, "THROTTLE_RATES", rates):
            codes = [
                self.post("/api/auth/users/reset_password/", {"username": name}, REMOTE_ADDR=ip).status_code
                for name, ip in (("luigi", "10.0.0.1"), ("Luigi", "10.0.0.2"), ("mario", "10.0.0.3"))
            ]
        self.assertEqual(codes, [204, 429, 204])

    def test_the_ticket_error_speaks_of_the_username(self):
        self.assertEqual(ticket_error(), TICKET_ERROR_USERNAME)
        self.assertIn("username", str(TICKET_ERROR_USERNAME))

    def test_reset_mfa_finds_the_username_without_capitals(self):
        with mock.patch("fmc_django.auth.mfa.remove_all", return_value=0) as remove_all:
            call_command("reset_mfa", "MARIO", stdout=StringIO())
        remove_all.assert_called_once_with(self.mario)
