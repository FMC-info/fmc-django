"""Metadata of the OPTIONS requests for the generic forms of the frontend.

`RelationalMetadata` is the `metadata_class` of the project's API; `PartialUpdateMetadata` is for the
views that only edit a record; `form_fields_info()` gives the same description without a request.
"""

from django.core.exceptions import PermissionDenied
from django.core.validators import FileExtensionValidator, MaxLengthValidator, MinLengthValidator
from django.db.models import NOT_PROVIDED
from rest_framework import exceptions, serializers
from rest_framework.fields import empty
from rest_framework.metadata import SimpleMetadata
from rest_framework.request import clone_request

from fmc_django.common.serializers import HoursMinutesField
from fmc_django.common.validators import AspectRatioValidator, FileTypeValidator, MaxUploadSizeValidator

# Chiavi dello `style` di un serializer field che arrivano nei metadati così come sono
STYLE_KEYS = ("input_type", "placeholder", "tooltip", "autocomplete", "width")
# Testo più lungo di una durata HH:MM accettata da HoursMinutesField (5 cifre per le ore)
DURATION_TEXT_MAX_LENGTH = len("99999:59")


class RelationalMetadata(SimpleMetadata):
    """
    Extend SimpleMetadata with, for the non-read-only fields:
    - the `choices` of relations (FK) too, which DRF omits → selects in the generic forms;
    - the default of the field as `initial`, to pre-populate the creation;
    - for file fields, `max_size` (bytes) and `accept`, read from the field validators, and
      `clearable: true` when the file can be removed (optional, `allow_null` and `style.clearable`);
    - `min_length` and `max_length` from the validators too (DRF gives them only for model
      CharFields);
    - `input_type`, `placeholder`, `tooltip`, `autocomplete` and `width` (e.g. `full`) from the
      field `style`;
    - `type` from the `metadata_type` attribute of a field that has its own form (`lines`,
      `opening_hours`), and `max_lines` / `max_line_length` when the field has them;
    - `form_groups` next to `actions`, from `Meta.form_groups` of the serializer: the sections of
      the form, in order, as `[{key, label, fields}]`. Absent when the serializer has none.
    """

    def determine_metadata(self, request, view):
        metadata = super().determine_metadata(request, view)
        # I gruppi del form stanno accanto a `actions`, e solo dove il serializer li dichiara: la
        # risposta degli altri form resta identica. Senza `actions` (nessun permesso) non si mostrano.
        if metadata.get("actions"):
            groups = self.form_groups(view)
            if groups:
                metadata["form_groups"] = groups
        return metadata

    @staticmethod
    def form_groups(view):
        """`[{"key", "label", "fields"}]` from `Meta.form_groups` of the serializer of the view, or []."""
        get_serializer = getattr(view, "get_serializer", None)
        if get_serializer is None:
            return []
        declared = getattr(getattr(get_serializer(), "Meta", None), "form_groups", None) or ()
        return [{"key": key, "label": str(label), "fields": list(fields)} for key, label, fields in declared]

    def get_field_info(self, field):
        field_info = super().get_field_info(field)

        # Campi con un tipo di form proprio (es. `lines`, `opening_hours`): lo dichiara il field.
        metadata_type = getattr(field, "metadata_type", None)
        if metadata_type:
            field_info["type"] = metadata_type
            for key in ("max_lines", "max_line_length"):
                if getattr(field, key, None):
                    field_info[key] = getattr(field, key)

        # Selezione multipla: FK multipla (ManyRelatedField) o MultipleChoiceField.
        related = None
        if isinstance(field, serializers.ManyRelatedField):
            related = field.child_relation
            field_info["multiple"] = True
        elif isinstance(field, serializers.MultipleChoiceField):
            field_info["multiple"] = True
        elif isinstance(field, serializers.RelatedField):
            related = field

        if (
            not field_info["read_only"]
            and "choices" not in field_info
            and related is not None
            and hasattr(related, "choices")
        ):
            field_info["choices"] = [
                {"value": value, "display_name": str(display_name)} for value, display_name in related.choices.items()
            ]

        if not field_info["read_only"]:
            initial = self._initial_value(field)
            if initial is not None:
                field_info["initial"] = initial
            # Nullabilità: il form generico può inviare null (svuotamento esplicito) sui
            # campi numerici nullable, es. il costo del contratto → torna al default.
            field_info["allow_null"] = getattr(field, "allow_null", False)

        if isinstance(field, serializers.FileField):
            field_info.update(self._file_limits(field))
            # «Rimuovi» solo per i file che il serializer dichiara removibili: facoltativo, con null
            # ammesso e `style.clearable`. La sola nullabilità non basta: una foto può avere null
            # nel modello senza che si voglia offrire il pulsante.
            style = getattr(field, "style", None) or {}
            if (
                not field_info["read_only"]
                and not getattr(field, "required", False)
                and field.allow_null
                and style.get("clearable") is True
            ):
                field_info["clearable"] = True

        # DRF passa min_length e max_length solo dai CharField del modello: per un TextField i
        # limiti restano validatori del campo, e il form non li saprebbe
        for key, kind in (("min_length", MinLengthValidator), ("max_length", MaxLengthValidator)):
            if key in field_info:
                continue
            for validator in getattr(field, "validators", []):
                if isinstance(validator, kind):
                    field_info[key] = validator.limit_value
                    break

        # Una durata HH:MM è un testo breve (al massimo `99999:59`): senza max_length il form
        # generico la mostrerebbe come area di testo su più righe.
        if isinstance(field, HoursMinutesField) and "max_length" not in field_info:
            field_info["max_length"] = DURATION_TEXT_MAX_LENGTH

        # Dallo style del field: tipo di input HTML (es. 'time') e testi del form (segnaposto,
        # tooltip, autocomplete). str() risolve le stringhe tradotte nella lingua della richiesta.
        style = getattr(field, "style", None) or {}
        for key in STYLE_KEYS:
            if style.get(key):
                field_info[key] = str(style[key])

        return field_info

    @staticmethod
    def _file_limits(field):
        # Il form legge peso massimo e formati da qui, mai scritti nel frontend.
        # Le immagini accettano image/* (il controllo vero lo fa Pillow nel serializer).
        limits = {}
        extensions = []
        for validator in field.validators:
            if isinstance(validator, MaxUploadSizeValidator):
                limits["max_size"] = validator.limit_bytes()
            elif isinstance(validator, AspectRatioValidator):
                limits["aspect_ratio"] = validator.ratio
            elif isinstance(validator, FileExtensionValidator) and validator.allowed_extensions:
                extensions.extend(validator.allowed_extensions)
            elif isinstance(validator, FileTypeValidator):
                extensions.extend(validator.extensions)
        if isinstance(field, serializers.ImageField):
            limits["accept"] = "image/*"
        elif extensions:
            limits["accept"] = ",".join(f".{ext}" for ext in dict.fromkeys(extensions))
        return limits

    @staticmethod
    def _initial_value(field):
        # 1) default dichiarato esplicitamente sul serializer field
        default = getattr(field, "default", empty)
        if default not in (empty, None) and not callable(default):
            return default
        # 2) default del campo modello sottostante (ModelSerializer)
        model = getattr(getattr(field.parent, "Meta", None), "model", None)
        if model is None:
            return None
        try:
            model_field = model._meta.get_field(field.source or field.field_name)
        except Exception:
            return None
        model_default = getattr(model_field, "default", NOT_PROVIDED)
        if model_default is NOT_PROVIDED or callable(model_default):
            return None
        return model_default


class PartialUpdateMetadata(RelationalMetadata):
    """
    For the views that only edit (PATCH) a record, with no PUT or POST: OPTIONS describes the
    serializer under `actions.PUT`, the key the generic forms read when they edit.
    """

    def determine_actions(self, request, view):
        # Come DRF: i campi si descrivono solo se chi chiede potrebbe fare PATCH.
        view.request = clone_request(request, "PATCH")
        try:
            view.check_permissions(view.request)
        except (exceptions.APIException, PermissionDenied):
            return None
        else:
            return {"PUT": self.get_serializer_info(view.get_serializer())}
        finally:
            view.request = request


def form_fields_info(serializer):
    """
    Fields of a form as OPTIONS would describe them (POST), without a request: for the commands
    that write a form into a file for the frontend build (e.g. the contact form). Only the
    writable fields; the texts come in the active language.
    """
    info = RelationalMetadata().get_serializer_info(serializer)
    return {name: field for name, field in info.items() if not field["read_only"]}
