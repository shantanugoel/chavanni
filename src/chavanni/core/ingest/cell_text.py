"""What the text in one cell looks like. Kept out of `parsers`, which imports `file_guidance`."""

from __future__ import annotations

import re


def looks_like_number(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return False
    cleaned = re.sub(r"^[₹$]\s*", "", stripped).replace(",", "")
    if re.fullmatch(r"\(?[+-]?\d+(?:\.\d+)?\)?", cleaned):
        return True
    return bool(re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)%", stripped))
