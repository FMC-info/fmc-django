"""URL delle viste di accesso, inclusi dal progetto sotto `/api/auth/` (gli stessi di prima del pacchetto).

Il progetto aggiunge accanto `users/me/`, che espone i suoi campi.
"""

from django.urls import path

from .mfa_manage_views import (
    BackupCodesView,
    MfaStatusView,
    PasskeyDeleteView,
    PasskeyRegisterOptionsView,
    PasskeyRegisterView,
    TotpConfirmView,
    TotpDeleteView,
    TotpSetupView,
)
from .mfa_views import MfaPasskeyLoginOptionsView, MfaVerifyView
from .views import (
    CsrfCookieView,
    LoginConfigView,
    LoginView,
    LogoutView,
    ResetPasswordConfirmView,
    ResetPasswordView,
    SetPasswordView,
)

urlpatterns = [
    path("csrf/", CsrfCookieView.as_view(), name="auth-csrf"),
    path("config/", LoginConfigView.as_view(), name="auth-config"),
    path("login/", LoginView.as_view(), name="auth-login"),
    path("logout/", LogoutView.as_view(), name="auth-logout"),
    path("mfa/", MfaStatusView.as_view(), name="auth-mfa"),
    path("mfa/verify/", MfaVerifyView.as_view(), name="auth-mfa-verify"),
    path("mfa/backup-codes/", BackupCodesView.as_view(), name="auth-mfa-backup-codes"),
    path("mfa/totp/", TotpDeleteView.as_view(), name="auth-mfa-totp"),
    path("mfa/totp/setup/", TotpSetupView.as_view(), name="auth-mfa-totp-setup"),
    path("mfa/totp/confirm/", TotpConfirmView.as_view(), name="auth-mfa-totp-confirm"),
    path("mfa/passkey/register-options/", PasskeyRegisterOptionsView.as_view(), name="auth-mfa-passkey-options"),
    path("mfa/passkey/register/", PasskeyRegisterView.as_view(), name="auth-mfa-passkey-register"),
    path("mfa/passkeys/<int:pk>/", PasskeyDeleteView.as_view(), name="auth-mfa-passkey"),
    path("mfa/passkey/login-options/", MfaPasskeyLoginOptionsView.as_view(), name="auth-mfa-passkey-login-options"),
    path("users/set_password/", SetPasswordView.as_view(), name="auth-set-password"),
    path("users/reset_password/", ResetPasswordView.as_view(), name="auth-reset-password"),
    path("users/reset_password_confirm/", ResetPasswordConfirmView.as_view(), name="auth-reset-password-confirm"),
]
