"""Opaque PAN ids, so PANs stay out of URLs, note keys, links and logs (issue #30).

Each row in `pans` has a random `pan_id`. The web API and the frontend name a PAN by this id in
query strings and paths; the PAN itself only travels in request and response bodies.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from typing import Any


def pan_ids(conn: sqlite3.Connection) -> dict[str, str]:
    """Map every PAN to its opaque id."""
    return {str(r["pan"]): str(r["pan_id"]) for r in conn.execute("SELECT pan, pan_id FROM pans")}


def pan_for_id(conn: sqlite3.Connection, pan_id: str) -> str | None:
    """Return the PAN for an opaque id, or None if there is no such id."""
    row = conn.execute("SELECT pan FROM pans WHERE pan_id = ?", (pan_id.strip(),)).fetchone()
    return str(row["pan"]) if row else None


def pans_for_ids(conn: sqlite3.Connection, pan_ids_seq: Sequence[str] | None) -> set[str] | None:
    """Map opaque `pan_id`s to uppercase PAN strings; None passes through as unrestricted."""
    if pan_ids_seq is None:
        return None
    if not pan_ids_seq:
        return set()
    marks = ",".join("?" for _ in pan_ids_seq)
    return {
        str(r["pan"]).strip().upper()
        for r in conn.execute(
            f"SELECT pan FROM pans WHERE pan_id IN ({marks})",
            tuple(pan_ids_seq),
        ).fetchall()
        if r["pan"]
    }


def pan_id_for(ledger: Any, pan: str | None) -> str | None:
    """Opaque `pan_id` for a PAN in a loaded Ledger, or None when absent."""
    if not pan:
        return None
    info = ledger.pans.get(pan)
    return info.pan_id if info and info.pan_id else None
