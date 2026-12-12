"""A module of codes that imports a name that does not exist (an ImportError, not a missing module)."""

from fmc_django.system.log import this_name_does_not_exist  # noqa: F401
