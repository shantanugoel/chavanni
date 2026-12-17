"""Persistent application settings and MCP Bearer token management."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from chavanni.core.db.connect import write_tx
from chavanni.core.feeds.lookups import PER_HOLDING_LOOKUPS_KEY
from chavanni.core.ledger.mutations import IGNORED_INSTRUMENTS_KEY
from chavanni.core.scheduler import SCHEDULED_JOBS, scheduler_setting_keys, validate_cron

DEFAULT_SETTINGS: dict[str, str] = {
    "mcp_http_enabled": "true",
    "staleness_cas_days": "35",
    "staleness_broker_days": "35",
    "staleness_nav_days": "3",
    "staleness_bhavcopy_days": "4",
    IGNORED_INSTRUMENTS_KEY: "[]",
    # When "false", feeds never send a request that names a held fund or ticker (mfapi.in per
    # scheme, Yahoo per ticker); only bulk files that are the same for everyone are downloaded.
    PER_HOLDING_LOOKUPS_KEY: "true",
}
for _spec in SCHEDULED_JOBS:
    _en_k, _cron_k = scheduler_setting_keys(_spec)
    DEFAULT_SETTINGS[_en_k] = _spec.default_enabled
    DEFAULT_SETTINGS[_cron_k] = _spec.default_cron

ALLOWED_SETTING_KEYS = frozenset(DEFAULT_SETTINGS.keys())


def _hash_mcp_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def get_app_settings(conn: sqlite3.Connection) -> dict[str, str]:
    """Return all application settings merged with defaults.

    Rows that are not settings (internal feed state such as known market holidays) are left out.
    """
    out = dict(DEFAULT_SETTINGS)
    rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
    for r in rows:
        key = str(r["key"])
        if key in ALLOWED_SETTING_KEYS:
            out[key] = str(r["value"])
    return out


def set_app_settings(conn: sqlite3.Connection, updates: Mapping[str, str]) -> dict[str, str]:
    """Validate and upsert application settings."""
    now = datetime.now(UTC).isoformat()
    with write_tx(conn):
        for k, v in updates.items():
            if k not in ALLOWED_SETTING_KEYS:
                raise ValueError(f"Unsupported setting key '{k}'.")
            clean = str(v).strip()
            if k == "mcp_http_enabled" or k.endswith("_enabled"):
                low = clean.lower()
                if low in ("1", "true", "yes", "on"):
                    clean = "true"
                elif low in ("0", "false", "no", "off"):
                    clean = "false"
                else:
                    raise ValueError(
                        f"Setting '{k}' must be boolean ('true' or 'false')."
                    )
            elif k.endswith("_cron"):
                clean = validate_cron(clean)
            elif k == IGNORED_INSTRUMENTS_KEY:
                try:
                    parsed_ign = json.loads(clean or "[]")
                except json.JSONDecodeError as exc:
                    raise ValueError("Setting 'ignored_instruments' must be a JSON array.") from exc
                if not isinstance(parsed_ign, list):
                    raise ValueError("Setting 'ignored_instruments' must be a JSON array.")
                clean = json.dumps(parsed_ign)
            else:
                days = int(clean)
                if days < 1 or days > 3650:
                    raise ValueError(f"Setting '{k}' must be between 1 and 3650 days.")
                clean = str(days)
            conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (k, clean, now),
            )
    return get_app_settings(conn)


def create_mcp_token(conn: sqlite3.Connection, label: str) -> tuple[int, str, str]:
    """Generate a Bearer token (`chv_...`), store only its SHA-256 hash, and return (id, prefix, raw_token)."""
    clean_label = label.strip() or "Remote AI Agent"
    raw = "chv_" + secrets.token_urlsafe(32)
    prefix = raw[:12]
    digest = _hash_mcp_token(raw)
    now = datetime.now(UTC).isoformat()
    with write_tx(conn):
        cur = conn.execute(
            """
            INSERT INTO mcp_tokens (label, token_prefix, token_hash, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (clean_label, prefix, digest, now),
        )
        tid = int(cur.lastrowid)
    return tid, prefix, raw


def check_mcp_token_ro(conn: sqlite3.Connection, raw_token: str) -> tuple[int, bool] | None:
    """Verify a Bearer token read-only and report whether last_used_at should be refreshed."""
    cleaned = raw_token.strip()
    if not cleaned:
        return None
    digest = _hash_mcp_token(cleaned)
    row = conn.execute(
        "SELECT id, revoked_at, last_used_at FROM mcp_tokens WHERE token_hash = ?",
        (digest,),
    ).fetchone()
    if row is None or row["revoked_at"] is not None:
        return None
    needs_touch = True
    if row["last_used_at"]:
        try:
            last_dt = datetime.fromisoformat(str(row["last_used_at"]))
            if (datetime.now(UTC) - last_dt) < timedelta(seconds=60):
                needs_touch = False
        except ValueError:
            needs_touch = True
    return int(row["id"]), needs_touch


def touch_mcp_token(conn: sqlite3.Connection, token_id: int) -> None:
    """Record token last_used_at timestamp."""
    now = datetime.now(UTC).isoformat()
    with write_tx(conn):
        conn.execute("UPDATE mcp_tokens SET last_used_at = ? WHERE id = ?", (now, token_id))


def verify_mcp_token(conn: sqlite3.Connection, raw_token: str) -> int | None:
    """Verify a Bearer token against non-revoked mcp_tokens rows and update last_used_at (throttled)."""
    res = check_mcp_token_ro(conn, raw_token)
    if res is None:
        return None
    tid, needs_touch = res
    if needs_touch:
        touch_mcp_token(conn, tid)
    return tid


def list_mcp_tokens(conn: sqlite3.Connection) -> list[dict]:
    """List stored MCP tokens (metadata only; never hashes or secrets)."""
    rows = conn.execute(
        """
        SELECT id, label, token_prefix, created_at, last_used_at, revoked_at
        FROM mcp_tokens
        ORDER BY id DESC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def revoke_mcp_token(conn: sqlite3.Connection, token_id: int) -> bool:
    """Revoke an MCP token by id."""
    now = datetime.now(UTC).isoformat()
    with write_tx(conn):
        cur = conn.execute(
            "UPDATE mcp_tokens SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
            (now, token_id),
        )
    return cur.rowcount > 0
