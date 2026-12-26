"""Plugin registry, transactional lifecycle, output routing, and Overview cards query."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import logging
import sqlite3
import time
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import partial
from pathlib import Path
from typing import Any, Literal

from chavanni.core.alerts import AlertInput, close_plugin_alerts, ingest_alerts
from chavanni.core.clock import today_ist
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.extensions.contract import PluginContractError, validate_plugin_output
from chavanni.core.extensions.manifest import (
    ManifestError,
    PluginManifest,
    build_permissions_summary,
    check_plugin_setting,
    parse_manifest_toml,
    parse_plugin_zip,
    validate_plugin_settings,
)
from chavanni.core.extensions.views import (
    SAMPLE_FIXTURE_DATE,
    build_plugin_views,
    build_sample_plugin_views,
)
from chavanni.core.extensions.wasm_runner import (
    DEFAULT_FUEL_LIMIT,
    DEFAULT_WALL_TIMEOUT_SECONDS,
    WASM_MAGIC,
    WasmSandboxError,
    run_wasm_plugin,
)
from chavanni.core.ledger.cache import ledger_fingerprint
from chavanni.core.log_redaction import redact_text
from chavanni.core.permissions import ensure_private_dir, open_private_lock_file
from chavanni.core.review_queue import enqueue_change_set
from chavanni.core.settings import get_app_settings

log = logging.getLogger(__name__)

BUNDLED_DIR = Path(__file__).with_name("bundled")
AUTO_PAUSE_FAILURE_THRESHOLD = 3
PLUGIN_LOCK_FILENAME = "run-plugins.lock"
PLUGIN_LOCK_WAIT_SECONDS = 30.0


class PluginError(RuntimeError):
    """Domain error for plugin registry / execution operations."""

    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class InstalledPlugin:
    manifest: PluginManifest
    source: Literal["bundled", "unverified"]
    wasm_bytes: bytes
    wasm_sha256: str
    installed_at: str | None = None


@dataclass(frozen=True, slots=True)
class PluginRunOutcome:
    plugin_id: str
    ok: bool
    skipped: bool = False
    skip_reason: str | None = None
    cards_count: int = 0
    alerts_count: int = 0
    proposals_count: int = 0
    duration_ms: int = 0
    fuel_consumed: int = 0
    error: str | None = None
    logs: tuple[str, ...] = ()
    paused: bool = False


def discover_bundled_plugins() -> dict[str, InstalledPlugin]:
    """Load bundled demo plugins packaged inside `chavanni.core.extensions.bundled`."""
    found: dict[str, InstalledPlugin] = {}
    if not BUNDLED_DIR.is_dir():
        return found
    for child in sorted(BUNDLED_DIR.iterdir()):
        if not child.is_dir():
            continue
        manifest_path = child / "manifest.toml"
        if not manifest_path.is_file():
            continue
        manifest = parse_manifest_toml(manifest_path.read_bytes())
        wasm_path = child / manifest.wasm_file
        if not wasm_path.is_file():
            continue
        wasm_bytes = wasm_path.read_bytes()
        found[manifest.id] = InstalledPlugin(
            manifest=manifest,
            source="bundled",
            wasm_bytes=wasm_bytes,
            wasm_sha256=hashlib.sha256(wasm_bytes).hexdigest(),
        )
    return found


def plugin_names(conn: sqlite3.Connection) -> dict[str, str]:
    """Name by id of every installed plugin, without checking each user plugin's module."""
    names = {p.manifest.id: p.manifest.name for p in discover_bundled_plugins().values()}
    for row in conn.execute("SELECT id, manifest_toml FROM user_plugins").fetchall():
        with contextlib.suppress(ManifestError):
            names[str(row["id"])] = parse_manifest_toml(str(row["manifest_toml"])).name
    return names


def list_installed_plugins(conn: sqlite3.Connection) -> list[InstalledPlugin]:
    """Return bundled + valid user-installed plugins (bundled IDs always take precedence)."""
    bundled = discover_bundled_plugins()
    plugins: dict[str, InstalledPlugin] = dict(bundled)
    rows = conn.execute(
        "SELECT id, manifest_toml, wasm_blob, wasm_sha256, installed_at FROM user_plugins ORDER BY installed_at ASC, id ASC"
    ).fetchall()
    for row in rows:
        pid = str(row["id"])
        if pid in bundled:
            # Bundled-ID precedence: never allow a user plugin to shadow a bundled plugin.
            continue
        try:
            manifest = parse_manifest_toml(str(row["manifest_toml"]))
        except ManifestError:
            continue
        if manifest.id != pid:
            continue
        wasm_blob = bytes(row["wasm_blob"])
        if not wasm_blob.startswith(WASM_MAGIC):
            continue
        plugins[pid] = InstalledPlugin(
            manifest=manifest,
            source="unverified",
            wasm_bytes=wasm_blob,
            wasm_sha256=hashlib.sha256(wasm_blob).hexdigest(),
            installed_at=str(row["installed_at"]),
        )
    # Stable order: bundled first (sorted by id), then user-installed.
    return sorted(plugins.values(), key=lambda p: (0 if p.source == "bundled" else 1, p.manifest.id))


