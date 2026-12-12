"""Outcomes of the address service, one exception for each.

The exceptions never carry the address, the URL or the text of the original error: they end up in
logs, in Sentry-like tools and in the answers of the API. What can be shown to the user is
`user_message` (translated); what can be logged is `reason` and `status`.
"""

from django.utils.translation import gettext_lazy as _


class GeocoderError(Exception):
    """Base of the outcomes of the address service."""

    user_message = ""

    def __init__(self, reason="", status=0):
        # Solo un motivo fisso e un numero: niente testo di eccezioni altrui.
        self.reason = reason
        self.status = status
        super().__init__(reason or type(self).__name__)


class GeocoderDisabled(GeocoderError):
    """GEOCODER_ACT is off: the service was not asked. Check `is_enabled()` before calling."""

    user_message = _("Address service not available, try again.")


class AddressNotFound(GeocoderError):
    """The service answered, but there is no result that matches the address (not a failure)."""

    user_message = _(
        "Address not found: check street, postal code and city. In a large city use the exact postal "
        "code of the street, not the generic one (e.g. 20100 for Milan)."
    )


class GeocoderUnavailable(GeocoderError):
    """
    The service did not answer or answered something unusable: timeout, connection, HTTP error or
    redirect, invalid or unexpected JSON, answer too large. `reason` is one of `timeout`,
    `connection`, `http_error`, `too_large`, `invalid_json`, `unexpected_shape`; `status` is the HTTP
    status, 0 when there was none.
    """

    user_message = _("Address service not available, try again.")
