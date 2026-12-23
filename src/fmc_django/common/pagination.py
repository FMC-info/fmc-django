"""Pagination of the lists of the API: `{count, next, previous, results}` with a size the client can ask for."""

from django.utils.translation import gettext_lazy as _
from rest_framework.pagination import PageNumberPagination

from fmc_django.common.settings import fmc_setting


class CustomPagination(PageNumberPagination):
    """
    Page number pagination with `?page_size=`. Default, minimum and maximum size come from the settings
    DEFAULT_PAGE_SIZE (50), DEFAULT_MIN_PAGE_SIZE (10) and DEFAULT_MAX_PAGE_SIZE (500), read at every
    request. A size below the minimum is raised to it, one above the maximum is cut to it, and one that is
    not a positive integer is replaced by the default.
    """

    page_size_query_param = "page_size"
    invalid_page_message = _("That page is not valid.")

    # Proprietà e non attributi di classe: un valore letto all'import non vedrebbe i settings cambiati dopo.
    @property
    def page_size(self):
        return fmc_setting("DEFAULT_PAGE_SIZE")

    @property
    def max_page_size(self):
        return fmc_setting("DEFAULT_MAX_PAGE_SIZE")

    @property
    def min_page_size(self):
        return fmc_setting("DEFAULT_MIN_PAGE_SIZE")

    def get_page_size(self, request):
        page_size = super().get_page_size(request)
        if page_size < self.min_page_size:
            return self.min_page_size
        return page_size
