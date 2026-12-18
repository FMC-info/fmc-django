"""User of the run with the email login (`tests.settings`, AUTH_USER_MODEL): the base used by website_fmcinfo."""

from django.contrib.auth.models import Group, Permission
from django.db import models

from fmc_django.auth.models import AbstractEmailUser


class User(AbstractEmailUser):
    # Chiave a 32 bit come auth.User: le prove dei filtri controllano anche una FK verso una chiave stretta.
    id = models.AutoField(primary_key=True)
    # Nomi inversi propri: i due utenti delle prove (questo e quello di username_app) sono installati insieme.
    groups = models.ManyToManyField(Group, blank=True, related_name="email_app_users")
    user_permissions = models.ManyToManyField(Permission, blank=True, related_name="email_app_users")

    class Meta(AbstractEmailUser.Meta):
        pass
