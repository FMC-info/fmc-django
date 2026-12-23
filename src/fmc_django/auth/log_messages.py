"""Ready sentences for the log rows that the projects write from the signals of `fmc_django.auth`.

The package does not write these rows (the projects connect the signals with their own codes, K06):
here are only the translated texts, so that every project says the same things in the same words.
Use them as the `message` of the code and pass the user as `instance` (or `entity` and `object_id`): the
sentence names the record of the row, read when the log is shown and never saved (L31). The other values go
in `params`: only addresses and choices, never the email or the name of a person (L10, L28):

    LOGIN_FAILED = LogCode("ACC", "AU", 4, "W", message=log_messages.LOGIN_FAILED)
    log_event(LOGIN_FAILED, "login_failed", instance=user, params={"ip": get_client_ip(request)})

The user model of the project must list the login field and the email in `gdpr_sensitive_fields`: otherwise
its `__str__` (email or username) goes into `summary` and `detail["info"]` of the row.

Params of each text: `ip`, `method` (a short label such as `app`, `passkey`, `backup`), `removed` (count).
The texts are found in the package catalog when the rows are read; the catalog keeps also those with
`#%(user)s` of the versions before 0.8.0, for the rows already written.
"""

from django.utils.translation import gettext_lazy as _

LOGIN_SUCCEEDED = _("User %(record)s logged in from %(ip)s")
LOGIN_SUCCEEDED_MFA = _("User %(record)s logged in from %(ip)s with %(method)s")
LOGIN_FAILED = _("Login failed for user %(record)s from %(ip)s")
LOGIN_FAILED_UNKNOWN_USER = _("Login failed from %(ip)s")
LOGGED_OUT = _("User %(record)s logged out")
PASSWORD_RESET_REQUESTED = _("Password reset requested for user %(record)s")
PASSWORD_CHANGED = _("Password of user %(record)s changed")
TEMPORARY_PASSWORD_ISSUED = _("Temporary password given to user %(record)s")
TEMPORARY_PASSWORD_ISSUED_WITH_EMAIL = _("Temporary password given to user %(record)s, who has an email (confirmed)")
MFA_FAILED = _("Wrong two-factor code (%(method)s) for user %(record)s")
MFA_USER_LOCKED = _("Too many wrong two-factor codes for user %(record)s: locked")
MFA_METHOD_ADDED = _("Two-factor method %(method)s added for user %(record)s")
MFA_METHOD_REMOVED = _("Two-factor method %(method)s removed for user %(record)s")
MFA_BACKUP_CODES_RENEWED = _("Backup codes renewed for user %(record)s")
MFA_RESET = _("Two-factor methods of user %(record)s removed (%(removed)s)")
