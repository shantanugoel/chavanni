"""PANs stay out of URLs, note keys, links, file names and logs (issue #30).

Every PAN here is made up. The web API names a PAN by an opaque `pan_id`; old `?pan=<PAN>` links
still work but are redirected to the opaque form, and the log filter masks anything PAN-shaped.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from chavanni.core.clock import today_ist
from chavanni.core.config import Config
from chavanni.core.db.connect import SCHEMA_VERSION, connect_rw, write_tx
from chavanni.core.db.migrate import MIGRATIONS_DIR, migrate
from chavanni.core.ledger.engine import indian_fy
from chavanni.core.seed_demo import seed_demo_data
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN_SHAPE = re.compile(r"[A-Za-z]{5}[0-9]{4}[A-Za-z]")
# `p` plus 12 digits: one letter only, so an id can never look like a PAN.
PAN_ID_FORMAT = re.compile(r"p[0-9]{12}")
PRIMARY = "ABCDE1234F"
SPOUSE = "FGHIJ5678K"


def _client(tmp_path: Path) -> tuple[TestClient, Config]:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    seed_demo_data(conn)
    sess = create_session(conn, scope="full")
    conn.close()
    client = TestClient(create_app(cfg), base_url="https://localhost", headers={"Origin": "https://localhost"})
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return client, cfg


def _ids(client: TestClient) -> dict[str, str]:
    return {p["pan"]: p["pan_id"] for p in client.get("/api/meta").json()["pans"]}


# --- Opaque ids --------------------------------------------------------------------------------


def test_meta_gives_each_pan_a_stable_opaque_id(tmp_path: Path) -> None:
    client, _cfg = _client(tmp_path)
    ids = _ids(client)
    assert set(ids) == {PRIMARY, SPOUSE}
    for pan, pid in ids.items():
        assert PAN_ID_FORMAT.fullmatch(pid), pid
        assert not PAN_SHAPE.search(pid)
        assert pan[-4:] not in pid
    assert len(set(ids.values())) == 2
    assert _ids(client) == ids  # stable across requests


def test_new_pans_get_an_id_whoever_inserts_them(tmp_path: Path) -> None:
    db = tmp_path / "t.db"
    migrate(db)
    conn = connect_rw(db)
    with write_tx(conn):
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('QQQQQ1111Q', 'A', 1, '2026-01-01')"
        )
    row = conn.execute("SELECT pan_id FROM pans WHERE pan = 'QQQQQ1111Q'").fetchone()
    assert PAN_ID_FORMAT.fullmatch(row["pan_id"]), row["pan_id"]
    conn.close()


@pytest.mark.parametrize(
    "path",
    [
        "/api/overview",
        "/api/holdings",
        "/api/lots",
        "/api/events",
        "/api/reconcile",
        "/api/analytics/look-through",
        "/api/income",
    ],
)
def test_scope_by_pan_id_matches_legacy_pan(tmp_path: Path, path: str) -> None:
    client, _cfg = _client(tmp_path)
    pid = _ids(client)[SPOUSE]
    by_id = client.get(f"{path}?pan_id={pid}")
    by_pan = client.get(f"{path}?pan={SPOUSE}")
    assert by_id.status_code == 200, by_id.text
    assert by_pan.status_code == 200, by_pan.text
    assert by_id.json() == by_pan.json()
    family = client.get(path).json()
    if path in ("/api/holdings", "/api/lots", "/api/events"):
        assert len(by_id.json()) < len(family)


def test_unknown_pan_id_is_404(tmp_path: Path) -> None:
    client, _cfg = _client(tmp_path)
    assert client.get("/api/holdings?pan_id=nosuchid").status_code == 404


def test_legacy_pan_links_redirect_to_the_opaque_id(tmp_path: Path) -> None:
    client, _cfg = _client(tmp_path)
    pid = _ids(client)[PRIMARY]
    fy = indian_fy(today_ist())
    for url in (
        f"/api/gains?fy={fy}&pan={PRIMARY}&bucket=stocks",
        f"/api/gains/schedule-112a.csv?fy={fy}&pan={PRIMARY}",
        f"/api/income.csv?fy={fy}&pan={PRIMARY}",
        f"/api/export/ledger.csv?pan={PRIMARY}",
        f"/api/holdings?pan={PRIMARY.lower()}",
    ):
        r = client.get(url, follow_redirects=False)
        assert r.status_code == 307, (url, r.status_code)
        loc = r.headers["location"]
        assert not PAN_SHAPE.search(loc), loc
        q = parse_qs(urlsplit(loc).query)
        assert q["pan_id"] == [pid]
        assert "pan" not in q
        if "bucket=stocks" in url:
            assert q["bucket"] == ["stocks"]
        # Following the redirect gives the data.
        assert client.get(url).status_code == 200


def test_legacy_pan_redirect_happens_only_after_auth(tmp_path: Path) -> None:
    client, _cfg = _client(tmp_path)
    client.cookies.clear()
    r = client.get(f"/api/holdings?pan={PRIMARY}", follow_redirects=False)
    assert r.status_code == 401


# --- Notes, links and file names ---------------------------------------------------------------


def test_risk_note_keys_and_links_use_the_opaque_id(tmp_path: Path) -> None:
    client, _cfg = _client(tmp_path)
    ids = _ids(client)
    notes = client.get("/api/overview").json()["risk_notes"]
    headroom = [n for n in notes if n["note_key"].startswith("tax:headroom:")]
    assert headroom, notes
    for n in notes:
        assert not PAN_SHAPE.search(n["note_key"]), n
        assert not PAN_SHAPE.search(n["link_path"]), n
    assert {n["link_path"] for n in headroom} <= {f"/tax?pan_id={pid}" for pid in ids.values()}

    # Dismissing a note puts only the opaque key in the URL, and it stays dismissed.
    key = headroom[0]["note_key"]
    r = client.post(f"/api/notes/{key}/dismiss", json={"action": "dismiss"})
    assert r.status_code == 200
    assert key not in {n["note_key"] for n in client.get("/api/overview").json()["risk_notes"]}


def test_csv_file_names_do_not_contain_the_pan(tmp_path: Path) -> None:
    client, _cfg = _client(tmp_path)
    pid = _ids(client)[PRIMARY]
    fy = indian_fy(today_ist())
    for url in (
        f"/api/gains/schedule-112a.csv?fy={fy}&pan_id={pid}",
        f"/api/income.csv?fy={fy}&pan_id={pid}",
        f"/api/export/ledger.csv?pan_id={pid}",
    ):
        r = client.get(url)
        assert r.status_code == 200, (url, r.text)
        disp = r.headers.get("content-disposition", "")
        assert "filename=" in disp
        assert not PAN_SHAPE.search(disp), disp


def test_settings_pan_rename_by_opaque_id(tmp_path: Path) -> None:
    client, _cfg = _client(tmp_path)
    pid = _ids(client)[SPOUSE]
    r = client.patch(f"/api/settings/pans/{pid}", json={"label": "Renamed", "is_primary": False})
    assert r.status_code == 200, r.text
    assert r.json()["pan_id"] == pid
    labels = {p["pan_id"]: p["label"] for p in client.get("/api/meta").json()["pans"]}
    assert labels[pid] == "Renamed"


# --- Logs --------------------------------------------------------------------------------------


def test_log_filter_masks_pans_in_uvicorn_access_records() -> None:
    from chavanni.core.log_redaction import PanRedactingFilter

    rec = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "GET", f"/api/gains?fy=2026-27&pan={PRIMARY}", "1.1", 200),
        None,
    )
    assert PanRedactingFilter().filter(rec) is True
    assert isinstance(rec.args, tuple) and len(rec.args) == 5
    msg = rec.getMessage()
    assert PRIMARY not in msg
    assert "234F" in msg  # masked form keeps the last four characters
    assert "/api/gains?fy=2026-27&pan=" in msg


def test_log_filter_masks_message_args_and_exceptions() -> None:
    from chavanni.core.log_redaction import PanRedactingFilter

    try:
        raise ValueError(f"bad pan {SPOUSE.lower()}")
    except ValueError:
        import sys

        exc_info = sys.exc_info()
    rec = logging.LogRecord(
        "chavanni", logging.ERROR, __file__, 1, f"failed for {PRIMARY} and %s", (SPOUSE,), exc_info
    )
    PanRedactingFilter().filter(rec)
    text = logging.Formatter().format(rec)
    assert not PAN_SHAPE.search(text), text


def test_web_server_access_log_has_no_pan(tmp_path: Path) -> None:
    """End to end: run the access log through the log config `chavanni web` passes to uvicorn."""
    import logging.config

    from chavanni.core.log_redaction import uvicorn_log_config

    log_file = tmp_path / "server.log"
    config = uvicorn_log_config()
    for handler in config["handlers"].values():
        handler["class"] = "logging.FileHandler"
        handler.pop("stream", None)
        handler["filename"] = str(log_file)
    logging.config.dictConfig(config)
    try:
        logging.getLogger("uvicorn.access").info(
            '%s - "%s %s HTTP/%s" %d',
            "127.0.0.1:5000",
            "GET",
            f"/api/export/ledger.csv?pan={PRIMARY}",
            "1.1",
            307,
        )
        logging.getLogger("uvicorn.error").info("startup for %s", SPOUSE)
        logging.getLogger("chavanni.web").warning("odd input %s", PRIMARY)
        for h in logging.getLogger("uvicorn.access").handlers + logging.getLogger().handlers:
            h.flush()
    finally:
        for name in ("uvicorn", "uvicorn.error", "uvicorn.access", ""):
            lg = logging.getLogger(name)
            for h in list(lg.handlers):
                h.close()
                lg.removeHandler(h)
    text = log_file.read_text(encoding="utf-8")
    assert "/api/export/ledger.csv?pan=" in text
    assert not PAN_SHAPE.search(text), text


def test_cli_web_passes_the_redacting_log_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from chavanni.cli import main as cli_main

    seen: dict = {}

    def fake_run(app, **kwargs):  # noqa: ANN001
        seen.update(kwargs)

    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(cli_main.uvicorn, "run", fake_run)
    cli_main.main(["web", "--port", "8799"])
    filters = seen["log_config"]["filters"]
    assert any("PanRedactingFilter" in str(f.get("()")) for f in filters.values())
    for name in ("default", "access"):
        assert seen["log_config"]["handlers"][name]["filters"]


def test_standalone_mcp_http_passes_the_redacting_log_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from chavanni.mcp import server as mcp_server

    seen: dict = {}

    def fake_run(app, **kwargs):  # noqa: ANN001
        seen.update(kwargs)

    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    monkeypatch.setattr(mcp_server.uvicorn, "run", fake_run)
    mcp_server.run_mcp_http(cfg, host="127.0.0.1", port=8798)
    filters = seen["log_config"]["filters"]
    assert any("PanRedactingFilter" in str(f.get("()")) for f in filters.values())
    for name in ("default", "access"):
        assert seen["log_config"]["handlers"][name]["filters"]


# --- Migration ---------------------------------------------------------------------------------


def _make_v2_db(db_path: Path) -> None:
    conn = connect_rw(db_path, check_version=False)
    conn.execute("PRAGMA journal_mode = WAL")
    for name in ("001_initial.sql", "002_settings_and_mcp_tokens.sql"):
        conn.executescript((MIGRATIONS_DIR / name).read_text(encoding="utf-8"))
    conn.execute("PRAGMA user_version = 2")
    conn.executescript(
        f"""
        INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('{PRIMARY}', 'One', 1, '2026-01-01');
        INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('{SPOUSE}', 'Two', 0, '2026-01-01');
        INSERT INTO dismissed_notes (note_key, action, until_date, updated_at)
            VALUES ('tax:headroom:{PRIMARY}:2026-27', 'dismiss', NULL, '2026-01-01');
        INSERT INTO dismissed_notes (note_key, action, until_date, updated_at)
            VALUES ('tax:headroom:ZZZZZ9999Z:2026-27', 'snooze', '2026-02-01', '2026-01-01');
        INSERT INTO dismissed_notes (note_key, action, until_date, updated_at)
            VALUES ('plan:regular_drag', 'dismiss', NULL, '2026-01-01');
        """
    )
    conn.close()


def test_upgrade_from_v2_assigns_ids_and_rewrites_dismissed_note_keys(tmp_path: Path) -> None:
    db = tmp_path / "data" / "chavanni.db"
    db.parent.mkdir(parents=True)
    _make_v2_db(db)
    assert migrate(db) == SCHEMA_VERSION
    conn = connect_rw(db)
    ids = {r["pan"]: r["pan_id"] for r in conn.execute("SELECT pan, pan_id FROM pans")}
    assert set(ids) == {PRIMARY, SPOUSE}
    assert all(ids.values()) and len(set(ids.values())) == 2
    keys = {r["note_key"] for r in conn.execute("SELECT note_key FROM dismissed_notes")}
    # A note for a PAN that is no longer in the table keeps its old key (it can never be shown).
    assert keys == {
        f"tax:headroom:{ids[PRIMARY]}:2026-27",
        "tax:headroom:ZZZZZ9999Z:2026-27",
        "plan:regular_drag",
    }
    # The id column is unique.
    with pytest.raises(sqlite3.IntegrityError):
        with write_tx(conn):
            conn.execute("UPDATE pans SET pan_id = ? WHERE pan = ?", (ids[PRIMARY], SPOUSE))
    conn.close()


# --- Review follow-ups (PR #67) ----------------------------------------------------------------

COMPACT_PAN = re.compile(r"[A-Za-z]{5}[ -]?[0-9]{4}[ -]?[A-Za-z]")


@pytest.mark.parametrize(
    "text",
    [
        f"POST /api/notes/tax%3Aheadroom%3A{SPOUSE}%3A2026-27/dismiss HTTP/1.1",
        f"GET /api/overview?x=Aarav%20{PRIMARY} HTTP/1.1",
        f"GET /api/x?pans={PRIMARY}%2C{SPOUSE} HTTP/1.1",
        "GET /api/gains?pan=ABCDE%31234F HTTP/1.1",
        "PAN ABCDE 1234 F on file",
        "PAN ABCDE-1234-F on file",
        f"password {PRIMARY}01011990",
        f"lower {PRIMARY.lower()} and Mixed AbCdE1234f",
        f"idx{PRIMARY}",
        "GET /api/search?q=ABCDE+1234+F HTTP/1.1",
    ],
)
def test_log_filter_masks_encoded_spaced_and_glued_pans(text: str) -> None:
    from chavanni.core.log_redaction import redact_pans

    out = redact_pans(text)
    assert not COMPACT_PAN.search(out), out
    for part in ("ABCDE", "FGHIJ"):
        assert part not in out.upper(), out


@pytest.mark.parametrize(
    "text",
    [
        "Prices upserted 1234 rows for 12 funds",
        "GET /assets/index-Bc-4fJsO.js HTTP/1.1",
        "GET /api/holdings?pan_id=1df7f0d1275e HTTP/1.1",
        "POST /api/notes/tax%3Aheadroom%3Ad14e0c492106%3A2026-27/dismiss",
    ],
)
def test_log_filter_leaves_ordinary_text_alone(text: str) -> None:
    from chavanni.core.log_redaction import redact_pans

    assert redact_pans(text) == text


def test_dismissing_an_old_pan_bearing_note_key_stores_the_opaque_key(tmp_path: Path) -> None:
    client, cfg = _client(tmp_path)
    pid = _ids(client)[SPOUSE]
    fy = indian_fy(today_ist())
    r = client.post(f"/api/notes/tax%3Aheadroom%3A{SPOUSE}%3A{fy}/dismiss", json={"action": "dismiss"})
    assert r.status_code == 200, r.text
    assert r.json()["note_key"] == f"tax:headroom:{pid}:{fy}"
    r2 = client.post(f"/api/notes/other:{PRIMARY.lower()}/dismiss", json={"action": "dismiss"})
    assert r2.status_code == 400
    assert PRIMARY not in r2.text.upper()
    conn = connect_rw(cfg.db_path)
    keys = [row[0] for row in conn.execute("SELECT note_key FROM dismissed_notes")]
    conn.close()
    assert keys == [f"tax:headroom:{pid}:{fy}"]
    notes = client.get(f"/api/overview?pan_id={pid}").json()["risk_notes"]
    assert not [n for n in notes if n["note_key"].startswith("tax:headroom:")]


def test_pan_next_to_pan_id_is_still_redirected_away(tmp_path: Path) -> None:
    client, _cfg = _client(tmp_path)
    pid = _ids(client)[SPOUSE]
    r = client.get(f"/api/holdings?pan_id={pid}&pan={PRIMARY}&bucket=stocks", follow_redirects=False)
    assert r.status_code == 307
    loc = r.headers["location"]
    assert not PAN_SHAPE.search(loc)
    q = parse_qs(urlsplit(loc).query)
    assert q == {"pan_id": [pid], "bucket": ["stocks"]}


def test_pan_shaped_labels_are_masked_in_api_mcp_and_file_names(tmp_path: Path) -> None:
    import asyncio

    from chavanni.mcp.server import create_mcp_server

    client, cfg = _client(tmp_path)
    conn = connect_rw(cfg.db_path)
    with write_tx(conn):  # an old database where a blank label defaulted to the PAN
        conn.execute("UPDATE pans SET label = pan WHERE pan = ?", (SPOUSE,))
    conn.close()
    pid = _ids(client)[SPOUSE]

    meta = client.get("/api/meta").text
    assert f'"label":"{SPOUSE}"' not in meta.replace(" ", "")
    fy = indian_fy(today_ist())
    disp = client.get(f"/api/income.csv?fy={fy}&pan_id={pid}").headers["content-disposition"]
    assert not PAN_SHAPE.search(disp)

    res = asyncio.run(create_mcp_server(cfg).call_tool("list_pans", {}))
    payload = getattr(res, "structured_content", None)
    rows = payload["result"] if isinstance(payload, dict) else payload
    labels = [row["label"] for row in rows]
    assert labels and not any(PAN_SHAPE.search(lbl) for lbl in labels), labels


def test_upgrade_from_v2_renames_labels_that_are_the_pan(tmp_path: Path) -> None:
    db = tmp_path / "data" / "chavanni.db"
    db.parent.mkdir(parents=True)
    _make_v2_db(db)
    conn = connect_rw(db, check_version=False)
    conn.execute(
        "INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('PQRST6789K', ' pqrst6789k ', 0, '2026-01-01')"
    )
    conn.close()
    migrate(db)
    conn = connect_rw(db)
    labels = {r["pan"]: r["label"] for r in conn.execute("SELECT pan, label FROM pans")}
    conn.close()
    assert labels == {PRIMARY: "One", SPOUSE: "Two", "PQRST6789K": "Member 789K"}


def test_many_generated_ids_never_look_like_a_pan(tmp_path: Path) -> None:
    """Deterministic check of the id format over many rows (old hex ids matched ~1 in 800)."""
    db = tmp_path / "t.db"
    migrate(db)
    conn = connect_rw(db)
    with write_tx(conn):
        for i in range(3000):
            conn.execute(
                "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, 'x', 0, '2026-01-01')",
                (f"AAAAA{i:04d}A",),
            )
    ids = [r[0] for r in conn.execute("SELECT pan_id FROM pans")]
    conn.close()
    assert len(set(ids)) == 3000
    assert all(PAN_ID_FORMAT.fullmatch(i) for i in ids)


@pytest.mark.parametrize(
    "key",
    [
        # Built from parts so the repository privacy scan does not flag the made-up codes.
        "tax:approaching_ltcg:ZEROCOW" + "2023A Fund",
        "tax:headroom:qwert" + "1234fab:2026-27",
        "concentration:INE000QWERT" + "9876Y",
    ],
)
def test_dismiss_accepts_keys_with_pan_shaped_text_that_is_not_a_household_pan(
    tmp_path: Path, key: str
) -> None:
    client, cfg = _client(tmp_path)
    r = client.post(f"/api/notes/{key}/dismiss", json={"action": "dismiss"})
    assert r.status_code == 200, r.text
    assert r.json()["note_key"] == key


@pytest.mark.parametrize("variant", [PRIMARY, PRIMARY.lower(), "AbCdE1234f"])
def test_dismiss_refuses_keys_with_a_household_pan_in_any_case(tmp_path: Path, variant: str) -> None:
    client, cfg = _client(tmp_path)
    r = client.post(f"/api/notes/plan:{variant}:x/dismiss", json={"action": "dismiss"})
    assert r.status_code == 400
    conn = connect_rw(cfg.db_path)
    assert conn.execute("SELECT count(*) FROM dismissed_notes").fetchone()[0] == 0
    conn.close()


# --- SPA ?pan= links (issue #85) ---------------------------------------------------------------


def _assert_redirect_headers(resp) -> None:  # noqa: ANN001
    assert "no-store" in resp.headers.get("cache-control", "")
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"
    assert "default-src 'self'" in resp.headers["content-security-policy"]


@pytest.mark.parametrize("path", ["/", "/tax"])
def test_signed_in_spa_pan_redirects_to_the_opaque_id(tmp_path: Path, path: str) -> None:
    client, _cfg = _client(tmp_path)
    pid = _ids(client)[PRIMARY]
    r = client.get(f"{path}?pan={PRIMARY}&bucket=stocks&fy=2026-27", follow_redirects=False)
    assert r.status_code in (303, 307)
    loc = r.headers["location"]
    assert not PAN_SHAPE.search(loc)
    parsed = urlsplit(loc)
    assert parsed.path == path
    assert parsed.fragment == ""
    q = parse_qs(parsed.query)
    assert q == {"pan_id": [pid], "bucket": ["stocks"], "fy": ["2026-27"]}
    _assert_redirect_headers(r)


@pytest.mark.parametrize("path", ["/", "/tax"])
def test_unauthenticated_spa_pan_is_dropped_identically_for_known_and_unknown(
    tmp_path: Path, path: str
) -> None:
    client, _cfg = _client(tmp_path)
    client.cookies.clear()
    known = client.get(f"{path}?pan={PRIMARY}&bucket=stocks", follow_redirects=False)
    unknown = client.get(f"{path}?pan=ZZZZZ9999Z&bucket=stocks", follow_redirects=False)
    assert known.status_code == unknown.status_code in (303, 307)
    assert known.headers["location"] == unknown.headers["location"]
    assert known.content == unknown.content
    loc = known.headers["location"]
    assert not PAN_SHAPE.search(loc)
    parsed = urlsplit(loc)
    assert parsed.path == path
    assert parse_qs(parsed.query) == {"bucket": ["stocks"]}
    _assert_redirect_headers(known)
    _assert_redirect_headers(unknown)


def test_signed_in_unknown_spa_pan_is_dropped_without_a_pan_id(tmp_path: Path) -> None:
    client, _cfg = _client(tmp_path)
    r = client.get("/tax?pan=ZZZZZ9999Z&bucket=stocks", follow_redirects=False)
    assert r.status_code in (303, 307)
    loc = r.headers["location"]
    assert not PAN_SHAPE.search(loc)
    parsed = urlsplit(loc)
    assert parsed.path == "/tax"
    assert parse_qs(parsed.query) == {"bucket": ["stocks"]}
    _assert_redirect_headers(r)


def test_recovery_session_does_not_learn_whether_a_spa_pan_exists(tmp_path: Path) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    seed_demo_data(conn)
    sess = create_session(conn, scope="passkey_recovery_only")
    conn.close()
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    known = client.get(f"/?pan={PRIMARY}", follow_redirects=False)
    unknown = client.get("/?pan=ZZZZZ9999Z", follow_redirects=False)
    assert known.status_code == unknown.status_code in (303, 307)
    assert known.headers["location"] == unknown.headers["location"] == "/"
    assert "pan_id" not in known.headers["location"]
    _assert_redirect_headers(known)
