"""App of the address service: label fmc_geocoding, no tables; it brings the check and the translations."""

from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class FmcGeocodingConfig(AppConfig):
    name = "fmc_django.common.integrations.geocoding"
    label = "fmc_geocoding"
    verbose_name = _("Address service")

    def ready(self):
        from . import checks  # noqa: F401  (registra il controllo GEOCODER_*)
