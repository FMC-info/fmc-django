"""Gestione degli utenti da parte dello staff (AU06, AU13): basi del serializer e del viewset.

Il progetto monta un viewset che eredita `UserManageViewSetBase`, con il suo `queryset` e un serializer
che eredita `UserManageSerializerBase` e dice modello e campi (mai `password`):

    class UserSerializer(UserManageSerializerBase):
        class Meta(UserManageSerializerBase.Meta):
            model = CustomUser
            fields = ["id", "username", "email", "first_name", "is_active", "is_staff", "is_superuser", "last_login"]

Cosa fa la base:
- solo lo staff (`IsStaff`), con la gerarchia AU06 nel serializer e nelle azioni (403);
- creazione: nessuna password scelta dallo staff; l'utente riceve una password provvisoria, restituita una
  volta sola nella risposta (`temporary_password`, con `Cache-Control: no-store`), e deve cambiarla;
- disattivazione con `is_active: false` (mai sé stessi);
- eliminazione solo di chi non ha lasciato tracce (`has_traces`), altrimenti 409 `user_has_traces` che
  propone di disattivarlo;
- `reset-password`: password provvisoria (409 `confirm_required` per chi ha l'email, finché non arriva
  `confirm: true`; poi l'avviso a quell'email, senza la password, dal segnale `password_changed`);
- eliminazione e `reset-password` chiedono in `current_password` la password di chi agisce (400 sul campo),
  con il limite per utente del cambio password (`password_change`), che conta solo le password sbagliate;
- la modifica (PUT e PATCH) la chiede, con lo stesso limite, solo quando cambia l'email di un altro utente
  (messa, sostituita o tolta; le maiuscole non contano); a modifica fatta parte il segnale `email_changed`,
  con cui il progetto avvisa il vecchio indirizzo;
- `mfa-reset`: sblocco della doppia chiave.
Il log lo scrive il progetto: le modifiche dal suo tracciamento del modello, il reset e lo sblocco dai
segnali `temporary_password_issued` e `mfa_reset`, nella stessa transazione.
"""

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils.cache import add_never_cache_headers
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers, status
from rest_framework.decorators import action
from rest_framework.exceptions import APIException, PermissionDenied
from rest_framework.response import Response
from rest_framework.serializers import raise_errors_on_nested_writes
from rest_framework.utils import model_meta

from fmc_django.common.viewsets import ManageViewSet

from . import mfa, signals
from .hierarchy import can_grant_superuser, can_manage, is_self
from .login_field import login_field
from .models import BackupCode, PasswordChangeRequired, TotpDevice, WebAuthnCredential, normalize_email
from .passwords import issue_temporary_password, set_temporary_password
from .serializers import CurrentPasswordSerializer
from .throttling import PasswordChangeThrottle, WrongPasswordsOnlyMixin
from .views import email_context

# Righe che non sono tracce: doppia chiave e cambio obbligato si cancellano con l'utente.
PACKAGE_MODELS = (TotpDevice, BackupCode, WebAuthnCredential, PasswordChangeRequired)


def has_traces(user, ignore=()):
    """True when the user has left a trace: entered at least once, linked by a record, author of a log row.

    Every relation that points to the user model counts, hidden ones too (`related_name="+"`, such as the
    author of the log rows), except the tables of this package, the links to groups and permissions and
    the models in `ignore`. The rows written by the staff about the account have the staff as author and
    do not count.
    """
    if user.last_login is not None:
        return True
    ignored = {*PACKAGE_MODELS, *ignore}
    for relation in type(user)._meta.get_fields(include_hidden=True):
        if not (relation.auto_created and not relation.concrete and relation.is_relation):
            continue
        related = relation.related_model
        # Le tabelle intermedie create da Django (gruppi e permessi dell'utente) non sono tracce.
        if related in ignored or related._meta.auto_created:
            continue
        if related._base_manager.filter(**{relation.field.name: user}).exists():
            return True
    return False


