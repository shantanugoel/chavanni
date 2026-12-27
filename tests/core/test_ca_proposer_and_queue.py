"""End-to-end tests for built-in proposer, day-change adjustment, review queue hardening, Reconcile hint, and MCP PAN isolation."""

from __future__ import annotations

import io
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from chavanni.core.alert_rules import evaluate_alert_rules
from chavanni.core.alerts import alerts_status, list_alerts
from chavanni.core.change_sets import ChangeSetValidationError, canonical_ops_fingerprint
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.extensions.corporate_action_proposer import run_corporate_action_proposer
from chavanni.core.feeds.corporate_actions_nse import (
    ingest_nse_pr_zip_bytes,
    sync_nse_corporate_actions,
)
from chavanni.core.feeds.corporate_actions_sync import (
    run_corporate_actions_backfill,
    sync_corporate_actions_data,
)
from chavanni.core.feeds.nse_bhavcopy import BhavcopyRow, record_nse_bhavcopy_membership
from chavanni.core.ledger.corporate_actions import (
    CorporateActionConflict,
    create_action,
    parse_draft,
)
from chavanni.core.ledger.engine import (
    compute_holdings,
    compute_reconcile,
    compute_unmatched_sales,
    load_ledger,
)
from chavanni.core.ledger.quality import UNMATCHED_INDIAN_SHARE_SALE_NOTE
from chavanni.core.review_queue import (
    ReviewConflictError,
    approve_review_item,
    enqueue_change_set,
    get_review_item,
    list_review_items,
    preview_review_item,
    reject_review_item,
    undo_review_item,
)
from chavanni.core.settings import create_mcp_token, set_app_settings
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name


def _setup(tmp_path: Path):
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path, backup=False)
    conn = connect_rw(cfg.db_path)
    return cfg, conn


def _add_holding(
    conn,
    *,
    isin: str,
    symbol: str,
    qty: str = "10",
    price: str = "1000",
    trade_date: str = "2026-01-10",
    owner_pan: str | None = "ABCDE1234F",
    account_kind: str = "demat",
) -> tuple[int, int]:
    with write_tx(conn):
        if owner_pan:
            conn.execute(
                "INSERT OR IGNORE INTO pans (pan, pan_id, label, is_primary, created_at) VALUES (?, ?, ?, 1, '2026-01-01T00:00:00+00:00')",
                (owner_pan, f"p_{owner_pan[:5]}", f"Owner {owner_pan[:5]}"),
            )
        cur_a = conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) VALUES (?, 'Manual', ?, ?, '2026-01-01T00:00:00+00:00')",
            (account_kind, f"EXT-{symbol}-{owner_pan or 'MANUAL'}", owner_pan),
        )
        aid = int(cur_a.lastrowid)
        row_i = conn.execute("SELECT id FROM instruments WHERE isin = ?", (isin,)).fetchone()
        if row_i is not None:
            iid = int(row_i["id"])
        else:
            cur_i = conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency) VALUES ('equity', ?, ?, 'NSE', ?, 'INR')",
                (isin, symbol, f"{symbol} Ltd"),
            )
            iid = int(cur_i.lastrowid)
        amt = str(Decimal(qty) * Decimal(price))
        conn.execute(
            """
            INSERT INTO ledger_events (
                account_id, instrument_id, event_type, trade_date, quantity, price, amount, fees, source_kind, dedup_key, created_at
            ) VALUES (?, ?, 'BUY', ?, ?, ?, ?, '0', 'manual', ?, '2026-01-10T00:00:00+00:00')
            """,
            (aid, iid, trade_date, qty, price, amt, f"test:{aid}:{iid}:{trade_date}"),
        )
    return aid, iid


def _insert_feed(
    conn,
    *,
    source: str = "nse_pr_bc",
    exchange: str = "NSE",
    trade_date: str = "2026-12-23",
    ex_date: str = "2026-12-23",
    symbol: str,
    isin: str,
    new_isin: str | None = None,
    raw_purpose: str,
    event_category: str,
    prev_close: str | None = None,
    close_price: str | None = None,
    scrip_code: str | None = None,
) -> None:
    with write_tx(conn):
        conn.execute(
            """
            INSERT INTO corporate_action_feed (
                source, exchange, trade_date, ex_date, record_date, symbol, series,
                scrip_code, isin, new_isin, raw_purpose, event_category,
                prev_close, close_price, source_file, source_url, fetched_at, detail_json
            ) VALUES (?, ?, ?, ?, NULL, ?, 'EQ', ?, ?, ?, ?, ?, ?, ?, 'PR231226.zip/bc231226.csv',
                      'https://nsearchives.nseindia.com/PR231226.zip', '2026-12-23T14:00:00+00:00', '{}')
            """,
            (
                source,
                exchange,
                trade_date,
                ex_date,
                symbol,
                scrip_code,
                isin,
                new_isin,
                raw_purpose,
                event_category,
                prev_close,
                close_price,
            ),
        )


