"""Opaque PAN ids, so PANs stay out of URLs, note keys, links and logs (issue #30).

Each row in `pans` has a random `pan_id` (schema v3). The web API and the frontend name a PAN by
this id in query strings and paths; the PAN itself only travels in request and response bodies.
"""

from __future__ import annotations

import re
import sqlite3

PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")


def pan_ids(conn: sqlite3.Connection) -> dict[str, str]:
    """Map every PAN to its opaque id."""
    return {str(r["pan"]): str(r["pan_id"]) for r in conn.execute("SELECT pan, pan_id FROM pans")}


def pan_for_id(conn: sqlite3.Connection, pan_id: str) -> str | None:
    """Return the PAN for an opaque id, or None if there is no such id."""
    row = conn.execute("SELECT pan FROM pans WHERE pan_id = ?", (pan_id.strip(),)).fetchone()
    return str(row["pan"]) if row else None


def find_pan(conn: sqlite3.Connection, ref: str) -> tuple[str, str] | None:
    """Resolve a PAN (any case) or an opaque id to `(pan, pan_id)`; None if neither is known."""
    clean = ref.strip()
    if not clean:
        return None
    row = conn.execute(
        "SELECT pan, pan_id FROM pans WHERE pan = ? OR pan_id = ?", (clean.upper(), clean)
    ).fetchone()
    return (str(row["pan"]), str(row["pan_id"])) if row else None
