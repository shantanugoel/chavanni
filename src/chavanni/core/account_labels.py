"""Account label formatting shared by the API, MCP, previews and logs.

A PRAN is a personal number like a PAN: it is masked wherever an account label is built,
keeping only its last four characters. Other account identities (demat numbers, folios) are
shown as stored.
"""

from __future__ import annotations

from chavanni.core.log_redaction import redact_text
from chavanni.core.secrets import mask_pran


def account_label(
    institution: str | None, external_id: str | None, kind: str | None = None
) -> str:
    """Display label for an account, masking an NPS account's PRAN."""
    ext = str(external_id or "")
    if kind == "nps":
        ext = mask_pran(ext)
    label = f"{institution or ''} · {ext}"
    return redact_text(label)