def test_ex_date_day_change_adjustment_and_bosch_20x_roundtrip(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    try:
        _aid, iid = _add_holding(conn, isin="INE323A01026", symbol="BOSCHLTD", qty="10", price="20000")
        with write_tx(conn):
            conn.execute(
                """
                INSERT INTO prices (instrument_id, as_of, source, price, prev_close, currency)
                VALUES (?, '2026-12-23', 'nse_bhavcopy', '1000.00', '20000.00', 'INR')
                """,
                (iid,),
            )

        _insert_feed(
            conn,
            symbol="BOSCHLTD",
            isin="INE323A01026",
            raw_purpose="BONUS 3:1 / FVSPLT FRM RS 10 TO RS 2",
            event_category="split_and_bonus",
            prev_close="20000.00",
            close_price="1000.00",
        )
        res = run_corporate_action_proposer(conn, as_of=date(2026, 12, 23))
        assert res["proposals_submitted"] == 1

        items = list_review_items(conn, state="pending")["items"]
        assert len(items) == 1
        item_id = items[0]["id"]
        detail = get_review_item(conn, item_id)
        # Standardized order: SPLIT -> BONUS
        ops = detail["options"][0]["operations"]
        assert [op["action_kind"] for op in ops] == ["SPLIT", "BONUS"]

        # Preview: 10 units -> 200 units
        prev = preview_review_item(conn, cfg, item_id, as_of=date(2026, 12, 23))
        assert prev["change_set_preview"]["can_apply"] is True
        imp = prev["change_set_preview"]["account_impacts"][0]
        assert imp["before_units"] == "10"
        assert imp["after_units"] == "200"

        # Approve
        approve_review_item(
            conn, cfg, item_id, preview_revision=prev["preview_revision"], as_of=date(2026, 12, 23)
        )
        # Valuation day change on ex-date must be 0% (NOT -95%!), while raw prices row is untouched!
        ledger = load_ledger(conn, as_of=date(2026, 12, 23))
        val = compute_holdings(ledger)[0]
        assert val.units == Decimal("200")
        assert val.market_value == Decimal("200000.00")
        assert val.day_change == Decimal("0")
        assert val.day_change_pct == Decimal("0")
        raw_px = conn.execute("SELECT price, prev_close FROM prices WHERE instrument_id = ?", (iid,)).fetchone()
        assert (raw_px["price"], raw_px["prev_close"]) == ("1000.00", "20000.00")

        # Undo restores 10 units cleanly!
        undo_review_item(conn, item_id)
        ledger_after = load_ledger(conn, as_of=date(2026, 12, 23))
        assert compute_holdings(ledger_after)[0].units == Decimal("10")
    finally:
        conn.close()


def test_proposer_manual_holdings_price_warning_needs_details_and_toggle(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    try:
        # Manual holding with owner_pan=None!
        _aid, iid = _add_holding(
            conn, isin="INE002A01018", symbol="RELIANCE", qty="5", owner_pan=None, account_kind="manual"
        )
        # Official NSE split with conflicting price ratio -> attaches price mismatch warning!
        _insert_feed(
            conn,
            symbol="RELIANCE",
            isin="INE002A01018",
            trade_date="2026-12-20",
            ex_date="2026-12-20",
            raw_purpose="FVSPLT FRM RS 10 TO RS 2",
            event_category="split",
            prev_close="1000.00",
            close_price="950.00",  # 1.05x instead of 5x -> >20% discrepancy
        )
        # Demerger -> "Needs details" notice
        _insert_feed(
            conn,
            symbol="RELIANCE",
            isin="INE002A01018",
            ex_date="2026-12-22",
            raw_purpose="DEMERGER OF NEWCO",
            event_category="demerger",
        )
        # Future ex-date -> skipped
        _insert_feed(
            conn,
            symbol="RELIANCE",
            isin="INE002A01018",
            ex_date="2026-12-29",
            raw_purpose="BONUS 1:1",
            event_category="bonus",
        )

        res = run_corporate_action_proposer(conn, as_of=date(2026, 12, 23))
        assert res["proposals_submitted"] == 1
        assert res["notices_submitted"] == 1

        items = list_review_items(conn, state="pending")["items"]
        assert len(items) == 2
        split_item = next(it for it in items if not it["needs_details"])
        notice_item = next(it for it in items if it["needs_details"])

        assert len(split_item["proposal_warnings"]) == 1
        assert "5" in split_item["proposal_warnings"][0]

        # Notice item cannot be approved (409 needs_details)
        n_prev = preview_review_item(conn, cfg, notice_item["id"], as_of=date(2026, 12, 23))
        assert n_prev["change_set_preview"]["can_apply"] is False
        assert n_prev["change_set_preview"]["needs_details"] is True
        with pytest.raises(ReviewConflictError) as exc_info:
            approve_review_item(
                conn,
                cfg,
                notice_item["id"],
                preview_revision=n_prev["preview_revision"],
                as_of=date(2026, 12, 23),
            )
        assert exc_info.value.code == "needs_details"

        # Recording the demerger directly resolves the pending notice!
        create_action(
            conn,
            parse_draft(
                instrument_id=iid,
                action_kind="DEMERGER",
                ex_date="2026-12-22",
                ratio_num="1",
                ratio_den="1",
                retained_cost_pct="90",
                new_isin="INE999D01011",
                new_name="NewCo Ltd",
            ),
        )
        assert get_review_item(conn, notice_item["id"])["state"] == "rejected"

        # Turning off proposer stops new proposals while preserving existing pending items.
        set_app_settings(conn, {"builtin_ca_proposer_enabled": "false"})
        _insert_feed(
            conn,
            symbol="RELIANCE",
            isin="INE002A01018",
            ex_date="2026-12-23",
            raw_purpose="BONUS 1:1",
            event_category="bonus",
        )
        res_off = run_corporate_action_proposer(conn, as_of=date(2026, 12, 23))
        assert res_off["skipped"] is True
        assert len(list_review_items(conn, state="pending")["items"]) == 1
    finally:
        conn.close()


def test_review_queue_multi_option_suppression_semantic_identity_and_mcp_block(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    try:
        _aid, _iid = _add_holding(conn, isin="INE111C01011", symbol="BSETEST", qty="10")

        # 1. Semantic identity: 10:2 == 5:1 and [BONUS, SPLIT] == [SPLIT, BONUS]
        fp1 = canonical_ops_fingerprint(
            [
                {"op": "corporate_action", "action_kind": "SPLIT", "isin": "INE111C01011", "ex_date": "2026-12-20", "ratio_num": "5", "ratio_den": "1"},
                {"op": "corporate_action", "action_kind": "BONUS", "isin": "INE111C01011", "ex_date": "2026-12-20", "ratio_num": "3", "ratio_den": "1"},
            ],
            conn=conn,
        )
        fp2 = canonical_ops_fingerprint(
            [
                {"op": "corporate_action", "action_kind": "BONUS", "isin": "INE111C01011", "ex_date": "2026-12-20", "ratio_num": "6", "ratio_den": "2"},
                {"op": "corporate_action", "action_kind": "SPLIT", "isin": "INE111C01011", "ex_date": "2026-12-20", "ratio_num": "10", "ratio_den": "2"},
            ],
            conn=conn,
        )
        assert fp1 == fp2

        # 2. BSE same-ISIN 2:1 price drop -> owner-choice (Split 2:1 vs Bonus 1:1)
        _insert_feed(
            conn,
            source="bse_bhavcopy",
            exchange="BSE",
            symbol="BSETEST",
            isin="INE111C01011",
            ex_date="2026-12-21",
            raw_purpose="BSE price ratio 2:1",
            event_category="price_ratio",
            prev_close="1000",
            close_price="500",
            scrip_code="500111",
        )
        run_corporate_action_proposer(conn, as_of=date(2026, 12, 23))
        items = list_review_items(conn, state="pending")["items"]
        assert len(items) == 1
        item_id = items[0]["id"]
        assert items[0]["inferred_from_prices"] is True
        assert items[0]["option_count"] == 2

        # Repeated run must NOT duplicate sources or clear preview_revision!
        prev = preview_review_item(conn, cfg, item_id, as_of=date(2026, 12, 23))
        run_corporate_action_proposer(conn, as_of=date(2026, 12, 23))
        detail = get_review_item(conn, item_id)
        assert detail["source_count"] == 1
        assert detail["preview_revision"] == prev["preview_revision"]

        # Official MCP agent proposing matching BONUS merges into the pending choice item!
        enqueue_change_set(
            conn,
            operations=[
                {"action_kind": "BONUS", "isin": "INE111C01011", "ex_date": "2026-12-21", "ratio_num": "1", "ratio_den": "1"}
            ],
            producer="mcp_token:99",
            producer_label="External Agent",
        )
        assert len(list_review_items(conn, state="pending")["items"]) == 1
        merged_detail = get_review_item(conn, item_id)
        assert merged_detail["source_count"] == 2
        # Bonus option is now corroborated (not inferred), Split option stays inferred!
        by_kind = {opt["operations"][0]["action_kind"]: opt for opt in merged_detail["options"]}
        assert by_kind["BONUS"]["inferred_from_prices"] is False
        assert by_kind["SPLIT"]["inferred_from_prices"] is True

        # Rejecting multi-option choice suppresses identical re-submission across producers!
        reject_review_item(conn, item_id, reason="Neither")
        enqueue_change_set(
            conn,
            operations=[{"action_kind": "SPLIT", "isin": "INE111C01011", "ex_date": "2026-12-21", "ratio_num": "2", "ratio_den": "1"}],
            choices=[
                {"id": "s", "label": "Split 2:1", "operations": [{"action_kind": "SPLIT", "isin": "INE111C01011", "ex_date": "2026-12-21", "ratio_num": "2", "ratio_den": "1"}]},
                {"id": "b", "label": "Bonus 1:1", "operations": [{"action_kind": "BONUS", "isin": "INE111C01011", "ex_date": "2026-12-21", "ratio_num": "1", "ratio_den": "1"}]},
            ],
            producer="mcp_token:100",
            producer_label="Another Agent",
        )
        assert len(list_review_items(conn, state="pending")["items"]) == 0

        # 3. Public enqueue_change_set (MCP path) explicitly disallows corporate_action_notice!
        with pytest.raises(ChangeSetValidationError, match="not allowed"):
            enqueue_change_set(
                conn,
                operations=[
                    {
                        "op": "corporate_action_notice",
                        "notice_kind": "DEMERGER",
                        "isin": "INE111C01011",
                        "ex_date": "2026-12-22",
                        "purpose_text": "DEMERGER",
                    }
                ],
                producer="mcp_token:1",
                producer_label="External Agent",
            )
    finally:
        conn.close()


def test_reconcile_clean_ratio_hint_is_read_only_and_ignores_non_clean(tmp_path: Path) -> None:
    _cfg, conn = _setup(tmp_path)
    try:
        aid, iid = _add_holding(conn, isin="INE002A01018", symbol="RELIANCE", qty="20")
        with write_tx(conn):
            cur_f = conn.execute(
                """
                INSERT INTO import_files (filename, sha256, source_kind, parser_version, status, imported_at)
                VALUES ('cdsl.pdf', 'deadbeef1234', 'cdsl_dpc9', '1', 'committed', '2026-12-20T00:00:00+00:00')
                """
            )
            fid = int(cur_f.lastrowid)
            conn.execute(
                """
                INSERT INTO statement_snapshots (
                    account_id, instrument_id, as_of, reported_units, reported_value, source_kind, import_file_id
                ) VALUES (?, ?, '2026-12-20', '100', '100000', 'cdsl_dpc9', ?)
                """,
                (aid, iid, fid),
            )
        ledger = load_ledger(conn, as_of=date(2026, 12, 23))
        rows = compute_reconcile(ledger)
        assert len(rows) == 1
        assert rows[0].status == "mismatch"
        assert rows[0].corporate_action_hint is not None
        assert "5×" in rows[0].corporate_action_hint
        assert "5:1 split or 4:1 bonus" in rows[0].corporate_action_hint
        # Never creates a review_items proposal!
        assert conn.execute("SELECT COUNT(*) FROM review_items").fetchone()[0] == 0
    finally:
        conn.close()


def test_consent_switch_enforced_on_sync_and_backfill(tmp_path: Path) -> None:
    _cfg, conn = _setup(tmp_path)
    try:
        set_app_settings(conn, {"sched_sync_corporate_actions_enabled": "false"})
        res = sync_corporate_actions_data(conn, as_of=date(2026, 12, 23))
        assert res["skipped"] is True
        assert res["data_date"] is None
        with pytest.raises(RuntimeError, match="Corporate-action data sync is off"):
            run_corporate_actions_backfill(conn, date(2026, 12, 1), date(2026, 12, 2))
    finally:
        conn.close()


def test_mcp_get_corporate_action_feed_and_pan_bse_isolation(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    try:
        # PAN A holds NSE share INFY; PAN B holds BSE-only share BSEONLY
        _add_holding(conn, isin="INE009A01021", symbol="INFY", owner_pan="ABCDE1234F")
        _add_holding(conn, isin="INE999B01015", symbol="BSEONLY", owner_pan="FGHIJ5678K")
        record_nse_bhavcopy_membership(
            conn,
            [BhavcopyRow(date(2026, 12, 22), "INFY", "EQ", "INE009A01021", Decimal("1500"), Decimal("1490"))],
        )
        _insert_feed(
            conn,
            source="nse_pr_bc",
            exchange="NSE",
            symbol="INFY",
            isin="INE009A01021",
            raw_purpose="BONUS 1:1",
            event_category="bonus",
        )
        _insert_feed(
            conn,
            source="bse_bhavcopy",
            exchange="BSE",
            symbol="BSEONLY",
            isin="INE999B01015",
            raw_purpose="BSE price ratio 2:1",
            event_category="price_ratio",
            prev_close="1000",
            close_price="500",
            scrip_code="500999",
        )
        with write_tx(conn):
            conn.execute(
                """
                INSERT INTO job_runs (job_name, status, started_at, finished_at, summary, error)
                VALUES (
                    'sync-corporate-actions', 'failed',
                    '2026-12-22T14:00:00+00:00', '2026-12-22T14:00:05+00:00',
                    '{"data_date":"2026-12-22","bse":{"bse_only_count":1},"proposer":{"proposals_submitted":1}}',
                    'RuntimeError: BSE download failed: HTTP 403'
                )
                """
            )

        pan_a_id = conn.execute("SELECT pan_id FROM pans WHERE pan = 'ABCDE1234F'").fetchone()["pan_id"]
        _, _, tok_a = create_mcp_token(conn, "PAN A", allowed_pan_ids=[pan_a_id])

        app = create_app(cfg)
        with TestClient(app, base_url="https://localhost") as client:
            headers = {
                "Authorization": f"Bearer {tok_a}",
                "Accept": "application/json, text/event-stream",
            }
            # 1. Even with held_only=False, PAN A must NEVER see PAN B's conditional BSE row!
            r_feed = client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "get_corporate_action_feed",
                        "arguments": {"held_only": False},
                    },
                },
            )
            assert r_feed.status_code == 200
            body_text = r_feed.text
            assert "INE999B01015" not in body_text
            assert "BSEONLY" not in body_text
            assert "HTTP 403" not in body_text
            assert "INE009A01021" in body_text

            # 2. get_job_status must NOT leak PAN B's BSE counts/errors to PAN A!
            r_jobs = client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "get_job_status", "arguments": {}},
                },
            )
            assert r_jobs.status_code == 200
            assert "bse_only_count" not in r_jobs.text
            assert "HTTP 403" not in r_jobs.text
    finally:
        conn.close()


