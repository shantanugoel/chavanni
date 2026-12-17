"""The `per_holding_lookups_enabled` setting (issue #30).

Most feeds download bulk files that are the same for every user (AMFI NAVAll, NSE bhavcopy, the
captn3m0 archives, NSE index lists), so the server learns nothing about what is held. Two backfills
ask about one holding at a time: mfapi.in per mutual-fund scheme code and Yahoo Finance per ticker.
With this setting off they are skipped (fund history then comes from the bulk archive only).
"""

from __future__ import annotations

import sqlite3

PER_HOLDING_LOOKUPS_KEY = "per_holding_lookups_enabled"


def per_holding_lookups_enabled(conn: sqlite3.Connection) -> bool:
    """True unless the user has turned per-holding lookups off (the default is on)."""
    row = conn.execute(
        "SELECT value FROM app_settings WHERE key = ?", (PER_HOLDING_LOOKUPS_KEY,)
    ).fetchone()
    if row is None:
        return True
    return str(row[0]).strip().lower() != "false"
