"""Follow-ups from #73 reviews (issue #76); each test fails on main before its fix."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.cli import main as cli_main
from chavanni.core.config import Config
from chavanni.core.db.connect import SCHEMA_VERSION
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
        # Mixed-case hex escapes and mixed-case PAN letters, double- and triple-encoded.
        "GET /%2561bCdE%2531234f HTTP/1.1",
        "GET /%252541bCdE1234f HTTP/1.1",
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
    label = (
        "aria-label={`Remove passkey ${pk.label}, "
        "created ${formatIst(pk.created_at, { seconds: true })}`}"
    )
    assert passkeys.count(label) == 2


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
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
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


# --- 6. Partly percent-encoded secrets: closed won't-fix per the #76 decision -------------------

# Rule (option (a) from the third-agent decision on #76): mask a token or PAN that appears in the
# raw text or after any full percent-decoding round (0-4). Do not split an escape across a secret
# boundary, so partially encoded prefixes such as `%4chv%5f...` and `%2BBCDE%31234F` are left
# unchanged: they decode to `Lhv_...` and `+BCDE1234F`, not to a token or PAN.

MUST_MASK_CASES = [
    (
        "GET /mcp?token=chv_FakeToken1234 HTTP/1.1",
        "GET /mcp?token=chv_*** HTTP/1.1",
    ),
    (
        "GET /mcp?token=chv%5fFakeToken1234 HTTP/1.1",
        "GET /mcp?token=chv_*** HTTP/1.1",
    ),
    (
        "GET /mcp?token=chv%255fFakeToken1234 HTTP/1.1",
        "GET /mcp?token=chv_*** HTTP/1.1",
    ),
    (
        "GET /mcp?token=%63%68%76%5FFakeToken1234 HTTP/1.1",
        "GET /mcp?token=chv_*** HTTP/1.1",
    ),
    (
        "GET /mcp?token=%25%36%33hv_FakeToken1234 HTTP/1.1",
        "GET /mcp?token=chv_*** HTTP/1.1",
    ),
    (
        "GET /mcp?token=%256%33hv_FakeToken1234 HTTP/1.1",
        "GET /mcp?token=chv_*** HTTP/1.1",
    ),
    (
        "GET /mcp?token=%25%32%35%36%33hv_FakeToken1234 HTTP/1.1",
        "GET /mcp?token=chv_*** HTTP/1.1",
    ),
    (
        "GET /mcp?token=%4cchv%5fFakeToken1234 HTTP/1.1",
        "GET /mcp?token=%4cchv_*** HTTP/1.1",
    ),
    (
        "GET /mcp?token=10%254chv%5fFakeToken1234 HTTP/1.1",
        "GET /mcp?token=10%254chv_*** HTTP/1.1",
    ),
    (
        "GET /mcp?token=%4chv_FakeToken1234 HTTP/1.1",
        "GET /mcp?token=%4chv_*** HTTP/1.1",
    ),
    (
        "GET /api/holdings?pan=ABCDE1234F HTTP/1.1",
        "GET /api/holdings?pan=******234F HTTP/1.1",
    ),
    (
        "GET /api/holdings?pan=ABCDE%31234F HTTP/1.1",
        "GET /api/holdings?pan=******234F HTTP/1.1",
    ),
    (
        "GET /%2541BCDE%2531234F HTTP/1.1",
        "GET /******234F HTTP/1.1",
    ),
    (
        "GET /%25%34%31BCDE%25%33%31234F HTTP/1.1",
        "GET /******234F HTTP/1.1",
    ),
    (
        "GET /%252541BCDE1234F HTTP/1.1",
        "GET /******234F HTTP/1.1",
    ),
    (
        "GET /%2561bCdE%2531234f HTTP/1.1",
        "GET /******234F HTTP/1.1",
    ),
    (
        "GET /api/holdings?pan=ABCDE%201234%20F HTTP/1.1",
        "GET /api/holdings?pan=******234F HTTP/1.1",
    ),
    (
        "GET /api/holdings?pan=ABCDE%25201234%2520F HTTP/1.1",
        "GET /api/holdings?pan=******234F HTTP/1.1",
    ),
    (
        "GET /api/holdings?pan=%2BBBBBB%32222B HTTP/1.1",
        "GET /api/holdings?pan=%2B******222B HTTP/1.1",
    ),
    (
        "GET /api/holdings?pan=%2BBBBBB%202222%20B HTTP/1.1",
        "GET /api/holdings?pan=%2B******222B HTTP/1.1",
    ),
    (
        "GET /api/holdings?pan=10%ABCDE%201234%20F HTTP/1.1",
        "GET /api/holdings?pan=10%******234F HTTP/1.1",
    ),
    (
        "GET /api/holdings?pan=%2BBBBB2222B HTTP/1.1",
        "GET /api/holdings?pan=%2******222B HTTP/1.1",
    ),
]

MUST_NOT_MASK_LINES = [
    "GET /?x=%4chv%5fSECRET1234 HTTP/1.1",
    "GET /?x=%4chv%255fSECRET1234 HTTP/1.1",
    "GET /?x=%4chv%5fSECR%2545T1234 HTTP/1.1",
    "GET /?x=%2BBCDE%31234F HTTP/1.1",
    "GET /?x=%2BBCDE%2531234F HTTP/1.1",
    "GET /?x=%2BBCDE%201234%20F HTTP/1.1",
    "GET /api/holdings?pan_id=p000000000001 HTTP/1.1",
    "GET /api/holdings?isin=INE467B01029 HTTP/1.1",
    "GET /api/x?a=%2B&b=%31 HTTP/1.1",
]


@pytest.mark.parametrize(("line", "expected"), MUST_MASK_CASES)
def test_redaction_rule_masks_raw_and_fully_decoded_secrets(line: str, expected: str) -> None:
    assert redact_text(line) == expected


@pytest.mark.parametrize("line", MUST_NOT_MASK_LINES)
def test_redaction_rule_leaves_ordinary_and_partial_escape_lines_alone(line: str) -> None:
    assert redact_text(line) == line


@pytest.mark.parametrize(
    "encoded", ["%25%36%33hv_FakeToken1234", "%256%33hv_FakeToken1234"]
)
def test_double_encoded_token_prefix_is_not_skipped_by_fast_path(encoded: str) -> None:
    # No literal "c" anywhere else in the line, so the fast path would skip it without the fix.
    line = f"GET /?t={encoded} HTTP/1.1"
    assert "c" not in line.replace(encoded, "")
    assert redact_text(line) == "GET /?t=chv_*** HTTP/1.1"


# --- 7. Passkey confirmation stays visible while the table is scrolled sideways -----------------


def test_passkey_confirmation_row_sticks_to_the_left_edge() -> None:
    root = Path(__file__).resolve().parent.parent
    source = (root / "frontend" / "src" / "pages" / "SettingsPage.tsx").read_text(encoding="utf-8")
    passkeys = source[source.index("passkeys.map"):source.index("Encrypted Secrets")]
    assert "sticky left-3" in passkeys
    assert "<td colSpan={4}" in passkeys
    assert "max-w-[calc(100vw-92px)]" in passkeys


def test_guarded_decode_pass_is_skipped_when_only_one_round_decodes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A literal `%` followed by many invalid escapes decodes in one round, so the guarded pass
    (which can only differ from round 2 on) must not run again over the whole line."""
    from chavanni.core import log_redaction

    calls: list[bool] = []
    real = log_redaction._decode_rounds_with_spans

    def spy(text: str, *, guard_literal_percent: bool = False):  # type: ignore[no-untyped-def]
        calls.append(guard_literal_percent)
        return real(text, guard_literal_percent=guard_literal_percent)

    monkeypatch.setattr(log_redaction, "_decode_rounds_with_spans", spy)
    line = "GET /?x=10%" + "%80" * 2000 + " HTTP/1.1"
    assert redact_text(line) == line
    assert True not in calls