def test_format_reconcile_ratio_hint_preserves_integer_trailing_zeros() -> None:
    from chavanni.core.feeds.ca_ratios import format_reconcile_ratio_hint, match_clean_unit_ratio

    for rep, cmp_, expected_pair in (
        (Decimal("100"), Decimal("20"), "(100 vs 20)"),
        (Decimal("100.50"), Decimal("20.10"), "(100.5 vs 20.1)"),
        (Decimal("1000"), Decimal("200"), "(1000 vs 200)"),
    ):
        m = match_clean_unit_ratio(rep, cmp_)
        assert m is not None
        hint = format_reconcile_ratio_hint(rep, cmp_, m)
        assert expected_pair in hint, hint


def _ingest_consolidation(conn, *, trade_date: date, ex_date: str) -> None:
    """NSE's row for a ₹1 to ₹10 consolidation, in the file of one day."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            f"bc{trade_date:%d%m%y}.csv",
            "SERIES,SYMBOL,RECORD_DT,EX_DT,PURPOSE\n"
            f"EQ,MITTAL,15/12/2026,{ex_date},CNSLDATNRE1 TO RS10\n",
        )
    ingest_nse_pr_zip_bytes(
        conn,
        trade_date=trade_date,
        pr_zip_bytes=buf.getvalue(),
        bhavcopy_rows=[
            BhavcopyRow(trade_date, "MITTAL", "EQ", "INE997Y01027", Decimal("1.2"), Decimal("1.1"))
        ],
    )


def test_an_action_with_only_a_record_date_asks_for_details(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    try:
        _add_holding(conn, isin="INE997Y01027", symbol="MITTAL")
        _ingest_consolidation(conn, trade_date=date(2026, 12, 15), ex_date="")
        run_corporate_action_proposer(conn, as_of=date(2026, 12, 15))
        # It is in the Inbox, but nothing is proposed: the ex-date is not known.
        [item] = list_review_items(conn, state="pending")["items"]
        assert "record date 2026-12-15" in item["title"]
        [op] = get_review_item(conn, item["id"])["options"][0]["operations"]
        assert (op["op"], op["notice_kind"]) == ("corporate_action_notice", "UNPARSEABLE")

        client = TestClient(create_app(cfg), base_url="https://localhost")
        client.cookies.set(session_cookie_name(cfg), create_session(conn).session_id)
        rows = client.get("/api/corporate-action-feed").json()["rows"]
        assert [(r["ex_date"], r["record_date"]) for r in rows] == [(None, "2026-12-15")]
    finally:
        conn.close()


@pytest.mark.parametrize("ex_day", [14, 15])
@pytest.mark.parametrize("newest_first", [False, True])
def test_a_file_with_the_ex_date_wins_whichever_is_read_first(
    tmp_path: Path, newest_first: bool, ex_day: int
) -> None:
    cfg, conn = _setup(tmp_path)
    try:
        _add_holding(conn, isin="INE997Y01027", symbol="MITTAL")
        files = [(date(2026, 12, 11), ""), (date(2026, 12, 14), f"{ex_day}/12/2026")]
        for trade_date, ex_date in reversed(files) if newest_first else files:
            _ingest_consolidation(conn, trade_date=trade_date, ex_date=ex_date)
            run_corporate_action_proposer(conn, as_of=date(2026, 12, 15))
            if len(list_review_items(conn)["items"]) == 1:
                evaluate_alert_rules(conn, cfg, today=date(2026, 12, 15))
        # The proposal takes the place of the "needs details" notice, whose alert closes with it.
        [item] = list_review_items(conn, state="pending")["items"]
        about = [a for a in list_alerts(conn)["alerts"] if a["rule_id"] == "corporate_action_review"]
        assert all(a["dedup_key"].endswith(f":{item['id']}") for a in about)
        [op] = get_review_item(conn, item["id"])["options"][0]["operations"]
        assert (op["action_kind"], op["ratio_num"], op["ratio_den"]) == ("SPLIT", "1", "10")
        assert op["ex_date"] == f"2026-12-{ex_day}"
    finally:
        conn.close()


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_the_alert_about_an_item_closes_with_it_and_is_counted_once(tmp_path: Path, decision: str) -> None:
    cfg, conn = _setup(tmp_path)
    try:
        _add_holding(conn, isin="INE111A01011", symbol="ALPHA")
        _insert_feed(
            conn, symbol="ALPHA", isin="INE111A01011", raw_purpose="BONUS 1:1", event_category="bonus"
        )
        day = date(2026, 12, 23)
        run_corporate_action_proposer(conn, as_of=day)
        evaluate_alert_rules(conn, cfg, today=day)
        active, not_about_items, _version = alerts_status(conn)
        assert active == not_about_items + 1
        [item] = list_review_items(conn, state="pending")["items"]
        if decision == "approve":
            revision = preview_review_item(conn, cfg, item["id"], as_of=day)["preview_revision"]
            approve_review_item(conn, cfg, item["id"], preview_revision=revision, as_of=day)
        else:
            reject_review_item(conn, item["id"])
        assert alerts_status(conn)[:2] == (not_about_items, not_about_items)
    finally:
        conn.close()


def test_a_newly_recognised_kind_does_not_repeat_a_notice(tmp_path: Path) -> None:
    _cfg, conn = _setup(tmp_path)
    try:
        _add_holding(conn, isin="INE111A01011", symbol="ALPHA")
        feed = {"symbol": "ALPHA", "isin": "INE111A01011", "raw_purpose": "RGHTS 1:4"}
        _insert_feed(conn, **feed, event_category="other_unparsed")
        run_corporate_action_proposer(conn, as_of=date(2026, 12, 23))
        with write_tx(conn):
            conn.execute("UPDATE corporate_action_feed SET event_category = 'rights'")
        run_corporate_action_proposer(conn, as_of=date(2026, 12, 23))
        assert len(list_review_items(conn, state="pending")["items"]) == 1
    finally:
        conn.close()


def test_day2_nse_bc_relisting_no_retry_conflict_and_no_preview_churn(tmp_path: Path) -> None:
    def _pr_zip(name: str, csv_text: str) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(name, csv_text.encode("utf-8"))
        return buf.getvalue()

    cfg, conn = _setup(tmp_path)
    try:
        _add_holding(conn, isin="INE009A01021", symbol="INFY", qty="10")
        csv_text = "SERIES,SYMBOL,RECORD_DT,EX_DT,PURPOSE\nEQ,INFY,2026-12-22,2026-12-22,BONUS 1:1\n"
        bhav = [BhavcopyRow(date(2026, 12, 20), "INFY", "EQ", "INE009A01021", Decimal("1500"), Decimal("1490"))]

        # Day 1 ingestion + proposer + owner preview
        ingest_nse_pr_zip_bytes(conn, trade_date=date(2026, 12, 20), pr_zip_bytes=_pr_zip("bc201226.csv", csv_text), bhavcopy_rows=bhav)
        run_corporate_action_proposer(conn, as_of=date(2026, 12, 22))
        items = list_review_items(conn, state="pending")["items"]
        assert len(items) == 1
        item_id = items[0]["id"]
        prev = preview_review_item(conn, cfg, item_id, as_of=date(2026, 12, 22))

        # Day 2 re-listing (different PR filename/URL, unchanged action): must NOT crash or churn!
        ingest_nse_pr_zip_bytes(conn, trade_date=date(2026, 12, 21), pr_zip_bytes=_pr_zip("bc211226.csv", csv_text), bhavcopy_rows=bhav)
        run_corporate_action_proposer(conn, as_of=date(2026, 12, 22))
        detail = get_review_item(conn, item_id)
        assert detail["source_count"] == 1
        assert detail["preview_revision"] == prev["preview_revision"]
        # Zero false price-mismatch warning from pre-ex day bhavcopy!
        assert detail["proposal_warnings"] == []
    finally:
        conn.close()


def test_multi_option_rejection_suppresses_single_option_and_reordered_resubmission(tmp_path: Path) -> None:
    _cfg, conn = _setup(tmp_path)
    try:
        _add_holding(conn, isin="INE111C01011", symbol="BSETEST", qty="10")
        split_op = {"action_kind": "SPLIT", "isin": "INE111C01011", "ex_date": "2026-12-21", "ratio_num": "2", "ratio_den": "1"}
        bonus_op = {"action_kind": "BONUS", "isin": "INE111C01011", "ex_date": "2026-12-21", "ratio_num": "1", "ratio_den": "1"}

        enqueue_change_set(
            conn,
            operations=[split_op],
            choices=[
                {"id": "split", "label": "Split 2:1", "operations": [split_op]},
                {"id": "bonus", "label": "Bonus 1:1", "operations": [bonus_op]},
            ],
            producer="builtin:corporate_actions",
            producer_label="Built-in",
        )
        item_id = list_review_items(conn, state="pending")["items"][0]["id"]
        reject_review_item(conn, item_id, reason="Neither")

        # Subsequent single-option BONUS submission (different primary dedup_key!) must be suppressed!
        enqueue_change_set(
            conn,
            operations=[bonus_op],
            producer="mcp_token:5",
            producer_label="External Agent",
        )
        # Reordered multi-option [BONUS, SPLIT] must ALSO be suppressed!
        enqueue_change_set(
            conn,
            operations=[bonus_op],
            choices=[
                {"id": "b", "label": "Bonus 1:1", "operations": [bonus_op]},
                {"id": "s", "label": "Split 2:1", "operations": [split_op]},
            ],
            producer="mcp_token:6",
            producer_label="Another Agent",
        )
        assert list_review_items(conn, state="pending")["items"] == []
    finally:
        conn.close()


def test_recorded_demerger_suppression_and_distinct_same_day_demerger_disambiguation(tmp_path: Path) -> None:
    _cfg, conn = _setup(tmp_path)
    try:
        _aid, iid = _add_holding(conn, isin="INE002A01018", symbol="PARENT", qty="10")
        _insert_feed(
            conn,
            symbol="PARENT",
            isin="INE002A01018",
            ex_date="2026-12-22",
            raw_purpose="DEMERGER OF ALPHA HOTELS",
            event_category="demerger",
        )
        _insert_feed(
            conn,
            symbol="PARENT",
            isin="INE002A01018",
            ex_date="2026-12-22",
            raw_purpose="DEMERGER OF BETA FINANCE",
            event_category="demerger",
        )
        run_corporate_action_proposer(conn, as_of=date(2026, 12, 23))
        pending = list_review_items(conn, state="pending")["items"]
        assert len(pending) == 2

        # Recording Alpha Hotels demerger resolves ONLY Alpha's notice; Beta's notice stays pending!
        create_action(
            conn,
            parse_draft(
                instrument_id=iid,
                action_kind="DEMERGER",
                ex_date="2026-12-22",
                ratio_num="1",
                ratio_den="1",
                retained_cost_pct="80",
                new_isin="INE888A01011",
                new_name="Alpha Hotels Ltd",
            ),
        )
        pending_after = list_review_items(conn, state="pending")["items"]
        assert len(pending_after) == 1
        beta_detail = get_review_item(conn, pending_after[0]["id"])
        assert "BETA FINANCE" in beta_detail["options"][0]["operations"][0]["purpose_text"]

        # Re-running proposer suppresses Alpha (already recorded) and keeps only Beta!
        run_corporate_action_proposer(conn, as_of=date(2026, 12, 23))
        assert len(list_review_items(conn, state="pending")["items"]) == 1
    finally:
        conn.close()


def test_partially_recorded_compound_title_and_extra_day_change_cases(tmp_path: Path) -> None:
    _cfg, conn = _setup(tmp_path)
    try:
        # 1. Partially recorded compound: SPLIT 5:1 already saved -> title only names Bonus 3:1
        _aid, iid = _add_holding(conn, isin="INE323A01026", symbol="BOSCHLTD", qty="10", price="20000")
        create_action(
            conn,
            parse_draft(
                instrument_id=iid,
                action_kind="SPLIT",
                ex_date="2026-12-23",
                ratio_num="5",
                ratio_den="1",
            ),
        )
        _insert_feed(
            conn,
            symbol="BOSCHLTD",
            isin="INE323A01026",
            ex_date="2026-12-23",
            raw_purpose="BONUS 3:1 / FVSPLT FRM RS 10 TO RS 2",
            event_category="split_and_bonus",
        )
        run_corporate_action_proposer(conn, as_of=date(2026, 12, 23))
        items = list_review_items(conn, state="pending")["items"]
        assert len(items) == 1
        assert "Bonus 3:1" in items[0]["title"]
        assert "Split" not in items[0]["title"]

        # 2. Single BONUS 1:1 day change on ex-date (1000 -> 500 = 0%) and non-ex-date (500 -> 525 = +5%)
        _aid2, iid_b = _add_holding(conn, isin="INE777A01011", symbol="BONCO", qty="10", price="1000")
        create_action(
            conn,
            parse_draft(instrument_id=iid_b, action_kind="BONUS", ex_date="2026-12-22", ratio_num="1", ratio_den="1"),
        )
        with write_tx(conn):
            conn.execute(
                "INSERT INTO prices (instrument_id, as_of, source, price, prev_close, currency) VALUES (?, '2026-12-22', 'nse_bhavcopy', '500.00', '1000.00', 'INR')",
                (iid_b,),
            )
            conn.execute(
                "INSERT INTO prices (instrument_id, as_of, source, price, prev_close, currency) VALUES (?, '2026-12-23', 'nse_bhavcopy', '525.00', '500.00', 'INR')",
                (iid_b,),
            )
        val_ex = next(h for h in compute_holdings(load_ledger(conn, as_of=date(2026, 12, 22))) if h.instrument_id == iid_b)
        assert val_ex.day_change == Decimal("0")
        assert val_ex.day_change_pct == Decimal("0")

        val_next = next(h for h in compute_holdings(load_ledger(conn, as_of=date(2026, 12, 23))) if h.instrument_id == iid_b)
        assert val_next.day_change == Decimal("500.00")
        assert val_next.day_change_pct == Decimal("5")

        # 3. Reverse consolidation 1:5 on ex-date (prev 20 -> close 100 = 0% day change!)
        _aid3, iid_c = _add_holding(conn, isin="INE666A01011", symbol="CONSOL", qty="50", price="20")
        create_action(
            conn,
            parse_draft(instrument_id=iid_c, action_kind="SPLIT", ex_date="2026-12-22", ratio_num="1", ratio_den="5"),
        )
        with write_tx(conn):
            conn.execute(
                "INSERT INTO prices (instrument_id, as_of, source, price, prev_close, currency) VALUES (?, '2026-12-22', 'nse_bhavcopy', '100.00', '20.00', 'INR')",
                (iid_c,),
            )
        val_c = next(h for h in compute_holdings(load_ledger(conn, as_of=date(2026, 12, 22))) if h.instrument_id == iid_c)
        assert val_c.units == Decimal("10")
        assert val_c.day_change == Decimal("0")
        assert val_c.day_change_pct == Decimal("0")
    finally:
        conn.close()


def test_pan_a_mcp_responses_identical_with_or_without_pan_b_bse_failure(tmp_path: Path) -> None:
    import io
    import json
    import zipfile

    import httpx

    from chavanni.core.feeds.corporate_actions_sync import CorporateActionsPartialFailure

    def _run_world(root: Path, *, include_pan_b_bse: bool) -> dict[str, object]:
        cfg, conn = _setup(root)
        try:
            _add_holding(conn, isin="INE009A01021", symbol="INFY", owner_pan="ABCDE1234F")
            if include_pan_b_bse:
                _add_holding(conn, isin="INE999B01015", symbol="BSEONLY", owner_pan="FGHIJ5678K")
            set_app_settings(conn, {"sched_sync_corporate_actions_enabled": "true"})

            buf_pr = io.BytesIO()
            with zipfile.ZipFile(buf_pr, "w") as zf:
                zf.writestr(
                    "bc221226.csv",
                    "SERIES,SYMBOL,RECORD_DT,EX_DT,PURPOSE\nEQ,INFY,2026-12-22,2026-12-22,BONUS 1:1\n",
                )
            buf_bhav = io.BytesIO()
            with zipfile.ZipFile(buf_bhav, "w") as zf:
                zf.writestr(
                    "bhav.csv",
                    "TradDt,TckrSymb,SctySrs,ISIN,ClsPric,PrvsClsgPric\n"
                    "2026-12-22,INFY,EQ,INE009A01021,750,1500\n",
                )

            def handler(req: httpx.Request) -> httpx.Response:
                u = str(req.url)
                if "bseindia.com" in u:
                    return httpx.Response(403)
                if "PR221226.zip" in u:
                    return httpx.Response(200, content=buf_pr.getvalue())
                if "20261222" in u:
                    return httpx.Response(200, content=buf_bhav.getvalue())
                return httpx.Response(404)

            client = httpx.Client(transport=httpx.MockTransport(handler))
            try:
                summary = sync_corporate_actions_data(conn, client, as_of=date(2026, 12, 22))
                with write_tx(conn):
                    conn.execute(
                        "INSERT INTO job_runs (job_name, status, started_at, finished_at, summary) VALUES ('sync-corporate-actions', 'ok', '2026-12-22T14:00:00+00:00', '2026-12-22T14:00:05+00:00', ?)",
                        (json.dumps(summary),),
                    )
            except CorporateActionsPartialFailure as exc:
                with write_tx(conn):
                    conn.execute(
                        "INSERT INTO job_runs (job_name, status, started_at, finished_at, summary, error) VALUES ('sync-corporate-actions', 'failed', '2026-12-22T14:00:00+00:00', '2026-12-22T14:00:05+00:00', ?, ?)",
                        (json.dumps(exc.partial_summary), f"{type(exc).__name__}: {exc}"),
                    )

            pan_a_id = conn.execute("SELECT pan_id FROM pans WHERE pan = 'ABCDE1234F'").fetchone()["pan_id"]
            _, _, tok_a = create_mcp_token(conn, "PAN A", allowed_pan_ids=[pan_a_id])

            app = create_app(cfg)
            with TestClient(app, base_url="https://localhost") as tc:
                hdrs = {"Authorization": f"Bearer {tok_a}", "Accept": "application/json, text/event-stream"}

                def _call_mcp(name: str, args: dict):
                    resp = tc.post(
                        "/mcp",
                        headers=hdrs,
                        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}},
                    )
                    assert resp.status_code == 200
                    for line in resp.text.splitlines():
                        if line.startswith("data:"):
                            return json.loads(line[5:].strip())["result"]["structuredContent"]
                    return json.loads(resp.text)["result"]["structuredContent"]

                feed = _call_mcp("get_corporate_action_feed", {"held_only": False})
                jobs = _call_mcp("get_job_status", {})
                health = _call_mcp("get_data_health", {"as_of": "2026-12-22"})

                # Normalize timestamps that vary by wall-clock millisecond between the two runs.
                for r in feed["rows"]:
                    r["fetched_at"] = "T"
                feed["feed_status"]["last_success_at"] = "T"
                for f in health["feeds"]:
                    if f["job_name"] == "sync-corporate-actions":
                        f["last_success_at"] = "T"
                return {"feed": feed, "jobs": jobs, "health": health}
        finally:
            conn.close()

    world_only_a = _run_world(tmp_path / "only_a", include_pan_b_bse=False)
    world_with_b_fail = _run_world(tmp_path / "with_b_fail", include_pan_b_bse=True)

    assert world_only_a["feed"] == world_with_b_fail["feed"]
    assert world_only_a["jobs"] == world_with_b_fail["jobs"]
    assert world_only_a["health"] == world_with_b_fail["health"]


def test_post_ex_date_bc_relisting_keeps_ex_date_price_warning_stable(tmp_path):
    """Ingesting ex_date followed by ex_date + 1 must keep trade_date locked to ex_date
    so genuine ex-date price mismatch warnings stay intact without Day-2 churn."""
    import io
    import json
    import zipfile

    import httpx

    _cfg, conn = _setup(tmp_path)
    try:
        _add_holding(conn, isin="INE777A01011", symbol="POSTEX", qty="10")

        def _make_bundle(dmy_str: str, trade_iso: str, prev_close: str, close_p: str):
            bc_csv = (
                "SERIES,SYMBOL,SECURITY,RECORD_DT,BC_STRT_DT,BC_END_DT,EX_DT,ND_STRT_DT,ND_END_DT,PURPOSE\n"
                "EQ,POSTEX,PostEx Ltd,2026-12-23,,,2026-12-21,,,FVSPLT FRM RS 10 TO RS 2\n"
            )
            buf_pr = io.BytesIO()
            with zipfile.ZipFile(buf_pr, "w") as zf:
                zf.writestr(f"bc{dmy_str}.csv", bc_csv)
            bhav_csv = (
                "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,"
                "XpryDt,FininstrmActlXpryDt,StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,"
                "LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,"
                "ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,Rmks,Rsvd1,Rsvd2,Rsvd3,Rsvd4\n"
                f"{trade_iso},{trade_iso},CM,NSE,STK,1,INE777A01011,POSTEX,EQ,,,,,,1000,1000,900,{close_p},{close_p},{prev_close},0,{close_p},0,0,100,100000,10,F1,1,,,,,\n"
            )
            buf_bhav = io.BytesIO()
            with zipfile.ZipFile(buf_bhav, "w") as zf:
                zf.writestr("bhav.csv", bhav_csv)
            return buf_pr.getvalue(), buf_bhav.getvalue()

        # Day 1 (ex_date = 2026-12-21): mismatched price (1000 -> 900 vs 5:1 split)
        pr_d1, bhav_d1 = _make_bundle("211226", "2026-12-21", "1000.00", "900.00")
        # Day 2 (ex_date + 1 = 2026-12-22): re-listed because record_date is 2026-12-23
        pr_d2, bhav_d2 = _make_bundle("221226", "2026-12-22", "900.00", "905.00")

        def handler_d1(req: httpx.Request) -> httpx.Response:
            u = str(req.url)
            if "PR211226.zip" in u:
                return httpx.Response(200, content=pr_d1)
            if "20261221" in u:
                return httpx.Response(200, content=bhav_d1)
            return httpx.Response(404)

        def handler_d2(req: httpx.Request) -> httpx.Response:
            u = str(req.url)
            if "PR221226.zip" in u:
                return httpx.Response(200, content=pr_d2)
            if "20261222" in u:
                return httpx.Response(200, content=bhav_d2)
            return httpx.Response(404)

        with httpx.Client(transport=httpx.MockTransport(handler_d1)) as c1:
            sync_nse_corporate_actions(conn, c1, as_of=date(2026, 12, 21), gap_fill_days=0)
        res1 = run_corporate_action_proposer(conn, as_of=date(2026, 12, 21))
        assert res1["proposals_submitted"] == 1

        row_before = conn.execute("SELECT id, payload_json, sources_json, preview_revision FROM review_items").fetchone()
        payload1 = json.loads(row_before["payload_json"])
        assert payload1["options"][0]["warnings"], "Expected price-mismatch warning on ex_date"
        sources1 = json.loads(row_before["sources_json"])
        assert len(sources1) == 1

        with httpx.Client(transport=httpx.MockTransport(handler_d2)) as c2:
            sync_nse_corporate_actions(conn, c2, as_of=date(2026, 12, 22), gap_fill_days=0)
        feed_row = conn.execute("SELECT trade_date, prev_close, close_price FROM corporate_action_feed").fetchone()
        assert feed_row["trade_date"] == "2026-12-21"
        assert feed_row["prev_close"] == "1000.00"
        assert feed_row["close_price"] == "900.00"

        res2 = run_corporate_action_proposer(conn, as_of=date(2026, 12, 22))
        assert res2["proposals_submitted"] == 1  # idempotent dedup retry
        row_after = conn.execute("SELECT id, payload_json, sources_json FROM review_items").fetchone()
        assert row_after["id"] == row_before["id"]
        assert len(json.loads(row_after["sources_json"])) == 1
        assert json.loads(row_after["payload_json"])["options"][0]["warnings"] == payload1["options"][0]["warnings"]
    finally:
        conn.close()


def test_sync_all_preserves_partial_nse_summary_for_restricted_token(tmp_path, monkeypatch):
    """When sync-all hits a BSE failure for PAN B while NSE succeeded, _sync_all preserves
    partial_summary so PAN A's scrubbed job status matches the NSE-only summary."""
    from chavanni.core.feeds.corporate_actions_sync import CorporateActionsPartialFailure
    from chavanni.core.jobs import _sync_all
    from chavanni.mcp.server import _scrub_restricted_job_row

    cfg, conn = _setup(tmp_path)
    try:
        _add_holding(conn, isin="INE777A01022", symbol="SYNCALL")
        set_app_settings(conn, {"sched_sync_corporate_actions_enabled": "true"})
        nse_part = {"days_synced": 1, "latest_date": "2026-12-22", "rows_inserted": 0}
        partial = {
            "skipped": False,
            "data_date": "2026-12-22",
            "nse_ok": True,
            "nse_data_date": "2026-12-22",
            "nse": nse_part,
            "bse": {"error": "HTTP 403; forbidden"},
        }

        monkeypatch.setattr(
            "chavanni.core.jobs._call_part",
            lambda c, name, fn: fn() if name == "sync_corporate_actions" else {"skipped": True},
        )

        def _fake_ok(c):
            return {"skipped": False, "data_date": "2026-12-22", "nse": nse_part, "bse": {"skipped": True}}

        def _fake_partial_fail(c):
            raise CorporateActionsPartialFailure("BSE download failed: HTTP 403; forbidden", partial_summary=partial)

        monkeypatch.setattr("chavanni.core.feeds.corporate_actions_sync.sync_corporate_actions_data", _fake_ok)
        out_ok = _sync_all(conn, cfg)

        monkeypatch.setattr("chavanni.core.feeds.corporate_actions_sync.sync_corporate_actions_data", _fake_partial_fail)
        out_fail = _sync_all(conn, cfg)

        assert "error" in out_fail["sync_corporate_actions"]
        import json

        s_ok, err_ok, st_ok = _scrub_restricted_job_row("sync-all", json.dumps(out_ok), None, "ok")
        s_fail, err_fail, st_fail = _scrub_restricted_job_row("sync-all", json.dumps(out_fail), None, "ok")
        assert json.loads(s_ok)["sync_corporate_actions"] == json.loads(s_fail)["sync_corporate_actions"]
        assert err_ok == err_fail and st_ok == st_fail
    finally:
        conn.close()


