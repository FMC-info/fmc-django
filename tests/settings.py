"""Progetto Django minimo per i test del pacchetto: nessun .env, database in memoria."""

SECRET_KEY = "test-only-not-a-secret"
DEBUG = False
USE_TZ = True
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "rest_framework",
    "fmc_django",
    "fmc_django.system.log",
    "fmc_django.auth",
    "tests",
]
ROOT_URLCONF = "tests.urls"
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ("rest_framework.authentication.SessionAuthentication",),
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 10,
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
