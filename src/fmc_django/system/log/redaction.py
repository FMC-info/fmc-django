"""Removal of secrets from anything that is written to the log (rule L10).

Passwords and their hashes, tokens, keys, two-factor codes and encrypted fields never enter the
log, in any form, even when the model does not list them in gdpr_sensitive_fields. This module
imports no app: it works on names and text only.

How a name is judged: camelCase is split (apiKey), parts are separated by "_" or "-", trailing
digits are dropped (password2) and each part is looked up in SECRET_NAME_PARTS, so "api_key" is a
secret and "monkey" or "keyword" are not. "code" is a secret only next to a word such as backup or
totp. How a text is judged: `name=value` / `name: value` of secret names (also with spaces before
the separator), bearer tokens, Django password hashes, the password of `scheme://user:password@`
URLs and the token of verification links. A value that follows a secret name is hidden whole,
"Bearer xyz" and "Basic xyz" included. Because the rule is
about the name right before the separator, "token invalid: EXPIRED" stays as it is, while
"Invalid token: expired" is hidden: this is accepted on purpose.
"""

import re

REDACTED = "[REDACTED]"

# L22, L31: audit fields (who and when) are not changes of the record.
AUDIT_FIELDS = frozenset({"created_by", "created_by_name", "created_at", "updated_by", "updated_by_name", "updated_at"})
# L31: the same foreign keys named by their column, in changes composed by hand.
_AUDIT_NAMES = AUDIT_FIELDS | {"created_by_id", "updated_by_id"}


def is_automatic_field(name) -> bool:
    """True for created_by, created_at, updated_by, updated_at and the copies of the authors' names."""
    return isinstance(name, str) and name in _AUDIT_NAMES


SECRET_NAME_PARTS = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "passphrase",
        "secret",
        "token",
        "key",
        "hash",
        "salt",
        "otp",
        "credential",
        "credentials",
        "totp",
        "passkey",
        "mfa",
        "jwt",
        "apikey",
        "bearer",
        "authorization",
        "sessionid",
        "csrftoken",
        # Nomi scritti attaccati, che lo split a camelCase non separa.
        "accesstoken",
        "refreshtoken",
        "authtoken",
        "apitoken",
        "secretkey",
        "privatekey",
        "clientsecret",
        "sessionkey",
    }
)
CODE_PARTS = frozenset({"code", "codes"})
CODE_QUALIFIERS = frozenset({"backup", "recovery", "mfa", "totp", "otp", "static", "verification", "reset"})

# Stesso criterio del test D38 dei progetti (test_secret_fields.py): si guarda il nome della classe, non l'import.
ENCRYPTED_FIELD_CLASS = "EncryptedTextField"

_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_ASSIGNMENT = re.compile(
    r"""(?P<name>\b\w+)(?P<sep>["']?\s*[=:])(?P<gap>\s*)"""
    r"""(?P<value>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|(?:bearer|basic)\s+[^\s,;&]+|[^\s,;&]+)""",
    re.IGNORECASE,
)
_BEARER = re.compile(r"\b(bearer\s+)[^\s,;&]+", re.IGNORECASE)
_PASSWORD_HASH = re.compile(
    r"\b(?:pbkdf2_sha256|pbkdf2_sha1|argon2|bcrypt_sha256|bcrypt|scrypt|md5|sha1|unsalted_\w+)\$[^\s'\"]+"
)
_URL_CREDENTIALS = re.compile(r"(\b[a-z][a-z0-9+.\-]*://[^\s:/@]+:)[^\s@/]+(@)", re.IGNORECASE)
_VERIFICATION_LINK = re.compile(r"(/(?:reset-password|verify-email|activate|confirm)/[^/\s]+/)[^/\s?#]+")


def is_secret_name(name) -> bool:
    parts = [part.lower().rstrip("0123456789") for part in re.split(r"[_\-\s]", _CAMEL_BOUNDARY.sub("_", str(name)))]
    if any(part in SECRET_NAME_PARTS for part in parts):
        return True
    return any(part in CODE_PARTS for part in parts) and any(part in CODE_QUALIFIERS for part in parts)


def is_secret_field(field) -> bool:
    if is_secret_name(field.name):
        return True
    return any(cls.__name__ == ENCRYPTED_FIELD_CLASS for cls in type(field).__mro__)


def redact_secrets(value):
    """Return a copy with the values of secret keys replaced and secrets hidden inside every string."""
    if isinstance(value, dict):
        return {key: REDACTED if is_secret_name(key) else redact_secrets(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_secrets(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def _redact_assignment(match):
    if not is_secret_name(match["name"]):
        return match.group(0)
    return f"{match['name']}{match['sep']}{match['gap']}{REDACTED}"


def redact_text(text):
    """Hide secrets in a free text (see the module docstring)."""
    if not isinstance(text, str) or not text:
        return text
    text = _ASSIGNMENT.sub(_redact_assignment, text)
    text = _BEARER.sub(rf"\g<1>{REDACTED}", text)
    text = _URL_CREDENTIALS.sub(rf"\g<1>{REDACTED}\g<2>", text)
    text = _PASSWORD_HASH.sub(REDACTED, text)
    return _VERIFICATION_LINK.sub(rf"\g<1>{REDACTED}", text)
