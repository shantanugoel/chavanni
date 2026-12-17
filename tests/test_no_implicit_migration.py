"""Issue #77: no implicit schema upgrades, confirmation for explicit upgrades, empty env error."""

from __future__ import annotations

import re
import sqlite3
import sys
from pathlib import Path

import pytest

from chavanni.cli import main as cli_main
from chavanni.core.config import Config
from chavanni.core.db.migrate import MIGRATIONS_DIR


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


@pytest.mark.parametrize(
    ("command", "args"),
    [
        (["pans"], "pans"),
        (["seed-demo"], "seed-demo"),
        (["secret", "list"], "secret list"),
        (["auth", "bootstrap"], "auth bootstrap"),
        (["mcp-token", "list"], "mcp-token list"),
        (["run", "backup"], "run backup"),
    ],
)
def test_non_service_commands_refuse_an_older_database_without_touching_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
    args: str,
) -> None:
    data, _cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _make_v4_db(db)
    before = db.read_bytes()

    with pytest.raises(SystemExit) as exc:
        cli_main.main(command)
    assert exc.value.code != 0, args
    err = capsys.readouterr().err
    assert "chavanni migrate" in err, (args, err)
    assert db.read_bytes() == before, args
    assert _version(db) == 4, args
    assert _pre_migration_files(data) == [], args
    assert not (data / "locks" / "database.lock").exists(), args


def test_import_refuses_an_older_database_without_touching_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data, _cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _make_v4_db(db)
    before = db.read_bytes()
    statement = tmp_path / "statement.csv"
    statement.write_bytes(
        b"symbol,isin,trade_date,exchange,trade_type,quantity,price,trade_id\n"
        b"TCS,INE467B01029,2026-10-05,NSE,buy,5,4100.00,Z99\n"
    )

    with pytest.raises(SystemExit) as exc:
        cli_main.main(["import", str(statement)])
    assert exc.value.code != 0
    assert "chavanni migrate" in capsys.readouterr().err
    assert db.read_bytes() == before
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
    data, _cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _make_v4_db(db)
    before = db.read_bytes()
    monkeypatch.setattr(sys, "stdin", _Stdin(tty=False))

    with pytest.raises(SystemExit) as exc:
        cli_main.main(["migrate"])
    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "--yes" in err
    assert db.read_bytes() == before
    assert _version(db) == 4
    assert _pre_migration_files(data) == []


def test_migrate_interactive_prompts_shows_versions_and_backup_and_can_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data, _cfg = _env(tmp_path, monkeypatch)
    db = data / "chavanni.db"
    _make_v4_db(db)
    before = db.read_bytes()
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
    assert re.search(r"chavanni-v4-to-v5-[^\s]+\.db", text)
    assert db.read_bytes() == before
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
