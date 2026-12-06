"""Base astratta dell'Utente con login per email (AU07, AU08).

Il progetto la eredita con `class Meta(AbstractEmailUser.Meta)`: senza, perde il vincolo
sull'email in minuscolo. Il nome del vincolo usa i segnaposto, quindi un progetto che lo aveva
già con lo stesso nome non genera migrazioni.
"""

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.contrib.auth.models import PermissionsMixin
from django.db import models, transaction
from django.db.models.functions import Lower
from django.utils.translation import gettext_lazy as _


def normalize_email(email):
    """Email as stored: no spaces around, lower case (AU07)."""
    return (email or "").strip().lower()


class EmailUserManager(BaseUserManager):
    def get_by_natural_key(self, username):
        # Login con l'email senza distinguere maiuscole e minuscole (AU07).
        return self.get(email__iexact=normalize_email(username))

    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError(_("The Email field must be set"))
        user = self.model(email=normalize_email(email), **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        return self.create_user(email, password, **extra_fields)


class AbstractEmailUser(AbstractBaseUser, PermissionsMixin):
    email = models.EmailField(
        verbose_name=_("Email"),
        max_length=100,
        unique=True,
        help_text=_("Email address used for login. Must be unique."),
    )
    is_staff = models.BooleanField(
        verbose_name=_("Staff"),
        default=False,
        help_text=_("Grants access to the admin interface."),
    )
    is_active = models.BooleanField(
        verbose_name=_("Active"),
        default=True,
        help_text=_("Inactive users cannot log in."),
    )

    objects = EmailUserManager()

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS = []

    class Meta:
        abstract = True
        ordering = ["email"]
        verbose_name = _("User")
        verbose_name_plural = _("Users")
        constraints = [
            models.UniqueConstraint(Lower("email"), name="%(app_label)s_%(class)s_email_ci_unique"),
        ]

    def save(self, *args, **kwargs):
        # Email sempre in minuscolo (AU07), comunque arrivi: API, admin, comandi.
        if self.email:
            self.email = normalize_email(self.email)
        # Salvataggio e righe del log scritte da post_save in una transazione sola (D39, L17).
        with transaction.atomic():
            super().save(*args, **kwargs)

    def __str__(self):
        return self.email
