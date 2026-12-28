"""The active password validators as the frontend reads them (D23): `password_rules` of `GET config/`."""

from django.contrib.auth import password_validation

from fmc_django.common import validators

# Exact class, not isinstance: a subclass may check something else, so it only shows its own help text.
# {class: (rule, attribute with the number)}; the rule names are those of the checklist of @fmc/ui.
_RULES = {
    validators.MinimumLengthValidator: ("minlength", "min_length"),
    password_validation.MinimumLengthValidator: ("minlength", "min_length"),
    password_validation.UserAttributeSimilarityValidator: ("similarity", None),
    password_validation.CommonPasswordValidator: ("common", None),
    password_validation.NumericPasswordValidator: ("numeric", None),
    validators.UppercasePasswordValidator: ("uppercase", "min_count"),
    validators.LowercasePasswordValidator: ("lowercase", "min_count"),
    validators.NumericPasswordValidator: ("digit", "min_count"),
    validators.SpecialCharactersPasswordValidator: ("special", None),
}


def password_rules(active=None):
    """`[{rule, value?, text}]` of the active validators (or `active`), in order; `rule` is "text" when unknown."""
    if active is None:
        active = password_validation.get_default_password_validators()
    rules = []
    for validator in active:
        name, attribute = _RULES.get(type(validator), ("text", None))
        rule = {"rule": name, "text": str(validator.get_help_text())}
        if attribute:
            value = getattr(validator, attribute)
            # A count of one is what the name of the rule already says.
            if name == "minlength" or value != 1:
                rule["value"] = value
        rules.append(rule)
    return rules
