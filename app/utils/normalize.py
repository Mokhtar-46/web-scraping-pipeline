from __future__ import annotations

import re
from typing import Optional


MISSING_TOKENS = {"", "-", "–", "n/a", "na", "null"}
NBSP_CHARS = ["\u00a0", "\u202f", "\ufeff"]


def normalize_whitespace(value: Optional[str]) -> str:
    if value is None:
        return ""
    text = str(value)
    for ch in NBSP_CHARS:
        text = text.replace(ch, " ")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def to_float_maybe(value: Optional[str]) -> Optional[float]:
    """
    Convertit différentes représentations numériques (FR / EN) en float.
    """
    if value is None:
        return None

    text = normalize_whitespace(str(value)).replace("%", "").strip()
    lower = text.lower()
    if lower in MISSING_TOKENS:
        return None

    text = text.replace(" ", "")

    if "," in text and "." in text:
        if text.rfind(".") > text.rfind(","):
            text = text.replace(",", "")
        else:
            text = text.replace(".", "")
            text = text.replace(",", ".")
    elif "," in text:
        if text.count(",") > 1:
            text = text.replace(",", "")
        else:
            text = text.replace(",", ".")
    else:
        text = text.replace(",", "")

    if text.count(".") > 1:
        integer_part, _, decimal_part = text.rpartition(".")
        integer_part = integer_part.replace(".", "")
        text = f"{integer_part}.{decimal_part}"

    try:
        return float(text)
    except ValueError:
        return None
