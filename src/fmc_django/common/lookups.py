"""Lookup `ilike`: search with wildcards on text fields, the same on SQLite and PostgreSQL.

    Log.objects.filter(code__ilike="ACC*01I")     # ACCCL01I, ACCFT01I...
    Log.objects.filter(code__ilike="ACCCL0%I")    # exactly one character where the % is

Syntax of the pattern: `*` is any sequence of characters, also empty; `%` is exactly one character;
`_` is a plain underscore; everything else is literal. The pattern is anchored to the whole value
and does not tell upper from lower case. Consecutive asterisks count as one.

The SQL is `UPPER(column) LIKE UPPER(pattern) ESCAPE '\\'` on every database: the case is folded by
the database on both sides, never in Python. SQLite upper-cases only the ASCII letters, so there
`é` and `É` do not match; PostgreSQL folds all the letters it knows. SQLite also refuses a pattern of
more than 50,000 bytes (as for `icontains`), far over the length of a request line.

The value must be a plain text: an expression (`F()`, a subquery) is an error, because the pattern
is built from the text before the query is compiled.
"""

from django.core.exceptions import FieldError
from django.db import models
from django.db.models import Lookup


def has_wildcards(text) -> bool:
    """True when the text has a wildcard of `ilike` (`*` or `%`)."""
    return isinstance(text, str) and ("*" in text or "%" in text)


def like_pattern(text: str) -> str:
    """The text of `ilike` as a LIKE pattern with `\\` as escape character."""
    parts = []
    for char in text:
        if char == "*":
            # Asterischi di fila valgono come uno: meno lavoro per il database con lo stesso risultato.
            if not parts or parts[-1] != "%":
                parts.append("%")
        elif char == "%":
            parts.append("_")
        elif char in ("_", "\\"):
            parts.append("\\" + char)
        else:
            parts.append(char)
    return "".join(parts)


class ILike(Lookup):
    lookup_name = "ilike"

    def get_prep_lookup(self):
        if hasattr(self.rhs, "resolve_expression"):
            raise FieldError("The lookup 'ilike' takes a plain text, not an expression (F, Subquery...).")
        value = super().get_prep_lookup()
        if not isinstance(value, str):
            raise FieldError(f"The lookup 'ilike' takes a text, not {type(value).__name__}.")
        return like_pattern(value)

    def as_sql(self, compiler, connection):
        lhs, lhs_params = self.process_lhs(compiler, connection)
        rhs, rhs_params = self.process_rhs(compiler, connection)
        # `ESCAPE '\'` va bene anche su PostgreSQL (standard_conforming_strings acceso, il default).
        return f"UPPER({lhs}) LIKE UPPER({rhs}) ESCAPE '\\'", (*lhs_params, *rhs_params)


def install_ilike():
    """Register `ilike` on the text fields. Idempotent: every app of the package calls it from ready()."""
    for field_class in (models.CharField, models.TextField):
        if vars(field_class).get("class_lookups", {}).get(ILike.lookup_name) is not ILike:
            field_class.register_lookup(ILike)
