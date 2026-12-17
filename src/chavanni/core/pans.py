"""Opaque PAN ids, so PANs stay out of URLs, note keys, links and logs (issue #30).

Each row in `pans` has a random `pan_id`. The web API and the frontend name a PAN by this id in
query strings and paths; the PAN itself only travels in request and response bodies.
"""

from __future__ import annotations

import sqlite3


def pan_ids(conn: sqlite3.Connection) -> dict[str, str]:
    """Map every PAN to its opaque id."""
    return {str(r["pan"]): str(r["pan_id"]) for r in conn.execute("SELECT pan, pan_id FROM pans")}


def pan_for_id(conn: sqlite3.Connection, pan_id: str) -> str | None:
    """Return the PAN for an opaque id, or None if there is no such id."""
    row = conn.execute("SELECT pan FROM pans WHERE pan_id = ?", (pan_id.strip(),)).fetchone()
    return str(row["pan"]) if row else None
