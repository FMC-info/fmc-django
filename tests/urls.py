"""URL dei test del pacchetto: l'API dei log sotto un prefisso di gestione, come nei progetti."""

from django.urls import include, path

from tests.auth.users_api import router as users_router

urlpatterns = [
    path("api/manage/accounts/", include(users_router.urls)),
    path("api/manage/system/", include("fmc_django.system.log.urls")),
    path("api/manage/system/", include("fmc_django.system.settings.urls")),
    path("api/auth/", include("fmc_django.auth.urls")),
    path("api/health/", include("fmc_django.system.health.urls")),
]
