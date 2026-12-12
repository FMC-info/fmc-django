"""A module of codes that imports a module that does not exist: a real error of the project, not a missing file."""

import tests.log.this_module_does_not_exist  # noqa: F401
