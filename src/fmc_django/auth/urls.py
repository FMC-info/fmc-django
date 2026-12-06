"""URL delle viste di accesso, inclusi dal progetto sotto `/api/auth/` (gli stessi di prima del pacchetto).

Il progetto aggiunge accanto `users/me/`, che espone i suoi campi.
"""

from django.urls import path

from .views import (
    CsrfCookieView,
    LoginView,
    LogoutView,
    ResetPasswordConfirmView,
    ResetPasswordView,
    SetPasswordView,
)

urlpatterns = [
    path("csrf/", CsrfCookieView.as_view(), name="auth-csrf"),
    path("login/", LoginView.as_view(), name="auth-login"),
    path("logout/", LogoutView.as_view(), name="auth-logout"),
    path("users/set_password/", SetPasswordView.as_view(), name="auth-set-password"),
    path("users/reset_password/", ResetPasswordView.as_view(), name="auth-reset-password"),
    path("users/reset_password_confirm/", ResetPasswordConfirmView.as_view(), name="auth-reset-password-confirm"),
]
