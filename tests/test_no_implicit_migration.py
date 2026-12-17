"""Issue #77: no implicit schema upgrades, confirmation for explicit upgrades, empty env error."""

from __future__ import annotations

import hashlib
import re
import sqlite3
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from chavanni.cli import main as cli_main
from chavanni.core.config import Config
from chavanni.core.db import migrate as migrate_mod
from chavanni.core.db.connect import connect_ro, read_only_uri, run_read_only
from chavanni.core.db.migrate import MIGRATIONS_DIR, inspect_database, migrate
from chavanni.core.secrets import list_secret_names
from chavanni.core.settings import list_mcp_tokens


def _make_v4_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), isolation_level=None)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        for name in (
            "001_initial.sql",
            "002_settings_and_mcp_tokens.sql",
            "003_pan_ids.sql",
            "004_sessions_and_token_scopes.sql",
        ):
            conn.executescript((MIGRATIONS_DIR / name).read_text(encoding="utf-8"))
        conn.execute("PRAGMA user_version = 4")
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) "
            "VALUES ('ABCDE1234F', 'Old Schema', 1, '2025-01-01')"
        )
    finally:
        conn.close()


def _version(db_path: Path) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def _env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    data = tmp_path / "data"
    cfg = tmp_path / "cfg"
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(data))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(cfg))
    return data, cfg


class _Stdin:
    def __init__(self, tty: bool) -> None:
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty

    def readline(self, *_args: object) -> str:
        return ""


def _pre_migration_files(data: Path) -> list[Path]:
    d = data / "backups" / "pre-migration"
    return sorted(d.glob("*.db")) if d.exists() else []


def _tree_state(root: Path) -> tuple[object, ...]:
    """Full recursive listing plus mode and SHA-256 of every file; detects missing vs empty."""
    if not root.exists() and not root.is_symlink():
        return ("missing",)
    if root.is_symlink() or not root.is_dir():
        return ("not-dir", root.name)
    entries: list[tuple[object, ...]] = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        st = path.lstat()
        mode = stat.S_IMODE(st.st_mode)
        if path.is_symlink():
            entries.append((rel, "link", mode, path.readlink().as_posix()))
        elif path.is_dir():
            entries.append((rel, "dir", mode))
        elif path.is_file():
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            entries.append((rel, "file", mode, st.st_size, digest))
        else:
            entries.append((rel, "other", mode))
    return ("dir", stat.S_IMODE(root.stat().st_mode), tuple(entries))


def _folder_state(data: Path, cfg: Path) -> tuple[tuple[object, ...], tuple[object, ...]]:
    return _tree_state(data), _tree_state(cfg)


@pytest.mark.parametrize(
    ("command", "args"),
    [
        (["pans"], "pans"),
        (["seed-demo"], "seed-demo"),
        (["secret", "list"], "secret list"),
        (["secret", "set", "cas_password_test"], "secret set"),
        (["auth", "bootstrap"], "auth bootstrap"),
        (["auth", "create-session"], "auth create-session"),
        (["mcp-token", "list"], "mcp-token list"),
        (["mcp-token", "create"], "mcp-token create"),
        (["mcp-token", "revoke", "1"], "mcp-token revoke"),
        (["run", "backup"], "run backup"),
        (["run", "sync-nav"], "run sync-nav"),
    ],
)
def test_non_service_commands_refuse_an_older_database_without_touching_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
    args: str,
) -> None:
    data, cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _make_v4_db(db)
    before_bytes = db.read_bytes()
    before = _folder_state(data, cfg)

    with pytest.raises(SystemExit) as exc:
        cli_main.main(command)
    assert exc.value.code != 0, args
    err = capsys.readouterr().err
    assert "chavanni migrate" in err, (args, err)
    assert _folder_state(data, cfg) == before, args
    assert db.read_bytes() == before_bytes, args
    assert _version(db) == 4, args
    assert _pre_migration_files(data) == [], args
    assert not (data / "locks" / "database.lock").exists(), args


