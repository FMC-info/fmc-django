"""Login field of the run: email (`tests.settings`) or username (`tests.settings_username`).

The tests that do not depend on it send the credentials under `LOGIN`; those that check what changes
between the two bases run only in their run.
"""

from unittest import skipIf, skipUnless

from django.conf import settings
from django.contrib.auth import get_user_model

LOGIN = get_user_model().USERNAME_FIELD
EMAIL_LOGIN = settings.AUTH_USER_MODEL == "email_app.User"

email_login_only = skipUnless(EMAIL_LOGIN, "only with the email login (tests.settings)")
username_login_only = skipIf(EMAIL_LOGIN, "only with the username login (tests.settings_username)")
