"""Follow-ups from #73 reviews (issue #76); each test fails on main before its fix."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.cli import main as cli_main
from chavanni.core.config import Config
from chavanni.core.db.migrate import migrate
from chavanni.core.log_redaction import redact_pans, redact_text
from chavanni.web.app import create_app


def _cfg(tmp_path: Path) -> Config:
    return Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")


# --- 1. Double-encoded PANs in a request path are already masked by #73 -------------------------


@pytest.mark.parametrize(
    "line",
    [
        "GET /%2541BCDE1234F HTTP/1.1",
        "GET /%2541BCDE%2531234F HTTP/1.1",
        "GET /api/holdings?pan=ABCDE%2531234F HTTP/1.1",
        "GET /%252541BCDE1234F HTTP/1.1",
    ],
)
def test_double_encoded_pan_in_a_request_path_is_masked(line: str) -> None:
    out = redact_pans(line)
    assert "ABCDE" not in out.upper()
    assert "234F" not in out.replace("******234F", "")
    assert "******234F" in out


# --- 2. One web process per data folder (in-memory rate limits cannot split) --------------------


def test_a_second_web_server_on_the_same_data_folder_is_refused(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    with TestClient(create_app(cfg)):
        with pytest.raises(RuntimeError, match="one web|Another Chavanni web"):
            with TestClient(create_app(cfg)):
                pass
    # Once the first server stops, the lock is released and a new one can start.
    with TestClient(create_app(cfg)):
        pass


# --- 3. Every passkey Remove button has its own accessible name ---------------------------------


def test_each_passkey_remove_button_has_its_own_accessible_name() -> None:
    root = Path(__file__).resolve().parent.parent
    source = (root / "frontend" / "src" / "pages" / "SettingsPage.tsx").read_text(encoding="utf-8")
    passkeys = source[source.index("passkeys.map"):source.index("Encrypted Secrets")]
    assert passkeys.count("aria-label={`Remove passkey ${pk.label}`}") == 2


# --- 4. Percent decoding is linear on large invalid input ---------------------------------------


def test_a_large_line_of_invalid_percent_escapes_is_fast() -> None:
    line = "GET /?x=" + "%80" * (500_000 // 3)
    started = time.perf_counter()
    out = redact_pans(line)
    elapsed = time.perf_counter() - started
    assert len(out) == len(line)
    assert elapsed < 1.0, f"redacting {len(line)} chars took {elapsed:.2f}s"


# --- 5. `chavanni pans` reports a SELECT failure cleanly ----------------------------------------


def test_cli_pans_reports_a_query_error_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    db = data / "chavanni.db"
    conn = sqlite3.connect(str(db))
    conn.execute("PRAGMA user_version = 5")
    conn.close()
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(data))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(tmp_path / "cfg"))

    with pytest.raises(SystemExit) as exc:
        cli_main.main(["pans"])
    assert exc.value.code != 0
    err = capsys.readouterr().err
    assert "Error:" in err and "Could not read PANs" in err
    assert "chavanni migrate" in err
    assert "Traceback" not in err


# --- 6. Partly percent-encoded secrets are masked -----------------------------------------------


def test_partly_encoded_token_and_pan_are_masked() -> None:
    token_line = "GET /?x=%4chv%5fSECRET1234 HTTP/1.1"
    token_out = redact_text(token_line)
    assert "SECRET" not in token_out
    assert "chv_***" in token_out
    assert token_out == "GET /?x=%4chv_*** HTTP/1.1"

    pan_line = "GET /?x=%2ABCDE%31234F HTTP/1.1"
    pan_out = redact_pans(pan_line)
    assert "ABCDE" not in pan_out.upper()
    assert pan_out == "GET /?x=%2******234F HTTP/1.1"


def test_partial_redaction_leaves_ordinary_pan_id_urls_alone() -> None:
    for line in (
        "GET /api/holdings?pan_id=p000000000001 HTTP/1.1",
        "GET /api/holdings?pan_id=p000000000001&bucket=stocks HTTP/1.1",
        "GET /api/x?a=%2B&b=%31 HTTP/1.1",
    ):
        assert redact_text(line) == line


# --- 7. Passkey confirmation stays visible while the table is scrolled sideways -----------------


def test_passkey_confirmation_row_sticks_to_the_left_edge() -> None:
    root = Path(__file__).resolve().parent.parent
    source = (root / "frontend" / "src" / "pages" / "SettingsPage.tsx").read_text(encoding="utf-8")
    passkeys = source[source.index("passkeys.map"):source.index("Encrypted Secrets")]
    assert "sticky left-0" in passkeys
    assert "<td colSpan={4}" in passkeys
    assert "max-w-[calc(100vw-80px)]" in passkeys
