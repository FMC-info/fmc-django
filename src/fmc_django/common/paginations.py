"""Old name of `fmc_django.common.pagination`, kept for one version."""

import warnings

from fmc_django.common.pagination import CustomPagination

__all__ = ["CustomPagination"]

warnings.warn(
    "fmc_django.common.paginations is deprecated, use fmc_django.common.pagination "
    "(also in REST_FRAMEWORK DEFAULT_PAGINATION_CLASS)",
    DeprecationWarning,
    stacklevel=2,
)
