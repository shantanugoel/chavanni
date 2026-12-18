"""Persistent application settings and MCP Bearer token management."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from chavanni.core.backup_folders import try_mark_configured_folder
from chavanni.core.db.connect import write_tx
from chavanni.core.feeds.lookups import PER_HOLDING_LOOKUPS_KEY
from chavanni.core.ledger.mutations import IGNORED_INSTRUMENTS_KEY
from chavanni.core.scheduler import SCHEDULED_JOBS, scheduler_setting_keys, validate_cron

if TYPE_CHECKING:
    from chavanni.core.config import Config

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
    "backup_second_dir": "",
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


def normalize_setting_value(key: str, value: object) -> str:
    """Check and normalize one setting value; shared by saving and ledger export import."""
    if key not in ALLOWED_SETTING_KEYS:
        raise ValueError(f"Unsupported setting key '{key}'.")
    clean = str(value).strip()
    if key == "mcp_http_enabled" or key.endswith("_enabled"):
        low = clean.lower()
        if low in ("1", "true", "yes", "on"):
            return "true"
        if low in ("0", "false", "no", "off"):
            return "false"
        raise ValueError(f"Setting '{key}' must be boolean ('true' or 'false').")
    if key.endswith("_cron"):
        return validate_cron(clean)
    if key == IGNORED_INSTRUMENTS_KEY:
        try:
            parsed_ign = json.loads(clean or "[]")
        except json.JSONDecodeError as exc:
            raise ValueError("Setting 'ignored_instruments' must be a JSON array.") from exc
        if not isinstance(parsed_ign, list):
            raise ValueError("Setting 'ignored_instruments' must be a JSON array.")
        return json.dumps(parsed_ign)
    if key == "backup_second_dir":
        if not clean:
            return ""
        if "\x00" in clean or "\n" in clean or "\r" in clean:
            raise ValueError("The second backup folder must be a single folder path.")
        path = Path(clean).expanduser()
        if not path.is_absolute():
            raise ValueError("The second backup folder must be an absolute path.")
        return str(path)
    days = int(clean)
    if days < 1 or days > 3650:
        raise ValueError(f"Setting '{key}' must be between 1 and 3650 days.")
    return str(days)


def set_app_settings(
    conn: sqlite3.Connection,
    updates: Mapping[str, str],
    *,
    config: Config | None = None,
) -> dict[str, str]:
    """Validate and upsert application settings (and mark a newly configured backup folder)."""
    now = datetime.now(UTC).isoformat()
    normalized = {k: normalize_setting_value(k, v) for k, v in updates.items()}
    with write_tx(conn):
        for k, clean in normalized.items():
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
    if "backup_second_dir" in normalized:
        path_text = normalized["backup_second_dir"]
        if path_text:
            folder = Path(path_text)
            if folder.is_dir():
                try_mark_configured_folder(
                    folder, config.data_dir if config is not None else folder
                )
    return get_app_settings(conn)


class McpTokenCheck(NamedTuple):
    """A Bearer token that passed the checks (known, not revoked, not expired)."""

    token_id: int
    needs_touch: bool
    # Opaque `pans.pan_id` values the token may read; None means every PAN.
    allowed_pan_ids: tuple[str, ...] | None


def parse_allowed_pan_ids(raw: str | None) -> list[str] | None:
    """The stored JSON list of PAN ids. A damaged value fails closed: it allows no PAN at all."""
    if raw is None:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(x) for x in parsed]


# The longest an MCP token may be made to live, from the API and the CLI alike.
MCP_TOKEN_MAX_DAYS = 3650


def create_mcp_token(
    conn: sqlite3.Connection,
    label: str,
    *,
    expires_at: datetime | None = None,
    allowed_pan_ids: Sequence[str] | None = None,
) -> tuple[int, str, str]:
    """Generate a Bearer token (`chv_...`), store only its SHA-256 hash, and return (id, prefix, raw_token).

    `expires_at` (timezone-aware) makes the token stop working then. `allowed_pan_ids` limits it to
    those PANs (opaque `pan_id` values, which must exist); None means every PAN.
    """
    clean_label = label.strip() or "Remote AI Agent"
    allowed_json: str | None = None
    if allowed_pan_ids is not None:
        wanted = list(dict.fromkeys(str(p) for p in allowed_pan_ids))
        if not wanted:
            raise ValueError("A PAN limit must name at least one PAN; leave it out to allow all PANs.")
        known = {str(r["pan_id"]) for r in conn.execute("SELECT pan_id FROM pans")}
        unknown = [p for p in wanted if p not in known]
        if unknown:
            raise ValueError("Unknown PAN id in the token's PAN limit.")
        allowed_json = json.dumps(wanted)
    if expires_at is not None and expires_at.tzinfo is None:
        raise ValueError("expires_at must be timezone-aware.")
    raw = "chv_" + secrets.token_urlsafe(32)
    prefix = raw[:12]
    digest = _hash_mcp_token(raw)
    now = datetime.now(UTC).isoformat()
    with write_tx(conn):
        cur = conn.execute(
            """
            INSERT INTO mcp_tokens (label, token_prefix, token_hash, created_at, expires_at, allowed_pan_ids)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                clean_label,
                prefix,
                digest,
                now,
                expires_at.astimezone(UTC).isoformat() if expires_at is not None else None,
                allowed_json,
            ),
        )
        tid = int(cur.lastrowid)
    return tid, prefix, raw