def get_installed_plugin(conn: sqlite3.Connection, plugin_id: str) -> InstalledPlugin | None:
    for p in list_installed_plugins(conn):
        if p.manifest.id == plugin_id:
            return p
    return None


def _is_plugins_globally_enabled(conn: sqlite3.Connection) -> bool:
    prefs = get_app_settings(conn)
    return prefs.get("plugins_enabled", "true") == "true"


def _ensure_plugin_state_row(conn: sqlite3.Connection, plugin_id: str, now_iso: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM plugin_state WHERE plugin_id = ?", (plugin_id,)).fetchone()
    if row is not None:
        return row
    conn.execute(
        """
        INSERT INTO plugin_state (
            plugin_id, enabled, settings_json, settings_revision,
            consecutive_failures, last_logs_json, updated_at
        ) VALUES (?, 0, '{}', 1, 0, '[]', ?)
        """,
        (plugin_id, now_iso),
    )
    row = conn.execute("SELECT * FROM plugin_state WHERE plugin_id = ?", (plugin_id,)).fetchone()
    assert row is not None
    return row


def _alert_source(plugin_id: str) -> str:
    return f"plugin:{plugin_id}"


def _read_stored_settings(
    manifest: PluginManifest, raw_json: str | None
) -> tuple[dict[str, str | int | bool], list[str]]:
    """The saved settings, and the labels of those that this version of the plugin doesn't accept.

    An update can change a setting's limits. That setting gets its default; the others stay.
    """
    defaults = manifest.default_settings()
    try:
        parsed = json.loads(raw_json or "{}")
    except ValueError:
        parsed = {}
    saved = {k: v for k, v in parsed.items() if k in defaults} if isinstance(parsed, dict) else {}
    try:
        return validate_plugin_settings(manifest, saved), []
    except ManifestError:
        pass
    kept: dict[str, Any] = {}
    refused: list[str] = []
    for spec in manifest.settings:
        if spec.key not in saved:
            continue
        try:
            check_plugin_setting(spec, saved[spec.key])
        except ManifestError:
            refused.append(spec.label)
        else:
            kept[spec.key] = saved[spec.key]
    try:
        return validate_plugin_settings(manifest, kept), refused
    except ManifestError:
        # Each value is fine by itself, but not together, such as targets that don't add up to 100%.
        return defaults, [spec.label for spec in manifest.settings if spec.key in saved]


def _parse_stored_settings(manifest: PluginManifest, raw_json: str | None) -> dict[str, str | int | bool]:
    return _read_stored_settings(manifest, raw_json)[0]


def _parse_logs(raw_json: str | None) -> list[str]:
    if not raw_json:
        return []
    try:
        parsed = json.loads(raw_json)
        if isinstance(parsed, list):
            return [str(x) for x in parsed[:50]]
    except ValueError:
        pass
    return []


def plugin_summary_dict(
    plugin: InstalledPlugin,
    state: sqlite3.Row | None,
) -> dict[str, Any]:
    """Serialize one plugin + its runtime state for Settings → Extensions API."""
    enabled = bool(state["enabled"]) if state is not None else False
    paused_at = str(state["paused_at"]) if (state is not None and state["paused_at"]) else None
    pause_reason = (
        str(state["pause_reason"]) if (state is not None and state["pause_reason"]) else None
    )
    if not enabled:
        status: Literal["off", "active", "paused"] = "off"
    elif paused_at is not None:
        status = "paused"
    else:
        status = "active"

    settings_values, settings_reset = _read_stored_settings(
        plugin.manifest, str(state["settings_json"]) if state is not None else None
    )
    return {
        "id": plugin.manifest.id,
        "name": plugin.manifest.name,
        "version": plugin.manifest.version,
        "description": plugin.manifest.description,
        "author": plugin.manifest.author,
        "source": plugin.source,
        "enabled": enabled,
        "status": status,
        "permissions_summary": build_permissions_summary(plugin.manifest, source=plugin.source),
        "views": list(plugin.manifest.views),
        "outputs": list(plugin.manifest.outputs),
        "settings_schema": [spec.to_dict() for spec in plugin.manifest.settings],
        "settings_values": settings_values,
        "settings_reset": settings_reset,
        "last_run_at": str(state["last_run_at"]) if (state is not None and state["last_run_at"]) else None,
        "last_run_status": (
            str(state["last_run_status"]) if (state is not None and state["last_run_status"]) else None
        ),
        "last_run_duration_ms": (
            int(state["last_run_duration_ms"])
            if (state is not None and state["last_run_duration_ms"] is not None)
            else None
        ),
        "last_run_fuel": (
            int(state["last_run_fuel"])
            if (state is not None and state["last_run_fuel"] is not None)
            else None
        ),
        "consecutive_failures": int(state["consecutive_failures"]) if state is not None else 0,
        "paused_at": paused_at,
        "pause_reason": pause_reason,
        "last_error": str(state["last_error"]) if (state is not None and state["last_error"]) else None,
        "last_logs": _parse_logs(str(state["last_logs_json"]) if state is not None else None),
    }


def list_plugins_with_state(conn: sqlite3.Connection) -> dict[str, Any]:
    plugins = list_installed_plugins(conn)
    states = {
        str(r["plugin_id"]): r
        for r in conn.execute("SELECT * FROM plugin_state").fetchall()
    }
    return {
        "plugins_enabled": _is_plugins_globally_enabled(conn),
        "plugins": [plugin_summary_dict(p, states.get(p.manifest.id)) for p in plugins],
    }


@contextlib.contextmanager
def _acquire_plugin_lock(config: Config) -> Iterator[None]:
    """Hold the lock shared by web and scheduler, after waiting a while for a run that has it.

    Summary runs outdated plugins by itself, so a click on another page must not fail for that.
    """
    ensure_private_dir(config.locks_dir)
    lock_path = config.locks_dir / PLUGIN_LOCK_FILENAME
    fh = open_private_lock_file(lock_path, "w")
    try:
        deadline = time.monotonic() + PLUGIN_LOCK_WAIT_SECONDS
        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                if time.monotonic() >= deadline:
                    raise PluginError(
                        "Another plugin run is already in progress. Try again in a moment.",
                        status_code=409,
                    ) from exc
            time.sleep(0.1)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    finally:
        fh.close()


def preview_plugin_on_sample(
    conn: sqlite3.Connection,
    plugin_id: str,
    *,
    settings_override: Mapping[str, Any] | None = None,
    as_of: date = SAMPLE_FIXTURE_DATE,
) -> dict[str, Any]:
    """Run a plugin in the sandbox against deterministic sample data (zero DB writes or webhooks)."""
    plugin = get_installed_plugin(conn, plugin_id)
    if plugin is None:
        raise PluginError(f"Unknown plugin '{plugin_id}'.", status_code=404)

    state = conn.execute("SELECT settings_json FROM plugin_state WHERE plugin_id = ?", (plugin_id,)).fetchone()
    base_settings = _parse_stored_settings(
        plugin.manifest, str(state["settings_json"]) if state is not None else None
    )
    if settings_override is not None:
        merged_raw = dict(base_settings)
        merged_raw.update(settings_override)
        try:
            settings = validate_plugin_settings(plugin.manifest, merged_raw)
        except ManifestError as exc:
            raise PluginError(str(exc), status_code=400) from exc
    else:
        settings = base_settings

    views = build_sample_plugin_views(plugin.manifest.views, as_of=as_of)
    input_payload = {
        "schema_version": 1,
        "run_date": as_of.isoformat(),
        "settings": settings,
        "views": views,
    }
    try:
        exec_res = run_wasm_plugin(
            plugin_id=plugin.manifest.id,
            wasm_bytes=plugin.wasm_bytes,
            input_payload=input_payload,
            fuel_limit=DEFAULT_FUEL_LIMIT,
            wall_timeout_seconds=DEFAULT_WALL_TIMEOUT_SECONDS,
        )
        validated = validate_plugin_output(exec_res.output, manifest=plugin.manifest)
    except (WasmSandboxError, PluginContractError) as exc:
        # Preview failures NEVER increment consecutive_failures.
        printed = exc.stderr_excerpt if isinstance(exc, WasmSandboxError) else exec_res.stderr_excerpt
        raise PluginError(
            redact_text(str(exc)) + (f"\n\nIt printed:\n{printed}" if printed else ""),
            status_code=422,
        ) from exc

    return {
        "plugin_id": plugin.manifest.id,
        "run_date": as_of.isoformat(),
        "permissions_summary": build_permissions_summary(plugin.manifest, source=plugin.source),
        "cards": validated["cards"],
        "alerts": validated["alerts"],
        "proposals": validated["proposals"],
        "logs": validated["logs"],
        "duration_ms": exec_res.duration_ms,
        "fuel_consumed": exec_res.fuel_consumed,
    }


def _name_and_version(manifest_toml: str, plugin_id: str) -> str:
    try:
        manifest = parse_manifest_toml(manifest_toml)
    except ManifestError:
        return f"Plugin '{plugin_id}'"
    return f"{manifest.name} {manifest.version}"


def install_user_plugin_zip(
    conn: sqlite3.Connection,
    zip_bytes: bytes,
    *,
    replace: bool = False,
) -> dict[str, Any]:
    """Validate and store a user-uploaded .zip plugin (always starts OFF and Unverified).

    With `replace`, an installed plugin with the same id is updated and keeps its settings.
    """
    bundled_ids = set(discover_bundled_plugins().keys())
    try:
        parsed = parse_plugin_zip(zip_bytes, bundled_ids=bundled_ids)
    except ManifestError as exc:
        raise PluginError(str(exc), status_code=400) from exc

    now_iso = datetime.now(UTC).isoformat()
    with write_tx(conn):
        existing = conn.execute(
            "SELECT manifest_toml FROM user_plugins WHERE id = ?", (parsed.manifest.id,)
        ).fetchone()
        if existing is not None and not replace:
            raise PluginError(
                f"{_name_and_version(str(existing['manifest_toml']), parsed.manifest.id)} is already "
                f"installed. Replace it with {parsed.manifest.name} {parsed.manifest.version}? "
                "Its settings are kept, and it will be off until you turn it on.",
                status_code=409,
            )
        conn.execute(
            """
            INSERT OR REPLACE INTO user_plugins (id, manifest_toml, wasm_blob, wasm_sha256, installed_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                parsed.manifest.id,
                parsed.manifest_toml,
                parsed.wasm_bytes,
                parsed.wasm_sha256,
                now_iso,
            ),
        )
        conn.execute("DELETE FROM plugin_cards WHERE plugin_id = ?", (parsed.manifest.id,))
        if existing is None:
            conn.execute("DELETE FROM plugin_state WHERE plugin_id = ?", (parsed.manifest.id,))
        else:
            conn.execute(
                """
                UPDATE plugin_state
                SET enabled = 0, paused_at = NULL, pause_reason = NULL, consecutive_failures = 0,
                    last_run_at = NULL, last_run_status = NULL, last_run_duration_ms = NULL,
                    last_run_fuel = NULL, last_error = NULL, last_logs_json = '[]',
                    settings_revision = settings_revision + 1, input_version = NULL, updated_at = ?
                WHERE plugin_id = ?
                """,
                (now_iso, parsed.manifest.id),
            )
            close_plugin_alerts(conn, _alert_source(parsed.manifest.id), include_dismissed=False)
        state = _ensure_plugin_state_row(conn, parsed.manifest.id, now_iso)

    installed = InstalledPlugin(
        manifest=parsed.manifest,
        source="unverified",
        wasm_bytes=parsed.wasm_bytes,
        wasm_sha256=parsed.wasm_sha256,
        installed_at=now_iso,
    )
    return plugin_summary_dict(installed, state)


def uninstall_user_plugin(conn: sqlite3.Connection, plugin_id: str) -> None:
    """Remove a user-installed plugin, its state, and its cached cards, and close its alerts."""
    if plugin_id in discover_bundled_plugins():
        raise PluginError("Bundled plugins cannot be removed; turn them off instead.", status_code=400)
    with write_tx(conn):
        cur = conn.execute("DELETE FROM user_plugins WHERE id = ?", (plugin_id,))
        if cur.rowcount == 0:
            raise PluginError(f"Unknown user plugin '{plugin_id}'.", status_code=404)
        close_plugin_alerts(conn, _alert_source(plugin_id), include_dismissed=True)
        conn.execute("DELETE FROM plugin_cards WHERE plugin_id = ?", (plugin_id,))
        conn.execute("DELETE FROM plugin_state WHERE plugin_id = ?", (plugin_id,))


def set_plugins_global_enabled(conn: sqlite3.Connection, enabled: bool) -> bool:
    """Toggle the master `plugins_enabled` kill switch."""
    now_iso = datetime.now(UTC).isoformat()
    val = "true" if enabled else "false"
    with write_tx(conn):
        conn.execute(
            """
            INSERT INTO app_settings (key, value, updated_at) VALUES ('plugins_enabled', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (val, now_iso),
        )
        if not enabled:
            for row in conn.execute("SELECT plugin_id FROM plugin_state").fetchall():
                close_plugin_alerts(conn, _alert_source(str(row["plugin_id"])), include_dismissed=False)
            # Once they are on again, each runs when Summary is opened.
            conn.execute("UPDATE plugin_state SET input_version = NULL, updated_at = ?", (now_iso,))
    return enabled


def _execute_plugin_locked(
    conn: sqlite3.Connection,
    config: Config,
    plugin_id: str,
    *,
    as_of: date | None = None,
    resume_if_paused: bool = False,
) -> PluginRunOutcome:
    """Execute one plugin using the 6-step transactional sequence (caller holds plugin lock)."""
    run_date = as_of or today_ist()
    now_iso = datetime.now(UTC).isoformat()

    # Step 1-2: Check global kill switch, plugin existence, enabled/paused state, and snapshot metadata.
    if not _is_plugins_globally_enabled(conn):
        return PluginRunOutcome(
            plugin_id=plugin_id,
            ok=False,
            skipped=True,
            skip_reason="plugins_disabled",
        )

    plugin = get_installed_plugin(conn, plugin_id)
    if plugin is None:
        raise PluginError(f"Unknown plugin '{plugin_id}'.", status_code=404)

    state = conn.execute("SELECT * FROM plugin_state WHERE plugin_id = ?", (plugin_id,)).fetchone()
    if state is None or not bool(state["enabled"]):
        return PluginRunOutcome(
            plugin_id=plugin_id,
            ok=False,
            skipped=True,
            skip_reason="plugin_disabled",
        )
    if state["paused_at"] is not None:
        if not resume_if_paused:
            return PluginRunOutcome(
                plugin_id=plugin_id,
                ok=False,
                skipped=True,
                skip_reason="plugin_paused",
                paused=True,
            )
        with write_tx(conn):
            conn.execute(
                """
                UPDATE plugin_state
                SET paused_at = NULL, pause_reason = NULL, consecutive_failures = 0, updated_at = ?
                WHERE plugin_id = ?
                """,
                (now_iso, plugin_id),
            )
            state = conn.execute("SELECT * FROM plugin_state WHERE plugin_id = ?", (plugin_id,)).fetchone()
            assert state is not None

    expected_rev = int(state["settings_revision"])
    settings = _parse_stored_settings(plugin.manifest, str(state["settings_json"]))

    # Taken before the views are read: a change in between makes the result count as outdated.
    input_version = ledger_fingerprint(conn)

    # Step 3: Create consistent read snapshot and ensure no open write transaction during execution.
    views = build_plugin_views(conn, plugin.manifest.views, as_of=run_date)
    input_payload = {
        "schema_version": 1,
        "run_date": run_date.isoformat(),
        "settings": settings,
        "views": views,
    }

    # Step 4: Run isolated child process and validate output.
    exec_res = None
    validated: dict[str, Any] | None = None
    run_error: str | None = None
    duration_ms = 0
    fuel_consumed = 0
    stderr = ""
    try:
        exec_res = run_wasm_plugin(
            plugin_id=plugin.manifest.id,
            wasm_bytes=plugin.wasm_bytes,
            input_payload=input_payload,
            fuel_limit=DEFAULT_FUEL_LIMIT,
            wall_timeout_seconds=DEFAULT_WALL_TIMEOUT_SECONDS,
        )
        duration_ms = exec_res.duration_ms
        fuel_consumed = exec_res.fuel_consumed
        stderr = exec_res.stderr_excerpt
        validated = validate_plugin_output(exec_res.output, manifest=plugin.manifest)
    except WasmSandboxError as exc:
        duration_ms = exc.duration_ms
        fuel_consumed = exc.fuel_consumed
        stderr = exc.stderr_excerpt
        run_error = redact_text(str(exc))[:500]
    except PluginContractError as exc:
        run_error = redact_text(str(exc))[:500]

    save = partial(
        _save_plugin_run,
        conn,
        config,
        plugin,
        expected_rev=expected_rev,
        input_version=input_version,
        run_date=run_date,
        duration_ms=duration_ms,
        fuel_consumed=fuel_consumed,
        stderr=stderr,
    )
    try:
        return save(validated=validated, run_error=run_error)
    except (ValueError, OverflowError) as exc:
        # Inbox refused what the plugin sent, such as a retry_key it used before for another
        # proposal. Nothing of this run was saved; count it as a failed run.
        return save(validated=None, run_error=redact_text(str(exc))[:500])


def _save_plugin_run(
    conn: sqlite3.Connection,
    config: Config,
    plugin: InstalledPlugin,
    *,
    expected_rev: int,
    input_version: str,
    run_date: date,
    duration_ms: int,
    fuel_consumed: int,
    stderr: str,
    validated: dict[str, Any] | None,
    run_error: str | None,
) -> PluginRunOutcome:
    """Save one run's cards, alerts and proposals, or count it as failed, in one transaction."""
    plugin_id = plugin.manifest.id
    expected_sha = plugin.wasm_sha256
    finished_iso = datetime.now(UTC).isoformat()

    # Step 5-6: Short write_tx rechecking global kill switch, enabled, wasm_sha256, settings_revision.
    with write_tx(conn):
        if not _is_plugins_globally_enabled(conn):
            return PluginRunOutcome(
                plugin_id=plugin_id,
                ok=False,
                skipped=True,
                skip_reason="plugins_disabled",
                duration_ms=duration_ms,
                fuel_consumed=fuel_consumed,
            )
        current_plugin = get_installed_plugin(conn, plugin_id)
        fresh_state = conn.execute(
            "SELECT * FROM plugin_state WHERE plugin_id = ?", (plugin_id,)
        ).fetchone()
        if (
            current_plugin is None
            or current_plugin.wasm_sha256 != expected_sha
            or fresh_state is None
            or not bool(fresh_state["enabled"])
            or fresh_state["paused_at"] is not None
            or int(fresh_state["settings_revision"]) != expected_rev
        ):
            return PluginRunOutcome(
                plugin_id=plugin_id,
                ok=False,
                skipped=True,
                skip_reason="stale_state",
                duration_ms=duration_ms,
                fuel_consumed=fuel_consumed,
            )

        if run_error is not None or validated is None:
            failures = int(fresh_state["consecutive_failures"]) + 1
            paused_at = fresh_state["paused_at"]
            pause_reason = fresh_state["pause_reason"]
            now_paused = False
            if failures >= AUTO_PAUSE_FAILURE_THRESHOLD:
                paused_at = finished_iso
                pause_reason = (
                    f"Paused after {AUTO_PAUSE_FAILURE_THRESHOLD} consecutive failures: "
                    f"{(run_error or 'Execution failed')[:180]}"
                )
                now_paused = True
            conn.execute(
                """
                UPDATE plugin_state
                SET consecutive_failures = ?,
                    paused_at = ?,
                    pause_reason = ?,
                    last_run_at = ?,
                    last_run_status = 'error',
                    last_run_duration_ms = ?,
                    last_run_fuel = ?,
                    last_error = ?,
                    last_logs_json = ?,
                    input_version = ?,
                    updated_at = ?
                WHERE plugin_id = ?
                """,
                (
                    failures,
                    paused_at,
                    pause_reason,
                    finished_iso,
                    duration_ms,
                    fuel_consumed,
                    run_error or "Execution failed.",
                    # Kept out of the error, which other pages show: it can name holdings.
                    json.dumps(stderr.splitlines()[-50:], ensure_ascii=False),
                    input_version,
                    finished_iso,
                    plugin_id,
                ),
            )
            return PluginRunOutcome(
                plugin_id=plugin_id,
                ok=False,
                duration_ms=duration_ms,
                fuel_consumed=fuel_consumed,
                error=run_error,
                paused=now_paused,
            )

        # Success path: replace cards, route alerts & proposals, and reset failure counters atomically.
        cards = validated["cards"]
        alerts = validated["alerts"]
        proposals = validated["proposals"]
        logs = validated["logs"]

        conn.execute("DELETE FROM plugin_cards WHERE plugin_id = ?", (plugin_id,))
        for card in cards:
            conn.execute(
                """
                INSERT INTO plugin_cards (plugin_id, card_key, run_date, generated_at, card_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    plugin_id,
                    card["key"],
                    run_date.isoformat(),
                    finished_iso,
                    json.dumps(card, separators=(",", ":"), ensure_ascii=False),
                ),
            )

        alert_inputs = [
            AlertInput(
                source=_alert_source(plugin_id),
                dedup_key=f"plugin:{plugin_id}:{a['dedup_key']}",
                rule_id=None,
                severity=a["severity"],
                title=a["title"],
                body=a["body"],
                link=a.get("link_path"),
                figure_unknown=False,
            )
            for a in alerts
        ]
        # Unverified plugins are strictly Inbox-only in v1 (never enqueue external webhooks).
        ingest_alerts(conn, config, alert_inputs, deliver_webhook=(plugin.source == "bundled"))
        close_plugin_alerts(
            conn,
            _alert_source(plugin_id),
            still_true={item.dedup_key for item in alert_inputs},
            include_dismissed=True,
        )

        for prop in proposals:
            enqueue_change_set(
                conn,
                operations=prop["operations"],
                evidence=prop.get("evidence"),
                producer=f"plugin:{plugin_id}@{plugin.manifest.version}",
                producer_label=f"{plugin.manifest.name} (plugin)",
                retry_key=prop.get("retry_key"),
                title=prop["title"],
                allow_internal_ops=False,
            )

        conn.execute(
            """
            UPDATE plugin_state
            SET consecutive_failures = 0,
                paused_at = NULL,
                pause_reason = NULL,
                last_run_at = ?,
                last_run_status = 'ok',
                last_run_duration_ms = ?,
                last_run_fuel = ?,
                last_error = NULL,
                last_logs_json = ?,
                input_version = ?,
                updated_at = ?
            WHERE plugin_id = ?
            """,
            (
                finished_iso,
                duration_ms,
                fuel_consumed,
                json.dumps(logs, separators=(",", ":"), ensure_ascii=False),
                input_version,
                finished_iso,
                plugin_id,
            ),
        )

    return PluginRunOutcome(
        plugin_id=plugin_id,
        ok=True,
        cards_count=len(cards),
        alerts_count=len(alerts),
        proposals_count=len(proposals),
        duration_ms=duration_ms,
        fuel_consumed=fuel_consumed,
        logs=tuple(logs),
    )


def toggle_plugin(
    conn: sqlite3.Connection,
    config: Config,
    plugin_id: str,
    *,
    enabled: bool,
) -> tuple[dict[str, Any], PluginRunOutcome | None]:
    """Enable or disable one plugin. Enabling runs it immediately if plugins are globally enabled."""
    plugin = get_installed_plugin(conn, plugin_id)
    if plugin is None:
        raise PluginError(f"Unknown plugin '{plugin_id}'.", status_code=404)

    now_iso = datetime.now(UTC).isoformat()
    outcome: PluginRunOutcome | None = None

    with _acquire_plugin_lock(config):
        with write_tx(conn):
            state = _ensure_plugin_state_row(conn, plugin_id, now_iso)
            was_enabled = bool(state["enabled"])
            if enabled:
                if not was_enabled:
                    # Only reset pause/failure state when transitioning Off -> On; redundant
                    # enable requests must NOT reset consecutive_failures.
                    conn.execute(
                        """
                        UPDATE plugin_state
                        SET enabled = 1, paused_at = NULL, pause_reason = NULL,
                            consecutive_failures = 0, updated_at = ?
                        WHERE plugin_id = ?
                        """,
                        (now_iso, plugin_id),
                    )
            else:
                conn.execute(
                    "UPDATE plugin_state SET enabled = 0, updated_at = ? WHERE plugin_id = ?",
                    (now_iso, plugin_id),
                )
                conn.execute("DELETE FROM plugin_cards WHERE plugin_id = ?", (plugin_id,))
                close_plugin_alerts(conn, _alert_source(plugin_id), include_dismissed=False)

        if enabled and _is_plugins_globally_enabled(conn):
            fresh = conn.execute(
                "SELECT paused_at FROM plugin_state WHERE plugin_id = ?", (plugin_id,)
            ).fetchone()
            if fresh is not None and fresh["paused_at"] is None:
                outcome = _execute_plugin_locked(conn, config, plugin_id, resume_if_paused=False)

    final_state = conn.execute("SELECT * FROM plugin_state WHERE plugin_id = ?", (plugin_id,)).fetchone()
    return (plugin_summary_dict(plugin, final_state), outcome)


def update_plugin_settings(
    conn: sqlite3.Connection,
    config: Config,
    plugin_id: str,
    *,
    settings: Mapping[str, Any],
) -> tuple[dict[str, Any], PluginRunOutcome | None]:
    """Validate and save typed plugin settings; re-runs immediately if active and unpaused."""
    plugin = get_installed_plugin(conn, plugin_id)
    if plugin is None:
        raise PluginError(f"Unknown plugin '{plugin_id}'.", status_code=404)

    try:
        validated = validate_plugin_settings(plugin.manifest, settings)
    except ManifestError as exc:
        raise PluginError(str(exc), status_code=400) from exc

    now_iso = datetime.now(UTC).isoformat()
    outcome: PluginRunOutcome | None = None

    with _acquire_plugin_lock(config):
        with write_tx(conn):
            state = _ensure_plugin_state_row(conn, plugin_id, now_iso)
            conn.execute(
                """
                UPDATE plugin_state
                SET settings_json = ?,
                    settings_revision = settings_revision + 1,
                    updated_at = ?
                WHERE plugin_id = ?
                """,
                (json.dumps(validated, separators=(",", ":"), ensure_ascii=False), now_iso, plugin_id),
            )
            is_active = bool(state["enabled"]) and state["paused_at"] is None

        if is_active and _is_plugins_globally_enabled(conn):
            outcome = _execute_plugin_locked(conn, config, plugin_id, resume_if_paused=False)

    final_state = conn.execute("SELECT * FROM plugin_state WHERE plugin_id = ?", (plugin_id,)).fetchone()
    return (plugin_summary_dict(plugin, final_state), outcome)


def run_plugin_now(
    conn: sqlite3.Connection,
    config: Config,
    plugin_id: str,
) -> tuple[dict[str, Any], PluginRunOutcome]:
    """Run one enabled plugin immediately (resuming it if currently paused)."""
    if not _is_plugins_globally_enabled(conn):
        raise PluginError("Plugins are turned off globally in Settings → Extensions.", status_code=409)
    plugin = get_installed_plugin(conn, plugin_id)
    if plugin is None:
        raise PluginError(f"Unknown plugin '{plugin_id}'.", status_code=404)
    state = conn.execute("SELECT * FROM plugin_state WHERE plugin_id = ?", (plugin_id,)).fetchone()
    if state is None or not bool(state["enabled"]):
        raise PluginError("Enable this plugin before running it.", status_code=409)

    with _acquire_plugin_lock(config):
        outcome = _execute_plugin_locked(conn, config, plugin_id, resume_if_paused=True)

    final_state = conn.execute("SELECT * FROM plugin_state WHERE plugin_id = ?", (plugin_id,)).fetchone()
    return (plugin_summary_dict(plugin, final_state), outcome)


def run_all_enabled_plugins(
    config: Config,
    *,
    as_of: date | None = None,
    already_locked: bool = False,
    only_outdated: bool = False,
) -> dict[str, Any]:
    """Run every enabled, non-paused plugin one after another, or only the outdated ones."""
    lock_cm = contextlib.nullcontext() if already_locked else _acquire_plugin_lock(config)
    with lock_cm:
        conn = connect_rw(config.db_path)
        try:
            if not _is_plugins_globally_enabled(conn):
                return {"skipped": "plugins_disabled", "ran": 0, "ok": 0, "failed": 0}

            plugins = list_installed_plugins(conn)
            states = {
                str(r["plugin_id"]): r
                for r in conn.execute(
                    "SELECT * FROM plugin_state WHERE enabled = 1 AND paused_at IS NULL"
                ).fetchall()
            }
            eligible = [p for p in plugins if p.manifest.id in states]
            if only_outdated:
                outdated = outdated_plugin_ids(conn, ledger_fingerprint(conn))
                eligible = [p for p in eligible if p.manifest.id in outdated]
            if not eligible:
                return {"ran": 0, "ok": 0, "failed": 0}

            ran = 0
            ok_count = 0
            failed_count = 0
            paused_ids: list[str] = []
            for plugin in eligible:
                # Recheck global kill switch before every child.
                if not _is_plugins_globally_enabled(conn):
                    break
                try:
                    outcome = _execute_plugin_locked(
                        conn,
                        config,
                        plugin.manifest.id,
                        as_of=as_of,
                        resume_if_paused=False,
                    )
                except Exception:
                    # One plugin must not stop the ones after it.
                    log.warning("Plugin '%s' could not run.", plugin.manifest.id, exc_info=True)
                    ran += 1
                    failed_count += 1
                    continue
                if outcome.skipped:
                    continue
                ran += 1
                if outcome.ok:
                    ok_count += 1
                else:
                    failed_count += 1
                    if outcome.paused:
                        paused_ids.append(plugin.manifest.id)
            return {
                "ran": ran,
                "ok": ok_count,
                "failed": failed_count,
                "paused": paused_ids,
            }
        finally:
            conn.close()


def outdated_plugin_ids(conn: sqlite3.Connection, ledger_version: str) -> set[str]:
    """Plugins that are on and last ran on other data than the ledger has now."""
    if not _is_plugins_globally_enabled(conn):
        return set()
    rows = conn.execute(
        """
        SELECT plugin_id FROM plugin_state
        WHERE enabled = 1 AND paused_at IS NULL AND input_version IS NOT ?
        """,
        (ledger_version,),
    ).fetchall()
    ids = {str(r["plugin_id"]) for r in rows}
    return ids & {p.manifest.id for p in list_installed_plugins(conn)} if ids else ids


def plugins_version(conn: sqlite3.Connection) -> str:
    """Compact digest of plugin runtime state, cached cards, and global kill switch for polling."""
    h = hashlib.blake2b(digest_size=12)
    row = conn.execute(
        "SELECT value FROM app_settings WHERE key = 'plugins_enabled'"
    ).fetchone()
    h.update(str(row[0] if row is not None else "true").encode("utf-8"))
    h.update(b"\x1f")
    for r in conn.execute(
        """
        SELECT plugin_id, enabled, settings_revision, consecutive_failures,
               paused_at, pause_reason, last_run_at, last_run_status, updated_at
        FROM plugin_state
        ORDER BY plugin_id
        """
    ).fetchall():
        h.update(repr(tuple(r)).encode("utf-8", "backslashreplace"))
        h.update(b"\x1e")
    h.update(b"\x1f")
    for r in conn.execute(
        "SELECT id, plugin_id, card_key, run_date, generated_at FROM plugin_cards ORDER BY id"
    ).fetchall():
        h.update(repr(tuple(r)).encode("utf-8", "backslashreplace"))
        h.update(b"\x1e")
    return h.hexdigest()


def load_overview_plugin_cards(
    conn: sqlite3.Connection, *, outdated: Collection[str] = ()
) -> list[dict[str, Any]]:
    """Return active, non-paused plugin cards for household-scope Overview."""
    if not _is_plugins_globally_enabled(conn):
        return []
    plugins_by_id = {p.manifest.id: p for p in list_installed_plugins(conn)}
    rows = conn.execute(
        """
        SELECT c.plugin_id, c.card_key, c.run_date, c.generated_at, c.card_json,
               s.last_run_status, s.last_error, s.consecutive_failures
        FROM plugin_cards c
        JOIN plugin_state s ON s.plugin_id = c.plugin_id
        WHERE s.enabled = 1 AND s.paused_at IS NULL
        ORDER BY c.id ASC
        """
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        pid = str(row["plugin_id"])
        plugin = plugins_by_id.get(pid)
        if plugin is None:
            continue
        try:
            card = json.loads(str(row["card_json"]))
        except ValueError:
            continue
        out.append(
            {
                "plugin_id": pid,
                "plugin_name": plugin.manifest.name,
                "plugin_source": plugin.source,
                "card_key": str(row["card_key"]),
                "run_date": str(row["run_date"]),
                "generated_at": str(row["generated_at"]),
                "outdated": pid in outdated,
                "stale_refresh": str(row["last_run_status"] or "") == "error",
                "stale_error": (
                    str(row["last_error"])
                    if str(row["last_run_status"] or "") == "error" and row["last_error"]
                    else None
                ),
                "card": card,
            }
        )
    return out
