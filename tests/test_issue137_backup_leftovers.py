"""Issue #137: leftover fixes from the backups, restore and ledger export reviews."""

from __future__ import annotations

import csv
import io
import os
import sqlite3
import subprocess
import sys
import time
import zipfile
from datetime import timedelta
from pathlib import Path

import pytest
import zstandard as zstd

from chavanni.core.clock import today_ist
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.full_backup import create_full_backup_file
from chavanni.core.db.migrate import migrate
from chavanni.core.export_format import LEDGER_CSV_SPREADSHEET_MESSAGE
from chavanni.core.feeds.historical_mf import sync_historical_mf_navs
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.pipeline import preview_import
from chavanni.core.ledger_export import (
    export_ledger_archive,
    export_ledger_csv,
    parse_ledger_export,
)
from chavanni.core.seed_demo import seed_demo_data

PAN = "ABCDE1234F"
PASS = "a long test passphrase 137"

# Runs a restore in its own process, pausing at every step until the test writes a line.
_RESTORE = """
import sys
from pathlib import Path
from chavanni.core.config import Config
from chavanni.core.db.full_backup import restore_full_backup
data, config, backup, passphrase = sys.argv[1:]
def hook(name):
    print("step", name, flush=True)
    sys.stdin.readline()
restore_full_backup(Config.load(data_dir=Path(data), config_dir=Path(config)), Path(backup),
                    passphrase, allow_overwrite=True, _step_hook=hook)
print("done", flush=True)
"""

# Recovers in its own process, pausing while still holding the exclusive database lock after
# the journal has been removed.
_RECOVER_PAUSED = """
import sys
from pathlib import Path
from chavanni.core.config import Config
from chavanni.core.db import atomic_restore
data, config = sys.argv[1:]
real = atomic_restore._remove_journal
def remove(cfg):
    real(cfg)
    print("paused", flush=True)
    sys.stdin.readline()
atomic_restore._remove_journal = remove
atomic_restore.recover_restore_journal(
    Config.load(data_dir=Path(data), config_dir=Path(config)))
print("done", flush=True)
"""