@pytest.mark.parametrize("extra", [[], ["--commit"]])
def test_import_refuses_an_older_database_without_touching_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    extra: list[str],
) -> None:
    data, cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _make_v4_db(db)
    before_bytes = db.read_bytes()
    before = _folder_state(data, cfg)
    statement = tmp_path / "statement.csv"
    statement.write_bytes(
        b"symbol,isin,trade_date,exchange,trade_type,quantity,price,trade_id\n"
        b"TCS,INE467B01029,2026-10-05,NSE,buy,5,4100.00,Z99\n"
    )

    with pytest.raises(SystemExit) as exc:
        cli_main.main(["import", str(statement), *extra])
    assert exc.value.code != 0
    assert "chavanni migrate" in capsys.readouterr().err
    assert _folder_state(data, cfg) == before
    assert db.read_bytes() == before_bytes
    assert _version(db) == 4
    assert _pre_migration_files(data) == []
    assert not (data / "locks" / "database.lock").exists()


@pytest.mark.parametrize("var", ["CHAVANNI_DATA_DIR", "CHAVANNI_CONFIG_DIR"])
@pytest.mark.parametrize("value", ["", "   \t\n"])
def test_empty_dir_environment_variable_is_an_error_not_a_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    var: str,
    value: str,
) -> None:
    # Even if the fallback were used by a bug, it can only point at this temporary home.
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv(var, value)

    with pytest.raises(Exception, match=var):
        Config.load()

    with pytest.raises(SystemExit) as exc:
        cli_main.main(["migrate"])
    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert var in err and "empty" in err.lower()
    assert not (home / ".local" / "share" / "chavanni").exists()
    assert not (home / ".config" / "chavanni").exists()


def test_migrate_non_tty_without_yes_refuses_and_leaves_database_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data, cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _make_v4_db(db)
    before_bytes = db.read_bytes()
    before = _folder_state(data, cfg)
    monkeypatch.setattr(sys, "stdin", _Stdin(tty=False))

    with pytest.raises(SystemExit) as exc:
        cli_main.main(["migrate"])
    assert exc.value.code != 0
    captured = capsys.readouterr()
    assert "--yes" in captured.err
    assert "Refusing to upgrade" in captured.err
    assert "Nothing was changed" in captured.err
    # Do not announce an upgrade or backup path when the command is going to refuse.
    assert "upgrading" not in captured.out.lower()
    assert "backup" not in captured.out.lower()
    assert _folder_state(data, cfg) == before
    assert db.read_bytes() == before_bytes
    assert _version(db) == 4
    assert _pre_migration_files(data) == []


def test_migrate_interactive_prompts_shows_versions_and_backup_and_can_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data, cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _make_v4_db(db)
    before_bytes = db.read_bytes()
    before = _folder_state(data, cfg)
    monkeypatch.setattr(sys, "stdin", _Stdin(tty=True))
    answers = iter(["n"])
    prompts: list[str] = []

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", fake_input)

    with pytest.raises(SystemExit) as exc:
        cli_main.main(["migrate"])
    assert exc.value.code != 0
    assert prompts, "migrate did not ask for confirmation on a TTY"
    combined = capsys.readouterr()
    text = combined.out + combined.err
    assert "4" in text and "5" in text
    assert "pre-migration backup" in text.lower()
    assert not re.search(r"chavanni-v4-to-v5-[^\s]+\.db", text)
    assert _folder_state(data, cfg) == before
    assert db.read_bytes() == before_bytes
    assert _version(db) == 4
    assert _pre_migration_files(data) == []


