"""Bases of the DRF views of a project: the block of the forced password change holds inside them.

Index: the mixin; the bases of DRF with the mixin in front; the `api_view` of the package; `is_protected`.

A user who still has to change the temporary password must not use the API with any authentication. The
middleware `fmc_django.auth.middleware.PasswordChangeRequiredMiddleware` stops the user of the session on every
route. The mixin covers what the middleware cannot see: the user found by the authenticators of the view (Basic,
a token in a header or in the body, one chosen per action), after `perform_authentication` and before
permissions, throttles and the method, with 403 `code: "password_change_required"`; and the session when the
middleware is missing. The two share one answer of the database per request.

Every DRF view of a project inherits from these bases (or from `ForcedChangeMixin` put before the DRF class,
for a view of a third party). The check `fmc_auth.E005` gives an error for a view that does not. The Django
checks run with `check`, `runserver` and the tests, not when gunicorn starts alone.

Without `fmc_django.auth` in INSTALLED_APPS the mixin checks nothing.
"""

from django.apps import apps
from rest_framework import generics, views, viewsets
from rest_framework.decorators import api_view as drf_api_view

AUTH_APP = "fmc_django.auth"


class ForcedChangeMixin:
    """Refuses with 403 a user who must change the temporary password, once DRF has authenticated them."""

    _forced_change_checked = False

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        # Una vista può ridefinire perform_authentication() senza super() (l'autenticazione pigra della
        # documentazione di DRF): il controllo si fa allora qui, comunque prima del metodo della vista.
        if not self._forced_change_checked:
            self._stop_forced_change(request)

    def perform_authentication(self, request):
        # Prima DRF, con parser e autenticatori veri della vista: i suoi errori (401, 403, 415) restano suoi.
        super().perform_authentication(request)
        self._stop_forced_change(request)
        self._forced_change_checked = True

    def _stop_forced_change(self, request):
        # Senza l'app non ci sono modelli da leggere: niente da bloccare, e nessun import dei modelli.
        if not apps.is_installed(AUTH_APP):
            return
        from fmc_django.auth.forced_change import PasswordChangeRequiredError, is_blocked

        if is_blocked(request, request.user):
            raise PasswordChangeRequiredError


class APIView(ForcedChangeMixin, views.APIView):
    """`rest_framework.views.APIView` that stops the user who must change the temporary password."""


class GenericAPIView(ForcedChangeMixin, generics.GenericAPIView):
    """`GenericAPIView` with the block of the forced change."""


class CreateAPIView(ForcedChangeMixin, generics.CreateAPIView):
    """`CreateAPIView` with the block of the forced change."""


class ListAPIView(ForcedChangeMixin, generics.ListAPIView):
    """`ListAPIView` with the block of the forced change."""


class RetrieveAPIView(ForcedChangeMixin, generics.RetrieveAPIView):
    """`RetrieveAPIView` with the block of the forced change."""


class DestroyAPIView(ForcedChangeMixin, generics.DestroyAPIView):
    """`DestroyAPIView` with the block of the forced change."""


class UpdateAPIView(ForcedChangeMixin, generics.UpdateAPIView):
    """`UpdateAPIView` with the block of the forced change."""


class ListCreateAPIView(ForcedChangeMixin, generics.ListCreateAPIView):
    """`ListCreateAPIView` with the block of the forced change."""


class RetrieveUpdateAPIView(ForcedChangeMixin, generics.RetrieveUpdateAPIView):
    """`RetrieveUpdateAPIView` with the block of the forced change."""


class RetrieveDestroyAPIView(ForcedChangeMixin, generics.RetrieveDestroyAPIView):
    """`RetrieveDestroyAPIView` with the block of the forced change."""


class RetrieveUpdateDestroyAPIView(ForcedChangeMixin, generics.RetrieveUpdateDestroyAPIView):
    """`RetrieveUpdateDestroyAPIView` with the block of the forced change."""


class ViewSet(ForcedChangeMixin, viewsets.ViewSet):
    """`ViewSet` with the block of the forced change."""


class GenericViewSet(ForcedChangeMixin, viewsets.GenericViewSet):
    """`GenericViewSet` with the block of the forced change."""


class ReadOnlyModelViewSet(ForcedChangeMixin, viewsets.ReadOnlyModelViewSet):
    """`ReadOnlyModelViewSet` with the block of the forced change."""


class ModelViewSet(ForcedChangeMixin, viewsets.ModelViewSet):
    """`ModelViewSet` with the block of the forced change."""


def api_view(http_method_names=None):
    """`rest_framework.decorators.api_view` whose view class has the mixin in front.

    The class that DRF builds from the function is wrapped in a subclass with the same name, module and
    documentation: attributes (`authentication_classes`, `permission_classes`, throttles) and methods stay
    those of DRF, only `perform_authentication` changes.
    """
    decorate = drf_api_view(http_method_names)

    def decorator(func):
        drf_class = decorate(func).cls
        # Stesso nome, modulo e docstring: il gestore delle eccezioni e il controllo E005 la riconoscono come prima.
        attributes = {"__module__": drf_class.__module__, "__qualname__": drf_class.__qualname__}
        protected = type(
            drf_class.__name__, (ForcedChangeMixin, drf_class), {**attributes, "__doc__": drf_class.__doc__}
        )
        return protected.as_view()

    return decorator


def is_protected(view_class):
    """True when the mixin comes before `APIView` of DRF in the MRO: written after it, it would do nothing."""
    mro = view_class.__mro__
    return ForcedChangeMixin in mro and mro.index(ForcedChangeMixin) < mro.index(views.APIView)
