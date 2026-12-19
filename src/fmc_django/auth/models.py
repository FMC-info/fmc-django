"""Basi astratte dell'Utente (AU07, AU08) e tabelle della doppia chiave (AU02).

Due basi, una per campo di accesso: `AbstractEmailUser` (si entra con l'email, obbligatoria) e
`AbstractUsernameUser` (si entra con il nome utente; l'email è facoltativa e serve solo al recupero
della password). Il campo di accesso delle viste lo decide la base scelta (`USERNAME_FIELD`).

Il progetto eredita la base con `class Meta(AbstractEmailUser.Meta)` (o `AbstractUsernameUser.Meta`):
senza, perde i vincoli sull'email e, con il nome utente, sul nome utente senza maiuscole. I nomi dei
vincoli usano i segnaposto, quindi un progetto che li aveva già con lo stesso nome non genera migrazioni.

`PasswordChangeRequired` segna chi è entrato con una password provvisoria e deve cambiarla
(`passwords.py`, `middleware.py`).

Doppia chiave: nel database nessun segreto leggibile (D38). Il segreto del codice da app è
cifrato (`EncryptedTextField`), i codici di riserva sono solo hash, delle passkey restano le
chiavi pubbliche.
"""

from django.conf import settings
from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.contrib.auth.models import PermissionsMixin
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.db import models, transaction
from django.db.models.functions import Lower
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from fmc_django.common.fields import EncryptedTextField


def normalize_email(email):
    """Email as stored: no spaces around, lower case (AU07)."""
    return (email or "").strip().lower()


USER_TABLE_COMMENT = "People who can log in to the site."


def _describe_django_fields(base):
    """Comment the columns that Django declares (D62), on the copies of the abstract base only."""
    for name, comment in {
        "password": "Hash of the password, never the password itself.",
        "last_login": "Last successful login, empty if the user never logged in.",
        "is_superuser": "True for a user with every permission.",
    }.items():
        base._meta.get_field(name).db_comment = comment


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
        db_comment="Email address used to log in, in lower case.",
    )
    is_staff = models.BooleanField(
        verbose_name=_("Staff"),
        default=False,
        help_text=_("Grants access to the admin interface."),
        db_comment="True for a member of the staff, who can use the admin.",
    )
    is_active = models.BooleanField(
        verbose_name=_("Active"),
        default=True,
        help_text=_("Inactive users cannot log in."),
        db_comment="False for a disabled user, who cannot log in.",
    )

    objects = EmailUserManager()

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS = []

    class Meta:
        abstract = True
        ordering = ["email"]
        db_table_comment = USER_TABLE_COMMENT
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


_describe_django_fields(AbstractEmailUser)


class UsernameUserManager(BaseUserManager):
    """Manager of the username base: the natural key is the username, without telling capitals apart."""

    def get_by_natural_key(self, username):
        # Come l'email, il nome utente non distingue le maiuscole: "MARIO" entra come "Mario". La forma
        # NFKC è quella con cui il modello lo salva, quindi un nome a larghezza piena si ritrova.
        return self.get(username__iexact=self.model.normalize_username(username))

    def create_user(self, username, email=None, password=None, **extra_fields):
        if not username:
            raise ValueError(_("The username must be set"))
        user = self.model(username=self.model.normalize_username(username), email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, username, email=None, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        return self.create_user(username, email, password, **extra_fields)


class AbstractUsernameUser(AbstractBaseUser, PermissionsMixin):
    """User who logs in with the username; the email is optional and only recovers the password.

    The username is stored as written (NFKC only) and is unique without telling capitals apart, as the
    email: the database refuses "Mario" next to "mario".
    """

    username_validator = UnicodeUsernameValidator()

    # Testi identici a quelli di AbstractUser: la traduzione è già nel catalogo di Django.
    username = models.CharField(
        _("username"),
        max_length=150,
        unique=True,
        help_text=_("Required. 150 characters or fewer. Letters, digits and @/./+/-/_ only."),
        validators=[username_validator],
        error_messages={"unique": _("A user with that username already exists.")},
        db_comment="Name used to log in, unique without telling capitals apart.",
    )
    # Facoltativa: NULL e non "" quando manca, così il vincolo di unicità lascia più utenti senza email.
    email = models.EmailField(
        verbose_name=_("Email"),
        max_length=100,
        null=True,
        blank=True,
        unique=True,
        help_text=_("Optional, used only to recover the password. Must be unique."),
        db_comment="Optional email address, in lower case, used only to recover the password.",
    )
    is_staff = models.BooleanField(
        verbose_name=_("Staff"),
        default=False,
        help_text=_("Grants access to the admin interface."),
        db_comment="True for a member of the staff, who can use the admin.",
    )
    is_active = models.BooleanField(
        verbose_name=_("Active"),
        default=True,
        help_text=_("Inactive users cannot log in."),
        db_comment="False for a disabled user, who cannot log in.",
    )

    objects = UsernameUserManager()

    USERNAME_FIELD = "username"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS = []

    class Meta:
        abstract = True
        ordering = ["username"]
        db_table_comment = USER_TABLE_COMMENT
        verbose_name = _("User")
        verbose_name_plural = _("Users")
        constraints = [
            models.UniqueConstraint(Lower("email"), name="%(app_label)s_%(class)s_email_ci_unique"),
            models.UniqueConstraint(Lower("username"), name="%(app_label)s_%(class)s_username_ci_unique"),
        ]

    def save(self, *args, **kwargs):
        # Nome utente in forma Unicode normalizzata (NFKC) e email in minuscolo o NULL, comunque arrivino.
        self.username = self.normalize_username(self.username)
        self.email = normalize_email(self.email) or None
        # Salvataggio e righe del log scritte da post_save in una transazione sola (D39, L17).
        with transaction.atomic():
            super().save(*args, **kwargs)

    def __str__(self):
        return self.username


_describe_django_fields(AbstractUsernameUser)


class PasswordChangeRequired(models.Model):
    """The user entered with a temporary password given by the staff and must change it first.

    The password is not here: only its hash, on the user, as for every password. `created_at` is the
    moment of the temporary password, which expires after PASSWORD_RESET_TIMEOUT.
    """

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        verbose_name=_("user"),
        on_delete=models.CASCADE,
        related_name="fmc_password_change_required",
        db_comment="User who must change the password.",
    )
    created_at = models.DateTimeField(
        _("created at"), default=timezone.now, db_comment="When the staff gave the temporary password, which expires."
    )

    class Meta:
        db_table_comment = "Users with a temporary password, who must choose a new one first."
        verbose_name = _("password change required")
        verbose_name_plural = _("password changes required")

    def __str__(self):
        return f"PasswordChangeRequired #{self.pk}"


