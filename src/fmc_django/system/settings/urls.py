"""URL delle Impostazioni, inclusi dal progetto sotto il prefisso di gestione (es. `/api/manage/system/`)."""

from django.urls import path

from .api import AppSettingsView

urlpatterns = [
    path("settings/", AppSettingsView.as_view(), name="fmc-settings"),
]