def test_migrate_interactive_yes_upgrades_and_prints_backup_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data, _cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _make_v4_db(db)
    monkeypatch.setattr(sys, "stdin", _Stdin(tty=True))
    prompts: list[str] = []

    def fake_input(prompt: str = "") -> str:
        prompts.append(prompt)
        return "y"

    monkeypatch.setattr("builtins.input", fake_input)

    cli_main.main(["migrate"])
    assert prompts
    out = capsys.readouterr().out
    assert "4" in out and "5" in out
    match = re.search(r"(/\S*chavanni-v4-to-v5-[^\s]+\.db)", out)
    assert match, out
    backup = Path(match.group(1))
    assert backup.is_file()
    assert _version(db) == 5
    assert _version(backup) == 4


def test_migrate_yes_skips_prompt_when_not_a_tty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data, _cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _make_v4_db(db)
    monkeypatch.setattr(sys, "stdin", _Stdin(tty=False))

    def fail_input(_prompt: str = "") -> str:
        raise AssertionError("--yes must not prompt")

    monkeypatch.setattr("builtins.input", fail_input)
    cli_main.main(["migrate", "--yes"])
    out = capsys.readouterr().out
    assert re.search(r"chavanni-v4-to-v5-[^\s]+\.db", out)
    assert _version(db) == 5
    assert len(_pre_migration_files(data)) == 1
    assert _version(_pre_migration_files(data)[0]) == 4


def test_migrate_fresh_empty_folder_needs_no_prompt_or_yes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data, _cfg = _env(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "stdin", _Stdin(tty=False))

    def fail_input(_prompt: str = "") -> str:
        raise AssertionError("a fresh database must not prompt")

    monkeypatch.setattr("builtins.input", fail_input)
    cli_main.main(["migrate"])
    assert _version(data / "chavanni.db") == 5
    assert _pre_migration_files(data) == []


def test_seed_demo_creates_a_brand_new_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data, _cfg = _env(tmp_path, monkeypatch)
    cli_main.main(["seed-demo"])
    db = data / "chavanni.db"
    assert _version(db) == 5
    assert _pre_migration_files(data) == []
    conn = sqlite3.connect(str(db))
    try:
        assert conn.execute("SELECT count(*) FROM ledger_events").fetchone()[0] > 0
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("command", "patch_target"),
    [
        (["web"], "uvicorn.run"),
        (["scheduler"], "run_scheduler_loop"),
        (["mcp", "--http"], "run_mcp_http"),
        (["mcp"], "run_mcp_stdio"),
    ],
)
def test_services_still_upgrade_on_start_without_a_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: list[str],
    patch_target: str,
) -> None:
    data, _cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _make_v4_db(db)
    monkeypatch.setattr(sys, "stdin", _Stdin(tty=False))

    def fail_input(_prompt: str = "") -> str:
        raise AssertionError("services must not prompt")

    monkeypatch.setattr("builtins.input", fail_input)
    if patch_target == "uvicorn.run":
        monkeypatch.setattr(cli_main.uvicorn, "run", lambda *a, **k: None)
    else:
        monkeypatch.setattr(cli_main, patch_target, lambda *a, **k: None)

    cli_main.main(command)
    assert _version(db) == 5
    backups = _pre_migration_files(data)
    assert len(backups) == 1
    assert _version(backups[0]) == 4


def test_pans_on_a_current_database_leaves_a_clean_folder_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data, cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    migrate(db)
    assert sorted(p.name for p in data.iterdir()) == ["chavanni.db"]
    before = _folder_state(data, cfg)

    cli_main.main(["pans"])
    assert "No PANs yet" in capsys.readouterr().out
    assert _folder_state(data, cfg) == before


@pytest.mark.parametrize(
    ("command", "tty"),
    [
        (["pans"], False),
        (["secret", "list"], False),
        (["mcp-token", "list"], False),
        (["migrate"], False),
    ],
)
def test_refused_commands_work_cleanly_in_a_read_only_data_folder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
    tty: bool,
) -> None:
    data, cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _make_v4_db(db)
    monkeypatch.setattr(sys, "stdin", _Stdin(tty=tty))
    data.chmod(0o500)
    try:
        before = _folder_state(data, cfg)
        with pytest.raises(SystemExit) as exc:
            cli_main.main(command)
        assert exc.value.code != 0
        captured = capsys.readouterr()
        text = captured.out + captured.err
        assert "Traceback" not in text
        assert "chavanni migrate" in text
        assert "readonly" not in text.lower()
        assert _folder_state(data, cfg) == before
    finally:
        data.chmod(0o700)


