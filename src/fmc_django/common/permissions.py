"""I tre permessi delle API FMC (D14): PublicReadOnly, IsClient, IsStaff. AllowAny solo per le azioni anonime."""

from rest_framework.exceptions import MethodNotAllowed
from rest_framework.permissions import SAFE_METHODS, BasePermission, IsAuthenticated


class PublicReadOnly(BasePermission):
    """Public site: anyone reads (GET/HEAD/OPTIONS), nobody writes."""

    def has_permission(self, request, view):
        # 405, non 403: la scrittura non è vietata a chi chiede, sul sito pubblico non esiste.
        if request.method not in SAFE_METHODS:
            raise MethodNotAllowed(request.method)
        return True


class IsClient(IsAuthenticated):
    """Any logged-in user (see IsAuthenticated). It does not require a company: limiting the data
    to the company of the user is the job of the client base viewsets of the project."""


class IsStaff(BasePermission):
    """Allow access to staff users. The superuser always passes, even if `is_staff` is not enabled."""

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and (user.is_staff or user.is_superuser))
