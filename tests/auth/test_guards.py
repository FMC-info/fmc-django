"""Guards on two defects the package does not have: a recovery link to an old address, anonymous views without a limit."""

from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.contrib.auth.tokens import default_token_generator
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework.exceptions import MethodNotAllowed
from rest_framework.request import Request
from rest_framework.test import APIClient, APIRequestFactory
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView

from fmc_django.auth import login_field, signals, urls
from fmc_django.system.log.models import Log

from .modes import EMAIL_LOGIN, LOGIN, email_login_only, username_login_only
from .test_attacks_independent import HANDLER
from .test_views import NEW_PASSWORD, PASSWORD, Recorder

RESET = "/api/auth/users/reset_password/"
CONFIRM = "/api/auth/users/reset_password_confirm/"
OLD, NEW = "old@example.it", "new@example.it"
WRITES = ("post", "put", "patch", "delete")


class RecoveryLinkGuardTests(TestCase):
    """A link asked before a change of email is dead, and the recipient is always the current address."""

    def setUp(self):
        cache.clear()
        users = get_user_model().objects
        if EMAIL_LOGIN:
            self.user = users.create_user(OLD, password=PASSWORD)
        else:
            self.user = users.create_user("mario", OLD, password=PASSWORD)

    def link(self):
        user = get_user_model().objects.get(pk=self.user.pk)
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        return {"uid": uid, "token": default_token_generator.make_token(user), "new_password": NEW_PASSWORD}

    def change_with_save(self, email=NEW):
        self.user.email = email
        self.user.save()

    def change_with_update(self, email=NEW):
        get_user_model().objects.filter(pk=self.user.pk).update(email=email)

    def assert_dead(self, link):
        response = APIClient().post(CONFIRM, link, format="json")
        self.assertEqual((response.status_code, set(response.json())), (400, {"token"}))
        self.assertTrue(get_user_model().objects.get(pk=self.user.pk).check_password(PASSWORD))

    def test_a_link_asked_before_a_change_with_save_is_dead(self):
        link = self.link()
        self.change_with_save()
        self.assert_dead(link)
        self.assertEqual(APIClient().post(CONFIRM, self.link(), format="json").status_code, 204)

    def test_a_link_asked_before_a_change_with_update_is_dead(self):
        link = self.link()
        self.change_with_update()
        self.assert_dead(link)

    @username_login_only
    def test_a_link_asked_before_the_email_is_removed_is_dead(self):
        link = self.link()
        self.change_with_save(None)
        self.assert_dead(link)
        self.assertIsNone(login_field.reset_recipient("mario"))

    @email_login_only
    def test_the_old_address_finds_nobody_and_gets_the_same_answer(self):
        for change in (self.change_with_save, self.change_with_update):
            with self.subTest(change=change.__name__):
                cache.clear()
                self.change_with_update(OLD)
                change()
                recorder = Recorder(self, signals.password_reset_requested)
                old = APIClient().post(RESET, {LOGIN: OLD}, format="json")
                new = APIClient().post(RESET, {LOGIN: NEW}, format="json")
                self.assertEqual((old.status_code, old.content), (new.status_code, new.content))
                self.assertEqual(old.status_code, 204)
                # With the email login the signal carries the value sent: the recipient is found from it.
                found = [login_field.reset_recipient(call["email"]) for call in recorder.calls[-2:]]
                self.assertEqual([user and user.email for user in found], [None, NEW])

    @username_login_only
    def test_the_signal_names_the_current_address(self):
        for change in (self.change_with_save, self.change_with_update):
            with self.subTest(change=change.__name__):
                cache.clear()
                self.change_with_update(OLD)
                change()
                recorder = Recorder(self, signals.password_reset_requested)
                self.assertEqual(APIClient().post(RESET, {LOGIN: "mario"}, format="json").status_code, 204)
                self.assertEqual(recorder.calls[-1]["email"], NEW)
                self.assertEqual(login_field.reset_recipient("mario").email, NEW)


def routes():
    """{name: (view class, url)} of every route of `auth/urls.py`."""
    found = {}
    for pattern in urls.urlpatterns:
        url = reverse(pattern.name, kwargs=dict.fromkeys(pattern.pattern.converters, 1))
        found[pattern.name] = (pattern.callback.cls, url)
    return found


def open_without_session(view_class, method):
    """True when the permissions of the view let an anonymous request with `method` through."""
    view = view_class()
    view.request = request = Request(APIRequestFactory().generic(method.upper(), "/"))
    request.user = AnonymousUser()
    try:
        return all(permission.has_permission(request, view) for permission in view.get_permissions())
    except MethodNotAllowed:
        return False


def anonymous(methods):
    """(name, method) of the routes that implement one of `methods` and answer it without a session."""
    return [
        (name, method)
        for name, (view_class, _url) in routes().items()
        for method in methods
        if hasattr(view_class, method) and open_without_session(view_class, method)
    ]


class AnonymousViewsGuardTests(TestCase):
    def test_the_anonymous_views_are_the_known_ones(self):
        # A new anonymous view is added here on purpose, after giving it what the other tests of the class ask.
        self.assertEqual(
            {name for name, _method in anonymous(WRITES)},
            {
                "auth-login",
                "auth-reset-password",
                "auth-reset-password-confirm",
                "auth-mfa-verify",
                "auth-mfa-passkey-login-options",
                "auth-mfa-totp-setup",
                "auth-mfa-totp-confirm",
                "auth-mfa-passkey-options",
                "auth-mfa-passkey-register",
            },
        )
        self.assertEqual({name for name, _method in anonymous(("get",))}, {"auth-csrf", "auth-config"})

    def test_every_anonymous_write_has_a_limit_of_its_own(self):
        # No global throttle in the settings of the tests: a 429 comes from the view.
        rates = dict.fromkeys(SimpleRateThrottle.THROTTLE_RATES, "1/min")
        found = anonymous(WRITES)
        self.assertTrue(found)
        with mock.patch.object(SimpleRateThrottle, "THROTTLE_RATES", rates):
            for name, method in found:
                with self.subTest(view=name, method=method):
                    cache.clear()
                    url = routes()[name][1]
                    first, second = [getattr(APIClient(), method)(url, {}, format="json") for _ in range(2)]
                    self.assertNotEqual(first.status_code, 429)
                    self.assertEqual(second.status_code, 429, "an anonymous write without a limit of its own (D22)")

    @override_settings(REST_FRAMEWORK=HANDLER, FMC_LOG_DOMAINS={"SYS": "system"})
    def test_the_anonymous_reads_cost_nothing(self):
        answers = {"auth-csrf": 204, "auth-config": 200}
        for name, status_code in answers.items():
            view_class, url = routes()[name]
            with self.subTest(view=name):
                # The global limit of the project stays on: the view does not replace it.
                self.assertIs(view_class.throttle_classes, APIView.throttle_classes)
                client = APIClient(enforce_csrf_checks=True)
                with self.assertNumQueries(0):
                    read, head = client.get(url), client.head(url)
                    refused = [getattr(client, method)(url).status_code for method in WRITES]
                self.assertEqual((read.status_code, head.status_code), (status_code, status_code))
                self.assertEqual(refused, [405] * len(WRITES))
        self.assertFalse(Log.objects.exists())
        self.assertEqual(APIClient().get(routes()["auth-csrf"][1]).content, b"")
        body = APIClient().get(routes()["auth-config"][1]).json()
        self.assertEqual(set(body), {"login_field", "password_rules"})
        for rule in body["password_rules"]:
            self.assertTrue({"rule", "text"} <= set(rule) <= {"rule", "value", "text"}, rule)