class UserHasTraces(APIException):
    """409: the user cannot be deleted, only deactivated."""

    status_code = status.HTTP_409_CONFLICT
    default_detail = _("This user has already used the system and cannot be deleted: deactivate them instead.")
    default_code = "user_has_traces"

    def __init__(self):
        # Il codice anche nel corpo: il frontend propone la disattivazione invece della conferma.
        super().__init__({"detail": self.default_detail, "code": self.default_code})


class ConfirmSerializer(serializers.Serializer):
    confirm = serializers.BooleanField(default=False)


class UserManageSerializerBase(serializers.ModelSerializer):
    """Management of the users by the staff, with the hierarchy AU06. No `password` field.

    A violation answers 403 and not 400: it is not a wrong value, it is an action that who asks cannot do.
    The value that changes is compared, not the value sent: a form sending back every field as it was passes.
    """

    class Meta:
        read_only_fields = ["id", "last_login"]

    def validate_email(self, value):
        # Senza maiuscole (AU07): il vincolo del database è la garanzia, qui un 400 sul campo prima di arrivarci.
        model = self.Meta.model
        value = (value or "").strip().lower()
        if not value:
            return None if model._meta.get_field(model.get_email_field_name()).null else value
        taken = model._default_manager.filter(email__iexact=value)
        if self.instance is not None:
            taken = taken.exclude(pk=self.instance.pk)
        if taken.exists():
            raise serializers.ValidationError(_("A user with that email already exists."))
        return value

    def validate(self, attrs):
        actor = self.context["request"].user
        target = self.instance
        self._check_the_login(attrs, target)
        if target is not None and not can_manage(actor, target):
            raise PermissionDenied(_("Only a superuser can change a superuser."))
        if "is_superuser" in attrs and attrs["is_superuser"] != bool(target and target.is_superuser):
            if not can_grant_superuser(actor):
                raise PermissionDenied(_("Only a superuser can grant or remove the superuser status."))
        # Vale anche alla creazione: un account staff rubato non si crea altri accessi staff.
        if "is_staff" in attrs and attrs["is_staff"] != bool(target and target.is_staff):
            if not actor.is_superuser:
                raise PermissionDenied(_("Only a superuser can grant or remove the staff status."))
        if target is not None and is_self(actor, target):
            if attrs.get("is_active") is False:
                raise PermissionDenied(_("You cannot deactivate your own account."))
            if attrs.get("is_superuser") is False and target.is_superuser:
                raise PermissionDenied(_("You cannot remove your own superuser status. Ask another superuser."))
            self._refuse_own_credentials_change(attrs, target)
        return attrs

    def _check_the_login(self, attrs, target):
        """The username in NFKC form, as the model saves it, and unique without capitals (400, never IntegrityError)."""
        field = login_field()
        model = self.Meta.model
        if field not in attrs or field == model.get_email_field_name():
            return
        attrs[field] = model.normalize_username(attrs[field])
        # iexact come il vincolo Lower() del database: qui un 400 sul campo prima di arrivarci.
        taken = model._default_manager.filter(**{f"{field}__iexact": attrs[field]})
        if target is not None:
            taken = taken.exclude(pk=target.pk)
        if taken.exists():
            raise serializers.ValidationError({field: [_("A user with that username already exists.")]})

    def update(self, instance, validated_data):
        """Write only the fields of the body, the many-to-many with `.set()` as `ModelSerializer` does.

        Saving the whole row would write back the old value of a field another request changed meanwhile
        (a promotion to superuser, a deactivation) that this edit never meant to touch.
        """
        raise_errors_on_nested_writes("update", self, validated_data)
        relations = model_meta.get_field_info(instance).relations
        concrete = {field.name for field in instance._meta.concrete_fields}
        changed, many_to_many = [], []
        for name, value in validated_data.items():
            if name in relations and relations[name].to_many:
                many_to_many.append((name, value))
                continue
            setattr(instance, name, value)
            if name in concrete:
                changed.append(name)
        # Il modello normalizza nome ed email in memoria: con `update_fields` si scrivono solo quelli nel corpo.
        if changed:
            instance.save(update_fields=changed)
        for name, value in many_to_many:
            getattr(instance, name).set(value)
        return instance

    @staticmethod
    def _refuse_own_credentials_change(attrs, target):
        """On oneself login field and email do not change here: another staff member changes them.

        So a stolen staff session (without the password) cannot take over the access by changing them.
        """
        errors = {}
        field = login_field()
        if field in attrs and attrs[field] != getattr(target, field):
            errors[field] = [_("You cannot change your own access data here. Ask another staff member.")]
        if "email" in attrs and (attrs["email"] or "") != (getattr(target, "email", None) or ""):
            errors["email"] = [_("You cannot change your own access data here. Ask another staff member.")]
        if errors:
            raise serializers.ValidationError(errors)


