"""AUTH_PASSWORD_VALIDATORS of the FMC projects (D23): imported by the settings, so it imports no Django code."""

_DJANGO = "django.contrib.auth.password_validation"
_PACKAGE = "fmc_django.common.validators"


def password_validators(min_length=12, composition=False):
    """The list for AUTH_PASSWORD_VALIDATORS: the four of Django, plus the composition ones of the package."""
    validators = [
        {"NAME": f"{_DJANGO}.UserAttributeSimilarityValidator"},
        {"NAME": f"{_PACKAGE}.MinimumLengthValidator", "OPTIONS": {"min_length": min_length}},
        {"NAME": f"{_DJANGO}.CommonPasswordValidator"},
        {"NAME": f"{_DJANGO}.NumericPasswordValidator"},
    ]
    if composition:
        validators += [
            {"NAME": f"{_PACKAGE}.{name}PasswordValidator"}
            for name in ("SpecialCharacters", "Uppercase", "Lowercase", "Numeric")
        ]
    return validators