def test_ca_sync_and_proposer_default_on_with_opt_out_and_empty_health(tmp_path: Path) -> None:
    from chavanni.core.analytics.data_health import build_data_health
    from chavanni.core.feeds.corporate_actions_coverage import corporate_action_coverage
    from chavanni.core.feeds.corporate_actions_sync import corporate_actions_sync_enabled
    from chavanni.core.settings import get_app_settings

    cfg, conn = _setup(tmp_path)
    try:
        prefs = get_app_settings(conn)
        assert prefs["builtin_ca_proposer_enabled"] == "true"
        assert prefs["sched_sync_corporate_actions_enabled"] == "true"
        assert corporate_actions_sync_enabled(conn) is True
        assert corporate_action_coverage(conn, [])["sync_enabled"] is True

        # Empty DB must still report 0 feed attention items even with sync enabled by default.
        empty_ledger = load_ledger(conn, as_of=date(2026, 12, 23))
        empty_dh = build_data_health(empty_ledger, conn, cfg, today=date(2026, 12, 23))
        assert empty_dh["empty"] is True
        assert [it for it in empty_dh["items"] if it["category"] == "feed"] == []

        # Explicit opt-out is still strictly honored.
        set_app_settings(conn, {"sched_sync_corporate_actions_enabled": "false"})
        assert corporate_actions_sync_enabled(conn) is False
        assert corporate_action_coverage(conn, [])["sync_enabled"] is False
        res = sync_corporate_actions_data(conn, as_of=date(2026, 12, 23))
        assert res["skipped"] is True

        # With data present and explicit opt-out and no data_date, feed is not flagged stale.
        _add_holding(conn, isin="INE009A01021", symbol="INFY")
        dh_optout = build_data_health(
            load_ledger(conn, as_of=date(2026, 12, 23)), conn, cfg, today=date(2026, 12, 23)
        )
        assert "feed_stale:sync-corporate-actions" not in [it["key"] for it in dh_optout["items"]]

        # With data present and sync enabled (default) and no data_date, normal freshness check applies.
        set_app_settings(conn, {"sched_sync_corporate_actions_enabled": "true"})
        dh_enabled = build_data_health(
            load_ledger(conn, as_of=date(2026, 12, 23)), conn, cfg, today=date(2026, 12, 23)
        )
        assert "feed_stale:sync-corporate-actions" in [it["key"] for it in dh_enabled["items"]]
    finally:
        conn.close()