def without_cache(response):
    """The answer carries a temporary password: no browser or proxy keeps it."""
    add_never_cache_headers(response)
    return response


class UserManageViewSetBase(WrongPasswordsOnlyMixin, ManageViewSet):
    """`users/` of the staff: list, read, create, change, deactivate, delete without traces, reset, unlock.

    The project sets `queryset` and `serializer_class`; `traces_ignore` lists its models whose rows do
    not count as traces (e.g. the preferences of the user, deleted with them).
    """

    traces_ignore = ()

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        # Utente e password provvisoria insieme (D39): senza password non resta un utente a metà.
        with transaction.atomic():
            self.perform_create(serializer)
            password = set_temporary_password(serializer.instance)
        data = {**serializer.data, "temporary_password": password}
        headers = self.get_success_headers(serializer.data)
        return without_cache(Response(data, status=status.HTTP_201_CREATED, headers=headers))

    def lock_object(self, target):
        """Lock the row of `target` by id, then read it again from the `get_queryset()` of the project.

        Call it inside `transaction.atomic()`, after `get_object()` (that keeps permissions and 404): 404 if
        the row has gone meanwhile or is no longer one of the users the project shows. The object returned
        keeps the annotations of the project queryset.
        """
        queryset = self.get_queryset()
        # Il blocco va sulla sola tabella utenti, per id: sul queryset del progetto PostgreSQL rifiuta
        # FOR UPDATE con GROUP BY (un conteggio) o con un join sul lato nullable.
        get_object_or_404(queryset.model._base_manager.using(queryset.db).select_for_update(), pk=target.pk)
        # Poi la lettura vera, senza blocco: filtri e annotazioni del progetto decidono cosa mostra.
        return get_object_or_404(queryset, pk=target.pk)

    def update(self, request, *args, **kwargs):
        """Edit of a user; a new email, that receives the recovery link, asks the password of who acts."""
        partial = kwargs.pop("partial", False)
        found = self.get_object()
        edit = self._update_locked(found, partial, confirmed=False)
        if edit is None:
            # D39: the slow hash runs with no lock held, then every check is made again on the locked row.
            self.ask_own_password(request)
            edit = self._update_locked(found, partial, confirmed=True)
        serializer, email_changed, old_email = edit
        locked = serializer.instance
        if getattr(locked, "_prefetched_objects_cache", None):
            # Come `UpdateModelMixin`: le relazioni lette prima della modifica non valgono più.
            locked._prefetched_objects_cache = {}
        if email_changed:
            # After the commit, as `password_changed`: a mail error does not undo the change.
            signals.email_changed.send_robust(
                type(self), user=locked, old_email=old_email, actor=request.user, **email_context(request)
            )
        return Response(serializer.data)

    def _update_locked(self, found, partial, *, confirmed):
        """Validate and write; None, with nothing written, when the email changes and it is not `confirmed`.

        Otherwise the serializer, whether the email changed and the one it replaced (None without one).
        """
        # Gerarchia, validazione e scrittura sulla stessa riga bloccata (D39): l'oggetto letto da
        # `get_object()` può essere già vecchio (una promozione a superuser nel frattempo) e non lo si usa.
        with transaction.atomic():
            locked = self.lock_object(found)
            serializer = self.get_serializer(locked, data=self.request.data, partial=partial)
            serializer.is_valid(raise_exception=True)
            field = type(locked).get_email_field_name()
            old_email = getattr(locked, field, None) or None
            new_email = serializer.validated_data.get(field, old_email)
            changes = normalize_email(new_email) != normalize_email(old_email)
            if changes and not confirmed:
                return None
            self.perform_update(serializer)
        return serializer, changes, old_email

    def ask_own_password(self, request):
        """`check_own_password` for an action that asks it only sometimes: the limit is taken here, not at the start."""
        throttle = PasswordChangeThrottle()
        # D22: `finalize_response` gives the slot back to a throttle of this list, unless the password was wrong.
        self._fmc_throttles = [*self.get_throttles(), throttle]
        if not throttle.allow_request(request, self):
            self.throttled(request, throttle.wait())
        self.check_own_password(request)

    def password_throttles(self):
        # D22: the actions that ask the password count its wrong guesses like the password change, per staff member.
        if self.action in ("destroy", "reset_password"):
            return [*super().password_throttles(), PasswordChangeThrottle()]
        return super().password_throttles()

    def check_own_password(self, request):
        """400 on `current_password` without the password of the staff who acts: a stolen session is not enough."""
        CurrentPasswordSerializer(data=request.data, context={"request": request}).is_valid(raise_exception=True)

    def destroy(self, request, *args, **kwargs):
        target = self.get_object()
        # Before the lock: the hash of the password is slow and must not keep the row of the user locked (D39).
        self.check_own_password(request)
        # Controlli e cancellazione sulla riga bloccata (D39): senza, lo staff eliminerebbe un utente
        # promosso a superuser dopo la lettura, e un accesso a metà strada lascerebbe una traccia orfana.
        with transaction.atomic():
            locked = self.lock_object(target)
            if is_self(request.user, locked):
                raise PermissionDenied(_("You cannot delete your own account."))
            if not can_manage(request.user, locked):
                raise PermissionDenied(_("Only a superuser can delete a superuser."))
            if has_traces(locked, ignore=self.traces_ignore):
                raise UserHasTraces()
            self.perform_destroy(locked)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["post"], url_path="reset-password")
    def reset_password(self, request, *args, **kwargs):
        """Temporary password, shown once: 409 `confirm_required` for a user with an email without `confirm`."""
        found = self.get_object()
        self.check_own_password(request)
        body = ConfirmSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        # Come `mfa_reset`: riga bloccata dal queryset del progetto (404 se è sparita o non è più fra quelli che
        # mostra), password e riga del log nella stessa transazione.
        with transaction.atomic():
            target = self.lock_object(found)
            password = issue_temporary_password(
                request.user, target, confirmed=body.validated_data["confirm"], request=request
            )
        # After the commit, as the other password changes: a mail error does not undo the reset.
        if getattr(target, type(target).get_email_field_name(), None):
            signals.password_changed.send_robust(type(self), user=target, by_staff=True, **email_context(request))
        return without_cache(Response({"temporary_password": password}))

    @action(detail=True, methods=["post"], url_path="mfa-reset")
    def mfa_reset(self, request, *args, **kwargs):
        """Staff unlock (AU02): remove app, passkeys and backup codes of a user who lost them."""
        found = self.get_object()
        # Gerarchia sulla riga bloccata (D39), poi sblocco e riga del log insieme (L01): se il log
        # fallisce, i metodi restano; un utente promosso nel frattempo non si sblocca.
        with transaction.atomic():
            target = self.lock_object(found)
            if not can_manage(request.user, target):
                raise PermissionDenied(_("Only a superuser can change a superuser."))
            if is_self(request.user, target):
                raise PermissionDenied(_("You cannot reset your own second factor."))
            removed = mfa.remove_all(target)
            signals.mfa_reset.send(type(self), request=request, actor=request.user, user=target, removed=removed)
        return Response(status=status.HTTP_204_NO_CONTENT)
