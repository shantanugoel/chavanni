"""Tax rate labels and FY defaults come from the dated rule table (issue #53)."""

from __future__ import annotations

import re
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.core import clock
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.core.tax.rules import RULE_VERSION, fy_tax_labels
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

ROOT = Path(__file__).resolve().parents[1]


def test_fy_labels_follow_the_dated_rule_table() -> None:
    # Before the 23 July 2024 split.
    old = fy_tax_labels("2023-24")
    assert old.fy == "2023-24"
    assert old.rule_version == RULE_VERSION
    assert old.status == "verified"
    assert old.stcg_111a_rate_label == "15%"
    assert old.ltcg_112a_rate_label == "10%"
    assert "15%" in old.stcg_111a_label
    assert "10%" in old.ltcg_112a_label
    assert "1,00,000" in old.ltcg_112a_exemption_label
    assert "20%" not in old.stcg_111a_rate_label
    assert "12.5%" not in old.ltcg_112a_rate_label

    # The split year has both rates and the date in the label.
    split = fy_tax_labels("2024-25")
    assert split.status == "verified"
    assert "15%" in split.stcg_111a_rate_label
    assert "20%" in split.stcg_111a_rate_label
    assert "23 Jul 2024" in split.stcg_111a_rate_label
    assert "10%" in split.ltcg_112a_rate_label
    assert "12.5" in split.ltcg_112a_rate_label
    assert "23 Jul 2024" in split.ltcg_112a_rate_label
    assert "1,25,000" in split.ltcg_112a_exemption_label
    # The exemption applies to the whole of FY 2024-25.
    assert "1,25,000" in split.ltcg_112a_exemption_label

    # After the split, and under the 2025 Act from tax year 2026-27.
    for fy in ("2025-26", "2026-27"):
        new = fy_tax_labels(fy)
        assert new.status == "verified"
        assert new.stcg_111a_rate_label == "20%"
        assert new.ltcg_112a_rate_label == "12.5%"
        assert "1,25,000" in new.ltcg_112a_exemption_label
        assert "12.5%" in new.ltcg_112_label

    # FY 2017-18 long-term equity gains were exempt under s.10(38).
    oldest = fy_tax_labels("2017-18")
    assert oldest.status == "verified"
    assert oldest.stcg_111a_rate_label == "15%"
    assert "10(38)" in oldest.ltcg_112a_label
    # gains.py still taxes these at 10% (#23), so the label has to say so beside the figure.
    assert "still estimated at 10%" in oldest.ltcg_112a_label
    assert "exempt" in oldest.ltcg_112a_label.lower()
    assert "not verified" not in oldest.ltcg_112a_label.lower()

    # Years outside the verified rule table are explicitly not verified, never guessed.
    for fy in ("2015-16", "2027-28"):
        unknown = fy_tax_labels(fy)
        assert unknown.status == "not_verified"
        assert "not verified" in unknown.stcg_111a_label.lower()
        assert "not verified" in unknown.stcg_111a_rate_label.lower()
        assert "not verified" in unknown.ltcg_112a_label.lower()
        assert "not verified" in unknown.ltcg_112a_exemption_label.lower()
        assert "%" not in unknown.stcg_111a_rate_label
        assert "%" not in unknown.ltcg_112a_rate_label

    with pytest.raises(ValueError):
        fy_tax_labels("2026-2027")
    with pytest.raises(ValueError):
        fy_tax_labels("2026-28")


def _client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(clock, "now_utc", lambda: datetime(2026, 12, 1, 6, 0, tzinfo=UTC))
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    sess = create_session(conn, scope="full")
    conn.close()
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    return client


def test_api_exposes_labels_for_the_selected_fy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _client(tmp_path, monkeypatch)

    other_cfg = Config.load(data_dir=tmp_path / "other", config_dir=tmp_path / "cfg2")
    other_cfg.ensure_dirs()
    migrate(other_cfg.db_path)
    unauth = TestClient(create_app(other_cfg))
    assert unauth.get("/api/tax-labels?fy=2023-24").status_code == 401
    assert client.get("/api/tax-labels?fy=2023-24").status_code == 200

    r = client.get("/api/tax-labels?fy=2023-24")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["fy"] == "2023-24"
    assert body["rule_version"] == RULE_VERSION
    assert body["status"] == "verified"
    assert body["stcg_111a_rate_label"] == "15%"
    assert "15%" in body["stcg_111a_label"]
    assert "10%" in body["ltcg_112a_label"]

    split = client.get("/api/tax-labels?fy=2024-25").json()
    assert "15%" in split["stcg_111a_label"] and "20%" in split["stcg_111a_label"]
    assert "23 Jul 2024" in split["stcg_111a_label"]
    assert "10%" in split["ltcg_112a_label"] and "12.5" in split["ltcg_112a_label"]

    after = client.get("/api/tax-labels?fy=2026-27").json()
    assert "20%" in after["stcg_111a_label"]
    assert "12.5" in after["ltcg_112a_label"]
    assert after["status"] == "verified"

    # No `fy` uses the current IST FY, not a hard-coded label.
    default = client.get("/api/tax-labels")
    assert default.status_code == 200
    assert default.json()["fy"] == "2026-27"

    # An uncovered year returns an explicit not-verified label instead of a guessed rate.
    unknown = client.get("/api/tax-labels?fy=2027-28")
    assert unknown.status_code == 200
    assert unknown.json()["status"] == "not_verified"
    assert "not verified" in unknown.json()["stcg_111a_label"].lower()
    assert "not verified" in unknown.json()["ltcg_112a_label"].lower()

    bad = client.get("/api/tax-labels?fy=not-a-year")
    assert bad.status_code == 400


def test_frontend_has_no_hard_coded_fy_or_rate_label() -> None:
    offenders: list[str] = []
    for path in sorted((ROOT / "frontend" / "src").rglob("*")):
        if path.suffix not in (".ts", ".tsx"):
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(r"""(?:\bFY\s+|[\"'`])\d{4}-\d{2}""", text):
            offenders.append(str(path.relative_to(ROOT)))
    assert offenders == [], offenders

    info = (ROOT / "frontend" / "src" / "components" / "common" / "InfoTip.tsx").read_text(
        encoding="utf-8"
    )
    assert "20%" not in info
    assert "12.5%" not in info
    assert "₹1.25" not in info
    assert "₹1,25,000" not in info


def test_frontend_current_ist_fy_fallback() -> None:
    node = shutil.which("node")
    assert node is not None
    script = r"""
import assert from "node:assert/strict";
import { currentFyIst } from "./frontend/src/lib/istDate.ts";
assert.equal(currentFyIst(new Date("2026-03-31T17:00:00Z")), "2025-26"); // 22:30 IST, 31 Mar
assert.equal(currentFyIst(new Date("2026-03-31T20:00:00Z")), "2026-27"); // 01:30 IST, 1 Apr
assert.equal(currentFyIst(new Date("2026-12-01T06:00:00Z")), "2026-27");
assert.equal(currentFyIst(new Date("2027-03-31T20:00:00Z")), "2027-28");
"""
    result = subprocess.run(
        [node, "--input-type=module", "-e", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