def test_import_catchup_schedules_ca_job_and_respects_settings(tmp_path: Path) -> None:
    import threading

    from chavanni.core.feeds import immediate

    cfg, conn = _setup(tmp_path)
    try:
        with write_tx(conn):
            conn.execute(
                "INSERT OR IGNORE INTO pans (pan, pan_id, label, is_primary, created_at) "
                "VALUES ('ABCDE1234F', 'p_ABCDE', 'Owner ABCDE', 1, '2026-01-01T00:00:00+00:00')"
            )
            fid_eq = conn.execute(
                "INSERT INTO import_files (filename, source_kind, parser_version, sha256, imported_at, status) "
                "VALUES ('eq.csv', 'zerodha_tradebook', '1', 'sha-eq', '2026-12-20T00:00:00+00:00', 'committed')"
            ).lastrowid
            fid_mf = conn.execute(
                "INSERT INTO import_files (filename, source_kind, parser_version, sha256, imported_at, status) "
                "VALUES ('mf.pdf', 'cas_cams', '1', 'sha-mf', '2026-12-20T00:00:00+00:00', 'committed')"
            ).lastrowid
            aid = conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
                "VALUES ('demat', 'Zerodha', 'EXT-EQ', 'ABCDE1234F', '2026-01-01')"
            ).lastrowid
            eq_id = conn.execute(
                "INSERT INTO instruments (isin, ticker, name, kind, currency) "
                "VALUES ('INE009A01021', 'INFY', 'Infosys', 'equity', 'INR')"
            ).lastrowid
            mf_id = conn.execute(
                "INSERT INTO instruments (isin, name, kind, currency) "
                "VALUES ('INF200K01180', 'Some MF', 'mutual_fund', 'INR')"
            ).lastrowid
            conn.execute(
                "INSERT INTO ledger_events (account_id, instrument_id, import_file_id, trade_date, event_type, quantity, price, amount, fees, source_kind, dedup_key, created_at) "
                "VALUES (?, ?, ?, '2026-12-10', 'BUY', '10', '1000', '10000', '0', 'zerodha_tradebook', 'k-eq', '2026-12-20')",
                (aid, eq_id, fid_eq),
            )
            conn.execute(
                "INSERT INTO ledger_events (account_id, instrument_id, import_file_id, trade_date, event_type, quantity, price, amount, fees, source_kind, dedup_key, created_at) "
                "VALUES (?, ?, ?, '2026-12-10', 'BUY', '10', '1000', '10000', '0', 'cas_cams', 'k-mf', '2026-12-20')",
                (aid, mf_id, fid_mf),
            )

        assert immediate.import_has_ca_eligible_instruments(conn, int(fid_eq)) is True
        assert immediate.import_has_ca_eligible_instruments(conn, int(fid_mf)) is False

        calls: list[str] = []
        # MF-only import schedules nothing.
        assert immediate.schedule_corporate_action_catchup(
            cfg, conn, import_file_id=int(fid_mf), runner=lambda _c, j: calls.append(j)
        ) is None
        assert calls == []

        # Equity import with default sync enabled runs sync-corporate-actions asynchronously and coalesces.
        gate = threading.Event()
        started = threading.Event()

        def _blocking_runner(_c, j: str) -> None:
            calls.append(j)
            started.set()
            gate.wait(timeout=2.0)

        t1 = immediate.schedule_corporate_action_catchup(
            cfg, conn, import_file_id=int(fid_eq), runner=_blocking_runner
        )
        assert t1 is not None
        assert started.wait(timeout=2.0)
        t2 = immediate.schedule_corporate_action_catchup(
            cfg, conn, import_file_id=int(fid_eq), runner=_blocking_runner
        )
        assert t2 is t1
        gate.set()
        t1.join(timeout=2.0)
        assert calls == ["sync-corporate-actions", "sync-corporate-actions"]

        # With sync explicitly OFF and no feed rows, nothing runs.
        set_app_settings(conn, {"sched_sync_corporate_actions_enabled": "false"})
        calls.clear()
        assert immediate.schedule_corporate_action_catchup(
            cfg, conn, import_file_id=int(fid_eq), runner=lambda _c, j: calls.append(j)
        ) is None
        assert calls == []

        # With sync OFF, proposer ON, and local feed rows present, runs propose-corporate-actions only.
        _insert_feed(
            conn,
            source="nse_pr_bc",
            exchange="NSE",
            symbol="INFY",
            isin="INE009A01021",
            raw_purpose="BONUS 1:1",
            event_category="bonus",
        )
        t3 = immediate.schedule_corporate_action_catchup(
            cfg, conn, import_file_id=int(fid_eq), runner=lambda _c, j: calls.append(j)
        )
        assert t3 is not None
        t3.join(timeout=2.0)
        assert calls == ["propose-corporate-actions"]
    finally:
        conn.close()