def check_mcp_token_ro(conn: sqlite3.Connection, raw_token: str) -> McpTokenCheck | None:
    """Verify a Bearer token read-only and report whether last_used_at should be refreshed.

    Returns None for an unknown, revoked or expired token. Candidates are found by the token's
    visible prefix and their stored hashes are compared with `hmac.compare_digest`, so the
    comparison takes the same time whichever byte differs.
    """
    cleaned = raw_token.strip()
    if not cleaned:
        return None
    digest = _hash_mcp_token(cleaned)
    rows = conn.execute(
        """
        SELECT id, token_hash, revoked_at, last_used_at, expires_at, allowed_pan_ids
        FROM mcp_tokens WHERE token_prefix = ?
        """,
        (cleaned[:12],),
    ).fetchall()
    row = None
    for candidate in rows:
        if hmac.compare_digest(digest, str(candidate["token_hash"])):
            row = candidate
    if row is None or row["revoked_at"] is not None:
        return None
    if row["expires_at"] is not None and str(row["expires_at"]) <= datetime.now(UTC).isoformat():
        return None
    needs_touch = True
    if row["last_used_at"]:
        try:
            last_dt = datetime.fromisoformat(str(row["last_used_at"]))
            if (datetime.now(UTC) - last_dt) < timedelta(seconds=60):
                needs_touch = False
        except ValueError:
            needs_touch = True
    allowed = parse_allowed_pan_ids(row["allowed_pan_ids"])
    return McpTokenCheck(
        int(row["id"]), needs_touch, tuple(allowed) if allowed is not None else None
    )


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
    if res.needs_touch:
        touch_mcp_token(conn, res.token_id)
    return res.token_id


def list_mcp_tokens(conn: sqlite3.Connection) -> list[dict]:
    """List stored MCP tokens (metadata only; never hashes or secrets).

    `expires_at` None means "no expiry" and `allowed_pan_ids` None means "all PANs".
    """
    rows = conn.execute(
        """
        SELECT id, label, token_prefix, created_at, last_used_at, revoked_at, expires_at, allowed_pan_ids
        FROM mcp_tokens
        ORDER BY id DESC
        """
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["allowed_pan_ids"] = parse_allowed_pan_ids(d["allowed_pan_ids"])
        out.append(d)
    return out


def revoke_mcp_token(conn: sqlite3.Connection, token_id: int) -> bool:
    """Revoke an MCP token by id."""
    now = datetime.now(UTC).isoformat()
    with write_tx(conn):
        cur = conn.execute(
            "UPDATE mcp_tokens SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
            (now, token_id),
        )
    return cur.rowcount > 0
