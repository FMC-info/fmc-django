"""Run the package tests with Django's own test runner, like the projects do.

DJANGO_SETTINGS_MODULE chooses the base of the user: `tests.settings` (email login, the default) or
`tests.settings_username` (username login). The CI runs both.
"""

import os
import sys

import django
from django.conf import settings
from django.test.utils import get_runner

if __name__ == "__main__":
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "tests.settings")
    django.setup()
    runner = get_runner(settings)(verbosity=2)
    failures = runner.run_tests(sys.argv[1:] or ["tests"])
    sys.exit(bool(failures))