@pytest.mark.parametrize("kind", ["newer", "corrupt"])
def test_migrate_refuses_newer_or_corrupt_database_without_creating_a_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    kind: str,
) -> None:
    data, cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    if kind == "newer":
        migrate(db)
        conn = sqlite3.connect(str(db))
        try:
            conn.execute("PRAGMA user_version = 6")
            conn.commit()
        finally:
            conn.close()
    else:
        data.mkdir(parents=True)
        db.write_bytes(b"this is not a sqlite database\n")
    before = _folder_state(data, cfg)
    monkeypatch.setattr(sys, "stdin", _Stdin(tty=False))

    with pytest.raises(SystemExit) as exc:
        cli_main.main(["migrate"])
    assert exc.value.code != 0
    captured = capsys.readouterr()
    assert "Error:" in captured.err
    assert "Traceback" not in captured.out + captured.err
    assert _folder_state(data, cfg) == before
    assert not (data / "locks" / "database.lock").exists()


def test_migrate_ctrl_c_at_prompt_cancels_cleanly_without_changing_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data, cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _make_v4_db(db)
    before_bytes = db.read_bytes()
    before = _folder_state(data, cfg)
    monkeypatch.setattr(sys, "stdin", _Stdin(tty=True))

    def interrupt(_prompt: str = "") -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", interrupt)

    with pytest.raises(SystemExit) as exc:
        cli_main.main(["migrate"])
    assert exc.value.code != 0
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert "Traceback" not in text
    assert "cancel" in captured.err.lower()
    assert "Nothing was changed" in captured.err
    assert _folder_state(data, cfg) == before
    assert db.read_bytes() == before_bytes
    assert _version(db) == 4


