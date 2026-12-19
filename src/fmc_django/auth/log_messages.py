"""Ready sentences for the log rows that the projects write from the signals of `fmc_django.auth`.

The package does not write these rows (the projects connect the signals with their own codes, K06):
here are only the translated texts, so that every project says the same things in the same words.
Use them as the `message` of the code and pass the values in `params`; the values are ids, addresses
and choices, never the email or the name of a person (L10, L28):

    LOGIN_FAILED = LogCode("ACC", "AU", 4, "W", message=log_messages.LOGIN_FAILED)
    log_event(LOGIN_FAILED, "login_failed", params={"user": user.pk, "ip": get_client_ip(request)})

Params of each text: `user` (id), `ip`, `method` (a short label such as `app`, `passkey`, `backup`),
`removed` (count). The texts are found in the package catalog when the rows are read.
"""

from django.utils.translation import gettext_lazy as _

LOGIN_SUCCEEDED = _("User #%(user)s logged in from %(ip)s")
LOGIN_SUCCEEDED_MFA = _("User #%(user)s logged in from %(ip)s with %(method)s")
LOGIN_FAILED = _("Login failed for user #%(user)s from %(ip)s")
LOGIN_FAILED_UNKNOWN_USER = _("Login failed from %(ip)s")
LOGGED_OUT = _("User #%(user)s logged out")
PASSWORD_RESET_REQUESTED = _("Password reset requested for user #%(user)s")
PASSWORD_CHANGED = _("Password of user #%(user)s changed")
TEMPORARY_PASSWORD_ISSUED = _("Temporary password given to user #%(user)s")
TEMPORARY_PASSWORD_ISSUED_WITH_EMAIL = _("Temporary password given to user #%(user)s, who has an email (confirmed)")
MFA_FAILED = _("Wrong two-factor code (%(method)s) for user #%(user)s")
MFA_USER_LOCKED = _("Too many wrong two-factor codes for user #%(user)s: locked")
MFA_METHOD_ADDED = _("Two-factor method %(method)s added for user #%(user)s")
MFA_METHOD_REMOVED = _("Two-factor method %(method)s removed for user #%(user)s")
MFA_BACKUP_CODES_RENEWED = _("Backup codes renewed for user #%(user)s")
MFA_RESET = _("Two-factor methods of user #%(user)s removed (%(removed)s)")