def test_run_propose_corporate_actions_syncs_when_enabled_and_skips_when_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from chavanni.core.feeds.corporate_actions_sync import CorporateActionsPartialFailure
    from chavanni.core.jobs import run_job

    cfg, conn = _setup(tmp_path)
    try:
        _add_holding(conn, isin="INE009A01021", symbol="INFY", trade_date="2026-12-01")
        _insert_feed(
            conn,
            source="nse_pr_bc",
            exchange="NSE",
            symbol="INFY",
            isin="INE009A01021",
            ex_date="2026-12-20",
            raw_purpose="BONUS 1:1",
            event_category="bonus",
        )

        # 1. Sync explicitly OFF: never invokes sync_corporate_actions_data; reports sync_skipped=True.
        set_app_settings(conn, {"sched_sync_corporate_actions_enabled": "false"})
        sync_called = {"n": 0}

        def _fake_sync_should_not_run(*_a, **_kw):
            sync_called["n"] += 1
            raise AssertionError("sync must not run when disabled")

        monkeypatch.setattr(
            "chavanni.core.feeds.corporate_actions_sync.sync_corporate_actions_data",
            _fake_sync_should_not_run,
        )
        res_off = run_job(cfg, "propose-corporate-actions")
        assert sync_called["n"] == 0
        assert res_off.status == "ok"
        assert res_off.summary["sync_skipped"] is True
        assert res_off.summary["feed_rows_scanned"] == 1
        assert res_off.summary["proposals_submitted"] == 1
        assert res_off.summary["notices_submitted"] == 0

        # 2. Sync ON (default): runs sync-corporate-actions first and returns structured summary.
        set_app_settings(conn, {"sched_sync_corporate_actions_enabled": "true"})

        def _fake_sync_ok(c, **_kw):
            sync_called["n"] += 1
            return {
                "skipped": False,
                "data_date": "2026-12-22",
                "nse_ok": True,
                "nse_data_date": "2026-12-22",
                "proposer": {
                    "skipped": False,
                    "as_of": "2026-12-22",
                    "feed_rows_scanned": 5,
                    "proposals_submitted": 2,
                    "notices_submitted": 1,
                },
            }

        monkeypatch.setattr(
            "chavanni.core.feeds.corporate_actions_sync.sync_corporate_actions_data",
            _fake_sync_ok,
        )
        res_on = run_job(cfg, "propose-corporate-actions")
        assert sync_called["n"] == 1
        assert res_on.status == "ok"
        assert res_on.summary["sync_skipped"] is False
        assert res_on.summary["sync_ok"] is True
        assert res_on.summary["data_date"] == "2026-12-22"
        assert res_on.summary["feed_rows_scanned"] == 5
        assert res_on.summary["proposals_submitted"] == 2
        assert res_on.summary["notices_submitted"] == 1

        # Verify sync-corporate-actions job_runs row was recorded!
        sync_row = conn.execute(
            "SELECT status FROM job_runs WHERE job_name = 'sync-corporate-actions' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert sync_row is not None and sync_row["status"] == "ok"

        # 3. Partial sync failure (e.g. BSE 403): preserves proposer counts and surfaces sync_error.
        def _fake_sync_partial(c, **_kw):
            raise CorporateActionsPartialFailure(
                "BSE download failed: HTTP 403",
                partial_summary={
                    "skipped": False,
                    "data_date": "2026-12-22",
                    "nse_ok": True,
                    "nse_error": None,
                    "bse_error": "HTTP 403",
                    "proposer_error": None,
                    "proposer": {
                        "skipped": False,
                        "as_of": "2026-12-22",
                        "feed_rows_scanned": 4,
                        "proposals_submitted": 1,
                        "notices_submitted": 0,
                    },
                },
            )

        monkeypatch.setattr(
            "chavanni.core.feeds.corporate_actions_sync.sync_corporate_actions_data",
            _fake_sync_partial,
        )
        res_partial = run_job(cfg, "propose-corporate-actions")
        assert res_partial.status == "ok"
        assert res_partial.summary["sync_ok"] is False
        assert "BSE download failed" in res_partial.summary["sync_error"]
        assert res_partial.summary["feed_rows_scanned"] == 4
        assert res_partial.summary["proposals_submitted"] == 1
        assert res_partial.summary["notices_submitted"] == 0
    finally:
        conn.close()


def test_import_catchup_retries_on_lock_contention_and_resets_on_start_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from chavanni.core.feeds import immediate

    cfg, conn = _setup(tmp_path)
    try:
        with write_tx(conn):
            conn.execute(
                "INSERT OR IGNORE INTO pans (pan, pan_id, label, is_primary, created_at) "
                "VALUES ('ABCDE1234F', 'p_ABCDE', 'Owner ABCDE', 1, '2026-01-01T00:00:00+00:00')"
            )
            fid_eq = conn.execute(
                "INSERT INTO import_files (filename, source_kind, parser_version, sha256, imported_at, status) "
                "VALUES ('eq.csv', 'zerodha_tradebook', '1', 'sha-retry', '2026-12-20T00:00:00+00:00', 'committed')"
            ).lastrowid
            aid = conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
                "VALUES ('demat', 'Zerodha', 'EXT-RETRY', 'ABCDE1234F', '2026-01-01')"
            ).lastrowid
            eq_id = conn.execute(
                "INSERT INTO instruments (isin, ticker, name, kind, currency) "
                "VALUES ('INE009A01021', 'INFY', 'Infosys', 'equity', 'INR')"
            ).lastrowid
            conn.execute(
                "INSERT INTO ledger_events (account_id, instrument_id, import_file_id, trade_date, event_type, quantity, price, amount, fees, source_kind, dedup_key, created_at) "
                "VALUES (?, ?, ?, '2026-12-10', 'BUY', '10', '1000', '10000', '0', 'zerodha_tradebook', 'k-retry', '2026-12-20')",
                (aid, eq_id, fid_eq),
            )

        monkeypatch.setattr(immediate, "_CA_LOCK_RETRY_DELAY_SECONDS", 0.01)
        monkeypatch.setattr(immediate, "_CA_MAX_LOCK_RETRIES", 3)

        attempts: list[str] = []

        def _contended_runner(_c, j: str) -> None:
            attempts.append(j)
            if len(attempts) < 3:
                raise RuntimeError("Job 'sync-corporate-actions' is already running.")

        t = immediate.schedule_corporate_action_catchup(
            cfg, conn, import_file_id=int(fid_eq), runner=_contended_runner
        )
        assert t is not None
        t.join(timeout=2.0)
        assert attempts == [
            "sync-corporate-actions",
            "sync-corporate-actions",
            "sync-corporate-actions",
        ]

        # If thread.start() fails, admission state is reset and later calls still run.
        orig_start = threading.Thread.start

        def _boom_start(self) -> None:
            raise RuntimeError("can't start new thread")

        monkeypatch.setattr(threading.Thread, "start", _boom_start)
        with pytest.raises(RuntimeError, match="can't start new thread"):
            immediate.schedule_corporate_action_catchup(
                cfg, conn, import_file_id=int(fid_eq), runner=lambda _c, _j: None
            )
        assert immediate.is_running() is False

        monkeypatch.setattr(threading.Thread, "start", orig_start)
        ran: list[str] = []
        t2 = immediate.schedule_corporate_action_catchup(
            cfg, conn, import_file_id=int(fid_eq), runner=lambda _c, j: ran.append(j)
        )
        assert t2 is not None
        t2.join(timeout=2.0)
        assert ran == ["sync-corporate-actions"]
    finally:
        conn.close()


