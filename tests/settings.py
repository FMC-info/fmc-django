"""Progetto Django minimo per i test del pacchetto: nessun .env, database in memoria.

Con FMC_TEST_DB=postgres i test girano su PostgreSQL (job della CI): solo lì `select_for_update`
blocca davvero e girano i test di concorrenza, che su SQLite si saltano.

L'utente è quello con l'accesso per email (`AbstractEmailUser`); la CI rifà tutte le prove con
`tests.settings_username`, l'utente con l'accesso per nome utente (`AbstractUsernameUser`).
"""

import os

SECRET_KEY = "test-only-not-a-secret"
DEBUG = False
USE_TZ = True
if os.environ.get("FMC_TEST_DB") == "postgres":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("FMC_TEST_DB_NAME", "fmc_django"),
            "USER": os.environ.get("FMC_TEST_DB_USER", "postgres"),
            "PASSWORD": os.environ.get("FMC_TEST_DB_PASSWORD", ""),
            "HOST": os.environ.get("FMC_TEST_DB_HOST", "localhost"),
            "PORT": os.environ.get("FMC_TEST_DB_PORT", "5432"),
        }
    }
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
    # D62: SQLite keeps no comments, and Django warns once per table and column.
    SILENCED_SYSTEM_CHECKS = ["fields.W163", "models.W046"]
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "rest_framework",
    "fmc_django",
    "fmc_django.system.log",
    "fmc_django.auth",
    "fmc_django.system.settings",
    "fmc_django.common.integrations.geocoding",
    "tests",
    "tests.email_app",
    "tests.username_app",
    "tests.reasons_app",
]
ROOT_URLCONF = "tests.urls"
# Object codes of the models of tests/models.py (L33); the package tables have their own.
FMC_LOG_OBJECTS = {
    "tests.Folder": "FD",
    "tests.Tag": "TG",
    "tests.Document": "DC",
    "tests.Person": "PS",
    "tests.Credential": "CR",
    "tests.SmallRef": "SR",
    "tests.UuidRef": "UR",
    "tests.Parcel": "PC",
    "tests.Entry": "EN",
    "tests.Memo": "MM",
    "tests.EmailUser": "EU",
}
# Accesso con l'email, come website_fmcinfo; `settings_username` rifà le prove con il nome utente.
AUTH_USER_MODEL = "email_app.User"
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ("rest_framework.authentication.SessionAuthentication",),
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 10,
    # Rate alti: i test che contano i tentativi abbassano quello della loro classe.
    "DEFAULT_THROTTLE_RATES": dict.fromkeys(
        (
            "login_ip",
            "login_user",
            "password_reset_ip",
            "password_reset_email",
            "password_reset_confirm",
            "password_change",
            "mfa_verify",
        ),
        "1000/min",
    ),
}
MIDDLEWARE = [
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "fmc_django.auth.middleware.PasswordChangeRequiredMiddleware",
]
AUTHENTICATION_BACKENDS = ["fmc_django.auth.backends.ModelBackend"]
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
# D23: the validators of the projects; without them 0.7.0 and 0.7.1 never gave a temporary password.
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
    {"NAME": "fmc_django.common.validators.SpecialCharactersPasswordValidator"},
    {"NAME": "fmc_django.common.validators.UppercasePasswordValidator"},
    {"NAME": "fmc_django.common.validators.LowercasePasswordValidator"},
    {"NAME": "fmc_django.common.validators.NumericPasswordValidator"},
]
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
