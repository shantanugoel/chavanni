"""Browser security headers on the page, the API and static files (issue #31)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.core.seed_demo import seed_demo_data
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name
from chavanni.web.routes import spa as spa_mod


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<!doctype html><title>x</title><div id=root></div>")
    (static / "assets" / "app.js").write_text("console.log(1)")
    (static / "assets" / "app.css").write_text("body{color:red}")
    monkeypatch.setattr(spa_mod, "STATIC_DIR", static)
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    try:
        seed_demo_data(conn)
        sess = create_session(conn, scope="full")
    finally:
        conn.close()
    c = TestClient(create_app(cfg), base_url="https://localhost")
    c.cookies.set(session_cookie_name(cfg), sess.session_id)
    return c


def _csp(resp) -> dict[str, list[str]]:  # noqa: ANN001
    raw = resp.headers["content-security-policy"]
    out: dict[str, list[str]] = {}
    for part in raw.split(";"):
        bits = part.split()
        if bits:
            out[bits[0]] = bits[1:]
    return out


def _assert_browser_headers(resp) -> None:  # noqa: ANN001
    h = resp.headers
    csp = _csp(resp)
    assert csp["default-src"] == ["'self'"]
    assert csp["script-src"] == ["'self'"]  # no inline scripts, no eval
    assert csp["object-src"] == ["'none'"]
    assert csp["base-uri"] == ["'self'"]
    assert csp["form-action"] == ["'self'"]
    assert csp["frame-ancestors"] == ["'none'"]
    assert "'self'" in csp["connect-src"]
    assert "'unsafe-eval'" not in h["content-security-policy"]
    assert h["x-content-type-options"] == "nosniff"
    assert h["x-frame-options"] == "DENY"
    assert h["referrer-policy"] in ("no-referrer", "same-origin", "strict-origin-when-cross-origin")


def test_page_has_security_headers(client: TestClient) -> None:
    for path in ("/", "/holdings", "/some/spa/route"):
        r = client.get(path)
        assert r.status_code == 200
        assert "<div id=root>" in r.text
        _assert_browser_headers(r)


def test_api_has_security_headers_and_is_not_cacheable(client: TestClient) -> None:
    for path in ("/api/health", "/api/overview", "/api/holdings", "/api/meta", "/api/auth/status"):
        r = client.get(path)
        assert r.status_code == 200, path
        _assert_browser_headers(r)
        assert "no-store" in r.headers["cache-control"], path


def test_api_errors_and_downloads_are_not_cacheable(client: TestClient) -> None:
    missing = client.get("/api/does-not-exist")
    assert missing.status_code == 404
    assert "no-store" in missing.headers["cache-control"]
    _assert_browser_headers(missing)

    csv = client.get("/api/export/ledger.csv")
    assert csv.status_code == 200
    assert "no-store" in csv.headers["cache-control"]
    assert csv.headers["x-content-type-options"] == "nosniff"

    anon = TestClient(client.app, base_url="https://localhost")
    denied = anon.get("/api/overview")
    assert denied.status_code == 401
    assert "no-store" in denied.headers["cache-control"]
    _assert_browser_headers(denied)


def test_static_files_have_security_headers(client: TestClient) -> None:
    for path, kind in (("/assets/app.js", "javascript"), ("/assets/app.css", "css")):
        r = client.get(path)
        assert r.status_code == 200
        assert kind in r.headers["content-type"]
        _assert_browser_headers(r)
        # Hashed build output may be cached forever; only the API must not be.
        assert r.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert "no-store" not in r.headers.get("cache-control", "")


def test_spa_shell_revalidates_and_missing_scripts_are_404(client: TestClient) -> None:
    for path in ("/", "/holdings", "/tax?pan_id=p123456789012"):
        r = client.get(path)
        assert r.status_code == 200
        assert "<div id=root>" in r.text
        assert r.headers["cache-control"] == "no-cache"
        _assert_browser_headers(r)
    head = client.head("/")
    assert head.status_code == 200
    assert head.headers["cache-control"] == "no-cache"

    # An old tab asking for a chunk the new build replaced gets 404, not the HTML shell.
    for path in ("/assets/index-old.js", "/assets/missing-chunk.css", "/assets", "/old-entry.js"):
        for method in ("GET", "HEAD"):
            r = client.request(method, path)
            assert r.status_code == 404, (method, path, r.status_code)
            if method == "GET":
                assert "<div id=root>" not in r.text
            _assert_browser_headers(r)


def test_missing_assets_without_a_built_assets_folder_are_still_404(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><title>x</title><div id=root></div>")
    monkeypatch.setattr(spa_mod, "STATIC_DIR", static)
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    c = TestClient(create_app(cfg), base_url="https://localhost")
    assert c.get("/").status_code == 200
    missing = c.get("/assets/index-old.js")
    assert missing.status_code == 404
    assert "<div id=root>" not in missing.text


def test_mcp_endpoint_responses_have_headers(client: TestClient) -> None:
    r = client.post("/mcp", json={})
    assert r.status_code == 401
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "no-store" in r.headers["cache-control"]


def test_csp_allows_what_the_built_app_needs(client: TestClient) -> None:
    csp = _csp(client.get("/"))
    # Charts and Tailwind set inline style attributes (allowed), but no <style> element (#73);
    # fonts are served from the same origin.
    assert csp["style-src-attr"] == ["'unsafe-inline'"]
    assert csp["style-src"] == ["'self'"]
    assert "'self'" in csp["font-src"]
    assert "data:" in csp["img-src"]