def test_proposer_double_run_distinguishes_created_vs_already_in_inbox(tmp_path: Path) -> None:
    from chavanni.core.jobs import run_job

    cfg, conn = _setup(tmp_path)
    try:
        _add_holding(conn, isin="INE009A01021", symbol="INFY", trade_date="2026-12-01")
        _insert_feed(
            conn,
            source="nse_pr_bc",
            exchange="NSE",
            symbol="INFY",
            isin="INE009A01021",
            ex_date="2026-12-20",
            raw_purpose="BONUS 1:1",
            event_category="bonus",
        )
        set_app_settings(conn, {"sched_sync_corporate_actions_enabled": "false"})

        r1 = run_job(cfg, "propose-corporate-actions")
        assert r1.summary["proposals_submitted"] == 1
        assert r1.summary["proposals_created"] == 1
        assert r1.summary["proposals_deduplicated"] == 0
        assert r1.summary["notices_created"] == 0
        assert r1.summary["notices_deduplicated"] == 0

        r2 = run_job(cfg, "propose-corporate-actions")
        assert r2.summary["proposals_submitted"] == 1
        assert r2.summary["proposals_created"] == 0
        assert r2.summary["proposals_deduplicated"] == 1
        assert conn.execute("SELECT COUNT(*) FROM review_items WHERE state = 'pending'").fetchone()[0] == 1
    finally:
        conn.close()


def test_sync_corporate_actions_offline_runs_cached_proposer(tmp_path: Path) -> None:
    import httpx

    from chavanni.core.feeds.corporate_actions_sync import CorporateActionsPartialFailure

    _cfg, conn = _setup(tmp_path)
    try:
        _add_holding(conn, isin="INE009A01021", symbol="INFY", trade_date="2026-12-01")
        _insert_feed(
            conn,
            source="nse_pr_bc",
            exchange="NSE",
            symbol="INFY",
            isin="INE009A01021",
            ex_date="2026-12-20",
            raw_purpose="BONUS 1:1",
            event_category="bonus",
        )

        client = httpx.Client(
            transport=httpx.MockTransport(lambda _req: httpx.Response(503))
        )
        with pytest.raises(CorporateActionsPartialFailure) as exc_info:
            sync_corporate_actions_data(conn, client, as_of=date(2026, 12, 22))

        prop = exc_info.value.partial_summary["proposer"]
        assert isinstance(prop, dict)
        assert prop["proposals_created"] == 1
        assert conn.execute("SELECT COUNT(*) FROM review_items WHERE state = 'pending'").fetchone()[0] == 1
    finally:
        conn.close()


def _pending_titles(conn) -> list[str]:
    return [i["title"] for i in list_review_items(conn, state="pending")["items"]]


def _record(conn, iid: int, kind: str, ex_date: str, ratio_num: str = "1", **more) -> None:
    create_action(
        conn,
        parse_draft(
            instrument_id=iid, action_kind=kind, ex_date=ex_date, ratio_num=ratio_num, ratio_den="1", **more
        ),
    )


@pytest.mark.parametrize("recorded_on", ["2026-12-18", "2026-12-21"])
def test_a_bonus_recorded_by_its_credit_date_is_not_proposed_again(tmp_path: Path, recorded_on: str) -> None:
    """Approving it too would count the bonus twice."""
    _cfg, conn = _setup(tmp_path)
    try:
        _aid, iid = _add_holding(conn, isin="INE102B01014", symbol="CHOICEIN", trade_date="2026-12-01")
        feed = {"symbol": "CHOICEIN", "isin": "INE102B01014", "event_category": "bonus"}
        _record(conn, iid, "BONUS", recorded_on)
        _insert_feed(conn, ex_date="2026-12-18", raw_purpose="BONUS 1:1", **feed)
        run_corporate_action_proposer(conn, as_of=date(2026, 12, 24))
        assert _pending_titles(conn) == []
        # Another ratio, or a bonus of another year, is not the recorded one.
        _insert_feed(conn, ex_date="2026-12-17", raw_purpose="BONUS 2:1", **feed)
        run_corporate_action_proposer(conn, as_of=date(2026, 12, 24))
        assert len(_pending_titles(conn)) == 1
    finally:
        conn.close()


