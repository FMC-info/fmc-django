"""Text helpers without a domain."""

import unicodedata


def fold_text(value) -> str:
    """Comparison key: no accents, no difference between upper and lower case, runs of spaces
    collapsed. Only for comparing: the text that is saved stays as it was written."""
    decomposed = unicodedata.normalize("NFKD", " ".join(str(value or "").split()))
    return "".join(char for char in decomposed if not unicodedata.combining(char)).casefold()
