"""User of the run with the username login (`tests.settings_username`, AUTH_USER_MODEL): optional email."""

from django.contrib.auth.models import Group, Permission
from django.db import models

from fmc_django.auth.models import AbstractUsernameUser


class User(AbstractUsernameUser):
    # Chiave a 32 bit come auth.User: le prove dei filtri controllano anche una FK verso una chiave stretta.
    id = models.AutoField(primary_key=True)
    # Nomi inversi propri: i due utenti delle prove (questo e quello di email_app) sono installati insieme.
    groups = models.ManyToManyField(Group, blank=True, related_name="username_app_users")
    user_permissions = models.ManyToManyField(Permission, blank=True, related_name="username_app_users")

    class Meta(AbstractUsernameUser.Meta):
        pass