def test_migrate_prints_the_pre_migration_backup_path_actually_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data, _cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _make_v4_db(db)
    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()
    broken = mig_dir / "005_session_ids_never_reused.sql"
    broken.write_text(
        "CREATE TABLE half_applied (id INTEGER PRIMARY KEY);\n"
        "INSERT INTO no_such_table (x) VALUES (1);\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(migrate_mod, "MIGRATIONS_DIR", mig_dir)
    monkeypatch.setattr(sys, "stdin", _Stdin(tty=False))

    with pytest.raises(SystemExit) as exc:
        cli_main.main(["migrate", "--yes"])
    assert exc.value.code != 0
    failed = capsys.readouterr()
    match = re.search(r"(/\S*chavanni-v4-to-v5-[^\s]+\.db)", failed.out + failed.err)
    assert match, failed.out + failed.err
    first_backup = Path(match.group(1))
    assert first_backup.is_file()
    assert _version(db) == 4

    broken.write_text(
        (MIGRATIONS_DIR / "005_session_ids_never_reused.sql").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    cli_main.main(["migrate", "--yes"])
    out = capsys.readouterr().out
    assert _version(db) == 5
    assert len(_pre_migration_files(data)) == 1
    assert str(first_backup) in out
    shown = [Path(m.group(1)) for m in re.finditer(r"(/\S*chavanni-v4-to-v5-[^\s]+\.db)", out)]
    assert shown and all(path.is_file() for path in shown)


def test_restore_is_not_blocked_while_migrate_waits_at_the_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data, _cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _make_v4_db(db)
    backup = tmp_path / "backup.db"
    backup.write_bytes(db.read_bytes())
    monkeypatch.setattr(sys, "stdin", _Stdin(tty=True))
    prompt_entered = threading.Event()
    release = threading.Event()

    def fake_input(_prompt: str = "") -> str:
        prompt_entered.set()
        assert release.wait(timeout=10), "test never released the migrate prompt"
        return "n"

    monkeypatch.setattr("builtins.input", fake_input)
    migrate_exc: list[BaseException] = []

    def run_migrate() -> None:
        try:
            cli_main.main(["migrate"])
        except BaseException as exc:
            migrate_exc.append(exc)

    thread = threading.Thread(target=run_migrate)
    thread.start()
    try:
        assert prompt_entered.wait(timeout=10), "migrate never reached its prompt"
        # Must not raise DatabaseInUseError/SystemExit while the prompt is still open.
        cli_main.main(["restore", str(backup)])
    finally:
        release.set()
        thread.join(timeout=10)
    assert not thread.is_alive()
    assert _version(db) == 5
    assert len(migrate_exc) == 1
    assert isinstance(migrate_exc[0], SystemExit)
    assert migrate_exc[0].code != 0


def test_migrate_after_concurrent_upgrade_while_prompt_waits_reports_already_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data, _cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _make_v4_db(db)
    monkeypatch.setattr(sys, "stdin", _Stdin(tty=True))
    prompt_entered = threading.Event()
    release = threading.Event()

    def fake_input(_prompt: str = "") -> str:
        prompt_entered.set()
        assert release.wait(timeout=10), "test never released the migrate prompt"
        return "y"

    monkeypatch.setattr("builtins.input", fake_input)
    migrate_exc: list[BaseException] = []

    def run_migrate() -> None:
        try:
            cli_main.main(["migrate"])
        except BaseException as exc:
            migrate_exc.append(exc)

    thread = threading.Thread(target=run_migrate)
    thread.start()
    try:
        assert prompt_entered.wait(timeout=10), "migrate never reached its prompt"
        cli_main.main(["migrate", "--yes"])
    finally:
        release.set()
        thread.join(timeout=10)
    assert not thread.is_alive()
    assert migrate_exc == []
    out = capsys.readouterr().out
    assert _version(db) == 5
    assert len(_pre_migration_files(data)) == 1
    assert "already at schema version 5" in out


@pytest.mark.parametrize("command", [["secret", "list"], ["mcp-token", "list"]])
@pytest.mark.parametrize("folder", ["missing", "empty"])
def test_read_only_listing_commands_do_not_create_a_missing_database(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
    folder: str,
) -> None:
    data = tmp_path / "data"
    cfg = tmp_path / "cfg"
    if folder == "empty":
        data.mkdir()
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(data))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(cfg))
    before = _folder_state(data, cfg)

    with pytest.raises(SystemExit) as exc:
        cli_main.main(command)
    assert exc.value.code != 0
    captured = capsys.readouterr()
    assert "No database yet" in captured.err
    assert "chavanni migrate" in captured.err
    assert _folder_state(data, cfg) == before


def test_inspect_database_reads_a_nonempty_wal_without_immutable(tmp_path: Path) -> None:
    db = tmp_path / "data" / "chavanni.db"
    _make_v4_db(db)
    holder = sqlite3.connect(str(db), isolation_level=None)
    try:
        holder.execute("PRAGMA wal_autocheckpoint = 0")
        holder.execute("PRAGMA user_version = 5")
        wal = db.with_name(db.name + "-wal")
        assert wal.is_file() and wal.stat().st_size > 0
        state = inspect_database(db)
        assert state.exists and not state.is_new and state.version == 5
    finally:
        holder.close()


# --- Round-2 data-safety fixes: sidecar/lock-aware reads, listings, hot journals -----------------

_PAN = "ABCDE1234F"


def _seed_current_database(db: Path) -> None:
    migrate(db)
    conn = sqlite3.connect(str(db), isolation_level=None)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) "
            "VALUES (?, 'Read safety', 1, '2026-01-01T00:00:00+00:00')",
            (_PAN,),
        )
        conn.execute(
            "INSERT INTO secrets (name, nonce, ciphertext, updated_at) VALUES (?, ?, ?, ?)",
            ("initial", b"n", b"c", "2026-01-01T00:00:00+00:00"),
        )
        conn.execute(
            "INSERT INTO mcp_tokens (label, token_prefix, token_hash, created_at) "
            "VALUES ('test', 'chv_test', 'hash-initial', '2026-01-01T00:00:00+00:00')"
        )
    finally:
        conn.close()


