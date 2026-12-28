"""Validation of `params`: a row keeps the recipe of an email, never the email (D38, AU05)."""

import json
import math
import re

# D38: a key whose name says it holds a secret or a piece of the email; matched anywhere in the name.
FORBIDDEN_KEY_PARTS = ("token", "password", "passwd", "pwd", "secret", "link", "url", "body", "subject", "html")
# Matched as whole words of the name only: «pin» is inside «shipping», «otp» inside «footprint».
FORBIDDEN_KEY_WORDS = frozenset({"pin", "pincode", "otp", "otpcode", "totp"})
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
# The longest value a recipe needs is an email address.
MAX_TEXT_LENGTH = 255
MAX_ENCODED_LENGTH = 2000


def check_params(params):
    """ValueError (a programming error) unless `params` is a small dict of plain JSON; values are never quoted."""
    if not isinstance(params, dict):
        raise ValueError("The params of an email are a dict.")
    _check(params, "params")
    if len(json.dumps(params)) > MAX_ENCODED_LENGTH:
        raise ValueError(f"The params of an email are longer than {MAX_ENCODED_LENGTH} characters.")


def _says_secret(key):
    if any(part in key.lower() for part in FORBIDDEN_KEY_PARTS):
        return True
    words = re.split(r"[_\-\s]", _CAMEL_BOUNDARY.sub("_", key))
    return any(word.lower().rstrip("0123456789") in FORBIDDEN_KEY_WORDS for word in words)


def _check(value, name):
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{name}: the keys are texts.")
            if _says_secret(key):
                raise ValueError(
                    f"{name}: the key {key!r} is refused, a row never holds what that name says: "
                    "the handler builds it when it sends."
                )
            _check(item, f"{name}.{key}")
    elif isinstance(value, list):
        for item in value:
            _check(item, name)
    elif isinstance(value, str):
        if len(value) > MAX_TEXT_LENGTH:
            raise ValueError(f"{name}: a value is longer than {MAX_TEXT_LENGTH} characters.")
    elif not (value is None or isinstance(value, bool | int) or (isinstance(value, float) and math.isfinite(value))):
        raise ValueError(f"{name}: {type(value).__name__} is not plain JSON.")