class TotpDevice(models.Model):
    """Authenticator app of a user (TOTP, RFC 6238): one per user, usable once confirmed."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        verbose_name=_("user"),
        on_delete=models.CASCADE,
        related_name="fmc_totp",
        db_comment="Owner of the app, one app per user.",
    )
    key = EncryptedTextField(_("secret key"), db_comment="Shared secret of the app, encrypted.")
    confirmed = models.BooleanField(
        _("confirmed"), default=False, db_comment="True once the user has typed a first valid code."
    )
    # Ultimo passo di 30 secondi accettato: lo stesso codice non vale due volte.
    last_t = models.BigIntegerField(
        _("last time step"), default=-1, db_comment="Last 30-second step accepted, so a code works only once."
    )
    created_at = models.DateTimeField(_("created at"), auto_now_add=True, db_comment="When the app was registered.")

    class Meta:
        db_table_comment = "Authenticator apps (TOTP) used as second factor."
        verbose_name = _("authenticator app")
        verbose_name_plural = _("authenticator apps")

    def __str__(self):
        return f"TotpDevice #{self.pk}"


class BackupCode(models.Model):
    """Single-use recovery code; only its SHA-256 is stored (the code has 60 random bits)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("user"),
        on_delete=models.CASCADE,
        related_name="fmc_backup_codes",
        db_comment="Owner of the code.",
    )
    code_hash = models.CharField(
        _("code hash"), max_length=64, unique=True, db_comment="SHA-256 of the code, never the code itself."
    )
    used_at = models.DateTimeField(
        _("used at"), null=True, blank=True, db_comment="When the code was used, empty if still valid."
    )
    created_at = models.DateTimeField(_("created at"), auto_now_add=True, db_comment="When the code was generated.")

    class Meta:
        db_table_comment = "Single-use recovery codes of the second factor."
        verbose_name = _("backup code")
        verbose_name_plural = _("backup codes")
        ordering = ["pk"]

    def __str__(self):
        return f"BackupCode #{self.pk}"


class WebAuthnCredential(models.Model):
    """Passkey of a user (WebAuthn): public key and signature counter, never a secret."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("user"),
        on_delete=models.CASCADE,
        related_name="fmc_passkeys",
        db_comment="Owner of the passkey.",
    )
    name = models.CharField(
        _("name"), max_length=100, blank=True, default="", db_comment="Name given by the user to recognise the device."
    )
    # Id e chiave pubblica in base64url: testo semplice, uguale su SQLite e PostgreSQL.
    credential_id = models.CharField(
        _("credential id"), max_length=1400, unique=True, db_comment="Identifier given by the device, in base64url."
    )
    public_key = models.TextField(_("public key"), db_comment="Public key that checks the signatures, in base64url.")
    sign_count = models.BigIntegerField(
        _("signature counter"), default=0, db_comment="Signature counter of the device, used to detect a cloned key."
    )
    transports = models.JSONField(
        _("transports"), default=list, blank=True, db_comment="Ways to reach the device, such as usb, nfc or internal."
    )
    created_at = models.DateTimeField(_("created at"), auto_now_add=True, db_comment="When the passkey was registered.")
    last_used_at = models.DateTimeField(
        _("last used at"), null=True, blank=True, db_comment="Last login with the passkey, empty if never used."
    )

    class Meta:
        db_table_comment = "Passkeys (WebAuthn) used as second factor."
        verbose_name = _("passkey")
        verbose_name_plural = _("passkeys")
        ordering = ["pk"]

    def __str__(self):
        return f"WebAuthnCredential #{self.pk}"