def _cfg(root: Path, name: str, *, label: str | None = None, config_text: str | None = None) -> Config:
    cfg = Config.load(data_dir=root / name / "data", config_dir=root / name / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    if label is not None or config_text is not None:
        conn = connect_rw(cfg.db_path)
        try:
            if label is not None:
                with write_tx(conn):
                    conn.execute(
                        "INSERT INTO pans (pan, label, is_primary, created_at) "
                        "VALUES (?, ?, 1, '2025-01-01')",
                        (PAN, label),
                    )
        finally:
            conn.close()
    if config_text is not None:
        (cfg.config_dir / "config.toml").write_text(config_text, encoding="utf-8")
    return cfg


def _demo(root: Path, name: str = "demo") -> Config:
    cfg = _cfg(root, name)
    conn = connect_rw(cfg.db_path)
    try:
        seed_demo_data(conn)
    finally:
        conn.close()
    return cfg


def _spawn(code: str, *args: object, env: dict[str, str] | None = None) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-c", code, *map(str, args)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )


def _line(proc: subprocess.Popen[str]) -> str:
    assert proc.stdout is not None
    return proc.stdout.readline().strip()


def _go_on(proc: subprocess.Popen[str]) -> None:
    assert proc.stdin is not None
    proc.stdin.write("\n")
    proc.stdin.flush()


def _env_for(cfg: Config, root: Path) -> dict[str, str]:
    home = root / "home"
    home.mkdir(exist_ok=True)
    return {
        **os.environ,
        "CHAVANNI_DATA_DIR": str(cfg.data_dir),
        "CHAVANNI_CONFIG_DIR": str(cfg.config_dir),
        "HOME": str(home),
        "XDG_DATA_HOME": str(home / "xdg-data"),
        "XDG_CONFIG_HOME": str(home / "xdg-config"),
    }


def _kill_restore_at(cfg: Config, backup: Path, step: str) -> None:
    proc = _spawn(_RESTORE, cfg.data_dir, cfg.config_dir, backup, PASS)
    try:
        while (line := _line(proc)) != f"step {step}":
            assert line.startswith("step "), line
            _go_on(proc)
        proc.kill()
        proc.wait(30)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(30)


def test_killed_restore_with_invalid_config_is_undone_before_config_is_read(
    tmp_path: Path,
) -> None:
    new = _cfg(tmp_path, "new", label="new", config_text="[web\nhostname = 'broken'\n")
    backup = tmp_path / "bad-config.chavanni-backup"
    conn = connect_rw(new.db_path)
    try:
        create_full_backup_file(new, conn, PASS, backup)
    finally:
        conn.close()
    old = _cfg(tmp_path, "old", label="old", config_text='[web]\nhostname = "old.test"\n')
    _kill_restore_at(old, backup, "new-config-moved")
    assert (old.data_dir / ".restore-journal.json").exists()
    assert "broken" in (old.config_dir / "config.toml").read_text(encoding="utf-8")

    result = subprocess.run(
        [sys.executable, "-c", "from chavanni.cli.main import main; main(['pans'])"],
        env=_env_for(old, tmp_path),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "Traceback" not in result.stderr
    assert not (old.data_dir / ".restore-journal.json").exists()
    assert (old.config_dir / "config.toml").read_text(encoding="utf-8") == (
        '[web]\nhostname = "old.test"\n'
    )
    assert "old" in result.stdout
    conn = connect_rw(old.db_path)
    try:
        assert conn.execute("SELECT label FROM pans WHERE pan = ?", (PAN,)).fetchone()[0] == "old"
    finally:
        conn.close()


def test_committed_backup_with_invalid_config_names_the_file_to_fix(tmp_path: Path) -> None:
    from chavanni.core.db.full_backup import restore_full_backup

    new = _cfg(tmp_path, "new", label="new", config_text="[web\nhostname = 'broken'\n")
    backup = tmp_path / "bad-config.chavanni-backup"
    conn = connect_rw(new.db_path)
    try:
        create_full_backup_file(new, conn, PASS, backup)
    finally:
        conn.close()
    fresh = _cfg(tmp_path, "fresh")
    restore_full_backup(fresh, backup, PASS, allow_overwrite=True)
    result = subprocess.run(
        [sys.executable, "-c", "from chavanni.cli.main import main; main(['pans'])"],
        env=_env_for(fresh, tmp_path),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode != 0
    assert "Traceback" not in result.stderr
    assert "config.toml" in result.stderr


def test_recovery_never_follows_a_linked_config_file(tmp_path: Path) -> None:
    new = _cfg(tmp_path, "new", label="new", config_text='[web]\nhostname = "new.test"\n')
    backup = tmp_path / "new.chavanni-backup"
    conn = connect_rw(new.db_path)
    try:
        create_full_backup_file(new, conn, PASS, backup)
    finally:
        conn.close()
    old = _cfg(tmp_path, "old", label="old", config_text='[web]\nhostname = "old.test"\n')
    _kill_restore_at(old, backup, "new-config-moved")
    target = tmp_path / "target.toml"
    target.write_text("not valid toml [\n", encoding="utf-8")
    config_file = old.config_dir / "config.toml"
    config_file.unlink()
    config_file.symlink_to(target)

    result = subprocess.run(
        [sys.executable, "-c", "from chavanni.cli.main import main; main(['pans'])"],
        env=_env_for(old, tmp_path),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode != 0
    assert "Traceback" not in result.stderr
    assert "symbolic link" in result.stderr
    assert target.read_text(encoding="utf-8") == "not valid toml [\n"
    assert config_file.is_symlink()
    assert (old.data_dir / ".restore-journal.json").exists()


def test_starting_processes_after_a_kill_wait_instead_of_failing(tmp_path: Path) -> None:
    new = _cfg(tmp_path, "new", label="new", config_text='[web]\nhostname = "new.test"\n')
    backup = tmp_path / "new.chavanni-backup"
    conn = connect_rw(new.db_path)
    try:
        create_full_backup_file(new, conn, PASS, backup)
    finally:
        conn.close()
    old = _cfg(tmp_path, "old", label="old", config_text='[web]\nhostname = "old.test"\n')
    _kill_restore_at(old, backup, "new-db-moved")

    first = _spawn(_RECOVER_PAUSED, old.data_dir, old.config_dir)
    try:
        assert _line(first) == "paused"
        assert not (old.data_dir / ".restore-journal.json").exists()
        second = _spawn(
            "from chavanni.cli.main import main\n"
            "print('ready', flush=True)\n"
            "main(['run', 'backup'])",
            env=_env_for(old, tmp_path),
        )
        try:
            assert _line(second) == "ready"
            time.sleep(0.3)
            _go_on(first)
            assert _line(first) == "done"
            assert first.wait(30) == 0
            out, err = second.communicate(timeout=30)
            assert second.returncode == 0, (out, err)
            assert "restore` is replacing" not in err
        finally:
            if second.poll() is None:
                second.kill()
                second.wait(30)
    finally:
        if first.poll() is None:
            first.kill()
            first.wait(30)


def _edit_archive(original: bytes, filename: str, column: str, value: str) -> bytes:
    with zipfile.ZipFile(io.BytesIO(original)) as zf:
        files = {name: zf.read(name) for name in zf.namelist()}
    rows = list(csv.reader(io.StringIO(files[filename].decode("utf-8"))))
    idx = rows[0].index(column)
    rows[1][idx] = value
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows)
    files[filename] = buf.getvalue().encode("utf-8")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return out.getvalue()


@pytest.mark.parametrize(
    ("filename", "column", "value"),
    [
        ("ledger_events.csv", "event_type", "NOT_AN_EVENT"),
        ("ledger_events.csv", "kind", "bond"),
        ("instruments.csv", "kind", "bond"),
        ("corporate_actions.csv", "ratio_num", "0"),
        ("corporate_actions.csv", "ratio_den", "0"),
        ("ledger_events.csv", "price", "-1.00"),
        ("ledger_events.csv", "quantity", "-1"),
        ("ledger_events.csv", "trade_date", "20240101"),
        ("ledger_events.csv", "trade_date", "2024-W01-1"),
        ("ledger_events.csv", "created_at", "20240101"),
        ("ledger_events.csv", "created_at", "2024-W01-1"),
    ],
)
def test_edited_archive_values_are_refused_naming_file_row_and_column(
    tmp_path: Path, filename: str, column: str, value: str
) -> None:
    src = _demo(tmp_path, "src")
    conn = connect_rw(src.db_path)
    try:
        archive = export_ledger_archive(conn)
    finally:
        conn.close()
    bad = _edit_archive(archive, filename, column, value)
    dst = _cfg(tmp_path, "dst")
    conn = connect_rw(dst.db_path)
    try:
        before = list(conn.iterdump())
        with pytest.raises(IngestionError) as excinfo:
            preview_import(conn, bad, "edited.zip")
        message = str(excinfo.value)
        assert filename in message, message
        assert "line 2" in message, message
        assert column in message, message
        assert list(conn.iterdump()) == before
    finally:
        conn.close()


def _resave_csv(text: str, delimiter: str | None = None, encoding: str = "utf-8") -> bytes:
    if delimiter is None:
        return text.encode(encoding)
    rows = list(csv.reader(io.StringIO(text)))
    buf = io.StringIO()
    csv.writer(buf, delimiter=delimiter).writerows(rows)
    return buf.getvalue().encode(encoding)


def test_exported_ledger_csv_resaved_with_other_delimiters_or_utf16_points_to_archive(
    tmp_path: Path,
) -> None:
    cfg = _demo(tmp_path, "csv")
    conn = connect_rw(cfg.db_path)
    try:
        csv_text = export_ledger_csv(conn)
    finally:
        conn.close()
    variants = [
        _resave_csv(csv_text, delimiter=";"),
        _resave_csv(csv_text, delimiter="\t"),
        _resave_csv(csv_text, encoding="utf-16"),
        _resave_csv(csv_text, delimiter=";", encoding="utf-16"),
        _resave_csv(csv_text, delimiter="\t", encoding="utf-16"),
    ]
    for data in variants:
        conn = connect_rw(cfg.db_path)
        try:
            before = list(conn.iterdump())
            with pytest.raises(IngestionError) as excinfo:
                preview_import(conn, data, "chavanni_ledger.csv")
            assert str(excinfo.value) == LEDGER_CSV_SPREADSHEET_MESSAGE
            assert list(conn.iterdump()) == before
        finally:
            conn.close()


def test_sync_historical_mf_saves_the_parsed_date_not_the_source_text(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path, "mf")
    conn = connect_rw(cfg.db_path)
    today = today_ist()
    price_day = today - timedelta(days=2)
    raw_date = price_day.strftime("%Y%m%d")
    try:
        with write_tx(conn):
            conn.execute(
                "INSERT INTO pans (pan, label, is_primary, created_at) "
                "VALUES (?, 'MF', 1, '2025-01-01')",
                (PAN,),
            )
            acc_id = conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
                "VALUES ('mf_folio', 'Test AMC', 'F1', ?, '2025-01-01')",
                (PAN,),
            ).lastrowid
            inst_id = conn.execute(
                "INSERT INTO instruments (kind, isin, amfi_code, name, currency) "
                "VALUES ('mutual_fund', 'INF000TEST01', '123456', 'Test Fund', 'INR')"
            ).lastrowid
            conn.execute(
                "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, "
                "quantity, price, amount, fees, source_kind, dedup_key, created_at) "
                "VALUES ('BUY', ?, ?, ?, '10', '10', '100', '0', 'manual', 'k1', '2025-01-01')",
                (acc_id, inst_id, (today - timedelta(days=30)).isoformat()),
            )
        funds_db = tmp_path / "funds.db"
        ext = sqlite3.connect(str(funds_db))
        try:
            ext.execute("CREATE TABLE funds (scheme_code INTEGER, date TEXT, nav REAL)")
            ext.execute("INSERT INTO funds VALUES (?, ?, 75.0)", (123456, raw_date))
            ext.commit()
        finally:
            ext.close()
        zst_path = tmp_path / "funds.db.zst"
        zst_path.write_bytes(zstd.ZstdCompressor().compress(funds_db.read_bytes()))
        result = sync_historical_mf_navs(conn, local_zst_path=zst_path)
        assert result["prices_upserted"] == 1
        as_of = conn.execute(
            "SELECT as_of FROM prices WHERE source = 'historical_mf_db'"
        ).fetchone()[0]
        assert as_of == price_day.isoformat()
        archive = export_ledger_archive(conn)
        assert parse_ledger_export(archive).format_version == 1
    finally:
        conn.close()


def test_export_column_guard_fails_when_an_exported_table_gets_a_new_column(
    tmp_path: Path,
) -> None:
    from test_issue33_export import assert_exported_columns_are_classified

    cfg = _cfg(tmp_path, "guard")
    conn = connect_rw(cfg.db_path)
    try:
        assert_exported_columns_are_classified(conn)
        with write_tx(conn):
            conn.execute("ALTER TABLE accounts ADD COLUMN nickname TEXT")
        with pytest.raises(AssertionError, match="accounts.*nickname"):
            assert_exported_columns_are_classified(conn)
    finally:
        conn.close()