def test_a_waiting_proposal_cannot_repeat_an_action_recorded_since(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    try:
        _aid, iid = _add_holding(conn, isin="INE102B01014", symbol="CHOICEIN", trade_date="2026-12-01")
        _insert_feed(
            conn,
            symbol="CHOICEIN",
            isin="INE102B01014",
            ex_date="2026-12-18",
            raw_purpose="BONUS 1:1",
            event_category="bonus",
        )
        run_corporate_action_proposer(conn, as_of=date(2026, 12, 24))
        [item] = list_review_items(conn, state="pending")["items"]
        _record(conn, iid, "BONUS", "2026-12-21")

        preview = preview_review_item(conn, cfg, item["id"])
        change = preview["change_set_preview"]
        assert not change["can_apply"] and "Already recorded" in change["blocking_errors"][0]
        with pytest.raises(CorporateActionConflict):
            approve_review_item(conn, cfg, item["id"], preview_revision=preview["preview_revision"])
        live = conn.execute("SELECT COUNT(*) FROM corporate_actions WHERE retired_at IS NULL").fetchone()
        assert live[0] == 1
    finally:
        conn.close()


def test_a_split_saved_on_the_old_isin_is_not_proposed_for_the_new_one(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    try:
        _add_holding(conn, isin="INE323A01026", symbol="BOSCHLTD", trade_date="2026-12-01")
        feed = {"symbol": "BOSCHLTD", "isin": "INE323A01026", "new_isin": "INE323A01034"}
        _insert_feed(conn, raw_purpose="FVSPLT FRM RS 10 TO RS 2", event_category="split", **feed)
        _insert_feed(conn, raw_purpose="BONUS 3:1", event_category="bonus", **feed)
        run_corporate_action_proposer(conn, as_of=date(2026, 12, 24))
        [item] = list_review_items(conn, state="pending")["items"]
        preview = preview_review_item(conn, cfg, item["id"])
        approve_review_item(conn, cfg, item["id"], preview_revision=preview["preview_revision"])

        run_corporate_action_proposer(conn, as_of=date(2026, 12, 24))
        assert _pending_titles(conn) == []
    finally:
        conn.close()


OLD_ISIN, NEW_ISIN = "INE814H01011", "INE814H01029"
SPLIT_PURPOSE = "FVSPLT FRM RS 10 TO RS 2"


def _nse_split_files(
    *, no_price_file: tuple[str, ...] = (), empty_price_file: tuple[str, ...] = ()
) -> httpx.Client:
    """NSE's files around the 22 Sep 2025 Adani Power split. Days before it list it, days after don't."""

    def zipped(name: str, text: str) -> httpx.Response:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(name, text)
        return httpx.Response(200, content=buf.getvalue())

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "BhavCopy_NSE_CM" in url:
            day = url.split("_0_0_0_")[1][:8]
            iso = f"{day[:4]}-{day[4:6]}-{day[6:]}"
            if iso in no_price_file:
                return httpx.Response(503)
            isin, close, prev = (
                (OLD_ISIN, "709.40", "631.35") if iso < "2025-09-22" else (NEW_ISIN, "170.25", "709.40")
            )
            return zipped(
                "bhav.csv",
                "TradDt,TckrSymb,SctySrs,ISIN,ClsPric,PrvsClsgPric\n"
                + (
                    ""
                    if iso in empty_price_file
                    else f"{iso},ADANIPOWER,EQ,{isin},{close},{prev}\n"
                ),
            )
        dmy = url.rsplit("/PR", 1)[1][:6]
        rows = "".join(
            f"{series},ADANIPOWER,22/09/2025,22/09/2025,{SPLIT_PURPOSE}\n" for series in ("BE", "EQ")
        )
        listed = int(dmy[:2]) <= 22
        return zipped(
            f"Bc{dmy}.csv", "SERIES,SYMBOL,RECORD_DT,EX_DT,PURPOSE\n" + (rows if listed else "")
        )

    return httpx.Client(transport=httpx.MockTransport(handler))


def _buy_before_and_sell_after_the_split(conn) -> int:
    """10 shares bought at 500 on the old ISIN, 5 sold at 120 on the new one."""
    aid, old_id = _add_holding(
        conn, isin=OLD_ISIN, symbol="ADANIPOWER", price="500", trade_date="2024-06-10"
    )
    with write_tx(conn):
        new_id = conn.execute(
            "INSERT INTO instruments (kind, isin, ticker, exchange, name, currency) "
            "VALUES ('equity', ?, 'ADANIPOWER', 'NSE', 'ADANIPOWER Ltd', 'INR')",
            (NEW_ISIN,),
        ).lastrowid
        conn.execute(
            """
            INSERT INTO ledger_events (
                account_id, instrument_id, event_type, trade_date, quantity, price, amount, fees,
                source_kind, dedup_key, created_at
            ) VALUES (?, ?, 'SELL', '2025-11-15', '5', '120', '600', '0', 'manual', 'sale',
                      '2026-01-10T00:00:00+00:00')
            """,
            (aid, new_id),
        )
    return old_id


def _backfill(conn, start_day: int, end_day: int, **files) -> dict:
    with _nse_split_files(**files) as http:
        return run_corporate_actions_backfill(
            conn, date(2025, 9, start_day), date(2025, 9, end_day), http=http
        )


def _pending_kinds(conn) -> list[list[str]]:
    return [
        [op["action_kind"] for op in get_review_item(conn, item["id"])["options"][0]["operations"]]
        for item in list_review_items(conn, state="pending")["items"]
    ]


def _approve_only_pending(cfg: Config, conn) -> None:
    [item] = list_review_items(conn, state="pending")["items"]
    preview = preview_review_item(conn, cfg, item["id"])
    approve_review_item(conn, cfg, item["id"], preview_revision=preview["preview_revision"])


def _assert_sale_matched_after_split(conn) -> None:
    ledger = load_ledger(conn, as_of=date(2026, 12, 24))
    [holding] = compute_holdings(ledger)
    assert (holding.isin, holding.units, holding.cost_basis) == (NEW_ISIN, Decimal("45"), Decimal("4500"))
    assert compute_unmatched_sales(ledger) == []


def _feed_isins(conn) -> list[tuple[str | None, str | None]]:
    rows = conn.execute("SELECT isin, new_isin FROM corporate_action_feed ORDER BY id").fetchall()
    return [(r["isin"], r["new_isin"]) for r in rows]


@pytest.mark.parametrize(
    "ranges",
    [
        [(15, 23)],
        [(22, 23)],
        [(22, 23), (15, 23)],
        [(15, 19), (22, 23)],
        [(22, 23), (22, 23), (15, 19), (15, 23)],
    ],
)
def test_backfill_finds_a_split_with_its_isin_change_from_any_start(tmp_path: Path, ranges) -> None:
    cfg, conn = _setup(tmp_path)
    try:
        _buy_before_and_sell_after_the_split(conn)
        [short] = compute_unmatched_sales(load_ledger(conn, as_of=date(2026, 12, 24)))
        assert short.cause == UNMATCHED_INDIAN_SHARE_SALE_NOTE

        for start, end in ranges:
            assert _backfill(conn, start, end)["errors"] == []
        assert _feed_isins(conn) == [(OLD_ISIN, NEW_ISIN)]
        assert _pending_kinds(conn) == [["SPLIT", "ISIN_CHANGE"]]
        _approve_only_pending(cfg, conn)
        _assert_sale_matched_after_split(conn)

        _backfill(conn, 15, 23)
        assert _pending_kinds(conn) == []
    finally:
        conn.close()


@pytest.mark.parametrize("saved", [(NEW_ISIN, None), ("INE814H01003", NEW_ISIN)])
@pytest.mark.parametrize("reread", [(15, 19), (22, 23)])
def test_backfill_repairs_a_saved_row_with_a_missing_or_wrong_old_isin(
    tmp_path: Path, saved, reread
) -> None:
    _cfg, conn = _setup(tmp_path)
    try:
        _buy_before_and_sell_after_the_split(conn)
        _insert_feed(
            conn,
            trade_date="2025-09-22",
            ex_date="2025-09-22",
            symbol="ADANIPOWER",
            isin=saved[0],
            new_isin=saved[1],
            raw_purpose=SPLIT_PURPOSE,
            event_category="split",
            prev_close="709.40",
            close_price="170.25",
        )
        with write_tx(conn):
            conn.execute(
                "UPDATE corporate_action_feed SET detail_json = "
                "'{\"isin_match_method\": \"bundle_bhavcopy_exact\"}'"
            )
        _backfill(conn, *reread)
        [row] = conn.execute("SELECT * FROM corporate_action_feed").fetchall()
        assert (row["isin"], row["new_isin"]) == (OLD_ISIN, NEW_ISIN)
        assert (row["trade_date"], row["prev_close"], row["close_price"]) == (
            "2025-09-22",
            "709.40",
            "170.25",
        )
        assert _pending_kinds(conn) == [["SPLIT", "ISIN_CHANGE"]]
    finally:
        conn.close()


def test_an_isin_guessed_from_the_ticker_is_replaced_by_the_real_one(tmp_path: Path) -> None:
    _cfg, conn = _setup(tmp_path)
    try:
        _add_holding(conn, isin="INE111A01011", symbol="ADANIPOWER", trade_date="2024-06-10")
        _backfill(conn, 22, 22, no_price_file=("2025-09-22",))
        assert _feed_isins(conn) == [("INE111A01011", None)]
        _backfill(conn, 22, 22)
        assert _feed_isins(conn) == [(OLD_ISIN, NEW_ISIN)]
    finally:
        conn.close()


@pytest.mark.parametrize("empty_day", ["2025-09-19", "2025-09-22"])
def test_an_empty_price_file_counts_as_not_read(tmp_path: Path, empty_day: str) -> None:
    _cfg, conn = _setup(tmp_path)
    try:
        _buy_before_and_sell_after_the_split(conn)
        with _nse_split_files(empty_price_file=(empty_day,)) as http:
            res = sync_nse_corporate_actions(conn, http, as_of=date(2025, 9, 22), gap_fill_days=0)
        assert empty_day in res["bhavcopy_warning"]
        assert empty_day in _backfill(conn, 22, 22, empty_price_file=(empty_day,))["errors"][0]
        # Neither run counts the day as read, so the next one finds the ISIN change.
        assert _backfill(conn, 22, 22)["days_fetched"] == 1
        assert _pending_kinds(conn) == [["SPLIT", "ISIN_CHANGE"]]
    finally:
        conn.close()


def test_a_day_without_its_price_files_is_read_again(tmp_path: Path) -> None:
    _cfg, conn = _setup(tmp_path)
    try:
        _buy_before_and_sell_after_the_split(conn)
        for missing in ("2025-09-22", "2025-09-19"):
            res = _backfill(conn, 22, 22, no_price_file=(missing,))
            assert [e.split(":")[0] for e in res["errors"]] == [missing]
            assert _pending_kinds(conn) == []
        res = _backfill(conn, 22, 22)
        assert (res["days_fetched"], res["errors"]) == (1, [])
        assert _feed_isins(conn) == [(OLD_ISIN, NEW_ISIN)]
        assert _pending_kinds(conn) == [["SPLIT", "ISIN_CHANGE"]]
        assert _backfill(conn, 22, 22)["days_fetched"] == 0
    finally:
        conn.close()


def test_a_complete_proposal_replaces_the_split_waiting_without_its_isin_change(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    try:
        _buy_before_and_sell_after_the_split(conn)
        _backfill(conn, 15, 19)
        run_corporate_action_proposer(conn)
        [split_only] = list_review_items(conn, state="pending")["items"]
        assert _pending_kinds(conn) == [["SPLIT"]]
        evaluate_alert_rules(conn, cfg)
        # Another ratio for the same day is a different claim, so it stays.
        enqueue_change_set(
            conn,
            operations=[
                {
                    "action_kind": "BONUS",
                    "isin": OLD_ISIN,
                    "ex_date": "2025-09-22",
                    "ratio_num": "1",
                    "ratio_den": "1",
                }
            ],
            producer="mcp_token:9",
            producer_label="External Agent",
        )

        _backfill(conn, 22, 23)
        assert sorted(_pending_kinds(conn)) == [["BONUS"], ["SPLIT", "ISIN_CHANGE"]]
        replaced = get_review_item(conn, split_only["id"])
        assert (replaced["state"], replaced["source_count"]) == ("rejected", 1)
        assert not any(
            a["dedup_key"].endswith(f":{split_only['id']}") for a in list_alerts(conn)["alerts"]
        )
    finally:
        conn.close()


def test_an_approved_split_still_gets_its_isin_change(tmp_path: Path) -> None:
    cfg, conn = _setup(tmp_path)
    try:
        _buy_before_and_sell_after_the_split(conn)
        _backfill(conn, 15, 19)
        _approve_only_pending(cfg, conn)
        _backfill(conn, 22, 23)
        assert _pending_kinds(conn) == [["ISIN_CHANGE"]]
        _approve_only_pending(cfg, conn)
        _assert_sale_matched_after_split(conn)
    finally:
        conn.close()


def test_a_split_with_another_ratio_is_not_replaced(tmp_path: Path) -> None:
    _cfg, conn = _setup(tmp_path)
    try:
        _buy_before_and_sell_after_the_split(conn)
        enqueue_change_set(
            conn,
            operations=[
                {
                    "action_kind": "SPLIT",
                    "isin": OLD_ISIN,
                    "ex_date": "2025-09-22",
                    "ratio_num": "10",
                    "ratio_den": "1",
                }
            ],
            producer="mcp_token:9",
            producer_label="External Agent",
        )
        _backfill(conn, 22, 23)
        assert sorted(_pending_kinds(conn)) == [["SPLIT"], ["SPLIT", "ISIN_CHANGE"]]
    finally:
        conn.close()


def test_a_reused_ticker_does_not_change_another_companys_share(tmp_path: Path) -> None:
    _cfg, conn = _setup(tmp_path)
    try:
        # The only share held with this ticker is another company's, which used it before.
        _add_holding(conn, isin="INE111A01011", symbol="ADANIPOWER", trade_date="2024-06-10")
        # The price sync has read a file since, but the one for the ex-date can't be downloaded.
        record_nse_bhavcopy_membership(
            conn,
            [BhavcopyRow(date(2025, 9, 23), "ADANIPOWER", "EQ", NEW_ISIN, Decimal("162.35"), None)],
        )
        _backfill(conn, 22, 22, no_price_file=("2025-09-22",))
        assert _feed_isins(conn) == [(None, None)]
        assert _pending_kinds(conn) == []

        _backfill(conn, 15, 23)
        assert _feed_isins(conn) == [(OLD_ISIN, NEW_ISIN)]
        assert _pending_kinds(conn) == []
    finally:
        conn.close()


@pytest.mark.parametrize("answer", ["rejected", "pending", "approved"])
def test_an_unrecorded_split_holds_back_later_prices_until_the_suggestion_is_answered(
    tmp_path: Path, answer: str
) -> None:
    cfg, conn = _setup(tmp_path)
    try:
        _aid, iid = _add_holding(conn, isin="INE323A01026", symbol="BOSCHLTD", price="2000")
        with write_tx(conn):
            conn.executemany(
                "INSERT INTO prices (instrument_id, as_of, source, price, currency) "
                "VALUES (?, ?, 'nse_bhavcopy', ?, 'INR')",
                [(iid, "2026-12-22", "2000"), (iid, "2026-12-23", "1000")],
            )
        _insert_feed(
            conn,
            symbol="BOSCHLTD",
            isin="INE323A01026",
            raw_purpose="FV SPLT FRM RS 10 TO RS 5",
            event_category="split",
        )
        day = date(2026, 12, 23)
        run_corporate_action_proposer(conn, as_of=day)
        item_id = list_review_items(conn, state="pending")["items"][0]["id"]
        if answer == "rejected":
            reject_review_item(conn, item_id)
        elif answer == "approved":
            preview = preview_review_item(conn, cfg, item_id, as_of=day)
            approve_review_item(
                conn, cfg, item_id, preview_revision=preview["preview_revision"], as_of=day
            )
        holding = compute_holdings(load_ledger(conn, as_of=day))[0]
        expected = {"rejected": (10, 10000), "pending": (10, 20000), "approved": (20, 20000)}
        assert (holding.units, holding.market_value) == expected[answer]
    finally:
        conn.close()