def _insert_secret(conn: sqlite3.Connection, name: str, payload: bytes = b"c") -> None:
    conn.execute(
        "INSERT OR REPLACE INTO secrets (name, nonce, ciphertext, updated_at) VALUES (?, ?, ?, ?)",
        (name, b"n", payload, "2026-01-01T00:00:00+00:00"),
    )


def test_header_only_inspection_reads_a_current_database_without_sqlite_or_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "data" / "chavanni.db"
    _make_v4_db(db)
    assert sorted(p.name for p in db.parent.iterdir()) == ["chavanni.db"]
    before = _tree_state(db.parent)

    def forbidden(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("inspect_database opened SQLite instead of reading the header")

    monkeypatch.setattr(migrate_mod.sqlite3, "connect", forbidden)
    state = inspect_database(db)
    assert state.exists and not state.is_new and state.version == 4
    assert _tree_state(db.parent) == before


def test_read_only_uri_does_not_use_immutable_when_sidecars_or_lock_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data, _cfg_dir = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _seed_current_database(db)
    assert "immutable=1" in read_only_uri(db, immutable_if_clean=True)
    cfg = Config.load()

    # A 0-byte -wal with an existing -shm (e.g. after wal_checkpoint(TRUNCATE)) is still live.
    writer = sqlite3.connect(str(db), isolation_level=None)
    try:
        writer.execute("PRAGMA wal_autocheckpoint = 0")
        _insert_secret(writer, "wal-live")
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        assert (data / "chavanni.db-wal").is_file()
        assert (data / "chavanni.db-shm").is_file()
        assert "immutable=1" not in read_only_uri(db, immutable_if_clean=True)
    finally:
        writer.close()

    # An existing, held CLI lock also forbids immutable reads.
    cfg.ensure_dirs()
    from chavanni.core.db.restore import database_access_lock

    with database_access_lock(cfg):
        assert (cfg.locks_dir / "database.lock").is_file()
        assert "immutable=1" not in read_only_uri(db, immutable_if_clean=True)


def test_deterministic_wal_checkpoint_truncate_stale_read_repro_is_gone(tmp_path: Path) -> None:
    db = tmp_path / "data" / "chavanni.db"
    _seed_current_database(db)
    writer = sqlite3.connect(str(db), isolation_level=None)
    try:
        writer.execute("PRAGMA wal_autocheckpoint = 0")
        _insert_secret(writer, "before")
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        assert (db.parent / "chavanni.db-shm").is_file()
        # Same connection opened under the old immutable=1 path would miss the later commit.
        reader = connect_ro(db, immutable_if_clean=True)
        try:
            _insert_secret(writer, "after_checkpoint")
            assert "after_checkpoint" in [r[0] for r in reader.execute("SELECT name FROM secrets")]
        finally:
            reader.close()
    finally:
        writer.close()


def test_concurrent_wal_writers_do_not_break_listings_or_inspection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _data, _cfg = _env(tmp_path, monkeypatch)
    db = _data / "chavanni.db"
    _seed_current_database(db)
    stop = threading.Event()
    started = threading.Event()
    committed: list[str] = []
    lock = threading.Lock()
    errors: list[BaseException] = []

    def is_locked(exc: sqlite3.Error) -> bool:
        return "locked" in str(exc).lower() or "busy" in str(exc).lower()

    def per_request_writer() -> None:
        i = 0
        try:
            while not stop.is_set():
                name = f"seen-{i:05d}"
                conn = sqlite3.connect(str(db), isolation_level=None, timeout=5)
                try:
                    conn.execute("PRAGMA busy_timeout = 5000")
                    _insert_secret(conn, name)
                    _insert_secret(conn, "churn", b"x" * 400)
                    conn.execute("UPDATE pans SET label = ? WHERE pan = ?", (f"Run {i}", _PAN))
                except sqlite3.Error as exc:
                    if not is_locked(exc):
                        raise
                else:
                    with lock:
                        committed.append(name)
                finally:
                    conn.close()
                started.set()
                i += 1
        except BaseException as exc:  # noqa: BLE001 - surfaced below by the test assertion
            errors.append(exc)
            started.set()

    def checkpoint_writer() -> None:
        j = 0
        conn = sqlite3.connect(str(db), isolation_level=None, timeout=5)
        try:
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA wal_autocheckpoint = 0")
            while not stop.is_set():
                name = f"chk-{j % 25:02d}"
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    for k in range(15):
                        _insert_secret(conn, f"chk-{k:02d}", bytes([j % 256]) * 500)
                    _insert_secret(conn, name)
                    conn.execute("COMMIT")
                    with lock:
                        committed.append(name)
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except sqlite3.Error as exc:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    if not is_locked(exc):
                        raise
                started.set()
                j += 1
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
            started.set()
        finally:
            conn.close()

    writers = [threading.Thread(target=per_request_writer), threading.Thread(target=checkpoint_writer)]
    for thread in writers:
        thread.start()
    try:
        assert started.wait(timeout=5)
        for i in range(80):
            with lock:
                must_see = committed[-1] if committed else None
            state = inspect_database(db)
            assert state.exists and not state.is_new and state.version == 5
            names = run_read_only(db, list_secret_names)
            assert must_see is None or must_see in names
            assert run_read_only(db, list_mcp_tokens)
            assert run_read_only(
                db, lambda conn: conn.execute("SELECT pan FROM pans").fetchall()
            )
            if i % 10 == 0:
                for command in (["pans"], ["secret", "list"], ["mcp-token", "list"]):
                    cli_main.main(command)
                capsys.readouterr()
    finally:
        stop.set()
        for thread in writers:
            thread.join(timeout=10)
    assert all(not thread.is_alive() for thread in writers)
    assert errors == []


def test_concurrent_delete_mode_writer_does_not_break_listings_or_inspection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data, _cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _seed_current_database(db)
    # Switch the live database to rollback-journal (DELETE) mode.
    conn = sqlite3.connect(str(db), isolation_level=None)
    try:
        conn.execute("PRAGMA journal_mode = DELETE")
    finally:
        conn.close()

    stop = threading.Event()
    started = threading.Event()
    committed: list[str] = []
    lock = threading.Lock()
    errors: list[BaseException] = []

    def delete_writer() -> None:
        i = 0
        try:
            while not stop.is_set():
                name = f"delete-{i:05d}"
                conn = sqlite3.connect(str(db), isolation_level=None, timeout=5)
                try:
                    conn.execute("PRAGMA busy_timeout = 5000")
                    conn.execute("BEGIN IMMEDIATE")
                    for k in range(8):
                        _insert_secret(conn, f"del-tmp-{k}", b"y" * 300)
                    _insert_secret(conn, name)
                    conn.execute("UPDATE pans SET label = ? WHERE pan = ?", (f"Delete {i}", _PAN))
                    conn.execute("COMMIT")
                    with lock:
                        committed.append(name)
                except sqlite3.Error as exc:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                        raise
                finally:
                    conn.close()
                started.set()
                i += 1
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
            started.set()

    thread = threading.Thread(target=delete_writer)
    thread.start()
    try:
        assert started.wait(timeout=5)
        for _ in range(50):
            with lock:
                must_see = committed[-1] if committed else None
            state = inspect_database(db)
            assert state.exists and not state.is_new and state.version == 5
            names = run_read_only(db, list_secret_names)
            assert must_see is None or must_see in names
            assert run_read_only(db, list_mcp_tokens)
    finally:
        stop.set()
        thread.join(timeout=10)
    assert not thread.is_alive()
    assert errors == []


def test_hot_rollback_journal_is_refused_by_inspection_and_recovered_by_migrate_yes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data, cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _make_v4_db(db)
    conn = sqlite3.connect(str(db), isolation_level=None)
    try:
        conn.execute("PRAGMA journal_mode = DELETE")
    finally:
        conn.close()
    child_script = f"""
import os, sqlite3
conn = sqlite3.connect({str(db)!r}, isolation_level=None)
conn.execute("PRAGMA cache_size = 1")
conn.execute("BEGIN IMMEDIATE")
for i in range(400):
    conn.execute(
        "INSERT INTO secrets (name, nonce, ciphertext, updated_at) VALUES (?, ?, ?, ?)",
        (f"torn-{{i}}", b"n", b"c", "2026-01-01T00:00:00+00:00"),
    )
os.kill(os.getpid(), 9)
"""
    child = subprocess.run([sys.executable, "-c", child_script], check=False, timeout=30)
    assert child.returncode != 0
    journal = data / "chavanni.db-journal"
    assert journal.is_file()
    before_refusal = _folder_state(data, cfg)

    with pytest.raises(Exception) as exc:
        inspect_database(db)
    text = str(exc.value)
    assert "needs recovery" in text.lower()
    assert "chavanni migrate" in text

    # A read-only listing refuses clearly without reading torn pages or changing anything.
    with pytest.raises(SystemExit) as exit_exc:
        cli_main.main(["pans"])
    assert exit_exc.value.code != 0
    captured = capsys.readouterr()
    assert "needs recovery" in captured.err.lower()
    assert "Traceback" not in captured.out + captured.err
    assert _folder_state(data, cfg) == before_refusal

    cli_main.main(["migrate", "--yes"])
    capsys.readouterr()
    assert not journal.exists()
    check = sqlite3.connect(str(db))
    try:
        assert check.execute("PRAGMA user_version").fetchone()[0] == 5
        assert check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        # The killed transaction was rolled back, not applied partially.
        assert check.execute("SELECT count(*) FROM secrets").fetchone()[0] == 0
    finally:
        check.close()


@pytest.mark.parametrize("command", [["pans"], ["secret", "list"], ["mcp-token", "list"]])
def test_current_database_listings_create_no_lock_or_sidecars(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    data, cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _seed_current_database(db)
    # Reconnect with a clean close so no -wal/-shm sidecars remain.
    before = _folder_state(data, cfg)
    assert sorted(p.name for p in data.iterdir()) == ["chavanni.db"]

    cli_main.main(command)
    capsys.readouterr()
    assert _folder_state(data, cfg) == before
    assert not (data / "locks").exists()


@pytest.mark.parametrize("command", [["pans"], ["secret", "list"], ["mcp-token", "list"]])
def test_current_database_listings_work_in_a_0500_folder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    data, cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _seed_current_database(db)
    data.chmod(0o500)
    try:
        before = _folder_state(data, cfg)
        cli_main.main(command)
        captured = capsys.readouterr()
        assert "Traceback" not in captured.out + captured.err
        assert _folder_state(data, cfg) == before
        assert not (data / "locks").exists()
    finally:
        data.chmod(0o700)


@pytest.mark.parametrize("command", [["pans"], ["secret", "list"], ["mcp-token", "list"]])
def test_zero_byte_database_listings_report_no_database_yet_without_creating_a_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    data, cfg = _env(tmp_path, monkeypatch)
    data.mkdir()
    db = data / "chavanni.db"
    db.write_bytes(b"")
    before = _folder_state(data, cfg)

    with pytest.raises(SystemExit) as exc:
        cli_main.main(command)
    assert exc.value.code != 0
    captured = capsys.readouterr()
    assert "No database yet" in captured.err
    assert "chavanni migrate" in captured.err
    assert "Traceback" not in captured.out + captured.err
    assert _folder_state(data, cfg) == before
    assert not (data / "locks").exists()
